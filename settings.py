import os
import logging
from dotenv import load_dotenv

# Cargar variables del archivo .env al inicio
load_dotenv()

logger = logging.getLogger(__name__)

def get_env_variable(var_name, default=None, required=True):
    """Obtiene una variable de entorno o lanza un error si es obligatoria y falta."""
    value = os.getenv(var_name, default)
    if required and value is None:
        error_msg = f"❌ CRÍTICO: La variable de entorno obligatoria '{var_name}' no está configurada en el .env."
        logger.critical(error_msg)
        raise ValueError(error_msg)
    return value

def get_int_env(var_name, default=None, required=True):
    """Obtiene una variable de entorno y la convierte a entero."""
    value = get_env_variable(var_name, default, required)
    if value is None: return None
    try:
        return int(value)
    except ValueError:
        error_msg = f"❌ CRÍTICO: La variable '{var_name}' debe ser un número entero. Valor actual: {value}"
        logger.critical(error_msg)
        raise ValueError(error_msg)

def get_list_env(var_name, separator=",", required=True):
    """Obtiene una lista de enteros separados por comas (ej: IDs de canales)."""
    value = get_env_variable(var_name, "", required)
    if not value: return []
    try:
        return [int(x.strip()) for x in value.split(separator) if x.strip()]
    except ValueError:
        error_msg = f"❌ CRÍTICO: La variable '{var_name}' debe ser una lista de números separados por '{separator}'."
        logger.critical(error_msg)
        raise ValueError(error_msg)

# --- CREDENCIALES DEL BOT ---
BOT_TOKEN = get_env_variable("BOT_TOKEN")

# --- BASE DE DATOS ---
# Soporte para ambas variables según tu .env (SUPABASE_DB_URL o DB_URI)
SUPABASE_DB_URL = os.getenv("SUPABASE_DB_URL")
DB_URI = get_env_variable("DB_URI", default=SUPABASE_DB_URL, required=False) # Si DB_URI no está definido, usamos el de supabase, si ninguno, error o default local
if not DB_URI: 
    DB_URI = "mongodb://localhost:27017" # Fallback seguro
DB_NAME = get_env_variable("DB_NAME", "fcbot_db", required=False)

# --- SERVIDOR FTP ---
FTP_HOST = get_env_variable("FTP_HOST", required=False) # Cambiado a False si no siempre se usa, ajusta si es estricto
FTP_USER = get_env_variable("FTP_USER", required=False)
FTP_PASS = get_env_variable("FTP_PASS", required=False)
FTP_REMOTE_PATH = get_env_variable("FTP_REMOTE_PATH", required=False)
FTP_PUBLIC_URL = get_env_variable("FTP_PUBLIC_URL", required=False)
DOWNLOAD_PATH = get_env_variable("DOWNLOAD_PATH", "downloads/", required=False)

# --- SEGURIDAD ---
ENCRYPTION_KEY = get_env_variable("ENCRYPTION_KEY", required=False)

# --- ADMINISTRACIÓN ---
SUPER_ADMIN_ID = get_int_env("SUPER_ADMIN_ID", default=0) # Combinar SUPER_ADMIN_ID con la lista ADMINS si existe
_admins_list = get_list_env("ADMINS", required=False)
ADMINS = _admins_list
if SUPER_ADMIN_ID and SUPER_ADMIN_ID not in ADMINS:
    ADMINS.append(SUPER_ADMIN_ID)

# --- CANALES PRINCIPALES ---
MAIN_CHANNEL_ID = get_int_env("MAIN_CHANNEL_ID", default=0) # ID del GRUPO donde se chatea/piden cosas
CHANNEL_ID = get_int_env("CHANNEL_ID", default=0) # ID del CANAL OFICIAL para verificar suscripción
STORAGE_CHANNEL_ID = get_int_env("STORAGE_CHANNEL_ID", default=0)
TERTIARY_CHANNEL_ID = get_int_env("TERTIARY_CHANNEL_ID", default=0)

# --- [FIX] GRUPO PRINCIPAL PARA AVISOS ---
# Usamos MAIN_CHANNEL_ID como default ya que indicaste que es el mismo grupo.
# Esto soluciona el ImportError.
MAIN_GROUP_ID = get_int_env("MAIN_GROUP_ID", default=MAIN_CHANNEL_ID, required=False)

# --- CANALES DE LOGS ---
SPAM_LOG_CHANNEL_ID = get_int_env("SPAM_LOG_CHANNEL_ID", default=0)
BANS_CHANNEL_ID = get_int_env("BANS_CHANNEL_ID", default=0)
PETITIONS_CHANNEL_ID = get_int_env("PETITIONS_CHANNEL_ID", default=0)
ADMIN_LOG_CHANNEL_ID = get_int_env("ADMIN_LOG_CHANNEL_ID", default=0)
PRIVATE_SEARCH_LOG_CHANNEL_ID = get_int_env("PRIVATE_SEARCH_LOG_CHANNEL_ID", default=0)
TIKTOK_LOG_CHANNEL_ID = get_int_env("TIKTOK_LOG_CHANNEL_ID", default=0)

# --- BROADCAST (Canales de difusión) ---
BROADCAST_CHANNEL_IDS = get_list_env("BROADCAST_CHANNEL_IDS", required=False)

# --- WEB Y MARKETING ---
LANDING_PAGE_URL = get_env_variable("LANDING_PAGE_URL", required=False)
CHANNEL_URL = get_env_variable("CHANNEL_URL", required=False) # Enlace del Grupo (ej: https://t.me/FcPelisLatam)
CHANNEL_URL2 = get_env_variable("CHANNEL_URL2", required=False) # NUEVO: Enlace del Canal Oficial
CHANNEL_USERNAME = get_env_variable("CHANNEL_USERNAME", required=False) # Usuario (ej: @FcPelisLatam)

# --- OTROS ---
TIMEZONE_STR = get_env_variable("TIMEZONE", "America/Mexico_City", required=False)

# =========================================================
# --- CONFIGURACIÓN DE IA MULTI-LLAVE (ROTACIÓN) ---
# =========================================================
RAW_KEYS = os.getenv("AI_API_KEYS", "")
if RAW_KEYS:
    # Si detecta la variable plural, crea la lista automáticamente
    AI_API_KEYS = [k.strip() for k in RAW_KEYS.split(",") if k.strip()]
else:
    # Soporte de compatibilidad (por si sigues usando la variable singular)
    OLD_KEY = os.getenv("AI_API_KEY")
    AI_API_KEYS = [OLD_KEY.strip()] if OLD_KEY and OLD_KEY.strip() else []