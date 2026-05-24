import logging
import datetime
import json
from typing import Dict, Set, Any
from database.core import get_pool

logger = logging.getLogger(__name__)

class StatsRepository:
    """
    Maneja la persistencia de reportes diarios de actividad y métricas globales.
    """

    @staticmethod
    async def save_daily_report(date_str: str, report_data: dict):
        """
        Guarda o actualiza el reporte de actividad de un día específico.
        Transforma los sets de Python a arrays de PostgreSQL.
        """
        pool = get_pool()
        try:
            report_date = datetime.datetime.strptime(date_str, '%Y-%m-%d').date()
            
            # Convertir sets a listas para que asyncpg/Postgres los entienda
            sent_content = list(report_data.get('sent_content', []))
            active_users = [int(uid) for uid in report_data.get('active_users', [])]
            shortener_views = report_data.get('shortener_views', 0)

            async with pool.acquire() as conn:
                await conn.execute("""
                    INSERT INTO reportes_actividad (report_date, sent_content, active_users, shortener_views)
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (report_date) DO UPDATE SET
                        sent_content = EXCLUDED.sent_content,
                        active_users = EXCLUDED.active_users,
                        shortener_views = EXCLUDED.shortener_views;
                """, report_date, sent_content, active_users, shortener_views)
        except Exception as e:
            logger.error(f"Error guardando reporte diario {date_str}: {e}")

    @staticmethod
    async def get_daily_report(date_str: str) -> Dict[str, Any]:
        """
        Recupera el reporte de una fecha específica.
        Retorna la estructura con sets listos para usar en memoria.
        """
        pool = get_pool()
        try:
            report_date = datetime.datetime.strptime(date_str, '%Y-%m-%d').date()
            async with pool.acquire() as conn:
                row = await conn.fetchrow("""
                    SELECT sent_content, active_users, shortener_views 
                    FROM reportes_actividad 
                    WHERE report_date = $1
                """, report_date)
                
                if row:
                    return {
                        'sent_content': set(row['sent_content'] or []),
                        'active_users': set(row['active_users'] or []),
                        'shortener_views': row['shortener_views'] or 0
                    }
                # Si no existe reporte, devolvemos estructura vacía
                return {'sent_content': set(), 'active_users': set(), 'shortener_views': 0}
        except Exception as e:
            logger.error(f"Error obteniendo reporte diario {date_str}: {e}")
            return {'sent_content': set(), 'active_users': set(), 'shortener_views': 0}

    @staticmethod
    async def get_total_shortener_views() -> int:
        """
        Obtiene el contador histórico total de vistas de acortador (desde config_storage).
        """
        pool = get_pool()
        try:
            async with pool.acquire() as conn:
                # El valor se guarda como JSON en config_storage
                val = await conn.fetchval("SELECT value FROM config_storage WHERE key = 'total_shortener_views'")
                if val:
                    try:
                        return int(json.loads(val))
                    except (json.JSONDecodeError, TypeError):
                        # Fallback por si se guardó como string plano en versiones viejas
                        return int(val) if str(val).isdigit() else 0
                return 0
        except Exception as e:
            logger.error(f"Error obteniendo total views históricos: {e}")
            return 0