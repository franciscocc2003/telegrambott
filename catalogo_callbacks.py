import logging
import html
import math
import random
import re
import urllib.parse # <--- AÑADIDO PARA LOS ENLACES DE COMPARTIR
from collections import defaultdict
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto
from telegram.ext import ContextTypes
from telegram.error import BadRequest
from utils.helpers import get_content_language, remove_accents
from handlers.user.start import is_admin, get_referral_signature # <--- AÑADIDO PARA FIRMA CRIPTOGRÁFICA

logger = logging.getLogger(__name__)

ITEMS_PER_PAGE = 15

def format_season_episode_name(caption: str) -> str:
    """Abrevia S01E08 o Capítulo X a formatos limpios para botones."""
    match_se = re.search(r'(?i)S(\d+)[^a-z0-9]*E(\d+)', caption)
    if match_se:
        return f"▶️ Temporada {int(match_se.group(1))} Capítulo {int(match_se.group(2))}"
    match_cap = re.search(r'(?i)Cap[íi]tulo\s+(\d+)', caption)
    if match_cap:
        return f"▶️ Capítulo {int(match_cap.group(1))}"
    clean = re.sub(r'(?i)(Español|Latino|Castellano|Subtitulado|Fc Pelis|Resolución).*', '', caption.replace('\n', ' ')).strip()
    return f"▶️ {clean[:30]}..."

# ==========================================
# FASE 14: CATÁLOGO INTERACTIVO PAGINADO
# ==========================================

async def cat_back_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Regresa al menú principal del catálogo."""
    query = update.callback_query
    await query.answer()
    
    kb = [
        [InlineKeyboardButton("🍿 Películas", callback_data="cat_type_pelicula")],
        [InlineKeyboardButton("📺 Series", callback_data="cat_type_serie")]
    ]
    await query.edit_message_text(
        "📚 <b>Catálogo de Contenido</b>\n\n¿Qué deseas explorar hoy?",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode='HTML'
    )

def get_alphabet_keyboard(c_type: str):
    """Genera el teclado A-Z en formato de cuadrícula."""
    letters = list("ABCDEFGHIJKLMNOPQRSTUVWXYZ#")
    keyboard = []
    row = []
    for l in letters:
        row.append(InlineKeyboardButton(l, callback_data=f"cat_let_{c_type}_{l}_0"))
        if len(row) == 5:
            keyboard.append(row)
            row = []
    if row:
        keyboard.append(row)
    keyboard.append([InlineKeyboardButton("🔙 Volver al Inicio", callback_data="cat_back")])
    return InlineKeyboardMarkup(keyboard)

async def cat_type_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Muestra el abecedario según la categoría elegida."""
    query = update.callback_query
    await query.answer()
    c_type = query.data.replace('cat_type_', '')
    
    type_str = "Películas" if c_type == 'pelicula' else "Series"
    icon = "🍿" if c_type == 'pelicula' else "📺"
    
    await query.edit_message_text(
        f"{icon} <b>{type_str}</b>\n\nSelecciona la letra inicial:",
        reply_markup=get_alphabet_keyboard(c_type),
        parse_mode='HTML'
    )

async def cat_letter_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Filtra la base de datos por letra, AGRUPA POR TÍTULO y maneja la paginación."""
    query = update.callback_query
    await query.answer()
    
    parts = query.data.split('_') # Formato: cat_let_pelicula_A_0
    c_type = parts[2]
    letter = parts[3]
    page = int(parts[4])
    
    content_db = context.bot_data.get('content_db', {})
    
    # Agrupar por título normalizado para evitar duplicados de idiomas en el catálogo
    groups = {}
    for code, data in content_db.items():
        if data.get('type') != c_type: continue
        
        title = data.get('title', 'N/A').strip()
        first_char = remove_accents(title[0].upper()) if title else '#'
        if not first_char.isalpha(): first_char = '#'
        
        if first_char == letter:
            norm_title = remove_accents(title.lower().strip())
            if norm_title not in groups:
                groups[norm_title] = {
                    'title': title,
                    'code': code, # Código representante del grupo
                }
                
    if not groups:
        await query.answer(f"No hay {c_type}s disponibles con la letra {letter}.", show_alert=True)
        return
        
    items = list(groups.values())
    items.sort(key=lambda x: x['title'])
    
    total_pages = math.ceil(len(items) / ITEMS_PER_PAGE)
    start_idx = page * ITEMS_PER_PAGE
    end_idx = start_idx + ITEMS_PER_PAGE
    page_items = items[start_idx:end_idx]
    
    type_str = "Películas" if c_type == 'pelicula' else "Series"
    icon = "🍿" if c_type == 'pelicula' else "📺"
    
    msg = f"{icon} <b>{type_str} (Letra {letter}) - Página {page+1}/{total_pages}</b>\n\n"
    
    # Construir lista de resultados LIMPIA (Sin idiomas repetidos)
    for it in page_items:
        msg += f"▪️ {html.escape(it['title'])} - /info_{it['code']}\n"
        
    # Construir botones de navegación (Paginación interactiva)
    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("⬅️ Anterior", callback_data=f"cat_let_{c_type}_{letter}_{page-1}"))
    else:
        nav_row.append(InlineKeyboardButton("✖️ Anterior", callback_data="ignore"))
        
    nav_row.append(InlineKeyboardButton("🔙 Abecedario", callback_data=f"cat_type_{c_type}"))
    
    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton("Siguiente ➡️", callback_data=f"cat_let_{c_type}_{letter}_{page+1}"))
    else:
        nav_row.append(InlineKeyboardButton("Siguiente ✖️", callback_data="ignore"))
        
    kb = [nav_row]
    
    await query.edit_message_text(msg, reply_markup=InlineKeyboardMarkup(kb), parse_mode='HTML')

async def ignore_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Callback vacío para botones grisados/inactivos."""
    await update.callback_query.answer()


# ==========================================
# MENÚ DE SELECCIÓN DE IDIOMA (/info_CODE)
# ==========================================

async def info_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Muestra el póster y los botones de idiomas para un título agrupado."""
    code = context.matches[0].group(1)
    content_db = context.bot_data.get('content_db', {})
    
    if code not in content_db:
        await update.message.reply_text("❌ Contenido no encontrado en el catálogo.")
        return
        
    target_data = content_db[code]
    target_norm_title = remove_accents(target_data.get('title', '').lower().strip())
    c_type = target_data.get('type')
    
    # Buscar todas las versiones (idiomas) que coinciden exactamente con este título
    versions = []
    for c, d in content_db.items():
        if d.get('type') == c_type and remove_accents(d.get('title', '').lower().strip()) == target_norm_title:
            versions.append({'code': c, 'lang': get_content_language(d), 'data': d})
            
    # Ordenar alfabéticamente por idioma
    versions.sort(key=lambda x: x['lang'])
    
    title = target_data.get('title', 'N/A')
    poster_id = target_data.get('poster_file_id')
    
    # Extraer sinopsis limpia del caption original
    orig_caption = target_data.get('poster_caption', '')
    clean_cap = re.sub(r'📽.*?Resolución:.*?\n', '', orig_caption, flags=re.IGNORECASE)
    clean_cap = re.sub(r'🗣.*?Idioma:.*?\n', '', clean_cap, flags=re.IGNORECASE)
    clean_cap = re.sub(r'💿.*', '', clean_cap)
    clean_cap = re.sub(r'Comparte el canal.*', '', clean_cap, flags=re.DOTALL)
    
    caption = f"🎬 <b>{html.escape(title)}</b>\n\n"
    caption += f"<i>{clean_cap.strip()}</i>\n\n"
    caption += f"👇 <b>Selecciona el idioma en el que deseas verlo:</b>"
    
    bot_user = (await context.bot.get_me()).username
    is_user_admin = is_admin(update.effective_user.id, context)
    
    kb = []
    for v in versions:
        # AÑADIMOS LA ETIQUETA _dir PARA SALTAR LA PREGUNTA DEL IDIOMA
        if is_user_admin:
            kb.append([
                InlineKeyboardButton(f"🗣 Ver en {v['lang']}", url=f"https://t.me/{bot_user}?start={v['code']}_dir"),
                InlineKeyboardButton(f"➕ Añadir Media", callback_data=f"qa_add_{v['code']}")
            ])
        else:
            kb.append([InlineKeyboardButton(f"🗣 Ver en {v['lang']}", url=f"https://t.me/{bot_user}?start={v['code']}_dir")])
        
    if poster_id:
        await context.bot.send_photo(
            chat_id=update.effective_chat.id,
            photo=poster_id,
            caption=caption,
            reply_markup=InlineKeyboardMarkup(kb),
            parse_mode='HTML'
        )
    else:
        await update.message.reply_html(caption, reply_markup=InlineKeyboardMarkup(kb))


# ==========================================
# FASE 15: COMANDO /RANDOM (Ruleta Justa y Múltiples Géneros)
# ==========================================

async def rnd_type_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ejecuta la ruleta asegurando que cada película tenga la misma probabilidad sin importar los idiomas."""
    query = update.callback_query
    await query.answer()
    
    parts = query.data.split('_') # rnd_type_pelicula_new o rnd_type_pelicula_edit
    c_type = parts[2]
    action = parts[3] if len(parts) > 3 else "edit"
    
    content_db = context.bot_data.get('content_db', {})
    
    # Agrupar por título normalizado para equidad matemática
    groups = defaultdict(list)
    for code, data in content_db.items():
        if data.get('type') == c_type:
            norm_title = remove_accents(data.get('title', '').lower().strip())
            lang = get_content_language(data)
            groups[norm_title].append({'code': code, 'lang': lang, 'data': data})
            
    if not groups:
        await query.answer("No hay contenido disponible en esta categoría.", show_alert=True)
        return
        
    # Elección aleatoria de Título
    random_key = random.choice(list(groups.keys()))
    versions = groups[random_key]
    base_data = versions[0]['data']
    
    title = base_data.get('title', 'N/A')
    caption = f"🎲 <b>¡Recomendación Aleatoria!</b> 🎲\n\n"
    caption += f"🎬 <b>{html.escape(title)}</b>\n\n"
    
    # Extraer sinopsis limpia del caption original
    orig_caption = base_data.get('poster_caption', '')
    clean_cap = re.sub(r'📽.*?Resolución:.*?\n', '', orig_caption, flags=re.IGNORECASE)
    clean_cap = re.sub(r'🗣.*?Idioma:.*?\n', '', clean_cap, flags=re.IGNORECASE)
    clean_cap = re.sub(r'💿.*', '', clean_cap) # Quitar estatus finalizado
    clean_cap = re.sub(r'Comparte el canal.*', '', clean_cap, flags=re.DOTALL)
    caption += clean_cap.strip()
    
    bot_user = (await context.bot.get_me()).username
    
    # Crear un botón por cada idioma disponible de esa película
    kb = []
    for v in versions:
        kb.append([InlineKeyboardButton(f"🗣 Ver en {v['lang']}", url=f"https://t.me/{bot_user}?start={v['code']}_dir")])
        
    # Botones de Re-Roll
    other_type = "serie" if c_type == "pelicula" else "pelicula"
    other_label = "📺 Cambiar a Serie" if c_type == "pelicula" else "🍿 Cambiar a Película"
    
    kb.append([
        InlineKeyboardButton("🎲 Volver a elegir", callback_data=f"rnd_type_{c_type}_edit"),
        InlineKeyboardButton(other_label, callback_data=f"rnd_type_{other_type}_edit")
    ])
    
    poster_id = base_data.get('poster_file_id')
    
    if action == "new":
        # Venimos del comando de texto, hay que borrar el texto y mandar una Foto interactiva.
        try: await query.message.delete()
        except: pass
        await context.bot.send_photo(
            chat_id=query.message.chat_id,
            photo=poster_id,
            caption=caption,
            reply_markup=InlineKeyboardMarkup(kb),
            parse_mode='HTML'
        )
    else:
        # Ya estamos en el menú de foto, solo sustituimos la foto en vivo
        media = InputMediaPhoto(media=poster_id, caption=caption, parse_mode='HTML')
        try:
            await query.edit_message_media(media=media, reply_markup=InlineKeyboardMarkup(kb))
        except Exception as e:
            logger.error(f"Error editando random media: {e}")
            try: await query.message.delete()
            except: pass
            await context.bot.send_photo(
                chat_id=query.message.chat_id,
                photo=poster_id,
                caption=caption,
                reply_markup=InlineKeyboardMarkup(kb),
                parse_mode='HTML'
            )

async def rnd_gen_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ejecuta la ruleta pero filtrando de forma estricta por MÚLTIPLES géneros."""
    query = update.callback_query
    await query.answer()

    # Formato: rnd_gen_pelicula_terror-gore_new
    parts = query.data.split('_') 
    c_type = parts[2]
    genres_str = parts[3]
    action = parts[4] if len(parts) > 4 else "new"

    # Convertimos la lista de géneros combinada con "-" a un array normal
    requested_genres = genres_str.split('-')

    content_db = context.bot_data.get('content_db', {})
    groups = defaultdict(list)

    for code, data in content_db.items():
        if data.get('type') == c_type:
            caption = data.get('poster_caption', '').lower()
            kws = [k.lower() for k in data.get('keywords', [])]

            # Verificamos que TODOS los géneros solicitados estén en la película/serie
            matches_all = True
            for genre in requested_genres:
                # Si el género NO está en los keywords NI en el caption...
                if not (genre in kws or f"#{genre}" in kws or f"#{genre}" in caption):
                    matches_all = False
                    break # Falla la condición, saltamos a la siguiente película
            
            # Si pasó la prueba de todos los géneros, lo agregamos al pool de ganadores
            if matches_all:
                norm_title = remove_accents(data.get('title', '').lower().strip())
                lang = get_content_language(data)
                groups[norm_title].append({'code': code, 'lang': lang, 'data': data})

    # Formateo visual de los géneros para los mensajes ("#Terror #Gore")
    safe_genres_ui = " ".join([f"#{html.escape(g.capitalize())}" for g in requested_genres])

    if not groups:
        await query.answer(f"😔 No encontramos {c_type}s que incluyan {safe_genres_ui} por ahora.", show_alert=True)
        return

    random_key = random.choice(list(groups.keys()))
    versions = groups[random_key]
    base_data = versions[0]['data']

    title = base_data.get('title', 'N/A')
    caption_text = f"🎯 <b>¡Sugerencia de {safe_genres_ui}!</b> 🎯\n\n"
    caption_text += f"🎬 <b>{html.escape(title)}</b>\n\n"

    orig_caption = base_data.get('poster_caption', '')
    clean_cap = re.sub(r'📽.*?Resolución:.*?\n', '', orig_caption, flags=re.IGNORECASE)
    clean_cap = re.sub(r'🗣.*?Idioma:.*?\n', '', clean_cap, flags=re.IGNORECASE)
    clean_cap = re.sub(r'💿.*', '', clean_cap)
    clean_cap = re.sub(r'Comparte el canal.*', '', clean_cap, flags=re.DOTALL)
    caption_text += clean_cap.strip()

    bot_user = (await context.bot.get_me()).username
    kb = []
    for v in versions:
        kb.append([InlineKeyboardButton(f"🗣 Ver en {v['lang']}", url=f"https://t.me/{bot_user}?start={v['code']}_dir")])

    other_type = "serie" if c_type == "pelicula" else "pelicula"
    other_label = f"📺 Cambiar a Series" if c_type == "pelicula" else f"🍿 Cambiar a Películas"

    kb.append([
        InlineKeyboardButton("🎲 Volver a elegir", callback_data=f"rnd_gen_{c_type}_{genres_str}_edit"),
        InlineKeyboardButton(other_label, callback_data=f"rnd_gen_{other_type}_{genres_str}_edit")
    ])

    poster_id = base_data.get('poster_file_id')

    if action == "new":
        try: await query.message.delete()
        except: pass
        await context.bot.send_photo(
            chat_id=query.message.chat_id,
            photo=poster_id,
            caption=caption_text,
            reply_markup=InlineKeyboardMarkup(kb),
            parse_mode='HTML'
        )
    else:
        media = InputMediaPhoto(media=poster_id, caption=caption_text, parse_mode='HTML')
        try:
            await query.edit_message_media(media=media, reply_markup=InlineKeyboardMarkup(kb))
        except Exception as e:
            logger.error(f"Error editando random gen media: {e}")
            try: await query.message.delete()
            except: pass
            await context.bot.send_photo(
                chat_id=query.message.chat_id,
                photo=poster_id,
                caption=caption_text,
                reply_markup=InlineKeyboardMarkup(kb),
                parse_mode='HTML'
            )


# ==========================================
# FASE 4: MODO MEGA-SERIE / PAGINACIÓN
# ==========================================

async def chap_page_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Muestra la lista paginada de capítulos para Mega-Series (La Rosa de Guadalupe)."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split('_') # Formato: req_CP_{code}_{page}
    code = parts[2]
    page = int(parts[3])

    content_db = context.bot_data.get('content_db', {})
    if code not in content_db:
        await query.edit_message_text("❌ Contenido no encontrado.")
        return

    data = content_db[code]
    title = data.get('title', 'N/A')
    files = data.get('content_files', [])
    poster_id = data.get('poster_file_id')

    # Extraer títulos hermosos de los pósters (ej. "🎬 Capítulo 1: Mi hija vive")
    poster_titles = {}
    for f in files:
        if f.get('type') == 'photo':
            match = re.search(r'(?i)Cap[íi]tulo\s+(\d+)', f.get('caption', ''))
            if match:
                poster_titles[int(match.group(1))] = f.get('caption', '').split('\n')[0]

    # Extraer videos y asignarles su título (evitando duplicados)
    chapters = []
    for f in files:
        if f.get('type') == 'video':
            cap = f.get('caption', '')
            match = re.search(r'(?i)Cap[íi]tulo\s+(\d+)', cap)
            if match:
                num = int(match.group(1))
                # Roba el título del póster si existe, o limpia el propio video
                t = poster_titles.get(num, cap.split('\n')[0][:40])
                if not t.startswith('🎬') and not t.startswith('▶️'):
                    t = f"▶️ {t[:35]}"
                chapters.append({'num': num, 'title': t})

    # Ordenar estrictamente por número de capítulo
    chapters.sort(key=lambda x: x['num'])

    ITEMS_PER_PAGE_CHAP = 30
    total_pages = math.ceil(len(chapters) / ITEMS_PER_PAGE_CHAP) if chapters else 1
    start_idx = page * ITEMS_PER_PAGE_CHAP
    end_idx = start_idx + ITEMS_PER_PAGE_CHAP
    page_items = chapters[start_idx:end_idx]

    msg = f"📺 <b>{html.escape(title)}</b>\n\n📑 <b>Lista de Capítulos (Pág {page+1}/{total_pages})</b>\nElige el capítulo que deseas ver:"

    kb = []
    for ch in page_items:
        kb.append([InlineKeyboardButton(ch['title'], callback_data=f"req_C_{code}_{ch['num']}")])

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("⬅️ Anterior", callback_data=f"req_CP_{code}_{page-1}"))
    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton("Siguiente ➡️", callback_data=f"req_CP_{code}_{page+1}"))

    if nav_row:
        kb.append(nav_row)

    # --- RE-AÑADIR EL BOTÓN DE COMPARTIR CON AMIGO ---
    user = update.effective_user
    bot_username = (await context.bot.get_me()).username
    sig = get_referral_signature(str(user.id))
    share_url = f"https://t.me/{bot_username}?start={code}_u_{user.id}_{sig}"
    encoded_text = urllib.parse.quote(f"¡Te recomiendo la serie {title}! 📺")
    tg_share_url = f"https://t.me/share/url?url={share_url}&text={encoded_text}"
    kb.append([InlineKeyboardButton("↗️ Compartir serie con un amigo", url=tg_share_url)])

    # --- EDICIÓN FLUIDA CON FOTO ---
    if poster_id:
        media = InputMediaPhoto(media=poster_id, caption=msg, parse_mode='HTML')
        try:
            # Transición suave sin que la imagen desaparezca
            await query.edit_message_media(media=media, reply_markup=InlineKeyboardMarkup(kb))
        except BadRequest as e:
            if "message is not modified" in str(e).lower():
                pass # Evita error si el usuario hace clic dos veces rápido
            else:
                # Fallback seguro si por algún motivo no puede editar
                try: await query.message.delete()
                except: pass
                await context.bot.send_photo(
                    chat_id=query.message.chat_id,
                    photo=poster_id,
                    caption=msg,
                    reply_markup=InlineKeyboardMarkup(kb),
                    parse_mode='HTML'
                )
    else:
        # Fallback en caso de que la serie no tenga un póster configurado
        if query.message.photo:
            try: await query.message.delete()
            except: pass
            await context.bot.send_message(chat_id=query.message.chat_id, text=msg, reply_markup=InlineKeyboardMarkup(kb), parse_mode='HTML')
        else:
            try: await query.edit_message_text(msg, reply_markup=InlineKeyboardMarkup(kb), parse_mode='HTML')
            except: pass

async def chap_preview_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Vista previa estilo Netflix: Muestra la sinopsis y confirma si quieres ver este capítulo."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split('_') # Formato: req_C_{code}_{num}
    code = parts[2]
    chapter_num = int(parts[3])

    content_db = context.bot_data.get('content_db', {})
    if code not in content_db:
        await query.edit_message_text("❌ Contenido no encontrado.")
        return

    data = content_db[code]
    files = data.get('content_files', [])
    series_poster = data.get('poster_file_id')

    # Buscar si este capítulo tiene un póster específico
    file_data = None
    for f in files:
        cap = f.get('caption', '')
        if f['type'] == 'photo' and re.search(rf'(?i)Cap[íi]tulo\s+{chapter_num}(?!\d)', cap):
            file_data = f
            break

    # Si encontramos una foto específica para el episodio, la usamos. Si no, usamos el póster general de la serie.
    if file_data:
        caption = file_data.get('caption', '')
        poster_to_use = file_data.get('file_id') or series_poster
    else:
        caption = f"🎬 Capítulo {chapter_num}"
        poster_to_use = series_poster
    
    # Calcular en qué página de la lista estábamos para el botón "Volver"
    chapter_nums = set()
    for f in files:
        if f.get('type') == 'video':
            cap = f.get('caption', '')
            match = re.search(r'(?i)Cap[íi]tulo\s+(\d+)', cap)
            if match:
                chapter_nums.add(int(match.group(1)))
            
    sorted_chapters = sorted(list(chapter_nums))
    pos = sorted_chapters.index(chapter_num) if chapter_num in sorted_chapters else 0
    page = pos // 30

    clean_cap = re.sub(r'Comparte el canal.*', '', caption, flags=re.DOTALL).strip()
    msg = f"🍿 <b>¿Quieres ver este capítulo?</b>\n\n{html.escape(clean_cap)}"

    kb = [
        [InlineKeyboardButton("✅ Sí, ver ahora", callback_data=f"req_CDELIV_{code}_{chapter_num}")],
        [InlineKeyboardButton("🔙 Volver a la lista", callback_data=f"req_CP_{code}_{page}")]
    ]

    # --- EDICIÓN FLUIDA CON FOTO ---
    if poster_to_use:
        media = InputMediaPhoto(media=poster_to_use, caption=msg, parse_mode='HTML')
        try:
            # Transición suave (Ej: De póster de serie a póster de capítulo)
            await query.edit_message_media(media=media, reply_markup=InlineKeyboardMarkup(kb))
        except BadRequest as e:
            if "message is not modified" not in str(e).lower():
                try: await query.message.delete()
                except: pass
                await context.bot.send_photo(
                    chat_id=query.message.chat_id,
                    photo=poster_to_use,
                    caption=msg,
                    reply_markup=InlineKeyboardMarkup(kb),
                    parse_mode='HTML'
                )
    else:
        try: await query.message.delete()
        except: pass
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=msg,
            reply_markup=InlineKeyboardMarkup(kb),
            parse_mode='HTML'
        )

# ==========================================
# FASE 16: PAGINACIÓN DE TEMPORADAS (MENÚ NETFLIX)
# ==========================================

async def season_page_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Muestra la lista paginada de capítulos DENTRO de una temporada específica."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split('_') # Formato: req_SP_{code}_{season}_{page}
    code = parts[2]
    season = int(parts[3])
    page = int(parts[4])

    content_db = context.bot_data.get('content_db', {})
    if code not in content_db:
        await query.edit_message_text("❌ Contenido no encontrado.")
        return

    data = content_db[code]
    title = data.get('title', 'N/A')
    files = data.get('content_files', [])
    poster_id = data.get('poster_file_id')

    from handlers.user.start import get_series_seasons
    seasons = get_series_seasons(files)
    season_files = seasons.get(season, [])

    # Extraer videos y su índice real original dentro de la temporada
    videos = []
    for i, f in enumerate(season_files):
        if f.get('type') == 'video':
            videos.append((i, f))

    ITEMS_PER_PAGE_CHAP = 20
    total_pages = math.ceil(len(videos) / ITEMS_PER_PAGE_CHAP) if videos else 1
    start_idx = page * ITEMS_PER_PAGE_CHAP
    end_idx = start_idx + ITEMS_PER_PAGE_CHAP
    page_items = videos[start_idx:end_idx]

    msg = f"📺 <b>{html.escape(title)} (Temporada {season})</b>\n\n📑 <b>Lista de Capítulos (Pág {page+1}/{total_pages})</b>\nElige qué capítulo deseas ver:"

    kb = []
    for orig_idx, v in page_items:
        cap_text = format_season_episode_name(v.get('caption', ''))
        kb.append([InlineKeyboardButton(cap_text, callback_data=f"req_SVIEW_{code}_{season}_{orig_idx}")])

    nav_row = []
    if page > 0:
        nav_row.append(InlineKeyboardButton("⬅️ Anterior", callback_data=f"req_SP_{code}_{season}_{page-1}"))
    if page < total_pages - 1:
        nav_row.append(InlineKeyboardButton("Siguiente ➡️", callback_data=f"req_SP_{code}_{season}_{page+1}"))
    if nav_row:
        kb.append(nav_row)

    # Botón para regresar al menú principal de la temporada
    kb.append([InlineKeyboardButton("🔙 Volver a la Temporada", callback_data=f"req_S_{code}_{season}")])

    if poster_id:
        media = InputMediaPhoto(media=poster_id, caption=msg, parse_mode='HTML')
        try:
            await query.edit_message_media(media=media, reply_markup=InlineKeyboardMarkup(kb))
        except BadRequest as e:
            if "message is not modified" not in str(e).lower():
                try: await query.message.delete()
                except: pass
                await context.bot.send_photo(
                    chat_id=query.message.chat_id,
                    photo=poster_id,
                    caption=msg,
                    reply_markup=InlineKeyboardMarkup(kb),
                    parse_mode='HTML'
                )
    else:
        try: await query.message.delete()
        except: pass
        await context.bot.send_message(chat_id=query.message.chat_id, text=msg, reply_markup=InlineKeyboardMarkup(kb), parse_mode='HTML')

async def season_view_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Prepara el índice y comienza la reproducción desde el capítulo elegido en la temporada."""
    query = update.callback_query
    await query.answer()
    try: await query.message.delete()
    except: pass
    
    parts = query.data.split('_') # Formato: req_SVIEW_{code}_{season}_{index}
    code = parts[2]
    season = int(parts[3])
    index = int(parts[4])
    user = update.effective_user
    
    from handlers.user.start import ensure_user_loaded, _send_actual_content, is_whitelisted
    from database.repositories.user_repo import UserRepository
    
    # 1. Cargamos usuario para modificar su progreso en la RAM
    user_stats = await ensure_user_loaded(user.id, user.full_name, context)
    tracking_code = f"{code}_S{season}"
    
    # 2. Modificamos el last_file_index_sent para que empiece a enviar desde este índice
    progress = user_stats['content_progress'].setdefault(tracking_code, {})
    progress['last_file_index_sent'] = index - 1
    
    # 3. Guardamos el cambio de progreso en la BD
    context.application.create_task(UserRepository.update_user_progress(user.id, {
        'progress': user_stats['content_progress'],
        'weekly_shares': user_stats.get('weekly_shares', {}),
        'free_passes': list(user_stats.get('free_passes', set()))
    }))

    # 4. Llamamos a la función DIRECTA de entrega con render_menu=False
    is_adm = is_admin(user.id, context)
    is_vip = is_adm or await is_whitelisted(user.id, context)
    global_free = context.bot_data.get('global_forwarding_free', False)
    
    # Pasamos target_index=index para que SOLO entregue ese archivo
    await _send_actual_content(update, context, tracking_code, force_resend=False, force_unrestrict=(is_vip or global_free), render_menu=False, target_index=index)