"""Contrato de ``po3_SeasonsOfSkyrim.ini`` (F0-E7 y trampa #30, PR-G).

Responsabilidades:
- Leer ``Season Type`` (0 = normal/off, 1 = WIN, 2 = SPR, 3 = SUM, 4 = AUT,
  5 = por meses — default 5 según F0-E7).
- Leer el mapa de meses de Tamriel (``[Months]``) usado cuando ``Season Type == 5``.
- Evaluar ``[Winter]``, ``[Spring]``, ``[Summer]``, ``[Autumn]`` con comparación
  **exacta** ``Grass == "true"`` (minúsculas exactas: en GCH 1.0.3 ``"True"`` o ``"1"``
  NO activan la carga de ``.WIN/.SPR/.SUM/.AUT.cgid``).
- Exponer :meth:`SeasonsConfig.estaciones_con_pasto_activo` en orden canónico
  ``("WIN", "SPR", "SUM", "AUT")``.
- Leer los worldspaces configurados separados por ``|``.
- Escribir ``po3_SeasonsOfSkyrim.ini`` forzando ``Season Type = N`` (para el clon
  en PR-S), atómicamente, sin ``.bak`` e integrado con el gate de sombra compartido.
"""

from __future__ import annotations

import pathlib
from dataclasses import dataclass, replace
from enum import IntEnum
from types import MappingProxyType
from typing import TYPE_CHECKING

from sky_claw.local.tools.grass_ini import (
    GrassIniError,
    escribir_archivo_atomico,
    validar_destino_en_mod,
    verificar_sin_sombra_en_overwrite,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

#: Ruta relativa de ``po3_SeasonsOfSkyrim.ini`` dentro de un mod MO2 o ``overwrite``.
SEASONS_INI_REL = pathlib.PurePosixPath("SKSE/Plugins/po3_SeasonsOfSkyrim.ini")

#: Orden canónico de estaciones de Seasons of Skyrim / GCH 1.0.3.
ORDEN_ESTACIONES: tuple[str, ...] = ("WIN", "SPR", "SUM", "AUT")

#: Códigos numéricos de estación (1..4) a sufijo de artefacto ``.cgid``.
CODIGO_A_ESTACION: Mapping[int, str] = MappingProxyType(
    {
        1: "WIN",
        2: "SPR",
        3: "SUM",
        4: "AUT",
    }
)

#: Código de estación a nombre de sección en ``po3_SeasonsOfSkyrim.ini``.
SECCION_POR_ESTACION: Mapping[str, str] = MappingProxyType(
    {
        "WIN": "Winter",
        "SPR": "Spring",
        "SUM": "Summer",
        "AUT": "Autumn",
    }
)

#: Los 12 meses del calendario de Tamriel en orden anual.
MESES_TAMRIEL: tuple[str, ...] = (
    "Morning Star",
    "Sun's Dawn",
    "First Seed",
    "Rain's Hand",
    "Second Seed",
    "Midyear",
    "Sun's Height",
    "Last Seed",
    "Hearthfire",
    "Frostfall",
    "Sun's Dusk",
    "Evening Star",
)

#: Mapa de meses por defecto (F0-E7: 1=WIN, 2=SPR, 3=SUM, 4=AUT).
DEFAULTS_MESES_TAMRIEL: Mapping[str, int] = MappingProxyType(
    {
        "Morning Star": 1,
        "Sun's Dawn": 1,
        "First Seed": 2,
        "Rain's Hand": 2,
        "Second Seed": 2,
        "Midyear": 3,
        "Sun's Height": 3,
        "Last Seed": 3,
        "Hearthfire": 4,
        "Frostfall": 4,
        "Sun's Dusk": 4,
        "Evening Star": 1,
    }
)

#: Worldspaces por defecto documentados en F0-E7.
WORLDSPACES_POR_DEFECTO_SEASONS: tuple[str, ...] = (
    "Tamriel",
    "MarkarthWorld",
    "RiftenWorld",
    "SolitudeWorld",
    "WhiterunWorld",
    "DLC1HunterHQWorld",
    "DLC2SolstheimWorld",
)

_MES_POR_MINUSCULA: Mapping[str, str] = MappingProxyType({mes.lower(): mes for mes in MESES_TAMRIEL})
_SECCION_A_CODIGO: Mapping[str, str] = MappingProxyType(
    {seccion.lower(): codigo for codigo, seccion in SECCION_POR_ESTACION.items()}
)
_CLAVE_GRASS = "Grass"
_BOM = b"\xef\xbb\xbf"
_COMMENT_PREFIXES = (";", "#")
_EOL_CRLF = "\r\n"


class SeasonsIniError(GrassIniError):
    """Error de lectura, validación o escritura de ``po3_SeasonsOfSkyrim.ini``."""


class TipoEstacion(IntEnum):
    """Valores válidos de ``Season Type`` en ``po3_SeasonsOfSkyrim.ini``."""

    NORMAL = 0
    INVIERNO = 1
    PRIMAVERA = 2
    VERANO = 3
    OTONO = 4
    POR_MESES = 5


def _validar_tipo_estacion(valor: int | TipoEstacion) -> TipoEstacion:
    if isinstance(valor, bool) or not isinstance(valor, int):
        raise SeasonsIniError(f"Season Type debe ser entero 0..5, no {type(valor).__name__} ({valor!r}).")
    try:
        return TipoEstacion(valor)
    except ValueError as exc:
        raise SeasonsIniError(f"Season Type fuera de rango (esperado 0..5): {valor!r}.") from exc


def _parsear_entero_rango(clave: str, valor: str, minimo: int, maximo: int) -> int:
    limpio = valor.strip()
    if not limpio:
        raise SeasonsIniError(f"Valor vacío para '{clave}' en po3_SeasonsOfSkyrim.ini.")
    try:
        numero = int(limpio, 10)
    except ValueError as exc:
        raise SeasonsIniError(f"Valor no entero para '{clave}' en po3_SeasonsOfSkyrim.ini: {valor!r}.") from exc
    if numero < minimo or numero > maximo:
        raise SeasonsIniError(
            f"Valor fuera de rango [{minimo}..{maximo}] para '{clave}' en po3_SeasonsOfSkyrim.ini: {numero}."
        )
    return numero


def _parsear_worldspaces_pipe(valor: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in valor.split("|") if item.strip())


@dataclass(frozen=True, slots=True)
class SeasonsConfig:
    """Vista semántica de ``po3_SeasonsOfSkyrim.ini``."""

    season_type: TipoEstacion
    meses: Mapping[str, int]
    grass_por_estacion: Mapping[str, bool]
    worldspaces: tuple[str, ...]

    def estaciones_con_pasto_activo(self) -> tuple[str, ...]:
        """Códigos de estación ordenados ``(WIN, SPR, SUM, AUT)`` con ``Grass == "true"`` exacto."""
        return tuple(codigo for codigo in ORDEN_ESTACIONES if self.grass_por_estacion.get(codigo, False))

    def estacion_de_mes(self, mes: str) -> str | None:
        """Estación (``WIN``/``SPR``/``SUM``/``AUT``) configurada para *mes*, o ``None`` si es 0."""
        canonico = _MES_POR_MINUSCULA.get(mes.strip().lower())
        if canonico is None:
            raise SeasonsIniError(f"Mes de Tamriel desconocido: {mes!r}.")
        codigo = self.meses.get(canonico, 0)
        return CODIGO_A_ESTACION.get(codigo)

    def estaciones_en_meses(self) -> tuple[str, ...]:
        """Estaciones únicas referenciadas por ``[Months]`` en orden canónico."""
        activos = {CODIGO_A_ESTACION[v] for v in self.meses.values() if v in CODIGO_A_ESTACION}
        return tuple(codigo for codigo in ORDEN_ESTACIONES if codigo in activos)


def parsear_seasons_ini(texto: str) -> SeasonsConfig:
    """Parsea ``po3_SeasonsOfSkyrim.ini`` (F0-E7 y trampa #30).

    - ``Season Type`` por defecto es ``5`` (:attr:`TipoEstacion.POR_MESES`).
    - ``[Winter]``/``[Spring]``/``[Summer]``/``[Autumn]`` comparan ``Grass == "true"``
      de forma **exacta** (minúsculas), igual que GCH 1.0.3.
    - ``[Months]`` parte de :data:`DEFAULTS_MESES_TAMRIEL` y valida valores ``0..4``.
    """
    if texto.startswith("\ufeff"):
        texto = texto[1:]

    season_type = TipoEstacion.POR_MESES
    meses: dict[str, int] = dict(DEFAULTS_MESES_TAMRIEL)
    grass_por_estacion: dict[str, bool] = {codigo: False for codigo in ORDEN_ESTACIONES}
    worldspaces: tuple[str, ...] = ()
    clave_grass_lower = _CLAVE_GRASS.lower()

    seccion_actual: str | None = None
    for linea in texto.splitlines():
        limpia = linea.strip()
        if not limpia or limpia.startswith(_COMMENT_PREFIXES):
            continue
        if limpia.startswith("["):
            cierre = limpia.find("]")
            if cierre > 1:
                seccion_actual = limpia[1:cierre].strip().lower()
                continue
        if seccion_actual is None or "=" not in linea:
            continue

        raw_clave, raw_valor = linea.split("=", 1)
        clave = raw_clave.strip()
        valor = raw_valor.strip()
        if not clave:
            continue
        clave_lower = clave.lower()

        if seccion_actual == "settings":
            if clave_lower == "season type":
                season_type = _validar_tipo_estacion(_parsear_entero_rango("Season Type", valor, 0, 5))
            elif clave_lower in ("worldspaces", "whitelisted worldspaces"):
                worldspaces = _parsear_worldspaces_pipe(valor)
        elif seccion_actual == "months":
            mes_canonico = _MES_POR_MINUSCULA.get(clave_lower)
            if mes_canonico is not None:
                meses[mes_canonico] = _parsear_entero_rango(mes_canonico, valor, 0, 4)
        elif seccion_actual in _SECCION_A_CODIGO and clave_lower == clave_grass_lower:
            codigo = _SECCION_A_CODIGO[seccion_actual]
            # Comparación EXACTA con "true" en minúsculas (plan + F0-E7: GCH 1.0.3).
            grass_por_estacion[codigo] = valor == "true"

    return SeasonsConfig(
        season_type=season_type,
        meses=MappingProxyType(meses),
        grass_por_estacion=MappingProxyType(grass_por_estacion),
        worldspaces=worldspaces,
    )


def leer_seasons_ini(path: pathlib.Path) -> SeasonsConfig:
    """Lee y parsea ``po3_SeasonsOfSkyrim.ini`` desde disco."""
    datos = path.read_bytes()
    if datos.startswith(_BOM):
        datos = datos[len(_BOM) :]
    texto = datos.decode("utf-8", errors="surrogateescape")
    return parsear_seasons_ini(texto)


def renderizar_seasons_ini(config: SeasonsConfig) -> bytes:
    """Serializa una :class:`SeasonsConfig` completa a formato INI limpio (CRLF, sin BOM)."""
    lineas: list[str] = [
        "[Settings]",
        f"Season Type = {int(config.season_type)}",
        f"Worldspaces = {'|'.join(config.worldspaces)}",
        "",
        "[Months]",
    ]
    for mes in MESES_TAMRIEL:
        lineas.append(f"{mes} = {config.meses.get(mes, DEFAULTS_MESES_TAMRIEL[mes])}")

    for codigo in ORDEN_ESTACIONES:
        seccion = SECCION_POR_ESTACION[codigo]
        valor_grass = "true" if config.grass_por_estacion.get(codigo, False) else "false"
        lineas.extend(["", f"[{seccion}]", f"{_CLAVE_GRASS} = {valor_grass}"])

    texto = _EOL_CRLF.join(lineas) + _EOL_CRLF
    return texto.encode("utf-8", errors="surrogateescape")


def forzar_season_type_bytes(data: bytes, season_type: int | TipoEstacion) -> bytes:
    """Actualiza ``Season Type = N`` en ``[Settings]`` preservando el resto del archivo."""
    tipo = _validar_tipo_estacion(season_type)
    tiene_bom = data.startswith(_BOM)
    cuerpo = data[len(_BOM) :] if tiene_bom else data
    texto = cuerpo.decode("utf-8", errors="surrogateescape")

    lineas: list[tuple[str, str]] = []
    inicio = 0
    i = 0
    while i < len(texto):
        ch = texto[i]
        if ch == "\r":
            eol = "\r\n" if texto[i + 1 : i + 2] == "\n" else "\r"
            lineas.append((texto[inicio:i], eol))
            i += len(eol)
            inicio = i
        elif ch == "\n":
            lineas.append((texto[inicio:i], "\n"))
            i += 1
            inicio = i
        else:
            i += 1
    if inicio < len(texto):
        lineas.append((texto[inicio:], ""))

    eol_archivo = next((e for _, e in lineas if e), _EOL_CRLF)
    seccion_actual: str | None = None
    settings_inicio: int | None = None
    settings_fin: int | None = None
    ultima_coincidencia: tuple[int, str] | None = None

    for idx, (body, _eol) in enumerate(lineas):
        limpia = body.strip()
        if limpia.startswith("[") and "]" in limpia:
            cierre = limpia.find("]")
            if cierre > 1:
                if settings_inicio is not None and settings_fin is None:
                    settings_fin = idx
                seccion_actual = limpia[1:cierre].strip().lower()
                if seccion_actual == "settings" and settings_inicio is None:
                    settings_inicio = idx + 1
                continue
        if seccion_actual != "settings" or not limpia or limpia.startswith(_COMMENT_PREFIXES) or "=" not in body:
            continue
        raw_clave, raw_valor = body.split("=", 1)
        if raw_clave.strip().lower() == "season type":
            lead_ws = raw_valor[: len(raw_valor) - len(raw_valor.lstrip())]
            ultima_coincidencia = (idx, f"{raw_clave}={lead_ws}{int(tipo)}")

    if ultima_coincidencia is not None:
        idx, nuevo_body = ultima_coincidencia
        lineas[idx] = (nuevo_body, lineas[idx][1])
    elif settings_inicio is not None:
        fin = settings_fin if settings_fin is not None else len(lineas)
        insertar_en = fin
        while insertar_en > settings_inicio and not lineas[insertar_en - 1][0].strip():
            insertar_en -= 1
        if insertar_en > 0 and not lineas[insertar_en - 1][1]:
            lineas[insertar_en - 1] = (lineas[insertar_en - 1][0], eol_archivo)
        lineas.insert(insertar_en, (f"Season Type = {int(tipo)}", eol_archivo))
    else:
        if lineas and not lineas[-1][1]:
            lineas[-1] = (lineas[-1][0], eol_archivo)
        lineas.append(("[Settings]", eol_archivo))
        lineas.append((f"Season Type = {int(tipo)}", eol_archivo))

    codificado = "".join(f"{b}{e}" for b, e in lineas).encode("utf-8", errors="surrogateescape")
    return _BOM + codificado if tiene_bom else codificado


def escribir_seasons_ini(
    path: pathlib.Path,
    season_type: int | TipoEstacion,
    *,
    base: SeasonsConfig | pathlib.Path | None = None,
    data_root: pathlib.Path | None = None,
    mod_dir: pathlib.Path | None = None,
) -> pathlib.Path:
    """Escribe ``po3_SeasonsOfSkyrim.ini`` con ``Season Type = N`` (atómico, sin ``.bak``).

    Si se pasan *data_root* y *mod_dir*, ejecuta :func:`verificar_sin_sombra_en_overwrite`
    antes y después de escribir para cumplir la invariante I-3.
    """
    if (data_root is None) != (mod_dir is None):
        raise ValueError("data_root y mod_dir deben proveerse juntos para el gate de sombra")

    tipo = _validar_tipo_estacion(season_type)

    if isinstance(base, pathlib.Path):
        datos = forzar_season_type_bytes(base.read_bytes(), tipo)
    elif isinstance(base, SeasonsConfig):
        datos = renderizar_seasons_ini(replace(base, season_type=tipo))
    else:
        cfg_default = SeasonsConfig(
            season_type=tipo,
            meses=DEFAULTS_MESES_TAMRIEL,
            grass_por_estacion=MappingProxyType({codigo: True for codigo in ORDEN_ESTACIONES}),
            worldspaces=WORLDSPACES_POR_DEFECTO_SEASONS,
        )
        datos = renderizar_seasons_ini(cfg_default)

    if data_root is not None and mod_dir is not None:
        validar_destino_en_mod(path, mod_dir, SEASONS_INI_REL)
        verificar_sin_sombra_en_overwrite(
            data_root,
            mod_dir,
            (SEASONS_INI_REL,),
            esperados={SEASONS_INI_REL: datos},
        )

    escribir_archivo_atomico(path, datos)

    if data_root is not None and mod_dir is not None:
        validar_destino_en_mod(path, mod_dir, SEASONS_INI_REL)
        verificar_sin_sombra_en_overwrite(data_root, mod_dir, (SEASONS_INI_REL,))

    return path


__all__ = [
    "CODIGO_A_ESTACION",
    "DEFAULTS_MESES_TAMRIEL",
    "MESES_TAMRIEL",
    "ORDEN_ESTACIONES",
    "SEASONS_INI_REL",
    "SECCION_POR_ESTACION",
    "SeasonsConfig",
    "SeasonsIniError",
    "TipoEstacion",
    "WORLDSPACES_POR_DEFECTO_SEASONS",
    "escribir_seasons_ini",
    "forzar_season_type_bytes",
    "leer_seasons_ini",
    "parsear_seasons_ini",
    "renderizar_seasons_ini",
    "verificar_sin_sombra_en_overwrite",
]
