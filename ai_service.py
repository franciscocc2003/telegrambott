import json
import logging
import datetime
import pytz
import asyncio
import httpx  
from config.settings import AI_API_KEYS, TIMEZONE_STR

logger = logging.getLogger(__name__)

class AIService:
    MODEL_CHAIN = [
        "gemini-3.1-flash-lite-preview",  
        "gemini-2.5-flash",               
        "gemini-2.5-flash-lite"           
    ]

    _current_key_idx = 0
    _key_lock = asyncio.Lock()

    @classmethod
    async def _rotate_key(cls):
        async with cls._key_lock:
            if not AI_API_KEYS:
                return None
            cls._current_key_idx = (cls._current_key_idx + 1) % len(AI_API_KEYS)
            return AI_API_KEYS[cls._current_key_idx]

    # ====================================================================
    # CEREBRO 1: BUSCADOR, SOPORTE Y RECOMENDACIONES 
    # ====================================================================
    @classmethod
    async def extract_search_intent(cls, user_text: str, chat_history: list = None) -> dict:
        """Motor principal. Ahora entiende Actores, Años y Títulos de 1 letra."""
        if not AI_API_KEYS:
            return {"error": True, "critical_key_failure": True, "fallback": True, "model_used": "None/No-Key"}

        mexico_tz = pytz.timezone(TIMEZONE_STR)
        now = datetime.datetime.now(mexico_tz)
        hora_actual_str = now.strftime("%I:%M %p")
        en_horario = 10 <= now.hour < 22
        estado_soporte = "ABIERTO" if en_horario else "CERRADO (Fuera de horario)"

        history_str = "Sin historial previo."
        if chat_history:
            lines = [f"{'Usuario' if msg.get('role') == 'user' else 'Bot'}: {msg.get('content')}" for msg in chat_history]
            history_str = "\n".join(lines)

        prompt = f"""
        Eres la Inteligencia Artificial de "FC Pelis". Eres un Asistente Experto en Cine.
        
        DATOS EN TIEMPO REAL:
        - Hora actual: {hora_actual_str}
        - Soporte humano: {estado_soporte}

        HISTORIAL DE CONVERSACIÓN:
        {history_str}
        
        REGLAS VITALES Y CLASIFICACIÓN:
        
        A) TIPO "busqueda":
           - ⚠️ REGLA DE ORO PARA TÍTULOS CORTOS: Si el usuario escribe palabras cortas (ej: "x", "you", "rocky", "stranger things"), ES BÚSQUEDA. NUNCA charlar.
           - Si el usuario incluye un actor (ej: "de jenna ortega"), ponlo en `actores_mencionados` (ej: ["jenna ortega"]). El título se queda limpio en `titulos_posibles` (ej: ["x"]).
           - Si el usuario incluye un año (ej: "2022"), ponlo en `año_mencionado` (ej: "2022").
           - Si el usuario SOLO busca un actor (ej: "peliculas de will smith"), deja `titulos_posibles` vacío [] y pon el actor en `actores_mencionados`.
           - En `titulos_posibles`, SIEMPRE devuelve variaciones: Latino, España y Original (si existen).
           - `mensaje_respuesta` y `diagnostico_ticket` deben ser null.
        
        B) TIPO "recomendacion":
           - Peticiones de sugerencias genéricas ("recomiéndame una de terror").
           - Extrae el género en `genero_detectado` y el `tipo_contenido` ("pelicula" o "serie").

        C) TIPO "faq" o "ticket":
           - Preguntas rápidas o reportes de enlaces caídos.

        Responde ÚNICAMENTE con un JSON válido con esta estructura:
        {{
            "tipo": "busqueda",
            "titulos_posibles": ["x", "equis"],
            "actores_mencionados": ["jenna ortega"],
            "año_mencionado": "2022",
            "temporada_especifica": null,
            "idioma": "subtitulada",
            "mensaje_respuesta": null,
            "diagnostico_ticket": null,
            "genero_detectado": null,
            "tipo_contenido": "pelicula"
        }}
        
        MENSAJE ACTUAL DEL USUARIO: "{user_text}"
        """
        return await cls._execute_ai_request(prompt)

    # ====================================================================
    # CEREBRO 3: ACTORIFICADOR (BUSCADOR DE METADATOS)
    # ====================================================================
    @classmethod
    async def extract_actors_from_text(cls, title: str, caption: str) -> list:
        """Usa el conocimiento interno de la IA para obtener el reparto real."""
        if not AI_API_KEYS: return []
        
        prompt = f"""
        Eres una base de datos cinematográfica experta (como TMDb o IMDb).
        Tu tarea es identificar el reparto real (actores y actrices principales) de una obra audiovisual.
        
        IMPORTANTE: El texto a continuación NO CONTIENE los actores directamente. Debes usar tu CONOCIMIENTO INTERNO de internet para saber quiénes actúan en ella. El título, el año y la sinopsis te los doy ÚNICAMENTE como contexto para que identifiques de qué película o serie exacta estoy hablando (para evitar confusiones con remakes).
        
        TÍTULO: {title}
        CONTEXTO DE LA OBRA (Año, Sinopsis, etc): {caption}
        
        INSTRUCCIONES:
        1. Identifica la película o serie exacta.
        2. Recuerda quiénes son los actores principales en la vida real (ej. Jenna Ortega, Mia Goth, Tom Holland, etc.).
        3. Lista un máximo de los 12 actores/actrices más importantes.
        
        Responde ÚNICAMENTE con este JSON:
        {{
            "actores": ["Nombre Actor 1", "Nombre Actor 2", "Nombre Actor 3"]
        }}
        Si es una animación, incluye los actores de voz originales. Si no logras identificar la obra en absoluto, devuelve [].
        """
        try:
            res = await cls._execute_ai_request(prompt)
            if res.get("critical_key_failure") or res.get("fallback"):
                return {"error": "keys_exhausted"}
            return res.get("actores", [])
        except:
            return []

    # ====================================================================
    # CEREBRO 4: FILTRO DE PETICIONES (INTERCEPTOR)
    # ====================================================================
    @classmethod
    async def extract_petition_intent(cls, user_text: str) -> dict:
        """Destripa una petición del grupo para extraer el título limpio y el idioma."""
        if not AI_API_KEYS:
            return {"error": True, "titulo_limpio": None, "idioma_pedido": None}

        prompt = f"""
        Eres un analizador de peticiones de una comunidad de cine.
        Tu trabajo es leer el mensaje del usuario, ignorar los hashtags (#peticion, #pelicula, #serie) y frases de cortesía (porfa, gracias, etc.), y extraer únicamente:
        1. El título de la película o serie de forma limpia y exacta.
        2. El idioma específico que pide el usuario (si lo menciona de forma directa). Ejemplos de idioma válidos: "latino", "castellano", "subtitulado", "español", "ingles".
        
        MENSAJE DEL USUARIO: "{user_text}"
        
        INSTRUCCIONES CLAVE:
        - Si el usuario NO pide un idioma específico, debes devolver null en "idioma_pedido".
        - Corrige la ortografía básica del título si es un error evidente, pero mantenlo fiel a la petición.
        - NO incluyas el año ni palabras extrañas en el título limpio.
        
        Responde ÚNICAMENTE con este JSON válido:
        {{
            "titulo_limpio": "The Walking Dead",
            "idioma_pedido": "latino"
        }}
        """
        try:
            res = await cls._execute_ai_request(prompt)
            if res.get("critical_key_failure") or res.get("fallback"):
                return {"error": True, "titulo_limpio": None, "idioma_pedido": None}
            return res
        except Exception:
            return {"error": True, "titulo_limpio": None, "idioma_pedido": None}

    # ====================================================================
    # MOTOR DE EJECUCIÓN 100% ASÍNCRONO
    # ====================================================================
    @classmethod
    async def _execute_ai_request(cls, prompt: str) -> dict:
        keys_tried = 0
        total_keys = len(AI_API_KEYS)
        while keys_tried < total_keys:
            current_key = AI_API_KEYS[cls._current_key_idx]
            for model_name in cls.MODEL_CHAIN:
                try:
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={current_key}"
                    payload = {
                        "contents": [{"parts": [{"text": prompt}]}],
                        "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"}
                    }
                    async with httpx.AsyncClient(timeout=12.0) as client:
                        response = await client.post(url, json=payload)
                        if response.status_code == 429: continue
                        elif response.status_code >= 400: continue
                            
                        response_data = response.json()
                        candidates = response_data.get('candidates')
                        if not candidates: continue
                            
                        raw_text = candidates[0].get('content', {}).get('parts', [{}])[0].get('text', '').strip()
                    
                    start_idx = raw_text.find('{')
                    end_idx = raw_text.rfind('}')
                    clean_json = raw_text[start_idx:end_idx+1] if start_idx != -1 else raw_text
                    
                    data = json.loads(clean_json)
                    if 'tipo' in data: data['error'] = (data.get('tipo') not in ['busqueda', 'recomendacion'])
                    
                    # --- AQUÍ AÑADIMOS EL INDICADOR DE LA KEY AL LOG ---
                    data['model_used'] = f"{model_name} (Key {cls._current_key_idx + 1} de {total_keys})" 
                    return data
                    
                except Exception: continue
            await cls._rotate_key()
            keys_tried += 1

        return {"error": True, "critical_key_failure": True, "fallback": True, "model_used": "None/Fallback"}