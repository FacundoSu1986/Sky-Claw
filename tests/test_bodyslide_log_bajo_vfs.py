"""BodySlide: el ``Log_BS.txt`` se atribuye donde lo deja el lanzador, también bajo MO2/USVFS.

Hallazgo A del seco del rig N1 (2026-12-08): bajo USVFS, BodySlide crea el log que no existía en
el ``overwrite`` de MO2, no en la carpeta física del exe. El runner lo buscaba solo junto al exe,
así que una corrida que construyó bien terminaba en ``EVIDENCE_INCOMPLETE``. Le pasaría a todo
usuario que use BodySlide desde MO2.

Propiedad del mecanismo: *el log solo se atribuye bien si el runner mira TODOS los lugares donde el
lanzador puede dejarlo, y atribuye solo cuando cambió exactamente uno*. El lanzador es quien sabe
dónde escribe su spawn, así que el contrato del lanzador declara esos lugares
(``rutas_del_log``): standalone, solo junto al exe; brokered, junto al exe, en la misma ruta
relativa de cada mod, en el ``overwrite`` y en el ``Data`` físico. Cero cambios o más de uno no
se atribuyen (fallo cerrado: dos logs nuevos no prueban cuál es de esta corrida).

Anclas: la familia de lanzadores de producción se detecta por AST y se congela por igualdad; todo
lanzador nuevo rompe el censo hasta declarar sus rutas.
"""

from __future__ import annotations

import ast
import pathlib
from typing import Any
from unittest.mock import patch

import pytest

from sky_claw.local.mo2.brokered_bodyslide import BrokeredBodySlideLanzador, VfsRequiredBodySlideLanzador
from sky_claw.local.mo2.vfs_contracts import VFS_PROTOCOL_VERSION, VfsJob, VfsJobResult
from sky_claw.local.tools.bodyslide_headless import ManifiestoArtefactos
from sky_claw.local.tools.bodyslide_journal import AlmacenDeJournal
from sky_claw.local.tools.bodyslide_lanzador import NOMBRE_DEL_LOG
from sky_claw.local.tools.bodyslide_runner import BodySlideConfig, BodySlideRunner, LanzadorStandalone
from sky_claw.local.tools.bodyslide_staging import crear_staging

RAIZ = pathlib.Path(__file__).resolve().parents[1]
RUN_ID = "0123456789abcdef0123456789abcdef"
EXE_BYTES = b"MZ BodySlide de prueba"
REL = pathlib.Path("CalienteTools") / "BodySlide"
MOD_BODYSLIDE = "BodySlide and Outfit Studio"
_CONFIG = "<Config>\n  <TargetGame>4</TargetGame>\n  <ProjectPath>/mis/proyectos</ProjectPath>\n</Config>\n"
_APP = "<BodySlideConfig><SelectedPreset>Viejo</SelectedPreset></BodySlideConfig>\n"
_LOG_VIEJO = "[#Log 2026-12-01]\nAll command-line build sets processed successfully!\n"
_LOG_NUEVO = "[#Log 2026-12-08]\nAll command-line build sets processed successfully!\n"
_MANIFIESTO = ManifiestoArtefactos(
    nif_requeridos=1, nif_rutas=frozenset({"meshes/cuerpo.nif"}), verificado=True, procedencia="fixture"
)


# --------------------------------------------------------------------- escenario MO2


def _escenario(tmp_path: pathlib.Path) -> dict[str, pathlib.Path]:
    """Instancia MO2 como la del rig: BodySlide instalado como mod, CBBE en otro mod, overwrite vacío."""
    mo2 = tmp_path / "MO2"
    perfil = mo2 / "profiles" / "N1"
    mods = mo2 / "mods"
    data = tmp_path / "Skyrim" / "Data"
    exe = mods / MOD_BODYSLIDE / REL / "BodySlide x64.exe"
    for carpeta in (perfil, mods / "CBBE" / "meshes", mods / "Viejo", data, exe.parent, mo2 / "overwrite"):
        carpeta.mkdir(parents=True, exist_ok=True)
    # ``Viejo`` está instalado pero deshabilitado: USVFS no lo expone al perfil (review Codex #1139).
    (perfil / "modlist.txt").write_text(f"+{MOD_BODYSLIDE}\n+CBBE\n-Viejo\n", encoding="utf-8-sig")
    (perfil / "plugins.txt").write_text("", encoding="utf-8")
    exe.write_bytes(EXE_BYTES)
    (exe.parent / "Config.xml").write_text(_CONFIG, encoding="utf-8")
    (exe.parent / "BodySlide.xml").write_text(_APP, encoding="utf-8")
    return {"mo2": mo2, "mods": mods, "data": data, "exe": exe, "overwrite": mo2 / "overwrite"}


class _BrokerQueDejaElLog:
    """Broker falso: «corre» BodySlide, deja la malla en el staging y escribe el log donde se le pida."""

    def __init__(self, logs: dict[pathlib.Path, str]) -> None:
        self.logs = logs
        self.jobs: list[VfsJob] = []

    async def submit(self, job: VfsJob, **_kwargs: Any) -> VfsJobResult:
        self.jobs.append(job)
        malla = pathlib.Path(str(job.payload["target"])) / "meshes" / "cuerpo.nif"
        malla.parent.mkdir(parents=True, exist_ok=True)
        malla.write_bytes(b"\x00")
        for ruta, texto in self.logs.items():
            ruta.parent.mkdir(parents=True, exist_ok=True)
            with ruta.open("a", encoding="utf-8") as archivo:
                archivo.write(texto)
        return VfsJobResult(
            protocol_version=VFS_PROTOCOL_VERSION,
            job_id="job-1",
            success=True,
            message="",
            exit_code=0,
            stdout="",
            stderr="",
            outputs=(),
            rollback_state="not_required",
            attestation=None,
            tool_result={"return_code": 0},
        )


@pytest.fixture(autouse=True)
def _exe_de_prueba_atestiguado(monkeypatch: pytest.MonkeyPatch) -> None:
    """Los exes de estos tests son sintéticos; el registro real se prueba en su propio archivo."""
    monkeypatch.setattr("sky_claw.local.mo2.brokered_bodyslide.es_hash_atestiguado", lambda _sha: True)


def _lanzador(
    rutas: dict[str, pathlib.Path], broker: Any, *, overwrite_mod: str | None = None
) -> BrokeredBodySlideLanzador:
    return BrokeredBodySlideLanzador(
        broker=broker,
        instance_id="portable-main",
        profile="N1",
        data_root=rutas["mo2"],
        mods_dir=rutas["mods"],
        install_root=rutas["mo2"],
        virtual_data_dir=rutas["data"],
        overwrite_mod=overwrite_mod,
    )


def _runner(tmp_path: pathlib.Path, rutas: dict[str, pathlib.Path], lanzador: Any) -> BodySlideRunner:
    return BodySlideRunner(
        BodySlideConfig(
            bodyslide_exe=rutas["exe"],
            game_path=rutas["data"].parent,
            quiet_verified=True,
            expected_target_game=4,
            almacen_de_journal=AlmacenDeJournal(tmp_path / "state" / "bodyslide_journal", endurecer=lambda _p: None),
            lanzador=lanzador,
        )
    )


async def _correr(tmp_path: pathlib.Path, rutas: dict[str, pathlib.Path], lanzador: Any) -> Any:
    staging = crear_staging(rutas["mods"], RUN_ID, endurecer=lambda _p: None)
    runner = _runner(tmp_path, rutas, lanzador)
    # La prueba de atribución necesita un journal recuperable sin consultar la máquina real.
    with patch("sky_claw.local.tools.bodyslide_journal.identidad_de_maquina", return_value="maquina-de-prueba"):
        return await runner.run_batch(
            "SkyClaw N1",
            str(staging.salida),
            manifest=_MANIFIESTO,
            preset="SkyClaw N1",
            preset_verified=True,
            staging=staging,
        )


# --------------------------------------------------------------------- corridas brokered


async def test_el_log_nuevo_en_el_overwrite_se_atribuye(tmp_path: pathlib.Path) -> None:
    """Reproduce el hallazgo A: el log no existía y USVFS lo creó en el overwrite."""
    # Arrange
    rutas = _escenario(tmp_path)
    broker = _BrokerQueDejaElLog({rutas["overwrite"] / REL / NOMBRE_DEL_LOG: _LOG_NUEVO})

    # Act
    resultado = await _correr(tmp_path, rutas, _lanzador(rutas, broker))

    # Assert
    assert resultado.estado == "SUCCESS", resultado.message
    assert not (rutas["exe"].parent / NOMBRE_DEL_LOG).exists()


async def test_el_log_que_ya_estaba_en_un_mod_y_crece_se_atribuye(tmp_path: pathlib.Path) -> None:
    """USVFS edita en su lugar un archivo que ya existe en un mod (el operador movió el overwrite)."""
    rutas = _escenario(tmp_path)
    en_mod = rutas["mods"] / "CBBE" / REL / NOMBRE_DEL_LOG
    en_mod.parent.mkdir(parents=True)
    en_mod.write_text(_LOG_VIEJO, encoding="utf-8")
    broker = _BrokerQueDejaElLog({en_mod: _LOG_NUEVO})

    resultado = await _correr(tmp_path, rutas, _lanzador(rutas, broker))

    assert resultado.estado == "SUCCESS", resultado.message


async def test_el_log_que_ya_estaba_junto_al_exe_y_crece_se_atribuye(tmp_path: pathlib.Path) -> None:
    rutas = _escenario(tmp_path)
    junto = rutas["exe"].parent / NOMBRE_DEL_LOG
    junto.write_text(_LOG_VIEJO, encoding="utf-8")
    broker = _BrokerQueDejaElLog({junto: _LOG_NUEVO})

    resultado = await _correr(tmp_path, rutas, _lanzador(rutas, broker))

    assert resultado.estado == "SUCCESS", resultado.message


async def test_sin_log_nuevo_en_ningun_lugar_no_se_atribuye(tmp_path: pathlib.Path) -> None:
    rutas = _escenario(tmp_path)
    viejo = rutas["overwrite"] / REL / NOMBRE_DEL_LOG
    viejo.parent.mkdir(parents=True)
    viejo.write_text(_LOG_VIEJO, encoding="utf-8")
    broker = _BrokerQueDejaElLog({})

    resultado = await _correr(tmp_path, rutas, _lanzador(rutas, broker))

    assert resultado.estado == "EVIDENCE_INCOMPLETE"


async def test_dos_logs_nuevos_no_prueban_cual_es_de_esta_corrida(tmp_path: pathlib.Path) -> None:
    rutas = _escenario(tmp_path)
    broker = _BrokerQueDejaElLog(
        {
            rutas["overwrite"] / REL / NOMBRE_DEL_LOG: _LOG_NUEVO,
            rutas["mods"] / "CBBE" / REL / NOMBRE_DEL_LOG: _LOG_NUEVO,
        }
    )

    resultado = await _correr(tmp_path, rutas, _lanzador(rutas, broker))

    assert resultado.estado == "EVIDENCE_INCOMPLETE"


async def test_un_exe_fuera_de_los_mods_y_del_data_no_se_lanza(tmp_path: pathlib.Path) -> None:
    """Sin ruta relativa no hay forma de enumerar dónde caería el log: falla cerrado antes del spawn."""
    rutas = _escenario(tmp_path)
    afuera = tmp_path / "Herramientas" / "BodySlide" / "BodySlide x64.exe"
    afuera.parent.mkdir(parents=True)
    afuera.write_bytes(EXE_BYTES)
    (afuera.parent / "Config.xml").write_text(_CONFIG, encoding="utf-8")
    (afuera.parent / "BodySlide.xml").write_text(_APP, encoding="utf-8")
    rutas["exe"] = afuera
    broker = _BrokerQueDejaElLog({})

    resultado = await _correr(tmp_path, rutas, _lanzador(rutas, broker))

    assert resultado.estado == "CONFIG_PRECONDITION_FAILED"
    assert broker.jobs == []
    assert (afuera.parent / "Config.xml").read_text(encoding="utf-8") == _CONFIG


async def test_un_log_ilegible_en_un_mod_deshabilitado_no_bloquea_la_corrida(tmp_path: pathlib.Path) -> None:
    """Review Codex #1139: USVFS no escribe en un mod deshabilitado, así que no es candidato."""
    rutas = _escenario(tmp_path)
    # Un directorio con el nombre del log: existe y no se puede leer como archivo, también como root.
    (rutas["mods"] / "Viejo" / REL / NOMBRE_DEL_LOG).mkdir(parents=True)
    broker = _BrokerQueDejaElLog({rutas["overwrite"] / REL / NOMBRE_DEL_LOG: _LOG_NUEVO})

    resultado = await _correr(tmp_path, rutas, _lanzador(rutas, broker))

    assert resultado.estado == "SUCCESS", resultado.message


async def test_un_log_ilegible_en_un_mod_habilitado_no_se_lanza(tmp_path: pathlib.Path) -> None:
    """El fallo cerrado de siempre sigue en pie para las rutas que USVFS sí puede tocar."""
    rutas = _escenario(tmp_path)
    (rutas["mods"] / "CBBE" / REL / NOMBRE_DEL_LOG).mkdir(parents=True)
    broker = _BrokerQueDejaElLog({})

    resultado = await _correr(tmp_path, rutas, _lanzador(rutas, broker))

    assert resultado.estado == "CONFIG_PRECONDITION_FAILED"
    assert broker.jobs == []


async def test_un_modlist_ilegible_no_se_lanza(tmp_path: pathlib.Path) -> None:
    """Sin el modlist no se sabe qué mods expone USVFS: no se puede enumerar dónde cae el log."""
    rutas = _escenario(tmp_path)
    (rutas["mo2"] / "profiles" / "N1" / "modlist.txt").write_text("linea invalida\n", encoding="utf-8")
    broker = _BrokerQueDejaElLog({})

    resultado = await _correr(tmp_path, rutas, _lanzador(rutas, broker))

    assert resultado.estado == "CONFIG_PRECONDITION_FAILED"
    assert broker.jobs == []


# --------------------------------------------------------------------- rutas declaradas por lanzador


def test_el_brokered_declara_exe_cada_mod_overwrite_y_data(tmp_path: pathlib.Path) -> None:
    rutas = _escenario(tmp_path)

    declaradas = set(_lanzador(rutas, _BrokerQueDejaElLog({})).rutas_del_log(rutas["exe"]))

    esperadas = {
        rutas["mods"] / MOD_BODYSLIDE / REL / NOMBRE_DEL_LOG,
        rutas["mods"] / "CBBE" / REL / NOMBRE_DEL_LOG,
        rutas["overwrite"] / REL / NOMBRE_DEL_LOG,
        rutas["data"] / REL / NOMBRE_DEL_LOG,
    }
    normalizar = {pathlib.Path(str(p).casefold()) for p in esperadas}
    assert {pathlib.Path(str(p).casefold()) for p in declaradas} == normalizar


def test_el_brokered_declara_el_mod_forzado_como_overwrite_aunque_no_este_habilitado(tmp_path: pathlib.Path) -> None:
    """Con un overwrite forzado (D3), USVFS crea los archivos nuevos en ese mod."""
    rutas = _escenario(tmp_path)

    declaradas = _lanzador(rutas, None, overwrite_mod="Viejo").rutas_del_log(rutas["exe"])

    assert pathlib.Path(str(rutas["mods"] / "Viejo" / REL / NOMBRE_DEL_LOG).casefold()) in {
        pathlib.Path(str(p).casefold()) for p in declaradas
    }


def test_el_brokered_con_el_exe_en_el_data_fisico_usa_la_misma_ruta_relativa(tmp_path: pathlib.Path) -> None:
    rutas = _escenario(tmp_path)
    exe = rutas["data"] / REL / "BodySlide x64.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(EXE_BYTES)

    declaradas = {pathlib.Path(str(p).casefold()) for p in _lanzador(rutas, None).rutas_del_log(exe)}

    assert pathlib.Path(str(rutas["overwrite"] / REL / NOMBRE_DEL_LOG).casefold()) in declaradas
    assert pathlib.Path(str(rutas["mods"] / "CBBE" / REL / NOMBRE_DEL_LOG).casefold()) in declaradas


def test_el_standalone_declara_solo_junto_al_exe(tmp_path: pathlib.Path) -> None:
    exe = tmp_path / "BodySlide" / "BodySlide.exe"

    assert LanzadorStandalone().rutas_del_log(exe) == (exe.parent / NOMBRE_DEL_LOG,)


def test_el_guard_declara_solo_junto_al_exe(tmp_path: pathlib.Path) -> None:
    exe = tmp_path / "BodySlide" / "BodySlide.exe"

    assert VfsRequiredBodySlideLanzador("motivo").rutas_del_log(exe) == (exe.parent / NOMBRE_DEL_LOG,)


# --------------------------------------------------------------------- censo de lanzadores


def _lanzadores_de_produccion() -> dict[str, set[str]]:
    """Clases de ``sky_claw/`` que definen ``async def lanzar(self, pedido)`` y sus métodos.

    Afuera queda solo el contrato de Pandora (``PedidoDePandora``): su registro cae en la carpeta de salida, que
    MO2 no redirige (ancla: ``tests/test_brokered_pandora.py``). Cualquier otro lanzador entra al censo.
    """
    encontradas: dict[str, set[str]] = {}
    for archivo in sorted((RAIZ / "sky_claw").rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.ClassDef):
                continue
            metodos = {m.name for m in nodo.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}
            lanza = any(
                isinstance(m, ast.AsyncFunctionDef)
                and m.name == "lanzar"
                and [a.arg for a in m.args.args][1:] == ["pedido"]
                and not (m.args.args[1].annotation and ast.unparse(m.args.args[1].annotation) == "PedidoDePandora")
                for m in nodo.body
            )
            if lanza:
                encontradas[nodo.name] = metodos
    return encontradas


def test_todo_lanzador_de_produccion_declara_donde_cae_su_log() -> None:
    lanzadores = _lanzadores_de_produccion()

    # El Protocol del contrato también se detecta: es el que obliga a mypy a pedir el método.
    assert set(lanzadores) == {
        "LanzadorDeBodySlide",
        "LanzadorStandalone",
        "BrokeredBodySlideLanzador",
        "VfsRequiredBodySlideLanzador",
    }
    sin_rutas = sorted(nombre for nombre, metodos in lanzadores.items() if "rutas_del_log" not in metodos)
    assert sin_rutas == []


def test_el_runner_no_vuelve_a_buscar_el_log_solo_junto_al_exe() -> None:
    """El nombre del log vive en el contrato; el runner no arma la ruta por su cuenta."""
    fuente = (RAIZ / "sky_claw" / "local" / "tools" / "bodyslide_runner.py").read_text(encoding="utf-8")

    assert '"Log_BS.txt"' not in fuente


@pytest.mark.parametrize(
    "modulo", ["sky_claw/local/mo2/brokered_bodyslide.py", "sky_claw/local/tools/bodyslide_runner.py"]
)
def test_los_dos_lanzadores_toman_el_nombre_del_log_del_contrato(modulo: str) -> None:
    fuente = (RAIZ / modulo).read_text(encoding="utf-8")

    assert "NOMBRE_DEL_LOG" in fuente
