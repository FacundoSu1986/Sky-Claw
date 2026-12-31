"""Arranque de la GUI de lectura en una copia portable, sin kits de laboratorio.

La preparación sólo instala el puente mediante el ejecutable congelado. El
comprobante local detecta cambios entre aperturas. No concede la aprobación
de un cálculo ni reemplaza al broker, al orden de LOOT o al diario.
"""

from __future__ import annotations

import asyncio
import configparser
import contextlib
import hashlib
import json
import os
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from sky_claw.app.security.links import exigir_arbol_copiable_sin_reparse, iter_archivos_propios
from sky_claw.local.loot import masterlist_provision as loot
from sky_claw.local.loot.binary_version import LootBinaryVersionError, read_loot_binary_version
from sky_claw.local.loot.data_root import resolve_loot_data_path
from sky_claw.local.loot.masterlist_provision import MasterlistFetcher
from sky_claw.local.mo2 import wb315_externo as externo
from sky_claw.local.mo2 import wb315_perfil as perfiles
from sky_claw.local.mo2 import wb315_salida as salida
from sky_claw.local.mo2 import wb315_sesion as sesion
from sky_claw.local.mo2.bridge_bundle import digest_del_bundle_del_producto
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.protocol import bundle_digest
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.vista_stock import validar_nombre
from sky_claw.local.mo2.vfs_broker import vfs_instance_id
from sky_claw.local.mo2.vfs_contracts import VFS_PROTOCOL_VERSION
from sky_claw.local.mo2.wb315_candidate_lab import digest
from sky_claw.local.mo2.wb315_preparacion import _directorio_usuario, _nuevo, estado_puente_copia
from sky_claw.local.mo2.wrye_bash_contract import _path
from sky_claw.local.tools.stage_readiness import capturar_perfil
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME

_JUEGO = "Skyrim Special Edition"
_VERSION_LOOT = "0.29.2"
_PUENTE = "skyclaw_bridge"
_TOPE_JSON = 65536
#: Cada construcción suma 166 caracteres a la ruta de la copia y Windows corta las rutas en 260.
_LARGO_MAXIMO = 80
_COMPONENTES = (
    "MO2/ModOrganizer.exe",
    "MO2/portable.txt",
    "MO2/ModOrganizer.ini",
    "Skyrim SE/SkyrimSE.exe",
    "LOOT/LOOT.exe",
)
#: Lo que no viene en ninguna descarga. Sin ``portable.txt``, ese MO2 puede abrir la instancia de siempre.
_COMO_CREARLO = {
    "MO2/portable.txt": (
        " Antes de abrir ese MO2, creá ahí un documento de texto vacío llamado portable.txt para que use sólo su "
        "carpeta. Si Windows no muestra las extensiones, escribí sólo portable."
    ),
    "MO2/ModOrganizer.ini": " Abrí una vez el MO2 de la copia, elegí el Skyrim de la copia y cerralo.",
}
_CARPETAS_AFUERA = (
    "La copia de MO2 usa carpetas que están fuera de ella. Abrila, entrá en Settings, sección Paths, dejá todas las "
    "carpetas dentro de la copia y cerrala."
)
_ELEGIR_PERFIL = "Abrí la copia de MO2, elegí tu perfil y cerrala. No se encontró el que figura en su configuración."
_LISTA_VIEJA = (
    "La lista de plugins del perfil no coincide con los archivos de la copia. Abrí su MO2, pulsá F5, revisá que no "
    "falte ningún mod y cerralo."
)
#: La salida cuando el perfil queda fuera de lo que esta receta puede comprobar.
_ASISTIDA = " Para este perfil usá «Crear Parche» en tu Panel de siempre."
#: Cómo corregir en MO2 lo que detectan las comprobaciones compartidas. La clave es el mensaje de cada una.
_CORRECCIONES = {
    "INI cambió las raíces físicas de la instancia preparada": _CARPETAS_AFUERA,
    "la receta preparada no admite redirects adicionales de directorios MO2": _CARPETAS_AFUERA,
    "Los componentes de MO2 no coinciden con la versión original admitida.": (
        "La copia necesita Mod Organizer 2.5.2 original. Instalá esa versión en la carpeta «MO2» de la copia."
    ),
    "gamePath de MO2 no coincide con la corrida": (
        "La copia de MO2 todavía administra otro Skyrim. Abrila, entrá en Settings, sección Paths, elegí en Managed "
        "Game el SkyrimSE.exe de la copia y cerrala."
    ),
    "perfil de MO2 ausente o ambiguo": _ELEGIR_PERFIL,
    "Activá los INI locales en el perfil de la copia.": (
        "El perfil de la copia necesita sus propios INI. En MO2, abrí Profiles, marcá «Use profile-specific Game INI "
        "Files» y cerrá MO2."
    ),
    "La copia de WB315 requiere Overwrite vacío.": (
        "La copia necesita Overwrite vacío. Pasá a un mod, desde MO2, los archivos de «MO2/overwrite» o vacialo."
    ),
    "Hay otro proveedor del parche o el destino de WB315 es ambiguo.": (
        "La copia ya tiene un Bashed Patch o un mod «Sky-Claw WB315», aunque esté apagado. Quitalo de la copia."
    ),
    "Comprobá [Launcher] y bEnableFileSelection=1 en el Skyrim.ini de la copia.": (
        "Abrí con el Bloc de notas el Skyrim.ini de tu perfil, que está en «MO2/profiles» de la copia. Debajo de "
        "[Launcher] tiene que decir bEnableFileSelection=1. Si no está [Launcher], agregá las dos líneas al final."
    ),
    "Los plugins del perfil y los archivos disponibles difieren.": _LISTA_VIEJA,
    "Revisá el orden y la activación en MO2. El perfil debe concordar con los primarios de Skyrim.ccc.": (
        f"{_LISTA_VIEJA} Si sigue igual, este Skyrim no está actualizado o tiene contenido de Creation Club que el "
        f"parche automático todavía no admite.{_ASISTIDA}"
    ),
    "Esta edición sólo ha sido probada con tablas en inglés.": (
        f"Este perfil usa Skyrim en otro idioma y el parche automático sólo admite inglés.{_ASISTIDA}"
    ),
    **dict.fromkeys(
        (
            "El BSA de idioma no corresponde a una edición verificada.",
            "El BSA de interfaz no está declarado en los INI del perfil elegido.",
            "Hay una segunda fuente para las tablas de idioma de Survival Mode.",
            "Se encontró una tabla de idioma ambigua.",
            "Se necesita el archivo de idioma admitido de Survival Mode.",
            "Tabla de idioma sin correspondencia independiente",
        ),
        f"Los archivos de idioma de esta copia no son los que el parche automático puede comprobar.{_ASISTIDA}",
    ),
    "datos de Bash externos, parche u ocultación sin correspondencia demostrada": (
        "Un mod activo de la copia trae datos propios de Wrye Bash («BashTags» o «Bash Patches»), otro parche o un "
        f"archivo «.ghost». El parche automático todavía no los admite.{_ASISTIDA}"
    ),
}


@dataclass(frozen=True, slots=True)
class Solicitud:
    copia: str
    perfil: str
    sky_claw: str
    auxiliar: str


@dataclass(frozen=True, slots=True)
class Lanzamiento:
    comando: tuple[str, ...]
    directorio: Path
    entorno: dict[str, str]
    huella_sesion: str = ""


@dataclass(frozen=True, slots=True)
class Revision:
    """Lo que se sabe de una copia sin el auxiliar ni el programa. Los totales sólo se cuentan al revisarla entera."""

    raiz: Path
    perfil: str
    situacion: Literal["nueva", "incompleta", "preparada"]
    mods: int = 0
    activos: int = 0


@dataclass(frozen=True, slots=True)
class Preparada:
    """Con qué se preparó una copia, según su comprobante. No está verificado hasta que ese programa la abra."""

    raiz: Path
    perfil: str
    auxiliar: str
    programa: Path
    huella: str


@dataclass(frozen=True, slots=True)
class _Plan:
    datos: sesion.DatosCopiaLanzable
    auxiliar: Path
    listas: Path
    version: str
    huella_sesion: str = ""

    @property
    def privado(self) -> Path:
        return self.datos.controller.parent

    @property
    def config(self) -> Path:
        return _config(self.datos)

    @property
    def plugin(self) -> Path:
        return self.datos.mo2_root / "plugins" / _PUENTE

    @property
    def broker(self) -> Path:
        return estado_puente_copia(self.datos.controller, self.datos.mo2_root, self.datos.ident)

    def lanzamiento(self, *cmd: str, organizador: bool = False, manual: bool = False) -> Lanzamiento:
        return _lanzamiento(self.datos, *cmd, organizador=organizador, manual=manual, huella=self.huella_sesion)


def _lanzamiento(
    d: sesion.DatosCopiaLanzable, *cmd: str, organizador: bool = False, manual: bool = False, huella: str = ""
) -> Lanzamiento:
    base = d.controller.parent / "organizador" if organizador else d.controller
    datos = replace(d, controller=base)
    env = sesion.entorno_sesion_aislada(datos.raiz, datos=datos, heredar_sin_navegador=False)
    env.update(
        SKYCLAW_ISOLATED_MACHINE_ID=datos.ident,
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONNOUSERSITE="1",
        PYTHONUTF8="1",
        XDG_CACHE_HOME=str(base / "cache"),
        XDG_CONFIG_HOME=str(base / "home"),
        XDG_DATA_HOME=str(base / "home"),
    )
    if manual:
        env["SKY_CLAW_GUI_NO_BROWSER"] = "1"
    for nombre in ("HOME", "TEMP", "APPDATA", "LOCALAPPDATA", "XDG_CACHE_HOME"):
        if not _path(env[nombre]).is_dir():
            raise ValueError("La sesión perdió una de las carpetas privadas.")
    return Lanzamiento(cmd, datos.mo2_root if organizador else base, env, huella)


def exigir_proceso_privado(copia: Path, perfil: str) -> None:
    """Este proceso debe ser el que lanzó ``delegar``. Si no, usaría la configuración y las cuentas de la persona."""
    esperado = _lanzamiento(_datos(_path(copia), perfil, Path()))
    heredadas = {"PATH", *sesion._VARS_SISTEMA}
    propias = {k: v for k, v in esperado.entorno.items() if k not in heredadas}
    if Path.cwd() != esperado.directorio or any(os.environ.get(k) != v for k, v in propias.items()):
        raise ValueError("Esta copia se abre desde el asistente de Sky-Claw.")


def _copia_fisica(carpeta: Path) -> None:
    try:
        exigir_arbol_copiable_sin_reparse(carpeta)
    except OSError as exc:
        raise ValueError(f"«{carpeta.name}» tiene enlaces o archivos que no se pueden revisar. {exc}") from exc
    compartido = next((p for p, st in iter_archivos_propios(carpeta) if st.st_nlink != 1), None)
    if compartido is not None:
        raise ValueError(
            f"«{compartido.relative_to(carpeta.parent)}» está compartido con otra carpeta por un enlace duro. "
            "Se necesita una copia física."
        )


def _componentes(raiz: Path, *, nueva: bool) -> str:
    """Un mensaje por problema, con el nombre de lo que hay que corregir. Devuelve la versión de LOOT."""
    if not raiz.is_dir() or raiz.parent == raiz:
        raise ValueError("Elegí la carpeta de la copia. No puede ser una unidad entera.")
    if nueva and len(str(raiz)) > _LARGO_MAXIMO:
        raise ValueError(
            f"La ruta de la copia es muy larga. Usá hasta {_LARGO_MAXIMO} caracteres, por ejemplo D:\\WB\\Copia."
        )
    presentes = {p.name for p in raiz.iterdir()}
    if nueva and "WB315" in presentes:
        raise ValueError("Esta copia ya tiene una carpeta WB315. Cada copia se prepara una sola vez.")
    esperadas = ("MO2", "Skyrim SE", "LOOT", *(() if nueva else ("WB315",)))
    for nombre in esperadas:
        if nombre not in presentes:
            raise ValueError(f"En la copia falta «{nombre}». La carpeta debe llamarse exactamente así.")
    if sobra := sorted(presentes.difference(esperadas)):
        raise ValueError(f"Quitá «{sobra[0]}» de la copia. Sólo puede contener MO2, Skyrim SE y LOOT.")
    for archivo in _COMPONENTES:
        try:
            ruta = _path(raiz / archivo)
        except ValueError as exc:
            raise ValueError(f"«{archivo}» es un enlace o está compartido. Copiá los archivos reales.") from exc
        if not ruta.is_file():
            raise ValueError(f"En la copia falta «{archivo}».{_COMO_CREARLO.get(archivo, '')}")
    if not _path(raiz / "MO2/plugins").is_dir():
        raise ValueError("En la copia falta la carpeta «MO2/plugins».")
    for nombre in ("MO2", "Skyrim SE", "LOOT"):
        _copia_fisica(_path(raiz / nombre))
    try:
        version = read_loot_binary_version(_path(raiz / "LOOT/LOOT.exe"))
    except LootBinaryVersionError as exc:
        raise ValueError(
            f"No se pudo leer la versión de «LOOT/LOOT.exe». La copia necesita LOOT independiente {_VERSION_LOOT}."
        ) from exc
    if version != _VERSION_LOOT:
        raise ValueError(f"La copia tiene LOOT {version}. Esta receta requiere LOOT independiente {_VERSION_LOOT}.")
    return version


def _datos(raiz: Path, perfil: str, exe: Path) -> sesion.DatosCopiaLanzable:
    """Las rutas de una sesión salen de la copia. Nunca de su comprobante ni de los argumentos."""
    mo, privado = _path(raiz / "MO2"), _path(raiz / "WB315")
    admin = privado / "admin"
    return sesion.DatosCopiaLanzable(
        raiz,
        vfs_instance_id(mo),
        perfil,
        exe,
        privado / "control",
        mo,
        _path(raiz / "Skyrim SE"),
        admin / "mod_registry.db",
        admin / "staging",
        admin / "tools",
        _path(raiz / "LOOT/LOOT.exe"),
    )


def _perfil(
    d: sesion.DatosCopiaLanzable, *, reabrir: bool = False, reconciliar: bool = False
) -> externo.InventarioPerfil | salida.VistaPublicada:
    mo = d.mo2_root
    carpeta = perfiles.carpeta(mo, d.perfil)
    config = configparser.ConfigParser(interpolation=None)
    config.read_string(_path(carpeta / "settings.ini").read_text("utf-8-sig"))
    if not config.getboolean("General", "LocalSettings", fallback=False):
        raise ValueError("Activá los INI locales en el perfil de la copia.")
    if not externo.ini_para_ordenar(mo, d.perfil):
        raise ValueError("Comprobá [Launcher] y bEnableFileSelection=1 en el Skyrim.ini de la copia.")
    if reabrir:
        almacen = salida.almacen_copia(mo)
        clave = salida.clave_de(carpeta, d.skyrim_path)
        if not almacen.disponible_wb315(clave):
            foto = capturar_perfil(carpeta)
            # Una activación sin recibo sólo se reconcilia sobre la foto exacta de su commit.
            if reconciliar and (pendiente := almacen.pendiente_wb315(clave)) is not None:
                return salida.inspeccionar(mo, d.skyrim_path, carpeta, pendiente, foto)
            recibo = almacen.leer_recibo(clave)
            if recibo is None or recibo.wb315 is None or recibo.captura is None:
                raise ValueError("Activación incompleta o recibo ajeno. Conservá la copia para reconciliarla.")
            publicada = salida.inspeccionar(mo, d.skyrim_path, carpeta, recibo.wb315, recibo.captura, actual=foto)
            if almacen.leer_recibo(clave) != recibo:
                raise ValueError("Cambió el recibo durante la apertura de la copia.")
            return publicada
    salida.exigir_destino(mo, d.skyrim_path)
    # La lista puede estar desordenada. La previsión de las fusiones corresponde
    # al orden REAL posterior a LOOT, nunca a este chequeo previo en disco.
    vista = externo.inventario_perfil(mo, d.skyrim_path, d.perfil)
    externo.ini_del_perfil(mo, d.perfil, vista.entradas)
    externo.tablas_verificables(vista.orden.orden, vista.entradas)
    if BASHED_PATCH_NAME.lower() in vista.entradas:
        raise ValueError("La vista de esta copia ya contiene un Bashed Patch.")
    return vista


def _entrada(
    d: sesion.DatosCopiaLanzable, *, reabrir: bool = False, reconciliar: bool = False
) -> tuple[externo.InventarioPerfil | salida.VistaPublicada, Path]:
    """El perfil admitido y la carpeta de listas de LOOT que le corresponde."""
    try:
        externo.validar_instancia(d.mo2_root, d.skyrim_path, d.perfil)
        inventario = _perfil(d, reabrir=reabrir, reconciliar=reconciliar)
    except ValueError as exc:
        # Por el comienzo, porque un aviso puede sumar una frase. El tipo dice que se puede mostrar en pantalla.
        correccion = next((c for aviso, c in _CORRECCIONES.items() if str(exc).startswith(aviso)), None)
        if correccion is None:
            raise
        raise externo.DiagnosticoIncompletoError(correccion) from exc
    base = _path(d.controller / "home/.sky_claw/state/loot")
    listas = resolve_loot_data_path(
        instance_id=d.ident,
        profile=d.perfil,
        base_dir=base,
        game_path=d.skyrim_path,
        loot_exe=d.loot_exe,
        mods_dir=inventario.mods_dir,
        data_root=d.mo2_root,
    )
    if listas != _path(base / d.ident / d.perfil):
        raise ValueError("La ubicación de las listas no coincide con la sesión.")
    return inventario, listas


def _plan(s: Solicitud, *, nueva: bool, reabrir: bool = False, reconciliar: bool = False) -> _Plan:
    raiz, exe, aux = _path(s.copia), _path(s.sky_claw), _path(s.auxiliar)
    if exe.name.lower() != "skyclawapp.exe" or not exe.is_file():
        raise ValueError("Elegí el SkyClawApp.exe de esta versión.")
    if exe.is_relative_to(raiz) or aux.is_relative_to(raiz) or raiz.is_relative_to(aux):
        raise ValueError("Conservá Sky-Claw y el auxiliar fuera de la copia.")
    version = _componentes(raiz, nueva=nueva)
    externo.comprobar_auxiliar(aux)
    d = _datos(raiz, s.perfil, exe)
    _, listas = _entrada(d, reabrir=reabrir and not nueva, reconciliar=reconciliar and not nueva)
    plan = _Plan(d, aux, listas, version)
    if nueva and _path(plan.plugin).exists():
        raise ValueError("Esta copia ya tiene un puente. No se reemplazará.")
    return plan


def preparada(copia: str) -> Preparada | None:
    """Lee el comprobante sin darlo por válido. Quien abra la copia tiene que comprobarla entera."""
    raiz = _path(copia)
    ruta = _path(raiz / "WB315/sesion.json")
    if not ruta.exists():
        return None
    try:
        if ruta.stat().st_size > _TOPE_JSON:
            raise ValueError("comprobante demasiado grande")
        datos = json.loads(ruta.read_bytes())
        archivos = datos["archivos"]
        [programa] = [n for n in archivos if Path(n).name.lower() == "skyclawapp.exe"]
        huella = archivos[programa]
        if re.fullmatch("[0-9a-f]{64}", huella) is None:
            raise ValueError("huella inválida")
        return Preparada(raiz, validar_nombre(datos["perfil"]), str(_path(datos["auxiliar"])), _path(programa), huella)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ValueError("No se pudo leer el comprobante WB315\\sesion.json. Conservá la copia para revisión.") from exc


def _perfil_elegido(mo: Path) -> str:
    """El que MO2 tiene seleccionado. Elegirlo ahí evita escribir su nombre exacto."""
    ini = configparser.ConfigParser(interpolation=None)
    ini.read_string(_path(mo / "ModOrganizer.ini").read_text("utf-8-sig"))
    try:
        return perfiles.nombre_en_ini(ini.get("General", "selected_profile", fallback=""))
    except ValueError as exc:
        raise ValueError(_ELEGIR_PERFIL) from exc


def _por_apartar(raiz: Path) -> list[Path]:
    """Lo que encontraría ocupado una preparación. Falla si guarda una activación o el puente está en uso."""
    privado, plugins = raiz / "WB315", _path(raiz / "MO2/plugins")
    lista = []
    if os.path.lexists(privado):
        registro = salida.almacen_copia(raiz / "MO2").ruta
        try:
            limpio = not registro.exists() or json.loads(registro.read_bytes()) == {}
        except (OSError, ValueError):
            limpio = False
        if not limpio:
            raise ValueError("Esta copia ya registró una activación. Conservala con sus registros.")
        lista.append(privado)
    puente = plugins / _PUENTE
    if os.path.lexists(puente):
        try:
            datos = json.loads(_path(puente / "bridge_config.json").read_bytes())
            propio = datos["instance_id"] == vfs_instance_id(raiz / "MO2")
            en_uso = propio and not Path(datos["descriptor_path"]).is_relative_to(privado)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ValueError("No se pudo identificar el puente que ya tiene este MO2. Usá otra copia.") from exc
        if en_uso:
            raise ValueError("Otra sesión de Sky-Claw usa el puente de este MO2. Elegí una copia independiente.")
        lista.append(puente)
    restos = (p for p in plugins.iterdir() if re.fullmatch(rf"\.{_PUENTE}\.[0-9a-f]{{32}}\.(tmp|backup)", p.name))
    return [*lista, *sorted(restos)]


def revisar(copia: str) -> Revision:
    """Toda la comprobación que no necesita el auxiliar ni el programa. No escribe nada."""
    if (anterior := preparada(copia)) is not None:
        return Revision(anterior.raiz, anterior.perfil, "preparada")
    raiz = _path(copia)
    nueva = not os.path.lexists(raiz / "WB315")
    _componentes(raiz, nueva=nueva)
    perfil = _perfil_elegido(raiz / "MO2")
    inventario, _ = _entrada(_datos(raiz, perfil, Path()))
    assert isinstance(inventario, externo.InventarioPerfil)  # sólo una reapertura trae otra vista
    _por_apartar(raiz)
    return Revision(
        raiz, perfil, "nueva" if nueva else "incompleta", len(inventario.mods), len(inventario.orden.activos)
    )


def apartar(copia: str) -> Path | None:
    """Mueve al lado de la copia una preparación cortada o el puente de otra instalación. Nunca los borra."""
    from sky_claw.local.tools._dir_rollback import _fs_op_with_retry_sync

    revision = revisar(copia)
    if revision.situacion == "preparada":
        raise ValueError("Esta copia ya está preparada. Conservala con sus registros y usá otra para repetir.")
    pendientes = _por_apartar(revision.raiz)
    if not pendientes:
        return None
    destino = revision.raiz.with_name(f"{revision.raiz.name}-apartado-{uuid.uuid4().hex[:8]}")
    destino.mkdir()
    try:
        # La carpeta privada va primero. Windows no la mueve si algún programa la está usando.
        for p in pendientes:
            _fs_op_with_retry_sync(os.replace, p, destino / p.name)
    except OSError as exc:
        with contextlib.suppress(OSError):
            destino.rmdir()
        raise ValueError("Cerrá MO2, LOOT y los Sky-Claw de esta copia y volvé a intentar.") from exc
    return destino


def _config(d: sesion.DatosCopiaLanzable) -> Path:
    return d.controller / "home/.sky_claw/config.toml"


def _configuracion(d: sesion.DatosCopiaLanzable) -> bytes:
    datos = {
        "mo2_root": str(d.mo2_root),
        "skyrim_path": str(d.skyrim_path),
        "install_dir": str(d.install_dir),
        "loot_exe": str(d.loot_exe),
        "first_run": False,
        "llm_provider": "ollama",
        "loot_local_only": True,
    }
    etapa = {"mode": "headless_experimental", "operator_opt_in": True, "profile": d.perfil, "agent_opt_in": False}

    def bloque(valores: dict[str, object]) -> str:
        return "".join(f"{k} = {json.dumps(v, ensure_ascii=False)}\n" for k, v in valores.items())

    return (bloque(datos) + "\n[stage6]\n" + bloque(etapa)).encode()


def reponer_configuracion(s: Solicitud) -> None:
    """Vuelve el archivo que acredita el comprobante y el cambiado queda al lado. Falta comprobar la sesión entera.

    Los Ajustes de la copia usan otro archivo. Éste puede cambiar, por ejemplo, al instalar una herramienta.
    """
    d = _datos(_path(s.copia), s.perfil, Path())
    config, original = _path(_config(d)), _configuracion(d)
    if config.exists():
        if config.read_bytes() == original:
            return
        config.replace(config.with_name("config.anterior.toml"))
    _nuevo(config, original)


def _archivos(base: Path) -> tuple[Path, ...]:
    archivos = []
    for p in (loot.prelude_path(base), loot.masterlist_path(base, _JUEGO)):
        for archivo, tope in ((p, loot.MAX_MASTERLIST_BYTES), (p.with_name(p.name + ".skyclaw-source"), 2048)):
            if not 0 < _path(archivo).stat().st_size <= tope:
                raise ValueError("Falta una lista de LOOT o su origen no es válido.")
            archivos.append(archivo)
    return tuple(archivos)


def _proveer(base: Path, plan: _Plan, fetch: MasterlistFetcher | None, avisar: Callable[[str], None]) -> None:
    if fetch is None:
        _archivos(base)
    informe = asyncio.run(loot.provision_masterlist(base, game_folder=_JUEGO, loot_version=plan.version, fetch=fetch))
    for aviso in informe.avisos:
        avisar(aviso)


def _crear(plan: _Plan) -> None:
    d = plan.datos
    plan.privado.mkdir()
    org = plan.privado / "organizador"
    for p in (d.controller, org):
        _directorio_usuario(p)
    for p in (d.staging_dir, d.install_dir, plan.privado / "salida"):
        _path(p).mkdir(parents=True)
    perfil = perfiles.carpeta(d.mo2_root, d.perfil)
    for nombre in ("plugins.txt", "loadorder.txt", "Skyrim.ini", "SkyrimCustom.ini", "SkyrimPrefs.ini"):
        src = _path(perfil / nombre)
        if not src.exists() and nombre in ("SkyrimCustom.ini", "SkyrimPrefs.ini"):
            continue
        ruta = org / ("local" if nombre.endswith(".txt") else "home/Documents/My Games")
        _nuevo(ruta / _JUEGO / nombre, src.read_bytes())
    _nuevo(plan.config, _configuracion(d))


def _puente(plan: _Plan) -> None:
    d = plan.datos
    plugin = _path(plan.plugin)
    ruta = _path(plugin / "bridge_config.json")
    esperado = {
        "protocol_version": VFS_PROTOCOL_VERSION,
        "instance_id": d.ident,
        "worker_executable": str(d.exe),
        "worker_prefix": ["--vfs-worker"],
        "descriptor_path": str(plan.broker / f"{d.ident}.json"),
        "bundle_digest": digest_del_bundle_del_producto(),
    }
    if (
        ruta.stat().st_size > _TOPE_JSON
        or json.loads(ruta.read_bytes()) != esperado
        or bundle_digest(plugin) != esperado["bundle_digest"]
    ):
        raise ValueError("El puente no corresponde a esta versión, copia y ejecutable.")


def _recibo(plan: _Plan) -> bytes:
    d = plan.datos
    if _path(plan.config).read_bytes() != _configuracion(d):
        raise externo.DiagnosticoIncompletoError(
            "Cambió la configuración de esta copia. Cerrá su Panel y volvé a abrirla con el asistente."
        )
    if _path(plan.broker / f".{d.ident}.quarantine").exists():
        raise ValueError("Esta instancia está en cuarentena. Conservá la sesión para revisión.")
    for p in (d.staging_dir, d.install_dir, plan.privado / "salida"):
        if not _path(p).is_dir():
            raise ValueError("Falta una carpeta de la sesión.")
    return json.dumps(
        {
            "version": 1,
            "perfil": d.perfil,
            "instancia": d.ident,
            "auxiliar": str(plan.auxiliar),
            "plugin_wb315": BASHED_PATCH_NAME,
            "puente": digest_del_bundle_del_producto(),
            "archivos": {str(p): digest(_path(p)) for p in (d.exe, d.loot_exe, plan.config, *_archivos(plan.listas))},
        },
        sort_keys=True,
        ensure_ascii=False,
    ).encode()


def _publicar_comprobante(ruta: Path, datos: bytes) -> None:
    """Aparece entero o no aparece. Uno a medio escribir impediría retomar la preparación."""
    from sky_claw.local.tools._dir_rollback import _fs_op_with_retry_sync

    nuevo = ruta.with_name(ruta.name + ".nuevo")
    _nuevo(nuevo, datos)
    with nuevo.open("r+b") as archivo:
        os.fsync(archivo.fileno())
    # El antivirus puede tener abierto lo recién escrito. En Windows ``rename`` no reemplaza.
    _fs_op_with_retry_sync(os.rename, nuevo, _path(ruta))


def preparar(
    solicitud: Solicitud,
    *,
    instalar: Callable[[Lanzamiento], int],
    listas: str | None,
    descargar: MasterlistFetcher | None,
    avisar: Callable[[str], None] = print,
) -> None:
    """Generar el comprobante al final. Una preparación parcial nunca arranca la GUI."""
    if (listas is None) == (descargar is None):
        raise ValueError("Elegí un solo origen de listas para LOOT.")
    plan = _plan(solicitud, nueva=True)
    d = plan.datos
    programas = digest(d.exe), digest(d.loot_exe)
    if listas is not None:
        fuente = _path(listas)
        if fuente.is_relative_to(d.raiz) or d.raiz.is_relative_to(fuente):
            raise ValueError("Las listas previas deben venir de otra carpeta.")
        _proveer(fuente, plan, None, avisar)
    _crear(plan)
    if listas is not None:
        for origen in _archivos(fuente):
            destino = plan.listas / origen.relative_to(fuente)
            _nuevo(destino, origen.read_bytes())
            # Una copia anterior no recupera vigencia por el hecho de copiarse.
            fecha = origen.stat().st_mtime_ns
            os.utime(destino, ns=(fecha, fecha))
    _proveer(plan.listas, plan, descargar, avisar)

    if (
        _plan(solicitud, nueva=False) != plan
        or _path(plan.plugin).exists()
        or (digest(d.exe), digest(d.loot_exe)) != programas
    ):
        raise ValueError("La copia cambió antes de instalar el puente.")
    recibo = _recibo(plan)
    comando = plan.lanzamiento(str(d.exe), "--mode", "install-vfs-bridge", "--mo2-root", str(d.mo2_root))
    codigo = instalar(comando)
    if codigo != 0:
        raise ValueError(f"El instalador del puente terminó con código {codigo}. Conservá los registros.")
    _puente(plan)
    if recibo != _recibo(plan):
        raise ValueError("La sesión cambió durante la instalación.")
    _publicar_comprobante(plan.privado / "sesion.json", recibo)


def comprobar_sesion(solicitud: Solicitud, *, reconciliar: bool = False) -> _Plan:
    """Para reconciliar también se admite una reserva verificable, nunca para lanzar programas."""
    plan = _plan(solicitud, nueva=False, reabrir=True, reconciliar=reconciliar)
    _puente(plan)
    ruta = _path(plan.privado / "sesion.json")
    esperado = _recibo(plan)
    if ruta.stat().st_size > _TOPE_JSON or ruta.read_bytes() != esperado:
        raise ValueError("La sesión quedó incompleta o cambiaron los programas o las listas.")
    # El puente sólo acepta el nombre canónico de esta misma sesión comprobada.
    return replace(plan, huella_sesion=hashlib.sha256(esperado).hexdigest())


def abrir(solicitud: Solicitud, accion: str, *, manual: bool = False) -> Lanzamiento:
    """Volver a comparar identidades y construir el comando sin leer argumentos del recibo."""
    if accion not in {"mo2", "panel"} or (manual and accion != "panel"):
        raise ValueError("Elegí el Panel o MO2.")
    plan = comprobar_sesion(solicitud)
    d = plan.datos
    if accion == "mo2":
        return plan.lanzamiento(str(d.mo2_root / "ModOrganizer.exe"), organizador=True)
    args = sesion.construir_comando_sesion(d)
    return plan.lanzamiento(*args, "--wb315-lectura", str(plan.auxiliar), str(plan.privado / "salida"), manual=manual)


def delegar(p: Preparada, accion: str, resultado: Path, *, wait_pid: int | None = None) -> Lanzamiento:
    """Pedirle la apertura al programa que preparó la copia. La comprobación completa la hace él.

    Así una copia sigue abriendo después de actualizar Sky-Claw. El comando es un contrato entre versiones.
    """
    if accion not in {"panel", "reconciliar"}:
        raise ValueError("Elegí el Panel o la reconciliación.")
    d = _datos(p.raiz, p.perfil, p.programa)
    cmd = [str(d.exe), "--mode", "wb315-copia", accion, "--mo2-root", str(d.mo2_root), "--profile", d.perfil]
    cmd += ["--wb315-lectura", p.auxiliar, str(d.controller.parent / "salida"), "--wb315-resultado", str(resultado)]
    if wait_pid is not None:
        cmd += ["--wait-pid", str(wait_pid)]
    return _lanzamiento(d, *cmd)
