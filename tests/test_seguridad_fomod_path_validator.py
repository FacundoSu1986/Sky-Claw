"""Regresión SEC-06: nombres Win32 hostiles y colapso a la raíz en ``path_validator`` y FOMOD.

Verifica:
- ``assert_safe_component`` rechaza caracteres prohibidos por Win32 (``<>:"/\\|?*``), caracteres
  de control (``0x00..0x1F``), punto o espacio final (``"..."``, ``"... "``, ``"Mod."``, ``"Mod "``),
  y nombres de dispositivo reservados por Win32 (``CON``, ``PRN``, ``AUX``, ``NUL``, ``CONIN$``,
  ``CONOUT$``, ``COM0..9``, ``COM¹²³``, ``LPT0..9``, ``LPT¹²³``, con o sin extensión o espacios
  antes del punto).
- ``safe_join`` valida cada segmento crudo contra ``assert_safe_component``, rechaza NUL bytes con
  ``PathViolationError``, rechaza rutas absolutas/con drive, y con ``allow_root=False`` (o si hubo
  segmentos no vacíos que colapsan a la raíz) impide devolver ``root_resolved``.
- ``FomodInstaller._install_fomod`` y su hermano ``_install_simple`` nunca invocan ``os.replace``
  sobre ``mods/`` ante un ``moduleName`` o nombre de archive hostil, y ``_promover_staging`` también
  falla cerrado si ``staging`` coincide con o vive dentro de ``destino``.
- Anclas de hermanos: ``bodyslide_headless`` comparte por identidad las constantes Win32 de
  ``path_validator``, y el AST de ``fomod/installer.py`` exige ``assert_safe_component`` y
  ``safe_join(..., allow_root=False)`` tanto en ``_install_fomod`` como en ``_install_simple``.
"""

from __future__ import annotations

import ast
import pathlib
import zipfile
from typing import Any

import pytest

import sky_claw.local.fomod.installer as installer_module
from sky_claw.app.security import path_validator
from sky_claw.app.security.path_validator import (
    PathValidator,
    PathViolationError,
    assert_safe_component,
    safe_join,
)
from sky_claw.local.fomod.installer import FomodInstaller, _promover_staging
from sky_claw.local.tools import bodyslide_headless

RAIZ = pathlib.Path(__file__).resolve().parent.parent

_DISPOSITIVOS_ESPERADOS = frozenset(
    {"con", "prn", "aux", "nul", "conin$", "conout$"}
    | {f"{base}{d}" for base in ("com", "lpt") for d in "0123456789\u00b9\u00b2\u00b3"}
)
_CARACTERES_PROHIBIDOS_ESPERADOS = frozenset('<>:"/\\|?*')


def _crear_zip(ruta: pathlib.Path, archivos: dict[str, str]) -> pathlib.Path:
    with zipfile.ZipFile(ruta, "w") as zf:
        for nombre, contenido in archivos.items():
            zf.writestr(nombre, contenido)
    return ruta


def _preparar_mods_con_existente(base: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    sandbox = base / "sb"
    mods = sandbox / "mods"
    mods.mkdir(parents=True)
    existente = mods / "ExistingMod"
    existente.mkdir()
    (existente / "keep.txt").write_text("keep", encoding="utf-8")
    return sandbox, mods


# ---------------------------------------------------------------------------
# Reglas Win32 en assert_safe_component y safe_join
# ---------------------------------------------------------------------------


def _componentes_hostiles() -> list[str]:
    casos: list[str] = [
        "...",
        "... ",
        "....",
        "   ",
        "Mod.",
        "Mod ",
        "a:b",
        "foo:stream",
    ]
    for ch in sorted(_CARACTERES_PROHIBIDOS_ESPERADOS):
        casos.append(f"mod{ch}evil")
    for code in range(0x20):
        casos.append(f"mod{chr(code)}evil")
    for disp in sorted(_DISPOSITIVOS_ESPERADOS):
        for variante in (disp, disp.upper()):
            casos.extend([variante, f"{variante}.esp", f"{variante} .zip"])
    return casos


@pytest.mark.parametrize("nombre", _componentes_hostiles(), ids=repr)
def test_assert_safe_component_rechaza_nombres_win32_hostiles(nombre: str) -> None:
    with pytest.raises(PathViolationError):
        assert_safe_component(nombre, field="moduleName")


@pytest.mark.parametrize(
    "nombre",
    [
        "Requiem",
        "SkyUI_5.2-SE",
        "powerofthree's Tweaks",
        "Mod Name (SE)",
        "MódNàme",
        "Dr. Mod",
        ".hidden",
        "CONx",
        "console.esp",
        "a..b",
    ],
)
def test_assert_safe_component_acepta_nombres_reales_de_skyrim(nombre: str) -> None:
    assert assert_safe_component(nombre, field="moduleName") == nombre


@pytest.mark.parametrize(
    "untrusted",
    [
        "...",
        "... ",
        "CON",
        "a:b",
        "sub/...",
        "sub/... ",
        "sub/..",
        "foo:stream",
        "Mod.",
        "Mod ",
    ],
)
def test_safe_join_rechaza_segmentos_win32_y_traversal_aun_con_allow_root_true(
    tmp_path: pathlib.Path,
    untrusted: str,
) -> None:
    with pytest.raises(PathViolationError):
        safe_join(tmp_path, untrusted)


def test_safe_join_controla_allow_root_y_nul_byte(tmp_path: pathlib.Path) -> None:
    assert safe_join(tmp_path, "") == tmp_path.resolve()
    assert safe_join(tmp_path, ".") == tmp_path.resolve()

    with pytest.raises(PathViolationError):
        safe_join(tmp_path, "", allow_root=False)
    with pytest.raises(PathViolationError):
        safe_join(tmp_path, ".", allow_root=False)
    with pytest.raises(PathViolationError):
        safe_join(tmp_path, "mod\x00evil")


@pytest.mark.parametrize(
    "untrusted",
    [
        "CON",
        "sub/Mod.",
        "a:b",
        "../fuera",
        "sub/../otro",
        "mod\x00evil",
        "/etc/shadow",
        "C:\\Windows\\x.dll",
        "C:x.dll",
        "\\\\host\\share\\x.dll",
        "//host/share/x.dll",
    ],
    ids=repr,
)
def test_safe_join_rechaza_la_ruta_cruda_sin_resolver_nada_en_disco(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    untrusted: str,
) -> None:
    # En Windows, resolver un UNC o un dispositivo ya abre la ruta (red incluida) antes del rechazo.
    resueltas: list[str] = []
    real_resolve = pathlib.Path.resolve

    def espia(self: pathlib.Path, strict: bool = False) -> pathlib.Path:
        resueltas.append(str(self))
        return real_resolve(self, strict=strict)

    with monkeypatch.context() as parche:
        parche.setattr(pathlib.Path, "resolve", espia)
        with pytest.raises(PathViolationError):
            safe_join(tmp_path, untrusted)

    assert resueltas == []


# ---------------------------------------------------------------------------
# Regresión E2E: FOMOD (_install_fomod) y hermano simple (_install_simple)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "module_name",
    ["...", "... ", "CON", "a:b", "Mod."],
    ids=repr,
)
async def test_sec06_fomod_module_name_hostil_no_mueve_mods_dir(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    module_name: str,
) -> None:
    sandbox, mods = _preparar_mods_con_existente(tmp_path)
    xml = (
        f"<config><moduleName>{module_name}</moduleName>"
        "<requiredInstallFiles>"
        '<file source="core/plugin.esp" destination="plugin.esp" />'
        "</requiredInstallFiles></config>"
    )
    archive = _crear_zip(
        sandbox / "Evil.zip",
        {"fomod/ModuleConfig.xml": xml, "core/plugin.esp": "esp"},
    )

    replaces: list[tuple[str, str]] = []
    real_replace = installer_module.os.replace

    def espia(src: Any, dst: Any) -> None:
        replaces.append((str(src), str(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(installer_module.os, "replace", espia)
    instalador = FomodInstaller(PathValidator(roots=[sandbox]))

    with pytest.raises(PathViolationError):
        await instalador.install(archive, mods)

    assert replaces == []
    assert (mods / "ExistingMod" / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert [p.name for p in sandbox.iterdir() if p.name.startswith(".mods.skyclaw-backup-")] == []
    assert [p.name for p in mods.iterdir() if p.name.startswith(".skyclaw-staging-")] == []


@pytest.mark.parametrize(
    ("nombre_archivo", "stem_esperado"),
    [
        ("....zip", "..."),
        ("Mod .zip", "Mod "),
    ],
)
async def test_sec06_install_simple_con_stem_hostil_no_mueve_mods_dir(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    nombre_archivo: str,
    stem_esperado: str,
) -> None:
    sandbox, mods = _preparar_mods_con_existente(tmp_path)
    archive = _crear_zip(sandbox / nombre_archivo, {"plugin.esp": "esp"})
    assert archive.stem == stem_esperado

    replaces: list[tuple[str, str]] = []
    real_replace = installer_module.os.replace

    def espia(src: Any, dst: Any) -> None:
        replaces.append((str(src), str(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(installer_module.os, "replace", espia)
    instalador = FomodInstaller(PathValidator(roots=[sandbox]))

    with pytest.raises(PathViolationError):
        await instalador.install(archive, mods)

    assert replaces == []
    assert (mods / "ExistingMod" / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert [p.name for p in sandbox.iterdir() if p.name.startswith(".mods.skyclaw-backup-")] == []
    assert [p.name for p in mods.iterdir() if p.name.startswith(".skyclaw-staging-")] == []


@pytest.mark.parametrize("mod_name", ["CON", "Mod ", "   ", "...", "Mod.", "a:b"], ids=repr)
async def test_sec06_install_simple_directo_rechaza_nombres_win32_sin_mover_mods_dir(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    mod_name: str,
) -> None:
    # CON.zip en Windows se abre como dispositivo de consola antes de llegar a _install_simple.
    sandbox, mods = _preparar_mods_con_existente(tmp_path)
    extract_dir = sandbox / "extract"
    extract_dir.mkdir()
    (extract_dir / "plugin.esp").write_text("esp", encoding="utf-8")

    replaces: list[tuple[str, str]] = []

    def espia(src: Any, dst: Any) -> None:
        replaces.append((str(src), str(dst)))

    monkeypatch.setattr(installer_module.os, "replace", espia)
    instalador = FomodInstaller(PathValidator(roots=[sandbox]))

    with pytest.raises(PathViolationError):
        await instalador._install_simple(extract_dir, mods, mod_name)

    assert replaces == []
    assert (mods / "ExistingMod" / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert [p.name for p in sandbox.iterdir() if p.name.startswith(".mods.skyclaw-backup-")] == []
    assert [p.name for p in mods.iterdir() if p.name.startswith(".skyclaw-staging-")] == []


def test_sec06_promover_staging_rechaza_staging_dentro_o_igual_a_destino(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _sandbox, mods = _preparar_mods_con_existente(tmp_path)
    staging = mods / ".skyclaw-staging-test"
    staging.mkdir()

    replaces: list[tuple[str, str]] = []

    def espia(src: Any, dst: Any) -> None:
        replaces.append((str(src), str(dst)))

    monkeypatch.setattr(installer_module.os, "replace", espia)

    with pytest.raises(PathViolationError):
        _promover_staging(staging, mods)
    with pytest.raises(PathViolationError):
        _promover_staging(mods, mods)

    assert replaces == []
    assert (mods / "ExistingMod" / "keep.txt").read_text(encoding="utf-8") == "keep"


async def test_sec06_control_positivo_fomod_valido_con_destination_vacio_instala(
    tmp_path: pathlib.Path,
) -> None:
    sandbox, mods = _preparar_mods_con_existente(tmp_path)
    xml = (
        "<config><moduleName>NormalMod</moduleName>"
        "<requiredInstallFiles>"
        '<folder source="core" destination="" />'
        "</requiredInstallFiles></config>"
    )
    archive = _crear_zip(
        sandbox / "NormalMod.zip",
        {"fomod/ModuleConfig.xml": xml, "core/plugin.esp": "esp data"},
    )
    instalador = FomodInstaller(PathValidator(roots=[sandbox]))

    resultado = await instalador.install(archive, mods)

    assert resultado.installed is True
    assert resultado.mod_name == "NormalMod"
    assert (mods / "NormalMod" / "plugin.esp").read_text(encoding="utf-8") == "esp data"
    assert (mods / "ExistingMod" / "keep.txt").read_text(encoding="utf-8") == "keep"


# ---------------------------------------------------------------------------
# Anclas de hermanos (fuente única y AST de FomodInstaller)
# ---------------------------------------------------------------------------


def test_sec06_ancla_bodyslide_reutiliza_constantes_win32_de_path_validator() -> None:
    assert bodyslide_headless._DISPOSITIVOS_WIN32 is path_validator.DISPOSITIVOS_RESERVADOS_WIN32
    assert bodyslide_headless._CARACTERES_PROHIBIDOS_WIN32 is path_validator.CARACTERES_PROHIBIDOS_WIN32


def test_sec06_ancla_ast_fomod_y_simple_validan_nombre_y_prohiben_raiz() -> None:
    ruta = RAIZ / "sky_claw" / "local" / "fomod" / "installer.py"
    arbol = ast.parse(ruta.read_text(encoding="utf-8"), filename=str(ruta))

    for nombre_metodo in ("_install_fomod", "_install_simple"):
        [nodo_fn] = [n for n in ast.walk(arbol) if isinstance(n, ast.AsyncFunctionDef) and n.name == nombre_metodo]
        llamadas = [n for n in ast.walk(nodo_fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)]
        assert any(c.func.id == "assert_safe_component" for c in llamadas), (
            f"{nombre_metodo} debe validar el nombre con assert_safe_component"
        )
        tiene_safe_join_sin_raiz = any(
            c.func.id == "safe_join"
            and any(
                kw.arg == "allow_root" and isinstance(kw.value, ast.Constant) and kw.value.value is False
                for kw in c.keywords
            )
            for c in llamadas
        )
        assert tiene_safe_join_sin_raiz, f"{nombre_metodo} debe invocar safe_join(..., allow_root=False)"
