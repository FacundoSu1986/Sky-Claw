"""Recorte del resultado de una tool para que entre en el presupuesto del modelo sin perder el veredicto (SEC-10).

Propiedad: *lo chico llega entero; solo se acorta lo grande, y todo lo que falta queda contado*. Primero entran los
campos cortos y después los largos se reparten lo que queda en partes iguales, de menor a mayor: el que usa menos que su
parte deja el resto para los siguientes. Así un código de salida, un ``rolled_back`` o un ``aviso_historial`` no
dependen de que alguien los haya anotado en una lista ni del largo de sus vecinos, tampoco cuando viajan anidados
(``resultado`` de ``lods_status``).

Límite: con varios niveles anidados y muchos campos grandes en cada uno, la parte del más profundo puede no alcanzar
para todos sus campos cortos. Lo que cae se cuenta igual.

Marcas que ve el modelo: ``...`` al final de un texto cortado, ``<clave>_omitidos`` junto a una lista acortada y
``claves_omitidas`` cuando un objeto tiene más claves de las que entran.
"""

from __future__ import annotations

import json
from typing import Any

#: Encabezan la salida y son las últimas en caer si un objeto trae más claves de las que entran.
CLAVES_DEL_VEREDICTO: tuple[str, ...] = (
    "success",
    "status",
    "estado",
    "outcome",
    "outcome_detail",
    "message",
    "error",
    "failure_reason",
    "aviso_historial",
    "profile",
    "return_code",
    "warnings",
    "errors",
    "rolled_back",
    "rollback_vetoed",
    "verification",
    "summary",
    "suggestions",
    "duration_seconds",
)

CLAVES_OMITIDAS = "claves_omitidas"
_CORTE = "..."
#: Hasta acá un campo (con su clave) es corto y no se recorta. También es la parte mínima de cada campo largo: sin ese
#: piso, un objeto con miles de claves deja una parte en la que no entra ninguna.
_CAMPO_CORTO = 80


def recortar_objeto(objeto: dict[str, Any], presupuesto: int) -> dict[str, Any]:
    """Versión de *objeto* cuyo JSON (``ensure_ascii=False``) ocupa como mucho *presupuesto* caracteres."""
    # El JSON de un objeto mide la suma de lo que mide cada campo suelto: las dos llaves de ``{campo}`` equivalen a
    # la coma y el espacio que lo separan del siguiente.
    costos = {clave: _largo({clave: valor}) for clave, valor in objeto.items()}
    if sum(costos.values()) <= presupuesto:
        return objeto

    orden = [c for c in CLAVES_DEL_VEREDICTO if c in objeto]
    orden += [c for c in objeto if c not in CLAVES_DEL_VEREDICTO]
    disponible = presupuesto - _largo({CLAVES_OMITIDAS: len(objeto)})
    campos: dict[str, Any] = {}
    omitidos: dict[str, int] = {}

    largas = [c for c in orden if costos[c] > _CAMPO_CORTO]
    # Miles de campos cortos tampoco pueden dejar afuera a los largos (un ``message`` detallado, por ejemplo).
    reserva = min(len(largas) * _CAMPO_CORTO, disponible // 2)
    for clave in orden:
        if costos[clave] <= min(_CAMPO_CORTO, disponible - reserva):
            campos[clave] = objeto[clave]
            disponible -= costos[clave]

    largas = largas[: max(1, disponible // _CAMPO_CORTO)]
    for puesto, clave in enumerate(sorted(largas, key=costos.__getitem__)):
        valor = objeto[clave]
        parte = disponible // (len(largas) - puesto)
        if isinstance(valor, (str, list, dict)) and costos[clave] > parte:
            # La tool puede haber podado antes y traer su propio contador: se suman.
            previos = objeto.get(_contador(clave))
            recortado, faltan = _recortar_campo(clave, valor, parte, previos if type(previos) is int else 0)
            if recortado is None:
                continue
            campos[clave] = recortado
            disponible -= _largo({clave: recortado})
            if faltan:
                omitidos[clave] = faltan
                disponible -= _largo({_contador(clave): faltan})
        elif costos[clave] <= disponible:  # entra en su parte, o es un número con una clave larguísima
            campos[clave] = valor
            disponible -= costos[clave]

    salida: dict[str, Any] = {}
    for clave in orden:
        if clave not in campos:
            continue
        salida.setdefault(clave, campos[clave])
        if clave in omitidos:
            salida[_contador(clave)] = omitidos[clave]
    if len(campos) < len(objeto):
        salida[CLAVES_OMITIDAS] = len(objeto) - len(campos)
    return salida


def _largo(valor: Any) -> int:
    return len(json.dumps(valor, ensure_ascii=False))


def _contador(clave: str) -> str:
    return f"{clave}_omitidos"


def _recortar_campo(clave: str, valor: Any, presupuesto: int, previos: int) -> tuple[Any | None, int]:
    """``(valor recortado, elementos que faltan)``; ``None`` si no entra ni la mínima expresión."""
    espacio = presupuesto - _largo({clave: 0}) + 1
    if not isinstance(valor, list):
        return _recortar_valor(valor, espacio), 0
    espacio -= _largo({_contador(clave): len(valor) + previos})
    if espacio < len("[]"):
        return None, 0
    elegidos = _recortar_lista(valor, espacio)
    faltan = len(valor) - len(elegidos)
    return elegidos, faltan + previos if faltan else 0


def _recortar_valor(valor: Any, espacio: int) -> Any | None:
    """Texto u objeto acortado hasta ocupar *espacio*; ``None`` si no se puede."""
    if isinstance(valor, str):
        return _recortar_texto(valor, espacio)
    if isinstance(valor, dict):
        recortado = recortar_objeto(valor, espacio)
        return recortado if _largo(recortado) <= espacio else None
    return None


def _recortar_texto(texto: str, espacio: int) -> str | None:
    if _largo(_CORTE) > espacio:
        return None
    # Búsqueda binaria: cuánto ocupa un prefijo depende de cuántos caracteres haya que escapar.
    entra, no_entra = 0, min(len(texto), espacio)
    while entra < no_entra:
        medio = (entra + no_entra + 1) // 2
        if _largo(texto[:medio] + _CORTE) <= espacio:
            entra = medio
        else:
            no_entra = medio - 1
    return texto[:entra] + _CORTE


def _recortar_lista(lista: list[Any], espacio: int) -> list[Any]:
    """Los primeros elementos que entran."""
    elegidos: list[Any] = []
    usado = len("[]")
    for elemento in lista:
        separador = len(", ") if elegidos else 0
        libre = espacio - usado - separador
        largo = _largo(elemento)
        if largo > libre:
            # Con más de la mitad libre conviene mostrar el elemento acortado: si no, un solo registro enorme deja la
            # lista vacía. Con menos, un registro mutilado confunde más de lo que aporta.
            acortado = _recortar_valor(elemento, libre) if libre * 2 > espacio else None
            if acortado is not None:
                elegidos.append(acortado)
            break
        elegidos.append(elemento)
        usado += separador + largo
    return elegidos
