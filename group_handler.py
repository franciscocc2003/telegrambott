import asyncio
import logging
import re
import datetime
import pytz
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes

from config import settings
from config.constants import PETITION_REGEX, PETITION_QUEUED_RESPONSE
from database.repositories.admin_repo import AdminRepository
from database.repositories.user_repo import UserRepository
from handlers.user.start import is_admin, ensure_user_loaded

logger = logging.getLogger(__name__)

async def delete_message_later(context: ContextTypes.DEFAULT_TYPE, chat_id: int, message_id: int, delay: int = 30):
    await asyncio.sleep(delay)
    try:
        await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
    except: pass

async def process_group_petition(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Procesa una petición detectada en el grupo principal asegurando que sea VIP."""
    user = update.effective_user
    # Usamos effective_message para atrapar mensajes nuevos Y editados
    message = update.effective_message
    query_text = message.text

    # =================================================================
    # --- 0. VALIDACIÓN VIP Y LÍMITES MENSUALES (30/10) ---
    # =================================================================
    user_db = await UserRepository.get_user_by_id(user.id)
    is_vip = (user_db and user_db.get('is_vip', False))
    is_adm = is_admin(user.id, context)
    
    text_lower = query_text.lower()
    req_type = None
    
    # Detectar si pide Película o Serie basado en su etiqueta
    if "#pelicula" in text_lower:
        req_type = "pelicula"
    elif "#serie" in text_lower:
        req_type = "serie"

    if not req_type:
        # Si tiene #peticion pero no especificó qué es, avisamos para que corrija
        try:
            reply = await message.reply_text(f"⚠️ {user.first_name}, por favor añade `#pelicula` o `#serie` a tu mensaje para saber qué estás buscando.")
            asyncio.create_task(delete_message_later(context, message.chat_id, reply.message_id, 15))
        except: pass
        return

    # Si NO es VIP y tampoco ADMIN, no puede pedir. Borramos y enviamos anuncio.
    if not is_vip and not is_adm:
        try:
            await message.delete()
        except: pass
        
        bot_username = context.bot.username
        human_req = "series" if req_type == "serie" else "películas"
        sales_text = (
            f"⚠️ {user.mention_html()}\n\n"
            f"Las peticiones de <b>{human_req}</b> son exclusivas para usuarios VIP.\n"
            f"Adquiere tu membresía para pedir lo que quieras sin límites de velocidad y sin anuncios.\n"
            f"👉 Envía <code>/suscripcion</code> dentro del bot @{bot_username}"
        )
        
        try:
            sales_msg = await context.bot.send_message(chat_id=message.chat_id, text=sales_text, parse_mode='HTML')
            asyncio.create_task(delete_message_later(context, sales_msg.chat_id, sales_msg.message_id, 30))
        except: pass
        return 

    # Si es VIP (y no es Admin), aplicamos el descuento a su cuota mensual
    if not is_adm:
        success = await UserRepository.increment_petition_quota(user.id, req_type)
        if not success:
            # Cuota agotada
            try:
                await message.delete()
            except: pass
            
            limit_val = 30 if req_type == "pelicula" else 10
            msg_text = f"❌ {user.mention_html()}, has agotado tu límite de {limit_val} peticiones de {req_type}s de tu mes actual.\nTu cuota se reiniciará en tu próximo ciclo. Usa /suscripcion en el bot para más info."
            try:
                limit_msg = await context.bot.send_message(chat_id=message.chat_id, text=msg_text, parse_mode='HTML')
                asyncio.create_task(delete_message_later(context, limit_msg.chat_id, limit_msg.message_id, 30))
            except: pass
            return
            
        # Refrescamos los datos para decirle cuántos le quedan
        user_db_updated = await UserRepository.get_user_by_id(user.id)
        if req_type == "pelicula":
            remaining = 30 - user_db_updated.get('movies_req_used', 30)
        else:
            remaining = 10 - user_db_updated.get('series_req_used', 10)
    else:
        remaining = "∞ (Admin)"

    # =================================================================

    # --- 1. VERIFICACIÓN DE PAUSA (Fin de Semana) ---
    is_paused = await AdminRepository.is_system_paused()

    if is_paused:
        # Guardamos en BD con estado especial 'queued_weekend'
        msg_key = f"{message.chat_id}_{message.message_id}"
        
        petition_data = {
            'user_id': user.id,
            'user_name': user.first_name,
            'text': query_text,
            'timestamp': message.date.isoformat(),
            'is_vip': is_vip
        }
        
        # Guardar como 'queued_weekend'
        await AdminRepository.save_petition(msg_key, petition_data, log_msg_id=0, status='queued_weekend')
        
        clean_title = re.sub(PETITION_REGEX, "", query_text).strip()
        if not clean_title: clean_title = "Tu petición"

        try:
            reply = await message.reply_html(PETITION_QUEUED_RESPONSE.format(title=clean_title))
            asyncio.create_task(delete_message_later(context, message.chat_id, reply.message_id, 60))
        except Exception as e:
            logger.error(f"Error enviando respuesta de pausa: {e}")
            
        return 

    # --- 2. LÓGICA NORMAL (Sistema Activo) ---
    if settings.PETITIONS_CHANNEL_ID != 0:
        msg_key = f"{message.chat_id}_{message.message_id}"
        existing_petition = await AdminRepository.get_petition(msg_key)

        if existing_petition and existing_petition.get('status') == 'pending':
            log_msg_id = existing_petition.get('log_msg_id')
            if log_msg_id:
                try:
                    keyboard = InlineKeyboardMarkup([
                        [InlineKeyboardButton("✅ Aceptar", callback_data=f"p_accept_{user.id}"),
                         InlineKeyboardButton("❌ Rechazar", callback_data=f"p_reject_{user.id}")]
                    ])
                    await context.bot.edit_message_text(
                        chat_id=settings.PETITIONS_CHANNEL_ID,
                        message_id=log_msg_id,
                        text=f"📌 **Petición Editada (VIP)**\n👤 {user.first_name}\n📄 {query_text}",
                        parse_mode="Markdown",
                        reply_markup=keyboard
                    )
                    
                    existing_petition['text'] = query_text
                    existing_petition['timestamp'] = message.date.isoformat()
                    await AdminRepository.save_petition(msg_key, existing_petition, log_msg_id=log_msg_id, status='pending')
                    
                    reply = await message.reply_text(f"✏️ Petición corregida, {user.first_name}. (Auto-borrado en 30s)")
                    asyncio.create_task(delete_message_later(context, message.chat_id, reply.message_id, 30))
                except Exception as e:
                    logger.error(f"Error editando petición de grupo: {e}")
            return

        try:
            keyboard = InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ Aceptar", callback_data=f"p_accept_{user.id}"),
                 InlineKeyboardButton("❌ Rechazar", callback_data=f"p_reject_{user.id}")]
            ])
            sent_msg = await context.bot.send_message(
                chat_id=settings.PETITIONS_CHANNEL_ID,
                text=f"📌 **Nueva Petición (VIP)**\n👤 {user.first_name}\n📄 {query_text}",
                parse_mode="Markdown",
                reply_markup=keyboard
            )
            
            petition_data = {
                'user_id': user.id,
                'user_name': user.first_name,
                'text': query_text,
                'timestamp': message.date.isoformat(),
                'is_vip': is_vip
            }
            await AdminRepository.save_petition(msg_key, petition_data, log_msg_id=sent_msg.message_id, status='pending')
            
        except Exception as e:
            logger.error(f"Error petición grupo: {e}")

    # Confirmación de nueva petición en el chat del grupo mostrando cuota
    try:
        req_name = "películas" if req_type == "pelicula" else "series"
        reply = await message.reply_text(f"✅ Petición registrada, {user.first_name}. Te quedan {remaining} {req_name} este mes. (Auto-borrado en 30s)")
        asyncio.create_task(delete_message_later(context, message.chat_id, reply.message_id, 30))
    except: pass

async def handle_group_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Maneja los mensajes dentro del grupo principal."""
    message = update.effective_message
    if not message or not message.text: 
        return

    user = update.effective_user
    if user.is_bot: return

    # Ignorar comandos
    msg_text = message.text.strip()
    if msg_text.startswith('/'): return

    # --- INTERCEPCIÓN DE PETICIONES ---
    # Si detectamos el hashtag #peticion se va a la función especializada (VIP y cuotas)
    if len(msg_text) > 3 and PETITION_REGEX.search(msg_text):
        await process_group_petition(update, context)
    else:
        # Si un VIP escribe un mensaje NORMAL sin hashtag en el canal principal,
        # simplemente lo dejamos pasar (charla natural). 
        # (Los no-VIP no podrán escribir porque el grupo está muteado para ellos nativamente).
        pass