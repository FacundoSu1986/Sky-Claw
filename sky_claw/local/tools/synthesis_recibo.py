"""Identidad de la salida de Synthesis por grupo, dentro del mismo rollback que sus ESP.

Cada recibo es un archivo oculto para MO2. El nombre sólo depende del grupo y no se
leen rutas del JSON. Un lote parcial reemplaza sólo los recibos de sus grupos.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import stat
import tempfile
from collections.abc import Sequence

from sky_claw.app.security.links import link_kind_or_raise, reject_unclassified_reparse_point
from sky_claw.local.tools.grass_salida_dag import capturas_sin_cache_propia
from sky_claw.local.tools.stage_readiness import (
    OUTPUTS_MODS_POSTERIORES,
    OUTPUTS_PLUGINS_POSTERIORES,
    _leer_archivo,
    capturar_perfil,
    huella_de_captura,
    nombres_de_salida_synthesis,
)
from sky_claw.local.tools.synthesis_activacion import agrupar_salidas

_ESQUEMA = "skyclaw/synthesis/v1"


def _ruta(raiz: pathlib.Path, grupo: str) -> pathlib.Path:
    clave = hashlib.sha256(grupo.lower().encode("utf-8")).hexdigest()[:24]
    return raiz / f".skyclaw-synthesis-{clave}.json.mohidden"


def _sha256(ruta: pathlib.Path) -> str:
    """Hash por bloques, rechazando enlaces y archivos sustituidos mientras se leen."""
    inicio = ruta.lstat()
    reject_unclassified_reparse_point(ruta, inicio)
    if not stat.S_ISREG(inicio.st_mode) or link_kind_or_raise(ruta) is not None:
        raise ValueError(f"Archivo no regular en la publicación de Synthesis: {ruta}")
    with ruta.open("rb") as archivo:
        if not os.path.samestat(inicio, os.fstat(archivo.fileno())):
            raise ValueError(f"El archivo de Synthesis cambió al abrirlo: {ruta.name}")
        huella = hashlib.file_digest(archivo, "sha256").hexdigest()
    fin = ruta.lstat()
    if not os.path.samestat(inicio, fin) or (inicio.st_size, inicio.st_mtime_ns) != (fin.st_size, fin.st_mtime_ns):
        raise ValueError(f"El archivo de Synthesis cambió durante la lectura: {ruta.name}")
    return huella


def _entradas(captura: dict[str, bytes | None], grupos: Sequence[str]) -> str:
    salidas = nombres_de_salida_synthesis((captura,), grupos)
    return huella_de_captura(
        captura, outputs_plugins=(*OUTPUTS_PLUGINS_POSTERIORES, *salidas), outputs_mods=OUTPUTS_MODS_POSTERIORES
    )


def _perfil(perfil: pathlib.Path) -> str:
    return hashlib.sha256(str(perfil.resolve()).lower().encode("utf-8")).hexdigest()


def _identidad_de_settings(ruta: pathlib.Path) -> str:
    """Sólo una huella. Nunca se abre una ruta indicada por un recibo."""
    return hashlib.sha256(os.path.normcase(os.path.abspath(ruta)).encode("utf-8")).hexdigest()


def _guardar(destino: pathlib.Path, datos: bytes) -> None:
    """Reemplazo atómico dentro del clon o de la raíz cubierta por DirectoryRollback."""
    if link_kind_or_raise(destino) is not None:
        raise ValueError(f"El recibo de Synthesis es un enlace: {destino}")
    temporal: pathlib.Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=destino.parent, suffix=".mohidden", delete=False) as archivo:
            temporal = pathlib.Path(archivo.name)
            archivo.write(datos)
            archivo.flush()
            os.fsync(archivo.fileno())
        os.replace(temporal, destino)
    finally:
        if temporal is not None:
            temporal.unlink(missing_ok=True)


def guardar_recibos_synthesis(
    salidas: tuple[pathlib.Path, ...],
    perfil: pathlib.Path,
    captura: dict[str, bytes | None],
    perfil_synthesis: str,
    settings_sha256: str,
    grupos_del_perfil: tuple[str, ...],
    settings_path: pathlib.Path | None = None,
    mods_dir: object = None,
) -> None:
    """El servicio llama dentro del lock, con el lote validado y antes de confirmar la publicación."""
    if capturar_perfil(perfil) != captura:
        raise ValueError("El perfil de MO2 cambió durante la generación de Synthesis")
    archivos = {ruta.name.lower(): ruta for ruta in salidas}
    grupos = agrupar_salidas([ruta.name for ruta in salidas])
    # Una corrida parcial reemplaza sólo sus grupos. Los ESP de los otros grupos
    # habilitados siguen siendo salidas, igual que al verificar el perfil completo.
    (comparada,) = capturas_sin_cache_propia(perfil, captura, mods_dir=mods_dir)
    entradas = _entradas(comparada, grupos_del_perfil)
    for grupo, miembros in grupos.items():
        datos = {
            "esquema": _ESQUEMA,
            "perfil": _perfil(perfil),
            "perfil_synthesis": perfil_synthesis.strip(),
            "entradas": entradas,
            "settings": settings_sha256,
            "salidas": {nombre.lower(): _sha256(archivos[nombre.lower()]) for _, nombre in miembros},
        }
        if settings_path is not None:
            datos["ruta_settings_sha256"] = _identidad_de_settings(settings_path)
        _guardar(_ruta(salidas[0].parent, grupo), json.dumps(datos, sort_keys=True).encode("utf-8"))
    # Hashear un lote grande puede llevar segundos. Seguir dentro del rollback si
    # MO2 escribió el perfil mientras se leían los ESP o se publicaban los recibos.
    if capturar_perfil(perfil) != captura:
        raise ValueError("El perfil de MO2 cambió al publicar los recibos de Synthesis")


def verificar_recibos_synthesis(
    *,
    ganadores: dict[str, pathlib.Path],
    salidas: Sequence[str],
    perfil: pathlib.Path,
    captura: dict[str, bytes | None],
    perfil_synthesis: str,
    settings: pathlib.Path | None,
    raiz_administrada: pathlib.Path | None,
    obligatorio: bool,
    mods_dir: pathlib.Path | None = None,
) -> None:
    """Recalcula la identidad por grupo sobre la misma captura que sustenta el resto del guard."""
    grupos = agrupar_salidas(salidas)
    # Un recibo v1 anterior puede incluir la fila. Su identidad exacta sigue siendo válida.
    entradas = _entradas(captura, tuple(grupos))
    alternativas = {entradas}
    (comparada,) = capturas_sin_cache_propia(perfil, captura, mods_dir=mods_dir)
    if comparada is not captura:
        alternativas.add(_entradas(comparada, tuple(grupos)))
    sha_settings = None
    for grupo, miembros in grupos.items():
        archivos = [ganadores[nombre.lower()] for _, nombre in miembros]
        raiz = archivos[0].parent
        destino = _ruta(raiz, grupo)
        try:
            info = destino.lstat()
        except FileNotFoundError:
            if not obligatorio:
                # Una copia externa sin recibo es admisible en un perfil histórico.
                # Desactivar el mod administrado no debe convertir su sombra en un éxito.
                if raiz_administrada is None:
                    continue
                try:
                    _ruta(raiz_administrada, grupo).lstat()
                except FileNotFoundError:
                    continue
                raise ValueError(f"La salida administrada de {grupo}.esp está desactivada en MO2") from None
            raise FileNotFoundError(f"Falta el recibo de {grupo}.esp. Volvé a ejecutar Synthesis.") from None
        reject_unclassified_reparse_point(destino, info)
        if info.st_size > 1024 * 1024:
            raise ValueError(f"Recibo de Synthesis demasiado grande para {grupo}.esp")
        contenido = _leer_archivo(destino, obligatorio=True)
        try:
            datos = json.loads(contenido or b"")
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"Recibo ilegible para {grupo}.esp. Volvé a ejecutar Synthesis.") from exc
        if not isinstance(datos, dict) or datos.get("esquema") != _ESQUEMA:
            raise ValueError(f"Recibo inválido para {grupo}.esp")
        if datos.get("perfil") != _perfil(perfil) or datos.get("perfil_synthesis") != perfil_synthesis:
            raise ValueError(f"{grupo}.esp fue generado para otro perfil. Volvé a ejecutar Synthesis.")
        if not isinstance(datos.get("entradas"), str) or datos["entradas"] not in alternativas:
            raise ValueError(f"Cambiaron las entradas de {grupo}.esp. Volvé a ejecutar Synthesis.")
        if settings is None:
            raise ValueError(
                f"No se puede comprobar PipelineSettings.json de {grupo}.esp. "
                "Configurá SYNTHESIS_PIPELINE_SETTINGS con la ruta usada al generar el parche."
            )
        if "ruta_settings_sha256" in datos and datos["ruta_settings_sha256"] != _identidad_de_settings(settings):
            raise ValueError(f"Se usó otro PipelineSettings.json para generar {grupo}.esp")
        sha_settings = sha_settings or _sha256(settings)
        if datos.get("settings") != sha_settings:
            raise ValueError(f"Cambió PipelineSettings.json desde que se generó {grupo}.esp")
        if any(ruta.parent != raiz for ruta in archivos) or datos.get("salidas") != {
            ruta.name.lower(): _sha256(ruta) for ruta in archivos
        }:
            raise ValueError(f"{grupo}.esp o sus splits difieren de la última publicación de Synthesis")
