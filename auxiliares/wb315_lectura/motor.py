# SPDX-License-Identifier: GPL-3.0-or-later
"""Adaptación de lectura de la edición de Wrye Bash v315 para listas niveladas.

26 de diciembre de 2026. Selección de entradas externas de la vista de MO2
mediante las colecciones de Wrye Bash. Sólo el Data de trabajo recibe el ESP.
"""

import gettext
import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

from ll315.config import crear_patchers, validar_manifest
from portable315.build import _build_console


def construir(root, vista):
    fuentes = validar_manifest(json.loads((root / "manifest.json").read_text("utf8")), root)
    gettext.NullTranslations().install()
    sys.path.insert(0, str(Path(sys.executable).parent / "sources/Mopy"))
    os.chdir(root / "Mopy")
    from bash import bash as boot
    from bash import bass, bolt, bush, env, initialization
    from bash.game.skyrimse import SteamSkyrimSEGameInfo

    def crear_carpetas(paths, **kwargs):
        for path in paths:
            Path(str(path)).mkdir(parents=True, exist_ok=True)

    def mover(paths, **kwargs):
        for src, dst in paths.items():
            os.replace(str(src), str(dst))

    env.shellMakeDirs = initialization.shellMakeDirs = crear_carpetas
    env.shellMove = mover
    initialization.init_dirs_mopy()
    boot._parse_bash_ini(str(root / "Mopy/bash.ini"))
    opts = SimpleNamespace(
        personalPath=str(root / "personal"), localAppDataPath=str(root / "local"), oblivionMods=str(root / "mods")
    )
    avisos = []
    bush.game = SteamSkyrimSEGameInfo(bolt.GPath(str(root / "game")), opts, avisos)
    bush.game.init()
    if avisos:
        raise ValueError(f"Inicialización con advertencias: {avisos}")
    from bash import bosh, load_order
    from bash.loot_conditions import init_loot_cond_functions
    from bash.patcher.patch_files import PatchFile
    from bash.patcher.patchers.mergers import LeveledListsPatcher

    bush.game.allTags.update(LeveledListsPatcher.patcher_tags)
    bosh.initBosh(bush.game.game_ini_path, bush.game)
    init_loot_cond_functions(load_order, bosh, bush.game)
    bass.settings = bolt.Settings(bolt.PickleDict(bass.dirs["saveBase"].join("BashSettings.dat")))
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
    from portable315.recursos import seleccionar

    rutas = {bolt.FName(k): bolt.GPath(v["path"]) for k, v in vista["files"].items()}
    plugins = {bolt.FName(k): rutas[bolt.FName(k)] for k in vista["order"]}
    archivos = {k: v for k, v in rutas.items() if k.lower().endswith(".bsa")}
    tablas = {str(Path(k)).lower(): v for k, v in rutas.items() if "/" in k}
    recursos = {}

    class Datos(bolt.Path):
        def join(self, *args):
            if len(args) == 1 and bolt.FName(str(args[0])) in rutas:
                return rutas[bolt.FName(str(args[0]))]
            return super().join(*args)

    class Archivos(bosh.BSAInfos):
        _boot_refresh_args = {}

        def __init__(self):
            super().__init__()
            self.dat_loaded = True
            self.refresh(bolt.RefrIn.from_added(list(archivos)), booting=True)

    class Plugin(bosh.ModInfo):
        def isMissingStrings(self, available_bsas, bsa_lo_inis, ci_cached_strings_paths, i_lang):  # noqa: N802 - ABI de Wrye Bash v315
            return super().isMissingStrings(available_bsas, bsa_lo_inis, set(tablas), i_lang)

        def getStringsPaths(self, lang):  # noqa: N802 - ABI de Wrye Bash v315
            return seleccionar(
                self._string_files_paths(lang), tablas, self.str_bsas_sorted, self._store().get_bsa_lo(), recursos
            )

    class Plugins(bosh.ModInfos):
        _boot_refresh_args = {}
        factory_type = Plugin

        def __init__(self):
            super().__init__()
            self.dat_loaded = True
            self.refresh(bolt.RefrIn.from_added({k: {"itsa_ghost": False} for k in plugins}), booting=True)

        def _ModInfos__load_plugin_inis(self, data_folder_path):  # noqa: N802 - ABI de Wrye Bash v315
            if not bush.game.Ini.supports_mod_inis:
                return self.plugin_inis
            resultado = bolt.FNDict()
            for activo in reversed(load_order.cached_active_tuple()):
                ini = self[activo].get_ini_name()
                if ini in rutas:
                    resultado[ini] = bosh.IniFileInfo(rutas[ini], "cp1252")
            return resultado

    bass.dirs["mods"] = Datos(str(root / "game/Data"))
    if bush.game.Bsa.allow_reset_timestamps:
        raise ValueError("No se admite ajustar fechas de archivos")
    bosh.bsaInfos = Archivos()
    coleccion = bosh.bsaInfos
    if (
        coleccion.corrupted
        or coleccion.mismatched_versions
        or set(coleccion) != set(archivos)
        or any(coleccion[k].abs_path != ruta for k, ruta in archivos.items())
    ):
        raise ValueError("El inventario BSA de WB difiere de la consulta")
    mods = Plugins()
    if mods.corrupted or mods.missing_strings:
        raise ValueError("Plugins dañados o sin tablas de idioma")
    if set(mods) != set(plugins) or any(mods[k].abs_path != ruta for k, ruta in plugins.items()):
        raise ValueError("La colección de WB no coincide con la vista de MO2")
    if list(map(str, load_order.cached_lo_tuple())) != vista["order"]:
        raise ValueError("WB cambió el orden de plugins activos o inactivos")
    if list(map(str, load_order.cached_active_tuple())) != vista["active"]:
        raise ValueError("WB reordenó la lista")
    # Leer también las tablas de plugins que el patcher descarte al escanear.
    lang = bosh.oblivionIni.get_ini_language(bush.game)
    for info in mods.values():
        if getattr(info.header.flags1, "localized", False):
            for flujo in info.getStringsPaths(lang):
                flujo.close()
    nombre = bolt.FName("Bashed Patch, 0.esp")
    info = mods.create_new_mod(nombre, wanted_masters=[], author_str="BASHED PATCH")
    patch = PatchFile(info, mods)
    if patch.active_mm or patch.delinquent:
        raise ValueError("Maestros ausentes o fuera de orden")
    patchers, config = crear_patchers(patch, fuentes)
    _build_console(patch, patchers, root)
    activos = list(map(str, load_order.cached_active_tuple()))
    completo = [str(k) for k in load_order.cached_lo_tuple() if k != nombre]
    if completo != vista["order"] or activos != vista["active"] or patch.loadErrorMods:
        raise ValueError(f"El escaneo difiere de la selección {activos}, {patch.loadErrorMods}")
    return {
        "success": True,
        "message": "",
        "engine": "v315",
        "patchers": [type(p).__name__ for p in patch._patcher_instances],
        "artifact_sha256": hashlib.sha256((root / "game/Data" / str(nombre)).read_bytes()).hexdigest(),
        "load_order": activos,
        "config": config,
        "resources": recursos,
    }
