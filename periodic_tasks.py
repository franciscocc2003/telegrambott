import logging
import datetime
import asyncio
import pytz
import uuid
import html
import re
from telegram.ext import ContextTypes
from telegram.error import RetryAfter, BadRequest, Forbidden
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ChatPermissions

from config.settings import (
    TIMEZONE_STR, 
    ADMIN_LOG_CHANNEL_ID, 
    TERTIARY_CHANNEL_ID,
    BROADCAST_CHANNEL_IDS,
    MAIN_CHANNEL_ID,
    CHANNEL_USERNAME,
    STORAGE_CHANNEL_ID,
    MAIN_GROUP_ID, 
    PETITIONS_CHANNEL_ID
)
from config.constants import (
    MSG_VIP_EXPIRED, 
    SYSTEM_PAUSED_MESSAGE, 
    SYSTEM_RESUMED_MESSAGE, 
    PETITION_PROCESSED_NOTIFICATION,
    MEXICO_TZ
)
from database.repositories.stats_repo import StatsRepository
from database.repositories.user_repo import UserRepository
from database.repositories.content_repo import ContentRepository
from database.repositories.admin_repo import AdminRepository
from services.ftp_service import FTPService
from services.telegram_service import TelegramService
from utils.helpers import add_signature_to_caption, format_datetime_in_spanish, get_content_language
from handlers.user.start import send_content_with_tracking, is_admin, is_whitelisted

logger = logging.getLogger(__name__)

# --- FUNCIONES DE FORMATEO INTELIGENTE DE BOLETÍN ---

def format_title_for_bulletin(raw_title: str, caption: str) -> str:
    """Limpia el título, quita paréntesis y busca el año en la descripción."""
    # 1. Remover todo lo que esté entre paréntesis
    clean_title = re.sub(r'\s*\([^)]*\)', '', raw_title).strip()

    # 2. Buscar el año en la sinopsis (caption) usando regex
    year = None
    if caption:
        # Busca "Año: 2025" o "📅 Año: 2025"
        year_match = re.search(r'Año:\s*(\d{4})', caption, re.IGNORECASE)
        if year_match:
            year = year_match.group(1)

    if year and clean_title:
        return f"{clean_title} ({year})"
    elif clean_title:
        return clean_title
    return raw_title

def format_languages_for_bulletin(lang_set: set) -> str:
    """Aplica la regla de jerarquía de idiomas solicitada."""
    langs_str = " ".join(lang_set).lower()
    
    has_sub = "subt" in langs_str or "vose" in langs_str
    has_latino = "latino" in langs_str
    has_castellano = "castellano" in langs_str or "españa" in langs_str
    
    formatted = []
    if has_sub:
        formatted.append("Idioma Original Subtitulada")
        
    if has_latino:
        if has_sub or has_castellano:
            formatted.append("Doblaje Español Latino")
        else:
            formatted.append("Español Latino")
            
    if has_castellano:
        if has_sub or has_latino:
            formatted.append("Doblaje Castellano")
        else:
            formatted.append("Español Castellano")
            
    if not formatted:
        return ", ".join(sorted(lang_set))
        
    return ", ".join(formatted)


# --- REGISTRO DE TAREAS (JobQueue) ---

def start_periodic_tasks(app):
    jq = app.job_queue
    app.create_task(upload_processor(app))
    
    # Tareas base
    jq.run_daily(daily_reset_job, time=datetime.time(0, 0, 0, tzinfo=MEXICO_TZ), name="daily_reset")
    jq.run_daily(send_daily_summary, time=datetime.time(8, 0, 0, tzinfo=MEXICO_TZ), name="daily_report")
    
    # --- NUEVAS TAREAS VIP ---
    # Revisa cada hora si a alguien se le vencieron los meses de VIP
    jq.run_repeating(check_vip_expirations, interval=3600, first=60, name="vip_check")
    # Revisa a la 1:00 AM si a alguien se le cumplió el mes de cuota para reiniciarle sus peticiones
    jq.run_daily(process_quota_resets, time=datetime.time(1, 0, 0, tzinfo=MEXICO_TZ), name="quota_resets")
    
    # Boletines y Pausas
    jq.run_daily(daily_channel_bulletin, time=datetime.time(23, 0, 0, tzinfo=MEXICO_TZ), name="daily_bulletin")
    jq.run_once(missed_bulletin_hunter, when=10, name="missed_bulletin_hunter")
    jq.run_daily(auto_pause_job, time=datetime.time(0, 0, 0, tzinfo=MEXICO_TZ), days=(5,), name="auto_pause")
    jq.run_daily(auto_resume_job, time=datetime.time(0, 0, 0, tzinfo=MEXICO_TZ), days=(0,), name="auto_resume")
    
    logger.info("📅 Tareas periódicas y Cron Jobs registrados correctamente.")


# --- FASE 5: SISTEMA DE BOLETINES INTELIGENTES ---

async def execute_bulletin(context: ContextTypes.DEFAULT_TYPE, target_date: datetime.date):
    logger.info(f"🔄 Procesando boletín para la fecha: {target_date}")
    
    last_sent = context.bot_data.get('last_bulletin_date')
    if last_sent == target_date.isoformat():
        logger.info("✅ El boletín de esta fecha ya fue enviado. Omitiendo.")
        return

    try:
        activity = await ContentRepository.get_activity_by_date(TIMEZONE_STR, target_date)
        
        if not activity:
            logger.info("ℹ️ No hubo actividad en esa fecha. Marcando como enviado.")
            context.bot_data['last_bulletin_date'] = target_date.isoformat()
            context.application.create_task(AdminRepository.save_config('last_bulletin_date', target_date.isoformat()))
            return

        new_movies, upd_movies = {}, {}
        new_series, upd_series = {}, {}
        
        for item in activity:
            raw_title = item['title']
            caption = item.get('poster_caption', '') # <-- Leemos el caption
            lang = item['language'] or "No especificado"
            c_type = item['type']
            is_new = item.get('is_new', False)
            
            # Enviamos el título y el caption al formateador
            p_title = format_title_for_bulletin(raw_title, caption)
            
            if c_type == 'pelicula':
                target_dict = new_movies if is_new else upd_movies
            else:
                target_dict = new_series if is_new else upd_series
                
            if p_title not in target_dict:
                target_dict[p_title] = set()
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
        full_msg += "Adquiere tu <b>Suscripción VIP</b> (pagando con Estrellas de Telegram o PayPal) y disfruta de:\n"
        full_msg += "🔓 Cero anuncios y enlaces directos.\n"
        full_msg += "💬 Permisos exclusivos para pedir contenido directamente en el grupo.\n"
        full_msg += "🔥 Acceso exclusivo a los estrenos 3 días antes que los demás.\n\n"
        full_msg += f"👉 <i>Para más información o adquirir VIP envía /suscripcion dentro del bot @{context.bot.username}</i>\n"

        chunks = []
        current_chunk = ""
        
        for line in full_msg.split('\n'):
            if len(current_chunk) + len(line) + 1 > 4000:
                chunks.append(current_chunk)
                current_chunk = line + "\n"
            else:
                current_chunk += line + "\n"
                
        if current_chunk.strip():
            chunks.append(current_chunk)

        for cid in BROADCAST_CHANNEL_IDS:
            try:
                last_sent_msg = None
                for chunk in chunks:
                    last_sent_msg = await context.bot.send_message(chat_id=cid, text=chunk, parse_mode='HTML')
                    await asyncio.sleep(1)
                if last_sent_msg:
                    await last_sent_msg.pin(disable_notification=False)
            except Exception as e:
                logger.error(f"Error enviando boletín automático al canal {cid}: {e}")

        context.bot_data['last_bulletin_date'] = target_date.isoformat()
        context.application.create_task(AdminRepository.save_config('last_bulletin_date', target_date.isoformat()))
        logger.info(f"✅ Boletín automático de {target_date} enviado.")

    except Exception as e:
        logger.error(f"Error fatal en execute_bulletin: {e}", exc_info=True)


async def daily_channel_bulletin(context: ContextTypes.DEFAULT_TYPE):
    tz = pytz.timezone(TIMEZONE_STR)
    target_date = datetime.datetime.now(tz).date()
    await execute_bulletin(context, target_date)

async def missed_bulletin_hunter(context: ContextTypes.DEFAULT_TYPE):
    logger.info("🔍 Iniciando Cazador de Boletines Perdidos...")
    tz = pytz.timezone(TIMEZONE_STR)
    now = datetime.datetime.now(tz)
    
    if now.time() >= datetime.time(23, 0):
        expected_date = now.date()
    else:
        expected_date = (now - datetime.timedelta(days=1)).date()
        
    last_sent = context.bot_data.get('last_bulletin_date')
    if last_sent != expected_date.isoformat():
        logger.warning(f"⚠️ Boletín faltante detectado para {expected_date}. Generando rescate...")
        await execute_bulletin(context, expected_date)
    else:
        logger.info("✅ Todos los boletines están al día. No se requiere rescate.")

# --- TAREAS DE FIN DE SEMANA (SÁBADO/LUNES) ---
async def auto_pause_job(context: ContextTypes.DEFAULT_TYPE):
    logger.info("⏳ Ejecutando tarea automática: Pausar Sistema (Fin de Semana)")
    try:
        await AdminRepository.set_system_paused(True)
        context.bot_data['is_paused'] = True
        msg = await context.bot.send_message(MAIN_GROUP_ID, SYSTEM_PAUSED_MESSAGE, parse_mode='HTML')
        try: await msg.pin(disable_notification=False)
        except: pass
    except Exception as e:
        logger.error(f"Error en tarea automática pause: {e}")

async def auto_resume_job(context: ContextTypes.DEFAULT_TYPE):
    logger.info("⏳ Ejecutando tarea automática: Reanudar Sistema (Inicio de Semana)")
    try:
        await AdminRepository.set_system_paused(False)
        context.bot_data['is_paused'] = False
        msg = await context.bot.send_message(MAIN_GROUP_ID, SYSTEM_RESUMED_MESSAGE, parse_mode='HTML')
        try: await msg.pin(disable_notification=False)
        except: pass
        await process_weekend_queue(context)
    except Exception as e:
        logger.error(f"Error en tarea automática resume: {e}")

async def process_weekend_queue(context: ContextTypes.DEFAULT_TYPE):
    queued_petitions = await AdminRepository.get_queued_petitions()
    if not queued_petitions: return
    if PETITIONS_CHANNEL_ID:
        try: await context.bot.send_message(PETITIONS_CHANNEL_ID, f"🌅 <b>Resumen de Fin de Semana</b>\nSe han acumulado {len(queued_petitions)} peticiones. Procesando...")
        except: pass
    for p in queued_petitions:
        try:
            user_id = p['user_id']
            user_name = p['user_name']
            text = p['text']
            msg_key = p['original_msg_key']
            
            # Etiqueta visual si es VIP
            vip_tag = "(VIP)" if p.get('is_vip') else "(Gratis)"
            
            keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Aceptar", callback_data=f"p_accept_{user_id}"), InlineKeyboardButton("❌ Rechazar", callback_data=f"p_reject_{user_id}")]])
            if PETITIONS_CHANNEL_ID:
                sent_msg = await context.bot.send_message(chat_id=PETITIONS_CHANNEL_ID, text=f"📌 **Petición Cola FDS {vip_tag}**\n👤 {user_name}\n📄 {text}", parse_mode="Markdown", reply_markup=keyboard)
                await AdminRepository.save_petition(msg_key, p, log_msg_id=sent_msg.message_id, status='pending')
            try: await context.bot.send_message(user_id, PETITION_PROCESSED_NOTIFICATION.format(title=text), parse_mode='HTML')
            except: pass 
            await asyncio.sleep(1.5) 
        except RetryAfter as e:
            logger.warning(f"FloodWait en peticiones. Pausando {e.retry_after}s...")
            await asyncio.sleep(e.retry_after + 2)
        except Exception as e:
            logger.error(f"Error procesando petición en cola {msg_key}: {e}")

# --- PROCESADOR DE COLA DE CARGA ---
async def upload_processor(app):
    logger.info("⚙️ Worker de Carga iniciado.")
    while True:
        upload_queue = app.bot_data.get('upload_queue', [])
        if not upload_queue:
            await asyncio.sleep(5)
            continue

        job = upload_queue[0]
        admin_id = job['admin_id']
        job_title = job.get('title', 'Desconocido')
        
        if 'content_code' not in job: job['content_code'] = str(uuid.uuid4().hex)[:10]
        content_code = job['content_code']
        logger.info(f"Procesando carga (Estado: {job.get('step', 'inicio')}): {job_title}")
        
        try:
            if not job.get('ftp_done'):
                try:
                    poster_file = await app.bot.get_file(job['original_poster']['file_id'])
                    poster_bytes = await poster_file.download_as_bytearray()
                    job['public_poster_url'] = await FTPService.upload_poster(poster_bytes, content_code)
                    job['ftp_done'] = True
                    job['step'] = 'ftp_completado'
                except RetryAfter as e: raise e
                except Exception as e:
                    logger.error(f"Fallo FTP para {job_title}: {e}")
                    await app.bot.send_message(admin_id, f"❌ Error FTP en '{job_title}'. Trabajo descartado.")
                    upload_queue.pop(0) 
                    continue

            if not job.get('poster_storage_done'):
                poster_msg = await app.bot.send_photo(STORAGE_CHANNEL_ID, job['original_poster']['file_id'], caption=job['original_poster']['caption'])
                job['final_poster_id'] = poster_msg.photo[-1].file_id
                job['poster_storage_done'] = True
                job['step'] = 'poster_storage_completado'
            
            if not job.get('files_storage_done'):
                files_to_send = job.get('content_files', [])
                
                # --- RESPALDO DE CALIDADES ---
                # Evitamos perder la calidad cuando el TelegramService vacíe la lista original.
                original_qualities = [f.get('quality') for f in files_to_send]
                
                sent_files = await TelegramService.send_files_to_storage_robustly(app.bot, files_to_send, admin_id)
                if sent_files is None:
                    upload_queue.pop(0) 
                    continue 
                    
                # --- RESTAURAR CALIDADES ---
                # Devolvemos el valor almacenado a los archivos confirmados.
                for i, sf in enumerate(sent_files):
                    if i < len(original_qualities):
                        sf['quality'] = original_qualities[i]
                        
                job['sent_files'] = sent_files
                job['files_storage_done'] = True
                job['step'] = 'archivos_storage_completados'

            if not job.get('db_done'):
                # -------------------------------------------------------------
                # ¡AQUÍ ESTÁ LA CORRECCIÓN! AÑADIMOS 'actors' AL GUARDAR
                # -------------------------------------------------------------
                content_data = {
                    'type': job['type'], 'title': job_title, 'poster_file_id': job['final_poster_id'],
                    'poster_caption': job['original_poster']['caption'], 'content_files': job['sent_files'],
                    'views': {}, 'language': job.get('language', 'No especificado'),
                    'keywords': job.get('keywords', []), 
                    'actors': job.get('actors', []), # <--- AHORA SÍ SE GUARDA LA LISTA
                    'is_finished': job.get('is_finished', False),
                    'channel_post_ids': [], 'telegram_message_url': None
                }
                app.bot_data.setdefault('content_db', {})[content_code] = content_data
                await ContentRepository.save_content(content_code, content_data, job.get('public_poster_url'), "")
                job['content_data'] = content_data
                job['db_done'] = True
                job['step'] = 'base_de_datos_completada'

            if not job.get('broadcast_done'):
                content_data = job['content_data']
                bot_user = (await app.bot.get_me()).username
                
                # --- FASE 12: SISTEMA DE HYPE / PROCESAMIENTO ---
                has_videos = any(f.get('type') == 'video' for f in job['sent_files'])
                base_caption = job['original_poster']['caption']
                
                if not has_videos:
                    # Si no hay videos, cambiamos texto y botón a modo "Procesando"
                    base_caption = re.sub(r'(?i)Pel[íi]cula ya disponible\.?', 'Película se esta procesando.', base_caption)
                    base_caption = re.sub(r'(?i)Serie ya disponible\.?', 'Serie se esta procesando.', base_caption)
                    kb = [[InlineKeyboardButton("⏳ Procesando video...", callback_data="ignore_processing")]]
                else:
                    # Si hay videos, aseguramos que diga "Ya disponible" y ponemos el botón real
                    base_caption = re.sub(r'(?i)Pel[íi]cula se esta procesando\.?', 'Película ya disponible.', base_caption)
                    base_caption = re.sub(r'(?i)Serie se esta procesando\.?', 'Serie ya disponible.', base_caption)
                    deep_link = f"https://t.me/{bot_user}?start={content_code}"
                    kb = [[InlineKeyboardButton(f"Ver {job['type'].capitalize()}", url=deep_link)]]
                
                # Guardamos el caption modificado en la data para el futuro
                content_data['poster_caption'] = base_caption
                caption = add_signature_to_caption(base_caption)
                
                telegram_url = content_data.get('telegram_message_url')
                channel_posts = content_data.get('channel_post_ids', [])

                for cid in BROADCAST_CHANNEL_IDS:
                    if any(p.get('chat_id') == cid for p in channel_posts): continue
                    try:
                        sent = await app.bot.send_photo(cid, job['final_poster_id'], caption=caption, reply_markup=InlineKeyboardMarkup(kb), parse_mode='HTML')
                        channel_posts.append({'chat_id': cid, 'message_id': sent.message_id})
                        if cid == MAIN_CHANNEL_ID: telegram_url = f"https://t.me/{CHANNEL_USERNAME.lstrip('@')}/{sent.message_id}"
                    except RetryAfter as e:
                        content_data['channel_post_ids'] = channel_posts
                        content_data['telegram_message_url'] = telegram_url
                        await ContentRepository.update_content_metadata(content_code, content_data)
                        raise e 
                    except Exception as e: logger.error(f"Fallo broadcast en {cid}: {e}")

                content_data['channel_post_ids'] = channel_posts
                content_data['telegram_message_url'] = telegram_url
                await ContentRepository.update_content_metadata(content_code, content_data)
                job['broadcast_done'] = True
                job['step'] = 'broadcast_completado'

            if not job.get('notified_done'):
                await app.bot.send_message(admin_id, f"✅ Publicado: '{job_title}'\nCode: <code>{content_code}</code>", parse_mode='HTML')
                count = app.bot_data.get('post_count_for_ad', 0) + 1
                if count >= 30:
                    from handlers.admin.broadcast import send_advertisement_to_channels
                    app.create_task(send_advertisement_to_channels(app))
                    count = 0
                app.bot_data['post_count_for_ad'] = count
                await AdminRepository.save_config('post_count_for_ad', count)
                subs = job.get('pending_subscribers', [])
                if subs: await _broadcast_initial_to_subs(app, content_code, subs, job['content_data'])
                job['notified_done'] = True

            upload_queue.pop(0)
            logger.info(f"✅ Trabajo completado: {job_title}")

        except RetryAfter as e:
            wait_time = e.retry_after + 2
            logger.warning(f"⏳ FloodWait en '{job_title}'. Pausando {wait_time}s...")
            try: await app.bot.send_message(admin_id, f"⏳ <b>Flood Control Excedido:</b> Esperando automáticamente {wait_time}s...", parse_mode='HTML')
            except: pass
            await asyncio.sleep(wait_time)
            continue
        except Exception as e:
            logger.critical(f"Error fatal en upload_processor para '{job_title}': {e}", exc_info=True)
            try: await app.bot.send_message(admin_id, f"🔥 Error fatal procesando '{job_title}': {e}")
            except: pass
            upload_queue.pop(0)
            continue

async def _broadcast_initial_to_subs(app, code, subs, data):
    title = data['title']
    for uid in subs:
        try:
            fake_ctx = ContextTypes.DEFAULT_TYPE(application=app, chat_id=uid, user_id=uid)
            await app.bot.send_message(uid, f"🔔 ¡Ya está disponible <b>{html.escape(title)}</b>!", parse_mode='HTML')
            can_share = is_admin(uid, fake_ctx) or await is_whitelisted(uid, fake_ctx)
            await app.bot.send_photo(uid, data['poster_file_id'], caption=add_signature_to_caption(data['poster_caption']), parse_mode='HTML', protect_content=not can_share)
            await send_content_with_tracking(fake_ctx, uid, code, data['content_files'], 0, title)
            await asyncio.sleep(0.05) 
        except RetryAfter as e: await asyncio.sleep(e.retry_after + 1)
        except: pass

async def daily_reset_job(context: ContextTypes.DEFAULT_TYPE):
    tz = pytz.timezone(TIMEZONE_STR)
    today = datetime.datetime.now(tz).strftime('%Y-%m-%d')
    context.bot_data.setdefault('daily_activity_report', {})[today] = {'sent_content': set(), 'active_users': set(), 'shortener_views': 0}
    await StatsRepository.save_daily_report(today, {})
    logger.info(f"Día reiniciado: {today}")

async def send_daily_summary(context: ContextTypes.DEFAULT_TYPE):
    tz = pytz.timezone(TIMEZONE_STR)
    yesterday = datetime.datetime.now(tz) - datetime.timedelta(days=1)
    y_str = yesterday.strftime('%Y-%m-%d')
    report = await StatsRepository.get_daily_report(y_str)
    sent = len(report.get('sent_content', []))
    users = len(report.get('active_users', []))
    views = report.get('shortener_views', 0)
    msg = f"📊 <b>Resumen Diario ({y_str})</b>\n\n👥 Usuarios Activos: {users}\n🎬 Contenido Enviado: {sent} títulos\n🔗 Vistas Acortador: {views}"
    await TelegramService.log_to_admin_channel(context.bot, msg)
    reports = context.bot_data.get('daily_activity_report', {})
    week_ago = datetime.datetime.now(tz) - datetime.timedelta(days=7)
    for key in list(reports.keys()):
        try:
            k_date = datetime.datetime.strptime(key, '%Y-%m-%d').date()
            if k_date < week_ago.date(): del reports[key]
        except: pass

# =========================================================================
# NUEVAS TAREAS VIP AUTOMATIZADAS (Estrellas)
# =========================================================================

async def check_vip_expirations(context: ContextTypes.DEFAULT_TYPE):
    """Revisa cada hora si alguna suscripción VIP ha cumplido sus meses de vencimiento."""
    try:
        active_vips = await UserRepository.get_active_vips()
        if not active_vips:
            return

        tz = pytz.timezone(TIMEZONE_STR)
        now = datetime.datetime.now(tz)
        
        for vip in active_vips:
            user_id = vip['user_id']
            start_date = vip['vip_start_date']
            plan_months = vip['vip_plan_months']
            
            if not start_date or not plan_months:
                continue
                
            # Asegurar zona horaria (UTC -> Local para cálculo)
            if start_date.tzinfo is None:
                start_date = start_date.replace(tzinfo=datetime.timezone.utc)
            
            # Calculamos la fecha en que DEBE expirar (30 días * los meses pagados)
            expiration_date = start_date + datetime.timedelta(days=30 * plan_months)
            
            # ¿Ya pasó la fecha?
            if now >= expiration_date:
                logger.info(f"Suscripción VIP de {user_id} ha CADUCADO.")
                
                # 1. Quitar el VIP de Base de Datos
                await UserRepository.remove_user_vip_status(user_id)
                
                # 2. Quitar permisos de escritura en el Grupo Principal (MAIN_CHANNEL_ID en .env)
                if MAIN_CHANNEL_ID != 0:
                    try:
                        # Restringimos silenciándolo por completo
                        perms = ChatPermissions(can_send_messages=False)
                        await context.bot.restrict_chat_member(MAIN_CHANNEL_ID, user_id, permissions=perms)
                    except Exception as e:
                        logger.error(f"Error quitando permisos al expirar VIP de {user_id}: {e}")
                        
                # 3. Notificar al usuario su expiración
                try:
                    bot_username = context.bot.username
                    msg = (
                        "⚠️ <b>TU SUSCRIPCIÓN VIP HA CADUCADO</b> ⚠️\n\n"
                        "Tu tiempo Premium ha llegado a su fin y tus permisos en el grupo han sido revocados.\n"
                        "Para seguir disfrutando de enlaces sin anuncios, peticiones y exclusividad de contenido, renueva tu membresía.\n\n"
                        f"👉 Envía <code>/suscripcion</code> aquí en el bot @{bot_username}"
                    )
                    await context.bot.send_message(user_id, msg, parse_mode="HTML")
                except Exception as e:
                    logger.error(f"Error mandando mensaje de expiración a {user_id}: {e}")
                    
    except Exception as e:
        logger.error(f"Error general en check_vip_expirations: {e}")

async def process_quota_resets(context: ContextTypes.DEFAULT_TYPE):
    """Revisa cada día si alguien ya cumplió 30 días de su último reinicio y le devuelve sus cuotas (30/10)."""
    try:
        active_vips = await UserRepository.get_active_vips()
        if not active_vips:
            return

        tz = pytz.timezone(TIMEZONE_STR)
        now = datetime.datetime.now(tz)
        
        for vip in active_vips:
            user_id = vip['user_id']
            last_reset = vip['last_quota_reset']
            
            if not last_reset:
                continue
                
            if last_reset.tzinfo is None:
                last_reset = last_reset.replace(tzinfo=datetime.timezone.utc)
                
            # ¿Han pasado 30 días o más desde el último reseteo de cuota?
            if (now - last_reset).days >= 30:
                logger.info(f"Reseteando cuotas mensuales para el usuario VIP {user_id}")
                
                # Reiniciamos a 0 en la BD
                success = await UserRepository.reset_user_quotas(user_id)
                if success:
                    try:
                        msg = (
                            "🔄 <b>¡NUEVO MES DE SUSCRIPCIÓN!</b> 🔄\n\n"
                            "Tus cuotas de peticiones han sido reiniciadas. Tienes nuevamente disponibles:\n"
                            "🎬 <b>30 Películas</b>\n"
                            "📺 <b>10 Series</b>\n\n"
                            "¡Disfrútalas pidiendo en el grupo!"
                        )
                        await context.bot.send_message(user_id, msg, parse_mode="HTML")
                    except Exception:
                        pass
                        
    except Exception as e:
        logger.error(f"Error general en process_quota_resets: {e}")

async def background_tertiary_check(app):
    logger.info("Escáner de canal terciario desactivado (Promoción finalizada).")
    return