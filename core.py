import asyncpg
import logging
from config.settings import SUPABASE_DB_URL

logger = logging.getLogger(__name__)

# Variable privada para el pool (Singleton)
_DB_POOL = None

async def init_db_pool():
    """
    Inicializa el pool de conexiones a PostgreSQL (Supabase).
    También realiza verificaciones de estructura críticas al inicio.
    """
    global _DB_POOL
    if _DB_POOL:
        logger.warning("⚠️ El pool de base de datos ya estaba inicializado.")
        return

    try:
        logger.info("🔌 Conectando a la base de datos...")
        _DB_POOL = await asyncpg.create_pool(dsn=SUPABASE_DB_URL)
        
        # --- MIGRACIÓN AUTOMÁTICA DE ESTRUCTURA ---
        async with _DB_POOL.acquire() as conn:
            # 1. Columna para bonos de canal terciario
            await conn.execute("""
                ALTER TABLE usuarios 
                ADD COLUMN IF NOT EXISTS tertiary_bonus_claimed BOOLEAN DEFAULT FALSE;
            """)
            
            # 2. Columna para IDs de mensajes en el canal de almacenamiento
            await conn.execute("""
                ALTER TABLE content_files 
                ADD COLUMN IF NOT EXISTS storage_id BIGINT;
            """)

            # 3. TABLA DE ENTREGAS PENDIENTES (NUEVO PARA PAUSA)
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS pending_deliveries (
                    id SERIAL PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    content_code TEXT NOT NULL,
                    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
                );
            """)
            
            logger.info("✅ Estructura de BD verificada.")
        
        logger.info("✅ Pool de conexiones a Base de Datos iniciado correctamente.")
    except Exception as e:
        logger.critical(f"❌ Error fatal al iniciar el pool de DB: {e}", exc_info=True)
        raise e

async def close_db_pool():
    """Cierra el pool de conexiones de manera ordenada."""
    global _DB_POOL
    if _DB_POOL:
        await _DB_POOL.close()
        _DB_POOL = None
        logger.info("🔒 Pool de conexiones cerrado.")

def get_pool() -> asyncpg.Pool:
    """
    Devuelve la instancia actual del pool.
    Lanza un error si no está inicializado (para evitar bugs silenciosos).
    """
    if not _DB_POOL:
        error_msg = "❌ Se intentó acceder a la base de datos pero el pool no está inicializado."
        logger.error(error_msg)
        raise RuntimeError(error_msg)
    return _DB_POOL