"""El control previo de DynDOLOD debe comprobar lo que carga MO2 para la etapa 7."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from sky_claw.local.tools.dyndolod_service import DynDOLODPipelineService
from sky_claw.local.tools.stage_readiness import StageReadinessState, capturar_perfil
from sky_claw.local.tools.synthesis_recibo import guardar_recibos_synthesis
from sky_claw.local.validators.etapas_previas_lods import descubrir_plugins_de_synthesis
from tests._symlink_guard import symlink_guard
from tests.test_brokered_synthesis import _construir_tes4, _escenario_mo2, _sembrar_etapa6_synthesis
from tests.test_etapas_previas_lods import _resolver, _servicio


def _registrar(rutas: dict[str, Path]) -> None:
    perfil = rutas["plugins"].parent
    guardar_recibos_synthesis(
        tuple(sorted(rutas["output"].glob("*.esp"))),
        perfil,
        capturar_perfil(perfil),
        perfil.name,
        hashlib.sha256(rutas["settings"].read_bytes()).hexdigest(),
        ("Synthesis",),
    )


@pytest.fixture
def perfil_activo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[DynDOLODPipelineService, dict[str, Path]]:
    rutas = _escenario_mo2(tmp_path)
    monkeypatch.setenv("SYNTHESIS_PIPELINE_SETTINGS", str(rutas["settings"]))
    monkeypatch.delenv("SYNTHESIS_PROFILE_IDENTIFIER", raising=False)
    # Declarar ambas entradas antes del recibo para no alterar la huella de la etapa 6.
    for plugin in ("Desactivado.esp", "OtroModVirtual.esp"):
        (rutas["mods"] / "CanaryMod" / plugin).write_bytes(_construir_tes4(["Skyrim.esm"]))
    with rutas["plugins"].open("ab") as archivo:
        archivo.write(b"Desactivado.esp\n*OtroModVirtual.esp\n")
    _sembrar_etapa6_synthesis(rutas)
    pasto = rutas["mo2"] / "overwrite" / "grass"
    pasto.mkdir(parents=True)
    (pasto / "Tamrielx0000y0000.cgid").write_bytes(b"pasto")

    # El parche depende de un master del juego y de uno que sólo está en un mod de MO2.
    rutas["modlist"] = rutas["plugins"].with_name("modlist.txt")
    rutas["modlist"].write_bytes(b"+Sky-Claw Synthesis Output\n+CanaryMod\n")
    with rutas["plugins"].open("ab") as archivo:
        archivo.write(b"*Synthesis.esp\n")
    (rutas["output"] / "Synthesis.esp").write_bytes(_construir_tes4(["Skyrim.esm", "MiModVirtual.esp"]))
    _registrar(rutas)

    resolver = _resolver(rutas["mo2"])
    resolver.get_skyrim_path.return_value = rutas["game"]
    return _servicio(resolver), rutas


def test_el_parche_valido_y_su_split_visible_acreditan_las_tres_etapas(perfil_activo):
    servicio, rutas = perfil_activo
    assert servicio.verificar_etapas_previas().completas()
    _agregar_split(rutas)
    evidencia = servicio.verificar_etapas_previas()
    assert evidencia.completas(), evidencia.faltantes
    assert evidencia.estados["7"] is StageReadinessState.COMMITTED_FRESH


def _agregar_split(rutas: dict[str, Path]) -> None:
    with rutas["plugins"].open("ab") as archivo:
        archivo.write(b"*Synthesis_2.esp\n")
    (rutas["output"] / "Synthesis_2.esp").write_bytes(_construir_tes4(["Skyrim.esm", "Synthesis.esp"]))
    _registrar(rutas)


def test_desactivar_el_mod_de_salida_sin_tocar_plugins_bloquea_la_etapa_7(perfil_activo):
    servicio, rutas = perfil_activo
    rutas["modlist"].write_bytes(b"-Sky-Claw Synthesis Output\n+CanaryMod\n")
    assert "7" in servicio.verificar_etapas_previas().dependencias_bloqueantes()


@pytest.mark.parametrize("caso", ["plugin_ambiguo", "mod_ambiguo", "split_separado"])
def test_el_previo_y_el_diff_deben_coincidir_sobre_la_misma_captura(perfil_activo, caso):
    servicio, rutas = perfil_activo
    if caso == "plugin_ambiguo":
        rutas["plugins"].write_bytes(rutas["plugins"].read_bytes() + b"sYNTHESIS.esp\n")
    elif caso == "mod_ambiguo":
        rutas["modlist"].write_bytes(rutas["modlist"].read_bytes() + b"-Sky-Claw Synthesis Output\n")
    else:
        _agregar_split(rutas)
        orden = rutas["plugins"].read_bytes().replace(b"Desactivado.esp\n", b"")
        rutas["plugins"].write_bytes(orden.replace(b"*Synthesis_2.esp", b"Desactivado.esp\n*Synthesis_2.esp"))
        _registrar(rutas)
    assert "7" in servicio.verificar_etapas_previas().dependencias_bloqueantes()


def test_el_split_retirado_no_invalida_wrye_bash_y_bloquea_solo_si_sigue_activo(perfil_activo):
    servicio, rutas = perfil_activo
    _agregar_split(rutas)
    (rutas["output"] / "Synthesis_2.esp").unlink()
    _registrar(rutas)
    evidencia = servicio.verificar_etapas_previas()
    assert evidencia.dependencias_bloqueantes() == ("7",)
    orden = rutas["plugins"].read_bytes().replace(b"*Synthesis_2.esp", b"Synthesis_2.esp")
    rutas["plugins"].write_bytes(orden)
    assert servicio.verificar_etapas_previas().completas()
    # Un nombre parecido ajeno al grupo cambia las entradas de Wrye Bash y de Synthesis.
    rutas["plugins"].write_bytes(orden + b"*SynthesisAdicional_2.esp\n")
    assert servicio.verificar_etapas_previas().dependencias_bloqueantes() == ("6", "7")


def test_un_mod_ajeno_no_reemplaza_la_publicacion_si_se_desactiva_el_administrado(perfil_activo):
    servicio, rutas = perfil_activo
    (rutas["mods"] / "CanaryMod" / "Synthesis.esp").write_bytes(_construir_tes4(["Skyrim.esm", "OtroModVirtual.esp"]))
    rutas["modlist"].write_bytes(b"-Sky-Claw Synthesis Output\n+CanaryMod\n")
    assert "7" in servicio.verificar_etapas_previas().dependencias_bloqueantes()


@symlink_guard
@pytest.mark.parametrize("nombre", ["Synthesis.esp", "MiModVirtual.esp"])
def test_no_se_acreditan_salidas_ni_masters_enlazados(perfil_activo, nombre):
    servicio, rutas = perfil_activo
    (rutas["mo2"] / "overwrite" / nombre).symlink_to(rutas["output"] / "Synthesis.esp")
    assert "7" in servicio.verificar_etapas_previas().dependencias_bloqueantes()


def test_prevalece_la_primera_capa_de_modlist_y_no_la_ultima(perfil_activo):
    servicio, rutas = perfil_activo
    (rutas["mods"] / "CanaryMod" / "Synthesis.esp").write_bytes(_construir_tes4(["Skyrim.esm", "OtroModVirtual.esp"]))
    assert servicio.verificar_etapas_previas().completas()
    rutas["modlist"].write_bytes(b"+CanaryMod\n+Sky-Claw Synthesis Output\n")
    assert "7" in servicio.verificar_etapas_previas().dependencias_bloqueantes()


def test_un_archivo_ajeno_al_parche_no_se_atribuye_a_synthesis(perfil_activo):
    servicio, rutas = perfil_activo
    (rutas["mods"] / "CanaryMod" / "OtroModVirtual.esp").write_bytes(b"")
    assert "7" not in servicio.verificar_etapas_previas().dependencias_bloqueantes()


def test_sin_settings_se_descubren_los_splits_del_grupo_por_defecto(tmp_path, monkeypatch):
    monkeypatch.delenv("SYNTHESIS_PIPELINE_SETTINGS", raising=False)
    (tmp_path / "Synthesis_2.esp").write_bytes(_construir_tes4(["Skyrim.esm", "Synthesis.esp"]))
    assert descubrir_plugins_de_synthesis(carpetas_de_salida=[tmp_path], usar_cwd=False) == (
        "Synthesis.esp",
        "Synthesis_2.esp",
    )


@pytest.mark.parametrize("nombre", ["Synthesis.esp", "Synthesis_2.esp"])
@pytest.mark.parametrize(
    "problema", ["ausente", "master_ausente", "master_inactivo", "master_sin_archivo", "sombra_truncada"]
)
def test_un_esp_marcado_activo_debe_ser_utilizable_en_el_perfil(perfil_activo, nombre, problema):
    servicio, rutas = perfil_activo
    if nombre == "Synthesis_2.esp":
        _agregar_split(rutas)
    salida = rutas["output"] / nombre
    if problema == "ausente":
        salida.unlink()
    elif problema == "master_ausente":
        salida.write_bytes(_construir_tes4(["Skyrim.esm", "DependenciaQueNoExiste.esp"]))
    elif problema == "master_inactivo":
        salida.write_bytes(_construir_tes4(["Skyrim.esm", "Desactivado.esp"]))
    elif problema == "master_sin_archivo":
        # Solo el ESP bajo prueba depende del master activo que se acaba de retirar.
        (rutas["mods"] / "CanaryMod" / "OtroModVirtual.esp").unlink()
        salida.write_bytes(_construir_tes4(["Skyrim.esm", "OtroModVirtual.esp"]))
    else:
        # La copia válida sigue en su mod, pero overwrite la tapa en la vista de MO2.
        (rutas["mo2"] / "overwrite" / nombre).write_bytes(b"TES4")

    if problema.startswith("master_"):
        # El recibo coincide con la salida rota. Solo la comprobación de dependencias debe rechazarla.
        _registrar(rutas)
    evidencia = servicio.verificar_etapas_previas()
    assert "7" in evidencia.dependencias_bloqueantes(), evidencia
    assert any("7" in motivo.dependencias for motivo in evidencia.motivos)
    if problema.startswith("master_"):
        master = {
            "master_ausente": "DependenciaQueNoExiste.esp",
            "master_inactivo": "Desactivado.esp",
            "master_sin_archivo": "OtroModVirtual.esp",
        }[problema]
        assert any(
            "7" in m.dependencias and f"{nombre}: masters ausentes" in m.texto and master in m.texto
            for m in evidencia.motivos
        ), evidencia.faltantes


@pytest.mark.parametrize("caso", ["sombra_valida", "master_posterior", "despues_de_lod", "salto_de_split"])
def test_una_cabecera_correcta_no_acredita_por_si_sola_el_parche(perfil_activo, caso):
    servicio, rutas = perfil_activo
    if caso == "sombra_valida":
        (rutas["mo2"] / "overwrite" / "Synthesis.esp").write_bytes(
            _construir_tes4(["Skyrim.esm", "OtroModVirtual.esp"])
        )
    elif caso == "master_posterior":
        orden = rutas["plugins"].read_bytes().replace(b"*MiModVirtual.esp\n", b"")
        rutas["plugins"].write_bytes(orden + b"*MiModVirtual.esp\n")
    elif caso == "despues_de_lod":
        orden = rutas["plugins"].read_bytes().replace(b"*Synthesis.esp", b"*DynDOLOD.esp\n*Synthesis.esp")
        rutas["plugins"].write_bytes(orden)
    else:
        (rutas["output"] / "Synthesis_3.esp").write_bytes(_construir_tes4(["Skyrim.esm", "Synthesis.esp"]))
        with rutas["plugins"].open("ab") as archivo:
            archivo.write(b"*Synthesis_3.esp\n")
    evidencia = servicio.verificar_etapas_previas()
    assert "7" in evidencia.dependencias_bloqueantes(), evidencia
