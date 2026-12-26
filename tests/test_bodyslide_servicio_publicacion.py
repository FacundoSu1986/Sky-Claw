"""BodySlide 2d-2c-2b — el servicio publica al mod de salida desde el staging.

Propiedad del mecanismo: *el mod de salida solo cambia por un rename
journaleado de un árbol que se verificó completo; cualquier otro desenlace deja el mod como
estaba, o lo deja en manos del journal para la recuperación del arranque*.

- Barrera baja (la vuelta atrás de una línea): no se construye nada.
- Barrera alta (producción desde la Activación): precondición del mod → staging nuevo → runner sobre el staging → revalidación
  → armado en ``mod_nuevo`` → journal ``PUBLISHING_ASIDE`` → move-aside externo → rename →
  verificación → ``PUBLISHED``. ``PUBLISHED`` es el único éxito.

Los desenlaces de fallo se ENUMERAN (tabla parametrizada): para cada uno se verifica que el mod
quede byte a byte como estaba y que el runner no corra si la precondición falló antes.

Diseño: ``docs/design/specs/2026-11-23-bodyslide-pr2-concepts-brief.md`` §13.7 y D10.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import pathlib
import re
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sky_claw.app.db.locks import DistributedLockManager
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.local.frozen_runtime.root_lock import OwnerLiveness
from sky_claw.local.tools import _dir_rollback, bodyslide_service
from sky_claw.local.tools.bodyslide_journal import AlmacenDeJournal, Veredicto
from sky_claw.local.tools.bodyslide_lanzador import TerminalidadDesconocidaError
from sky_claw.local.tools.bodyslide_publicacion import (
    abrir_publicacion,
    listar_publicaciones,
    recuperar_publicaciones,
)
from sky_claw.local.tools.bodyslide_salida import (
    MANIFIESTO_EN_EL_MOD,
    NOMBRE_DEL_MOD_DE_SALIDA,
    ArchivosDeGrupo,
    ManifiestoDePropiedad,
)
from sky_claw.local.tools.bodyslide_service import (
    BodySlidePipelineService,
    DestinoDePublicacion,
    EstadoBodySlide,
    ResultadoDelServicio,
)
from sky_claw.local.tools.bodyslide_staging import StagingDeCorrida, raiz_de_staging

MALLA = "meshes/actors/character/body.nif"
MAQUINA = "maquina-de-prueba"
#: Mod que provee el catálogo de BodySlide (PR 3b-1): siempre habilitado, con la menor prioridad.
MOD_DEL_CATALOGO = "BodySlide"
_CATALOGO = "CalienteTools/BodySlide"


def preset_base(grupo: str) -> str:
    """Preset que el escenario declara para ``grupo`` y que el operador «eligió» (PR 4a, D-H)."""
    return f"Base {grupo}"


def _elegidos(**por_grupo: str) -> Callable[[], dict[str, str]]:
    """Lector de presets guardados que el servicio recibe inyectado (PR 4a, D-I)."""
    return lambda: dict(por_grupo)


def _sha(datos: bytes) -> str:
    return hashlib.sha256(datos).hexdigest()


def _sin_endurecer(_ruta: pathlib.Path) -> None:
    return None


# ---------------------------------------------------------------------------
# Escenario
# ---------------------------------------------------------------------------


@pytest.fixture
async def lock_manager(tmp_path: pathlib.Path) -> Any:
    mgr = DistributedLockManager(
        tmp_path / "locks.db", default_ttl=5.0, max_retries=2, backoff_base=0.05, backoff_max=0.2
    )
    await mgr.initialize()
    yield mgr
    await mgr.close()


@pytest.fixture
async def snapshot_manager(tmp_path: pathlib.Path) -> FileSnapshotManager:
    d = tmp_path / "snapshots"
    d.mkdir()
    return FileSnapshotManager(snapshot_dir=d)


@pytest.fixture
def barrera_alta(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bodyslide_service, "_CONTENCION_BODYSLIDE_VERIFICADA", True)


class Instancia:
    """Una instancia MO2 mínima con el mod de salida preconfigurado por el operador."""

    def __init__(self, raiz: pathlib.Path) -> None:
        self.data_root = raiz / "mo2"
        self.mods = self.data_root / "mods"
        self.mod = self.mods / NOMBRE_DEL_MOD_DE_SALIDA
        self.modlist = self.data_root / "profiles" / "Default" / "modlist.txt"
        self.almacen = AlmacenDeJournal(raiz / "estado", endurecer=_sin_endurecer)
        self.mod.mkdir(parents=True)
        (self.mod / "meta.ini").write_bytes(b"[General]\n")
        self.modlist.parent.mkdir(parents=True)
        self.escribir_modlist([f"+{NOMBRE_DEL_MOD_DE_SALIDA}"])
        self.declarar_grupo("CBBE", [MALLA])

    def escribir_modlist(self, lineas: list[str]) -> None:
        # MO2 escribe de mayor a menor prioridad: la primera línea gana. El mod del catálogo
        # queda último: su ausencia no es lo que estos tests prueban.
        self.modlist.write_text("\n".join([*lineas, f"+{MOD_DEL_CATALOGO}"]) + "\n", encoding="utf-8")

    def declarar_grupo(self, grupo: str, mallas: list[str]) -> None:
        """El catálogo declara que ``-g grupo`` escribe exactamente ``mallas`` (sin pesos)."""
        sets = "".join(
            f'<SliderSet name="{grupo}-{i}"><DataFolder>{grupo}</DataFolder><Shape>Body</Shape>'
            f"<OutputPath>{m.rsplit('/', 1)[0]}</OutputPath>"
            f'<OutputFile GenWeights="false">{m.rsplit("/", 1)[1].removesuffix(".nif")}</OutputFile></SliderSet>'
            for i, m in enumerate(mallas)
        )
        miembros = "".join(f'<Member name="{grupo}-{i}"/>' for i in range(len(mallas)))
        raiz = self.mods / MOD_DEL_CATALOGO / _CATALOGO
        (raiz / "SliderSets").mkdir(parents=True, exist_ok=True)
        (raiz / "SliderGroups").mkdir(parents=True, exist_ok=True)
        (raiz / "SliderSets" / f"{grupo}.osp").write_text(
            f'<SliderSetInfo version="1">{sets}</SliderSetInfo>', encoding="utf-8"
        )
        (raiz / "SliderGroups" / f"{grupo}.xml").write_text(
            f'<SliderGroups><Group name="{grupo}">{miembros}</Group></SliderGroups>', encoding="utf-8"
        )
        # PR 3b-2a: la carpeta de ShapeData que el set declara viaja en la copia fija.
        (raiz / "ShapeData" / grupo).mkdir(parents=True, exist_ok=True)
        (raiz / "ShapeData" / grupo / "Body.nif").write_bytes(b"forma base")
        # PR 4a (D-I): sin preset elegido no se construye. Cada grupo declara su preset base, en un
        # archivo propio para que ``_declarar_presets`` (``Presets.xml``) no lo pise.
        (raiz / "SliderPresets").mkdir(parents=True, exist_ok=True)
        (raiz / "SliderPresets" / f"Base-{grupo}.xml").write_text(
            f'<SliderPresets><Preset name="{preset_base(grupo)}" set="{grupo}-0"><Group name="{grupo}"/></Preset>'
            "</SliderPresets>",
            encoding="utf-8",
        )

    def osp(self, grupo: str) -> pathlib.Path:
        return self.mods / MOD_DEL_CATALOGO / _CATALOGO / "SliderSets" / f"{grupo}.osp"

    def destino(self) -> DestinoDePublicacion:
        return DestinoDePublicacion(
            mods_dir=self.mods,
            modlist=self.modlist,
            data_root=self.data_root,
            almacen=self.almacen,
            maquina=MAQUINA,
        )

    def sembrar_grupo(self, grupo: str, archivos: dict[str, bytes]) -> None:
        """Deja el mod como lo dejó una publicación previa de ``grupo``."""
        manifiesto = self.manifiesto()
        for ruta, datos in archivos.items():
            (self.mod / ruta).parent.mkdir(parents=True, exist_ok=True)
            (self.mod / ruta).write_bytes(datos)
        grupos = dict(manifiesto.grupos)
        grupos[grupo] = ArchivosDeGrupo(archivos={r: _sha(d) for r, d in archivos.items()}, obligatorios=frozenset())
        (self.mod / MANIFIESTO_EN_EL_MOD).parent.mkdir(parents=True, exist_ok=True)
        (self.mod / MANIFIESTO_EN_EL_MOD).write_bytes(ManifiestoDePropiedad(grupos=grupos).a_bytes())

    def manifiesto(self) -> ManifiestoDePropiedad:
        ruta = self.mod / MANIFIESTO_EN_EL_MOD
        if not ruta.exists():
            return ManifiestoDePropiedad(grupos={})
        return ManifiestoDePropiedad.desde_bytes(ruta.read_bytes())

    def foto_del_mod(self) -> dict[str, bytes]:
        return {p.relative_to(self.mod).as_posix(): p.read_bytes() for p in sorted(self.mod.rglob("*")) if p.is_file()}

    def corridas_en_staging(self) -> list[str]:
        raiz = raiz_de_staging(self.mods)
        if not raiz.exists():
            return []
        return sorted(p.name for p in raiz.iterdir() if p.name not in {"backups", "rescate"})

    def backups(self) -> list[pathlib.Path]:
        raiz = raiz_de_staging(self.mods) / "backups"
        return sorted(raiz.iterdir()) if raiz.exists() else []


@pytest.fixture
def instancia(tmp_path: pathlib.Path) -> Instancia:
    return Instancia(tmp_path)


def _resultado(**campos: Any) -> SimpleNamespace:
    base = {
        "success": True,
        "return_code": 0,
        "stdout": "",
        "stderr": "",
        "duration_seconds": 1.0,
        "message": "",
        "estado": "SUCCESS",
    }
    base.update(campos)
    return SimpleNamespace(**base)


def _runner(tmp_path: pathlib.Path, escribir: dict[str, bytes] | None = None, **resultado: Any) -> MagicMock:
    """Runner que escribe ``escribir`` bajo el destino recibido (como ``-t X`` escribe ``X/meshes``)."""
    archivos = {MALLA: b"malla nueva"} if escribir is None else escribir

    async def _run_batch(group: str, output_path: str, **_k: Any) -> SimpleNamespace:
        for ruta, datos in archivos.items():
            destino = pathlib.Path(output_path) / ruta
            destino.parent.mkdir(parents=True, exist_ok=True)
            destino.write_bytes(datos)
        return _resultado(**resultado)

    runner = MagicMock()
    runner.config = SimpleNamespace(game_path=tmp_path / "game")
    runner.run_batch = AsyncMock(side_effect=_run_batch)
    return runner


def cableado_de_prueba(instancia: Instancia, *grupos: str) -> dict[str, Any]:
    """Lo que el registry le pasa a ``run_bodyslide_batch``: el destino y el preset elegido de cada grupo."""
    return {
        "publicacion": instancia.destino(),
        "presets": _elegidos(**{g: preset_base(g) for g in grupos or ("CBBE",)}),
    }


async def _ejecutar(
    runner: Any, lock_manager: Any, snapshot_manager: Any, destino: DestinoDePublicacion | None, group: str = "CBBE"
) -> ResultadoDelServicio:
    servicio = BodySlidePipelineService(
        runner=runner,
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        publicacion=destino,
        presets=_elegidos(**{group: preset_base(group)}),
    )
    return await servicio.ejecutar(group=group, preset=None, build_morphs=True)


# ---------------------------------------------------------------------------
# Barrera baja: no se construye nada (no hay otro camino)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("con_destino", [True, False], ids=["con-destino", "sin-destino"])
async def test_con_la_barrera_baja_no_se_construye_nada(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    monkeypatch: pytest.MonkeyPatch,
    con_destino: bool,
) -> None:
    """La barrera es la vuelta atrás: bajarla apaga la construcción, no revive el camino viejo."""
    # Arrange
    monkeypatch.setattr(bodyslide_service, "_CONTENCION_BODYSLIDE_VERIFICADA", False)
    antes = instancia.foto_del_mod()
    lector = MagicMock(side_effect=AssertionError("con la barrera baja no se leen los presets"))
    runner = _runner(tmp_path)
    servicio = BodySlidePipelineService(
        runner=runner,
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        publicacion=instancia.destino() if con_destino else None,
        presets=lector,
    )
    # Act
    resultado = await servicio.ejecutar(group="CBBE", preset=None, build_morphs=True)
    # Assert
    assert resultado.estado is EstadoBodySlide.PRECONDITION_FAILED
    assert "no está habilitado" in resultado.message
    runner.run_batch.assert_not_awaited()
    lector.assert_not_called()
    assert instancia.foto_del_mod() == antes
    assert instancia.corridas_en_staging() == []
    assert not (tmp_path / "game" / "BodySlide_Output").exists()


def test_el_unico_llamador_productivo_de_run_batch_pasa_el_staging() -> None:
    """El runner sin ``staging`` escribiría en ``<juego>/BodySlide_Output``: nadie productivo lo llama así.

    Censo por igualdad: un llamador nuevo, o uno que deje de pasar algo, rompe el ancla.
    """
    import ast

    raiz = pathlib.Path(__file__).resolve().parents[1]
    llamadas: list[tuple[str, frozenset[str | None]]] = []
    for archivo in sorted((raiz / "sky_claw").rglob("*.py")):
        for nodo in ast.walk(ast.parse(archivo.read_text(encoding="utf-8"))):
            if isinstance(nodo, ast.Call) and getattr(nodo.func, "attr", None) == "run_batch":
                llamadas.append((archivo.relative_to(raiz).as_posix(), frozenset(k.arg for k in nodo.keywords)))
    assert llamadas == [
        (
            "sky_claw/local/tools/bodyslide_service.py",
            frozenset(
                {"preset", "preset_verified", "build_morphs", "staging", "manifest", "project_path", "seleccion"}
            ),
        )
    ]


# ---------------------------------------------------------------------------
# Barrera alta: publicación
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("barrera_alta")
async def test_sin_destino_de_publicacion_falla_cerrado_y_no_corre(
    tmp_path: pathlib.Path, lock_manager: Any, snapshot_manager: Any
) -> None:
    runner = _runner(tmp_path)
    resultado = await _ejecutar(runner, lock_manager, snapshot_manager, None)
    assert resultado.estado is EstadoBodySlide.PROTECTION_MISSING
    assert resultado.success is False
    runner.run_batch.assert_not_awaited()


@pytest.mark.usefixtures("barrera_alta")
async def test_publica_desde_el_staging_y_published_es_el_exito(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Arrange
    runner = _runner(tmp_path)
    # Act
    resultado = await _ejecutar(runner, lock_manager, snapshot_manager, instancia.destino())
    # Assert: estado y contrato success/message.
    assert resultado.estado is EstadoBodySlide.PUBLISHED
    assert resultado.success is True
    assert resultado.payload["success"] is True
    assert resultado.payload["message"] == ""
    assert resultado.payload["published_shadowed"] == []
    # El runner recibió el staging de la corrida como destino.
    args, kwargs = runner.run_batch.await_args
    staging = kwargs["staging"]
    assert isinstance(staging, StagingDeCorrida)
    assert args == ("CBBE", str(staging.salida))
    # El mod quedó con la salida, meta.ini y el manifiesto que la declara.
    foto = instancia.foto_del_mod()
    assert foto[MALLA] == b"malla nueva"
    assert foto["meta.ini"] == b"[General]\n"
    assert instancia.manifiesto().grupos["CBBE"].archivos == {MALLA: _sha(b"malla nueva")}
    # Nada queda pendiente: ni journal, ni backup, ni staging.
    assert listar_publicaciones(instancia.almacen) == []
    assert instancia.backups() == []
    assert instancia.corridas_en_staging() == []


@pytest.mark.usefixtures("barrera_alta")
async def test_los_otros_grupos_se_conservan_y_el_propio_se_reemplaza(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Arrange: una publicación previa de CBBE y otra de UNP.
    instancia.sembrar_grupo("CBBE", {"meshes/cbbe/viejo.nif": b"viejo"})
    instancia.sembrar_grupo("UNP", {"meshes/unp/otro.nif": b"de otro grupo"})
    instancia.declarar_grupo("CBBE", ["meshes/cbbe/nuevo.nif"])
    runner = _runner(tmp_path, {"meshes/cbbe/nuevo.nif": b"nuevo"})
    # Act
    resultado = await _ejecutar(runner, lock_manager, snapshot_manager, instancia.destino())
    # Assert
    assert resultado.estado is EstadoBodySlide.PUBLISHED
    foto = instancia.foto_del_mod()
    assert "meshes/cbbe/viejo.nif" not in foto
    assert foto["meshes/cbbe/nuevo.nif"] == b"nuevo"
    assert foto["meshes/unp/otro.nif"] == b"de otro grupo"
    assert set(instancia.manifiesto().grupos) == {"CBBE", "UNP"}


# ---------------------------------------------------------------------------
# PR 3b-1: catálogo antes del spawn, obligatorios y veto de sombra
# ---------------------------------------------------------------------------
#
# Brief ``docs/design/specs/2026-12-04-bodyslide-pr3-brief.md`` §4:
#
# - D-E: un conflicto DENTRO del grupo se detecta antes del spawn y la corrida no se lanza (HOLD).
# - D-B: las rutas ``.nif`` del catálogo son el manifiesto del runner y los ``obligatorios`` de la
#   publicación, emparejados con la grafía de DISCO por la clave ``lower()``.
# - Veto de sombra: una ruta obligatoria tapada por un mod de mayor prioridad impide el éxito; si el
#   chequeo no puede correr, el resultado es HOLD. Decisión del propietario: el mod queda
#   publicado, el estado no es de éxito y el resultado lo advierte; no se revierte.
#
# Reemplaza a los tres casos de 2d-2c-2b que trataban la sombra como solo informativa (sombra
# informada, índice que falla después de publicar, excepción no declarada del informe).
#
# Desde PR 3b-2b el manifiesto llega certificado sobre la copia fija (ver el punta a punta con el
# runner real al final). En estos
# casos el runner es un doble que declara éxito.


def _tapar(instancia: Instancia, ruta: str) -> None:
    """Un mod de mayor prioridad que el de salida provee ``ruta``."""
    tapador = instancia.mods / "Tapador"
    (tapador / ruta).parent.mkdir(parents=True, exist_ok=True)
    (tapador / ruta).write_bytes(b"del otro mod")
    instancia.escribir_modlist(["+Tapador", f"+{NOMBRE_DEL_MOD_DE_SALIDA}"])


# ── antes del spawn ────────────────────────────────────────────────────────────


@pytest.mark.usefixtures("barrera_alta")
async def test_el_runner_recibe_el_manifiesto_certificado_por_la_copia(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Act
    runner = _runner(tmp_path)
    await _ejecutar(runner, lock_manager, snapshot_manager, instancia.destino())
    # Assert: certificado (PR 3b-2b) con la procedencia de la copia que BodySlide lee.
    kwargs = runner.run_batch.await_args.kwargs
    manifiesto = kwargs["manifest"]
    assert manifiesto.verificado is True
    assert manifiesto.nif_requeridos == 1
    assert manifiesto.nif_rutas == frozenset({MALLA})
    assert manifiesto.procedencia
    # PR 4a (D-I): el preset elegido para el grupo llega certificado por la misma copia.
    assert kwargs["preset"] == preset_base("CBBE")
    assert kwargs["preset_verified"] is True


def _declarar_presets(instancia: Instancia, xml: str, archivo: str = "Presets.xml") -> None:
    carpeta = instancia.mods / MOD_DEL_CATALOGO / _CATALOGO / "SliderPresets"
    carpeta.mkdir(parents=True, exist_ok=True)
    (carpeta / archivo).write_text(f"<SliderPresets>{xml}</SliderPresets>", encoding="utf-8")


async def _ejecutar_con_preset(
    runner: Any, lock_manager: Any, snapshot_manager: Any, instancia: Instancia, preset: str
) -> ResultadoDelServicio:
    servicio = BodySlidePipelineService(
        runner=runner,
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        publicacion=instancia.destino(),
        presets=_elegidos(CBBE=preset),
    )
    return await servicio.ejecutar(group="CBBE", preset=preset, build_morphs=True)


@pytest.mark.usefixtures("barrera_alta")
async def test_un_preset_unico_que_declara_el_grupo_llega_verificado_al_runner(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Arrange
    _declarar_presets(instancia, '<Preset name="Curvas" set="CBBE-0"><Group name="CBBE"/></Preset>')
    runner = _runner(tmp_path)
    # Act
    resultado = await _ejecutar_con_preset(runner, lock_manager, snapshot_manager, instancia, "Curvas")
    # Assert
    assert resultado.estado is EstadoBodySlide.PUBLISHED
    kwargs = runner.run_batch.await_args.kwargs
    assert kwargs["preset"] == "Curvas"
    assert kwargs["preset_verified"] is True


@pytest.mark.parametrize(
    ("xml", "motivo"),
    [
        ("", "no existe"),
        ('<Preset name="Curvas" set="CBBE-0"><Group name="UNP"/></Preset>', "no declara el grupo"),
        ('<Preset name="Curvas" set="CBBE-0"><Group name="CBBE"/></Preset>' * 2, "repetido"),
        ('<Preset name="curvas" set="CBBE-0"><Group name="CBBE"/></Preset>', "otra capitalizacion"),
    ],
)
@pytest.mark.usefixtures("barrera_alta")
async def test_un_preset_no_verificado_en_la_copia_falla_cerrado_sin_lanzar(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    xml: str,
    motivo: str,
) -> None:
    # Arrange
    if xml:
        _declarar_presets(instancia, xml)
    antes = instancia.foto_del_mod()
    runner = _runner(tmp_path)
    # Act
    resultado = await _ejecutar_con_preset(runner, lock_manager, snapshot_manager, instancia, "Curvas")
    # Assert: no hay spawn, el mod queda igual y el staging se descarta.
    assert resultado.estado is EstadoBodySlide.PRECONDITION_FAILED, motivo
    assert "Curvas" in resultado.payload["message"]
    runner.run_batch.assert_not_awaited()
    assert instancia.foto_del_mod() == antes
    assert instancia.corridas_en_staging() == []


@pytest.mark.usefixtures("barrera_alta")
async def test_un_conflicto_dentro_del_grupo_no_lanza_la_corrida(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Arrange: dos outfits del grupo escriben la misma malla.
    instancia.declarar_grupo("CBBE", [MALLA, MALLA])
    antes = instancia.foto_del_mod()
    runner = _runner(tmp_path)
    # Act
    resultado = await _ejecutar(runner, lock_manager, snapshot_manager, instancia.destino())
    # Assert
    assert resultado.estado is EstadoBodySlide.CONFLICT_IN_GROUP
    assert resultado.success is False
    assert "CBBE-0" in resultado.message and "CBBE-1" in resultado.message
    runner.run_batch.assert_not_awaited()
    assert instancia.foto_del_mod() == antes
    assert instancia.corridas_en_staging() == []


@pytest.mark.usefixtures("barrera_alta")
async def test_un_catalogo_que_no_declara_el_grupo_falla_cerrado_sin_lanzar(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    runner = _runner(tmp_path)
    resultado = await _ejecutar(runner, lock_manager, snapshot_manager, instancia.destino(), group="UNP")
    assert resultado.estado is EstadoBodySlide.PRECONDITION_FAILED
    assert "GRUPO_INEXISTENTE" in resultado.message
    runner.run_batch.assert_not_awaited()
    assert instancia.corridas_en_staging() == []


@pytest.mark.usefixtures("barrera_alta")
async def test_un_indice_del_perfil_que_falla_antes_del_spawn_no_lanza(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Arrange: un mod habilitado sin carpeta hace fallar el índice de ganadores.
    instancia.escribir_modlist(["+Fantasma", f"+{NOMBRE_DEL_MOD_DE_SALIDA}"])
    runner = _runner(tmp_path)
    # Act
    resultado = await _ejecutar(runner, lock_manager, snapshot_manager, instancia.destino())
    # Assert
    assert resultado.estado is EstadoBodySlide.PRECONDITION_FAILED
    assert "Fantasma" in resultado.message
    runner.run_batch.assert_not_awaited()


# ── después del spawn, antes de publicar ───────────────────────────────────────


@pytest.mark.usefixtures("barrera_alta")
async def test_los_obligatorios_publicados_son_las_mallas_del_catalogo(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    resultado = await _ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino())
    assert resultado.estado is EstadoBodySlide.PUBLISHED
    assert instancia.manifiesto().grupos["CBBE"].obligatorios == frozenset({MALLA})


@pytest.mark.usefixtures("barrera_alta")
async def test_un_obligatorio_con_otra_capitalizacion_en_disco_registra_la_grafia_de_disco(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Solo varía debajo de ``meshes/``: en POSIX ``ganadores`` resuelve la carpeta del prefijo
    # sensible a mayúsculas (en NTFS no), y el chequeo de visibilidad ahora lo ve.
    en_disco = "meshes/Actors/Character/Body.nif"
    resultado = await _ejecutar(
        _runner(tmp_path, {en_disco: b"malla"}), lock_manager, snapshot_manager, instancia.destino()
    )
    assert resultado.estado is EstadoBodySlide.PUBLISHED
    assert instancia.manifiesto().grupos["CBBE"].obligatorios == frozenset({en_disco})


@pytest.mark.usefixtures("barrera_alta")
async def test_una_malla_del_catalogo_ausente_del_staging_no_publica(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    """El doble declara éxito sin escribir la malla del catálogo: el servicio no se lo cree."""
    antes = instancia.foto_del_mod()
    runner = _runner(tmp_path, {"meshes/otra/cosa.nif": b"x"})
    resultado = await _ejecutar(runner, lock_manager, snapshot_manager, instancia.destino())
    assert resultado.estado is EstadoBodySlide.FAILURE
    assert MALLA in resultado.message
    assert instancia.foto_del_mod() == antes
    assert listar_publicaciones(instancia.almacen) == []
    assert instancia.corridas_en_staging() == []


# ── veto de sombra ─────────────────────────────────────────────────────────────


@pytest.mark.usefixtures("barrera_alta")
async def test_la_sombra_sobre_un_obligatorio_deja_el_mod_publicado_sin_exito(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Arrange
    _tapar(instancia, MALLA)
    # Act
    resultado = await _ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino())
    # Assert: no es éxito, el mod queda publicado (sin rollback) y el resultado lo advierte.
    assert resultado.estado is EstadoBodySlide.PUBLISHED_SHADOWED
    assert resultado.success is False
    assert resultado.payload["success"] is False
    assert "publicado" in resultado.message and MALLA in resultado.message
    assert resultado.payload["published_shadowed"] == [{"ruta": MALLA, "ganador": "Tapador"}]
    assert instancia.foto_del_mod()[MALLA] == b"malla nueva"
    assert listar_publicaciones(instancia.almacen) == []


@pytest.mark.usefixtures("barrera_alta")
async def test_la_sombra_compara_los_obligatorios_sin_distinguir_mayusculas(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # La carpeta del prefijo queda en minúsculas: en POSIX ``ganadores`` la resuelve sensible a
    # mayúsculas (en NTFS no); lo que se prueba es la comparación de los obligatorios.
    _tapar(instancia, "meshes/ACTORS/CHARACTER/BODY.nif")
    en_disco = "meshes/Actors/Character/Body.nif"
    resultado = await _ejecutar(
        _runner(tmp_path, {en_disco: b"malla"}), lock_manager, snapshot_manager, instancia.destino()
    )
    assert resultado.estado is EstadoBodySlide.PUBLISHED_SHADOWED


@pytest.mark.usefixtures("barrera_alta")
async def test_la_sombra_sobre_un_archivo_no_obligatorio_solo_se_informa(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    morfo = "meshes/actors/character/body.tri"
    _tapar(instancia, morfo)
    runner = _runner(tmp_path, {MALLA: b"malla", morfo: b"morfo"})
    resultado = await _ejecutar(runner, lock_manager, snapshot_manager, instancia.destino())
    assert resultado.estado is EstadoBodySlide.PUBLISHED
    assert resultado.payload["published_shadowed"] == [{"ruta": morfo, "ganador": "Tapador"}]


@pytest.mark.usefixtures("barrera_alta")
async def test_un_chequeo_de_sombra_que_no_puede_correr_es_hold_con_el_mod_publicado(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange: el índice funciona para el catálogo (antes del spawn) y falla después de publicar.
    from sky_claw.local.mo2 import ganadores

    original = ganadores.indexar_ganadores

    def _falla_el_de_meshes(**kwargs: Any) -> Any:
        if kwargs.get("prefijo") == "meshes":
            raise ganadores.GanadoresError("índice inconsistente")
        return original(**kwargs)

    monkeypatch.setattr(ganadores, "indexar_ganadores", _falla_el_de_meshes)
    # Act
    resultado = await _ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino())
    # Assert
    assert resultado.estado is EstadoBodySlide.HOLD_SHADOW_UNVERIFIED
    assert resultado.success is False
    assert "publicado" in resultado.message
    assert resultado.payload["published_shadowed"] is None
    assert "índice inconsistente" in resultado.payload["published_shadowed_error"]
    assert instancia.foto_del_mod()[MALLA] == b"malla nueva"
    assert listar_publicaciones(instancia.almacen) == []


@pytest.mark.usefixtures("barrera_alta")
async def test_una_excepcion_no_declarada_del_chequeo_de_sombra_tampoco_es_exito(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sky_claw.local.mo2 import ganadores

    original = ganadores.indexar_ganadores

    def _rompe_el_de_meshes(**kwargs: Any) -> Any:
        if kwargs.get("prefijo") == "meshes":
            raise RuntimeError("bug del índice")
        return original(**kwargs)

    monkeypatch.setattr(ganadores, "indexar_ganadores", _rompe_el_de_meshes)
    resultado = await _ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino())
    assert resultado.estado is EstadoBodySlide.HOLD_SHADOW_UNVERIFIED
    assert resultado.success is False


@pytest.mark.usefixtures("barrera_alta")
async def test_un_obligatorio_que_ningun_mod_habilitado_provee_no_es_exito(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review CodeRabbit (#1091): sin ganador no hay sombra, pero la malla tampoco se ve.

    El mod de salida se deshabilita entre la admisión y el chequeo: ``ganador(ruta)`` es
    ``None`` y antes se salteaba ⇒ ``PUBLISHED`` (falso verde).
    """
    # Arrange
    from sky_claw.local.mo2 import ganadores
    from sky_claw.local.tools.bodyslide_salida import NOMBRE_DEL_MOD_DE_SALIDA

    original = ganadores.indexar_ganadores

    def _sin_el_mod_de_salida(**kwargs: Any) -> Any:
        if kwargs.get("prefijo") == "meshes":
            kwargs["enabled"] = [m for m in kwargs["enabled"] if m != NOMBRE_DEL_MOD_DE_SALIDA]
        return original(**kwargs)

    monkeypatch.setattr(ganadores, "indexar_ganadores", _sin_el_mod_de_salida)
    # Act
    resultado = await _ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino())
    # Assert
    assert resultado.estado is EstadoBodySlide.PUBLISHED_SHADOWED
    assert resultado.success is False
    assert MALLA in resultado.message
    assert resultado.payload["published_shadowed"] == [{"ruta": MALLA, "ganador": ""}]


# ── copia fija del catálogo (PR 3b-2a, D-D) ────────────────────────────────────


def _runner_que_observa(
    tmp_path: pathlib.Path, observado: dict[str, Any], durante: Callable[[], None] | None = None
) -> MagicMock:
    """Doble que registra el ``project_path`` recibido y su contenido, y corre ``durante`` (el build)."""

    async def _run_batch(group: str, output_path: str, **kwargs: Any) -> SimpleNamespace:
        proyecto = kwargs.get("project_path")
        observado["project_path"] = proyecto
        if isinstance(proyecto, pathlib.Path):
            observado["contenido"] = sorted(
                p.relative_to(proyecto).as_posix() for p in proyecto.rglob("*") if p.is_file()
            )
        if durante is not None:
            durante()
        (pathlib.Path(output_path) / MALLA).parent.mkdir(parents=True, exist_ok=True)
        (pathlib.Path(output_path) / MALLA).write_bytes(b"malla nueva")
        return _resultado()

    runner = MagicMock()
    runner.config = SimpleNamespace(game_path=tmp_path / "game")
    runner.run_batch = AsyncMock(side_effect=_run_batch)
    return runner


@pytest.mark.usefixtures("barrera_alta")
async def test_bodyslide_recibe_la_copia_fija_como_project_path(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Arrange
    observado: dict[str, Any] = {}
    # Act
    resultado = await _ejecutar(
        _runner_que_observa(tmp_path, observado), lock_manager, snapshot_manager, instancia.destino()
    )
    # Assert: la copia vive en el staging de la corrida y lleva catálogo y ShapeData del grupo.
    assert resultado.estado is EstadoBodySlide.PUBLISHED
    proyecto = observado["project_path"]
    assert isinstance(proyecto, pathlib.Path)
    assert proyecto.parent.parent == raiz_de_staging(instancia.mods)
    # PR 4a: el preset elegido viaja en la copia, que es donde se verifica (D-C).
    assert observado["contenido"] == [
        "ShapeData/CBBE/Body.nif",
        "SliderGroups/CBBE.xml",
        "SliderPresets/Base-CBBE.xml",
        "SliderSets/CBBE.osp",
    ]
    # La copia se descarta con el staging.
    assert instancia.corridas_en_staging() == []


@pytest.mark.usefixtures("barrera_alta")
async def test_un_catalogo_cambiado_durante_el_build_no_publica(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Arrange: durante el build un mod reescribe el set (otro DataFolder).
    antes = instancia.foto_del_mod()
    osp = instancia.osp("CBBE")

    def _cambiar() -> None:
        osp.write_text(osp.read_text(encoding="utf-8").replace("<Shape>", "<Shape >"), encoding="utf-8")

    # Act
    resultado = await _ejecutar(
        _runner_que_observa(tmp_path, {}, _cambiar), lock_manager, snapshot_manager, instancia.destino()
    )
    # Assert
    assert resultado.estado is EstadoBodySlide.EVIDENCE_INCOMPLETE
    assert resultado.success is False
    assert "catálogo cambió durante el build" in resultado.message
    assert instancia.foto_del_mod() == antes
    assert listar_publicaciones(instancia.almacen) == []
    assert instancia.corridas_en_staging() == []


@pytest.mark.usefixtures("barrera_alta")
async def test_un_cambio_que_se_revierte_durante_el_build_no_altera_lo_leido(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    """A→B→A con ``rename``: BodySlide leyó la copia (A) y la vista final vuelve a ser A."""
    osp = instancia.osp("CBBE")
    original = osp.read_bytes()

    def _ida_y_vuelta() -> None:
        tmp = osp.with_name("tmp.osp.part")
        tmp.write_bytes(original.replace(b"<Shape>", b"<Shape >"))
        tmp.replace(osp)
        tmp.write_bytes(original)
        tmp.replace(osp)

    resultado = await _ejecutar(
        _runner_que_observa(tmp_path, {}, _ida_y_vuelta), lock_manager, snapshot_manager, instancia.destino()
    )
    assert resultado.estado is EstadoBodySlide.PUBLISHED


@pytest.mark.usefixtures("barrera_alta")
async def test_un_shapedata_que_nadie_provee_no_lanza_bodyslide(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    import shutil

    shutil.rmtree(instancia.mods / MOD_DEL_CATALOGO / _CATALOGO / "ShapeData")
    runner = _runner(tmp_path)
    resultado = await _ejecutar(runner, lock_manager, snapshot_manager, instancia.destino())
    assert resultado.estado is EstadoBodySlide.PRECONDITION_FAILED
    assert "ShapeData/CBBE" in resultado.message
    runner.run_batch.assert_not_awaited()
    assert instancia.corridas_en_staging() == []


@pytest.mark.usefixtures("barrera_alta")
async def test_un_re_indexado_que_falla_despues_del_build_no_publica(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sin poder comparar la vista final con la copia no hay evidencia: nunca un estado de éxito."""
    from sky_claw.local.mo2 import ganadores

    original = ganadores.indexar_ganadores
    llamadas = {"catalogo": 0}

    def _falla_la_segunda(**kwargs: Any) -> Any:
        if kwargs.get("prefijo") == _CATALOGO:
            llamadas["catalogo"] += 1
            if llamadas["catalogo"] == 2:
                raise ganadores.GanadoresError("índice roto")
        return original(**kwargs)

    monkeypatch.setattr(ganadores, "indexar_ganadores", _falla_la_segunda)
    antes = instancia.foto_del_mod()
    resultado = await _ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino())
    assert resultado.estado is EstadoBodySlide.EVIDENCE_INCOMPLETE
    assert "índice roto" in resultado.message
    assert instancia.foto_del_mod() == antes


@pytest.mark.usefixtures("barrera_alta")
async def test_cancelar_durante_la_copia_espera_al_hilo_antes_de_descartar_el_staging(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review Codex (#1092, P2): cancelar un ``to_thread`` no detiene el hilo. Si el staging se
    descartara mientras la copia sigue escribiendo, la copia lo recrearía después de la limpieza."""
    import threading
    import time

    empezo = threading.Event()

    def _copia_lenta(destino: Any, grupo: str, corrida: pathlib.Path, preset: str | None, _ganadores: Any) -> Any:
        empezo.set()
        time.sleep(0.3)
        (corrida / "proyecto").mkdir(parents=True, exist_ok=True)
        (corrida / "proyecto" / "tarde.osp").write_bytes(b"x")
        return _fallo_de_prueba()

    def _fallo_de_prueba() -> ResultadoDelServicio:
        return ResultadoDelServicio(
            estado=EstadoBodySlide.PRECONDITION_FAILED, payload={"success": False, "message": "x", "error": "x"}
        )

    monkeypatch.setattr(bodyslide_service, "_preparar_catalogo", _copia_lenta)
    tarea = asyncio.ensure_future(_ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino()))
    while not empezo.is_set():
        await asyncio.sleep(0.01)
    tarea.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tarea
    # El hilo ya terminó cuando la cancelación se propaga: esperar más no puede recrear nada.
    await asyncio.sleep(0.5)
    assert instancia.corridas_en_staging() == []


def test_el_mod_del_catalogo_es_el_de_menor_prioridad_del_escenario(instancia: Instancia) -> None:
    """Guarda del escenario: el catálogo nunca tapa la salida en estos tests."""
    assert instancia.modlist.read_text(encoding="utf-8").splitlines()[-1] == f"+{MOD_DEL_CATALOGO}"


# ---------------------------------------------------------------------------
# Desenlaces de fallo, enumerados: el mod queda como estaba
# ---------------------------------------------------------------------------


def _sin_mod(i: Instancia, _tmp: pathlib.Path) -> None:
    (i.mod / "meta.ini").unlink()
    i.mod.rmdir()


def _mod_deshabilitado(i: Instancia, _tmp: pathlib.Path) -> None:
    i.escribir_modlist([f"-{NOMBRE_DEL_MOD_DE_SALIDA}"])


def _archivo_ajeno(i: Instancia, _tmp: pathlib.Path) -> None:
    (i.mod / "meshes").mkdir()
    (i.mod / "meshes" / "ajeno.nif").write_bytes(b"de otro")


def _conflicto(i: Instancia, _tmp: pathlib.Path) -> None:
    i.sembrar_grupo("UNP", {MALLA.upper().replace(".NIF", ".nif"): b"de UNP"})


def _grupo_con_otra_grafia(i: Instancia, _tmp: pathlib.Path) -> None:
    i.sembrar_grupo("cbbe", {"meshes/x/otra.nif": b"otra grafia"})


def _publicacion_pendiente(i: Instancia, _tmp: pathlib.Path) -> None:
    abrir_publicacion(i.almacen, mods_dir=i.mods, run_id="f" * 32, maquina=MAQUINA, endurecer=_sin_endurecer)


#: (caso, preparación, estado esperado, ¿corre el runner?)
CASOS_DE_PRECONDICION = [
    ("sin_mod", _sin_mod, EstadoBodySlide.OUTPUT_MOD_NOT_READY, False),
    ("mod_deshabilitado", _mod_deshabilitado, EstadoBodySlide.OUTPUT_MOD_NOT_READY, False),
    ("archivo_ajeno", _archivo_ajeno, EstadoBodySlide.OUTPUT_MOD_NOT_OWNED, False),
    ("grupo_con_otra_grafia", _grupo_con_otra_grafia, EstadoBodySlide.ARGS_INVALID, False),
    ("conflicto_entre_grupos", _conflicto, EstadoBodySlide.CONFLICT_BETWEEN_GROUPS, True),
    ("publicacion_pendiente", _publicacion_pendiente, EstadoBodySlide.PRECONDITION_FAILED, False),
]


@pytest.mark.usefixtures("barrera_alta")
@pytest.mark.parametrize(
    ("preparar", "esperado", "corre"),
    [c[1:] for c in CASOS_DE_PRECONDICION],
    ids=[c[0] for c in CASOS_DE_PRECONDICION],
)
async def test_las_precondiciones_fallidas_no_tocan_el_mod(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    preparar: Any,
    esperado: EstadoBodySlide,
    corre: bool,
) -> None:
    # Arrange
    preparar(instancia, tmp_path)
    antes = instancia.foto_del_mod() if instancia.mod.exists() else None
    runner = _runner(tmp_path)
    # Act
    resultado = await _ejecutar(runner, lock_manager, snapshot_manager, instancia.destino())
    # Assert
    assert resultado.estado is esperado
    assert resultado.success is False
    assert resultado.payload["message"]
    assert runner.run_batch.await_count == (1 if corre else 0)
    assert (instancia.foto_del_mod() if instancia.mod.exists() else None) == antes
    assert instancia.corridas_en_staging() == []


@pytest.mark.usefixtures("barrera_alta")
@pytest.mark.parametrize(
    ("resultado_del_runner", "esperado"),
    [
        ({"success": False, "estado": "EVIDENCE_INCOMPLETE", "message": "sin evidencia"}, "EVIDENCE_INCOMPLETE"),
        ({"success": False, "estado": "FAILURE", "return_code": 2}, "FAILURE"),
        ({"success": False, "estado": "PUBLISHED"}, "RESULT_WITHOUT_STATE"),
        ({"success": False, "estado": "INVENTADO"}, "RESULT_WITHOUT_STATE"),
    ],
)
async def test_un_runner_fallido_no_publica_y_descarta_el_staging(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    resultado_del_runner: dict[str, Any],
    esperado: str,
) -> None:
    # Arrange
    instancia.sembrar_grupo("CBBE", {"meshes/cbbe/viejo.nif": b"viejo"})
    antes = instancia.foto_del_mod()
    runner = _runner(tmp_path, **resultado_del_runner)
    # Act
    resultado = await _ejecutar(runner, lock_manager, snapshot_manager, instancia.destino())
    # Assert
    assert resultado.estado.value == esperado
    assert instancia.foto_del_mod() == antes
    assert instancia.corridas_en_staging() == []
    assert listar_publicaciones(instancia.almacen) == []


@pytest.mark.usefixtures("barrera_alta")
async def test_un_runner_exitoso_no_es_exito_del_servicio_si_no_publica(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    """``SUCCESS`` del runner no es el éxito del servicio: sin publicar, nunca success=True."""
    _archivo_ajeno(instancia, tmp_path)
    resultado = await _ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino())
    assert resultado.estado is not EstadoBodySlide.SUCCESS
    assert resultado.success is False


@pytest.mark.usefixtures("barrera_alta")
async def test_sin_terminalidad_probada_el_staging_se_preserva(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Arrange
    antes = instancia.foto_del_mod()
    runner = _runner(tmp_path, success=False, estado="HOLD_TERMINALITY_UNKNOWN", message="x")
    # Act
    resultado = await _ejecutar(runner, lock_manager, snapshot_manager, instancia.destino())
    # Assert: BodySlide puede seguir escribiendo ahí; nada se borra ni se publica.
    assert resultado.estado is EstadoBodySlide.HOLD_TERMINALITY_UNKNOWN
    assert instancia.foto_del_mod() == antes
    assert len(instancia.corridas_en_staging()) == 1


def _lanzador_que_falla(error: BaseException) -> Any:
    """Lanzador que nunca devuelve un resultado: levanta ``error`` al pedir el spawn."""
    return SimpleNamespace(lanzar=AsyncMock(side_effect=error), rutas_del_log=lambda exe: (exe.parent / "Log_BS.txt",))


#: Qué deja en disco cada forma de salir del runner SIN un resultado publicable. Propiedad: *el staging se
#: descarta solo si está probado que BodySlide no sigue vivo*; sin esa prueba podría seguir escribiendo ahí.
#: ``None`` = la excepción se propaga (cancelación): el servicio no devuelve un resultado.
SALIDAS_DEL_LANZADOR = [
    # No se lanzó nada: la guardia (falta el mod scratch, sin broker, binario sin atestiguar) o MO2 cerrado.
    ("no-se-lanzo", RuntimeError("falta el mod 'scratch' en la instancia MO2"), "EXECUTION_ERROR", 0),
    ("timeout-con-worker-terminado", TimeoutError("plazo"), "EXECUTION_ERROR", 0),
    ("terminalidad-desconocida", TerminalidadDesconocidaError("bridge perdido"), "HOLD_TERMINALITY_UNKNOWN", 1),
    ("cancelacion-en-vuelo", asyncio.CancelledError(), None, 1),
]


@pytest.mark.parametrize(
    ("error", "estado", "corridas"),
    [c[1:] for c in SALIDAS_DEL_LANZADOR],
    ids=[c[0] for c in SALIDAS_DEL_LANZADOR],
)
async def test_el_staging_se_descarta_solo_con_la_terminalidad_probada(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    error: BaseException,
    estado: str | None,
    corridas: int,
) -> None:
    """Con el runner real: un lanzamiento que falló no deja basura; uno que pudo seguir vivo, no se toca."""
    # Arrange
    antes = instancia.foto_del_mod()
    runner = _runner_real(tmp_path, instancia, {})
    runner.config = dataclasses.replace(runner.config, lanzador=_lanzador_que_falla(error))
    # Act
    if estado is None:
        with pytest.raises(asyncio.CancelledError):
            await _ejecutar(runner, lock_manager, snapshot_manager, instancia.destino())
    else:
        resultado = await _ejecutar(runner, lock_manager, snapshot_manager, instancia.destino())
        assert resultado.estado.value == estado
        assert resultado.success is False
        assert resultado.message
    # Assert
    assert len(instancia.corridas_en_staging()) == corridas
    assert instancia.foto_del_mod() == antes


async def test_una_excepcion_sin_prueba_de_terminalidad_conserva_el_staging(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    """Una excepción que no trae la marca no prueba nada: falla cerrado hacia conservar."""
    runner = _runner(tmp_path)
    runner.run_batch = AsyncMock(side_effect=RuntimeError("boom inesperado"))
    resultado = await _ejecutar(runner, lock_manager, snapshot_manager, instancia.destino())
    assert resultado.estado is EstadoBodySlide.EXECUTION_ERROR
    assert len(instancia.corridas_en_staging()) == 1


@pytest.mark.parametrize("marca_de_veto", [False, True], ids=["solo-confirmada", "confirmada-y-vetada"])
async def test_el_veto_de_rollback_le_gana_a_la_terminalidad_confirmada(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any, marca_de_veto: bool
) -> None:
    from sky_claw.app.db.rollback_veto import mark_confirmed_terminality, mark_unknown_terminality

    error = RuntimeError("x")
    mark_confirmed_terminality(error)
    if marca_de_veto:
        mark_unknown_terminality(error)
    runner = _runner(tmp_path)
    runner.run_batch = AsyncMock(side_effect=error)
    await _ejecutar(runner, lock_manager, snapshot_manager, instancia.destino())
    assert len(instancia.corridas_en_staging()) == (1 if marca_de_veto else 0)


@pytest.mark.usefixtures("barrera_alta")
async def test_un_staging_alterado_es_staging_tampered_y_no_publica(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Arrange: algo que BodySlide no produce aparece en el staging.
    antes = instancia.foto_del_mod()
    runner = _runner(tmp_path, {MALLA: b"malla", "meshes/intruso.dll": b"MZ"})
    # Act
    resultado = await _ejecutar(runner, lock_manager, snapshot_manager, instancia.destino())
    # Assert
    assert resultado.estado is EstadoBodySlide.STAGING_TAMPERED
    assert instancia.foto_del_mod() == antes
    assert listar_publicaciones(instancia.almacen) == []


@pytest.mark.usefixtures("barrera_alta")
async def test_una_verificacion_fallida_restaura_el_mod_y_cierra_el_journal(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange
    from sky_claw.local.tools import bodyslide_salida

    instancia.sembrar_grupo("CBBE", {"meshes/cbbe/viejo.nif": b"viejo"})
    antes = instancia.foto_del_mod()

    def _verificacion_rota(_mod: pathlib.Path, _m: Any) -> None:
        raise bodyslide_salida.PublicacionNoVerificadaError("árbol distinto")

    monkeypatch.setattr(bodyslide_salida, "verificar_mod_publicado", _verificacion_rota)
    # Act
    resultado = await _ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino())
    # Assert
    assert resultado.estado is EstadoBodySlide.PUBLISH_ROLLED_BACK
    assert "árbol distinto" in resultado.payload["message"]
    assert instancia.foto_del_mod() == antes
    assert listar_publicaciones(instancia.almacen) == []
    assert instancia.backups() == []


@pytest.mark.usefixtures("barrera_alta")
@pytest.mark.parametrize("primera_publicacion", [True, False], ids=["primera", "con_grupo_previo"])
async def test_un_cambio_ajeno_durante_la_corrida_no_se_pierde(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    primera_publicacion: bool,
) -> None:
    """El mod se admitió antes de correr BodySlide; si alguien lo cambia mientras corre, ese
    cambio iría al backup y el éxito lo borraría. Se restaura y no se publica."""
    # Arrange
    if not primera_publicacion:
        instancia.sembrar_grupo("UNP", {"meshes/unp/otro.nif": b"de otro grupo"})
    runner = _runner(tmp_path)
    original = runner.run_batch.side_effect

    async def _el_usuario_agrega_un_archivo(*a: Any, **k: Any) -> Any:
        (instancia.mod / "textures").mkdir()
        (instancia.mod / "textures" / "del_usuario.dds").write_bytes(b"suyo")
        return await original(*a, **k)

    runner.run_batch.side_effect = _el_usuario_agrega_un_archivo
    # Act
    resultado = await _ejecutar(runner, lock_manager, snapshot_manager, instancia.destino())
    # Assert: el archivo del usuario sigue en el mod y la salida no se publicó.
    assert resultado.estado is EstadoBodySlide.PUBLISH_ROLLED_BACK
    foto = instancia.foto_del_mod()
    assert foto["textures/del_usuario.dds"] == b"suyo"
    assert MALLA not in foto
    assert listar_publicaciones(instancia.almacen) == []
    assert instancia.backups() == []


def _journal_ilegible_antes_de_escribir(original: Any) -> Any:
    def _falla(_self: Any) -> None:
        raise OSError("journal ilegible")

    return _falla


def _journal_publicado_pero_la_relectura_falla(original: Any) -> Any:
    # PR-J: la relectura vive en ``publicacion_de_mod``. Parchear la fachada no tocaría nada y el caso
    # pasaría en verde sin ejercitar la falla. Las invocaciones quedan a la vista del test, que las
    # exige: una aserción acá adentro no serviría, porque el servicio se traga el ``AssertionError``
    # con su ``except Exception`` (medido por mutación).
    from sky_claw.local.tools import publicacion_de_mod

    relecturas_fallidas: list[object] = []

    def _relectura_fallida(*argumentos: object) -> Any:
        relecturas_fallidas.append(argumentos)
        raise OSError("relectura fallida")

    def _escribe_y_falla(self: Any) -> None:
        # El reemplazo atómico ya dejó ``PUBLISHED`` en disco; falla la verificación posterior.
        real = publicacion_de_mod._leer
        try:
            publicacion_de_mod._leer = _relectura_fallida
            original(self)
        finally:
            publicacion_de_mod._leer = real

    _escribe_y_falla.relecturas_fallidas = relecturas_fallidas  # type: ignore[attr-defined]
    return _escribe_y_falla


@pytest.mark.usefixtures("barrera_alta")
@pytest.mark.parametrize(
    "falla",
    [_journal_ilegible_antes_de_escribir, _journal_publicado_pero_la_relectura_falla],
    ids=["antes_de_escribir", "publicado_y_relectura_fallida"],
)
async def test_si_marcar_publicada_falla_no_se_restaura_y_el_journal_queda_al_arranque(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    monkeypatch: pytest.MonkeyPatch,
    falla: Callable[[Any], Any],
) -> None:
    """Review CodeRabbit #1066: ``marcar_publicada`` reemplaza el journal y RECIÉN DESPUÉS lo relee.
    Si falla, el journal en disco puede ser ``PUBLISHED`` o ``PUBLISHING_ASIDE``: no se sabe. Restaurar
    con un journal posiblemente publicado deja al arranque descartando el backup si el proceso muere a
    mitad. Una vez intentado, no se restaura: el mod verificado, el backup y el journal quedan para
    el arranque, que resuelve los dos casos sin perder nada (descarta el backup redundante o HOLD)."""
    # Arrange
    from sky_claw.local.tools import bodyslide_publicacion

    instancia.sembrar_grupo("CBBE", {"meshes/cbbe/viejo.nif": b"viejo"})
    original = bodyslide_publicacion.PublicacionEnCurso.marcar_publicada
    reemplazo = falla(original)
    monkeypatch.setattr(bodyslide_publicacion.PublicacionEnCurso, "marcar_publicada", reemplazo)
    # Act
    resultado = await _ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino())
    # Assert
    if falla is _journal_publicado_pero_la_relectura_falla:
        # PR-J: el parche de la relectura corrió de verdad (si no, el caso es un falso verde).
        assert reemplazo.relecturas_fallidas, "el parche de ``_leer`` no se ejecutó"
    assert resultado.estado is EstadoBodySlide.PUBLISH_ROLLBACK_PENDING
    assert resultado.success is False
    assert instancia.foto_del_mod()[MALLA] == b"malla nueva"
    assert len(listar_publicaciones(instancia.almacen)) == 1
    assert len(instancia.backups()) == 1
    # El mensaje sale del journal que quedó en disco: confirmado, la versión nueva vale; sin confirmar, se aparta.
    mensaje = resultado.payload["message"]
    assert "Para volver a construir: cerrá Sky-Claw, MO2 y el juego" in mensaje
    assert ("rescate" in mensaje) is (falla is _journal_ilegible_antes_de_escribir)


@pytest.mark.usefixtures("barrera_alta")
async def test_con_el_mod_apartado_el_rechazo_no_manda_a_crear_uno_vacio(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    """El corte entre apartar el mod e instalar el nuevo: el mod no está, pero su versión anterior sí."""
    _publicacion_pendiente(instancia, tmp_path)
    (publicacion,) = listar_publicaciones(instancia.almacen)
    apartado = instancia.backups()[0] / NOMBRE_DEL_MOD_DE_SALIDA
    instancia.mod.rename(apartado)

    resultado = await _ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino())

    assert resultado.estado is EstadoBodySlide.PRECONDITION_FAILED
    assert "vuelve la versión anterior" in resultado.payload["message"]
    assert "crealo vacío" not in resultado.payload["message"]
    assert publicacion.exists() and apartado.exists()


@pytest.mark.usefixtures("barrera_alta")
async def test_si_el_rollback_falla_el_journal_queda_para_el_arranque(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange: la verificación falla y la restauración también.
    from sky_claw.local.tools import bodyslide_salida

    instancia.sembrar_grupo("CBBE", {"meshes/cbbe/viejo.nif": b"viejo"})

    def _verificacion_rota(_mod: pathlib.Path, _m: Any) -> None:
        raise bodyslide_salida.PublicacionNoVerificadaError("árbol distinto")

    async def _restauracion_rota(_self: Any) -> None:
        raise OSError("disco ocupado")

    monkeypatch.setattr(bodyslide_salida, "verificar_mod_publicado", _verificacion_rota)
    monkeypatch.setattr(_dir_rollback.DirectoryRollback, "_restore_backup", _restauracion_rota)
    # Act
    resultado = await _ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino())
    # Assert: el journal sigue en PUBLISHING_ASIDE con el backup: lo resuelve el arranque.
    assert resultado.estado is EstadoBodySlide.PUBLISH_ROLLBACK_PENDING
    assert "Para volver a construir: cerrá Sky-Claw, MO2 y el juego" in resultado.payload["message"]
    assert len(listar_publicaciones(instancia.almacen)) == 1
    assert len(instancia.backups()) == 1


class _LockConLeaseQueSePierde:
    """Doble de ``SnapshotTransactionLock``: la lease se pierde cuando el test lo indica."""

    instancia: _LockConLeaseQueSePierde | None = None

    def __init__(self, **_k: Any) -> None:
        self.lease_lost = False
        type(self).instancia = self

    async def __aenter__(self) -> _LockConLeaseQueSePierde:
        return self

    async def __aexit__(self, *_exc: Any) -> bool:
        return False


@pytest.mark.usefixtures("barrera_alta")
async def test_lease_perdida_durante_la_corrida_es_hold_lease_lost_sin_tocar_el_mod(
    tmp_path: pathlib.Path, instancia: Instancia, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: la lease se pierde mientras corre BodySlide.
    from sky_claw.app.db import locks

    monkeypatch.setattr(locks, "SnapshotTransactionLock", _LockConLeaseQueSePierde)
    antes = instancia.foto_del_mod()
    runner = _runner(tmp_path)
    original = runner.run_batch.side_effect

    async def _pierde_la_lease(*a: Any, **k: Any) -> Any:
        assert _LockConLeaseQueSePierde.instancia is not None
        _LockConLeaseQueSePierde.instancia.lease_lost = True
        return await original(*a, **k)

    runner.run_batch.side_effect = _pierde_la_lease
    from sky_claw.local.tools import bodyslide_salida

    armado = MagicMock(side_effect=bodyslide_salida.armar_mod_nuevo)
    monkeypatch.setattr(bodyslide_salida, "armar_mod_nuevo", armado)
    # Act
    resultado = await _ejecutar(runner, MagicMock(), MagicMock(), instancia.destino())
    # Assert: el fence posterior al runner corta antes de armar nada.
    assert resultado.estado is EstadoBodySlide.HOLD_LEASE_LOST
    armado.assert_not_called()
    assert instancia.foto_del_mod() == antes
    assert listar_publicaciones(instancia.almacen) == []


@pytest.mark.usefixtures("barrera_alta")
async def test_lease_perdida_durante_el_armado_corta_antes_del_move_aside(
    tmp_path: pathlib.Path, instancia: Instancia, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange: la lease se pierde mientras se arma ``mod_nuevo`` (después del primer fence).
    from sky_claw.app.db import locks
    from sky_claw.local.tools import bodyslide_salida

    monkeypatch.setattr(locks, "SnapshotTransactionLock", _LockConLeaseQueSePierde)
    original = bodyslide_salida.armar_mod_nuevo

    def _pierde_durante_el_armado(**k: Any) -> Any:
        assert _LockConLeaseQueSePierde.instancia is not None
        _LockConLeaseQueSePierde.instancia.lease_lost = True
        return original(**k)

    monkeypatch.setattr(bodyslide_salida, "armar_mod_nuevo", _pierde_durante_el_armado)
    antes = instancia.foto_del_mod()
    # Act
    resultado = await _ejecutar(_runner(tmp_path), MagicMock(), MagicMock(), instancia.destino())
    # Assert: el fence previo al commit corta; el journal abierto se cierra sin backup.
    assert resultado.estado is EstadoBodySlide.HOLD_LEASE_LOST
    assert instancia.foto_del_mod() == antes
    assert listar_publicaciones(instancia.almacen) == []
    assert instancia.backups() == []


@pytest.mark.usefixtures("barrera_alta")
async def test_lease_perdida_durante_la_publicacion_no_restaura_y_el_arranque_lo_destraba(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Arrange: la lease se pierde justo en la verificación, y la verificación falla.
    from sky_claw.app.db import locks
    from sky_claw.local.tools import bodyslide_salida

    def _pierde_y_falla(_mod: pathlib.Path, _m: Any) -> None:
        assert _LockConLeaseQueSePierde.instancia is not None
        _LockConLeaseQueSePierde.instancia.lease_lost = True
        raise bodyslide_salida.PublicacionNoVerificadaError("árbol distinto")

    # Act
    with monkeypatch.context() as cortada:
        cortada.setattr(locks, "SnapshotTransactionLock", _LockConLeaseQueSePierde)
        cortada.setattr(bodyslide_salida, "verificar_mod_publicado", _pierde_y_falla)
        resultado = await _ejecutar(_runner(tmp_path), MagicMock(), MagicMock(), instancia.destino())
    # Assert: otro dueño puede haber tocado el mod; el backup y el journal quedan, y el mod queda
    # con la salida sin confirmar. Es la fila «PUBLISHING_ASIDE, backup presente, mod con datos» de la
    # matriz de recuperación.
    assert resultado.estado is EstadoBodySlide.HOLD_LEASE_LOST
    assert len(listar_publicaciones(instancia.almacen)) == 1
    assert len(instancia.backups()) == 1
    assert instancia.foto_del_mod()[MALLA] == b"malla nueva"
    assert (instancia.backups()[0] / NOMBRE_DEL_MOD_DE_SALIDA / "meta.ini").read_bytes() == b"[General]\n"

    # Antes, cada arranque lo dejaba igual y el servicio rechazaba toda corrida nueva. El usuario, además, tocó el
    # mod a mano: eso no puede tapar el motivo real con «contenido ajeno».
    (instancia.mod / "a mano.txt").write_bytes(b"del usuario")
    trabada = await _ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino())
    assert trabada.estado is EstadoBodySlide.PRECONDITION_FAILED
    destino_del_rescate = (
        raiz_de_staging(instancia.mods) / "rescate" / instancia.backups()[0].name / NOMBRE_DEL_MOD_DE_SALIDA
    )
    for mensaje in (resultado.payload["message"], trabada.payload["message"]):
        assert "Para volver a construir: cerrá Sky-Claw, MO2 y el juego" in mensaje
        assert str(destino_del_rescate).casefold() in mensaje.casefold()
        assert "hayas cambiado a mano" in mensaje and "deja de estar activo" in mensaje
    (informe,) = recuperar_publicaciones(
        almacen=instancia.almacen,
        mods_dir=instancia.mods,
        maquina=MAQUINA,
        vivacidad=lambda _pid, _creado: OwnerLiveness.DEAD,
    )
    assert informe.veredicto is Veredicto.RESTAURADO
    assert instancia.foto_del_mod() == {"meta.ini": b"[General]\n"}
    (rescate,) = (raiz_de_staging(instancia.mods) / "rescate").iterdir()
    assert rescate / NOMBRE_DEL_MOD_DE_SALIDA == destino_del_rescate
    assert (destino_del_rescate / MALLA).read_bytes() == b"malla nueva"
    assert (destino_del_rescate / "a mano.txt").read_bytes() == b"del usuario"

    otra = await _ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino())
    assert otra.estado is EstadoBodySlide.PUBLISHED
    assert instancia.foto_del_mod()[MALLA] == b"malla nueva"


@pytest.mark.usefixtures("barrera_alta")
async def test_lease_perdida_en_una_verificacion_que_pasa_no_publica_ni_descarta_el_backup(
    tmp_path: pathlib.Path, instancia: Instancia, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review Codex #1066: la lease se pierde y la verificación PASA. Sin un fence antes de
    ``marcar_publicada``, la salida limpia del rollback descartaría el backup (sin consultar el
    veto) y el servicio reportaría ``PUBLISHED`` sin dueño."""
    # Arrange
    from sky_claw.app.db import locks
    from sky_claw.local.tools import bodyslide_publicacion, bodyslide_salida

    monkeypatch.setattr(locks, "SnapshotTransactionLock", _LockConLeaseQueSePierde)
    original = bodyslide_salida.verificar_mod_publicado

    def _pierde_y_pasa(mod: pathlib.Path, m: Any) -> None:
        assert _LockConLeaseQueSePierde.instancia is not None
        _LockConLeaseQueSePierde.instancia.lease_lost = True
        original(mod, m)

    monkeypatch.setattr(bodyslide_salida, "verificar_mod_publicado", _pierde_y_pasa)
    marcar = MagicMock(side_effect=bodyslide_publicacion.PublicacionEnCurso.marcar_publicada, autospec=True)
    monkeypatch.setattr(bodyslide_publicacion.PublicacionEnCurso, "marcar_publicada", marcar)
    # Act
    resultado = await _ejecutar(_runner(tmp_path), MagicMock(), MagicMock(), instancia.destino())
    # Assert: HOLD que preserva backup y journal; el journal nunca llegó a PUBLISHED.
    assert resultado.estado is EstadoBodySlide.HOLD_LEASE_LOST
    marcar.assert_not_called()
    assert len(listar_publicaciones(instancia.almacen)) == 1
    assert len(instancia.backups()) == 1
    assert (instancia.backups()[0] / NOMBRE_DEL_MOD_DE_SALIDA / "meta.ini").read_bytes() == b"[General]\n"


@pytest.mark.usefixtures("barrera_alta")
async def test_lease_perdida_antes_del_rename_no_instala_el_mod_nuevo(
    tmp_path: pathlib.Path, instancia: Instancia, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review CodeRabbit #1066: si la lease se pierde mientras se valida el backup, el rename no
    corre. Sin dueño, ``mods/`` no se toca más: el mod queda apartado con backup y journal, y el
    arranque lo restaura."""
    # Arrange
    from sky_claw.app.db import locks
    from sky_claw.local.tools import bodyslide_salida

    monkeypatch.setattr(locks, "SnapshotTransactionLock", _LockConLeaseQueSePierde)
    original = bodyslide_salida.exigir_sin_cambios

    def _pierde_y_pasa(*args: Any, **kwargs: Any) -> None:
        assert _LockConLeaseQueSePierde.instancia is not None
        _LockConLeaseQueSePierde.instancia.lease_lost = True
        original(*args, **kwargs)

    monkeypatch.setattr(bodyslide_salida, "exigir_sin_cambios", _pierde_y_pasa)
    verificar = MagicMock(side_effect=bodyslide_salida.verificar_mod_publicado)
    monkeypatch.setattr(bodyslide_salida, "verificar_mod_publicado", verificar)
    # Act
    resultado = await _ejecutar(_runner(tmp_path), MagicMock(), MagicMock(), instancia.destino())
    # Assert: el mod nuevo nunca se instaló; backup y journal quedan para el arranque.
    assert resultado.estado is EstadoBodySlide.HOLD_LEASE_LOST
    verificar.assert_not_called()
    assert not instancia.mod.exists()
    assert len(listar_publicaciones(instancia.almacen)) == 1
    assert len(instancia.backups()) == 1


def test_el_rollback_de_la_publicacion_limpia_solo_lectura_como_el_arranque() -> None:
    """Review CodeRabbit #1066: el backup es el mod previo (legacy o tocado por el operador) y
    puede traer FILE_ATTRIBUTE_READONLY. El arranque ya lo borra con ``limpiar_readonly=True``;
    el servicio, hermano del mismo backup, tiene que hacer lo mismo o el descarte falla y el
    journal bloquea la corrida siguiente."""
    import ast
    import inspect
    import textwrap

    arbol = ast.parse(textwrap.dedent(inspect.getsource(BodySlidePipelineService._confirmar)))
    construcciones = [
        n
        for n in ast.walk(arbol)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "DirectoryRollback"
    ]
    assert len(construcciones) == 1
    flags = {k.arg: k.value for k in construcciones[0].keywords}
    assert isinstance(flags.get("limpiar_readonly_al_borrar"), ast.Constant)
    assert flags["limpiar_readonly_al_borrar"].value is True


@pytest.mark.usefixtures("barrera_alta")
async def test_una_edicion_de_meta_ini_durante_la_corrida_no_se_pierde(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review Codex #1066: el armado copia el ``meta.ini`` de ese momento; si el operador lo
    edita después, la edición iría al backup y el éxito la descartaría. Se restaura."""
    # Arrange
    from sky_claw.local.tools import bodyslide_salida

    original = bodyslide_salida.armar_mod_nuevo

    def _el_operador_edita_meta_ini(**k: Any) -> Any:
        nuevo = original(**k)
        (instancia.mod / "meta.ini").write_bytes(b"[General]\nnotes=del operador\n")
        return nuevo

    monkeypatch.setattr(bodyslide_salida, "armar_mod_nuevo", _el_operador_edita_meta_ini)
    # Act
    resultado = await _ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino())
    # Assert
    assert resultado.estado is EstadoBodySlide.PUBLISH_ROLLED_BACK
    foto = instancia.foto_del_mod()
    assert foto["meta.ini"] == b"[General]\nnotes=del operador\n"
    assert MALLA not in foto
    assert listar_publicaciones(instancia.almacen) == []
    assert instancia.backups() == []


@pytest.mark.usefixtures("barrera_alta")
async def test_una_cancelacion_en_el_commit_espera_al_hilo_antes_de_restaurar(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review Codex #1066: cancelar un ``to_thread`` no detiene el hilo. Si el rollback
    restaurara mientras el hilo del commit sigue mutando ``mods/``, los dos se pisarían. La
    restauración empieza recién cuando el hilo terminó, y la cancelación se propaga."""
    # Arrange
    import threading

    from sky_claw.local.tools import bodyslide_salida

    instancia.sembrar_grupo("CBBE", {"meshes/cbbe/viejo.nif": b"viejo"})
    antes = instancia.foto_del_mod()
    orden: list[str] = []
    entro, soltar = threading.Event(), threading.Event()
    original_verificar = bodyslide_salida.verificar_mod_publicado
    original_restaurar = _dir_rollback.DirectoryRollback._restore_backup

    def _verificacion_lenta(mod: pathlib.Path, m: Any) -> None:
        entro.set()
        soltar.wait(10)
        orden.append("hilo_terminal")
        original_verificar(mod, m)

    async def _restaurar(self: Any) -> None:
        orden.append("restaura")
        await original_restaurar(self)

    monkeypatch.setattr(bodyslide_salida, "verificar_mod_publicado", _verificacion_lenta)
    monkeypatch.setattr(_dir_rollback.DirectoryRollback, "_restore_backup", _restaurar)
    tarea = asyncio.ensure_future(_ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino()))
    assert await asyncio.to_thread(entro.wait, 10)
    # Act: se cancela con el hilo todavía adentro; recién después se lo suelta.
    tarea.cancel()
    await asyncio.sleep(0.1)
    orden.append("soltado")
    soltar.set()
    with pytest.raises(asyncio.CancelledError):
        await tarea
    # Assert
    assert orden == ["soltado", "hilo_terminal", "restaura"]
    assert instancia.foto_del_mod() == antes


@pytest.mark.usefixtures("barrera_alta")
async def test_una_cancelacion_despues_de_published_no_restaura_y_deja_el_backup_al_arranque(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review CodeRabbit #1066: la cancelación llega cuando el hilo ya escribió ``PUBLISHED``.
    Restaurar el mod viejo con el journal en ``PUBLISHED`` deja al arranque descartando el
    backup que todavía hace falta (si muere a mitad de la restauración). Una vez publicado, el
    rollback no corre: queda el mod verificado, y el backup redundante es del arranque."""
    # Arrange
    import threading

    from sky_claw.local.tools import bodyslide_publicacion, publicacion_de_mod
    from sky_claw.local.tools.bodyslide_publicacion import EstadoDePublicacion

    instancia.sembrar_grupo("CBBE", {"meshes/cbbe/viejo.nif": b"viejo"})
    entro, soltar = threading.Event(), threading.Event()
    original_marcar = bodyslide_publicacion.PublicacionEnCurso.marcar_publicada
    restaurar = MagicMock()

    def _marca_y_se_demora(self: Any) -> None:
        original_marcar(self)
        entro.set()
        soltar.wait(10)

    async def _restaurar(_self: Any) -> None:
        restaurar()

    monkeypatch.setattr(bodyslide_publicacion.PublicacionEnCurso, "marcar_publicada", _marca_y_se_demora)
    monkeypatch.setattr(_dir_rollback.DirectoryRollback, "_restore_backup", _restaurar)
    tarea = asyncio.ensure_future(_ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino()))
    assert await asyncio.to_thread(entro.wait, 10)
    # Act
    tarea.cancel()
    await asyncio.sleep(0.1)
    soltar.set()
    with pytest.raises(asyncio.CancelledError):
        await tarea
    # Assert: sin restauración; el mod es el publicado y verificado; journal PUBLISHED + backup.
    restaurar.assert_not_called()
    assert instancia.foto_del_mod()[MALLA] == b"malla nueva"
    publicaciones = listar_publicaciones(instancia.almacen)
    estados = [
        publicacion_de_mod._leer(bodyslide_publicacion.PERFIL_BODYSLIDE, instancia.almacen, ruta).estado
        for ruta in publicaciones
    ]
    assert estados == [EstadoDePublicacion.PUBLICADA]
    assert len(instancia.backups()) == 1


def test_todo_await_del_commit_retiene_la_cancelacion_hasta_que_el_hilo_termina() -> None:
    """Enumera, no muestrea: el test de cancelación ejercita la verificación; este exige que
    TODO ``await`` dentro del ``async with`` del rollback en ``_confirmar`` pase por
    ``mutar_hasta_terminal`` (el rename y ``marcar_publicada`` son sus hermanos)."""
    import ast
    import inspect
    import textwrap

    arbol = ast.parse(textwrap.dedent(inspect.getsource(BodySlidePipelineService._confirmar)))
    bloques = [n for n in ast.walk(arbol) if isinstance(n, ast.AsyncWith)]
    assert len(bloques) == 1, "se esperaba un único 'async with rollback' en _confirmar"
    llamadas = []
    for nodo in ast.walk(bloques[0]):
        if isinstance(nodo, ast.Await):
            assert isinstance(nodo.value, ast.Call)
            funcion = nodo.value.func
            llamadas.append(funcion.id if isinstance(funcion, ast.Name) else ast.unparse(funcion))
    assert llamadas, "el commit no tiene awaits: el ancla dejó de mirar el lugar correcto"
    assert set(llamadas) == {"mutar_hasta_terminal"}, llamadas


@pytest.mark.usefixtures("barrera_alta")
async def test_sin_identidad_de_maquina_no_se_publica(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    destino = DestinoDePublicacion(
        mods_dir=instancia.mods,
        modlist=instancia.modlist,
        data_root=instancia.data_root,
        almacen=instancia.almacen,
        maquina=None,
    )
    runner = _runner(tmp_path)
    resultado = await _ejecutar(runner, lock_manager, snapshot_manager, destino)
    assert resultado.estado is EstadoBodySlide.PRECONDITION_FAILED
    runner.run_batch.assert_not_awaited()


# ---------------------------------------------------------------------------
# Contrato del resultado
# ---------------------------------------------------------------------------


def test_published_es_exito_y_solo_con_success_true() -> None:
    ok = ResultadoDelServicio(estado=EstadoBodySlide.PUBLISHED, payload={"success": True, "message": ""})
    assert ok.success is True
    with pytest.raises(ValueError):
        ResultadoDelServicio(estado=EstadoBodySlide.PUBLISHED, payload={"success": False, "message": "x"})
    with pytest.raises(ValueError):
        ResultadoDelServicio(estado=EstadoBodySlide.PUBLISH_ROLLED_BACK, payload={"success": True, "message": ""})


# ── punta a punta con el runner real (PR 3b-2b) ────────────────────────────────


def _runner_real(tmp_path: pathlib.Path, instancia: Instancia, observado: dict[str, Any]) -> Any:
    """``BodySlideRunner`` de producción; solo ``run_capture`` (el proceso) es un doble."""
    from sky_claw.local.tools.bodyslide_runner import BodySlideConfig, BodySlideRunner

    exe = tmp_path / "BodySlide" / "BodySlide.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    (exe.parent / "Config.xml").write_text("<Config>\n  <TargetGame>4</TargetGame>\n</Config>\n", encoding="utf-8")
    runner = BodySlideRunner(
        BodySlideConfig(
            bodyslide_exe=exe,
            game_path=tmp_path / "game",
            quiet_verified=True,
            expected_target_game=4,
            almacen_de_journal=AlmacenDeJournal(tmp_path / "estado_runner", endurecer=_sin_endurecer),
        )
    )

    def _proceso(argv: list[str], *_a: Any, **_k: Any) -> tuple[bytes, bytes, int]:
        observado["argv"] = list(argv)
        observado["config"] = (exe.parent / "Config.xml").read_text(encoding="utf-8")
        salida = pathlib.Path(argv[argv.index("-t") + 1])
        (salida / MALLA).parent.mkdir(parents=True, exist_ok=True)
        (salida / MALLA).write_bytes(b"malla construida")
        with (exe.parent / "Log_BS.txt").open("ab") as log:
            log.write(b"[#Log 2026-12-05]\nAll command-line build sets processed successfully!\n")
        return (b"", b"", 0)

    observado["proceso"] = AsyncMock(side_effect=_proceso)
    return runner


@pytest.mark.usefixtures("barrera_alta")
async def test_punta_a_punta_el_manifiesto_certificado_publica_con_success_del_runner(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Arrange: el catálogo declara el grupo y un preset único que lo nombra.
    _declarar_presets(instancia, '<Preset name="Curvas" set="CBBE-0"><Group name="CBBE"/></Preset>')
    observado: dict[str, Any] = {}
    runner = _runner_real(tmp_path, instancia, observado)
    # Act
    with patch("sky_claw.local.tools.bodyslide_runner.run_capture", observado["proceso"]):
        resultado = await _ejecutar_con_preset(runner, lock_manager, snapshot_manager, instancia, "Curvas")
    # Assert: el runner real dio SUCCESS (manifiesto certificado + preset verificado) y se publicó.
    assert resultado.estado is EstadoBodySlide.PUBLISHED, resultado.payload
    argv = observado["argv"]
    assert argv[argv.index("-p") + 1] == "Curvas"
    # BodySlide leyó la copia fija de la corrida como ProjectPath (D-D), no el catálogo vivo.
    proyecto = re.search(r"<ProjectPath>(.*)</ProjectPath>", observado["config"])
    assert proyecto is not None
    assert pathlib.Path(proyecto.group(1)).name == "proyecto"
    assert pathlib.Path(proyecto.group(1)).parent.parent == raiz_de_staging(instancia.mods)
    assert instancia.foto_del_mod()[MALLA] == b"malla construida"
    assert MALLA in instancia.manifiesto().grupos["CBBE"].obligatorios
    assert instancia.corridas_en_staging() == []


@pytest.mark.usefixtures("barrera_alta")
async def test_con_bodyslide_abierto_se_rechaza_sin_dejar_nada_en_disco(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D8/A9 por el camino de la GUI y del agente: ni spawn, ni publicación, ni staging residual."""
    # Arrange
    _declarar_presets(instancia, '<Preset name="Curvas" set="CBBE-0"><Group name="CBBE"/></Preset>')
    antes = instancia.foto_del_mod()
    observado: dict[str, Any] = {}
    runner = _runner_real(tmp_path, instancia, observado)
    monkeypatch.setattr(
        "sky_claw.local.tools.bodyslide_procesos._procesos_vivos",
        lambda: [{"pid": 4242, "name": "BodySlide x64.exe", "exe": None}],
    )
    # Act
    with patch("sky_claw.local.tools.bodyslide_runner.run_capture", observado["proceso"]):
        resultado = await _ejecutar_con_preset(runner, lock_manager, snapshot_manager, instancia, "Curvas")
    # Assert
    assert resultado.estado is EstadoBodySlide.PRECONDITION_FAILED
    assert "BodySlide x64.exe" in resultado.message
    observado["proceso"].assert_not_awaited()
    assert instancia.foto_del_mod() == antes
    assert instancia.corridas_en_staging() == []


@pytest.mark.usefixtures("barrera_alta")
async def test_un_preset_certificado_con_espacios_no_lanza_otro_preset(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Arrange: la copia declara " Curvas " (con espacios) y se pide ese nombre exacto. Review Codex
    # #1097: certificarlo y emitir ``-p Curvas`` construiría con otro preset dando SUCCESS.
    _declarar_presets(instancia, '<Preset name=" Curvas " set="CBBE-0"><Group name="CBBE"/></Preset>')
    antes = instancia.foto_del_mod()
    observado: dict[str, Any] = {}
    runner = _runner_real(tmp_path, instancia, observado)
    # Act
    with patch("sky_claw.local.tools.bodyslide_runner.run_capture", observado["proceso"]):
        resultado = await _ejecutar_con_preset(runner, lock_manager, snapshot_manager, instancia, " Curvas ")
    # Assert: no hay spawn ni publicación.
    assert resultado.estado is not EstadoBodySlide.PUBLISHED
    observado["proceso"].assert_not_awaited()
    assert instancia.foto_del_mod() == antes


# ── D-B: el informe declara «.tri no verificado» (review CodeRabbit #1097) ──────


async def _ejecutar_con_morfos(
    runner: Any, lock_manager: Any, snapshot_manager: Any, instancia: Instancia, build_morphs: bool
) -> ResultadoDelServicio:
    servicio = BodySlidePipelineService(
        runner=runner,
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        publicacion=instancia.destino(),
        presets=_elegidos(CBBE=preset_base("CBBE")),
    )
    return await servicio.ejecutar(group="CBBE", preset=None, build_morphs=build_morphs)


@pytest.mark.usefixtures("barrera_alta")
async def test_con_morfos_pedidos_y_tri_no_exigido_el_informe_lo_declara_no_verificado(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Act: se emite -tri, pero el catálogo no predice morfos (D-B): ningún .tri es requisito.
    resultado = await _ejecutar_con_morfos(_runner(tmp_path), lock_manager, snapshot_manager, instancia, True)
    # Assert: el veredicto lo deciden las mallas y el informe avisa que el .tri no se verificó.
    assert resultado.estado is EstadoBodySlide.PUBLISHED
    assert resultado.payload["success"] is True
    assert resultado.payload["message"] == ""
    assert ".tri no verificado" in resultado.payload["aviso_tri"]


@pytest.mark.usefixtures("barrera_alta")
async def test_sin_morfos_pedidos_no_hay_aviso_de_tri(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Act: sin -tri no hay .tri que verificar.
    resultado = await _ejecutar_con_morfos(_runner(tmp_path), lock_manager, snapshot_manager, instancia, False)
    # Assert
    assert resultado.estado is EstadoBodySlide.PUBLISHED
    assert "aviso_tri" not in resultado.payload


@pytest.mark.usefixtures("barrera_alta")
async def test_el_aviso_de_tri_sobrevive_a_un_desenlace_sin_exito_por_sombra(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Arrange: un mod de mayor prioridad tapa la malla obligatoria (veto de sombra).
    _tapar(instancia, MALLA)
    # Act
    resultado = await _ejecutar_con_morfos(_runner(tmp_path), lock_manager, snapshot_manager, instancia, True)
    # Assert: el informe del mod publicado sigue declarando el .tri no verificado.
    assert resultado.estado is not EstadoBodySlide.PUBLISHED
    assert ".tri no verificado" in resultado.payload["aviso_tri"]


# ── PR 3c: CONFLICT_BETWEEN_GROUPS dice qué outfits chocan ─────────────────────
# El manifiesto del mod sabe de quién es cada archivo; el catálogo de la copia, qué outfit lo
# produce. El mensaje junta las dos cosas: sin eso el operador ve una ruta y no sabe qué tocar.


@pytest.mark.usefixtures("barrera_alta")
async def test_el_conflicto_entre_grupos_nombra_los_outfits_de_los_dos_grupos(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Arrange: UNP ya publicó la malla de CBBE y el catálogo declara a UNP con el outfit que la produce.
    _conflicto(instancia, tmp_path)
    instancia.declarar_grupo("UNP", [MALLA])
    # Act
    resultado = await _ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino())
    # Assert
    assert resultado.estado is EstadoBodySlide.CONFLICT_BETWEEN_GROUPS
    mensaje = resultado.payload["message"]
    assert "CBBE-0" in mensaje and "UNP-0" in mensaje
    assert "PR 3)" not in mensaje


@pytest.mark.usefixtures("barrera_alta")
async def test_el_conflicto_con_un_grupo_fuera_del_catalogo_nombra_solo_los_outfits_propios(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Arrange: el grupo dueño ya no está en el catálogo; su lado no se puede afirmar y no se inventa.
    _conflicto(instancia, tmp_path)
    # Act
    resultado = await _ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino())
    # Assert
    assert resultado.estado is EstadoBodySlide.CONFLICT_BETWEEN_GROUPS
    mensaje = resultado.payload["message"]
    assert "CBBE-0" in mensaje
    assert "UNP" in mensaje
    assert "fuera del catálogo" in mensaje


# --- Detalle de CONFLICT_BETWEEN_GROUPS: atribución del .tri y presupuesto del router (review CodeRabbit #1101) ---


def _catalogo_con(autores_por_grupo: dict[str, dict[str, tuple[str, ...]]]) -> Any:
    from sky_claw.local.tools.bodyslide_catalogo import CatalogoError

    def salidas_de_grupo(grupo: str) -> Any:
        if grupo not in autores_por_grupo:
            raise CatalogoError("GRUPO_INEXISTENTE", grupo)
        return SimpleNamespace(autores=autores_por_grupo[grupo])

    return SimpleNamespace(salidas_de_grupo=salidas_de_grupo)


def test_un_choque_solo_en_el_tri_se_atribuye_a_los_outfits_de_sus_mallas() -> None:
    # Arrange: CBBE con pesos (body_0/_1.nif) y UNP sin pesos (body.nif) escriben el mismo body.tri.
    catalogo = _catalogo_con(
        {
            "CBBE": {"meshes/a/body_0.nif": ("CBBE-0",), "meshes/a/body_1.nif": ("CBBE-0",)},
            "UNP": {"meshes/a/body.nif": ("UNP-0",)},
        }
    )
    # Act
    mensaje = bodyslide_service._detalle_del_conflicto("base", (("meshes/a/Body.tri", "UNP"),), catalogo, "CBBE")
    # Assert
    assert "CBBE [CBBE-0]" in mensaje and "UNP [UNP-0]" in mensaje
    assert "fuera del catálogo" not in mensaje


def test_un_grupo_presente_sin_atribucion_para_la_ruta_no_se_declara_fuera_del_catalogo() -> None:
    # Arrange: UNP está en el catálogo pero ninguna de sus mallas explica la ruta del choque.
    catalogo = _catalogo_con({"CBBE": {}, "UNP": {"meshes/b/otra.nif": ("UNP-0",)}})
    # Act
    mensaje = bodyslide_service._detalle_del_conflicto("base", (("meshes/a/x.nif", "UNP"),), catalogo, "CBBE")
    # Assert
    assert "fuera del catálogo" not in mensaje
    assert "UNP [sin atribución]" in mensaje


def test_el_detalle_del_conflicto_entra_en_el_presupuesto_del_router_con_estado_contrato() -> None:
    # Arrange: diez choques con rutas largas, outfits de nombre largo de los dos lados.
    import json

    from sky_claw.app.agent.router import MAX_TOOL_RESULT_CHARS

    rutas = [f"meshes/armor/{'a' * 60}{i}/body0.nif" for i in range(10)]
    autores = {r.lower(): (f"Outfit {'x' * 40} {i}",) for i, r in enumerate(rutas)}
    catalogo = _catalogo_con({"CBBE": autores, "UNP": autores})
    base = "el grupo 'CBBE' produce archivos de otro grupo: " + "; ".join(f"'{r}' ya es del grupo 'UNP'" for r in rutas)
    # Act
    mensaje = bodyslide_service._detalle_del_conflicto(base, tuple((r, "UNP") for r in rutas), catalogo, "CBBE")
    fallo = bodyslide_service._fallo(EstadoBodySlide.CONFLICT_BETWEEN_GROUPS, mensaje)
    serializado = json.dumps({**fallo.payload, "estado_contrato": fallo.estado.value}, ensure_ascii=False)
    # Assert: cabe con margen para el envoltorio de bodyslide_status, y el JSON queda entero.
    assert len(mensaje) <= bodyslide_service._MAXIMO_DETALLE_DE_CONFLICTO
    assert len(serializado) <= MAX_TOOL_RESULT_CHARS - 1000
    assert json.loads(serializado)["estado_contrato"] == "CONFLICT_BETWEEN_GROUPS"


@pytest.mark.usefixtures("barrera_alta")
async def test_el_servicio_entrega_el_detalle_del_conflicto_sin_otra_pasada_que_lo_agrande(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    """Review CodeRabbit #1101: el saneado NO es idempotente (NFKC reordena tras quitar un delimitador).

    Propiedad: *el texto que acota ``_detalle_del_conflicto`` es exactamente el que llega a ``_fallo``*.
    Una segunda pasada de ``sanitize_for_prompt`` en la llamada lo agrandaba (1395 → 2091 serializado).
    """
    import json

    from sky_claw.app.agent.router import MAX_TOOL_RESULT_CHARS

    # Arrange: el conflicto real, con un detalle hostil inyectado en la función verdadera.
    _conflicto(instancia, tmp_path)
    instancia.declarar_grupo("UNP", [MALLA])
    real = bodyslide_service._detalle_del_conflicto
    hostil = "Ǖ<|̛" * 2000

    def _con_detalle_hostil(_mensaje: str, choques: Any, catalogo: Any, grupo: str) -> str:
        return real(hostil, choques, catalogo, grupo)

    # Act
    with patch.object(bodyslide_service, "_detalle_del_conflicto", _con_detalle_hostil):
        resultado = await _ejecutar(_runner(tmp_path), lock_manager, snapshot_manager, instancia.destino())
    # Assert
    assert resultado.estado is EstadoBodySlide.CONFLICT_BETWEEN_GROUPS
    mensaje = resultado.payload["message"]
    assert len(json.dumps(mensaje)) - 2 <= bodyslide_service._MAXIMO_DETALLE_DE_CONFLICTO
    serializado = json.dumps({"estado_contrato": resultado.estado.value, **resultado.payload})
    assert len(serializado) <= MAX_TOOL_RESULT_CHARS - 1000


# ---------------------------------------------------------------------------
# PR 4a (D-H, D-I): el preset lo elige el operador y se resuelve en el servicio
# ---------------------------------------------------------------------------
#
# Brief ``docs/design/specs/2026-12-06-bodyslide-pr4-brief.md`` §3 y §4. Propiedad: *el preset
# efectivo es conocido solo si TODAS las superficies lo resuelven en el mismo lugar*. Por eso cada caso
# corre sobre las dos superficies: la llamada directa al servicio y la función que usa la tool del
# agente (``run_bodyslide_batch``). El camino legacy (barrera baja) no cambia.


async def _por_el_servicio(
    runner: Any,
    lock_manager: Any,
    snapshot_manager: Any,
    instancia: Instancia,
    preset: str | None,
    presets: Callable[[], dict[str, str]] | None,
) -> str:
    servicio = BodySlidePipelineService(
        runner=runner,
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        publicacion=instancia.destino(),
        presets=presets,
    )
    return (await servicio.ejecutar(group="CBBE", preset=preset, build_morphs=True)).estado.value


async def _por_la_tool_del_agente(
    runner: Any,
    lock_manager: Any,
    snapshot_manager: Any,
    instancia: Instancia,
    preset: str | None,
    presets: Callable[[], dict[str, str]] | None,
) -> str:
    import json

    from sky_claw.app.agent.tools.system_tools import run_bodyslide_batch

    respuesta = await run_bodyslide_batch(
        runner,
        "CBBE",
        "meshes",
        preset,
        True,
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        publicacion=instancia.destino(),
        presets=presets,
    )
    return str(json.loads(respuesta)["estado_contrato"])


_SUPERFICIES = pytest.mark.parametrize(
    "superficie", [_por_el_servicio, _por_la_tool_del_agente], ids=["servicio", "tool-del-agente"]
)


def _falla_al_leer() -> dict[str, str]:
    raise OSError("config.toml bloqueado por otro proceso")


@_SUPERFICIES
@pytest.mark.usefixtures("barrera_alta")
@pytest.mark.parametrize(
    ("preset", "presets"),
    [
        (None, _elegidos()),
        (None, _elegidos(UNP="Base UNP")),
        ("Base CBBE", _elegidos()),
        ("Otro", _elegidos(CBBE="Base CBBE")),
        (None, None),
        (None, _falla_al_leer),
    ],
    ids=[
        "sin-preset-ni-eleccion",
        "solo-otro-grupo-elegido",
        "explicito-sin-eleccion",
        "explicito-distinto-del-elegido",
        "sin-lector",
        "lector-que-falla",
    ],
)
async def test_sin_eleccion_del_operador_no_se_lanza(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    superficie: Any,
    preset: str | None,
    presets: Callable[[], dict[str, str]] | None,
) -> None:
    # Arrange
    antes = instancia.foto_del_mod()
    runner = _runner(tmp_path)
    # Act
    estado = await superficie(runner, lock_manager, snapshot_manager, instancia, preset, presets)
    # Assert: precondición fallida, sin spawn, sin staging y el mod intacto.
    assert estado == EstadoBodySlide.PRECONDITION_FAILED.value
    runner.run_batch.assert_not_awaited()
    assert instancia.corridas_en_staging() == []
    assert instancia.foto_del_mod() == antes


@_SUPERFICIES
@pytest.mark.usefixtures("barrera_alta")
@pytest.mark.parametrize("preset", [None, "Base CBBE"], ids=["omitido", "explicito-igual"])
async def test_el_preset_elegido_llega_a_p_certificado(
    tmp_path: pathlib.Path,
    instancia: Instancia,
    lock_manager: Any,
    snapshot_manager: Any,
    superficie: Any,
    preset: str | None,
) -> None:
    # Arrange
    runner = _runner(tmp_path)
    # Act
    estado = await superficie(
        runner, lock_manager, snapshot_manager, instancia, preset, _elegidos(CBBE="Base CBBE", UNP="Base UNP")
    )
    # Assert
    assert estado == EstadoBodySlide.PUBLISHED.value
    kwargs = runner.run_batch.await_args.kwargs
    assert kwargs["preset"] == "Base CBBE"
    assert kwargs["preset_verified"] is True


def test_la_resolucion_del_preset_vive_solo_en_el_servicio() -> None:
    """Censo por igualdad de quién llama a ``resolver_preset``: un segundo resolvedor rompe el ancla."""
    import ast

    raiz = pathlib.Path(__file__).resolve().parents[1]
    llamadores: set[str] = set()
    for archivo in sorted((raiz / "sky_claw").rglob("*.py")):
        for nodo in ast.walk(ast.parse(archivo.read_text(encoding="utf-8"))):
            if isinstance(nodo, ast.Call):
                func = nodo.func
                nombre = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
                if nombre == "resolver_preset":
                    llamadores.add(archivo.relative_to(raiz).as_posix())
    assert llamadores == {"sky_claw/local/tools/bodyslide_service.py"}


# ── 4c-1c (2/2): ganadores guardados por clave ───────────────────────────────────

_CLAVE_DE_MALLA = "meshes\\actors\\character\\body"


async def _ejecutar_con_ganadores(
    runner: Any, lock_manager: Any, snapshot_manager: Any, instancia: Instancia, ganadores: Callable[[], Any]
) -> ResultadoDelServicio:
    servicio = BodySlidePipelineService(
        runner=runner,
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        publicacion=instancia.destino(),
        presets=_elegidos(CBBE=preset_base("CBBE")),
        ganadores=ganadores,
    )
    return await servicio.ejecutar(group="CBBE", preset=None, build_morphs=True)


@pytest.mark.usefixtures("barrera_alta")
async def test_un_conflicto_con_ganador_guardado_lanza_con_el_plan_y_el_manifiesto_declarado(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Arrange: dos outfits escriben la misma clave y el operador eligió CBBE-1.
    instancia.declarar_grupo("CBBE", [MALLA, MALLA])
    runner = _runner(tmp_path)
    # Act
    await _ejecutar_con_ganadores(
        runner, lock_manager, snapshot_manager, instancia, lambda: {"CBBE": {_CLAVE_DE_MALLA: "CBBE-1"}}
    )
    # Assert: se lanzó con el plan y el manifiesto lleva el mismo ganador (D-N6).
    runner.run_batch.assert_awaited_once()
    kwargs = runner.run_batch.await_args.kwargs
    assert dict(kwargs["seleccion"].ganadores) == {_CLAVE_DE_MALLA: "CBBE-1"}
    assert kwargs["manifest"].ganadores == ((_CLAVE_DE_MALLA, "CBBE-1"),)


@pytest.mark.usefixtures("barrera_alta")
async def test_un_ganador_que_ya_no_escribe_la_clave_falla_sin_lanzar(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    instancia.declarar_grupo("CBBE", [MALLA, MALLA])
    antes = instancia.foto_del_mod()
    runner = _runner(tmp_path)
    resultado = await _ejecutar_con_ganadores(
        runner, lock_manager, snapshot_manager, instancia, lambda: {"CBBE": {_CLAVE_DE_MALLA: "Borrado"}}
    )
    assert resultado.estado is EstadoBodySlide.PRECONDITION_FAILED
    assert "GANADOR_INVALIDO" in resultado.message
    runner.run_batch.assert_not_awaited()
    assert instancia.foto_del_mod() == antes
    assert instancia.corridas_en_staging() == []


@pytest.mark.usefixtures("barrera_alta")
async def test_ganadores_ilegibles_fallan_cerrado_sin_lanzar(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    instancia.declarar_grupo("CBBE", [MALLA, MALLA])
    runner = _runner(tmp_path)

    def _roto() -> Any:
        raise ValueError("bodyslide_ganadores corrupto")

    resultado = await _ejecutar_con_ganadores(runner, lock_manager, snapshot_manager, instancia, _roto)
    assert resultado.estado is EstadoBodySlide.PRECONDITION_FAILED
    assert "ganadores" in resultado.message
    runner.run_batch.assert_not_awaited()


@pytest.mark.usefixtures("barrera_alta")
async def test_sin_conflictos_el_plan_no_siembra_seleccion(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    runner = _runner(tmp_path)
    await _ejecutar_con_ganadores(runner, lock_manager, snapshot_manager, instancia, lambda: {})
    kwargs = runner.run_batch.await_args.kwargs
    assert kwargs["seleccion"].output_choices == ()
    assert kwargs["manifest"].ganadores == ()


@pytest.mark.usefixtures("barrera_alta")
async def test_sin_ganador_el_mensaje_nombra_la_clave_a_elegir(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Brief 4c D-N4: el operador elige por clave, así que el mensaje enumera clave y outfits.
    instancia.declarar_grupo("CBBE", [MALLA, MALLA])
    runner = _runner(tmp_path)
    resultado = await _ejecutar_con_ganadores(runner, lock_manager, snapshot_manager, instancia, lambda: {})
    assert resultado.estado is EstadoBodySlide.CONFLICT_IN_GROUP
    assert f"'{_CLAVE_DE_MALLA}' la escriben CBBE-0, CBBE-1" in resultado.message
    runner.run_batch.assert_not_awaited()


@pytest.mark.usefixtures("barrera_alta")
async def test_ganador_invalido_nombra_la_clave_y_los_candidatos_actuales(
    tmp_path: pathlib.Path, instancia: Instancia, lock_manager: Any, snapshot_manager: Any
) -> None:
    # Brief 4c D-N4: GANADOR_INVALIDO nombra grupo, clave y candidatos actuales.
    instancia.declarar_grupo("CBBE", [MALLA, MALLA])
    runner = _runner(tmp_path)
    resultado = await _ejecutar_con_ganadores(
        runner, lock_manager, snapshot_manager, instancia, lambda: {"CBBE": {_CLAVE_DE_MALLA: "Borrado"}}
    )
    assert "GANADOR_INVALIDO" in resultado.message
    assert "'CBBE'" in resultado.message
    assert f"'{_CLAVE_DE_MALLA}' la escriben CBBE-0, CBBE-1" in resultado.message
