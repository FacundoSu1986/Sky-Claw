"""Preparación del cofre con una propuesta y una decisión por paso del runbook P7."""

from __future__ import annotations

import hashlib
import json
import stat
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from sky_claw.local.cofre_evidencia import escribir_evidencia_cofre
from sky_claw.local.frozen_runtime.approval import _crear_json_inmutable
from sky_claw.local.frozen_runtime.clones import admitir_clone_root_path, cargar_runtime_clone_record, validar_clone_id
from sky_claw.local.frozen_runtime.errors import FrozenRuntimeError
from sky_claw.local.frozen_runtime.generation_id import construir_generation_id
from sky_claw.local.frozen_runtime.generations import leer_generation_metadata
from sky_claw.local.frozen_runtime.independence import descripcion_de_enlace
from sky_claw.local.frozen_runtime.owner_consent import IdentidadPropietario, _exigir_identidad_verificada
from sky_claw.local.frozen_runtime.provisioning import (
    CopiaStockVerificada,
    StockReference,
    _exigir_sin_transicion,
    adoptar_copia_stock,
    cargar_digest_aprobado_stock,
    cargar_referencia_stock,
    construir_referencia_stock,
    crear_runtime_clone_desde_generation,
    publicar_generation_desde_stock,
    verificar_procedencia_stock_generacion,
    verificar_runtime_setup,
)
from sky_claw.local.frozen_runtime.root_lock import participant_lock
from sky_claw.local.frozen_runtime.state import load_frozen_runtime_state
from sky_claw.local.frozen_runtime.storage import (
    active_state_path,
    admitir_storage_root,
    generations_state_dir,
    initialize_frozen_runtime_storage,
    state_dir,
)
from sky_claw.local.frozen_runtime.storage_models import RuntimeCloneLifecycle


class PreparacionCofreError(FrozenRuntimeError):
    """No se puede continuar con una preparación incompleta o ambigua."""


@dataclass(frozen=True, slots=True)
class PropuestaPreparacion:
    paso: str
    resumen: str
    huella: str
    _referencia: StockReference = field(compare=False, repr=False)
    _copia: CopiaStockVerificada | None = field(compare=False, repr=False)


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
    def _registro_adopcion(self) -> Path:
        return state_dir(self.storage_root) / f"cofre-adopcion-{self.clone_id}.json"

    def _referencia_aprobada(self) -> StockReference:
        if not _archivo_presente(self.stock_reference_file):
            raise PreparacionCofreError("Falta el registro de la versión aprobada.")
        referencia = cargar_referencia_stock(self.stock_reference_file.read_bytes())
        if referencia.reference_digest != cargar_digest_aprobado_stock(self.approved_stock_reference_digest_file):
            raise PreparacionCofreError("La versión de la copia ya no coincide con la primera aprobación.")
        return referencia

    def _alcance(self, paso: str, referencia: StockReference, rutas: tuple[Path, ...]) -> str:
        alcance = [paso, referencia.reference_digest, self.clone_id, [str(ruta) for ruta in rutas]]
        return hashlib.sha256(json.dumps(alcance, ensure_ascii=False).encode("utf-8")).hexdigest()

    def _siguiente_paso(self, rutas: tuple[Path, ...]) -> str | None:
        if not _archivo_presente(self.approved_stock_reference_digest_file):
            return "A1"
        referencia = self._referencia_aprobada()
        if not load_frozen_runtime_state(active_state_path(self.storage_root)).found:
            return "A2"
        _exigir_sin_transicion(self.storage_root)
        if not _archivo_presente(self._registro_adopcion):
            return "A3"
        try:
            adopcion = json.loads(self._registro_adopcion.read_bytes())
        except (UnicodeError, ValueError) as exc:
            raise PreparacionCofreError("No se puede leer el registro de la copia aprobada.") from exc
        if not isinstance(adopcion, dict) or adopcion.get("huella") != self._alcance("A3", referencia, rutas):
            raise PreparacionCofreError("Cambió el alcance de la copia aprobada. Revisá sus rutas y versión.")
        generacion = construir_generation_id(referencia.expected_runtime.game_version, referencia.expected_tree)
        if not _archivo_presente(generations_state_dir(self.storage_root) / f"{generacion}.json"):
            return "A4a"
        metadata = leer_generation_metadata(self.storage_root, generacion)
        if metadata.tree_digest != referencia.expected_tree or metadata.runtime_identity != referencia.expected_runtime:
            raise PreparacionCofreError("El contenido guardado no coincide con la versión que se aprobó.")
        registro = cargar_runtime_clone_record(self.storage_root, self.clone_id)
        if registro is None:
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

    def _proponer(self, paso: str, rutas: tuple[Path, ...]) -> PropuestaPreparacion:
        if paso != self._siguiente_paso(rutas):
            raise PreparacionCofreError("La aprobación ya no corresponde al paso actual del cofre.")
        copia = None
        if paso == "A1":
            verificar_runtime_setup(self.stock_source_root, verificar_mic_ejecutables=False)
            referencia = construir_referencia_stock(self.stock_source_root)
            version = referencia.expected_runtime.game_version
            if _archivo_presente(self.stock_reference_file):
                anterior = cargar_referencia_stock(self.stock_reference_file.read_bytes())
                if anterior != referencia:
                    raise PreparacionCofreError("La referencia existente pertenece a otra copia de Skyrim.")
        else:
            referencia = self._referencia_aprobada()
            version = referencia.expected_runtime.game_version
        if paso in {"A3", "A4a"}:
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
            "A3": f"Verificar y aceptar la copia {self.stock_source_root} para guardar Skyrim {version}.",
            "A4a": f"Guardar Skyrim {version} de {self.stock_source_root} en {self.storage_root}.",
            "A4b": f"Preparar la copia de Skyrim {version} para jugar desde {self.clone_parent / self.clone_id}.",
        }[paso]
        return PropuestaPreparacion(paso, resumen, self._alcance(paso, referencia, rutas), referencia, copia)

    def proponer(self, paso: str) -> PropuestaPreparacion:
        return self._proponer(paso, self._rutas_admitidas())

    def ejecutar(self, propuesta: PropuestaPreparacion, identidad: IdentidadPropietario) -> None:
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
        recibo = archivo_aprobado.with_name(f"cofre-aprobacion-{uuid.uuid4().hex}.json")
        escribir_evidencia_cofre(recibo, json.dumps(decision, ensure_ascii=False))
        referencia = actual._referencia
        if actual.paso == "A1":
            if not _archivo_presente(self.stock_reference_file):
                escribir_evidencia_cofre(self.stock_reference_file, json.dumps(referencia.como_dict()))
            # La referencia y el comprobante de autorización se publican primero.
            # El digest es el punto de compromiso que habilita A2.
            escribir_evidencia_cofre(archivo_aprobado, referencia.reference_digest + "\n")
        elif actual.paso == "A2":
            resultado = initialize_frozen_runtime_storage(
                self.storage_root, managed_source_root=self.managed_source_root
            )
            if not resultado.success:
                raise PreparacionCofreError("No se pudo preparar la carpeta del cofre.")
        elif actual.paso == "A3":
            with participant_lock(self.storage_root) as handle:
                handle.assert_owned()
                if self._siguiente_paso(self._rutas_admitidas()) != "A3":
                    raise PreparacionCofreError("La preparación cambió. Actualizá la tarjeta del cofre.")
                if self._referencia_aprobada() != referencia:
                    raise PreparacionCofreError("La referencia cambió después de la aprobación.")
                _crear_json_inmutable(self._registro_adopcion, decision)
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
