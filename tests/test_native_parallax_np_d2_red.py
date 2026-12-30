"""NP-D2. Red periódica del ensayo. Se saltea sin torch, que no es dependencia del proyecto."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from sky_claw.local.native_parallax.integrate import PONDERACION_DEL_PRODUCTO, Bordes, integrar
from tests._entrenamiento_manual import solo_entrenamiento_manual

torch = pytest.importorskip("torch", reason="torch no es dependencia del proyecto")
from sky_claw.local.native_parallax.research import np_d2_red as red  # noqa: E402 - exige torch


def _lote(n: int = 1, lado: int = red.LADO, semilla: int = 0) -> red.Lote:
    g = torch.Generator().manual_seed(semilla)
    normal = torch.randn(n, 3, lado, lado, generator=g) * 0.3
    normal[:, 2] = normal[:, 2].abs() + 1.0
    return red.Lote(
        torch.nn.functional.normalize(normal, dim=1),
        torch.randn(n, lado, lado, generator=g),
        torch.rand(n, 3, lado, lado, generator=g),
        torch.randn(n, 768, 16, 16, generator=g),
        torch.randn(n, 768, generator=g),
        torch.rand(n, lado, lado, generator=g),
    )


def _red() -> red.RedPeriodica:
    torch.manual_seed(1)
    modelo = red.RedPeriodica(8)
    torch.nn.init.normal_(modelo.o.weight, std=0.1)
    return modelo.eval()


@pytest.mark.parametrize(("espejo", "giros"), red.SIMETRIAS)
def test_girar_la_normal_conmuta_con_integrar(espejo: bool, giros: int) -> None:
    y, x = np.mgrid[0:64, 0:64] * 2 * np.pi / 64
    p, q = 0.3 * np.cos(x + 2 * y), 0.2 * np.sin(3 * x - y)
    normal = np.dstack([-p, -q, np.ones_like(p)])
    normal /= np.linalg.norm(normal, axis=2, keepdims=True)

    def altura(n: np.ndarray) -> np.ndarray:
        return integrar(n, bordes=Bordes.PERIODICOS, ponderacion=PONDERACION_DEL_PRODUCTO).altura

    base = _lote(lado=64)
    lote = red.Lote(
        torch.from_numpy(normal).permute(2, 0, 1)[None],
        torch.from_numpy(altura(normal).copy())[None],
        base.color,
        base.mapa,
        base.resumen,
    )
    girado = red.transformar(lote, espejo, giros, (3, 5))
    nueva = altura(np.ascontiguousarray(girado.normal[0].permute(1, 2, 0).numpy()))
    np.testing.assert_allclose(nueva, girado.wls[0].numpy(), atol=1e-7 * np.ptp(nueva) + 1e-9)


@pytest.mark.parametrize(("espejo", "giros"), red.SIMETRIAS)
def test_deshacer_devuelve_la_altura_a_su_lugar(espejo: bool, giros: int) -> None:
    lote = _lote()
    assert torch.equal(red.deshacer(red.transformar(lote, espejo, giros).wls, espejo, giros), lote.wls)


def test_la_red_es_periodica() -> None:
    modelo, lote = _red(), _lote()
    # 32 píxeles es un paso entero en el nivel más profundo; en los rasgos de 16×16 equivale a 4 celdas.
    corrido = red.transformar(lote, False, 0, (4, 8))
    with torch.no_grad():
        a, qa = modelo(*red.entradas(lote), lote.mapa, lote.resumen)
        b, qb = modelo(*red.entradas(corrido), corrido.mapa, corrido.resumen)
    torch.testing.assert_close(a.roll((32, 64), (1, 2)), b, atol=2e-4, rtol=0)
    torch.testing.assert_close(qa, qb, atol=2e-4, rtol=0)


def test_una_normal_plana_no_produce_valores_no_finitos() -> None:
    lote = _lote()
    lote.normal[:] = torch.tensor([0.0, 0.0, 1.0])[None, :, None, None]
    lote.wls[:] = 0
    lote.color[:] = 0.5
    x, _ = red.entradas(lote)
    assert torch.isfinite(x).all()
    prediccion = red.predecir([_red()], lote)
    assert np.isfinite(prediccion.altura).all() and np.isfinite(list(prediccion.rasgos.values())).all()


def test_fundir_conserva_una_altura_que_la_red_no_cambia() -> None:
    y, x = np.mgrid[0:512, 0:512] * 2 * np.pi / 512
    altura = np.sin(3 * x + y) + 0.3 * np.cos(7 * y - 5 * x) + 0.05 * np.sin(128 * x + 0.4)
    reducida = altura.reshape(128, 4, 128, 4).mean((1, 3))
    fundida = red.fundir(4.0 * reducida + 7.0, altura)
    normalizar = lambda h: (h - h.min()) / np.ptp(h)  # noqa: E731 - local a la prueba
    assert np.sqrt(np.mean((normalizar(fundida) - normalizar(altura)) ** 2)) < 1e-6


@solo_entrenamiento_manual
def test_entrenar_es_reproducible_y_no_toca_los_datos() -> None:
    datos = _lote(6)
    assert datos.altura is not None
    copia = datos.altura.clone()
    receta = red.Receta(epocas=1, ancho=8, tamano_de_lote=2, semilla=3)
    a, b = (red.entrenar(datos, receta, avisar=lambda _: None) for _ in range(2))
    assert a["receta"] == b["receta"]
    assert all(torch.equal(a["pesos"][k], b["pesos"][k]) for k in a["pesos"])
    assert torch.equal(datos.altura, copia)


@solo_entrenamiento_manual
def test_entrenar_con_menos_materiales_que_un_lote_no_entrega_pesos_sin_entrenar() -> None:
    with pytest.raises(ValueError, match="al menos 4"):
        red.entrenar(_lote(3), red.Receta(epocas=1, ancho=8, tamano_de_lote=4), avisar=lambda _: None)


def test_dino_exige_la_huella_fijada(tmp_path: Path) -> None:
    ruta = tmp_path / "model.safetensors"
    ruta.write_bytes(b"\x02\x00\x00\x00\x00\x00\x00\x00{}")
    with pytest.raises(ValueError, match="huella"):
        red.DinoV2Small(ruta)


def test_aplicar_escribe_las_dos_alturas_sin_pedir_referencia(tmp_path, monkeypatch) -> None:
    """La orden para una textura suelta usa la misma cuenta que la medición y no necesita la altura real."""
    from PIL import Image

    from sky_claw.local.native_parallax.research import run_np_d2 as ensayo

    def dino(imagenes: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        n = len(imagenes)
        return torch.zeros(n, 384), torch.zeros(n, 16, 16, 384)

    y, x = np.mgrid[0:256, 0:256] / 256
    v = np.stack((-0.4 * np.cos(2 * np.pi * x), 0.4 * np.sin(4 * np.pi * y), np.ones_like(x)), axis=-1)
    v /= np.linalg.norm(v, axis=-1, keepdims=True)
    Image.fromarray(np.round((v * 0.5 + 0.5) * 255).astype(np.uint8)).save(tmp_path / "a_n.png")
    Image.fromarray(np.full((64, 64, 3), 128, dtype=np.uint8)).save(tmp_path / "a.png")
    monkeypatch.setattr(ensayo, "_dino", lambda *_: dino)
    monkeypatch.setattr(ensayo, "_cargar_redes", lambda *_: ([_red()], {"p": "0"}, True))
    argumentos = ["--normal", "a_n.png", "--color", "a.png", "--datos", ".", "--pesos", ".", "--salida", "sale"]
    completos = [a if a.startswith("--") else str(tmp_path / a) for a in argumentos]
    ensayo.main(["aplicar", *completos])
    alturas = []
    for nombre in ("integrador", "red"):
        crudo = (tmp_path / "sale" / f"{nombre}.dds").read_bytes()
        alturas.append(np.frombuffer(crudo[128 : 128 + 256 * 256], np.uint8).astype(int))
        assert alturas[-1].min() == 0 and alturas[-1].max() == 255
    assert np.abs(alturas[0] - alturas[1]).mean() > 1, "red.dds tiene que llevar la corrección de la red"
    assert "rasgos" in json.loads((tmp_path / "sale" / "informe.json").read_text(encoding="utf-8"))


def test_la_red_recibe_la_altura_integrada_a_resolucion_completa() -> None:
    """Reducir la normal antes de integrar da otra superficie: la red aprendía a reparar ese daño."""
    from sky_claw.local.native_parallax.research import np_d2_nativa as nativa
    from sky_claw.local.native_parallax.research import run_np_d2 as ensayo

    y, x = np.mgrid[0:512, 0:512] / 512
    p = 3.0 * np.cos(2 * np.pi * 90 * x) + 0.2 * np.cos(2 * np.pi * x)
    normal = np.stack((-p, np.zeros_like(p), np.ones_like(p)), axis=-1)
    normal /= np.linalg.norm(normal, axis=-1, keepdims=True)
    base = nativa.integrar(normal)

    def dino(imagenes: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        return torch.zeros(len(imagenes), 384), torch.zeros(len(imagenes), 16, 16, 384)

    lote = ensayo.preparar(normal, base, np.zeros((512, 512, 3), dtype=np.uint8), dino)
    np.testing.assert_allclose(lote.wls[0].numpy(), base.reshape(128, 4, 128, 4).mean((1, 3)), atol=1e-6)
    assert lote.altura is None


def _guardar_pliegues(carpeta: Path, indices: list[int], **cambios: object) -> None:
    from sky_claw.local.native_parallax.research import run_np_d2 as ensayo

    for k in indices:
        receta = {"ancho": 8, "con_color": True, "semilla": k}
        documento = {"receta": receta, "pesos": red.RedPeriodica(8).state_dict()}
        documento |= {"entradas": ensayo.VERSION_DE_LAS_ENTRADAS, "pliegue": k, "pliegues": len(indices)} | cambios
        torch.save({c: v for c, v in documento.items() if v is not None}, carpeta / f"pliegue-{k}.pt")


def test_no_se_cargan_redes_de_otra_version_de_las_entradas(tmp_path: Path) -> None:
    from sky_claw.local.native_parallax.research import run_np_d2 as ensayo

    _guardar_pliegues(tmp_path, [0], entradas=None)
    with pytest.raises(SystemExit, match="otra versión"):
        ensayo._cargar_redes(tmp_path, "cpu")


@pytest.mark.parametrize(
    ("indices", "cambios"),
    [([0], {"pliegues": 4}), ([0, 1, 3], {"pliegues": 4}), ([0], {"pliegue": None, "pliegues": None}), ([1, 2], {})],
)
def test_no_se_mide_con_un_juego_de_pliegues_incompleto(
    tmp_path: Path, indices: list[int], cambios: dict[str, object]
) -> None:
    """Con menos redes que pliegues, cada material caería en una red que quizá lo vio al entrenar."""
    from sky_claw.local.native_parallax.research import run_np_d2 as ensayo

    _guardar_pliegues(tmp_path, indices, **cambios)
    with pytest.raises(SystemExit, match="pliegues"):
        ensayo._cargar_redes(tmp_path, "cpu")


def test_las_redes_se_eligen_por_su_pliegue_y_no_por_el_orden_de_los_archivos(tmp_path: Path) -> None:
    from sky_claw.local.native_parallax.research import run_np_d2 as ensayo

    _guardar_pliegues(tmp_path, list(range(11)))  # alfabéticamente, el 10 va antes que el 2
    redes, huellas, _ = ensayo._cargar_redes(tmp_path, "cpu")
    for k, modelo in enumerate(redes):
        guardado = torch.load(tmp_path / f"pliegue-{k}.pt", weights_only=True)["pesos"]
        assert torch.equal(modelo.state_dict()["o.weight"], guardado["o.weight"])
        assert all(torch.equal(v, guardado[c]) for c, v in modelo.state_dict().items())
    assert len(huellas) == 11
    (tmp_path / "pliegue-3.pt").rename(tmp_path / "pliegue-11.pt")
    with pytest.raises(SystemExit, match="pliegues"):
        ensayo._cargar_redes(tmp_path, "cpu")


def _pesos_de_dino(*_: object) -> dict[str, torch.Tensor]:
    n = red.DinoV2Small.ANCHO
    formas: dict[str, tuple[int, ...]] = {
        "embeddings.position_embeddings": (1, 1370, n),
        "embeddings.cls_token": (1, 1, n),
        "embeddings.patch_embeddings.projection.weight": (n, 3, 14, 14),
        "embeddings.patch_embeddings.projection.bias": (n,),
        "layernorm.weight": (n,),
        "layernorm.bias": (n,),
    }
    capa = "encoder.layer.0."
    for nombre in ("norm1", "norm2"):
        formas |= {f"{capa}{nombre}.weight": (n,), f"{capa}{nombre}.bias": (n,)}
    for nombre in ("attention.attention.query", "attention.attention.key", "attention.attention.value"):
        formas |= {f"{capa}{nombre}.weight": (n, n), f"{capa}{nombre}.bias": (n,)}
    formas |= {f"{capa}attention.output.dense.weight": (n, n), f"{capa}attention.output.dense.bias": (n,)}
    formas |= {f"{capa}mlp.fc1.weight": (4 * n, n), f"{capa}mlp.fc1.bias": (4 * n,)}
    formas |= {f"{capa}mlp.fc2.weight": (n, 4 * n), f"{capa}mlp.fc2.bias": (n,)}
    formas |= {f"{capa}layer_scale{i}.lambda1": (n,) for i in (1, 2)}
    return {k: torch.ones(v) for k, v in formas.items()}


def test_dino_en_la_gpu_recibe_y_devuelve_datos_en_la_cpu(monkeypatch: pytest.MonkeyPatch) -> None:
    """Los tensores simulados conocen su dispositivo sin tener la placa: mezclar dos falla igual que en CUDA."""
    from torch._subclasses.fake_tensor import FakeTensorMode

    monkeypatch.setattr(red, "_leer_safetensors", _pesos_de_dino)
    monkeypatch.setattr(red.DinoV2Small, "CAPAS", 1)
    with FakeTensorMode():
        dino = red.DinoV2Small(Path("no-se-lee"), "cuda")
        assert dino.media.device.type == "cuda"
        mapa, resumen = red.rasgos(dino, torch.rand(1, 3, 256, 256), torch.rand(1, 3, 256, 256))
    assert (mapa.device.type, resumen.device.type) == ("cpu", "cpu")
    assert (mapa.shape, resumen.shape) == ((1, 768, 16, 16), (1, 768))


def test_predecir_lleva_el_lote_al_dispositivo_de_las_redes(monkeypatch: pytest.MonkeyPatch) -> None:
    destinos: list[str] = []
    original = red.Lote.a
    monkeypatch.setattr(red.Lote, "a", lambda lote, d: destinos.append(str(d)) or original(lote, "cpu"))
    modelo = _red()
    monkeypatch.setattr(red, "dispositivo_de", lambda m: torch.device("cuda", 0) if m is modelo else None)
    monkeypatch.setattr(torch, "autocast", lambda tipo, _: destinos.append(tipo) or torch.no_grad())
    red.predecir([modelo], _lote())
    assert destinos[0] == "cuda:0" and set(destinos[1:]) == {"cuda"}


def test_un_paso_de_entrenamiento_no_mezcla_dispositivos() -> None:
    from torch._subclasses.fake_tensor import FakeTensorMode

    with FakeTensorMode():
        n, lado = 2, red.LADO
        lote = red.Lote(
            torch.rand(n, 3, lado, lado),
            torch.rand(n, lado, lado),
            torch.rand(n, 3, lado, lado),
            torch.rand(n, 768, 16, 16),
            torch.rand(n, 768),
            torch.rand(n, lado, lado),
        ).a("cuda")
        with torch.device("cuda"):
            modelo = red.RedPeriodica(8)
        assert red.dispositivo_de(modelo).type == "cuda"
        girado = red.aumentar(lote, np.random.default_rng(0))
        cruda, previsto = modelo(*red.entradas(girado), girado.mapa, girado.resumen)
        assert girado.altura is not None
        assert red.perdida(cruda, previsto, girado.altura).device.type == "cuda"
        assert all(red.transformar(lote, e, g).wls.device.type == "cuda" for e, g in red.SIMETRIAS)


def test_los_pesos_publicados_se_reconocen_por_su_huella(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Se entrenaron antes de guardar el pliegue. Rehacerlos cambiaría las huellas del informe."""
    from sky_claw.local.native_parallax.research import run_np_d2 as ensayo

    _guardar_pliegues(tmp_path, [0, 1], pliegue=None, pliegues=None)
    huellas = {r.name: ensayo._huella_archivo(r) for r in tmp_path.glob("*.pt")}
    registro = tmp_path / "registro.json"
    monkeypatch.setattr(ensayo, "REGISTRO", registro)
    registro.write_text(json.dumps({"candidato": {"pesos": huellas}}), encoding="utf-8")
    assert len(ensayo._cargar_redes(tmp_path, "cpu")[0]) == 2
    registro.write_text(json.dumps({"candidato": {"pesos": huellas | {"pliegue-2.pt": "0" * 64}}}), encoding="utf-8")
    with pytest.raises(SystemExit, match="pliegues"):
        ensayo._cargar_redes(tmp_path, "cpu")
