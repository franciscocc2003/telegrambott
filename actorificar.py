import asyncio
import logging
import re
from telegram import Update
from telegram.ext import ContextTypes
from database.repositories.content_repo import ContentRepository
from services.ai_service import AIService
from config.settings import AI_API_KEYS

logger = logging.getLogger(__name__)

def _get_grouping_key(title: str, caption: str, c_type: str) -> str:
    """
    Genera una clave única basada en el título, el año y el tipo (pelicula/serie) 
    para agrupar inteligentemente diferentes idiomas y calidades de la misma obra.
    """
    title_clean = title.strip().lower()
    
    # Extraer año
    year_match = re.search(r'📅 Año:\s*(\d{4})', caption, re.IGNORECASE)
    year = year_match.group(1) if year_match else "0000"
    
    # Asegurar el tipo (Fallback al caption si no viene de la DB)
    if not c_type:
        if re.search(r'(?i)#pelicula', caption):
            c_type = "pelicula"
        elif re.search(r'(?i)#serie', caption):
            c_type = "serie"
        else:
            c_type = "desconocido"
            
    tipo = c_type.strip().lower()
    
    return f"{title_clean}_{year}_{tipo}"

async def actorificar_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Comando para Administradores que extrae los actores de la BD usando IA."""
    user = update.effective_user
    
    # Verifica que sea Admin
    if user.id not in context.bot_data.get('admins', {}):
        return

    # Verificar si el usuario pasó un código específico (ej: /actorificar 31fd12226f)
    specific_code = context.args[0].strip() if context.args else None

    if specific_code:
        msg_text = f"🚀 <b>Actorificación Individual</b>\nIniciando extracción para el código <code>{specific_code}</code> y todas sus variantes de idioma...\n<i>La IA de los usuarios se ha pausado temporalmente.</i>"
    else:
        msg_text = "🚀 <b>Actorificación Masiva</b>\nIniciando extracción de actores en toda la base de datos...\n<i>La IA de los usuarios entrará en MANTENIMIENTO durante este proceso.</i>"
    
    # Guardamos el mensaje que enviamos para poder editarlo después y mostrar el progreso
    status_msg = await update.message.reply_html(msg_text)
    
    # Lo lanzamos en segundo plano para no bloquear el bot, pasándole el status_msg
    context.application.create_task(_run_actorificar_task(context, user.id, specific_code, status_msg))


async def _run_actorificar_task(context: ContextTypes.DEFAULT_TYPE, admin_id: int, specific_code: str = None, status_msg = None):
    """Tarea en segundo plano que recorre la DB, agrupa por título/año/tipo y llama a la IA."""
    
    # 🔒 ACTIVAR MODO MANTENIMIENTO PARA LA IA DE LOS USUARIOS
    context.bot_data['ai_maintenance_mode'] = True
    failed_codes = [] # <- AQUÍ GUARDAREMOS LOS CÓDIGOS FALLIDOS
    
    try:
        content_db = context.bot_data.get('content_db', {})
        unique_groups = {}
        
        if specific_code:
            if specific_code not in content_db:
                try:
                    if status_msg:
                        await status_msg.edit_text(f"❌ <b>Error:</b> Código <code>{specific_code}</code> no encontrado en la base de datos.", parse_mode='HTML')
                except: pass
                return
                
            target_data = content_db[specific_code]
            target_title = target_data.get('title', '').strip()
            target_type_str = target_data.get('type', 'pelicula')
            target_key = _get_grouping_key(target_title, target_data.get('poster_caption', ''), target_type_str)
            
            unique_groups[target_key] = {
                'title': target_title,
                'caption': target_data.get('poster_caption', ''),
                'type': target_type_str,
                'codes': []
            }
            
            for code, data in content_db.items():
                title = data.get('title', '').strip()
                if _get_grouping_key(title, data.get('poster_caption', ''), data.get('type', '')) == target_key:
                    unique_groups[target_key]['codes'].append(code)
        else:
            for code, data in content_db.items():
                title = data.get('title', '').strip()
                if title and not data.get('actors', []):
                    group_key = _get_grouping_key(title, data.get('poster_caption', ''), data.get('type', ''))
                    if group_key not in unique_groups:
                        unique_groups[group_key] = {
                            'title': title,
                            'caption': data.get('poster_caption', ''),
                            'type': data.get('type', 'pelicula'),
                            'codes': []
                        }
                    unique_groups[group_key]['codes'].append(code)
                
        total = len(unique_groups)
        if total == 0:
            try:
                if status_msg:
                    await status_msg.edit_text("✅ <b>Proceso Terminado:</b> Todos los contenidos escaneados ya tienen actores registrados.", parse_mode='HTML')
            except: pass
            return

        procesados = 0
        errores = 0
        actual = 0
        actores = []
        
        for group_key, info in unique_groups.items():
            actual += 1
            title = info['title']
            caption = info['caption']
            codes = info['codes']
            
            actores = await AIService.extract_actors_from_text(title, caption)
            
            if isinstance(actores, dict) and actores.get("error") == "keys_exhausted":
                msg_pausa = (
                    f"⏸ <b>PROCESO PAUSADO (Saturación de API Keys)</b>\n\n"
                    f"Google ha limitado temporalmente las peticiones gratuitas.\n"
                    f"✅ <b>Títulos actualizados:</b> {procesados}\n"
                    f"⏳ <b>Restantes en cola:</b> {total - actual + 1}\n\n"
                    f"<i>Vuelve a ejecutar <code>/actorificar</code> en 1 o 2 horas y el bot retomará automáticamente desde donde se quedó.</i>"
                )
                try:
                    if status_msg:
                        await status_msg.edit_text(msg_pausa, parse_mode='HTML')
                except: pass
                
                # Reportar códigos fallidos incluso si se pausa a la mitad
                await _send_failed_codes_report(context.bot, admin_id, failed_codes)
                return

            if isinstance(actores, list) and actores:
                for code in codes:
                    content_db[code]['actors'] = actores
                    await ContentRepository.update_content_metadata(code, content_db[code])
                procesados += 1
            else:
                errores += 1
                # Si falla, agregamos todos los códigos de este grupo a la lista de fallos
                failed_codes.extend(codes)
                
            if status_msg and (actual % 5 == 0 or actual == total):
                porcentaje = int((actual / total) * 100)
                filled = int(porcentaje / 10)
                barra = "🟩" * filled + "⬜" * (10 - filled)
                
                key_idx = AIService._current_key_idx + 1
                total_keys = len(AI_API_KEYS)
                
                try:
                    await status_msg.edit_text(
                        f"⏳ <b>Actorificación en proceso...</b>\n\n"
                        f"{barra} <b>{porcentaje}%</b>\n\n"
                        f"📊 <b>Analizados:</b> {actual} de {total}\n"
                        f"✅ <b>Éxitos:</b> {procesados}\n"
                        f"⚠️ <b>Sin actores:</b> {errores}\n"
                        f"🔑 <b>Key activa:</b> {key_idx} de {total_keys}\n\n"
                        f"<i>La IA de usuarios está en mantenimiento. Por favor espera...</i>",
                        parse_mode='HTML'
                    )
                except Exception:
                    pass

            await asyncio.sleep(2.5)

        if specific_code:
            target_key = list(unique_groups.keys())[0]
            num_updated = len(unique_groups[target_key]['codes'])
            target_type = unique_groups[target_key].get('type', 'pelicula')
            
            if target_type == 'pelicula':
                texto_tipo = "1 película" if num_updated == 1 else f"{num_updated} películas"
            else:
                texto_tipo = "1 serie" if num_updated == 1 else f"{num_updated} series"

            actores_str = ", ".join(actores) if (isinstance(actores, list) and actores) else "⚠️ Ninguno detectado"
            
            msg = (
                f"✅ <b>Actorificación Individual Completada</b> 🎬\n\n"
                f"<b>Título:</b> {unique_groups[target_key]['title']}\n"
                f"✅ Se añadió a {texto_tipo}.\n"
                f"<b>Actores extraídos:</b> {actores_str}"
            )
        else:
            msg = (
                f"✅ <b>Actorificación Global Completada</b> 🎬\n\n"
                f"📊 Grupos únicos escaneados: {total}\n"
                f"🎭 Grupos actualizados con actores: {procesados}\n"
                f"⚠️ Grupos sin actores detectados: {errores}"
            )
            
        try:
            if status_msg:
                await status_msg.edit_text(msg, parse_mode='HTML')
        except: pass
        
        # --- ENVÍO FINAL DE CÓDIGOS FALLIDOS ---
        await _send_failed_codes_report(context.bot, admin_id, failed_codes)
        
    finally:
        # 🔓 DESACTIVAR MODO MANTENIMIENTO PASE LO QUE PASE
        context.bot_data['ai_maintenance_mode'] = False
        logger.info("Modo mantenimiento IA desactivado tras finalizar actorificar.")

async def _send_failed_codes_report(bot, admin_id: int, failed_codes: list):
    """Envía la lista de códigos fallidos en trozos con atajos para edición rápida."""
    if not failed_codes:
        return
        
    try:
        report_chunks = []
        current_chunk = "⚠️ <b>Lista de códigos sin actores (Toca para editar):</b>\n\n"
        
        for code in failed_codes:
            # Se ha modificado para incluir el comando rápido para editar manualmente
            line = f"<code>{code}</code> ➡️ /actores_{code}\n"
            
            if len(current_chunk) + len(line) > 4000:
                report_chunks.append(current_chunk)
                current_chunk = line
            else:
                current_chunk += line
                
        if current_chunk:
            report_chunks.append(current_chunk)
            
        for chunk in report_chunks:
            await bot.send_message(admin_id, chunk, parse_mode='HTML')
            await asyncio.sleep(0.5)
            
    except Exception as e:
        logger.error(f"Error enviando reporte de códigos fallidos de actores: {e}")