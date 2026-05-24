import logging
import html
import datetime
import pytz
import io
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ChatPermissions
from telegram.ext import ContextTypes, ConversationHandler
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError

from config.settings import (
    BANS_CHANNEL_ID, 
    MAIN_CHANNEL_ID, 
    SUPER_ADMIN_ID,
    TIMEZONE_STR,
    ADMINS
)
from config.constants import (
    AWAITING_ADMIN_ID, 
    AWAITING_ADMIN_NAME
)
from database.repositories.admin_repo import AdminRepository
from database.repositories.user_repo import UserRepository
from utils.helpers import format_datetime_in_spanish
from handlers.user.start import is_super_admin, is_admin

logger = logging.getLogger(__name__)

async def bloqueados_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Muestra la lista de usuarios que han bloqueado al bot (detectados dinámicamente)."""
    if not is_admin(update.effective_user.id, context): return
    
    blocked = context.bot_data.get('blocked_users', {})
    if not blocked:
        await update.message.reply_text("✅ No se han detectado bloqueos recientes (desde el último reinicio).")
        return
    
    lines = ["🚫 <b>Usuarios que bloquearon al Bot:</b>\n"]
    for uid, name in blocked.items():
        lines.append(f"• {html.escape(name)} (<code>{uid}</code>)")
        
    msg = "\n".join(lines)
    if len(msg) > 4000:
        f = io.BytesIO(msg.encode('utf-8'))
        f.name = "bloqueados.txt"
        await update.message.reply_document(f)
    else:
        await update.message.reply_html(msg)

# --- BANEOS Y DESBANEOS ---

async def ban_user_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Comando /ban estándar. 
    Banea a un usuario, guarda en BD/Caché y notifica al canal de logs.
    """
    if not is_admin(update.effective_user.id, context): return

    message = update.effective_message
    
    # Obtener ID y Razón
    target_id = None
    reason = "No especificada"

    # Detectar si es respuesta o argumento
    if message.reply_to_message:
        target_id = message.reply_to_message.from_user.id
        if context.args:
            reason = " ".join(context.args)
    elif context.args:
        try:
            target_id = int(context.args[0])
            if len(context.args) > 1:
                reason = " ".join(context.args[1:])
        except ValueError:
            await message.reply_text("❌ ID de usuario inválido.")
            return

    if not target_id:
        await message.reply_text("❌ Uso: Responde a un mensaje o usa /ban <ID> [razón]")
        return

    admin = update.effective_user
    mexico_tz = pytz.timezone(TIMEZONE_STR)
    now = datetime.datetime.now(mexico_tz)
    
    # Actualizamos caché
    context.bot_data.setdefault('banned_users', {})[target_id] = {
        'ban_time': now.isoformat(),
        'expires_at_str': 'Indefinido',
        'reason': reason
    }
    
    success = await AdminRepository.ban_user(
        target_id, now, None, f"{reason} (por {admin.first_name})"
    )

    if success:
        # 1. Confirmar al admin
        await message.reply_text(f"✅ Usuario `{target_id}` baneado exitosamente.")
        
        # 2. Intentar avisar al usuario
        try:
            await context.bot.send_message(target_id, f"🚫 <b>Has sido baneado.</b>\nRazón: {reason}", parse_mode='HTML')
        except: pass

        # 3. Notificar al Canal de Baneos
        if BANS_CHANNEL_ID and BANS_CHANNEL_ID != 0:
            try:
                log_msg = (
                    f"🚫 <b>USUARIO BANEADO</b>\n\n"
                    f"👤 <b>Usuario ID:</b> <code>{target_id}</code>\n"
                    f"👮 <b>Admin:</b> {admin.mention_html()}\n"
                    f"📝 <b>Razón:</b> {html.escape(reason)}"
                )
                kb = [[InlineKeyboardButton("Desbanear", callback_data=f"unban_{target_id}")]]
                await context.bot.send_message(
                    chat_id=BANS_CHANNEL_ID,
                    text=log_msg,
                    parse_mode='HTML',
                    reply_markup=InlineKeyboardMarkup(kb)
                )
            except Exception as e:
                logger.error(f"No se pudo enviar log de baneo: {e}")
    else:
        await message.reply_text("⚠️ El usuario ya estaba baneado o hubo un error al guardar.")

async def ban_permanente_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Uso: /banperm <ID>")
        return

    target_id = int(context.args[0])
    admin = update.effective_user
    
    mexico_tz = pytz.timezone(TIMEZONE_STR)
    now = datetime.datetime.now(mexico_tz)
    
    context.bot_data.setdefault('banned_users', {})[target_id] = {
        'ban_time': now.isoformat(),
        'expires_at_str': 'Permanente',
        'reason': 'Baneo manual por Super Admin'
    }
    
    context.application.create_task(AdminRepository.ban_user(
        target_id, now, None, f"Permanente por {admin.full_name}"
    ))
    
    try:
        await context.bot.send_message(target_id, "🚫 <b>Has sido baneado permanentemente.</b>", parse_mode='HTML')
    except: pass
    
    log_msg = (
        f"🚫 <b>Baneo Permanente</b>\n"
        f"👤 ID: <code>{target_id}</code>\n"
        f"👮 Admin: {admin.mention_html()}"
    )
    kb = [[InlineKeyboardButton("Desbanear", callback_data=f"unban_{target_id}")]]
    try:
        await context.bot.send_message(BANS_CHANNEL_ID, log_msg, parse_mode='HTML', reply_markup=InlineKeyboardMarkup(kb))
    except: pass
    
    await update.message.reply_text(f"✅ Usuario {target_id} baneado permanentemente.")

async def unban_user_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Uso: /unban <ID>")
        return
        
    target_id = int(context.args[0])
    await _unban_logic(update, context, target_id)

async def unban_user_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): 
        await update.callback_query.answer("No tienes permiso.", show_alert=True)
        return
        
    target_id = int(update.callback_query.data.split('_')[1])
    await _unban_logic(update, context, target_id)

async def _unban_logic(update: Update, context: ContextTypes.DEFAULT_TYPE, target_id: int):
    banned = context.bot_data.get('banned_users', {})
    if target_id in banned:
        del banned[target_id]
        
    context.application.create_task(AdminRepository.unban_user(target_id))
    
    context.application.create_task(UserRepository.update_user_stats(
        target_id, "Desbaneado", await UserRepository.get_fresh_credits(target_id), 0
    ))
    
    msg = f"✅ Usuario {target_id} desbaneado."
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text(f"{update.callback_query.message.text}\n\n{msg}")
        try:
            await context.bot.send_message(target_id, "✅ Tu baneo ha sido revocado.")
        except: pass
    else:
        await update.message.reply_text(msg)

async def ban_user_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    target_id = int(update.callback_query.data.split('_')[1])
    admin = update.effective_user
    
    mexico_tz = pytz.timezone(TIMEZONE_STR)
    now = datetime.datetime.now(mexico_tz)
    expire = now + datetime.timedelta(days=10)
    expire_str = format_datetime_in_spanish(expire)
    
    context.bot_data.setdefault('banned_users', {})[target_id] = {
        'ban_time': now.isoformat(),
        'expires_at_str': expire_str
    }
    context.application.create_task(AdminRepository.ban_user(
        target_id, now, expire, f"Temporal por {admin.full_name}"
    ))
    
    await update.callback_query.answer("Usuario baneado.")
    await update.callback_query.edit_message_text(f"{update.callback_query.message.text}\n\n🚫 <b>Baneado por 10 días.</b>", parse_mode='HTML')

async def baneados_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id, context): return
    banned = context.bot_data.get('banned_users', {})
    if not banned:
        await update.message.reply_text("Nadie baneado.")
        return
        
    lines = ["🚫 <b>Baneados:</b>\n"]
    for uid, data in banned.items():
        lines.append(f"• <code>{uid}</code> - Expira: {data.get('expires_at_str')}")
        
    msg = "\n".join(lines)
    if len(msg) > 4000:
        f = io.BytesIO(msg.encode('utf-8'))
        f.name = "baneados.html"
        await update.message.reply_document(f)
    else:
        await update.message.reply_html(msg)


# =========================================================================
# FASE 6: NUEVA GESTIÓN DE SUSCRIPCIONES VIP Y WHITELIST
# =========================================================================

async def darvip_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Asigna VIP manualmente (Ideal para pagos por Transferencia o PayPal)."""
    if not is_super_admin(update.effective_user.id, context): return
    
    args = context.args
    if len(args) < 2:
        await update.message.reply_text("Uso correcto: /darvip <ID_DEL_USUARIO> <MESES>")
        return
        
    try:
        target_id = int(args[0])
        meses = int(args[1])
    except ValueError:
        await update.message.reply_text("❌ El ID y los meses deben ser números enteros.")
        return

    success = await UserRepository.set_user_vip_status(target_id, meses)
    
    if success:
        # 1. Dar permisos en el grupo principal
        if MAIN_CHANNEL_ID != 0:
            try:
                perms = ChatPermissions(
                    can_send_messages=True,
                    can_send_audios=False,
                    can_send_documents=False,
                    can_send_photos=False,
                    can_send_videos=False,
                    can_send_video_notes=False,
                    can_send_voice_notes=False,
                    can_send_polls=False,
                    can_send_other_messages=False,
                    can_add_web_page_previews=False
                )
                await context.bot.restrict_chat_member(MAIN_CHANNEL_ID, target_id, permissions=perms)
            except Exception as e:
                logger.error(f"Error dando permisos a {target_id}: {e}")
        
        # 2. Confirmación
        await update.message.reply_text(f"✅ Usuario {target_id} ahora es VIP por {meses} mes(es).")
        try:
            await context.bot.send_message(
                target_id, 
                f"🎉 <b>¡PAGO CONFIRMADO MANUALMENTE!</b>\n\n"
                f"Un administrador te ha otorgado <b>{meses} mes(es) de suscripción VIP</b>.\n\n"
                f"Ya puedes pedir películas y series en el grupo principal, y navegar sin ningún tipo de publicidad. ¡Disfrútalo!", 
                parse_mode="HTML"
            )
        except: pass
    else:
        await update.message.reply_text("❌ Hubo un error al actualizar la base de datos.")


async def quitarvip_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Quita el VIP a un usuario manualmente."""
    if not is_super_admin(update.effective_user.id, context): return
    
    if not context.args:
        await update.message.reply_text("Uso correcto: /quitarvip <ID_DEL_USUARIO>")
        return
        
    try: 
        target_id = int(context.args[0])
    except ValueError: 
        return
    
    success = await UserRepository.remove_user_vip_status(target_id)
    if success:
        # Remover permisos
        if MAIN_CHANNEL_ID != 0:
            try:
                perms = ChatPermissions(can_send_messages=False)
                await context.bot.restrict_chat_member(MAIN_CHANNEL_ID, target_id, permissions=perms)
            except: pass
        await update.message.reply_text(f"✅ Se ha revocado el VIP al usuario {target_id}.")
        try:
            await context.bot.send_message(target_id, "⚠️ Tu suscripción VIP ha sido revocada por un administrador.")
        except: pass
    else:
        await update.message.reply_text("❌ Hubo un error en la base de datos.")


async def checkvip_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Revisa las cuotas y estado VIP de un usuario específico."""
    if not is_admin(update.effective_user.id, context): return
    
    if not context.args:
        await update.message.reply_text("Uso correcto: /checkvip <ID_DEL_USUARIO>")
        return
        
    try: target_id = int(context.args[0])
    except ValueError: return
    
    user_db = await UserRepository.get_user_by_id(target_id)
    if not user_db:
        await update.message.reply_text("❌ Usuario no encontrado en la base de datos.")
        return
        
    is_vip = user_db.get('is_vip', False)
    if not is_vip:
        await update.message.reply_text(f"❌ El usuario {target_id} NO es VIP actualmente.")
        return
        
    start = user_db.get('vip_start_date')
    months = user_db.get('vip_plan_months')
    m_used = user_db.get('movies_req_used', 0)
    s_used = user_db.get('series_req_used', 0)
    
    start_str = start.strftime("%d/%m/%Y") if start else "N/A"
    
    msg = (
        f"💎 <b>ESTADO VIP DE: <code>{target_id}</code></b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📅 <b>Plan:</b> {months} Meses\n"
        f"⏳ <b>Inició:</b> {start_str}\n\n"
        f"🎬 <b>Películas consumidas este mes:</b> {m_used} de 30\n"
        f"📺 <b>Series consumidas este mes:</b> {s_used} de 10\n"
    )
    await update.message.reply_html(msg)


async def whitelist_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Versión actualizada de listablanca para mostrar los VIPs activos de la BD."""
    if not is_super_admin(update.effective_user.id, context): return
    
    active_vips = await UserRepository.get_active_vips()
    
    if not active_vips:
        await update.message.reply_text("No hay usuarios VIP activos en el sistema.")
        return
    
    lines = ["💎 <b>LISTA DE USUARIOS VIP ACTIVOS:</b>\n"]
    for vip in active_vips:
        uid = vip['user_id']
        plan = vip['vip_plan_months']
        inicio = vip['vip_start_date'].strftime("%d/%m/%Y") if vip['vip_start_date'] else "N/A"
        lines.append(f"• <code>{uid}</code> - {plan} Meses (Inició: {inicio})")
    
    msg = "\n".join(lines)
    if len(msg) > 4000:
        f = io.BytesIO(msg.encode('utf-8'))
        f.name = "vips_activos.html"
        await update.message.reply_document(f)
    else:
        await update.message.reply_html(msg)


# --- BÚSQUEDA Y REPORTE DE USUARIOS ---

async def buscar_usuario_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    if not context.args:
        await update.message.reply_text("Uso: /buscar <ID>")
        return
        
    target = context.args[0]
    # Buscar en memoria rápida
    users = context.bot_data.get('users', {})
    user_data = users.get(target)
    
    if not user_data:
        await update.message.reply_text("Usuario no encontrado en caché reciente.")
        return
        
    msg = (
        f"📊 <b>Reporte:</b>\n"
        f"👤 Nombre: {html.escape(user_data.get('name', 'N/A'))}\n"
        f"💰 Créditos: {user_data.get('reward_credits', 0)}\n"
        f"⚠️ Spam Count: {user_data.get('suaurl_spam_count', 0)}\n"
    )
    await update.message.reply_html(msg)

async def historial_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    if not context.args: return
    
    try: target_id = int(context.args[0])
    except: return
    
    hist = await UserRepository.get_user_history(target_id)
    if not hist:
        await update.message.reply_text("Sin historial.")
        return
        
    lines = [f"📜 <b>Historial {target_id}:</b>\n"]
    for h in hist:
        lines.append(f"• {html.escape(h['title'])} ({h['code']}) - {h['timestamp']}")
        
    await update.message.reply_html("\n".join(lines))

async def usuarios_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Descarga lista completa de usuarios."""
    if not is_super_admin(update.effective_user.id, context): return
    
    users = context.bot_data.get('users', {})
    lines = [f"ID: {uid}, Nombre: {d.get('name')}" for uid, d in users.items()]
    
    f = io.BytesIO("\n".join(lines).encode('utf-8'))
    f.name = "usuarios.txt"
    await update.message.reply_document(f)

async def busquedas_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Genera un reporte del uso de búsquedas por Inteligencia Artificial."""
    if not is_admin(update.effective_user.id, context): 
        return
        
    await update.message.reply_text("📊 Obteniendo datos de búsquedas IA, por favor espera...")
    
    stats = await UserRepository.get_all_ai_search_stats()
    if not stats:
        await update.message.reply_text("Todavía no hay registros de búsquedas con IA en la base de datos.")
        return
        
    admins = context.bot_data.get('admins', {})
    
    lines = ["🤖 REPORTE DE USO DE BÚSQUEDAS IA 🤖", "="*60, ""]
    
    total_busquedas_globales = 0
    
    for user in stats:
        uid = user['user_id']
        role = "Gratuito / VIP"
        
        if uid in admins or uid == SUPER_ADMIN_ID:
            role = "Admin"
            
        total_count = user['total_count']
        total_busquedas_globales += total_count
            
        lines.append(
            f"ID: {uid} | Nombre: {user['name']} | Rol: {role} "
            f"| Uso Diario: {user['daily_count']} | Uso Histórico: {total_count} | Fecha Último Uso: {user['date']}"
        )
        
    lines.insert(2, f"Total Histórico de Peticiones a Gemini: {total_busquedas_globales}")
    lines.insert(3, "="*60)
    lines.insert(4, "")
        
    msg = "\n".join(lines)
    f = io.BytesIO(msg.encode('utf-8'))
    f.name = "reporte_busquedas_ia.txt"
    
    await update.message.reply_document(
        document=f,
        caption="🤖 <b>Reporte de Búsquedas con IA</b>\nAquí tienes el historial completo de uso.",
        parse_mode='HTML'
    )

# --- GESTIÓN DE ADMINS ---

async def listaadmins_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    admins = context.bot_data.get('admins', {})
    msg = "👑 <b>Admins:</b>\n\n" + "\n".join([f"• {d['name']} (<code>{i}</code>) - {d['role']}" for i, d in admins.items()])
    await update.message.reply_html(msg)

async def del_admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_super_admin(update.effective_user.id, context): return
    if not context.args: return
    
    try: target = int(context.args[0])
    except: return
    
    if target == SUPER_ADMIN_ID: return
    
    admins = context.bot_data.get('admins', {})
    if target in admins:
        del admins[target]
        context.application.create_task(AdminRepository.delete_admin(target))
        try: await context.bot.delete_my_commands(scope=dict(type='chat', chat_id=target))
        except: pass
        await update.message.reply_text(f"✅ Admin {target} eliminado.")

async def add_admin_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not is_super_admin(update.effective_user.id, context): return ConversationHandler.END
    await update.message.reply_text("Envía ID del nuevo admin.")
    return AWAITING_ADMIN_ID

async def add_admin_receive_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    try:
        context.user_data['new_admin_id'] = int(update.message.text)
        await update.message.reply_text("Envía nombre del admin.")
        return AWAITING_ADMIN_NAME
    except: return AWAITING_ADMIN_ID

async def add_admin_receive_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    name = update.message.text
    uid = context.user_data['new_admin_id']
    
    context.bot_data.setdefault('admins', {})[uid] = {'name': name, 'role': 'operator'}
    context.application.create_task(AdminRepository.save_admin(uid, name, 'operator'))
    
    try:
        await context.bot.promote_chat_member(
            MAIN_CHANNEL_ID, uid, 
            can_manage_chat=True, can_delete_messages=True, can_invite_users=True
        )
    except: pass
    
    await update.message.reply_text(f"✅ Admin {name} añadido.")
    return ConversationHandler.END