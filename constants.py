import re
import pytz
import datetime

# --- CONFIGURACIÓN REGIONAL ---
MEXICO_TZ = pytz.timezone('America/Mexico_City')

# --- LÍMITES Y CONFIGURACIÓN DE NEGOCIO ---
USER_HISTORY_LIMIT = 2500
DEFAULT_DAILY_PETITION_LIMIT = 3
DEFAULT_TOTAL_SHORTENER_VIEWS = 35

# --- KEYS DE BASE DE DATOS (CONFIG_STORAGE) ---
KEY_PETITIONS_PAUSED = "petitions_paused"

# --- MENSAJES DE SISTEMA Y PAUSA ---
SYSTEM_PAUSED_MESSAGE = (
    "🛑 <b>SISTEMA DE PETICIONES EN PAUSA</b> 🛑\n\n"
    "😴 <b>Modo fin de semana activado</b>\n"
    "Durante el fin de semana el sistema de peticiones se encuentra pausado, "
    "por lo que el grupo permanece cerrado hasta el lunes.\n\n"
    "🚫 <b>No se están aceptando peticiones</b>\n"
    "Actualmente no es posible realizar nuevas peticiones, ya que el sistema se encuentra en descanso.\n\n"
    "📅 <b>Reanudamos el lunes</b>\n"
    "Las peticiones volverán a habilitarse el lunes a primera hora, cuando el sistema se reactive con normalidad.\n\n"
    "🎬 <i>El contenido pendiente y los estrenos programados se subirán de forma normal durante el fin de semana.</i>"
)

SYSTEM_RESUMED_MESSAGE = (
    "🟢 <b>SISTEMA DE PETICIONES REANUDADO</b> 🟢\n\n"
    "¡Hola a todos! El equipo de administración está de vuelta.\n\n"
    "⚡️ <b>Procesando Cola:</b>\n"
    "Todas las peticiones enviadas durante el fin de semana están siendo revisadas en este momento.\n\n"
    "🚀 <b>Peticiones Abiertas:</b>\n"
    "Ya puedes solicitar contenido normalmente. ¡Gracias por la espera!"
)

PETITION_QUEUED_RESPONSE = (
    "😴 <b>Sistema en Pausa (Fin de Semana)</b>\n\n"
    "Hemos recibido tu petición: <b>{title}</b>.\n"
    "✅ Ha sido guardada en la cola de espera.\n"
    "🔜 Será enviada a los administradores automáticamente el <b>lunes</b> cuando reanudemos operaciones."
)

PETITION_PROCESSED_NOTIFICATION = (
    "✅ <b>Petición Procesada</b>\n\n"
    "Tu petición de <b>{title}</b> (realizada durante el fin de semana) ha sido enviada a los administradores para su revisión."
)

# --- FECHAS DE CIERRE DE SERVICIO ---
SHUTDOWN_DATETIME = MEXICO_TZ.localize(datetime.datetime(2027, 1, 1, 0, 0, 0))
SHUTDOWN_MESSAGE = (
    "<b>⚫️ SERVICIO FINALIZADO ⚫️</b>\n\n"
    "El bot de <b>FC Pelis Latam</b> y todo el servicio se han desactivado permanentemente.\n\n"
    "Agradecemos a todos los que formaron parte de esta comunidad. Ha sido un placer compartir miles de horas de entretenimiento.\n\n"
    "<b>Hasta siempre.</b>"
)

# --- EXPRESIONES REGULARES (REGEX) ---
PETITION_REGEX = re.compile(r'#\s*(petición|peticion|p3t1c10n|pet1ci0n)', re.IGNORECASE)
UPLOAD_TRIGGER_REGEX = re.compile(r'#pelicula|#serie', re.IGNORECASE)
LINK_REGEX = re.compile(r'(https?://[^\s]+|www\.[^\s]+)', re.IGNORECASE)
RESOLUTION_LINE_REGEX = re.compile(r'Resolución:\s*(.*)', re.IGNORECASE | re.MULTILINE)
CAPTION_MENTION_REGEX = re.compile(r'Ver mas capítulos en:\s*@\w+|@\w+', re.IGNORECASE)
OLD_SIGNATURE_REGEX = re.compile(r"Comparte el canal con tus amigos.*", flags=re.IGNORECASE | re.DOTALL)
LANGUAGE_REGEX = re.compile(r'Idioma:\s*(.*)', re.IGNORECASE | re.MULTILINE)
TITLE_REGEX = re.compile(r'[🎬»]\s*(.*?)(?:\n|📅)')

# --- ESTADOS DE CONVERSACIÓN (ConversationHandler) ---
(
    AWAITING_CONTENT,
    AWAITING_REJECTION_REASON,
    AWAITING_ADMIN_ID,
    AWAITING_ADMIN_NAME,
    AWAITING_MEDIA_TO_ADD_CODE,
    AWAITING_MEDIA_TO_ADD,
    AWAITING_WELCOME_MESSAGE,
    AWAITING_EMOJI,
    AWAITING_PRELOAD_CONTENT,
    AWAITING_ELIMINAR_CODE,
    AWAITING_ELIMINAR_NUMERO,
    AWAITING_EDIT_CODE,
    AWAITING_NEW_LANGUAGE,
    AWAITING_KEYWORDS,
    AWAITING_KEYWORDS_CODE,
    AWAITING_KEYWORDS_INPUT,
    AWAITING_ENVIAR_ID,
    AWAITING_ENVIAR_CODE,
    AWAITING_PRELOAD_KEYWORDS,
    AWAITING_TUTORIAL_ANDROID,
    AWAITING_TUTORIAL_IOS,
    AWAITING_TUTORIAL_PC,
    AWAITING_RIDIOMA_CODE,
    AWAITING_AD_PHOTOS,
    AWAITING_AD_TEXT,
    AWAITING_ACTORS,           
    AWAITING_PRELOAD_ACTORS    
) = range(27)                  

# --- CONSTANTES DE COMANDOS ---
# Listas de comandos para la ayuda
USER_COMMANDS_DICT = {
    "/reportar": "Reporta un problema con el último contenido recibido.",
    "/catalogo": "Muestra todo el contenido disponible.",
    "/tutorial": "Muestra las opciones de tutoriales.",
    "/tutorialandroid": "Muestra el tutorial para Android.",
    "/tutorialios": "Muestra el tutorial para iOS.",
    "/tutorialpc": "Muestra el tutorial para PC.",
    "/canjear": "Canjea un código de recompensa de TikTok.",
    "/saldo": "Muestra tus créditos de recompensa."
}

ADMIN_COMMANDS_DICT = {
    "/contenido": "Muestra resumen de archivos de un contenido.",
    "/eliminar": "Elimina un archivo específico de un contenido.",
    "/delcontenido": "Elimina un contenido de la base de datos.",
    "/bloqueados": "Muestra usuarios que bloquearon el bot.",
    "/bienvenida": "Envía el mensaje de bienvenida.",
    "/vbienvenida": "Muestra el mensaje de bienvenida.",
    "/catalogo": "Muestra el catálogo de contenido.",
    "/vistas": "Genera un reporte de vistas alfabético.",
    "/status": "Muestra el estado del bot.",
    "/comandos": "Muestra esta lista.",
    "/listaadmins": "Muestra la lista de admins.",
    "/addmedia": "Añade archivos a contenido.",
    "/editartitulo": "Edita el título de un contenido.",
    "/editaridioma": "Edita el idioma de un contenido.",
    "/keywords": "Añade o edita palabras clave de un contenido.",
    "/actores": "Edita los actores de un contenido manualmente.", # <--- AÑADIDO
    "/actorificar": "Extrae actores de la BD usando Inteligencia Artificial.", 
    "/idiomas": "Muestra el idioma de todo el contenido.",
    "/checarresolucion": "Activa/desactiva el modo de revisión de resolución.",
    "/vacios": "Muestra contenido sin archivos multimedia.",
    "/catalogotxt": "Genera el catálogo en un archivo .txt.",
    "/enviar": "Envía contenido manualmente a un usuario.",
    "/consultaseries": "Muestra las series en emisión.",
    "/finalizar": "Finaliza una serie.",
    "/ridioma": "Revisa el idioma de un contenido por código.",
    "/epublicidad": "Establece el mensaje de publicidad.",
    "/crearcodigo": "Crea un código de recompensa.",
    "/codigos": "Muestra los códigos de recompensa activos.",
    "/borrarcodigo": "Elimina un código de recompensa.",
    "/tiktok": "Publica un anuncio de un nuevo video de TikTok."
}

SUPER_ADMIN_COMMANDS_DICT = ADMIN_COMMANDS_DICT | {
    "/revisar": "Muestra el reporte de actividad del día actual.",
    "/buscar": "Obtiene un reporte completo de un usuario.",
    "/precarga": "Inicia el modo de carga por lotes.",
    "/postear": "Publicar TODO el contenido en canal terciario.",
    "/comenzarcarga": "Procesa la cola de precarga.",
    "/historial": "Muestra el historial de contenido de un usuario.",
    "/ebienvenida": "Edita el mensaje de bienvenida.",
    "/donacion": "Establece el mensaje de donación.",
    "/pause": "Pausa el sistema de peticiones.",
    "/resume": "Reanuda el sistema de peticiones.",
    "/pausar_envios": "Pausa el envío de contenido a usuarios.",
    "/reanudar_envios": "Reanuda el envío de contenido a usuarios.",
    "/addadmin": "Añade un nuevo admin.",
    "/deladmin": "Elimina un admin.",
    "/usuarios": "Obtiene la lista de usuarios.",
    "/limpiarpeticiones": "Borra todas las peticiones pendientes y notifica.",
    "/verpeticiones": "Lista todas las peticiones pendientes.",
    "/topvistas": "Genera un reporte de vistas por popularidad.",
    "/listablanca": "Gestiona la lista blanca de donadores (con caducidad).",
    "/unban": "Levanta el baneo a un usuario.",
    "/banperm": "Banea a un usuario permanentemente.",
    "/baneados": "Muestra la lista de usuarios baneados.",
    "/finalizarservicio": "Detiene el bot para todos los usuarios.",
    "/reactivarservicio": "Reanuda el servicio del bot.",
    "/settutorialandroid": "Establece el video tutorial para Android.",
    "/settutorialios": "Establece el video tutorial para iOS.",
    "/settutorialpc": "Establece el video tutorial para PC.",
    "/limitepeticiones": "Establece el límite de peticiones diarias.",
    "/acortadores": "Muestra el total de acortadores abiertos.",
    "/setcontador": "Establece el contador de acortadores.",
    "/subir_todo_a_sql": "Migra todos los datos del pickle a la BD SQL."
}

# --- DICCIONARIO DE MESES ---
MONTHS_TRANSLATION = {
    "January": "enero", "February": "febrero", "March": "marzo", "April": "abril",
    "May": "mayo", "June": "junio", "July": "julio", "August": "agosto",
    "September": "septiembre", "October": "octubre", "November": "noviembre", "December": "diciembre",
    "Jan": "ene", "Feb": "feb", "Mar": "mar", "Apr": "abr",
    "Jun": "jun", "Jul": "jul", "Aug": "ago", "Sep": "sep", "Oct": "oct",
    "Nov": "nov", "Dec": "dic"
}

# --- MENSAJES DE NOTIFICACIÓN ---
MSG_VIP_EXPIRED = (
    "⚡️ <b>Tus beneficios VIP expiraron</b> ⚡️\n\n"
    "Perdiste acceso para guardar y compartir contenido.\n\n"
    "Recupera tu poder con una nueva donación.\n"
    "🔥 <b>Donación: $50 MXN al mes</b>\n\n"
    "🇲🇽 <b>MÉXICO (Transferencia):</b>\n"
    "Destinatario: Fc Pelis Latam\n"
    "Banco: Arcus\n"
    "CLABE: <code>706180488802309033</code>\n"
    "Concepto: Tu @ de Telegram\n\n"
    "🌎 <b>RESTO DEL MUNDO:</b>\n"
    "PayPal: https://www.paypal.me/FcPelis\n\n"
    "<i>Envía tu comprobante a @fcpelis_latam para reactivar tu acceso VIP.</i>"
)