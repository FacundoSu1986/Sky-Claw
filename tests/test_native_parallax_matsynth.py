"""Pares de MatSynth para calibrar, sin descargar ni redistribuir imágenes en las pruebas."""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from sky_claw.local.native_parallax.bench import matsynth as banco
from sky_claw.local.native_parallax.decode import ConvencionNormal, NormalDecoder


def _sha(datos: bytes) -> str:
    return hashlib.sha256(datos).hexdigest()


def _par(tmp_path: Path, *, nombre: str = "acg_piedra_001", semilla: int = 1):
    rng = np.random.default_rng(semilla)
    normal = rng.integers(0, 256, (16, 16, 3), dtype=np.uint8)
    normal[..., 2] = 255
    altura = rng.integers(0, 65536, (16, 16), dtype=np.uint16)
    n, h = tmp_path / f"{nombre}_n.png", tmp_path / f"{nombre}_h.png"
    Image.fromarray(normal).save(n)
    Image.fromarray(altura).save(h)
    fila = json.dumps(
        {"name": nombre, "metadata": {"license": "CC0", "source": "ambientcg", "maps": ["height", "normal"]}}
    ).encode()
    origen = banco.Fuente(
        revision=banco.REVISION,
        bloque="data/test-00000-of-00008.parquet",
        indice=semilla,
        material=nombre,
        sha256_fila=_sha(fila),
        sha256_normal=_sha(n.read_bytes()),
        sha256_altura=_sha(h.read_bytes()),
    )
    return origen, fila, n, h


@pytest.fixture
def par(tmp_path, monkeypatch):
    # Miniatura en lugar de ocupar más de un GiB en cada ejemplo. La reducción sigue siendo por cuatro.
    monkeypatch.setattr(banco, "_LADO_ORIGINAL", 16)
    return _par(tmp_path)


def test_el_tamano_real_y_la_revision_son_explicitos(tmp_path):
    assert banco.REVISION == "5d5c84bbaf19fbdf64c617073a719e97082f6202"
    assert banco.SHA256_FICHA == "aa1b488bc8e4891a5db50fda7e912fbedec18924dd021a6af79de7841d05eea4"
    assert banco._LADO_ORIGINAL == 4096
    with pytest.raises(banco.MuestraInvalidaError, match="4096"):
        banco.preparar(*_par(tmp_path))


def test_usa_opengl_y_promedia_vectores_unitarios_antes_de_renormalizar(par):
    origen, fila, normal, altura = par
    muestra = banco.preparar(*par)
    dec = NormalDecoder(source_convention=ConvencionNormal.OPENGL).decode(normal)
    with Image.open(altura) as imagen:
        referencia = np.asarray(imagen).astype(np.float64) / 65535
    assert muestra.registro.fuente == origen
    assert muestra.normal.shape == (4, 4, 3)
    assert muestra.altura.shape == (4, 4)
    assert muestra.normal.dtype == muestra.altura.dtype == np.float64
    assert not muestra.normal.flags.writeable and not muestra.altura.flags.writeable
    for y, x in np.ndindex(4, 4):
        area = np.s_[4 * y : 4 * y + 4, 4 * x : 4 * x + 4]
        promedio = dec.normal[area].mean(axis=(0, 1))
        np.testing.assert_allclose(muestra.normal[y, x], promedio / np.linalg.norm(promedio), atol=1e-14)
        assert muestra.altura[y, x] == np.float32(referencia[area].mean())
    assert muestra.registro.sha256_normal_reducida == _sha(muestra.normal.astype("<f8").tobytes())
    assert muestra.registro.sha256_altura_reducida == _sha(muestra.altura.astype("<f8").tobytes())


@pytest.mark.parametrize("licencia", ["CC BY-NC-ND 2.0", "CC-BY", "cc0", "CC0 ", None, 0, ["CC0"]])
def test_solo_se_admite_cc0_exacta_antes_de_abrir_imagenes(par, licencia):
    src, fila, _, _ = par
    datos = json.loads(fila)
    datos["metadata"]["license"] = licencia
    otra = json.dumps(datos).encode()
    with pytest.raises(banco.MuestraInvalidaError, match="CC0"):
        banco.preparar(dataclasses.replace(src, sha256_fila=_sha(otra)), otra, Path("ausente"), Path("ausente"))


@pytest.mark.parametrize(
    "anomalia", ["sin_licencia", "mezcla", "sin_altura", "otra_fila", "doble", "no_finito", "sin_metadatos", "rota"]
)
def test_rechaza_evidencia_confusa_aun_con_la_huella_correspondiente(par, anomalia):
    src, fila, n, h = par
    datos = json.loads(fila)
    if anomalia == "sin_licencia":
        del datos["metadata"]["license"]
    elif anomalia == "mezcla":
        datos["metadata"]["source"] = "matsynth"
    elif anomalia == "sin_altura":
        datos["metadata"]["maps"] = ["normal", "displacement"]
    elif anomalia == "otra_fila":
        datos["name"] = "otro"
    elif anomalia == "sin_metadatos":
        datos["metadata"] = None
    elif anomalia == "no_finito":
        datos["otro"] = float("nan")
    nueva = json.dumps(datos).encode()
    if anomalia == "doble":
        nueva = nueva.replace(b'"license":', b'"license": "otra", "license":')
    if anomalia == "rota":
        nueva = b"{"
    with pytest.raises(banco.MuestraInvalidaError):
        banco.preparar(dataclasses.replace(src, sha256_fila=_sha(nueva)), nueva, n, h)


@pytest.mark.parametrize("campo", ["sha256_fila", "sha256_normal", "sha256_altura"])
def test_una_huella_ajena_invalida_todo_el_par(par, campo):
    src, fila, n, h = par
    with pytest.raises(banco.MuestraInvalidaError):
        banco.preparar(dataclasses.replace(src, **{campo: "e" * 64}), fila, n, h)


@pytest.mark.parametrize(
    ("campo", "valor"),
    [
        ("revision", "f" * 40),
        ("bloque", "../test.parquet"),
        ("bloque", "data/train-00431-of-00431.parquet"),
        ("bloque", "data/test-00001-of-00009.parquet"),
        ("indice", -1),
        ("indice", True),
        ("material", ""),
        ("sha256_normal", "A" * 64),
        ("sha256_fila", "a" * 63),
        ("sha256_altura", 0),
    ],
)
def test_no_admite_origen_ambiguo(par, campo, valor):
    with pytest.raises(banco.MuestraInvalidaError):
        dataclasses.replace(par[0], **{campo: valor})


@pytest.mark.parametrize(("campo", "modo"), [("normal", "L"), ("altura", "L"), ("normal", "RGBA"), ("altura", "RGB")])
def test_un_formato_incorrecto_no_se_convierte_en_silencio(par, campo, modo):
    src, fila, n, h = par
    ruta = n if campo == "normal" else h
    Image.new(modo, (16, 16)).save(ruta)
    with pytest.raises(banco.MuestraInvalidaError):
        banco.preparar(dataclasses.replace(src, **{"sha256_" + campo: _sha(ruta.read_bytes())}), fila, n, h)


def test_un_promedio_sin_direccion_no_se_acepta_como_normal(par):
    src, fila, n, h = par
    pixeles = np.zeros((16, 16, 3), dtype=np.uint8)
    pixeles[::2] = 255
    Image.fromarray(pixeles).save(n)
    with pytest.raises(banco.MuestraInvalidaError):
        banco.preparar(dataclasses.replace(src, sha256_normal=_sha(n.read_bytes())), fila, n, h)


def test_huella_del_corpus_independiente_del_orden_e_incluye_derivados_y_version(par, tmp_path, monkeypatch):
    a = banco.preparar(*par).registro
    b = banco.preparar(*_par(tmp_path, nombre="acg_otro", semilla=2)).registro
    huella = banco.huella_corpus([a, b])
    assert huella == banco.huella_corpus(iter([b, a]))
    for campo in ("sha256_normal_reducida", "sha256_altura_reducida"):
        assert huella != banco.huella_corpus([a, dataclasses.replace(b, **{campo: "a" * 64})])
    monkeypatch.setattr(banco, "VERSION_REDUCCION", "siguiente")
    assert huella != banco.huella_corpus([a, b])


def test_cada_material_y_cada_imagen_se_cuentan_solo_una_vez(par, tmp_path):
    a = banco.preparar(*par).registro
    b = banco.preparar(*_par(tmp_path, nombre="acg_otro", semilla=2)).registro
    with pytest.raises(banco.MuestraInvalidaError):
        banco.huella_corpus([])
    for campo in ("material", "indice", "sha256_fila", "sha256_normal", "sha256_altura"):
        repetida = dataclasses.replace(b.fuente, **{campo: getattr(a.fuente, campo)})
        with pytest.raises(banco.MuestraInvalidaError):
            banco.huella_corpus([a, dataclasses.replace(b, fuente=repetida)])
    for campo in ("sha256_normal_reducida", "sha256_altura_reducida"):
        with pytest.raises(banco.MuestraInvalidaError):
            banco.huella_corpus([a, dataclasses.replace(b, **{campo: getattr(a, campo)})])


def test_seleccionar_no_cuenta_repeticiones_y_prioriza_el_orden_predeclarado(par, tmp_path):
    # Primero las reservadas. La última comparte solo la altura del segundo caso, ya excluido.
    primera = banco.preparar(*par).registro
    otra = banco.preparar(*_par(tmp_path, nombre="acg_otra", semilla=2)).registro
    elim = dataclasses.replace(otra, sha256_normal_reducida=primera.sha256_normal_reducida)
    ultima = banco.preparar(*_par(tmp_path, nombre="acg_ultima", semilla=3)).registro
    ultima = dataclasses.replace(ultima, sha256_altura_reducida=elim.sha256_altura_reducida)
    unicas, repeticiones = banco.seleccionar(iter([primera, elim, ultima]))
    assert unicas == (primera, ultima)
    assert repeticiones == (banco.Repeticion(elim, primera, "normal reducida"),)
    assert banco.seleccionar([elim, primera, ultima])[0] == (elim,)
    assert banco.huella_corpus(unicas)
    with pytest.raises(banco.MuestraInvalidaError, match="normal reducida"):
        banco.huella_corpus([primera, elim, ultima])


def test_toda_identidad_repetida_se_registra_antes_de_medir(par, tmp_path):
    a = banco.preparar(*par).registro
    b = banco.preparar(*_par(tmp_path, nombre="acg_otra", semilla=2)).registro
    for campo, etiqueta in (
        ("material", "material"),
        ("indice", "fila"),
        ("sha256_fila", "metadatos"),
        ("sha256_normal", "normal"),
        ("sha256_altura", "altura"),
        ("sha256_normal_reducida", "normal reducida"),
        ("sha256_altura_reducida", "altura reducida"),
    ):
        if campo.endswith("reducida"):
            otro = dataclasses.replace(b, **{campo: getattr(a, campo)})
        else:
            valor = getattr(a.fuente, campo)
            if campo == "material":
                valor = valor.upper()
            otro = dataclasses.replace(b, fuente=dataclasses.replace(b.fuente, **{campo: valor}))
        unicas, rep = banco.seleccionar([a, otro])
        assert unicas == (a,)
        assert rep == (banco.Repeticion(otro, a, etiqueta),)
        with pytest.raises(banco.MuestraInvalidaError, match=etiqueta):
            banco.huella_corpus([a, otro])
    with pytest.raises(banco.MuestraInvalidaError):
        banco.seleccionar([])


def test_medir_las_imagenes_usa_la_misma_integracion_que_el_lote(par):
    from sky_claw.local.native_parallax.experiments import calibracion, medicion
    from sky_claw.local.native_parallax.integrate import Bordes

    muestra = banco.preparar(*par)
    resultado = calibracion.medir(*par)
    assert resultado.registro == muestra.registro
    assert resultado.medicion == medicion.medir_textura(
        muestra.normal,
        caso=par[0].material,
        escenario="matsynth_1024",
        es_control_negativo=False,
        altura_verdadera=muestra.altura,
        bordes=Bordes.PERIODICOS,
    )


def test_dos_campos_planos_no_se_cuentan_como_un_relieve_recuperado_sin_error(par):
    from sky_claw.local.native_parallax.experiments import calibracion, revision

    src, fila, n, h = par
    Image.new("RGB", (16, 16), (128, 128, 255)).save(n)
    Image.new("I;16", (16, 16), 21564).save(h)
    src = dataclasses.replace(src, sha256_normal=_sha(n.read_bytes()), sha256_altura=_sha(h.read_bytes()))
    resultado = calibracion.medir(src, fila, n, h)
    assert resultado.medicion.error_de_altura is None
    assert revision.es_mala(resultado.medicion, tolerancia_de_altura=0.05)


def test_rgb_de_16_bits_no_se_acepta_como_8_por_la_conversion_de_pillow(par):
    import struct
    import zlib

    src, fila, n, h = par

    def seccion(nombre, datos):
        return struct.pack(">I", len(datos)) + nombre + datos + struct.pack(">I", zlib.crc32(nombre + datos))

    # PNG válido RGB de 16 bits con canales no representables sin redondear.
    cabecera = struct.pack(">2I5B", 16, 16, 16, 2, 0, 0, 0)
    pixeles = (b"\0" + struct.pack(">3H", 32877, 32903, 65535) * 16) * 16
    n.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + seccion(b"IHDR", cabecera)
        + seccion(b"IDAT", zlib.compress(pixeles))
        + seccion(b"IEND", b"")
    )
    with Image.open(n) as im:
        assert im.mode == "RGB"
    with pytest.raises(banco.MuestraInvalidaError):
        banco.preparar(dataclasses.replace(src, sha256_normal=_sha(n.read_bytes())), fila, n, h)
