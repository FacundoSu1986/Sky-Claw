"""Del micrófono a un borrador. Whisper sólo recibe un WAV en memoria."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import subprocess
import threading
import wave
from pathlib import Path

import pytest

from sky_claw.app.gui.controllers import voz
from sky_claw.config import Config
from sky_claw.sin_consola import creationflags_sin_consola

_PCM = b"\x00\x20\x00\xe0" * 8000
_AUDIO = base64.b64encode(_PCM).decode("ascii")


@pytest.fixture
def motor(tmp_path, monkeypatch):
    """Instalación mínima de prueba. No se ejecutan binarios ni se usa el perfil real."""
    monkeypatch.setattr(Config, "DEFAULT_CONFIG_DIR", tmp_path)
    raiz = tmp_path / "voz"
    carpeta = raiz / "b5907"
    carpeta.mkdir(parents=True)
    motor = carpeta / voz.EJECUTABLE
    motor.write_bytes(b"motor")
    (carpeta / "ggml.dll").write_bytes(b"biblioteca")
    (raiz / "ggml-base.bin").write_bytes(b"modelo")
    monkeypatch.setattr(voz, "HUELLA_MOTOR", voz.huella_motor(carpeta))
    monkeypatch.setattr(voz, "HUELLA_MODELO", hashlib.sha256(b"modelo").hexdigest())
    return motor


async def test_transcribe_en_castellano_sin_persistir_el_audio_ni_bloquear_la_gui(motor, monkeypatch):
    hilo_gui = threading.get_ident()

    def ejecutar(args, **opciones):
        assert threading.get_ident() != hilo_gui
        assert Path(args[0]) == motor
        assert opciones["cwd"] == motor.parent
        assert not opciones.get("shell")
        assert opciones["creationflags"] == creationflags_sin_consola()
        assert 0 < opciones["timeout"] <= 60
        assert args[args.index("-l") + 1] == "es"
        assert args[-1] == "-"
        assert "-otxt" in args and args[args.index("-of") + 1] == "-"
        assert "-nt" in args and "-np" in args
        assert "GGML_BACKEND_PATH" not in opciones["env"]
        assert "OPENAI_API_KEY" not in opciones["env"]
        with wave.open(io.BytesIO(opciones["input"])) as wav:
            assert (wav.getnchannels(), wav.getframerate(), wav.getsampwidth()) == (1, 16000, 2)
            assert wav.readframes(wav.getnframes()) == _PCM
        return subprocess.CompletedProcess(args, 0, "  Revisá la lista\r\n de mods.  ".encode())

    monkeypatch.setenv("GGML_BACKEND_PATH", "plugin-ajeno")
    monkeypatch.setenv("OPENAI_API_KEY", "clave-de-prueba")
    monkeypatch.setattr(subprocess, "run", ejecutar)
    antes = set(motor.parent.parent.rglob("*"))
    assert await voz.transcribir(_AUDIO) == "Revisá la lista de mods."
    assert antes == set(motor.parent.parent.rglob("*"))


@pytest.mark.parametrize(
    "entrada",
    [
        None,
        False,
        {},
        [],
        "",
        "no es base64",
        "á" * 16000,
        base64.b64encode(b"x" * 100).decode(),
        base64.b64encode(_PCM + b"x").decode(),
        base64.b64encode(bytes(len(_PCM))).decode(),
        base64.b64encode(_PCM * 20 + b"aa").decode(),
        "A" * 1_000_000,
    ],
    ids=[
        "nulo",
        "bool",
        "objeto",
        "lista",
        "vacío",
        "base64",
        "unicode",
        "corto",
        "impar",
        "silencio",
        "largo",
        "exceso",
    ],
)
async def test_descarta_entrada_invalida_antes_de_ejecutar(entrada, motor, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: pytest.fail("No se debe abrir Whisper"))
    with pytest.raises(voz.VozError):
        await voz.transcribir(entrada)


@pytest.mark.parametrize("parte", ["motor", "modelo", "biblioteca", "otra_dll", "ausente"])
async def test_no_ejecuta_una_instalacion_incompleta_o_modificada(motor, monkeypatch, parte):
    assert await voz.preparado()
    if parte == "ausente":
        motor.unlink()
        assert not await voz.preparado()
    else:
        archivo = {
            "motor": motor,
            "modelo": motor.parent.parent / "ggml-base.bin",
            "biblioteca": motor.parent / "ggml.dll",
            "otra_dll": motor.parent / "ajena.dll",
        }[parte]
        archivo.write_bytes(b"contenido distinto")
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: pytest.fail("No se debe abrir Whisper"))
    with pytest.raises(voz.VozError, match="PrepararVoz"):
        await voz.transcribir(_AUDIO)


@pytest.mark.parametrize(
    "fallo",
    [
        subprocess.TimeoutExpired("whisper", 45),
        OSError("datos privados"),
        subprocess.CalledProcessError(1, "datos privados"),
        b"",
        b"\xff",
    ],
)
async def test_fallos_no_filtran_excepciones_ni_dejan_trabado_el_motor(motor, monkeypatch, fallo):
    def ejecutar(*args, **kwargs):
        if isinstance(fallo, Exception):
            raise fallo
        return subprocess.CompletedProcess([], 0, fallo)

    monkeypatch.setattr(subprocess, "run", ejecutar)
    with pytest.raises(voz.VozError) as error:
        await voz.transcribir(_AUDIO)
    assert "datos privados" not in str(error.value)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, b"Hola"))
    assert await voz.transcribir(_AUDIO) == "Hola"


async def test_no_lanza_dos_motores_aunque_se_cancele_la_primera_corutina(motor, monkeypatch):
    arranco, seguir, termino = threading.Event(), threading.Event(), threading.Event()

    def ejecutar(*args, **kwargs):
        arranco.set()
        assert seguir.wait(10)
        termino.set()
        return subprocess.CompletedProcess([], 0, b"Una sola vez")

    monkeypatch.setattr(subprocess, "run", ejecutar)
    primera = asyncio.create_task(voz.transcribir(_AUDIO))
    try:
        assert await asyncio.to_thread(arranco.wait, 5)
        primera.cancel()
        with pytest.raises(asyncio.CancelledError):
            await primera
        with pytest.raises(voz.VozError, match="otro dictado"):
            await voz.transcribir(_AUDIO)
    finally:
        seguir.set()
    assert await asyncio.to_thread(termino.wait, 5)


def test_preparacion_y_motor_acuerdan_version_y_huellas():
    instalador = Path(voz.__file__).parents[1] / "assets" / "PrepararVoz.ps1"
    guion = instalador.read_text(encoding="utf-8-sig")
    assert "/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-x64.zip" in guion
    assert "ecca07b277d943e9b9f4712856a144b857271a6b333104e511e1988e80db582b" in guion
    assert voz.HUELLA_MODELO in guion
    assert voz.HUELLA_MOTOR_WINDOWS in guion
    assert "Get-FileHash" in guion and "SHA256" in guion
