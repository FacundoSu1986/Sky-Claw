"""Prepara evidencia real de etapa 6 para tests de etapas posteriores."""

from pathlib import Path

from sky_claw.local.tools.etapa6_testigos import almacen_por_defecto, clave_de_testigo
from sky_claw.local.tools.wrye_bash_asistida import TestigoPrevio, huella_de_contexto
from sky_claw.local.tools.wrye_bash_service import _verificar_con_almacen


def sembrar_recibo(*, perfil: Path, game: Path, parche: Path) -> None:
    """Crea una verificación asistida real para el perfil y el parche indicados."""
    plugins = perfil / "plugins.txt"
    contenido = plugins.read_text(encoding="utf-8-sig")
    if "*Bashed Patch, 0.esp" not in contenido:
        plugins.write_text(contenido.rstrip("\n") + "\n*Bashed Patch, 0.esp\n", encoding="utf-8")
    parche.parent.mkdir(parents=True, exist_ok=True)
    parche.write_bytes(b"TES4" + bytes(64))
    destino = game / "Data" / parche.name
    almacen = almacen_por_defecto()
    clave = clave_de_testigo(plugins_txt=plugins, destino_data=destino)
    almacen.guardar(clave, TestigoPrevio(existia=False, sha256=None), huella_contexto=huella_de_contexto(plugins))
    veredicto, _, _ = _verificar_con_almacen(
        artefacto=parche, plugins_txt=plugins, destino_data=destino, testigo_previo=None, almacen=almacen
    )
    assert veredicto.frescura_probada and almacen.leer_recibo(clave) is not None
