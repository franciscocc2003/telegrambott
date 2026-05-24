import logging
import html
import uuid
import datetime
import asyncio
import pytz
import re
import math
import urllib.parse
import hashlib
import json
from collections import defaultdict
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto
from telegram.ext import ContextTypes
from telegram.error import Forbidden, RetryAfter, BadRequest

# --- IMPORTACIONES DE CONFIGURACIÓN ---
from config.settings import (
    LANDING_PAGE_URL, 
    CHANNEL_USERNAME, 
    CHANNEL_URL, 
    CHANNEL_URL2, 
    MAIN_CHANNEL_ID,
    TERTIARY_CHANNEL_ID,
    TIMEZONE_STR,
    SUPER_ADMIN_ID,
    STORAGE_CHANNEL_ID,
    ADMIN_LOG_CHANNEL_ID,
    PETITIONS_CHANNEL_ID,
    BOT_TOKEN 
)
from config.constants import SHUTDOWN_MESSAGE, SHUTDOWN_DATETIME

# --- IMPORTACIONES DE REPOSITORIOS ---
from database.repositories.user_repo import UserRepository
from database.repositories.content_repo import ContentRepository
from database.repositories.admin_repo import AdminRepository
from database.repositories.stats_repo import StatsRepository
from database.core import get_pool 

# --- IMPORTACIONES DE SERVICIOS Y UTILS ---
from services.crypto_service import CryptoService
from services.telegram_service import TelegramService
from utils.helpers import add_signature_to_caption, get_content_language, remove_accents
from middlewares.auth import check_banned # <--- ESTA ES LA LÍNEA QUE FALTABA

logger = logging.getLogger(__name__)

# --- FUNCIONES AUXILIARES DE CHEQUEO Y MEMORIA ---

async def ensure_user_loaded(user_id: int, provided_name: str, context: ContextTypes.DEFAULT_TYPE) -> dict:
    """
    GARANTÍA DE MEMORIA: Se asegura de que el perfil del usuario esté completamente
    cargado desde la base de datos a la RAM antes de cualquier operación.
    También protege el nombre real del usuario contra sobrescrituras genéricas
    y repara los nombres dañados en la BD automáticamente.
    """
    user_id_str = str(user_id)
    users_dict = context.bot_data.setdefault('users', {})
    
    # 1. Filtro para identificar si lo que nos pasaron es un placeholder
    is_placeholder_provided = provided_name.startswith("Usuario ") or provided_name == "Un amigo"
    
    if user_id_str in users_dict:
        existing_name = users_dict[user_id_str].get('name')
        if existing_name and existing_name != "Un amigo" and not existing_name.startswith("Usuario "):
            if is_placeholder_provided:
                provided_name = existing_name # Mantenemos el nombre real de la RAM

    # 2. Si ya está cargado completamente (tiene content_progress), actualizamos nombre y devolvemos directo
    if user_id_str in users_dict and 'content_progress' in users_dict[user_id_str]:
        users_dict[user_id_str]['name'] = provided_name
        return users_dict[user_id_str]

    # 3. Si no existe, creamos la estructura base temporal
    if user_id_str not in users_dict:
        users_dict[user_id_str] = {}
        
    user_stats = users_dict[user_id_str]
    user_stats.setdefault('reward_credits', 0)
    user_stats.setdefault('weekly_shares', {})
    user_stats.setdefault('free_passes', set())
    user_stats.setdefault('content_progress', {})

    # 4. Descargamos la realidad absoluta desde la Base de Datos
    try:
        pool = get_pool()
        async with pool.acquire() as conn:
            db_row = await conn.fetchrow("SELECT name, content_progress FROM usuarios WHERE user_id = $1", user_id)
        
        if db_row:
            db_name = db_row['name']
            
            # --- AUTO-CURACIÓN EN BASE DE DATOS ---
            if db_name and (db_name == "Un amigo" or db_name.startswith("Usuario ")) and not is_placeholder_provided:
                async with pool.acquire() as conn:
                    await conn.execute("UPDATE usuarios SET name = $1 WHERE user_id = $2", provided_name, user_id)
                logger.info(f"🩹 Auto-reparación de nombre en BD para {user_id}: {provided_name}")
                
            elif db_name and db_name != "Un amigo" and not db_name.startswith("Usuario "):
                if is_placeholder_provided:
                    provided_name = db_name

            db_data = db_row['content_progress']
            if isinstance(db_data, str):
                db_data = json.loads(db_data)
                
            if isinstance(db_data, dict):
                if 'progress' in db_data:
                    user_stats['content_progress'] = db_data.get('progress', {})
                    user_stats['weekly_shares'] = db_data.get('weekly_shares', {})
                    user_stats['free_passes'] = set(db_data.get('free_passes', []))
                else:
                    user_stats['content_progress'] = db_data
    except Exception as e:
        logger.error(f"Error crítico recuperando datos del usuario {user_id}: {e}")

    # Guardar el nombre definitivo y seguro
    user_stats['name'] = provided_name
    return user_stats


def get_referral_signature(user_id_str: str) -> str:
    """Genera una firma de seguridad inquebrantable de 6 caracteres."""
    secret_string = f"{user_id_str}_{BOT_TOKEN}"
    return hashlib.md5(secret_string.encode()).hexdigest()[:6]

def is_service_active(context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Verifica si el servicio está activo globalmente."""
    if context.bot_data.get('service_manually_stopped', False):
        return False
    
    mexico_tz = pytz.timezone(TIMEZONE_STR)
    now = datetime.datetime.now(mexico_tz)
    
    if now >= SHUTDOWN_DATETIME:
        return False
    return True

def is_admin(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Verifica si el usuario es administrador."""
    return user_id in context.bot_data.get('admins', {})

def is_super_admin(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Verifica si es super admin."""
    admins = context.bot_data.get('admins', {})
    return admins.get(user_id, {}).get('role') == 'super_admin'

async def is_whitelisted(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Verifica de forma ROBUSTA si el usuario es VIP consultando SQL Directo."""
    if is_admin(user_id, context):
        return True
        
    try:
        pool = get_pool()
        async with pool.acquire() as conn:
            is_vip = await conn.fetchval("SELECT is_vip FROM usuarios WHERE user_id = $1", user_id)
            if is_vip:
                return True
    except Exception as e:
        logger.error(f"Error verificando VIP en BD para {user_id}: {e}")
        
    return False

async def check_vip_exclusivity(context: ContextTypes.DEFAULT_TYPE, user_id: int, content_code: str, data: dict, message_obj) -> bool:
    """Valida los 3 días de exclusividad leyendo la BD. Bloquea si no es VIP."""
    if await is_whitelisted(user_id, context): 
        return False

    created_dt = None
    
    # 1. OBTENEMOS LA FECHA REAL DESDE LA BASE DE DATOS PARA EVITAR BUGS DE CACHÉ
    try:
        pool = get_pool()
        async with pool.acquire() as conn:
            db_date = await conn.fetchval("SELECT created_at FROM contenido WHERE code = $1", content_code)
            if db_date:
                created_dt = db_date
    except Exception as e:
        logger.error(f"Error obteniendo created_at BD para {content_code}: {e}")

    # 2. FALLBACK A RAM SI LA BD FALLÓ
    if not created_dt:
        created_at_str = data.get('created_at')
        if created_at_str:
            try:
                if isinstance(created_at_str, str):
                    if created_at_str.endswith('+00'):
                        created_at_str = created_at_str + ':00'
                    created_dt = datetime.datetime.fromisoformat(created_at_str)
                elif isinstance(created_at_str, datetime.datetime):
                    created_dt = created_at_str
            except Exception:
                pass

    if not created_dt: 
        return False

    try:
        if created_dt.tzinfo is None:
            created_dt = created_dt.replace(tzinfo=datetime.timezone.utc)

        now = datetime.datetime.now(datetime.timezone.utc)
        diff = now - created_dt

        # Si el contenido tiene menos de 3 días (72 horas)
        if datetime.timedelta(seconds=0) < diff < datetime.timedelta(days=3):
            tiempo_faltante = datetime.timedelta(days=3) - diff
            horas = int(tiempo_faltante.total_seconds() // 3600)
            dias = horas // 24
            horas_restantes = horas % 24
            
            faltante_str = f"{dias}d {horas_restantes}h" if dias > 0 else f"{horas_restantes} horas"
            title = data.get('title', 'Este contenido')
            poster_id = data.get('poster_file_id')

            caption = (
                f"🔒 <b>ESTRENO EXCLUSIVO VIP</b> 🔒\n\n"
                f"🎬 <b>{html.escape(title)}</b> acaba de llegar a la plataforma y está reservado únicamente para miembros VIP.\n\n"
                f"⏳ <b>Se liberará para usuarios gratuitos en:</b> {faltante_str}\n\n"
                f"💎 <i>Adquiere tu suscripción VIP para desbloquear este estreno ahora mismo, sin anuncios.</i>"
            )

            kb = [[InlineKeyboardButton("💎 Hacerte VIP para ver", callback_data="buy_premium_req")]]
            
            if poster_id:
                try:
                    await message_obj.reply_photo(photo=poster_id, caption=caption, parse_mode='HTML', reply_markup=InlineKeyboardMarkup(kb))
                except Exception:
                    await message_obj.reply_html(caption, reply_markup=InlineKeyboardMarkup(kb))
            else:
                await message_obj.reply_html(caption, reply_markup=InlineKeyboardMarkup(kb))
            return True
    except Exception as e:
        logger.error(f"Error calculando exclusividad VIP para {content_code}: {e}")
        
    return False

async def check_membership_status(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    """Verifica si el usuario está UNIDO tanto al Grupo Principal como al Canal."""
    if is_admin(user_id, context):
        return True

    in_group = False
    try:
        member_group = await context.bot.get_chat_member(chat_id=MAIN_CHANNEL_ID, user_id=user_id)
        if member_group.status not in ['left', 'kicked']:
            in_group = True
    except Exception:
        in_group = True 

    in_channel = False
    if TERTIARY_CHANNEL_ID and TERTIARY_CHANNEL_ID != 0:
        try:
            member_channel = await context.bot.get_chat_member(chat_id=TERTIARY_CHANNEL_ID, user_id=user_id)
            if member_channel.status not in ['left', 'kicked']:
                in_channel = True
        except Exception:
            in_channel = True
    else:
        in_channel = True

    return in_group and in_channel

async def is_user_banned(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Verifica si un usuario está baneado."""
    banned_users = context.bot_data.get('banned_users', {})
    user_ban_info = banned_users.get(user_id)

    if not user_ban_info:
        return False

    if user_ban_info.get('expires_at_str') == 'Permanente':
        return True

    try:
        ban_time_str = user_ban_info.get('ban_time')
        if ban_time_str:
            mexico_tz = pytz.timezone(TIMEZONE_STR)
            ban_dt = datetime.datetime.fromisoformat(ban_time_str)
            if ban_dt.tzinfo is None:
                ban_dt = mexico_tz.localize(ban_dt)
            
            expiration_dt = ban_dt + datetime.timedelta(days=10)
            now = datetime.datetime.now(mexico_tz)

            if now >= expiration_dt:
                del banned_users[user_id]
                context.application.create_task(AdminRepository.unban_user(user_id))
                return False
            else:
                return True
    except Exception as e:
        logger.error(f"Error verificando baneo de {user_id}: {e}")
        return True
        
    return True

async def _register_daily_activity(context: ContextTypes.DEFAULT_TYPE, user_id: int, content_title: str):
    """Registra la actividad del usuario y el contenido enviado."""
    try:
        tz = pytz.timezone(TIMEZONE_STR)
        today = datetime.datetime.now(tz).strftime('%Y-%m-%d')
        
        daily_report = context.bot_data.setdefault('daily_activity_report', {}).setdefault(today, {
            'sent_content': set(), 
            'active_users': set(), 
            'shortener_views': 0
        })
        
        daily_report['active_users'].add(user_id)
        if content_title:
            daily_report['sent_content'].add(content_title)
            
        context.application.create_task(StatsRepository.save_daily_report(today, daily_report))
        
    except Exception as e:
        logger.error(f"Error registrando actividad diaria para {user_id}: {e}")

async def _increment_global_stat(context: ContextTypes.DEFAULT_TYPE, stat_key: str):
    """Incrementa un contador global específico para histórico."""
    global_stats = context.bot_data.setdefault('global_stats', {
        'vistas_vip': 0, 
        'vistas_admin': 0, 
        'vistas_normales': 0,
        'acortadores_ver': 0, 
        'acortadores_compartir': 0
    })
    global_stats[stat_key] = global_stats.get(stat_key, 0) + 1
    context.application.create_task(AdminRepository.save_config('global_stats', global_stats))


# --- HELPER: SEPARACIÓN DE TEMPORADAS EN TIEMPO REAL ---

def get_series_seasons(files: list) -> dict:
    """Clasifica los archivos de una serie por temporada leyendo los captions."""
    seasons = defaultdict(list)
    current_season = 1
    for f in files:
        caption = f.get('caption', '')
        if f['type'] == 'photo':
            m = re.search(r'(?i)temporada\s+(\d+)', caption)
            if m: current_season = int(m.group(1))
        elif f['type'] == 'video':
            m = re.search(r'(?i)(?:S|T)(\d+)[^A-Z0-9]*(?:E|C|EP)(\d+)', caption)
            if m: current_season = int(m.group(1))
        seasons[current_season].append(f)
    return dict(seasons)

def get_season_expected_caps(files: list, target_season: int) -> int:
    """Busca en los pósters el número de capítulos declarados para una temporada."""
    for f in files:
        if f['type'] == 'photo':
            caption = f.get('caption', '')
            m = re.search(r'(?i)temporada\s+(\d+)', caption)
            if m and int(m.group(1)) == target_season:
                m_caps = re.search(r'(?i)cap[íi]tulos?:\s+(\d+)', caption)
                if m_caps: return int(m_caps.group(1))
    return 0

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


# --- MOTOR DE ENVÍO DE CONTENIDO ---

async def send_content_with_tracking(
    context: ContextTypes.DEFAULT_TYPE, 
    user_id: int, 
    tracking_code: str, 
    files_to_send: list, 
    base_index: int, 
    content_title: str,
    force_unrestrict: bool = False
) -> bool:
    """Envía archivos al usuario usando el código de seguimiento."""
    user_stats = await ensure_user_loaded(user_id, f"Usuario {user_id}", context)
    progress_data = user_stats['content_progress'].setdefault(tracking_code, {})
    user_name = user_stats.get('name', f"Usuario {user_id}")
    
    is_vip_user = is_admin(user_id, context) or await is_whitelisted(user_id, context)
    global_free = context.bot_data.get('global_forwarding_free', False)
    
    if is_vip_user:
        send_mode = "💎 VIP (Libre)"
    elif force_unrestrict:
        send_mode = "🔓 Desbloqueado (2 Enlaces / Manual)"
    elif global_free:
        send_mode = "🌍 Evento Global (Libre)"
    else:
        send_mode = "🔒 Protegido Normal"
        
    can_share = force_unrestrict or global_free or is_vip_user

    base_code = tracking_code.split('_S')[0] if '_S' in tracking_code else tracking_code
    if "_C" in base_code: base_code = base_code.split('_C')[0]
    
    content_db = context.bot_data.get('content_db', {})
    content_data = content_db.get(base_code, {})
    lang = get_content_language(content_data)

    log_title = content_title
    if content_data.get('type') == 'serie' and files_to_send:
        clean_base_title = content_data.get('title', 'Serie')
        if len(files_to_send) == 1:
            cap_text = files_to_send[0].get('caption', '')
            m_sxx = re.search(r'(?i)S(\d+)[^A-Z0-9]*E(\d+)', cap_text)
            m_cap = re.search(r'(?i)Cap[íi]tulo\s+(\d+)', cap_text)
            
            if m_sxx:
                log_title = f"{clean_base_title} - Temporada {int(m_sxx.group(1))}, Capítulo {int(m_sxx.group(2))}"
            elif m_cap:
                m_t = re.search(r'_S(\d+)', tracking_code)
                t_str = f"Temporada {m_t.group(1)}, " if m_t else ""
                log_title = f"{clean_base_title} - {t_str}Capítulo {int(m_cap.group(1))}"
            else:
                log_title = f"{clean_base_title} - 1 Capítulo"
        elif len(files_to_send) > 1:
            m_t = re.search(r'_S(\d+)', tracking_code)
            if m_t:
                s_num = int(m_t.group(1))
                seasons = get_series_seasons(content_data.get('content_files', []))
                total_season_files = len(seasons.get(s_num, []))
                
                if len(files_to_send) >= total_season_files - 1 and total_season_files > 0:
                    log_title = f"{clean_base_title} - Temporada {s_num} COMPLETA"
                else:
                    log_title = f"{clean_base_title} - Temporada {s_num} (Siguientes {len(files_to_send)} capítulos)"

    try:
        await context.bot.send_message(
            chat_id=ADMIN_LOG_CHANNEL_ID,
            text=f"▶️ Iniciando envío de '{html.escape(log_title)}' (🗣 Idioma: {html.escape(lang)}) a {html.escape(user_name)} ({user_id}).\n⚙️ <b>Modo:</b> {send_mode}",
            parse_mode='HTML'
        )
    except: pass

    if base_index == 0 and progress_data.get('last_file_index_sent', -1) == -1:
        try:
            credits = user_stats.get('reward_credits', 0)
            spam = user_stats.get('suaurl_spam_count', 0)
            await UserRepository.update_user_stats(user_id, user_name, credits, spam)
            
            await UserRepository.add_history_entry(
                user_id, tracking_code, log_title, datetime.datetime.now(datetime.timezone.utc)
            )
            
            if is_admin(user_id, context):
                await _increment_global_stat(context, 'vistas_admin')
            elif await is_whitelisted(user_id, context):
                await _increment_global_stat(context, 'vistas_vip')
            else:
                await _increment_global_stat(context, 'vistas_normales')
                
        except Exception as e:
            logger.error(f"Error gestionando historial para {user_id}: {e}", exc_info=True)

    fail_count = 0
    max_failures = 3
    total_files = len(files_to_send)

    for i, file_info in enumerate(files_to_send):
        current_absolute_index = base_index + i + 1
        try:
            caption = add_signature_to_caption(file_info.get('caption'))
            
            try:
                if file_info['type'] == 'video':
                    await context.bot.send_video(
                        chat_id=user_id, 
                        video=file_info['file_id'], 
                        caption=caption, 
                        parse_mode='HTML', 
                        protect_content=not can_share
                    )
                elif file_info['type'] == 'photo':
                    await context.bot.send_photo(
                        chat_id=user_id, 
                        photo=file_info['file_id'], 
                        caption=caption, 
                        parse_mode='HTML', 
                        protect_content=not can_share
                    )

            except BadRequest as e:
                err_str = str(e).lower()
                if "file" in err_str or "not found" in err_str or "wrong file identifier" in err_str or "invalid" in err_str:
                    storage_id = file_info.get('storage_id')
                    if storage_id:
                        await context.bot.copy_message(
                            chat_id=user_id,
                            from_chat_id=STORAGE_CHANNEL_ID,
                            message_id=storage_id,
                            caption=caption,
                            parse_mode='HTML',
                            protect_content=not can_share
                        )
                        context.application.create_task(TelegramService.send_fallback_report(
                            context.bot, user_id, log_title, base_code, base_index + i + 1, storage_id
                        ))
                    else:
                        raise e 
                else:
                    raise e

            fail_count = 0 
            current_idx = base_index + i
            progress_data['last_file_index_sent'] = current_idx
            
            full_progress = user_stats.get('content_progress', {})
            user_data_to_save = {
                'progress': full_progress,
                'weekly_shares': user_stats.get('weekly_shares', {}),
                'free_passes': list(user_stats.get('free_passes', set())) 
            }
            context.application.create_task(UserRepository.update_user_progress(user_id, user_data_to_save))

        except Forbidden:
            return False
        
        except RetryAfter as e:
            wait_time = e.retry_after + 2
            try:
                await context.bot.send_message(user_id, f"⏳ Telegram pide esperar {wait_time}s. Reanudando en breve...")
            except: pass
            
            await asyncio.sleep(wait_time)
            return await send_content_with_tracking(
                context, user_id, tracking_code, files_to_send[i:], base_index + i, log_title, force_unrestrict
            )
        
        except Exception as e:
            logger.error(f"Error en archivo {current_absolute_index} a {user_id}: {e}")
            fail_count += 1
            if fail_count >= max_failures:
                try: await context.bot.send_message(user_id, "❌ Demasiados errores consecutivos. Se detuvo el envío.")
                except: pass
                return False
            continue 

    try:
        await context.bot.send_message(
            chat_id=ADMIN_LOG_CHANNEL_ID,
            text=f"✅ Envío de '{html.escape(log_title)}' completado a {user_id}.",
            parse_mode='HTML'
        )
    except: pass
    return True

async def _send_actual_content(update: Update, context: ContextTypes.DEFAULT_TYPE, tracking_code: str, force_resend: bool = False, force_unrestrict: bool = False, render_menu: bool = True, target_index: int = None):
    user = update.effective_user
    content_db = context.bot_data.get('content_db', {})
    
    target_season = None
    target_chapter = None
    
    if "_S" in tracking_code:
        base_code, s_str = tracking_code.split("_S")
        target_season = int(s_str)
    elif "_C" in tracking_code:
        base_code, c_str = tracking_code.split("_C")
        target_chapter = int(c_str)
    else:
        base_code = tracking_code

    content_data = content_db.get(base_code)
    if not content_data:
        await update.effective_message.reply_text("❌ Contenido no encontrado o eliminado.")
        return

    base_title = content_data.get("title", "Título")
    title = base_title
    all_files = content_data.get("content_files", [])
    user_stats = await ensure_user_loaded(user.id, user.full_name, context)

    if target_chapter is not None:
        chapter_files = []
        for f in all_files:
            cap = f.get('caption', '')
            if re.search(rf'\bCap[íi]tulo\s+{target_chapter}(?!\d)', cap, re.IGNORECASE):
                chapter_files.append(f)
                
        if not chapter_files:
            await update.effective_message.reply_text("❌ Archivos del capítulo no encontrados en la base de datos.")
            return
            
        chapter_files.sort(key=lambda x: 0 if x.get('type') == 'photo' else 1)
        cap_title = chapter_files[0].get('caption', '').split('\n')[0]
        full_title = f"{title} - {cap_title}"
        
        await _register_daily_activity(context, user.id, full_title)
        await send_content_with_tracking(context, user.id, tracking_code, chapter_files, 0, full_title, force_unrestrict)

        views = content_data.setdefault('views', {})
        identifier = f"@{user.username}" if user.username else str(user.id)
        views[identifier] = views.get(identifier, 0) + 1
        context.application.create_task(ContentRepository.update_views(base_code, views))
        
        chapter_list = []
        poster_titles = {}
        for f in all_files:
            if f.get('type') == 'photo':
                match = re.search(r'(?i)Cap[íi]tulo\s+(\d+)', f.get('caption', ''))
                if match:
                    poster_titles[int(match.group(1))] = f.get('caption', '').split('\n')[0]

        for f in all_files:
            if f.get('type') == 'video':
                m = re.search(r'(?i)Cap[íi]tulo\s+(\d+)', f.get('caption', ''))
                if m:
                    num = int(m.group(1))
                    t = poster_titles.get(num, f.get('caption', '').split('\n')[0][:40])
                    if not t.startswith('🎬') and not t.startswith('▶️'):
                        t = f"▶️ {t[:35]}"
                    chapter_list.append({'num': num, 'title': t})
                    
        chapter_list.sort(key=lambda x: x['num'])
        
        if chapter_list:
            pos = next((i for i, c in enumerate(chapter_list) if c['num'] == target_chapter), 0)
            next_pos = pos + 1 if pos + 1 < len(chapter_list) else pos
            page = next_pos // 30
            
            start_idx = page * 30
            page_items = chapter_list[start_idx:start_idx+30]
            total_pages = math.ceil(len(chapter_list) / 30) if chapter_list else 1
            
            next_kb = []
            for ch in page_items:
                next_kb.append([InlineKeyboardButton(ch['title'], callback_data=f"req_C_{base_code}_{ch['num']}")])
                
            nav_row = []
            if page > 0: nav_row.append(InlineKeyboardButton("⬅️ Anterior", callback_data=f"req_CP_{base_code}_{page-1}"))
            if page < total_pages - 1: nav_row.append(InlineKeyboardButton("Siguiente ➡️", callback_data=f"req_CP_{base_code}_{page+1}"))
            if nav_row: next_kb.append(nav_row)
            
            try:
                await context.bot.send_message(
                    chat_id=user.id,
                    text="🍿 <b>¿Quieres ver otro capítulo?</b>\nElige de la lista:",
                    reply_markup=InlineKeyboardMarkup(next_kb),
                    parse_mode='HTML'
                )
            except: pass
        return

    if target_season is not None:
        title += f" (Temporada {target_season})"
        seasons = get_series_seasons(all_files)
        all_files = seasons.get(target_season, [])
    
    progress_data = user_stats['content_progress'].setdefault(tracking_code, {})
    unrestrict_flag = "1" if force_unrestrict else "0"
    
    if target_season is not None and render_menu:
        poster_id = content_data.get('poster_file_id')
        cap_clean = content_data.get('poster_caption', '').split('💿')[0].strip()
        
        videos = [(i, f) for i, f in enumerate(all_files) if f.get('type') == 'video']
        total_pages = math.ceil(len(videos) / 20) if videos else 1
        page_items = videos[0:20]
        
        kb = []
        for orig_idx, v in page_items:
            cap_text = format_season_episode_name(v.get('caption', ''))
            kb.append([InlineKeyboardButton(cap_text, callback_data=f"req_SVIEW_{base_code}_{target_season}_{orig_idx}")])
            
        nav_row = []
        if total_pages > 1:
            nav_row.append(InlineKeyboardButton("Siguiente ➡️", callback_data=f"req_SP_{base_code}_{target_season}_1"))
        if nav_row: kb.append(nav_row)
            
        kb.append([InlineKeyboardButton("📥 Descargar Temporada Completa", callback_data=f"send_all_{tracking_code}_{unrestrict_flag}")])
        
        msg_text = f"✅ <b>¡Temporada {target_season} Desbloqueada!</b>\n\n{html.escape(cap_clean)}\n\n👇 ¿Qué capítulo deseas ver?"
        
        if update.callback_query and update.callback_query.message.photo:
            media = InputMediaPhoto(media=poster_id, caption=msg_text, parse_mode='HTML')
            try: await update.callback_query.edit_message_media(media=media, reply_markup=InlineKeyboardMarkup(kb))
            except: await context.bot.send_photo(update.effective_chat.id, photo=poster_id, caption=msg_text, reply_markup=InlineKeyboardMarkup(kb), parse_mode='HTML')
        else:
            try: await update.message.delete()
            except: pass
            await context.bot.send_photo(update.effective_chat.id, photo=poster_id, caption=msg_text, reply_markup=InlineKeyboardMarkup(kb), parse_mode='HTML')
        return

    if target_index is not None:
        files_to_send = [all_files[target_index]]
        start_index = target_index
        progress_data['last_file_index_sent'] = target_index
    else:
        if force_resend:
            last_index = -1
            progress_data['last_file_index_sent'] = -1
        else:
            last_index = progress_data.get('last_file_index_sent', -1)

        start_index = last_index + 1
        files_to_send = all_files[start_index:]

        if not all_files:
            await update.effective_message.reply_html(f"⚠️ '<b>{html.escape(title)}</b>' aún no tiene archivos subidos.")
            return

        if not files_to_send:
            keyboard = [[
                InlineKeyboardButton("✅ Sí, reenviar todo", callback_data=f"send_reset_{tracking_code}_{unrestrict_flag}"),
                InlineKeyboardButton("❌ No", callback_data=f"ignore")
            ]]
            await update.effective_message.reply_text(
                f"Ya te envié todo de \"{title}\". ¿Quieres que te lo envíe de nuevo?",
                reply_markup=InlineKeyboardMarkup(keyboard)
            )
            return

        if last_index == -1:
            if not context.user_data.get('is_manual_send', False):
                language = get_content_language(content_data)
                await update.effective_message.reply_text(f"🎬 Entregando: {title}\n🗣️ Idioma: {language}")

            try:
                global_free = context.bot_data.get('global_forwarding_free', False)
                can_share = force_unrestrict or global_free or is_admin(user.id, context) or await is_whitelisted(user.id, context)
                
                poster_caption = add_signature_to_caption(content_data.get('poster_caption'))
                await context.bot.send_photo(
                    chat_id=user.id, 
                    photo=content_data['poster_file_id'], 
                    caption=poster_caption,
                    parse_mode='HTML',
                    protect_content=not can_share
                )
            except: pass

    await send_content_with_tracking(context, user.id, tracking_code, files_to_send, start_index, title, force_unrestrict)
    
    if target_index is None and start_index == 0:
        views = content_data.setdefault('views', {})
        identifier = f"@{user.username}" if user.username else str(user.id)
        views[identifier] = views.get(identifier, 0) + 1
        context.application.create_task(ContentRepository.update_views(base_code, views))

    if target_index is not None and target_season is not None:
        videos = [(i, f) for i, f in enumerate(all_files) if f.get('type') == 'video']
        pos = next((idx for idx, v in enumerate(videos) if v[0] == target_index), 0)
        next_pos = pos + 1 if pos + 1 < len(videos) else pos
        page = next_pos // 20
        
        start_idx = page * 20
        page_items = videos[start_idx:start_idx+20]
        total_pages = math.ceil(len(videos) / 20) if videos else 1
        
        kb = []
        for orig_idx, v in page_items:
            cap_text = format_season_episode_name(v.get('caption', ''))
            kb.append([InlineKeyboardButton(cap_text, callback_data=f"req_SVIEW_{base_code}_{target_season}_{orig_idx}")])
            
        nav_row = []
        if page > 0: nav_row.append(InlineKeyboardButton("⬅️ Anterior", callback_data=f"req_SP_{base_code}_{target_season}_{page-1}"))
        if page < total_pages - 1: nav_row.append(InlineKeyboardButton("Siguiente ➡️", callback_data=f"req_SP_{base_code}_{target_season}_{page+1}"))
        if nav_row: kb.append(nav_row)
        
        kb.append([InlineKeyboardButton("🔙 Volver a la Temporada", callback_data=f"req_S_{base_code}_{target_season}")])
        
        try:
            await context.bot.send_message(
                chat_id=user.id,
                text="🍿 <b>¿Quieres ver otro capítulo?</b>\nElige el siguiente de la lista:",
                reply_markup=InlineKeyboardMarkup(kb),
                parse_mode='HTML'
            )
        except: pass
        return

    if target_index is None and start_index + len(files_to_send) >= len(all_files):
        expected_caps = get_season_expected_caps(content_data.get('content_files', []), target_season) if target_season else 0
        uploaded_videos = len([f for f in all_files if f['type'] == 'video'])
        
        if 0 < uploaded_videos < expected_caps:
            show_update_button = True
            days_passed = 6 
            try:
                pool = get_pool()
                async with pool.acquire() as conn:
                    updated_at = await conn.fetchval("SELECT updated_at FROM contenido WHERE code = $1", base_code)
                if updated_at:
                    if updated_at.tzinfo is None:
                        updated_at = pytz.utc.localize(updated_at)
                    now_utc = datetime.datetime.now(pytz.utc)
                    days_passed = (now_utc - updated_at).days
                    if days_passed < 6: show_update_button = False
            except: pass

            if show_update_button:
                upd_kb = [[InlineKeyboardButton("🔔 Solicitar Actualización", callback_data=f"req_upd_{base_code}_{target_season}")]]
                try:
                    await context.bot.send_message(chat_id=user.id, text=f"🎬 <b>¡Atención!</b> Has llegado al último capítulo disponible por ahora.\n\nSegún nuestros registros, esta temporada tiene <b>{expected_caps} capítulos</b> y hasta el momento tenemos <b>{uploaded_videos}</b>.\n¿Deseas pedir los capítulos faltantes?", reply_markup=InlineKeyboardMarkup(upd_kb), parse_mode='HTML')
                except: pass
            else:
                dias_faltantes = 6 - days_passed
                dia_str = "día" if dias_faltantes == 1 else "días"
                try:
                    await context.bot.send_message(chat_id=user.id, text=f"🎬 <b>Temporada en Emisión</b>\n\nHas llegado al último capítulo disponible (<b>{uploaded_videos}/{expected_caps}</b>).\n⏳ <i>El último episodio se subió hace poco. El siguiente debería estar disponible en aproximadamente <b>{dias_faltantes} {dia_str}</b>.</i>", parse_mode='HTML')
                except: pass

    global_free = context.bot_data.get('global_forwarding_free', False)
    can_share_check = force_unrestrict or global_free or is_admin(user.id, context) or await is_whitelisted(user.id, context)

    bot_username = (await context.bot.get_me()).username
    sig = get_referral_signature(str(user.id))
    share_url = f"https://t.me/{bot_username}?start={base_code}_u_{user.id}_{sig}"
    encoded_text = urllib.parse.quote(f"¡Te recomiendo ver {title} en FC Pelis! 🍿")
    tg_share_url = f"https://t.me/share/url?url={share_url}&text={encoded_text}"

    if not can_share_check and target_index is None:
        unlock_kb = [
            [InlineKeyboardButton("🔓 Desbloquear Reenvío (2 pasos)", callback_data=f"req_unlock_{tracking_code}")],
            [InlineKeyboardButton("↗️ Compartir con un amigo", url=tg_share_url)]
        ]
        try:
            await context.bot.send_message(
                chat_id=user.id,
                text=(f"🎁 <b>¿Quieres compartir o guardar {html.escape(title)}?</b>\n\nActualmente este contenido está protegido.\nApoya al canal pasando por <b>2 enlaces rápidos</b> para habilitar el reenvío libre, o invita a un amigo con el botón de abajo."),
                reply_markup=InlineKeyboardMarkup(unlock_kb),
                parse_mode='HTML'
            )
        except: pass

    if target_season is not None and target_index is None:
        seasons = get_series_seasons(content_data.get('content_files', []))
        other_seasons_kb = []
        row = []
        is_many = len(seasons) > 5
        
        for s_num in sorted(seasons.keys()):
            video_count = len([x for x in seasons[s_num] if x['type'] == 'video'])
            if s_num != target_season and video_count > 0:
                if is_many:
                    row.append(InlineKeyboardButton(f"📺 T{s_num} ({video_count} caps)", callback_data=f"req_S_{base_code}_{s_num}"))
                    if len(row) == 2:
                        other_seasons_kb.append(row)
                        row = []
                else:
                    other_seasons_kb.append([InlineKeyboardButton(f"📺 Ver Temporada {s_num} ({video_count} caps)", callback_data=f"req_S_{base_code}_{s_num}")])
        if row: other_seasons_kb.append(row)
                
        if other_seasons_kb:
            try: await context.bot.send_message(chat_id=user.id, text=f"🍿 <b>¿Quieres seguir viendo {html.escape(base_title)}?</b>\n\n👇 Elige otra temporada:", reply_markup=InlineKeyboardMarkup(other_seasons_kb), parse_mode='HTML')
            except: pass

# --- ENRUTADOR DE ENTREGAS Y PAGOS INDIVIDUALES ---

async def execute_delivery_or_payment(update: Update, context: ContextTypes.DEFAULT_TYPE, user, content_code: str, is_adm: bool, target_season: int = None, force_resend: bool = False, target_chapter: int = None, target_index: int = None):
    content_db = context.bot_data.get('content_db', {})
    base_data = content_db.get(content_code, {})
    
    # --- BARRERA DE EXCLUSIVIDAD VIP 3 DÍAS ---
    message_obj = update.callback_query.message if update.callback_query else update.effective_message
    if await check_vip_exclusivity(context, user.id, content_code, base_data, message_obj):
        return 
    
    sending_paused = context.bot_data.get('sending_paused', False)
    
    is_vip = is_adm or await is_whitelisted(user.id, context)
    user_stats = await ensure_user_loaded(user.id, user.full_name, context)
    free_passes_set = user_stats['free_passes']
    base_code = content_code
    has_free_pass = base_code in free_passes_set
    
    if target_chapter is not None: 
        tracking_code = f"{content_code}_C{target_chapter}"
        total_files = 1
    elif target_season is not None: 
        tracking_code = f"{content_code}_S{target_season}"
        seasons = get_series_seasons(base_data.get('content_files', []))
        total_files = len(seasons.get(target_season, []))
    else: 
        tracking_code = content_code
        total_files = len(base_data.get('content_files', []))
        
    progress = user_stats['content_progress'].setdefault(tracking_code, {})
    unlocked_files = progress.get('unlocked_files', 0)
    unlocked_via_vip = progress.get('unlocked_via_vip', False)
    
    # -------------------------------------------------------------
    # 🛡️ LA TRAMPA VIP: SEGURO ANTI-ABUSO
    # -------------------------------------------------------------
    if not is_vip and unlocked_via_vip:
        unlocked_files = 0
        unlocked_via_vip = False
        progress['unlocked_files'] = 0
        progress['unlocked_via_vip'] = False
        context.application.create_task(UserRepository.update_user_progress(user.id, {
            'progress': user_stats['content_progress'],
            'weekly_shares': user_stats.get('weekly_shares', {}),
            'free_passes': list(user_stats.get('free_passes', set()))
        }))

    # -------------------------------------------------------------
    # VALIDACIÓN DE ACCESO INDIVIDUAL (Mega-Series / Chapters)
    # -------------------------------------------------------------
    parent_season_has_access = False
    if target_chapter is not None:
        seasons = get_series_seasons(base_data.get('content_files', []))
        chapter_season = None
        for s_num, s_files in seasons.items():
            for f in s_files:
                cap = f.get('caption', '')
                if re.search(rf'\bCap[íi]tulo\s+{target_chapter}(?!\d)', cap, re.IGNORECASE):
                    chapter_season = s_num
                    break
            if chapter_season is not None: break
            
        if chapter_season is not None:
            season_tracking = f"{content_code}_S{chapter_season}"
            s_prog = user_stats['content_progress'].get(season_tracking, {})
            s_unlocked = s_prog.get('unlocked_files', 0)
            s_vip = s_prog.get('unlocked_via_vip', False)
            
            if not is_vip and s_vip:
                s_prog['unlocked_files'] = 0
                s_prog['unlocked_via_vip'] = False
                s_unlocked = 0
                
            s_total = len(seasons.get(chapter_season, []))
            if s_unlocked >= s_total and s_total > 0:
                parent_season_has_access = True

    has_access = False
    just_used_free_pass = False
    
    if is_vip:
        has_access = True
        progress['unlocked_files'] = total_files
        progress['unlocked_via_vip'] = True
    elif has_free_pass:
        has_access = True
        just_used_free_pass = True
        progress['unlocked_files'] = total_files
        progress['unlocked_via_vip'] = False
        free_passes_set.discard(base_code)
    elif unlocked_files >= total_files and total_files > 0:
        has_access = True
    elif parent_season_has_access:
        has_access = True

    if is_vip or just_used_free_pass:
        context.application.create_task(UserRepository.update_user_progress(user.id, {
            'progress': user_stats['content_progress'],
            'weekly_shares': user_stats.get('weekly_shares', {}),
            'free_passes': list(user_stats.get('free_passes', set()))
        }))

    if has_access:
        if target_chapter is None and target_season is None:
            last_index = -1 if force_resend else progress.get('last_file_index_sent', -1)
            if 0 <= last_index < total_files - 1 and not force_resend:
                remaining_files = base_data.get('content_files', [])[last_index + 1:]
                remaining_videos = [f for f in remaining_files if f['type'] == 'video']
                
                if len(remaining_videos) > 0:
                    first_vid = remaining_videos[0].get('caption', 'Capítulo').split('\n')[0][:20]
                    last_vid = remaining_videos[-1].get('caption', 'Capítulo').split('\n')[0][:20]
                    summary_text = f"{first_vid}" if len(remaining_videos) == 1 else f"{first_vid} a {last_vid}"
                    
                    kb = [
                        [InlineKeyboardButton(f"▶️ Continuar (Faltan {len(remaining_videos)} caps)", callback_data=f"cont_yes_{tracking_code}")],
                        [InlineKeyboardButton("🔁 Reenviar desde el principio", callback_data=f"cont_no_{tracking_code}")]
                    ]
                    
                    title = base_data.get('title', 'Contenido')
                    await update.effective_message.reply_html(
                        f"🎬 <b>{html.escape(title)}</b>\n\nYa habías empezado a ver esto antes.\nHemos detectado contenido nuevo: <i>{html.escape(summary_text)}</i>\n\n¿Qué deseas hacer?",
                        reply_markup=InlineKeyboardMarkup(kb)
                    )
                    return

        if sending_paused and not is_adm:
            await UserRepository.save_pending_delivery(user.id, tracking_code)
            await update.effective_message.reply_html("🚧 <b>Mantenimiento</b>\nEl servicio de envío está pausado. Como tienes acceso, tu contenido ha sido puesto en la cola prioritaria y te llegará al reanudar.")
            return
            
        await _send_actual_content(update, context, tracking_code, force_resend=force_resend, render_menu=(target_index is None), target_index=target_index)
        return

    # EJECUCIÓN CON CRÉDITOS
    credits = await UserRepository.get_fresh_credits(user.id)
    
    if credits > 0:
        new_credits = credits - 1
        await UserRepository.update_user_stats(user.id, user.full_name, new_credits, 0)
        user_stats['reward_credits'] = new_credits
        
        progress['unlocked_files'] = total_files
        progress['unlocked_via_vip'] = False
        context.application.create_task(UserRepository.update_user_progress(user.id, {
            'progress': user_stats['content_progress'],
            'weekly_shares': user_stats.get('weekly_shares', {}),
            'free_passes': list(user_stats.get('free_passes', set()))
        }))
        
        await update.effective_message.reply_html(f"✅ Canjeando 1 crédito. Te quedan: <b>{new_credits}</b>.")
        
        if sending_paused and not is_adm:
            await UserRepository.save_pending_delivery(user.id, tracking_code)
            await update.effective_message.reply_html("🚧 <b>Mantenimiento</b>\nHemos procesado tu crédito, pero los envíos están pausados momentáneamente.\n✅ <b>Tu contenido está en cola</b> y llegará automáticamente al finalizar el mantenimiento.")
            return

        await _send_actual_content(update, context, tracking_code, force_resend=force_resend, render_menu=(target_index is None), target_index=target_index)
    else:
        # SIN CRÉDITOS -> ACORTADOR
        if sending_paused and not is_adm:
            await update.effective_message.reply_html("🚧 <b>Mantenimiento</b>\nEl sistema de envío está pausado por mantenimiento.\n🚫 No podemos generar enlaces de desbloqueo en este momento.\nPor favor, intenta solicitar tu contenido cuando el servicio se reanude.")
            return

        token_to_save = f"reset_{tracking_code}" if force_resend else tracking_code
        token = await ContentRepository.create_temp_access_token(token_to_save, user.id)
        if not token:
            await update.effective_message.reply_text("❌ Error temporal generando enlace. Intenta de nuevo.")
            return

        await _increment_global_stat(context, 'acortadores_ver')
        encrypted_payload = CryptoService.encrypt_payload(token)
        bot_username = (await context.bot.get_me()).username
        unlock_url = f"{LANDING_PAGE_URL}#bot={bot_username}&start={encrypted_payload}"
        
        sig = get_referral_signature(str(user.id))
        share_url = f"https://t.me/{bot_username}?start={base_code}_u_{user.id}_{sig}"
        encoded_text = urllib.parse.quote("¡Te invito a ver esto en FC Pelis! 🍿")
        tg_share_url = f"https://t.me/share/url?url={share_url}&text={encoded_text}"
        
        season_lbl = f" (Temporada {target_season})" if target_season is not None else ""
        if target_chapter is not None:
            season_lbl = f" (Capítulo {target_chapter})"
            
        keyboard = [
            [InlineKeyboardButton("🔓 Desbloquear Contenido", url=unlock_url)],
            [InlineKeyboardButton("↗️ Compartir con un amigo", url=tg_share_url)]
        ]
        await update.effective_message.reply_html(
            f"<b>🔒 Contenido Protegido{season_lbl}</b>\n\nPara ver este contenido gratis, completa el paso de verificación en nuestra web.\n<i>Esto nos ayuda a mantener el bot activo.</i>",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )


def get_alternative_languages(content_db: dict, target_code: str) -> list:
    target_item = content_db.get(target_code)
    if not target_item: return []
    target_title = remove_accents(target_item.get('title', '').strip().lower())
    target_type = target_item.get('type', '')
    alternatives = []
    for code, data in content_db.items():
        if code == target_code: continue
        current_title = remove_accents(data.get('title', '').strip().lower())
        if current_title == target_title and data.get('type') == target_type:
            lang = get_content_language(data)
            alternatives.append({'code': code, 'lang': lang})
    return alternatives

async def process_content_request(update: Update, context: ContextTypes.DEFAULT_TYPE, user, content_code: str, is_adm: bool):
    content_db = context.bot_data.get('content_db', {})
    content_data = content_db.get(content_code, {})
    
    bot_username = (await context.bot.get_me()).username
    sig = get_referral_signature(str(user.id))
    share_url = f"https://t.me/{bot_username}?start={content_code}_u_{user.id}_{sig}"
    
    if content_data.get('type') == 'serie':
        files = content_data.get('content_files', [])
        
        poster_titles = {}
        for f in files:
            if f.get('type') == 'photo':
                match = re.search(r'(?i)Cap[íi]tulo\s+(\d+)', f.get('caption', ''))
                if match:
                    poster_titles[int(match.group(1))] = f.get('caption', '').split('\n')[0]

        unique_chapters = []
        for f in files:
            if f.get('type') == 'video':
                cap = f.get('caption', '')
                match = re.search(r'(?i)Cap[íi]tulo\s+(\d+)', cap)
                if match:
                    num = int(match.group(1))
                    t = poster_titles.get(num, cap.split('\n')[0][:40])
                    if not t.startswith('🎬') and not t.startswith('▶️'):
                        t = f"▶️ {t[:35]}"
                    unique_chapters.append({'num': num, 'title': t})
                    
        if unique_chapters:
            unique_chapters.sort(key=lambda x: x['num'])
            ITEMS_PER_PAGE_CHAP = 30
            total_pages = math.ceil(len(unique_chapters) / ITEMS_PER_PAGE_CHAP) if unique_chapters else 1
            page_items = unique_chapters[0:ITEMS_PER_PAGE_CHAP]
            
            title = content_data.get('title', 'Serie')
            msg = f"📺 <b>{html.escape(title)}</b>\n\n📑 <b>Lista de Capítulos (Pág 1/{total_pages})</b>\nElige el capítulo que deseas ver:"
            
            kb = []
            for ch in page_items:
                kb.append([InlineKeyboardButton(ch['title'], callback_data=f"req_C_{content_code}_{ch['num']}")])
                
            nav_row = []
            if total_pages > 1:
                nav_row.append(InlineKeyboardButton("Siguiente ➡️", callback_data=f"req_CP_{content_code}_1"))
            if nav_row:
                kb.append(nav_row)
                
            encoded_text = urllib.parse.quote(f"¡Te recomiendo la serie {title}! 📺")
            tg_share_url = f"https://t.me/share/url?url={share_url}&text={encoded_text}"
            kb.append([InlineKeyboardButton("↗️ Compartir serie con un amigo", url=tg_share_url)])
                
            poster_id = content_data.get('poster_file_id')
            if poster_id:
                try:
                    await context.bot.send_photo(chat_id=update.effective_chat.id, photo=poster_id, caption=msg, reply_markup=InlineKeyboardMarkup(kb), parse_mode='HTML')
                    return
                except: pass
            
            await update.effective_message.reply_html(msg, reply_markup=InlineKeyboardMarkup(kb))
            return

        seasons = get_series_seasons(files)
        valid_seasons = {s_num: s_data for s_num, s_data in seasons.items() if len([x for x in s_data if x['type'] == 'video']) > 0}
        
        if valid_seasons:
            if len(valid_seasons) == 1:
                single_season_num = list(valid_seasons.keys())[0]
                await execute_delivery_or_payment(update, context, user, content_code, is_adm, target_season=single_season_num)
                return
            
            kb = []
            row = []
            is_many = len(valid_seasons) > 5
            
            for s_num in sorted(valid_seasons.keys()):
                video_count = len([x for x in valid_seasons[s_num] if x['type'] == 'video'])
                if is_many:
                    btn_text = f"📺 T{s_num} ({video_count} caps)"
                    row.append(InlineKeyboardButton(btn_text, callback_data=f"req_S_{content_code}_{s_num}"))
                    if len(row) == 2:
                        kb.append(row)
                        row = []
                else:
                    btn_text = f"📺 Temporada {s_num} ({video_count} caps)"
                    kb.append([InlineKeyboardButton(btn_text, callback_data=f"req_S_{content_code}_{s_num}")])
            if row:
                kb.append(row)
            
            title = content_data.get('title', 'Serie')
            encoded_text = urllib.parse.quote(f"¡Te recomiendo la serie {title}! 📺")
            tg_share_url = f"https://t.me/share/url?url={share_url}&text={encoded_text}"
            kb.append([InlineKeyboardButton("↗️ Compartir serie con un amigo", url=tg_share_url)])
            
            poster_id = content_data.get('poster_file_id')
            orig_caption = content_data.get('poster_caption', '')
            clean_cap = re.sub(r'Comparte el canal.*', '', orig_caption, flags=re.DOTALL).strip()
            clean_cap = re.sub(r'💿.*', '', clean_cap).strip()
            
            msg_text = f"{clean_cap}\n\n👇 <b>Selecciona la temporada que deseas ver:</b>"
            
            if poster_id:
                try:
                    await context.bot.send_photo(chat_id=update.effective_chat.id, photo=poster_id, caption=msg_text, reply_markup=InlineKeyboardMarkup(kb), parse_mode='HTML')
                    return
                except: pass
            
            await update.effective_message.reply_html(f"🎬 <b>{html.escape(title)}</b>\n\n👇 Selecciona la temporada que deseas ver:", reply_markup=InlineKeyboardMarkup(kb))
            return

    await execute_delivery_or_payment(update, context, user, content_code, is_adm, target_season=None)

# --- CALLBACKS DE MENÚ NETFLIX Y ENTREGAS ---

async def send_all_season_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    try: await query.message.delete()
    except: pass
    
    parts = query.data.split('_')
    unrestrict_flag = (parts[-1] == "1")
    tracking_code = "_".join(parts[2:-1])
    
    await _send_actual_content(update, context, tracking_code, force_resend=False, force_unrestrict=unrestrict_flag, render_menu=False)

async def send_reset_season_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    try: await query.message.delete()
    except: pass
    
    parts = query.data.split('_') 
    unrestrict_flag = (parts[-1] == "1")
    tracking_code = "_".join(parts[2:-1])
    
    await _send_actual_content(update, context, tracking_code, force_resend=True, force_unrestrict=unrestrict_flag, render_menu=False)


# --- CALLBACKS DE INTERFAZ ---

async def chap_delivery_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    try: await query.message.delete()
    except: pass
    parts = query.data.split('_') 
    content_code = parts[2]
    index = int(parts[3])
    user = update.effective_user
    is_adm = is_admin(user.id, context)
    await execute_delivery_or_payment(update, context, user, content_code, is_adm, target_chapter=index)

async def request_update_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    parts = query.data.split('_')
    content_code = parts[2]
    season_num = parts[3]
    content_db = context.bot_data.get('content_db', {})
    if content_code in content_db:
        data = content_db[content_code]
        title = data.get('title', 'Desconocido')
        subs = data.setdefault('pending_subscribers', [])
        if update.effective_user.id not in subs:
            subs.append(update.effective_user.id)
            context.application.create_task(ContentRepository.update_content_metadata(content_code, data))
        try:
            msg = (
                f"🔔 <b>SOLICITUD DE ACTUALIZACIÓN</b> 🔔\n\n"
                f"👤 <b>Usuario:</b> {update.effective_user.mention_html()} (<code>{update.effective_user.id}</code>)\n"
                f"🎬 <b>Serie:</b> {html.escape(title)} (Temporada {season_num})\n"
                f"🆔 <b>Code:</b> <code>{content_code}</code>\n\n"
                f"<i>Faltan capítulos por subir según el póster. El usuario ha sido suscrito para ser notificado.</i>"
            )
            await context.bot.send_message(PETITIONS_CHANNEL_ID, msg, parse_mode='HTML')
        except: pass
        await query.edit_message_text(f"✅ <b>Petición enviada a los administradores.</b>\n\nTe avisaremos por mensaje privado en cuanto los nuevos capítulos estén disponibles.", parse_mode='HTML')
    else:
        await query.edit_message_text("❌ Error, contenido no encontrado.")

async def continue_watching_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    try: await query.message.delete()
    except: pass
    parts = query.data.split('_', 2)
    action = parts[1]
    tracking_code = parts[2]
    user = update.effective_user
    is_adm = is_admin(user.id, context)
    target_season = None
    content_code = tracking_code
    if "_S" in tracking_code:
        content_code, s_str = tracking_code.split("_S")
        target_season = int(s_str)
    force_resend = (action == "no")
    await execute_delivery_or_payment(update, context, user, content_code, is_adm, target_season=target_season, force_resend=force_resend)

async def unlock_forwarding_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    try: await query.message.delete()
    except: pass
    tracking_code = query.data.replace('req_unlock_', '')
    user = update.effective_user
    token = await ContentRepository.create_temp_access_token(f"unlock_1_{tracking_code}", user.id)
    if not token:
        await update.effective_message.reply_text("❌ Error temporal generando enlace. Intenta de nuevo.")
        return
    await _increment_global_stat(context, 'acortadores_compartir')
    encrypted_payload = CryptoService.encrypt_payload(token)
    bot_username = (await context.bot.get_me()).username
    unlock_url = f"{LANDING_PAGE_URL}#bot={bot_username}&start={encrypted_payload}"
    kb = [[InlineKeyboardButton("🔓 Ir al Paso 1", url=unlock_url)]]
    await update.effective_message.reply_html(
        "<b>🔓 Desbloqueo de Reenvío (Paso 1 de 2)</b>\n\n"
        "Para poder reenviar o guardar este contenido, ayúdanos pasando por 2 enlaces rápidos.\n"
        "<i>¡Haz clic abajo para iniciar el primer paso!</i>",
        reply_markup=InlineKeyboardMarkup(kb)
    )

async def season_selection_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    try: await query.message.delete()
    except: pass
    parts = query.data.split('_')
    content_code = parts[2]
    season_num = int(parts[3])
    user = update.effective_user
    is_adm = is_admin(user.id, context)
    await execute_delivery_or_payment(update, context, user, content_code, is_adm, target_season=season_num)

async def language_selection_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    try: await query.message.delete()
    except: pass
    content_code = query.data.replace('lang_proceed_', '')
    user = update.effective_user
    is_adm = is_admin(user.id, context)
    await process_content_request(update, context, user, content_code, is_adm)

# --- COMANDO /START (ENTRADA PRINCIPAL) ---

@check_banned
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    
    if not is_service_active(context) and not is_admin(user.id, context):
        await update.message.reply_html(SHUTDOWN_MESSAGE)
        return

    if not await check_membership_status(context, user.id):
        msg_text = (
            "👋 <b>¡Hola! Para usar el bot, necesitas unirte a nuestros canales.</b>\n\n"
            "1️⃣ Únete al Grupo Principal.\n"
            "2️⃣ Únete al Canal Oficial.\n\n"
            "<i>Una vez dentro, vuelve a presionar /start o el enlace que usaste.</i>"
        )
        kb = [
            [InlineKeyboardButton("Unirme al Grupo", url=f"https://t.me/{CHANNEL_USERNAME.lstrip('@')}")],
            [InlineKeyboardButton("Unirme al Canal", url=CHANNEL_URL2)], 
        ]
        if context.args:
            arg = context.args[0].strip()
            bot_username = (await context.bot.get_me()).username
            kb.append([InlineKeyboardButton("🔄 ¡Ya me uní! (Reintentar)", url=f"https://t.me/{bot_username}?start={arg}")])
        
        await update.message.reply_html(msg_text, reply_markup=InlineKeyboardMarkup(kb))
        return

    # GARANTÍA DE MEMORIA: Leemos TODO desde la BD para no sobrescribir nada
    user_stats = await ensure_user_loaded(user.id, user.full_name, context)

    sending_paused = context.bot_data.get('sending_paused', False)
    is_adm = is_admin(user.id, context)

    if not context.args:
        if is_adm: await update.message.reply_html(f"¡Hola Admin {user.mention_html()}!")
        else: await update.message.reply_text(f"¡Hola! Soy el bot de {CHANNEL_USERNAME}. Usa el canal para buscar contenido.")
        return

    arg = context.args[0].strip()

    # --- Detección de enlace de Compartir con Amigo ---
    referrer_name = None
    ref_id = None
    
    if "_u_" in arg:
        parts = arg.split("_u_")
        arg = parts[0] 
        if len(parts) > 1:
            ref_data = parts[1].split("_")
            if len(ref_data) == 2:
                temp_ref_id = ref_data[0]
                temp_sig = ref_data[1]
                expected_sig = get_referral_signature(temp_ref_id)
                
                if temp_sig == expected_sig:
                    ref_id = temp_ref_id
                    ref_user = await ensure_user_loaded(int(ref_id), "Un amigo", context)
                    referrer_name = ref_user.get('name', 'Un amigo')

    is_uuid = False
    try:
        uuid.UUID(arg)
        is_uuid = True
    except ValueError:
        is_uuid = False

    if is_uuid:
        tracking_code = await ContentRepository.redeem_temp_access_token(arg, user.id)
        if tracking_code:
            logger.info(f"Usuario {user.id} canjeó token web exitosamente para {tracking_code}.")
            
            force_resend_flag = False
            if tracking_code.startswith("reset_"):
                force_resend_flag = True
                tracking_code = tracking_code.replace("reset_", "")

            if tracking_code.startswith("unlock_1_"):
                real_code = tracking_code.replace("unlock_1_", "")
                token2 = await ContentRepository.create_temp_access_token(f"unlock_2_{real_code}", user.id)
                if token2:
                    await _increment_global_stat(context, 'acortadores_compartir')
                    encrypted_payload = CryptoService.encrypt_payload(token2)
                    bot_username = (await context.bot.get_me()).username
                    unlock_url = f"{LANDING_PAGE_URL}#bot={bot_username}&start={encrypted_payload}"
                    kb = [[InlineKeyboardButton("🔓 Siguiente y Último Paso", url=unlock_url)]]
                    await update.message.reply_html("✅ <b>¡Primer enlace completado!</b>\n\nFalta <b>1 solo paso</b> para desbloquear el contenido y que puedas reenviarlo libremente.", reply_markup=InlineKeyboardMarkup(kb))
                else: await update.message.reply_text("❌ Error generando el segundo enlace. Intenta de nuevo.")
                return

            elif tracking_code.startswith("unlock_2_"):
                real_code = tracking_code.replace("unlock_2_", "")
                await update.message.reply_html("🎉 <b>¡Desbloqueo Exitoso!</b>\n\nEnviando el contenido sin restricciones para que puedas guardarlo o compartirlo...")
                await _send_actual_content(update, context, real_code, force_resend=True, force_unrestrict=True, render_menu=False)
                return

            # --- NUEVO: EMBUDO DE MONETIZACIÓN DE IA ---
            elif tracking_code == "ai_reload_1":
                token2 = await ContentRepository.create_temp_access_token("ai_reload_2", user.id)
                if token2:
                    await _increment_global_stat(context, 'acortadores_compartir')
                    encrypted_payload = CryptoService.encrypt_payload(token2)
                    bot_username = (await context.bot.get_me()).username
                    unlock_url = f"{LANDING_PAGE_URL}#bot={bot_username}&start={encrypted_payload}"
                    kb = [[InlineKeyboardButton("🔋 Siguiente y Último Paso", url=unlock_url)]]
                    await update.message.reply_html("✅ <b>¡Primer enlace completado!</b>\n\nFalta <b>1 solo paso</b> para recargar tu energía de Inteligencia Artificial 🔋.", reply_markup=InlineKeyboardMarkup(kb))
                else: 
                    await update.message.reply_text("❌ Error generando el segundo enlace. Intenta de nuevo.")
                return

            elif tracking_code == "ai_reload_2":
                user_stats = await ensure_user_loaded(user.id, user.full_name, context)
                progress_data = user_stats.setdefault('content_progress', {})
                ai_stats = progress_data.setdefault('ai_search_stats', {'date': '', 'daily_count': 0, 'total_count': 0})
                
                ai_stats['daily_count'] = max(0, ai_stats.get('daily_count', 0) - 10)
                
                context.application.create_task(UserRepository.update_user_progress(user.id, {
                    'progress': user_stats['content_progress'],
                    'weekly_shares': user_stats.get('weekly_shares', {}),
                    'free_passes': list(user_stats.get('free_passes', set()))
                }))
                
                await update.message.reply_html("🔋 <b>¡Energía Recargada Exitosamente!</b> 🎉\n\nSe te han acreditado <b>+10 usos de Inteligencia Artificial</b>. ¡Ya puedes volver a buscar!")
                return
                
            # --- VALIDACIÓN DE ARCHIVOS DESBLOQUEADOS TRAS ACORTADOR ---
            base_code = tracking_code.split('_S')[0] if '_S' in tracking_code else tracking_code
            if "_C" in base_code: base_code = base_code.split('_C')[0]
            content_db = context.bot_data.get('content_db', {})
            base_data = content_db.get(base_code, {})
            
            total_files = 1
            if "_S" in tracking_code:
                target_season = int(tracking_code.split('_S')[1])
                seasons = get_series_seasons(base_data.get('content_files', []))
                total_files = len(seasons.get(target_season, []))
            elif "_C" not in tracking_code:
                total_files = len(base_data.get('content_files', []))

            user_stats = await ensure_user_loaded(user.id, user.full_name, context)
            progress = user_stats['content_progress'].setdefault(tracking_code, {})
            progress['unlocked_files'] = total_files
            progress['unlocked_via_vip'] = False 
            
            context.application.create_task(UserRepository.update_user_progress(user.id, {
                'progress': user_stats['content_progress'],
                'weekly_shares': user_stats.get('weekly_shares', {}),
                'free_passes': list(user_stats.get('free_passes', set()))
            }))

            if sending_paused and not is_adm:
                await UserRepository.save_pending_delivery(user.id, tracking_code)
                await update.message.reply_html("🚧 <b>Mantenimiento en Curso</b>\n\nEl envío de contenido está pausado temporalmente por mantenimiento.\n✅ <b>Tu contenido ha sido encolado</b> y se te enviará automáticamente apenas se reanude el servicio.")
                return

            await _send_actual_content(update, context, tracking_code, force_resend=force_resend_flag)
        else:
            await update.message.reply_html("🚫 <b>Enlace Inválido o Expirado</b>\n\nEste enlace ya fue usado o ha caducado (duran 1 hora).")
        return

    is_direct = False
    if arg.endswith('_dir'):
        is_direct = True
        arg = arg[:-4]

    content_code = arg
    content_db = context.bot_data.get('content_db', {})
    
    if content_code in content_db:
        
        # --- BARRERA EXCLUSIVA DE 3 DÍAS AL ENTRAR AL BOT ---
        message_obj = update.callback_query.message if update.callback_query else update.effective_message
        if await check_vip_exclusivity(context, user.id, content_code, content_db[content_code], message_obj):
            return

        # --- Lógica de Referidos VIP ---
        if referrer_name and ref_id:
            c_type = content_db[content_code].get('type', 'contenido')
            tipo_str = "esta película 🍿" if c_type == 'pelicula' else "esta serie 📺"
            
            ref_is_vip = False
            try:
                r_id_int = int(ref_id)
                if is_admin(r_id_int, context) or await is_whitelisted(r_id_int, context):
                    ref_is_vip = True
            except: pass

            if ref_is_vip:
                ref_user_data = await ensure_user_loaded(int(ref_id), "Un amigo", context)
                current_week = datetime.datetime.now(pytz.timezone(TIMEZONE_STR)).strftime('%G-%V')
                weekly_shares = ref_user_data.get('weekly_shares', {'week': current_week, 'count': 0})
                
                if weekly_shares.get('week') != current_week:
                    weekly_shares = {'week': current_week, 'count': 0}
                    
                if weekly_shares['count'] < 10:
                    weekly_shares['count'] += 1
                    ref_user_data['weekly_shares'] = weekly_shares
                    
                    user_data = context.bot_data['users'][str(user.id)]
                    free_passes = user_data.setdefault('free_passes', set())
                    free_passes.add(content_code)
                    
                    user_data_to_save = {
                        'progress': user_data.get('content_progress', {}),
                        'weekly_shares': user_data.get('weekly_shares', {}),
                        'free_passes': list(free_passes)
                    }
                    context.application.create_task(UserRepository.update_user_progress(user.id, user_data_to_save))

                    ref_data_to_save = {
                        'progress': ref_user_data.get('content_progress', {}),
                        'weekly_shares': weekly_shares,
                        'free_passes': list(ref_user_data.get('free_passes', set()))
                    }
                    context.application.create_task(UserRepository.update_user_progress(int(ref_id), ref_data_to_save))
                    
                    try: await update.message.reply_html(f"💎 ¡Hola! Tu amigo VIP <b>{html.escape(referrer_name)}</b> te ha invitado a ver {tipo_str}.\n\n¡Gracias a tu amigo <b>puedes verla directo sin acortadores</b>! 🎉")
                    except: pass
                else:
                    try: await update.message.reply_html(f"👋 ¡Hola! Tu amigo <b>{html.escape(referrer_name)}</b> te ha invitado a ver {tipo_str}. ¡Disfruta!")
                    except: pass
            else:
                try: await update.message.reply_html(f"👋 ¡Hola! Tu amigo <b>{html.escape(referrer_name)}</b> te ha invitado a ver {tipo_str}. ¡Disfruta!")
                except: pass

        if not is_direct:
            alts = get_alternative_languages(content_db, content_code)
            if alts:
                target_data = content_db[content_code]
                title = target_data.get('title', 'Contenido')
                current_lang = get_content_language(target_data)
                
                msg = (f"🎬 <b>{html.escape(title)}</b>\n"
                       f"🗣 <b>Idioma seleccionado:</b> {html.escape(current_lang)}\n\n"
                       f"<i>¿Es este el idioma en el que deseas ver el contenido?</i>")
                
                kb = [[InlineKeyboardButton(f"✅ Sí, continuar en {current_lang}", callback_data=f"lang_proceed_{content_code}")]]
                for alt in alts: kb.append([InlineKeyboardButton(f"🌐 Cambiar a {alt['lang']}", callback_data=f"lang_proceed_{alt['code']}")])
                
                bot_username = (await context.bot.get_me()).username
                sig = get_referral_signature(str(user.id))
                share_url = f"https://t.me/{bot_username}?start={content_code}_u_{user.id}_{sig}"
                encoded_text = urllib.parse.quote(f"¡Te recomiendo ver {title} en FC Pelis! 🍿")
                tg_share_url = f"https://t.me/share/url?url={share_url}&text={encoded_text}"
                kb.append([InlineKeyboardButton("↗️ Compartir con un amigo", url=tg_share_url)])
                
                await update.effective_message.reply_html(msg, reply_markup=InlineKeyboardMarkup(kb))
                return
                
        await process_content_request(update, context, user, content_code, is_adm)
    else:
        await update.message.reply_text("❌ Código de contenido no reconocido.")