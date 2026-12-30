"""Dictado en español con whisper.cpp. Del navegador sólo se acepta PCM, nunca rutas ni argumentos."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import os
import subprocess
import sys
import threading
import wave
from pathlib import Path

from sky_claw.app.core.errors import AppNexusError
from sky_claw.config import Config
from sky_claw.sin_consola import creationflags_sin_consola

# 20 s en mono PCM16 a 16 kHz son 853 336 bytes en base64. Entra en un mensaje de Socket.IO.
SEGUNDOS = 20
FRECUENCIA = 16_000
_MAX_BYTES = SEGUNDOS * FRECUENCIA * 2
_SIN_VOZ = "No se oyó voz. Acercate al micrófono y volvé a dictar."
FALTA_MOTOR = (
    "Descargá el instalador de Whisper. Abrí PowerShell en la carpeta de descarga, "
    "ejecutá .\\PrepararVoz.ps1 y volvé a tocar Dictar."
)
_EN_USO = threading.Lock()

# Distribuciones oficiales b5907 x64 de ggml-org/whisper.cpp. Se fija también el conjunto de
# bibliotecas: ggml busca y carga dinámicamente los módulos de CPU que encuentra junto al ejecutable.
EJECUTABLE = "whisper-cli.exe" if sys.platform == "win32" else "whisper-cli"
HUELLA_MOTOR_WINDOWS = "598e9d8e616c2e2a603f4a9521ada7df41ee09490faecfbcc4ebef73be92b61d"
HUELLA_MOTOR = (
    HUELLA_MOTOR_WINDOWS
    if sys.platform == "win32"
    else "18002758bfd15ae720316a57ffeb81c969cb135ae98b995c944d09db1a4ceb3f"
)
HUELLA_MODELO = "60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe"


class VozError(AppNexusError):
    """Aviso para el operador, sin audio, rutas, salida del proceso ni datos privados."""


def _huella(archivo: Path) -> str:
    if archivo.is_symlink() or not archivo.is_file():
        raise VozError(FALTA_MOTOR)
    with archivo.open("rb") as datos:
        return hashlib.file_digest(datos, "sha256").hexdigest()


def huella_motor(carpeta: Path) -> str:
    """SHA-256 del listado de nombres y hashes, ordenado por nombre y con saltos LF."""
    resumen = hashlib.sha256()
    for archivo in sorted(carpeta.iterdir(), key=lambda p: p.name):
        resumen.update(f"{archivo.name} {_huella(archivo)}\n".encode())
    return resumen.hexdigest()


def _rutas() -> tuple[Path, Path]:
    raiz = Config.DEFAULT_CONFIG_DIR / "voz"
    return raiz / "b5907" / EJECUTABLE, raiz / "ggml-base.bin"


async def preparado() -> bool:
    """Chequeo rápido antes de pedirle acceso al micrófono. Las huellas se verifican al ejecutar."""
    return await asyncio.to_thread(lambda: all(ruta.is_file() for ruta in _rutas()))


def _wav(entrada: object) -> bytes:
    if not isinstance(entrada, str) or len(entrada) > 4 * ((_MAX_BYTES + 2) // 3):
        raise VozError("Grabación inválida o demasiado larga.")
    try:
        pcm = base64.b64decode(entrada, validate=True)
    except ValueError:
        raise VozError("No se pudo leer la grabación.") from None
    if not FRECUENCIA <= len(pcm) <= _MAX_BYTES or len(pcm) % 2:
        raise VozError("Dictá entre medio segundo y 20 segundos.")
    # Sin audio Whisper puede inventar una frase. Tampoco se envía automáticamente un dictado válido.
    if not any(abs(muestra) >= 128 for muestra in memoryview(pcm).cast("h")):
        raise VozError(_SIN_VOZ)
    datos = io.BytesIO()
    with wave.open(datos, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(FRECUENCIA)
        wav.writeframes(pcm)
    return datos.getvalue()


def _dictar(entrada: object) -> str:
    # El hilo conserva el turno si el navegador se va y se cancela la espera de asyncio.
    if not _EN_USO.acquire(blocking=False):
        raise VozError("Whisper está procesando otro dictado. Probá de nuevo en unos segundos.")
    try:
        wav = _wav(entrada)
        programa, modelo = _rutas()
        try:
            if huella_motor(programa.parent) != HUELLA_MOTOR or _huella(modelo) != HUELLA_MODELO:
                raise VozError(FALTA_MOTOR)
        except OSError:
            raise VozError(FALTA_MOTOR) from None

        # Rutas fijas y modelo relativo al cwd: también funciona con tildes en el nombre del perfil.
        # Sin heredar claves de API, PATH ni rutas adicionales de carga de bibliotecas.
        entorno = {k: os.environ[k] for k in ("SystemRoot", "WINDIR", "HOME", "USERPROFILE") if k in os.environ}
        # Con la entrada por stdin, b5907 requiere pedir explícitamente texto por stdout.
        # El contexto de vocabulario ayuda a distinguir nombres de herramientas de palabras en español.
        argumentos = [
            str(programa),
            "-m",
            "../ggml-base.bin",
            "-l",
            "es",
            "-np",
            "-nt",
            "-ng",
            "-sns",
            "--prompt",
            "Skyrim, mods instalados, orden de carga, Nexus Mods, Mod Organizer 2, LOOT, SKSE, xEdit, BodySlide, Pandora.",
            "-otxt",
            "-of",
            "-",
            "-",
        ]
        resultado = subprocess.run(
            argumentos,
            cwd=programa.parent,
            env=entorno,
            creationflags=creationflags_sin_consola(),
            input=wav,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=45,
            check=True,
        )
        texto = " ".join(resultado.stdout.decode("utf-8").split())
        if not texto:
            raise VozError(_SIN_VOZ)
        return texto
    except subprocess.TimeoutExpired:
        raise VozError("Whisper tardó demasiado. Probá con una frase más corta.") from None
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise VozError("No se pudo ejecutar Whisper. Revisá la instalación de voz.") from None
    finally:
        _EN_USO.release()


async def transcribir(entrada: object) -> str:
    """Devuelve texto para revisar. No modifica el historial ni llama al agente."""
    return await asyncio.to_thread(_dictar, entrada)
