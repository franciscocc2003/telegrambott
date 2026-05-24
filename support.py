import logging
import html
import random
import google.generativeai as genai
from telegram import Update
from telegram.ext import ContextTypes, ApplicationHandlerStop
from config.settings import AI_API_KEYS, SUPER_ADMIN_ID

logger = logging.getLogger(__name__)

# =================================================================================
# TRADUCTOR MÁGICO DE IA (ADMIN -> USUARIO)
# =================================================================================
async def get_polite_translation(raw_text: str) -> str:
    """Toma el texto rápido/crudo del admin y lo embellece con Inteligencia Artificial."""
    if not AI_API_KEYS: 
        return raw_text
        
    try:
        # Elegimos una llave aleatoria para no cargar la cuota de una sola
        selected_key = random.choice(AI_API_KEYS)
        genai.configure(api_key=selected_key)
        
        # Usamos flash-lite o flash regular (es rápido y perfecto para esto)
        model = genai.GenerativeModel("gemini-2.5-flash")
        
        prompt = (
            f"Eres el asistente de servicio al cliente estrella de 'FC Pelis'. "
            f"Un administrador de soporte técnico escribió esta respuesta rápida y cruda para un usuario: '{raw_text}'. "
            f"Reescríbela para que suene extremadamente amable, profesional, elegante y empática, usando un par de emojis. "
            f"NO agregues comillas, no saludes si no es necesario (a menos que sea el primer contacto), y NO expliques lo que hiciste. Responde SOLO con la traducción lista para enviar al cliente."
        )
        
        # Configuramos temperatura media para darle un "toque humano" cálido
        response = await model.generate_content_async(
            prompt,
            generation_config=genai.types.GenerationConfig(temperature=0.4)
        )
        
        return response.text.strip()
        
    except Exception as e:
        logger.error(f"Error en Traductor Mágico de Soporte: {e}")
        return raw_text # Si algo falla, mandamos el texto original para no interrumpir el soporte

# =================================================================================
# HANDLERS DEL HELPDESK
# =================================================================================

async def cancel_ticket_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Permite al usuario salir del Modo Soporte y volver a la normalidad."""
    user_id = update.effective_user.id
    pending_requests = context.bot_data.setdefault('pending_support_requests', set())
    active_chats = context.bot_data.setdefault('active_support_chats', {})

    if user_id in pending_requests:
        pending_requests.remove(user_id)
        await update.message.reply_html(
            "✅ <b>Ticket de soporte cancelado.</b>\n\n"
            "Has salido del modo soporte. Ya puedes usar el buscador con normalidad."
        )
        
        # Avisar al Super Admin que el usuario canceló
        try:
            await context.bot.send_message(
                SUPER_ADMIN_ID,
                f"🗑️ El usuario {html.escape(update.effective_user.full_name)} (<code>{user_id}</code>) ha <b>CANCELADO</b> su ticket en espera.",
                parse_mode='HTML'
            )
        except: pass
        
    elif user_id in active_chats:
        await update.message.reply_html("⚠️ Estás en un chat en vivo con un administrador. Él debe finalizar la sesión.")
    else:
        await update.message.reply_html("No tienes ningún ticket de soporte en espera en este momento.")


async def support_accept_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Se ejecuta cuando un admin presiona el botón 'Atender Ticket'."""
    query = update.callback_query
    admin_id = query.from_user.id
    
    # El callback data tiene la forma: "support_accept_123456"
    try:
        target_user_id = int(query.data.split('_')[-1])
    except ValueError:
        await query.answer("Error procesando el ID del ticket.", show_alert=True)
        return
        
    active_chats = context.bot_data.setdefault('active_support_chats', {})
    pending_requests = context.bot_data.setdefault('pending_support_requests', set())
    
    if target_user_id not in pending_requests:
        await query.answer("⚠️ Este ticket ya fue tomado por otro administrador o el usuario lo canceló.", show_alert=True)
        return
        
    # Asignar el ticket
    pending_requests.remove(target_user_id)
    active_chats[target_user_id] = admin_id
    
    await query.answer("¡Ticket asignado!")
    await query.edit_message_text(f"{query.message.text}\n\n✅ <b>¡Tomado por ti!</b> Estás conectado con el usuario.", parse_mode='HTML')
    
    # Avisar al usuario (El usuario envía fotos y texto libremente)
    try:
        await context.bot.send_message(
            chat_id=target_user_id,
            text="👨‍💻 <b>¡Un administrador de soporte se ha unido al chat!</b>\n\nPuedes escribirle tu problema ahora mismo.",
            parse_mode='HTML'
        )
    except Exception as e:
        logger.error(f"No se pudo avisar al usuario del inicio de soporte: {e}")
    
    # Avisar al admin de las nuevas reglas
    await context.bot.send_message(
        chat_id=admin_id,
        text=(
            f"🔗 <b>Conectado con el usuario <code>{target_user_id}</code></b>\n\n"
            f"Todo lo que escribas o envíes aquí le llegará al usuario.\n"
            f"✨ <b>TRADUCTOR IA ACTIVO:</b> Escribe rápido y sin filtros. La IA traducirá tus mensajes de texto a un lenguaje profesional antes de enviarlos al usuario.\n\n"
            f"Para terminar el chat usa: <code>/endsupport</code>"
        ),
        parse_mode='HTML'
    )

async def end_support_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Comando para que el admin cierre el chat de soporte."""
    admin_id = update.effective_user.id
    active_chats = context.bot_data.get('active_support_chats', {})
    
    user_to_remove = None
    for uid, aid in active_chats.items():
        if aid == admin_id:
            user_to_remove = uid
            break
            
    if not user_to_remove:
        await update.message.reply_text("No estás en ninguna sesión de soporte activa.")
        return
        
    del active_chats[user_to_remove]
    
    await update.message.reply_text("✅ Sesión de soporte finalizada.")
    try:
        await context.bot.send_message(
            chat_id=user_to_remove,
            text="✅ <b>La sesión de soporte ha finalizado.</b>\n\nEsperamos haber resuelto tus dudas. ¡Disfruta de nuestras películas y series! 🍿\n(Ya puedes usar el buscador con normalidad).",
            parse_mode='HTML'
        )
    except: pass

async def support_message_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Enruta mensajes entre Admin <-> Usuario. Atrapa fotos, videos y texto."""
    user_id = update.effective_user.id
    msg = update.message
    
    if not msg: return
    
    active_chats = context.bot_data.setdefault('active_support_chats', {})
    pending_requests = context.bot_data.setdefault('pending_support_requests', set())
    
    # -------------------------------------------------------------
    # 1. ADMIN ENVIANDO AL USUARIO (Pasa por la IA si es texto)
    # -------------------------------------------------------------
    target_user = None
    for uid, aid in active_chats.items():
        if aid == user_id:
            target_user = uid
            break
            
    if target_user:
        if msg.text:
            # 🪄 AQUÍ OCURRE LA MAGIA
            await context.bot.send_chat_action(chat_id=user_id, action='typing')
            polite_text = await get_polite_translation(msg.text)
            
            try:
                await context.bot.send_message(target_user, polite_text)
                # Le devolvemos al admin lo que la IA le dijo al cliente, para que se ría/vea su obra de arte
                await msg.reply_text(f"✨ <b>Enviado (Traducción IA):</b>\n<i>{polite_text}</i>", parse_mode='HTML')
            except Exception as e:
                await msg.reply_text(f"❌ Error enviando al usuario: {e}")
        else:
            # Si el admin manda una foto o video, lo pasamos tal cual
            try:
                await msg.copy(target_user)
                await msg.reply_text("📎 Archivo/Media enviado al usuario.")
            except Exception as e:
                await msg.reply_text(f"❌ Error enviando adjunto: {e}")
                
        # Detenemos la propagación para que otros comandos no se confundan
        raise ApplicationHandlerStop() 
        
    # -------------------------------------------------------------
    # 2. USUARIO ENVIANDO AL ADMIN (Directo en vivo)
    # -------------------------------------------------------------
    if user_id in active_chats:
        target_admin = active_chats[user_id]
        try:
            if msg.text:
                await context.bot.send_message(target_admin, f"👤 <b>Usuario dice:</b>\n{html.escape(msg.text)}", parse_mode='HTML')
            else:
                await context.bot.send_message(target_admin, "👤 <b>Usuario envió un archivo/captura:</b>", parse_mode='HTML')
                await msg.copy(target_admin)
        except Exception as e:
            logger.error(f"Error reenviando a admin en soporte: {e}")
            
        raise ApplicationHandlerStop()

    # -------------------------------------------------------------
    # 3. USUARIO EN ESPERA ("Buzón de Voz / Evidencias")
    # -------------------------------------------------------------
    if user_id in pending_requests:
        # Informar al usuario que se guardó su archivo
        await msg.reply_text("📎 <i>Añadido a tu ticket.</i>\n(Usa /cancelar_ticket si deseas salir del modo soporte).", parse_mode='HTML')
        
        # Mandar copia silenciosa al Super Admin como evidencia
        try:
            await context.bot.send_message(
                SUPER_ADMIN_ID,
                f"📎 <b>Evidencia adjunta al ticket en espera de:</b> {html.escape(update.effective_user.full_name)} (<code>{user_id}</code>)",
                parse_mode='HTML'
            )
            await msg.copy(SUPER_ADMIN_ID)
        except Exception as e:
            logger.error(f"Error enviando evidencia al admin: {e}")
            
        # Detenemos la propagación para que el buscador normal de películas no trate de buscar esto
        raise ApplicationHandlerStop()