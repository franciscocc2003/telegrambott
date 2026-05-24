import logging
import json
import datetime
from typing import Optional, Dict, List, Any
from database.core import get_pool
from config.constants import KEY_PETITIONS_PAUSED

logger = logging.getLogger(__name__)

class AdminRepository:
    """
    Gestiona la persistencia de configuraciones de administración,
    listas de baneos, roles de admin, códigos de recompensa y estado de peticiones.
    """

    # --- GESTIÓN DE ADMINISTRADORES ---
    @staticmethod
    async def save_admin(user_id: int, name: str, role: str):
        """Guarda o actualiza un administrador."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO admins (user_id, name, role) VALUES ($1, $2, $3)
                    ON CONFLICT (user_id) DO UPDATE SET 
                        name = EXCLUDED.name, 
                        role = EXCLUDED.role;
                """, user_id, name, role)
        except Exception as e:
            logger.error(f"Error guardando admin {user_id}: {e}")

    @staticmethod
    async def delete_admin(user_id: int):
        """Elimina un administrador."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("DELETE FROM admins WHERE user_id = $1;", user_id)
        except Exception as e:
            logger.error(f"Error eliminando admin {user_id}: {e}")

    @staticmethod
    async def get_all_admins() -> Dict[int, dict]:
        """Carga todos los admins al inicio."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch("SELECT user_id, name, role FROM admins;")
                return {
                    r['user_id']: {'name': r['name'], 'role': r['role']} 
                    for r in rows
                }
        except Exception as e:
            logger.error(f"Error cargando admins: {e}")
            return {}

    # --- SISTEMA DE BANEOS ---
    @staticmethod
    async def ban_user(user_id: int, ban_time: datetime.datetime, expires_at: Optional[datetime.datetime], reason: str):
        """Banea a un usuario (temporal o permanente si expires_at es None)."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO baneados (user_id, ban_time, expires_at, reason)
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (user_id) DO UPDATE SET
                        ban_time = EXCLUDED.ban_time, 
                        expires_at = EXCLUDED.expires_at, 
                        reason = EXCLUDED.reason;
                """, user_id, ban_time, expires_at, reason)
        except Exception as e:
            logger.error(f"Error baneando usuario {user_id}: {e}")

    @staticmethod
    async def unban_user(user_id: int):
        """Elimina el baneo de un usuario."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("DELETE FROM baneados WHERE user_id = $1;", user_id)
        except Exception as e:
            logger.error(f"Error desbaneando usuario {user_id}: {e}")

    @staticmethod
    async def get_banned_users_for_init() -> Dict[int, dict]:
        """Carga la lista de baneados al inicio."""
        from utils.helpers import format_datetime_in_spanish # Import local para evitar ciclos
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch("SELECT user_id, ban_time, expires_at, reason FROM baneados;")
                result = {}
                for r in rows:
                    expires_str = format_datetime_in_spanish(r['expires_at']) if r['expires_at'] else 'Permanente'
                    result[r['user_id']] = {
                        'ban_time': r['ban_time'].isoformat(),
                        'expires_at_str': expires_str,
                        'reason': r['reason']
                    }
                return result
        except Exception as e:
            logger.error(f"Error cargando baneados: {e}")
            return {}

    # --- CONFIGURACIÓN DINÁMICA (Key-Value Store) ---
    @staticmethod
    async def save_config(key: str, value: Any):
        """Guarda una configuración arbitraria (JSON serializado)."""
        pool = get_pool()
        try:
            val_json = json.dumps(value)
            async with pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO config_storage (key, value) VALUES ($1, $2)
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;
                """, key, val_json)
        except Exception as e:
            logger.error(f"Error guardando config '{key}': {e}")

    @staticmethod
    async def get_config(key: str, default=None):
        """Obtiene un valor de configuración específico."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                row = await conn.fetchrow("SELECT value FROM config_storage WHERE key = $1;", key)
                if row:
                    v = row['value']
                    if isinstance(v, str):
                        try:
                            return json.loads(v)
                        except json.JSONDecodeError:
                            return v
                    return v
                return default
        except Exception as e:
            logger.error(f"Error obteniendo config '{key}': {e}")
            return default

    @staticmethod
    async def get_all_config() -> dict:
        """Carga toda la configuración al inicio."""
        pool = get_pool()
        config = {}
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch("SELECT key, value FROM config_storage;")
                for r in rows:
                    k, v = r['key'], r['value']
                    # Intentar deserializar JSON, si falla usar string crudo
                    if isinstance(v, str):
                        try:
                            config[k] = json.loads(v)
                        except json.JSONDecodeError:
                            config[k] = v
                    else:
                        config[k] = v
            return config
        except Exception as e:
            logger.error(f"Error cargando configuración: {e}")
            return {}

    # --- ESTADO DE PAUSA DEL SISTEMA ---
    @staticmethod
    async def is_system_paused() -> bool:
        """Retorna True si el sistema de peticiones está pausado."""
        return await AdminRepository.get_config(KEY_PETITIONS_PAUSED, default=False)

    @staticmethod
    async def set_system_paused(paused: bool):
        """Activa o desactiva la pausa del sistema."""
        await AdminRepository.save_config(KEY_PETITIONS_PAUSED, paused)

    # --- CÓDIGOS DE RECOMPENSA ---
    @staticmethod
    async def save_reward_code(code: str, data: dict):
        """Guarda o actualiza un código de recompensa."""
        pool = get_pool()
        try:
            # Extraer IDs de redimidos y asegurar que sean enteros
            redeemed_by_ids = [int(uid) for uid in data.get('redeemed_by', []) if str(uid).isdigit()]
            async with pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO reward_codes (code, "limit", redeemed_by) VALUES ($1, $2, $3)
                    ON CONFLICT (code) DO UPDATE SET 
                        "limit" = EXCLUDED."limit", 
                        redeemed_by = EXCLUDED.redeemed_by;
                """, code, data.get('limit', 0), redeemed_by_ids)
        except Exception as e:
            logger.error(f"Error guardando reward code {code}: {e}")

    @staticmethod
    async def delete_reward_code(code: str):
        """Elimina un código de recompensa."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("DELETE FROM reward_codes WHERE code = $1;", code)
        except Exception as e:
            logger.error(f"Error eliminando reward code {code}: {e}")

    @staticmethod
    async def get_all_reward_codes() -> Dict[str, dict]:
        """Carga todos los códigos de recompensa activos."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch('SELECT code, "limit", redeemed_by FROM reward_codes;')
                return {
                    r['code']: {
                        'limit': r['limit'], 
                        'redeemed_by': r['redeemed_by'] or []
                    } for r in rows
                }
        except Exception as e:
            logger.error(f"Error cargando reward codes: {e}")
            return {}

    # --- PETICIONES ---
    @staticmethod
    async def save_petition(msg_key: str, data: dict, log_msg_id: int, status: str = 'pending'):
        """Guarda una nueva petición."""
        pool = get_pool()
        try:
            ts = data.get('timestamp')
            if ts and isinstance(ts, str):
                ts = datetime.datetime.fromisoformat(ts)
            
            async with pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO peticiones (original_msg_key, user_id, user_name, text, timestamp, status, log_message_id)
                    VALUES ($1, $2, $3, $4, $5, $6, $7)
                    ON CONFLICT (original_msg_key) DO UPDATE SET
                        status = EXCLUDED.status, 
                        log_message_id = EXCLUDED.log_message_id;
                """, msg_key, data['user_id'], data['user_name'], data['text'], ts, status, log_msg_id)
        except Exception as e:
            logger.error(f"Error guardando petición {msg_key}: {e}")

    @staticmethod
    async def update_petition_status(msg_key: str, status: str):
        """Actualiza el estado de una petición (accepted/rejected/pending)."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("UPDATE peticiones SET status = $1 WHERE original_msg_key = $2;", status, msg_key)
        except Exception as e:
            logger.error(f"Error actualizando estado de petición {msg_key}: {e}")

    @staticmethod
    async def clear_all_petitions():
        """Borra todas las peticiones (Reset)."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("TRUNCATE TABLE peticiones RESTART IDENTITY;")
            logger.info("Tabla peticiones truncada.")
        except Exception as e:
            logger.error(f"Error limpiando peticiones: {e}")

    @staticmethod
    async def get_pending_petitions_for_init() -> tuple[Dict[str, dict], Dict[str, int]]:
        """
        Carga peticiones pendientes para restaurar el estado en memoria.
        Retorna (pending_petitions_dict, petition_map).
        """
        pool = get_pool()
        pending = {}
        mapping = {}
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch("SELECT original_msg_key, user_id, user_name, text, timestamp, log_message_id FROM peticiones WHERE status = 'pending';")
                for r in rows:
                    pending[r['original_msg_key']] = {
                        'text': r['text'], 
                        'user_name': r['user_name'], 
                        'user_id': r['user_id'],
                        'timestamp': r['timestamp'].isoformat()
                    }
                    if r['log_message_id']:
                        mapping[r['original_msg_key']] = r['log_message_id']
            return pending, mapping
        except Exception as e:
            logger.error(f"Error cargando peticiones pendientes: {e}")
            return {}, {}

    @staticmethod
    async def get_queued_petitions() -> List[dict]:
        """Obtiene las peticiones en cola de fin de semana (queued_weekend)."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch("""
                    SELECT original_msg_key, user_id, user_name, text, timestamp 
                    FROM peticiones WHERE status = 'queued_weekend' ORDER BY timestamp ASC;
                """)
                return [dict(r) for r in rows]
        except Exception as e:
            logger.error(f"Error obteniendo peticiones en cola: {e}")
            return []

    # =========================================================
    # --- LÍMITES FREEMIUM (PELIS/SERIES) ---
    # =========================================================
    @staticmethod
    async def get_freemium_limits() -> dict:
        """
        Obtiene los límites actuales para usuarios gratis.
        Retorna -1 si es ilimitado.
        """
        peli = await AdminRepository.get_config("LIMIT_PELI_FREE", default=-1)
        serie = await AdminRepository.get_config("LIMIT_SERIE_FREE", default=-1)
        return {'pelicula': int(peli), 'serie': int(serie)}

    @staticmethod
    async def set_freemium_limit(tipo: str, limite: int):
        """
        Guarda el límite en la base de datos de configuraciones.
        tipo debe ser 'pelicula' o 'serie'.
        """
        key = "LIMIT_PELI_FREE" if tipo == 'pelicula' else "LIMIT_SERIE_FREE"
        await AdminRepository.save_config(key, limite)