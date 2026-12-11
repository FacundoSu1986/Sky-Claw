"""Contrato de ``GrassCacheHelperNG.ini`` — emulación del parser C++ de GCH 1.0.3 (PR-G).

Trampas cubiertas (plan ``2026-12-06-grass-cache-ngio-gch.md``, #9 y #10):
- **Distingue mayúsculas** en sección (``[Settings]``) y clave (``SetGrassLoadCreate``,
  ``AutoGrassDistanceSettings``, ``UsingGrassLOD``, ``ForceGrassWorlds``,
  ``ForceNoGrassWorlds``). ``IniEditor`` (case-insensitive) NO sirve para este archivo.
- **Corta comentarios ``#`` inline** al leer valores (``SetGrassLoadCreate = 1 # nota``
  → ``"1"``).
- **Defaults en código cuando falta la clave:** ``0`` para las claves enteras y vacío
  para las listas Force (distintos del INI de fábrica que viene en el zip).
- **Validación ``std::stoi`` estricta:** un valor no numérico (``"true"``, vacío,
  decimal, basura o desbordamiento int32) se rechaza con :class:`GchValorEnteroInvalidoError`
  porque en GCH C++ ``std::stoi`` lanza excepción al cargar el plugin.
- **Edición quirúrgica del token:** reemplaza SOLO el valor, preservando intactos el
  comentario ``#`` inline, el espaciado, el BOM, los EOLs y el resto del archivo, con
  escritura atómica sin ``.bak`` y paso opcional por :func:`verificar_sin_sombra_en_overwrite`.
"""

from __future__ import annotations

import pathlib
import re
from dataclasses import dataclass, field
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

#: Ruta relativa de ``GrassCacheHelperNG.ini`` dentro de un mod MO2 o ``overwrite``.
GCH_INI_REL = pathlib.PurePosixPath("SKSE/Plugins/GrassCacheHelperNG.ini")
#: Sección exacta (case-sensitive) que lee GCH 1.0.3.
GCH_SECTION = "Settings"

#: Claves que GCH 1.0.3 parsea con ``std::stoi`` (int32 con signo).
CLAVES_ENTERAS_GCH: frozenset[str] = frozenset(
    {
        "SetGrassLoadCreate",
        "AutoGrassDistanceSettings",
        "UsingGrassLOD",
    }
)

_INT32_MIN = -(2**31)
_INT32_MAX = 2**31 - 1
_ENTERO_STOI_RE = re.compile(r"^[+-]?[0-9]+$")
_BOM = b"\xef\xbb\xbf"
_DEFAULT_EOL = "\r\n"
_DEFAULT_SEP = " = "


class GchIniError(GrassIniError):
    """Error de lectura, validación o edición de ``GrassCacheHelperNG.ini``."""


class GchValorEnteroInvalidoError(GchIniError):
    """Valor incompatible con ``std::stoi`` (int32) en una clave entera de GCH."""


@dataclass(frozen=True, slots=True)
class GchConfig:
    """Vista efectiva de ``GrassCacheHelperNG.ini`` según el parser de GCH 1.0.3."""

    set_grass_load_create: int = 0
    auto_grass_distance_settings: int = 0
    using_grass_lod: int = 0
    force_grass_worlds: tuple[str, ...] = ()
    force_no_grass_worlds: tuple[str, ...] = ()
    valores_crudos: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))


@dataclass(frozen=True, slots=True)
class GchEditResult:
    """Resultado de una edición quirúrgica sobre ``GrassCacheHelperNG.ini``."""

    changed: bool
    previous_values: Mapping[str, str | None]


@dataclass(frozen=True, slots=True)
class _Line:
    body: str
    eol: str


@dataclass(frozen=True, slots=True)
class _GchKeyHit:
    index: int
    raw_key: str
    lead_ws: str
    value: str
    trail_ws: str
    comment: str


def validar_entero_stoi(clave: str, valor: str | int) -> int:
    """Valida que *valor* sea un entero decimal int32 compatible con ``std::stoi``.

    Rechaza ``bool`` (subclase de ``int`` en Python), cadenas vacías, textos como
    ``"true"``/``"abc"``, flotantes y desbordamientos fuera de ``[-2**31, 2**31 - 1]``.
    """
    if isinstance(valor, bool):
        raise GchValorEnteroInvalidoError(
            f"Clave '{clave}' de GrassCacheHelperNG.ini exige entero int32, no booleano ({valor!r})."
        )
    if isinstance(valor, int):
        numero = valor
    else:
        limpio = valor.strip()
        if not limpio or not _ENTERO_STOI_RE.match(limpio):
            raise GchValorEnteroInvalidoError(
                f"Clave '{clave}' de GrassCacheHelperNG.ini tiene valor no numérico para std::stoi: {valor!r}."
            )
        numero = int(limpio)

    if numero < _INT32_MIN or numero > _INT32_MAX:
        raise GchValorEnteroInvalidoError(
            f"Clave '{clave}' de GrassCacheHelperNG.ini excede el rango int32 de std::stoi: {numero}."
        )
    return numero


def _parsear_lista_mundos(valor: str) -> tuple[str, ...]:
    limpio = valor.strip()
    if len(limpio) >= 2 and limpio[0] == '"' and limpio[-1] == '"':
        limpio = limpio[1:-1]
    return tuple(item.strip() for item in limpio.split(",") if item.strip())


def _leer_lineas_bytes(data: bytes) -> tuple[bool, list[_Line]]:
    has_bom = data.startswith(_BOM)
    if has_bom:
        data = data[len(_BOM) :]
    text = data.decode("utf-8", errors="surrogateescape")

    lines: list[_Line] = []
    body_start = 0
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\r":
            eol = "\r\n" if text[i + 1 : i + 2] == "\n" else "\r"
            lines.append(_Line(body=text[body_start:i], eol=eol))
            i += len(eol)
            body_start = i
        elif ch == "\n":
            lines.append(_Line(body=text[body_start:i], eol="\n"))
            i += 1
            body_start = i
        else:
            i += 1
    if body_start < len(text):
        lines.append(_Line(body=text[body_start:], eol=""))
    return has_bom, lines


def _serializar_lineas(has_bom: bool, lines: list[_Line]) -> bytes:
    text = "".join(f"{line.body}{line.eol}" for line in lines)
    data = text.encode("utf-8", errors="surrogateescape")
    return _BOM + data if has_bom else data


def _seccion_exacta(body: str) -> str | None:
    """Devuelve el nombre de sección (case-sensitive) tras cortar ``#`` inline."""
    sin_comentario = body.split("#", 1)[0].strip()
    if sin_comentario.startswith("[") and sin_comentario.endswith("]") and len(sin_comentario) >= 3:
        return sin_comentario[1:-1].strip()
    return None


def _descomponer_linea_clave(body: str) -> tuple[str, str, str, str, str, str] | None:
    """Descompone una línea ``clave = valor # comentario`` preservando espacios y ``#``.

    Returns:
        ``(raw_key, key_stripped, lead_ws, value_stripped, trail_ws, comment)`` o ``None``.
    """
    limpia = body.lstrip()
    if not limpia or limpia.startswith(("#", ";")):
        return None
    sin_comentario_previo = body.split("#", 1)[0]
    if "=" not in sin_comentario_previo:
        return None

    raw_key, raw_rest = body.split("=", 1)
    key = raw_key.strip()
    if not key:
        return None

    if "#" in raw_rest:
        val_segment, comment_body = raw_rest.split("#", 1)
        comment = "#" + comment_body
    else:
        val_segment = raw_rest
        comment = ""

    value = val_segment.strip()
    if value:
        lead_len = len(val_segment) - len(val_segment.lstrip())
        trail_len = len(val_segment) - len(val_segment.rstrip())
        lead_ws = val_segment[:lead_len]
        trail_ws = val_segment[len(val_segment) - trail_len :] if trail_len else ""
    else:
        lead_ws = val_segment if not comment else (" " if val_segment else "")
        trail_ws = " " if comment else ""

    return raw_key, key, lead_ws, value, trail_ws, comment


def _buscar_clave_exacta(lines: list[_Line], key: str) -> _GchKeyHit | None:
    """Localiza la última ocurrencia exacta de *key* dentro de ``[Settings]``."""
    current: str | None = None
    last_hit: _GchKeyHit | None = None
    for index, line in enumerate(lines):
        header = _seccion_exacta(line.body)
        if header is not None:
            current = header
            continue
        if current != GCH_SECTION:
            continue
        parsed = _descomponer_linea_clave(line.body)
        if parsed is not None and parsed[1] == key:
            raw_key, _, lead_ws, value, trail_ws, comment = parsed
            last_hit = _GchKeyHit(
                index=index,
                raw_key=raw_key,
                lead_ws=lead_ws,
                value=value,
                trail_ws=trail_ws,
                comment=comment,
            )
    return last_hit


def _detectar_eol(lines: list[_Line]) -> str:
    for line in lines:
        if line.eol:
            return line.eol
    return _DEFAULT_EOL


def _limites_seccion_settings(lines: list[_Line]) -> tuple[int, int] | None:
    start: int | None = None
    for i, line in enumerate(lines):
        header = _seccion_exacta(line.body)
        if header is None:
            continue
        if start is not None:
            return start, i
        if header == GCH_SECTION:
            start = i + 1
    return (start, len(lines)) if start is not None else None


def _separador_settings(lines: list[_Line], start: int, end: int) -> str:
    for i in range(end - 1, start - 1, -1):
        parsed = _descomponer_linea_clave(lines[i].body)
        if parsed is not None:
            raw_key, _, lead_ws, _, _, _ = parsed
            trail_ws = raw_key[len(raw_key.rstrip()) :]
            return f"{trail_ws}={lead_ws}"
    return _DEFAULT_SEP


def _insertar_clave_settings(lines: list[_Line], key: str, value: str) -> None:
    eol = _detectar_eol(lines)
    bounds = _limites_seccion_settings(lines)
    if bounds is None:
        if lines and not lines[-1].eol:
            lines[-1] = _Line(body=lines[-1].body, eol=eol)
        lines.append(_Line(body=f"[{GCH_SECTION}]", eol=eol))
        lines.append(_Line(body=f"{key}{_DEFAULT_SEP}{value}", eol=eol))
        return

    start, end = bounds
    sep = _separador_settings(lines, start, end)
    insert_at = end
    while insert_at > start and not lines[insert_at - 1].body.strip():
        insert_at -= 1
    if insert_at > 0 and not lines[insert_at - 1].eol:
        lines[insert_at - 1] = _Line(body=lines[insert_at - 1].body, eol=eol)
    lines.insert(insert_at, _Line(body=f"{key}{sep}{value}", eol=eol))


def parsear_gch_ini(texto: str) -> GchConfig:
    """Parsea ``GrassCacheHelperNG.ini`` emulando el parser C++ de GCH 1.0.3."""
    if texto.startswith("\ufeff"):
        texto = texto[1:]

    valores: dict[str, str] = {}
    seccion_actual: str | None = None

    for linea in texto.splitlines():
        header = _seccion_exacta(linea)
        if header is not None:
            seccion_actual = header
            continue
        if seccion_actual != GCH_SECTION:
            continue
        parsed = _descomponer_linea_clave(linea)
        if parsed is None:
            continue
        _, clave, _, valor, _, _ = parsed
        valores[clave] = valor

    set_load_create = (
        validar_entero_stoi("SetGrassLoadCreate", valores["SetGrassLoadCreate"])
        if "SetGrassLoadCreate" in valores
        else 0
    )
    auto_distance = (
        validar_entero_stoi("AutoGrassDistanceSettings", valores["AutoGrassDistanceSettings"])
        if "AutoGrassDistanceSettings" in valores
        else 0
    )
    using_lod = validar_entero_stoi("UsingGrassLOD", valores["UsingGrassLOD"]) if "UsingGrassLOD" in valores else 0

    return GchConfig(
        set_grass_load_create=set_load_create,
        auto_grass_distance_settings=auto_distance,
        using_grass_lod=using_lod,
        force_grass_worlds=_parsear_lista_mundos(valores.get("ForceGrassWorlds", "")),
        force_no_grass_worlds=_parsear_lista_mundos(valores.get("ForceNoGrassWorlds", "")),
        valores_crudos=MappingProxyType(valores),
    )


def leer_gch_ini(path: pathlib.Path) -> GchConfig:
    """Lee y valida ``GrassCacheHelperNG.ini`` desde disco."""
    datos = path.read_bytes()
    if datos.startswith(_BOM):
        datos = datos[len(_BOM) :]
    texto = datos.decode("utf-8", errors="surrogateescape")
    return parsear_gch_ini(texto)


def editar_gch_bytes(
    data: bytes,
    cambios: Mapping[str, str | int],
) -> tuple[bytes, GchEditResult]:
    """Edita quirúrgicamente los valores de *cambios* dentro de ``[Settings]``.

    Valida todas las claves enteras con :func:`validar_entero_stoi` antes de tocar
    ninguna línea y preserva intactos comentarios ``#`` inline, espaciado, BOM y EOL.
    """
    normalizados: dict[str, str] = {}
    for clave, valor in cambios.items():
        if not clave.strip() or "\r" in clave or "\n" in clave or "=" in clave or "#" in clave:
            raise GchIniError(f"Nombre de clave inválido para GrassCacheHelperNG.ini: {clave!r}")
        if clave in CLAVES_ENTERAS_GCH:
            normalizados[clave] = str(validar_entero_stoi(clave, valor))
        else:
            if isinstance(valor, bool):
                raise GchIniError(f"Clave '{clave}' no acepta booleano crudo ({valor!r}); pasar cadena explícita.")
            texto_valor = str(valor)
            if "\r" in texto_valor or "\n" in texto_valor or "#" in texto_valor:
                raise GchIniError(
                    f"Valor inválido para '{clave}' en GrassCacheHelperNG.ini (no admite saltos ni '#'): {texto_valor!r}"
                )
            normalizados[clave] = texto_valor

    has_bom, lines = _leer_lineas_bytes(data)
    changed = False
    previous_values: dict[str, str | None] = {}

    for clave, nuevo_valor in normalizados.items():
        hit = _buscar_clave_exacta(lines, clave)
        if hit is not None:
            previous_values[clave] = hit.value
            if hit.value == nuevo_valor:
                continue
            if nuevo_valor:
                cuerpo_nuevo = f"{hit.raw_key}={hit.lead_ws}{nuevo_valor}{hit.trail_ws}{hit.comment}"
            elif hit.comment:
                cuerpo_nuevo = f"{hit.raw_key}={hit.lead_ws}{hit.comment}"
            else:
                cuerpo_nuevo = f"{hit.raw_key}="
            lines[hit.index] = _Line(body=cuerpo_nuevo, eol=lines[hit.index].eol)
            changed = True
        else:
            previous_values[clave] = None
            _insertar_clave_settings(lines, clave, nuevo_valor)
            changed = True

    nuevos_bytes = _serializar_lineas(has_bom, lines) if changed else data
    return nuevos_bytes, GchEditResult(changed=changed, previous_values=MappingProxyType(previous_values))


def editar_gch_ini(
    path: pathlib.Path,
    cambios: Mapping[str, str | int],
    *,
    data_root: pathlib.Path | None = None,
    mod_dir: pathlib.Path | None = None,
) -> GchEditResult:
    """Aplica edición quirúrgica y atómica (sin ``.bak``) sobre ``GrassCacheHelperNG.ini``.

    Si se pasan *data_root* y *mod_dir*, ejecuta :func:`verificar_sin_sombra_en_overwrite`
    antes y después de escribir: un conflicto en ``overwrite`` aborta sin mutar *path*.
    """
    if (data_root is None) != (mod_dir is None):
        raise ValueError("data_root y mod_dir deben proveerse juntos para el gate de sombra")

    try:
        original = path.read_bytes()
        existia = True
    except FileNotFoundError:
        original = b""
        existia = False

    nuevos_bytes, resultado = editar_gch_bytes(original, cambios)

    if data_root is not None and mod_dir is not None:
        validar_destino_en_mod(path, mod_dir, GCH_INI_REL)
        verificar_sin_sombra_en_overwrite(
            data_root,
            mod_dir,
            (GCH_INI_REL,),
            esperados={GCH_INI_REL: nuevos_bytes},
        )

    if resultado.changed or not existia:
        escribir_archivo_atomico(path, nuevos_bytes)

    if data_root is not None and mod_dir is not None:
        validar_destino_en_mod(path, mod_dir, GCH_INI_REL)
        verificar_sin_sombra_en_overwrite(data_root, mod_dir, (GCH_INI_REL,))

    return resultado


__all__ = [
    "CLAVES_ENTERAS_GCH",
    "GCH_INI_REL",
    "GCH_SECTION",
    "GchConfig",
    "GchEditResult",
    "GchIniError",
    "GchValorEnteroInvalidoError",
    "editar_gch_bytes",
    "editar_gch_ini",
    "leer_gch_ini",
    "parsear_gch_ini",
    "validar_entero_stoi",
    "verificar_sin_sombra_en_overwrite",
]
