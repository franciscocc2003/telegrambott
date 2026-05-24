import re
import io
import datetime
import asyncio
from typing import List, Tuple
from telegram import Update
from telegram.ext import ContextTypes
from telegram.error import RetryAfter

# Importamos tu método del repositorio, variables de entorno y validador de admins
from database.repositories.content_repo import ContentRepository
from handlers.user.start import is_admin
from config.settings import SPAM_LOG_CHANNEL_ID

# =====================================================================
# REGEX (Expresiones Regulares) PARA PARSEO INTELIGENTE
# =====================================================================

# Busca en el caption del póster principal: "(X temporada)", "(X temporadas)", "X Temporada(s)"
REGEX_POSTER_TEMPORADAS = re.compile(r'(?:[^\d]|^)(\d+)\s*temporada', re.IGNORECASE)

# Busca en el caption de una foto (póster de temporada): "Temporada X"
REGEX_TEMPORADA_ID = re.compile(r'Temporada\s+(\d+)', re.IGNORECASE)

# Busca en el caption de una foto (póster de temporada): "Capítulos: X" o "Episodios: X"
REGEX_CAPITULOS_PROMETIDOS = re.compile(r'(?:Capítulos|Episodios):\s*(\d+)', re.IGNORECASE)

# Busca en el caption de un video la nomenclatura: "S01E05", "s1e05", "S01 E05", "S1 E5"
REGEX_SXXEYY = re.compile(r'S(\d+)\s*E(\d+)', re.IGNORECASE)

# =====================================================================
# MOTOR LÓGICO DE AUDITORÍA Y RESOLUCIÓN
# =====================================================================

async def obtener_resolucion_video(context: ContextTypes.DEFAULT_TYPE, file_id: str) -> str:
    """
    Obtiene la resolución de un video enviándolo temporalmente a un canal de logs.
    """
    if not file_id:
        return "???"
        
    try:
        # Enviamos silenciosamente para extraer metadatos
        msg = await context.bot.send_video(
            chat_id=SPAM_LOG_CHANNEL_ID,
            video=file_id,
            disable_notification=True
        )
        altura = msg.video.height if msg.video else 0
        
        # Borramos el rastro inmediatamente
        try:
            await msg.delete()
        except:
            pass
            
        if altura >= 1080: return "1080p"
        elif altura >= 720: return "720p"
        elif altura >= 480: return "480p"
        elif altura > 0: return f"{altura}p"
        else: return "SD"
        
    except RetryAfter as e:
        # Si Telegram nos bloquea por spam, esperamos el tiempo que nos pida
        await asyncio.sleep(e.retry_after + 1)
        return await obtener_resolucion_video(context, file_id)
    except Exception:
        return "Error"


async def analizar_serie(serie: dict, context: ContextTypes.DEFAULT_TYPE, progreso: dict) -> Tuple[bool, List[str], List[str], bool]:
    """
    Analiza una serie. Devuelve:
    - bool: es_perfecta
    - list: errores
    - list: detalles de los archivos (con resoluciones)
    - bool: tiene_baja_calidad (< 1080p)
    """
    errores = []
    detalles_archivos = []
    tiene_baja_calidad = False
    
    # 1. Extraer temporadas prometidas en el póster principal
    match_poster = REGEX_POSTER_TEMPORADAS.search(serie['poster_caption'] or "")
    if not match_poster:
        errores.append("⚠️ Póster Principal: No se detectó la frase 'X temporadas' en el caption principal.")
        temporadas_prometidas = 0
    else:
        temporadas_prometidas = int(match_poster.group(1))

    # 2. Clasificar los archivos y leer calidades
    posters_temporada = []
    videos = [] 
    archivos_huerfanos = 0 

    for idx, archivo in enumerate(serie['files']):
        caption = archivo['caption'] or ""
        cap_limpio = caption.replace('\n', ' | ')
        tipo = archivo['type']
        tipo_str = tipo.upper()
        
        es_video_o_doc = tipo in ['video', 'document']
        calidad_str = ""
        
        # Procesamos metadatos de resolución si es un capítulo
        if es_video_o_doc and REGEX_SXXEYY.search(caption):
            file_id = archivo.get('file_id')
            db_quality = archivo.get('quality') # <--- INTELIGENCIA DE CACHÉ BD
            
            if db_quality and db_quality not in ["???", "Error"]:
                # Ya tenemos la calidad, nos ahorramos el chequeo
                calidad = db_quality
                calidad_str = f" ({calidad})"
            else:
                # No existe en la BD, la calculamos por la vía lenta
                if file_id:
                    calidad = await obtener_resolucion_video(context, file_id)
                    calidad_str = f" ({calidad})"
                    
                    # Lo guardamos en la base de datos para no tener que buscarlo de nuevo en el futuro
                    if calidad not in ["???", "Error"]:
                        await ContentRepository.update_file_quality(file_id, calidad)
                    
                    # PAUSA ANTI-FLOOD solo si hicimos petición a la API
                    await asyncio.sleep(2.5)

            # Clasificamos como baja calidad si no llega a 1080p
            # Corrección: Aseguramos que 4K (2160p) no sea marcado como baja calidad
            if calidad in ["720p", "480p", "SD", "Error", "???"] or (calidad.endswith("p") and calidad[:-1].isdigit() and int(calidad[:-1]) < 1080):
                tiene_baja_calidad = True

            # --- ACTUALIZADOR DE PROGRESO EN TIEMPO REAL ---
            progreso['actual'] += 1
            if progreso['actual'] - progreso['ultima_actualizacion'] >= 20 or progreso['actual'] == progreso['total']:
                progreso['ultima_actualizacion'] = progreso['actual']
                porcentaje = int((progreso['actual'] / max(1, progreso['total'])) * 100)
                try:
                    await progreso['msg'].edit_text(
                        f"⏳ <b>Auditoría en proceso...</b>\n\n"
                        f"<i>Analizando resolución de videos (Series y Películas)...</i>\n"
                        f"📊 <b>Progreso:</b> {progreso['actual']} de {progreso['total']} videos ({porcentaje}%).",
                        parse_mode="HTML"
                    )
                except Exception:
                    pass

            videos.append(caption)
            
        elif tipo == 'photo' and REGEX_TEMPORADA_ID.search(caption):
            posters_temporada.append(caption)
        elif es_video_o_doc:
            archivos_huerfanos += 1

        # Construimos la línea para el documento
        detalles_archivos.append(f"      {idx + 1}. [{tipo_str}]{calidad_str} {cap_limpio}")

    if archivos_huerfanos > 0:
        errores.append(f"⚠️ Archivos sin clasificar: Hay {archivos_huerfanos} archivos (video/doc) que no tienen nomenclatura SXXEYY.")

    # 3. Validar cantidad de pósters de temporada vs Temporadas prometidas
    temporadas_detectadas = []
    promesa_capitulos_por_temporada = {} 

    for poster_cap in posters_temporada:
        m_temp = REGEX_TEMPORADA_ID.search(poster_cap)
        if m_temp:
            t_id = int(m_temp.group(1))
            temporadas_detectadas.append(t_id)
            
            m_caps = REGEX_CAPITULOS_PROMETIDOS.search(poster_cap)
            if m_caps:
                promesa_capitulos_por_temporada[t_id] = int(m_caps.group(1))
            else:
                errores.append(f"⚠️ Temporada {t_id}: El póster no indica 'Capítulos: X'.")

    temporadas_detectadas.sort()
    temporadas_unicas = len(set(temporadas_detectadas))
    
    if temporadas_prometidas > 0:
        if temporadas_unicas < temporadas_prometidas:
            errores.append(f"❌ Faltan Temporadas: El póster dice {temporadas_prometidas}, pero solo hay pósters para {temporadas_unicas}.")
        elif temporadas_unicas > temporadas_prometidas:
            errores.append(f"❌ Sobran Temporadas: El póster dice {temporadas_prometidas}, pero se encontraron pósters de {temporadas_unicas}.")

    # 4. Validar videos reales (SXXEYY) vs lo que prometió el póster de esa temporada
    videos_por_temporada = {}
    for video_cap in videos:
        m_video = REGEX_SXXEYY.search(video_cap)
        if m_video:
            s_id = int(m_video.group(1))
            e_id = int(m_video.group(2))
            if s_id not in videos_por_temporada:
                videos_por_temporada[s_id] = []
            videos_por_temporada[s_id].append(e_id)

    for t_id in temporadas_detectadas:
        eps_encontrados = videos_por_temporada.get(t_id, [])
        eps_encontrados.sort()
        
        if not eps_encontrados:
            errores.append(f"❌ Temporada {t_id}: Vacía. No se encontró ningún archivo S{t_id:02d}E... asociado.")
            continue
            
        eps_unicos = len(set(eps_encontrados))
        promesa = promesa_capitulos_por_temporada.get(t_id, 0)
        
        if promesa > 0 and eps_unicos != promesa:
            errores.append(f"❌ Temporada {t_id}: Promete {promesa} capítulos, pero se encontraron {eps_unicos} archivos.")
        
        if len(eps_encontrados) != eps_unicos:
            repetidos = [x for i, x in enumerate(eps_encontrados) if x in eps_encontrados[:i]]
            errores.append(f"⚠️ Temporada {t_id}: Capítulos duplicados detectados (ej. Episodio {repetidos[0]}).")
            
        min_ep = min(eps_encontrados)
        max_ep = max(eps_encontrados)
        if (max_ep - min_ep + 1) != eps_unicos:
            esperados = set(range(min_ep, max_ep + 1))
            faltantes = esperados - set(eps_encontrados)
            faltantes_str = ", ".join([str(e) for e in faltantes])
            errores.append(f"❌ Temporada {t_id}: Falta el episodio (o episodios): {faltantes_str}.")

    es_perfecta = len(errores) == 0
    return es_perfecta, errores, detalles_archivos, tiene_baja_calidad


async def analizar_pelicula(pelicula: dict, context: ContextTypes.DEFAULT_TYPE, progreso: dict) -> Tuple[bool, List[str]]:
    """
    Analiza la calidad de los archivos de una película.
    Devuelve:
    - bool: tiene_baja_calidad (< 1080p)
    - list: detalles_archivos (con resoluciones)
    """
    es_baja_calidad = False
    detalles_archivos = []
    
    # Manejamos la compatibilidad de cómo viene estructurado el dict de la BD vs Memoria
    archivos = pelicula.get('content_files', []) or pelicula.get('files', [])
    
    for idx, archivo in enumerate(archivos):
        tipo = archivo.get('type', '')
        if tipo not in ['video', 'document']:
            continue
            
        caption = archivo.get('caption') or ""
        cap_limpio = caption.replace('\n', ' | ')
        file_id = archivo.get('file_id')
        db_quality = archivo.get('quality')
        
        calidad_str = ""
        if db_quality and db_quality not in ["???", "Error"]:
            calidad = db_quality
            calidad_str = f" ({calidad})"
        else:
            if file_id:
                calidad = await obtener_resolucion_video(context, file_id)
                calidad_str = f" ({calidad})"
                
                # Guardar en BD para no checar doble la próxima vez
                if calidad not in ["???", "Error"]:
                    await ContentRepository.update_file_quality(file_id, calidad)
                await asyncio.sleep(2.5) # Anti-flood
            else:
                calidad = "Error"
        
        # Filtro estricto: Baja calidad es menos de 1080p
        if calidad in ["720p", "480p", "SD", "Error", "???"] or (calidad.endswith("p") and calidad[:-1].isdigit() and int(calidad[:-1]) < 1080):
            es_baja_calidad = True
            
        detalles_archivos.append(f"      {idx + 1}. [VIDEO]{calidad_str} {cap_limpio}")
        
        # --- PROGRESO ---
        progreso['actual'] += 1
        if progreso['actual'] - progreso['ultima_actualizacion'] >= 20 or progreso['actual'] == progreso['total']:
            progreso['ultima_actualizacion'] = progreso['actual']
            porcentaje = int((progreso['actual'] / max(1, progreso['total'])) * 100)
            try:
                await progreso['msg'].edit_text(
                    f"⏳ <b>Auditoría en proceso...</b>\n\n"
                    f"<i>Analizando resolución de videos (Series y Películas)...</i>\n"
                    f"📊 <b>Progreso:</b> {progreso['actual']} de {progreso['total']} videos ({porcentaje}%).",
                    parse_mode="HTML"
                )
            except Exception:
                pass

    return es_baja_calidad, detalles_archivos

# =====================================================================
# TAREA EN SEGUNDO PLANO (BACKGROUND TASK)
# =====================================================================

async def _background_audit(chat_id: int, context: ContextTypes.DEFAULT_TYPE, msg_espera):
    """
    Ejecuta la auditoría pesada en segundo plano para no bloquear al usuario.
    """
    try:
        # 1. Obtener TODAS las series de la base de datos
        series = await ContentRepository.get_all_series_for_audit()
        
        # --- CORRECCIÓN CLAVE: Extraer TODAS las películas de la memoria RAM del bot CON SU CÓDIGO ---
        peliculas_items = [(code, data) for code, data in context.bot_data.get('content_db', {}).items() if data.get('type') == 'pelicula']
        
        if not series and not peliculas_items:
            await msg_espera.edit_text("❌ No se encontró contenido en la base de datos para analizar.")
            return

        # 2. Pre-calcular el total EXACTO de videos que se van a analizar
        total_videos_a_analizar = 0
        for serie in series:
            for f in serie.get('files', []):
                tipo = f.get('type')
                caption = f.get('caption') or ""
                # Si cumple las 3 reglas, es un video que evaluaremos
                if tipo in ['video', 'document'] and REGEX_SXXEYY.search(caption) and f.get('file_id'):
                    total_videos_a_analizar += 1
                    
        for code, peli in peliculas_items:
            archivos = peli.get('content_files', []) or peli.get('files', [])
            for f in archivos:
                if f.get('type') in ['video', 'document'] and f.get('file_id'):
                    total_videos_a_analizar += 1

        # Notificamos al usuario antes de empezar
        await msg_espera.edit_text(
            f"⏳ <b>Auditoría en proceso (Segundo plano)...</b>\n\n"
            f"<i>Se encontraron {len(series)} series y {len(peliculas_items)} películas.</i>\n"
            f"<i>Se analizarán un total de <b>{total_videos_a_analizar} videos</b>.</i>\n"
            f"<i>Comenzando auditoría...</i>",
            parse_mode="HTML"
        )

        # Diccionario de progreso mutable
        progreso = {
            'actual': 0,
            'total': total_videos_a_analizar,
            'msg': msg_espera,
            'ultima_actualizacion': 0
        }

        # 3. Inicializar listas de reporte
        perfectas = []
        con_errores = []
        baja_calidad_series = []
        baja_calidad_pelis = []
        
        # 4. Procesar Series
        for serie in series:
            es_perfecta, lista_errores, detalle_archivos, es_baja_calidad = await analizar_serie(serie, context, progreso)
            
            idioma = serie.get('language') or 'Sin Idioma'
            titulo = serie.get('title') or 'Sin Título'
            codigo = serie.get('code')
            
            encabezado = f"[{idioma}] {titulo} (Código: {codigo})"
            
            if not es_perfecta:
                bloque_error = f"{len(con_errores) + 1}. {encabezado}\n"
                for err in lista_errores:
                    bloque_error += f"   {err}\n"
                    
                bloque_error += "\n   📄 DETALLE DEL CONTENIDO ENCONTRADO:\n"
                poster_texto = (serie.get('poster_caption') or 'Sin texto').replace('\n', ' | ')
                bloque_error += f"      • PÓSTER PRINCIPAL: {poster_texto}\n"
                
                for linea in detalle_archivos:
                    bloque_error += linea + "\n"
                
                bloque_error += "\n" + ("-" * 60) + "\n"
                con_errores.append(bloque_error)
                
            elif es_baja_calidad:
                bloque_baja = f"{len(baja_calidad_series) + 1}. {encabezado}\n"
                bloque_baja += "\n   📄 DETALLE DE CALIDAD:\n"
                for linea in detalle_archivos:
                    bloque_baja += linea + "\n"
                bloque_baja += "\n" + ("-" * 60) + "\n"
                baja_calidad_series.append(bloque_baja)
                
            else:
                perfectas.append(encabezado)
                
        # 5. Procesar Películas
        for code, peli in peliculas_items:
            es_baja, detalle_archivos = await analizar_pelicula(peli, context, progreso)
            
            if es_baja:
                idioma = peli.get('language') or 'Sin Idioma'
                titulo = peli.get('title') or 'Sin Título'
                
                # --- AQUÍ YA TENEMOS EL CÓDIGO CORRECTO ---
                bloque_peli = f"[{idioma}] {titulo} (Código: {code})\n"
                bloque_peli += "   📄 DETALLE DE CALIDAD:\n"
                for linea in detalle_archivos:
                    bloque_peli += linea + "\n"
                bloque_peli += "\n" + ("-" * 60) + "\n"
                baja_calidad_pelis.append(bloque_peli)

        # 6. Generar el documento TXT en memoria
        ahora = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        reporte = io.StringIO()
        
        reporte.write("=================================================\n")
        reporte.write("📊 REPORTE DE AUDITORÍA TOTAL (SERIES Y PELÍCULAS)\n")
        reporte.write(f"📅 Fecha de generación: {ahora}\n")
        reporte.write(f"📈 Series Analizadas: {len(series)} | Películas Analizadas: {len(peliculas_items)}\n")
        reporte.write(f"📈 Total de Videos Analizados: {total_videos_a_analizar}\n")
        reporte.write("=================================================\n\n")
        
        reporte.write("🔴 SERIES CON ERRORES O INCONSISTENCIAS:\n")
        reporte.write("-------------------------------------------------\n")
        if not con_errores:
            reporte.write("¡Increíble! Ninguna serie tiene errores de estructura. 🎉\n")
        else:
            for err_str in con_errores:
                reporte.write(err_str + "\n")
                
        reporte.write("\n=================================================\n\n")
        
        reporte.write("🟠 SERIES COMPLETAS PERO EN BAJA CALIDAD (<1080p):\n")
        reporte.write("-------------------------------------------------\n")
        if not baja_calidad_series:
            reporte.write("Todas las series completas están en Full HD o superior.\n")
        else:
            for baja_str in baja_calidad_series:
                reporte.write(baja_str + "\n")
                
        reporte.write("\n=================================================\n\n")
        
        reporte.write("🎬 PELÍCULAS EN BAJA CALIDAD (<1080p):\n")
        reporte.write("-------------------------------------------------\n")
        if not baja_calidad_pelis:
            reporte.write("¡Excelente! Todas las películas están en Full HD o superior.\n")
        else:
            for p_str in baja_calidad_pelis:
                reporte.write(p_str + "\n")

        reporte.write("\n=================================================\n\n")
        
        reporte.write("🟢 SERIES COMPLETAS Y PERFECTAS (1080p+):\n")
        reporte.write("-------------------------------------------------\n")
        if not perfectas:
            reporte.write("No se encontraron series con formato perfecto.\n")
        else:
            for perf_str in perfectas:
                reporte.write(f"✓ {perf_str} - Todo OK\n")

        # 7. Convertir a archivo en memoria compatible con python-telegram-bot
        reporte_bytes = reporte.getvalue().encode('utf-8')
        archivo_io = io.BytesIO(reporte_bytes)
        archivo_io.name = f"Auditoria_Total_{datetime.datetime.now().strftime('%Y%m%d_%H%M')}.txt"
        
        # 8. Resumen en Telegram
        total_baja_calidad = len(baja_calidad_series) + len(baja_calidad_pelis)
        resumen_texto = (
            f"✅ <b>¡Auditoría Total Finalizada!</b>\n\n"
            f"<b>Series analizadas:</b> {len(series)}\n"
            f"<b>Películas analizadas:</b> {len(peliculas_items)}\n"
            f"<b>Videos escaneados:</b> {total_videos_a_analizar}\n\n"
            f"🟢 <b>Series Perfectas:</b> {len(perfectas)}\n"
            f"🔴 <b>Series con errores:</b> {len(con_errores)}\n"
            f"🟠 <b>Archivos en Baja Calidad:</b> {total_baja_calidad} <i>({len(baja_calidad_pelis)} Pelis, {len(baja_calidad_series)} Series)</i>\n\n"
            f"<i>El reporte detallado se adjunta en este mensaje.</i>"
        )
        
        await context.bot.send_document(
            chat_id=chat_id,
            document=archivo_io,
            caption=resumen_texto,
            parse_mode="HTML"
        )
        
        # Borrar el mensaje de "espere"
        await msg_espera.delete()
    except Exception as e:
        await context.bot.send_message(chat_id, f"❌ Ocurrió un error en la auditoría: {e}")

# =====================================================================
# HANDLER DEL COMANDO /analizar
# =====================================================================

async def cmd_analizar_series(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Inicia la auditoría enviando el proceso a un Task en segundo plano.
    """
    user_id = update.effective_user.id
    if not is_admin(user_id, context):
        return

    msg_espera = await update.message.reply_text(
        "⏳ <b>Iniciando auditoría...</b>\n\n<i>Obteniendo series y películas de la base de datos...</i>\n"
        "<i>(Esta tarea se ejecutará en segundo plano, puedes seguir usando el bot libremente)</i>", 
        parse_mode="HTML"
    )
    
    # Desvinculamos el trabajo pesado del handler principal creando una Tarea (Task)
    context.application.create_task(
        _background_audit(update.effective_chat.id, context, msg_espera)
    )