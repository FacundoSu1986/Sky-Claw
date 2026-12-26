"""BodySlide PR 4b1 — qué presets puede elegir el operador y cuál se le sugiere (D-J, D-J2, D-K).

Brief: ``docs/design/specs/2026-12-06-bodyslide-pr4-brief.md`` §3 y §4.

Propiedades del mecanismo:

- *La lista que ve el operador es la verificada* (D-J): un preset aparece solo si es único en el perfil,
  declara el grupo y su nombre pasa el contrato de ``-p`` del runner. Lo que no pasaría la corrida no se
  ofrece.
- *Una sugerencia nunca es una elección* (D-J2, D-K): la sugerencia sale de lecturas y nunca escribe.
  Solo marca un preset que ya está en la lista verificada; guardarlo sigue siendo una acción del
  operador por ``guardar_preset_de_grupo``.

Fuentes verificadas de las lecturas:

- ``SelectedPreset`` vive en ``<AppDir>/BodySlide.xml`` bajo ``<BodySlideConfig>`` (upstream v6.2.0,
  ``BodySlideAppBuild.cpp``: ``activePreset = BodySlideConfig["SelectedPreset"]``; auditoría de PR 1,
  ``docs/validation/2026-11-22_bodyslide-pr1-audit-corrections.md``; archivo real del rig C4,
  ``docs/validation/2026-11-29_bodyslide_c4/backup/presentes/BodySlide.xml``).
- OBody NG instala ``SKSE/Plugins/OBody.dll`` y AutoBody ``SKSE/Plugins/autoBodyAE.dll`` (validador de
  instalación de SynthEBD, ``SynthEBD/General_Aux/MiscValidation.cs``).
"""

from __future__ import annotations

import ast
import pathlib

import pytest

from sky_claw.local.tools import bodyslide_service
from sky_claw.local.tools.bodyslide_catalogo import construir_catalogo
from sky_claw.local.tools.bodyslide_service import BodySlidePipelineService
from sky_claw.local.tools.bodyslide_sugerencia import (
    PRESET_SIN_MORFOS,
    PRESETS_SIN_MORFOS,
    ModDeCuerpo,
    OrigenDeLaSugerencia,
    PresetsNoLegiblesError,
    detectar_mods_de_cuerpo,
    leer_preset_seleccionado,
    sugerir_preset,
)
from tests.test_bodyslide_servicio_publicacion import (
    Instancia,
    _declarar_presets,
    preset_base,
)

_RAIZ = pathlib.Path(__file__).resolve().parents[1]

_BODYSLIDE_XML_DEL_RIG = """﻿<BodySlideConfig>
    <BuildMorphs>false</BuildMorphs>
    <SelectedOutfit>CBBE Body</SelectedOutfit>
    <SelectedPreset>{valor}</SelectedPreset>
    <LastPresetFilter></LastPresetFilter>
</BodySlideConfig>"""


@pytest.fixture
def instancia(tmp_path: pathlib.Path) -> Instancia:
    return Instancia(tmp_path)


def _servicio(instancia: Instancia, *, exe: pathlib.Path | None = None, guardados: dict[str, str] | None = None):
    from types import SimpleNamespace

    runner = SimpleNamespace(config=SimpleNamespace(game_path=None, bodyslide_exe=exe or pathlib.Path("no-existe.exe")))
    return BodySlidePipelineService(
        runner=runner,
        lock_manager=None,
        snapshot_manager=None,
        publicacion=instancia.destino(),
        presets=None if guardados is None else (lambda: dict(guardados)),
    )


def _con_mod_activo(instancia: Instancia, nombre: str, archivos: dict[str, bytes]) -> None:
    for ruta, datos in archivos.items():
        destino = instancia.mods / nombre / ruta
        destino.parent.mkdir(parents=True, exist_ok=True)
        destino.write_bytes(datos)
    lineas = instancia.modlist.read_text(encoding="utf-8").splitlines()
    instancia.modlist.write_text("\n".join([f"+{nombre}", *lineas]) + "\n", encoding="utf-8")


def _exe_con_bodyslide_xml(tmp_path: pathlib.Path, contenido: str | bytes | None) -> pathlib.Path:
    carpeta = tmp_path / "BodySlide"
    carpeta.mkdir(parents=True, exist_ok=True)
    if contenido is not None:
        datos = contenido.encode("utf-8") if isinstance(contenido, str) else contenido
        (carpeta / "BodySlide.xml").write_bytes(datos)
    return carpeta / "BodySlide x64.exe"


# ---------------------------------------------------------------------------
# D-J: la lista verificada
# ---------------------------------------------------------------------------


def test_el_catalogo_lista_solo_los_presets_unicos_que_declaran_el_grupo(instancia: Instancia) -> None:
    # Arrange: uno válido, uno de otro grupo y uno repetido en dos archivos.
    _declarar_presets(
        instancia,
        '<Preset name="Curvas" set="CBBE-0"><Group name="CBBE"/></Preset>'
        '<Preset name="De UNP" set="CBBE-0"><Group name="UNP"/></Preset>'
        '<Preset name="Repetido" set="CBBE-0"><Group name="CBBE"/></Preset>',
    )
    _declarar_presets(instancia, '<Preset name="Repetido" set="CBBE-0"><Group name="CBBE"/></Preset>', "Otro.xml")
    from sky_claw.local.tools.bodyslide_service import _indexar_catalogo

    catalogo = construir_catalogo(_indexar_catalogo(instancia.destino()))
    # Act / Assert: orden estable, sin el de otro grupo ni el ambiguo.
    assert catalogo.presets_verificados("CBBE") == ("Base CBBE", "Curvas")


async def test_el_servicio_ofrece_solo_lo_que_el_runner_aceptaria_como_p(instancia: Instancia) -> None:
    """Un preset único pero con un nombre que ``-p`` rechaza (``Curvy (CBBE)``) no se ofrece."""
    _declarar_presets(
        instancia,
        '<Preset name="Curvas" set="CBBE-0"><Group name="CBBE"/></Preset>'
        '<Preset name="Curvy (CBBE)" set="CBBE-0"><Group name="CBBE"/></Preset>',
    )
    assert await _servicio(instancia).presets_verificados("CBBE") == (preset_base("CBBE"), "Curvas")


@pytest.mark.parametrize("grupo", ["", "../CBBE", "CBBE?x", "a" * 300])
async def test_un_grupo_que_el_runner_rechaza_no_se_lee(instancia: Instancia, grupo: str) -> None:
    with pytest.raises(PresetsNoLegiblesError):
        await _servicio(instancia).presets_verificados(grupo)


async def test_sin_destino_del_perfil_no_hay_lista(instancia: Instancia) -> None:
    servicio = BodySlidePipelineService(runner=None, lock_manager=None, snapshot_manager=None)
    with pytest.raises(PresetsNoLegiblesError):
        await servicio.presets_verificados("CBBE")


async def test_un_catalogo_ilegible_falla_cerrado_sin_inventar_una_lista(instancia: Instancia) -> None:
    _declarar_presets(instancia, "<Preset name=", "Roto.xml")
    with pytest.raises(PresetsNoLegiblesError) as error:
        await _servicio(instancia).presets_verificados("CBBE")
    assert "XML_INVALIDO" in str(error.value)


# ---------------------------------------------------------------------------
# D-J2: el último preset de BodySlide
# ---------------------------------------------------------------------------


def test_lee_el_selected_preset_con_la_forma_del_archivo_real(tmp_path: pathlib.Path) -> None:
    exe = _exe_con_bodyslide_xml(tmp_path, _BODYSLIDE_XML_DEL_RIG.format(valor="Curvas"))
    assert leer_preset_seleccionado(exe) == "Curvas"


_SIN_SELECTED_PRESET_INEQUIVOCO: list[tuple[str, str | bytes | None]] = [
    ("vacío como en el rig C4", _BODYSLIDE_XML_DEL_RIG.format(valor="")),
    # El valor se compara exacto: recortarlo convertiría « Curvas » en otro preset, «Curvas».
    ("con espacios alrededor", _BODYSLIDE_XML_DEL_RIG.format(valor=" Curvas ")),
    ("con salto de línea", _BODYSLIDE_XML_DEL_RIG.format(valor="Curvas\n")),
    ("solo espacios", _BODYSLIDE_XML_DEL_RIG.format(valor="   ")),
    ("archivo ausente", None),
    ("XML roto", "<BodySlideConfig><SelectedPreset>Curvas"),
    ("raíz ajena", "<Otra><SelectedPreset>Curvas</SelectedPreset></Otra>"),
    (
        "dos valores: ambiguo",
        "<BodySlideConfig><SelectedPreset>A</SelectedPreset><SelectedPreset>B</SelectedPreset></BodySlideConfig>",
    ),
    (
        "DTD con entidad",
        '<!DOCTYPE x [<!ENTITY e "Curvas">]><BodySlideConfig><SelectedPreset>&e;</SelectedPreset></BodySlideConfig>',
    ),
    ("demasiado grande", b"<BodySlideConfig>" + b" " * (5 * 1024 * 1024) + b"</BodySlideConfig>"),
]


@pytest.mark.parametrize(
    ("caso", "contenido"),
    _SIN_SELECTED_PRESET_INEQUIVOCO,
    # Id = el caso: con el contenido en el id, Windows rechaza ``PYTEST_CURRENT_TEST`` (> 32767 caracteres).
    ids=[caso for caso, _ in _SIN_SELECTED_PRESET_INEQUIVOCO],
)
def test_sin_un_selected_preset_inequivoco_no_hay_sugerencia(
    tmp_path: pathlib.Path, caso: str, contenido: str | bytes | None
) -> None:
    assert leer_preset_seleccionado(_exe_con_bodyslide_xml(tmp_path, contenido)) is None, caso


# ---------------------------------------------------------------------------
# D-K: OBody NG y AutoBody
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("archivos", "esperado"),
    [
        ({"SKSE/Plugins/OBody.dll": b"dll"}, {ModDeCuerpo.OBODY_NG}),
        # El nombre del archivo no distingue mayúsculas; la carpeta la resuelve el indexador compartido.
        ({"SKSE/Plugins/obody.DLL": b"dll"}, {ModDeCuerpo.OBODY_NG}),
        ({"SKSE/Plugins/autoBodyAE.dll": b"dll"}, {ModDeCuerpo.AUTOBODY}),
        ({"SKSE/Plugins/OBody.dll": b"a", "SKSE/Plugins/autoBodyAE.dll": b"b"}, set(ModDeCuerpo)),
        ({"SKSE/Plugins/OBody_presetDistributionConfig.json": b"{}"}, set()),
        ({"SKSE/Plugins/OtraCosa.dll": b"dll"}, set()),
    ],
)
async def test_detecta_los_mods_de_cuerpo_activos_en_el_perfil(
    instancia: Instancia, archivos: dict[str, bytes], esperado: set[ModDeCuerpo]
) -> None:
    _con_mod_activo(instancia, "Mod de cuerpo", archivos)
    assert await _servicio(instancia).mods_de_cuerpo() == frozenset(esperado)


async def test_un_mod_de_cuerpo_deshabilitado_no_cuenta(instancia: Instancia) -> None:
    _con_mod_activo(instancia, "OBody NG", {"SKSE/Plugins/OBody.dll": b"dll"})
    lineas = instancia.modlist.read_text(encoding="utf-8").replace("+OBody NG", "-OBody NG")
    instancia.modlist.write_text(lineas, encoding="utf-8")
    assert await _servicio(instancia).mods_de_cuerpo() == frozenset()


def test_la_deteccion_es_por_las_rutas_verificadas() -> None:
    from sky_claw.local.mo2.ganadores import GanadorDeRuta, GanadoresDelPerfil

    def _indice(*rutas: str) -> GanadoresDelPerfil:
        return GanadoresDelPerfil(
            {r.lower(): GanadorDeRuta(ruta_virtual=r, capa="m", archivo=pathlib.Path(r)) for r in rutas}
        )

    assert detectar_mods_de_cuerpo(_indice("SKSE/Plugins/OBody.dll")) == {ModDeCuerpo.OBODY_NG}
    assert detectar_mods_de_cuerpo(_indice("SKSE/Plugins/autoBodyAE.dll")) == {ModDeCuerpo.AUTOBODY}
    assert detectar_mods_de_cuerpo(_indice()) == frozenset()


# ---------------------------------------------------------------------------
# La sugerencia: tabla completa de prioridades
# ---------------------------------------------------------------------------

_VERIFICADOS = ("Curvas", PRESET_SIN_MORFOS, "Delgada")
_CON_OBODY = frozenset({ModDeCuerpo.OBODY_NG})
_HIMBO_EN_CERO = "HIMBO Zero for OBody"
_VERIFICADOS_HIMBO = (_HIMBO_EN_CERO, "Delgada")

#: (guardado, seleccionado, mods de cuerpo, verificados) -> (preset marcado, origen). Congelada por igualdad.
_TABLA = {
    ("Curvas", "Delgada", _CON_OBODY, _VERIFICADOS): ("Curvas", OrigenDeLaSugerencia.GUARDADO),
    ("Ya no está", "Delgada", _CON_OBODY, _VERIFICADOS): (PRESET_SIN_MORFOS, OrigenDeLaSugerencia.MOD_DE_CUERPO),
    ("Ya no está", "Delgada", frozenset(), _VERIFICADOS): ("Delgada", OrigenDeLaSugerencia.ULTIMO_DE_BODYSLIDE),
    (None, "Delgada", _CON_OBODY, _VERIFICADOS): (PRESET_SIN_MORFOS, OrigenDeLaSugerencia.MOD_DE_CUERPO),
    (None, "Delgada", _CON_OBODY, ("Curvas", "Delgada")): ("Delgada", OrigenDeLaSugerencia.ULTIMO_DE_BODYSLIDE),
    (None, "Delgada", frozenset(), _VERIFICADOS): ("Delgada", OrigenDeLaSugerencia.ULTIMO_DE_BODYSLIDE),
    (None, "No verificado", frozenset(), _VERIFICADOS): (None, OrigenDeLaSugerencia.NINGUNO),
    (None, None, frozenset(), _VERIFICADOS): (None, OrigenDeLaSugerencia.NINGUNO),
    (None, None, _CON_OBODY, ()): (None, OrigenDeLaSugerencia.NINGUNO),
    # D-K con HIMBO: su preset en cero también cuenta, sin mirar el nombre del grupo.
    (None, "Delgada", _CON_OBODY, _VERIFICADOS_HIMBO): (_HIMBO_EN_CERO, OrigenDeLaSugerencia.MOD_DE_CUERPO),
    ("Delgada", None, _CON_OBODY, _VERIFICADOS_HIMBO): ("Delgada", OrigenDeLaSugerencia.GUARDADO),
    (None, "Delgada", frozenset(), _VERIFICADOS_HIMBO): ("Delgada", OrigenDeLaSugerencia.ULTIMO_DE_BODYSLIDE),
}


def test_los_presets_en_cero_reconocidos_estan_congelados() -> None:
    # El nombre de HIMBO sale de la guía de OBody NG (NO_VERIFICADO acá: Nexus bloqueado). Reconocer el
    # nombre no prueba que los morfos estén en cero: por eso es solo una sugerencia que el operador confirma.
    assert PRESETS_SIN_MORFOS == (PRESET_SIN_MORFOS, _HIMBO_EN_CERO)


@pytest.mark.parametrize(("entrada", "esperado"), list(_TABLA.items()))
def test_la_sugerencia_sigue_la_tabla_de_prioridades(
    entrada: tuple[str | None, str | None, frozenset[ModDeCuerpo], tuple[str, ...]],
    esperado: tuple[str | None, OrigenDeLaSugerencia],
) -> None:
    guardado, seleccionado, mods, verificados = entrada
    sugerencia = sugerir_preset(
        verificados=verificados, guardado=guardado, seleccionado=seleccionado, mods_de_cuerpo=mods
    )
    assert (sugerencia.preset, sugerencia.origen) == esperado


def test_la_tabla_cubre_todos_los_origenes() -> None:
    assert {origen for _, origen in _TABLA.values()} == set(OrigenDeLaSugerencia)


def test_la_sugerencia_solo_marca_un_preset_de_la_lista_verificada() -> None:
    for (guardado, seleccionado, mods, verificados), _ in _TABLA.items():
        sugerencia = sugerir_preset(
            verificados=verificados, guardado=guardado, seleccionado=seleccionado, mods_de_cuerpo=mods
        )
        assert sugerencia.preset is None or sugerencia.preset in verificados


# ---------------------------------------------------------------------------
# La elección completa, por el servicio
# ---------------------------------------------------------------------------


async def test_la_eleccion_junta_la_lista_el_guardado_y_la_sugerencia(
    instancia: Instancia, tmp_path: pathlib.Path
) -> None:
    _declarar_presets(instancia, '<Preset name="Curvas" set="CBBE-0"><Group name="CBBE"/></Preset>')
    exe = _exe_con_bodyslide_xml(tmp_path, _BODYSLIDE_XML_DEL_RIG.format(valor="Curvas"))
    eleccion = await _servicio(instancia, exe=exe, guardados={}).eleccion_de_preset("CBBE")
    assert eleccion.verificados == (preset_base("CBBE"), "Curvas")
    assert eleccion.guardado is None
    assert (eleccion.sugerencia.preset, eleccion.sugerencia.origen) == (
        "Curvas",
        OrigenDeLaSugerencia.ULTIMO_DE_BODYSLIDE,
    )


async def test_la_eleccion_muestra_el_preset_guardado(instancia: Instancia, tmp_path: pathlib.Path) -> None:
    exe = _exe_con_bodyslide_xml(tmp_path, None)
    eleccion = await _servicio(instancia, exe=exe, guardados={"CBBE": preset_base("CBBE")}).eleccion_de_preset("CBBE")
    assert eleccion.guardado == preset_base("CBBE")
    assert eleccion.sugerencia.origen is OrigenDeLaSugerencia.GUARDADO


async def test_leer_la_eleccion_no_escribe_nada(instancia: Instancia, tmp_path: pathlib.Path) -> None:
    """Ni la config de Sky-Claw ni la de BodySlide ni el perfil cambian por mirar la elección."""
    _con_mod_activo(instancia, "OBody NG", {"SKSE/Plugins/OBody.dll": b"dll"})
    exe = _exe_con_bodyslide_xml(tmp_path, _BODYSLIDE_XML_DEL_RIG.format(valor="Curvas"))

    def _foto() -> dict[str, bytes]:
        return {str(p): p.read_bytes() for p in sorted(tmp_path.rglob("*")) if p.is_file()}

    antes = _foto()
    await _servicio(instancia, exe=exe, guardados={}).eleccion_de_preset("CBBE")
    assert _foto() == antes


def test_el_modulo_de_la_sugerencia_no_tiene_operaciones_de_escritura() -> None:
    """Ancla AST: la sugerencia es solo lectura por construcción, no por disciplina."""
    arbol = ast.parse((_RAIZ / "sky_claw/local/tools/bodyslide_sugerencia.py").read_text(encoding="utf-8"))
    escrituras = {
        "write_text",
        "write_bytes",
        "replace",
        "rename",
        "unlink",
        "mkdir",
        "rmdir",
        "touch",
        "guardar_preset_de_grupo",
        "guardar_preset_de_grupo_bloqueante",
        "escribir_campo",
        "guardar_config",
    }
    usadas = {n.attr for n in ast.walk(arbol) if isinstance(n, ast.Attribute)} | {
        n.id for n in ast.walk(arbol) if isinstance(n, ast.Name)
    }
    assert usadas & escrituras == set()
    abre = [n for n in ast.walk(arbol) if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "open"]
    assert abre == []


@pytest.mark.parametrize("barrera", [False, True], ids=["barrera_baja", "barrera_alta"])
async def test_la_barrera_no_cambia_las_lecturas(
    instancia: Instancia, monkeypatch: pytest.MonkeyPatch, barrera: bool
) -> None:
    """La elección se puede leer (y guardar) también con la construcción apagada."""
    monkeypatch.setattr(bodyslide_service, "_CONTENCION_BODYSLIDE_VERIFICADA", barrera)
    eleccion = await _servicio(instancia, guardados={"CBBE": preset_base("CBBE")}).eleccion_de_preset("CBBE")
    assert eleccion.verificados == (preset_base("CBBE"),)
    assert eleccion.guardado == preset_base("CBBE")
