"""La identidad del bundle del bridge es su CÓDIGO: los datos por instancia de la raíz no la cambian.

Hallazgo nativo (RC6, 01/12/2026): el laboratorio escribe ``wb315-pin.json`` dentro de ``plugins/skyclaw_bridge`` y el
digest sólo excluía ``bridge_config.json``. El bridge declaraba otro digest y el broker lo rechazaba como un bundle de
otra versión (``marker-native``/``cancel-active`` rc=2). Las dos piezas (pin del laboratorio e identidad del bundle) no
se habían ejercitado juntas en el host.

Propiedad: la excepción es una lista CERRADA de nombres exactos y sólo en la raíz; todo otro archivo (también un
``wb315-pin.json`` en un subdirectorio) cambia el digest. Ancla: el nombre del pin sólo existe como literal en
``protocol.py``; quien lo escribe o lo lee usa la constante, así no puede aparecer un tercer archivo por instancia sin
pasar por esta lista.
"""

from __future__ import annotations

import pathlib

from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import protocol

SKY_CLAW = pathlib.Path(protocol.__file__).resolve().parents[4]


def _bundle(tmp_path: pathlib.Path) -> pathlib.Path:
    raiz = tmp_path / "skyclaw_bridge"
    (raiz / "sub").mkdir(parents=True)
    (raiz / "plugin.py").write_text("codigo\n", encoding="utf-8")
    (raiz / "sub" / "runtime.py").write_text("mas codigo\n", encoding="utf-8")
    return raiz


def test_los_archivos_por_instancia_estan_congelados() -> None:
    assert frozenset({"bridge_config.json", "wb315-pin.json"}) == protocol.ARCHIVOS_POR_INSTANCIA


def test_los_datos_por_instancia_de_la_raiz_no_cambian_la_identidad(tmp_path: pathlib.Path) -> None:
    raiz = _bundle(tmp_path)
    limpio = protocol.bundle_digest(raiz)

    for nombre in sorted(protocol.ARCHIVOS_POR_INSTANCIA):
        (raiz / nombre).write_text('{"por": "instancia"}', encoding="utf-8")

    assert protocol.bundle_digest(raiz) == limpio


def test_cualquier_otro_archivo_o_un_pin_fuera_de_la_raiz_si_cambia_la_identidad(tmp_path: pathlib.Path) -> None:
    raiz = _bundle(tmp_path)
    limpio = protocol.bundle_digest(raiz)

    (raiz / "sub" / "wb315-pin.json").write_text("{}", encoding="utf-8")
    assert protocol.bundle_digest(raiz) != limpio

    (raiz / "sub" / "wb315-pin.json").unlink()
    (raiz / "otro.json").write_text("{}", encoding="utf-8")
    assert protocol.bundle_digest(raiz) != limpio


def test_el_nombre_del_pin_solo_existe_como_literal_en_protocol() -> None:
    con_literal = sorted(
        p.relative_to(SKY_CLAW.parent).as_posix()
        for p in SKY_CLAW.rglob("*.py")
        if "wb315-pin.json" in p.read_text(encoding="utf-8")
    )

    assert con_literal == ["sky_claw/local/mo2/plugin_bundle/skyclaw_bridge/protocol.py"]
