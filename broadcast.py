import logging
import html
import asyncio
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto
from telegram.ext import ContextTypes
from telegram.error import RetryAfter, BadRequest

from config.settings import (
    BROADCAST_CHANNEL_IDS,
    MAIN_CHANNEL_ID,
    TERTIARY_CHANNEL_ID,
    CHANNEL_USERNAME,
    CHANNEL_URL 
)
from database.repositories.content_repo import ContentRepository
from database.repositories.admin_repo import AdminRepository
from utils.helpers import add_signature_to_caption, get_content_language, clean_caption_mentions
from handlers.user.start import is_super_admin, is_admin

logger = logging.getLogger(__name__)

# --- REPOSTEO MASIVO INTELIGENTE ---

async def postear_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """(Super Admin) Inicia o reanuda el reposteo masivo."""
    if not is_super_admin(update.effective_user.id, context):
        return
    
    content_db = context.bot_data.get('content_db', {})
    if not content_db:
        await update.message.reply_text("La base de datos está vacía.")
        return

    # Verificar si hay progreso guardado
    config = await AdminRepository.get_all_config()
    saved_progress = config.get('repost_progress_code')
    
    if saved_progress:
        kb = [
            [InlineKeyboardButton("🔄 Reanudar", callback_data="repost_resume")],
            [InlineKeyboardButton("🆕 Reiniciar desde CERO", callback_data="repost_restart")]
        ]
        await update.message.reply_html(
            f"⚠️ <b>Progreso Detectado</b>\n\nÚltimo código procesado: <code>{saved_progress}</code>",
            reply_markup=InlineKeyboardMarkup(kb)
        )
    else:
        await update.message.reply_html("🚀 Iniciando reposteo masivo...")
        context.application.create_task(_repost_worker(context.application, update.effective_user.id, start_fresh=True))

async def postear_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    await update.callback_query.answer()
    
    action = update.callback_query.data
    fresh = (action == "repost_restart")
    
    txt = "🆕 Reiniciando..." if fresh else "🔄 Reanudando..."
    await update.callback_query.edit_message_text(txt)
    context.application.create_task(_repost_worker(context.application, update.effective_user.id, start_fresh=fresh))

async def _repost_worker(app, admin_id: int, start_fresh: bool = False):
    logger.info("Worker de reposteo iniciado.")
    content_db = app.bot_data.get('content_db', {})
    sorted_items = sorted(content_db.items(), key=lambda x: x[1].get('title', ''))
    total = len(sorted_items)
    
    start_index = 0
    if not start_fresh:
        config = await AdminRepository.get_all_config()
        last_code = config.get('repost_progress_code')
        if last_code:
            for idx, (code, _) in enumerate(sorted_items):
                if code == last_code:
                    start_index = idx + 1
                    break
    
    try:
        status_msg = await app.bot.send_message(
            admin_id, 
            f"🚀 <b>Procesando...</b>\nTotal: {total}\nSaltados: {start_index}", 
            parse_mode='HTML'
        )
    except: status_msg = None

    bot_username = (await app.bot.get_me()).username
    processed = start_index

    for code, data in sorted_items[start_index:]:
        title = data.get('title', 'N/A')
        poster_id = data.get('poster_file_id')
        
        if not poster_id: continue

        caption = add_signature_to_caption(data.get('poster_caption'))
        url = f"https://t.me/{bot_username}?start={code}"
        kb = [[InlineKeyboardButton(f"Ver {data['type'].capitalize()}", url=url)]]
        
        success = False
        while not success:
            try:
                await app.bot.send_photo(
                    chat_id=TERTIARY_CHANNEL_ID,
                    photo=poster_id,
                    caption=caption,
                    reply_markup=InlineKeyboardMarkup(kb),
                    parse_mode='HTML'
                )
                success = True
                processed += 1
                await asyncio.sleep(2.5) # Anti-flood preventivo

            except RetryAfter as e:
                wait = e.retry_after + 5
                logger.warning(f"FloodWait en reposteo: {wait}s.")
                if wait > 10 and status_msg:
                    try:
                        await app.bot.edit_message_text(
                            chat_id=admin_id, message_id=status_msg.message_id,
                            text=f"⏳ <b>Pausado por Telegram ({wait}s)</b>\nItem: {title}"
                        )
                    except: pass
                await asyncio.sleep(wait)
            except Exception as e:
                logger.error(f"Error reposteando {title}: {e}")
                success = True # Saltar error

        # Guardar progreso cada 10
        if processed % 10 == 0:
            await AdminRepository.save_config('repost_progress_code', code)
            if status_msg:
                try:
                    pct = int((processed / total) * 100)
                    await app.bot.edit_message_text(
                        chat_id=admin_id, message_id=status_msg.message_id,
                        text=f"🚀 <b>Progreso: {pct}%</b>\n✅ {processed}/{total}\n🎬 {html.escape(title)}",
                        parse_mode='HTML'
                    )
                except: pass

    # Fin
    await AdminRepository.save_config('repost_progress_code', None)
    if status_msg:
        await app.bot.send_message(admin_id, "✅ Reposteo finalizado.")

# --- ANUNCIOS Y TIKTOK ---

async def tiktok_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id, context): return
    if not context.args:
        await update.message.reply_text("Uso: /tiktok <link>")
        return

    link = context.args[0]
    msg = (
        "📢 <b>¡Nuevo Video en TikTok!</b> 📢\n\n"
        "¡Ya está disponible un nuevo video!\n"
        "Míralo y busca los <b>códigos ocultos</b> para ver películas gratis.\n\n"
        f"👉 <b>Ver Video:</b> {link}\n\n"
        "Canjea códigos con <code>/canjear [codigo]</code>."
    )
    
    count = 0
    for cid in BROADCAST_CHANNEL_IDS:
        try:
            await context.bot.send_message(cid, msg, parse_mode='HTML')
            count += 1
        except: pass
        
    await update.message.reply_text(f"✅ Enviado a {count} canales.")

async def send_advertisement_to_channels(app):
    """Envía la publicidad configurada a los canales (automático)."""
    # Leer config desde RAM (cargada al inicio) o BD
    # Para simplificar, usamos bot_data['advertisement'] que se sincroniza en system.py
    ad = app.bot_data.get('advertisement')
    if not ad or not ad.get('media'): return

    media_group = []
    text = ad.get('caption', "")
    for i, fid in enumerate(ad['media']):
        if i == 0: media_group.append(InputMediaPhoto(fid, caption=text, parse_mode='HTML'))
        else: media_group.append(InputMediaPhoto(fid))

    for cid in BROADCAST_CHANNEL_IDS:
        try:
            await app.bot.send_media_group(cid, media_group)
        except Exception as e:
            logger.error(f"Error enviando ad a {cid}: {e}")

# --- NOTIFICACIONES AUTOMÁTICAS ---

async def notify_channel_of_update(app, content_code: str, new_files: list):
    """Avisa en el canal que una serie tiene nuevos capítulos (FASE 3: Desde-Hasta)."""
    content_db = app.bot_data.get('content_db', {})
    data = content_db.get(content_code)
    if not data: return

    title = data.get('title', 'N/A')
    lang = get_content_language(data)
    
    bot_user = (await app.bot.get_me()).username
    url = f"https://t.me/{bot_user}?start={content_code}"
    kb = [[InlineKeyboardButton(f"Ver {data['type'].capitalize()}", url=url)]]

    # --- FASE 3: FILTRO DE VIDEOS PARA DESDE-HASTA ---
    solo_videos = [f for f in new_files if f.get('type') == 'video']
    
    details = ""
    # Si no hay videos (ej. se subió solo un póster de temporada), no avisar "Desde... Hasta..."
    if not solo_videos:
        details = "\n• Archivos adicionales / imágenes de temporada"
    elif len(solo_videos) == 1:
        cap = solo_videos[0].get('caption', 'Capítulo').strip()
        details = f"\n• {html.escape(cap)}"
    else:
        first = solo_videos[0].get('caption', '').strip()
        last = solo_videos[-1].get('caption', '').strip()
        details = f"\nDesde <b>{html.escape(first)}</b> hasta <b>{html.escape(last)}</b>"

    caption = (
        f"¡Actualización de '<b>{html.escape(title)}</b>'!\n"
        f"🗣 Idioma: {html.escape(lang)}\n"
        f"Se ha añadido:{details}\n\n"
        f"👇 {CHANNEL_URL}\n{CHANNEL_USERNAME}"
    )

    posts = data.get('channel_post_ids', [])
    
    # Enviar a todos los canales
    for cid in BROADCAST_CHANNEL_IDS:
        try:
            msg = await app.bot.send_photo(
                cid, data['poster_file_id'], 
                caption=caption, reply_markup=InlineKeyboardMarkup(kb), parse_mode='HTML'
            )
            
            # Guardar el ID de todos los mensajes enviados para poder borrarlos luego
            posts.append({
                "chat_id": cid,
                "message_id": msg.message_id
            })
            
            # Guardar referencia del post principal (URL)
            if cid == MAIN_CHANNEL_ID:
                post_url = f"https://t.me/{CHANNEL_USERNAME.lstrip('@')}/{msg.message_id}"
                data['telegram_message_url'] = post_url
                
        except Exception as e:
            logger.error(f"Error notificando update {title} en {cid}: {e}")

    # Actualizar BD con todos los posts nuevos
    data['channel_post_ids'] = posts
    app.create_task(ContentRepository.update_content_metadata(content_code, data))

async def broadcast_initial_content(app, content_code: str, subscribers: list):
    """Envía contenido a usuarios que lo pidieron antes de que estuviera listo."""
    data = app.bot_data.get('content_db', {}).get(content_code)
    if not data: return
    
    title = data.get('title')
    files = data.get('content_files', [])
    
    for uid in subscribers:
        try:
            # Crear contexto falso
            fake_ctx = ContextTypes.DEFAULT_TYPE(application=app, chat_id=uid, user_id=uid)
            
            # Verificar si puede recibirlo
            # Importación local para evitar ciclos si send_content_with_tracking está en start.py
            from handlers.user.start import is_whitelisted, send_content_with_tracking
            can_share = is_admin(uid, fake_ctx) or await is_whitelisted(uid, fake_ctx)
            
            # Enviar aviso
            await app.bot.send_message(uid, f"👋 ¡Hola! Ya está disponible '<b>{html.escape(title)}</b>'.", parse_mode='HTML')
            
            # Enviar poster
            await app.bot.send_photo(
                uid, data['poster_file_id'], 
                caption=add_signature_to_caption(data.get('poster_caption')),
                parse_mode='HTML', protect_content=not can_share
            )
            
            # Enviar archivos
            await send_content_with_tracking(fake_ctx, uid, content_code, files, 0, title)
            
        except Exception as e:
            logger.error(f"Error enviando a suscriptor {uid}: {e}")