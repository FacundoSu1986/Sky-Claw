"""Edición G43 para una instalación física privada y sin Steam.

El perfil de VM conserva su admisión independiente. La preparación de datos
no habilita el motor. Para ejecutar se exige el binario congelado, el catálogo
completo, el auxiliar de esta edición y las dos raíces de una misma instancia.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import os
import pathlib
import subprocess
import uuid
from collections.abc import Iterator
from dataclasses import dataclass

from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import portable

_AUXILIAR = "effefb1ad3e2d7e0d498079741c8478f11462f7dd18340e143065972bccb69ae"
_RUTAS = frozenset({"runs", "instances", "reports", "state"})
_SESION: contextvars.ContextVar[Sesion | None] = contextvars.ContextVar("edicion_fisica_wb315", default=None)


@dataclass(frozen=True, slots=True)
class Sesion:
    raiz: pathlib.Path
    run_id: str
    salida: portable.Salida | None = None
    sello: str | None = None

    def exigir_lanzamiento(self, raiz: pathlib.Path, run_id: str) -> None:
        if (
            self.salida is None
            or not self.sello
            or self.raiz != raiz
            or self.run_id != run_id
            or self.salida.raiz != raiz
            or self.salida.instancia != run_id
        ):
            raise ValueError("lanzamiento ajeno a esta sesión física")

    def exigir(self, destino: pathlib.Path) -> pathlib.Path:
        if not destino.is_relative_to(self.raiz):
            raise ValueError("destino de otra copia física")
        partes = destino.relative_to(self.raiz).parts
        if partes and partes[0] in _RUTAS and (len(partes) < 2 or partes[1] != self.run_id):
            raise ValueError("destino de otra corrida")
        if not portable.regular(destino).resolve().is_relative_to(self.raiz):
            raise ValueError("ruta física fuera de la copia")
        return destino


def actual() -> Sesion | None:
    return _SESION.get()


@contextlib.contextmanager
def vincular(sesion: Sesion | None) -> Iterator[None]:
    if actual() is not None:
        raise ValueError("sesión física anidada")
    token = _SESION.set(sesion)
    try:
        yield
    finally:
        _SESION.reset(token)


def exigir_operacion(raiz: pathlib.Path, run_id: str, caso: str, perfil: str) -> None:
    portable.exigir_raiz(raiz)
    portable.exigir_uuid(run_id)
    if caso != "build" or perfil != "WB315RC":
        raise ValueError("la copia física sólo admite build de WB315RC")


@contextlib.contextmanager
def preparacion(raiz: pathlib.Path, run_id: str) -> Iterator[None]:
    """Preparación en frío. Una sesión sin solicitud de salida no permite ejecutar WB."""
    exigir_operacion(raiz, run_id, "build", "WB315RC")
    with vincular(Sesion(raiz, run_id)):
        yield


def _sello_de_instalacion(raiz: pathlib.Path, run_id: str, *, frozen: bool, executable: pathlib.Path) -> str:
    exigir_operacion(raiz, run_id, "build", "WB315RC")
    mo2 = raiz / "instances" / run_id / "mo2"
    game = raiz / "runs" / run_id / "game"
    _controlador(raiz, frozen, executable)
    portable.verificar_instancia(raiz, mo2, game)
    return _paquete(raiz, run_id, "wb315-g43-v1", _AUXILIAR)


def _controlador(raiz: pathlib.Path, frozen: bool, executable: pathlib.Path) -> None:
    from sky_claw.local.mo2 import wb315_candidate_lab as lab

    if not frozen or os.name != "nt":
        raise ValueError("se exige candidato congelado para Windows")
    paquete = raiz / "candidate"
    if executable != paquete / "mit/SkyClawApp.exe" or not portable.regular(executable).is_file():
        raise ValueError("imagen de Sky-Claw ajena a la instalación")
    if os.path.lexists(raiz / lab.VARIANT_FILE) or os.environ.get("SKYCLAW_ISOLATED") != "1":
        raise ValueError("se exige edición aislada sin instrumentación")
    controlador = raiz / "controller"
    for clave in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"):
        ruta = pathlib.Path(os.environ.get(clave, ""))
        if not ruta.is_relative_to(controlador) or not portable.regular(ruta).is_dir():
            raise ValueError(f"directorio {clave} ajeno al controlador")
    if pathlib.Path.home() != controlador / "home":
        raise ValueError("home del controlador divergente")


def _paquete(raiz: pathlib.Path, run_id: str, edicion: str, auxiliar_pin: str) -> str:
    from sky_claw.local.mo2 import wb315_candidate_lab as lab

    sello = _catalogo(raiz, run_id, edicion, auxiliar_pin)
    if lab.read(raiz / "portable.json") != {"edition": edicion, "run_id": run_id, "manifest_sha256": sello}:
        raise ValueError("falta admisión de esta instalación física")
    return sello


def _catalogo(raiz: pathlib.Path, run_id: str, edicion: str, auxiliar_pin: str) -> str:
    """Verificar contenido antes de emitir la admisión. El uso exige también portable.json."""
    from sky_claw.local.mo2 import wb315_candidate_lab as lab
    from sky_claw.local.mo2 import wb315_lista_representativa as representativa

    paquete = raiz / "candidate"
    archivos = lab.hashes(paquete)
    sello = archivos.pop("manifest.json", None)
    if not sello:
        raise ValueError("instalación física sin manifiesto")
    manifiesto = lab.read(paquete / "manifest.json")
    if type(manifiesto.get("schema")) is not int or manifiesto != {"schema": 1, "files": archivos}:
        raise ValueError("inventario de la instalación física divergente")
    auxiliar = lab.hashes(paquete / "gpl/SkyClawWB315LL")
    huella = hashlib.sha256(
        json.dumps(auxiliar, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    if huella != auxiliar_pin:
        raise ValueError("auxiliar GPL ajeno a esta edición")
    seleccion = lab.read(paquete / "fixtures/wb315-primary.json")
    from sky_claw.local.mo2 import wb315_autoperfil as auto

    if edicion == auto.EDICION:
        if (
            type(seleccion.get("schema")) is not int
            or seleccion.get("schema") != 2
            or seleccion.get("variant") != auto.VARIANTE
            or seleccion.get("run_id") != run_id
            or any(k.lower().startswith("fixtures/") and k != "fixtures/wb315-primary.json" for k in archivos)
        ):
            raise ValueError("la edición de cálculo exige una declaración del perfil sin resultados")
    elif edicion == "wb315-perfiles-v1":
        if seleccion.get("variant") != "perfil-ll-v1" or seleccion.get("run_id") != run_id:
            raise ValueError("el paquete no corresponde al perfil de la copia")
    elif seleccion != {"variant": representativa.VARIANTE}:
        raise ValueError("la edición física exige la lista representativa")
    return sello


def admitir(raiz: pathlib.Path, run_id: str, *, frozen: bool, executable: pathlib.Path) -> Sesion:
    sello = _sello_de_instalacion(raiz, run_id, frozen=frozen, executable=executable)
    return Sesion(raiz, run_id, portable.Salida(raiz, run_id, str(uuid.uuid4())), sello)


def revalidar(raiz: pathlib.Path, run_id: str, *, frozen: bool, executable: pathlib.Path) -> None:
    """Releer la edición original al cierre, sin emitir una segunda solicitud de lanzamiento."""
    sesion = actual()
    if sesion is None:
        raise ValueError("falta la sesión física original")
    sesion.exigir_lanzamiento(raiz, run_id)
    if sesion.sello != _sello_de_instalacion(raiz, run_id, frozen=frozen, executable=executable):
        raise ValueError("cambió el manifiesto de la edición física")


def perfil_del_lanzador(sesion: Sesion, run: pathlib.Path) -> pathlib.Path:
    """Perfil propio de MO2 y sus cachés, separado de los cinco destinos transaccionales de WB."""
    sesion.exigir_lanzamiento(sesion.raiz, run.name)
    if sesion is not actual() or run != sesion.raiz / "runs" / sesion.run_id:
        raise ValueError("la corrida no pertenece al lanzador")
    base = sesion.exigir(sesion.raiz / "instances" / sesion.run_id / "launcher")
    base.mkdir(exist_ok=False)
    for sub in (
        "home",
        "local",
        "roaming",
        "temp",
        "cache",
        "home/Documents",
        "home/Desktop",
        "home/Downloads",
        "home/AppData",
        "home/AppData/Local",
        "home/AppData/Roaming",
        "home/AppData/LocalLow",
    ):
        sesion.exigir(base / sub).mkdir(exist_ok=False)
    return base


def cerrar_lanzador(proceso: subprocess.Popen[bytes] | None, salida: portable.Salida) -> None:
    """MO2 sale desde su propio hilo Qt, sólo sin trabajos vivos. Nunca forzar su cierre."""
    if proceso is None or proceso.poll() is not None:
        raise OSError("MO2 no estaba en ejecución al solicitar la salida normal")
    salida.solicitar()
    if proceso.wait(timeout=30) != 0 or not salida.confirmada():
        raise OSError("MO2 no confirmó una salida normal")
