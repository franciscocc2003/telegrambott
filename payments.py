import logging
import os
from datetime import datetime, timedelta, timezone
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ChatPermissions
from telegram.ext import ContextTypes
from database.repositories.user_repo import UserRepository

logger = logging.getLogger(__name__)

MAIN_CHANNEL_ID = int(os.getenv("MAIN_CHANNEL_ID", "0"))

async def suscripcion_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Manejador del comando /suscripcion y /vip"""
    user_id = update.effective_user.id
    user_data = await UserRepository.get_user_by_id(user_id)
    
    if not user_data:
        await update.message.reply_text("❌ Error: No estás registrado en la base de datos. Inicia el bot con /start primero.")
        return

    is_vip = user_data.get('is_vip', False)

    if is_vip:
        # PANEL VIP ACTIVO
        start_date = user_data.get('vip_start_date')
        plan_months = user_data.get('vip_plan_months', 0)
        movies_used = user_data.get('movies_req_used', 0)
        series_used = user_data.get('series_req_used', 0)
        
        if not start_date or not plan_months:
            await update.message.reply_text("⚠️ Eres VIP, pero hay un problema con tus fechas. Contacta al administrador.")
            return

        text = f"💎 <b>INFORMACIÓN DE TU SUSCRIPCIÓN VIP</b> 💎\n\n"
        text += f"Plan contratado: <b>{plan_months} Mes(es)</b>\n\n"
        
        current_now = datetime.now(timezone.utc)
        if start_date.tzinfo is None:
            start_date = start_date.replace(tzinfo=timezone.utc)
        
        mes_nombres = ["", "ENERO", "FEBRERO", "MARZO", "ABRIL", "MAYO", "JUNIO", "JULIO", "AGOSTO", "SEPTIEMBRE", "OCTUBRE", "NOVIEMBRE", "DICIEMBRE"]
        
        for i in range(plan_months):
            mes_inicio = start_date + timedelta(days=30 * i)
            mes_fin = start_date + timedelta(days=30 * (i + 1))
            
            str_inicio = f"{mes_inicio.day} DE {mes_nombres[mes_inicio.month]}"
            str_fin = f"{mes_fin.day} DE {mes_nombres[mes_fin.month]}"
            
            text += f"📅 <b>MES {i + 1} ({str_inicio} AL {str_fin})</b>\n"
            
            if current_now > mes_fin:
                text += "Estado: <i>Finalizado</i>\n\n"
            elif current_now >= mes_inicio and current_now <= mes_fin:
                text += f"LÍMITE DE PELÍCULAS: USADO {movies_used} DE 30\n"
                text += f"LÍMITE DE SERIES: USADO {series_used} DE 10\n\n"
            else:
                text += "LÍMITE DE PELÍCULAS: USADO 0 DE 30\n"
                text += "LÍMITE DE SERIES: USADO 0 DE 10\n\n"

        text += "<i>Las cuotas se reinician automáticamente. Pide tus películas en el grupo usando hashtags.</i>"
        await update.message.reply_html(text)
        
    else:
        # PANEL USUARIO GRATIS (Ventas con Links)
        text = (
            "💎 <b>¡ÚNETE AL VIP DE FC PELIS LATAM!</b> 💎\n\n"
            "Al suscribirte obtendrás beneficios exclusivos e inmediatos:\n"
            "🚫 <b>Cero Anuncios:</b> Reproducción directa, sin acortadores.\n"
            "🔥 <b>Exclusividad:</b> Acceso a los estrenos 3 días antes que los demás.\n"
            "💬 <b>Chat Desbloqueado:</b> Permiso para escribir en el grupo principal.\n"
            "🎬 <b>Peticiones Mensuales:</b> Pide 30 películas y 10 series cada mes.\n\n"
            "<i>Selecciona tu plan. Telegram cobrará la suscripción automáticamente al unirte al grupo privado:</i>"
        )
        
        # Enlaces desde el .env
        link_1m = os.getenv("VIP_LINK_1M", "https://t.me/")
        link_3m = os.getenv("VIP_LINK_3M", "https://t.me/")
        link_6m = os.getenv("VIP_LINK_6M", "https://t.me/")
        link_12m = os.getenv("VIP_LINK_12M", "https://t.me/")
        
        keyboard = [
            [InlineKeyboardButton("⭐ 1 Mes Premium", url=link_1m)],
            [InlineKeyboardButton("⭐ 3 Meses Premium", url=link_3m)],
            [InlineKeyboardButton("⭐ 6 Meses Premium", url=link_6m)],
            [InlineKeyboardButton("⭐ 1 Año Premium", url=link_12m)]
        ]
        
        await update.message.reply_html(text, reply_markup=InlineKeyboardMarkup(keyboard))

async def vip_group_join_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Detecta cuando un usuario entra a los grupos de suscripción y le da el VIP automáticamente."""
    result = update.chat_member
    if not result: return
    
    chat_id = result.chat.id
    user = result.new_chat_member.user
    
    VIP_1M_GROUP = int(os.getenv("VIP_1M_GROUP_ID", "0"))
    VIP_3M_GROUP = int(os.getenv("VIP_3M_GROUP_ID", "0"))
    VIP_6M_GROUP = int(os.getenv("VIP_6M_GROUP_ID", "0"))
    VIP_12M_GROUP = int(os.getenv("VIP_12M_GROUP_ID", "0"))
    
    months = 0
    if chat_id == VIP_1M_GROUP: months = 1
    elif chat_id == VIP_3M_GROUP: months = 3
    elif chat_id == VIP_6M_GROUP: months = 6
    elif chat_id == VIP_12M_GROUP: months = 12
    
    if months > 0:
        status = result.new_chat_member.status
        # Si el usuario se acaba de unir (pagó la suscripción del canal)
        if status in ['member', 'creator', 'administrator']:
            success = await UserRepository.set_user_vip_status(user.id, months)
            if success:
                logger.info(f"Usuario {user.id} se unió al grupo VIP de {months} meses. VIP Asignado.")
                
                # Desbloquear permisos en el grupo principal
                if MAIN_CHANNEL_ID != 0:
                    try:
                        perms = ChatPermissions(can_send_messages=True, can_send_audios=False, can_send_documents=False, can_send_photos=False, can_send_videos=False, can_send_video_notes=False, can_send_voice_notes=False, can_send_polls=False, can_send_other_messages=False, can_add_web_page_previews=False)
                        await context.bot.restrict_chat_member(MAIN_CHANNEL_ID, user.id, permissions=perms)
                    except Exception as e:
                        logger.error(f"Error dando permisos a {user.id}: {e}")
                
                # Mandarle mensaje privado
                try:
                    await context.bot.send_message(
                        user.id,
                        f"🎉 <b>¡PAGO CONFIRMADO! BIENVENIDO A VIP</b> 🎉\n\n"
                        f"Hemos detectado tu ingreso al grupo VIP oficial. Se te ha asignado membresía Premium por <b>{months} mes(es)</b>.\n\n"
                        f"✅ Ya no verás acortadores en el bot.\n"
                        f"✅ <b>Ya puedes hablar en el grupo principal</b>. Recuerda usar los hashtags <code>#peticion #pelicula</code> o <code>#serie</code>.",
                        parse_mode="HTML"
                    )
                except: pass