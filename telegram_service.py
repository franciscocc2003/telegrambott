import logging
import asyncio
import html
from telegram import Bot, InlineKeyboardMarkup
from telegram.error import RetryAfter, Forbidden, TelegramError
from config.settings import (
    ADMIN_LOG_CHANNEL_ID, 
    STORAGE_CHANNEL_ID, 
    SUPER_ADMIN_ID
)

logger = logging.getLogger(__name__)

class TelegramService:
    """
    Wrapper para operaciones de la API de Telegram que requieren
    manejo robusto de errores (FloodWait, Bloqueos, etc.).
    """

    @staticmethod
    async def log_to_admin_channel(bot: Bot, text: str, reply_markup: InlineKeyboardMarkup = None):
        """
        Envía un mensaje de log al canal de administración con reintentos automáticos.
        """
        try:
            await bot.send_message(
                chat_id=ADMIN_LOG_CHANNEL_ID,
                text=text,
                parse_mode='HTML',
                reply_markup=reply_markup
            )
        except RetryAfter as e:
            logger.warning(f"Flood control en canal de logs. Esperando {e.retry_after}s.")
            await asyncio.sleep(e.retry_after)
            try:
                await bot.send_message(
                    chat_id=ADMIN_LOG_CHANNEL_ID,
                    text=text,
                    parse_mode='HTML',
                    reply_markup=reply_markup
                )
            except Exception as e_retry:
                logger.error(f"Fallo final al enviar log: {e_retry}")
        except Exception as e:
            logger.error(f"Fallo al enviar log: {e}")

    @staticmethod
    async def send_files_to_storage_robustly(bot: Bot, files_to_process: list, admin_chat_id: int) -> list | None:
        """
        Envía una lista de archivos al canal de almacenamiento (Storage).
        Maneja FloodWait y devuelve la lista de file_ids y storage_ids generados.
        """
        sent_files_data = []
        total_files = len(files_to_process)
        
        for i, file_info in enumerate(files_to_process):
            success = False
            while not success:
                try:
                    msg = None
                    caption = file_info.get('caption')
                    
                    if file_info['type'] == 'video':
                        msg = await bot.send_video(STORAGE_CHANNEL_ID, file_info['file_id'], caption=caption)
                        sent_files_data.append({
                            'file_id': msg.video.file_id, 
                            'storage_id': msg.message_id, # GUARDAMOS EL ID DEL MENSAJE
                            'caption': caption, 
                            'type': 'video'
                        })
                    elif file_info['type'] == 'photo':
                        msg = await bot.send_photo(STORAGE_CHANNEL_ID, file_info['file_id'], caption=caption)
                        # Telegram envía fotos en varios tamaños, el último es el más grande
                        sent_files_data.append({
                            'file_id': msg.photo[-1].file_id, 
                            'storage_id': msg.message_id, # GUARDAMOS EL ID DEL MENSAJE
                            'caption': caption, 
                            'type': 'photo'
                        })
                    
                    logger.info(f"Archivo storage {i+1}/{total_files} enviado (ID: {msg.message_id}).")
                    success = True
                    await asyncio.sleep(0.5) # Cortesía API

                except RetryAfter as e:
                    wait_time = e.retry_after + 2
                    logger.warning(f"Flood control en storage. Esperando {wait_time}s.")
                    try:
                        await bot.send_message(admin_chat_id, f"⏳ FloodWait: Esperando {wait_time}s para subir archivo {i+1}...")
                    except: pass
                    await asyncio.sleep(wait_time)
                
                except Exception as e:
                    logger.critical(f"Error crítico enviando a storage archivo {i+1}: {e}", exc_info=True)
                    try:
                        await bot.send_message(admin_chat_id, f"❌ Error crítico subiendo archivo {i+1}: {e}")
                    except: pass
                    return None

        return sent_files_data

    @staticmethod
    async def send_fallback_report(bot: Bot, user_id: int, content_title: str, content_code: str, file_index: int, storage_id: int):
        """
        Notifica al Super Admin que se usó el método de respaldo (CopyMessage) para un archivo.
        """
        try:
            msg = (
                f"⚠️ <b>Aviso de Fallback (Envío por ID)</b>\n\n"
                f"El bot no pudo enviar un archivo por <code>file_id</code> y usó el método de respaldo.\n\n"
                f"🎬 <b>Contenido:</b> {html.escape(content_title)}\n"
                f"🆔 <b>Código:</b> <code>{content_code}</code>\n"
                f"📂 <b>Archivo #:</b> {file_index}\n"
                f"🔢 <b>Storage ID:</b> <code>{storage_id}</code>\n"
                f"👤 <b>Usuario:</b> <code>{user_id}</code>\n\n"
                f"<i>Esto suele pasar cuando el file_id caduca o cambia de bot. Se recomienda actualizar el contenido.</i>"
            )
            await bot.send_message(chat_id=SUPER_ADMIN_ID, text=msg, parse_mode='HTML')
        except Exception as e:
            logger.error(f"No se pudo enviar reporte de fallback: {e}")

    @staticmethod
    async def handle_blocked_user(bot: Bot, user_id: int, user_name: str, context_app=None):
        """
        Registra que un usuario ha bloqueado al bot y notifica al Super Admin.
        """
        logger.warning(f"Usuario {user_name} ({user_id}) ha bloqueado al bot.")
        
        if context_app and 'blocked_users' in context_app.bot_data:
            context_app.bot_data['blocked_users'][user_id] = user_name

        try:
            msg = (
                f"🚫 <b>Usuario Bloqueó al Bot</b> 🚫\n\n"
                f"👤 <b>Nombre:</b> {html.escape(user_name)}\n"
                f"🆔 <b>ID:</b> <code>{user_id}</code>"
            )
            await bot.send_message(chat_id=SUPER_ADMIN_ID, text=msg, parse_mode='HTML')
        except Exception as e:
            logger.error(f"No se pudo notificar bloqueo de {user_id}: {e}")