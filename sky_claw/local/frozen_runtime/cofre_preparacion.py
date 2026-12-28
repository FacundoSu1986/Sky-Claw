"""Preparación del cofre con una propuesta y una decisión por paso del runbook P7."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import threading
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from sky_claw.local.cofre_evidencia import escribir_evidencia_cofre
from sky_claw.local.frozen_runtime.clones import admitir_clone_root_path, cargar_runtime_clone_record, validar_clone_id
from sky_claw.local.frozen_runtime.errors import FrozenRuntimeError
from sky_claw.local.frozen_runtime.generation_id import construir_generation_id
from sky_claw.local.frozen_runtime.generations import leer_generation_metadata
from sky_claw.local.frozen_runtime.independence import descripcion_de_enlace, verificar_sin_multilinks
from sky_claw.local.frozen_runtime.membership import (
    DirectoryMembershipError,
    capturar_membership_directorios,
    exigir_coherencia_archivos_membership,
)
from sky_claw.local.frozen_runtime.owner_consent import IdentidadPropietario, _exigir_identidad_verificada
from sky_claw.local.frozen_runtime.provisioning import (
    CopiaStockVerificada,
    StockReference,
    _exigir_sin_transicion,
    _sidecar_path,
    adoptar_copia_stock,
    cargar_digest_aprobado_stock,
    cargar_referencia_stock,
    construir_referencia_stock,
    crear_runtime_clone_desde_generation,
    publicar_generation_desde_stock,
    verificar_procedencia_stock_generacion,
    verificar_runtime_setup,
)
from sky_claw.local.frozen_runtime.root_lock import (
    LockDisposition,
    inspect_frozen_runtime_root_lock,
    soltar_lock_de_un_proceso_muerto,
)
from sky_claw.local.frozen_runtime.state import load_frozen_runtime_state
from sky_claw.local.frozen_runtime.storage import (
    active_state_path,
    admitir_storage_root,
    generation_dir,
    generations_state_dir,
    initialize_frozen_runtime_storage,
)
from sky_claw.local.frozen_runtime.storage_models import RuntimeCloneLifecycle
from sky_claw.local.runtime_vault.inventory import inventory_tree, lecturas_compartidas
from sky_claw.local.runtime_vault.models import InventoryError
from sky_claw.local.runtime_vault.verification import tree_digest_from_files

#: SHA-256 en hexadecimal.
_LARGO_HUELLA = 64


class PreparacionCofreError(FrozenRuntimeError):
    """No se puede continuar con una preparación incompleta o ambigua."""


class CopiaEnCursoError(PreparacionCofreError):
    """Skyrim se está copiando ahora, en este Sky-Claw o en otro."""


class CopiaInterrumpidaError(PreparacionCofreError):
    """Una copia se cortó antes de terminar y el motor no escribe sobre lo que quedó."""

    def __init__(self, restos: tuple[Path, ...]) -> None:
        self.restos = restos
        super().__init__(f"Una copia de Skyrim quedó a medias en: {', '.join(map(str, restos))}")


class RegistroInterrumpidoError(PreparacionCofreError):
    """La escritura de un registro se cortó. Se conserva: apartarlo lo decide el propietario."""

    def __init__(self, ruta: Path) -> None:
        self.ruta = ruta
        super().__init__(f"Un registro del cofre quedó a medias: {ruta}")


@dataclass(frozen=True, slots=True)
class _EvidenciaFuente:
    arbol: str
    directorios: str
    setup: str


@dataclass(frozen=True, slots=True)
class PropuestaPreparacion:
    paso: str
    resumen: str
    huella: str
    _referencia: StockReference | None = field(compare=False, repr=False)
    _copia: CopiaStockVerificada | None = field(compare=False, repr=False)
    _fuente: _EvidenciaFuente | None = field(default=None, compare=False, repr=False)


def _admitir_ruta(ruta: Path, *, steam: bool = False) -> Path:
    if not ruta.is_absolute() or ".." in ruta.parts or ruta.parent == ruta:
        raise PreparacionCofreError(f"Elegí una ruta completa para el cofre. Ruta recibida: {ruta}")
    if any(":" in parte or parte != parte.rstrip(" .") for parte in ruta.parts[1:]):
        raise PreparacionCofreError(f"La ruta tiene un nombre ambiguo: {ruta}")
    if descripcion_de_enlace(ruta) is not None:
        raise PreparacionCofreError(f"No se puede usar una ruta redirigida o inaccesible: {ruta}")
    canonica = ruta.resolve()
    if not steam and any(parte.casefold() == "steamapps" for parte in canonica.parts):
        raise PreparacionCofreError(f"Elegí una ruta fuera de las carpetas de Steam: {ruta}")
    return canonica


def _archivo_presente(ruta: Path) -> bool:
    if descripcion_de_enlace(ruta) is not None:
        raise PreparacionCofreError(f"No se puede comprobar el registro del cofre: {ruta}")
    try:
        observado = ruta.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(observado.st_mode) or observado.st_nlink != 1:
        raise PreparacionCofreError(f"El registro del cofre no es un archivo independiente: {ruta}")
    return True


def _exigir_json_completo(ruta: Path) -> None:
    """Un JSON cortado a la mitad nunca es válido. Un contenido completo pero ajeno sigue otro camino."""
    try:
        json.loads(ruta.read_bytes())
    except ValueError as exc:
        raise RegistroInterrumpidoError(ruta) from exc


def _exigir_huella_completa(ruta: Path) -> None:
    with ruta.open("rb") as registro:
        contenido = registro.read(_LARGO_HUELLA + 1)
    if len(contenido.strip()) < _LARGO_HUELLA:
        raise RegistroInterrumpidoError(ruta)


def _se_solapan(primera: Path, segunda: Path) -> bool:
    return primera.is_relative_to(segunda) or segunda.is_relative_to(primera)


@dataclass(frozen=True, slots=True)
class CofrePreparacion:
    storage_root: Path
    managed_source_root: Path
    stock_source_root: Path
    clone_parent: Path
    clone_id: str
    stock_reference_file: Path
    approved_stock_reference_digest_file: Path

    def __post_init__(self) -> None:
        object.__setattr__(self, "clone_id", validar_clone_id(self.clone_id))

    def _rutas_admitidas(self) -> tuple[Path, ...]:
        directorios = (
            _admitir_ruta(self.storage_root),
            _admitir_ruta(self.managed_source_root, steam=True),
            _admitir_ruta(self.stock_source_root),
            _admitir_ruta(self.clone_parent),
        )
        evidencia = (
            _admitir_ruta(self.stock_reference_file),
            _admitir_ruta(self.approved_stock_reference_digest_file),
            _admitir_ruta(self._registro_fuente),
        )
        rutas = (*directorios, *evidencia)
        if any(_se_solapan(ruta, otra) for indice, ruta in enumerate(rutas) for otra in rutas[indice + 1 :]):
            raise PreparacionCofreError("Elegí ubicaciones separadas para Skyrim, el cofre, la copia y sus registros.")
        admision = admitir_storage_root(self.storage_root, managed_source_root=self.managed_source_root)
        if not admision.success:
            raise PreparacionCofreError("La carpeta elegida para el cofre no se puede usar.")
        for ruta in (*directorios[1:], *(archivo.parent for archivo in evidencia)):
            if not ruta.is_dir():
                raise PreparacionCofreError(f"Elegí una carpeta existente: {ruta}")
        admitir_clone_root_path(
            self.clone_parent / self.clone_id,
            storage_root=self.storage_root,
            managed_source_root=self.managed_source_root,
        )
        return rutas

    @property
    def _registro_fuente(self) -> Path:
        return self.approved_stock_reference_digest_file.with_name(f"cofre-aprobacion-a3-{self.clone_id}.json")

    def _fuente_aprobada(self, rutas: tuple[Path, ...]) -> _EvidenciaFuente | None:
        if not _archivo_presente(self._registro_fuente):
            return None
        _exigir_json_completo(self._registro_fuente)
        try:
            recibo = json.loads(self._registro_fuente.read_bytes())
            if not isinstance(recibo, dict) or recibo.get("paso") != "A3":
                raise ValueError("paso inesperado")
            datos = recibo.get("fuente")
            if (
                not isinstance(datos, dict)
                or set(datos) != {"arbol", "directorios", "setup"}
                or not all(isinstance(valor, str) and valor for valor in datos.values())
            ):
                raise ValueError("evidencia incompleta")
            fuente = _EvidenciaFuente(**datos)
        except (UnicodeError, ValueError) as exc:
            raise PreparacionCofreError("No se puede leer la aprobación de la fuente del cofre.") from exc
        if recibo.get("huella") != self._alcance("A3", asdict(fuente), rutas):
            raise PreparacionCofreError("Cambió el alcance de la fuente aprobada. Revisá sus rutas y versión.")
        return fuente

    def _referencia_aprobada(self) -> StockReference:
        if not _archivo_presente(self.stock_reference_file):
            raise PreparacionCofreError("Falta el registro de la versión aprobada.")
        referencia = cargar_referencia_stock(self.stock_reference_file.read_bytes())
        if referencia.reference_digest != cargar_digest_aprobado_stock(self.approved_stock_reference_digest_file):
            raise PreparacionCofreError("La versión de la copia ya no coincide con la primera aprobación.")
        return referencia

    def _alcance(self, paso: str, evidencia: str | dict[str, str], rutas: tuple[Path, ...]) -> str:
        alcance = [paso, evidencia, self.clone_id, [os.path.normcase(ruta) for ruta in rutas]]
        return hashlib.sha256(json.dumps(alcance, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()

    def _exigir_sin_copia_a_medias(self, *destinos: Path, publicada: Callable[[], bool]) -> None:
        """Antes de copiar no tiene que haber nada en el destino. Solo lee: qué se borra lo decide el propietario."""
        restos = tuple(destino for destino in destinos if os.path.lexists(destino))
        if not restos:
            return
        lock = inspect_frozen_runtime_root_lock(self.storage_root).disposition
        # Pudo terminar entre la lectura del registro y la del lock.
        if lock in (LockDisposition.HELD_BY_LIVE_OWNER, LockDisposition.ACQUIRING) or publicada():
            raise CopiaEnCursoError("Skyrim se está copiando. Esperá a que termine.")
        if lock not in (LockDisposition.FREE, LockDisposition.ORPHANED):
            raise PreparacionCofreError("No se pudo confirmar si la copia de Skyrim sigue en curso.")
        raise CopiaInterrumpidaError(restos)

    def _siguiente_paso(self, rutas: tuple[Path, ...]) -> str | None:
        inicializado = load_frozen_runtime_state(active_state_path(self.storage_root)).found
        if inicializado:
            _exigir_sin_transicion(self.storage_root)
        fuente = self._fuente_aprobada(rutas)
        if fuente is None:
            return "A3"
        if not _archivo_presente(self.approved_stock_reference_digest_file):
            if _archivo_presente(self.stock_reference_file):
                _exigir_json_completo(self.stock_reference_file)
            return "A1"
        _exigir_huella_completa(self.approved_stock_reference_digest_file)
        referencia = self._referencia_aprobada()
        if (
            fuente.arbol != referencia.expected_tree.digest
            or fuente.directorios != referencia.directory_membership.digest
        ):
            raise PreparacionCofreError("La referencia guardada difiere de la fuente aprobada.")
        if not inicializado:
            return "A2"
        generacion = construir_generation_id(referencia.expected_runtime.game_version, referencia.expected_tree)
        registro_version = generations_state_dir(self.storage_root) / f"{generacion}.json"
        if not _archivo_presente(registro_version):
            self._exigir_sin_copia_a_medias(
                generation_dir(self.storage_root, generacion),
                _sidecar_path(self.storage_root, generacion),
                publicada=lambda: _archivo_presente(registro_version),
            )
            return "A4a"
        metadata = leer_generation_metadata(self.storage_root, generacion)
        if metadata.tree_digest != referencia.expected_tree or metadata.runtime_identity != referencia.expected_runtime:
            raise PreparacionCofreError("El contenido guardado no coincide con la versión que se aprobó.")
        registro = cargar_runtime_clone_record(self.storage_root, self.clone_id)
        if registro is None:
            self._exigir_sin_copia_a_medias(
                self.clone_parent / self.clone_id,
                publicada=lambda: cargar_runtime_clone_record(self.storage_root, self.clone_id) is not None,
            )
            return "A4b"
        if registro.source_generation_id != generacion or Path(registro.root_path) != self.clone_parent / self.clone_id:
            raise PreparacionCofreError("El destino de juego ya se usa en otra preparación.")
        if registro.lifecycle is RuntimeCloneLifecycle.PROVISIONING:
            return "A4b"
        if registro.lifecycle is not RuntimeCloneLifecycle.PROVISIONED:
            raise PreparacionCofreError("La copia para jugar requiere una revisión antes de sellar.")
        setup = verificar_runtime_setup(Path(registro.root_path))
        if setup.setup_id != registro.verified_runtime_setup_id:
            raise PreparacionCofreError("La configuración de la copia para jugar cambió después de verificarla.")
        return None

    def validar_configuracion(self) -> None:
        self._rutas_admitidas()

    def siguiente_paso(self) -> str | None:
        return self._siguiente_paso(self._rutas_admitidas())

    def _proponer_fuente(self, rutas: tuple[Path, ...]) -> PropuestaPreparacion:
        raiz = self.stock_source_root
        setup = verificar_runtime_setup(raiz, verificar_mic_ejecutables=False)
        try:
            archivos = inventory_tree(raiz)
            directorios = capturar_membership_directorios(raiz)
            exigir_coherencia_archivos_membership(archivos, directorios)
        except (InventoryError, DirectoryMembershipError) as exc:
            raise PreparacionCofreError("No se puede inventariar la fuente del cofre.") from exc
        independencia = verificar_sin_multilinks(raiz, etiqueta="fuente del cofre")
        if not independencia.success:
            raise PreparacionCofreError(independencia.message)
        inventario = {archivo.rel_path.casefold(): (archivo.size, archivo.digest) for archivo in archivos}
        if any(
            inventario.get(critico.rel_path.casefold()) != (critico.size, critico.digest)
            for critico in setup.critical_files
        ):
            raise PreparacionCofreError("El lanzador de la fuente cambió durante la verificación.")
        evidencia = _EvidenciaFuente(tree_digest_from_files(archivos).digest, directorios.digest, setup.setup_id)
        resumen = f"Aceptar la copia de Skyrim {setup.runtime_identity.game_version} con SKSE en {raiz}."
        return PropuestaPreparacion("A3", resumen, self._alcance("A3", asdict(evidencia), rutas), None, None, evidencia)

    def _proponer(self, paso: str, rutas: tuple[Path, ...]) -> PropuestaPreparacion:
        if paso != self._siguiente_paso(rutas):
            raise PreparacionCofreError("La aprobación ya no corresponde al paso actual del cofre.")
        if paso == "A3":
            return self._proponer_fuente(rutas)
        copia = None
        if paso == "A1":
            setup = verificar_runtime_setup(self.stock_source_root, verificar_mic_ejecutables=False)
            referencia = construir_referencia_stock(self.stock_source_root)
            fuente = _EvidenciaFuente(
                referencia.expected_tree.digest, referencia.directory_membership.digest, setup.setup_id
            )
            if self._fuente_aprobada(rutas) != fuente or setup.runtime_identity != referencia.expected_runtime:
                raise PreparacionCofreError("La fuente cambió después de su aprobación.")
            if _archivo_presente(self.stock_reference_file):
                anterior = cargar_referencia_stock(self.stock_reference_file.read_bytes())
                if anterior != referencia:
                    raise PreparacionCofreError("La referencia existente pertenece a otra copia de Skyrim.")
        else:
            referencia = self._referencia_aprobada()
        version = referencia.expected_runtime.game_version
        if paso == "A4a":
            copia = adoptar_copia_stock(
                self.stock_source_root,
                referencia,
                storage_root=self.storage_root,
                managed_source_root=self.managed_source_root,
            )
        if paso == "A4b":
            verificar_procedencia_stock_generacion(
                self.storage_root,
                construir_generation_id(version, referencia.expected_tree),
                approved_reference_digest=referencia.reference_digest,
                require_approved_digest=True,
            )
        resumen = {
            "A1": f"Registrar Skyrim {version} desde {self.stock_source_root}. "
            f"Guardar la referencia en {self.stock_reference_file} y su aprobación "
            f"en {self.approved_stock_reference_digest_file}. Huella: {referencia.reference_digest}",
            "A2": f"Preparar la carpeta {self.storage_root} para conservar Skyrim {version}.",
            "A4a": f"Guardar Skyrim {version} de {self.stock_source_root} en {self.storage_root}.",
            "A4b": f"Preparar la copia de Skyrim {version} para jugar desde {self.clone_parent / self.clone_id}.",
        }[paso]
        return PropuestaPreparacion(
            paso, resumen, self._alcance(paso, referencia.reference_digest, rutas), referencia, copia
        )

    @lecturas_compartidas()
    def proponer(self, paso: str) -> PropuestaPreparacion:
        return self._proponer(paso, self._rutas_admitidas())

    @lecturas_compartidas()
    def ejecutar(
        self,
        propuesta: PropuestaPreparacion,
        identidad: IdentidadPropietario,
        cancelacion: threading.Event | None = None,
    ) -> None:
        _exigir_identidad_verificada(identidad)
        rutas = self._rutas_admitidas()
        actual = self._proponer(propuesta.paso, rutas)
        if actual != propuesta:
            raise PreparacionCofreError("La copia o su destino cambiaron. Pedí otra aprobación para este paso.")

        decision: dict[str, object] = {
            "paso": actual.paso,
            "huella": actual.huella,
            "resumen": actual.resumen,
            "propietario": identidad.sujeto,
            "superficie": identidad.superficie.value,
        }
        archivo_aprobado = self.approved_stock_reference_digest_file
        if actual.paso == "A3":
            assert actual._fuente is not None
            decision["fuente"] = asdict(actual._fuente)
            # A3 deja su comprobante fuera del cofre: A2 todavía no creó el storage.
            recibo = self._registro_fuente
        else:
            recibo = archivo_aprobado.with_name(f"cofre-aprobacion-{uuid.uuid4().hex}.json")
        contenido = json.dumps(decision, ensure_ascii=False)
        # Con el comprobante publicado rigen la finalización y la recuperación del paso.
        if cancelacion is not None and cancelacion.is_set():
            raise PreparacionCofreError("La preparación del cofre se canceló antes de escribir.")
        escribir_evidencia_cofre(recibo, contenido)
        if actual.paso == "A3":
            return

        referencia = actual._referencia
        assert referencia is not None
        if actual.paso == "A1":
            if not _archivo_presente(self.stock_reference_file):
                escribir_evidencia_cofre(self.stock_reference_file, json.dumps(referencia.como_dict()))
            # La referencia y el comprobante de autorización se publican primero.
            # El digest es el punto de compromiso que habilita A2.
            escribir_evidencia_cofre(archivo_aprobado, referencia.reference_digest + "\n")
            return

        soltar_lock_de_un_proceso_muerto(self.storage_root)
        if actual.paso == "A2":
            resultado = initialize_frozen_runtime_storage(
                self.storage_root, managed_source_root=self.managed_source_root
            )
            if not resultado.success:
                raise PreparacionCofreError("No se pudo preparar la carpeta del cofre.")
        elif actual.paso == "A4a":
            copia = actual._copia
            if copia is None:
                raise PreparacionCofreError("Hay que verificar la copia disponible antes de guardarla.")
            guardado = publicar_generation_desde_stock(self.storage_root, copia)
            if not guardado.success:
                raise PreparacionCofreError(guardado.message)
        else:
            lista = crear_runtime_clone_desde_generation(
                self.storage_root,
                construir_generation_id(referencia.expected_runtime.game_version, referencia.expected_tree),
                self.clone_parent,
                self.clone_id,
                managed_source_root=self.managed_source_root,
            )
            if not lista.success:
                raise PreparacionCofreError(lista.message)
