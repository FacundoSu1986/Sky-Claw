"""NP-D2. Selector, congelado y candado de la reserva. No necesita torch."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from sky_claw.local.native_parallax.experiments import seleccion
from sky_claw.local.native_parallax.research import np_d2_corpus as corpus
from sky_claw.local.native_parallax.research import run_np_d2 as ensayo
from tests._entrenamiento_manual import solo_entrenamiento_manual


def _medicion(i: int, azar: np.random.Generator, *, dificil: float) -> dict[str, Any]:
    """El error real crece con ``q`` y el resto de los rasgos es ruido."""
    rasgos = {k: float(azar.uniform(0.01, 1)) for k in ensayo.RASGOS_LOGARITMICOS}
    rasgos |= {k: float(azar.normal()) for k in ensayo.RASGOS_LINEALES}
    rasgos["q"] = dificil
    # El RMSE normalizado real nunca supera uno. Saturar el ruido conserva la etiqueta de cada caso.
    error = min(1.0, 0.05 * math.exp(dificil))
    return {"material": f"Mat{i:04d}", "base": 0.1, "red": error, "rasgos": rasgos}


def _muestra(n: int, semilla: int, inicio: int = 0) -> list[dict[str, Any]]:
    azar = np.random.default_rng(semilla)
    return [_medicion(inicio + i, azar, dificil=float(azar.normal(0.3, 1))) for i in range(n)]


def _selector_fijo() -> dict[str, list[float]]:
    """La muestra sintética define la dificultad como q. El puntaje solo debe conservar ese orden."""
    rasgos = (*ensayo.RASGOS_LOGARITMICOS, *ensayo.RASGOS_LINEALES)
    return {
        "media": [0.0] * len(rasgos),
        "desvio": [1.0] * len(rasgos),
        "pesos": [0.0, *(float(k == "q") for k in rasgos)],
    }


@pytest.fixture
def selector_fijo(monkeypatch: pytest.MonkeyPatch) -> None:
    """Congelar y validar cortes sigue recorriendo los pliegues sin estimar coeficientes."""
    monkeypatch.setattr(ensayo, "ajustar_selector", lambda x, malo: _selector_fijo())


@solo_entrenamiento_manual
def test_el_selector_ordena_y_su_gradiente_se_anula() -> None:
    muestra = _muestra(400, 0)
    x = ensayo._matriz(muestra)
    malo = np.array([m["red"] > 0.05 for m in muestra], dtype=float)
    s = ensayo.ajustar_selector(x, malo, penalizacion=3.0)
    p = ensayo.puntuar(s, x)
    assert p[malo == 0].mean() < 0.2 < 0.8 < p[malo == 1].mean()
    z = (x - np.asarray(s["media"])) / np.asarray(s["desvio"])
    np.testing.assert_allclose(z.T @ (p - malo) + 3.0 * np.asarray(s["pesos"][1:]), 0, atol=1e-6)
    assert abs((p - malo).sum()) < 1e-6


def test_puntuar_con_coeficientes_fijos_conserva_el_orden_y_la_escala() -> None:
    azar = np.random.default_rng(20)
    muestra = [_medicion(i, azar, dificil=q) for i, q in enumerate((-math.log(3), 0.0, math.log(3)))]
    np.testing.assert_allclose(ensayo.puntuar(_selector_fijo(), ensayo._matriz(muestra)), [0.25, 0.5, 0.75])


def test_los_puntajes_de_desarrollo_no_usan_la_propia_familia(monkeypatch: pytest.MonkeyPatch) -> None:
    muestra = _muestra(200, 1)
    vistos: list[int] = []

    def espia(x: np.ndarray, malo: np.ndarray) -> dict[str, list[float]]:
        vistos.append(len(x))
        return _selector_fijo()

    monkeypatch.setattr(ensayo, "ajustar_selector", espia)
    ensayo.puntajes_fuera_de_pliegue(muestra)
    assert len(vistos) == 5 and sum(200 - v for v in vistos) == 200


@pytest.mark.usefixtures("selector_fijo")
def test_congelar_elige_un_corte_aprobado_y_no_ve_la_reserva() -> None:
    c = ensayo.congelar(_muestra(1200, 2), _muestra(400, 3, 5000), 700)
    aprobados = [r for r in c["recorrido"] if r["aprobado"]]
    assert c["corte"] in [r["corte"] for r in aprobados]
    assert all(r["cota"] <= 0.05 for r in aprobados)
    assert max(r["corte"] for r in aprobados) == c["corte_mas_permisivo"]
    assert all(r["revision"] == pytest.approx(1 - r["aceptados"] / 1600) for r in c["recorrido"])
    # Con esta mezcla de casos difíciles solo se puede aceptar una parte: cumple el error y no la revisión.
    assert min(r["revision"] for r in aprobados) > 0.15 and c["apto_para_reserva"] is False


def test_solo_es_apto_si_un_mismo_corte_cumple_las_dos_metas() -> None:
    casos = [seleccion.Caso(f"m{i}", i / 1000, i >= 900) for i in range(1000)]
    c = ensayo.elegir_corte(casos, [0.1, 0.3, 0.6, 0.87, 0.95], 700)
    assert c["apto_para_reserva"] is True
    elegido = next(r for r in c["recorrido"] if r["corte"] == c["corte"])
    assert elegido["revision"] <= 0.15 and elegido["cota"] <= 0.05
    assert ensayo.elegir_corte(casos, [0.1, 0.3, 0.6], 700)["apto_para_reserva"] is False


@pytest.mark.usefixtures("selector_fijo")
def test_congelar_sin_senal_no_ofrece_corte() -> None:
    azar = np.random.default_rng(4)
    muestra = _muestra(600, 5)
    for m in muestra:
        m["red"] = 0.2 if azar.random() < 0.7 else 0.01
    c = ensayo.congelar(muestra[:450], muestra[450:], 700)
    assert c["corte"] is None and c["corte_mas_permisivo"] is None


def test_probabilidad_de_confirmar() -> None:
    assert ensayo.probabilidad_de_confirmar(0, 0, 100, 700) == 0
    # 50 aceptados esperados en la reserva: ni con cero errores se llega a la cota del 5 %.
    assert ensayo.probabilidad_de_confirmar(0, 100, 1400, 700) == 0
    assert 0.9 < ensayo.probabilidad_de_confirmar(0, 1000, 1400, 700) <= 1
    assert ensayo.probabilidad_de_confirmar(5, 200, 1000, 700) < ensayo.probabilidad_de_confirmar(1, 200, 1000, 700)


def _argumentos(tmp_path: Path, **cambios: Any) -> argparse.Namespace:
    base = {
        "salida": tmp_path / "medicion.json",
        "pesos": tmp_path,
        "dispositivo": "cpu",
        "grupo": "reserva",
        "congelado": None,
        "datos": tmp_path,
        "registro": tmp_path / "registro.json",
        "parte": 0,
        "partes": 1,
    }
    return argparse.Namespace(**(base | cambios))


def test_la_reserva_exige_el_candidato_congelado(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ensayo, "_cargar_redes", lambda *_: ([], {"pliegue-0.pt": "a" * 64}, True))
    with pytest.raises(SystemExit, match="congelado"):
        ensayo._orden_medir(_argumentos(tmp_path))
    otro = tmp_path / "candidato.json"
    otro.write_text(json.dumps({"pesos": {"pliegue-0.pt": "b" * 64}}), encoding="utf-8")
    with pytest.raises(SystemExit, match="no son las del candidato"):
        ensayo._orden_medir(_argumentos(tmp_path, congelado=otro))
    # Mismas redes, pero ya falló una meta con los datos previos: gastar la reserva no cambiaría la decisión.
    otro.write_text(json.dumps({"pesos": {"pliegue-0.pt": "a" * 64}, "apto_para_reserva": False}), encoding="utf-8")
    with pytest.raises(SystemExit, match="ya incumple"):
        ensayo._orden_medir(_argumentos(tmp_path, congelado=otro))


def _reserva_medible(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Un candidato apto y una reserva de dos materiales, sin torch. Devuelve qué materiales se leyeron."""
    leidos: list[str] = []

    def leer(ruta: Path) -> str:
        leidos.append(ruta.stem)
        return ruta.stem

    monkeypatch.setattr(ensayo, "_cargar_redes", lambda *_: ([], {"pliegue-0.pt": "a" * 64}, True))
    monkeypatch.setattr(ensayo, "_dino", lambda *_: None)
    monkeypatch.setattr(corpus, "leer", leer)
    medida = {k: v for k, v in _medicion(0, np.random.default_rng(0), dificil=-5).items() if k != "material"}
    monkeypatch.setattr(ensayo, "medir_material", lambda *_, **__: medida)
    columnas = ["nombre", "grupo", "bloque", "indice", "huella", "huella_4k"]
    filas = [[n, "reserva", -1, -1, n * 64, n * 64] for n in "ab"]
    (tmp_path / "registro.json").write_text(json.dumps({"materiales": {"columnas": columnas, "filas": filas}}))
    for n in "ab":
        (tmp_path / f"{n}.npz").touch()
    selector = _selector_fijo()
    for nombre, corte in (("uno", 0.9), ("dos", 0.8)):
        candidato = {"pesos": {"pliegue-0.pt": "a" * 64}, "apto_para_reserva": True, "corte": corte}
        (tmp_path / f"{nombre}.json").write_text(json.dumps(candidato | {"selector": selector}), encoding="utf-8")
    return leidos


def test_la_reserva_queda_atada_al_primer_candidato_que_la_abre(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otro candidato, aunque solo cambie el corte, no la vuelve a leer con ningún nombre de salida ni carpeta."""
    leidos = _reserva_medible(tmp_path, monkeypatch)
    uno, dos = tmp_path / "uno.json", tmp_path / "dos.json"
    ensayo._orden_medir(_argumentos(tmp_path, congelado=uno))
    assert leidos == ["a", "b"]
    marca = tmp_path / "registro.reserva-abierta.json"
    assert json.loads(marca.read_text(encoding="utf-8"))["candidato"] == ensayo.huella_de(json.loads(uno.read_text()))
    with pytest.raises(SystemExit, match="otro candidato"):
        ensayo._orden_medir(_argumentos(tmp_path, congelado=dos, salida=tmp_path / "otra.json"))
    assert leidos == ["a", "b"]
    # El mismo candidato da los mismos números: puede retomar una medición cortada.
    ensayo._orden_medir(_argumentos(tmp_path, congelado=uno, salida=tmp_path / "otra.json"))
    marca.write_text("", encoding="utf-8")
    with pytest.raises(SystemExit, match="ilegible"):
        ensayo._orden_medir(_argumentos(tmp_path, congelado=uno, salida=tmp_path / "tercera.json"))


def test_un_corte_al_guardar_no_impide_repetir_la_medicion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _reserva_medible(tmp_path, monkeypatch)
    argumentos, original = _argumentos(tmp_path, congelado=tmp_path / "uno.json"), Path.write_text

    def cortar(ruta: Path, texto: str, **k: Any) -> int:
        original(ruta, texto[: len(texto) // 2], **k)
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(Path, "write_text", cortar)
        with pytest.raises(KeyboardInterrupt):
            ensayo._orden_medir(argumentos)
    assert not argumentos.salida.exists()
    ensayo._orden_medir(argumentos)
    assert len(json.loads(argumentos.salida.read_text(encoding="utf-8"))["filas"]) == 2


def test_evaluar_exige_la_reserva_completa_y_el_mismo_candidato(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _reserva_medible(tmp_path, monkeypatch)
    orden = ["--registro", str(tmp_path / "registro.json"), "evaluar", "--mediciones", str(tmp_path / "medicion.json")]
    ensayo._orden_medir(_argumentos(tmp_path, congelado=tmp_path / "uno.json"))
    ensayo.main([*orden, "--congelado", str(tmp_path / "uno.json")])
    assert json.loads(capsys.readouterr().out.partition("\n")[2])["total"] == 2
    with pytest.raises(SystemExit, match="candidato"):
        ensayo.main([*orden, "--congelado", str(tmp_path / "dos.json")])
    with pytest.raises(SystemExit, match="una vez cada material"):
        ensayo.main([*orden, str(tmp_path / "medicion.json"), "--congelado", str(tmp_path / "uno.json")])


@pytest.mark.usefixtures("selector_fijo")
@pytest.mark.parametrize(
    ("cambio", "motivo"),
    [
        ({"pesos": {"pliegue-0.pt": "b" * 64}}, "pesos"),
        ({"entradas": "np-d2.v1"}, "entradas"),
        ({"grupo": "calibracion"}, "grupo"),
        ({"filas": []}, "una vez cada material"),
    ],
)
def test_congelar_rechaza_mediciones_de_otras_redes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cambio: dict[str, Any], motivo: str
) -> None:
    """Si las redes se reentrenan después de medir, el corte viejo no vale para las nuevas."""
    monkeypatch.setattr(ensayo, "_cargar_redes", lambda *_: ([], {"pliegue-0.pt": "a" * 64}, True))
    muestras = {"desarrollo": _muestra(300, 2), "calibracion": _muestra(60, 3, 5000)}
    columnas = ["nombre", "grupo", "bloque", "indice", "huella", "huella_4k"]
    filas = [[m["material"], g, -1, -1, m["material"], ""] for g, v in muestras.items() for m in v]
    (tmp_path / "registro.json").write_text(json.dumps({"materiales": {"columnas": columnas, "filas": filas}}))
    for grupo, muestra in muestras.items():
        documento = {"entradas": ensayo.VERSION_DE_LAS_ENTRADAS, "grupo": grupo, "filas": muestra}
        documento["pesos"] = {"pliegue-0.pt": "a" * 64}
        (tmp_path / f"{grupo}.json").write_text(json.dumps(documento), encoding="utf-8")
    orden = ["--registro", str(tmp_path / "registro.json"), "congelar", "--pesos", str(tmp_path)]
    orden += [x for g in muestras for x in (f"--{g}", str(tmp_path / f"{g}.json"))]
    ensayo.main([*orden, "--salida", str(tmp_path / "candidato.json")])
    assert (tmp_path / "candidato.json").exists()
    bueno = json.loads((tmp_path / "desarrollo.json").read_text(encoding="utf-8"))
    (tmp_path / "desarrollo.json").write_text(json.dumps(bueno | cambio), encoding="utf-8")
    with pytest.raises(SystemExit, match=motivo):
        ensayo.main([*orden, "--salida", str(tmp_path / "otro.json")])
    assert not (tmp_path / "otro.json").exists()


def test_no_se_mide_dos_veces_la_misma_salida(tmp_path: Path) -> None:
    (tmp_path / "medicion.json").write_text("[]", encoding="utf-8")
    with pytest.raises(SystemExit, match="una sola vez"):
        ensayo._orden_medir(_argumentos(tmp_path))


def _registro_con_mediciones(tmp_path: Path) -> Path:
    ruta = tmp_path / "registro.json"
    tabla = {"columnas": ["material", "base", "red", "puntaje"], "filas": [["A", 0.1, 0.04, 0.2], ["B", 0.2, 0.3, 0.9]]}
    ruta.write_text(json.dumps({"mediciones": {"calibracion": tabla}}), encoding="utf-8")
    return ruta


@pytest.mark.parametrize(("red", "codigo"), [(0.0405, None), (0.045, 1)])
def test_comparar_con_lo_registrado(tmp_path: Path, red: float, codigo: int | None) -> None:
    medicion = tmp_path / "windows.json"
    medicion.write_text(json.dumps({"filas": [{"material": "A", "base": 0.1, "red": red}]}), encoding="utf-8")
    orden = ["--registro", str(_registro_con_mediciones(tmp_path)), "comparar", "--mediciones", str(medicion)]
    if codigo is None:
        ensayo.main(orden)
    else:
        with pytest.raises(SystemExit) as salida:
            ensayo.main(orden)
        assert salida.value.code == codigo


@pytest.mark.parametrize("campo", ["base", "red"])
@pytest.mark.parametrize("valor", [math.nan, math.inf, -math.inf, -0.1, 1.1, False])
def test_comparar_rechaza_errores_invalidos_de_ambos_lados(tmp_path: Path, campo: str, valor: float) -> None:
    """Un NaN hasta puede ocultar un error real en el máximo, según su posición."""
    registro = _registro_con_mediciones(tmp_path)
    medicion = tmp_path / "windows.json"
    orden = ["--registro", str(registro), "comparar", "--mediciones", str(medicion)]
    fila = {"material": "A", "base": 0.1, "red": 0.04}
    medicion.write_text(json.dumps({"filas": [fila | {campo: valor}]}), encoding="utf-8")
    with pytest.raises(SystemExit, match="inválido"):
        ensayo.main(orden)
    medicion.write_text(json.dumps({"filas": [fila]}), encoding="utf-8")
    datos = json.loads(registro.read_text(encoding="utf-8"))
    datos["mediciones"]["calibracion"]["filas"][0][1 if campo == "base" else 2] = valor
    registro.write_text(json.dumps(datos), encoding="utf-8")
    with pytest.raises(SystemExit, match="inválido"):
        ensayo.main(orden)


@pytest.mark.parametrize("tolerancia", ["nan", "inf", "-1"])
def test_comparar_exige_tolerancia_finita_no_negativa(tmp_path: Path, tolerancia: str) -> None:
    medicion = tmp_path / "windows.json"
    medicion.write_text('{"filas": [{"material": "A", "base": 0.1, "red": 0.45}]}', encoding="utf-8")
    orden = ["--registro", str(_registro_con_mediciones(tmp_path)), "comparar", "--mediciones", str(medicion)]
    with pytest.raises(SystemExit, match="tolerancia"):
        ensayo.main([*orden, "--tolerancia", tolerancia])


@pytest.mark.parametrize("grupo", sorted(corpus.GRUPOS))
@pytest.mark.parametrize("campo", ["base", "red"])
def test_ningun_grupo_admite_un_error_no_finito(tmp_path: Path, grupo: str, campo: str) -> None:
    """La entrada común a congelar y evaluar rechaza las medidas antes de ajustar o contar aciertos."""
    registro = tmp_path / "registro.json"
    columnas = ["nombre", "grupo", "bloque", "indice", "huella", "huella_4k"]
    datos = {"columnas": columnas, "filas": [["A", grupo, -1, -1, "a" * 64, "b" * 64]]}
    registro.write_text(json.dumps({"materiales": datos}), encoding="utf-8")
    medicion = tmp_path / "medida.json"
    fila = {"material": "A", "base": 0.01, "red": 0.02} | {campo: math.nan}
    documento = {"entradas": ensayo.VERSION_DE_LAS_ENTRADAS, "grupo": grupo, "filas": [fila]}
    medicion.write_text(json.dumps(documento), encoding="utf-8")
    with pytest.raises(SystemExit, match="inválido"):
        ensayo._leer_mediciones([medicion], registro, grupo=grupo)


def test_un_error_no_finito_no_es_un_acierto_del_selector() -> None:
    with pytest.raises(SystemExit, match="inválido"):
        ensayo._casos([{"material": "A", "red": math.nan}], [0.0])


@pytest.mark.parametrize("lado", ["altura", "referencia"])
def test_un_campo_no_finito_no_se_normaliza_a_ceros(lado: str) -> None:
    altura = np.zeros((64, 64))
    altura[0, 0] = 1.0
    danada = altura.copy()
    danada[0, 1] = np.nan
    campos = (danada, altura) if lado == "altura" else (altura, danada)
    with pytest.raises(ValueError, match="finit"):
        ensayo._rmse(*campos)


@pytest.mark.parametrize("apto", ["false", 1])
def test_una_marca_ambigua_no_abre_la_reserva(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, apto: object) -> None:
    lecturas = _reserva_medible(tmp_path, monkeypatch)
    ruta = tmp_path / "uno.json"
    candidato = json.loads(ruta.read_text(encoding="utf-8"))
    ruta.write_text(json.dumps(candidato | {"apto_para_reserva": apto}), encoding="utf-8")
    with pytest.raises(SystemExit, match="apto_para_reserva"):
        ensayo._orden_medir(_argumentos(tmp_path, congelado=ruta))
    assert lecturas == []
    assert not list(tmp_path.glob("*.reserva-abierta.json"))


@pytest.mark.parametrize("extension", ["json", "npz"])
def test_al_guardar_no_se_pisa_un_temporal_ajeno(tmp_path: Path, extension: str) -> None:
    ruta = tmp_path / f"material.{extension}"
    ajeno = tmp_path / f"tmp_{ruta.name}"
    ajeno.write_bytes(b"ajeno")
    if extension == "json":
        ensayo._guardar_json(ruta, {"candidato": True})
        assert json.loads(ruta.read_text(encoding="utf-8")) == {"candidato": True}
    else:
        normal = np.ones((2, 2, 3))
        altura = np.ones((2, 2))
        corpus.guardar(ruta, corpus.Campos(normal, altura, normal.astype(np.uint8), altura))
        np.testing.assert_array_equal(corpus.leer(ruta).altura, altura)
    assert ajeno.read_bytes() == b"ajeno"


def test_si_otro_publico_el_json_no_se_reemplaza(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ruta = tmp_path / "medicion.json"
    escribir = Path.write_text

    def intercalar(temporal: Path, texto: str, **opciones: Any) -> int:
        cantidad = escribir(temporal, texto, **opciones)
        escribir(ruta, "primera", encoding="utf-8")
        return cantidad

    monkeypatch.setattr(Path, "write_text", intercalar)
    with pytest.raises(FileExistsError):
        ensayo._guardar_json(ruta, {"otro": True})
    assert ruta.read_text(encoding="utf-8") == "primera"


def test_evaluar_tambien_exige_aptitud_explicita(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _reserva_medible(tmp_path, monkeypatch)
    ruta = tmp_path / "uno.json"
    candidato = json.loads(ruta.read_text(encoding="utf-8"))
    ruta.write_text(json.dumps(candidato | {"apto_para_reserva": "false"}), encoding="utf-8")
    orden = ["--registro", str(tmp_path / "registro.json"), "evaluar", "--congelado", str(ruta)]
    with pytest.raises(SystemExit, match="apto_para_reserva"):
        ensayo.main([*orden, "--mediciones", str(tmp_path / "sin_leer.json")])


def test_comparar_sin_materiales_en_comun_no_es_un_exito(tmp_path: Path) -> None:
    medicion = tmp_path / "windows.json"
    medicion.write_text('{"filas": []}', encoding="utf-8")
    with pytest.raises(SystemExit, match="Ningún material"):
        ensayo.main(["--registro", str(_registro_con_mediciones(tmp_path)), "comparar", "--mediciones", str(medicion)])


@pytest.fixture
def materiales_de_pareja(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Registro mínimo con un material por grupo y una descarga simulada. Devuelve los nombres descargados."""
    pedidos: list[str] = []
    n = corpus.LADO
    onda = np.broadcast_to(np.sin(2 * np.pi * np.arange(n) / n), (n, n)).astype(np.float32)
    normal = np.zeros((n, n, 3), dtype=np.float32)
    normal[..., 2] = 1

    def bajar(material: corpus.Material) -> corpus.Campos:
        pedidos.append(material.nombre)
        return corpus.Campos(normal, onda + 1, np.full((n, n, 3), 90, dtype=np.uint8), 2 * onda)

    monkeypatch.setattr(corpus, "adquirir_ambientcg", bajar)
    columnas = ["nombre", "grupo", "bloque", "indice", "huella", "huella_4k"]
    filas = [[f"X{i:03d}", g, -1, -1, str(i) * 64, str(i) * 64] for i, g in enumerate(corpus.GRUPOS)]
    (tmp_path / "registro.json").write_text(json.dumps({"materiales": {"columnas": columnas, "filas": filas}}))
    return pedidos


def _pareja(tmp_path: Path, material: str) -> None:
    ensayo.main(
        ["--registro", str(tmp_path / "registro.json"), "pareja", "--material", material]
        + ["--datos", str(tmp_path / "datos"), "--salida", str(tmp_path / material)]
    )


def test_pareja_escribe_el_integrador_y_la_referencia_del_mismo_material(
    tmp_path: Path, materiales_de_pareja: list[str]
) -> None:
    material = next(f"X{i:03d}" for i, g in enumerate(corpus.GRUPOS) if g == "desarrollo")
    _pareja(tmp_path, material)
    salida = tmp_path / material
    nombres = {"integrador.dds", "referencia.dds", "color.png", "normal.png", "informe.json"}
    assert {p.name for p in salida.iterdir()} == nombres
    assert (salida / "integrador.dds").read_bytes() == (salida / "referencia.dds").read_bytes()
    informe = json.loads((salida / "informe.json").read_text(encoding="utf-8"))
    assert informe["error"] == pytest.approx(0, abs=1e-6)
    assert informe["correlacion"] == pytest.approx(1, abs=1e-6)


def test_la_normal_de_pareja_conserva_rgb_al_generar_mips(tmp_path: Path, materiales_de_pareja: list[str]) -> None:
    """Con alfa cero, el filtro por defecto de texconv deja negros los niveles menores de la normal."""
    from PIL import Image

    material = next(f"X{i:03d}" for i, g in enumerate(corpus.GRUPOS) if g == "desarrollo")
    _pareja(tmp_path, material)
    with Image.open(tmp_path / material / "normal.png") as imagen:
        normal = np.asarray(imagen)
    assert normal.shape[2] == 4 and not normal[..., 3].any() and normal[..., 2].min() == 255

    # Enumerar las conversiones de la normal. Los dos brazos del ensayo deben usar la misma normal BC7.
    guia = Path(__file__).resolve().parents[1] / "docs/operations/native_parallax_pruebas_locales.md"
    ordenes = [
        linea.split()
        for linea in guia.read_text(encoding="utf-8").splitlines()
        if "SKYCLAW_TEXCONV_EXE" in linea and "normal.png" in linea
    ]
    assert ordenes
    for orden in ordenes:
        assert "-sepalpha" in orden
        assert orden[orden.index("-f") + 1] == "BC7_UNORM"
        assert orden[orden.index("-m") + 1] == "0"
        assert orden[orden.index("-aw") + 1] == "64"


def test_pareja_no_abre_la_reserva(tmp_path: Path, materiales_de_pareja: list[str]) -> None:
    material = next(f"X{i:03d}" for i, g in enumerate(corpus.GRUPOS) if g == "reserva")
    with pytest.raises(SystemExit, match="reserva"):
        _pareja(tmp_path, material)
    with pytest.raises(SystemExit, match="registro"):
        _pareja(tmp_path, "NoExiste")
    assert materiales_de_pareja == []
    assert not (tmp_path / material).exists()
