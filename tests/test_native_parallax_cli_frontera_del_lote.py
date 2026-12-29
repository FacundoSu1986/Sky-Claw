"""#834 ítem 2: la frontera del lote ante un fallo del candado o del disco durante la escritura.

Antes, un ``LockLeaseLostError`` (o un ``OSError`` o un ``MemoryError`` que el escritor no absorbe) escapaba de ``main`` como
traceback: sin informe y con lo publicado sin confirmar. Ahora el lote lo declara: cada textura que quedó a medias es ``SIN_CONFIRMAR``, el
informe trae el motivo en ``interrupcion`` y el código de salida no es 0.

Además el informe se escribe de forma atómica y, si no se pudo escribir, NINGUNO de los dos comandos que lo producen
(``generar`` y ``autoprueba``) sale con 0: sin informe el resultado de la corrida no es auditable.
"""

from __future__ import annotations

import ast
import io
import json
import pathlib
from typing import Any

import pytest

from sky_claw.app.db.locks import LockError, LockLeaseLostError
from sky_claw.local.native_parallax import cli, output_writer
from sky_claw.local.native_parallax.cli import CODIGO_CON_FALLOS, CODIGO_OK, ENTORNO_TEXCONV, main
from tests.test_native_parallax_cli import (  # noqa: F401  (``mundo`` es un fixture)
    _fabrica,
    _generar,
    _informe_de_muestra,
    mundo,
)

pytest.importorskip("numpy")


def _perder_el_candado_al_escribir(
    monkeypatch: pytest.MonkeyPatch, excepcion: BaseException, *, desde_la_llamada: int
) -> None:
    """Hace que ``_asegurar_lock`` de la sesión real lance *excepcion* a partir de la llamada *desde_la_llamada*."""
    real = output_writer.SesionDeSalida._asegurar_lock
    llamadas = {"n": 0}

    async def se_pierde(self: Any) -> None:
        llamadas["n"] += 1
        if llamadas["n"] >= desde_la_llamada:
            raise excepcion
        await real(self)

    monkeypatch.setattr(output_writer.SesionDeSalida, "_asegurar_lock", se_pierde)


@pytest.mark.parametrize(
    "excepcion",
    [
        LockLeaseLostError("lease perdida (simulada)"),
        LockError("candado (simulado)"),
        OSError("disco (simulado)"),
        MemoryError("memoria (simulada)"),
    ],
    ids=lambda e: type(e).__name__,
)
def test_un_corte_de_la_escritura_no_revienta_la_cli_y_deja_un_informe_que_lo_declara(
    mundo: pathlib.Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    excepcion: BaseException,
) -> None:
    _perder_el_candado_al_escribir(monkeypatch, excepcion, desde_la_llamada=3)

    codigo, texto = _generar(mundo, "--incluir-revision")

    assert codigo == CODIGO_CON_FALLOS
    assert "Traceback" not in texto and "ESCRITURA INTERRUMPIDA" in texto
    informe = json.loads((mundo / "informe.json").read_text(encoding="utf-8"))
    assert informe["interrupcion"].startswith(f"{type(excepcion).__name__}: ")
    assert informe["conteos"]["SIN_CONFIRMAR"] == 2
    assert {a["estado"] for a in informe["archivos"]} == {"SIN_CONFIRMAR"}
    # La corrida sí terminó, y lo cuenta: lo que se cortó fue la escritura.
    assert informe["corrida"]["estado"] == "TERMINADA"


def test_un_informe_que_no_se_puede_reemplazar_no_toca_el_anterior_ni_deja_temporales(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    destino = tmp_path / "informe.json"
    corrida = cli._nueva_corrida([], None)
    cli._marcar_en_curso(_informe_de_muestra().parametros, corrida, str(destino))
    marca = destino.read_bytes()

    def falla(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError("el destino está abierto (simulado)")

    monkeypatch.setattr(cli.os, "replace", falla)
    salida = io.StringIO()

    escrito = cli._escribir_informe(_informe_de_muestra(), corrida, str(destino), salida)

    assert escrito is False
    assert destino.read_bytes() == marca  # ni truncado ni a medias
    assert sorted(p.name for p in tmp_path.iterdir()) == ["informe.json"]
    assert salida.getvalue().startswith(f"No se pudo escribir el informe en {destino}:")


def test_un_informe_escrito_reemplaza_al_anterior_y_no_deja_temporales(tmp_path: pathlib.Path) -> None:
    destino = tmp_path / "informe.json"
    corrida = cli._nueva_corrida([], None)
    cli._marcar_en_curso(_informe_de_muestra().parametros, corrida, str(destino))

    escrito = cli._escribir_informe(_informe_de_muestra(), corrida, str(destino), io.StringIO())

    assert escrito is True
    assert json.loads(destino.read_text(encoding="utf-8"))["corrida"]["estado"] == "TERMINADA"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["informe.json"]


def _sin_poder_escribir_el_informe(
    monkeypatch: pytest.MonkeyPatch, informe: pathlib.Path, *, desde_la_vez: int
) -> None:
    """Hace fallar SOLO el reemplazo atómico del informe. ``cli.os`` es el módulo ``os`` entero: parchear ``replace`` sin discriminar
    también rompería las escrituras atómicas del escritor de la salida y el lote saldría con 1 por la razón equivocada.

    Cada corrida lo escribe dos veces: ``desde_la_vez=1`` es no poder ni marcarla al empezar; ``2``, perder el informe final.
    """
    real = cli.os.replace
    veces = {"n": 0}

    def falla(origen: Any, destino: Any, *args: Any, **kwargs: Any) -> None:
        if pathlib.Path(destino) == informe:
            veces["n"] += 1
            if veces["n"] >= desde_la_vez:
                raise PermissionError("no se puede escribir el informe (simulado)")
        real(origen, destino, *args, **kwargs)

    monkeypatch.setattr(cli.os, "replace", falla)


def test_generar_no_sale_con_cero_si_el_informe_final_no_se_pudo_escribir(
    mundo: pathlib.Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _generar(mundo, "--incluir-revision")[0] == CODIGO_OK  # el control: sin el fallo, este mismo lote sale con 0
    anterior = json.loads((mundo / "informe.json").read_text(encoding="utf-8"))["corrida"]
    _sin_poder_escribir_el_informe(monkeypatch, mundo / "informe.json", desde_la_vez=2)

    codigo, texto = _generar(mundo, "--incluir-revision")

    assert codigo == CODIGO_CON_FALLOS and "No se pudo escribir el informe" in texto
    # El lote en sí salió bien: la causa del 1 es SOLO el informe (no una escritura rota ni una interrupción).
    assert "ESCRITURA INTERRUMPIDA" not in texto and "2 escrita" in texto
    # Y lo que queda en disco no es el informe de la corrida anterior (con su «todo bien»), sino la marca de esta.
    en_disco = json.loads((mundo / "informe.json").read_text(encoding="utf-8"))["corrida"]
    assert en_disco["id"] != anterior["id"] and en_disco["estado"] == "EN_CURSO"


def test_la_autoprueba_no_sale_con_cero_si_el_informe_final_no_se_pudo_escribir(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def correr() -> tuple[int, str]:
        salida = io.StringIO()
        codigo = main(
            ["autoprueba", "--informe", str(tmp_path / "i.json")],
            entorno={ENTORNO_TEXCONV: "C:/texconv.exe"},
            fabrica_de_exportador=_fabrica(),
            base_de_estado=tmp_path / "estado",
            salida=salida,
        )
        return codigo, salida.getvalue()

    assert correr()[0] == CODIGO_OK
    _sin_poder_escribir_el_informe(monkeypatch, tmp_path / "i.json", desde_la_vez=2)

    codigo, texto = correr()

    assert codigo == CODIGO_CON_FALLOS and "el informe no se pudo escribir" in texto
    assert (
        "AUTOPRUEBA FALLÓ" in texto and "la textura sintética no quedó escrita" not in texto
    )  # el lote en sí estuvo bien


def test_ningun_comando_descarta_si_el_informe_quedo_escrito() -> None:
    """Ancla por AST: ``_correr_lote``, ``_informar`` y ``_escribir_informe`` devuelven si el informe quedó; una llamada que tira ese
    valor (un comando nuevo, o uno de los dos de hoy) volvería a salir con 0 sin informe. Se enumeran TODAS las llamadas, no las
    conocidas."""
    arbol = ast.parse(pathlib.Path(cli.__file__).read_text(encoding="utf-8"))
    nombres = {"_correr_lote", "_informar", "_escribir_informe"}

    def llamada(nodo: ast.AST) -> str | None:
        sin_await = nodo.value if isinstance(nodo, ast.Await) else nodo
        if isinstance(sin_await, ast.Call) and isinstance(sin_await.func, ast.Name) and sin_await.func.id in nombres:
            return sin_await.func.id
        return None

    llamadas = sorted(n for nodo in ast.walk(arbol) if isinstance(nodo, ast.Call) and (n := llamada(nodo)) is not None)
    descartadas = [
        nodo.lineno for nodo in ast.walk(arbol) if isinstance(nodo, ast.Expr) and llamada(nodo.value) is not None
    ]
    # _generar y _autoprueba llaman a _correr_lote; _correr_lote, a _informar; _informar, a _escribir_informe.
    assert llamadas == ["_correr_lote", "_correr_lote", "_escribir_informe", "_informar"]
    assert descartadas == [], f"se descarta si el informe quedó escrito en las líneas {descartadas}"
