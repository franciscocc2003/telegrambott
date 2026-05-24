import functools
import logging
import datetime
import pytz
from telegram import Update
from telegram.ext import ContextTypes
from database.repositories.admin_repo import AdminRepository
from config.constants import MEXICO_TZ

logger = logging.getLogger(__name__)

def admin_only(func):
    """
    Decorador: Asegura que el usuario sea Administrador u Operador.
    """
    @functools.wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, *args, **kwargs):
        user = update.effective_user
        if not user:
            return
        
        admins = context.bot_data.get('admins', {})
        if user.id not in admins:
            logger.warning(f"Acceso denegado (Admin) a {user.id} en {func.__name__}")
            return # Simplemente ignorar
            
        return await func(update, context, *args, **kwargs)
    return wrapper

def super_admin_only(func):
    """
    Decorador: Asegura que el usuario sea Super Administrador.
    """
    @functools.wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, *args, **kwargs):
        user = update.effective_user
        if not user:
            return

        admins = context.bot_data.get('admins', {})
        user_data = admins.get(user.id)
        
        if not user_data or user_data.get('role') != 'super_admin':
            logger.warning(f"Acceso denegado (Super Admin) a {user.id} en {func.__name__}")
            return
            
        return await func(update, context, *args, **kwargs)
    return wrapper

def check_banned(func):
    """
    Decorador: Verifica si el usuario está baneado.
    Si el baneo temporal ha expirado, lo elimina automáticamente y permite el paso.
    """
    @functools.wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, *args, **kwargs):
        user = update.effective_user
        if not user:
            return await func(update, context, *args, **kwargs)

        # ==========================================
        # 🛡️ FASE 1: INMUNIDAD DE ADMINISTRADORES
        # ==========================================
        admins = context.bot_data.get('admins', {})
        if user.id in admins:
            # Si el usuario es administrador, es INMUNE a cualquier baneo.
            return await func(update, context, *args, **kwargs)

        banned_users = context.bot_data.get('banned_users', {})
        
        # Si no está en la lista negra, pase
        if user.id not in banned_users:
            return await func(update, context, *args, **kwargs)

        ban_info = banned_users[user.id]
        expires_str = ban_info.get('expires_at_str', 'Desconocido')

        # 1. Baneo Permanente
        if expires_str == 'Permanente':
            if update.effective_message:
                try:
                    await update.effective_message.reply_html("🚫 <b>Estás baneado permanentemente.</b>")
                except: pass
            return

        # 2. Baneo Temporal - Verificar Expiración Inteligente
        try:
            # Extraer la fecha de expiración real (priorizamos expires_at, si no, calculamos desde ban_time)
            expiration_dt = ban_info.get('expires_at')
            
            if not expiration_dt:
                ban_time = ban_info.get('ban_time')
                if ban_time:
                    if isinstance(ban_time, str):
                        ban_time = ban_time.replace('Z', '+00:00')
                        ban_time = datetime.datetime.fromisoformat(ban_time)
                    expiration_dt = ban_time + datetime.timedelta(days=10) # 10 días default
            
            # Si tenemos una fecha con la qué comparar
            if expiration_dt:
                if isinstance(expiration_dt, str):
                    expiration_dt = expiration_dt.replace('Z', '+00:00')
                    expiration_dt = datetime.datetime.fromisoformat(expiration_dt)
                
                # Estandarizar zonas horarias (MongoDB suele usar UTC)
                if expiration_dt.tzinfo is None:
                    expiration_dt = pytz.utc.localize(expiration_dt)
                
                # Comparamos siempre usando UTC para evitar desfases
                now_utc = datetime.datetime.now(pytz.utc)

                if now_utc >= expiration_dt:
                    # ¡El baneo expiró!
                    logger.info(f"Baneo de {user.id} expiró. Desbaneando automáticamente.")
                    
                    if user.id in banned_users:
                        del banned_users[user.id]
                    
                    context.application.create_task(AdminRepository.unban_user(user.id))
                    
                    if update.effective_message:
                        try:
                            await update.effective_message.reply_text("✅ Tu baneo temporal ha terminado. Bienvenido de vuelta.")
                        except: pass
                    return await func(update, context, *args, **kwargs)
                else:
                    # Aún baneado
                    if update.effective_message:
                        try:
                            await update.effective_message.reply_html(f"🚫 <b>Estás bloqueado hasta el {expires_str}.</b>")
                        except: pass
                    return
            
            # Fallback de Seguridad: Si no tiene fechas válidas registradas, lo desbaneamos.
            # (Mejor dejar pasar a 1, que bloquear permanentemente a alguien por un bug).
            if user.id in banned_users:
                del banned_users[user.id]
            context.application.create_task(AdminRepository.unban_user(user.id))
            return await func(update, context, *args, **kwargs)
            
        except Exception as e:
            logger.error(f"Error parseando fecha de baneo para {user.id}: {e}")
            # EN CASO DE ERROR FATAL INTERNO: Desbaneamos por seguridad.
            if user.id in banned_users:
                del banned_users[user.id]
            context.application.create_task(AdminRepository.unban_user(user.id))
            return await func(update, context, *args, **kwargs)

    return wrapper