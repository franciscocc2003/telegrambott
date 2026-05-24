import re
import logging
import html
import io
from collections import defaultdict
from telegram import Update
from telegram.ext import ContextTypes, ConversationHandler

from config.constants import (
    UPLOAD_TRIGGER_REGEX,
    RESOLUTION_LINE_REGEX,
    AWAITING_KEYWORDS,
    AWAITING_ACTORS,
    AWAITING_CONTENT,
    AWAITING_PRELOAD_CONTENT,
    AWAITING_PRELOAD_KEYWORDS,
    AWAITING_PRELOAD_ACTORS
)
from utils.helpers import (
    clean_caption_mentions, 
    remove_accents, 
    extract_language_from_caption, 
    get_content_language, 
    get_resolution_label,
    add_signature_to_caption 
)
from handlers.user.start import is_admin, is_super_admin

logger = logging.getLogger(__name__)


# ==============================================================
# FASE 6: ALGORITMO MULTI-TEMPORADA INTELIGENTE
# ==============================================================

async def _generate_and_send_report(update: Update, title: str, report_text: str):
    """Envía el reporte de organización de temporadas."""
    if not report_text:
        return
        
    full_report = f"✅ <b>Reporte de Organización Inteligente:</b>\n🎬 {html.escape(title)}\n\n{report_text}"
    
    if len(full_report) > 4000:
        f = io.BytesIO(full_report.replace('<b>', '').replace('</b>', '').encode('utf-8'))
        safe_title = re.sub(r'\W+', '_', title)
        f.name = f"reporte_temporadas_{safe_title}.txt"
        await update.message.reply_document(f, caption=f"✅ Reporte de organización para {html.escape(title)}")
    else:
        await update.message.reply_html(full_report)

def smart_sort_series_files(files: list) -> tuple[list, str]:
    """
    Algoritmo Fase 6: Organiza posters y videos por temporadas.
    Retorna la lista ordenada y el texto del reporte.
    """
    season_posters = {}
    other_photos = []
    videos_with_id = []
    videos_without_id = []
    
    # 1. Clasificar archivos
    for f in files:
        caption = f.get('caption', '')
        if f['type'] == 'photo':
            # Buscar "Temporada X"
            m_season = re.search(r'(?i)temporada\s+(\d+)', caption)
            if m_season:
                s_num = int(m_season.group(1))
                f['temp_season_num'] = s_num
                # Buscar "Capítulos: Y"
                m_caps = re.search(r'(?i)cap[íi]tulos?:\s+(\d+)', caption)
                f['temp_expected_caps'] = int(m_caps.group(1)) if m_caps else 0
                season_posters[s_num] = f
            else:
                other_photos.append(f)
        elif f['type'] == 'video':
            # Buscar S01E07, T02C01, s1ep5, etc.
            m_ep = re.search(r'(?i)(?:S|T)(\d+)[^A-Z0-9]*(?:E|C|EP)(\d+)', caption)
            if m_ep:
                f['temp_season_num'] = int(m_ep.group(1))
                f['temp_ep_num'] = int(m_ep.group(2))
                videos_with_id.append(f)
            else:
                videos_without_id.append(f)
                
    # Si no hay posters de temporada ni videos con ID explícito, devolvemos intacto (Mantiene compatibilidad original)
    if not season_posters and not videos_with_id:
        return files, ""
        
    season_videos = defaultdict(list)
    
    # 2. Agrupar videos con ID explícito
    for v in videos_with_id:
        season_videos[v['temp_season_num']].append(v)
        
    # 3. Agrupar videos sin ID (Chunking basado en los posters)
    sorted_poster_seasons = sorted(list(season_posters.keys()))
    idx = 0
    for s_num in sorted_poster_seasons:
        expected = season_posters[s_num]['temp_expected_caps']
        if expected > 0:
            chunk = videos_without_id[idx : idx + expected]
            season_videos[s_num].extend(chunk)
            idx += expected
            
    unassigned_videos = videos_without_id[idx:]
    
    # 4. Ensamblar lista final y crear reporte
    final_list = []
    final_list.extend(other_photos) # Fotos genéricas van primero (ej. banners extra)
    
    report_lines = []
    all_seasons = set(season_posters.keys()).union(set(season_videos.keys()))
    
    for s_num in sorted(all_seasons):
        s_report = [f"🎬 <b>Temporada {s_num}</b>"]
        
        if s_num in season_posters:
            p = season_posters[s_num]
            p.pop('temp_season_num', None)
            p.pop('temp_expected_caps', None)
            final_list.append(p)
            
        s_vids = season_videos[s_num]
        s_vids.sort(key=lambda x: x.get('temp_ep_num', 9999)) # Ordenar por episodio
        
        s_report.append(f"🎞️ Total capítulos: {len(s_vids)}")
        
        for v in s_vids:
            v.pop('temp_season_num', None)
            v.pop('temp_ep_num', None)
            final_list.append(v)
            cap_line = v.get('caption', 'Sin nombre').split('\n')[0]
            s_report.append(f" ▪️ {html.escape(cap_line)}")
            
        report_lines.append("\n".join(s_report))
        
    # 5. Agregar videos sobrantes al final
    for v in unassigned_videos:
        v.pop('temp_season_num', None)
        v.pop('temp_ep_num', None)
        final_list.append(v)
        
    if unassigned_videos:
        s_report = [f"❓ <b>Videos sin asignar a temporada</b>", f"🎞️ Total: {len(unassigned_videos)}"]
        for v in unassigned_videos:
            cap_line = v.get('caption', 'Sin nombre').split('\n')[0]
            s_report.append(f" ▪️ {html.escape(cap_line)}")
        report_lines.append("\n".join(s_report))
        
    return final_list, "\n\n".join(report_lines)

# ==============================================================


# --- UTILIDADES LOCALES Y VALIDACIÓN ---

def validate_item_length(item: dict) -> tuple[bool, int]:
    """
    Calcula de forma exacta si el texto final superará el límite de Telegram
    tomando en cuenta si se añadieron videos o no.
    """
    has_videos = any(f.get('type') == 'video' for f in item.get('content_files', []))
    base_caption = item.get('original_poster', {}).get('caption', '')
    
    if not has_videos:
        base_caption = re.sub(r'(?i)Pel[íi]cula ya disponible\.?', 'Película se esta procesando.', base_caption)
        base_caption = re.sub(r'(?i)Serie ya disponible\.?', 'Serie se esta procesando.', base_caption)
    else:
        base_caption = re.sub(r'(?i)Pel[íi]cula se esta procesando\.?', 'Película ya disponible.', base_caption)
        base_caption = re.sub(r'(?i)Serie se esta procesando\.?', 'Serie ya disponible.', base_caption)
        
    final_caption = add_signature_to_caption(base_caption)
    return len(final_caption) <= 1024, len(final_caption)

async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Cancela cualquier conversación activa."""
    if context.user_data.get('checking_resolution'):
        context.user_data['checking_resolution'] = False
        await update.message.reply_text("Modo de revisión de resolución desactivado.")

    context.user_data.clear()
    await update.message.reply_text("Operación cancelada.")
    return ConversationHandler.END

# --- FLUJO PRINCIPAL DE CARGA (SINGLE UPLOAD) ---

async def start_upload(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Inicia el flujo de carga al recibir un póster con #pelicula o #serie."""
    if not is_admin(update.effective_user.id, context):
        return ConversationHandler.END

    # Desactivar modo chequeo si estaba activo
    if context.user_data.get('checking_resolution'):
        context.user_data['checking_resolution'] = False
        await update.message.reply_text("Modo de revisión desactivado por nueva carga.")

    message = update.message
    original_caption = message.caption or ""
    
    # Limpieza inicial
    cleaned_caption = clean_caption_mentions(original_caption)

    normalized_caption = remove_accents(cleaned_caption.lower())
    
    if '#pelicula' not in normalized_caption and '#serie' not in normalized_caption:
        return ConversationHandler.END

    content_type = 'pelicula' if '#pelicula' in normalized_caption else 'serie'
    
    # Extraer Título (Busca después de 🎬 o »)
    title_match = re.search(r'[🎬»]\s*(.*?)(?:\n|📅)', cleaned_caption)
    new_title = title_match.group(1).strip() if title_match else "Título no encontrado"
    new_language = extract_language_from_caption(cleaned_caption)

    if new_title == "Título no encontrado":
        await message.reply_text("❌ No detecté el título. Asegúrate de usar 🎬 o » antes del nombre.")
        return ConversationHandler.END

    # Verificar duplicados en la caché (RAM)
    content_db = context.bot_data.get('content_db', {})
    for code, data in content_db.items():
        existing_title = data.get('title', '').strip()
        existing_lang = get_content_language(data)

        if (existing_title.lower() == new_title.lower() and
            data.get('type') == content_type and
            existing_lang.lower() == new_language.lower()):

            await message.reply_html(
                f"❌ Este contenido ya existe.\n\n"
                f"<b>Título:</b> {html.escape(existing_title)}\n"
                f"<b>Código:</b> <code>{code}</code>\n\n"
                "Usa /addmedia para añadir archivos.",
            )
            return ConversationHandler.END

    # Inicializar estado de carga, GUARDANDO CHAT_ID Y MESSAGE_ID PARA LA PARADA DE EMERGENCIA
    context.user_data['new_content'] = {
        'admin_id': update.effective_user.id,
        'original_poster': {
            'file_id': message.photo[-1].file_id, 
            'caption': cleaned_caption,
            'message_id': message.message_id,
            'chat_id': message.chat_id
        },
        'type': content_type,
        'title': new_title,
        'language': new_language,
        'content_files': [],
        'is_locked': False,
        'resolution_detected': False,
        'pending_subscribers': [],
        'keywords': [],
        'actors': [],  # <--- AQUÍ SE INICIALIZA LA LISTA DE ACTORES
        'is_finished': False if content_type == 'serie' else None
    }
    
    await message.reply_html(
        f"✅ Póster para \"<b>{html.escape(new_title)}</b>\" ({new_language}) recibido.\n\n"
        "Envía las <b>palabras clave</b> (separadas por comas).\n"
        "Ej: <code>acción, marvel, 2024</code>\n\n"
        "Usa /skip para saltar."
    )
    return AWAITING_KEYWORDS

async def receive_keywords(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Recibe las palabras clave."""
    if 'new_content' not in context.user_data:
        await update.message.reply_text("⚠️ Error de estado. Inicia de nuevo.")
        return ConversationHandler.END

    text = update.message.text
    if text.lower() != '/skip':
        keywords = [kw.strip().lower() for kw in text.split(',') if kw.strip()]
        context.user_data['new_content']['keywords'] = keywords
        await update.message.reply_html(f"✅ <b>{len(keywords)}</b> palabras clave añadidas.")
    else:
        await update.message.reply_text("✅ Palabras clave omitidas.")

    # --- AQUÍ AHORA PEDIMOS LOS ACTORES ---
    await update.message.reply_html(
        "🎭 Ahora envía los <b>Actores Principales</b> separados por comas.\n"
        "Ej: <code>Tom Holland, Zendaya</code>\n"
        "Usa /skip para saltar."
    )
    return AWAITING_ACTORS

async def receive_actors(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Recibe los actores."""
    if 'new_content' not in context.user_data:
        await update.message.reply_text("⚠️ Error de estado. Inicia de nuevo.")
        return ConversationHandler.END

    text = update.message.text
    if text.lower() != '/skip':
        actors = [a.strip() for a in text.split(',') if a.strip()]
        context.user_data['new_content']['actors'] = actors
        await update.message.reply_html(f"✅ <b>{len(actors)}</b> actores añadidos.")
    else:
        await update.message.reply_text("✅ Actores omitidos.")

    await update.message.reply_text("Ahora envía los videos o fotos. Usa /fin al terminar.")
    return AWAITING_CONTENT

async def receive_content(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Recibe archivos multimedia y detecta resolución automáticamente."""
    message = update.message
    cleaned_caption = clean_caption_mentions(message.caption)
    
    # Verificación de tamaño para archivos secundarios
    if len(cleaned_caption) > 1024:
        await message.reply_html("❌ <b>Error:</b> El texto de este archivo supera los 1024 caracteres. Recórtalo y envíalo de nuevo.")
        return AWAITING_CONTENT
        
    reply_extra = ""

    # Lógica de detección de resolución (solo primer video)
    content_data = context.user_data.get('new_content')
    if message.video and content_data and not content_data.get('resolution_detected'):
        poster_caption = content_data['original_poster']['caption']
        
        # Verificar si ya dice "Grabada de Cine"
        match = RESOLUTION_LINE_REGEX.search(poster_caption)
        current_res = match.group(1).strip() if match else ""
        
        if current_res.lower() == "grabada de cine":
            content_data['resolution_detected'] = True
            reply_extra = "Resolución 'Grabada de Cine' mantenida."
        else:
            # Calcular nueva etiqueta
            height = message.video.height
            label = get_resolution_label(height)
            
            # Reemplazar en el caption del póster
            new_caption = RESOLUTION_LINE_REGEX.sub(f'Resolución: {label}', poster_caption, count=1)
            
            if new_caption != poster_caption:
                content_data['original_poster']['caption'] = new_caption
                content_data['resolution_detected'] = True
                reply_extra = f"Resolución detectada: <b>{label}</b>."
            else:
                # Si no había línea de resolución para reemplazar, marcamos como hecho para no reintentar
                content_data['resolution_detected'] = True

    # Guardar archivo con QUALITY AÑADIDA
    file_data = {}
    if message.video:
        vid_height = message.video.height
        vid_quality = get_resolution_label(vid_height)
        file_data = {'file_id': message.video.file_id, 'caption': cleaned_caption, 'type': 'video', 'quality': vid_quality}
    elif message.photo:
        file_data = {'file_id': message.photo[-1].file_id, 'caption': cleaned_caption, 'type': 'photo', 'quality': None}
    else:
        await message.reply_text("Formato no válido. Envía video o foto.")
        return AWAITING_CONTENT

    content_data['content_files'].append(file_data)
    count = len(content_data['content_files'])
    
    await message.reply_html(f"✅ Archivo {count} añadido. {reply_extra} Envía más o /fin.")
    return AWAITING_CONTENT

async def finish_upload(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Finaliza y encola el contenido evaluando su longitud final."""
    user_content = context.user_data.pop('new_content', None)
    if not user_content:
        await update.message.reply_text("⚠️ No hay contenido. Operación cancelada.")
        return ConversationHandler.END
        
    # --- VALIDACIÓN INTELIGENTE DE LONGITUD FINAL ---
    is_valid, length = validate_item_length(user_content)
    if not is_valid:
        await update.message.reply_html(
            f"❌ <b>Error de Límite de Caracteres</b>\n\n"
            f"El texto final de este póster alcanza los <b>{length}</b> caracteres (el límite de Telegram es 1024).\n\n"
            f"👉 <b>Solución:</b> Edita el mensaje original del póster en este chat para recortar la información, y vuelve a enviar el comando <code>/fin</code>."
        )
        context.user_data['new_content'] = user_content # Devolver a memoria
        return AWAITING_CONTENT

    # --- FASE 6: ORDENAMIENTO INTELIGENTE MULTI-TEMPORADA ---
    if user_content.get('type') == 'serie':
        sorted_files, report = smart_sort_series_files(user_content['content_files'])
        user_content['content_files'] = sorted_files
        if report:
            await _generate_and_send_report(update, user_content['title'], report)

    # Añadir a la cola global de procesamiento
    context.bot_data.setdefault('upload_queue', []).append(user_content)
    await update.message.reply_text("✅ ¡Contenido encolado! Se procesará en segundo plano.")
    return ConversationHandler.END

# --- FLUJO DE PRECARGA (BATCH UPLOAD) ---

async def precarga_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Inicia el modo de carga por lotes."""
    if not is_super_admin(update.effective_user.id, context):
        return ConversationHandler.END

    context.user_data['preload_queue'] = []
    context.user_data['current_preload_item'] = None

    await update.message.reply_html(
        "⚙️ <b>Modo de Precarga</b> ⚙️\n\n"
        "1. Envía póster (#pelicula/#serie).\n"
        "2. Envía keywords.\n"
        "3. Envía actores.\n"
        "4. Envía archivos.\n"
        "5. Envía SIGUIENTE póster para guardar el anterior y seguir.\n\n"
        "Al final usa /comenzarcarga."
    )
    return AWAITING_PRELOAD_CONTENT

async def handle_preload_item(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Maneja pósters (nuevo item) o archivos (item actual) en precarga."""
    message = update.message
    caption = message.caption or ""
    
    # Detectar si es un nuevo póster
    is_new_poster = bool(message.photo and re.search(UPLOAD_TRIGGER_REGEX, caption))

    if is_new_poster:
        # Validar y Guardar el item anterior si existe
        if context.user_data.get('current_preload_item'):
            prev = context.user_data['current_preload_item']
            
            # --- VALIDACIÓN INTELIGENTE ANTES DE PASAR AL SIGUIENTE ---
            is_valid, length = validate_item_length(prev)
            if not is_valid:
                await message.reply_html(
                    f"❌ <b>¡Alto ahí! El contenido anterior es muy largo.</b>\n\n"
                    f"El póster de '<b>{html.escape(prev['title'])}</b>' alcanza los <b>{length}</b> caracteres al calcular su estado final.\n\n"
                    f"👉 <b>¿Qué hacer?</b> Edita el mensaje de ese póster anterior para recortarlo, y luego <b>VUELVE A ENVIAR</b> este nuevo póster para continuar."
                )
                return AWAITING_PRELOAD_CONTENT # Rechazamos el nuevo póster temporalmente
                
            context.user_data['preload_queue'].append(prev)
            await update.message.reply_text(f"✅ '{prev['title']}' guardado en cola ({len(context.user_data['preload_queue'])} total).")

        # Iniciar nuevo item
        cleaned = clean_caption_mentions(caption)
        c_type = 'pelicula' if '#pelicula' in remove_accents(cleaned.lower()) else 'serie'
        
        title_match = re.search(r'[🎬»]\s*(.*?)(?:\n|📅)', cleaned)
        new_title = title_match.group(1).strip() if title_match else "Sin Título"
        new_lang = extract_language_from_caption(cleaned)

        # GUARDAR MESSAGE_ID Y CHAT_ID PARA PODER EDITAR EN CALIENTE O ABORTAR LUEGO
        context.user_data['current_preload_item'] = {
            'admin_id': update.effective_user.id,
            'original_poster': {
                'file_id': message.photo[-1].file_id, 
                'caption': cleaned,
                'message_id': message.message_id,
                'chat_id': message.chat_id
            },
            'type': c_type,
            'title': new_title,
            'language': new_lang,
            'content_files': [],
            'resolution_detected': False,
            'keywords': [],
            'actors': [], # <--- AQUÍ SE INICIALIZA LA LISTA DE ACTORES
            'pending_subscribers': []
        }
        
        await message.reply_html(f"🎬 Nuevo: <b>{new_title}</b>. Envía keywords o /skip.")
        return AWAITING_PRELOAD_KEYWORDS

    elif message.video or message.photo:
        # Es un archivo para el item actual
        curr = context.user_data.get('current_preload_item')
        if not curr:
            await update.message.reply_text("⚠️ Envía primero un póster principal (#serie o #pelicula).")
            return AWAITING_PRELOAD_CONTENT

        # Resolución
        reply_extra = ""
        if message.video and not curr.get('resolution_detected'):
            poster_cap = curr['original_poster']['caption']
            match = RESOLUTION_LINE_REGEX.search(poster_cap)
            if match and match.group(1).strip().lower() == "grabada de cine":
                curr['resolution_detected'] = True
            else:
                label = get_resolution_label(message.video.height)
                new_cap = RESOLUTION_LINE_REGEX.sub(f'Resolución: {label}', poster_cap, count=1)
                if new_cap != poster_cap:
                    curr['original_poster']['caption'] = new_cap
                    curr['resolution_detected'] = True
                    reply_extra = f" (Res: {label})"

        # Guardar archivo con QUALITY AÑADIDA
        clean_cap = clean_caption_mentions(message.caption)
        
        # Verificación de tamaño para archivos secundarios en precarga
        if len(clean_cap) > 1024:
            await message.reply_html("❌ <b>Error:</b> El texto de este archivo supera los 1024 caracteres. Recórtalo y envíalo de nuevo.")
            return AWAITING_PRELOAD_CONTENT
            
        f_data = {'caption': clean_cap}
        if message.video:
            vid_height = message.video.height
            vid_quality = get_resolution_label(vid_height)
            f_data.update({'file_id': message.video.file_id, 'type': 'video', 'quality': vid_quality})
        else:
            f_data.update({'file_id': message.photo[-1].file_id, 'type': 'photo', 'quality': None})
            
        curr['content_files'].append(f_data)
        await message.reply_text(f"➕ Archivo {len(curr['content_files'])} añadido.{reply_extra}")
        return AWAITING_PRELOAD_CONTENT

    return AWAITING_PRELOAD_CONTENT

async def preload_receive_keywords(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Keywords para el item actual en precarga."""
    if not context.user_data.get('current_preload_item'):
        return AWAITING_PRELOAD_CONTENT

    text = update.message.text
    if text.lower() != '/skip':
        kws = [k.strip().lower() for k in text.split(',') if k.strip()]
        context.user_data['current_preload_item']['keywords'] = kws
        await update.message.reply_text(f"✅ {len(kws)} keywords.")
    else:
        await update.message.reply_text("✅ Omitido.")

    # --- AQUÍ AHORA PEDIMOS LOS ACTORES PARA PRECARGA ---
    await update.message.reply_html(
        "🎭 Envía los <b>Actores Principales</b> separados por comas o usa /skip."
    )
    return AWAITING_PRELOAD_ACTORS

async def preload_receive_actors(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Actores para el item actual en precarga."""
    if not context.user_data.get('current_preload_item'):
        return AWAITING_PRELOAD_CONTENT

    text = update.message.text
    if text.lower() != '/skip':
        actors = [a.strip() for a in text.split(',') if a.strip()]
        context.user_data['current_preload_item']['actors'] = actors
        await update.message.reply_text(f"✅ {len(actors)} actores.")
    else:
        await update.message.reply_text("✅ Omitido.")

    await update.message.reply_text("Envía archivos. Cuando termines, manda otro póster principal.")
    return AWAITING_PRELOAD_CONTENT

async def comenzar_carga_finish(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Mueve la precarga a la cola principal y aplica Algoritmo Multi-Temporada."""
    # Guardar el último item pendiente
    if context.user_data.get('current_preload_item'):
        last = context.user_data['current_preload_item']
        
        # --- VALIDACIÓN INTELIGENTE DEL ÚLTIMO ITEM ---
        is_valid, length = validate_item_length(last)
        if not is_valid:
            await update.message.reply_html(
                f"❌ <b>Error en el último contenido.</b>\n\n"
                f"El póster de '<b>{html.escape(last['title'])}</b>' alcanza los <b>{length}</b> caracteres.\n"
                f"Por favor edita el mensaje del póster para recortarlo y vuelve a escribir <code>/comenzarcarga</code>."
            )
            return AWAITING_PRELOAD_CONTENT
            
        context.user_data['preload_queue'].append(last)
        await update.message.reply_text(f"✅ Último item '{last['title']}' añadido.")

    queue = context.user_data.get('preload_queue', [])
    if not queue:
        await update.message.reply_text("⚠️ Nada que cargar.")
    else:
        # --- FASE 6: ORDENAMIENTO INTELIGENTE EN PRECARGA ---
        for item in queue:
            if item.get('type') == 'serie':
                sorted_files, report = smart_sort_series_files(item['content_files'])
                item['content_files'] = sorted_files
                if report:
                    await _generate_and_send_report(update, item['title'], report)
                    
        main_queue = context.bot_data.setdefault('upload_queue', [])
        main_queue.extend(queue)
        await update.message.reply_html(f"🚀 <b>¡Carga Iniciada!</b> {len(queue)} items encolados.")
        logger.info(f"Precarga de {len(queue)} items iniciada por {update.effective_user.id}.")

    context.user_data.clear()
    return ConversationHandler.END

# --- UTILIDADES DE EDICIÓN EN CALIENTE ---

async def borrar_ultimo_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Borra el último archivo subido de la lista temporal."""
    if not is_admin(update.effective_user.id, context):
        return

    # Buscar dónde estamos trabajando
    target = None
    if 'new_content' in context.user_data:
        target = context.user_data['new_content']
    elif 'current_preload_item' in context.user_data:
        target = context.user_data['current_preload_item']

    if not target or not target.get('content_files'):
        await update.message.reply_text("No hay archivos para borrar.")
        return

    try:
        count = int(context.args[0]) if context.args else 1
    except:
        count = 1

    files = target['content_files']
    if count > len(files):
        await update.message.reply_text(f"Solo hay {len(files)} archivos.")
        return

    del files[-count:]
    await update.message.reply_text(f"✅ Borrados {count} archivos. Quedan {len(files)}.")

async def handle_edited_caption_in_upload(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Permite editar el caption de un archivo ya enviado o del póster principal mientras se carga."""
    if not is_admin(update.effective_user.id, context) or not update.edited_message:
        return

    # Buscar target
    target = None
    if 'new_content' in context.user_data:
        target = context.user_data['new_content']
    elif 'current_preload_item' in context.user_data:
        target = context.user_data['current_preload_item']

    if not target: return

    msg = update.edited_message
    
    # 1. Comprobar si el mensaje editado es el PÓSTER PRINCIPAL
    if msg.message_id == target.get('original_poster', {}).get('message_id'):
        target['original_poster']['caption'] = clean_caption_mentions(msg.caption)
        try:
            await msg.reply_text("✅ Texto del póster principal actualizado en la memoria.", quote=True)
        except: pass
        return

    # 2. Si no es el póster, comprobar archivos secundarios
    fid = msg.video.file_id if msg.video else (msg.photo[-1].file_id if msg.photo else None)
    
    if not fid: return

    for f in target.get('content_files', []):
        if f['file_id'] == fid:
            f['caption'] = clean_caption_mentions(msg.caption)
            try:
                await msg.reply_text("✅ Caption del archivo actualizado en cola.", quote=True)
            except: pass
            break

# --- UTILS DE RESOLUCIÓN (EXTRAS) ---

async def checar_resolucion_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Activa modo debug de resolución."""
    if not is_admin(update.effective_user.id, context): return
    
    state = not context.user_data.get('checking_resolution', False)
    context.user_data['checking_resolution'] = state
    status = "activado" if state else "desactivado"
    await update.message.reply_text(f"Modo revisión {status}. Envía videos para probar.")

async def check_resolution_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handler pasivo para checar resolución."""
    if not context.user_data.get('checking_resolution'): return
    if update.message.video:
        h = update.message.video.height
        l = get_resolution_label(h)
        await update.message.reply_html(f"📹 <b>{l}</b> (Alto: {h}p)")