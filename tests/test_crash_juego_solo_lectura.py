"""Ancla: diagnosticar un crash no puede modificar nada, porque ningún módulo del paquete puede escribir.

Es una propiedad del mecanismo y por eso se enumera: qué importa cada módulo y qué usa de ``os``. Un módulo nuevo, un import nuevo o
una llamada que escribe rompen el test. Cuando exista la remediación (que sí escribe), va a tener que declararse acá, aparte, y
ningún módulo de diagnóstico va a poder importarla sin que se note.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from sky_claw.local import crash_juego

_PAQUETE = pathlib.Path(crash_juego.__file__).resolve().parent
_MODULOS = sorted(ruta.relative_to(_PAQUETE).as_posix() for ruta in _PAQUETE.rglob("*.py"))

_PROPIO = "sky_claw.local.crash_juego"

#: Módulo → qué importa. De Sky-Claw figura también cada nombre, porque el módulo solo no alcanza: ``links`` sabe además borrar árboles.
_IMPORTS = {
    "__init__.py": {"__future__", f"{_PROPIO}.lectura"},
    "correlacion.py": {
        "__future__",
        "collections.abc",
        "dataclasses",
        "enum",
        "os",
        "pathlib",
        "re",
        "stat",
        "typing",
        "sky_claw.app.security.links.link_kind_and_identity_or_raise",
        "sky_claw.local.mo2.vfs_attestation.VfsAttestationError",
        "sky_claw.local.mo2.vfs_attestation.read_enabled_mods",
        "sky_claw.local.mo2.vfs_attestation.read_enabled_plugins",
        f"{_PROPIO}.modelos",
    },
    "diagnostico.py": {"__future__", "datetime", "enum", "pydantic", "typing", f"{_PROPIO}.modelos"},
    "formatos.py": {
        "__future__",
        "collections.abc",
        "dataclasses",
        "datetime",
        "enum",
        "re",
        "types",
        "typing",
        f"{_PROPIO}.modelos",
    },
    "fuentes.py": {
        "__future__",
        "collections.abc",
        "datetime",
        "pathlib",
        "typing",
        "sky_claw.aislamiento.perfil_aislado",
        "sky_claw.app.security.known_folders.resolver_known_folder",
        f"{_PROPIO}.correlacion",
        f"{_PROPIO}.lectura",
        f"{_PROPIO}.modelos",
    },
    "lectura.py": {
        "__future__",
        "dataclasses",
        "hashlib",
        "itertools",
        "os",
        "pathlib",
        "re",
        "stat",
        "typing",
        "sky_claw.app.security.links.link_kind_and_identity_or_raise",
        "sky_claw.app.security.links.same_file_identity",
        f"{_PROPIO}.formatos",
        f"{_PROPIO}.modelos",
        f"{_PROPIO}.skse_log",
    },
    "modelos.py": {"__future__", "dataclasses", "datetime", "enum"},
    "reglas.py": {
        "__future__",
        "collections.abc",
        "types",
        "typing",
        "sky_claw.local.mo2.plugin_sources.OFFICIAL_MASTERS",
        f"{_PROPIO}.correlacion",
        f"{_PROPIO}.diagnostico",
        f"{_PROPIO}.modelos",
    },
    "servicio.py": {
        "__future__",
        "collections.abc",
        "logging",
        "pathlib",
        "typing",
        f"{_PROPIO}.correlacion",
        f"{_PROPIO}.diagnostico",
        f"{_PROPIO}.fuentes",
        f"{_PROPIO}.lectura",
        f"{_PROPIO}.modelos",
        f"{_PROPIO}.reglas",
    },
    "sesion.py": {
        "__future__",
        "logging",
        "pathlib",
        "typing",
        f"{_PROPIO}.correlacion",
        f"{_PROPIO}.diagnostico",
        f"{_PROPIO}.fuentes",
        f"{_PROPIO}.modelos",
        f"{_PROPIO}.reglas",
        f"{_PROPIO}.servicio",
    },
    "skse_log.py": {"__future__", "collections.abc", "datetime", "re", "typing", f"{_PROPIO}.modelos"},
}

#: Lo único que se usa de ``os``: nada de ``replace``, ``remove`` ni banderas de escritura como ``O_RDWR``.
_DE_OS = {"fstat", "open", "scandir", "stat_result"}

#: Métodos de ``Path`` o de un archivo abierto que cambian el disco, y ``Path.open``, que puede: acá se abre de una sola forma.
#: ``replace`` va aparte, porque también es un método de ``str`` y de ``datetime``.
_ESCRIBEN = {
    "chmod",
    "hardlink_to",
    "lchmod",
    "mkdir",
    "open",
    "rename",
    "rmdir",
    "symlink_to",
    "touch",
    "truncate",
    "unlink",
    "write",
    "write_bytes",
    "write_text",
    "writelines",
}


def _arbol(modulo: str) -> ast.Module:
    return ast.parse((_PAQUETE / modulo).read_text(encoding="utf-8"))


def _imports(arbol: ast.Module) -> set[str]:
    encontrados: set[str] = set()
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Import):
            encontrados.update(alias.name + (f" as {alias.asname}" if alias.asname else "") for alias in nodo.names)
        elif isinstance(nodo, ast.ImportFrom):
            modulo = "." * nodo.level + (nodo.module or "")
            con_nombres = modulo == "os" or (modulo.startswith("sky_claw") and not modulo.startswith(f"{_PROPIO}."))
            encontrados.update({f"{modulo}.{alias.name}" for alias in nodo.names} if con_nombres else {modulo})
    return encontrados


def _escrituras(arbol: ast.Module) -> list[str]:
    """Las construcciones del módulo que podrían cambiar el disco."""
    halladas = []
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Attribute):
            if isinstance(nodo.value, ast.Name) and nodo.value.id == "os":
                if nodo.attr not in _DE_OS:
                    halladas.append(f"os.{nodo.attr}")
            elif nodo.attr in _ESCRIBEN:
                halladas.append(nodo.attr)
        elif isinstance(nodo, ast.Call):
            funcion = nodo.func
            if isinstance(funcion, ast.Name) and funcion.id in {"open", "getattr", "eval", "exec", "__import__"}:
                permitida = (
                    # Solo ``open(ruta, "rb", opener=…)`` y ``getattr(os, "O_…", 0)`` con banderas que no escriben.
                    funcion.id == "open"
                    and len(nodo.args) == 2
                    and ast.unparse(nodo.args[1]) == "'rb'"
                    and [k.arg for k in nodo.keywords] == ["opener"]
                ) or ast.unparse(nodo) in {"getattr(os, 'O_NOFOLLOW', 0)", "getattr(os, 'O_NONBLOCK', 0)"}
                if not permitida:
                    halladas.append(ast.unparse(nodo))
            elif isinstance(funcion, ast.Attribute) and funcion.attr == "replace" and len(nodo.args) < 2:
                if [k.arg for k in nodo.keywords] != ["tzinfo"]:
                    halladas.append(ast.unparse(nodo))
    return halladas


def test_cada_modulo_declara_lo_que_importa() -> None:
    assert {modulo: _imports(_arbol(modulo)) for modulo in _MODULOS} == _IMPORTS


@pytest.mark.parametrize("modulo", _MODULOS)
def test_ningun_modulo_de_diagnostico_puede_escribir(modulo: str) -> None:
    assert _escrituras(_arbol(modulo)) == []


@pytest.mark.parametrize(
    "codigo",
    [
        "ruta.write_text('x')",
        "ruta.replace(otra)",
        "ruta.replace(target=otra)",
        "ruta.open('w')",
        "ruta.unlink()",
        "archivo.write(b'x')",
        "os.replace(a, b)",
        "os.open(ruta, os.O_RDWR)",
        "open(ruta, 'r+b')",
        "open(ruta, 'rb')",
        "open(ruta, modo)",
        "getattr(os, 'O_TRUNC', 0)",
        "getattr(os, 'remove')(ruta)",
        "exec('x')",
    ],
)
def test_el_ancla_ve_cada_forma_de_escribir(codigo: str) -> None:
    """Sin esto, un detector roto se vería igual que un paquete limpio."""
    assert _escrituras(ast.parse(codigo))


@pytest.mark.parametrize(
    "codigo", ["from os import remove", "import os as so", "from sky_claw.app.security.links import x"]
)
def test_el_ancla_ve_un_import_disfrazado(codigo: str) -> None:
    assert not _imports(ast.parse(codigo)) <= {"os", "sky_claw.app.security.links"}


def test_el_ancla_no_confunde_texto_con_archivos() -> None:
    inocente = "texto.replace('-', '.')\nhora.replace(tzinfo=None)\nos.fstat(3)\nopen(r, 'rb', opener=f)"
    assert _escrituras(ast.parse(inocente)) == []
