"""El informe dice de QUÉ corrida es y si esa corrida terminó.

El defecto: el informe se escribía recién al final. Una corrida que moría a mitad (sin memoria, la ventana cerrada, un corte de
luz) dejaba en disco el informe de la corrida ANTERIOR, y quien lo consume —el operador o ``parallax_unattended``— lo tomaba por
el resultado de la última.

La propiedad, y con qué se verifica:

- **Desde que una corrida empieza, el informe en disco es el suyo.** Se lee desde ADENTRO de la corrida, en los dos comandos que
  escriben informe, y con cada forma de cortarla (incluida la muerte del proceso, que no deja excepción que atrapar).
- **Mientras no dice ``TERMINADA`` no describe ningún resultado**, y el consumidor desatendido lo juzga así.
- **Lo que se rechaza antes de empezar no toca el informe anterior**: no hubo corrida nueva que contar.
- **Si el informe no se puede escribir se dice al principio**, no después de horas de cálculo.
- **Ancla por AST**: el producto llega a ``procesar_lote`` por UN solo camino, el que marca el informe. Un comando nuevo que lo
  llame por su cuenta rompe el test.
"""

from __future__ import annotations

import ast
import datetime
import io
import json
import os
import pathlib
import subprocess
import sys
import textwrap
from collections.abc import Callable
from typing import Any

import pytest

from sky_claw.local.native_parallax import output_writer
from sky_claw.local.native_parallax.cli import (
    CODIGO_DE_USO,
    CODIGO_INTERRUMPIDO,
    CODIGO_OK,
    CODIGO_SALIDA_OCUPADA,
    ENTORNO_TEXCONV,
    main,
)
from sky_claw.local.native_parallax.output import NOMBRE_DEL_MOD_DE_SALIDA
from sky_claw.local.native_parallax.output_writer import SalidaOcupadaError
from sky_claw.local.parallax_unattended import MotivoDelLote, VeredictoDelLote, codigo_de_salida, decidir_corrida
from tests.test_native_parallax_cli import (  # noqa: F401  (``mundo`` es un fixture)
    _CARPETA,
    _comando,
    _escribir_normal,
    _exportador_falso,
    _exportador_que_cuenta,
    _fabrica,
    mundo,
)
from tests.test_native_parallax_cli_frontera_del_lote import _sin_poder_escribir_el_informe

pytest.importorskip("numpy")

_RAIZ_DEL_REPO = pathlib.Path(__file__).resolve().parent.parent
#: Los comandos que escriben el informe. El ancla por AST del final garantiza que no haya un tercero por otro camino.
_COMANDOS = ("generar", "autoprueba")
#: Lo que recién se sabe cuando la corrida terminó. Todo lo demás del informe ya está en la marca del principio.
_SOLO_AL_FINAL = {"archivos", "conteos", "corrida", "encoder", "interrupcion", "otras_rutas"}


def _correr(mundo: pathlib.Path, comando: str, exportador: Any = _exportador_falso) -> tuple[int, str]:  # noqa: F811
    salida = io.StringIO()
    codigo = main(
        _comando(comando, mundo),
        entorno={ENTORNO_TEXCONV: "C:/texconv.exe"},
        fabrica_de_exportador=_fabrica(exportador),
        base_de_estado=mundo / "estado",
        salida=salida,
    )
    return codigo, salida.getvalue()


def _informe(mundo: pathlib.Path) -> dict[str, Any]:  # noqa: F811
    return json.loads((mundo / "informe.json").read_text(encoding="utf-8"))


def _exigir_que_el_informe_sea_de_una_corrida_sin_terminar(mundo: pathlib.Path, anterior: dict[str, Any]) -> None:  # noqa: F811
    """El informe en disco es de la corrida que se cortó, y el consumidor desatendido no lo toma por un resultado."""
    informe = _informe(mundo)
    assert informe["corrida"]["id"] != anterior["corrida"]["id"]
    assert (informe["corrida"]["estado"], informe["corrida"]["fin"]) == ("EN_CURSO", None)
    assert informe["archivos"] == []
    assert sorted(p.name for p in mundo.glob("*informe*")) == ["informe.json"]  # sin temporales
    decision = decidir_corrida(mundo / "informe.json", mundo / "mods" / NOMBRE_DEL_MOD_DE_SALIDA)
    assert (decision.veredicto, decision.motivos) == (VeredictoDelLote.FAIL, (MotivoDelLote.CORRIDA_SIN_TERMINAR,))
    assert codigo_de_salida(decision) == 1


@pytest.mark.parametrize("comando", _COMANDOS)
def test_el_informe_es_de_la_corrida_desde_antes_de_la_primera_textura_y_recien_al_final_dice_terminada(
    mundo: pathlib.Path,  # noqa: F811
    comando: str,
) -> None:
    _escribir_normal(mundo / "entrada" / _CARPETA / "autoral_n.dds")
    (mundo / "entrada" / _CARPETA / "autoral_p.dds").write_bytes(b"de su autor")  # ``generar`` la omite, y lo dice
    durante: list[dict[str, Any]] = []

    async def exportador(altura: Any) -> Any:
        durante.append(_informe(mundo))
        return await _exportador_falso(altura)

    codigo, _ = _correr(mundo, comando, exportador)

    final = _informe(mundo)
    assert codigo == CODIGO_OK and len(durante) == final["conteos"]["ESCRITA"] >= 1
    assert len(final["omitidas_al_enumerar"]) == (1 if comando == "generar" else 0)
    ya_se_sabia = {clave: valor for clave, valor in final.items() if clave not in _SOLO_AL_FINAL}
    for informe in durante:
        assert informe["corrida"] == {**final["corrida"], "estado": "EN_CURSO", "fin": None}
        # La forma completa del informe, todavía sin texturas: quien lo lee no necesita un caso aparte.
        assert informe["archivos"] == [] and set(informe) == set(final)
        assert {clave: informe[clave] for clave in ya_se_sabia} == ya_se_sabia
    assert set(final["corrida"]) == {"id", "estado", "inicio", "fin"} and final["corrida"]["estado"] == "TERMINADA"
    inicio, fin = (datetime.datetime.fromisoformat(final["corrida"][clave]) for clave in ("inicio", "fin"))
    assert inicio.utcoffset() == fin.utcoffset() == datetime.timedelta(0) and inicio <= fin


def test_dos_corridas_iguales_tienen_identidades_distintas(mundo: pathlib.Path) -> None:  # noqa: F811
    identidades = []
    for _ in range(2):
        assert _correr(mundo, "generar")[0] == CODIGO_OK
        identidades.append(_informe(mundo)["corrida"]["id"])

    assert len(set(identidades)) == 2


def _al_calcular(excepcion: BaseException) -> Callable[[pytest.MonkeyPatch], Any]:
    """El corte llega mientras se calcula una textura."""

    async def se_corta(_altura: Any) -> Any:
        raise excepcion

    return lambda _monkeypatch: se_corta


def _al_publicar_con_la_salida_en_uso(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Otro proceso tiene el candado: se descubre recién al ir a publicar, con todo ya calculado."""

    def en_uso(_coordinacion: Any, **_kwargs: Any) -> Any:
        raise SalidaOcupadaError("otra instancia")

    monkeypatch.setattr(output_writer.CoordinacionDeSalida, "sostener", en_uso)
    return _exportador_falso


@pytest.mark.parametrize("comando", _COMANDOS)
@pytest.mark.parametrize(
    ("corte", "desenlace"),
    [
        (_al_calcular(KeyboardInterrupt()), CODIGO_INTERRUMPIDO),
        (_al_publicar_con_la_salida_en_uso, CODIGO_SALIDA_OCUPADA),
        (_al_calcular(RuntimeError("un bug que nadie espera")), RuntimeError),  # sube: ningún código lo disimula
    ],
    ids=["ctrl-c", "salida-ocupada", "error-inesperado"],
)
def test_una_corrida_que_se_corta_no_deja_el_informe_de_la_anterior(
    mundo: pathlib.Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    comando: str,
    corte: Callable[[pytest.MonkeyPatch], Any],
    desenlace: int | type[Exception],
) -> None:
    assert _correr(mundo, "generar")[0] == CODIGO_OK
    anterior = _informe(mundo)
    anterior_segun_el_consumidor = decidir_corrida(mundo / "informe.json", mundo / "mods" / NOMBRE_DEL_MOD_DE_SALIDA)
    assert anterior_segun_el_consumidor.veredicto is VeredictoDelLote.REVIEW  # lo que se habría leído como resultado

    exportador = corte(monkeypatch)
    if isinstance(desenlace, int):
        assert _correr(mundo, comando, exportador)[0] == desenlace
    else:
        with pytest.raises(desenlace):
            _correr(mundo, comando, exportador)

    _exigir_que_el_informe_sea_de_una_corrida_sin_terminar(mundo, anterior)


def test_la_muerte_del_proceso_tampoco_deja_el_informe_de_la_corrida_anterior(mundo: pathlib.Path) -> None:  # noqa: F811
    """Acá no hay excepción que atrapar: es lo que pasa cuando el sistema se queda sin memoria o alguien cierra la ventana."""
    assert _correr(mundo, "generar")[0] == CODIGO_OK
    anterior = _informe(mundo)
    temporal = (
        mundo / "temporal"
    )  # al morir no borra su directorio de trabajo: que no quede en el temporal de la máquina
    temporal.mkdir()
    guion = textwrap.dedent(
        """
        import os, pathlib, sys
        from sky_claw.local.native_parallax.cli import ENTORNO_TEXCONV, main

        async def muere(_altura):
            os._exit(9)

        main(
            sys.argv[2:],
            entorno={ENTORNO_TEXCONV: "C:/texconv.exe"},
            fabrica_de_exportador=lambda _ruta: muere,
            base_de_estado=pathlib.Path(sys.argv[1]),
        )
        """
    )

    proceso = subprocess.run(  # noqa: S603 - argv fijo y rutas de tmp_path, sin shell
        [sys.executable, "-c", guion, str(mundo / "estado"), *_comando("generar", mundo)],
        cwd=_RAIZ_DEL_REPO,
        env={**os.environ, **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(temporal))},
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,  # menos que el tope por test de la suite: que falle este test y no la sesión entera
        check=False,
    )

    assert proceso.returncode == 9, proceso.stderr
    assert len(list(temporal.iterdir())) == 1  # murió de verdad a mitad: ni siquiera pudo limpiar lo suyo
    _exigir_que_el_informe_sea_de_una_corrida_sin_terminar(mundo, anterior)


@pytest.mark.parametrize(
    ("opcion", "carpeta", "motivo"),
    [("--mods", "no_existe", "debe existir"), ("--carpeta", "vacia", "no encontré ningún")],
    ids=["mods-que-no-existe", "carpeta-sin-texturas"],
)
def test_lo_que_se_rechaza_antes_de_empezar_no_toca_el_informe_anterior(
    mundo: pathlib.Path,  # noqa: F811
    opcion: str,
    carpeta: str,
    motivo: str,
) -> None:
    """No empezó ninguna corrida: el informe sigue describiendo la última que sí corrió (cuya salida sigue en el mod)."""
    assert _correr(mundo, "generar")[0] == CODIGO_OK
    antes = (mundo / "informe.json").read_bytes()
    (mundo / "vacia" / "textures").mkdir(parents=True)
    argv = _comando("generar", mundo)
    argv[argv.index(opcion) + 1] = str(mundo / carpeta)
    salida = io.StringIO()

    codigo = main(
        argv,
        entorno={ENTORNO_TEXCONV: "C:/texconv.exe"},
        fabrica_de_exportador=_fabrica(),
        base_de_estado=mundo / "estado",
        salida=salida,
    )

    assert codigo == CODIGO_DE_USO and motivo in salida.getvalue()
    assert (mundo / "informe.json").read_bytes() == antes


@pytest.mark.parametrize("comando", _COMANDOS)
def test_si_el_informe_no_se_puede_escribir_se_dice_al_empezar_y_no_se_procesa_nada(
    mundo: pathlib.Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    comando: str,
) -> None:
    """Antes se calculaba y se publicaba todo y recién ahí se avisaba: un lote largo terminaba sin poder auditarse."""
    informe = mundo / "informe.json"
    informe.write_text('{"anterior": true}\n', encoding="utf-8")
    _sin_poder_escribir_el_informe(monkeypatch, informe, desde_la_vez=1)
    llamadas: list[Any] = []

    codigo, texto = _correr(mundo, comando, _exportador_que_cuenta(llamadas))

    assert codigo == CODIGO_DE_USO
    ultima = texto.splitlines()[-1]
    assert ultima.startswith(f"Error: no se puede escribir el informe en {informe}: ")
    assert "No se procesó ninguna textura" in ultima and "--informe" in ultima  # qué pasó y qué hacer
    assert llamadas == [] and not (mundo / "mods" / NOMBRE_DEL_MOD_DE_SALIDA).exists()
    assert json.loads(informe.read_text(encoding="utf-8")) == {"anterior": True}
    assert sorted(p.name for p in mundo.glob("*informe*")) == ["informe.json"]


def test_el_producto_llega_al_lote_por_un_solo_camino_que_es_el_que_marca_el_informe() -> None:
    """Censo por AST de quién llama a ``procesar_lote`` en el producto: archivo, función y si le pasa ``al_empezar``."""

    def llamadas_a_procesar_lote(nodo: ast.AST) -> list[ast.Call]:
        return [
            n
            for n in ast.walk(nodo)
            if isinstance(n, ast.Call)
            and (n.func.id if isinstance(n.func, ast.Name) else getattr(n.func, "attr", None)) == "procesar_lote"
        ]

    censo: list[tuple[str, str, bool]] = []
    for carpeta in ("sky_claw", "scripts"):
        for ruta in sorted((_RAIZ_DEL_REPO / carpeta).rglob("*.py")):
            texto = ruta.read_text(encoding="utf-8")
            if "procesar_lote" not in texto:
                continue
            arbol = ast.parse(texto)
            en_funciones = [
                (
                    ruta.relative_to(_RAIZ_DEL_REPO).as_posix(),
                    f.name,
                    any(k.arg == "al_empezar" for k in llamada.keywords),
                )
                for f in ast.walk(arbol)
                if isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef)
                for llamada in llamadas_a_procesar_lote(f)
            ]
            assert len(en_funciones) == len(llamadas_a_procesar_lote(arbol)), (
                f"{ruta}: llamada suelta o función anidada"
            )
            censo.extend(en_funciones)

    assert censo == [("sky_claw/local/native_parallax/cli.py", "_correr_lote", True)]
