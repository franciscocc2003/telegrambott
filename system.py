import logging
import html
import io
import datetime
import pytz
import re
import asyncio
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto
from telegram.ext import ContextTypes, ConversationHandler
from telegram.error import TelegramError

from config.settings import (
    MAIN_CHANNEL_ID,
    SUPER_ADMIN_ID,
    PETITIONS_CHANNEL_ID,
    BROADCAST_CHANNEL_IDS,
    TIMEZONE_STR,
    MAIN_GROUP_ID # Necesario para fijar el mensaje en el grupo
)
from config.constants import (
    AWAITING_WELCOME_MESSAGE,
    AWAITING_AD_PHOTOS,
    AWAITING_AD_TEXT,
    SYSTEM_PAUSED_MESSAGE,
    SYSTEM_RESUMED_MESSAGE
)
from database.repositories.admin_repo import AdminRepository
from database.repositories.stats_repo import StatsRepository
from database.repositories.user_repo import UserRepository
from database.repositories.content_repo import ContentRepository 
from utils.helpers import strip_html_tags, format_datetime_in_spanish
from handlers.user.start import is_admin, is_super_admin, is_whitelisted, start_command

from handlers.jobs.periodic_tasks import process_weekend_queue

logger = logging.getLogger(__name__)

# --- FUNCIONES DE FORMATEO INTELIGENTE DE BOLETÍN ---

def format_title_for_bulletin(raw_title: str, caption: str) -> str:
    clean_title = re.sub(r'\s*\([^)]*\)', '', raw_title).strip()
    year = None
    if caption:
        year_match = re.search(r'Año:\s*(\d{4})', caption, re.IGNORECASE)
        if year_match:
            year = year_match.group(1)

    if year and clean_title: return f"{clean_title} ({year})"
    elif clean_title: return clean_title
    return raw_title

def format_languages_for_bulletin(lang_set: set) -> str:
    langs_str = " ".join(lang_set).lower()
    has_sub = "subt" in langs_str or "vose" in langs_str
    has_latino = "latino" in langs_str
    has_castellano = "castellano" in langs_str or "españa" in langs_str
    
    formatted = []
    if has_sub: formatted.append("Idioma Original Subtitulada")
    if has_latino:
        if has_sub or has_castellano: formatted.append("Doblaje Español Latino")
        else: formatted.append("Español Latino")
    if has_castellano:
        if has_sub or has_latino: formatted.append("Doblaje Castellano")
        else: formatted.append("Español Castellano")
        
    if not formatted: return ", ".join(sorted(lang_set))
    return ", ".join(formatted)


# --- FUNCIÓN MOVIDA AQUÍ PARA EVITAR ERROR DE IMPORTACIÓN ---
async def send_donation_message(context: ContextTypes.DEFAULT_TYPE, user_id: int):
    donation_data = context.bot_data.get('donation_message')
    can_share = is_super_admin(user_id, context) or await is_whitelisted(user_id, context)

    if not donation_data or 'chat_id' not in donation_data or 'message_id' not in donation_data:
        return

    try:
        await context.bot.forward_message(chat_id=user_id, from_chat_id=donation_data['chat_id'], message_id=donation_data['message_id'], protect_content=not can_share)
    except Exception as e:
        logger.error(f"Error enviando donación a {user_id}: {e}")
        try: await context.bot.send_message(SUPER_ADMIN_ID, f"⚠️ Error enviando donación a {user_id}: {e}")
        except: pass

# --- ESTADO Y CONTROL DEL BOT (PAUSE/RESUME PETICIONES) ---

async def status_bot(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id, context): return
    is_paused = await AdminRepository.is_system_paused()
    sending_paused = context.bot_data.get('sending_paused', False)
    queue_count = len(context.bot_data.get('upload_queue', []))
    global_free = context.bot_data.get('global_forwarding_free', False)
    queued = await AdminRepository.get_queued_petitions()
    
    # --- MEJORA: Obtenemos los límites freemium para mostrarlos en el estado ---
    limits = await AdminRepository.get_freemium_limits()
    peli_limit = "Ilimitado ♾️" if limits['pelicula'] < 0 else limits['pelicula']
    serie_limit = "Ilimitado ♾️" if limits['serie'] < 0 else limits['serie']
    
    status_text = (f"<b>🤖 Estado del Bot 🤖</b>\n\n"
                   f"<b>Peticiones:</b> {'🔴 EN PAUSA (Fin de Semana/Manual)' if is_paused else '🟢 ACTIVAS'}\n"
                   f"<b>En cola (Fin de Semana):</b> {len(queued)}\n"
                   f"<b>Envíos:</b> {'🔴 EN PAUSA' if sending_paused else '🟢 ACTIVOS'}\n"
                   f"<b>Cola de Carga:</b> {queue_count} items\n"
                   f"<b>Modo Liberado:</b> {'🟢 ACTIVADO (Todos comparten)' if global_free else '🔴 DESACTIVADO (Solo VIPs)'}\n\n"
                   f"🆓 <b>Límites Gratis de Hoy:</b>\n"
                   f"🎬 Películas: <b>{peli_limit}</b>\n"
                   f"📺 Series: <b>{serie_limit}</b>")
    await update.message.reply_html(status_text)

async def pause_bot(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    await AdminRepository.set_system_paused(True)
    context.bot_data['is_paused'] = True 
    await update.message.reply_text("🔴 Sistema de peticiones pausado correctamente.")
    try:
        sent_msg = await context.bot.send_message(chat_id=MAIN_GROUP_ID, text=SYSTEM_PAUSED_MESSAGE, parse_mode='HTML')
        await sent_msg.pin(disable_notification=False)
    except Exception as e: await update.message.reply_text(f"⚠️ Pausado en BD pero error enviando al grupo: {e}")

async def resume_bot(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    await AdminRepository.set_system_paused(False)
    context.bot_data['is_paused'] = False
    await update.message.reply_text("🟢 Sistema de peticiones reanudado. Procesando cola...")
    try:
        sent_msg = await context.bot.send_message(chat_id=MAIN_GROUP_ID, text=SYSTEM_RESUMED_MESSAGE, parse_mode='HTML')
        await sent_msg.pin(disable_notification=False)
    except Exception as e: await update.message.reply_text(f"⚠️ Reanudado en BD pero error enviando al grupo: {e}")
    context.application.create_task(process_weekend_queue(context))

async def pausar_envios_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    context.bot_data['sending_paused'] = True
    await update.message.reply_html("🔴 Envíos de contenido pausados.")
    try: await context.bot.send_message(MAIN_CHANNEL_ID, "🚧 <b>Pausa por Mantenimiento</b> 🚧\n\nLos envíos de contenido están pausados temporalmente.", parse_mode='HTML')
    except: pass

async def process_pending_deliveries(app):
    logger.info("Iniciando procesamiento de cola de pendientes...")
    pending_items = await UserRepository.get_all_pending_deliveries()
    if not pending_items: return

    for item in pending_items:
        user_id = item['user_id']
        code = item['content_code']
        delivery_id = item['id']
        try:
            fake_context = ContextTypes.DEFAULT_TYPE(application=app, chat_id=user_id, user_id=user_id)
            fake_context.args = [code] 
            from telegram import Message, Chat, User
            fake_user = User(id=user_id, first_name="Usuario", is_bot=False)
            fake_chat = Chat(id=user_id, type="private")
            fake_message = Message(message_id=0, date=datetime.datetime.now(), chat=fake_chat, from_user=fake_user, text=f"/start {code}")
            fake_user.set_bot(app.bot)
            fake_chat.set_bot(app.bot)
            fake_message.set_bot(app.bot)
            fake_update = Update(update_id=0, message=fake_message)
            from handlers.user.start import _send_actual_content
            await _send_actual_content(fake_update, fake_context, code, force_resend=True)
            await UserRepository.delete_pending_delivery(delivery_id)
            await asyncio.sleep(2) 
        except Exception as e: logger.error(f"Error procesando pendiente {delivery_id}: {e}")

async def reanudar_envios_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    context.bot_data['sending_paused'] = False
    await update.message.reply_html("🟢 Envíos reanudados. Procesando cola de pendientes...")
    try: await context.bot.send_message(MAIN_CHANNEL_ID, "✅ <b>Servicio Restaurado</b>\n\nYa pueden solicitar contenido nuevamente. Si tenías un envío pendiente, te llegará en breve.", parse_mode='HTML')
    except: pass
    context.application.create_task(process_pending_deliveries(context.application))

async def finalizarservicio_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    context.bot_data['service_manually_stopped'] = True
    await update.message.reply_html("⚫️ <b>SERVICIO DETENIDO TOTALMENTE</b>")
    try: await context.bot.send_message(MAIN_CHANNEL_ID, "⚫️ El servicio ha finalizado.", parse_mode='HTML')
    except: pass

async def reactivarservicio_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    context.bot_data['service_manually_stopped'] = False
    await update.message.reply_html("🟢 Servicio Global Reactivado.")

async def liberar_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    context.bot_data['global_forwarding_free'] = True
    context.application.create_task(AdminRepository.save_config('global_forwarding_free', True))
    await update.message.reply_html("🔓 <b>Modo Liberado ACTIVADO</b>.\nNotificando y anclando en todos los canales...")
    msg_text = "🎉 <b>¡Contenido Liberado Activo!</b> 🎉\n\nMientras este modo esté activo, todos los usuarios pueden compartir y reenviar libremente nuestro contenido con sus amigos y familiares.\n\n¡Aprovecha y comparte tus películas y series favoritas!"
    for cid in BROADCAST_CHANNEL_IDS:
        try:
            sent_msg = await context.bot.send_message(chat_id=cid, text=msg_text, parse_mode='HTML')
            await sent_msg.pin(disable_notification=False)
        except Exception as e: logger.error(f"Error enviando aviso de liberación a {cid}: {e}")
    await update.message.reply_text("✅ Operación completada.")

async def bloquear_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    context.bot_data['global_forwarding_free'] = False
    context.application.create_task(AdminRepository.save_config('global_forwarding_free', False))
    await update.message.reply_html("🔒 <b>Modo Liberado DESACTIVADO</b>.\nNotificando y anclando en todos los canales...")
    msg_text = "🔒 <b>Contenido Bloqueado</b> 🔒\n\nEl modo de reenvío libre ha finalizado. Ahora solo los usuarios Premium pueden compartir el contenido.\n\n💎 Suscríbete para no ver acortadores, poder reenviar películas a quien quieras y apoyar al canal."
    for cid in BROADCAST_CHANNEL_IDS:
        try:
            sent_msg = await context.bot.send_message(chat_id=cid, text=msg_text, parse_mode='HTML')
            await sent_msg.pin(disable_notification=False)
        except Exception as e: logger.error(f"Error enviando aviso de bloqueo a {cid}: {e}")
    await update.message.reply_text("✅ Operación completada.")

# --- FASE 5: SIMULACIÓN MANUAL DE BOLETÍN DIARIO ---

async def testboletin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Simula el boletín diario. Acepta argumentos: /simularboletin [hoy|ayer|YYYY-MM-DD]"""
    if not is_super_admin(update.effective_user.id, context): return
    
    tz = pytz.timezone(TIMEZONE_STR)
    target_date = datetime.datetime.now(tz).date()
    
    if context.args:
        arg = context.args[0].lower()
        if arg == 'ayer':
            target_date -= datetime.timedelta(days=1)
        elif arg == 'hoy':
            pass
        else:
            try: target_date = datetime.datetime.strptime(arg, '%Y-%m-%d').date()
            except ValueError:
                await update.message.reply_text("⚠️ Formato de fecha no válido. Usa: /simularboletin [hoy|ayer|YYYY-MM-DD]")
                return

    await update.message.reply_text(f"⏳ Generando simulación del boletín para la fecha: {target_date}...")
    
    try:
        activity = await ContentRepository.get_activity_by_date(TIMEZONE_STR, target_date)
        
        if not activity:
            await update.message.reply_text(f"ℹ️ No hubo actividad el {target_date} para generar el boletín.")
            return

        new_movies, upd_movies = {}, {}
        new_series, upd_series = {}, {}
        
        for item in activity:
            raw_title = item['title']
            caption = item.get('poster_caption', '') # <-- Leemos el caption
            lang = item['language'] or "No especificado"
            c_type = item['type']
            is_new = item.get('is_new', False)
            
            p_title = format_title_for_bulletin(raw_title, caption)
            
            if c_type == 'pelicula': target_dict = new_movies if is_new else upd_movies
            else: target_dict = new_series if is_new else upd_series
                
            if p_title not in target_dict: target_dict[p_title] = set()
            target_dict[p_title].add(lang)
                
        date_str_formatted = target_date.strftime("%d/%m/%Y")
        full_msg = f"📅 <b>¡Resumen de Actualizaciones! ({date_str_formatted})</b> 📅\n\n"
        full_msg += "<i>Esto es lo que hemos añadido o actualizado:</i>\n\n"
        
        if new_movies:
            full_msg += "🌟 <b>PELÍCULAS RECIÉN AÑADIDAS:</b>\n"
            for t, langs in sorted(new_movies.items()):
                full_msg += f"▪️ {html.escape(t)} (🗣 {format_languages_for_bulletin(langs)})\n"
            full_msg += "\n"
            
        if upd_movies:
            full_msg += "🔄 <b>PELÍCULAS ACTUALIZADAS:</b>\n"
            for t, langs in sorted(upd_movies.items()):
                full_msg += f"▪️ {html.escape(t)} (🗣 {format_languages_for_bulletin(langs)})\n"
            full_msg += "\n"
            
        if new_series:
            full_msg += "🌟 <b>SERIES RECIÉN AGREGADAS:</b>\n"
            for t, langs in sorted(new_series.items()):
                full_msg += f"▪️ {html.escape(t)} (🗣 {format_languages_for_bulletin(langs)})\n"
            full_msg += "\n"
            
        if upd_series:
            full_msg += "🔄 <b>SERIES ACTUALIZADAS:</b>\n"
            for t, langs in sorted(upd_series.items()):
                full_msg += f"▪️ {html.escape(t)} (🗣 {format_languages_for_bulletin(langs)})\n"
            full_msg += "\n"
            
        full_msg += "➖➖➖➖➖➖➖➖➖➖\n"
        full_msg += "💎 <b>¿Cansado de los acortadores y la publicidad?</b> 💎\n\n"
        full_msg += "Adquiere tu <b>Pase VIP Mensual</b> y disfruta de:\n"
        full_msg += "🔓 Enlaces directos sin acortadores.\n"
        full_msg += "🚀 Descargas más rápidas y poder reenviar libremente.\n"
        full_msg += "⭐ <b>Compra a la carta:</b> Series por $20 MXN y Novelas por $50 MXN (directas a tu chat privado).\n\n"
        full_msg += f"👉 <i>Para más información o para adquirir un servicio, ponte en contacto con los administradores en el grupo. ¡Gracias por tu apoyo!</i>\n"

        chunks = []
        current_chunk = ""
        for line in full_msg.split('\n'):
            if len(current_chunk) + len(line) + 1 > 4000:
                chunks.append(current_chunk)
                current_chunk = line + "\n"
            else: current_chunk += line + "\n"
                
        if current_chunk.strip(): chunks.append(current_chunk)

        context.user_data['bulletin_chunks'] = chunks

        keyboard = [
            [InlineKeyboardButton("✅ Sí, enviar a todos los canales", callback_data="send_bulletin_yes")],
            [InlineKeyboardButton("❌ No, cancelar", callback_data="send_bulletin_no")]
        ]
        
        for i, chunk in enumerate(chunks):
            if i == len(chunks) - 1: await update.message.reply_html(chunk, reply_markup=InlineKeyboardMarkup(keyboard))
            else: await update.message.reply_html(chunk)
        
    except Exception as e:
        logger.error(f"Error generando simulación de boletín: {e}")
        await update.message.reply_text(f"❌ Error interno: {e}")

async def testboletin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_super_admin(query.from_user.id, context): return
    await query.answer()
    
    chunks = context.user_data.get('bulletin_chunks', [])
    
    if query.data == "send_bulletin_yes":
        if not chunks:
            await query.edit_message_text("❌ Error: No se encontró el contenido del boletín en la memoria.")
            return
        try:
            await query.edit_message_reply_markup(reply_markup=None)
            success_count = 0
            for cid in BROADCAST_CHANNEL_IDS:
                try:
                    last_sent_msg = None
                    for chunk in chunks:
                        last_sent_msg = await context.bot.send_message(chat_id=cid, text=chunk, parse_mode='HTML')
                        await asyncio.sleep(1)
                    if last_sent_msg: await last_sent_msg.pin(disable_notification=False)
                    success_count += 1
                except Exception as e: logger.error(f"Error enviando boletín al canal {cid}: {e}")
            await context.bot.send_message(query.message.chat_id, f"✅ <b>¡Boletín enviado por partes y fijado exitosamente en {success_count} canales!</b>", parse_mode='HTML')
        except Exception as e: await context.bot.send_message(query.message.chat_id, f"❌ Error global procesando el boletín: {e}")
    else: await query.edit_message_text("❌ <b>Envío cancelado.</b> El boletín no se publicó.", parse_mode='HTML')
    context.user_data.pop('bulletin_chunks', None)


# --- REPORTES Y ESTADÍSTICAS ---

async def generate_daily_report_text(context: ContextTypes.DEFAULT_TYPE, date_str: str) -> str:
    report_data = await StatsRepository.get_daily_report(date_str)
    if not report_data or (not report_data.get('sent_content') and not report_data.get('active_users')): return f"📊 <b>Reporte {date_str}:</b> Sin actividad registrada."
    sent_list = sorted(list(report_data.get('sent_content', [])))
    active_users = sorted(list(report_data.get('active_users', [])))
    views = report_data.get('shortener_views', 0)
    header = f"📊 <b>Reporte {date_str}</b>\n\n"
    stats = f"🔗 <b>Acortadores:</b> {views}\n👥 <b>Usuarios Activos:</b> {len(active_users)}\n\n"
    content_sec = "🎬 <b>Enviado:</b>\n" + ("\n".join([f"• {html.escape(t)}" for t in sent_list]) if sent_list else "Nada")
    return header + stats + content_sec

async def revisar_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    mexico_tz = pytz.timezone(TIMEZONE_STR)
    today = datetime.datetime.now(mexico_tz).strftime('%Y-%m-%d')
    text = await generate_daily_report_text(context, today)
    if len(text) > 4000:
        f = io.BytesIO(strip_html_tags(text).encode('utf-8'))
        f.name = f"reporte_{today}.txt"
        await update.message.reply_document(f, caption="Reporte diario.")
    else: await update.message.reply_html(text)

async def acortadores_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    total = await StatsRepository.get_total_shortener_views()
    current_mem = context.bot_data.get('total_shortener_views', 0)
    await update.message.reply_html(f"🔗 <b>Total Histórico:</b> {current_mem}")

async def estadisticas_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Muestra de forma bonita el histórico de acortadores y vistas."""
    if not is_super_admin(update.effective_user.id, context): return
    
    # Obtener la información en tiempo real desde la BD
    config = await AdminRepository.get_all_config()
    stats = config.get('global_stats', {})
    
    v_vip = stats.get('vistas_vip', 0)
    v_admin = stats.get('vistas_admin', 0)
    v_normales = stats.get('vistas_normales', 0)
    a_ver = stats.get('acortadores_ver', 0)
    a_compartir = stats.get('acortadores_compartir', 0)
    
    total_vistas = v_vip + v_admin + v_normales
    total_acortadores = a_ver + a_compartir
    
    msg = (
        "📊 <b>ESTADÍSTICAS GLOBALES DE NEGOCIO</b> 📊\n\n"
        f"👁‍🗨 <b>Vistas Totales Entregadas:</b> {total_vistas}\n"
        f" ├ 💎 Usuarios VIP (Libres): <b>{v_vip}</b>\n"
        f" ├ 🛡 Administradores: <b>{v_admin}</b>\n"
        f" └ 🔗 Usuarios Gratis: <b>{v_normales}</b>\n\n"
        f"🔗 <b>Acortadores Generados:</b> {total_acortadores}\n"
        f" ├ 👁 Para VER contenido: <b>{a_ver}</b>\n"
        f" └ ♻️ Para DESBLOQUEAR reenvío: <b>{a_compartir}</b>"
    )
    
    await update.message.reply_html(msg)

async def set_contador_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    try:
        val = int(context.args[0])
        context.bot_data['total_shortener_views'] = val
        context.application.create_task(AdminRepository.save_config('total_shortener_views', val))
        await update.message.reply_text(f"✅ Contador ajustado a {val}.")
    except: await update.message.reply_text("Uso: /setcontador <número>")

# --- CONFIGURACIÓN DE MENSAJES Y LISTA NEGRA ---

async def omitir_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Añade o quita géneros de la lista negra del comando /random."""
    if not is_admin(update.effective_user.id, context): return
    
    config = context.bot_data.setdefault('global_config', {})
    banned_genres = config.get('banned_genres', ['serie', 'pelicula', 'episodiodetv', 'television'])
    
    if not context.args:
        banned_str = ", ".join([f"#{g}" for g in banned_genres])
        await update.message.reply_html(
            f"Uso: <code>/omitir [palabra]</code>\n\n"
            f"🚫 <b>Categorías omitidas actualmente:</b>\n{html.escape(banned_str)}\n\n"
            f"<i>Si escribes una palabra que ya está en la lista, se eliminará (desbloqueará).</i>"
        )
        return

    word = context.args[0].lower().replace('#', '').strip()
    
    if word in banned_genres:
        banned_genres.remove(word)
        action = "ELIMINADA DE"
    else:
        banned_genres.append(word)
        action = "AÑADIDA A"

    config['banned_genres'] = banned_genres
    context.application.create_task(AdminRepository.save_config('global_config', config))
    
    await update.message.reply_html(f"✅ La categoría <b>#{html.escape(word)}</b> fue <b>{action}</b> la lista negra de /random.")


async def bienvenida_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id, context): return
    msg = context.bot_data.get('welcome_message', "No configurado.")
    try:
        await context.bot.send_message(MAIN_CHANNEL_ID, msg, parse_mode='HTML')
        await update.message.reply_text("✅ Enviado.")
    except Exception as e: await update.message.reply_text(f"Error: {e}")

async def ver_bienvenida_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id, context): return
    msg = context.bot_data.get('welcome_message', "No configurado.")
    await update.message.reply_html(f"<b>Mensaje Actual:</b>\n\n{msg}")

async def ebienvenida_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_super_admin(update.effective_user.id, context): return ConversationHandler.END
    context.user_data['editing_welcome'] = True
    await update.message.reply_text("Envía el nuevo mensaje de bienvenida (HTML soportado).")
    return AWAITING_WELCOME_MESSAGE

async def ebienvenida_receive(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    # FASE 11: CAMBIO DE text_html A text CRUDO PARA PERMITIR ETIQUETAS A MANO
    text = update.message.text
    context.bot_data['welcome_message'] = text
    context.application.create_task(AdminRepository.save_config('welcome_message', text))
    context.user_data.pop('editing_welcome', None)
    await update.message.reply_text("✅ Guardado.")
    return ConversationHandler.END

async def set_donation_message_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    reply = update.message.reply_to_message
    if not reply:
        await update.message.reply_text("Responde al mensaje que quieres usar.")
        return
    data = {'chat_id': reply.chat.id, 'message_id': reply.message_id}
    context.bot_data['donation_message'] = data
    context.application.create_task(AdminRepository.save_config('donation_message', data))
    await update.message.reply_text("✅ Actualizado. Vista previa:")
    try: await send_donation_message(context, update.effective_user.id)
    except: pass

async def donacion_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await set_donation_message_command(update, context)

# --- CONFIGURACIÓN DE PUBLICIDAD ---

async def epublicidad_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_admin(update.effective_user.id, context): return ConversationHandler.END
    context.user_data['ad_photos'] = []
    await update.message.reply_html("Envía hasta 7 fotos para el anuncio. Usa /listo al terminar.")
    return AWAITING_AD_PHOTOS

async def epublicidad_receive_photos(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    photos = context.user_data.get('ad_photos', [])
    if len(photos) >= 7:
        await update.message.reply_text("Límite alcanzado. Usa /listo.")
        return AWAITING_AD_PHOTOS
    if update.message.photo:
        photos.append(update.message.photo[-1].file_id)
        await update.message.reply_text(f"Foto {len(photos)} añadida.")
    return AWAITING_AD_PHOTOS

async def epublicidad_photos_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not context.user_data.get('ad_photos'):
        await update.message.reply_text("Envía al menos una foto.")
        return AWAITING_AD_PHOTOS
    await update.message.reply_text("Ahora envía el texto del anuncio.")
    return AWAITING_AD_TEXT

async def epublicidad_receive_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    photos = context.user_data.pop('ad_photos', [])
    # FASE 11: CAMBIO DE text_html A text CRUDO PARA PERMITIR ETIQUETAS A MANO
    text = update.message.text
    ad_data = {'media': photos, 'caption': text}
    context.bot_data['advertisement'] = ad_data
    context.application.create_task(AdminRepository.save_config('advertisement', ad_data))
    await update.message.reply_text("✅ Publicidad configurada. Vista previa:")
    try:
        media = []
        for i, fid in enumerate(photos):
            if i == 0: media.append(InputMediaPhoto(fid, caption=text, parse_mode='HTML'))
            else: media.append(InputMediaPhoto(fid))
        await context.bot.send_media_group(update.effective_chat.id, media)
    except Exception as e: await update.message.reply_text(f"Error vista previa: {e}")
    return ConversationHandler.END

# --- GESTIÓN DE PETICIONES ---

async def limpiarpeticiones_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    context.bot_data.get('pending_petitions', {}).clear()
    context.bot_data.get('petition_map', {}).clear()
    context.application.create_task(AdminRepository.clear_all_petitions())
    await update.message.reply_text("✅ Todas las peticiones borradas.")
    try: await context.bot.send_message(MAIN_CHANNEL_ID, "🧹 <b>Limpieza de Peticiones.</b>\n\nPueden volver a pedir su contenido.", parse_mode='HTML')
    except: pass

async def verpeticiones_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    pending = context.bot_data.get('pending_petitions', {})
    if not pending:
        await update.message.reply_text("✅ No hay peticiones.")
        return
    lines = []
    for i, (k, d) in enumerate(pending.items()):
        lines.append(f"{i+1}. {d.get('user_name')} ({d.get('user_id')}): {d.get('text')}")
    text = "\n".join(lines)
    if len(text) > 4000:
        f = io.BytesIO(text.encode('utf-8'))
        f.name = "peticiones.txt"
        await update.message.reply_document(f)
    else: await update.message.reply_text(text)

async def limitepeticiones_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    try:
        val = int(context.args[0])
        context.bot_data['daily_petition_limit'] = val
        context.application.create_task(AdminRepository.save_config('daily_petition_limit', val))
        await update.message.reply_text(f"✅ Límite diario: {val}")
    except: await update.message.reply_text("Uso: /limitepeticiones <número>")

# --- CÓDIGOS DE RECOMPENSA ---

async def codigos_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id, context): return
    codes = context.bot_data.get('reward_codes', {})
    if not codes:
        await update.message.reply_text("🚫 No hay códigos de recompensa activos.")
        return
    msg = "🎁 <b>Códigos Activos:</b>\n\n"
    for code, data in codes.items():
        limit = data.get('limit', 0)
        redeemed = len(data.get('redeemed_by', []))
        msg += f"• <code>{code}</code> ({redeemed}/{limit})\n"
    await update.message.reply_html(msg)

async def crearcodigo_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id, context): return
    if len(context.args) < 2:
        await update.message.reply_html("Uso: <code>/crearcodigo [código] [límite]</code>")
        return
    code = context.args[0]
    try: limit = int(context.args[1])
    except ValueError:
        await update.message.reply_text("El límite debe ser un número.")
        return
    data = {'limit': limit, 'redeemed_by': []}
    context.application.create_task(AdminRepository.save_reward_code(code, data))
    context.bot_data.setdefault('reward_codes', {})[code] = data
    await update.message.reply_html(f"✅ Código <code>{code}</code> creado con límite de {limit} usos.")

async def borrarcodigo_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id, context): return
    if not context.args:
        await update.message.reply_html("Uso: <code>/borrarcodigo [código]</code>")
        return
    code = context.args[0]
    context.application.create_task(AdminRepository.delete_reward_code(code))
    if code in context.bot_data.get('reward_codes', {}):
        del context.bot_data['reward_codes'][code]
    await update.message.reply_html(f"🗑️ Código <code>{code}</code> eliminado.")

# =========================================================
# LÍMITES FREEMIUM PARA PELÍCULAS Y SERIES
# =========================================================
async def setlimite_peli_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Establece el límite diario de películas para usuarios gratuitos."""
    if not is_admin(update.effective_user.id, context): return
    
    if not context.args:
        await update.message.reply_html("ℹ️ <b>Uso:</b> <code>/setlimite_peli [número]</code>\n<i>(Usa -1 para ilimitado)</i>")
        return
        
    try:
        limit = int(context.args[0])
        await AdminRepository.set_freemium_limit('pelicula', limit)
        text_limit = "Ilimitado ♾️" if limit < 0 else str(limit)
        await update.message.reply_html(f"✅ Límite de <b>Películas</b> para usuarios gratuitos establecido en: <b>{text_limit}</b>")
    except ValueError:
        await update.message.reply_text("❌ Por favor, ingresa un número entero válido.")

async def setlimite_serie_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Establece el límite diario de series para usuarios gratuitos."""
    if not is_admin(update.effective_user.id, context): return
    
    if not context.args:
        await update.message.reply_html("ℹ️ <b>Uso:</b> <code>/setlimite_serie [número]</code>\n<i>(Usa -1 para ilimitado)</i>")
        return
        
    try:
        limit = int(context.args[0])
        await AdminRepository.set_freemium_limit('serie', limit)
        text_limit = "Ilimitado ♾️" if limit < 0 else str(limit)
        await update.message.reply_html(f"✅ Límite de <b>Series</b> para usuarios gratuitos establecido en: <b>{text_limit}</b>")
    except ValueError:
        await update.message.reply_text("❌ Por favor, ingresa un número entero válido.")