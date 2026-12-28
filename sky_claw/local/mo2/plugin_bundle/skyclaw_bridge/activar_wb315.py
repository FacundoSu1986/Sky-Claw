"""Dos comandos del Panel WB315. Sólo el segundo puede habilitar un mod fijo.

Los métodos de IOrganizer se invocan en Qt. Esta parte del puente no abre las
listas para escritura ni recibe rutas físicas o nombres de mod del controlador.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from . import orden_loot, portable, vista_activa, vista_stock

MOD = "Sky-Claw WB315"
PREVER = "prever_wb315"
ACTIVAR = "activar_wb315"
_LIMITE_NS = 30_000_000_000
_ERRORES = (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError)
_LISTAS = ("modlist.txt", "plugins.txt", "loadorder.txt")


@dataclass(frozen=True)
class Cambio:
    job_id: str
    antes: str
    despues: str
    esp: str
    listas: str
    sesion: str

    def __post_init__(self) -> None:
        orden_loot._exigir(self.job_id, self.antes, self.despues)
        if any(
            not isinstance(v, str) or not re.fullmatch("[a-f0-9]{64}", v) for v in (self.esp, self.listas, self.sesion)
        ):
            raise ValueError("Faltan huellas de la operación de WB315.")


def huella_listas(foto: Mapping[str, bytes | None]) -> str:
    h = hashlib.sha256()
    for n in _LISTAS:
        datos = foto[n]
        if not datos or len(datos) > 1024**2:
            raise ValueError("Se necesitan las tres listas completas.")
        h.update(hashlib.sha256(datos).digest())
    return h.hexdigest()


def solicitud(
    ident: str, perfil: str, rutas: list[str], cambio: Cambio, *, nombre_salida: str, prever: bool, plazo: float
) -> dict[str, Any]:
    # Sólo validación en el emisor. El nombre no viaja en el mensaje de activación.
    if type(prever) is not bool or any(n.casefold() == nombre_salida.casefold() for n in rutas):
        raise ValueError("Solicitud de salida WB315 inválida.")
    vista_activa._lotes([*rutas, nombre_salida])
    return {
        **vista_activa.consulta(ident, perfil, rutas),
        "type": PREVER if prever else ACTIVAR,
        "cambio": asdict(cambio),
        "vence_ns": time.monotonic_ns() + min(int(plazo * 1e9), _LIMITE_NS),
    }


def _listas(mo: Path, perfil: str, *, registrado: bool) -> str:
    foto = {}
    for nombre in _LISTAS:
        p = portable.regular(mo / "profiles" / perfil / nombre)
        if not p.is_file() or p.stat().st_size > 1024**2:
            raise ValueError("No se pudo leer una lista del perfil.")
        datos = p.read_bytes()
        if registrado and nombre == "modlist.txt":
            # En la primera recarga MO2 puede haber guardado el nuevo mod, apagado.
            datos = b"".join(f for f in datos.splitlines(keepends=True) if f.rstrip(b"\r\n") != ("-" + MOD).encode())
        foto[nombre] = datos
    return huella_listas(foto)


def carpeta_salida(mo: Path) -> Path:
    """Único destino en la instancia portable. Las raíces del INI se verifican aparte."""
    return portable.regular(mo / "mods" / MOD)


def nombre_acreditado(mo: Path, perfil: str, huella: str) -> str:
    """Lee sólo el nombre que selló el Panel al preparar la copia portable."""
    ruta = portable.regular(mo.parent / "WB315/sesion.json")
    if not ruta.is_file():
        raise ValueError("Falta la sesión de WB315.")
    with ruta.open("rb") as f:
        datos = f.read(65537)
    if len(datos) > 65536 or hashlib.sha256(datos).hexdigest() != huella:
        raise ValueError("Cambió la sesión de WB315.")
    sesion = json.loads(datos)
    if not isinstance(sesion, dict) or sesion.get("version") != 1 or sesion.get("perfil") != perfil:
        raise ValueError("Sesión ajena al perfil de WB315.")
    nombre = vista_stock.validar_nombre(sesion.get("plugin_wb315"))
    if not nombre.endswith(".esp"):
        raise ValueError("La sesión no nombra un ESP.")
    return nombre


def _archivo(mo: Path, esperado: str, nombre: str) -> None:
    p = portable.regular(carpeta_salida(mo) / nombre)
    if not p.is_file() or {portable.regular(f).name for f in p.parent.iterdir()} not in (
        {nombre},
        {nombre, "meta.ini"},
    ):
        raise ValueError("Se esperaba un único ESP.")
    h = hashlib.sha256()
    with p.open("rb") as flujo:
        for bloque in iter(lambda: flujo.read(1024**2), b""):
            h.update(bloque)
    if h.hexdigest() != esperado:
        raise ValueError("Cambió el ESP publicado.")


def _activo(lista: Any) -> bool:
    # MOBase::IModList::STATE_ACTIVE. Las versiones de mobase exponen
    # ModStates como máscara entera o como objeto de enumeración.
    estado = lista.state(MOD)
    bits = getattr(estado, "value", estado)
    return bool(int(bits) & 0x02)


def atender(
    mensaje: Mapping[str, Any],
    mo: Path,
    organizador: Any,
    permiso: Callable[[str, str, bool], bool] | None,
    vigente: Callable[[], bool],
    enviar: Callable[[dict[str, Any]], None],
    aplazar: Callable[[Callable[[], None]], None],
) -> None:
    """Recarga → alta deshabilitada → setActive → guardar y volver a observar."""
    consulta = {k: mensaje.get(k) for k in ("protocol_version", "wb315")}
    consulta["type"] = "health"
    listo = False

    def terminar(respuesta: dict[str, Any] | None = None) -> None:
        nonlocal listo
        if not listo:
            listo = True
            enviar(respuesta or vista_activa.responder(consulta, mo, None))

    def comprobar() -> None:
        restante = vence - time.monotonic_ns()
        if (
            not 0 < restante <= _LIMITE_NS
            or not vigente()
            or vista_activa._comprobar(organizador, mo, perfil) != mo.parent / "Skyrim SE"
            or nombre_acreditado(mo, perfil, cambio.sesion) != nombre
        ):
            raise ValueError("Sesión de activación no vigente.")

    def observar() -> None:
        if listo:
            return
        try:
            comprobar()
            _archivo(mo, cambio.esp, nombre)
            viva = vista_activa.consulta(datos["id"], perfil, [*datos["rutas"], nombre])
            respuesta = vista_activa.responder(viva, mo, organizador)
            comprobar()
            if respuesta["wb315"]["huella"] != cambio.despues or not _activo(organizador.modList()):
                raise ValueError("Vista posterior incompatible.")
            terminar(respuesta)
        except _ERRORES:
            terminar()

    def recargar(guardar: bool, siguiente: Callable[[], None]) -> None:
        notificado = False
        iniciada = False

        def aviso() -> None:
            nonlocal notificado
            if listo or notificado:
                return
            notificado = True
            if not iniciada:
                terminar()
                return
            # MO2 anuncia el refresco ANTES de recalcular los plugins.
            try:
                aplazar(siguiente)
            except _ERRORES:
                terminar()

        if organizador.onNextRefresh(aviso, False) is not True or listo:
            raise ValueError("No se pudo contratar la notificación de MO2.")
        comprobar()
        iniciada = True
        organizador.refresh(guardar)

    def habilitar() -> None:
        if listo:
            return
        try:
            comprobar()
            lista = organizador.modList()
            _archivo(mo, cambio.esp, nombre)
            if (
                list(lista.allMods()).count(MOD) != 1
                or _activo(lista)
                or _listas(mo, perfil, registrado=True) != cambio.listas
                or vista_activa.responder(consulta, mo, organizador)["wb315"]["huella"] != cambio.antes
            ):
                raise ValueError("La vista cambió al descubrir el mod.")
            comprobar()
            if lista.setActive(MOD, True) is not True or not _activo(lista):
                raise ValueError("MO2 no habilitó el mod.")
            recargar(True, observar)
        except _ERRORES:
            terminar()

    try:
        if (
            set(mensaje) != {*consulta, "cambio", "vence_ns"}
            or mensaje["type"] not in (PREVER, ACTIVAR)
            or organizador is None
            or permiso is None
            or mo.name != "MO2"
        ):
            terminar()
            return
        cambio = Cambio(**mensaje["cambio"])
        datos = mensaje["wb315"]
        perfil = vista_stock.validar_nombre(datos["perfil"])
        nombre = nombre_acreditado(mo, perfil, cambio.sesion)
        vista_activa._lotes([*datos["rutas"], nombre])
        vence = mensaje["vence_ns"]
        if type(vence) is not int:
            raise ValueError("Plazo de activación inválido.")
        comprobar()
        respuesta = vista_activa.responder(consulta, mo, organizador)
        lista = organizador.modList()
        if (
            respuesta["wb315"]["huella"] != cambio.antes
            or _listas(mo, perfil, registrado=False) != cambio.listas
            or any(n.casefold() == MOD.casefold() for n in lista.allMods())
            or not all(
                callable(f) for f in (lista.setActive, lista.state, organizador.refresh, organizador.onNextRefresh)
            )
        ):
            raise ValueError("MO2 no admite la operación solicitada.")
        prever = mensaje["type"] == PREVER
        if prever:
            if carpeta_salida(mo).exists():
                raise ValueError("El mod ya existe.")
        else:
            _archivo(mo, cambio.esp, nombre)
        comprobar()
        if not permiso(cambio.job_id, perfil, not prever):
            raise ValueError("LOOT ya no corresponde a esta sesión.")
        if prever:
            terminar(respuesta)
        else:
            recargar(False, habilitar)
    except _ERRORES:
        terminar()
