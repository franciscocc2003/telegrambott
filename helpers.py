import re
import unicodedata
import datetime

# --- CORRECCIÓN DE IMPORTACIONES ---
# Variables del entorno (.env) van desde settings. Ahora importamos CHANNEL_URL2
from config.settings import CHANNEL_URL, CHANNEL_USERNAME, CHANNEL_URL2

# Constantes estáticas van desde constants
from config.constants import (
    MONTHS_TRANSLATION,
    RESOLUTION_LINE_REGEX,
    CAPTION_MENTION_REGEX,
    OLD_SIGNATURE_REGEX,
    LANGUAGE_REGEX
)

def strip_html_tags(html_text: str) -> str:
    """Elimina las etiquetas HTML de un string."""
    clean = re.compile('<.*?>')
    return re.sub(clean, '', html_text)

def remove_accents(input_str: str) -> str:
    """Elimina los acentos de un string (normalización para búsquedas)."""
    if not input_str:
        return ""
    nfkd_form = unicodedata.normalize('NFKD', input_str)
    return "".join([c for c in nfkd_form if not unicodedata.combining(c)])

def clean_caption_mentions(caption: str | None) -> str:
    """Elimina menciones @username y frases específicas de una descripción."""
    if not caption:
        return ""
    # Usa la regex definida en constantes
    cleaned_caption = CAPTION_MENTION_REGEX.sub('', caption)
    lines = [line.strip() for line in cleaned_caption.split('\n')]
    non_empty_lines = [line for line in lines if line]
    return "\n".join(non_empty_lines).strip()

def extract_language_from_caption(caption: str) -> str:
    """Extrae el idioma de la descripción del contenido usando Regex."""
    if not caption:
        return "No especificado"
    match = LANGUAGE_REGEX.search(caption)
    if match:
        return match.group(1).strip()
    return "No especificado"

def get_content_language(content_data: dict) -> str:
    """Obtiene el idioma de un contenido, con fallback a la extracción del caption."""
    lang = content_data.get('language')
    if lang and lang.strip():
        return lang
        
    # Si no hay campo 'language', intentar extraerlo del caption
    lang_from_caption = extract_language_from_caption(content_data.get('poster_caption', ''))
    if lang_from_caption != "No especificado":
        return lang_from_caption
    return "No especificado"

def get_signature() -> str:
    """Devuelve la firma estándar del canal."""
    # MODIFICADO: Usar CHANNEL_URL2 (Canal) en lugar de CHANNEL_URL
    return f"\n\nComparte el canal con tus amigos 👇\n{CHANNEL_URL2}\n{CHANNEL_USERNAME}"

def add_signature_to_caption(caption: str | None) -> str:
    """Limpia firmas antiguas y añade la nueva firma del canal."""
    base_caption = caption or ""
    base_caption = clean_caption_mentions(base_caption)
    
    # Eliminar firma vieja si existe
    base_caption = OLD_SIGNATURE_REGEX.sub('', base_caption).strip()
    
    # Eliminar URLs sueltas al final (limpieza extra)
    url_pattern = re.compile(r'https?://\S+|www\.\S+')
    base_caption = url_pattern.sub('', base_caption).strip()
    
    return f"{base_caption.strip()}{get_signature()}"

def get_resolution_label(height: int) -> str:
    """Devuelve una etiqueta estándar basada en la altura del video."""
    if height <= 540:
        return "SD"
    elif height <= 720:
        return "HD (720p)"
    elif height <= 1080:
        return "Full HD (1080p)"
    elif height <= 1440:
        return "Quad HD (1440p)"
    elif height <= 2160:
        return "Ultra HD (2160p)"
    else: # height > 2160
        return "Full UHD (4320p)"

def format_datetime_in_spanish(dt_object: datetime.datetime, use_abbr: bool = False) -> str:
    """Formatea un objeto datetime a una cadena en español con formato de 12 horas."""
    if not dt_object:
        return "Fecha desconocida"

    month_format_char = "b" if use_abbr else "B"
    
    # Formateamos la hora a 12h (sin cero inicial) y el resto de la fecha
    hour_str = dt_object.strftime('%I')
    hour = int(hour_str) # Convertir a int para quitar el cero inicial (ej: 08 -> 8)
    base_format = dt_object.strftime(f"%d de %{month_format_char} de %Y a las {hour}:%M %p")

    # Traducimos el mes del inglés al español
    for eng, esp in MONTHS_TRANSLATION.items():
        if eng in base_format:
            base_format = base_format.replace(eng, esp)
            break

    # Convertimos AM/PM a minúsculas para estética
    return base_format.replace("AM", "am").replace("PM", "pm")

def get_total_views(item: dict) -> int:
    """Calcula el total de vistas para un contenido, manejando formatos antiguos."""
    views_data = item.get('views', {})
    if isinstance(views_data, list):
        return len(views_data)
    if isinstance(views_data, dict):
        return sum(views_data.values())
    return 0