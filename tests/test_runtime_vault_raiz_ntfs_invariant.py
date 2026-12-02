"""Ancla del contrato de filesystem del rig de Runtime Vault: toda sonda nativa sobre FS real corre en NTFS VERIFICADO.

**La propiedad del mecanismo:** *la admisión de Runtime Vault (``DRIVE_FIXED`` + ``NTFS`` + ``FILE_PERSISTENT_ACLS``,
ADR 0009) sólo se ejercita en los tests si TODA raíz real que llega a una sonda nativa fue medida con la misma API que
usa producción.* Desde 2026-11-30 la unidad ``D:`` de los runners Windows puede ser ReFS (actions/runner-images#15315)
y ahí viven el workspace, ``--basetemp`` y el cwd. Dos módulos daban por hecho, sin medirlo, que su raíz era NTFS
(``tmp_path`` y ``TemporaryDirectory(dir=".")``) y quedaron rojos según la VM que tocara; sus hermanos usaban
``%TEMP%`` y pasaban porque ahí sí había NTFS, también sin medirlo.

**Enumera, no muestrea.** El conjunto de módulos de ``tests/`` que invocan las sondas (``inspect_golden_protection``,
``probe_node_evidence``) se detecta por AST y se congela por igualdad literal. Un módulo nuevo rompe el ancla hasta que
recibe su receta: tomar ``tmp_path_ntfs`` o llamar a ``exigir_raiz_ntfs`` sobre su raíz. No hay exenciones por prosa:
en ``test_runtime_vault_protection.py`` el único uso de ``tmp_path`` con sonda admitido es el conjunto literal de tests
portables que fallan en la validación de entrada ANTES de mirar el volumen (y que por eso corren también en POSIX).

El producto no cambia: ReFS sigue siendo ``UNSUPPORTED`` (ADR 0009, regla anti-optimismo). Lo que cambia es que el
test ya no confunde «el volumen de la VM» con «el volumen que exige el contrato».
"""

from __future__ import annotations

import ast
import os
import pathlib
import sys
import tempfile

import pytest

from tests._raiz_ntfs import (
    DRIVE_FIXED,
    PREFIJO_RAIZ_PROPIA,
    RaizTemporalNoAdmitidaError,
    VolumenMedido,
    admitir,
    crear_directorio_de_test,
    crear_raiz_ntfs_propia,
    exigir_raiz_ntfs,
    limpiar_raiz_propia,
    medir_volumen,
)

_TESTS = pathlib.Path(__file__).resolve().parent
_SONDAS = frozenset({"inspect_golden_protection", "probe_node_evidence"})

#: Módulos de ``tests/`` que invocan una sonda nativa. Igualdad literal: agregar uno exige escribirle su receta.
_CENSO = frozenset(
    {
        "s4c_crash_worker.py",
        "s4d_crash_worker.py",
        "test_runtime_vault_mutation_executor.py",
        "test_runtime_vault_node_evidence.py",
        "test_runtime_vault_protection.py",
        "test_runtime_vault_s4c_windows_rig.py",
        "test_runtime_vault_s4d_windows_rig.py",
        "test_runtime_vault_target_dacl.py",
    }
)

#: Tests de protección que reciben ``tmp_path`` y llaman a la sonda SIN llegar a la admisión de volumen: fallan antes
#: (ruta inexistente, archivo en vez de directorio, ``stat`` inicial que lanza). Corren también en POSIX.
_PORTABLES_CON_TMP_PATH = frozenset(
    {
        "TestModelosEInvariantes::test_gp_t24_input_error_path_inexistente",
        "TestModelosEInvariantes::test_gp_t24_input_error_path_archivo",
        "TestModelosEInvariantes::test_gp_t24_observacion_inicial_oserror_unknown",
    }
)


def _arbol(nombre: str) -> ast.Module:
    return ast.parse((_TESTS / nombre).read_text(encoding="utf-8"))


def _nombre_llamado(nodo: ast.Call) -> str | None:
    if isinstance(nodo.func, ast.Name):
        return nodo.func.id
    if isinstance(nodo.func, ast.Attribute):
        return nodo.func.attr
    return None


def _llama_a(arbol: ast.AST, nombres: frozenset[str]) -> bool:
    return any(isinstance(n, ast.Call) and _nombre_llamado(n) in nombres for n in ast.walk(arbol))


def _funciones_de_test(arbol: ast.Module) -> list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    salida: list[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]] = []
    for nodo in arbol.body:
        if isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)) and nodo.name.startswith("test"):
            salida.append((nodo.name, nodo))
        elif isinstance(nodo, ast.ClassDef):
            for hijo in nodo.body:
                if isinstance(hijo, (ast.FunctionDef, ast.AsyncFunctionDef)) and hijo.name.startswith("test"):
                    salida.append((f"{nodo.name}::{hijo.name}", hijo))
    return salida


def _parametros(funcion: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    return {a.arg for a in funcion.args.args + funcion.args.kwonlyargs}


# ---------------------------------------------------------------------------------------------------------------------
# Censo y recetas (AST, corre en todas las plataformas)
# ---------------------------------------------------------------------------------------------------------------------


def test_el_censo_de_modulos_que_invocan_sondas_nativas_esta_congelado() -> None:
    # Arrange
    encontrados = {
        p.name
        for p in _TESTS.rglob("*.py")
        if p.name != pathlib.Path(__file__).name and _llama_a(ast.parse(p.read_text(encoding="utf-8")), _SONDAS)
    }
    # Act / Assert
    assert encontrados == _CENSO


@pytest.mark.parametrize("modulo", sorted(_CENSO))
def test_todo_modulo_del_censo_verifica_su_raiz_ntfs(modulo: str) -> None:
    # Arrange
    arbol = _arbol(modulo)
    usa_fixture = any("tmp_path_ntfs" in _parametros(f) for f in ast.walk(arbol) if isinstance(f, ast.FunctionDef))
    llama_exigir = _llama_a(arbol, frozenset({"exigir_raiz_ntfs"}))
    # Act / Assert
    assert usa_fixture or llama_exigir, f"{modulo}: invoca una sonda nativa sin verificar que su raíz sea NTFS"


@pytest.mark.parametrize("modulo", sorted(_CENSO))
def test_ningun_modulo_del_censo_crea_su_raiz_en_el_cwd(modulo: str) -> None:
    # Arrange: el cwd es el workspace, que puede ser ReFS; ``dir="."`` era la forma de la familia A en node_evidence.
    arbol = _arbol(modulo)
    en_cwd = [
        ast.unparse(n)
        for n in ast.walk(arbol)
        if isinstance(n, ast.Call)
        and _nombre_llamado(n) in {"TemporaryDirectory", "mkdtemp", "NamedTemporaryFile", "mkstemp"}
        and any(k.arg == "dir" and isinstance(k.value, ast.Constant) and k.value.value == "." for k in n.keywords)
    ]
    # Act / Assert
    assert en_cwd == []


def test_en_protection_tmp_path_con_sonda_solo_queda_en_los_tests_portables() -> None:
    # Arrange
    arbol = _arbol("test_runtime_vault_protection.py")
    con_tmp_path = {
        nombre
        for nombre, funcion in _funciones_de_test(arbol)
        if "tmp_path" in _parametros(funcion) and _llama_a(funcion, _SONDAS)
    }
    # Act / Assert
    assert con_tmp_path == _PORTABLES_CON_TMP_PATH


def test_los_tests_portables_de_protection_no_son_exclusivos_de_windows() -> None:
    # Arrange: si uno de los exentos pasara a ser sólo Windows, llegaría a la admisión y debería usar tmp_path_ntfs.
    arbol = _arbol("test_runtime_vault_protection.py")
    funciones = dict(_funciones_de_test(arbol))
    # Act
    exclusivos = {nombre for nombre in _PORTABLES_CON_TMP_PATH if "win32" in ast.unparse(funciones[nombre])}
    # Assert
    assert exclusivos == set()


def test_el_arbol_descartable_de_node_evidence_nace_de_tmp_path_ntfs() -> None:
    # Arrange
    arbol = _arbol("test_runtime_vault_node_evidence.py")
    fixtures = [n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef) and n.name == "tree_descartable"]
    # Act / Assert
    assert len(fixtures) == 1
    assert "tmp_path_ntfs" in _parametros(fixtures[0])


def test_el_helper_no_omite_ni_marca_xfail() -> None:
    # Arrange: el helper falla cerrado; nunca convierte «no hay NTFS» en un skip.
    arbol = _arbol("_raiz_ntfs.py")
    # Act
    prohibidas = [
        ast.unparse(n) for n in ast.walk(arbol) if isinstance(n, ast.Call) and _nombre_llamado(n) in {"skip", "xfail"}
    ]
    importa_pytest = any(
        isinstance(n, (ast.Import, ast.ImportFrom))
        and any(a.name.split(".")[0] == "pytest" for a in n.names)
        or (isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[0] == "pytest")
        for n in ast.walk(arbol)
    )
    # Assert: tampoco importa pytest — los workers S4C/S4D (subprocesos) lo usan fuera de pytest.
    assert prohibidas == []
    assert not importa_pytest


def test_el_fixture_solo_omite_por_plataforma_y_nunca_por_filesystem() -> None:
    # Arrange
    arbol = ast.parse((_TESTS / "conftest.py").read_text(encoding="utf-8"))
    fixtures = [n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef) and n.name == "tmp_path_ntfs"]
    assert len(fixtures) == 1
    fixture = fixtures[0]
    # Act
    omisiones = [n for n in ast.walk(fixture) if isinstance(n, ast.Call) and _nombre_llamado(n) in {"skip", "xfail"}]
    guardas = [n for n in ast.walk(fixture) if isinstance(n, ast.If) and "sys.platform" in ast.unparse(n.test)]
    # Assert: exactamente una omisión, y vive dentro de la guarda de plataforma (replica el skip que esos tests ya
    # tenían fuera de Windows).
    assert len(omisiones) == 1
    assert len(guardas) == 1
    assert any(o is n for n in ast.walk(guardas[0]) for o in omisiones)


# ---------------------------------------------------------------------------------------------------------------------
# Decisión de admisión (pura): la misma regla que la admisión de producción
# ---------------------------------------------------------------------------------------------------------------------


def _vol(filesystem: str | None, acls: bool | None, tipo: int | None) -> VolumenMedido:
    return VolumenMedido(
        ruta="X:\\raiz", filesystem=filesystem, persistent_acls=acls, drive_type=tipo, error_de_observacion=None
    )


@pytest.mark.parametrize(
    ("filesystem", "acls", "tipo", "admitido"),
    [
        ("NTFS", True, DRIVE_FIXED, True),
        ("ReFS", True, DRIVE_FIXED, False),
        ("NTFS", False, DRIVE_FIXED, False),
        ("NTFS", True, 2, False),  # DRIVE_REMOVABLE
        ("NTFS", True, 4, False),  # DRIVE_REMOTE
        ("exFAT", False, DRIVE_FIXED, False),
        ("ntfs", True, DRIVE_FIXED, False),  # la comparación de producción es exacta
        (None, None, None, False),
    ],
)
def test_admitir_replica_la_admision_de_runtime_vault(
    filesystem: str | None, acls: bool | None, tipo: int | None, admitido: bool
) -> None:
    # Arrange
    volumen = _vol(filesystem, acls, tipo)
    # Act
    motivo = admitir(volumen)
    # Assert
    assert (motivo is None) is admitido


def test_un_error_de_observacion_nunca_se_admite() -> None:
    # Arrange
    volumen = VolumenMedido(
        ruta="X:\\r", filesystem="NTFS", persistent_acls=True, drive_type=DRIVE_FIXED, error_de_observacion="boom"
    )
    # Act / Assert
    assert admitir(volumen) is not None


def test_exigir_raiz_ntfs_falla_cerrado_con_diagnostico_explicito() -> None:
    # Arrange
    refs = _vol("ReFS", True, DRIVE_FIXED)
    # Act
    with pytest.raises(RaizTemporalNoAdmitidaError) as exc:
        exigir_raiz_ntfs(pathlib.Path("X:\\raiz"), medir=lambda _ruta: refs)
    # Assert: es un AssertionError (pytest lo reporta como FALLA, no como error de colección ni omisión) y dice qué
    # midió y cómo corregirlo.
    assert isinstance(exc.value, AssertionError)
    mensaje = str(exc.value)
    assert "ReFS" in mensaje
    assert "TEMP" in mensaje


def test_exigir_raiz_ntfs_devuelve_la_medicion_cuando_admite() -> None:
    # Arrange
    ntfs = _vol("NTFS", True, DRIVE_FIXED)
    # Act / Assert
    assert exigir_raiz_ntfs(pathlib.Path("X:\\raiz"), medir=lambda _ruta: ntfs) is ntfs


def test_la_raiz_propia_se_crea_bajo_la_base_y_se_reverifica_despues_de_crearla(tmp_path: pathlib.Path) -> None:
    # Arrange: un junction bajo %TEMP% podría llevar la raíz creada a otro volumen; por eso se mide ANTES y DESPUÉS.
    medidas: list[str] = []

    def medir(ruta: pathlib.Path) -> VolumenMedido:
        medidas.append(str(ruta))
        return _vol("NTFS", True, DRIVE_FIXED)

    # Act
    raiz = crear_raiz_ntfs_propia(base=tmp_path, medir=medir)
    try:
        # Assert
        assert raiz.parent == tmp_path
        assert raiz.name.startswith(PREFIJO_RAIZ_PROPIA)
        assert medidas == [str(tmp_path), str(raiz)]
    finally:
        limpiar_raiz_propia(raiz, base=tmp_path)
    assert not raiz.exists()


def test_el_directorio_de_test_se_crea_dentro_de_la_raiz_de_sesion_y_se_mide(tmp_path: pathlib.Path) -> None:
    # Arrange
    medidas: list[str] = []

    def medir(ruta: pathlib.Path) -> VolumenMedido:
        medidas.append(str(ruta))
        return _vol("NTFS", True, DRIVE_FIXED)

    # Act
    directorio = crear_directorio_de_test(tmp_path, medir=medir)
    # Assert
    assert directorio.parent == tmp_path
    assert medidas == [str(directorio)]


def test_el_directorio_de_test_falla_si_cae_fuera_de_ntfs(tmp_path: pathlib.Path) -> None:
    # Arrange / Act / Assert
    with pytest.raises(RaizTemporalNoAdmitidaError):
        crear_directorio_de_test(tmp_path, medir=lambda _ruta: _vol("ReFS", True, DRIVE_FIXED))


def test_la_limpieza_vive_en_un_finalizador_de_sesion_no_en_el_fixture_por_test() -> None:
    # Arrange: un test puede parchear os.unlink/os.rmdir y el monkeypatch se deshace DESPUÉS de los fixtures pedidos
    # por el test (regresión real: ERROR at teardown de test_gp_t20_monkeypatch_python_mutators en la ronda 1).
    arbol = ast.parse((_TESTS / "conftest.py").read_text(encoding="utf-8"))
    fixtures = {n.name: n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef)}
    por_test = fixtures["tmp_path_ntfs"]
    de_sesion = fixtures["_raiz_ntfs_de_sesion"]
    # Act
    limpia_por_test = _llama_a(por_test, frozenset({"limpiar_raiz_propia", "rmtree_link_aware", "rmtree"}))
    limpia_en_sesion = _llama_a(de_sesion, frozenset({"limpiar_raiz_propia"}))
    alcance = [
        k.value.value
        for d in de_sesion.decorator_list
        if isinstance(d, ast.Call)
        for k in d.keywords
        if k.arg == "scope" and isinstance(k.value, ast.Constant)
    ]
    # Assert
    assert not limpia_por_test
    assert limpia_en_sesion
    assert alcance == ["session"]


def test_si_la_raiz_creada_cae_en_otro_volumen_se_borra_y_falla(tmp_path: pathlib.Path) -> None:
    # Arrange
    def medir(ruta: pathlib.Path) -> VolumenMedido:
        return _vol("NTFS", True, DRIVE_FIXED) if ruta == tmp_path else _vol("ReFS", True, DRIVE_FIXED)

    # Act
    with pytest.raises(RaizTemporalNoAdmitidaError):
        crear_raiz_ntfs_propia(base=tmp_path, medir=medir)
    # Assert: no deja basura propia
    assert [p for p in tmp_path.iterdir() if p.name.startswith(PREFIJO_RAIZ_PROPIA)] == []


def test_la_limpieza_rechaza_borrar_fuera_de_su_raiz_propia(tmp_path: pathlib.Path) -> None:
    # Arrange
    ajeno = tmp_path / "ajeno"
    ajeno.mkdir()
    (ajeno / "dato.txt").write_text("no tocar", encoding="utf-8")
    otra_base = tmp_path / "otra"
    otra_base.mkdir()
    propio_en_otra_base = otra_base / f"{PREFIJO_RAIZ_PROPIA}x"
    propio_en_otra_base.mkdir()
    # Act / Assert: sin el prefijo propio, o fuera de la base declarada, no borra nada.
    with pytest.raises(ValueError):
        limpiar_raiz_propia(ajeno, base=tmp_path)
    with pytest.raises(ValueError):
        limpiar_raiz_propia(propio_en_otra_base, base=tmp_path)
    with pytest.raises(ValueError):
        limpiar_raiz_propia(tmp_path, base=tmp_path)
    assert (ajeno / "dato.txt").read_text(encoding="utf-8") == "no tocar"
    assert propio_en_otra_base.is_dir()


# ---------------------------------------------------------------------------------------------------------------------
# Windows real: el fixture entrega NTFS medido y el oráculo de admisión coincide con el veredicto de la sonda
# ---------------------------------------------------------------------------------------------------------------------

_SOLO_WINDOWS = pytest.mark.skipif(
    sys.platform != "win32", reason="La medición nativa de volumen sólo existe en Windows"
)


@_SOLO_WINDOWS
def test_tmp_path_ntfs_entrega_una_raiz_propia_ntfs_admitida(tmp_path_ntfs: pathlib.Path) -> None:
    # Arrange / Act
    medicion = exigir_raiz_ntfs(tmp_path_ntfs)
    # Assert
    assert medicion.filesystem == "NTFS"
    assert medicion.persistent_acls is True
    assert medicion.drive_type == DRIVE_FIXED
    assert tmp_path_ntfs.parent.name.startswith(PREFIJO_RAIZ_PROPIA)
    assert tmp_path_ntfs.parent.parent == pathlib.Path(tempfile.gettempdir()).resolve()


@_SOLO_WINDOWS
@pytest.mark.parametrize("origen", ["cwd", "tempfile.gettempdir()"])
def test_la_sonda_de_produccion_rechaza_exactamente_lo_que_el_helper_no_admite(origen: str) -> None:
    """Oráculo real: en una VM con D: ReFS, el cwd ejercita el rechazo REAL (UNSUPPORTED) de la sonda de producción.

    No se omite según el volumen: en cada VM compara la medición del helper con el veredicto de producción sobre la
    misma raíz. Si D: es NTFS, el caso del cwd verifica la admisión positiva; si es ReFS, verifica el rechazo.
    """
    from sky_claw.local.runtime_vault.node_evidence import NativeEvidenceUnsupportedError, probe_node_evidence
    from sky_claw.local.runtime_vault.protection import GoldenProtectionState, inspect_golden_protection

    # Arrange
    base = pathlib.Path(os.getcwd() if origen == "cwd" else tempfile.gettempdir()).resolve()
    with tempfile.TemporaryDirectory(dir=base, prefix="skyclaw-oraculo-") as td:
        raiz = pathlib.Path(td)
        (raiz / "a.dat").write_bytes(b"oraculo")
        admitido = admitir(medir_volumen(raiz)) is None
        # Act
        estado = inspect_golden_protection(raiz).state
        try:
            probe_node_evidence(raiz)
            sonda_rechaza = False
        except NativeEvidenceUnsupportedError:
            sonda_rechaza = True
        # Assert
        assert (estado is GoldenProtectionState.UNSUPPORTED) is (not admitido)
        assert sonda_rechaza is (not admitido)
