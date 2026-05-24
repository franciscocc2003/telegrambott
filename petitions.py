import logging
import html
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes, ConversationHandler
from telegram.error import Forbidden, BadRequest

from config.constants import AWAITING_REJECTION_REASON
from config.settings import (
    PETITIONS_CHANNEL_ID,
    CHANNEL_URL,
    CHANNEL_USERNAME,
    LANDING_PAGE_URL,
    MAIN_CHANNEL_ID
)

from database.repositories.admin_repo import AdminRepository
from database.repositories.user_repo import UserRepository
from database.repositories.content_repo import ContentRepository
from handlers.user.start import (
    is_admin, is_service_active, is_user_banned, 
    send_content_with_tracking
)
from services.crypto_service import CryptoService
from services.telegram_service import TelegramService
from utils.helpers import add_signature_to_caption, get_content_language

logger = logging.getLogger(__name__)

# --- ACEPTAR PETICIÓN ---
async def peticion_accept_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer("Procesando...")
    
    key = query.data.replace('p_accept_', '')
    pending = context.bot_data.get('pending_petitions', {})
    
    if key not in pending:
        await query.edit_message_text(f"{query.message.text_html}\n\n⚠️ <b>YA PROCESADA</b>", parse_mode='HTML')
        return

    data = pending.pop(key)
    context.bot_data.get('petition_map', {}).pop(key, None)
    
    context.application.create_task(AdminRepository.update_petition_status(key, 'accepted'))
    
    user_id = data['user_id']
    admin = query.from_user.full_name
    
    new_text = f"{query.message.text_html}\n\n✅ <b>ACEPTADA por {admin}</b>"
    await query.edit_message_text(new_text, parse_mode='HTML')
    
    try:
        chat_id_str, msg_id_str = key.split('_')
        
        # Consultamos a BD si es VIP
        user_db = await UserRepository.get_user_by_id(user_id)
        is_vip = (user_db and user_db.get('is_vip', False)) or is_admin(user_id, context)
        
        if is_vip:
            msg_text = "💎 <b>¡Petición VIP Aceptada!</b>\n\nTu solicitud ha sido procesada con máxima prioridad y se publicará en breve. ¡Gracias por tu apoyo Premium!"
        else:
            msg_text = "✅ ¡Tu petición ha sido aceptada y se publicará pronto!"

        await context.bot.send_message(
            chat_id=int(chat_id_str),
            text=msg_text,
            reply_to_message_id=int(msg_id_str),
            parse_mode='HTML'
        )
    except Exception as e:
        logger.warning(f"No se pudo notificar aceptación a {user_id}: {e}")

# --- RECHAZAR PETICIÓN (Conversación) ---
async def reject_peticion_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    
    key = query.data.replace('p_reject_', '')
    if key not in context.bot_data.get('pending_petitions', {}):
        await query.edit_message_text(f"{query.message.text_html}\n\n⚠️ <b>YA PROCESADA</b>", parse_mode='HTML')
        return ConversationHandler.END
        
    context.user_data['reject_key'] = key
    context.user_data['reject_msg_id'] = query.message.message_id
    context.user_data['reject_text'] = query.message.text_html
    
    await context.bot.send_message(query.message.chat.id, "Envía el motivo del rechazo.")
    return AWAITING_REJECTION_REASON

async def receive_rejection_reason(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    reason = update.message.text
    key = context.user_data.pop('reject_key')
    msg_id = context.user_data.pop('reject_msg_id')
    orig_text = context.user_data.pop('reject_text')
    
    pending = context.bot_data.get('pending_petitions', {})
    if key not in pending:
        await update.message.reply_text("Ya fue procesada por otro admin.")
        return ConversationHandler.END
        
    data = pending.pop(key)
    context.bot_data.get('petition_map', {}).pop(key, None)
    
    context.application.create_task(AdminRepository.update_petition_status(key, 'rejected'))
    
    admin = update.effective_user.full_name
    new_text = f"{orig_text}\n\n❌ <b>RECHAZADA por {admin}</b>\nMotivo: {html.escape(reason)}"
    
    await context.bot.edit_message_text(
        chat_id=PETITIONS_CHANNEL_ID, message_id=msg_id, text=new_text, parse_mode='HTML'
    )
    
    user_id = data.get('user_id')
    try:
        chat_id_str, msg_id_str = key.split('_')
        
        # Consultamos a BD si es VIP
        user_db = await UserRepository.get_user_by_id(user_id)
        is_vip = (user_db and user_db.get('is_vip', False)) or is_admin(user_id, context)
        
        if is_vip:
            msg_text = f"💎 <b>Petición VIP Rechazada</b>\n\nLamentamos informarte que no pudimos procesar tu petición en este momento.\n<b>Motivo:</b> {html.escape(reason)}"
        else:
            msg_text = f"❌ Tu petición fue rechazada.\n<b>Motivo:</b> {html.escape(reason)}"

        await context.bot.send_message(
            chat_id=int(chat_id_str),
            text=msg_text,
            reply_to_message_id=int(msg_id_str),
            parse_mode='HTML'
        )
    except: pass
    
    await update.message.reply_text("✅ Rechazo notificado.")
    return ConversationHandler.END

# --- REENVÍO DE CONTENIDO ---
async def resend_content_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Maneja el botón de 'Sí, reenviar'."""
    query = update.callback_query
    user = query.from_user
    
    if not is_service_active(context) and not is_admin(user.id, context):
        await query.answer("Servicio inactivo.", show_alert=True)
        return
        
    if await is_user_banned(user.id, context):
        await query.answer("Estás baneado.", show_alert=True)
        return

    await query.answer()
    
    parts = query.data.split('_')
    action = parts[1]
    code = "_".join(parts[2:])
    
    if action == 'no':
        await query.edit_message_text("De acuerdo. ¡Disfruta!")
        return
        
    content_db = context.bot_data.get('content_db', {})
    data = content_db.get(code)
    
    if not data:
        await query.edit_message_text("Contenido no encontrado.")
        return

    # Determinamos si es VIP consultando a BD
    user_db = await UserRepository.get_user_by_id(user.id)
    is_vip = (user_db and user_db.get('is_vip', False)) or is_admin(user.id, context)
    
    sending_paused = context.bot_data.get('sending_paused', False)
    is_adm = is_admin(user.id, context)
    
    # --- LÓGICA DE COBRO Y PAUSA ---
    if not is_vip:
        credits = await UserRepository.get_fresh_credits(user.id)
        
        if credits > 0:
            new_credits = credits - 1
            await UserRepository.update_user_stats(
                user_id=user.id, name=user.full_name, credits=new_credits, spam_count=0
            )
            if str(user.id) in context.bot_data.get('users', {}):
                context.bot_data['users'][str(user.id)]['reward_credits'] = new_credits
                
            try:
                await context.bot.send_message(user.id, f"✅ Reenvío: 1 crédito canjeado. Restantes: <b>{new_credits}</b>", parse_mode='HTML')
            except: pass
            
            # --- PAUSA: Si pagó, se encola ---
            if sending_paused and not is_adm:
                await UserRepository.save_pending_delivery(user.id, code)
                await query.edit_message_text("🚧 <b>Mantenimiento</b>\n\nEl reenvío se ha encolado y llegará cuando se reactive el servicio.", parse_mode='HTML')
                return

        else:
            # Sin créditos
            if sending_paused and not is_adm:
                 await query.edit_message_text("🚧 <b>Mantenimiento</b>\n\nNo podemos procesar reenvíos ahora. Intenta más tarde.", parse_mode='HTML')
                 return

            token = await ContentRepository.create_temp_access_token(code, user.id)
            if not token:
                await query.edit_message_text("Error interno.")
                return
                
            encrypted = CryptoService.encrypt_payload(token)
            bot_user = (await context.bot.get_me()).username
            url = f"{LANDING_PAGE_URL}#bot={bot_user}&start={encrypted}"
            
            kb = [[InlineKeyboardButton("🔓 Desbloquear Reenvío", url=url)]]
            await query.edit_message_text(
                "<b>🔒 Reenvío Protegido</b>\n\nCompleta la verificación para reenviar.",
                reply_markup=InlineKeyboardMarkup(kb), parse_mode='HTML'
            )
            return

    # Si es VIP y está pausado
    if is_vip and sending_paused and not is_adm:
        await UserRepository.save_pending_delivery(user.id, code)
        await query.edit_message_text("🚧 <b>Mantenimiento</b>\n\nReenvío encolado en cola prioritaria VIP.", parse_mode='HTML')
        return

    # Si pasó todas las validaciones
    await query.edit_message_text("Enviando de nuevo...")
    
    # Resetear progreso
    context.bot_data.setdefault('users', {}).setdefault(str(user.id), {}) \
        .setdefault('content_progress', {})[code] = {'last_file_index_sent': -1}
        
    title = data.get('title', 'Título')
    caption = add_signature_to_caption(data.get('poster_caption'))
    
    # Verificar si hay liberación global
    global_free = context.bot_data.get('global_forwarding_free', False)
    can_share = global_free or is_vip
    
    await context.bot.send_photo(
        user.id, data['poster_file_id'], caption=caption, parse_mode='HTML', 
        protect_content=not can_share
    )
    
    await send_content_with_tracking(
        context, user.id, code, data['content_files'], 0, title
    )

# --- SUSCRIPCIONES ---
async def subscription_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = query.from_user
    await query.answer()
    
    parts = query.data.split('_', 2) # sub_yes_CODE
    action = parts[1]
    code = parts[2]
    
    user_stats = context.bot_data.setdefault('users', {}).setdefault(str(user.id), {})
    opt_out = user_stats.setdefault('opt_out_updates', [])
    
    content = context.bot_data.get('content_db', {}).get(code, {})
    title = content.get('title', 'Contenido')
    
    if action == 'no':
        if code not in opt_out: opt_out.append(code)
        msg = f"🔕 Ya no recibirás alertas de <b>{html.escape(title)}</b>."
    else:
        if code in opt_out: opt_out.remove(code)
        msg = f"🔔 Recibirás alertas de <b>{html.escape(title)}</b>."
        
    await query.edit_message_text(msg, parse_mode='HTML')