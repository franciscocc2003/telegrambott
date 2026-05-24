import logging
import json
import datetime
from typing import Optional, Dict, List, Any
from database.core import get_pool

logger = logging.getLogger(__name__)

class UserRepository:
    """
    Maneja todas las operaciones de base de datos relacionadas con usuarios,
    estadísticas, créditos, historial, lista blanca, AUTENTICACIÓN y VIP.
    """

    @staticmethod
    async def get_fresh_credits(user_id: int) -> int:
        """Obtiene la cantidad actualizada de créditos de recompensa."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                res = await conn.fetchval("SELECT reward_credits FROM usuarios WHERE user_id = $1", user_id)
                return res if res is not None else 0
        except Exception as e:
            logger.error(f"Error al obtener créditos para {user_id}: {e}")
            return 0

    @staticmethod
    async def update_user_stats(user_id: int, name: str, credits: int, spam_count: int):
        """Actualiza o crea un usuario con sus estadísticas básicas."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO usuarios (user_id, name, reward_credits, suaurl_spam_count)
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (user_id) DO UPDATE SET
                        name = EXCLUDED.name,
                        reward_credits = EXCLUDED.reward_credits,
                        suaurl_spam_count = EXCLUDED.suaurl_spam_count;
                """, user_id, name, credits, spam_count)
        except Exception as e:
            logger.error(f"Error al actualizar estadísticas para {user_id}: {e}")

    @staticmethod
    async def save_chat_id(user_id: int, chat_id: int):
        """Guarda el chat_id del usuario para notificaciones de autenticación."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO usuarios (user_id, chat_id) VALUES ($1, $2)
                    ON CONFLICT (user_id) DO UPDATE SET chat_id = EXCLUDED.chat_id;
                """, user_id, chat_id)
        except Exception as e:
            logger.error(f"Error guardando chat_id para {user_id}: {e}")

    @staticmethod
    async def create_auth_code(user_id: int, chat_id: int, code: str):
        """Genera un código de autenticación manual."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                # 1. Limpiar códigos anteriores de este usuario
                await conn.execute("DELETE FROM auth_codes_temp WHERE sender_id = $1", user_id)
                
                # 2. Insertar nuevo código
                await conn.execute("""
                    INSERT INTO auth_codes_temp (code, sender_id, chat_id, status)
                    VALUES ($1, $2, $3, 'manual')
                """, code, user_id, chat_id)
        except Exception as e:
            logger.error(f"Error creando código de auth para {user_id}: {e}")
            raise e

    @staticmethod
    async def process_auth_decision(action: str, req_code: str, user_id: int):
        """Procesa la decisión de los botones (approve/deny)."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                if action == "approve":
                    # Actualizar estado a 'approved' para que el frontend lo detecte
                    await conn.execute("""
                        UPDATE auth_codes_temp SET status = 'approved' WHERE code = $1
                    """, req_code)
                    
                    # Log
                    await conn.execute("""
                        INSERT INTO auth_logs (user_id, status) VALUES ($1, 'approved')
                    """, user_id)
                    
                elif action == "deny":
                    # Borrar solicitud
                    await conn.execute("DELETE FROM auth_codes_temp WHERE code = $1", req_code)
                    
                    # Log rechazo
                    await conn.execute("""
                        INSERT INTO auth_logs (user_id, status) VALUES ($1, 'rejected')
                    """, user_id)
                    
        except Exception as e:
            logger.error(f"Error procesando decisión auth ({action}): {e}")
            raise e

    @staticmethod
    async def update_user_progress(user_id: int, progress_data: dict):
        """Guarda el progreso de visualización de contenido (JSON)."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE usuarios SET content_progress = $1 WHERE user_id = $2",
                    json.dumps(progress_data), user_id
                )
        except Exception as e:
            logger.error(f"Error al actualizar progreso para {user_id}: {e}")

    @staticmethod
    async def update_petition_stats(user_id: int, stats_data: dict):
        """Guarda las estadísticas de peticiones diarias del usuario (JSON)."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE usuarios SET petition_stats = $1 WHERE user_id = $2",
                    json.dumps(stats_data), user_id
                )
        except Exception as e:
            logger.error(f"Error al actualizar petition_stats para {user_id}: {e}")

    @staticmethod
    async def get_whitelist() -> Dict[int, dict]:
        """
        CORREGIDO: Recupera de la base de datos únicamente a los usuarios 
        cuya suscripción NO ha expirado aún.
        """
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                # Solo traemos los que tienen fecha futura o son 'never' (NULL en DB)
                rows = await conn.fetch("""
                    SELECT user_id, expires_at 
                    FROM whitelist 
                    WHERE expires_at > NOW() OR expires_at IS NULL
                """)
                return {
                    row['user_id']: {
                        'expires_at': row['expires_at'].isoformat() if row['expires_at'] else 'never'
                    } for row in rows
                }
        except Exception as e:
            logger.error(f"Error al obtener whitelist activa: {e}")
            return {}

    @staticmethod
    async def update_whitelist(user_id: int, expires_at: Optional[datetime.datetime]):
        """Añade o actualiza a un usuario en la lista blanca."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO whitelist (user_id, expires_at, notified) VALUES ($1, $2, FALSE)
                    ON CONFLICT (user_id) DO UPDATE SET 
                        expires_at = EXCLUDED.expires_at,
                        notified = FALSE;
                """, user_id, expires_at)
        except Exception as e:
            logger.error(f"Error al actualizar whitelist para {user_id}: {e}")

    @staticmethod
    async def get_expired_unnotified_users() -> List[int]:
        """Obtiene usuarios cuya fecha de expiración ya pasó y no han sido notificados."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch("""
                    SELECT user_id 
                    FROM whitelist 
                    WHERE expires_at < NOW() AND notified = FALSE
                """)
                return [row['user_id'] for row in rows]
        except Exception as e:
            logger.error(f"Error al obtener usuarios expirados: {e}")
            return []

    @staticmethod
    async def mark_user_as_notified(user_id: int):
        """Marca al usuario como 'ya notificado'."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("UPDATE whitelist SET notified = TRUE WHERE user_id = $1", user_id)
        except Exception as e:
            logger.error(f"Error al marcar notificado a {user_id}: {e}")

    @staticmethod
    async def add_history_entry(user_id: int, content_code: str, title: str, timestamp: datetime.datetime):
        """Añade una entrada al historial de visualización."""
        pool = get_pool()
        async with pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO historial_usuarios (user_id, content_code, title, watched_at)
                VALUES ($1, $2, $3, $4)
            """, user_id, content_code, title, timestamp)

    @staticmethod
    async def get_user_history(user_id: int, limit: int = 25) -> List[dict]:
        """Obtiene el historial reciente de un usuario."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch("""
                    SELECT content_code, title, watched_at 
                    FROM historial_usuarios 
                    WHERE user_id = $1 
                    ORDER BY watched_at DESC 
                    LIMIT $2
                """)
                
                return [
                    {
                        'code': r['content_code'], 
                        'title': r['title'], 
                        'timestamp': r['watched_at'].isoformat()
                    } for r in rows
                ]
        except Exception as e:
            logger.error(f"Error al obtener historial para {user_id}: {e}")
            return []

    # =========================================================================
    # NUEVO: GESTIÓN DE HISTORIAL PARA LA INTELIGENCIA ARTIFICIAL
    # =========================================================================
    @staticmethod
    async def add_to_ai_history(user_id: int, user_text: str, bot_response: str):
        """
        Añade un par de mensajes (Usuario + Bot) al historial de IA.
        Conserva solo los últimos 10 mensajes (5 pares) para dar contexto sin saturar.
        Usa la columna content_progress (JSON) para evitar alterar la estructura SQL.
        """
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                row = await conn.fetchval("SELECT content_progress FROM usuarios WHERE user_id = $1", user_id)
                progress = json.loads(row) if isinstance(row, str) else (row or {})
                history = progress.get('ai_history', [])
                
                # Añadir el par de interacción al historial
                history.append({"role": "user", "content": user_text})
                history.append({"role": "model", "content": bot_response})
                
                # Limitar a los últimos 10 mensajes (5 interacciones)
                if len(history) > 10:
                    history = history[-10:]
                    
                progress['ai_history'] = history
                
                # Guardar inmediatamente
                await conn.execute(
                    "UPDATE usuarios SET content_progress = $1 WHERE user_id = $2",
                    json.dumps(progress), user_id
                )
                return history
        except Exception as e:
            logger.error(f"Error actualizando historial IA para {user_id}: {e}")
            return []
            
    @staticmethod
    async def get_ai_history(user_id: int) -> list:
        """Obtiene el historial actual de la IA para un usuario."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                row = await conn.fetchval("SELECT content_progress FROM usuarios WHERE user_id = $1", user_id)
                progress = json.loads(row) if isinstance(row, str) else (row or {})
                return progress.get('ai_history', [])
        except Exception as e:
            logger.error(f"Error obteniendo historial IA para {user_id}: {e}")
            return []

    @staticmethod
    async def get_all_users_for_init() -> Dict[str, Any]:
        """Carga masiva de usuarios para inicializar la memoria RAM (caché)."""
        pool = get_pool()
        users_cache = {}
        try:
            async with pool.acquire() as conn:
                # Actualizado para traer también los campos VIP si es necesario en caché
                rows = await conn.fetch("""
                    SELECT user_id, name, reward_credits, suaurl_spam_count, 
                           content_progress, petition_stats, is_vip, vip_plan_months, 
                           movies_req_used, series_req_used 
                    FROM usuarios;
                """)
                
                for r in rows:
                    progress = json.loads(r['content_progress']) if isinstance(r['content_progress'], str) else (r['content_progress'] or {})
                    p_stats = json.loads(r['petition_stats']) if isinstance(r['petition_stats'], str) else (r['petition_stats'] or {})
                    
                    users_cache[str(r['user_id'])] = {
                        'name': r['name'],
                        'is_admin': False,
                        'msg_count': 0, 
                        'petitions': p_stats,
                        'content_progress': progress, 
                        'content_history': [],
                        'reward_credits': r['reward_credits'], 
                        'suaurl_spam_count': r['suaurl_spam_count'],
                        'send_failures': {},
                        'is_vip': r['is_vip'],
                        'vip_plan_months': r['vip_plan_months'],
                        'movies_req_used': r['movies_req_used'],
                        'series_req_used': r['series_req_used']
                    }
            return users_cache
        except Exception as e:
            logger.error(f"Error en carga masiva de usuarios: {e}")
            return {}
    
    @staticmethod
    async def get_users_pending_tertiary_bonus():
        """Obtiene usuarios que aún no han reclamado el bono del canal terciario."""
        pool = get_pool()
        try:
             async with pool.acquire() as conn:
                return await conn.fetch("""
                    SELECT user_id, reward_credits 
                    FROM usuarios 
                    WHERE tertiary_bonus_claimed IS NOT TRUE
                """)
        except Exception as e:
            logger.error(f"Error obteniendo usuarios pendientes de bono: {e}")
            return []

    @staticmethod
    async def mark_tertiary_bonus_claimed(user_id: int, new_credits: int):
        """Actualiza créditos y marca el bono como reclamado."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("""
                    UPDATE usuarios 
                    SET reward_credits = $1, tertiary_bonus_claimed = TRUE 
                    WHERE user_id = $2
                """, new_credits, user_id)
        except Exception as e:
             logger.error(f"Error marcando bono reclamado para {user_id}: {e}")

    @staticmethod
    async def save_pending_delivery(user_id: int, content_code: str):
        """Guarda un envío pendiente en la base de datos."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO pending_deliveries (user_id, content_code)
                    VALUES ($1, $2)
                """, user_id, content_code)
        except Exception as e:
            logger.error(f"Error guardando envío pendiente para {user_id}: {e}")

    @staticmethod
    async def get_all_pending_deliveries() -> List[dict]:
        """Obtiene todos los envíos pendientes."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch("SELECT id, user_id, content_code FROM pending_deliveries ORDER BY created_at ASC")
                return [{'id': r['id'], 'user_id': r['user_id'], 'content_code': r['content_code']} for r in rows]
        except Exception as e:
            logger.error(f"Error obteniendo envíos pendientes: {e}")
            return []

    @staticmethod
    async def delete_pending_delivery(delivery_id: int):
        """Elimina un envío pendiente procesado."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("DELETE FROM pending_deliveries WHERE id = $1", delivery_id)
        except Exception as e:
            logger.error(f"Error eliminando envío pendiente {delivery_id}: {e}")

    @staticmethod
    async def get_all_ai_search_stats() -> List[dict]:
        """Obtiene el historial de usos de IA manejando la estructura anidada de content_progress."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                # La magia aquí es COALESCE para buscar en el nivel raíz o dentro de 'progress'
                rows = await conn.fetch("""
                    SELECT user_id, name, 
                    COALESCE(content_progress->'progress'->'ai_search_stats', content_progress->'ai_search_stats') AS ai_stats 
                    FROM usuarios 
                    WHERE (content_progress->'progress'->'ai_search_stats' IS NOT NULL) 
                       OR (content_progress->'ai_search_stats' IS NOT NULL)
                """)
                
                stats_list = []
                for r in rows:
                    try:
                        # Postgres devuelve jsonb como string o dict, lo manejamos seguro
                        ai_data = json.loads(r['ai_stats']) if isinstance(r['ai_stats'], str) else r['ai_stats']
                        if ai_data:
                            stats_list.append({
                                'user_id': r['user_id'],
                                'name': r['name'],
                                'date': ai_data.get('date', 'N/A'),
                                'daily_count': ai_data.get('daily_count', 0),
                                'total_count': ai_data.get('total_count', 0)
                            })
                    except Exception:
                        continue
                        
                # Ordenar por uso total (los que más usan la IA primero)
                stats_list.sort(key=lambda x: x['total_count'], reverse=True)
                return stats_list
                
        except Exception as e:
            logger.error(f"Error obteniendo estadísticas de búsqueda IA: {e}")
            return []

    # =========================================================================
    # NUEVAS FUNCIONES FASE 1: GESTIÓN DE SUSCRIPCIONES VIP (ESTRELLAS)
    # =========================================================================

    @staticmethod
    async def get_user_by_id(user_id: int) -> Optional[dict]:
        """Obtiene toda la fila de un usuario (incluyendo datos VIP)."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM usuarios WHERE user_id = $1", user_id)
                return dict(row) if row else None
        except Exception as e:
            logger.error(f"Error en get_user_by_id: {e}")
            return None

    @staticmethod
    async def set_user_vip_status(user_id: int, months: int) -> bool:
        """Activa o renueva la suscripción VIP de un usuario y reinicia cuotas."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("""
                    UPDATE usuarios
                    SET is_vip = TRUE,
                        vip_start_date = NOW(),
                        vip_plan_months = $1,
                        last_quota_reset = NOW(),
                        movies_req_used = 0,
                        series_req_used = 0
                    WHERE user_id = $2
                """, months, user_id)
                return True
        except Exception as e:
            logger.error(f"Error en set_user_vip_status para {user_id}: {e}")
            return False

    @staticmethod
    async def remove_user_vip_status(user_id: int) -> bool:
        """Elimina el estado VIP de un usuario (cuando caduca)."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("""
                    UPDATE usuarios
                    SET is_vip = FALSE,
                        vip_start_date = NULL,
                        vip_plan_months = 0,
                        movies_req_used = 0,
                        series_req_used = 0
                    WHERE user_id = $1
                """, user_id)
                return True
        except Exception as e:
            logger.error(f"Error en remove_user_vip_status para {user_id}: {e}")
            return False

    @staticmethod
    async def increment_petition_quota(user_id: int, content_type: str) -> bool:
        """
        Suma 1 a la cuota mensual de peticiones.
        Retorna True si fue exitoso, o False si superó el límite.
        Límites: 30 películas, 10 series.
        """
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                user = await conn.fetchrow("SELECT is_vip, movies_req_used, series_req_used FROM usuarios WHERE user_id = $1", user_id)
                
                if not user or not user['is_vip']:
                    return False
                    
                if content_type == 'pelicula' and user['movies_req_used'] < 30:
                    await conn.execute("UPDATE usuarios SET movies_req_used = movies_req_used + 1 WHERE user_id = $1", user_id)
                    return True
                elif content_type == 'serie' and user['series_req_used'] < 10:
                    await conn.execute("UPDATE usuarios SET series_req_used = series_req_used + 1 WHERE user_id = $1", user_id)
                    return True
                
                return False
        except Exception as e:
            logger.error(f"Error incrementando cuota VIP para {user_id}: {e}")
            return False

    @staticmethod
    async def reset_user_quotas(user_id: int) -> bool:
        """Reinicia los contadores de peticiones del mes actual a 0."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("""
                    UPDATE usuarios
                    SET movies_req_used = 0,
                        series_req_used = 0,
                        last_quota_reset = NOW()
                    WHERE user_id = $1
                """, user_id)
                return True
        except Exception as e:
            logger.error(f"Error reseteando cuotas para {user_id}: {e}")
            return False

    @staticmethod
    async def get_active_vips() -> List[dict]:
        """Obtiene la lista de todos los usuarios que actualmente son VIP (para los cronjobs)."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                rows = await conn.fetch("""
                    SELECT user_id, vip_start_date, vip_plan_months, last_quota_reset 
                    FROM usuarios 
                    WHERE is_vip = TRUE
                """)
                return [dict(row) for row in rows]
        except Exception as e:
            logger.error(f"Error obteniendo VIPs activos: {e}")
            return []