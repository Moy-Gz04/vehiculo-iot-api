"""Control por voz: convierte una frase en español en órdenes del catálogo usando Gemini.

El navegador transcribe la voz (Web Speech API) y manda solo el texto; aquí Gemini lo
interpreta y devuelve una lista de acciones con el nombre exacto del comando. La clave
de Gemini vive en el servidor (.env → GEMINI_API_KEY), nunca en la página.
"""
import asyncio
import base64
import hashlib
import io
import json
import time
import wave
import os
import re
import ssl
import urllib.error
import urllib.request
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.dependencias import requiere_api_key

voz = APIRouter(prefix="/voz", tags=["Voz"])

# Windows en EC2 no siempre tiene los certificados raíz de Google: se usa el paquete certifi si está.
try:
    import certifi
    CONTEXTO_SSL = ssl.create_default_context(cafile=certifi.where())
except ImportError:
    CONTEXTO_SSL = ssl.create_default_context()

# Primero el modelo del .env; si está saturado (503/429) o no existe (404), prueba los siguientes.
MODELOS = list(dict.fromkeys(m.strip() for m in (
    os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite") + "," +
    os.getenv("GEMINI_MODELOS_RESPALDO", "gemini-flash-lite-latest,gemini-3.1-flash-lite,gemini-3.6-flash,gemini-3.8-flash")
).split(",") if m.strip()))
REINTENTABLES = {404, 429, 500, 503}
# Los modelos ligeros responden en 1-4 s, pero saturados pueden tardar 10 s o más: se les da margen antes de pasar al siguiente.
TIEMPO_MODELO_S = 14
PRESUPUESTO_S = 40          # tope total para contestar (la página espera 45 s): después se usa el intérprete de la página
URL = "https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"

INSTRUCCIONES = """Eres Demon, el asistente de voz de una excavadora IoT a escala (control remoto con ESP32).
Hablas con el operador como en una conversación normal: español de México, cálido, breve y con un toque de humor.
Lo que te dicen viene de un reconocedor de voz y puede traer errores de transcripción: adivina la intención.

Tu trabajo en cada mensaje:
1. Entender QUÉ quiere de verdad, aunque no lo diga como comando ("muévete un poquito hacia mí", "quiero ver la pala
   arriba", "haz como que excavas", "date una vuelta", "qué tal si prendes las luces", "acércate", "aléjate",
   "ve a la izquierda y luego regresa", "haz un cuadrado", "salta", "baila"...).
2. Convertirlo en acciones de la máquina usando SOLO estos comandos:
   AVANZAR, RETROCEDER, GIRAR_IZQUIERDA, GIRAR_DERECHA (las orugas giran todo el vehículo),
   SUBIR_BRAZO, BAJAR_BRAZO (brazo), ABRIR_PALA, CERRAR_PALA (cucharón), ROTAR_IZQUIERDA, ROTAR_DERECHA (la cabina/torre gira sobre la base),
   ENCENDER (prender o apagar el motor), LUCES (prende/apaga luces), SONIDO (claxon), DEMO_FISICA (demo automática), DETENER (alto).
   Si algo es imposible (volar, saltar, hablar por la bocina), dilo con gracia y ofrece lo más parecido que sí puedes hacer.
3. Contestar en "respuesta" como lo diría Demon en voz alta: natural, 1 o 2 frases cortas (máx. 140 caracteres), sin emojis.
   Si solo es plática o una pregunta ("¿cómo estás?", "¿qué puedes hacer?", "¿qué eres?", "gracias", "cuéntame un chiste"),
   contesta la conversación y deja acciones vacías. Si te preguntan algo que no sabes (hora, clima), dilo con honestidad.
   No describas paso por paso lo que vas a hacer; confirma con naturalidad ("¡Va! Me acerco un poquito").

Cómo analizar la frase (OBLIGATORIO, antes de las acciones):
- En "analisis" parte la frase en sus pedazos, uno por cada cosa que pide, en orden, y di qué comando es cada uno.
  CADA verbo o dirección mencionada es un paso: nunca juntes dos pasos en uno ni omitas ninguno, aunque se repita un
  movimiento o parezcan contradictorios (el operador quiere ir y volver). Las comas, "y", "luego", "después", "y ya"
  separan pasos. Ejemplos:
  "avanza, ve hacia atrás y luego hacia adelante otra vez" -> ["avanza" = AVANZAR, "ve hacia atrás" = RETROCEDER,
  "luego hacia adelante otra vez" = AVANZAR]  => 3 acciones: AVANZAR 2, RETROCEDER 2, AVANZAR 2.
  "sube el brazo, bájalo, súbelo y gira" -> SUBIR_BRAZO 1.5, BAJAR_BRAZO 1.5, SUBIR_BRAZO 1.5, GIRAR_DERECHA 1.5.
  "prende las luces, avanza tres segundos y pita" -> LUCES 0, AVANZAR 3, SONIDO 0.
  "ve para atrás dos veces" -> RETROCEDER 2, RETROCEDER 2 ("N veces" = repetir ese paso N veces).
- Luego "acciones" debe tener exactamente un elemento por cada pedazo del análisis que sea un movimiento o función.
- Si la frase trae muletillas o el reconocedor repitió palabras ("avanza avanza"), no las cuentes como pasos extra
  solo si es claramente un error de transcripción (la misma palabra pegada dos veces).

Reglas de las acciones:
- En el orden en que se pidieron; máximo 12.
- "segundos": duración de cada movimiento. Si dijo una ("tres segundos") úsala; "un poquito"/"tantito" = 1, "un rato" = 3,
  "mucho" = 4. Si no dijo duración y es una orden simple ("avanza"), usa 0 (= sigue hasta la siguiente orden).
  En secuencias o figuras pon SIEMPRE una duración en cada movimiento (si no, el primero nunca termina).
  Para ENCENDER, LUCES, SONIDO, DEMO_FISICA y DETENER usa 0.
- Figuras: un giro de 90 grados con GIRAR_* dura unos 1.5 s; media vuelta 3 s; vuelta completa 6 s.
  "Haz un cuadrado" = 4 veces (AVANZAR 2, GIRAR_DERECHA 1.5). "Excava" = BAJAR_BRAZO 1.5, CERRAR_PALA 1, SUBIR_BRAZO 1.5.
  "Saluda" = SUBIR_BRAZO 1, BAJAR_BRAZO 1, SUBIR_BRAZO 1. "Baila" = una secuencia divertida corta de giros y brazo.
- "Acércate"/"ven" = AVANZAR; "aléjate"/"hazte para atrás" = RETROCEDER (el operador está enfrente de la máquina).

Direcciones relativas (piensa qué movimiento quiere de verdad, no copies la palabra que dijo):
- Pares contrarios: AVANZAR <-> RETROCEDER, GIRAR_IZQUIERDA <-> GIRAR_DERECHA, SUBIR_BRAZO <-> BAJAR_BRAZO,
  ABRIR_PALA <-> CERRAR_PALA, ROTAR_IZQUIERDA <-> ROTAR_DERECHA.
- "opuesto", "contrario", "al revés", "inverso", "el otro lado de X" = el contrario de X.
  Ej.: "ve al lado opuesto de adelante" = RETROCEDER; "lo contrario de subir el brazo" = BAJAR_BRAZO.
- Si pide lo contrario SIN decir de qué ("ahora al revés", "deshaz eso", "regrésate", "al otro lado"), usa el contrario del
  "Último movimiento" del mensaje. Sin último movimiento: "regrésate"/"regresa" = RETROCEDER.
- "regresa a donde estabas" / "vuelve por donde viniste" = contrario del último movimiento, con la misma duración si se conoce.
- Negaciones: "no avances" = DETENER; "no vayas adelante, ve para atrás" = RETROCEDER (obedece la parte afirmativa).
- "otra vez" PEGADO a un movimiento dentro de la misma frase ("hacia adelante otra vez") = ese movimiento de nuevo
  (es un paso más de ESTA frase).
- "otra vez"/"repítelo" SOLO (sin decir movimiento) = repite TODA la secuencia del turno anterior
  (lo que aparece en [hizo: ...]); "lo mismo pero más tiempo" = misma secuencia con más segundos."""

ESQUEMA = {
    "type": "OBJECT",
    "properties": {
        "acciones": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "comando": {"type": "STRING", "enum": [
                "AVANZAR", "RETROCEDER", "GIRAR_IZQUIERDA", "GIRAR_DERECHA", "SUBIR_BRAZO", "BAJAR_BRAZO",
                "ABRIR_PALA", "CERRAR_PALA", "ROTAR_IZQUIERDA", "ROTAR_DERECHA", "ENCENDER", "LUCES", "SONIDO", "DEMO_FISICA",
                "DETENER"]},
            "segundos": {"type": "NUMBER"}}, "required": ["comando", "segundos"]}},
        "respuesta": {"type": "STRING"},
        "analisis": {"type": "ARRAY", "items": {"type": "STRING"},
                     "description": "Cada pedazo de la frase y el comando que le corresponde, en orden"},
    },
    "required": ["analisis", "acciones", "respuesta"],
    "propertyOrdering": ["analisis", "acciones", "respuesta"],   # primero piensa los pasos, luego los convierte
}


class TurnoVoz(BaseModel):
    operador: str = Field(max_length=300)
    demon: str = Field("", max_length=300)
    acciones: str = Field("", max_length=400, description="Lo que hizo la máquina en ese turno, ej. 'BAJAR_BRAZO 1.5s, CERRAR_PALA 1s'")


class FraseVoz(BaseModel):
    texto: str = Field(min_length=1, max_length=300, examples=["avanza tres segundos y luego sube el brazo"])
    ultimo: Optional[str] = Field(None, max_length=30, description="Último movimiento ejecutado (para 'al revés', 'regrésate')",
                                  examples=["AVANZAR"])
    ultimo_segundos: Optional[float] = Field(None, ge=0, le=30, description="Duración del último movimiento, si fue con tiempo")
    historial: list[TurnoVoz] = Field(default_factory=list, max_length=8,
                                        description="Últimos turnos de la plática (más viejo primero), para entender 'otra vez', 'lo mismo'…")



class AccionVoz(BaseModel):
    comando: str
    segundos: float = 0


class InterpretacionVoz(BaseModel):
    texto: str
    acciones: list[AccionVoz]
    respuesta: str
    motor: str
    detalle: Optional[str] = None


MOVIMIENTOS = {"AVANZAR", "RETROCEDER", "GIRAR_IZQUIERDA", "GIRAR_DERECHA", "SUBIR_BRAZO", "BAJAR_BRAZO",
               "ABRIR_PALA", "CERRAR_PALA", "ROTAR_IZQUIERDA", "ROTAR_DERECHA"}


def _mensaje(frase: "FraseVoz") -> str:
    """Plática previa + último movimiento + frase actual, para que Demon entienda 'al revés', 'otra vez', etc."""
    previa = "\n".join(f"Operador: {t.operador}\nDemon: {t.demon}" for t in frase.historial[-6:])
    ultimo = (frase.ultimo or "").upper()
    if ultimo in MOVIMIENTOS:
        dur = f" durante {frase.ultimo_segundos:g} segundos" if frase.ultimo_segundos else ""
        mov = f"{ultimo}{dur}"
    else:
        mov = "ninguno"
    return (f"Conversación previa:\n{previa}\n\n" if previa else "") + f"Último movimiento: {mov}\nOperador dice ahora: {frase.texto}"


def _preguntar_gemini(texto: str, clave: str, modelo: str) -> dict:
    cuerpo = {
        "systemInstruction": {"parts": [{"text": INSTRUCCIONES}]},
        "contents": [{"role": "user", "parts": [{"text": texto}]}],
        "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json", "responseSchema": ESQUEMA},
    }
    req = urllib.request.Request(URL.format(modelo=modelo), data=json.dumps(cuerpo).encode(),
                                 headers={"Content-Type": "application/json", "x-goog-api-key": clave})
    with urllib.request.urlopen(req, timeout=TIEMPO_MODELO_S, context=CONTEXTO_SSL) as r:
        datos = json.load(r)
    return json.loads(datos["candidates"][0]["content"]["parts"][0]["text"])


@voz.post("/interpretar", response_model=InterpretacionVoz, dependencies=[Depends(requiere_api_key)],
          summary="Interpretar una orden de voz",
          description="Recibe el texto que dijo el operador y devuelve las acciones del catálogo (Gemini). "
                      "No mueve el vehículo: el control web ejecuta las acciones con `/movimientos` o el WebSocket.")
async def interpretar(frase: FraseVoz):
    clave = os.getenv("GEMINI_API_KEY", "")
    if not clave:
        raise HTTPException(503, "Falta GEMINI_API_KEY en el .env del servidor")
    r, usado, ultimo_error = None, "", ""
    inicio = time.monotonic()
    for modelo in MODELOS:
        if time.monotonic() - inicio > PRESUPUESTO_S - TIEMPO_MODELO_S:
            break
        try:
            r = await asyncio.to_thread(_preguntar_gemini, _mensaje(frase), clave, modelo)
            usado = modelo
            break
        except urllib.error.HTTPError as ex:
            ultimo_error = f"{modelo} respondió {ex.code}"
            if ex.code not in REINTENTABLES:      # clave inválida, petición mal formada: no tiene caso seguir
                raise HTTPException(502, f"Gemini {ultimo_error}: {ex.read().decode(errors='replace')[:200]}")
        except Exception as ex:  # red caída, tiempo agotado o respuesta inesperada
            ultimo_error = f"{modelo}: {ex}"
    if r is None:
        raise HTTPException(503, f"Gemini ocupado ({ultimo_error}). Se usó el intérprete local.")
    acciones = [AccionVoz(comando=a["comando"], segundos=max(0, min(float(a.get("segundos") or 0), 30)))
                for a in r.get("acciones", [])][:12]
    if len(acciones) > 1:   # en una secuencia cada movimiento necesita duración, o el siguiente lo pisa al instante
        for a in acciones:
            if a.segundos == 0 and a.comando in MOVIMIENTOS:
                a.segundos = 1.5 if a.comando.startswith(("GIRAR", "ROTAR")) else 2
    return InterpretacionVoz(texto=frase.texto, acciones=acciones, respuesta=r.get("respuesta", "")[:220], motor=usado)



# ---------------------------------------------------------------------------
#  Voz de Demon con IA (Gemini TTS). Devuelve un WAV; las frases se guardan en
#  caché en memoria porque Demon repite casi siempre las mismas.
# ---------------------------------------------------------------------------
MODELOS_TTS = list(dict.fromkeys(m.strip() for m in os.getenv(
    "GEMINI_TTS_MODELOS", "gemini-3.8-flash-tts,gemini-2.5-flash-preview-tts,gemini-3.1-flash-tts-preview").split(",") if m.strip()))
VOCES_TTS = ["Puck", "Fenrir", "Charon", "Orus", "Algenib", "Achird", "Zubenelgenubi", "Kore", "Aoede", "Leda", "Zephyr", "Sulafat"]
_cache_audio: dict[str, bytes] = {}
# Caché en disco: cada frase se genera una sola vez (la cuota gratis de voz es de pocas peticiones por minuto)
from pathlib import Path
CARPETA_AUDIO = Path(__file__).resolve().parent.parent / "cache_voz"
CARPETA_AUDIO.mkdir(exist_ok=True)


class FraseHablar(BaseModel):
    texto: str = Field(min_length=1, max_length=300, examples=["Hola, soy Demon"])
    voz: str = Field("Puck", max_length=30)


def _a_wav(pcm: bytes, frecuencia: int = 24000) -> bytes:
    """Gemini entrega PCM de 16 bits mono; se envuelve en WAV para que el navegador lo reproduzca."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(frecuencia); w.writeframes(pcm)
    return buf.getvalue()


def _sintetizar(texto: str, voz: str, clave: str, modelo: str) -> bytes:
    cuerpo = {
        "contents": [{"parts": [{"text": texto}]}],   # solo la frase: si se agrega una instrucción, a veces la lee en voz alta
        "generationConfig": {"responseModalities": ["AUDIO"],
                             "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voz}}}},
    }
    req = urllib.request.Request(URL.format(modelo=modelo), data=json.dumps(cuerpo).encode(),
                                 headers={"Content-Type": "application/json", "x-goog-api-key": clave})
    with urllib.request.urlopen(req, timeout=20, context=CONTEXTO_SSL) as r:
        datos = json.load(r)
    parte = datos["candidates"][0]["content"]["parts"][0]["inlineData"]
    m = re.search(r"rate=(\d+)", parte.get("mimeType", ""))
    return _a_wav(base64.b64decode(parte["data"]), int(m.group(1)) if m else 24000)


@voz.get("/voces", summary="Voces IA disponibles para Demon")
def voces():
    return {"voces": VOCES_TTS, "modelos": MODELOS_TTS}


@voz.post("/hablar", dependencies=[Depends(requiere_api_key)], response_class=Response,
          summary="Convertir texto en voz (Gemini TTS)",
          description="Devuelve `audio/wav`. Las frases repetidas salen de caché al instante.")
async def hablar(frase: FraseHablar):
    clave = os.getenv("GEMINI_API_KEY", "")
    if not clave:
        raise HTTPException(503, "Falta GEMINI_API_KEY en el .env del servidor")
    voz_elegida = frase.voz if frase.voz in VOCES_TTS else "Puck"
    llave = hashlib.sha1(f"v2|{voz_elegida}|{frase.texto}".encode()).hexdigest()
    archivo = CARPETA_AUDIO / f"{llave}.wav"
    if llave not in _cache_audio and archivo.exists():
        _cache_audio[llave] = archivo.read_bytes()
    if llave not in _cache_audio:
        ultimo = ""
        for modelo in MODELOS_TTS:
            try:
                _cache_audio[llave] = await asyncio.to_thread(_sintetizar, frase.texto, voz_elegida, clave, modelo)
                archivo.write_bytes(_cache_audio[llave])
                break
            except urllib.error.HTTPError as ex:
                ultimo = f"{modelo} respondió {ex.code}"
            except Exception as ex:
                ultimo = f"{modelo}: {ex}"
        else:
            raise HTTPException(503, f"No se pudo generar la voz ({ultimo})")
        if len(_cache_audio) > 300:
            _cache_audio.pop(next(iter(_cache_audio)))
    return Response(_cache_audio[llave], media_type="audio/wav", headers={"Cache-Control": "private, max-age=86400"})
