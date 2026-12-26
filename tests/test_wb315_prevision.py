"""La predicción se hace sin acceso al ESP de salida ni al paquete GPL."""

from __future__ import annotations

import struct
from pathlib import Path

import pytest

from sky_claw.local.mo2.wb315_lectura import leer
from sky_claw.local.tools.plugin_semantic_compare import comparar_plugins, leer_estructura
from tests.test_wb315_lectura import campo, campos, grupo, plugin, registro, vista

BASE = "Skyrim.esm"
NOR = "Norte.esp"
SUR = "Sur.esp"
A = (1, 0xA, 1)
B = (1, 0xB, 2)
C = (2, 0xC, 3)
D = (5, 0xD, 7)
OTRO_B = (4, 0xB, 6)
REPETIDO = (5, 0xA, 4)
TIPOS = (b"LVLI", b"LVLN", b"LVSP")


def bloque(items: tuple[tuple[int, int, int], ...], tipo: bytes = b"LVLI", **opciones) -> bytes:
    return grupo(tipo, registro(tipo, campos(items, **opciones), 0x999, ultimo=2))


def esperado(
    items: tuple[tuple[int, int, int], ...], tipo: bytes = b"LVLI", maestros: tuple[str, ...] = (BASE,), **opciones
) -> bytes:
    datos = campo(b"HEDR", struct.pack("<fII", 1.71, 2, 2048)) + campo(b"CNAM", b"BASHED PATCH\0")
    datos += campo(b"SNAM", b"Una fecha de otra ejecucion\0")
    for nombre in maestros:
        datos += campo(b"MAST", nombre.encode("cp1252") + b"\0") + campo(b"DATA", bytes(8))
    return registro(b"TES4", datos, flags=512) + bloque(items, tipo, **opciones)


def predecir(d: Path, plugins: dict[str, bytes]):
    from sky_claw.local.mo2.wb315_prevision import prevision

    orden = tuple(plugins)
    origen = vista(d / "fuentes", plugins)
    return prevision(leer(orden, origen), orden, d / "declaracion.json")


def coincide(tmp: Path, previsto, bruto: bytes) -> bool:
    path = tmp / "observado.esp"
    path.write_bytes(bruto)
    return comparar_plugins(previsto, leer_estructura(path)).equivalentes


@pytest.mark.parametrize("tipo", TIPOS)
def test_listas_sin_parche_anterior_y_un_solo_item_omitido(tmp_path: Path, tipo: bytes) -> None:
    previsto = predecir(
        tmp_path,
        {
            BASE: plugin(bloque((A, REPETIDO), tipo)),
            NOR: plugin(bloque((B, D), tipo), (BASE,)),
            SUR: plugin(bloque((C,), tipo), (BASE,)),
        },
    )
    assert not (tmp_path / "observado.esp").exists()
    assert coincide(tmp_path, previsto, esperado((A, B, C, REPETIDO, D), tipo))
    assert not coincide(tmp_path, previsto, esperado((A, B, C, D), tipo))
    assert not coincide(tmp_path, previsto, esperado((A, B, C, REPETIDO, (5, 0xD, 6)), tipo))
    assert not coincide(tmp_path, previsto, esperado((A, B, C, REPETIDO, D), tipo, flags=2))


@pytest.mark.parametrize(
    ("tags", "items", "flags"),
    [
        ("", (A, B, C, D), 7),
        ("Delev", (B, C, D), 7),
        ("Relev", (A, C, OTRO_B, D), 4),
        ("Relev,Delev", (C, OTRO_B, D), 4),
    ],
)
def test_el_borrado_solo_considera_los_maestros_de_la_fuente(
    tmp_path: Path, tags: str, items: tuple[tuple[int, int, int], ...], flags: int
) -> None:
    # Norte añade D. Sur no depende de Norte, así que Delev no debe quitar D.
    fuentes = {
        BASE: plugin(bloque((A, B))),
        NOR: plugin(bloque((A, B, D), flags=2), (BASE,)),
        SUR: plugin(
            bloque((OTRO_B, C), flags=4, azar=20), (BASE,), b"{{BASH:" + tags.encode() + b"}}" if tags else b""
        ),
    }
    assert coincide(tmp_path, predecir(tmp_path, fuentes), esperado(items, flags=flags, azar=20))


@pytest.mark.parametrize("recuperar", [False, True])
def test_un_borrado_se_mantiene_hasta_una_reintroduccion_explicita(tmp_path: Path, recuperar: bool) -> None:
    p = predecir(
        tmp_path,
        {
            BASE: plugin(bloque((A, B))),
            NOR: plugin(bloque((B, D)), (BASE,), b"{{BASH:Delev}}"),
            SUR: plugin(bloque((A, C)), (BASE,), b"{{BASH:Relev}}" if recuperar else b""),
        },
    )
    assert coincide(tmp_path, p, esperado((A, B, C, D) if recuperar else (B, C, D)))


def test_el_remapeo_de_masters_incluye_los_globales_y_el_orden_real(tmp_path: Path) -> None:
    local = (2, 0x010000C1, 3)
    fuentes = {
        BASE: plugin(bloque((A,), extra=campo(b"LVLG", struct.pack("<I", 21)))),
        "SinAporte.esm": plugin(),
        NOR: plugin(bloque((local,), extra=campo(b"LVLG", struct.pack("<I", 0x010000CA))), (BASE,)),
        SUR: plugin(bloque((D,)), (BASE,)),
    }
    p = predecir(tmp_path, fuentes)
    assert p.masters == (BASE, NOR)
    assert coincide(
        tmp_path, p, esperado((A, local, D), maestros=(BASE, NOR), extra=campo(b"LVLG", struct.pack("<I", 0x010000CA)))
    )


@pytest.mark.parametrize("caso", ["sin_fuente", "sin_cambio", "exceso", "editor", "condicion"])
def test_no_aprueba_un_resultado_que_no_se_puede_predecir(tmp_path: Path, caso: str) -> None:
    primero = bloque((A, B))
    otro = bloque((B, C))
    if caso == "sin_cambio":
        otro = bloque((B, A, C))
    if caso == "exceso":
        primero = bloque(tuple((1, k, 1) for k in range(10, 265)))
        otro = bloque(((1, 500, 1),))
    if caso == "editor":
        otro = bloque((C,), nombre=b"Otro")
    if caso == "condicion":
        otro = grupo(b"LVLI", registro(b"LVLI", campos((C,)) + campo(b"COED", bytes(12)), 0x999))
    datos = {BASE: plugin(primero)}
    if caso != "sin_fuente":
        datos[NOR] = plugin(otro, (BASE,))
    with pytest.raises(ValueError):
        predecir(tmp_path, datos)


def test_huella_de_la_prevision_preserva_multiplicidad_y_omite_la_fecha(tmp_path: Path) -> None:
    from sky_claw.local.mo2.wb315_prevision import huella

    datos = {BASE: plugin(bloque((A, A))), NOR: plugin(bloque((C,)), (BASE,))}
    a = predecir(tmp_path, datos)
    assert coincide(tmp_path, a, esperado((A, A, C)))
    assert huella(a) == huella(leer_estructura(tmp_path / "observado.esp"))
    assert not coincide(tmp_path, a, esperado((A, C)))
    assert huella(a) != huella(leer_estructura(tmp_path / "observado.esp"))


def lista_binaria(cuerpo: bytes, *, comprimida: bool = False) -> bytes:
    import zlib

    if comprimida:
        cuerpo = struct.pack("<I", len(cuerpo)) + zlib.compress(cuerpo, level=6)
    return grupo(b"LVLI", registro(b"LVLI", cuerpo, 0x999, flags=0x40000 if comprimida else 0, ultimo=2))


def test_conserva_compresion_de_la_lista_original_al_combinar(tmp_path: Path) -> None:
    previsto = predecir(
        tmp_path, {BASE: plugin(lista_binaria(campos((A,)), comprimida=True)), NOR: plugin(bloque((B,)), (BASE,))}
    )
    cabecera = esperado((A, B)).split(b"GRUP", 1)[0]
    assert coincide(tmp_path, previsto, cabecera + lista_binaria(campos((A, B)), comprimida=True))
    assert not coincide(tmp_path, previsto, esperado((A, B)))


@pytest.mark.parametrize(
    ("nivel", "cantidad", "antes", "despues"),
    [(32768, 1, bytes(2), bytes(2)), (1, 65535, bytes(2), bytes(2)), (2, 3, b"xy", b"uv")],
)
def test_lvlo_conserva_los_doce_bytes_y_ordena_sin_signo(
    tmp_path: Path, nivel: int, cantidad: int, antes: bytes, despues: bytes
) -> None:
    # La otra entrada es del mismo nivel y objeto cuando se compara cantidad.
    fila = campo(b"LVLO", struct.pack("<H2sIH2s", nivel, antes, 0xA, cantidad, despues))
    original = campos((A,))[:-18] + fila
    if cantidad == 65535:
        original = campos((A, A))[:-18] + fila
        esperado_lvlo = campos((A, A, B))[:-36] + fila + campos((B,))[-18:]
    else:
        esperado_lvlo = campos((B, A))[:-18] + fila
    previsto = predecir(tmp_path, {BASE: plugin(lista_binaria(original)), NOR: plugin(bloque((B,)), (BASE,))})
    cabecera = esperado((A, B)).split(b"GRUP", 1)[0]
    assert coincide(tmp_path, previsto, cabecera + lista_binaria(esperado_lvlo))
    distinto = esperado_lvlo[:-1] + bytes([esperado_lvlo[-1] ^ 1])
    assert not coincide(tmp_path, previsto, cabecera + lista_binaria(distinto))


def test_bytes_auxiliares_solos_no_crean_un_conflicto(tmp_path: Path) -> None:
    cambio = campos((A,))[:-2] + b"xy"
    with pytest.raises(ValueError, match="no hay diferencias"):
        predecir(tmp_path, {BASE: plugin(bloque((A,))), NOR: plugin(lista_binaria(cambio), (BASE,))})
