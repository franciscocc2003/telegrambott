import logging
from config.constants import LINK_REGEX
from database.repositories.user_repo import UserRepository
from database.core import get_pool

logger = logging.getLogger(__name__)

class AntiSpamMiddleware:
    """
    Lógica centralizada para la detección y manejo de spam de enlaces.
    """

    @staticmethod
    def contains_forbidden_link(text: str) -> bool:
        """
        Verifica si el texto contiene enlaces no permitidos.
        Retorna True si es spam.
        """
        if not text:
            return False
            
        # Busca coincidencia con la Regex definida en constantes
        if LINK_REGEX.search(text):
            return True
            
        # Verificación extra por seguridad
        if "https://" in text or "http://" in text:
            return True
            
        return False

    @staticmethod
    async def register_spam_violation(user_id: int, user_name: str) -> tuple[int, bool]:
        """
        Registra una infracción de spam para el usuario.
        """
        try:
            # ==========================================
            # 🛡️ FASE 1: INMUNIDAD DE ADMINISTRADORES
            # ==========================================
            pool = get_pool()
            async with pool.acquire() as conn:
                # 1. Verificamos primero si el usuario es un administrador en la BD
                try:
                    # Buscamos en la tabla admins de forma segura
                    admin_check = await conn.fetchrow("SELECT 1 FROM admins WHERE user_id = $1", user_id)
                    if admin_check:
                        logger.info(f"🛡️ AntiSpam: Bloqueo de URL anulado. El usuario {user_id} es Administrador.")
                        return 0, False # Retorna 0 advertencias, JAMÁS lo baneará.
                except Exception as e:
                    # Si la tabla tiene otro nombre o no existe, ignoramos el error SQL y seguimos
                    pass

            # 2. Obtener datos actuales (Créditos y Spam count)
            # Necesitamos leer la fila completa o al menos los créditos para no sobrescribirlos con 0
            current_credits = await UserRepository.get_fresh_credits(user_id)
            
            async with pool.acquire() as conn:
                row = await conn.fetchrow("SELECT suaurl_spam_count FROM usuarios WHERE user_id = $1", user_id)
                current_spam = row['suaurl_spam_count'] if row else 0
                
            new_spam_count = current_spam + 1
            
            # 3. Guardamos el nuevo estado (respetando créditos)
            await UserRepository.update_user_stats(
                user_id=user_id,
                name=user_name,
                credits=current_credits,
                spam_count=new_spam_count
            )
            
            should_ban = new_spam_count >= 3
            return new_spam_count, should_ban

        except Exception as e:
            logger.error(f"Error registrando violación de spam para {user_id}: {e}")
            # En caso de error, devolvemos valores seguros (no banear accidentalmente)
            return 0, False

        @staticmethod
        async def reset_spam_count(user_id: int, user_name: str):
            """
            Reinicia el contador de spam a 0 (ej. después de un baneo o perdón).
            """
            try:
                current_credits = await UserRepository.get_fresh_credits(user_id)
                await UserRepository.update_user_stats(
                    user_id=user_id,
                    name=user_name,
                    credits=current_credits,
                    spam_count=0
                )
            except Exception as e:
                logger.error(f"Error reseteando spam para {user_id}: {e}")