import logging
import json
import datetime
import uuid
from typing import Optional, Dict, List, Any
import pytz
from collections import defaultdict
from database.core import get_pool

logger = logging.getLogger(__name__)

class ContentRepository:
    """
    Maneja la persistencia de películas, series, archivos y tokens de acceso.
    """

    @staticmethod
    async def save_content(code: str, data: dict, poster_web_url: str, telegram_url: str):
        """
        Guarda o actualiza un contenido completo (metadata + archivos).
        """
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                # 1. Insertar/Actualizar metadata en tabla 'contenido'
                await conn.execute("""
                    INSERT INTO contenido (
                        code, title, type, poster_caption, poster_file_id, 
                        poster_web_url, language, keywords, actors, is_finished, 
                        views, telegram_message_url, channel_post_ids, created_at, updated_at
                    )
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13::jsonb, NOW(), NOW())
                    ON CONFLICT (code) DO UPDATE SET
                        title = EXCLUDED.title,
                        type = EXCLUDED.type,
                        poster_caption = EXCLUDED.poster_caption,
                        poster_file_id = EXCLUDED.poster_file_id,
                        poster_web_url = EXCLUDED.poster_web_url,
                        language = EXCLUDED.language,
                        keywords = EXCLUDED.keywords,
                        actors = EXCLUDED.actors,
                        is_finished = EXCLUDED.is_finished,
                        views = EXCLUDED.views,
                        telegram_message_url = EXCLUDED.telegram_message_url,
                        channel_post_ids = EXCLUDED.channel_post_ids,
                        updated_at = NOW();
                """, 
                code, data.get('title'), data.get('type'), data.get('poster_caption'),
                data.get('poster_file_id'), poster_web_url, data.get('language'),
                data.get('keywords', []), data.get('actors', []), data.get('is_finished', False),
                json.dumps(data.get('views', {})), telegram_url,
                json.dumps(data.get('channel_post_ids', [])))

                # 2. Insertar archivos en tabla 'content_files' (Batch)
                files_data = data.get('content_files', [])
                if files_data:
                    args_list = [
                        (code, f.get('file_id'), f.get('storage_id'), f.get('caption'), f.get('type'), i, f.get('quality'))
                        for i, f in enumerate(files_data)
                    ]
                    await conn.executemany("""
                        INSERT INTO content_files (content_code, file_id, storage_id, caption, type, file_index, quality)
                        VALUES ($1, $2, $3, $4, $5, $6, $7)
                        ON CONFLICT (content_code, file_index) DO UPDATE SET
                            file_id = EXCLUDED.file_id,
                            storage_id = EXCLUDED.storage_id,
                            caption = EXCLUDED.caption,
                            type = EXCLUDED.type,
                            quality = EXCLUDED.quality;
                    """, args_list)
                
            logger.info(f"Contenido {code} guardado correctamente en SQL.")
        except Exception as e:
            logger.error(f"Error guardando contenido {code}: {e}")

    @staticmethod
    async def update_content_metadata(code: str, data: dict):
        """
        Actualiza solo textos, idioma, keywords, actores, URL del mensaje y channel_post_ids.
        """
        pool = get_pool()
        try:
            telegram_url = data.get('telegram_message_url')
            
            async with pool.acquire() as conn:
                await conn.execute("""
                    UPDATE contenido SET 
                        title = COALESCE($1, title), 
                        poster_caption = COALESCE($2, poster_caption), 
                        language = COALESCE($3, language), 
                        keywords = COALESCE($4, keywords), 
                        actors = COALESCE($5, actors),
                        is_finished = COALESCE($6, is_finished),
                        views = COALESCE($7::jsonb, views), 
                        telegram_message_url = COALESCE($8, telegram_message_url), 
                        channel_post_ids = COALESCE($9::jsonb, channel_post_ids),
                        updated_at = NOW()
                    WHERE code = $10;
                """,
                data.get('title'), 
                data.get('poster_caption'), 
                data.get('language'),
                data.get('keywords'), 
                data.get('actors'),
                data.get('is_finished'),
                json.dumps(data.get('views')) if data.get('views') is not None else None, 
                telegram_url,
                json.dumps(data.get('channel_post_ids')) if data.get('channel_post_ids') is not None else None,
                code)
        except Exception as e:
            logger.error(f"Error actualizando metadata {code}: {e}")

    @staticmethod
    async def update_views(code: str, views_data: dict):
        """Actualiza el contador de vistas (JSON)."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE contenido SET views = $1 WHERE code = $2",
                    json.dumps(views_data), code
                )
        except Exception as e:
            logger.error(f"Error actualizando vistas {code}: {e}")

    @staticmethod
    async def finalize_series(code: str, is_finished: bool):
        """Marca una serie como finalizada."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE contenido SET is_finished = $1 WHERE code = $2",
                    is_finished, code
                )
        except Exception as e:
            logger.error(f"Error finalizando serie {code}: {e}")

    @staticmethod
    async def delete_content(code: str):
        """Elimina un contenido y sus archivos asociados."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute("DELETE FROM content_files WHERE content_code = $1", code)
                await conn.execute("DELETE FROM contenido WHERE code = $1", code)
            logger.info(f"Contenido {code} eliminado.")
        except Exception as e:
            logger.error(f"Error eliminando contenido {code}: {e}")

    @staticmethod
    async def add_files(code: str, new_files_list: list, starting_index: int):
        """Añade nuevos archivos al final de un contenido existente."""
        pool = get_pool()
        try:
            args = [
                (code, f.get('file_id'), f.get('storage_id'), f.get('caption'), f.get('type'), starting_index + i, f.get('quality')) 
                for i, f in enumerate(new_files_list)
            ]
            async with pool.acquire() as conn:
                await conn.executemany("""
                    INSERT INTO content_files (content_code, file_id, storage_id, caption, type, file_index, quality)
                    VALUES ($1, $2, $3, $4, $5, $6, $7)
                    ON CONFLICT (content_code, file_index) DO UPDATE SET
                        file_id = EXCLUDED.file_id,
                        storage_id = EXCLUDED.storage_id, 
                        caption = EXCLUDED.caption, 
                        type = EXCLUDED.type,
                        quality = EXCLUDED.quality;
                """, args)
        except Exception as e:
            logger.error(f"Error añadiendo archivos a {code}: {e}")

    @staticmethod
    async def delete_files_by_index(code: str, indices: list):
        """Elimina archivos específicos por su índice."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    "DELETE FROM content_files WHERE content_code = $1 AND file_index = ANY($2::int[])",
                    code, indices
                )
        except Exception as e:
            logger.error(f"Error borrando archivos de {code}: {e}")

    @staticmethod
    async def resync_files(code: str, current_files: list):
        """Re-sincroniza todos los archivos de un contenido reescribiendo sus índices para evitar huecos."""
        pool = get_pool()
        try:
            args = [
                (code, f.get('file_id'), f.get('storage_id'), f.get('caption'), f.get('type'), i, f.get('quality')) 
                for i, f in enumerate(current_files)
            ]
            async with pool.acquire() as conn:
                # Transacción: Si algo falla en la inserción, no se borra la lista actual
                async with conn.transaction():
                    await conn.execute("DELETE FROM content_files WHERE content_code = $1", code)
                    if args:
                        await conn.executemany("""
                            INSERT INTO content_files (content_code, file_id, storage_id, caption, type, file_index, quality)
                            VALUES ($1, $2, $3, $4, $5, $6, $7)
                        """, args)
        except Exception as e:
            logger.error(f"Error resincronizando archivos para {code}: {e}")

    @staticmethod
    async def create_temp_access_token(content_code: str, user_id: int) -> Optional[str]:
        """Crea un token temporal para el flujo de monetización."""
        pool = get_pool()
        try:
            token = str(uuid.uuid4())
            async with pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO temporal_codes (token, content_code, user_id, expires_at)
                    VALUES ($1, $2, $3, NOW() + INTERVAL '1 hour');
                """, token, content_code, user_id)
            return token
        except Exception as e:
            logger.error(f"Error creando token temporal: {e}")
            return None

    @staticmethod
    async def redeem_temp_access_token(token: str, user_id: int) -> Optional[str]:
        """Valida y consume un token temporal."""
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                row = await conn.fetchrow("""
                    DELETE FROM temporal_codes
                    WHERE token = $1 AND user_id = $2 AND expires_at > NOW()
                    RETURNING content_code;
                """, token, user_id)
                if row: return row['content_code']
                return None
        except Exception as e:
            logger.error(f"Error canjeando token {token}: {e}")
            return None

    @staticmethod
    async def get_all_content_for_init() -> Dict[str, dict]:
        """Carga TODO el contenido y sus archivos para inicializar la caché."""
        pool = get_pool()
        content_db = {}
        from collections import defaultdict

        try:
            async with pool.acquire() as conn:
                rows_files = await conn.fetch("SELECT content_code, file_id, storage_id, caption, type, quality FROM content_files ORDER BY content_code, file_index;")
                files_map = defaultdict(list)
                for r in rows_files:
                    files_map[r['content_code']].append({
                        'file_id': r['file_id'],
                        'storage_id': r['storage_id'], 
                        'caption': r['caption'], 
                        'type': r['type'],
                        'quality': r['quality']
                    })
                
                # FASE 5: Añadido "created_at" a la consulta de inicio
                rows_cont = await conn.fetch("""
                    SELECT code, title, type, poster_caption, poster_file_id, 
                           language, keywords, actors, is_finished, views, telegram_message_url, channel_post_ids, created_at
                    FROM contenido
                """)
                
                for r in rows_cont:
                    views = json.loads(r['views']) if isinstance(r['views'], str) else (r['views'] or {})
                    channel_posts_raw = r['channel_post_ids']
                    if not channel_posts_raw:
                        channel_posts = []
                    elif isinstance(channel_posts_raw, str):
                        channel_posts = json.loads(channel_posts_raw)
                    else:
                        channel_posts = channel_posts_raw
                    
                    created_at = r['created_at'].isoformat() if r['created_at'] else None
                    
                    content_db[r['code']] = {
                        'type': r['type'],
                        'title': r['title'],
                        'poster_file_id': r['poster_file_id'],
                        'poster_caption': r['poster_caption'],
                        'language': r['language'],
                        'keywords': r['keywords'] or [],
                        'actors': r['actors'] or [],
                        'is_finished': r['is_finished'],
                        'views': views,
                        'content_files': files_map.get(r['code'], []),
                        'channel_post_ids': channel_posts, 
                        'created_at': created_at, # <--- Se guarda en el caché local
                        'pending_subscribers': [] 
                    }
            return content_db
        except Exception as e:
            logger.error(f"Error cargando contenido inicial: {e}")
            return {}

    @staticmethod
    async def get_activity_by_date(timezone_str: str, target_date: datetime.date) -> list:
        pool = get_pool()
        try:
            tz = pytz.timezone(timezone_str)
            start_of_day = tz.localize(datetime.datetime.combine(target_date, datetime.time.min))
            end_of_day = tz.localize(datetime.datetime.combine(target_date, datetime.time.max))
            
            async with pool.acquire() as conn:
                rows = await conn.fetch("""
                    SELECT code, title, type, language, poster_caption, created_at, updated_at 
                    FROM contenido
                    WHERE created_at >= NOW() - INTERVAL '4 days'
                       OR updated_at >= NOW() - INTERVAL '4 days'
                """)
                
                results = []
                for r in rows:
                    created = r['created_at']
                    updated = r['updated_at']
                    
                    if created and created.tzinfo is None: created = pytz.utc.localize(created)
                    if updated and updated.tzinfo is None: updated = pytz.utc.localize(updated)
                        
                    is_created_target = (created and start_of_day <= created <= end_of_day)
                    is_updated_target = (updated and start_of_day <= updated <= end_of_day)
                    
                    if is_created_target or is_updated_target:
                        results.append({
                            'code': r['code'],
                            'title': r['title'],
                            'type': r['type'],
                            'language': r['language'],
                            'poster_caption': r['poster_caption'],
                            'is_new': is_created_target
                        })
                        
                return results
        except Exception as e:
            logger.error(f"Error obteniendo la actividad para {target_date}: {e}")
            return []

    @staticmethod
    async def get_all_series_for_audit() -> List[dict]:
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                rows_series = await conn.fetch("""
                    SELECT code, title, language, poster_caption
                    FROM contenido
                    WHERE type = 'serie'
                """)
                
                if not rows_series:
                    return []
                
                series_codes = [r['code'] for r in rows_series]
                
                rows_files = await conn.fetch("""
                    SELECT content_code, file_id, caption, type, file_index, quality
                    FROM content_files
                    WHERE content_code = ANY($1::text[])
                    ORDER BY content_code, file_index
                """, series_codes)
                
                files_map = defaultdict(list)
                for f in rows_files:
                    files_map[f['content_code']].append({
                        'file_id': f['file_id'],
                        'caption': f['caption'],
                        'type': f['type'],
                        'file_index': f['file_index'],
                        'quality': f['quality']
                    })
                
                results = []
                for s in rows_series:
                    results.append({
                        'code': s['code'],
                        'title': s['title'],
                        'language': s['language'],
                        'poster_caption': s['poster_caption'],
                        'files': files_map.get(s['code'], [])
                    })
                    
                return results
        except Exception as e:
            logger.error(f"Error obteniendo series para auditoria: {e}")
            return []

    @staticmethod
    async def update_file_quality(file_id: str, quality: str):
        """
        Guarda en la BD la resolución detectada por el bot 
        durante la auditoría para no tener que buscarla nunca más.
        """
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                await conn.execute(
                    "UPDATE content_files SET quality = $1 WHERE file_id = $2",
                    quality, file_id
                )
        except Exception as e:
            logger.error(f"Error guardando calidad del archivo {file_id}: {e}")