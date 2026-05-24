import asyncio
import json
import logging
import os
import sys

# Aseguramos que el directorio raíz esté en el path para importar módulos
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database.core import init_db_pool, close_db_pool, get_pool
from dotenv import load_dotenv

# Configuración de Logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

async def migrate_ids_from_json(json_file_path: str):
    """
    Lee un archivo JSON de exportación de Telegram y actualiza los storage_id en la BD
    basándose en la coincidencia exacta del caption.
    """
    # 1. Cargar variables y conectar BD
    load_dotenv()
    await init_db_pool()
    pool = get_pool()

    try:
        # 2. Leer el archivo JSON
        logger.info(f"📂 Leyendo archivo: {json_file_path}...")
        try:
            with open(json_file_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except FileNotFoundError:
            logger.error(f"❌ Archivo JSON no encontrado en la ruta: {json_file_path}")
            logger.error("Asegúrate de que 'result.json' esté en la carpeta 'fc_bot/utils/'.")
            return

        messages = data.get('messages', [])
        logger.info(f"🔎 Analizando {len(messages)} mensajes del historial...")

        # 3. Crear un mapa de búsqueda en memoria {caption_limpio: message_id}
        # Esto hace que la búsqueda sea instantánea en lugar de tardar horas.
        caption_map = {}
        
        for msg in messages:
            msg_id = msg.get('id')
            # En el export JSON, el texto puede ser una lista de entidades o un string
            text_content = msg.get('text')
            
            final_caption = ""
            if isinstance(text_content, str):
                final_caption = text_content
            elif isinstance(text_content, list):
                # Concatenar partes de texto
                for part in text_content:
                    if isinstance(part, str):
                        final_caption += part
                    elif isinstance(part, dict):
                        final_caption += part.get('text', '')
            
            # Normalizamos el caption (quitamos espacios extra) para mejorar la coincidencia
            if final_caption:
                clean_cap = final_caption.strip()
                if clean_cap:
                    # Guardamos. Si hay duplicados, se guardará el último (o el primero si usamos setdefault)
                    # Usamos el último encontrado asumiendo que es el válido más reciente, o da igual si son idénticos.
                    caption_map[clean_cap] = msg_id

        logger.info(f"🧠 Mapa construido con {len(caption_map)} captions únicos encontrados en el canal.")

        # 4. Obtener archivos de la BD que no tengan storage_id
        async with pool.acquire() as conn:
            # Traemos content_code, file_index y caption
            rows = await conn.fetch("""
                SELECT content_code, file_index, caption 
                FROM content_files 
                WHERE storage_id IS NULL AND caption IS NOT NULL
            """)
            
            logger.info(f"📥 Archivos en BD sin ID: {len(rows)}. Iniciando cruce de datos...")
            
            updates_count = 0
            batch_updates = []

            for row in rows:
                db_caption = row['caption'].strip()
                
                # BUSCAR EN EL MAPA DEL JSON
                found_id = caption_map.get(db_caption)
                
                if found_id:
                    # Preparamos la actualización
                    batch_updates.append((found_id, row['content_code'], row['file_index']))
                    updates_count += 1
            
            if batch_updates:
                logger.info(f"✅ Se encontraron {updates_count} coincidencias. Aplicando actualizaciones en BD...")
                
                # Ejecutar actualización masiva (muy rápido)
                await conn.executemany("""
                    UPDATE content_files 
                    SET storage_id = $1 
                    WHERE content_code = $2 AND file_index = $3
                """, batch_updates)
                
                logger.info("🎉 ¡Actualización completada con éxito!")
            else:
                logger.warning("⚠️ No se encontraron coincidencias. Verifica que los captions en la BD coincidan exactamente con el canal.")

    except Exception as e:
        logger.error(f"Error crítico durante la migración: {e}")
    finally:
        await close_db_pool()

if __name__ == "__main__":
    # Obtener el directorio donde se encuentra ESTE script (fc_bot/utils)
    script_dir = os.path.dirname(os.path.abspath(__file__))
    
    # Construir la ruta absoluta al archivo JSON (asumiendo que está junto al script)
    json_filename = os.path.join(script_dir, "result.json")
    
    # Ejecutar
    asyncio.run(migrate_ids_from_json(json_filename))