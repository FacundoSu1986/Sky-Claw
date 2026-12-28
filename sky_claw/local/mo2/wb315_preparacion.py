"""Asistente local para duplicar un perfil hacia una edición física de WB315.

La vista previa es de solo lectura. El destino queda reservado con mkdir exclusivo
y la marca de admisión se publica al final. No se adopta un directorio preexistente.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path

from sky_claw.local.mo2 import wb315_autoperfil as auto
from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2 import wb315_copia as copia
from sky_claw.local.mo2 import wb315_perfil as perfil_mo
from sky_claw.local.mo2 import wb315_portable as port
from sky_claw.local.mo2 import wb315_stock as stock
from sky_claw.local.mo2 import wb315_transaction as tx
from sky_claw.local.mo2 import wb315_vista as vista
from sky_claw.local.mo2.bridge_installer import MO2BridgeInstaller, MO2BridgeInstallError
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import portable
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock as puente
from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, build_attestation_challenge
from sky_claw.local.mo2.vfs_broker import vfs_instance_id

_BASE = Path("G:/Tests_Agentes/Codex/rc6/g57")
DESTINOS = ("Principal", "Reconstrucciones")
_ENV_KIT = "SKYCLAW_WB315_KIT_DIR"
_CATALOGO_REL = Path(".sky_claw/wb315_catalogo.json")
_RESERVA_BYTES = 30 * 1024**3
_BASE_SHA = "331a89d14c57a8d7d8322cbdf0b39f221d89baec001e68b293e10942073c3e94"
_LISTAS = ("modlist.txt", "plugins.txt", "loadorder.txt")
_FORMATOS = {
    ".txt",
    ".esp",
    ".esm",
    ".esl",
    ".bsa",
    ".nif",
    ".dds",
    ".strings",
    ".dlstrings",
    ".ilstrings",
    ".pex",
    ".hkx",
    ".tri",
    ".xml",
    ".json",
    ".wav",
    ".xwm",
    ".fuz",
    ".lip",
    ".seq",
    ".ini",
    ".swf",
}
_AUX = "SkyClawWB315LL"


@dataclass(frozen=True, slots=True)
class Plan:
    origen: str
    perfil: str
    destino: str
    raiz: Path
    mods: int
    activos: int
    inactivos: int
    bytes_totales: int
    huella: str


def _es_ejecutable_de_copia(app: Path) -> bool:
    if app.parent.name == "mit" and app.parent.parent.name == "candidate":
        return True
    return any(os.path.lexists(padre / "portable.json") for padre in app.parents[:4])


def _entorno_aislado_valido(kit: Path) -> bool:
    sistemas = puente._rutas_sistema_windows()
    for clave in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP"):
        raw = os.environ.get(clave, "")
        if not raw:
            return False
        p = Path(raw)
        if not p.is_absolute() or not portable.regular(p).is_dir() or p.resolve() != p:
            return False
        if p.is_relative_to(kit):
            return False
        normal = Path(os.path.normcase(str(p)))
        if any(normal == s or normal.is_relative_to(s) for s in sistemas):
            return False
    return True


def _kit_dir() -> Path | None:
    """Resuelve el kit de preparación si esta sesión es un asistente aislado fuera de una copia."""
    if os.name != "nt" or os.environ.get("SKYCLAW_ISOLATED") != "1" or not getattr(sys, "frozen", False):
        return None
    try:
        app = Path(sys.executable)
        if not app.is_absolute() or not portable.regular(app).is_file() or _es_ejecutable_de_copia(app):
            return None
        env_kit = os.environ.get(_ENV_KIT, "").strip()
        if env_kit:
            kit = Path(env_kit)
            if (
                not kit.is_absolute()
                or not portable.regular(kit).is_dir()
                or kit.resolve() != kit
                or app != kit / "SkyClawApp.exe"
                or not portable.regular(kit / "base").is_dir()
                or not portable.regular(kit / _AUX).is_dir()
            ):
                return None
            return kit if _entorno_aislado_valido(kit) else None
        if app == _BASE / "kit/SkyClawApp.exe":
            sesion = _BASE / "sesion"
            ok = all(
                p.is_relative_to(sesion) and portable.regular(p).is_dir()
                for p in (
                    Path(os.environ.get(k, ""))
                    for k in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP")
                )
            )
            return (_BASE / "kit") if ok else None
        kit = app.parent
        if portable.regular(kit / "base").is_dir() and portable.regular(kit / _AUX).is_dir():
            return kit if _entorno_aislado_valido(kit) else None
        return None
    except (ValueError, OSError):
        return None


def _exigir_kit() -> Path:
    kit = _kit_dir()
    if kit is None:
        if (_BASE / "kit").is_dir():
            return _BASE / "kit"
        raise ValueError("La preparación requiere el paquete aislado de copias de WB315.")
    return kit


def disponible() -> bool:
    """El asistente solo se ofrece en la edición de preparación, nunca en la partida o la copia."""
    return _kit_dir() is not None


def _sesion() -> None:
    if not disponible():
        raise ValueError("La preparación requiere el paquete aislado de copias de WB315.")


def _ruta_catalogo() -> Path:
    home = Path(os.environ.get("HOME", ""))
    if not home.is_absolute():
        raise ValueError("Falta HOME aislado para el catálogo de copias.")
    return portable.regular(home / _CATALOGO_REL)


def _leer_catalogo() -> dict[str, dict[str, str]]:
    ruta = _ruta_catalogo()
    if not os.path.lexists(ruta):
        return {"bibliotecas": {}, "destinos": {}}
    datos = lab.read(ruta)
    if (
        datos.get("schema") != 1
        or not isinstance(datos.get("bibliotecas"), dict)
        or not isinstance(datos.get("destinos"), dict)
    ):
        raise ValueError("Catálogo de bibliotecas/destinos corrupto o incompatible.")
    resultado: dict[str, dict[str, str]] = {"bibliotecas": {}, "destinos": {}}
    for seccion in ("bibliotecas", "destinos"):
        for nombre, valor in datos[seccion].items():
            puente.validar_nombre(nombre)
            if not isinstance(valor, str) or not Path(valor).is_absolute():
                raise ValueError("Ruta inválida en el catálogo de copias.")
            resultado[seccion][nombre] = valor
    return resultado


def _guardar_catalogo(datos: dict[str, dict[str, str]]) -> None:
    ruta = _ruta_catalogo()
    portable.regular(ruta.parent).mkdir(parents=True, exist_ok=True)
    contenido = (json.dumps({"schema": 1, **datos}, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    tmp = ruta.with_name(f".{ruta.name}.{uuid.uuid4().hex}.tmp")
    with portable.regular(tmp).open("xb") as archivo:
        archivo.write(contenido)
        archivo.flush()
        os.fsync(archivo.fileno())
    os.replace(tmp, ruta)


def _sin_colision(nombre: str, existentes: tuple[str, ...]) -> None:
    clave = unicodedata.normalize("NFC", nombre).lower()
    if any(unicodedata.normalize("NFC", e).lower() == clave for e in existentes):
        raise ValueError("Ya existe una entrada equivalente en el catálogo.")


def _en_sistema_windows(ruta: Path) -> bool:
    normal = Path(os.path.normcase(str(ruta)))
    return any(normal == s or normal.is_relative_to(s) for s in puente._rutas_sistema_windows())


def _exigir_sin_solapamiento(origen_dir: Path, destino_dir: Path) -> None:
    if destino_dir.is_relative_to(origen_dir) or origen_dir.is_relative_to(destino_dir):
        raise ValueError("El destino no puede solaparse con una biblioteca de origen.")


def registrar_biblioteca(nombre: str, ruta: Path | str) -> str:
    """Registra una biblioteca MO2 de usuario solo tras validación estricta de solo lectura."""
    _sesion()
    etiqueta = puente.validar_nombre(nombre)
    catalogo = _leer_catalogo()
    _sin_colision(etiqueta, origenes())
    raw = str(ruta).strip()
    if not raw:
        raise ValueError("Indicá la ruta de la biblioteca de MO2.")
    carpeta = Path(raw)
    if (
        not carpeta.is_absolute()
        or not portable.regular(carpeta).is_dir()
        or carpeta.resolve() != carpeta
        or _en_sistema_windows(carpeta)
    ):
        raise ValueError("La ruta de biblioteca debe ser un directorio físico absoluto y fuera del sistema.")
    kit = _kit_dir()
    if kit is not None and (carpeta.is_relative_to(kit) or kit.is_relative_to(carpeta)):
        raise ValueError("La biblioteca no puede solaparse con el kit de Sky-Claw.")
    mods = portable.regular(carpeta / "mods")
    profiles = portable.regular(carpeta / "profiles")
    if not mods.is_dir() or not profiles.is_dir():
        raise ValueError("La biblioteca debe contener las carpetas mods/ y profiles/.")
    overwrite = carpeta / "overwrite"
    if os.path.lexists(overwrite) and (not portable.regular(overwrite).is_dir() or tx.inventory(overwrite)):
        raise ValueError("La carpeta overwrite/ de la biblioteca debe estar vacía.")
    perfiles_validos = [
        p.name
        for p in profiles.iterdir()
        if portable.regular(p).is_dir() and all(portable.regular(p / lista).is_file() for lista in _LISTAS)
    ]
    if not perfiles_validos:
        raise ValueError("La biblioteca no tiene perfiles con modlist.txt, plugins.txt y loadorder.txt.")
    for dest_nombre in destinos():
        _exigir_sin_solapamiento(carpeta, _padre(dest_nombre))
    catalogo["bibliotecas"][etiqueta] = str(carpeta)
    _guardar_catalogo(catalogo)
    return etiqueta


def registrar_destino(nombre: str, ruta: Path | str) -> str:
    """Registra un directorio físico de destino para nuevas copias aisladas."""
    _sesion()
    etiqueta = puente.validar_nombre(nombre)
    catalogo = _leer_catalogo()
    _sin_colision(etiqueta, destinos())
    raw = str(ruta).strip()
    if not raw:
        raise ValueError("Indicá la ruta de destino.")
    carpeta = Path(raw)
    if (
        not carpeta.is_absolute()
        or not portable.regular(carpeta).is_dir()
        or carpeta.resolve() != carpeta
        or not puente._es_raiz_usuario_segura(carpeta / "wb315-00000000-0000-4000-8000-000000000000")
    ):
        raise ValueError("El destino debe ser una carpeta física existente fuera de raíces y carpetas del sistema.")
    home = Path(os.environ.get("HOME", ""))
    if home.is_absolute() and (carpeta.is_relative_to(home) or home.is_relative_to(carpeta)):
        raise ValueError("El destino no puede solaparse con la carpeta HOME de esta sesión.")
    kit = _kit_dir()
    if kit is not None and (carpeta.is_relative_to(kit) or kit.is_relative_to(carpeta)):
        raise ValueError("El destino no puede solaparse con el kit de Sky-Claw.")
    for origen_nombre in origenes():
        _exigir_sin_solapamiento(_ruta_origen(origen_nombre), carpeta)
    if shutil.disk_usage(carpeta).free < _RESERVA_BYTES:
        raise ValueError("El destino necesita al menos 30 GiB libres.")
    catalogo["destinos"][etiqueta] = str(carpeta)
    _guardar_catalogo(catalogo)
    return etiqueta


def _carpetas(raiz: Path) -> tuple[str, ...]:
    _sesion()
    nombres: dict[str, str] = {}
    for p in portable.regular(raiz).iterdir():
        if portable.regular(p).is_dir():
            nombre = puente.validar_nombre(p.name)
            clave = unicodedata.normalize("NFC", nombre).lower()
            if clave in nombres:
                raise ValueError("Hay dos nombres equivalentes en el catálogo de copias.")
            nombres[clave] = nombre
    return tuple(sorted(nombres.values()))


def _usa_catalogo_legado() -> bool:
    """True solo en modo legado G57 o en pruebas sin binario congelado.

    Un kit independiente (G58 / usuario) nunca lee ni lista ``_BASE/origenes``
    ni ``DESTINOS_PREPARADOS`` aunque existan en el disco.
    """
    return _kit_dir() in (None, _BASE / "kit")


def _origenes_base() -> tuple[str, ...]:
    if not _usa_catalogo_legado():
        return ()
    raiz = _BASE / "origenes"
    if not os.path.lexists(raiz) or not portable.regular(raiz).is_dir():
        return ()
    return _carpetas(raiz)


def origenes() -> tuple[str, ...]:
    _sesion()
    nombres: dict[str, str] = {}
    for lista in (_origenes_base(), tuple(_leer_catalogo()["bibliotecas"])):
        for nombre in lista:
            clave = unicodedata.normalize("NFC", nombre).lower()
            if clave in nombres and nombres[clave] != nombre:
                raise ValueError("Hay dos nombres equivalentes en el catálogo de copias.")
            nombres[clave] = nombre
    return tuple(sorted(nombres.values()))


def _ruta_origen(origen: str) -> Path:
    nombre = puente.validar_nombre(origen)
    if nombre in _origenes_base():
        return portable.regular(_BASE / "origenes" / nombre)
    registradas = _leer_catalogo()["bibliotecas"]
    if nombre in registradas:
        return portable.regular(Path(registradas[nombre]))
    raise ValueError("Origen ajeno al catálogo de copias.")


def perfiles(origen: str) -> tuple[str, ...]:
    if puente.validar_nombre(origen) not in origenes():
        raise ValueError("Origen ajeno al catálogo de copias.")
    return _carpetas(_ruta_origen(origen) / "profiles")


def destinos() -> tuple[str, ...]:
    _sesion()
    nombres: dict[str, str] = {}
    if _usa_catalogo_legado():
        for i, nombre in enumerate(DESTINOS):
            if i < len(puente.DESTINOS_PREPARADOS) and os.path.lexists(puente.DESTINOS_PREPARADOS[i]):
                nombres[unicodedata.normalize("NFC", nombre).lower()] = nombre
    for nombre in _leer_catalogo()["destinos"]:
        clave = unicodedata.normalize("NFC", nombre).lower()
        if clave in nombres and nombres[clave] != nombre:
            raise ValueError("Hay dos nombres equivalentes en el catálogo de destinos.")
        nombres[clave] = nombre
    return tuple(sorted(nombres.values()))


def _padre(destino: str) -> Path:
    if _usa_catalogo_legado() and destino in DESTINOS:
        padre = puente.DESTINOS_PREPARADOS[DESTINOS.index(destino)]
    else:
        registrados = _leer_catalogo()["destinos"]
        if destino not in registrados:
            raise ValueError("Destino de copia no admitido.")
        padre = Path(registrados[destino])
    if not portable.regular(padre).is_dir() or padre.resolve() != padre:
        raise ValueError("Falta el directorio físico de destino.")
    return padre


def _archivos_mod(raiz: Path) -> dict[str, str]:
    entradas = tx.inventory(raiz)
    for k, h in entradas.items():
        p = Path(k)
        for nombre in p.parts:
            puente.validar_nombre(nombre)
        if h == "directory":
            continue
        if (
            p.suffix.lower() not in _FORMATOS
            or p.parts[0].lower() in {"bashtags", "bash patches"}
            or re.fullmatch(r"bashed patch(?:,.*)?\.(esp|esm|esl)", p.name.lower())
        ):
            raise ValueError("Contenido de mod fuera del alcance de listas niveladas.")
    return entradas


def _seleccion(mo: Path, perfil: str) -> tuple[perfil_mo.Orden, tuple[str, ...], dict[str, str]]:
    from sky_claw.local.mo2.wb315_recursos import seleccionar_recursos_wb315

    carpeta = perfil_mo.carpeta(mo, perfil)
    orden = perfil_mo.leer_orden(carpeta)
    if portable.regular(carpeta / "modlist.txt").stat().st_size > 1024**2:
        raise ValueError("Lista de mods demasiado grande.")
    activos = vista.habilitados(mo, perfil)
    if not activos or tx.inventory(mo / "overwrite"):
        raise ValueError("Se requiere una colección con mods y Overwrite vacío.")
    kit = _exigir_kit()
    data = kit / "base/game/Data"
    inventario = {f"profiles/{perfil}/{n}": lab.digest(portable.regular(carpeta / n)) for n in _LISTAS}
    disponibles = _carpetas(mo / "mods")
    for mod in activos:
        if puente.validar_nombre(mod) not in disponibles:
            raise ValueError("Falta un mod habilitado con su nombre exacto.")
    resultado = seleccionar_recursos_wb315(
        data,
        [(mod, mo / "mods" / mod) for mod in activos],
        bsas_ini_paths=(kit / "base/Skyrim.ini",),
        validar_formatos=frozenset(_FORMATOS),
        incluir_inventario_mods=True,
    )
    inventario.update(resultado.inventario_mods)
    entradas = resultado.ganadores
    bsa = entradas.get(str(copia.RECURSOS["archive"]).lower())
    if (
        bsa is None
        or bsa.sha256 != copia.RECURSOS["sha256"]
        or {n.lower() for n in orden.orden} != {n for n in entradas if n.endswith((".esp", ".esm", ".esl"))}
    ):
        raise ValueError("Los plugins o el archivo de idioma no corresponden a la selección.")
    auto.comprobar_entradas(orden, entradas, carpeta / "modlist.txt")
    puente.paginas([e.ruta for _, e in sorted(entradas.items())])
    build_attestation_challenge(data_root=mo, mods_dir=mo / "mods", profile=perfil, physical_data_dir=data)
    return orden, activos, inventario


def _plantilla() -> tuple[dict[str, str], str]:
    kit = _exigir_kit()
    base = lab.hashes(kit / "base")
    if lab._pin_canonico(base) != _BASE_SHA:
        raise ValueError("La plantilla de MO2, juego y herramientas no coincide con la edición admitida.")
    aux = lab.hashes(kit / _AUX)
    aux_sha = hashlib.sha256(
        json.dumps(aux, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    if aux_sha not in (stock._AUXILIAR_G58, stock._AUXILIAR_PREPARADO):
        raise ValueError("Auxiliar de WB315 distinto del admitido.")
    return (
        {
            **{"base/" + k: v for k, v in base.items()},
            **{_AUX + "/" + k: v for k, v in aux.items()},
            "SkyClawApp.exe": lab.digest(portable.regular(kit / "SkyClawApp.exe")),
        },
        aux_sha,
    )


def _huella(
    origen: str, perfil: str, destino: str, raiz: Path, plantilla: dict[str, str], archivos: dict[str, str]
) -> str:
    return lab._pin_canonico(
        {
            "origen": origen,
            "perfil": perfil,
            "destino": destino,
            "raiz": str(raiz),
            "kit": plantilla,
            "archivos": archivos,
        }
    )


def _plan(origen: str, perfil: str, destino: str, raiz: Path, *, reservar: bool = True) -> Plan:
    if puente.validar_nombre(perfil) not in perfiles(origen):
        raise ValueError("Perfil ajeno al origen, cambió o fue retirado.")
    padre = _padre(destino)
    if raiz.parent != padre:
        raise ValueError("Destino ajeno a esta edición.")
    with puente.preparacion_en_curso(raiz):
        if not puente.es_de_calculo(raiz):
            raise ValueError("Destino ajeno a esta edición.")
    mo = _ruta_origen(origen)
    _exigir_sin_solapamiento(mo, padre)
    kit = _exigir_kit()
    plantilla, aux_sha = _plantilla()
    if raiz.parent not in puente.DESTINOS_PREPARADOS and aux_sha != stock._AUXILIAR_G58:
        raise ValueError("Un destino de usuario requiere el auxiliar generalizado G58.")
    try:
        orden, activos, archivos = _seleccion(mo, perfil)
    except VfsAttestationError as ex:
        raise ValueError("No se pudo acreditar la selección de MO2.") from ex
    total = sum(
        portable.regular(base / k).stat().st_size
        for base, inv in ((kit, plantilla), (mo, archivos))
        for k, v in inv.items()
        if v != "directory"
    )
    if shutil.disk_usage(raiz.parent).free < (total if reservar else 0) + _RESERVA_BYTES:
        raise ValueError("Espacio insuficiente para la copia y la reserva de trabajo.")
    huella = _huella(origen, perfil, destino, raiz, plantilla, archivos)
    return Plan(origen, perfil, destino, raiz, len(activos), len(orden.activos), len(orden.inactivos), total, huella)


def prever(origen: str, perfil: str, destino: str) -> Plan:
    _sesion()
    raiz = _padre(destino) / ("wb315-" + str(uuid.uuid4()))
    if os.path.lexists(raiz):
        raise ValueError("La carpeta de destino ya existe.")
    return _plan(origen, perfil, destino, raiz)


def preparar(plan: Plan) -> Path:
    """Solo se llama tras aprobar el resumen en el mismo cliente. La reserva es de un uso."""
    _sesion()
    if type(plan) is not Plan or plan.raiz.parent != _padre(plan.destino) or os.path.lexists(plan.raiz):
        raise ValueError("Selección o destino modificado. Revisá una copia nueva.")
    with puente.preparacion_en_curso(plan.raiz):
        if not puente.es_de_calculo(plan.raiz):
            raise ValueError("Selección o destino modificado. Revisá una copia nueva.")
    if _plan(plan.origen, plan.perfil, plan.destino, plan.raiz) != plan:
        raise ValueError("Selección o destino modificado. Revisá una copia nueva.")
    plan.raiz.mkdir()
    _materializar(plan)
    return plan.raiz


def _nuevo(p: Path, datos: bytes) -> None:
    portable.regular(p.parent).mkdir(parents=True, exist_ok=True)
    with portable.regular(p).open("xb") as archivo:
        archivo.write(datos)
    if lab.digest(portable.regular(p)) != hashlib.sha256(datos).hexdigest():
        raise ValueError("El contenido guardado difiere del solicitado.")


def _json(p: Path, objeto: object) -> None:
    _nuevo(p, (json.dumps(objeto, ensure_ascii=False, indent=2) + "\n").encode())


def _copiar(origen: Path, destino: Path, huella: str) -> None:
    if huella == "directory":
        portable.regular(destino).mkdir(parents=True, exist_ok=True)
        return
    portable.regular(destino.parent).mkdir(parents=True, exist_ok=True)
    with portable.regular(origen).open("rb") as entrada, portable.regular(destino).open("xb") as salida:
        shutil.copyfileobj(entrada, salida, 1024 * 1024)
    if lab.digest(portable.regular(destino)) != huella:
        raise ValueError("Cambió un archivo de origen durante la copia.")


def _ini(datos: bytes, juego: Path, perfil: str) -> bytes:
    from sky_claw.local.frozen_runtime.mo2_ini_escritura import codificar_qt_byte_array

    nombre = "@ByteArray(" + "".join(f"\\x{v:02x}" for v in perfil.encode()) + ")"
    if perfil_mo.nombre_en_ini(nombre) != perfil:
        raise ValueError("El nombre de perfil no se puede representar en MO2.")
    game_path_qt = codificar_qt_byte_array(juego.as_posix())
    for clave, valor in (("gamePath", game_path_qt), ("selected_profile", nombre)):
        datos, n = re.subn(
            rb"(?m)^" + clave.encode() + rb"=[^\r\n]*", (clave + "=" + valor).encode().replace(b"\\", b"\\\\"), datos
        )
        if n != 1:
            raise ValueError("Se esperaba una plantilla portable con juego y perfil únicos.")
    return datos


def _directorio_usuario(base: Path) -> None:
    for rel in (
        "home",
        "roaming",
        "local",
        "cache",
        "temp",
        "home/AppData/Local/Temp",
        "home/AppData/Roaming",
        "home/AppData/LocalLow",
        "home/Documents",
        "home/Desktop",
        "home/Downloads",
    ):
        portable.regular(base / rel).mkdir(parents=True, exist_ok=True)


def estado_puente_copia(control: Path, mo: Path, sid: str) -> Path:
    """Una misma ruta para instalar, comprobar la sesión y preservar las reservas."""
    if sid != vfs_instance_id(portable.regular(mo)):
        raise ValueError("La instancia no corresponde al organizador de esta copia.")
    return portable.regular(control / "home/.sky_claw" / "vfs_bridge" / sid)


def _configurar(raiz: Path, mo: Path, run: Path, perfil: str, sid: str) -> None:
    ctl = raiz / "controller"
    estado = estado_puente_copia(ctl, mo, sid)
    home = ctl / "home/.sky_claw"
    previo = raiz / "preorder"
    for raiz_usuario in (ctl, run, previo):
        _directorio_usuario(raiz_usuario)
    for rel in ("web", "stage6-app/tools", "stage6-app/staging"):
        portable.regular(raiz / rel).mkdir(parents=True)
    for n in ("plugins.txt", "loadorder.txt", "Skyrim.ini", "SkyrimCustom.ini", "SkyrimPrefs.ini"):
        carpeta = (
            "local/Skyrim Special Edition" if n.endswith(".txt") else "home/Documents/My Games/Skyrim Special Edition"
        )
        _nuevo(previo / carpeta / n, portable.regular(mo / "profiles" / perfil / n).read_bytes())
    _copiar(run / copia._INI, run / "home/Documents/My Games/Skyrim Special Edition/Skyrim.ini", stock._INI)
    rutas = {
        "mo2_root": mo,
        "skyrim_path": run / "game",
        "install_dir": raiz / "stage6-app/tools",
        "loot_exe": ctl / "loot-private" / sid / "LOOT.exe",
        "wrye_bash_exe": raiz / "standalone315/Mopy/Wrye Bash.exe",
    }
    if not all(portable.regular(p).exists() and p.is_relative_to(raiz) for p in rutas.values()):
        raise ValueError("Faltan herramientas en la copia.")
    lineas = [f"{k} = {json.dumps(str(p))}" for k, p in rutas.items()]
    lineas.extend(
        [
            "first_run = false",
            'llm_provider = "ollama"',
            "loot_local_only = true",
            "",
            "[stage6]",
            'mode = "headless_experimental"',
            "operator_opt_in = true",
            "profile = " + json.dumps(perfil, ensure_ascii=False),
            "agent_opt_in = false",
        ]
    )
    _nuevo(home / "config.toml", ("\n".join(lineas) + "\n").encode())
    try:
        MO2BridgeInstaller().install(
            mo2_root=mo,
            worker_executable=raiz / "candidate/mit/SkyClawApp.exe",
            worker_prefix=("--vfs-worker",),
            descriptor_path=estado / (sid + ".json"),
            instance_id=sid,
        )
    except MO2BridgeInstallError as ex:
        raise ValueError("Falló la instalación del bridge en la copia. Queda sin admitir.") from ex


def _modlist_copia(datos: bytes) -> bytes:
    """Elimina entradas deshabilitadas (-...) no copiadas para evitar reescritura de MO2."""
    bom = b"\xef\xbb\xbf" if datos.startswith(b"\xef\xbb\xbf") else b""
    cuerpo = datos[len(bom) :]
    return bom + b"".join(linea for linea in cuerpo.splitlines(keepends=True) if not linea.startswith(b"-"))


def _validar_copia(mo: Path, archivos: dict[str, str], esperados: dict[Path, str]) -> None:
    """Releer el destino completo de los mods, las listas y el equipo aprobado."""
    mods = {k.removeprefix("mods/"): v for k, v in archivos.items() if k.startswith("mods/")}
    listas = {mo / k: v for k, v in archivos.items() if k.startswith("profiles/")}
    if tx.inventory(mo / "mods") != mods or any(
        lab.digest(portable.regular(p)) != h for p, h in {**listas, **esperados}.items()
    ):
        raise ValueError("El destino cambió después de la copia. No se habilitó la edición.")


def _materializar(plan: Plan) -> None:
    raiz = plan.raiz
    ident = raiz.name[6:]
    with puente.preparacion_en_curso(raiz):
        puente.exigir_instancia(raiz, ident)
        run, mo = raiz / "runs" / ident, raiz / "instances" / ident / "mo2"
        sid = vfs_instance_id(mo)
        perfil = plan.perfil
        pr = mo / "profiles" / perfil
        ctl = raiz / "controller"
        candidato = raiz / "candidate"
        kit = _exigir_kit()
        origen = _ruta_origen(plan.origen)
        plantilla, aux_sha = _plantilla()
        if raiz.parent not in puente.DESTINOS_PREPARADOS and aux_sha != stock._AUXILIAR_G58:
            raise ValueError("Un destino de usuario requiere el auxiliar generalizado G58.")
        orden, _, archivos = _seleccion(origen, perfil)
        if _huella(plan.origen, perfil, plan.destino, raiz, plantilla, archivos) != plan.huella:
            raise ValueError("La selección cambió al iniciar la copia.")
        carpetas = {
            "game": run / "game",
            "mo2": mo,
            "perfil": pr,
            "standalone315": raiz / "standalone315",
            "LOOT": ctl / "loot-private" / sid,
            "cache": ctl / "home/.sky_claw/state/loot" / sid / perfil,
        }
        esperados: dict[Path, str] = {}
        for rel, h in plantilla.items():
            if rel == "base/ModOrganizer.ini":
                continue
            if rel == "base/Skyrim.ini":
                destino = run / copia._INI
            elif rel == "SkyClawApp.exe":
                destino = candidato / "mit" / rel
            elif rel.startswith(_AUX + "/"):
                destino = candidato / "gpl" / rel
            else:
                sub, _, nombre = rel.removeprefix("base/").partition("/")
                destino = carpetas[sub] / nombre
            esperados[destino] = h
            _copiar(kit / rel, destino, h)
            if rel.startswith(("base/cache/", "base/LOOT/")):
                marca = portable.regular(kit / rel).stat().st_mtime_ns
                os.utime(portable.regular(destino), ns=(marca, marca))
        modlist_rel = f"profiles/{perfil}/modlist.txt"
        for rel, h in archivos.items():
            if rel == modlist_rel:
                datos_modlist = portable.regular(origen / rel).read_bytes()
                if hashlib.sha256(datos_modlist).hexdigest() != h:
                    raise ValueError("El archivo de origen cambió durante la copia.")
                filtrado = _modlist_copia(datos_modlist)
                _nuevo(mo / rel, filtrado)
                esperados[mo / rel] = hashlib.sha256(filtrado).hexdigest()
            else:
                _copiar(origen / rel, mo / rel, h)
        for sub in ("overwrite", "downloads", "logs", "crashDumps", "webcache"):
            portable.regular(mo / sub).mkdir()
        datos = portable.regular(kit / "base/ModOrganizer.ini").read_bytes()
        if hashlib.sha256(datos).hexdigest() != plantilla["base/ModOrganizer.ini"]:
            raise ValueError("Cambió la plantilla de MO2.")
        ini_preparado = _ini(datos, run / "game", perfil)
        _nuevo(mo / "ModOrganizer.ini", ini_preparado)
        esperados[mo / "ModOrganizer.ini"] = hashlib.sha256(ini_preparado).hexdigest()
        _nuevo(run / copia._ORDEN, copia._lineas(orden.orden))
        _nuevo(run / copia._PLUGINS, copia._lineas(orden.plugins(True)))
        _configurar(raiz, mo, run, perfil, sid)
        puente.validar(raiz, mo, run / "game")
        if (
            lab._pin_canonico({k: v for k, v in lab.hashes(mo).items() if k.lower().endswith((".exe", ".dll", ".pyd"))})
            != stock._BINARIOS
        ):
            raise ValueError("Los binarios no coinciden con MO2 original.")
        _json(candidato / "fixtures/wb315-primary.json", auto.preparar(raiz, ident, perfil))
        manifiesto = candidato / "manifest.json"
        _json(manifiesto, {"schema": 1, "files": lab.hashes(candidato)})
        sello = port._catalogo(raiz, ident, auto.EDICION, aux_sha)
        ticket = puente.SalidaStock(raiz, ident, str(uuid.uuid4()), perfil)
        with port.vincular(port.Sesion(raiz, ident, ticket, sello)):
            receta = stock.receta(raiz, ident, perfil)
        if (
            not isinstance(receta.lista, auto.ListaCalculada)
            or receta.lista.activos != orden.activos
            or receta.lista.inactivos != orden.inactivos
        ):
            raise ValueError("La lista copiada difiere del perfil revisado.")
        if _plan(plan.origen, perfil, plan.destino, raiz, reservar=False) != plan:
            raise ValueError("Cambió el origen. La copia permanecerá sin admitir.")
        if port._catalogo(raiz, ident, auto.EDICION, aux_sha) != sello:
            raise ValueError("El paquete candidato cambió antes de admitir la copia.")
        _validar_copia(mo, archivos, esperados)
        _json(raiz / "portable.json", {"edition": auto.EDICION, "run_id": ident, "manifest_sha256": sello})
