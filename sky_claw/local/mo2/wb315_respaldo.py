"""Respaldo previo y propiedad de la única alta física de WB315.

La restauración automática sólo es posible antes de despachar a Qt. Desde
entonces MO2 puede conservar cambios en memoria. Conservar la reserva y los
archivos es preferible a competir con el gestor por el perfil.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path

from sky_claw.app.db.snapshot_manager import FileSnapshotManager, SnapshotInfo
from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2 import wb315_salida as salida
from sky_claw.local.mo2 import wb315_transaction as tx
from sky_claw.local.mo2.wb315_recursos import bsas_en_ini
from sky_claw.local.mo2.wrye_bash_contract import _path
from sky_claw.local.tools.etapa6_testigos import ReservaWB315

_LISTAS = ("modlist.txt", "plugins.txt", "loadorder.txt")
_BSA = "archives.txt"
_BLOQUE = 1024**2


def _digest(archivo: Path) -> str | None:
    try:
        _path(archivo).lstat()
    except FileNotFoundError:
        return None
    return lab.digest(archivo)


def _originales(perfil: Path) -> dict[Path, str | None]:
    mo = perfil.parent.parent
    local = mo.parent / "WB315/organizador/local/Skyrim Special Edition"
    archivos = [perfil / n for n in (*_LISTAS, _BSA, "lockedorder.txt", "settings.ini", "initweaks.ini")]
    archivos.extend([mo / "ModOrganizer.ini", local / "plugins.txt", local / "loadorder.txt"])
    # Incluye ausencias, los INI locales y los archivos auxiliares que guarde MO2.
    # No se toca el contenido de partidas de otros perfiles.
    archivos.extend(p for p in _path(perfil).iterdir() if _path(p).is_file())
    return {p: _digest(p) for p in dict.fromkeys(archivos)}


def autoridad(perfil: Path) -> str:
    return lab._pin_canonico({str(k): v for k, v in _originales(perfil).items()})


def _es_la_lista_de_mo2(archivo: Path, sha256: str | None, publicada: salida.VistaPublicada) -> bool:
    """MO2 2.5.2 la vacía al lanzar un programa y la rehace al releer, así que puede completarla recién al activar.

    Anota los BSA a la vista cuyo nombre empieza con el de un plugin activo. También los que declara el
    ``Skyrim.ini`` del perfil, salvo que la persona haya desactivado esa opción. El juego y Wrye Bash no
    la leen, pero cualquier otro contenido lo escribió otro programa.
    """
    if sha256 is None:
        return False
    with _path(archivo).open("rb") as f:
        datos = f.read(_BLOQUE)
    if hashlib.sha256(datos).hexdigest() != sha256:
        return False
    try:
        *nombres, resto = datos.decode("utf-8").lower().split("\r\n")
    except UnicodeDecodeError:
        return False
    activos = tuple(n[: -len(".esp")] for n, i in publicada.respuesta["orden"].items() if i >= 0)
    propios = {n for n in publicada.bsa if n.startswith(activos)}
    declarados = bsas_en_ini(archivo.with_name("Skyrim.ini")) & publicada.bsa
    anotados = set(nombres)
    return not resto and len(anotados) == len(nombres) and propios <= anotados <= propios | declarados


@dataclass(frozen=True, slots=True)
class Respaldo:
    perfil: Path
    originales: dict[Path, str | None]
    archivos: tuple[SnapshotInfo, ...]
    registro: Path
    huella: str
    destinos: tuple[str, ...]

    def comprobar(self, *, publicada: salida.VistaPublicada | None = None) -> None:
        """``publicada`` es la vista que MO2 ya confirmó. Sin ella no pudo cambiar ningún archivo."""
        if _digest(self.registro) != self.huella or any(
            _digest(Path(s.snapshot_path)) != s.checksum for s in self.archivos
        ):
            raise ValueError("El respaldo de activación quedó incompleto.")
        actual = _originales(self.perfil)
        esperados = self.originales.copy()
        if publicada is not None:
            for nombre in _LISTAS:
                esperados.pop(self.perfil / nombre, None)
                actual.pop(self.perfil / nombre, None)
            bsa = self.perfil / _BSA
            if actual[bsa] != esperados[bsa] and _es_la_lista_de_mo2(bsa, actual[bsa], publicada):
                esperados[bsa] = actual[bsa]
        if actual != esperados:
            raise ValueError("Cambios ajenos a la activación en la instancia.")


async def guardar(perfil: Path, gestor: FileSnapshotManager, generacion: str, tx_id: int) -> Respaldo:
    mo = perfil.parent.parent
    wb = mo.parent / "WB315"
    almacen = salida.almacen_copia(mo)
    carpeta = wb / "activaciones" / generacion
    originales = await tx.fenced_io(_originales, perfil)
    destino = salida.destino(mo)
    if not _path(gestor._snapshot_dir).is_relative_to(wb / "control"):
        raise ValueError("El gestor de respaldos no pertenece a la copia.")
    previos = {**originales, almacen.ruta: await tx.fenced_io(_digest, almacen.ruta)}
    ausentes = (destino.parent, destino, destino.parent / "meta.ini")
    if any(_path(p).exists() for p in ausentes):
        raise ValueError("El destino ya existe.")
    copias = []
    for p, h in previos.items():
        if h is not None:
            copia = await tx.fenced_task(gestor.create_snapshot(p, metadata={"pipeline_stage": 6, "tx_id": tx_id}))
            if copia.checksum != h or not _path(copia.snapshot_path).is_relative_to(gestor._snapshot_dir):
                raise ValueError("El origen cambió durante la copia de seguridad.")
            copias.append(copia)
    # El índice es evidencia inmutable, no el recibo de etapa 6. Los slots ajenos
    # del almacén nunca se restauran por copia del archivo completo.
    registro = _path(carpeta / "antes.json")
    await tx.fenced_io(carpeta.mkdir, parents=True, exist_ok=False)
    await tx.fenced_io(
        tx.write_receipt,
        registro,
        {
            "version": 1,
            "tx_id": tx_id,
            "generacion": generacion,
            "antes": {str(k): v for k, v in previos.items()},
            "ausentes": [str(k) for k in ausentes],
            "slot_libre": True,
            "copias": {s.original_path: s.snapshot_path for s in copias},
        },
    )
    respaldo = Respaldo(
        perfil,
        originales,
        tuple(copias),
        registro,
        await tx.fenced_io(lab.digest, registro),
        tuple(str(p) for p in (*previos, *ausentes)),
    )
    await tx.fenced_io(respaldo.comprobar)
    return respaldo


def revalidar(perfil: Path, reserva: ReservaWB315, base: Path) -> None:
    """Sólo lee copias incluidas en el índice sellado por el commit."""
    indice = _path(perfil.parent.parent.parent / "WB315/activaciones" / reserva.generacion / "antes.json")
    if lab.digest(indice) != reserva.respaldo:
        raise ValueError("Cambió el índice de respaldo.")
    datos = lab.read(indice)
    antes, copias = datos["antes"], datos["copias"]
    if (
        datos["tx_id"] != reserva.tx_activacion
        or datos["generacion"] != reserva.generacion
        or datos["slot_libre"] is not True
        or not copias
        or set(copias) != {k for k, v in antes.items() if v is not None}
    ):
        raise ValueError("El respaldo no corresponde a esta activación.")
    for nombre, p in copias.items():
        ruta = _path(p)
        if not ruta.is_relative_to(base) or _digest(ruta) != antes[nombre]:
            raise ValueError("Una de las copias guardadas no coincide.")


def _identidad(p: Path) -> tuple[int, int]:
    s = _path(p).lstat()
    if not s.st_ino:
        raise ValueError("No se pudo demostrar propiedad de la salida.")
    return s.st_dev, s.st_ino


def _es_comienzo(copia: Path, original: Path, sha256: str) -> bool:
    """``copia`` sólo contiene los primeros bytes de ``original``, que sigue siendo el aprobado."""
    huella = hashlib.sha256()
    with _path(copia).open("rb") as escrito, _path(original).open("rb") as fuente:
        while datos := fuente.read(_BLOQUE):
            huella.update(datos)
            if not datos.startswith(escrito.read(len(datos))):
                return False
        return not escrito.read(1) and huella.hexdigest() == sha256


@dataclass(slots=True)
class Alta:
    destino: Path
    sha256: str
    directorio: tuple[int, int] | None = None
    archivo: tuple[int, int] | None = None
    privado: Path | None = None

    def crear(self) -> None:
        carpeta = _path(self.destino.parent)
        carpeta.mkdir(exist_ok=False)
        self.directorio = _identidad(carpeta)

    def copiar(self, privado: Path) -> None:
        if _identidad(self.destino.parent) != self.directorio or _digest(privado) != self.sha256:
            raise ValueError("Se perdió la identidad de la salida o del ESP privado.")
        self.privado = privado
        with _path(privado).open("rb") as origen, _path(self.destino).open("xb") as destino:
            st = os.fstat(destino.fileno())
            self.archivo = st.st_dev, st.st_ino
            while datos := origen.read(_BLOQUE):
                destino.write(datos)
            destino.flush()
            os.fsync(destino.fileno())
        if (
            _digest(privado) != self.sha256
            or _digest(self.destino) != self.sha256
            or _identidad(self.destino) != self.archivo
        ):
            raise ValueError("El ESP original y su copia no coinciden.")

    def _es_propio(self) -> bool:
        """Sin espacio en la unidad queda un ESP cortado, que nunca tendrá el SHA-256 aprobado.

        Se acepta si es el mismo archivo que se creó y todo su contenido es el comienzo
        del original. Un solo byte distinto significa que intervino otro programa.
        """
        if _identidad(self.destino) != self.archivo:
            return False
        return _digest(self.destino) == self.sha256 or (
            self.privado is not None and _es_comienzo(self.destino, self.privado, self.sha256)
        )

    def deshacer(self) -> None:
        carpeta = _path(self.destino.parent)
        if self.directorio is None and not carpeta.exists():
            return
        esperados = [] if self.archivo is None else [self.destino]
        if _identidad(carpeta) != self.directorio or list(carpeta.iterdir()) != esperados:
            raise ValueError("No se puede atribuir el contenido del mod a esta operación.")
        if self.archivo is not None:
            if not self._es_propio():
                raise ValueError("El ESP ya no corresponde a esta operación.")
            self.destino.unlink()
        if _identidad(carpeta) != self.directorio:
            raise ValueError("Cambió el directorio de la salida.")
        carpeta.rmdir()
        if carpeta.exists():
            raise ValueError("No se restableció la ausencia del mod.")
