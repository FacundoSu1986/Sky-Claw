"""Driver de laboratorio sobre v315, GPL-3.0-or-later.

Secuencia PBash de PatchDialog.PatchExecute de v315. No modifica el merger.
Edición G54 del 23-12-2026. Extracción de los tres textos por el propio WB.
"""

import gettext
import hashlib
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

from ll315.config import crear_patchers, validar_manifest
from portable315.layout import comprobar


BSA = "ccQDRSSE001-SurvivalMode.bsa"
BSA_HASH = "d951bdc12270e121924702c61e80c05936982d049ed664e169e0f897d5669112"
TABLES = {
    "ccqdrsse001-survivalmode_english.dlstrings": "f713b77164b25506b72b9dbdf70431dfec2690fdee8283a03424cc8765e83b88",
    "ccqdrsse001-survivalmode_english.ilstrings": "af5570f5a1810b7af78caf4bc70a660f0df51e42baf91d4de5b2328de0e83dfc",
    "ccqdrsse001-survivalmode_english.strings": "e64d4fed017c1b33ad3cd6dba6b7444416f14812e5bffdb487a21bcb9b2f3996"
}


def prueba_bsa(root, paths):
    from ll315.safety import regular

    cache = root / "installers/BSA Cache" / BSA / "Strings"
    tables = {}
    for path in paths:
        table = Path(str(path))
        regular(table)
        if table.parent != cache or table.name.lower() in tables or table.stat().st_nlink != 1:
            raise ValueError("tabla ausente del BSA o duplicada")
        tables[table.name.lower()] = hashlib.sha256(table.read_bytes()).hexdigest()
    if tables != TABLES:
        raise ValueError("idioma o tablas distintas del archivo esperado")
    archive = root / "game/Data" / BSA
    regular(archive)
    if archive.stat().st_nlink != 1 or hashlib.sha256(archive.read_bytes()).hexdigest() != BSA_HASH:
        raise ValueError("cambio del BSA")
    return {"archive": BSA, "sha256": BSA_HASH, "tables": tables}


def build(root, *, gui=False):
    root = comprobar(root, "run")
    sources = validar_manifest(json.loads((root / "manifest.json").read_text()), root)
    gettext.NullTranslations().install()
    mopy = root / "Mopy"
    sys.path.insert(0, str(mopy))
    os.chdir(mopy)
    from bash import bass, bolt, bush, env, initialization
    from bash import bash as boot
    from bash.game.skyrimse import GAME_TYPE

    merger = mopy / "bash/patcher/patchers/mergers.py"
    if (
        hashlib.sha256(merger.read_bytes()).hexdigest()
        != "9867946a48a96010d2b4cbbe3266cd7194297e9535ecd62f24fb3d96dc511b4a"
    ):
        raise ValueError("drift del merger v315")

    # No hay UAC ni shell: toda escritura queda en APIs Python auditadas.
    def mkdirs(paths, **kwargs):
        for path in paths:
            Path(str(path)).mkdir(parents=True, exist_ok=True)

    def move(paths, **kwargs):
        for source, target in paths.items():
            os.replace(str(source), str(target))

    env.shellMakeDirs = mkdirs
    initialization.shellMakeDirs = mkdirs
    env.shellMove = move
    initialization.init_dirs_mopy()
    boot._parse_bash_ini(str(mopy / "bash.ini"))
    game_path = bolt.GPath(str(root / "game"))
    candidates = [cls for cls in GAME_TYPE.values() if cls.test_game_path(game_path)]
    if len(candidates) != 1:
        raise ValueError("juego declarado no reconocido; no se permite autodetección")
    opts = SimpleNamespace(
        personalPath=str(root / "personal"),
        localAppDataPath=str(root / "local"),
        oblivionMods=str(root / "mods"),
    )
    warnings = []
    bush.game = candidates[0](game_path, opts, warnings)
    bush.game.init()
    if warnings:
        raise ValueError(f"inicialización no equivalente: {warnings}")
    from bash import bosh, load_order
    from bash.loot_conditions import init_loot_cond_functions
    from bash.patcher.patch_files import PatchFile
    from bash.patcher.patchers.mergers import LeveledListsPatcher

    # El bootstrap gráfico registra los tags de todas sus clases. Aquí sólo
    # registramos los del patcher admitido antes de leer plugins.
    bush.game.allTags.update(LeveledListsPatcher.patcher_tags)

    bosh.initBosh(bush.game.game_ini_path, bush.game)
    init_loot_cond_functions(load_order, bosh, bush.game)
    # Defaults usados en este laboratorio; un acceso nuevo falla.
    bass.settings = bolt.Settings(
        bolt.PickleDict(bass.dirs["saveBase"].join("BashSettings.dat"))
    )
    bass.settings.loadDefaults(
        {
            "bash.mods.autoGhost": False,
            "bash.mods.auto_flag_esl": True,
            "bash.mods.renames": {},
            "bash.mods.ignore_dirty_vanilla_files": True,
            "bash.load_order.lock_active_plugins": False,
            "bash.pluginEncoding": "cp1252",
            "bash.temp_dir": str(root / "temp/wb"),
        }
    )
    bolt.pluginEncoding = bass.settings["bash.pluginEncoding"]
    bosh.bsaInfos = bosh.BSAInfos()
    minfos = bosh.ModInfos()
    plugin = minfos[bolt.FName("ccQDRSSE001-SurvivalMode.esl")]
    resources = prueba_bsa(root, plugin.getStringsPaths("English"))
    name = bolt.FName("Bashed Patch, 0.esp")
    if name in minfos:
        raise ValueError("el laboratorio exige un parche nuevo")
    info = minfos.create_new_mod(name, wanted_masters=[], author_str="BASHED PATCH")
    patch = PatchFile(info, minfos)
    if patch.active_mm or patch.delinquent:
        raise ValueError("masters ausentes o fuera de orden")
    gui_evidence = None
    if gui:
        from ll315.gui_oracle import build_gui

        gui_evidence = build_gui(patch, sources, root)
        effective = {
            "ListsMerger": {
                "sources": {k: sorted(v) for k, v in sources.items()},
                "remove_empty_sublists": False,
            }
        }
    else:
        patchers, effective = crear_patchers(patch, sources)
        _build_console(patch, patchers, root)
    return {
        "success": True,
        "message": "",
        "engine": "v315",
        "patchers": [type(p).__name__ for p in patch._patcher_instances],
        "config": effective,
        "load_order": list(map(str, load_order.cached_active_tuple())),
        "resources": resources,
        "imports": sorted(sys.modules),
        "gui": gui_evidence,
        "artifact_sha256": hashlib.sha256(
            (root / "game/Data" / str(name)).read_bytes()
        ).hexdigest(),
    }


def _build_console(patch, patchers, root):
    from bash import bolt, bush

    progress = bolt.Progress()
    log = bolt.LogFile()
    patch.init_patchers_data(patchers, bolt.SubProgress(progress, 0, 0.1))
    if tuple(type(p) for p in patch._patcher_instances) != tuple(
        type(p) for p in patchers
    ):
        raise ValueError("drift de patchers efectivos")
    patch.initFactories(bolt.SubProgress(progress, 0.1, 0.2))
    patch.scanLoadMods(bolt.SubProgress(progress, 0.2, 0.8))
    patch.buildPatch(log, bolt.SubProgress(progress, 0.8, 0.9))
    if len(patch.used_masters()) > bush.game.Esp.master_limit:
        raise ValueError("el laboratorio no publica patches divididos")
    patch.set_attributes()
    patch.safeSave()
    (root / "patch-log.txt").write_text(log.out.getvalue(), encoding="utf-8")
