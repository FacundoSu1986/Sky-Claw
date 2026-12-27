"""NP-UA-1: el veredicto de un lote se decide por ``veredicto``, nunca por ``estado``.

Qué se verifica y con qué:

- **El caso que el código de salida del generador no ve.** Ocho texturas con
  ``estado: ESCRITA``, ``efecto: PUBLICADA`` y ``veredicto: REVIEW`` son exactamente la forma
  del informe real del rig (issue #792). El contador del generador dice ``EN_REVISION = 0``;
  este módulo dice ``REVIEW`` y devuelve un código distinto de 0. El test afirma **las dos
  cosas a la vez** para que quede escrito que no se contradicen: son dos preguntas distintas.
- **``conteos`` no es fuente de verdad.** Se recalcula desde ``archivos`` y una divergencia es
  ``INCONSISTENTE``, no un ``PASS``.
- **La precedencia está enumerada.** Inconsistente gana sobre fallo, y fallo sobre revisión,
  porque un informe que se contradice no certifica ni siquiera el fallo.
- **Cada motivo pertenece a exactamente un grupo.** Un motivo nuevo rompe la enumeración
  hasta que se decida si es de inconsistencia, de falla o de revisión.
- **Los códigos de salida son distintos y sólo ``PASS`` es 0.**
- **Un informe que no dice que su corrida terminó no certifica nada.** Sin ``corrida`` es ``INCONSISTENTE``;
  ``EN_CURSO`` (la marca que el generador deja al empezar) es ``FAIL``.
- **Lo que el perfil de MO2 avisó llega al veredicto.** Un lote con todo escrito cuya salida el juego no va a usar, o que
  reemplaza el parallax de otro mod, no es ``PASS``; y uno que no miró ningún perfil tampoco: no sabe si eso pasa.

Límite declarado: este módulo no abre archivos. Que el artefacto exista y tenga relieve lo
verifica ``test_parallax_unattended_auditor.py``.
"""

from __future__ import annotations

import ast
import inspect

import pytest

from sky_claw.local.native_parallax import diagnostico_perfil
from sky_claw.local.native_parallax.cli import EstadoDeLaCorrida
from sky_claw.local.native_parallax.gates import Veredicto as VeredictoDelGenerador
from sky_claw.local.native_parallax.integrate import FiltroDeIntegracion
from sky_claw.local.native_parallax.lote import (
    VERSION_DEL_LOTE,
    EstadoDeArchivo,
    InformeDelLote,
    ParametrosDelLote,
    ResultadoDeArchivo,
    ResultadoDeRuta,
)
from sky_claw.local.native_parallax.output_writer import EfectoDeSalida
from sky_claw.local.parallax_unattended.veredicto import (
    AVISOS_DEL_PERFIL_CONOCIDOS,
    CODIGOS_DE_SALIDA,
    EFECTOS_CONOCIDOS,
    EFECTOS_FALLIDOS,
    EFECTOS_QUE_DEJAN_ARCHIVO,
    ESTADOS_CONOCIDOS,
    ESTADOS_DE_CORRIDA_CONOCIDOS,
    MOTIVOS_DE_FALLA,
    MOTIVOS_DE_INCONSISTENCIA,
    MOTIVOS_DE_REVISION,
    VEREDICTOS_CONOCIDOS,
    VERSIONES_DEL_LOTE_CONOCIDAS,
    CorridaDelInforme,
    MotivoDelLote,
    VeredictoDelLote,
    codigo_de_salida,
    dictar,
)

_HUELLA = "dcfdec10244e02cf5037fba089c55fb7e1326b1c8181742d77d15fa5cb5eef06"
_ENCODER = {"texconv_version": "may2026", "texconv_sha256": _HUELLA}
_CORRIDA = {
    "id": "c" * 32,
    "estado": "TERMINADA",
    "inicio": "2026-12-22T10:00:00+00:00",
    "fin": "2026-12-22T10:30:00+00:00",
}
_CORRIDA_EN_CURSO = {**_CORRIDA, "estado": "EN_CURSO", "fin": None}
_PERFIL = {"nombre": "Default", "mod": "Texturas", "avisos": []}


def _archivo(
    ruta: str = "textures/a_p.dds",
    *,
    estado: str = "ESCRITA",
    efecto: str | None = "PUBLICADA",
    veredicto: str | None = "AUTO_ACCEPT",
) -> dict[str, object]:
    return {
        "ruta_de_origen": "textures/a_n.dds",
        "ruta_de_salida": ruta,
        "estado": estado,
        "efecto": efecto,
        "veredicto": veredicto,
        "motivos": [],
        "sha256_salida": "b" * 64 if efecto in EFECTOS_QUE_DEJAN_ARCHIVO else None,
        "metricas": None,
        "detalle": "",
    }


def _conteos(archivos: list[dict[str, object]]) -> dict[str, int]:
    cuenta = {estado: 0 for estado in sorted(ESTADOS_CONOCIDOS)}
    for archivo in archivos:
        cuenta[str(archivo["estado"])] += 1
    return cuenta


def _informe(
    archivos: list[dict[str, object]],
    *,
    otras_rutas: list[dict[str, object]] | None = None,
    conteos: dict[str, int] | None = None,
    encoder: dict[str, str] | None = _ENCODER,
    omitidas: list[str] | None = None,
    interrupcion: str | None = None,
    corrida: object = _CORRIDA,
    perfil: object = _PERFIL,
) -> dict[str, object]:
    return {
        "version_del_lote": "np-a0a.v1",
        "parametros": {},
        "encoder": encoder,
        "conteos": _conteos(archivos) if conteos is None else conteos,
        "archivos": archivos,
        "otras_rutas": [] if otras_rutas is None else otras_rutas,
        "omitidas_al_enumerar": [] if omitidas is None else omitidas,
        "interrupcion": interrupcion,
        "corrida": corrida,
        "perfil": perfil,
    }


# ---------------------------------------------------------------------------
# El defecto que este módulo existe para cerrar
# ---------------------------------------------------------------------------


def test_ocho_texturas_en_revision_escritas_no_son_pass() -> None:
    """La forma exacta del informe real: todo escrito, todo en revisión, contador en cero."""

    archivos = [_archivo(f"textures/t{i}_p.dds", veredicto="REVIEW") for i in range(8)]
    decision = dictar(_informe(archivos))

    assert decision.veredicto is VeredictoDelLote.REVIEW
    assert decision.conteos["EN_REVISION"] == 0, "el contador del generador cuenta estado, no veredicto"
    assert decision.conteos["ESCRITA"] == 8
    assert len(decision.rutas) == 8
    assert codigo_de_salida(decision) != 0


def test_una_sola_en_revision_alcanza_para_no_ser_pass() -> None:
    archivos = [_archivo("textures/a_p.dds"), _archivo("textures/b_p.dds", veredicto="REVIEW")]
    decision = dictar(_informe(archivos))

    assert decision.veredicto is VeredictoDelLote.REVIEW
    assert decision.rutas == ("textures/b_p.dds",)


def test_ningun_informe_filtrado_puede_pasar_con_una_autoaceptacion_contradictoria() -> None:
    # Contrato del JSON. Las recetas cubren también futuros filtros de la CLI.
    assert {f.value for f in FiltroDeIntegracion} == {"ninguno", "coherencia"}
    for nombre in ("ninguno", "coherencia"):
        for veredicto in sorted(VEREDICTOS_CONOCIDOS):
            informe = _informe([_archivo("textures/a_p.dds", veredicto=veredicto)])
            informe["parametros"] = {"filtro": nombre}
            decision = dictar(informe)
            if veredicto == "REVIEW":
                assert decision.veredicto is VeredictoDelLote.REVIEW
            elif nombre == "coherencia":
                assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
                assert codigo_de_salida(decision) == 2
            else:
                assert decision.veredicto is VeredictoDelLote.PASS


@pytest.mark.parametrize("parametros", [None, [], {"filtro": None}, {"filtro": []}, {"filtro": "otro"}])
def test_parametros_de_filtro_invalidos_no_se_interpretan_como_algoritmo_anterior(parametros: object) -> None:
    informe = _informe([_archivo("textures/a_p.dds")])
    informe["parametros"] = parametros
    assert dictar(informe).veredicto is VeredictoDelLote.INCONSISTENTE


def test_lote_limpio_es_pass() -> None:
    decision = dictar(_informe([_archivo("textures/a_p.dds"), _archivo("textures/b_p.dds")]))

    assert decision.veredicto is VeredictoDelLote.PASS
    assert decision.motivos == ()
    assert codigo_de_salida(decision) == 0


# ---------------------------------------------------------------------------
# conteos no es fuente de verdad
# ---------------------------------------------------------------------------


def test_conteos_que_no_cuadran_son_inconsistentes() -> None:
    archivos = [_archivo("textures/a_p.dds")]
    mentira = {"EN_REVISION": 0, "ESCRITA": 7, "NO_ESCRITA": 0, "NO_PROCESADA": 0, "SIN_CONFIRMAR": 0}
    decision = dictar(_informe(archivos, conteos=mentira))

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert MotivoDelLote.CONTEO_DIVERGENTE in decision.motivos
    assert decision.conteos["ESCRITA"] == 1, "los conteos devueltos son los recalculados"


def test_un_estado_nuevo_en_el_informe_rompe_el_conteo() -> None:
    archivos = [_archivo("textures/a_p.dds")]
    con_estado_extra = {
        "EN_REVISION": 0,
        "ESCRITA": 1,
        "NO_ESCRITA": 0,
        "NO_PROCESADA": 0,
        "SIN_CONFIRMAR": 0,
        "ARCHIVADA": 3,
    }
    decision = dictar(_informe(archivos, conteos=con_estado_extra))

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert MotivoDelLote.CONTEO_DIVERGENTE in decision.motivos


# ---------------------------------------------------------------------------
# Precedencia
# ---------------------------------------------------------------------------


def test_inconsistente_gana_sobre_falla() -> None:
    """Si el informe se contradice, ni siquiera el fallo es certificable."""

    archivos = [_archivo("textures/a_p.dds", estado="NO_ESCRITA", efecto=None, veredicto=None)]
    mentira = {"EN_REVISION": 0, "ESCRITA": 0, "NO_ESCRITA": 0, "NO_PROCESADA": 0, "SIN_CONFIRMAR": 0}
    decision = dictar(_informe(archivos, conteos=mentira))

    assert MotivoDelLote.ARCHIVO_NO_ESCRITO in decision.motivos
    assert MotivoDelLote.CONTEO_DIVERGENTE in decision.motivos
    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE


def test_falla_gana_sobre_revision() -> None:
    archivos = [
        _archivo("textures/a_p.dds", veredicto="REVIEW"),
        _archivo("textures/b_p.dds", estado="NO_ESCRITA", efecto=None, veredicto=None),
    ]
    decision = dictar(_informe(archivos))

    assert decision.veredicto is VeredictoDelLote.FAIL
    assert decision.rutas == ("textures/a_p.dds", "textures/b_p.dds")


# ---------------------------------------------------------------------------
# Trabajo perdido
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("estado", ["NO_PROCESADA", "NO_ESCRITA"])
def test_un_archivo_perdido_es_falla(estado: str) -> None:
    archivos = [_archivo("textures/a_p.dds", estado=estado, efecto=None, veredicto=None)]
    decision = dictar(_informe(archivos))

    assert decision.veredicto is VeredictoDelLote.FAIL
    assert decision.motivos


def test_lote_vacio_es_falla() -> None:
    decision = dictar(_informe([]))

    assert decision.veredicto is VeredictoDelLote.FAIL
    assert MotivoDelLote.LOTE_VACIO in decision.motivos


# ---------------------------------------------------------------------------
# Codificador no registrado
# ---------------------------------------------------------------------------


def test_artefacto_publicado_sin_registro_del_codificador_es_inconsistente() -> None:
    decision = dictar(_informe([_archivo("textures/a_p.dds")], encoder=None))

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert MotivoDelLote.ENCODER_NO_REGISTRADO in decision.motivos


@pytest.mark.parametrize("ausencia", ["sin_clave", "nulo"])
def test_sin_censo_de_otras_rutas_no_se_certifica_la_corrida(ausencia: str) -> None:
    informe = _informe([_archivo()])
    if ausencia == "nulo":
        informe["otras_rutas"] = None
    else:
        del informe["otras_rutas"]
    assert dictar(informe).veredicto is VeredictoDelLote.INCONSISTENTE


@pytest.mark.parametrize("motivos", [["SIN_UMBRALES"], ["SIN_CONTENIDO"], "", {}, [None], None])
def test_autoaceptar_con_motivos_de_revision_o_un_censo_invalido_es_inconsistente(motivos: object) -> None:
    archivo = {**_archivo(), "motivos": motivos}
    assert dictar(_informe([archivo])).veredicto is VeredictoDelLote.INCONSISTENTE


def test_sin_artefacto_el_codificador_no_hace_falta() -> None:
    """Nada se escribió: no hay artefacto que atribuir a un binario."""

    archivos = [_archivo("textures/a_p.dds", estado="EN_REVISION", efecto=None, veredicto="REVIEW")]
    decision = dictar(_informe(archivos, encoder=None))

    assert decision.veredicto is VeredictoDelLote.REVIEW
    assert MotivoDelLote.ENCODER_NO_REGISTRADO not in decision.motivos


def test_encoder_ausente_con_otras_rutas_omitida_marca_inconsistente() -> None:
    """Si no hay archivos nuevos pero otras_rutas declara un artefacto omitido por caché, el encoder se exige."""

    archivos = [_archivo("textures/a_p.dds", estado="EN_REVISION", efecto=None, veredicto="REVIEW")]
    otras_rutas = [{"ruta": "textures/previa_p.dds", "efecto": "OMITIDA", "detalle": "caché"}]
    decision = dictar(_informe(archivos, otras_rutas=otras_rutas, encoder=None))

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert MotivoDelLote.ENCODER_NO_REGISTRADO in decision.motivos


def test_en_revision_con_veredicto_auto_accept_es_incoherente() -> None:
    """El estado dice que el gate la retuvo y el veredicto dice que se auto-aceptó: una de las dos miente."""

    archivos = [_archivo("textures/a_p.dds", estado="EN_REVISION", efecto=None, veredicto="AUTO_ACCEPT")]
    decision = dictar(_informe(archivos))

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert MotivoDelLote.VEREDICTO_INCOHERENTE in decision.motivos


def test_veredicto_pass_en_archivo_se_rechaza_como_forma_invalida() -> None:
    """El generador emite ``AUTO_ACCEPT``, nunca ``PASS``, en ``archivos[i].veredicto``."""

    archivos = [_archivo("textures/a_p.dds", veredicto="PASS")]
    decision = dictar(_informe(archivos))

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert decision.motivos == (MotivoDelLote.FORMA_INVALIDA,)


# ---------------------------------------------------------------------------
# Forma y versión del contrato
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("version", [None, "", 123, "unknown-v99"])
def test_version_del_lote_ausente_o_desconocida_es_forma_invalida(version: object) -> None:
    informe = _informe([_archivo("textures/a_p.dds")])
    if version is None:
        del informe["version_del_lote"]
    else:
        informe["version_del_lote"] = version

    decision = dictar(informe)

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert decision.motivos == (MotivoDelLote.FORMA_INVALIDA,)


@pytest.mark.parametrize("no_mapeo", [None, [], "texto", 42])
def test_informe_que_no_es_mapping_no_lanza_y_es_forma_invalida(no_mapeo: object) -> None:
    decision = dictar(no_mapeo)  # type: ignore[arg-type]

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert decision.motivos == (MotivoDelLote.FORMA_INVALIDA,)


def test_archivo_escrito_sin_veredicto_es_inconsistente() -> None:
    decision = dictar(_informe([_archivo("textures/a_p.dds", veredicto=None)]))

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert MotivoDelLote.ARCHIVO_SIN_VEREDICTO in decision.motivos


def test_estado_escrito_con_efecto_que_no_deja_archivo_es_inconsistente() -> None:
    """``ESCRITA`` + ``RETIRADA`` se contradicen: o está, o se retiró."""

    decision = dictar(_informe([_archivo("textures/a_p.dds", efecto="RETIRADA")]))

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert MotivoDelLote.FORMA_INVALIDA in decision.motivos


@pytest.mark.parametrize(
    ("estado", "efecto", "veredicto"),
    [
        ("EN_REVISION", "PUBLICADA", "REVIEW"),
        ("EN_REVISION", "RETIRADA", "REVIEW"),
        ("NO_PROCESADA", "PUBLICADA", None),
        ("NO_PROCESADA", "FALLIDA", None),
        ("NO_ESCRITA", "PUBLICADA", "AUTO_ACCEPT"),
        ("NO_ESCRITA", "REEMPLAZADA", "AUTO_ACCEPT"),
        ("NO_ESCRITA", "OMITIDA", "AUTO_ACCEPT"),
        ("ESCRITA", "INVENTADO", "AUTO_ACCEPT"),
    ],
)
def test_par_estado_efecto_contradictorio_o_desconocido_es_inconsistente(
    estado: str, efecto: str, veredicto: str | None
) -> None:
    decision = dictar(_informe([_archivo("textures/a_p.dds", estado=estado, efecto=efecto, veredicto=veredicto)]))

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert MotivoDelLote.FORMA_INVALIDA in decision.motivos


def test_rutas_de_salida_duplicadas_sin_distinguir_mayusculas_son_forma_invalida() -> None:
    archivos = [_archivo("textures/Stone_p.dds"), _archivo("textures/stone_p.dds")]
    decision = dictar(_informe(archivos))

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert decision.motivos == (MotivoDelLote.FORMA_INVALIDA,)


@pytest.mark.parametrize(
    "encoder_invalido",
    [
        {"texconv_version": "may2026", "texconv_sha256": "d" * 63},
        {"texconv_version": "may2026", "texconv_sha256": "d" * 65},
        {"texconv_version": "may2026", "texconv_sha256": "D" * 64},
        {"texconv_version": "may2026", "texconv_sha256": "z" * 64},
        {"texconv_version": "may2026", "texconv_sha256": ("d" * 64) + "\n"},
        {"texconv_version": "", "texconv_sha256": _HUELLA},
        {"texconv_version": "   ", "texconv_sha256": _HUELLA},
        {"texconv_sha256": _HUELLA},
    ],
)
def test_encoder_con_huella_o_version_invalida_no_cuenta_como_registrado(encoder_invalido: dict[str, str]) -> None:
    decision = dictar(_informe([_archivo("textures/a_p.dds")], encoder=encoder_invalido))

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert MotivoDelLote.ENCODER_NO_REGISTRADO in decision.motivos


@pytest.mark.parametrize("efecto_fallido", ["CONFLICTO", "FALLIDA"])
def test_otras_rutas_con_conflicto_o_fallida_degradan_a_fail(efecto_fallido: str) -> None:
    informe = _informe([_archivo("textures/a_p.dds")])
    informe["otras_rutas"] = [{"ruta": "textures/vieja_p.dds", "efecto": efecto_fallido, "detalle": "fallo"}]

    decision = dictar(informe)

    assert decision.veredicto is VeredictoDelLote.FAIL
    assert MotivoDelLote.ARCHIVO_NO_ESCRITO in decision.motivos
    assert "textures/vieja_p.dds" in decision.rutas


@pytest.mark.parametrize(
    "otras_invalidas",
    [
        "no-es-lista",
        ["no-es-objeto"],
        [{"ruta": "textures/A_p.dds", "efecto": "OMITIDA"}],
        [{"ruta": "textures/vieja_p.dds", "efecto": "PUBLICADA"}],
        [{"ruta": "textures/vieja_p.dds", "efecto": "DESCONOCIDO"}],
    ],
)
def test_otras_rutas_con_forma_o_colision_invalida_es_inconsistente(otras_invalidas: object) -> None:
    informe = _informe([_archivo("textures/a_p.dds")])
    informe["otras_rutas"] = otras_invalidas

    decision = dictar(informe)

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert decision.motivos == (MotivoDelLote.FORMA_INVALIDA,)


@pytest.mark.parametrize(
    "amplitud_invalida",
    [
        "no-es-objeto",
        {"desviacion": None},
        {"desviacion": True},
        {"desviacion": -0.01},
        {"desviacion": 1.01},
        {"desviacion": float("nan")},
    ],
)
def test_amplitud_con_desviacion_invalida_es_forma_invalida(amplitud_invalida: object) -> None:
    entrada = _archivo("textures/a_p.dds")
    entrada["amplitud"] = amplitud_invalida

    decision = dictar(_informe([entrada]))

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert decision.motivos == (MotivoDelLote.FORMA_INVALIDA,)


def test_estado_desconocido_es_forma_invalida() -> None:
    """El vocabulario de estados es cerrado: uno nuevo se rechaza antes de mirar los conteos."""

    decision = dictar(_informe([_archivo("textures/a_p.dds", estado="ARCHIVADA")], conteos={}))

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert decision.motivos == (MotivoDelLote.FORMA_INVALIDA,)


def test_informe_sin_archivos_es_forma_invalida() -> None:
    decision = dictar({"conteos": {}, "encoder": None})

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert MotivoDelLote.FORMA_INVALIDA in decision.motivos


# ---------------------------------------------------------------------------
# Anclas enumerativas
# ---------------------------------------------------------------------------


def test_todo_motivo_pertenece_a_exactamente_un_grupo() -> None:
    """Un motivo nuevo sin grupo deja el veredicto sin precedencia definida."""

    for motivo in MotivoDelLote:
        grupos = sum(
            1 for grupo in (MOTIVOS_DE_INCONSISTENCIA, MOTIVOS_DE_FALLA, MOTIVOS_DE_REVISION) if motivo in grupo
        )
        assert grupos == 1, f"{motivo} está en {grupos} grupos"


def test_la_version_y_la_huella_admitidas_coinciden_con_el_pin_del_productor() -> None:
    from sky_claw.local.native_parallax.export import TEXCONV_PIN_VIGENTE
    from sky_claw.local.parallax_unattended import veredicto

    assert TEXCONV_PIN_VIGENTE is not None
    assert (TEXCONV_PIN_VIGENTE.version, TEXCONV_PIN_VIGENTE.sha256) == veredicto._ENCODER_VERIFICADO


def test_los_estados_conocidos_son_los_cinco_del_generador() -> None:
    assert {"ESCRITA", "EN_REVISION", "NO_PROCESADA", "NO_ESCRITA", "SIN_CONFIRMAR"} == ESTADOS_CONOCIDOS
    assert {e.name for e in EstadoDeArchivo} == ESTADOS_CONOCIDOS


def test_los_veredictos_conocidos_son_los_del_generador() -> None:
    """Ancla contra drift: el paquete no importa ``native_parallax``, pero el test congela que coincidan."""

    assert {"AUTO_ACCEPT", "REVIEW"} == VEREDICTOS_CONOCIDOS
    assert {v.name for v in VeredictoDelGenerador} == VEREDICTOS_CONOCIDOS


def test_las_versiones_y_efectos_conocidos_coinciden_con_el_generador() -> None:
    assert {"np-a0a.v1"} == VERSIONES_DEL_LOTE_CONOCIDAS
    assert VERSION_DEL_LOTE in VERSIONES_DEL_LOTE_CONOCIDAS
    assert {e.name for e in EfectoDeSalida} == EFECTOS_CONOCIDOS
    assert {"PUBLICADA", "REEMPLAZADA", "OMITIDA"} == EFECTOS_QUE_DEJAN_ARCHIVO
    assert {"CONFLICTO", "FALLIDA"} == EFECTOS_FALLIDOS
    assert {"RETIRADA", "PRESERVADA", "SOLTADA"} == (EFECTOS_CONOCIDOS - EFECTOS_QUE_DEJAN_ARCHIVO - EFECTOS_FALLIDOS)


@pytest.mark.parametrize("veredicto", list(VeredictoDelLote))
def test_solo_pass_devuelve_cero(veredicto: VeredictoDelLote) -> None:
    if veredicto is VeredictoDelLote.PASS:
        assert CODIGOS_DE_SALIDA[veredicto] == 0
    else:
        assert CODIGOS_DE_SALIDA[veredicto] != 0


def test_no_hay_dos_veredictos_con_el_mismo_codigo() -> None:
    codigos = list(CODIGOS_DE_SALIDA.values())

    assert len(codigos) == len(set(codigos))
    assert codigos.count(0) == 1


def test_los_motivos_no_se_repiten() -> None:
    archivos = [_archivo(f"textures/t{i}_p.dds", veredicto="REVIEW") for i in range(5)]
    decision = dictar(_informe(archivos))

    assert len(decision.motivos) == len(set(decision.motivos))


# ---------------------------------------------------------------------------
# Censo de lo omitido al enumerar: un lote que dejó texturas afuera no es PASS
# ---------------------------------------------------------------------------


def _archivo_escrito_ok() -> dict[str, object]:
    return _archivo()


def test_un_lote_con_texturas_omitidas_al_enumerar_es_review_y_no_pass() -> None:
    """Sin el censo, 1 textura procesada de 12 daba el mismo PASS que el lote completo."""

    decision = dictar(_informe([_archivo_escrito_ok()], omitidas=["textures/b_n.dds: no se pudo inspeccionar"]))

    assert decision.veredicto is VeredictoDelLote.REVIEW
    assert MotivoDelLote.RUTAS_OMITIDAS in decision.motivos
    assert MotivoDelLote.RUTAS_OMITIDAS in MOTIVOS_DE_REVISION


def test_un_informe_sin_censo_de_omitidas_es_inconsistente() -> None:
    """Un informe del contrato viejo (sin el campo) no puede probar que no se omitió nada: falla cerrado."""

    informe = _informe([_archivo_escrito_ok()])
    del informe["omitidas_al_enumerar"]

    decision = dictar(informe)

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert MotivoDelLote.FORMA_INVALIDA in decision.motivos


@pytest.mark.parametrize("basura", [None, "x", 3, {"a": 1}, [1], [None], ["ok", 2]])
def test_un_censo_de_omitidas_con_forma_invalida_es_inconsistente(basura: object) -> None:
    informe = _informe([_archivo_escrito_ok()])
    informe["omitidas_al_enumerar"] = basura

    assert dictar(informe).veredicto is VeredictoDelLote.INCONSISTENTE


@pytest.mark.parametrize("efecto", list(EfectoDeSalida), ids=lambda e: e.name)
def test_el_generador_y_el_validador_juzgan_igual_cada_efecto_de_otras_rutas(efecto: EfectoDeSalida) -> None:
    """Paridad: ``InformeDelLote.completo`` (de donde sale el código de la CLI) y ``dictar`` no pueden discrepar.

    Antes, un retiro ``FALLIDA`` daba 0 en la CLI y ``FAIL`` acá. Se enumera la familia entera de efectos del escritor: un efecto
    nuevo rompe el test hasta que se decida de qué lado cae en los dos consumidores. ``PUBLICADA`` y ``REEMPLAZADA`` no son efectos
    de una ruta ajena a la entrada (``dictar`` los marca inconsistentes), y esa excepción queda congelada por igualdad literal.
    """

    efectos_que_no_aplican_a_otras_rutas = {EfectoDeSalida.PUBLICADA, EfectoDeSalida.REEMPLAZADA}
    archivo = ResultadoDeArchivo(
        "textures/a_n.dds",
        "textures/a_p.dds",
        EstadoDeArchivo.ESCRITA,
        EfectoDeSalida.PUBLICADA,
        VeredictoDelGenerador.AUTO_ACCEPT,
        (),
        None,
        "",
    )
    informe = InformeDelLote(
        ParametrosDelLote(),
        (archivo,),
        (ResultadoDeRuta("textures/vieja_p.dds", efecto, "d"),),
        ("may2026", _HUELLA),
    )

    decision = dictar({**informe.a_diccionario(), "omitidas_al_enumerar": [], "corrida": _CORRIDA, "perfil": _PERFIL})

    if efecto in efectos_que_no_aplican_a_otras_rutas:
        assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
        return
    assert informe.completo is (decision.veredicto in {VeredictoDelLote.PASS, VeredictoDelLote.REVIEW})


# ---------------------------------------------------------------------------
# #834 ítem 2: escritura interrumpida (SIN_CONFIRMAR e ``interrupcion``)
# ---------------------------------------------------------------------------

_INTERRUPCION = "LockLeaseLostError: lease perdida"


def test_una_textura_sin_confirmar_es_falla_y_no_pass() -> None:
    archivos = [
        _archivo("textures/a_p.dds"),
        _archivo("textures/b_p.dds", estado="SIN_CONFIRMAR", efecto=None, veredicto=None),
    ]

    decision = dictar(_informe(archivos, interrupcion=_INTERRUPCION))

    assert decision.veredicto is VeredictoDelLote.FAIL
    assert (
        MotivoDelLote.ARCHIVO_SIN_CONFIRMAR in decision.motivos and MotivoDelLote.LOTE_INTERRUMPIDO in decision.motivos
    )
    assert decision.rutas == ("textures/b_p.dds",)
    assert codigo_de_salida(decision) != 0


def test_una_interrupcion_sin_ninguna_textura_en_duda_tambien_es_falla() -> None:
    """Un lote que solo retiraba salidas anteriores no tiene textura propia que lo delate: la interrupción sola alcanza."""

    decision = dictar(_informe([_archivo("textures/a_p.dds")], interrupcion=_INTERRUPCION))

    assert decision.veredicto is VeredictoDelLote.FAIL
    assert decision.motivos == (MotivoDelLote.LOTE_INTERRUMPIDO,)


def test_sin_confirmar_sin_interrupcion_o_con_efecto_es_inconsistente() -> None:
    """Sin confirmar solo existe dentro de una interrupción declarada y no tiene efecto del escritor (no se sabe qué hizo)."""

    sin_interrupcion = [_archivo("textures/a_p.dds", estado="SIN_CONFIRMAR", efecto=None, veredicto=None)]
    con_efecto = [_archivo("textures/a_p.dds", estado="SIN_CONFIRMAR", efecto="PUBLICADA", veredicto=None)]

    assert dictar(_informe(sin_interrupcion)).veredicto is VeredictoDelLote.INCONSISTENTE
    assert dictar(_informe(con_efecto, interrupcion=_INTERRUPCION)).veredicto is VeredictoDelLote.INCONSISTENTE


def test_un_informe_sin_el_campo_interrupcion_es_inconsistente() -> None:
    """Como el censo de omitidas: sin la clave no se puede probar que la escritura no se cortó."""

    informe = _informe([_archivo_escrito_ok()])
    del informe["interrupcion"]

    decision = dictar(informe)

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert MotivoDelLote.FORMA_INVALIDA in decision.motivos


@pytest.mark.parametrize("basura", ["", 3, True, ["x"], {"a": 1}])
def test_una_interrupcion_con_forma_invalida_es_inconsistente(basura: object) -> None:
    informe = _informe([_archivo_escrito_ok()])
    informe["interrupcion"] = basura

    assert dictar(informe).veredicto is VeredictoDelLote.INCONSISTENTE


@pytest.mark.parametrize("estado", list(EstadoDeArchivo), ids=lambda e: e.name)
@pytest.mark.parametrize("interrumpido", [False, True], ids=["entero", "interrumpido"])
def test_el_generador_y_el_validador_juzgan_igual_cada_estado_y_la_interrupcion(
    estado: EstadoDeArchivo, interrumpido: bool
) -> None:
    """Paridad: ``completo`` (de donde sale el código de la CLI) y ``dictar`` no discrepan en ningún estado del vocabulario.

    Se enumera la familia ``EstadoDeArchivo`` completa por su cruce con la interrupción: un estado nuevo rompe el test hasta que se
    decida de qué lado cae en los dos consumidores (el mismo defecto que ya hubo con ``otras_rutas``, #832).
    """

    efecto = EfectoDeSalida.PUBLICADA if estado is EstadoDeArchivo.ESCRITA else None
    veredicto = (
        None
        if estado in {EstadoDeArchivo.NO_PROCESADA, EstadoDeArchivo.SIN_CONFIRMAR}
        else VeredictoDelGenerador.AUTO_ACCEPT
    )
    if estado is EstadoDeArchivo.EN_REVISION:
        veredicto = VeredictoDelGenerador.REVIEW
    archivo = ResultadoDeArchivo("textures/a_n.dds", "textures/a_p.dds", estado, efecto, veredicto, (), None, "")
    informe = InformeDelLote(
        ParametrosDelLote(),
        (archivo,),
        (),
        ("may2026", _HUELLA),
        interrupcion=_INTERRUPCION if interrumpido or estado is EstadoDeArchivo.SIN_CONFIRMAR else None,
    )

    decision = dictar({**informe.a_diccionario(), "omitidas_al_enumerar": [], "corrida": _CORRIDA, "perfil": _PERFIL})

    assert decision.veredicto is not VeredictoDelLote.INCONSISTENTE, decision.detalle or decision.motivos
    assert informe.completo is (decision.veredicto in {VeredictoDelLote.PASS, VeredictoDelLote.REVIEW})


# ---------------------------------------------------------------------------
# De qué corrida es el informe y si esa corrida terminó
# ---------------------------------------------------------------------------


def _marca_inicial() -> dict[str, object]:
    """Lo que el generador deja en disco al empezar: la forma completa del informe, sin ninguna textura todavía."""

    vacio = InformeDelLote(ParametrosDelLote(), (), (), None)
    return {**vacio.a_diccionario(), "omitidas_al_enumerar": [], "corrida": _CORRIDA_EN_CURSO, "perfil": _PERFIL}


def test_una_corrida_sin_terminar_es_falla_y_el_detalle_dice_que_paso_y_que_hacer() -> None:
    decision = dictar(_marca_inicial())

    assert decision.veredicto is VeredictoDelLote.FAIL
    # Sin ``LOTE_VACIO``: mandaría al operador a revisar una carpeta de entrada que está bien.
    assert decision.motivos == (MotivoDelLote.CORRIDA_SIN_TERMINAR,)
    assert MotivoDelLote.CORRIDA_SIN_TERMINAR in MOTIVOS_DE_FALLA
    assert "no terminó" in decision.detalle and "volvé a correr el lote" in decision.detalle
    assert codigo_de_salida(decision) == CODIGOS_DE_SALIDA[VeredictoDelLote.FAIL]


def test_una_corrida_sin_terminar_no_se_rescata_porque_sus_archivos_se_vean_bien() -> None:
    decision = dictar(_informe([_archivo("textures/a_p.dds")], corrida=_CORRIDA_EN_CURSO))

    assert decision.veredicto is VeredictoDelLote.FAIL
    assert decision.motivos == (MotivoDelLote.CORRIDA_SIN_TERMINAR,)


def test_una_corrida_terminada_sin_texturas_sigue_siendo_un_lote_vacio() -> None:
    assert dictar(_informe([])).motivos == (MotivoDelLote.LOTE_VACIO,)


def test_un_informe_sin_corrida_es_inconsistente_y_dice_como_se_arregla() -> None:
    """Como el censo de omitidas: un informe del contrato viejo no puede probar que su corrida terminó."""

    informe = _informe([_archivo_escrito_ok()])
    del informe["corrida"]

    decision = dictar(informe)

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert decision.motivos == (MotivoDelLote.FORMA_INVALIDA,)
    assert "falta 'corrida'" in decision.detalle and "volvé a correr el lote" in decision.detalle


@pytest.mark.parametrize("falta", sorted(_CORRIDA))
def test_a_la_corrida_no_le_puede_faltar_ningun_campo(falta: str) -> None:
    """``fin`` ausente no es ``fin: null``: lo primero es un informe mal formado, lo segundo una corrida sin terminar."""

    for base in (_CORRIDA, _CORRIDA_EN_CURSO):
        recortada = {clave: valor for clave, valor in base.items() if clave != falta}

        assert dictar(_informe([_archivo_escrito_ok()], corrida=recortada)).veredicto is VeredictoDelLote.INCONSISTENTE


@pytest.mark.parametrize(
    "corrida",
    [
        None,
        "x",
        3,
        [],
        {},
        {**_CORRIDA, "id": ""},
        {**_CORRIDA, "id": 7},
        {**_CORRIDA, "inicio": None},
        {**_CORRIDA, "fin": 3},
        {**_CORRIDA, "estado": "TERMINÓ"},
        {**_CORRIDA, "estado": None},
        {**_CORRIDA, "estado": ["TERMINADA"]},
        {**_CORRIDA, "fin": None},  # terminada sin fin
        {**_CORRIDA_EN_CURSO, "fin": _CORRIDA["fin"]},  # en curso y con fin
    ],
)
def test_una_corrida_con_forma_invalida_o_que_se_contradice_es_inconsistente(corrida: object) -> None:
    decision = dictar(_informe([_archivo_escrito_ok()], corrida=corrida))

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert decision.motivos == (MotivoDelLote.FORMA_INVALIDA,)


def test_los_estados_de_la_corrida_son_los_que_escribe_el_generador() -> None:
    """Paridad: un estado nuevo en el generador que esta capa no conozca sería ``INCONSISTENTE`` en todas las corridas."""

    assert {estado.value for estado in EstadoDeLaCorrida} == ESTADOS_DE_CORRIDA_CONOCIDOS == {"EN_CURSO", "TERMINADA"}


@pytest.mark.parametrize("corrida", [_CORRIDA, _CORRIDA_EN_CURSO], ids=["terminada", "en-curso"])
def test_la_decision_dice_de_que_corrida_es(corrida: dict[str, str | None]) -> None:
    """El operador reconoce un informe viejo por la fecha: la decisión tiene que llevarla."""

    decision = dictar(_informe([_archivo_escrito_ok()], corrida=corrida))

    assert decision.corrida == CorridaDelInforme(
        id=str(corrida["id"]), inicio=str(corrida["inicio"]), fin=corrida["fin"]
    )


def test_un_informe_que_no_se_puede_creer_no_tiene_corrida_que_mostrar() -> None:
    assert dictar({"version_del_lote": "otra"}).corrida is None


# ---------------------------------------------------------------------------
# Qué dijo el perfil de MO2: si el juego va a usar la salida, y a quién tapa
# ---------------------------------------------------------------------------


def _aviso(tipo: str, ruta: str = "textures/a_p.dds") -> dict[str, object]:
    return {"tipo": tipo, "ruta": ruta, "detalle": "la gana 'Otro mod'"}


@pytest.mark.parametrize("tipo", sorted(AVISOS_DEL_PERFIL_CONOCIDOS))
def test_un_lote_impecable_con_un_aviso_del_perfil_no_es_pass(tipo: str) -> None:
    """Escribir bien los archivos no alcanza si el juego no los usa, o si los usa en lugar de los que hizo otro autor."""

    decision = dictar(_informe([_archivo_escrito_ok()], perfil={**_PERFIL, "avisos": [_aviso(tipo)]}))

    assert (decision.veredicto, decision.motivos) == (VeredictoDelLote.REVIEW, (MotivoDelLote.AVISOS_DEL_PERFIL,))
    assert f"1 {tipo}" in decision.detalle and codigo_de_salida(decision) != 0


def test_el_detalle_cuenta_los_avisos_por_tipo_en_vez_de_repetirlos() -> None:
    """Un mod con parallax propio para cientos de texturas da cientos de avisos: el detalle va a una línea de la terminal."""

    tapa = diagnostico_perfil.TIPO_TAPA_PARALLAX_AJENO
    avisos = [
        _aviso("SALIDA NO HABILITADA", "Mod de salida"),
        *(_aviso(tapa, f"textures/{i}_p.dds") for i in range(300)),
    ]

    detalle = dictar(_informe([_archivo_escrito_ok()], perfil={**_PERFIL, "avisos": avisos})).detalle

    assert "1 SALIDA NO HABILITADA" in detalle and f"300 {tapa}" in detalle
    assert len(detalle) < 250


def test_un_lote_que_no_miro_ningun_perfil_no_es_pass_y_dice_que_es_lo_que_no_sabe() -> None:
    decision = dictar(_informe([_archivo_escrito_ok()], perfil=None))

    assert (decision.veredicto, decision.motivos) == (VeredictoDelLote.REVIEW, (MotivoDelLote.PERFIL_SIN_MIRAR,))
    assert "no se sabe" in decision.detalle and "otro mod" in decision.detalle


def test_un_informe_sin_la_clave_perfil_es_inconsistente_y_dice_como_se_arregla() -> None:
    """Ausente no es ``null``: lo segundo lo escribe el generador para decir que no miró; lo primero es un informe anterior a esto."""

    informe = _informe([_archivo_escrito_ok()])
    del informe["perfil"]

    decision = dictar(informe)

    assert decision.veredicto is VeredictoDelLote.INCONSISTENTE
    assert decision.motivos == (MotivoDelLote.FORMA_INVALIDA,)
    assert "falta 'perfil'" in decision.detalle and "volvé a correr el lote" in decision.detalle


@pytest.mark.parametrize(
    "perfil",
    [
        "Default",
        [],
        {},
        *({clave: valor for clave, valor in _PERFIL.items() if clave != falta} for falta in _PERFIL),
        {**_PERFIL, "nombre": ""},
        {**_PERFIL, "mod": None},
        {**_PERFIL, "avisos": None},
        {**_PERFIL, "avisos": {}},
        {**_PERFIL, "avisos": ["SALIDA TAPADA"]},
        {**_PERFIL, "avisos": [{**_aviso("SALIDA TAPADA"), "tipo": None}]},
        {**_PERFIL, "avisos": [{**_aviso("SALIDA TAPADA"), "ruta": ""}]},
        {**_PERFIL, "avisos": [{**_aviso("SALIDA TAPADA"), "detalle": 3}]},
        {**_PERFIL, "avisos": [_aviso("ALGO NUEVO")]},  # uno que esta capa no sabe juzgar
        {**_PERFIL, "avisos": [_aviso("ENTRADA TAPADA")]},  # esa textura no se procesó: va en las omitidas
    ],
)
def test_un_perfil_con_forma_invalida_es_inconsistente(perfil: object) -> None:
    decision = dictar(_informe([_archivo_escrito_ok()], perfil=perfil))

    assert (decision.veredicto, decision.motivos) == (VeredictoDelLote.INCONSISTENTE, (MotivoDelLote.FORMA_INVALIDA,))
    assert "perfil" in decision.detalle


@pytest.mark.parametrize(
    "perfil", [None, {**_PERFIL, "avisos": [_aviso("SALIDA TAPADA")]}], ids=["sin-mirar", "avisos"]
)
def test_de_una_corrida_sin_terminar_no_se_juzga_el_perfil(perfil: object) -> None:
    """Lo único que hay que hacer es volver a correrla: sumarle motivos la haría parecer algo para revisar."""

    decision = dictar({**_marca_inicial(), "perfil": perfil})

    assert (decision.veredicto, decision.motivos) == (VeredictoDelLote.FAIL, (MotivoDelLote.CORRIDA_SIN_TERMINAR,))


def test_los_avisos_conocidos_son_los_de_la_salida_que_emite_el_generador() -> None:
    """Paridad por AST: un tipo nuevo de hallazgo que esta capa no conozca volvería ``INCONSISTENTE`` toda corrida que lo traiga."""

    emitidos = {
        getattr(diagnostico_perfil, tipo.id) if isinstance(tipo, ast.Name) else ast.literal_eval(tipo)
        for tipo in (
            nodo.args[0]
            for nodo in ast.walk(ast.parse(inspect.getsource(diagnostico_perfil)))
            if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id == "Hallazgo"
        )
    }

    assert emitidos - diagnostico_perfil.TIPOS_QUE_IMPIDEN_MEDIR == AVISOS_DEL_PERFIL_CONOCIDOS
    assert {"SALIDA NO HABILITADA", "SALIDA TAPADA", "TAPA EL PARALLAX DE OTRO MOD"} == AVISOS_DEL_PERFIL_CONOCIDOS
