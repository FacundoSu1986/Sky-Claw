"""BodySlide PR 3b-2b — censo de quién certifica el manifiesto y el preset (D-G del brief).

Propiedad del mecanismo: *``SUCCESS`` solo prueba algo si TODA certificación nace de la copia
fija del catálogo*. ``evaluar_veredicto`` confía en ``ManifiestoArtefactos(verificado=True)`` y en
``preset_verified=True``; un segundo productor que los ponga sin mirar la copia convierte un
``SUCCESS`` en un falso verde.

El censo recorre por AST todo ``sky_claw/`` y congela por igualdad literal cada lugar que pasa
``verificado`` / ``preset_verified`` / ``preset_efectivo_verificado`` con un valor que no es el
literal ``False`` (como argumento con nombre o como clave de un dict literal). Hoy el único
PRODUCTOR es ``_preparar_catalogo`` del servicio; el resto reenvía el valor que recibió. Un
productor o un reenvío nuevo rompe el ancla hasta que se decide si participa.

Diseño: ``docs/design/specs/2026-12-04-bodyslide-pr3-brief.md`` D-G.
"""

from __future__ import annotations

import ast
import pathlib

_RAIZ = pathlib.Path(__file__).resolve().parents[1]
_NOMBRES = frozenset({"verificado", "preset_verified", "preset_efectivo_verificado"})

#: (módulo, función que lo contiene, nombre, valor tal como está escrito).
_CENSO_ESPERADO = {
    # El único productor: certifica sobre la copia que BodySlide lee como ProjectPath.
    ("sky_claw/local/tools/bodyslide_service.py", "_preparar_catalogo", "verificado", "True"),
    # Reenvíos del valor que calculó ``_preparar_catalogo``.
    (
        "sky_claw/local/tools/bodyslide_service.py",
        "BodySlidePipelineService._publicar_bajo_el_lock",
        "preset_verified",
        "preset_verified",
    ),
    ("sky_claw/local/tools/bodyslide_runner.py", "BodySlideRunner.run_batch", "preset_verified", "preset_verified"),
    (
        "sky_claw/local/tools/bodyslide_runner.py",
        "BodySlideRunner.run_batch",
        "preset_efectivo_verificado",
        "preset is not None and preset_verified",
    ),
    (
        "sky_claw/local/mo2/brokered_bodyslide.py",
        "BrokeredBodySlideLanzador._payload",
        "dict:preset_verified",
        "pedido.preset_verified",
    ),
    ("sky_claw/local/mo2/vfs_worker.py", "_bodyslide_handler", "preset_verified", "preset_verified"),
}


def _es_false_literal(nodo: ast.expr) -> bool:
    return isinstance(nodo, ast.Constant) and nodo.value is False


def _censar(codigo: str, relativo: str) -> set[tuple[str, str, str, str]]:
    encontrados: set[tuple[str, str, str, str]] = set()
    pila: list[str] = []

    class _Visitante(ast.NodeVisitor):
        def _ambito(self, nodo: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> None:
            pila.append(nodo.name)
            self.generic_visit(nodo)
            pila.pop()

        def visit_FunctionDef(self, nodo: ast.FunctionDef) -> None:
            self._ambito(nodo)

        def visit_AsyncFunctionDef(self, nodo: ast.AsyncFunctionDef) -> None:
            self._ambito(nodo)

        def visit_ClassDef(self, nodo: ast.ClassDef) -> None:
            self._ambito(nodo)

        def visit_Call(self, nodo: ast.Call) -> None:
            for kw in nodo.keywords:
                if kw.arg in _NOMBRES and not _es_false_literal(kw.value):
                    encontrados.add((relativo, ".".join(pila), kw.arg, ast.unparse(kw.value)))
            self.generic_visit(nodo)

        def visit_Dict(self, nodo: ast.Dict) -> None:
            for clave, valor in zip(nodo.keys, nodo.values, strict=True):
                if isinstance(clave, ast.Constant) and clave.value in _NOMBRES and not _es_false_literal(valor):
                    encontrados.add((relativo, ".".join(pila), f"dict:{clave.value}", ast.unparse(valor)))
            self.generic_visit(nodo)

    _Visitante().visit(ast.parse(codigo, filename=relativo))
    return encontrados


def _modulos() -> list[pathlib.Path]:
    return sorted((_RAIZ / "sky_claw").rglob("*.py"))


def test_solo_el_servicio_certifica_el_manifiesto_y_el_preset() -> None:
    # Arrange / Act
    censo: set[tuple[str, str, str, str]] = set()
    for archivo in _modulos():
        censo |= _censar(archivo.read_text(encoding="utf-8"), archivo.relative_to(_RAIZ).as_posix())
    # Assert: igualdad literal; un productor o reenvío nuevo rompe el ancla.
    assert censo == _CENSO_ESPERADO


def test_nadie_construye_el_manifiesto_con_verificado_posicional() -> None:
    # ``verificado`` es el tercer campo: pasarlo por posición esquivaría el censo por nombre.
    posicionales = [
        f"{archivo.relative_to(_RAIZ).as_posix()}:{nodo.lineno}"
        for archivo in _modulos()
        for nodo in ast.walk(ast.parse(archivo.read_text(encoding="utf-8")))
        if isinstance(nodo, ast.Call)
        and getattr(nodo.func, "id", getattr(nodo.func, "attr", None)) == "ManifiestoArtefactos"
        and len(nodo.args) > 2
    ]
    assert posicionales == []


def test_el_censo_detecta_un_productor_nuevo() -> None:
    # Arrange: un módulo sintético con los tres atajos que el censo tiene que ver.
    codigo = (
        "def atajo():\n"
        "    m = ManifiestoArtefactos(nif_requeridos=1, verificado=True, procedencia='x')\n"
        "    runner.run_batch('G', 'o', preset='P', preset_verified=True)\n"
        "    return {'preset_verified': True, 'verificado': False}\n"
    )
    # Act
    encontrados = _censar(codigo, "sky_claw/sintetico.py")
    # Assert: los tres aparecen con su ámbito; el False literal del dict no cuenta.
    assert encontrados == {
        ("sky_claw/sintetico.py", "atajo", "verificado", "True"),
        ("sky_claw/sintetico.py", "atajo", "preset_verified", "True"),
        ("sky_claw/sintetico.py", "atajo", "dict:preset_verified", "True"),
    }
