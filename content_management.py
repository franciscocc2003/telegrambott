import logging
import html
import io
import re
import asyncio
import datetime
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto
from telegram.ext import ContextTypes, ConversationHandler, ApplicationHandlerStop
from telegram.error import BadRequest, TelegramError

from config.constants import (
    AWAITING_ELIMINAR_CODE,
    AWAITING_ELIMINAR_NUMERO,
    AWAITING_MEDIA_TO_ADD_CODE,
    AWAITING_MEDIA_TO_ADD,
    AWAITING_EDIT_CODE,
    AWAITING_NEW_LANGUAGE,
    AWAITING_KEYWORDS_CODE,
    AWAITING_KEYWORDS_INPUT,
    AWAITING_RIDIOMA_CODE,
    AWAITING_ENVIAR_ID,
    AWAITING_ENVIAR_CODE
)
from config.settings import STORAGE_CHANNEL_ID, MAIN_CHANNEL_ID, BROADCAST_CHANNEL_IDS, CHANNEL_USERNAME
from database.repositories.content_repo import ContentRepository
from services.telegram_service import TelegramService
from utils.helpers import (
    get_content_language, 
    clean_caption_mentions, 
    add_signature_to_caption,
    extract_language_from_caption,
    get_total_views,
    get_resolution_label 
)
from handlers.user.start import is_admin, is_super_admin, send_content_with_tracking, get_series_seasons, get_season_expected_caps
from handlers.admin.upload_flow import cancel_command

logger = logging.getLogger(__name__)

# --- HELPER: LIMPIEZA DE TÍTULOS PARA MENÚS ---
def clean_display_title(raw_title: str) -> str:
    """Limpia el título de años y etiquetas de idioma para los reportes administrativos."""
    # 1. Quitar etiquetas de idioma y palabras conectoras
    clean = re.sub(r'(?i)\b(latino|castellano|espa[ñn]ol|subtitulada|subtitulado|sub|dual|audio|y|fc pelis)\b', '', raw_title)
    # 2. Quitar años entre paréntesis o corchetes: (2024), [1999]
    clean = re.sub(r'[\(\[]\d{4}[\]\)]', '', clean)
    # 3. Quitar año al final si quedó flotando (ej. "Tenor 2022")
    clean = re.sub(r'\b\d{4}\b\s*$', '', clean)
    # 4. Limpiar espacios extra y guiones/dos puntos colgantes al final
    clean = re.sub(r'\s+', ' ', clean).strip()
    clean = re.sub(r'^[-–—:;]+|[-–—:;]+$', '', clean).strip()
    
    return clean if clean else raw_title

# --- COMANDO /CONTENIDO (VER ARCHIVOS) ---

async def contenido_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Muestra el resumen de archivos de un contenido dado su código."""
    if not is_admin(update.effective_user.id, context): return
    
    # Adaptado para soportar tanto comandos directos como botones Quick Actions (Fase 10)
    if update.callback_query:
        code = update.callback_query.data.split('_')[2]
    else:
        if not context.args:
            await update.effective_message.reply_html("Uso: <code>/contenido [codigo]</code>")
            return
        code = context.args[0].strip()

    content_db = context.bot_data.get('content_db', {})

    if code not in content_db:
        await update.effective_message.reply_text("❌ Código no encontrado en la base de datos.")
        return

    content_data = content_db[code]
    files = content_data.get('content_files', [])
    title = content_data.get('title', 'Sin Título')
    
    if not files:
        await update.effective_message.reply_text(f"📂 '{title}' existe, pero no tiene archivos subidos.")
        return

    # Generar reporte (Ahora incluye calidad si está disponible)
    lines = [f"🎬 <b>Contenido:</b> {html.escape(title)}", f"🆔 <b>Código:</b> <code>{code}</code>", ""]
    for i, f in enumerate(files):
        cap = (f.get('caption') or 'Sin nombre').replace('\n', ' ')
        f_type = f.get('type', '').upper()
        qual = f" ({f.get('quality')})" if f.get('quality') and f.get('type') == 'video' else ""
        lines.append(f"<b>{i+1}.</b> [{f_type}]{qual} {html.escape(cap)}")

    text_report = "\n".join(lines)

    if len(text_report) > 4000:
        # Si es muy largo, enviar como archivo .txt
        safe_title = re.sub(r'\W+', '_', title)
        f = io.BytesIO(text_report.replace('<b>', '').replace('</b>', '').replace('<code>', '').replace('</code>', '').encode('utf-8'))
        f.name = f"contenido_{safe_title}.txt"
        await update.effective_message.reply_document(f, caption=f"📂 Resumen de archivos para '{title}'")
    else:
        await update.effective_message.reply_html(text_report)

# --- ELIMINAR ARCHIVOS ESPECÍFICOS ---

async def eliminar_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_admin(update.effective_user.id, context): return ConversationHandler.END
    context.user_data.clear() # Limpiar estado anterior
    await update.effective_message.reply_html("Envía el <b>código</b> del contenido para borrar archivos.")
    return AWAITING_ELIMINAR_CODE

async def eliminar_receive_code(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    code = update.message.text.strip()
    content_db = context.bot_data.get('content_db', {})

    if code not in content_db:
        await update.effective_message.reply_text("❌ Código no encontrado.")
        return AWAITING_ELIMINAR_CODE

    content_data = content_db[code]
    files = content_data.get('content_files', [])
    
    if not files:
        await update.effective_message.reply_text("Este contenido no tiene archivos.")
        return AWAITING_ELIMINAR_CODE

    context.user_data['eliminar_code'] = code
    
    # Listar archivos
    msg_chunk = f"🎬 <b>{html.escape(content_data.get('title'))}</b>\n\n"
    for i, f in enumerate(files):
        cap = f.get('caption') or 'Sin nombre'
        line = f"<b>{i+1}.</b> {html.escape(cap)}\n"
        if len(msg_chunk) + len(line) > 4000:
            await update.effective_message.reply_html(msg_chunk)
            msg_chunk = ""
        msg_chunk += line
    
    await update.effective_message.reply_html(msg_chunk)
    await update.effective_message.reply_html("Envía el número o rango a borrar (ej: <code>15</code> o <code>15-20</code>).")
    return AWAITING_ELIMINAR_NUMERO

async def eliminar_receive_numero(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user_input = update.message.text.strip()
    code = context.user_data.get('eliminar_code')
    content_data = context.bot_data['content_db'][code]
    files = content_data.get('content_files', [])
    total = len(files)

    indices_to_delete = [] # 0-based

    try:
        if '-' in user_input:
            start, end = map(int, user_input.split('-'))
            if not (1 <= start <= end <= total): raise ValueError
            indices_to_delete = list(range(start - 1, end))
        else:
            num = int(user_input)
            if not (1 <= num <= total): raise ValueError
            indices_to_delete = [num - 1]
    except:
        await update.message.reply_text("Formato inválido. Intenta de nuevo.")
        return AWAITING_ELIMINAR_NUMERO

    # Borrar de memoria (en orden inverso para no alterar índices pendientes)
    deleted_count = 0
    for idx in sorted(indices_to_delete, reverse=True):
        files.pop(idx)
        deleted_count += 1

    # Sincronizar SQL: REESCRIBIR TODOS LOS ÍNDICES PARA EVITAR HUECOS
    context.application.create_task(ContentRepository.resync_files(code, files))
    
    await update.message.reply_text(f"✅ Se eliminaron {deleted_count} archivos y se reordenó la base de datos de manera limpia.")
    context.user_data.clear()
    
    # Detener propagación a search.py
    raise ApplicationHandlerStop()

# --- AÑADIR MEDIA (ADDMEDIA) ---

async def addmedia_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_admin(update.effective_user.id, context): return ConversationHandler.END
    context.user_data.clear() # Limpiar estado
    await update.effective_message.reply_text("Envía el código del contenido.")
    return AWAITING_MEDIA_TO_ADD_CODE

async def catalogo_addmedia_shortcut(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Atajo desde el catálogo."""
    if not is_admin(update.effective_user.id, context): return ConversationHandler.END
    context.user_data.clear()
    code = context.matches[0].group(1)
    return await _init_addmedia(update, context, code)

async def addmedia_receive_code(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    
    # FASE 10: Extracción Inteligente de Enlaces en AddMedia
    match = re.search(r'(?:start=|^|/ver_)([a-f0-9]{10})\b', text.lower())
    code = match.group(1) if match else text
    
    return await _init_addmedia(update, context, code)

async def _init_addmedia(update: Update, context: ContextTypes.DEFAULT_TYPE, code: str) -> int:
    content_db = context.bot_data.get('content_db', {})
    if code in content_db:
        context.user_data['addmedia_code'] = code
        context.user_data['new_files'] = []
        t = content_db[code].get('title', 'N/A')
        await update.effective_message.reply_text(f"✅ Añadiendo a '{t}'. Envía archivos. /fin al terminar.")
        return AWAITING_MEDIA_TO_ADD
    else:
        await update.effective_message.reply_text("❌ Código no encontrado.")
        return AWAITING_MEDIA_TO_ADD_CODE

async def addmedia_receive_content(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    msg = update.message
    caption = clean_caption_mentions(msg.caption)
    
    data = {'caption': caption}
    reply_extra = ""
    
    # --- DETECCIÓN DE CALIDAD AL VUELO ---
    if msg.video:
        vid_height = msg.video.height
        vid_quality = get_resolution_label(vid_height)
        data.update({'file_id': msg.video.file_id, 'type': 'video', 'quality': vid_quality})
        reply_extra = f" (Res: {vid_quality})"
    elif msg.photo:
        data.update({'file_id': msg.photo[-1].file_id, 'type': 'photo', 'quality': None})
    else:
        return AWAITING_MEDIA_TO_ADD

    # ============================================================
    # LÓGICA ANTI-DUPLICADOS (ESPECIAL PARA MEGA-SERIES)
    # ============================================================
    code = context.user_data.get('addmedia_code')
    # Busca "Capitulo X" o "🎬 Capítulo X" en el texto, sin importar mayúsculas
    match = re.search(r'(?i)(?:🎬\s*)?Cap[íi]tulo\s+(\d+)', caption if caption else '')
    
    if match and code:
        chapter_num = int(match.group(1))
        file_type = data['type'] # 'photo' o 'video'
        
        content_db = context.bot_data.get('content_db', {})
        existing_files = content_db.get(code, {}).get('content_files', [])
        session_files = context.user_data.get('new_files', [])
        
        is_duplicate = False
        
        # Checar si ya existe el mismo TIPO de archivo (foto o video) para ese CAPÍTULO
        for f in existing_files + session_files:
            f_cap = f.get('caption') or ''
            m = re.search(r'(?i)(?:🎬\s*)?Cap[íi]tulo\s+(\d+)', f_cap)
            if m and int(m.group(1)) == chapter_num and f.get('type') == file_type:
                is_duplicate = True
                break
                
        if is_duplicate:
            tipo_str = "póster" if file_type == 'photo' else "video"
            await msg.reply_text(f"❌ Ya subiste el {tipo_str} del capítulo {chapter_num}. Intenta con otro.")
            return AWAITING_MEDIA_TO_ADD
    # ============================================================

    context.user_data['new_files'].append(data)
    await msg.reply_text(f"✅ Archivo {len(context.user_data['new_files'])} añadido.{reply_extra}")
    return AWAITING_MEDIA_TO_ADD

async def addmedia_finish(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    code = context.user_data.pop('addmedia_code', None)
    new_files = context.user_data.pop('new_files', [])
    
    if not code or not new_files:
        await update.message.reply_text("Operación cancelada.")
        return ConversationHandler.END

    await update.message.reply_text("⏳ Procesando subida a Storage...")
    
    # --- RESPALDO DE CALIDADES ---
    # Guardamos las calidades en una lista separada ANTES de pasarle los archivos 
    # al TelegramService, ya que este suele usar .pop() y vacía la lista original.
    original_qualities = [f.get('quality') for f in new_files]
    
    # 1. Enviar a Storage Channel
    sent_files = await TelegramService.send_files_to_storage_robustly(
        context.bot, new_files, update.effective_user.id
    )
    
    if not sent_files:
        await update.message.reply_text("❌ Fallo crítico enviando a storage.")
        return ConversationHandler.END

    # --- SEGURO ANTI-PÉRDIDA DE CALIDAD ---
    # Restauramos la calidad en los archivos que devolvió el servicio desde nuestra bóveda de respaldo
    for i, sf in enumerate(sent_files):
        if i < len(original_qualities):
            sf['quality'] = original_qualities[i]

    # 2. Verificar estado anterior (FASE 12: Cambio de Hype a Disponible)
    content_entry = context.bot_data['content_db'][code]
    old_count = len(content_entry.get('content_files', []))
    
    # Para saber si estaba en modo "Hype", contamos si YA tenía VIDEOS reales.
    old_videos_count = sum(1 for f in content_entry.get('content_files', []) if f.get('type') == 'video')
    has_new_videos = any(f.get('type') == 'video' for f in sent_files)
    
    # Si estaba vacío de VIDEOS y le metimos videos, entonces completó el "Procesamiento"
    was_processing = (old_videos_count == 0 and has_new_videos)

    # 3. Actualizar Memoria
    content_entry.setdefault('content_files', []).extend(sent_files)

    # 4. Actualizar BD (Archivos)
    context.application.create_task(ContentRepository.add_files(code, sent_files, old_count))

    # 5. Lógica de Finalización (Graduación de Hype vs Actualización Normal)
    if was_processing:
        # Reemplazar textos de "Procesando" a "Ya disponible"
        base_caption = content_entry.get('poster_caption', '')
        
        # Intento 1: Cambiar el "procesando"
        new_caption = re.sub(r'(?i)(Pel[íi]cula|Serie) se esta procesando\.?', r'\1 ya disponible.', base_caption)
        
        # Intento 2: Si no cambió nada (ej. el texto original era "Serie finalizada"), forzamos el cambio
        if new_caption == base_caption:
            c_type = content_entry.get('type', 'contenido').capitalize()
            new_caption = re.sub(r'💿.*', f'💿 {c_type} ya disponible.', base_caption)
            
        content_entry['poster_caption'] = new_caption
        
        # Preparar botón azul encendido
        final_caption = add_signature_to_caption(new_caption)
        bot_user = (await context.bot.get_me()).username
        deep_link = f"https://t.me/{bot_user}?start={code}"
        kb = [[InlineKeyboardButton(f"Ver {content_entry.get('type', 'contenido').capitalize()}", url=deep_link)]]
        
        # Viajar a los posts antiguos y actualizarlos en vivo
        posts = content_entry.get('channel_post_ids', [])
        updated_posts = 0
        
        for p in posts:
            try:
                cid = p.get('chat_id') if isinstance(p, dict) else MAIN_CHANNEL_ID
                mid = p.get('message_id') if isinstance(p, dict) else p
                await context.bot.edit_message_caption(
                    chat_id=cid, message_id=mid, caption=final_caption, 
                    reply_markup=InlineKeyboardMarkup(kb), parse_mode='HTML'
                )
                updated_posts += 1
            except Exception as e:
                logger.warning(f"No se pudo actualizar post en proceso {mid}: {e}")
                
        # Guardar cambio de caption y posts en DB
        context.application.create_task(ContentRepository.update_content_metadata(code, content_entry))
        
        await update.message.reply_text(f"✅ ¡El contenido pasó a estar 'Ya disponible'! Se encendió el botón original en {updated_posts} canales.")

    else:
        # 6. Notificaciones al canal (SOLO SI NO ESTABA PROCESANDO)
        # Si es serie, SIEMPRE notificamos al canal para que la gente vea qué episodios se subieron.
        if content_entry.get('type') == 'serie':
            from handlers.admin.broadcast import notify_channel_of_update # Import lazy para evitar ciclo
            context.application.create_task(notify_channel_of_update(context.application, code, sent_files))
            await update.message.reply_text(f"✅ {len(sent_files)} archivos añadidos a la serie y notificados.")
        else:
            # Menú interactivo para notificar la actualización de una PELÍCULA
            keyboard = [
                [InlineKeyboardButton("🛠 Corrección de errores", callback_data=f"upd_peli_error_{code}")],
                [InlineKeyboardButton("✨ Mejora de calidad", callback_data=f"upd_peli_calidad_{code}")],
                [InlineKeyboardButton("🔇 No notificar", callback_data=f"upd_peli_nada_{code}")]
            ]
            await update.message.reply_text(
                f"✅ {len(sent_files)} archivos añadidos a la película.\n\n"
                "¿Qué actualizaste para notificarlo al canal?",
                reply_markup=InlineKeyboardMarkup(keyboard)
            )

    # --- AUTO-NOTIFICACIÓN DE SUSCRIPTORES ---
    subs = content_entry.get('pending_subscribers', [])
    if subs:
        title = content_entry.get('title', 'N/A')
        bot_user = (await context.bot.get_me()).username
        for uid in subs:
            try:
                kb = [[InlineKeyboardButton("🍿 Ver Capítulos Nuevos", url=f"https://t.me/{bot_user}?start={code}")]]
                await context.bot.send_message(
                    chat_id=uid,
                    text=f"🎉 <b>¡Actualización Disponible!</b>\n\nLos capítulos que solicitaste de <b>{html.escape(title)}</b> han sido subidos.\n\n👇 ¡Haz clic para continuar viéndola!",
                    reply_markup=InlineKeyboardMarkup(kb),
                    parse_mode='HTML'
                )
            except Exception as e:
                logger.warning(f"No se pudo notificar actualización a {uid}: {e}")
        
        content_entry['pending_subscribers'] = []
        context.application.create_task(ContentRepository.update_content_metadata(code, content_entry))

    return ConversationHandler.END

# --- EDICIÓN DE METADATOS ---

async def edit_title_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id, context): return
    if len(context.args) < 2:
        await update.message.reply_text("Uso: /editartitulo <código> <Nuevo Título>")
        return
        
    code = context.args[0]
    new_title = " ".join(context.args[1:])
    content_db = context.bot_data.get('content_db', {})
    
    if code in content_db:
        content_db[code]['title'] = new_title
        context.application.create_task(ContentRepository.update_content_metadata(code, content_db[code]))
        await update.message.reply_text(f"✅ Título actualizado.")
    else:
        await update.message.reply_text("❌ Código no encontrado.")

async def edit_language_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_admin(update.effective_user.id, context): return ConversationHandler.END
    context.user_data.clear() # Limpiar estado
    await update.message.reply_text("Por favor, envía el código del contenido cuyo idioma quieres editar.\nUsa /cancel para abortar.")
    return AWAITING_EDIT_CODE

async def edit_language_receive_code(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    code = update.message.text.strip()
    content_db = context.bot_data.get('content_db', {})

    if code not in content_db:
        await update.message.reply_text("❌ Código no encontrado. Intenta de nuevo o usa /cancel.")
        return AWAITING_EDIT_CODE
    
    # Guardar código en sesión
    context.user_data['edit_lang_code'] = code
    
    # Obtener info actual
    data = content_db[code]
    title = data.get('title', 'Sin Título')
    current_lang = get_content_language(data)
    
    # Mostrar mensaje informativo
    msg = (
        f"🎬 <b>Contenido:</b> {html.escape(title)}\n"
        f"🗣 <b>Idioma actual:</b> {html.escape(current_lang)}\n\n"
        "Por favor, envía el nuevo idioma (ej: Castellano, Español Latino, Inglés Subtitulado)."
    )
    
    await update.message.reply_html(msg)
    return AWAITING_NEW_LANGUAGE

async def edit_language_receive_new_language(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    lang = update.message.text.strip()
    code = context.user_data.pop('edit_lang_code')
    
    data = context.bot_data['content_db'][code]
    data['language'] = lang
    
    # Actualizar caption del póster usando Regex
    import re
    old_cap = data.get('poster_caption', '')
    new_cap = re.sub(r'(Idioma:\s*).*', f'\\g<1>{lang}', old_cap, count=1, flags=re.IGNORECASE)
    data['poster_caption'] = new_cap
    
    # Guardar en BD
    context.application.create_task(ContentRepository.update_content_metadata(code, data))
    
    await update.message.reply_text(f"✅ Idioma actualizado a: {lang}")
    context.user_data.clear()
    raise ApplicationHandlerStop()

async def keywords_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_admin(update.effective_user.id, context): return ConversationHandler.END
    context.user_data.clear() # Limpiar estado
    await update.message.reply_text("Por favor, envía el código del contenido al que quieres añadir o editar palabras clave.")
    return AWAITING_KEYWORDS_CODE

async def keywords_receive_code(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    code = update.message.text.strip()
    content_db = context.bot_data.get('content_db', {})

    if code not in content_db:
        await update.message.reply_text("❌ Código no encontrado. Intenta de nuevo o usa /cancel.")
        return AWAITING_KEYWORDS_CODE
    
    # Guardar código
    context.user_data['kw_code'] = code
    
    # Obtener datos actuales
    data = content_db[code]
    title = data.get('title', 'Sin Título')
    current_keywords = ", ".join(data.get('keywords', []))
    if not current_keywords:
        current_keywords = "(Ninguna)"
        
    # Mensaje informativo detallado
    msg = (
        f"✅ <b>Contenido:</b> {html.escape(title)}\n"
        f"🔑 <b>Palabras clave actuales:</b> {html.escape(current_keywords)}\n\n"
        "Envía la nueva lista de palabras clave separadas por comas. Esto reemplazará las anteriores."
    )
    
    await update.message.reply_html(msg)
    return AWAITING_KEYWORDS_INPUT

async def keywords_receive_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    code = context.user_data.pop('kw_code')
    text = update.message.text
    kws = [k.strip().lower() for k in text.split(',') if k.strip()]
    
    data = context.bot_data['content_db'][code]
    data['keywords'] = kws
    
    context.application.create_task(ContentRepository.update_content_metadata(code, data))
    await update.message.reply_text(f"✅ Keywords actualizadas.")
    context.user_data.clear()
    raise ApplicationHandlerStop()

# --- REPORTES Y CATALOGO TXT ---

async def vistas_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id, context): return
    
    content_db = context.bot_data.get('content_db', {})
    if not content_db:
        await update.message.reply_text("Sin contenido.")
        return
        
    items = []
    for code, data in content_db.items():
        views = get_total_views(data)
        items.append((views, data.get('title', 'N/A')))
        
    # Ordenar por vistas descendente
    items.sort(key=lambda x: x[0], reverse=True)
    
    lines = ["📊 <b>Reporte de Vistas:</b>\n"]
    for v, t in items[:100]: # Top 100
        lines.append(f"• {v} - {html.escape(t)}")
        
    text = "\n".join(lines)
    if len(text) > 4000:
        f = io.BytesIO(text.encode('utf-8'))
        f.name = "vistas.txt"
        await update.message.reply_document(f)
    else:
        await update.message.reply_html(text)

async def top_vistas_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """(Super Admin) Muestra el contenido ordenado por vistas totales y envía un archivo .txt."""
    if not is_super_admin(update.effective_user.id, context): return
    await update.message.reply_text("Generando reporte de top vistas...")
    content_db = context.bot_data.get('content_db', {})
    if not content_db:
        await update.message.reply_text("No hay contenido para generar un reporte.")
        return

    report_txt_content = "🏆 Reporte de Top Vistas por Contenido 🏆\n======================================\n\n"

    # Separar por tipo y ordenar
    peliculas = sorted(
        [item for item in content_db.values() if item.get("type") == 'pelicula'],
        key=get_total_views,
        reverse=True
    )
    series = sorted(
        [item for item in content_db.values() if item.get("type") == 'serie'],
        key=get_total_views,
        reverse=True
    )

    if peliculas:
        report_txt_content += "--- 🎬 PELÍCULAS (Más Vistas) ---\n"
        for item in peliculas:
            language = get_content_language(item)
            total_views = get_total_views(item)
            title = item.get('title', 'N/A')
            report_txt_content += f"\n{title} ({language})\n"
            report_txt_content += f"   - 👁️ Vistas Totales: {total_views}\n"

    if series:
        report_txt_content += "\n--- 📺 SERIES (Más Vistas) ---\n"
        for item in series:
            language = get_content_language(item)
            total_views = get_total_views(item)
            title = item.get('title', 'N/A')
            report_txt_content += f"\n{title} ({language})\n"
            report_txt_content += f"   - 👁️ Vistas Totales: {total_views}\n"

    try:
        f = io.BytesIO(report_txt_content.encode('utf-8'))
        f.name = 'reporte_top_vistas.txt'
        await update.message.reply_document(f, caption="📊 Reporte de Top Vistas")
    except Exception as e:
        logger.error(f"Error generando top vistas: {e}")
        await update.message.reply_text("❌ Error generando el archivo.")

async def idiomas_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Genera reporte de idiomas (Texto resumen + TXT detallado)."""
    if not is_admin(update.effective_user.id, context): return
    
    content_db = context.bot_data.get('content_db', {})
    if not content_db:
        await update.message.reply_text("La base de datos está vacía.")
        return

    # Estructuras para agrupar
    movies_by_lang = {}
    series_by_lang = {}
    summary_counts = {}
    
    for data in content_db.values():
        c_type = data.get('type', 'pelicula') # Default a pelicula si falta
        lang = get_content_language(data)
        title = data.get('title', 'Sin Título')
        
        # Conteo general para resumen rápido
        summary_counts[lang] = summary_counts.get(lang, 0) + 1
        
        # Agrupación para archivo detallado
        if c_type == 'serie':
            if lang not in series_by_lang: series_by_lang[lang] = []
            series_by_lang[lang].append(title)
        else:
            if lang not in movies_by_lang: movies_by_lang[lang] = []
            movies_by_lang[lang].append(title)

    # 1. Enviar mensaje resumen (rápido)
    msg = "🗣 <b>Resumen de Idiomas Detectados:</b>\n\n"
    for l, c in sorted(summary_counts.items(), key=lambda x: x[1], reverse=True):
        msg += f"• {l}: {c}\n"
    
    await update.message.reply_html(msg)
    
    # 2. Generar y enviar TXT detallado
    await update.message.reply_text("📄 Generando lista detallada en archivo, por favor espera...")
    
    lines = ["REPORTE DE CONTENIDO POR IDIOMA", "="*35, ""]
    
    # Sección Películas
    lines.append("\n--- PELÍCULAS ---\n")
    if movies_by_lang:
        for lang in sorted(movies_by_lang.keys()):
            titles = sorted(movies_by_lang[lang])
            lines.append(f"[{lang}] ({len(titles)})")
            for t in titles:
                lines.append(f" • {t}")
            lines.append("")
    else:
        lines.append("(Sin películas)")
        
    # Sección Series
    lines.append("\n--- SERIES ---\n")
    if series_by_lang:
        for lang in sorted(series_by_lang.keys()):
            titles = sorted(series_by_lang[lang])
            lines.append(f"[{lang}] ({len(titles)})")
            for t in titles:
                lines.append(f" • {t}")
            lines.append("")
    else:
        lines.append("(Sin series)")

    # Enviar archivo
    try:
        f = io.BytesIO("\n".join(lines).encode('utf-8'))
        f.name = "idiomas_detalle.txt"
        await update.message.reply_document(f, caption="📂 Listado desglosado por tipo e idioma.")
    except Exception as e:
        logger.error(f"Error generando reporte idiomas: {e}")
        await update.message.reply_text("❌ Error generando el archivo.")

async def catalogotxt_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id, context): return
    
    content_db = context.bot_data.get('content_db', {})
    lines = []
    for code, data in content_db.items():
        lines.append(f"{data.get('title')} ({get_content_language(data)}) - Code: {code}")
        
    f = io.BytesIO("\n".join(sorted(lines)).encode('utf-8'))
    f.name = "catalogo_completo.txt"
    await update.message.reply_document(f, caption="📚 Catálogo Completo")

# --- EXPORTACIÓN COMPLETA Y DETALLADA (FASE 16) ---

async def exportar_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Exporta TODA la base de datos a un TXT hermoso y detallado con todas sus temporadas y videos."""
    if not is_admin(update.effective_user.id, context): return
    
    status_msg = await update.message.reply_text("⏳ Generando catálogo detallado completo... (Esto puede tomar unos segundos)")
    
    content_db = context.bot_data.get('content_db', {})
    if not content_db:
        await status_msg.edit_text("❌ La base de datos está vacía.")
        return
        
    lines = []
    lines.append("===========================================================")
    lines.append("           CATÁLOGO DETALLADO COMPLETO - FC PELIS          ")
    lines.append("===========================================================\n")
    
    peliculas = []
    series = []
    
    for code, data in content_db.items():
        if data.get('type') == 'pelicula':
            peliculas.append((code, data))
        else:
            series.append((code, data))
            
    # Ordenar alfabéticamente por título limpio para agrupar de forma lógica
    peliculas.sort(key=lambda x: clean_display_title(x[1].get('title', '')).lower())
    series.sort(key=lambda x: clean_display_title(x[1].get('title', '')).lower())
    
    # ------------------ PELÍCULAS ------------------
    lines.append("🎬 SECCIÓN: PELÍCULAS")
    lines.append("===========================================================")
    
    if not peliculas:
        lines.append("\n(No hay películas registradas)\n")
        
    for code, data in peliculas:
        title = clean_display_title(data.get('title', 'Sin Título'))
        lang = get_content_language(data)
        files = data.get('content_files', [])
        
        lines.append(f"\n🍿 PELÍCULA: {title}")
        lines.append(f"🆔 CÓDIGO: {code}")
        lines.append(f"🗣 IDIOMA: {lang}")
        lines.append(f"📁 ARCHIVOS: {len(files)}")
        
        for i, f in enumerate(files, 1):
            f_type = "PÓSTER" if f.get('type') == 'photo' else "VIDEO "
            qual = f" ({f.get('quality')})" if f.get('quality') and f.get('type') == 'video' else ""
            # Reemplazar los saltos de línea por un pipe ' | ' para que no rompan el formato TXT
            cap = (f.get('caption') or 'Sin nombre').replace('\n', ' | ')
            lines.append(f"   {i}. [{f_type}]{qual} {cap}")
        
        lines.append("-" * 60)
        
    # ------------------ SERIES ------------------
    lines.append("\n\n📺 SECCIÓN: SERIES")
    lines.append("===========================================================")
    
    if not series:
        lines.append("\n(No hay series registradas)\n")
        
    for code, data in series:
        title = clean_display_title(data.get('title', 'Sin Título'))
        lang = get_content_language(data)
        files = data.get('content_files', [])
        
        lines.append(f"\n📺 SERIE: {title}")
        lines.append(f"🆔 CÓDIGO: {code}")
        lines.append(f"🗣 IDIOMA: {lang}")
        lines.append(f"📁 TOTAL DE ARCHIVOS: {len(files)}")
        
        seasons = get_series_seasons(files)
        
        if not seasons:
            # Mega-series sin estructura de temporadas
            lines.append("\n   --- Capítulos ---")
            for i, f in enumerate(files, 1):
                f_type = "PÓSTER" if f.get('type') == 'photo' else "VIDEO "
                qual = f" ({f.get('quality')})" if f.get('quality') and f.get('type') == 'video' else ""
                cap = (f.get('caption') or 'Sin nombre').replace('\n', ' | ')
                lines.append(f"      {i}. [{f_type}]{qual} {cap}")
        else:
            # Estructura formal de temporadas
            for s_num in sorted(seasons.keys()):
                s_files = seasons[s_num]
                lines.append(f"\n   --- Temporada {s_num} ({len(s_files)} archivos) ---")
                for i, f in enumerate(s_files, 1):
                    f_type = "PÓSTER" if f.get('type') == 'photo' else "VIDEO "
                    qual = f" ({f.get('quality')})" if f.get('quality') and f.get('type') == 'video' else ""
                    cap = (f.get('caption') or 'Sin nombre').replace('\n', ' | ')
                    lines.append(f"      {i}. [{f_type}]{qual} {cap}")
                    
        lines.append("-" * 60)
        
    text_content = "\n".join(lines)
    
    try:
        f = io.BytesIO(text_content.encode('utf-8'))
        fecha = datetime.datetime.now().strftime("%Y-%m-%d")
        f.name = f"Catalogo_Detallado_FC_Pelis_{fecha}.txt"
        
        await update.message.reply_document(
            document=f, 
            caption="📚 <b>Catálogo Detallado Completo</b>\n\nAquí tienes el reporte formateado con todas las películas, series, temporadas, videos y sus descripciones completas.", 
            parse_mode='HTML'
        )
        await status_msg.delete()
    except Exception as e:
        logger.error(f"Error generando exportar_command: {e}")
        await status_msg.edit_text("❌ Hubo un error al generar el archivo detallado.")


# --- ENVÍO MANUAL (FASE 4) ---

async def enviar_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_admin(update.effective_user.id, context): return ConversationHandler.END
    context.user_data.clear() # Limpiar estado
    await update.message.reply_text("Envía el ID del usuario.")
    return AWAITING_ENVIAR_ID

async def enviar_receive_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        uid = int(update.message.text)
        context.user_data['enviar_uid'] = uid
        await update.message.reply_text("Ahora envía el código del contenido o el enlace.")
        return AWAITING_ENVIAR_CODE
    except:
        await update.message.reply_text("ID inválido.")
        return AWAITING_ENVIAR_ID

async def enviar_receive_code(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    
    # FASE 10: Extracción Inteligente de Enlaces
    match = re.search(r'(?:start=|^|/ver_)([a-f0-9]{10})\b', text.lower())
    code = match.group(1) if match else text
    
    uid = context.user_data.get('enviar_uid')
    content_db = context.bot_data.get('content_db', {})
    
    if code not in content_db:
        await update.message.reply_text("❌ Código no encontrado.")
        return AWAITING_ENVIAR_CODE
        
    data = content_db[code]
    title = data.get('title', 'Título')
    lang = get_content_language(data)
    
    # FASE 4: Botones Comerciales Interactivos
    keyboard = [
        [InlineKeyboardButton("🔒 Con restricción", callback_data=f"env_rest_yes_{uid}_{code}")],
        [InlineKeyboardButton("🔓 Sin restricción", callback_data=f"env_rest_no_{uid}_{code}")],
        [InlineKeyboardButton("🔥 Servicio Adquirido (VIP)", callback_data=f"env_rest_vip_{uid}_{code}")]
    ]
    
    await update.message.reply_html(
        f"🚀 <b>Preparando envío...</b>\n\n"
        f"🎬 <b>Contenido:</b> {html.escape(title)}\n"
        f"🗣 <b>Idioma:</b> {html.escape(lang)}\n"
        f"👤 <b>Destinatario:</b> <code>{uid}</code>\n\n"
        f"¿Cómo deseas enviar este contenido?",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    
    return ConversationHandler.END

# --- GESTIÓN GENERAL ---

async def delcontenido_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    
    # Soporte para borrado directo vía Quick Action (Fase 10)
    if update.callback_query:
        code = update.callback_query.data.split('_')[2]
        msg_target = update.callback_query.message
    else:
        if not context.args: 
            await update.effective_message.reply_text("Uso: /delcontenido <code>")
            return
        code = context.args[0]
        msg_target = update.effective_message
        
    content_db = context.bot_data.get('content_db', {})
    
    if code in content_db:
        data = content_db.pop(code)
        t = data.get('title', 'N/A')
        posts = data.get('channel_post_ids', [])
        
        status_msg = await msg_target.reply_text("⏳ Eliminando contenido y limpiando canales...")
        
        deleted_count = 0
        for p in posts:
            try:
                cid = p.get('chat_id') if isinstance(p, dict) else MAIN_CHANNEL_ID
                mid = p.get('message_id') if isinstance(p, dict) else p
                await context.bot.delete_message(chat_id=cid, message_id=mid)
                deleted_count += 1
                await asyncio.sleep(0.05) # Para no hacer flood a Telegram
            except Exception as e:
                logger.warning(f"No se pudo borrar mensaje {mid} en chat {cid}: {e}")
        
        context.application.create_task(ContentRepository.delete_content(code))
        await status_msg.edit_text(
            f"✅ <b>Eliminado:</b> {html.escape(t)} (<code>{code}</code>)\n"
            f"🗑 <b>Pósters borrados de los canales:</b> {deleted_count}",
            parse_mode='HTML'
        )
    else:
        await update.effective_message.reply_text("❌ No encontrado.")

async def vacios_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Muestra el contenido que no tiene NINGÚN video subido (atascado en procesando)."""
    if not is_admin(update.effective_user.id, context): return
    
    empty = []
    for c, d in context.bot_data.get('content_db', {}).items():
        files = d.get('content_files', [])
        # Revisamos si tiene al menos 1 archivo que sea de tipo video
        has_video = any(f.get('type') == 'video' for f in files)
        
        if not has_video:
            raw_title = d.get('title', 'Sin Título')
            clean_title = clean_display_title(raw_title)
            
            c_type_raw = d.get('type', 'desconocido')
            c_type_str = "Película" if c_type_raw == "pelicula" else "Serie" if c_type_raw == "serie" else c_type_raw.capitalize()
            
            lang = get_content_language(d)
            empty.append(f"▪️ {html.escape(clean_title)} ({c_type_str}) ({html.escape(lang)}) - /addmedia_{c}")
            
    if empty:
        msg = "🗑️ <b>Contenido Sin Videos (Vacío/Procesando):</b>\n\n" + "\n".join(empty)
        await update.message.reply_html(msg)
    else:
        await update.message.reply_text("✅ Todo el contenido tiene al menos un video disponible.")

async def fallidos_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Busca series que no tienen formato de temporada (no se pueden cobrar por partes)."""
    if not is_admin(update.effective_user.id, context): return
    
    content_db = context.bot_data.get('content_db', {})
    failed_series = []
    
    for code, data in content_db.items():
        if data.get('type') != 'serie':
            continue
            
        files = data.get('content_files', [])
        if not files:
            continue # Ignorar vacías, para eso está /vacios
            
        has_season_marker = False
        for f in files:
            caption = f.get('caption') or ''
            if f.get('type') == 'photo':
                if re.search(r'(?i)temporada\s+(\d+)', caption):
                    has_season_marker = True
                    break
            elif f.get('type') == 'video':
                if re.search(r'(?i)(?:S|T)(\d+)[^A-Z0-9]*(?:E|C|EP)(\d+)', caption):
                    has_season_marker = True
                    break
                    
        if not has_season_marker:
            raw_title = data.get('title', 'Sin Título')
            clean_title = clean_display_title(raw_title)
            failed_series.append((code, clean_title, get_content_language(data)))
            
    if not failed_series:
        await update.message.reply_text("✅ ¡Excelente! Todas las series están correctamente formateadas por temporadas.")
        return
        
    lines = [
        "⚠️ <b>Series con formato de temporada no detectado:</b>",
        "<i>Estas series se entregarán completas por 1 solo acortador. Edítalas para separarlas por temporada.</i>\n"
    ]
    
    for code, title, lang in failed_series:
        lines.append(f"▪️ <b>{html.escape(title)}</b> (Serie) ({html.escape(lang)})")
        lines.append(f"   ⚙️ Ver: <code>/contenido {code}</code>")
        lines.append(f"   🗑 Borrar: <code>/delcontenido {code}</code>\n")
        
    text = "\n".join(lines)
    if len(text) > 4000:
        f = io.BytesIO(text.replace('<b>', '').replace('</b>', '').replace('<code>', '').replace('</code>', '').replace('<i>', '').replace('</i>', '').encode('utf-8'))
        f.name = "series_fallidas.txt"
        await update.message.reply_document(f, caption=f"⚠️ {len(failed_series)} series sin formato de temporada.")
    else:
        await update.message.reply_html(text)

async def checar_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Busca series a las que les falten capítulos en su ÚLTIMA temporada."""
    if not is_admin(update.effective_user.id, context): return
    
    await update.message.reply_text("🔍 Revisando series incompletas...")
    
    content_db = context.bot_data.get('content_db', {})
    incompletes = []
    
    from handlers.user.start import get_series_seasons, get_season_expected_caps
    
    for code, data in content_db.items():
        if data.get('type') != 'serie': continue
        
        files = data.get('content_files', [])
        seasons = get_series_seasons(files)
        if not seasons: continue
        
        # Checamos SOLO la temporada más alta (la última)
        last_s_num = max(seasons.keys())
        expected = get_season_expected_caps(files, last_s_num)
        uploaded = len([f for f in seasons[last_s_num] if f['type'] == 'video'])
        
        if 0 < uploaded < expected:
            lang = get_content_language(data)
            raw_title = data.get('title', 'Sin Título')
            clean_title = clean_display_title(raw_title)
            
            incompletes.append(f"▪️ <b>{html.escape(clean_title)}</b> (Serie) ({html.escape(lang)})\n   T{last_s_num}: {uploaded}/{expected} caps - <code>/addmedia_{code}</code>")
            
    if not incompletes:
        await update.message.reply_text("✅ Todas las series están al día con sus capítulos declarados.")
        return
        
    report = "⚠️ <b>Series con Temporadas Incompletas:</b>\n\n" + "\n\n".join(incompletes)
    
    if len(report) > 4000:
        f = io.BytesIO(report.replace('<b>', '').replace('</b>', '').replace('<code>', '').replace('</code>', '').encode('utf-8'))
        f.name = "series_incompletas.txt"
        await update.message.reply_document(f, caption="⚠️ Reporte de series incompletas")
    else:
        await update.message.reply_html(report)

# --- FINALIZAR SERIES ---

async def finalizar_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id, context): return
    if not context.args:
        await update.message.reply_text("Uso: /finalizar <code>")
        return
    await _finalize_logic(update, context, context.args[0])

async def finalizar_shortcut_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id, context): return
    code = update.callback_query.data.replace('/finalizar_', '')
    await _finalize_logic(update, context, code)

async def finalizar_text_shortcut(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Maneja comandos tipo /finalizar_CODIGO escritos como texto."""
    if not is_admin(update.effective_user.id, context): return
    code = context.matches[0].group(1)
    await _finalize_logic(update, context, code)

async def _finalize_logic(update: Update, context: ContextTypes.DEFAULT_TYPE, code: str):
    message = update.effective_message
    content_db = context.bot_data.get('content_db', {})
    
    if code not in content_db:
        await message.reply_text("❌ No encontrado.")
        return
        
    data = content_db[code]
    if data.get('type') != 'serie':
        await message.reply_text("❌ Solo series.")
        return
    
    # 1. VERIFICAR SI YA ESTÁ FINALIZADA
    if data.get('is_finished', False):
        title = data.get('title', 'Desconocido')
        await message.reply_text(f"⚠️ La serie '{html.escape(title)}' ya estaba marcada como finalizada.")
        return

    # 2. MARCAR COMO FINALIZADA
    data['is_finished'] = True
    context.application.create_task(ContentRepository.finalize_series(code, True))
    
    # 3. ACTUALIZAR POSTS EN CANAL
    posts = data.get('channel_post_ids', [])
    updated = 0
    if posts:
        import re
        cap = data.get('poster_caption', '')
        new_cap = re.sub(r'Serie en emisión', 'Serie Finalizada', cap, flags=re.IGNORECASE)
        final_cap = add_signature_to_caption(new_cap)
        data['poster_caption'] = new_cap 
        
        bot_user = (await context.bot.get_me()).username
        kb = [[InlineKeyboardButton("Ver Serie", url=f"https://t.me/{bot_user}?start={code}")]]
        
        for p in posts:
            try:
                cid = p.get('chat_id') if isinstance(p, dict) else MAIN_CHANNEL_ID
                mid = p.get('message_id') if isinstance(p, dict) else p
                
                await context.bot.edit_message_caption(
                    chat_id=cid, message_id=mid, caption=final_cap, 
                    reply_markup=InlineKeyboardMarkup(kb), parse_mode='HTML'
                )
                updated += 1
            except Exception as e:
                logger.warning(f"No se pudo actualizar post {mid}: {e}")
            
    await message.reply_text(f"✅ La serie '{html.escape(data.get('title', ''))}' ha sido marcada como finalizada. Se actualizaron {updated} publicaciones en el canal.")

async def consultaseries_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id, context): return
    
    await update.message.reply_text("Buscando series en emisión...")
    
    ongoing_tuples = []
    content_db = context.bot_data.get('content_db', {})
    
    for c, d in content_db.items():
        if d.get('type') == 'serie' and not d.get('is_finished'):
            raw_title = d.get('title', 'Sin Título')
            clean_title = clean_display_title(raw_title)
            
            lang = html.escape(get_content_language(d))
            line = f"▪️ {html.escape(clean_title)} (Serie) ({lang}) - /finalizar_{c}"
            ongoing_tuples.append((clean_title, line))
            
    if not ongoing_tuples:
        await update.message.reply_text("✅ No hay series en emisión.")
        return

    # ORDENAR ALFABÉTICAMENTE
    ongoing_tuples.sort(key=lambda x: x[0].lower())
    ongoing_lines = [x[1] for x in ongoing_tuples]

    total_series = len(ongoing_lines)
    header = f"📺 <b>Series en Emisión ({total_series})</b>\n\n"
    message_chunk = header
    
    for line in ongoing_lines:
        if len(message_chunk) + len(line) > 4000:
            await update.message.reply_html(message_chunk)
            message_chunk = ""
        message_chunk += line + "\n"
        
    if message_chunk.strip():
        await update.message.reply_html(message_chunk)

# --- UTILS EXTRAS: RIDIOMA (CORREGIDO) ---

async def ridioma_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Inicia la revisión de idioma y bloquea la búsqueda general."""
    if not is_admin(update.effective_user.id, context): return ConversationHandler.END
    
    context.user_data.clear() # Limpiar estado
    context.user_data['ridioma_active'] = True # Activar bloqueo de búsqueda
    
    await update.message.reply_text("Envía el código o texto para detectar idioma.")
    return AWAITING_RIDIOMA_CODE

# --- INICIO: FUNCIÓN AUXILIAR PARA LIMPIAR FLAG ---
async def _clear_ridioma_flag(context: ContextTypes.DEFAULT_TYPE):
    """Limpia el flag de ridioma después de un tiempo."""
    user_data = context.job.data
    if user_data:
        user_data.pop('ridioma_active', None)
# --- FIN ---

async def ridioma_receive_code(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Recibe texto, detecta idioma y responde solo con texto."""
    text_input = update.message.text.strip()
    content_db = context.bot_data.get('content_db', {})
    
    # 1. Intentar buscar por código en la BD
    data = content_db.get(text_input)
    
    if data:
        title = data.get('title', 'Sin Título')
        lang = get_content_language(data)
        # Formato solicitado
        await update.message.reply_text(
            f"🎬 Contenido: {html.escape(title)}\n"
            f"🗣️ Idioma Detectado: {html.escape(lang)}"
        )
    else:
        # 2. Si no es código, intentar detectar desde el texto (formato caption)
        l = extract_language_from_caption(text_input)
        if l != "No especificado":
            await update.message.reply_text(
                f"🎬 Contenido: (Texto detectado)\n"
                f"🗣️ Idioma Detectado: {html.escape(l)}"
            )
        else:
            await update.message.reply_text("❌ No encontrado en BD y no se detectó idioma en el texto.")
    
    context.job_queue.run_once(_clear_ridioma_flag, 3, data=context.user_data)
    
    return ConversationHandler.END

async def editar_caption_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Edita caption de un post en respuesta."""
    if not is_admin(update.effective_user.id, context): return
    if not update.message.reply_to_message: return
    
    new_text = " ".join(context.args) if context.args else ""
    if not new_text: return
    
    reply = update.message.reply_to_message
    code = None
    if reply.reply_markup:
        try:
            url = reply.reply_markup.inline_keyboard[0][0].url
            if 'start=' in url: code = url.split('start=')[1]
        except: pass
        
    if code and code in context.bot_data.get('content_db', {}):
        data = context.bot_data['content_db'][code]
        data['poster_caption'] = new_text
        context.application.create_task(ContentRepository.update_content_metadata(code, data))
        
        try:
            await context.bot.edit_message_caption(
                chat_id=reply.chat.id, message_id=reply.message_id,
                caption=add_signature_to_caption(new_text),
                reply_markup=reply.reply_markup
            )
            await update.message.reply_text("✅ Editado.")
        except Exception as e:
            await update.message.reply_text(f"Error: {e}")

# =========================================================================
# FASE 3, FASE 4 Y FASE 10: MANEJADORES DE CALLBACKS PARA BOTONES INLINE
# =========================================================================

async def handle_enviar_opciones(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Procesa los botones de envío manual comercial (FASE 4)."""
    query = update.callback_query
    data = query.data
    await query.answer()
    
    # Formato: env_rest_{type}_{uid}_{code}
    parts = data.split('_')
    env_type = parts[2] # yes, no, vip
    uid = int(parts[3])
    code = parts[4]
    
    await query.message.delete()
    
    content_db = context.bot_data.get('content_db', {})
    if code not in content_db:
        await query.message.reply_text("❌ Contenido no encontrado en la base de datos.")
        return
        
    c_data = content_db[code]
    title = c_data.get('title', 'Título')
    
    # Determinar si liberamos o bloqueamos el reenvío
    force_unrestrict = (env_type in ['no', 'vip'])
    
    if env_type == 'vip':
        vip_msg = (
            "💎 <b>¡Aquí tienes tu pedido VIP!</b> 💎\n\n"
            "Gracias por utilizar nuestro sistema de compra prioritaria. Tu solicitud ha sido procesada con éxito.\n\n"
            "🔓 <b>Beneficio Exclusivo:</b> Como adquiriste este servicio, tienes permiso total para reenviar y compartir este contenido libremente. ¡Disfrútalo!"
        )
        try:
            await context.bot.send_message(chat_id=uid, text=vip_msg, parse_mode='HTML')
        except Exception as e:
            logger.error(f"Error enviando msg VIP a {uid}: {e}")

    try:
        # Enviar Póster
        await context.bot.send_photo(
            chat_id=uid, 
            photo=c_data['poster_file_id'], 
            caption=add_signature_to_caption(c_data.get('poster_caption')),
            parse_mode='HTML',
            protect_content=not force_unrestrict
        )
        # Enviar Archivos 
        await send_content_with_tracking(
            context, uid, code, c_data['content_files'], 0, title, force_unrestrict=force_unrestrict
        )
        await query.message.reply_text("✅ Operación de envío finalizada en segundo plano.")
    except Exception as e:
        await query.message.reply_text(f"❌ Error al iniciar el envío a {uid}: {e}")

async def handle_pelicula_update_notification(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Procesa los botones de actualización de películas y notifica al canal (FASE 3)."""
    query = update.callback_query
    data = query.data
    await query.answer()
    
    # Formato: upd_peli_{accion}_{code}
    parts = data.split('_')
    action = parts[2] # error, calidad, nada
    code = parts[3]
    
    await query.message.delete()
    
    if action == 'nada':
        await query.message.reply_text("✅ Archivos añadidos. Operación finalizada sin notificar al canal.")
        return
        
    content_db = context.bot_data.get('content_db', {})
    if code not in content_db:
        await query.message.reply_text("❌ Error: Código no encontrado en BD.")
        return
        
    c_data = content_db[code]
    title = c_data.get('title', 'Sin Título')
    lang = get_content_language(c_data)
    bot_user = (await context.bot.get_me()).username
    
    if action == 'error':
        msg = (
            f"¡Actualización de '<b>{html.escape(title)}</b>'!\n"
            f"🗣 Idioma: {html.escape(lang)}\n"
            f"Se corrigió un error reportado.\n\n"
            f"👇\nhttps://t.me/{CHANNEL_USERNAME.lstrip('@')}\n{CHANNEL_USERNAME}"
        )
    elif action == 'calidad':
        msg = (
            f"¡Actualización de '<b>{html.escape(title)}</b>'!\n"
            f"🗣 Idioma: {html.escape(lang)}\n"
            f"La calidad de la película fue mejorada, continúa siendo grabada de cine.\n\n"
            f"👇\nhttps://t.me/{CHANNEL_USERNAME.lstrip('@')}\n{CHANNEL_USERNAME}"
        )
        
    kb = [[InlineKeyboardButton("Ver Película", url=f"https://t.me/{bot_user}?start={code}")]]
    
    # --- NUEVO: GUARDAR ID DEL POST DE ACTUALIZACIÓN EN TODOS LOS CANALES ---
    posts = c_data.get('channel_post_ids', [])
    success_count = 0
    
    for cid in BROADCAST_CHANNEL_IDS:
        try:
            sent_msg = await context.bot.send_photo(
                chat_id=cid,
                photo=c_data['poster_file_id'],
                caption=msg,
                parse_mode='HTML',
                reply_markup=InlineKeyboardMarkup(kb)
            )
            
            posts.append({
                "chat_id": cid,
                "message_id": sent_msg.message_id
            })
            success_count += 1
            
        except Exception as e:
            logger.error(f"Error notificando película {code} al canal {cid}: {e}")
            
    if success_count > 0:
        c_data['channel_post_ids'] = posts
        context.application.create_task(ContentRepository.update_content_metadata(code, c_data))
        await query.message.reply_text(f"✅ Actualización notificada exitosamente en {success_count} canales.")
    else:
        await query.message.reply_text("❌ Error notificando a los canales.")

async def quick_action_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Enruta el botón 'Añadir Media' al flujo de conversación."""
    query = update.callback_query
    await query.answer()
    code = query.data.split('_')[2]
    # Ahora sí, llamamos directamente a la función que está en ESTE archivo
    return await _init_addmedia(update, context, code)

# --- EDICIÓN DE ACTORES ---
AWAITING_ACTORES_CODE = 40
AWAITING_ACTORES_INPUT = 41

async def actores_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Inicia la edición manual de actores."""
    if not is_admin(update.effective_user.id, context): return ConversationHandler.END
    context.user_data.clear() # Limpiar estado
    await update.message.reply_text("Por favor, envía el código del contenido al que quieres añadir o editar actores.\nUsa /cancel para abortar.")
    return AWAITING_ACTORES_CODE

async def actores_shortcut(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Atajo para /actores_codigo."""
    if not is_admin(update.effective_user.id, context): return ConversationHandler.END
    context.user_data.clear()
    code = context.matches[0].group(1)
    return await _init_actores(update, context, code)

async def actores_receive_code(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Recibe el código y muestra los actores actuales."""
    code = update.message.text.strip()
    return await _init_actores(update, context, code)

async def _init_actores(update: Update, context: ContextTypes.DEFAULT_TYPE, code: str) -> int:
    content_db = context.bot_data.get('content_db', {})

    if code not in content_db:
        await update.effective_message.reply_text("❌ Código no encontrado. Intenta de nuevo o usa /cancel.")
        return AWAITING_ACTORES_CODE
    
    context.user_data['actores_code'] = code
    
    data = content_db[code]
    title = data.get('title', 'Sin Título')
    current_actors = ", ".join(data.get('actors', []))
    if not current_actors:
        current_actors = "(Ninguno)"
        
    msg = (
        f"✅ <b>Contenido:</b> {html.escape(title)}\n"
        f"🎭 <b>Actores actuales:</b> {html.escape(current_actors)}\n\n"
        "Envía la nueva lista de actores separados por comas. Esto reemplazará la anterior.\n"
        "Ej: <code>Millie Bobby Brown, Finn Wolfhard</code>"
    )
    
    await update.effective_message.reply_html(msg)
    return AWAITING_ACTORES_INPUT

async def actores_receive_input(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Recibe la lista y la guarda."""
    code = context.user_data.pop('actores_code')
    text = update.message.text
    actores = [a.strip() for a in text.split(',') if a.strip()]
    
    data = context.bot_data['content_db'][code]
    data['actors'] = actores
    
    context.application.create_task(ContentRepository.update_content_metadata(code, data))
    await update.message.reply_text(f"✅ Se guardaron {len(actores)} actores exitosamente.")
    context.user_data.clear()
    raise ApplicationHandlerStop()