import logging
import traceback
import html
import json
import io
import datetime
import pytz
import sys
import os
import asyncio
import re

# --- CONFIGURACIÓN DE LOGS (FILTRADO INTELIGENTE) ---
# Definimos un filtro personalizado para limpiar la consola de los "200 OK"
class FilterSuccessHTTP(logging.Filter):
    def filter(self, record):
        # Si el mensaje dice "HTTP Request" Y "200 OK", lo ocultamos (False).
        # Dejamos pasar todo lo demás: 400 Bad Request, 500, Timed out, etc.
        msg = record.getMessage()
        if "HTTP Request" in msg and "200 OK" in msg:
            return False
        return True

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)

# Configuramos httpx en INFO para que capture el tráfico, pero le aplicamos el filtro
httpx_logger = logging.getLogger("httpx")
httpx_logger.setLevel(logging.INFO)
httpx_logger.addFilter(FilterSuccessHTTP())

# Hacemos lo mismo para httpcore (librería base) por si acaso
logging.getLogger("httpcore").setLevel(logging.INFO)
logging.getLogger("httpcore").addFilter(FilterSuccessHTTP())

# --- FASE 11: IMPORTACIÓN DE NUEVOS SCOPES DE COMANDOS ---
from telegram import (
    Update, BotCommand, BotCommandScopeChat, 
    BotCommandScopeAllPrivateChats, BotCommandScopeAllGroupChats, 
    ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ConversationHandler,
    PreCheckoutQueryHandler, # <-- FASE 7: Importación clave para Telegram Stars
    TypeHandler, # <-- AÑADIDO PARA LEER MENSAJES EDITADOS
    filters,
    ContextTypes,
    ApplicationHandlerStop, # Necesario para detener el escáner al estar en soporte
    ChatMemberHandler # <-- AÑADIDO PARA DETECTAR ENTRADA A GRUPOS VIP
)
from telegram.constants import MessageEntityType
from telegram.error import Forbidden, BadRequest

# --- IMPORTACIONES DE CONFIGURACIÓN ---
from config.settings import (
    BOT_TOKEN,
    MAIN_CHANNEL_ID,
    SUPER_ADMIN_ID,
    SPAM_LOG_CHANNEL_ID,
    PETITIONS_CHANNEL_ID,
    TIMEZONE_STR,
    TERTIARY_CHANNEL_ID,
    BANS_CHANNEL_ID
)
from config.constants import (
    PETITION_REGEX,
    UPLOAD_TRIGGER_REGEX,
    AWAITING_CONTENT,
    AWAITING_KEYWORDS,
    AWAITING_PRELOAD_CONTENT,
    AWAITING_PRELOAD_KEYWORDS,
    AWAITING_MEDIA_TO_ADD,
    AWAITING_MEDIA_TO_ADD_CODE,
    AWAITING_ELIMINAR_CODE,
    AWAITING_ELIMINAR_NUMERO,
    AWAITING_EDIT_CODE,
    AWAITING_NEW_LANGUAGE,
    AWAITING_KEYWORDS_CODE,
    AWAITING_KEYWORDS_INPUT,
    AWAITING_ENVIAR_ID,
    AWAITING_ENVIAR_CODE,
    AWAITING_TUTORIAL_ANDROID,
    AWAITING_TUTORIAL_IOS,
    AWAITING_TUTORIAL_PC,
    AWAITING_RIDIOMA_CODE,
    AWAITING_AD_PHOTOS,
    AWAITING_AD_TEXT,
    AWAITING_REJECTION_REASON,
    AWAITING_ADMIN_ID,
    AWAITING_ADMIN_NAME,
    AWAITING_WELCOME_MESSAGE,
    AWAITING_ACTORS,
    AWAITING_PRELOAD_ACTORS
)

# --- IMPORTACIONES DE BASE DE DATOS ---
from database.core import init_db_pool, close_db_pool
from database.repositories.user_repo import UserRepository
from database.repositories.admin_repo import AdminRepository
from database.repositories.content_repo import ContentRepository
from database.repositories.stats_repo import StatsRepository

# --- IMPORTACIONES DE SERVICIOS Y AYUDANTES ---
from services.telegram_service import TelegramService
from services.ai_service import AIService
from utils.helpers import format_datetime_in_spanish, remove_accents, get_content_language

# --- IMPORTACIONES DE HANDLERS ---
# Usuario
from handlers.user.start import (
    start_command, is_service_active, is_admin, is_user_banned, is_whitelisted, is_super_admin, 
    language_selection_callback, season_selection_callback, unlock_forwarding_callback, 
    continue_watching_callback, request_update_callback, chap_delivery_callback,
    send_all_season_callback, send_reset_season_callback, ensure_user_loaded 
)
from handlers.user.search import handle_private_non_command, handle_ver_command, handle_ai_boost_callback
from handlers.user.misc import (
    reportar_command, catalogo_command, tutorial_command,
    tutorialandroid_command, tutorialios_command, tutorialpc_command,
    canjear_command, saldo_command, comandos_command, soporte_command,
    premium_contact_callback, random_command
)

# FASE 7: Importación de Pagos VIP (Telegram Stars / Links)
from handlers.user.payments import (
    suscripcion_command, precheckout_callback, successful_payment_callback, vip_group_join_handler # <-- CORREGIDO: SE ELIMINÓ buy_vip_callback
)

# Motor de Soporte
from handlers.user.support import support_accept_callback, support_message_router, end_support_command, cancel_ticket_command

# Admin - Upload Flow
from handlers.admin.upload_flow import (
    start_upload, receive_keywords, receive_actors, receive_content, finish_upload, cancel_command,
    precarga_start, handle_preload_item, preload_receive_keywords, preload_receive_actors, comenzar_carga_finish,
    borrar_ultimo_command, handle_edited_caption_in_upload,
    checar_resolucion_command, check_resolution_handler
)

# Admin - Content Management
from handlers.admin.content_management import (
    eliminar_start, eliminar_receive_code, eliminar_receive_numero,
    addmedia_start, addmedia_receive_code, addmedia_receive_content, addmedia_finish,
    catalogo_addmedia_shortcut, edit_title_command, edit_language_start,
    edit_language_receive_code, edit_language_receive_new_language,
    keywords_start, keywords_receive_code, keywords_receive_input,
    delcontenido_command, vacios_command, fallidos_command, finalizar_command,
    finalizar_shortcut_callback, finalizar_text_shortcut,
    consultaseries_command, checar_command,
    ridioma_start, ridioma_receive_code, editar_caption_command,
    vistas_command, idiomas_command, catalogotxt_command, exportar_command,
    enviar_start, enviar_receive_id, enviar_receive_code,
    contenido_command, top_vistas_command,
    handle_enviar_opciones, handle_pelicula_update_notification, quick_action_add,
    actores_start, actores_receive_code, actores_receive_input, actores_shortcut 
)
from handlers.admin.audit_series import cmd_analizar_series 
from handlers.admin.actorificar import actorificar_command 

# Admin - User Management
from handlers.admin.users_management import (
    ban_permanente_command, unban_user_command, unban_user_callback,
    ban_user_callback, baneados_command, whitelist_command,
    buscar_usuario_command, historial_command, usuarios_command,
    listaadmins_command, del_admin_command, add_admin_start,
    add_admin_receive_id, add_admin_receive_name,
    bloqueados_command, busquedas_command,
    darvip_command, quitarvip_command, checkvip_command # FASE 7: Importación de comandos VIP
)

# Admin - System & Broadcast
from handlers.admin.system import (
    status_bot, pause_bot, resume_bot, pausar_envios_command,
    reanudar_envios_command, finalizarservicio_command, reactivarservicio_command,
    revisar_command, acortadores_command, estadisticas_command, set_contador_command,
    bienvenida_command, ver_bienvenida_command, ebienvenida_start, ebienvenida_receive,
    set_donation_message_command, donacion_command,
    epublicidad_start, epublicidad_receive_photos, epublicidad_photos_done, epublicidad_receive_text,
    limpiarpeticiones_command, verpeticiones_command, limitepeticiones_command,
    codigos_command, crearcodigo_command, borrarcodigo_command,
    liberar_command, bloquear_command,
    testboletin_command, testboletin_callback, omitir_command,
    setlimite_peli_command, setlimite_serie_command 
)
from handlers.admin.broadcast import (
    postear_command, postear_callback, tiktok_command,
    send_advertisement_to_channels
)

# Callbacks Antiguos
from handlers.callbacks.petitions import (
    peticion_accept_callback, reject_peticion_start, receive_rejection_reason,
    resend_content_callback, subscription_callback
)

# --- FASE 14, 15 y 16: NUEVOS CALLBACKS DEL CATÁLOGO INTERACTIVO ---
from handlers.callbacks.catalogo_callbacks import (
    cat_back_callback, cat_type_callback, cat_letter_callback,
    rnd_type_callback, ignore_callback, info_command,
    rnd_gen_callback, chap_page_callback, chap_preview_callback,
    season_page_callback, season_view_callback
)

# Jobs & Middlewares
from handlers.jobs.periodic_tasks import start_periodic_tasks # FASE 4: Importación centralizada
from middlewares.auth import admin_only, super_admin_only
from middlewares.anti_spam import AntiSpamMiddleware

# --- UTILS EXTRA ---
from handlers.groups import group_handler

logger = logging.getLogger(__name__)

# =========================================================================
# FASE 11: CONFIGURACIÓN INTELIGENTE DE COMANDOS EN TELEGRAM
# =========================================================================

async def setup_bot_commands(app: Application):
    """
    Configura el botón de 'Menú' en Telegram separando limpiamente lo que se ve
    en los grupos vs lo que se ve en el chat privado.
    """
    logger.info("🔧 Configurando menús de comandos inteligentes en Telegram...")
    
    # 1. COMANDOS EXCLUSIVOS PARA GRUPOS (Para no ensuciar el chat general)
    group_cmds = [
        BotCommand("tutorial", "Muestra las opciones de tutoriales"),
        BotCommand("tutorialandroid", "Muestra el tutorial para Android"),
        BotCommand("tutorialios", "Muestra el tutorial para iOS"),
        BotCommand("tutorialpc", "Muestra el tutorial para PC"),
    ]
    await app.bot.set_my_commands(group_cmds, scope=BotCommandScopeAllGroupChats())
    
    # 2. COMANDOS PARA CHATS PRIVADOS (Usuarios Normales)
    private_cmds = [
        BotCommand("start", "Inicia o reinicia el bot"),
        BotCommand("comandos", "⚙️ Ver todos los comandos disponibles"),
        BotCommand("catalogo", "📚 Explora nuestro catálogo de contenido"),
        BotCommand("random", "🎲 ¿No sabes qué ver? Elige algo al azar"),
        BotCommand("suscripcion", "💎 Revisa tu estado y beneficios VIP"),
        BotCommand("saldo", "💰 Consulta tus créditos disponibles"),
        BotCommand("canjear", "🎁 Canjea un código de recompensa"),
        BotCommand("reportar", "🚨 Reporta un problema con un contenido"),
        BotCommand("soporte", "👨‍💻 Habla con un agente de soporte"),
        BotCommand("cancelar_ticket", "❌ Cancelar mi ticket de soporte"),
        BotCommand("tutorial", "📱 Muestra las opciones de tutoriales"),
    ]
    await app.bot.set_my_commands(private_cmds, scope=BotCommandScopeAllPrivateChats())
    
    # 3. COMANDOS PARA ADMINISTRADORES (Se suman a los privados)
    admin_cmds = private_cmds + [
        BotCommand("addmedia", "➕ Añadir archivos a un contenido"),
        BotCommand("contenido", "📂 Ver archivos de un contenido"),
        BotCommand("eliminar", "🗑️ Eliminar archivos específicos"),
        BotCommand("editartitulo", "✏️ Editar título de un contenido"),
        BotCommand("editaridioma", "🗣 Editar idioma de un contenido"),
        BotCommand("keywords", "🔑 Editar palabras clave"),
        BotCommand("actores", "🎭 Editar actores manualmente"), 
        BotCommand("ridioma", "🌐 Detectar idioma de un texto"),
        BotCommand("vacios", "🪹 Ver contenidos sin archivos"),
        BotCommand("fallidos", "⚠️ Ver series mal formateadas"),
        BotCommand("checar", "🔍 Revisar series incompletas"),
        BotCommand("analizar", "📊 Auditar integridad de todas las series"),
        BotCommand("actorificar", "🎭 Extraer actores de BD con IA"), 
        BotCommand("finalizar", "✅ Marcar serie como finalizada"),
        BotCommand("consultaseries", "📺 Ver series en emisión"),
        BotCommand("vistas", "👁️ Reporte de vistas (Top 100)"),
        BotCommand("idiomas", "🗣 Reporte de idiomas"),
        BotCommand("catalogotxt", "📄 Descargar catálogo en TXT"),
        BotCommand("exportar", "📥 Exportar catálogo detallado en TXT"),
        BotCommand("enviar", "📤 Enviar contenido a un usuario"),
        BotCommand("baneados", "🚫 Ver lista de baneados"),
        BotCommand("bloqueados", "🛑 Ver usuarios bloqueados por bot"),
        BotCommand("listablanca", "💎 Ver usuarios VIP"),
        BotCommand("checkvip", "🔍 Revisar cuotas de un VIP"),
        BotCommand("buscar", "🔍 Buscar usuario por ID"),
        BotCommand("historial", "📜 Ver historial de un usuario"),
        BotCommand("usuarios", "👥 Ver total de usuarios"),
        BotCommand("busquedas", "🤖 Ver reporte de búsquedas IA"), 
        BotCommand("listaadmins", "🛡 Ver lista de admins"),
        BotCommand("deladmin", "❌ Eliminar a un administrador"),
        BotCommand("endsupport", "🔚 Finalizar chat de soporte con usuario"),
        BotCommand("setlimite_peli", "🔢 Establecer límite gratis de películas"), 
        BotCommand("setlimite_serie", "🔢 Establecer límite gratis de series"), 
    ]
    
    # 4. COMANDOS PARA SUPER ADMINISTRADORES (Absolutamente todo)
    super_admin_cmds = admin_cmds + [
        BotCommand("darvip", "💎 Dar VIP manualmente"),
        BotCommand("quitarvip", "🚫 Revocar VIP a usuario"),
        BotCommand("liberar", "🔓 Activar modo liberado (todos comparten)"),
        BotCommand("bloquear", "🔒 Desactivar modo liberado (solo VIPs)"),
        BotCommand("simularboletin", "📰 Probar o forzar boletín diario"),
        BotCommand("status", "📊 Ver estado general del sistema"),
        BotCommand("revisar", "📋 Generar reporte diario en TXT"),
        BotCommand("pause", "🔴 Pausar sistema de peticiones"),
        BotCommand("resume", "🟢 Reanudar sistema de peticiones"),
        BotCommand("pausar_envios", "🚧 Pausar envío de contenido"),
        BotCommand("reanudar_envios", "✅ Reanudar envío de contenido"),
        BotCommand("finalizarservicio", "⚫️ Detener servicio globalmente"),
        BotCommand("reactivarservicio", "🟢 Reactivar servicio globalmente"),
        BotCommand("limpiarpeticiones", "🧹 Borrar TODAS las peticiones"),
        BotCommand("verpeticiones", "👀 Ver peticiones en cola"),
        BotCommand("limitepeticiones", "🔢 Cambiar límite diario de peticiones"),
        BotCommand("acortadores", "🔗 Ver contador histórico de acortadores"),
        BotCommand("estadisticas", "📊 Ver métricas globales de negocio"),
        BotCommand("setcontador", "⚙️ Ajustar contador de acortadores"),
        BotCommand("epublicidad", "📢 Configurar anuncio/publicidad"),
        BotCommand("ebienvenida", "✏️ Editar mensaje de bienvenida"),
        BotCommand("delcontenido", "🧨 Borrar un contenido COMPLETAMENTE"),
        BotCommand("banperm", "🔨 Banear usuario PERMANENTEMENTE"),
        BotCommand("unban", "🕊 Desbanear a un usuario"),
        BotCommand("deladmin", "❌ Eliminar a un administrador"),
        BotCommand("addadmin", "✅ Añadir a un nuevo administrador"),
        BotCommand("postear", "♻️ Repostear catálogo masivamente"),
        BotCommand("tiktok", "📱 Notificar nuevo video de TikTok"),
        BotCommand("settutorialandroid", "⚙️ Configurar tutorial Android"),
        BotCommand("settutorialios", "⚙️ Configurar tutorial iOS"),
        BotCommand("settutorialpc", "⚙️ Configurar tutorial PC"),
    ]
    
    # 5. ASIGNACIÓN ESPECÍFICA A CADA ADMINISTRADOR
    admins = app.bot_data.get('admins', {})
    for user_id, data in admins.items():
        try:
            scope = BotCommandScopeChat(chat_id=int(user_id))
            role = data.get('role', 'operator')
            
            if role == 'super_admin':
                await app.bot.set_my_commands(super_admin_cmds, scope=scope)
            else:
                await app.bot.set_my_commands(admin_cmds, scope=scope)
                
            logger.info(f"Menú actualizado para admin {user_id} ({role}).")
            await asyncio.sleep(0.5) # Anti-flood pause
        except Exception as e:
            logger.warning(f"No se pudo establecer menú para {user_id}: {e}")

# --- HANDLERS ESPECÍFICOS DE GRUPO ---

async def handle_group_spam(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Maneja spam de enlaces en el grupo principal."""
    user = update.effective_user
    chat_id = update.effective_chat.id
    
    if chat_id != MAIN_CHANNEL_ID or is_admin(user.id, context) or user.is_bot:
        return

    msg = update.message
    if not msg or not msg.text: return

    # Si está baneado, borrar mensaje
    if await is_user_banned(user.id, context):
        try: await msg.delete()
        except: pass
        return

    # Verificar Spam de URLs prohibidas
    if AntiSpamMiddleware.contains_forbidden_link(msg.text):
        try: await msg.delete()
        except: pass
        
        current_spam, should_ban = await AntiSpamMiddleware.register_spam_violation(user.id, user.full_name)
        
        # Sincronizar memoria (opcional, ya que middleware lo maneja en BD)
        context.bot_data.setdefault('users', {}).setdefault(str(user.id), {})['suaurl_spam_count'] = current_spam

        if should_ban:
            # Banear
            tz = pytz.timezone(TIMEZONE_STR)
            now = datetime.datetime.now(tz)
            expire = now + datetime.timedelta(days=10)
            
            context.application.create_task(AdminRepository.ban_user(
                user.id, now, expire, "Spam en Grupo"
            ))
            context.bot_data.setdefault('banned_users', {})[user.id] = {
                'ban_time': now.isoformat(),
                'expires_at_str': format_datetime_in_spanish(expire)
            }
            
            try:
                await context.bot.restrict_chat_member(
                    chat_id, user.id, ChatPermissions(can_send_messages=False), until_date=expire
                )
                await context.bot.send_message(
                    chat_id, 
                    f"🚫 <b>{html.escape(user.full_name)} baneado temporalmente por spam.</b>",
                    parse_mode='HTML'
                )
                
                # --- LOG AL CANAL DE BANEOS ---
                if BANS_CHANNEL_ID != 0:
                    await context.bot.send_message(
                        chat_id=BANS_CHANNEL_ID,
                        text=f"🚫 <b>BAN AUTOMÁTICO (SPAM)</b>\n"
                             f"👤 <b>Usuario:</b> {html.escape(user.full_name)} (`{user.id}`)\n"
                             f"🔢 <b>Nivel:</b> 3/3 Advertencias\n"
                             f"🔗 <b>Intento:</b> {html.escape(msg.text)}",
                        parse_mode='HTML'
                    )

                await AntiSpamMiddleware.reset_spam_count(user.id, user.full_name)
            except Exception as e:
                logger.error(f"Error baneando en grupo: {e}")
        else:
            # Advertir
            await context.bot.send_message(
                SPAM_LOG_CHANNEL_ID,
                f"🟡 <b>Advertencia {current_spam}/3</b>\n👤 {html.escape(user.full_name)}\n🔗 {html.escape(msg.text)}",
                parse_mode='HTML'
            )
            await context.bot.send_message(
                chat_id,
                f"⚠️ <b>{html.escape(user.full_name)}</b>: Enlaces prohibidos. Advertencia {current_spam}/3.",
                parse_mode='HTML'
            )

async def welcome_new_members(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_service_active(context): return
    msg = context.bot_data.get('welcome_message', "")
    if not msg: return
    
    try: await update.message.delete() 
    except: pass
    
    for member in update.message.new_chat_members:
        if member.is_bot: continue
        txt = f"👋 ¡Hola {member.mention_html()}!\n\n{msg}"
        m = await context.bot.send_message(update.effective_chat.id, txt, parse_mode='HTML')
        # Borrar en 60s
        context.job_queue.run_once(lambda ctx: ctx.bot.delete_message(m.chat.id, m.message_id), 60)

async def greet_tertiary_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    pass # Gestionado por worker

# --- GESTIÓN DE ERRORES ---

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("Excepción:", exc_info=context.error)
    if isinstance(context.error, Forbidden): return # Bloqueado por usuario
    
    tb = "".join(traceback.format_exception(None, context.error, context.error.__traceback__))
    try:
        await context.bot.send_message(
            SUPER_ADMIN_ID, 
            f"🔥 <b>Error:</b>\n<pre>{html.escape(str(context.error))}</pre>", 
            parse_mode='HTML'
        )
        f = io.BytesIO(tb.encode('utf-8'))
        f.name = "traceback.txt"
        await context.bot.send_document(SUPER_ADMIN_ID, f)
    except: pass

# --- INICIALIZACIÓN ---

async def load_initial_data(app: Application):
    """Hidrata la memoria caché desde SQL."""
    logger.info("💧 Hidratando caché desde SQL...")
    
    app.bot_data['admins'] = await AdminRepository.get_all_admins()
    app.bot_data['banned_users'] = await AdminRepository.get_banned_users_for_init()
    app.bot_data['share_whitelist'] = await UserRepository.get_whitelist()
    app.bot_data['reward_codes'] = await AdminRepository.get_all_reward_codes()
    
    # Cargar Configuración Dinámica
    config = await AdminRepository.get_all_config()
    for k, v in config.items():
        app.bot_data[k] = v
        
    # Cargar Peticiones
    pending, mapping = await AdminRepository.get_pending_petitions_for_init()
    app.bot_data['pending_petitions'] = pending
    app.bot_data['petition_map'] = mapping
    
    # Cargar Contenido
    app.bot_data['content_db'] = await ContentRepository.get_all_content_for_init()
    
    # Inicializamos el diccionario vacío
    app.bot_data['users'] = {} 
    
    logger.info("✅ Caché hidratado (Usuarios bajo demanda).")

async def post_init(app: Application):
    await init_db_pool()
    await load_initial_data(app)
    
    # --- CONFIGURAR MENÚS ---
    await setup_bot_commands(app)
    
    # Delegamos todas las tareas periódicas a su respectivo archivo para mantener limpio el main
    start_periodic_tasks(app)
    
    logger.info("🚀 BOT INICIADO CORRECTAMENTE")

async def post_shutdown(app: Application):
    await close_db_pool()
    logger.info("🛑 Bot detenido.")

# --- MAIN ---

def main():
    # Filtros
    private = filters.ChatType.PRIVATE
    text_filter = filters.TEXT
    
    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .connect_timeout(120.0)
        .read_timeout(120.0)
        .write_timeout(120.0)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    
    app.add_error_handler(error_handler)

    # --- FASE 7: EVENTOS NATIVOS DE PAGOS (TELEGRAM STARS) ---
    app.add_handler(PreCheckoutQueryHandler(precheckout_callback))
    app.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, successful_payment_callback))

    # --- GRUPO -1: Sistema y Spam ---
    app.add_handler(MessageHandler(filters.Chat(MAIN_CHANNEL_ID) & ~filters.COMMAND & filters.Entity(MessageEntityType.URL), handle_group_spam), group=-1)
    app.add_handler(MessageHandler(private & filters.VIDEO, check_resolution_handler), group=-1)

    # --- GRUPO 0: Eventos ---
    app.add_handler(ChatMemberHandler(vip_group_join_handler, ChatMemberHandler.CHAT_MEMBER), group=0) # <--- AÑADIDO PARA VIP
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS & filters.Chat(MAIN_CHANNEL_ID), welcome_new_members), group=0)

    # --- GRUPO 1: Conversaciones (Prioridad Alta) ---
    convs = [
        ConversationHandler(
            entry_points=[CommandHandler('precarga', precarga_start, filters=private), 
                          MessageHandler(filters.PHOTO & private & filters.CaptionRegex(UPLOAD_TRIGGER_REGEX), start_upload)],
            states={
                AWAITING_KEYWORDS: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_keywords), CommandHandler('skip', receive_keywords)],
                AWAITING_ACTORS: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_actors), CommandHandler('skip', receive_actors)],
                AWAITING_CONTENT: [MessageHandler(filters.VIDEO | filters.PHOTO, receive_content), CommandHandler('fin', finish_upload), CommandHandler('borrarultimo', borrar_ultimo_command)],
                AWAITING_PRELOAD_CONTENT: [MessageHandler(filters.VIDEO | filters.PHOTO, handle_preload_item), CommandHandler('comenzarcarga', comenzar_carga_finish), CommandHandler('borrarultimo', borrar_ultimo_command)],
                AWAITING_PRELOAD_KEYWORDS: [MessageHandler(filters.TEXT & ~filters.COMMAND, preload_receive_keywords), CommandHandler('skip', preload_receive_keywords)],
                AWAITING_PRELOAD_ACTORS: [MessageHandler(filters.TEXT & ~filters.COMMAND, preload_receive_actors), CommandHandler('skip', preload_receive_actors)]
            },
            fallbacks=[CommandHandler('cancel', cancel_command)], name='upload'
        ),
        ConversationHandler(
            entry_points=[
                CommandHandler('addmedia', addmedia_start, filters=private), 
                MessageHandler(filters.Regex(r'^\/addmedia_(\w+)') & private, catalogo_addmedia_shortcut),
                CallbackQueryHandler(quick_action_add, pattern=r"^qa_add_")
            ],
            states={
                AWAITING_MEDIA_TO_ADD_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, addmedia_receive_code)],
                AWAITING_MEDIA_TO_ADD: [MessageHandler(filters.VIDEO | filters.PHOTO, addmedia_receive_content), CommandHandler('fin', addmedia_finish)]
            },
            fallbacks=[CommandHandler('cancel', cancel_command)], name='addmedia'
        ),
        ConversationHandler(
            entry_points=[CommandHandler('eliminar', eliminar_start, filters=private)],
            states={
                AWAITING_ELIMINAR_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, eliminar_receive_code)],
                AWAITING_ELIMINAR_NUMERO: [MessageHandler(filters.Regex(r'^\d+(-\d+)?$'), eliminar_receive_numero)],
            },
            fallbacks=[CommandHandler('cancel', cancel_command)], name='eliminar'
        ),
        ConversationHandler(
            entry_points=[CommandHandler('editartitulo', edit_title_command, filters=private)], 
            states={}, fallbacks=[] 
        ),
        ConversationHandler(
            entry_points=[CommandHandler('editaridioma', edit_language_start, filters=private)],
            states={
                AWAITING_EDIT_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, edit_language_receive_code)],
                AWAITING_NEW_LANGUAGE: [MessageHandler(filters.TEXT & ~filters.COMMAND, edit_language_receive_new_language)]
            },
            fallbacks=[CommandHandler('cancel', cancel_command)], name='lang'
        ),
        ConversationHandler(
            entry_points=[CommandHandler('keywords', keywords_start, filters=private)],
            states={
                AWAITING_KEYWORDS_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, keywords_receive_code)],
                AWAITING_KEYWORDS_INPUT: [MessageHandler(filters.TEXT & ~filters.COMMAND, keywords_receive_input)]
            },
            fallbacks=[CommandHandler('cancel', cancel_command)], name='kw'
        ),
        ConversationHandler(
            entry_points=[
                CommandHandler('actores', actores_start, filters=private),
                MessageHandler(filters.Regex(r'^\/actores_(\w+)') & private, actores_shortcut)
            ],
            states={
                40: [MessageHandler(filters.TEXT & ~filters.COMMAND, actores_receive_code)], # AWAITING_ACTORES_CODE
                41: [MessageHandler(filters.TEXT & ~filters.COMMAND, actores_receive_input)] # AWAITING_ACTORES_INPUT
            },
            fallbacks=[CommandHandler('cancel', cancel_command)], name='actores_manual'
        ),
        ConversationHandler(
            entry_points=[CommandHandler('epublicidad', epublicidad_start, filters=private)],
            states={
                AWAITING_AD_PHOTOS: [MessageHandler(filters.PHOTO, epublicidad_receive_photos), CommandHandler('listo', epublicidad_photos_done)],
                AWAITING_AD_TEXT: [MessageHandler(filters.TEXT & ~filters.COMMAND, epublicidad_receive_text)]
            },
            fallbacks=[CommandHandler('cancel', cancel_command)], name='ad'
        ),
        ConversationHandler(
            entry_points=[CommandHandler('ebienvenida', ebienvenida_start, filters=private)],
            states={AWAITING_WELCOME_MESSAGE: [MessageHandler(filters.TEXT & ~filters.COMMAND, ebienvenida_receive)]},
            fallbacks=[CommandHandler('cancel', cancel_command)], name='welcome'
        ),
        ConversationHandler(
            entry_points=[CommandHandler('addadmin', add_admin_start, filters=private)],
            states={
                AWAITING_ADMIN_ID: [MessageHandler(filters.Regex(r'^\d+$'), add_admin_receive_id)],
                AWAITING_ADMIN_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_admin_receive_name)]
            },
            fallbacks=[CommandHandler('cancel', cancel_command)], name='newadmin'
        ),
        ConversationHandler(
            entry_points=[CallbackQueryHandler(reject_peticion_start, pattern=r'^p_reject_')],
            states={AWAITING_REJECTION_REASON: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_rejection_reason)]},
            fallbacks=[CommandHandler('cancel', cancel_command)], name='reject'
        ),
        ConversationHandler(
            entry_points=[CommandHandler('ridioma', ridioma_start, filters=private)],
            states={AWAITING_RIDIOMA_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, ridioma_receive_code)]},
            fallbacks=[CommandHandler('cancel', cancel_command)], name='ridioma'
        ),
        ConversationHandler(
            entry_points=[CommandHandler('enviar', enviar_start, filters=private)],
            states={
                AWAITING_ENVIAR_ID: [MessageHandler(filters.Regex(r'^\d+$'), enviar_receive_id)],
                AWAITING_ENVIAR_CODE: [MessageHandler(filters.TEXT & ~filters.COMMAND, enviar_receive_code)]
            },
            fallbacks=[CommandHandler('cancel', cancel_command)], name='enviar'
        ),
        ConversationHandler(
            entry_points=[CommandHandler('settutorialandroid', lambda u,c: _tut_start(u,c,AWAITING_TUTORIAL_ANDROID), filters=private)],
            states={AWAITING_TUTORIAL_ANDROID: [MessageHandler(filters.VIDEO, lambda u,c: _tut_save(u,c,'android'))]},
            fallbacks=[CommandHandler('cancel', cancel_command)]
        ),
        ConversationHandler(
            entry_points=[CommandHandler('settutorialios', lambda u,c: _tut_start(u,c,AWAITING_TUTORIAL_IOS), filters=private)],
            states={AWAITING_TUTORIAL_IOS: [MessageHandler(filters.VIDEO, lambda u,c: _tut_save(u,c,'ios'))]},
            fallbacks=[CommandHandler('cancel', cancel_command)]
        ),
        ConversationHandler(
            entry_points=[CommandHandler('settutorialpc', lambda u,c: _tut_start(u,c,AWAITING_TUTORIAL_PC), filters=private)],
            states={AWAITING_TUTORIAL_PC: [MessageHandler(filters.VIDEO, lambda u,c: _tut_save(u,c,'pc'))]},
            fallbacks=[CommandHandler('cancel', cancel_command)]
        ),
    ]
    app.add_handlers(convs, group=1)

    async def _tut_start(u, c, state):
        if not is_super_admin(u.effective_user.id, c): return ConversationHandler.END
        await u.message.reply_text("Envía video.")
        return state
        
    async def _tut_save(u, c, key_suffix):
        vid = u.message.video.file_id
        c.bot_data[f'tutorial_video_id_{key_suffix}'] = vid
        await AdminRepository.save_config(f'tutorial_video_id_{key_suffix}', vid)
        await u.message.reply_text("Guardado.")
        return ConversationHandler.END

    # --- GRUPO 2: Comandos ---
    app.add_handler(CommandHandler("start", start_command), group=2)
    app.add_handler(CommandHandler("comandos", comandos_command, filters=private), group=2)
    app.add_handler(CommandHandler("reportar", reportar_command, filters=private), group=2)
    app.add_handler(CommandHandler("catalogo", catalogo_command, filters=private), group=2)
    app.add_handler(CommandHandler("random", random_command, filters=private), group=2)
    app.add_handler(CommandHandler("omitir", omitir_command, filters=private), group=2) 
    app.add_handler(CommandHandler("saldo", saldo_command, filters=private), group=2)
    app.add_handler(CommandHandler("canjear", canjear_command, filters=private), group=2)
    app.add_handler(CommandHandler("tutorial", tutorial_command), group=2)
    app.add_handler(CommandHandler("tutorialandroid", tutorialandroid_command), group=2)
    app.add_handler(CommandHandler("tutorialios", tutorialios_command), group=2)
    app.add_handler(CommandHandler("tutorialpc", tutorialpc_command), group=2)
    
    # FASE 7: Comandos VIP
    app.add_handler(CommandHandler("suscripcion", suscripcion_command, filters=private), group=2)
    app.add_handler(CommandHandler("darvip", darvip_command, filters=private), group=2)
    app.add_handler(CommandHandler("quitarvip", quitarvip_command, filters=private), group=2)
    app.add_handler(CommandHandler("checkvip", checkvip_command, filters=private), group=2)
    
    # Comando de escape del ticket
    app.add_handler(CommandHandler("cancelar_ticket", cancel_ticket_command, filters=private), group=2)
    
    # FASE 14: INTERCEPTOR DEL NUEVO MENÚ DE IDIOMAS
    app.add_handler(MessageHandler(filters.Regex(r'^/info_(\w+)'), info_command), group=2)
    
    # Comandos de Soporte
    app.add_handler(CommandHandler("soporte", soporte_command, filters=private), group=2)
    app.add_handler(CommandHandler("endsupport", end_support_command, filters=private), group=2)
    
    # Admin Comandos
    app.add_handler(CommandHandler("contenido", contenido_command, filters=private), group=2)
    app.add_handler(CommandHandler("delcontenido", delcontenido_command, filters=private), group=2)
    app.add_handler(CommandHandler("vacios", vacios_command, filters=private), group=2)
    app.add_handler(CommandHandler("fallidos", fallidos_command, filters=private), group=2)
    app.add_handler(CommandHandler("checar", checar_command, filters=private), group=2)
    app.add_handler(CommandHandler("analizar", cmd_analizar_series, filters=private), group=2) 
    app.add_handler(CommandHandler("actorificar", actorificar_command, filters=private), group=2)
    app.add_handler(CommandHandler("finalizar", finalizar_command, filters=private), group=2)
    app.add_handler(MessageHandler(filters.Regex(r'^/finalizar_(\w+)'), finalizar_text_shortcut), group=2) 
    app.add_handler(CommandHandler("consultaseries", consultaseries_command, filters=private), group=2)
    app.add_handler(CommandHandler("editartitulo", edit_title_command, filters=private), group=2)
    app.add_handler(CommandHandler("checarresolucion", checar_resolucion_command, filters=private), group=2)
    app.add_handler(CommandHandler("vistas", vistas_command, filters=private), group=2)
    app.add_handler(CommandHandler("idiomas", idiomas_command, filters=private), group=2)
    app.add_handler(CommandHandler("catalogotxt", catalogotxt_command, filters=private), group=2)
    app.add_handler(CommandHandler("exportar", exportar_command, filters=private), group=2)
    app.add_handler(MessageHandler(filters.Regex(r'^/ver_(\w+)'), handle_ver_command), group=2)

    app.add_handler(CommandHandler("banperm", ban_permanente_command, filters=private), group=2)
    app.add_handler(CommandHandler("unban", unban_user_command, filters=private), group=2)
    app.add_handler(CommandHandler("baneados", baneados_command, filters=private), group=2)
    app.add_handler(CommandHandler("bloqueados", bloqueados_command, filters=private), group=2)
    app.add_handler(CommandHandler("listablanca", whitelist_command, filters=private), group=2)
    app.add_handler(CommandHandler("buscar", buscar_usuario_command, filters=private), group=2)
    app.add_handler(CommandHandler("historial", historial_command, filters=private), group=2)
    app.add_handler(CommandHandler("usuarios", usuarios_command, filters=private), group=2)
    app.add_handler(CommandHandler("busquedas", busquedas_command, filters=private), group=2) 
    app.add_handler(CommandHandler("listaadmins", listaadmins_command, filters=private), group=2)
    app.add_handler(CommandHandler("deladmin", del_admin_command, filters=private), group=2)
    
    app.add_handler(CommandHandler("status", status_bot, filters=private), group=2)
    app.add_handler(CommandHandler("revisar", revisar_command, filters=private), group=2)
    app.add_handler(CommandHandler("pause", pause_bot, filters=private), group=2)
    app.add_handler(CommandHandler("resume", resume_bot, filters=private), group=2)
    app.add_handler(CommandHandler("pausar_envios", pausar_envios_command, filters=private), group=2)
    app.add_handler(CommandHandler("reanudar_envios", reanudar_envios_command, filters=private), group=2)
    app.add_handler(CommandHandler("finalizarservicio", finalizarservicio_command, filters=private), group=2)
    app.add_handler(CommandHandler("reactivarservicio", reactivarservicio_command, filters=private), group=2)
    app.add_handler(CommandHandler("limpiarpeticiones", limpiarpeticiones_command, filters=private), group=2)
    app.add_handler(CommandHandler("verpeticiones", verpeticiones_command, filters=private), group=2)
    app.add_handler(CommandHandler("limitepeticiones", limitepeticiones_command, filters=private), group=2)
    app.add_handler(CommandHandler("acortadores", acortadores_command, filters=private), group=2)
    app.add_handler(CommandHandler("estadisticas", estadisticas_command, filters=private), group=2)
    app.add_handler(CommandHandler("setcontador", set_contador_command, filters=private), group=2)
    app.add_handler(CommandHandler("bienvenida", bienvenida_command, filters=private), group=2)
    app.add_handler(CommandHandler("vbienvenida", ver_bienvenida_command, filters=private), group=2)
    app.add_handler(CommandHandler("donacion", donacion_command, filters=private), group=2)
    app.add_handler(CommandHandler("codigos", codigos_command, filters=private), group=2)
    app.add_handler(CommandHandler("crearcodigo", crearcodigo_command, filters=private), group=2)
    app.add_handler(CommandHandler("borrarcodigo", borrarcodigo_command, filters=private), group=2)
    app.add_handler(CommandHandler("liberar", liberar_command, filters=private), group=2)
    app.add_handler(CommandHandler("bloquear", bloquear_command, filters=private), group=2)
    app.add_handler(CommandHandler("simularboletin", testboletin_command, filters=private), group=2)
    
    app.add_handler(CommandHandler("postear", postear_command, filters=private), group=2)
    app.add_handler(CommandHandler("tiktok", tiktok_command, filters=private), group=2)
    
    app.add_handler(CommandHandler("setlimite_peli", setlimite_peli_command, filters=private), group=2)
    app.add_handler(CommandHandler("setlimite_serie", setlimite_serie_command, filters=private), group=2)

    # --- GRUPO 3: Comandos Reply ---
    app.add_handler(CommandHandler("editar", editar_caption_command, filters=filters.Chat(MAIN_CHANNEL_ID) & filters.REPLY), group=3)

    # --- GRUPO 4: Callbacks e Interceptores ---
    # ELIMINADO: CallbackQueryHandler(buy_vip_callback, pattern=r'^buy_vip_')
    app.add_handler(CallbackQueryHandler(handle_ai_boost_callback, pattern=r"^ai_boost_search$"), group=4)
    app.add_handler(CallbackQueryHandler(peticion_accept_callback, pattern=r'^p_accept_'), group=4)
    app.add_handler(CallbackQueryHandler(resend_content_callback, pattern=r'^resend_'), group=4)
    app.add_handler(CallbackQueryHandler(subscription_callback, pattern=r'^sub_'), group=4)
    app.add_handler(CallbackQueryHandler(ban_user_callback, pattern=r'^ban_'), group=4)
    app.add_handler(CallbackQueryHandler(unban_user_callback, pattern=r'^unban_'), group=4)
    app.add_handler(CallbackQueryHandler(postear_callback, pattern=r'^repost_'), group=4)
    app.add_handler(CallbackQueryHandler(finalizar_shortcut_callback, pattern=r'^/finalizar_'), group=4)
    app.add_handler(CallbackQueryHandler(language_selection_callback, pattern=r"^lang_proceed_"), group=4)
    app.add_handler(CallbackQueryHandler(season_selection_callback, pattern=r"^req_S_"), group=4) 
    app.add_handler(CallbackQueryHandler(unlock_forwarding_callback, pattern=r"^req_unlock_"), group=4) 
    app.add_handler(CallbackQueryHandler(continue_watching_callback, pattern=r"^cont_"), group=4) 
    app.add_handler(CallbackQueryHandler(request_update_callback, pattern=r"^req_upd_"), group=4) 
    
    app.add_handler(CallbackQueryHandler(rnd_gen_callback, pattern=r"^rnd_gen_"), group=4)
    app.add_handler(CallbackQueryHandler(chap_page_callback, pattern=r"^req_CP_"), group=4)
    app.add_handler(CallbackQueryHandler(chap_preview_callback, pattern=r"^req_C_(?!DELIV_)"), group=4) 
    app.add_handler(CallbackQueryHandler(chap_delivery_callback, pattern=r"^req_CDELIV_"), group=4) 
    
    app.add_handler(CallbackQueryHandler(season_page_callback, pattern=r"^req_SP_"), group=4)
    app.add_handler(CallbackQueryHandler(season_view_callback, pattern=r"^req_SVIEW_"), group=4)
    app.add_handler(CallbackQueryHandler(send_all_season_callback, pattern=r"^send_all_"), group=4)
    app.add_handler(CallbackQueryHandler(send_reset_season_callback, pattern=r"^send_reset_"), group=4)
    
    app.add_handler(CallbackQueryHandler(handle_enviar_opciones, pattern=r"^env_rest_"), group=4)
    app.add_handler(CallbackQueryHandler(handle_pelicula_update_notification, pattern=r"^upd_peli_"), group=4)
    app.add_handler(CallbackQueryHandler(contenido_command, pattern=r"^qa_view_"), group=4)
    app.add_handler(CallbackQueryHandler(delcontenido_command, pattern=r"^qa_del_"), group=4)

    app.add_handler(CallbackQueryHandler(testboletin_callback, pattern=r"^send_bulletin_"), group=4)

    app.add_handler(CallbackQueryHandler(support_accept_callback, pattern=r"^support_accept_"), group=4)
    app.add_handler(CallbackQueryHandler(premium_contact_callback, pattern=r"^buy_premium_req"), group=4)

    app.add_handler(CallbackQueryHandler(cat_back_callback, pattern=r"^cat_back$"), group=4)
    app.add_handler(CallbackQueryHandler(cat_type_callback, pattern=r"^cat_type_"), group=4)
    app.add_handler(CallbackQueryHandler(cat_letter_callback, pattern=r"^cat_let_"), group=4)
    app.add_handler(CallbackQueryHandler(rnd_type_callback, pattern=r"^rnd_type_"), group=4)
    app.add_handler(CallbackQueryHandler(ignore_callback, pattern=r"^ignore$"), group=4)

    async def global_edit_interceptor(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if update.edited_message:
            await handle_edited_caption_in_upload(update, context)
            
    app.add_handler(TypeHandler(Update, global_edit_interceptor), group=4)

    # --- GRUPO 5: ROUTER DE SOPORTE (ALTA PRIORIDAD) ---
    app.add_handler(MessageHandler(private & ~filters.COMMAND, support_message_router), group=5)

    # --- GRUPO 10: Fallback Privado ---
    app.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, handle_private_non_command), group=10)

    # --- LÓGICA DE GRUPOS (Handler externo) ---
    app.add_handler(MessageHandler(
        (filters.TEXT | filters.UpdateType.EDITED_MESSAGE) & filters.ChatType.GROUPS & ~filters.COMMAND, 
        group_handler.handle_group_messages
    ))

    app.run_polling()

if __name__ == "__main__":
    main()