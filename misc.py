import logging
import html
import datetime
import pytz
from collections import defaultdict
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto
from telegram.ext import ContextTypes
from telegram.error import Forbidden

from config.settings import (
    SUPER_ADMIN_ID, 
    TIKTOK_LOG_CHANNEL_ID, 
    TIMEZONE_STR
)
from config.constants import USER_COMMANDS_DICT, ADMIN_COMMANDS_DICT
from database.repositories.user_repo import UserRepository
from database.repositories.admin_repo import AdminRepository
from utils.helpers import get_content_language, format_datetime_in_spanish
from handlers.user.start import is_service_active, is_admin, is_user_banned

logger = logging.getLogger(__name__)

async def comandos_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Muestra la lista de comandos disponibles según el rol."""
    user_id = update.effective_user.id
    is_adm = is_admin(user_id, context)
    
    commands = ADMIN_COMMANDS_DICT if is_adm else USER_COMMANDS_DICT
    title = "👮‍♂️ <b>Comandos de Admin</b>" if is_adm else "🤖 <b>Comandos de Usuario</b>"
    
    msg = f"{title}\n\n"
    for cmd, desc in commands.items():
        msg += f"<code>{cmd}</code> - {desc}\n"
        
    await update.message.reply_html(msg)

async def reportar_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Envía un reporte al Super Admin sobre el último contenido recibido.
    """
    user = update.effective_user

    # 1. Validaciones
    if not is_service_active(context) and not is_admin(user.id, context):
        return

    if await is_user_banned(user.id, context):
        await update.message.reply_html("🚫 <b>Estás baneado.</b> No puedes enviar reportes.")
        return

    report_text = " ".join(context.args)
    if not report_text:
        await update.message.reply_html("Por favor, describe el problema.\nUso: <code>/reportar [tu mensaje]</code>")
        return

    # 2. Obtener historial reciente de la BD
    history = await UserRepository.get_user_history(user.id, limit=1)
    
    last_content_info = "Ninguno (Sin historial)"
    if history:
        last_entry = history[0]
        # Formatear fecha
        try:
            dt = datetime.datetime.fromisoformat(last_entry['timestamp'])
            date_str = dt.strftime('%d-%b-%Y %H:%M')
        except:
            date_str = "Fecha desconocida"
            
        last_content_info = (
            f"\n   - <b>Título:</b> {html.escape(last_entry.get('title', 'N/A'))}\n"
            f"   - <b>Código:</b> <code>{last_entry.get('code', 'N/A')}</code>\n"
            f"   - <b>Visto:</b> {date_str}"
        )

    # 3. Construir mensaje para el Admin
    user_mention = f"@{user.username}" if user.username else f"<code>{user.id}</code>"
    
    admin_msg = (
        f"🚨 <b>Nuevo Reporte de Usuario</b> 🚨\n\n"
        f"👤 <b>De:</b> {html.escape(user.full_name)} ({user_mention})\n"
        f"🆔 <b>ID:</b> <code>{user.id}</code>\n\n"
        f"📝 <b>Mensaje:</b>\n<pre>{html.escape(report_text)}</pre>\n\n"
        f"🎬 <b>Último Contenido Visto:</b>{last_content_info}"
    )

    try:
        await context.bot.send_message(chat_id=SUPER_ADMIN_ID, text=admin_msg, parse_mode='HTML')
        await update.message.reply_html("✅ <b>Reporte enviado.</b> Gracias por avisarnos, lo revisaremos pronto.")
    except Exception as e:
        logger.error(f"Error enviando reporte de {user.id}: {e}")
        await update.message.reply_text("❌ Hubo un error enviando tu reporte. Intenta más tarde.")

async def catalogo_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Punto de entrada FASE 14: Catálogo interactivo (Modo Netflix).
    """
    user = update.effective_user
    if not is_service_active(context) and not is_admin(user.id, context):
        return

    kb = [
        [InlineKeyboardButton("🍿 Películas", callback_data="cat_type_pelicula")],
        [InlineKeyboardButton("📺 Series", callback_data="cat_type_serie")]
    ]
    await update.message.reply_html(
        "📚 <b>Catálogo de Contenido</b>\n\n¿Qué deseas explorar hoy?",
        reply_markup=InlineKeyboardMarkup(kb)
    )

async def random_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Punto de entrada FASE 15: Selector Aleatorio con soporte de múltiples géneros.
    """
    user = update.effective_user
    if not is_service_active(context) and not is_admin(user.id, context):
        return
        
    config = context.bot_data.get('global_config', {})
    banned_genres = config.get('banned_genres', ['serie', 'pelicula', 'episodiodetv', 'television'])
    
    # 1. ¿El usuario envió parámetros (géneros)?
    if context.args:
        # Unimos todo el texto y lo separamos por espacios o "/"
        raw_input = " ".join(context.args).replace('/', ' ')
        requested_genres = [g.strip().lower().replace('#', '') for g in raw_input.split() if g.strip()]
        
        # Limitar a máximo 3 géneros para no romper el límite de botones de Telegram
        requested_genres = requested_genres[:3]

        # Validamos cada género contra la lista negra
        invalid_genres = [g for g in requested_genres if g in banned_genres]
        
        if invalid_genres:
            invalid_str = ", ".join([f"#{g}" for g in invalid_genres])
            await update.message.reply_html(
                f"🚫 Las categorías <b>{html.escape(invalid_str)}</b> no son válidas o son demasiado generales.\n"
                "Iniciando ruleta normal en su lugar..."
            )
            requested_genres = [] # Reseteamos para que pase al menú normal
            
        if requested_genres:
            # Los géneros están limpios y validados. Construimos el enlace para el botón.
            genres_cb_str = "-".join(requested_genres)
            safe_genres_ui = " ".join([f"#{html.escape(g.capitalize())}" for g in requested_genres])
            
            kb = [
                [InlineKeyboardButton(f"🎬 Películas", callback_data=f"rnd_gen_pelicula_{genres_cb_str}")],
                [InlineKeyboardButton(f"📺 Series", callback_data=f"rnd_gen_serie_{genres_cb_str}")]
            ]
            await update.message.reply_html(
                f"🎯 <b>Buscando contenido que incluya:</b> {safe_genres_ui}\n\n"
                "¿Qué formato prefieres para esta búsqueda combinada?",
                reply_markup=InlineKeyboardMarkup(kb)
            )
            return

    # 2. Comportamiento Clásico (Sin parámetros o con parámetros inválidos)
    kb = [
        [InlineKeyboardButton("🎲 Película Aleatoria", callback_data="rnd_type_pelicula_new")],
        [InlineKeyboardButton("🎲 Serie Aleatoria", callback_data="rnd_type_serie_new")]
    ]
    await update.message.reply_html(
        "🎲 <b>Selector Aleatorio Mágico</b>\n\n"
        "¿No sabes qué ver? Yo elegiré por ti con una probabilidad 100% justa.\n\n"
        "<i>💡 Tip: Puedes filtrar combinando géneros separándolos por espacio o con una diagonal (/).\n"
        "Ej: <code>/random terror</code> o <code>/random terror/gore</code> o <code>/random comedia romance</code></i>\n\n"
        "¿Qué se te antoja hoy?",
        reply_markup=InlineKeyboardMarkup(kb)
    )

async def _send_tutorial(update: Update, context: ContextTypes.DEFAULT_TYPE, platform: str):
    """Lógica genérica para enviar videos tutoriales."""
    key = f'tutorial_video_id_{platform}'
    video_id = context.bot_data.get(key)
    
    if not video_id:
        await update.message.reply_text(f"⚠️ No hay tutorial configurado para {platform.capitalize()}.")
        return

    try:
        await update.message.reply_video(
            video=video_id,
            caption=f"📹 Tutorial para <b>{platform.capitalize()}</b>",
            parse_mode='HTML'
        )
    except Exception as e:
        logger.error(f"Error enviando tutorial {platform}: {e}")
        await update.message.reply_text("❌ Error enviando el video.")

async def tutorial_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Menú de selección de tutoriales."""
    text = (
        "<b>📚 Centro de Tutoriales</b>\n\n"
        "Elige tu dispositivo para aprender a saltar la publicidad:\n\n"
        "📱 <b>Android:</b> /tutorialandroid\n"
        "🍎 <b>iOS (iPhone):</b> /tutorialios\n"
        "💻 <b>PC / Laptop:</b> /tutorialpc"
    )
    await update.message.reply_html(text)

async def tutorialandroid_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _send_tutorial(update, context, 'android')

async def tutorialios_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _send_tutorial(update, context, 'ios')

async def tutorialpc_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _send_tutorial(update, context, 'pc')

async def saldo_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Muestra el saldo de créditos actual (leyendo de BD)."""
    user_id = update.effective_user.id
    
    # Obtener dato fresco
    credits = await UserRepository.get_fresh_credits(user_id)
    
    # Sincronizar memoria por si acaso
    if str(user_id) in context.bot_data.get('users', {}):
        context.bot_data['users'][str(user_id)]['reward_credits'] = credits
    
    if credits < 10:
        # Texto especial promocional si tiene menos de 10 créditos
        text_credits = "crédito disponible" if credits == 1 else "créditos disponibles"
        await update.message.reply_html(
            f"💰 Tienes <b>{credits}</b> {text_credits}, puedes obtener más créditos desde nuestra sección de juegos\n"
            f"https://fcpelis.com/juegos/"
        )
    else:
        # Mensaje estándar para 10 o más créditos
        await update.message.reply_html(f"💰 Tienes <b>{credits}</b> crédito(s) disponibles.")

async def canjear_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Canje manual de códigos de recompensa (vía comando)."""
    user = update.effective_user
    if not context.args:
        await update.message.reply_html("Uso: <code>/canjear [codigo]</code>")
        return

    code = context.args[0].strip()
    reward_codes = context.bot_data.get('reward_codes', {})

    if code not in reward_codes:
        await update.message.reply_text("❌ Código inválido o no existe.")
        return

    code_data = reward_codes[code]

    if user.id in code_data.get('redeemed_by', []):
        await update.message.reply_text("⚠️ Ya canjeaste este código.")
        return

    if len(code_data.get('redeemed_by', [])) >= code_data.get('limit', 0):
        await update.message.reply_text("😔 Este código ya se agotó.")
        return

    # Proceso de canje
    code_data.setdefault('redeemed_by', []).append(user.id)
    
    # Actualización Atómica Simulada
    current_credits = await UserRepository.get_fresh_credits(user.id)
    new_credits = current_credits + 1
    
    await UserRepository.update_user_stats(
        user_id=user.id, name=user.full_name, credits=new_credits, spam_count=0
    )
    await AdminRepository.save_reward_code(code, code_data)
    
    # Sync memoria
    if str(user.id) in context.bot_data.get('users', {}):
        context.bot_data['users'][str(user.id)]['reward_credits'] = new_credits

    # Log a TikTok Channel
    try:
        mexico_tz = pytz.timezone(TIMEZONE_STR)
        now = datetime.datetime.now(mexico_tz).strftime('%d-%b-%Y %I:%M %p')
        remaining = code_data.get('limit', 0) - len(code_data.get('redeemed_by', []))
        
        log_msg = (
            f"🎁 <b>Canje Manual</b> 🎁\n"
            f"👤 {html.escape(user.full_name)}\n"
            f"🏷️ <code>{html.escape(code)}</code>\n"
            f"🔄 Quedan: {remaining}\n"
            f"📅 {now}"
        )
        await context.bot.send_message(chat_id=TIKTOK_LOG_CHANNEL_ID, text=log_msg, parse_mode='HTML')
    except: pass

    await update.message.reply_html(
        f"🎉 <b>¡Código canjeado con éxito!</b> 🎉\n\n"
        f"Has ganado 1 crédito. Total: <b>{new_credits}</b>.\n"
        f"Busca más códigos en nuestro TikTok: <a href='https://www.tiktok.com/@fcpelislatam'>@fcpelislatam</a>"
    )

# ==========================================
# FASE 11: HELPDESK / SOPORTE EN VIVO
# ==========================================

async def soporte_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Permite al usuario solicitar atención de un administrador en vivo."""
    user = update.effective_user
    
    if not is_service_active(context) and not is_admin(user.id, context):
        return
        
    if await is_user_banned(user.id, context):
        await update.message.reply_html("🚫 <b>Estás baneado.</b> No puedes solicitar soporte.")
        return

    # 1. VERIFICACIÓN DE HORARIO (10 AM a 10 PM CDMX)
    tz = pytz.timezone(TIMEZONE_STR)
    now = datetime.datetime.now(tz)
    
    if not (10 <= now.hour < 22):
        # Calcular cuánto falta para las 10 AM del siguiente día hábil
        if now.hour >= 22:
            next_open = (now + datetime.timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
        else:
            next_open = now.replace(hour=10, minute=0, second=0, microsecond=0)
            
        diff = next_open - now
        hours, remainder = divmod(diff.seconds, 3600)
        minutes, _ = divmod(remainder, 60)
        
        await update.message.reply_html(
            f"🌙 <b>Soporte Fuera de Horario</b>\n\n"
            f"Nuestro horario de atención humana es de <b>10:00 AM a 10:00 PM (Hora CDMX)</b>.\n"
            f"🕒 Estaremos de vuelta en aproximadamente <b>{hours} horas y {minutes} minutos</b>.\n\n"
            f"Por favor, intenta de nuevo más tarde."
        )
        return

    # 2. VERIFICAR SI YA ESTÁ EN UN CHAT O EN COLA
    active_chats = context.bot_data.setdefault('active_support_chats', {})
    if user.id in active_chats:
        await update.message.reply_text("⚠️ Ya estás en una conversación activa con un administrador.")
        return
        
    pending_requests = context.bot_data.setdefault('pending_support_requests', set())
    if user.id in pending_requests:
        await update.message.reply_text("⏳ Tu solicitud ya fue enviada a los administradores. Por favor espera a que alguien se conecte.")
        return

    # 3. EXTRAER MOTIVO Y AÑADIR A LA COLA
    reason = " ".join(context.args) if context.args else "Sin motivo especificado (Ayuda General)"
    pending_requests.add(user.id)
    
    # 4. NOTIFICAR A ABSOLUTAMENTE TODOS LOS ADMINISTRADORES
    admins_dict = context.bot_data.get('admins', {})
    admin_ids = list(admins_dict.keys())
    
    # Asegurarnos de que el SUPER_ADMIN_ID también lo reciba aunque no esté en la BD
    if str(SUPER_ADMIN_ID) not in admin_ids and int(SUPER_ADMIN_ID) not in admin_ids:
        admin_ids.append(SUPER_ADMIN_ID)

    keyboard = [[InlineKeyboardButton("💬 Unirse al Chat", callback_data=f"support_accept_{user.id}")]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    msg_text = (
        f"🆘 <b>NUEVA SOLICITUD DE SOPORTE</b> 🆘\n\n"
        f"👤 <b>Usuario:</b> {html.escape(user.full_name)} (<code>{user.id}</code>)\n"
        f"📝 <b>Motivo:</b> {html.escape(reason)}\n\n"
        f"<i>El primer admin en dar clic al botón será enlazado en un chat privado con el usuario.</i>"
    )
    
    notified_count = 0
    for adm_id in admin_ids:
        try:
            await context.bot.send_message(
                chat_id=adm_id,
                text=msg_text,
                reply_markup=reply_markup,
                parse_mode='HTML'
            )
            notified_count += 1
        except Exception as e:
            logger.warning(f"No se pudo notificar soporte al admin {adm_id}: {e}")
            
    # 5. RESPUESTA AL USUARIO
    if notified_count > 0:
        await update.message.reply_html(
            "✅ <b>Solicitud de Soporte enviada.</b>\n\n"
            "Un administrador ha sido notificado y se unirá a este chat pronto.\n"
            "<i>Por favor, ten paciencia y no envíes spam de mensajes mientras esperas.</i>"
        )
    else:
        pending_requests.remove(user.id)
        await update.message.reply_text("❌ No hay administradores disponibles en este momento para recibir la notificación. Intenta más tarde.")

# ==========================================
# FASE 13: SUSCRIPCIONES Y VENTAS VIP
# ==========================================

async def suscripcion_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Consulta el estatus VIP o lanza el embudo de ventas."""
    user = update.effective_user
    whitelist = context.bot_data.get('share_whitelist', {})
    user_entry = whitelist.get(user.id)
    
    mexico_tz = pytz.timezone(TIMEZONE_STR)
    now = datetime.datetime.now(mexico_tz)
    
    is_active = False
    is_permanent = False
    expires_dt = None
    
    if user_entry:
        expires_at_str = user_entry.get('expires_at')
        if not expires_at_str or expires_at_str == 'never':
            is_active = True
            is_permanent = True
        else:
            try:
                expires_dt = datetime.datetime.fromisoformat(expires_at_str)
                if expires_dt.tzinfo is None:
                    expires_dt = pytz.utc.localize(expires_dt)
                expires_dt = expires_dt.astimezone(mexico_tz)
                
                if now < expires_dt:
                    is_active = True
            except Exception as e:
                logger.error(f"Error parseando fecha suscripcion para {user.id}: {e}")
    
    if is_active:
        if is_permanent:
            msg = "👑 <b>Estado:</b> VIP Activo.\n⏳ <b>Tiempo restante:</b> Ilimitado (Suscripción Permanente) ♾️."
        else:
            diff = expires_dt - now
            days = diff.days
            hours = diff.seconds // 3600
            date_formatted = format_datetime_in_spanish(expires_dt)
            msg = (
                f"👑 <b>Estado:</b> VIP Activo.\n"
                f"⏳ <b>Tiempo restante:</b> {days} días y {hours} horas.\n"
                f"📅 <b>Tu suscripción termina el:</b> {date_formatted}."
            )
        await update.message.reply_html(msg)
    else:
        # Modo Ventas
        
        # --- MEJORA UX: Ocultar texto triste si viene de la IA/Búsqueda ---
        if not context.user_data.get('hide_vip_status'):
            msg = "😔 <b>Estado:</b> Inactivo. No cuentas con una suscripción VIP en este momento.\n\n"
            await update.message.reply_html(msg)
        
        # 1. Enviar Publicidad Guardada
        ad = context.bot_data.get('advertisement')
        if ad and ad.get('media'):
            try:
                media_group = []
                text = ad.get('caption', "")
                for i, fid in enumerate(ad['media']):
                    if i == 0: 
                        media_group.append(InputMediaPhoto(fid, caption=text, parse_mode='HTML'))
                    else: 
                        media_group.append(InputMediaPhoto(fid))
                await context.bot.send_media_group(update.effective_chat.id, media_group)
            except Exception as e:
                logger.error(f"Error enviando publicidad en suscripcion a {user.id}: {e}")
        
        # 2. Enviar Botón Call-To-Action
        kb = [[InlineKeyboardButton("💬 Contratar Premium", callback_data="buy_premium_req")]]
        await update.message.reply_html(
            "¿Deseas disfrutar de los beneficios sin publicidad y con reenvío libre?",
            reply_markup=InlineKeyboardMarkup(kb)
        )

async def premium_contact_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Procesa el clic en 'Contratar Premium' y abre un ticket de soporte pre-llenado."""
    query = update.callback_query
    user = query.from_user
    await query.answer()

    # 1. VERIFICACIÓN DE HORARIO
    tz = pytz.timezone(TIMEZONE_STR)
    now = datetime.datetime.now(tz)
    
    if not (10 <= now.hour < 22):
        if now.hour >= 22:
            next_open = (now + datetime.timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
        else:
            next_open = now.replace(hour=10, minute=0, second=0, microsecond=0)
            
        diff = next_open - now
        hours, remainder = divmod(diff.seconds, 3600)
        minutes, _ = divmod(remainder, 60)
        
        await query.message.reply_html(
            f"🌙 <b>Soporte Fuera de Horario</b>\n\n"
            f"Nuestro horario de atención humana es de <b>10:00 AM a 10:00 PM (Hora CDMX)</b>.\n"
            f"🕒 Estaremos de vuelta en aproximadamente <b>{hours} horas y {minutes} minutos</b>.\n\n"
            f"Por favor, intenta de nuevo más tarde."
        )
        return

    # 2. VERIFICAR COLA
    active_chats = context.bot_data.setdefault('active_support_chats', {})
    if user.id in active_chats:
        await query.message.reply_text("⚠️ Ya estás en una conversación activa con un administrador.")
        return
        
    pending_requests = context.bot_data.setdefault('pending_support_requests', set())
    if user.id in pending_requests:
        await query.message.reply_text("⏳ Tu solicitud ya fue enviada. Por favor espera a que un agente se conecte.")
        return

    # 3. CREAR TICKET PRE-LLENADO
    reason = "Usuario solicita contratar premium"
    pending_requests.add(user.id)
    
    admins_dict = context.bot_data.get('admins', {})
    admin_ids = list(admins_dict.keys())
    
    if str(SUPER_ADMIN_ID) not in admin_ids and int(SUPER_ADMIN_ID) not in admin_ids:
        admin_ids.append(SUPER_ADMIN_ID)

    keyboard = [[InlineKeyboardButton("💬 Unirse al Chat", callback_data=f"support_accept_{user.id}")]]
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    msg_text = (
        f"💎 <b>NUEVA SOLICITUD DE COMPRA PREMIUM</b> 💎\n\n"
        f"👤 <b>Usuario:</b> {html.escape(user.full_name)} (<code>{user.id}</code>)\n"
        f"📝 <b>Motivo:</b> {html.escape(reason)}\n\n"
        f"<i>El primer admin en dar clic al botón será enlazado en un chat privado para cerrar la venta.</i>"
    )
    
    notified_count = 0
    for adm_id in admin_ids:
        try:
            await context.bot.send_message(chat_id=adm_id, text=msg_text, reply_markup=reply_markup, parse_mode='HTML')
            notified_count += 1
        except Exception as e:
            logger.warning(f"No se pudo notificar compra premium al admin {adm_id}: {e}")
            
    # 4. RESPUESTA DE VENTAS AL USUARIO
    if notified_count > 0:
        await query.edit_message_text(
            "✅ <b>Solicitud enviada.</b>\n\n"
            "Un agente de soporte te atenderá en breve para darte información de nuestro servicio premium.",
            parse_mode='HTML'
        )
    else:
        pending_requests.remove(user.id)
        await query.edit_message_text("❌ No hay agentes disponibles en este momento. Intenta más tarde.")