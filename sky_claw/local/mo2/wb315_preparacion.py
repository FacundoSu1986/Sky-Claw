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


def disponible() -> bool:
    """El asistente solo se ofrece en la edición de preparación, nunca en la partida o la copia."""
    if os.name != "nt" or os.environ.get("SKYCLAW_ISOLATED") != "1" or not getattr(sys, "frozen", False):
        return False
    try:
        app = _BASE / "kit/SkyClawApp.exe"
        sesion = _BASE / "sesion"
        return (
            Path(sys.executable) == app
            and portable.regular(app).is_file()
            and all(
                p.is_relative_to(sesion) and portable.regular(p).is_dir()
                for p in (
                    Path(os.environ.get(k, ""))
                    for k in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP")
                )
            )
        )
    except (ValueError, OSError):
        return False


def _sesion() -> None:
    if not disponible():
        raise ValueError("La preparación requiere el paquete aislado de copias de WB315.")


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


def origenes() -> tuple[str, ...]:
    return _carpetas(_BASE / "origenes")


def perfiles(origen: str) -> tuple[str, ...]:
    if puente.validar_nombre(origen) not in origenes():
        raise ValueError("Origen ajeno al catálogo de copias.")
    return _carpetas(_BASE / "origenes" / origen / "profiles")


def _padre(destino: str) -> Path:
    if destino not in DESTINOS:
        raise ValueError("Destino de copia no admitido.")
    padre = puente.DESTINOS_PREPARADOS[DESTINOS.index(destino)]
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
    carpeta = perfil_mo.carpeta(mo, perfil)
    orden = perfil_mo.leer_orden(carpeta)
    if portable.regular(carpeta / "modlist.txt").stat().st_size > 1024**2:
        raise ValueError("Lista de mods demasiado grande.")
    activos = vista.habilitados(mo, perfil)
    if not activos or tx.inventory(mo / "overwrite"):
        raise ValueError("Se requiere una colección con mods y Overwrite vacío.")
    data = _BASE / "kit/base/game/Data"
    inventario = {f"profiles/{perfil}/{n}": lab.digest(portable.regular(carpeta / n)) for n in _LISTAS}
    disponibles = _carpetas(mo / "mods")
    for mod in activos:
        if puente.validar_nombre(mod) not in disponibles:
            raise ValueError("Falta un mod habilitado con su nombre exacto.")
        archivos = _archivos_mod(mo / "mods" / mod)
        inventario[f"mods/{mod}/"] = "directory"
        inventario.update({f"mods/{mod}/{k}": h for k, h in archivos.items()})
    entradas = vista.resolver(mo, data, perfil=perfil)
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


def _plantilla() -> dict[str, str]:
    kit = _BASE / "kit"
    base = lab.hashes(kit / "base")
    if lab._pin_canonico(base) != _BASE_SHA:
        raise ValueError("La plantilla de MO2, juego y herramientas no coincide con la edición admitida.")
    aux = lab.hashes(kit / _AUX)
    if (
        hashlib.sha256(json.dumps(aux, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        != stock._AUXILIAR_PREPARADO
    ):
        raise ValueError("Auxiliar de WB315 distinto del admitido.")
    return {
        **{"base/" + k: v for k, v in base.items()},
        **{_AUX + "/" + k: v for k, v in aux.items()},
        "SkyClawApp.exe": lab.digest(portable.regular(kit / "SkyClawApp.exe")),
    }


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
    if raiz.parent != _padre(destino) or not puente.es_de_calculo(raiz):
        raise ValueError("Destino ajeno a esta edición.")
    mo = _BASE / "origenes" / origen
    kit = _BASE / "kit"
    plantilla = _plantilla()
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
    if shutil.disk_usage(raiz.parent).free < (total if reservar else 0) + 30 * 1024**3:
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
    if (
        type(plan) is not Plan
        or plan.raiz.parent != _padre(plan.destino)
        or not puente.es_de_calculo(plan.raiz)
        or os.path.lexists(plan.raiz)
        or _plan(plan.origen, plan.perfil, plan.destino, plan.raiz) != plan
    ):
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
    nombre = "@ByteArray(" + "".join(f"\\x{v:02x}" for v in perfil.encode()) + ")"
    if perfil_mo.nombre_en_ini(nombre) != perfil:
        raise ValueError("El nombre de perfil no se puede representar en MO2.")
    for clave, valor in (("gamePath", f"@ByteArray({juego.as_posix()})"), ("selected_profile", nombre)):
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


def _configurar(raiz: Path, mo: Path, run: Path, perfil: str, sid: str) -> None:
    ctl = raiz / "controller"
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
            descriptor_path=home / "vfs_bridge" / sid / (sid + ".json"),
            instance_id=sid,
        )
    except MO2BridgeInstallError as ex:
        raise ValueError("Falló la instalación del bridge en la copia. Queda sin admitir.") from ex


def _validar_copia(mo: Path, archivos: dict[str, str], esperados: dict[Path, str]) -> None:
    """Releer el destino completo de los mods, las listas y el equipo aprobado."""
    mods = {k.removeprefix("mods/"): v for k, v in archivos.items() if k.startswith("mods/")}
    listas = {mo / k: v for k, v in archivos.items() if k.startswith("profiles/")}
    if tx.inventory(mo / "mods") != mods or any(
        lab.digest(portable.regular(p)) != h for p, h in {**esperados, **listas}.items()
    ):
        raise ValueError("El destino cambió después de la copia. No se habilitó la edición.")


def _materializar(plan: Plan) -> None:
    raiz = plan.raiz
    ident = raiz.name[6:]
    puente.exigir_instancia(raiz, ident)
    run, mo = raiz / "runs" / ident, raiz / "instances" / ident / "mo2"
    sid = vfs_instance_id(mo)
    perfil = plan.perfil
    pr = mo / "profiles" / perfil
    ctl = raiz / "controller"
    candidato = raiz / "candidate"
    kit = _BASE / "kit"
    origen = _BASE / "origenes" / plan.origen
    plantilla = _plantilla()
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
    for rel, h in archivos.items():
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
    sello = port._catalogo(raiz, ident, auto.EDICION, stock._AUXILIAR_PREPARADO)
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
    if port._catalogo(raiz, ident, auto.EDICION, stock._AUXILIAR_PREPARADO) != sello:
        raise ValueError("El paquete candidato cambió antes de admitir la copia.")
    _validar_copia(mo, archivos, esperados)
    _json(raiz / "portable.json", {"edition": auto.EDICION, "run_id": ident, "manifest_sha256": sello})
