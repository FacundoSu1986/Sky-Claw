"""Conciliación de la pareja de archivos de Skyrim SE que consume MO2.

En juegos con activación por asterisco, LOOT puede guardar exclusivamente
plugins.txt. El orden completo de MO2 incluye además las entradas primarias.
Sólo se permite permutar posiciones ya observadas, incluidas las inactivas.
"""

from __future__ import annotations

import codecs
from dataclasses import dataclass

from sky_claw.local.loot.outcome import parse_load_order_bytes
from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, _case_insensitive_key, _validated_plugin_name


class OrdenIncompatibleError(ValueError):
    """El perfil no acredita un orden único y sin pérdida de entradas."""


def _entradas(datos: bytes, *, completo: bool) -> dict[str, tuple[bytes, bool]]:
    entradas: dict[str, tuple[bytes, bool]] = {}
    for nombre, activo in parse_load_order_bytes(datos.removeprefix(codecs.BOM_UTF8)):
        try:
            clave = _case_insensitive_key(_validated_plugin_name(nombre))
        except VfsAttestationError as exc:
            raise OrdenIncompatibleError("Entrada de plugin ilegible en el perfil de MO2.") from exc
        if clave in entradas or (completo and activo) or nombre != nombre.strip():
            raise OrdenIncompatibleError("Entrada duplicada o ambigua en el perfil de MO2.")
        entradas[clave] = nombre, activo
    return entradas


@dataclass(frozen=True, slots=True)
class OrdenPerfil:
    """Estado inicial congruente. Sólo se proyecta el orden relativo de los no primarios."""

    completo: bytes
    primarios: frozenset[str]
    activacion: dict[str, bool]

    @classmethod
    def comprobar(cls, orden: bytes, plugins: bytes, primarios: frozenset[str]) -> OrdenPerfil:
        completo = _entradas(orden, completo=True)
        perfil = _entradas(plugins, completo=False)
        activacion = {k: activo for k, (_, activo) in perfil.items() if k not in primarios}
        if [k for k in completo if k not in primarios] != list(activacion):
            raise OrdenIncompatibleError("plugins.txt y loadorder.txt ya discrepan. Sincronizá el perfil en MO2.")
        return cls(orden, primarios, activacion)

    def proyectar(self, plugins: bytes) -> bytes:
        """Conserva grafía, comentarios, BOM, posiciones fijas y finales de línea del perfil."""
        perfil = _entradas(plugins, completo=False)
        orden = {k: activo for k, (_, activo) in perfil.items() if k not in self.primarios}
        if orden != self.activacion:
            raise OrdenIncompatibleError("LOOT cambió la pertenencia o activación de plugins del perfil.")
        if list(orden) == list(self.activacion):
            return self.completo
        original = _entradas(self.completo, completo=True)
        nombres = iter(original[k][0] for k in orden)
        bom = codecs.BOM_UTF8 if self.completo.startswith(codecs.BOM_UTF8) else b""
        filas = self.completo.removeprefix(bom).split(b"\n")
        for i, fila in enumerate(filas):
            nombre = fila.removesuffix(b"\r")
            if nombre and not nombre.startswith(b"#") and _case_insensitive_key(nombre) in self.activacion:
                filas[i] = next(nombres) + fila[len(nombre) :]
        return bom + b"\n".join(filas)

    def verificar_pareja(self, esperado: bytes, observado: bytes) -> None:
        """Si la herramienta escribió ambos, también tiene que conservar los primarios."""
        if list(_entradas(esperado, completo=True)) != list(_entradas(observado, completo=True)):
            raise OrdenIncompatibleError("loadorder.txt cambió a un orden distinto del que entregó LOOT.")
