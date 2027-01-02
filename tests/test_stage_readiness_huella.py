"""Contrato de la huella de entrada para el DAG parcial."""

from pathlib import Path

import pytest

from sky_claw.local.tools.stage_readiness import StageReadinessState, huella_perfil
from tests._symlink_guard import symlink_guard


def _perfil(ruta: Path) -> None:
    (ruta / "plugins.txt").write_text("*Skyrim.esm\n*Bashed Patch, 0.esp\n", encoding="utf-8")
    (ruta / "modlist.txt").write_text("+Base\n", encoding="utf-8")


def test_estados_son_explicitos() -> None:
    assert {estado.value for estado in StageReadinessState} == {
        "COMMITTED_FRESH",
        "STALE",
        "MISSING",
        "NOT_APPLICABLE",
        "SKIPPED_EXPLICIT",
    }


def test_outputs_explicitos_no_invalidan_pero_entradas_si(tmp_path: Path) -> None:
    _perfil(tmp_path)
    opciones = {"outputs_plugins": ("Synthesis.esp", "Synthesis_2.esp")}
    inicial = huella_perfil(tmp_path, **opciones)
    (tmp_path / "plugins.txt").write_text("*Skyrim.esm\n*Synthesis.esp\n*Synthesis_2.esp\n", encoding="utf-8")
    assert huella_perfil(tmp_path, **opciones) == inicial
    (tmp_path / "plugins.txt").write_text("*Skyrim.esm\n*Otro.esp\n", encoding="utf-8")
    assert huella_perfil(tmp_path, **opciones) != inicial


def test_loadorder_ausente_difiere_del_vacio(tmp_path: Path) -> None:
    _perfil(tmp_path)
    ausente = huella_perfil(tmp_path, outputs_plugins=())
    (tmp_path / "loadorder.txt").write_text("", encoding="utf-8")
    assert huella_perfil(tmp_path, outputs_plugins=()) != ausente


def test_plugins_ausente_falla_cerrado(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        huella_perfil(tmp_path, outputs_plugins=())


@symlink_guard
@pytest.mark.parametrize("nombre", ["plugins.txt", "loadorder.txt", "modlist.txt"])
def test_enlaces_fallan_cerrado(tmp_path: Path, nombre: str) -> None:
    _perfil(tmp_path)
    archivo = tmp_path / nombre
    archivo.unlink(missing_ok=True)
    archivo.symlink_to(tmp_path / "destino-inexistente")
    with pytest.raises(OSError):
        huella_perfil(tmp_path, outputs_plugins=())


def test_output_filtrado_tambien_en_loadorder(tmp_path: Path) -> None:
    _perfil(tmp_path)
    loadorder = tmp_path / "loadorder.txt"
    loadorder.write_text("Skyrim.esm\n", encoding="utf-8")
    inicial = huella_perfil(tmp_path, outputs_plugins=("Synthesis.esp",))
    loadorder.write_text("Skyrim.esm\nBashed Patch, 0.esp\nSynthesis.esp\n", encoding="utf-8")
    assert huella_perfil(tmp_path, outputs_plugins=("Synthesis.esp",)) == inicial


@pytest.mark.parametrize("codificacion", ["utf-8", "cp1252"])
def test_un_plugin_con_eszett_no_se_confunde_con_el_output(tmp_path: Path, codificacion: str) -> None:
    """``casefold`` iguala ``ß`` con ``ss``: deshabilitar ese plugin ajeno no cambiaba la huella."""
    _perfil(tmp_path)
    plugins = tmp_path / "plugins.txt"
    plugins.write_bytes("*Skyrim.esm\r\n*NoGraßIAS.esp\r\n".encode(codificacion))
    activo = huella_perfil(tmp_path, outputs_plugins=("NoGrassIAS.esp",))
    plugins.write_bytes("*Skyrim.esm\r\nNoGraßIAS.esp\r\n".encode(codificacion))
    assert huella_perfil(tmp_path, outputs_plugins=("NoGrassIAS.esp",)) != activo


def test_apertura_del_perfil_no_puede_quedar_bloqueada_por_fifo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from sky_claw.local.tools import stage_readiness

    if not hasattr(os, "O_NONBLOCK"):
        pytest.skip("O_NONBLOCK no está disponible")
    _perfil(tmp_path)
    abrir_real = os.open
    banderas = []

    def abrir(ruta, flags, *args):
        banderas.append(flags)
        return abrir_real(ruta, flags, *args)

    monkeypatch.setattr(stage_readiness.os, "open", abrir)
    huella_perfil(tmp_path, outputs_plugins=())
    assert banderas and all(flags & os.O_NONBLOCK for flags in banderas)


def test_misma_huella_en_primera_corrida_y_repaso_con_splits_explicitos(tmp_path: Path) -> None:
    from sky_claw.local.tools.stage_readiness import capturar_perfil, huella_de_captura

    _perfil(tmp_path)
    captura = capturar_perfil(tmp_path)
    outputs = ("Synthesis.esp", "Synthesis_2.esp")
    inicial = huella_de_captura(captura, outputs_plugins=outputs)
    (tmp_path / "plugins.txt").write_text(
        "*Skyrim.esm\n*Bashed Patch, 0.esp\n*Synthesis.esp\n*Synthesis_2.esp\n", encoding="utf-8"
    )
    assert huella_perfil(tmp_path, outputs_plugins=outputs) == inicial
    (tmp_path / "plugins.txt").write_text(
        "*Skyrim.esm\n*Bashed Patch, 0.esp\n*Synthesis.esp\n*Synthesis_2.esp\n*Mod.esp\n", encoding="utf-8"
    )
    assert huella_perfil(tmp_path, outputs_plugins=outputs) != inicial


@pytest.mark.parametrize("prefijo", ["+", "-", "*"])
def test_mods_de_salida_explicitos_no_invalidan_pero_otros_si(tmp_path: Path, prefijo: str) -> None:
    _perfil(tmp_path)
    opciones = {"outputs_plugins": (), "outputs_mods": ("Synthesis Output", "TexGen_Output")}
    inicial = huella_perfil(tmp_path, **opciones)
    (tmp_path / "modlist.txt").write_text(f"+Base\n{prefijo}sYnThEsIs oUtPuT\n", encoding="utf-8")
    assert huella_perfil(tmp_path, **opciones) == inicial
    (tmp_path / "modlist.txt").write_text(f"+Base\n{prefijo}sYnThEsIs oUtPuT\n+Otro\n", encoding="utf-8")
    assert huella_perfil(tmp_path, **opciones) != inicial


def test_mod_de_salida_no_invalida_al_agregar_fin_de_linea(tmp_path: Path) -> None:
    _perfil(tmp_path)
    modlist = tmp_path / "modlist.txt"
    modlist.write_text("+Base", encoding="utf-8")
    opciones = {"outputs_plugins": (), "outputs_mods": ("Synthesis Output",)}
    inicial = huella_perfil(tmp_path, **opciones)
    modlist.write_text("+Base\n+Synthesis Output\n", encoding="utf-8")
    assert huella_perfil(tmp_path, **opciones) == inicial


def test_fallo_fdopen_cierra_descriptor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    from sky_claw.local.tools import stage_readiness

    _perfil(tmp_path)
    cerrar_real = os.close
    cerrados = []

    def cerrar(fd):
        cerrados.append(fd)
        cerrar_real(fd)

    def fallar(*args, **kwargs):
        raise OSError("fdopen falló")

    monkeypatch.setattr(stage_readiness.os, "close", cerrar)
    monkeypatch.setattr(stage_readiness.os, "fdopen", fallar)
    with pytest.raises(OSError, match="fdopen falló"):
        stage_readiness.capturar_perfil(tmp_path)
    assert len(cerrados) == 1
