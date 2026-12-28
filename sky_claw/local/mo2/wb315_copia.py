"""Entrada privada, resultado y entrega sin activación del auxiliar GPL para MO2 original.

Sky-Claw se comunica con el auxiliar por archivos y un contrato JSON. Nunca importa
módulos de Wrye Bash. La vista se captura tras el cierre normal de MO2.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import Any, cast

from sky_claw.local.mo2 import wb315_autoperfil as auto
from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2 import wb315_transaction as tx
from sky_claw.local.mo2 import wb315_vista as vista
from sky_claw.local.mo2.wb315_lista_representativa import ListaSellada
from sky_claw.local.mo2.wb315_perfil import ListaPerfil
from sky_claw.local.mo2.wrye_bash_contract import (
    MERGER_SHA256,
    _path,
    read_wrye_snapshot_result,
    same_json,
)
from sky_claw.local.tools.plugin_semantic_compare import EstructuraPlugin, comparar_plugins, leer_estructura
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME as PATCH_NAME

_BSA = "ccQDRSSE001-SurvivalMode.bsa"
_TABLAS = {
    "ccqdrsse001-survivalmode_english.dlstrings": "f713b77164b25506b72b9dbdf70431dfec2690fdee8283a03424cc8765e83b88",
    "ccqdrsse001-survivalmode_english.ilstrings": "af5570f5a1810b7af78caf4bc70a660f0df51e42baf91d4de5b2328de0e83dfc",
    "ccqdrsse001-survivalmode_english.strings": "e64d4fed017c1b33ad3cd6dba6b7444416f14812e5bffdb487a21bcb9b2f3996",
}
RECURSOS = {
    "archive": _BSA,
    "sha256": "d951bdc12270e121924702c61e80c05936982d049ed664e169e0f897d5669112",
    "tables": _TABLAS,
}
_INI = "personal/My Games/Skyrim Special Edition/Skyrim.ini"
_MOTOR = "candidate/gpl/SkyClawWB315LL"
_PLUGINS = "local/Skyrim Special Edition/plugins.txt"
_ORDEN = "local/Skyrim Special Edition/loadorder.txt"
Seleccion = ListaSellada | ListaPerfil


def exigir_escaneo(sitio: Path, lista: ListaPerfil) -> str:
    """WB315 puede registrar un error de carga y seguir con la lista activa completa.

    El auxiliar fijado escribe el informe en inglés. Validar tanto los diagnósticos
    como la sección de activos, independientemente de la paridad del ESP.
    """
    informe = _path(sitio / "patch-log.txt")
    if not informe.is_file():
        raise ValueError("falta el informe de escaneo de WB315")
    limite = 16 * 1024**2
    with informe.open("rb") as f:
        datos = f.read(limite + 1)
    if not datos or len(datos) > limite or b"\x00" in datos:
        raise ValueError("informe de escaneo vacío o fuera de límites")
    try:
        lineas = datos.decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise ValueError("codificación del informe de escaneo inválida") from exc
    activos = "=== Active Plugins"
    listas = "= Leveled Lists"
    if lineas.count(activos) != 1 or lineas.count(listas) != 1:
        raise ValueError("informe de escaneo incompleto o duplicado")
    inicio, fin = lineas.index(activos), lineas.index(listas)
    # El motor escribe los diagnósticos de omisiones entre la fecha y los activos.
    secciones = [linea for linea in lineas[: inicio + 1] if linea.startswith("===")]
    grupos = {"=== Merged Actor Lists", "=== Merged Item Lists", "=== Merged Spell Lists"}
    encabezados = [linea for linea in lineas[fin + 1 :] if linea.startswith("===")]
    if (
        secciones != ["=== Date/Time", activos]
        or not grupos.intersection(encabezados)
        or set(encabezados) - grupos - {"=== Delevelers/Relevelers"}
        or len(set(encabezados)) != len(encabezados)
    ):
        raise ValueError("WB315 informó omisiones o secciones inesperadas en el escaneo")
    esperados = lista.activos
    if fin != inicio + len(esperados) + 2 or lineas[fin - 1] != "":
        raise ValueError("longitud del escaneo distinta de la lista activa")
    for indice, nombre in enumerate(esperados):
        # Nombre exacto, luego versión y/o tags que WB añade entre corchetes.
        fila = lineas[inicio + 1 + indice]
        prefijo = f"* {indice:02X} {nombre}"
        if not fila.startswith(prefijo) or not re.fullmatch(r"(?: \[[^\[\]]+\]){0,2}", fila[len(prefijo) :]):
            raise ValueError("orden o nombre de plugin distinto en el escaneo")
    return hashlib.sha256(datos).hexdigest()


def validar_estructura(esp: EstructuraPlugin, lista: ListaPerfil) -> None:
    """Las listas son overrides de maestros activos, en el orden de esta selección."""
    elegidos = {m.lower() for m in esp.masters}
    maestros = tuple(n.lower() for n in lista.activos if n.lower() in elegidos)
    if (
        not esp.masters
        or tuple(n.lower() for n in esp.masters) != maestros
        or not esp.registros
        or any(
            firma not in {"LVLI", "LVLN", "LVSP"} or len(filas) != 1 or (form_id >> 24) >= len(maestros)
            for (firma, form_id), filas in esp.registros.items()
        )
    ):
        raise ValueError("la referencia o el ESP no corresponden a listas niveladas del perfil")


def referencia(raiz: Path, lista: Seleccion) -> EstructuraPlugin:
    if isinstance(lista, auto.ListaCalculada):
        prevista = auto.referencia(raiz, lista)
        validar_estructura(prevista, lista)
        return prevista
    if isinstance(lista, ListaPerfil):
        path = _path(raiz / "candidate/fixtures/wb315_ll/perfil.esp")
        if not path.is_file() or lab.digest(path) != lista.referencia:
            raise ValueError("referencia independiente del perfil ausente o modificada")
        esp = leer_estructura(path)
        validar_estructura(esp, lista)
        return esp
    anterior = lab._referencia_sellada(raiz, lista)
    return leer_estructura(raiz / "candidate/fixtures/wb315_ll" / anterior["path"])


def _lineas(filas: tuple[str, ...]) -> bytes:
    return "".join(n + "\r\n" for n in filas).encode("cp1252")


def _comprobar_local(lista: ListaPerfil, antes: tx.Inventory, resto: tx.Inventory) -> None:
    """Valida la proyección derivada antes del arranque y cada cambio admitido en la copia."""
    previo = hashlib.sha256(_lineas(lista.plugins(True))).hexdigest()
    nuevo = hashlib.sha256(_lineas((*lista.plugins(False), PATCH_NAME))).hexdigest()
    respaldo = _PLUGINS + ".bak"
    if (
        antes.get(_ORDEN) != hashlib.sha256(_lineas(lista.orden)).hexdigest()
        or antes.get(_PLUGINS) != previo
        or respaldo in antes
        or resto.get(respaldo) != previo
        or resto.get(_PLUGINS) != nuevo
    ):
        raise ValueError("WB cambió la activación, el orden o el respaldo local del perfil")
    # Ya cotejamos la única reescritura. El resto pasa el mismo censo que en la edición anterior.
    del resto[respaldo]
    resto[_PLUGINS] = previo


def comprobar_textos(valores: object) -> None:
    if not same_json(valores, RECURSOS):
        raise ValueError("las tres tablas deben provenir del BSA sellado")


def _es_extraccion_strings_bsa_materializado(ruta: str, bsas_en_data: set[str], *, es_dir: bool) -> bool:
    """Admite carpetas y tablas extraídas en `BSA Cache/<bsa>/Strings/` solo si `<bsa>` existía en `antes`."""
    partes = ruta.rstrip("/").split("/") if es_dir else ruta.split("/")
    if len(partes) < 3 or partes[0].lower() != "installers" or partes[1].lower() != "bsa cache":
        return False
    nombre_bsa = partes[2].lower()
    if not nombre_bsa.endswith(".bsa") or nombre_bsa not in bsas_en_data:
        return False
    if es_dir:
        return len(partes) == 3 or (len(partes) == 4 and partes[3].lower() == "strings")
    return (
        len(partes) == 5
        and partes[3].lower() == "strings"
        and partes[4].lower().endswith((".strings", ".dlstrings", ".ilstrings"))
    )


def exigir_escrituras(
    antes: tx.Inventory, despues: tx.Inventory, origen: Path, *, lista: Seleccion | None = None
) -> None:
    """Misma política del motor, las dos salidas privadas, las tres tablas selladas y strings de BSAs en Data."""
    cache = f"installers/BSA Cache/{_BSA}/"
    rutas = {cache: "directory", cache + "Strings/": "directory"}
    rutas.update({cache + "Strings/" + n: h for n, h in _TABLAS.items()})
    a, b = "game/Data/" + PATCH_NAME, "out/" + PATCH_NAME
    if not despues.get(a) or despues[a] != despues.get(b):
        raise ValueError("faltan los dos ESP idénticos")
    rutas.update({a: despues[a], b: despues[a]})
    resto = despues.copy()
    for ruta, huella in rutas.items():
        halladas = [k for k in despues if k.lower() == ruta.lower()]
        if len(halladas) != 1 or halladas[0] in antes or resto.pop(halladas[0]) != huella:
            raise ValueError("salida de la copia o tabla de recursos inesperada")
    bsas_en_data = {
        k.removeprefix("game/Data/").lower()
        for k in antes
        if k.startswith("game/Data/") and "/" not in k.removeprefix("game/Data/") and k.lower().endswith(".bsa")
    }
    bsa_cache_vistos: set[str] = set()
    for k in list(resto):
        if k in antes:
            continue
        k_low = k.lower()
        if not k_low.startswith("installers/bsa cache/") or k_low == "installers/bsa cache/":
            continue
        es_dir = resto[k] == "directory"
        if k_low in bsa_cache_vistos or not _es_extraccion_strings_bsa_materializado(k, bsas_en_data, es_dir=es_dir):
            raise ValueError("salida de la copia o tabla de recursos inesperada")
        bsa_cache_vistos.add(k_low)
        del resto[k]
    if isinstance(lista, ListaPerfil):
        _comprobar_local(lista, antes, resto)
    if not tx.run_inputs_unchanged(antes, resto, original=origen):
        raise ValueError("cambios no admitidos en la copia de WB")


def publicar(datos: Path, destino: Path, sha: str) -> None:
    if destino.name != PATCH_NAME or os.path.lexists(destino) or lab.digest(_path(datos)) != sha:
        raise ValueError("destino ocupado o salida inválida")
    vista.copiar(datos, destino, sha)


def manifiesto(sitio: Path, lista: Seleccion) -> dict[str, Any]:
    return {
        "schema": 1,
        "game_path": str(sitio / "game"),
        "personal_path": str(sitio / "personal"),
        "local_appdata_path": str(sitio / "local"),
        "patch_name": PATCH_NAME,
        "patchers": {"Leveled Lists": {"enabled": True, "sources": lista.fuentes}},
    }


def solicitud(sitio: Path, lista: Seleccion, entradas: dict[str, vista.Entrada], huella: str) -> dict[str, Any]:
    return {
        "schema": 1,
        "run_id": sitio.parent.name,
        "profile": lista.perfil if isinstance(lista, ListaPerfil) else "WB315RC",
        "profile_fingerprint": huella,
        "manifest_sha256": lab.digest(_path(sitio / "manifest.json")),
        "load_order": list(lista.activos),
        "inputs_sha256": {n: entradas[n.lower()].sha256 for n in lista.activos},
        "output_root": str(sitio / "out"),
    }


def configuracion_motor(sitio: Path) -> str:
    """Configura únicamente carpetas del espacio privado de WB."""
    return (
        f"[General]\nsOblivionPath={sitio / 'game'}\nsOblivionMods={sitio / 'mods'}\n"
        f"sBashModData={sitio / 'bash-data'}\nsInstallersData={sitio / 'installers'}\n"
        f"sPersonalPath={sitio / 'personal'}\nsLocalAppDataPath={sitio / 'local'}\n"
        "[Settings]\nbEnsurePatchExists=False\nbPromptActivateBashedPatch=False\nbShowSplashScreen=False\n"
    )


def preparar(raiz: Path, run: Path, lista: Seleccion, entradas: dict[str, vista.Entrada], huella: str) -> tx.Inventory:
    sitio = _path(run / "snapshot")
    sitio.mkdir()
    for nombre in ("game", "home", "temp", "roaming", "bash-data", "installers", "cache", "mods", "out"):
        (sitio / nombre).mkdir()
    vista.materializar(entradas, sitio / "game/Data")
    for ruta in (run / "game").iterdir():
        if ruta.name != "Data":
            vista.copiar(ruta, sitio / "game" / ruta.name, lab.digest(ruta))
    vista.copiar(run / _INI, sitio / _INI, lab.digest(run / _INI))
    if isinstance(lista, ListaPerfil):
        _path(sitio / _ORDEN).parent.mkdir(parents=True)
        for nombre, filas in ((_ORDEN, lista.orden), (_PLUGINS, lista.plugins(True))):
            with _path(sitio / nombre).open("xb") as stream:
                stream.write(_lineas(filas))
        lab.write(sitio / "profile.json", {"run_id": run.name, "profile": lista.perfil, "profile_fingerprint": huella})
    else:
        for nombre in (_PLUGINS, _ORDEN):
            vista.copiar(run / nombre, sitio / nombre, lab.digest(run / nombre))
    mopy = _path(raiz / _MOTOR / "sources/Mopy")
    for nombre, digest in lab.hashes(mopy).items():
        vista.copiar(mopy / nombre, sitio / "Mopy" / nombre, digest)
    with (sitio / "Mopy/bash.ini").open("x", encoding="utf-8") as ini:
        ini.write(configuracion_motor(sitio))
    lab.write(sitio / "manifest.json", manifiesto(sitio, lista))
    lab.write(sitio / "bridge-request.json", solicitud(sitio, lista, entradas, huella))
    return tx.inventory(sitio)


def entorno(sitio: Path) -> dict[str, str]:
    env = {
        k: os.environ[k]
        for k in (
            "SYSTEMROOT",
            "SYSTEMDRIVE",
            "WINDIR",
            "COMSPEC",
            "PATHEXT",
            "PROCESSOR_ARCHITECTURE",
            "NUMBER_OF_PROCESSORS",
            "PROGRAMFILES",
            "PROGRAMFILES(X86)",
            "PROGRAMW6432",
            "OS",
        )
        if k in os.environ
    }
    win = Path(env["SYSTEMROOT"])
    env["PATH"] = os.pathsep.join([str(win / "System32"), str(win)])
    for clave, carpeta in {
        "TEMP": "temp",
        "TMP": "temp",
        "TMPDIR": "temp",
        "HOME": "home",
        "USERPROFILE": "home",
        "LOCALAPPDATA": "local",
        "APPDATA": "roaming",
        "XDG_CACHE_HOME": "cache",
    }.items():
        env[clave] = str(sitio / carpeta)
    env.update(
        HOMEDRIVE=sitio.drive,
        HOMEPATH=env["HOME"][len(sitio.drive) :],
        PYINSTALLER_RESET_ENVIRONMENT="1",
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
    )
    return env


def verificar(
    raiz: Path,
    run: Path,
    lista: Seleccion,
    entradas: dict[str, vista.Entrada],
    huella: str,
    antes: tx.Inventory,
    original: Path,
) -> tuple[dict[str, object], Path]:
    sitio = _path(run / "snapshot")
    despues = tx.inventory(sitio)
    exigir_escrituras(antes, despues, original, lista=lista)
    if lab.hashes(original / "game") != lab.hashes(run / "game"):
        raise ValueError("cambió el juego durante la ejecución")
    visibles = {e.ruta: e.sha256 for e in entradas.values()}
    if lab.hashes(sitio / "game/Data") != {**visibles, PATCH_NAME: despues["game/Data/" + PATCH_NAME]}:
        raise ValueError("vista materializada distinta de la selección de MO2")
    peticion = solicitud(sitio, lista, entradas, huella)
    if not same_json(lab.read(sitio / "manifest.json"), manifiesto(sitio, lista)) or not same_json(
        lab.read(sitio / "bridge-request.json"), peticion
    ):
        raise ValueError("manifiesto o solicitud divergentes")
    if isinstance(lista, ListaPerfil) and not same_json(
        lab.read(sitio / "profile.json"), {"run_id": run.name, "profile": lista.perfil, "profile_fingerprint": huella}
    ):
        raise ValueError("identidad de la copia distinta de la aprobación")
    datos, archivo = read_wrye_snapshot_result(sitio)
    comprobar_textos(datos["resources"])
    fuentes = {str(f["plugin"]): sorted(cast(list[str], f["tags"])) for f in lista.fuentes}
    esperado = {
        "sidecar_version": "wb315-ll-profile/1" if isinstance(lista, ListaPerfil) else "wb315-ll-snapshot/1",
        "engine": "v315",
        "run_id": run.name,
        "profile": peticion["profile"],
        "profile_fingerprint": huella,
        "request_sha256": lab.digest(sitio / "bridge-request.json"),
        "merger_sha256": MERGER_SHA256,
        "patchers": ["LeveledListsPatcher"],
        "config": {"ListsMerger": {"sources": fuentes, "remove_empty_sublists": False}},
        "load_order": peticion["load_order"],
        "inputs_sha256": peticion["inputs_sha256"],
    }
    if any(not same_json(datos[k], v) for k, v in esperado.items()):
        raise ValueError("identidad, orden o configuración del auxiliar incorrecta")
    actual = leer_estructura(archivo)
    if isinstance(lista, ListaPerfil):
        validar_estructura(actual, lista)
    comparacion = comparar_plugins(referencia(raiz, lista), actual)
    if not comparacion.equivalentes:
        raise ValueError("el parche no iguala la referencia semántica")
    return datos, archivo
