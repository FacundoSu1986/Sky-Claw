"""Adaptador al ABI de v315; no contiene algoritmo de fusión. GPL-3.0-or-later."""

from collections import defaultdict
from pathlib import Path


def validar_manifest(raw, root):
    """El laboratorio no acepta paths ni opciones distintos de su receta."""
    keys = {
        "schema",
        "game_path",
        "personal_path",
        "local_appdata_path",
        "patch_name",
        "patchers",
    }
    if (
        not isinstance(raw, dict)
        or set(raw) != keys
        or type(raw["schema"]) is not int
        or raw["schema"] != 1
    ):
        raise ValueError("manifiesto no reconocido")
    for key, suffix in [
        ("game_path", "game"),
        ("personal_path", "personal"),
        ("local_appdata_path", "local"),
    ]:
        if not isinstance(raw[key], str) or Path(raw[key]) != root / suffix:
            raise ValueError(f"drift de {key}")
    if (
        raw["patch_name"] != "Bashed Patch, 0.esp"
        or not isinstance(raw["patchers"], dict)
        or set(raw["patchers"]) != {"Leveled Lists"}
    ):
        raise ValueError("patcher o target no autorizado")
    ll = raw["patchers"]["Leveled Lists"]
    if (
        not isinstance(ll, dict)
        or set(ll) != {"enabled", "sources"}
        or ll["enabled"] is not True
        or not isinstance(ll["sources"], list)
        or not ll["sources"]
    ):
        raise ValueError("configuración Leveled Lists inválida")
    result = {}
    seen = set()
    for source in ll["sources"]:
        if not isinstance(source, dict) or set(source) != {"plugin", "tags"}:
            raise ValueError("fuente no reconocida")
        name, tags = source["plugin"], source["tags"]
        if (
            not isinstance(name, str)
            or not name
            or "/" in name
            or "\\" in name
            or Path(name).suffix.casefold() not in {".esm", ".esp", ".esl"}
            or ":" in name
        ):
            raise ValueError("nombre de fuente inválido")
        if name.casefold() in seen:
            raise ValueError("fuente duplicada")
        seen.add(name.casefold())
        if (
            not isinstance(tags, list)
            or any(not isinstance(t, str) or t not in {"Relev", "Delev"} for t in tags)
            or len(tags) != len(set(tags))
        ):
            raise ValueError("tags no reconocidas o duplicadas")
        result[name] = tags[:]
    return result


def crear_patchers(archivo, sources):
    """Construye exactamente un patcher; las fuentes no se filtran en silencio."""
    from bash.bolt import FName
    from bash.patcher.patchers.mergers import LeveledListsPatcher

    if not isinstance(sources, dict) or not sources:
        raise ValueError("sources debe ser un objeto explícito no vacío")
    choices = defaultdict(set)
    for plugin, tags in sources.items():
        if not isinstance(plugin, str) or not plugin or "/" in plugin or "\\" in plugin:
            raise ValueError("nombre de fuente inválido")
        nombre = FName(plugin)
        if nombre in choices:
            raise ValueError("fuente duplicada")
        if nombre not in archivo.all_plugins or nombre not in archivo.load_dict:
            raise ValueError(f"fuente ausente o no activa antes del parche: {plugin}")
        if not isinstance(tags, list) or any(
            not isinstance(t, str) or t not in {"Relev", "Delev"} for t in tags
        ):
            raise ValueError("tags no reconocidas")
        if len(tags) != len(set(tags)):
            raise ValueError("tags duplicadas")
        choices[nombre] = set(tags)
    for nombre, tags in choices.items():
        archivo.all_tags[nombre] = (
            archivo.all_tags[nombre] - {"Relev", "Delev"}
        ) | tags
    patcher = LeveledListsPatcher(
        "Leveled Lists",
        archivo,
        [nombre for nombre, tags in choices.items() if tags],
        False,
        choices,
    )
    return (patcher,), {
        "ListsMerger": {
            "sources": {str(k): sorted(v) for k, v in choices.items()},
            "remove_empty_sublists": False,
        }
    }
