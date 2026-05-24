import logging
import html
import re
import datetime
import pytz
import random
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes
from telegram.error import Forbidden

from config.settings import (
    CHANNEL_URL,
    CHANNEL_USERNAME,
    CHANNEL_URL2,
    MAIN_CHANNEL_ID,
    PETITIONS_CHANNEL_ID,
    PRIVATE_SEARCH_LOG_CHANNEL_ID,
    TIKTOK_LOG_CHANNEL_ID,
    TIMEZONE_STR,
    SUPER_ADMIN_ID,
    LANDING_PAGE_URL 
)

USER_ACTIVITY_LOG_GROUP = -1003724676276

from config.constants import PETITION_REGEX, LINK_REGEX
from database.repositories.user_repo import UserRepository
from database.repositories.admin_repo import AdminRepository
from database.repositories.content_repo import ContentRepository 
from middlewares.anti_spam import AntiSpamMiddleware
from middlewares.auth import check_banned
from utils.helpers import remove_accents, get_content_language, format_datetime_in_spanish
from handlers.user.start import (
    is_service_active, 
    is_admin, 
    is_user_banned, 
    check_membership_status, 
    start_command, 
    execute_delivery_or_payment, 
    get_series_seasons,
    ensure_user_loaded
)
from handlers.user.misc import tutorial_command, suscripcion_command 

from services.ai_service import AIService
from services.crypto_service import CryptoService 

logger = logging.getLogger(__name__)

# =========================================================================
# NUEVA FUNCIÓN: SISTEMA DE EXCLUSIVIDAD VIP DE 3 DÍAS
# =========================================================================
async def check_vip_exclusivity(update: Update, context: ContextTypes.DEFAULT_TYPE, user, code: str, data: dict) -> bool:
    """
    Retorna True si el contenido es exclusivo (menos de 72h) y el usuario NO es VIP.
    Se encarga de mostrar la carátula con el botón de ventas bloqueando el acceso.
    """
    is_adm = is_admin(user.id, context)
    if is_adm: return False
    
    # Verificamos si es VIP desde la base de datos
    user_db = await UserRepository.get_user_by_id(user.id)
    is_vip = user_db.get('is_vip', False) if user_db else False
    
    if is_vip: return False
    
    created_at_str = data.get('created_at')
    if not created_at_str: return False
    
    try:
        created_dt = datetime.datetime.fromisoformat(created_at_str)
        if created_dt.tzinfo is None:
            created_dt = created_dt.replace(tzinfo=datetime.timezone.utc)
            
        now = datetime.datetime.now(datetime.timezone.utc)
        diff = now - created_dt
        
        if diff < datetime.timedelta(days=3):
            # ¡Es exclusivo! Calculamos cuánto falta para que sea gratis
            tiempo_faltante = datetime.timedelta(days=3) - diff
            horas_faltantes = int(tiempo_faltante.total_seconds() // 3600)
            dias = horas_faltantes // 24
            horas = horas_faltantes % 24
            
            faltante_str = f"{dias}d {horas}h" if dias > 0 else f"{horas} horas"
            
            title = data.get('title', 'Este contenido')
            poster_id = data.get('poster_file_id')
            
            caption = (
                f"🔒 <b>ESTRENO EXCLUSIVO VIP</b> 🔒\n\n"
                f"🎬 <b>{html.escape(title)}</b> acaba de ser añadido a la plataforma y está reservado únicamente para miembros VIP.\n\n"
                f"⏳ <b>Se liberará para usuarios gratuitos en:</b> {faltante_str}\n\n"
                f"💎 <i>¿No quieres esperar? Adquiere tu suscripción VIP para desbloquear todos los estrenos ahora mismo, sin anuncios ni acortadores.</i>"
            )
            
            # Botón especial mostrando la exclusividad
            kb = [[InlineKeyboardButton(f"🔒 Exclusivo VIP (Se libera en {faltante_str}) - ¡Hazte VIP!", callback_data="buy_premium_req")]]
            
            message_obj = update.callback_query.message if update.callback_query else update.message
            
            if poster_id:
                await message_obj.reply_photo(photo=poster_id, caption=caption, parse_mode='HTML', reply_markup=InlineKeyboardMarkup(kb))
            else:
                await message_obj.reply_html(caption, reply_markup=InlineKeyboardMarkup(kb))
                
            return True
    except Exception as e:
        logger.error(f"Error calculando exclusividad VIP para {code}: {e}")
        
    return False
# =========================================================================

def clean_conversational_noise(text: str) -> str:
    """Elimina frases conversacionales comunes para mejorar la búsqueda clásica."""
    noise_patterns = [
        r'(?i)^(hola|oye|bot|disculpa|por favor|buenas|buenas tardes|buenos dias|buenas noches)\s*',
        r'(?i)^(quiero ver|me pasas|tienes la de|tienes la|busco|tienes|puedes buscar|me gustaria ver|pasame|donde veo|como veo|puedes pasarme|alguien tiene)\s*',
        r'(?i)^(la pelicula de|la pelicula|la serie de|la serie|el documental de|el anime de|pelicula de|serie de)\s*'
    ]
    cleaned = text
    for _ in range(2):  
        for pattern in noise_patterns:
            cleaned = re.sub(pattern, '', cleaned).strip()
    return cleaned if cleaned else text

def get_year_from_caption(caption: str) -> str:
    """Extrae el año del caption."""
    m = re.search(r'📅 Año:\s*(\d{4})', caption)
    return m.group(1) if m else None

def get_unique_content_key(data: dict) -> str:
    """Genera una clave única (Título+Año+Tipo) para evitar mostrar duplicados en las búsquedas."""
    title_clean = data.get('title', '').strip().lower()
    c_type = data.get('type', 'pelicula').strip().lower()
    caption = data.get('poster_caption', '')
    year_match = re.search(r'📅 Año:\s*(\d{4})', caption, re.IGNORECASE)
    year = year_match.group(1) if year_match else "0000"
    return f"{title_clean}_{year}_{c_type}"

async def log_user_interaction(context: ContextTypes.DEFAULT_TYPE, user, user_msg: str, bot_reply: str, model: str = "N/A"):
    try:
        context.application.create_task(UserRepository.add_to_ai_history(user.id, user_msg, bot_reply))
        log_text = (
            f"👤 <b>Interacción de Usuario</b>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"🆔 <b>ID:</b> <code>{user.id}</code>\n"
            f"👤 <b>Nombre:</b> {html.escape(user.full_name)}\n"
            f"🔗 <b>Username:</b> @{user.username if user.username else 'N/A'}\n"
            f"🤖 <b>Modelo IA:</b> <code>{model}</code>\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"💬 <b>Dijo:</b>\n<i>{html.escape(user_msg)}</i>\n\n"
            f"🤖 <b>Bot respondió:</b>\n<i>{html.escape(bot_reply)}</i>"
        )
        await context.bot.send_message(chat_id=USER_ACTIVITY_LOG_GROUP, text=log_text, parse_mode='HTML')
    except Exception as e:
        logger.error(f"❌ [ACTIVITY LOG] Error enviando log: {e}")

async def log_tiktok_redemption(context: ContextTypes.DEFAULT_TYPE, user, code: str, code_data: dict):
    try:
        mexico_tz = pytz.timezone(TIMEZONE_STR)
        time_str = datetime.datetime.now(mexico_tz).strftime('%d de %b de %Y a las %I:%M:%S %p')
        remaining = code_data.get('limit', 0) - len(code_data.get('redeemed_by', []))
        msg = (
            f"🎁 <b>Nuevo Canje de Código de TikTok</b> 🎁\n\n"
            f"👤 <b>Usuario:</b> {html.escape(user.full_name)} (<code>{user.id}</code>)\n"
            f"🏷️ <b>Código:</b> <code>{html.escape(code)}</code>\n"
            f"🔄 <b>Restantes:</b> {remaining}\n"
            f"🗓️ <b>Fecha:</b> {time_str}"
        )
        await context.bot.send_message(chat_id=TIKTOK_LOG_CHANNEL_ID, text=msg, parse_mode='HTML')
    except Exception as e:
        logger.error(f"Error logueando canje TikTok: {e}")

async def create_automated_ticket(update: Update, context: ContextTypes.DEFAULT_TYPE, user, text: str, diagnostico: str):
    active_chats = context.bot_data.setdefault('active_support_chats', {})
    if user.id in active_chats: return 
        
    pending_requests = context.bot_data.setdefault('pending_support_requests', set())
    if user.id in pending_requests: return 

    pending_requests.add(user.id)
    admins_dict = context.bot_data.get('admins', {})
    admin_ids = list(admins_dict.keys())
    
    if str(SUPER_ADMIN_ID) not in admin_ids and int(SUPER_ADMIN_ID) not in admin_ids:
        admin_ids.append(SUPER_ADMIN_ID)

    keyboard = [[InlineKeyboardButton("💬 Atender Ticket", callback_data=f"support_accept_{user.id}")]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    msg_text = (
        f"🚨 <b>NUEVO TICKET TÉCNICO (IA)</b> 🚨\n\n"
        f"👤 <b>Usuario:</b> {html.escape(user.full_name)} (<code>{user.id}</code>)\n"
        f"📝 <b>Mensaje Original:</b> {html.escape(text)}\n"
        f"🤖 <b>Diagnóstico IA:</b> <i>{html.escape(diagnostico)}</i>\n\n"
        f"<i>El primer admin en dar clic al botón será enlazado con el usuario.</i>"
    )
    
    for adm_id in admin_ids:
        try:
            await context.bot.send_message(chat_id=adm_id, text=msg_text, reply_markup=reply_markup, parse_mode='HTML')
        except: pass

async def execute_ai_search(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str, user, is_callback=False, explicit_type: str = None):
    message_obj = update.callback_query.message if is_callback else update.message
    
    if context.bot_data.get('ai_maintenance_mode', False):
        if is_callback:
            await update.callback_query.answer("🚧 IA en mantenimiento. Intenta una búsqueda exacta.", show_alert=True)
        else:
            bot_msg = (
                "🚧 <b>IA en Mantenimiento</b> 🚧\n\n"
                "Nuestra Inteligencia Artificial está realizando tareas de optimización profunda en el catálogo.\n\n"
                "<i>Por favor, intenta usar el nombre exacto de la película o intenta de nuevo más tarde.</i>"
            )
            await message_obj.reply_html(bot_msg)
        return

    content_db = context.bot_data.get('content_db', {})
    
    is_adm = is_admin(user.id, context)
    user_db = await UserRepository.get_user_by_id(user.id)
    is_vip = False if is_adm else (user_db.get('is_vip', False) if user_db else False)
    
    limit = float('inf') if is_adm else (500 if is_vip else 30)
    
    user_stats = await ensure_user_loaded(user.id, user.full_name, context)
    progress_data = user_stats.setdefault('content_progress', {})
    ai_stats = progress_data.setdefault('ai_search_stats', {'date': '', 'daily_count': 0, 'total_count': 0})
    
    mexico_tz = pytz.timezone(TIMEZONE_STR)
    current_week_str = datetime.datetime.now(mexico_tz).strftime('%Y-W%W') 
    if ai_stats.get('date') != current_week_str:
        ai_stats['date'] = current_week_str
        ai_stats['daily_count'] = 0
        
    if ai_stats['daily_count'] >= limit and not is_adm:
        try:
            token = await ContentRepository.create_temp_access_token("ai_reload_1", user.id)
            if token:
                bot_username = (await context.bot.get_me()).username
                encrypted_payload = CryptoService.encrypt_payload(token)
                unlock_url = f"{LANDING_PAGE_URL}#bot={bot_username}&start={encrypted_payload}"
                
                kb = [
                    [InlineKeyboardButton("🔋 Ver Anuncios (+10 Usos)", url=unlock_url)],
                    [InlineKeyboardButton("💎 Adquirir Pase VIP", callback_data="buy_premium_req")]
                ]
                bot_msg = (
                    f"⚠️ <b>Energía de Inteligencia Artificial Agotada</b>\n"
                    f"Has utilizado tus {limit} peticiones semanales de IA.\n\n"
                    f"👉 <i>Puedes adquirir el Pase VIP para aumentarlo a 500 semanales, o recargar 10 usos ahora mismo pasando por 2 acortadores rápidos.</i>"
                )
                await message_obj.reply_html(bot_msg, reply_markup=InlineKeyboardMarkup(kb))
            else:
                await message_obj.reply_html(f"⚠️ <b>Límite de Búsqueda Inteligente Alcanzado</b>\nHas utilizado tus {limit} peticiones semanales por ahora.")
            await log_user_interaction(context, user, text, "Límite IA Alcanzado", "Bot Interno ⚙️")
        except Exception as e: logger.error(f"Error en link recarga IA: {e}")
        return

    chat_history = await UserRepository.get_ai_history(user.id)
    await context.bot.send_chat_action(chat_id=user.id, action='typing')
    
    if is_callback:
        await update.callback_query.answer("🧠 Procesando con Inteligencia Artificial...")

    ai_intent = await AIService.extract_search_intent(text, chat_history=chat_history)

    if ai_intent.get("critical_key_failure") or (ai_intent.get("error") and ai_intent.get("fallback")):
        try:
            video_url = "https://fcpelis.com/recursos/theiaisdown.mp4"
            bot_msg = "🤖💤 <b>La Inteligencia Artificial está tomando un descanso.</b>\n\nEstará disponible pronto."
            await context.bot.send_video(chat_id=user.id, video=video_url, caption=bot_msg, parse_mode='HTML')
            await log_user_interaction(context, user, text, "IA Caída (Video enviado)", "Bot Interno ⚙️")
        except: pass
        return
    
    if not ai_intent.get("error"):
        ai_stats['daily_count'] += 1
        ai_stats['total_count'] += 1
        context.application.create_task(UserRepository.update_user_progress(user.id, {
            'progress': user_stats['content_progress'],
            'weekly_shares': user_stats.get('weekly_shares', {}),
            'free_passes': list(user_stats.get('free_passes', set()))
        }))

    if ai_intent.get("tipo") in ["faq", "ticket"] or (ai_intent.get("error") and not ai_intent.get("fallback")):
        if "mensaje_respuesta" in ai_intent and ai_intent["mensaje_respuesta"]:
            bot_reply = ai_intent["mensaje_respuesta"]
            await message_obj.reply_html(bot_reply)
            await log_user_interaction(context, user, text, bot_reply, ai_intent.get('model_used', 'N/A'))
            
            if ai_intent.get("tipo") == "ticket":
                diagnostico = ai_intent.get("diagnostico_ticket") or "El usuario reporta un problema técnico."
                await create_automated_ticket(update, context, user, text, diagnostico)
                await message_obj.reply_html(
                    "⚠️ <b>MODO SOPORTE ACTIVADO</b>\n"
                    "Mientras esperas, todo lo que envíes (fotos, videos o texto) se guardará como evidencia en tu ticket para los administradores.\n\n"
                    "<i>Si deseas salir de este modo para seguir buscando películas, envía:</i> /cancelar_ticket"
                )
        return

    if ai_intent.get("tipo") == "recomendacion":
        genero_detectado = ai_intent.get("genero_detectado", "").lower()
        tipo_cont_req = ai_intent.get("tipo_contenido") 
        if not genero_detectado: genero_detectado = "recomendado"
            
        history_text_block = " ".join([m.get('content', '').lower() for m in chat_history])
        opciones_validas = []
        
        for code, data in content_db.items():
            if tipo_cont_req and data.get('type') != tipo_cont_req: continue
            caption = (data.get('poster_caption') or "").lower()
            kws = [k.lower() for k in data.get('keywords', [])]
            
            has_genre = f"#{genero_detectado}" in caption or genero_detectado in kws
            if has_genre:
                titulo_limpio = data.get('title', '').lower()
                if titulo_limpio not in history_text_block:
                    opciones_validas.append((code, data))
                    
        if opciones_validas:
            code_rec, data_rec = random.choice(opciones_validas)
            titulo_rec = data_rec.get('title', 'Sin Título')
            
            bot_reply = (
                f"🧠 Exploré nuestra sección de <b>#{genero_detectado.capitalize()}</b> y encontré esta joya que no te he recomendado antes:\n\n"
                f"🎬 <b>{html.escape(titulo_rec)}</b>\n"
                f"🍿 Para verla, presiona aquí: /info_{code_rec}\n\n"
                f"💡 <i>Si ya la viste o quieres explorar otra, solo dime 'dame otra' y buscaré algo diferente.</i>"
            )
            await message_obj.reply_html(bot_reply)
            await log_user_interaction(context, user, text, bot_reply, ai_intent.get('model_used', 'N/A'))
        else:
            bot_reply = f"😕 Busqué en <b>#{genero_detectado.capitalize()}</b> pero parece que ya te recomendé todas nuestras opciones principales o no encontré más de ese tipo. ¡Intenta con otro género o pídeme un título exacto!"
            await message_obj.reply_html(bot_reply)
            await log_user_interaction(context, user, text, bot_reply, ai_intent.get('model_used', 'N/A'))
        return

    # =========================================================
    # CASO C: BÚSQUEDA EXITOSA DE IA 
    # =========================================================
    exact_ai_matches = []
    partial_ai_matches = []
    seen_keys = set()
    direct_delivery_code, direct_delivery_season = None, None
    
    titulos_ia = ai_intent.get("titulos_posibles", [])
    ai_actores = ai_intent.get("actores_mencionados", [])
    ai_year = ai_intent.get("año_mencionado")
    season_filter = ai_intent.get("temporada_especifica")
    lang_filter = ai_intent.get("idioma")
    model_info = ai_intent.get('model_used', 'N/A')

    if not titulos_ia and not ai_actores:
        if ai_intent.get("titulo_limpio"): titulos_ia = [ai_intent.get("titulo_limpio")]

    if not ai_intent.get("error") and (titulos_ia or ai_actores):
        search_terms = [remove_accents(t.lower()) for t in titulos_ia]
        if season_filter: explicit_type = 'serie'
        if lang_filter: lang_filter = remove_accents(lang_filter.lower())
        
        try:
            titulos_log = ", ".join(titulos_ia) if titulos_ia else "Por Actor"
            await context.bot.send_message(
                chat_id=PRIVATE_SEARCH_LOG_CHANNEL_ID,
                text=f"🤖 <b>Búsqueda IA</b> ({user.id}):\nOriginal: <code>{html.escape(text)}</code>\nExt: <b>{html.escape(titulos_log)}</b> (Temp: {season_filter}, Idioma: {lang_filter}, Año: {ai_year}, Actor: {ai_actores})\n🧠 <b>Modelo:</b> <code>{model_info}</code>",
                parse_mode='HTML'
            )
        except: pass
        
        valid_codes_for_bypass = []
        for code, data in content_db.items():
            if explicit_type and data.get('type') != explicit_type: continue

            c_title = remove_accents(data.get('title', '').lower())
            c_keywords = [remove_accents(k.lower()) for k in data.get('keywords', [])]
            c_caption = remove_accents(data.get('poster_caption', '').lower())
            c_actors_list = [remove_accents(a.lower()) for a in data.get('actors', [])]
            
            is_exact = False
            is_partial = False
            
            if not search_terms and ai_actores:
                is_exact = True # Si la búsqueda es solo por actor, es Exacta
            else:
                for s_term in search_terms:
                    pure_term = re.sub(r'(?i)\b(serie|series|pelicula|peliculas)\b', '', s_term).strip()
                    pure_term = re.sub(r'^(de|del|llamada|que se llama)\s+', '', pure_term).strip()
                    if not pure_term: pure_term = s_term
                    
                    if pure_term == c_title or pure_term in c_keywords or pure_term in c_actors_list:
                        is_exact = True
                    elif re.match(rf'^{re.escape(pure_term)}\s+([IVXLCDM]+|\d+)$', c_title, re.IGNORECASE):
                        is_exact = True
                    elif pure_term in c_title or any(pure_term in k for k in c_keywords) or any(pure_term in a for a in c_actors_list):
                        is_partial = True
                    
            if not is_exact and not is_partial: continue

            if ai_actores:
                actor_match = False
                for actor in ai_actores:
                    act_norm = remove_accents(actor.lower())
                    if act_norm in c_caption or any(act_norm in a for a in c_actors_list):
                        actor_match = True
                        break
                if not actor_match: continue

            if ai_year:
                c_year = get_year_from_caption(data.get('poster_caption', ''))
                if c_year != str(ai_year): continue
                    
            if lang_filter:
                c_lang = remove_accents(get_content_language(data).lower())
                if lang_filter in ['subtitulada', 'subtitulado', 'sub', 'vose']:
                    if not any(x in c_lang for x in ['sub', 'vose']):
                        continue
                elif lang_filter not in c_lang: 
                    continue

            # --- DEDUPLICAR ---
            uniq_key = get_unique_content_key(data)
            if uniq_key in seen_keys:
                continue
            seen_keys.add(uniq_key)
            
            res_str = f"▪️ {html.escape(data['title'])} - /info_{code}"
            
            if is_exact: exact_ai_matches.append(res_str)
            else: partial_ai_matches.append(res_str)
            
            if season_filter and data.get('type') == 'serie':
                seasons = get_series_seasons(data.get('content_files', []))
                if season_filter in seasons: 
                    valid_codes_for_bypass.append(code)

        matches = exact_ai_matches if exact_ai_matches else partial_ai_matches

        if valid_codes_for_bypass and season_filter:
            direct_delivery_code, direct_delivery_season = valid_codes_for_bypass[0], season_filter

    if direct_delivery_code and direct_delivery_season:
        # FASE 5: Validar exclusividad VIP en la entrega directa de IA
        if await check_vip_exclusivity(update, context, user, direct_delivery_code, content_db[direct_delivery_code]):
            return
            
        await log_user_interaction(context, user, text, f"Búsqueda IA Directa Temp {direct_delivery_season}", model_info)
        await execute_delivery_or_payment(update, context, user, direct_delivery_code, is_adm, target_season=direct_delivery_season)
    elif matches:
        response = "🧠 <b>Resultados Inteligentes:</b>\n\n" + "\n".join(matches[:20])
        if season_filter and not direct_delivery_code:
            response += f"\n\n💡 <i>Nota: Haz clic en la serie arriba para ver sus temporadas disponibles.</i>"
        
        await log_user_interaction(context, user, text, f"Búsqueda IA Exitosa ({len(matches)} res)", model_info)
        await message_obj.reply_html(response)
    else:
        response_fail = f"😕 La Inteligencia Artificial buscó a fondo pero no encontró contenido coincidente."
        await log_user_interaction(context, user, text, f"Búsqueda IA Fallida", model_info)
        await message_obj.reply_html(response_fail)

# =================================================================================
# 📥 ENRUTADOR PRINCIPAL DE MENSAJES
# =================================================================================
@check_banned
async def handle_private_non_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not update.message or not update.message.text: return
    text = update.message.text.strip()

    pending_requests = context.bot_data.get('pending_support_requests', set())
    if user.id in pending_requests:
        await update.message.reply_text("📝 <i>Texto añadido a tu ticket de soporte.</i>\n(Usa /cancelar_ticket si deseas salir).", parse_mode='HTML')
        try:
            await context.bot.send_message(
                SUPER_ADMIN_ID,
                f"📝 <b>Evidencia adjunta al ticket de:</b> {html.escape(user.full_name)} (<code>{user.id}</code>)\n"
                f"<i>Dijo:</i> {html.escape(text)}",
                parse_mode='HTML'
            )
        except: pass
        return 

    active_admin_keys = [
        'new_content', 'current_preload_item', 'eliminar_code', 'addmedia_code', 
        'edit_lang_code', 'kw_code', 'enviar_uid', 'ad_photos', 'new_admin_id', 
        'reject_key', 'ridioma_active', 'editing_welcome', 'actores_code' 
    ]
    if any(key in context.user_data for key in active_admin_keys): return

    if not is_service_active(context) and not is_admin(user.id, context): return 

    try:
        if not is_admin(user.id, context):
            if not await check_membership_status(context, user.id):
                await update.message.reply_html(
                    "Para buscar contenido o canjear códigos, únete a nuestros canales:\n\n"
                    f"1️⃣ <b>Grupo:</b> <a href='https://t.me/{CHANNEL_USERNAME.lstrip('@')}'>Unirme</a>\n"
                    f"2️⃣ <b>Canal:</b> <a href='{CHANNEL_URL2}'>Unirme</a>"
                )
                return

        reward_codes = context.bot_data.get('reward_codes', {})
        if text in reward_codes:
            code_data = reward_codes[text]
            if user.id in code_data.get('redeemed_by', []): 
                return await update.message.reply_html("☝️ Ya has canjeado este código. Solo un uso por usuario.")
            if len(code_data.get('redeemed_by', [])) >= code_data.get('limit', 0): 
                return await update.message.reply_html("😔 Este código ya ha alcanzado su límite de usos.")
                
            code_data.setdefault('redeemed_by', []).append(user.id)
            new_credits = await UserRepository.get_fresh_credits(user.id) + 1
            context.application.create_task(UserRepository.update_user_stats(user.id, user.full_name, new_credits, 0))
            context.application.create_task(AdminRepository.save_reward_code(text, code_data))
            
            if str(user.id) in context.bot_data.get('users', {}):
                context.bot_data['users'][str(user.id)]['reward_credits'] = new_credits

            await update.message.reply_html(
                f"🎉 <b>¡Código canjeado con éxito!</b> 🎉\n\n"
                f"Has ganado 1 crédito. Total: <b>{new_credits}</b>.\n"
                f"Busca más códigos en nuestro TikTok: <a href='https://www.tiktok.com/@fcpelislatam'>@fcpelislatam</a>"
            )
            context.application.create_task(log_tiktok_redemption(context, user, text, code_data))
            return

        content_db = context.bot_data.get('content_db', {})

        match = re.search(r'(?:start=|^|/(?:ver|info)_)([a-f0-9]{10})\b', text.lower())
        if match:
            extracted_code = match.group(1)
            if extracted_code in content_db:
                if is_admin(user.id, context):
                    data = content_db[extracted_code]
                    title = data.get('title', 'Desconocido')
                    lang = get_content_language(data) 
                    
                    keyboard = [
                        [InlineKeyboardButton("👀 Ver Contenido", callback_data=f"qa_view_{extracted_code}")],
                        [InlineKeyboardButton("➕ Añadir Media", callback_data=f"qa_add_{extracted_code}")],
                        [InlineKeyboardButton("🗑️ Eliminar Contenido", callback_data=f"qa_del_{extracted_code}")]
                    ]
                    await update.message.reply_html(
                        f"⚙️ <b>Panel de Administración Rápida</b>\n\n"
                        f"🎬 <b>Contenido:</b> {html.escape(title)}\n"
                        f"🆔 <b>Código:</b> <code>{extracted_code}</code>\n"
                        f"🗣 <b>Idioma:</b> {html.escape(lang)}\n\n"
                        f"¿Qué deseas hacer?",
                        reply_markup=InlineKeyboardMarkup(keyboard)
                    )
                else:
                    # FASE 5: Validar exclusividad VIP al intentar abrir un Link Directo o /start=
                    if await check_vip_exclusivity(update, context, user, extracted_code, content_db[extracted_code]):
                        return
                    
                    context.args = [extracted_code]
                    await start_command(update, context)
            elif "start=" in text.lower():
                return await update.message.reply_html("❌ El enlace que enviaste contiene un código que ya no existe o fue eliminado.")
            return

        if AntiSpamMiddleware.contains_forbidden_link(text) and not is_admin(user.id, context):
            current_spam, should_ban = await AntiSpamMiddleware.register_spam_violation(user.id, user.full_name)
            
            if str(user.id) in context.bot_data.get('users', {}):
                context.bot_data['users'][str(user.id)]['suaurl_spam_count'] = current_spam

            if should_ban:
                mexico_tz = pytz.timezone(TIMEZONE_STR)
                now = datetime.datetime.now(mexico_tz)
                expire_dt = now + datetime.timedelta(days=10)
                expire_str = format_datetime_in_spanish(expire_dt)
                
                context.bot_data.setdefault('banned_users', {})[user.id] = {
                    'ban_time': now.isoformat(),
                    'expires_at_str': expire_str,
                    'reason': 'Spam en privado'
                }
                context.application.create_task(AdminRepository.ban_user(user.id, now, expire_dt, "Spam privado"))
                
                await update.message.reply_html(f"🚫 <b>Has sido baneado hasta el {expire_str}</b> por enviar enlaces prohibidos.")
                context.application.create_task(AntiSpamMiddleware.reset_spam_count(user.id, user.full_name))
            else:
                await update.message.reply_html(f"⚠️ <b>Advertencia {current_spam}/3</b>\nNo envíes enlaces externos o serás baneado.")
            return

        if PETITION_REGEX.search(text):
            await update.message.reply_html(
                "⚠️ <b>Las peticiones se hacen en el grupo.</b>\n\n"
                f"Hazlo aquí: <a href='{CHANNEL_URL}'>{CHANNEL_USERNAME}</a>\n"
                "Hacerlo por privado puede causar un baneo."
            )
            keyboard = [[InlineKeyboardButton("🚫 Banear", callback_data=f"ban_{user.id}")]]
            try:
                await context.bot.send_message(
                    chat_id=PETITIONS_CHANNEL_ID,
                    text=f"🚨 <b>Petición en Privado</b>\nUsuario: {user.mention_html()}\nTexto: {html.escape(text)}",
                    parse_mode='HTML',
                    reply_markup=InlineKeyboardMarkup(keyboard)
                )
            except: pass
            return

        tutorial_patterns = [
            r'no puedo ver', r'no pude ver', r'no puede ver', r'no me deja ver',
            r'no se ve nada', r'como veo', r'como hago para ver', r'como puedo ver',
            r'no se como ver', r'ense[nñ]ame a ver', r'no carga nada', r'ayuda para ver'
        ]
        normalized_tut_text = remove_accents(text.lower())
        
        if any(re.search(p, normalized_tut_text) for p in tutorial_patterns):
            await log_user_interaction(context, user, text, "Auto-Tutorial (Detección por intención)", "Bot Interno ⚙️")
            await tutorial_command(update, context)
            return

        vip_patterns = [
            r'como.*ser vip', r'como.*hago vip', r'quiero.*vip',
            r'comprar.*vip', r'cuanto.*vip', r'precio.*vip',
            r'info.*vip', r'adquirir.*vip', r'pase vip', r'que es el vip'
        ]
        
        if any(re.search(p, normalized_tut_text) for p in vip_patterns):
            await log_user_interaction(context, user, text, "Auto-Suscripción VIP (Detección por intención)", "Bot Interno ⚙️")
            context.user_data['hide_vip_status'] = True
            await suscripcion_command(update, context)
            context.user_data.pop('hide_vip_status', None) 
            return

        # =========================================================
        # 5. BÚSQUEDA CLÁSICA INTELIGENTE (PRIORIDAD EXACTA Y FRANQUICIAS)
        # =========================================================
        explicit_type = None
        if re.search(r'(?i)\bserie[s]?\b', text):
            explicit_type = 'serie'
        elif re.search(r'(?i)\bpel[ií]cula[s]?\b', text):
            explicit_type = 'pelicula'
            
        clean_text = clean_conversational_noise(text)
        normalized_query = remove_accents(clean_text.lower())
        
        pure_query = re.sub(r'(?i)\b(serie|series|pelicula|peliculas)\b', '', normalized_query).strip()
        pure_query = re.sub(r'^(de|del|llamada|que se llama)\s+', '', pure_query).strip()
        
        if not pure_query:
            pure_query = normalized_query
        
        exact_matches = []
        partial_matches = []
        seen_keys = set()
        
        for code, data in content_db.items():
            if explicit_type and data.get('type') != explicit_type:
                continue

            c_title = remove_accents(data.get('title', '').lower())
            c_keywords = [remove_accents(k.lower()) for k in data.get('keywords', [])]
            c_actors_list = [remove_accents(a.lower()) for a in data.get('actors', [])]
            
            is_exact = False
            is_partial = False

            # 1. Coincidencia Exacta Perfecta o de Franquicia o ACTOR DIRECTO
            if pure_query == c_title or pure_query in c_keywords or pure_query in c_actors_list:
                is_exact = True
            elif re.match(rf'^{re.escape(pure_query)}\s+([IVXLCDM]+|\d+)$', c_title, re.IGNORECASE):
                is_exact = True
            
            # 2. Coincidencia Parcial
            elif pure_query in c_title or any(pure_query in k for k in c_keywords) or any(pure_query in a for a in c_actors_list):
                is_partial = True

            if is_exact or is_partial:
                # --- DEDUPLICAR ---
                uniq_key = get_unique_content_key(data)
                if uniq_key in seen_keys:
                    continue
                seen_keys.add(uniq_key)

                res_str = f"▪️ {html.escape(data['title'])} - /info_{code}"
                
                if is_exact: exact_matches.append(res_str)
                else: partial_matches.append(res_str)

        classic_matches = exact_matches if exact_matches else partial_matches

        if classic_matches:
            await log_user_interaction(context, user, text, f"Búsqueda Clásica Exitosa ({len(classic_matches)} res)", "Bot Interno ⚙️")
            try:
                await context.bot.send_message(
                    chat_id=PRIVATE_SEARCH_LOG_CHANNEL_ID, 
                    text=f"⚡ <b>Búsqueda Rápida</b> ({user.id}):\n<code>{html.escape(text)}</code>", 
                    parse_mode='HTML'
                )
            except: pass

            response = "🔎 <b>Resultados encontrados:</b>\n\n" + "\n".join(classic_matches[:20])
            if len(classic_matches) > 20:
                response += "\n\n<i>...y más resultados. Sé más específico.</i>"
                
            context.user_data['last_search_query'] = text
            context.user_data['explicit_type'] = explicit_type 
            
            kb = [[InlineKeyboardButton("🧠 Impulsar Búsqueda con IA", callback_data="ai_boost_search")]]
            await update.message.reply_html(response, reply_markup=InlineKeyboardMarkup(kb))
            return
            
        await execute_ai_search(update, context, text, user, is_callback=False, explicit_type=explicit_type)

    except Forbidden: pass
    except Exception as e:
        logger.error(f"Error en búsqueda usuario {user.id}: {e}", exc_info=True)

@check_banned
async def handle_ver_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = update.message.text
    if not text: return
    if text.startswith('/ver_') or text.startswith('/info_'):
        try:
            code = text.split('_', 1)[1].strip()
        except IndexError: return 
        
        content_db = context.bot_data.get('content_db', {})
        if code in content_db:
            # FASE 5: Validar exclusividad VIP al presionar en un resultado de búsqueda (/info_CODE)
            if await check_vip_exclusivity(update, context, update.effective_user, code, content_db[code]):
                return
                
        context.args = [code]
        await start_command(update, context)

async def handle_ai_boost_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = update.effective_user
    
    last_query = context.user_data.get('last_search_query')
    explicit_type = context.user_data.get('explicit_type')
    
    if not last_query:
        await query.answer("Esta sesión expiró. Escribe el nombre de nuevo.", show_alert=True)
        return
        
    await execute_ai_search(update, context, last_query, user, is_callback=True, explicit_type=explicit_type)