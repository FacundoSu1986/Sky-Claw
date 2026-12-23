"""Ciclo de la pareja plugins/loadorder de un perfil MO2, bajo la reserva de LOOT."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Any

from sky_claw.app.db.load_order_coordination import LoadOrderTransaction
from sky_claw.local.loot.orden_perfil import OrdenIncompatibleError, OrdenPerfil
from sky_claw.local.loot.outcome import LoadOrderSemanticState, LoadOrderUnobservableError, parse_load_order_bytes
from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, _always_active_plugins, _canonical_plugins_state
from sky_claw.local.tools.stage_readiness import capturar_perfil, construir_evidencia_frescura

_ARCHIVOS = ("plugins.txt", "loadorder.txt")


def _contenido(captura: dict[str, bytes | None], nombre: str) -> bytes:
    datos = captura[nombre]
    if datos is None:
        raise OrdenIncompatibleError(f"Falta {nombre} en el perfil de MO2.")
    return datos


class PerfilLoot:
    """Sólo para el runner del perfil VFS de Skyrim SE. No arbitra entre dos editores."""

    def __init__(self, raiz: Path, data: Path, inicial: dict[str, bytes | None]) -> None:
        self.raiz = raiz
        self.data = data
        self.primarios = _always_active_plugins(data)
        self.inicial = inicial
        self.esperada = self.inicial
        # El resolver sólo devuelve archivos existentes. No crear loadorder.txt
        # en perfiles que todavía se gestionan exclusivamente por plugins.txt.
        self.archivos = _ARCHIVOS if self.inicial["loadorder.txt"] is not None else ("plugins.txt",)
        self.orden: OrdenPerfil | None = None
        self._en_ejecucion = False
        self._deriva = False

    def _exigir_vigente(self) -> None:
        if self.esperada != capturar_perfil(self.raiz) or self.primarios != _always_active_plugins(self.data):
            self._deriva = True
            raise OrdenIncompatibleError("Cambió el perfil o el contenido primario durante el sort de LOOT.")

    def sin_lanzamiento(self) -> None:
        """Un rechazo previo al arranque no puede explicar un cambio en plugins.txt."""
        self._en_ejecucion = False

    def admite_restaurar(self, restaurados: frozenset[str]) -> bool:
        """Se reevalúa antes del rollback y de cada restauración, incluida la ruta de error."""
        if self._deriva or self.primarios != _always_active_plugins(self.data):
            return False
        actual = capturar_perfil(self.raiz)
        if self._en_ejecucion:
            # Si LOOT terminó con excepción sólo plugins.txt admite una escritura
            # atribuible al runner. Congelar esa foto para el resto del rollback.
            self.esperada = {**self.inicial, "plugins.txt": actual["plugins.txt"]}
            self._en_ejecucion = False
        return all(
            dato == (self.inicial if str(self.raiz / nombre) in restaurados else self.esperada)[nombre]
            for nombre, dato in actual.items()
        )

    def comprobar_semantica(self, observada: LoadOrderSemanticState | None) -> None:
        self._exigir_vigente()
        huella = tuple(
            sorted((str(self.raiz / n), parse_load_order_bytes(_contenido(self.esperada, n))) for n in self.archivos)
        )
        if huella != observada:
            self._deriva = True
            raise OrdenIncompatibleError("La captura de MO2 difiere de la que se verificó en el sort.")

    def cotejar_snapshots(self, tx: LoadOrderTransaction, destinos: list[Path]) -> None:
        """Exige la cobertura exacta antes de interpretar el contenido, aunque sea inválido."""
        protegidos = {Path(s.original_path): s.checksum for s in tx.snapshots}
        if (
            len(destinos) != len(self.archivos)
            or set(destinos) != {self.raiz / n for n in self.archivos}
            or len(tx.snapshots) != len(destinos)
        ):
            raise OrdenIncompatibleError("Los archivos declarados no concuerdan con el perfil de MO2.")
        for nombre in self.archivos:
            dato = _contenido(self.inicial, nombre)
            if protegidos.get(self.raiz / nombre) != hashlib.sha256(dato).hexdigest():
                self._deriva = True
                raise OrdenIncompatibleError(f"El snapshot de {nombre} no coincide con el perfil.")

    def activacion_invalida(self, error: LoadOrderUnobservableError, semantica: LoadOrderSemanticState) -> bool:
        """Exige un rechazo de contenido reproducible, sin una lectura fallida subyacente."""
        # read_enabled_plugins también envuelve errores de E/S en VfsAttestationError.
        causa = error.__cause__
        if not isinstance(causa, VfsAttestationError) or causa.__cause__ is not None:
            return False
        try:
            self.comprobar_semantica(semantica)
        except (OSError, OrdenIncompatibleError):
            return False
        try:
            _canonical_plugins_state(_contenido(self.inicial, "plugins.txt"), always_active=self.primarios)
        except VfsAttestationError:
            return True
        return False

    def preparar(self, semantica: LoadOrderSemanticState) -> None:
        self.comprobar_semantica(semantica)
        if "loadorder.txt" not in self.archivos:
            return
        self.orden = OrdenPerfil.comprobar(
            _contenido(self.inicial, "loadorder.txt"), _contenido(self.inicial, "plugins.txt"), self.primarios
        )

    def iniciar(self) -> None:
        self._exigir_vigente()
        self._en_ejecucion = True

    def observar_salida(self) -> None:
        """Congela la entrega al volver del runner, antes de esperar otras tareas."""
        entrega = capturar_perfil(self.raiz)
        self._en_ejecucion = False
        if entrega["modlist.txt"] != self.inicial["modlist.txt"]:
            self._deriva = True
            raise OrdenIncompatibleError("modlist.txt cambió durante la ejecución de LOOT.")
        if entrega["loadorder.txt"] != self.inicial["loadorder.txt"]:
            self._deriva = True
            if self.orden is None:
                raise OrdenIncompatibleError("Apareció un loadorder.txt que no estaba en la reserva de LOOT.")
            predicho = self.orden.proyectar(_contenido(entrega, "plugins.txt"))
            self.orden.verificar_pareja(predicho, _contenido(entrega, "loadorder.txt"))
            self._deriva = False
        self.esperada = entrega

    def publicar(self, semantica: LoadOrderSemanticState | None) -> None:
        """Después del testigo y del veredicto. Operación síncrona sin escritor en segundo plano."""
        self.comprobar_semantica(semantica)
        if self.orden is None:
            return
        final = self.orden.proyectar(_contenido(self.esperada, "plugins.txt"))
        if final == self.inicial["loadorder.txt"] or self.esperada["loadorder.txt"] != self.inicial["loadorder.txt"]:
            return
        destino = self.raiz / "loadorder.txt"
        with tempfile.TemporaryDirectory(prefix=".sky-claw-loot-", dir=self.raiz) as directorio:
            nuevo = Path(directorio) / destino.name
            with nuevo.open("xb") as salida:
                salida.write(final)
                salida.flush()
                os.fsync(salida.fileno())
            self._exigir_vigente()
            os.replace(nuevo, destino)
            self.esperada = {**self.esperada, "loadorder.txt": final}
        self._exigir_vigente()

    def evidencia(self) -> dict[str, Any]:
        self._exigir_vigente()
        return construir_evidencia_frescura(self.esperada)

    def nombres(self) -> list[str]:
        datos = _contenido(self.esperada, self.archivos[-1])
        try:
            texto = datos.decode("utf-8-sig")
        except UnicodeDecodeError:
            texto = datos.decode("latin-1")
        return [linea.removeprefix("*") for linea in texto.splitlines() if linea and not linea.startswith("#")]
