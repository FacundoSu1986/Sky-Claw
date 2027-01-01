"""Estado y activación del caché de pasto por perfil (PR-L de Grass Cache).

Plan: ``docs/design/plans/2026-12-06-grass-cache-ngio-gch.md``, fila **L**. Decisiones D-L1..D-L6 aprobadas
por el propietario en la Fase 0 de PR-L.

**``estado_grass`` (D-L4).** Una sola respuesta para la GUI, el LLM y la etapa 9, con vocabulario cerrado y
una precedencia congelada (:data:`PRECEDENCIA`). El informe lleva TODOS los diagnósticos, no sólo el que
gana: con un journal en HOLD y la reserva de ``load-order`` retenida se informan los dos (token y comando
exacto), porque liberar sólo la reserva no destraba nada (D-L5, opción c).

**Activación (D-L1, D-L3, D-L6).** Bajo UNA sola toma de ``grass-cache`` → ``load-order``:

1. Precondiciones (procesos cerrados, diagnóstico sin bloqueos, un único GCH instalado, INIs válidos,
   caché fresca) sin mutar nada.
2. Publica el mod de caché CON los INIs de consumo, los dos en modo tolerante (F0-E4: usar la caché donde está y
   crear el pasto en vivo donde falta): ``GrassControl.ini`` con ``Use-grass-cache=true`` y
   ``Only-load-from-cache=false``, y ``GrassCacheHelperNG.ini`` con ``SetGrassLoadCreate=0``. Usa el helper interno
   de ``grass_publicacion`` con los locks ya tomados (nunca anidados). Antes, el ``GrassControl.ini`` que NGIO haya
   dejado en ``overwrite`` pasa a su mod (:mod:`grass_ini_overwrite`): ahí taparía al que se publica.
3. Aparta los ``.cgid`` certificados de ``overwrite/Grass`` con journal propio (D-L2).
4. Re-verifica MO2 y el juego cerrados.
5. Escribe el ``modlist.txt`` en UNA transición atómica con permiso del embudo.
6. Verifica con ``read_enabled_mods`` y el invariante estructural; recién ahí cierra el journal del apartado.

Si 4, 5 o 6 fallan se restaura ``overwrite/Grass``. Sólo cuando el paso 5 confirmó la escritura se deshabilita
por el embudo GCH y, si no estaba habilitado antes, el mod de caché que trae los INIs de consumo.
El mod publicado en 2 se conserva: su journal llegó a ``PUBLISHED`` y deshacerlo contradiría al journal.

3 a 6 corren hasta el final aunque cancelen a quien las pidió, y cada efecto le pregunta a la BASE si las dos
leases siguen siendo de esta corrida. Desactivar comparte las dos reglas.

**Apartado (D-L2).** Vive en ``<data_root>/.skyclaw/grass/apartados/`` (la raíz de la instancia, el mismo
volumen que ``overwrite``; nunca bajo ``HOME``). Sólo mueve los ``.cgid`` del manifiesto certificado, con
SHA verificado antes y después; un ``.cgid`` ajeno o alterado falla cerrado; lo que no es ``.cgid`` no se toca.
Una caída entre el apartado y la confirmación la recupera el arranque (:func:`recuperar_apartados_grass`).
"""

from __future__ import annotations

import asyncio
import contextlib
import enum
import errno
import functools
import hashlib
import json
import logging
import os
import pathlib
import re
import secrets
import stat
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from sky_claw.app.db.load_order_coordination import (
    LoadOrderCoordination,
    ReservaNoRecuperableError,
    estado_reserva,
)
from sky_claw.app.db.locks import LockAcquisitionError, LockError, LockLeaseLostError, SnapshotTransactionLock
from sky_claw.app.security.file_permissions import restrict_to_owner
from sky_claw.app.security.links import link_kind_or_raise, rmtree_link_aware
from sky_claw.local.frozen_runtime.root_lock import OwnerLiveness, _check_process_liveness
from sky_claw.local.mo2.ganadores import _coincidencias_de_mod
from sky_claw.local.mo2.grass_consumo import (
    GCH_DLL_REL,
    GrassCacheHelperSinCacheError,
    PermisoDeActivacionGrass,
    contiene_grass_cache_helper,
    entradas_del_modlist,
    es_gch_o_no_inspeccionable,
    fallas_de_los_inis,
    fallas_estructurales,
    mods_habilitados,
    mods_que_tapan,
    resolver_carpeta_de_mod,
)

# Variante ESTRICTA del lector único (I-4): un ``overwrite`` ilegible no puede leerse como «sin caché».
from sky_claw.local.mo2.grass_overlay import CARPETA_GRASS, capas_gch_fisicas, carpeta_grass_estricta
from sky_claw.local.mo2.vfs import esperar_reemplazo_de_modlist
from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, parsear_modlist_bytes, read_enabled_mods
from sky_claw.local.tools import grass_publicacion as gp
from sky_claw.local.tools._dir_rollback import _esperar_hasta_terminal, completar_hasta_terminal, mutar_hasta_terminal
from sky_claw.local.tools.bodyslide_journal import (
    AlmacenDeJournal,
    IdentidadDeProceso,
    InformeDeRecuperacion,
    Veredicto,
    _escribir_y_sincronizar,
    identidad_de_maquina,
)
from sky_claw.local.tools.gch_ini import GCH_INI_REL, editar_gch_bytes, parsear_gch_ini
from sky_claw.local.tools.grass_ini import (
    CLAVES_DE_GENERACION,
    GRASSCONTROL_REL,
    GrassControlConfig,
    GrassIniError,
    claves_distintas,
    construir_valores_grasscontrol,
    leer_grasscontrol_efectivo,
    parsear_grasscontrol_ini,
    renderizar_grasscontrol_ini,
    verificar_sin_sombra_en_overwrite,
)
from sky_claw.local.tools.grass_ini_overwrite import IniEnOverwrite, asentar_ini, buscar_ini_en_overwrite

if TYPE_CHECKING:
    from sky_claw.local.mo2.vfs import MO2Controller
    from sky_claw.local.tools.grass_manifiesto import ManifiestoGrass

__all__ = [
    "AGENT_ID",
    "BLOQUEAN_LA_ACTIVACION",
    "PRECEDENCIA",
    "ActivacionNoVerificadaError",
    "Apartado",
    "CgidAjenoError",
    "Diagnostico",
    "EstadoActivacionGrass",
    "EstadoGrass",
    "InformeEstadoGrass",
    "activar_grass_cache",
    "apartar_overwrite_grass",
    "desactivar_grass_cache",
    "estado_grass",
    "journals_de_apartado",
    "raiz_de_apartados",
    "recuperar_apartados_grass",
]

logger = logging.getLogger("SkyClaw.GrassActivacion")

AGENT_ID: Final[str] = "grass-activacion"
#: Perfil clon de la generación (``grass_profile._DEFAULT_CLONE_PROFILE``). NO se exceptúa del chequeo multi-perfil
#: (review Codex #1212): el nombre no prueba que sea el clon descartable, y el teardown lo borra; uno que quedó con
#: GCH habilitado se informa como cualquier consumidor, con la pista de que puede ser un resto de la generación.
_PERFIL_CLON: Final[str] = "SkyClaw-GrassCache"
_INI_GRASSCONTROL: Final[str] = GRASSCONTROL_REL.name
_INI_GCH: Final[str] = GCH_INI_REL.name
_SCHEMA_APARTADO: Final[int] = 1
_CLAVES_APARTADO: Final[frozenset[str]] = frozenset(
    {"schema_version", "run_id", "perfil", "maquina", "duenio_pid", "duenio_creado", "estado", "carpeta", "archivos"}
    | {"integridad"}
)
_HEX32: Final = re.compile(r"[0-9a-f]{32}")
_BLOQUE: Final[int] = 1024 * 1024


# ---------------------------------------------------------------------------
# Vocabulario (D-L4), congelado en tests/test_grass_activacion.py
# ---------------------------------------------------------------------------


class EstadoGrass(enum.StrEnum):
    """Estado del caché de pasto de un perfil, tal como lo ve el juego."""

    BLOQUEADA_POR_JOURNAL = "bloqueada_por_journal"
    BLOQUEADA_POR_RESERVA = "bloqueada_por_reserva"
    CONSUMIDOR_SIN_CACHE = "consumidor_sin_cache"
    CONFLICTO_MULTI_PERFIL = "conflicto_multi_perfil"
    SIN_CACHE = "sin_cache"
    NO_CERTIFICADA = "no_certificada"
    OBSOLETA = "obsoleta"
    SOMBREADA = "sombreada"
    SIN_PUBLICAR = "sin_publicar"
    FRESCA = "fresca"


#: Precedencia determinista: con varias condiciones a la vez, gana la primera de esta tupla.
PRECEDENCIA: Final[tuple[EstadoGrass, ...]] = (
    EstadoGrass.BLOQUEADA_POR_JOURNAL,
    EstadoGrass.BLOQUEADA_POR_RESERVA,
    EstadoGrass.CONSUMIDOR_SIN_CACHE,
    EstadoGrass.CONFLICTO_MULTI_PERFIL,
    EstadoGrass.SIN_CACHE,
    EstadoGrass.NO_CERTIFICADA,
    EstadoGrass.OBSOLETA,
    EstadoGrass.SOMBREADA,
    EstadoGrass.SIN_PUBLICAR,
    EstadoGrass.FRESCA,
)

#: Diagnósticos que impiden activar. ``consumidor_sin_cache`` no: activar es justamente lo que lo arregla, y
#: ``sin_publicar`` tampoco: la activación publica.
BLOQUEAN_LA_ACTIVACION: Final[frozenset[EstadoGrass]] = frozenset(
    {
        EstadoGrass.BLOQUEADA_POR_JOURNAL,
        EstadoGrass.BLOQUEADA_POR_RESERVA,
        EstadoGrass.CONFLICTO_MULTI_PERFIL,
        EstadoGrass.SIN_CACHE,
        EstadoGrass.NO_CERTIFICADA,
        EstadoGrass.OBSOLETA,
        EstadoGrass.SOMBREADA,
    }
)


class EstadoActivacionGrass(enum.StrEnum):
    """Desenlace de activar o desactivar el consumo del caché."""

    ACTIVADA = "ACTIVATED"
    DESACTIVADA = "DEACTIVATED"
    BLOQUEADA = "BLOCKED"
    PRECONDICION_FALLIDA = "PRECONDITION_FAILED"
    PROCESOS_ABIERTOS = "PROCESSES_RUNNING"
    LOCK_NO_DISPONIBLE = "LOCK_UNAVAILABLE"
    LEASE_PERDIDA = "HOLD_LEASE_LOST"
    PUBLICACION_FALLIDA = "PUBLISH_FAILED"
    REVERTIDA = "ACTIVATION_ROLLED_BACK"
    ROLLBACK_PENDIENTE = "ACTIVATION_ROLLBACK_PENDING"


_A = EstadoActivacionGrass


@dataclass(frozen=True)
class Diagnostico:
    estado: EstadoGrass
    detalle: str
    #: La transición lo corrige sola (sube el mod de caché a la prioridad máxima): no es motivo para no activar.
    lo_corrige_activar: bool = False
    #: Qué haría la activación con lo que dejó una corrida que terminó, antes de exigir nada. SIGUE bloqueando: alcanza
    #: para ofrecer el intento, nunca para escribir.
    recuperacion: str = ""

    @property
    def bloquea(self) -> bool:
        return self.estado in BLOQUEAN_LA_ACTIVACION and not self.lo_corrige_activar


@dataclass(frozen=True)
class InformeEstadoGrass:
    """``estado`` es el de mayor precedencia; ``diagnosticos`` trae todos, en orden de precedencia."""

    estado: EstadoGrass
    diagnosticos: tuple[Diagnostico, ...]
    gch_habilitado: bool
    mod_habilitado: bool

    @property
    def bloquea_la_activacion(self) -> bool:
        return any(d.bloquea for d in self.diagnosticos)

    @property
    def admite_intentar_activar(self) -> bool:
        """Si vale la pena pedir la activación: nada bloquea, o lo que bloquea lo intenta recuperar ella misma.

        Es para el botón y para preguntarle al operador. Lo que autoriza a escribir es ``_preparar``, que después del
        intento exige que no quede NINGÚN bloqueo."""
        return all(d.recuperacion for d in self.diagnosticos if d.bloquea)

    @property
    def por_recuperar(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(d.recuperacion for d in self.diagnosticos if d.recuperacion))

    def como_dict(self) -> dict[str, Any]:
        sano = self.estado not in BLOQUEAN_LA_ACTIVACION | {EstadoGrass.CONSUMIDOR_SIN_CACHE}
        mensaje = "" if sano else " | ".join(f"{d.estado.value}: {d.detalle}" for d in self.diagnosticos)
        return {
            "success": sano,
            "message": mensaje,
            "estado": self.estado.value,
            "diagnosticos": [{"estado": d.estado.value, "detalle": d.detalle} for d in self.diagnosticos],
            "gch_habilitado": self.gch_habilitado,
            "mod_habilitado": self.mod_habilitado,
        }


def _informe(diagnosticos: Iterable[Diagnostico], *, gch: bool, mod: bool) -> InformeEstadoGrass:
    orden = {estado: i for i, estado in enumerate(PRECEDENCIA)}
    todos = tuple(sorted(diagnosticos, key=lambda d: orden[d.estado]))
    estado = todos[0].estado if todos else EstadoGrass.FRESCA
    return InformeEstadoGrass(estado=estado, diagnosticos=todos, gch_habilitado=gch, mod_habilitado=mod)


class ActivacionNoVerificadaError(Exception):
    """El ``modlist.txt`` escrito no muestra el estado esperado (paso 6)."""


class CgidAjenoError(Exception):
    """``overwrite/Grass`` tiene un ``.cgid`` fuera del manifiesto o con otro SHA: taparía al mod (fail-closed)."""


class _RechazoError(Exception):
    def __init__(self, estado: EstadoActivacionGrass, mensaje: str) -> None:
        super().__init__(mensaje)
        self.estado = estado


def _resultado(estado: EstadoActivacionGrass, mensaje: str = "", **extra: Any) -> dict[str, Any]:
    exito = estado in {_A.ACTIVADA, _A.DESACTIVADA}
    return {"success": exito, "message": "" if exito else mensaje, "estado": estado.value, **extra}


# ---------------------------------------------------------------------------
# Lecturas compartidas (sincrónicas: corren en hilos)
# ---------------------------------------------------------------------------


def _leer_lineas(modlist: pathlib.Path) -> list[str]:
    try:
        return modlist.read_text(encoding="utf-8-sig").splitlines(keepends=True)
    except FileNotFoundError:
        return []


class _RutaNoConfiableError(OSError):
    """Un ``.cgid``, o un ancestro del apartado o de ``overwrite/Grass``, es un enlace: el rename o la lectura
    saldrían del árbol de MO2 (HOLD)."""


def _sha256(ruta: pathlib.Path) -> str:
    """SHA-256 del archivo que está EN ``ruta``, sin seguir enlaces: se comprueba lo que quedó ABIERTO, porque entre
    preguntar si es un enlace y abrirlo lo pudieron cambiar."""
    digest = hashlib.sha256()
    try:
        descriptor = os.open(ruta, os.O_RDONLY | gp._O_BINARY | gp._O_NOFOLLOW)
    except OSError as exc:
        if exc.errno == errno.ELOOP:  # POSIX: ``O_NOFOLLOW`` no lo abre; Windows lo abre y lo delata la identidad
            raise _RutaNoConfiableError(f"'{ruta}' es un enlace") from exc
        raise
    with open(descriptor, "rb") as fh:
        abierto = os.fstat(fh.fileno())
        if not stat.S_ISREG(abierto.st_mode) or not os.path.samestat(abierto, os.lstat(ruta)):
            raise _RutaNoConfiableError(f"'{ruta}' no es un archivo regular propio")
        while bloque := fh.read(_BLOQUE):
            digest.update(bloque)
    return digest.hexdigest()


def _hijo_ci(carpeta: pathlib.Path, nombre: str) -> pathlib.Path | None:
    try:
        with os.scandir(carpeta) as entradas:
            for entrada in entradas:
                if entrada.name.lower() == nombre.lower():
                    return pathlib.Path(entrada.path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return None


def _ini_en(base: pathlib.Path, nombre: str) -> pathlib.Path | None:
    """``base/SKSE/Plugins/<nombre>`` sin distinguir mayúsculas, o ``None``."""
    skse = _hijo_ci(base, "SKSE")
    plugins = _hijo_ci(skse, "Plugins") if skse is not None else None
    ini = _hijo_ci(plugins, nombre) if plugins is not None else None
    return ini if ini is not None and ini.is_file() else None


def _cgid_de(carpeta: pathlib.Path) -> dict[str, str]:
    """``.cgid`` de una carpeta ``grass/`` (minúsculas → ruta real); ``{}`` si no existe."""
    if not carpeta.is_dir():
        return {}
    return gp._mapa_de_cgid(carpeta)


def _razones_de_obsolescencia(
    certificado: gp.CertificadoGrass, *, perfil_dir: pathlib.Path, config_efectiva: GrassControlConfig
) -> list[str]:
    """Qué cambió desde que se certificó la caché: el orden de plugins o una clave de generación."""
    razones: list[str] = []
    try:
        plugins = gp._plugins_habilitados(perfil_dir / "plugins.txt")
    except (OSError, gp.CertificadoGrassError) as exc:
        razones.append(f"plugins.txt no es legible: {exc}")
    else:
        if plugins != certificado.manifiesto.huella.plugins_y_orden:
            razones.append("cambiaron los plugins habilitados o su orden (plugins.txt)")
    certificada = certificado.manifiesto.huella.grasscontrol_resumen["valores"]
    razones.extend(
        f"cambió {clave} en GrassControl.ini ({antes!r} → {ahora!r})"
        for clave, (antes, ahora) in claves_distintas(
            certificada, config_efectiva.valores, CLAVES_DE_GENERACION
        ).items()
    )
    return razones


def _perfiles_en_conflicto(
    fisicas: tuple[str, ...], data_root: pathlib.Path, mods_dir: pathlib.Path, perfil: str
) -> list[str]:
    """Otros perfiles que consumen ``overwrite/Grass`` con GCH habilitado y SIN su propio mod de caché listo."""
    conflictos: list[str] = []
    perfiles = data_root / "profiles"
    for carpeta in sorted(perfiles.iterdir()) if perfiles.is_dir() else []:
        nombre = carpeta.name
        if not carpeta.is_dir() or nombre.casefold() == perfil.casefold():
            continue
        try:
            lineas = (carpeta / "modlist.txt").read_text(encoding="utf-8-sig").splitlines()
        except FileNotFoundError:
            continue
        except (OSError, UnicodeError) as exc:
            conflictos.append(f"el perfil '{nombre}' no se pudo leer ({exc})")
            continue
        if not fisicas and not any(es_gch_o_no_inspeccionable(mods_dir, m) for m in mods_habilitados(lineas).values()):
            continue
        if fallas_estructurales(lineas, mods_dir=mods_dir, perfil=nombre) or not _cache_propio_completo(
            mods_dir, nombre
        ):
            pista = (
                " (si es el perfil temporal que dejó una generación del caché, se puede borrar)"
                if nombre.casefold() == _PERFIL_CLON.casefold()
                else ""
            )
            conflictos.append(
                f"el perfil '{nombre}' tiene Grass Cache Helper NG habilitado y lee el caché desde overwrite/Grass: "
                f"apartarlo lo dejaría sin pasto{pista}"
            )
    return conflictos


def _cache_propio_completo(mods_dir: pathlib.Path, perfil: str) -> bool:
    """Si ``perfil`` tiene su propio caché publicado COMPLETO: certificado y cada ``.cgid`` del manifiesto en su
    mod. El chequeo estructural compara el manifiesto, no los artefactos: sin esto, un perfil con su ``grass/``
    vacío leía el pasto de ``overwrite/Grass`` y apartarlo lo dejaba sin pasto (review CodeRabbit #1212).
    Cualquier duda —sin certificado, mod ausente o ilegible— es «no» (fail-closed: el overwrite no se toca)."""
    try:
        certificado = gp.leer_certificado(mods_dir=mods_dir, perfil=perfil)
        carpeta = resolver_carpeta_de_mod(mods_dir, gp.nombre_del_mod(perfil))
        return carpeta is not None and not _cgid_publicados_incompletos(carpeta, certificado)
    except (gp.CertificadoGrassError, OSError, ValueError):
        return False


def _ajustes_sin_aplicar(
    carpeta_mod: pathlib.Path, *, lineas: list[str], modlist: pathlib.Path, mods_dir: pathlib.Path, mod: str
) -> list[str]:
    """Qué INI del usuario ya no coincide con la copia que lleva el mod de caché habilitado, que lo tapa.

    Sin esto, cambiar la distancia o la densidad en el mod de NGIO (o ``UsingGrassLOD`` en el de GCH) no hacía nada en
    el juego y el estado decía ``fresca``. No vuelve vieja la caché: activar de nuevo copia los ajustes."""
    sin_aplicar: list[str] = []
    publicado = _ini_en(carpeta_mod, _INI_GRASSCONTROL)
    if publicado is not None:
        en_uso = parsear_grasscontrol_ini(publicado.read_bytes().decode("utf-8-sig"))
        nuevo = parsear_grasscontrol_ini(
            _ini_de_grasscontrol(modlist, mods_dir, mod, modlist.parents[2] / "overwrite").decode("utf-8")
        )
        if cambios := claves_distintas(en_uso.valores, nuevo.valores):
            sin_aplicar.append(f"{_INI_GRASSCONTROL} ({', '.join(cambios)})")
    publicado = _ini_en(carpeta_mod, _INI_GCH)
    with contextlib.suppress(_RechazoError):  # sin UN GCH instalado no hay de dónde copiar: lo dice la activación
        carpeta_gch = resolver_carpeta_de_mod(mods_dir, _gch_instalado(lineas, mods_dir))
        if publicado is not None and carpeta_gch is not None:
            nuevo_gch = parsear_gch_ini(_ini_de_gch(carpeta_gch).decode("utf-8-sig"))
            if parsear_gch_ini(publicado.read_bytes().decode("utf-8-sig")) != nuevo_gch:
                sin_aplicar.append(_INI_GCH)
    return sin_aplicar


def _aviso_fisico(capas: tuple[str, ...]) -> str:
    return f"Grass Cache Helper NG está en {', '.join(capas)}. El modlist no controla esa DLL. Revisala antes de continuar."


def _exigir_sin_gch_fisico(mo2: MO2Controller) -> None:
    if capas := capas_gch_fisicas(mo2.data_root, mo2.game_path):
        raise ActivacionNoVerificadaError(_aviso_fisico(capas))


def _diagnosticar(
    *,
    data_root: pathlib.Path,
    game_path: pathlib.Path | None,
    mods_dir: pathlib.Path,
    perfil: str,
    almacen: AlmacenDeJournal,
) -> tuple[list[Diagnostico], bool, bool]:
    """Diagnóstico de disco (todo salvo la reserva). Devuelve diagnósticos, GCH habilitado y mod habilitado."""
    diags: list[Diagnostico] = []
    perfil_dir = data_root / "profiles" / perfil
    overwrite = data_root / "overwrite"
    mod = gp.nombre_del_mod(perfil)

    # Journals: el de la publicación del perfil y TODO apartado (``overwrite`` es compartido).
    try:
        maquina = identidad_de_maquina()
        publicacion = gp.perfil_de_publicacion(perfil)
        for j in gp.journals_de_grass(almacen):
            if j.name.startswith(publicacion.prefijo_de_journal):
                como_seguir = gp.como_seguir_con(publicacion, j, almacen, maquina, mods_dir)
                diags.append(
                    Diagnostico(
                        EstadoGrass.BLOQUEADA_POR_JOURNAL,
                        f"publicación sin recuperar: '{j.name}'. {como_seguir}",
                        recuperacion=gp.que_recuperaria(publicacion, j, almacen, maquina, mods_dir),
                    )
                )
        diags.extend(
            _diagnostico_de_apartado(j, data_root=data_root, maquina=maquina) for j in journals_de_apartado(data_root)
        )
    except OSError as exc:
        diags.append(Diagnostico(EstadoGrass.BLOQUEADA_POR_JOURNAL, f"no se pudieron leer los journals: {exc}"))

    lineas = _leer_lineas(perfil_dir / "modlist.txt")
    try:
        fisicas = capas_gch_fisicas(data_root, game_path)
    except OSError as exc:
        fisicas = ()
        diags.append(
            Diagnostico(EstadoGrass.SOMBREADA, f"No pude verificar Grass Cache Helper NG en Data y overwrite: {exc}")
        )
    if fisicas:
        diags.append(Diagnostico(EstadoGrass.SOMBREADA, _aviso_fisico(fisicas)))
    gch_hab = bool(fisicas) or any(es_gch_o_no_inspeccionable(mods_dir, n) for n in mods_habilitados(lineas).values())
    mod_hab = mod.lower() in mods_habilitados(lineas)
    if gch_hab and (fallas := fallas_estructurales(lineas, mods_dir=mods_dir, perfil=perfil)):
        diags.append(Diagnostico(EstadoGrass.CONSUMIDOR_SIN_CACHE, "; ".join(fallas)))

    try:
        reales = _cgid_de(carpeta_grass_estricta(overwrite))
    except OSError as exc:
        diags.append(Diagnostico(EstadoGrass.SOMBREADA, f"overwrite/Grass no es legible: {exc}"))
        reales = {}
    if reales:
        diags.extend(
            Diagnostico(EstadoGrass.CONFLICTO_MULTI_PERFIL, c)
            for c in _perfiles_en_conflicto(fisicas, data_root, mods_dir, perfil)
        )

    carpeta_mod = resolver_carpeta_de_mod(mods_dir, mod)
    try:
        certificado = gp.leer_certificado(mods_dir=mods_dir, perfil=perfil)
    except gp.CertificadoGrassError as exc:
        visible = bool(reales) or (carpeta_mod is not None and bool(_cgid_de(carpeta_grass_estricta(carpeta_mod))))
        estado = EstadoGrass.NO_CERTIFICADA if visible else EstadoGrass.SIN_CACHE
        diags.append(Diagnostico(estado, str(exc)))
        return diags, gch_hab, mod_hab

    try:
        # El mismo INI que escribiría la activación (D-D9): leer el que trae el propio mod de caché no vería nunca
        # un cambio del usuario.
        config = parsear_grasscontrol_ini(
            _ini_de_grasscontrol(perfil_dir / "modlist.txt", mods_dir, mod, overwrite).decode("utf-8")
        )
    except (OSError, UnicodeDecodeError, GrassIniError, VfsAttestationError) as exc:
        diags.append(Diagnostico(EstadoGrass.OBSOLETA, f"GrassControl.ini efectivo no verificable: {exc}"))
    else:
        diags.extend(
            Diagnostico(EstadoGrass.OBSOLETA, r)
            for r in _razones_de_obsolescencia(certificado, perfil_dir=perfil_dir, config_efectiva=config)
        )

    # Sombras: .cgid ajenos o alterados en el overwrite, INIs de consumo en el overwrite, capas de mayor prioridad.
    esperados = {a.ruta_relativa: a.sha256 for a in certificado.manifiesto.artefactos}
    ajenos = sorted(reales[k] for k in reales if k not in esperados)
    if ajenos:
        diags.append(
            Diagnostico(EstadoGrass.SOMBREADA, f"overwrite/Grass tiene .cgid fuera del manifiesto: {ajenos[:5]}")
        )
    grass_ow = carpeta_grass_estricta(overwrite)
    alterados = sorted(
        real for k, real in reales.items() if k in esperados and _sha256(grass_ow / real) != esperados[k]
    )
    if alterados:
        diags.append(Diagnostico(EstadoGrass.SOMBREADA, f"overwrite/Grass tiene .cgid alterados: {alterados[:5]}"))
    for nombre in (_INI_GRASSCONTROL, _INI_GCH):
        en_overwrite = _ini_en(overwrite, nombre)
        if en_overwrite is None:
            continue
        en_mod = _ini_en(carpeta_mod, nombre) if carpeta_mod is not None else None
        if en_mod is None or en_mod.read_bytes() != en_overwrite.read_bytes():
            detalle, corrige = f"overwrite/SKSE/Plugins/{nombre} tapa al INI del mod de caché", False
            if nombre == _INI_GRASSCONTROL:
                try:
                    pendiente = _grasscontrol_en_overwrite(data_root, mods_dir, perfil)
                except GrassIniError as exc:
                    detalle = str(exc)
                else:
                    # Lo dejó ahí NGIO, no el usuario: activar lo pasa a su mod sin cambiarle nada.
                    corrige = pendiente is not None
                    detalle += f". Al activar, Sky-Claw va a {pendiente.describir()}" if pendiente is not None else ""
            diags.append(Diagnostico(EstadoGrass.SOMBREADA, detalle, lo_corrige_activar=corrige))
    if mod_hab:
        try:
            tapan = mods_que_tapan(lineas, mods_dir=mods_dir, mod=mod)
        except (OSError, VfsAttestationError) as exc:
            diags.append(Diagnostico(EstadoGrass.SOMBREADA, f"la prioridad del perfil no es afirmable: {exc}"))
        else:
            diags.extend(
                Diagnostico(
                    EstadoGrass.SOMBREADA, f"'{nombre}' tiene mayor prioridad y tapa al mod", lo_corrige_activar=True
                )
                for nombre in tapan
            )

    # Publicación: el mod tiene que existir con el manifiesto certificado, los dos INIs de consumo y CADA ``.cgid``
    # del manifiesto con su tamaño. Sin lo último, un ``grass/`` borrado o truncado se informaba ``fresca`` con GCH
    # habilitado: la falla silenciosa «GCH sin caché = sin pasto» (review Codex #1212). Se compara el tamaño, no se
    # re-hashea: es el diagnóstico de lectura, no la certificación.
    publicado = False
    if carpeta_mod is not None:
        try:
            publicado = gp.leer_manifiesto_del_mod(carpeta_mod) == certificado.manifiesto and not fallas_de_los_inis(
                carpeta_mod
            )
            incompletos = _cgid_publicados_incompletos(carpeta_mod, certificado) if publicado else []
        except OSError as exc:
            publicado, incompletos = False, [f"no se pudo leer ({exc})"]
        if incompletos:
            publicado = False
            detalle = (
                f"el mod '{mod}' no tiene completo el caché certificado (faltan o cambiaron {len(incompletos)} "
                f".cgid, p. ej. {incompletos[:5]}): volvé a publicarlo"
            )
            diags.append(Diagnostico(EstadoGrass.SIN_PUBLICAR, detalle))
            # Con GCH habilitado no es sólo «falta publicar»: el juego consume un caché incompleto. ``SIN_PUBLICAR``
            # no bloquea, así que el resultado salía ``success=True`` con mensaje vacío (review CodeRabbit #1212).
            if gch_hab and not any(d.estado is EstadoGrass.CONSUMIDOR_SIN_CACHE for d in diags):
                diags.append(Diagnostico(EstadoGrass.CONSUMIDOR_SIN_CACHE, f"GCH está habilitado y {detalle}"))
    if publicado and mod_hab and carpeta_mod is not None and not any(d.estado is EstadoGrass.OBSOLETA for d in diags):
        try:
            sin_aplicar = _ajustes_sin_aplicar(
                carpeta_mod, lineas=lineas, modlist=perfil_dir / "modlist.txt", mods_dir=mods_dir, mod=mod
            )
        except (OSError, UnicodeDecodeError, GrassIniError, VfsAttestationError) as exc:
            diags.append(Diagnostico(EstadoGrass.SOMBREADA, f"no se pudieron comparar los INIs: {exc}"))
        else:
            diags.extend(
                Diagnostico(
                    EstadoGrass.SOMBREADA,
                    f"cambiaste {cual} y el juego todavía usa la copia anterior, la del mod de caché: volvé a activar "
                    "para aplicarlo",
                    lo_corrige_activar=True,
                )
                for cual in sin_aplicar
            )
    if not publicado and not any(d.estado is EstadoGrass.SIN_PUBLICAR for d in diags):
        diags.append(
            Diagnostico(EstadoGrass.SIN_PUBLICAR, f"el mod '{mod}' no está publicado con el caché certificado")
        )
    return diags, gch_hab, mod_hab


def _cgid_publicados_incompletos(carpeta_mod: pathlib.Path, certificado: gp.CertificadoGrass) -> list[str]:
    """``.cgid`` del manifiesto que faltan en ``<mod>/grass`` o no tienen el tamaño certificado."""
    grass = carpeta_grass_estricta(carpeta_mod)
    publicados = _cgid_de(grass)
    incompletos: list[str] = []
    for artefacto in certificado.manifiesto.artefactos:
        real = publicados.get(artefacto.ruta_relativa.lower())
        if real is None or grass.joinpath(*real.split("/")).stat().st_size != artefacto.bytes:
            incompletos.append(artefacto.ruta_relativa)
    return incompletos


async def _diagnostico_de_reserva(state_root: pathlib.Path | None) -> list[Diagnostico]:
    try:
        reserva = await estado_reserva(state_root=state_root)
    except ReservaNoRecuperableError:
        return []  # sin autoridad durable no hay reserva posible
    except Exception as exc:  # noqa: BLE001 — «no pude leer la reserva» bloquea, nunca es «no hay»
        return [Diagnostico(EstadoGrass.BLOQUEADA_POR_RESERVA, f"no se pudo leer la reserva de load-order: {exc}")]
    if reserva.token is None:
        return []
    vigente = " (con una operación todavía en curso: esperá a que termine)" if reserva.lease_vigente else ""
    return [
        Diagnostico(
            EstadoGrass.BLOQUEADA_POR_RESERVA,
            f"reserva de load-order retenida por '{reserva.agente}', token {reserva.token}{vigente}. Resolvé antes "
            f"los journals pendientes y liberala con '{gp.COMANDO_LIBERAR_RESERVA} --reservation-token "
            f'{reserva.token} --cutover-evidence "<qué verificaste>"\'',
        )
    ]


async def estado_grass(
    *,
    mo2: MO2Controller,
    perfil_mo2: str,
    almacen: AlmacenDeJournal | None = None,
    state_root: pathlib.Path | None = None,
) -> InformeEstadoGrass:
    """Estado del caché de pasto de ``perfil_mo2`` con todos sus diagnósticos (solo lectura).

    Raises:
        ValueError, OSError: el perfil no existe o su nombre no es válido.
    """
    perfil = await asyncio.to_thread(gp.resolver_perfil, mo2.data_root / "profiles", perfil_mo2)
    almacen = almacen if almacen is not None else gp.almacen_de_grass()
    diags, gch, mod = await asyncio.to_thread(
        functools.partial(
            _diagnosticar,
            game_path=mo2.game_path,
            data_root=mo2.data_root,
            mods_dir=mo2.mods_dir,
            perfil=perfil,
            almacen=almacen,
        )
    )
    diags.extend(await _diagnostico_de_reserva(state_root))
    return _informe(diags, gch=gch, mod=mod)


# ---------------------------------------------------------------------------
# Apartado de overwrite/Grass (D-L2)
# ---------------------------------------------------------------------------


class EstadoApartado(enum.StrEnum):
    APARTANDO = "SETTING_ASIDE"
    CONFIRMADO = "CONFIRMED"


def raiz_de_apartados(data_root: pathlib.Path) -> pathlib.Path:
    """``<data_root>/.skyclaw/grass/apartados``: la raíz de la instancia MO2, mismo volumen que ``overwrite``."""
    # Mismo nombre de raíz que la publicación, pero bajo ``data_root`` (mismo volumen que ``overwrite``):
    # ``mods/`` puede vivir en otro disco y ``raiz_de_grass`` cuelga de su padre.
    return data_root / gp._NOMBRE_DE_LA_RAIZ / gp._NOMBRE_DE_GRASS / "apartados"


def journals_de_apartado(data_root: pathlib.Path) -> list[pathlib.Path]:
    raiz = raiz_de_apartados(data_root)
    try:
        return sorted(p for p in raiz.iterdir() if p.name.endswith(".json"))
    except FileNotFoundError:
        return []


def _canonico(datos: Mapping[str, Any]) -> bytes:
    return json.dumps(datos, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _con_integridad(datos: dict[str, Any]) -> bytes:
    sin = {k: v for k, v in datos.items() if k != "integridad"}
    return _canonico({**sin, "integridad": hashlib.sha256(_canonico(sin)).hexdigest()})


def _fsync_dir(carpeta: pathlib.Path) -> None:
    if os.name == "nt":
        return  # Windows no permite abrir un directorio para fsync; NTFS journalea los metadatos
    fd = os.open(carpeta, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _escribir_journal(ruta: pathlib.Path, datos: dict[str, Any], *, exclusivo: bool) -> None:
    """Escribe el journal completo o no deja nada (review CodeRabbit #1212). La primitiva de BodySlide escribe
    TODO el blob (``os.write`` puede escribir de menos) y borra el archivo si falla: un journal truncado lo leería
    el arranque como corrupto y bloquearía la próxima activación. Al reemplazar, el journal previo queda intacto
    hasta el ``os.replace``, y un temporal que no llegó a reemplazar se borra."""
    blob = _con_integridad(datos)
    if exclusivo:
        _escribir_y_sincronizar(ruta, blob)
    else:
        temporal = ruta.with_name(f".{ruta.name}.{secrets.token_hex(8)}.tmp")
        _escribir_y_sincronizar(temporal, blob)
        try:
            os.replace(temporal, ruta)
        except BaseException:
            with contextlib.suppress(OSError):
                temporal.unlink()
            raise
    _fsync_dir(ruta.parent)


def _ruta_segura(relativa: Any) -> str:
    if not isinstance(relativa, str) or not relativa or "\\" in relativa:
        raise ValueError(f"ruta inválida en el journal: {relativa!r}")
    partes = pathlib.PurePosixPath(relativa).parts
    if relativa.startswith("/") or any(p in {"", ".", ".."} for p in partes) or not relativa.lower().endswith(".cgid"):
        raise ValueError(f"ruta inválida en el journal: {relativa!r}")
    return relativa


def _leer_journal(ruta: pathlib.Path) -> dict[str, Any]:
    datos = json.loads(ruta.read_bytes().decode("utf-8"))
    if not isinstance(datos, dict) or set(datos) != _CLAVES_APARTADO:
        raise ValueError("claves fuera del schema v1")
    sin = {k: v for k, v in datos.items() if k != "integridad"}
    if datos["integridad"] != hashlib.sha256(_canonico(sin)).hexdigest():
        raise ValueError("el checksum no coincide")
    if datos["schema_version"] != _SCHEMA_APARTADO or not isinstance(datos["run_id"], str):
        raise ValueError("schema o run_id inválidos")
    # El checksum prueba que nadie lo tocó, no que lo que dice tenga sentido: un tipo inesperado cortaba el barrido
    # entero con un ``TypeError`` (#1219).
    if type(datos["duenio_pid"]) is not int or type(datos["duenio_creado"]) not in {int, float}:
        raise ValueError("la identidad del dueño no es válida")
    if not all(isinstance(datos[clave], str) for clave in ("perfil", "maquina", "estado")):
        raise ValueError("perfil, máquina o estado inválidos")
    if _HEX32.fullmatch(datos["run_id"]) is None or ruta.name != f"{datos['run_id']}.json":
        raise ValueError("el run_id no coincide con el nombre del journal")
    if datos["estado"] not in {e.value for e in EstadoApartado}:
        raise ValueError(f"estado desconocido: {datos['estado']!r}")
    if not isinstance(datos["carpeta"], str) or datos["carpeta"].lower() != CARPETA_GRASS.lower():
        raise ValueError("carpeta de caché inválida")
    if not isinstance(datos["archivos"], list) or not datos["archivos"]:
        raise ValueError("lista de archivos inválida")
    for archivo in datos["archivos"]:
        if not isinstance(archivo, dict) or set(archivo) != {"ruta", "sha256"}:
            raise ValueError("entrada de archivo inválida")
        _ruta_segura(archivo["ruta"])
    return datos


class _ConflictoAlRestaurarError(OSError):
    """El overwrite ya tiene otro ``.cgid`` en la misma ruta: no se pisa (HOLD)."""


def _es_el_cgid_apartado(ruta: pathlib.Path, sha256: str) -> bool:
    """Si ``ruta`` es un archivo regular, sin enlace, con el SHA-256 apartado. Lo usan origen Y destino."""
    if link_kind_or_raise(ruta) is not None or not ruta.is_file():
        return False
    try:
        return _sha256(ruta) == sha256
    except _RutaNoConfiableError:
        return False


@dataclass
class Apartado:
    """Un apartado en curso: su journal y la carpeta que guarda los ``.cgid`` movidos."""

    data_root: pathlib.Path
    documento: dict[str, Any]
    endurecer: Callable[[pathlib.Path], None] = field(default=restrict_to_owner)

    @property
    def run_id(self) -> str:
        return str(self.documento["run_id"])

    @property
    def ruta(self) -> pathlib.Path:
        return raiz_de_apartados(self.data_root) / f"{self.run_id}.json"

    @property
    def carpeta(self) -> pathlib.Path:
        return raiz_de_apartados(self.data_root) / self.run_id

    @property
    def grass_overwrite(self) -> pathlib.Path:
        return self.data_root / "overwrite" / str(self.documento["carpeta"])

    @property
    def confirmado(self) -> bool:
        return bool(self.documento["estado"] == EstadoApartado.CONFIRMADO.value)

    def marcar_confirmado(self) -> None:
        """El ``modlist.txt`` quedó verificado: desde acá el arranque DESCARTA el apartado en vez de restaurarlo."""
        self.documento = {**self.documento, "estado": EstadoApartado.CONFIRMADO.value}
        _escribir_journal(self.ruta, self.documento, exclusivo=False)

    def _exigir_cadena_sin_enlaces(self, *, con_destino: bool) -> None:
        """Toda la cadena, no sólo las puntas (review Codex #1212, como ``publicacion_de_mod._decidir``): una
        carpeta intermedia reemplazada por un enlace redirige el rename o el borrado a un árbol ajeno."""
        raiz = raiz_de_apartados(self.data_root)
        cadena = [raiz.parent.parent, raiz.parent, raiz, self.carpeta]
        if con_destino:
            cadena += [self.data_root / "overwrite", self.grass_overwrite]
        for archivo in self.documento["archivos"]:
            partes = _ruta_segura(archivo["ruta"]).split("/")[:-1]
            for base in (self.carpeta, *((self.grass_overwrite,) if con_destino else ())):
                cadena += [base.joinpath(*partes[: i + 1]) for i in range(len(partes))]
        for carpeta in cadena:
            if link_kind_or_raise(carpeta) is not None:
                raise _RutaNoConfiableError(f"'{carpeta}' es un enlace: un apartado legítimo nunca lo atraviesa")

    def _retirar(self) -> None:
        self._exigir_cadena_sin_enlaces(con_destino=False)
        if self.carpeta.exists() and link_kind_or_raise(self.carpeta) is None:
            rmtree_link_aware(self.carpeta, limpiar_readonly=True)
        os.unlink(self.ruta)
        # Lo recuperado o descartado ya está hecho y el journal ya no está: que falle el ``fsync`` (sólo existe en
        # POSIX) no lo deja pendiente, y decirlo prometía una recuperación que no iba a correr.
        with contextlib.suppress(OSError):
            _fsync_dir(self.ruta.parent)

    def descartar(self) -> None:
        """Borra los ``.cgid`` apartados (redundantes: el mod publicado los tiene) y el journal."""
        self._retirar()

    def _ubicar(self, archivo: Mapping[str, Any]) -> tuple[pathlib.Path | None, pathlib.Path, bool]:
        """``(origen, destino, ya está en el destino)`` de un ``.cgid`` que se puede devolver sin pisar nada.

        Sólo lectura. ``origen`` es ``None`` si ya no queda copia en el apartado."""
        relativa = _ruta_segura(archivo["ruta"])
        origen = self.carpeta.joinpath(*relativa.split("/"))
        destino = self.grass_overwrite.joinpath(*relativa.split("/"))
        if not os.path.lexists(origen):
            if not (os.path.lexists(destino) and _es_el_cgid_apartado(destino, archivo["sha256"])):
                raise OSError(f"'{relativa}' no está ni en el apartado ni en overwrite/Grass")
            return None, destino, True
        # Lo apartado vuelve sólo si es lo que se apartó (review CodeRabbit #1212): un archivo cambiado o reemplazado
        # por un enlace queda donde está, con el journal, para revisión (HOLD).
        if not _es_el_cgid_apartado(origen, archivo["sha256"]):
            raise _ConflictoAlRestaurarError(f"'{origen}' cambió desde que se apartó: no se devuelve")
        ya_esta = os.path.lexists(destino)
        # Hermano del chequeo del origen (review CodeRabbit #1212): un enlace en el destino con los mismos bytes no es
        # «ya restaurado»; aceptarlo borraba el único archivo regular y cerraba el journal.
        if ya_esta and not _es_el_cgid_apartado(destino, archivo["sha256"]):
            raise _ConflictoAlRestaurarError(f"'{destino}' ya existe y no es el archivo que se apartó")
        return origen, destino, ya_esta

    def exigir_restaurable(self) -> None:
        """Las pruebas de :meth:`restaurar` sobre TODOS los archivos, sin mover ninguno."""
        self._exigir_cadena_sin_enlaces(con_destino=True)
        for archivo in self.documento["archivos"]:
            self._ubicar(archivo)

    def restaurar(self) -> None:
        """Devuelve cada ``.cgid`` a ``overwrite/Grass`` y retira el journal. Nunca pisa un archivo distinto."""
        self._exigir_cadena_sin_enlaces(con_destino=True)
        for archivo in self.documento["archivos"]:
            origen, destino, ya_esta = self._ubicar(archivo)
            if origen is None:
                continue
            if ya_esta:
                os.unlink(origen)
                continue
            destino.parent.mkdir(parents=True, exist_ok=True)
            os.rename(origen, destino)
        self._retirar()


def apartar_overwrite_grass(
    *,
    data_root: pathlib.Path,
    perfil: str,
    manifiesto: ManifiestoGrass,
    run_id: str,
    maquina: str,
    duenio: IdentidadDeProceso | None = None,
    endurecer: Callable[[pathlib.Path], None] = restrict_to_owner,
) -> Apartado | None:
    """Aparta los ``.cgid`` certificados de ``overwrite/Grass``. ``None`` si no hay ninguno (no-op seguro).

    Raises:
        CgidAjenoError: un ``.cgid`` fuera del manifiesto o con otro SHA (no se movió nada).
        OSError: volumen distinto, enlace o fallo de E/S (lo movido se devuelve antes de propagar).
    """
    # Hermano de ``Apartado._exigir_cadena_sin_enlaces`` (review CodeRabbit #1212): el PRIMER movimiento también
    # valida la cadena del origen ANTES de listar. Un ``overwrite`` enlazado al mismo volumen pasaba el chequeo de
    # dispositivo y el rename sacaba archivos de un árbol ajeno; los hijos de ``Grass`` los rechaza ``_cgid_de``.
    overwrite = data_root / "overwrite"
    if link_kind_or_raise(overwrite) is None:
        grass = carpeta_grass_estricta(overwrite)
        enlazada = grass if link_kind_or_raise(grass) is not None else None
    else:
        enlazada = overwrite
    if enlazada is not None:
        raise _RutaNoConfiableError(f"'{enlazada}' es un enlace: el apartado no sale del árbol de MO2")
    reales = _cgid_de(grass)
    if not reales:
        return None
    esperados = {a.ruta_relativa: a.sha256 for a in manifiesto.artefactos}
    ajenos = sorted(reales[k] for k in reales if k not in esperados)
    if ajenos:
        raise CgidAjenoError(f"overwrite/Grass tiene .cgid fuera del manifiesto certificado: {ajenos[:5]}")
    archivos = []
    for clave, real in sorted(reales.items()):
        sha = _sha256(grass / real)
        if sha != esperados[clave]:
            raise CgidAjenoError(f"'{real}' en overwrite/Grass no es el certificado (SHA distinto)")
        archivos.append({"ruta": real, "sha256": sha})
    raiz = raiz_de_apartados(data_root)
    for carpeta in (raiz.parent.parent, raiz.parent, raiz):
        if not carpeta.exists():
            carpeta.mkdir()
            endurecer(carpeta)
        if link_kind_or_raise(carpeta) is not None or not carpeta.is_dir():
            raise OSError(f"'{carpeta}' no es una carpeta real")
    if os.lstat(raiz).st_dev != os.lstat(grass).st_dev:
        raise OSError("los apartados quedarían en otro volumen que overwrite: el rename no sería atómico")
    yo = duenio if duenio is not None else IdentidadDeProceso.actual()
    documento: dict[str, Any] = {
        "schema_version": _SCHEMA_APARTADO,
        "run_id": run_id,
        "perfil": perfil,
        "maquina": maquina,
        "duenio_pid": yo.pid,
        "duenio_creado": yo.creado,
        "estado": EstadoApartado.APARTANDO.value,
        "carpeta": grass.name,
        "archivos": archivos,
    }
    apartado = Apartado(data_root=data_root, documento=documento, endurecer=endurecer)
    apartado.carpeta.mkdir()
    _escribir_journal(apartado.ruta, documento, exclusivo=True)  # ANTES de mover: dice dónde buscar
    try:
        for archivo in archivos:
            destino = apartado.carpeta.joinpath(*archivo["ruta"].split("/"))
            destino.parent.mkdir(parents=True, exist_ok=True)
            os.rename(grass.joinpath(*archivo["ruta"].split("/")), destino)
            if _sha256(destino) != archivo["sha256"]:
                raise CgidAjenoError(f"'{archivo['ruta']}' cambió mientras se apartaba")
    except BaseException:
        apartado.restaurar()
        raise
    return apartado


def _revisar_apartado(
    ruta: pathlib.Path,
    *,
    data_root: pathlib.Path,
    maquina: str | None,
    vivacidad: Callable[[int, float], OwnerLiveness] = _check_process_liveness,
) -> Apartado | InformeDeRecuperacion:
    """El apartado si se lo puede recuperar, o el informe de por qué no se lo toca. Sólo lectura.

    La usan la recuperación y el estado que la ofrece: con las mismas pruebas, lo que se ofrece es lo que se intenta.
    Un solo archivo que no se pueda devolver frena a todos: a medias, el apartado quedaba repartido en dos carpetas."""
    try:
        documento = _leer_journal(ruta)
    except FileNotFoundError:
        return InformeDeRecuperacion(Veredicto.SIN_JOURNAL, ruta)
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        return InformeDeRecuperacion(Veredicto.HOLD_JOURNAL_CORRUPTO, ruta, str(exc))
    if not maquina or documento["maquina"] != maquina:
        return InformeDeRecuperacion(Veredicto.HOLD_IDENTIDAD, ruta, "máquina distinta o desconocida")
    vida = vivacidad(int(documento["duenio_pid"]), float(documento["duenio_creado"]))
    if vida is OwnerLiveness.ALIVE:
        detalle = f"el dueño (pid {documento['duenio_pid']}) sigue vivo"
        return InformeDeRecuperacion(Veredicto.HOLD_MUTACION_EN_VUELO, ruta, detalle)
    if vida is not OwnerLiveness.DEAD:
        detalle = "no se pudo determinar si el dueño terminó"
        return InformeDeRecuperacion(Veredicto.HOLD_TERMINALITY_UNKNOWN, ruta, detalle)
    apartado = Apartado(data_root=data_root, documento=documento)
    try:
        if apartado.confirmado:
            apartado._exigir_cadena_sin_enlaces(con_destino=False)
        else:
            apartado.exigir_restaurable()
    except _ConflictoAlRestaurarError as exc:
        return InformeDeRecuperacion(Veredicto.CONCURRENT_MODIFICATION, ruta, str(exc))
    except _RutaNoConfiableError as exc:
        return InformeDeRecuperacion(Veredicto.HOLD_RUTA_NO_CONFIABLE, ruta, str(exc))
    except OSError as exc:
        return InformeDeRecuperacion(Veredicto.RESTORE_FAILED, ruta, f"no se pudo comprobar el apartado ({exc})")
    return apartado


def _diagnostico_de_apartado(ruta: pathlib.Path, *, data_root: pathlib.Path, maquina: str | None) -> Diagnostico:
    texto = f"apartado de overwrite/Grass sin recuperar: '{ruta.name}'."
    revision = _revisar_apartado(ruta, data_root=data_root, maquina=maquina)
    if isinstance(revision, InformeDeRecuperacion):
        motivo = revision.detalle or "el registro ya no está: volvé a revisar"
        como_seguir = (
            # El dueño suele ser este mismo Sky-Claw, con una activación que no se pudo deshacer.
            " Si no hay otra operación en curso, cerrá Sky-Claw y volvé a abrirlo: al arrancar lo recupera."
            if revision.veredicto in {Veredicto.HOLD_MUTACION_EN_VUELO, Veredicto.HOLD_TERMINALITY_UNKNOWN}
            else ""
        )
        return Diagnostico(EstadoGrass.BLOQUEADA_POR_JOURNAL, f"{texto} Sky-Claw no lo toca: {motivo}.{como_seguir}")
    return Diagnostico(
        EstadoGrass.BLOQUEADA_POR_JOURNAL,
        f"{texto} Lo recupera Sky-Claw al volver a activar el caché de pasto, o al abrirse",
        recuperacion=(
            "se borra la copia apartada de una activación que ya se había confirmado"
            if revision.confirmado
            else "vuelven a overwrite/Grass los archivos de caché que se habían apartado"
        ),
    )


def _recuperar_uno(
    ruta: pathlib.Path,
    *,
    data_root: pathlib.Path,
    maquina: str | None,
    vivacidad: Callable[[int, float], OwnerLiveness],
) -> InformeDeRecuperacion:
    def _hold(veredicto: Veredicto, detalle: str) -> InformeDeRecuperacion:
        logger.warning("Grass Cache: apartado '%s' en %s: %s", ruta.name, veredicto.value, detalle)
        return InformeDeRecuperacion(veredicto, ruta, detalle)

    apartado = _revisar_apartado(ruta, data_root=data_root, maquina=maquina, vivacidad=vivacidad)
    if isinstance(apartado, InformeDeRecuperacion):
        if apartado.veredicto is Veredicto.SIN_JOURNAL:
            return apartado
        return _hold(apartado.veredicto, apartado.detalle)
    try:
        if apartado.confirmado:
            apartado.descartar()
            return InformeDeRecuperacion(Veredicto.SIN_CAMBIOS, ruta, "activación confirmada; apartado descartado")
        apartado.restaurar()
    except _ConflictoAlRestaurarError as exc:
        return _hold(Veredicto.CONCURRENT_MODIFICATION, str(exc))
    except _RutaNoConfiableError as exc:
        return _hold(Veredicto.HOLD_RUTA_NO_CONFIABLE, str(exc))
    except OSError as exc:
        return _hold(Veredicto.RESTORE_FAILED, f"no se pudo completar la recuperación ({exc})")
    logger.info("Grass Cache: overwrite/Grass restaurado desde el apartado '%s'.", ruta.name)
    return InformeDeRecuperacion(Veredicto.RESTAURADO, ruta, "overwrite/Grass restaurado")


def recuperar_apartados_grass(
    *,
    data_root: pathlib.Path,
    maquina: str | None,
    vivacidad: Callable[[int, float], OwnerLiveness] = _check_process_liveness,
) -> tuple[InformeDeRecuperacion, ...]:
    """Recupera cada apartado interrumpido. Debe correr bajo el lock ``grass-cache`` (lo garantiza el consumidor)."""
    return tuple(
        _recuperar_uno(ruta, data_root=data_root, maquina=maquina, vivacidad=vivacidad)
        for ruta in journals_de_apartado(data_root)
    )


# ---------------------------------------------------------------------------
# INIs de consumo (D-L3)
# ---------------------------------------------------------------------------


def _gch_instalado(lineas: list[str], mods_dir: pathlib.Path) -> str:
    """El ÚNICO mod del perfil (habilitado o no) que trae la DLL de GCH. Si no hay uno exacto, ``_RechazoError``."""
    candidatos = []
    for _signo, nombre in entradas_del_modlist(lineas):
        try:
            carpeta = resolver_carpeta_de_mod(mods_dir, nombre)
            if carpeta is not None and contiene_grass_cache_helper(carpeta):
                candidatos.append(nombre)
        except OSError as exc:
            raise _RechazoError(_A.PRECONDICION_FALLIDA, f"no se pudo inspeccionar '{nombre}': {exc}") from exc
    if len(candidatos) != 1:
        detalle = "no figura en el perfil" if not candidatos else f"figura más de una vez: {candidatos}"
        raise _RechazoError(
            _A.PRECONDICION_FALLIDA,
            f"Grass Cache Helper NG ({'/'.join(GCH_DLL_REL)}) {detalle}: instalalo con Sky-Claw antes de activar.",
        )
    return candidatos[0]


def _ini_de_gch(carpeta_gch: pathlib.Path) -> bytes:
    """Copia del INI que trae GCH con ``SetGrassLoadCreate=0`` (modo tolerante, F0-E4); sin INI, uno nuevo.

    Se valida con el parser emulado de GCH: un valor que ``std::stoi`` no acepta se rechaza (trampa #10).
    """
    origen = _ini_en(carpeta_gch, _INI_GCH)
    original = origen.read_bytes() if origen is not None else b""
    nuevos, _ = editar_gch_bytes(original, {"SetGrassLoadCreate": 0})
    parsear_gch_ini(nuevos.decode("utf-8-sig"))
    return nuevos


def _ini_de_grasscontrol(modlist: pathlib.Path, mods_dir: pathlib.Path, mod: str, overwrite: pathlib.Path) -> bytes:
    """El ``GrassControl.ini`` de consumo: TODO lo que tiene el efectivo del usuario y ``CLAVES_DE_SKYCLAW`` encima.

    El efectivo se lee SIN el propio mod de caché. Si está en ``overwrite`` vale ése: es el que ve el juego, y la
    activación lo pasa a su mod antes de publicar.
    """
    existente = leer_grasscontrol_efectivo(modlist, mods_dir, overwrite_dir=overwrite, excluir_mods=(mod,))
    valores = construir_valores_grasscontrol(existente=existente)
    return renderizar_grasscontrol_ini(valores, ajenas=existente.ajenas if existente is not None else ())


def _grasscontrol_en_overwrite(data_root: pathlib.Path, mods_dir: pathlib.Path, perfil: str) -> IniEnOverwrite | None:
    return buscar_ini_en_overwrite(
        GRASSCONTROL_REL,
        modlist_txt=data_root / "profiles" / perfil / "modlist.txt",
        mods_dir=mods_dir,
        overwrite=data_root / "overwrite",
    )


@dataclass
class _Preparacion:
    perfil: str
    mod: str
    gch: str
    certificado: gp.CertificadoGrass
    inis: dict[str, bytes]
    fuente: pathlib.Path
    #: El ``GrassControl.ini`` que hay que sacar de ``overwrite`` antes de publicar.
    ini_en_overwrite: IniEnOverwrite | None = None


def _preparar(
    *,
    data_root: pathlib.Path,
    game_path: pathlib.Path | None,
    mods_dir: pathlib.Path,
    perfil: str,
    almacen: AlmacenDeJournal,
) -> _Preparacion:
    """Paso 1, sin mutar: diagnóstico, GCH, certificado, INIs, frescura y fuente de la copia."""
    diags, _gch, _mod = _diagnosticar(
        game_path=game_path, data_root=data_root, mods_dir=mods_dir, perfil=perfil, almacen=almacen
    )
    bloqueos = [d for d in diags if d.bloquea]
    if bloqueos:
        informe = _informe(bloqueos, gch=_gch, mod=_mod)
        raise _RechazoError(_A.BLOQUEADA, informe.como_dict()["message"])
    modlist = data_root / "profiles" / perfil / "modlist.txt"
    lineas = _leer_lineas(modlist)
    gch = _gch_instalado(lineas, mods_dir)
    mod = gp.nombre_del_mod(perfil)
    certificado = gp.leer_certificado(mods_dir=mods_dir, perfil=perfil)
    carpeta_gch = resolver_carpeta_de_mod(mods_dir, gch)
    assert carpeta_gch is not None  # _gch_instalado ya la resolvió
    try:
        en_overwrite = _grasscontrol_en_overwrite(data_root, mods_dir, perfil)
        inis = {
            _INI_GRASSCONTROL: _ini_de_grasscontrol(modlist, mods_dir, mod, data_root / "overwrite"),
            _INI_GCH: _ini_de_gch(carpeta_gch),
        }
        # La frescura se comprueba contra el INI que se VA a escribir (el que verá el juego).
        config = parsear_grasscontrol_ini(inis[_INI_GRASSCONTROL].decode("utf-8"))
        if razones := _razones_de_obsolescencia(certificado, perfil_dir=modlist.parent, config_efectiva=config):
            raise _RechazoError(_A.BLOQUEADA, f"obsoleta: {'; '.join(razones)}")
        rels = {GRASSCONTROL_REL: inis[_INI_GRASSCONTROL], GCH_INI_REL: inis[_INI_GCH]}
        if en_overwrite is not None:
            del rels[GRASSCONTROL_REL]  # se saca de ahí antes de publicar; la publicación repite este gate con los dos
        verificar_sin_sombra_en_overwrite(data_root, mods_dir / mod, tuple(rels), esperados=rels)
    except (GrassIniError, VfsAttestationError, UnicodeDecodeError) as exc:
        raise _RechazoError(_A.PRECONDICION_FALLIDA, f"los INIs de consumo no son válidos: {exc}") from exc
    # Fuente de la copia: el overwrite si trae el caché completo; si no (reactivación), el mod ya publicado.
    grass_ow = carpeta_grass_estricta(data_root / "overwrite")
    esperados = {a.ruta_relativa for a in certificado.manifiesto.artefactos}
    if set(_cgid_de(grass_ow)) == esperados:
        fuente = grass_ow
    else:
        carpeta_mod = resolver_carpeta_de_mod(mods_dir, mod)
        grass_mod = carpeta_grass_estricta(carpeta_mod) if carpeta_mod is not None else None
        if grass_mod is None or set(_cgid_de(grass_mod)) != esperados:
            raise _RechazoError(
                _A.PRECONDICION_FALLIDA, "ni overwrite/Grass ni el mod publicado tienen el caché certificado completo"
            )
        fuente = grass_mod
    return _Preparacion(
        perfil=perfil,
        mod=mod,
        gch=gch,
        certificado=certificado,
        inis=inis,
        fuente=fuente,
        ini_en_overwrite=en_overwrite,
    )


def _verificar_activacion(modlist: pathlib.Path, *, mods_dir: pathlib.Path, perfil: str, mod: str, gch: str) -> None:
    """Paso 6: lo escrito es lo esperado (``read_enabled_mods`` + invariante estructural)."""
    try:
        habilitados = read_enabled_mods(modlist)
    except VfsAttestationError as exc:
        raise ActivacionNoVerificadaError(str(exc)) from exc
    # Identidad por la primitiva canónica (#852): nunca por comparación de grafía propia.
    if _coincidencias_de_mod(habilitados, mod) != [len(habilitados) - 1]:
        raise ActivacionNoVerificadaError(f"'{mod}' no quedó habilitado una vez y con la prioridad máxima")
    if not _coincidencias_de_mod(habilitados, gch):
        raise ActivacionNoVerificadaError(f"'{gch}' no quedó habilitado")
    if fallas := fallas_estructurales(_leer_lineas(modlist), mods_dir=mods_dir, perfil=perfil):
        raise ActivacionNoVerificadaError("; ".join(fallas))


# ---------------------------------------------------------------------------
# Orquestación (D-L6)
# ---------------------------------------------------------------------------


@dataclass
class _Pendientes:
    """Lo que, si queda abierto, retiene la reserva de ``load-order`` (D-L5 opción c).

    ``apartado_abierto`` y ``modlist_sin_revertir`` se marcan ANTES de cada efecto y se bajan cuando se prueba cómo
    terminó: una interrupción en el medio los deja puestos."""

    journal: gp.EstadoDelJournal = field(default_factory=gp.EstadoDelJournal)
    publicacion: dict[str, Any] | None = None
    apartado_abierto: bool = False
    modlist_sin_revertir: bool = False
    #: La transición de ESTA corrida llegó al disco. Es lo único que autoriza a revertirla: el usuario también
    #: puede cambiar el archivo entre la captura y el chequeo (#1219, ítem 18).
    modlist_escrito: bool = False

    def acreditable(self) -> bool:
        if self.apartado_abierto or self.modlist_sin_revertir:
            return False
        return self.publicacion is None or gp.cierre_acreditable(self.publicacion, self.journal)


async def activar_grass_cache(
    *,
    mo2: MO2Controller,
    perfil_mo2: str,
    lock_manager: Any,
    snapshot_manager: Any,
    maquina: str | None,
    almacen: AlmacenDeJournal | None = None,
    process_lister: Callable[[], Iterable[str]] = gp.listar_procesos,
    lock_factory: Callable[..., SnapshotTransactionLock] = SnapshotTransactionLock,
    endurecer: Callable[[pathlib.Path], None] = restrict_to_owner,
) -> dict[str, Any]:
    """Activa el consumo del caché certificado de ``perfil_mo2``. Siempre devuelve el dict del contrato."""
    if not maquina:
        return _resultado(_A.PRECONDICION_FALLIDA, "Sin identidad de máquina no se journalea la activación.")
    try:
        gp.validar_nombre_de_perfil(perfil_mo2)
    except ValueError as exc:
        return _resultado(_A.PRECONDICION_FALLIDA, f"No se activa: {exc}")
    almacen = almacen if almacen is not None else gp.almacen_de_grass()
    run_id = secrets.token_hex(16)
    tx = lock_factory(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        resource_id=gp.RECURSO,
        agent_id=AGENT_ID,
        metadata={"source": "grass_activacion"},
    )
    # Construcción literal: el censo de mutadores (``tests/test_rollback_salida.py``) la detecta así. Es la
    # ÚNICA toma de ``load-order`` de la activación: la publicación corre adentro con los locks ya tomados.
    autoridad = LoadOrderCoordination()
    lo_tx = autoridad.transaccion(
        agent_id=AGENT_ID, snapshot_manager=snapshot_manager, metadata={"source": "grass_activacion"}
    )
    pendientes = _Pendientes()
    resultado: dict[str, Any] | None = None
    try:
        async with tx, autoridad, lo_tx:
            lo_tx.acreditar_cierre()
            await tx.assert_owned(verify_db=True)
            await lo_tx.assert_owned(verify_db=True)
            try:
                resultado = await _activar_bajo_locks(
                    tx,
                    lo_tx,
                    mo2=mo2,
                    perfil_mo2=perfil_mo2,
                    maquina=maquina,
                    almacen=almacen,
                    run_id=run_id,
                    process_lister=process_lister,
                    endurecer=endurecer,
                    pendientes=pendientes,
                )
            except _RechazoError as exc:
                resultado = _resultado(exc.estado, f"No se activó el caché de pasto: {exc}")
            if pendientes.acreditable():
                lo_tx.acreditar_cierre()
    except LockAcquisitionError as exc:
        return _resultado(_A.LOCK_NO_DISPONIBLE, f"No se pudo tomar el lock de Grass Cache: {exc}")
    except LockError as exc:
        if resultado is not None and not pendientes.acreditable():
            return {**resultado, "message": f"{resultado['message']} {gp.MENSAJE_RESERVA_RETENIDA}".strip()}
        return _resultado(_A.LEASE_PERDIDA, f"Se perdió la exclusión de Grass Cache durante la activación: {exc}")
    assert resultado is not None  # el bloque siempre lo asigna o lanza
    return resultado


def _mapear_rechazo_de_publicacion(exc: gp.RechazoDePublicacionError) -> _RechazoError:
    estado = (
        _A.PROCESOS_ABIERTOS if exc.estado is gp.EstadoPublicacionGrass.PROCESOS_ABIERTOS else _A.PRECONDICION_FALLIDA
    )
    return _RechazoError(estado, str(exc))


async def _activar_bajo_locks(
    tx: Any,
    lo_tx: Any,
    *,
    mo2: MO2Controller,
    perfil_mo2: str,
    maquina: str,
    almacen: AlmacenDeJournal,
    run_id: str,
    process_lister: Callable[[], Iterable[str]],
    endurecer: Callable[[pathlib.Path], None],
    pendientes: _Pendientes,
) -> dict[str, Any]:
    data_root, mods_dir = mo2.data_root, mo2.mods_dir
    # 1. Precondiciones, TODAS bajo los locks y sin mutar.
    try:
        perfil = await asyncio.to_thread(gp.resolver_perfil, data_root / "profiles", perfil_mo2)
        await asyncio.to_thread(gp._exigir_procesos_cerrados, process_lister)
        # Mirar los procesos tarda, y recuperar ya mueve archivos: hermano del chequeo previo de la generación.
        if not await gp.siguen_las_leases(tx, lo_tx):
            return _resultado(_A.LEASE_PERDIDA, "Se perdió la exclusividad antes de empezar: no se cambió nada.")
        await mutar_hasta_terminal(
            functools.partial(
                _recuperar_corridas_muertas, data_root=data_root, mods_dir=mods_dir, almacen=almacen, maquina=maquina
            )
        )
        prep = await asyncio.to_thread(
            functools.partial(
                _preparar,
                game_path=mo2.game_path,
                data_root=data_root,
                mods_dir=mods_dir,
                perfil=perfil,
                almacen=almacen,
            )
        )
    except gp.RechazoDePublicacionError as exc:
        raise _mapear_rechazo_de_publicacion(exc) from exc
    except gp.CertificadoGrassError as exc:
        raise _RechazoError(_A.BLOQUEADA, str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise _RechazoError(_A.PRECONDICION_FALLIDA, str(exc)) from exc
    extra: dict[str, Any] = {"perfil": prep.perfil, "mod": prep.mod, "gch": prep.gch, "run_id": run_id}
    if prep.ini_en_overwrite is not None:
        # Todo lo demás ya se comprobó. No hay nada que revertir después: el juego ve el mismo INI en otra capa.
        await tx.assert_owned(verify_db=True)
        await lo_tx.assert_owned(verify_db=True)
        try:
            aviso = await mutar_hasta_terminal(
                functools.partial(
                    asentar_ini, prep.ini_en_overwrite, mods_dir=mods_dir, overwrite=data_root / "overwrite"
                )
            )
        except GrassIniError as exc:
            raise _RechazoError(_A.PRECONDICION_FALLIDA, str(exc)) from exc
        extra["avisos"] = [aviso]

    # 2. Publicación CON los INIs, con los locks ya tomados (helper interno: nada se anida).
    try:
        pendientes.publicacion = await gp._publicar_bajo_locks(
            tx,
            lo_tx,
            perfil_mo2=prep.perfil,
            mods_dir=pathlib.Path(os.path.abspath(mods_dir)),
            profiles_dir=data_root / "profiles",
            overwrite_grass_dir=prep.fuente,
            maquina=maquina,
            almacen=almacen,
            run_id=run_id,
            process_lister=process_lister,
            endurecer=endurecer,
            journal=pendientes.journal,
            inis=prep.inis,
            data_root=data_root,
        )
    except gp.RechazoDePublicacionError as exc:
        pendientes.publicacion = gp._resultado(exc.estado, str(exc))
    if not pendientes.publicacion["success"]:
        return _resultado(
            _A.PUBLICACION_FALLIDA,
            f"No se publicó el mod de caché: {pendientes.publicacion['message']}",
            publicacion=pendientes.publicacion["estado"],
            **extra,
        )

    # La captura del modlist va ANTES del apartado y dentro del contrato (review CodeRabbit #1212): leída después,
    # un fallo escapaba como excepción con ``overwrite/Grass`` ya apartado y su dueño vivo, así que tampoco el
    # arranque lo devolvía mientras el proceso siguiera abierto.
    modlist = data_root / "profiles" / prep.perfil / "modlist.txt"
    try:
        modlist_antes = await asyncio.to_thread(modlist.read_bytes)
    except OSError as exc:
        return _resultado(
            _A.PRECONDICION_FALLIDA, f"El mod quedó publicado, pero no se pudo leer el modlist.txt: {exc}", **extra
        )

    # Si se cancela antes de confirmar, se compensa sólo una escritura propia. Si ya empezó
    # la confirmación, termina con ambas reservas tomadas aunque se retire el solicitante.
    solicitante = asyncio.current_task()
    cancelaciones = solicitante.cancelling() if solicitante else 0

    def cancelada() -> bool:
        return solicitante is not None and solicitante.cancelling() > cancelaciones

    return await completar_hasta_terminal(
        _conmutar_consumo(
            tx,
            lo_tx,
            mo2=mo2,
            prep=prep,
            maquina=maquina,
            run_id=run_id,
            process_lister=process_lister,
            endurecer=endurecer,
            cancelada=cancelada,
            pendientes=pendientes,
            modlist=modlist,
            modlist_antes=modlist_antes,
            extra=extra,
        )
    )


def _recuperar_corridas_muertas(
    *, data_root: pathlib.Path, mods_dir: pathlib.Path, almacen: AlmacenDeJournal, maquina: str
) -> None:
    """La misma recuperación que hace el arranque, con las mismas pruebas (dueño muerto incluido).

    Reabrir Sky-Claw enseguida después de una caída encuentra viva la lease del proceso muerto y se la saltea: sin
    esto, la activación quedaba bloqueada hasta volver a cerrar y abrir. Lo que no se puede probar sigue en HOLD y lo
    informa el diagnóstico."""
    gp.recuperar_publicaciones_grass(
        almacen=almacen, mods_dir=mods_dir, profiles_dir=data_root / "profiles", maquina=maquina
    )
    recuperar_apartados_grass(data_root=data_root, maquina=maquina)


async def _conmutar_consumo(tx: Any, lo_tx: Any, *, pendientes: _Pendientes, **datos: Any) -> dict[str, Any]:
    """Pasos 3 a 6 y su reversión. Acredita el cierre al terminar, también si ya no hay quien espere el resultado."""
    resultado = await _apartar_escribir_y_confirmar(tx, lo_tx, pendientes=pendientes, **datos)
    if pendientes.acreditable():
        lo_tx.acreditar_cierre()
    return resultado


async def _apartar_escribir_y_confirmar(
    tx: Any,
    lo_tx: Any,
    *,
    mo2: MO2Controller,
    prep: _Preparacion,
    maquina: str,
    run_id: str,
    process_lister: Callable[[], Iterable[str]],
    endurecer: Callable[[pathlib.Path], None],
    pendientes: _Pendientes,
    cancelada: Callable[[], bool],
    modlist: pathlib.Path,
    modlist_antes: bytes,
    extra: dict[str, Any],
) -> dict[str, Any]:
    data_root, mods_dir = mo2.data_root, mo2.mods_dir
    # 3. Apartado de overwrite/Grass (no-op si ya no tiene .cgid). Su journal queda abierto hasta el paso 6.
    if not await gp.siguen_las_leases(tx, lo_tx):
        return _resultado(
            _A.LEASE_PERDIDA,
            "El mod quedó publicado, pero se perdió la exclusividad antes de apartar overwrite/Grass: no se activó "
            "ni se movió nada.",
            **extra,
        )
    lo_tx.iniciar_mutacion()
    pendientes.apartado_abierto = True
    try:
        apartado: Apartado | None = await mutar_hasta_terminal(
            functools.partial(
                apartar_overwrite_grass,
                data_root=data_root,
                perfil=prep.perfil,
                manifiesto=prep.certificado.manifiesto,
                run_id=run_id,
                maquina=maquina,
                endurecer=endurecer,
            )
        )
    except CgidAjenoError as exc:
        pendientes.apartado_abierto = False  # no movió nada, o devolvió lo que había movido
        return _resultado(_A.BLOQUEADA, f"El mod quedó publicado, pero no se activó: {exc}", **extra)
    except OSError as exc:
        pendientes.apartado_abierto = bool(journals_de_apartado(data_root))
        estado = _A.ROLLBACK_PENDIENTE if pendientes.apartado_abierto else _A.REVERTIDA
        return _resultado(estado, f"El mod quedó publicado, pero no se pudo apartar overwrite/Grass: {exc}", **extra)
    pendientes.apartado_abierto = apartado is not None

    async def _escribir() -> None:
        # El heartbeat pudo detectar una pérdida al ceder el turno a esta tarea.
        if not await gp.siguen_las_leases(tx, lo_tx):
            raise LockLeaseLostError("Se perdió la exclusividad antes de escribir el modlist")
        if cancelada():
            raise asyncio.CancelledError
        # Si cancelan la propia tarea, no releer hasta que el hilo de os.replace haya terminado.
        pendientes.modlist_sin_revertir = True
        try:
            with esperar_reemplazo_de_modlist():
                await mo2.aplicar_transicion_grass(
                    profile=prep.perfil,
                    mod_de_cache=prep.mod,
                    gch=prep.gch,
                    activar=True,
                    permiso=PermisoDeActivacionGrass(perfil=prep.perfil, run_id=run_id),
                )
        except GrassCacheHelperSinCacheError:
            pendientes.modlist_sin_revertir = False  # el embudo rechazó antes de escribir
            raise
        pendientes.modlist_escrito = True
        pendientes.modlist_sin_revertir = False

    # 4–6. Procesos, escritura única del modlist y verificación. Cualquier fallo revierte 5 y 3, nunca 2.
    cancelado = False
    try:
        await asyncio.to_thread(gp._exigir_procesos_cerrados, process_lister)
        await tx.assert_owned(verify_db=True)
        await lo_tx.assert_owned(verify_db=True)
        escritura = asyncio.create_task(_escribir())
        cancelado = await _esperar_hasta_terminal(escritura)
        escritura.result()
        if cancelado or cancelada():
            raise asyncio.CancelledError
        await asyncio.to_thread(
            functools.partial(
                _verificar_activacion, modlist, mods_dir=mods_dir, perfil=prep.perfil, mod=prep.mod, gch=prep.gch
            )
        )
        await asyncio.to_thread(_exigir_sin_gch_fisico, mo2)
        if cancelada():
            raise asyncio.CancelledError
    except (Exception, asyncio.CancelledError) as exc:  # noqa: BLE001 — revertir antes de propagar la cancelación
        # También un rechazo previo a la escritura puede dejar un apartado abierto.
        # Cancelaciones repetidas del llamador no deben interrumpir la compensación.
        reversion = asyncio.create_task(
            _revertir(tx, lo_tx, mo2, prep, apartado, modlist, modlist_antes, pendientes, exc, extra)
        )
        cancelado_al_revertir = await _esperar_hasta_terminal(reversion)
        resultado = reversion.result()
        if cancelado or cancelado_al_revertir or isinstance(exc, asyncio.CancelledError):
            if pendientes.acreditable():
                lo_tx.acreditar_cierre()
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise asyncio.CancelledError from exc
        return resultado

    # Confirmación: recién con el modlist verificado se cierra el journal del apartado.
    # Los dos pasos se separan (review CodeRabbit #1212): sin confirmación DURABLE el journal sigue en
    # ``APARTANDO`` y el arranque RESTAURA, así que no es una activación cerrada y la reserva queda retenida
    # (D-L5). Si sólo falla el descarte, la confirmación ya es durable: el arranque descarta la copia redundante.
    if apartado is not None:
        if not await gp.siguen_las_leases(tx, lo_tx):
            # Sin confirmación el journal sigue en ``APARTANDO``: el arranque devuelve overwrite/Grass y la reserva
            # queda retenida (D-L5). No se informa éxito.
            return _resultado(
                _A.LEASE_PERDIDA,
                "GCH quedó habilitado y verificado, pero se perdió la exclusividad antes de confirmar el apartado: al "
                "arrancar, Sky-Claw devuelve overwrite/Grass; después volvé a activar el caché de pasto.",
                **extra,
            )
        try:
            await mutar_hasta_terminal(apartado.marcar_confirmado)
        except OSError as exc:
            # Qué hace el arranque depende de qué llegó al disco: si el reemplazo del journal fue lo último que
            # anduvo, lo descarta; si no, devuelve overwrite/Grass. Las dos cosas dejan un estado sano.
            return _resultado(
                _A.ROLLBACK_PENDIENTE,
                f"GCH quedó habilitado y verificado, pero no se pudo confirmar el journal del apartado ({exc}): al "
                "arrancar, Sky-Claw lo resuelve según lo que encuentre; después volvé a activar el caché de pasto.",
                **extra,
            )
        if not await gp.siguen_las_leases(tx, lo_tx):
            # Confirmado y durable: la activación está cerrada, pero sin lease no se borra nada; el arranque descarta
            # la copia redundante bajo el lock.
            logger.warning("Grass Cache: sin lease, el apartado confirmado '%s' lo descarta el arranque", apartado.ruta)
        else:
            try:
                await mutar_hasta_terminal(apartado.descartar)
            except OSError:
                logger.warning(
                    "Grass Cache: el apartado '%s' confirmado lo descarta el arranque", apartado.ruta, exc_info=True
                )
    pendientes.apartado_abierto = False
    if apartado is not None:
        # El journal ya quedó confirmado. Un cambio tardío impide acreditar el consumo,
        # pero no autoriza restaurar el apartado ni revertir el modlist.
        try:
            await asyncio.to_thread(_exigir_sin_gch_fisico, mo2)
        except (OSError, ActivacionNoVerificadaError) as exc:
            return _resultado(
                _A.BLOQUEADA, f"Apartado confirmado y modlist escrito. No pude verificar el consumo: {exc}", **extra
            )
    logger.info("Grass Cache: consumo activado en '%s' con '%s'.", prep.perfil, prep.mod)
    return _resultado(_A.ACTIVADA, **extra)


def _estaba_habilitado(modlist_antes: bytes, mod: str) -> bool:
    """Si ``mod`` figuraba habilitado en la captura previa a la transición (parser e identidad canónicos).

    Un perfil ambiguo cuenta como «no estaba»: la reversión deshabilita entonces también el mod de caché, que es
    el lado seguro (nunca deja los INIs de consumo activos sin una activación verificada).
    """
    try:
        return bool(_coincidencias_de_mod(parsear_modlist_bytes(modlist_antes), mod))
    except VfsAttestationError:
        return False


async def _revertir(
    tx: Any,
    lo_tx: Any,
    mo2: MO2Controller,
    prep: _Preparacion,
    apartado: Apartado | None,
    modlist: pathlib.Path,
    modlist_antes: bytes,
    pendientes: _Pendientes,
    causa: Exception | asyncio.CancelledError,
    extra: dict[str, Any],
) -> dict[str, Any]:
    # Sin exclusividad no se muta (review Codex #1212): el lock cross-process sólo protege si TODOS los mutadores
    # participan, y la reversión es uno. Perdida CUALQUIERA de las dos leases, ni el modlist ni ``overwrite/Grass``
    # se tocan: el journal del apartado queda para el arranque, igual que el veto de ``DirectoryRollback`` en la
    # publicación, y la reserva de ``load-order`` queda retenida (D-L5). El veto no se evalúa una sola vez: la
    # lease se puede perder en cualquier espera, así que se reverifica JUSTO antes de cada efecto, como la
    # publicación (review CodeRabbit #1212).
    def _sin_exclusividad() -> dict[str, Any]:
        return _resultado(
            _A.LEASE_PERDIDA,
            f"La activación falló sin exclusividad ({causa}): no se revirtió nada más para no pisar a otro "
            "proceso; el apartado de overwrite/Grass lo recupera el arranque.",
            **extra,
        )

    # Un cambio de bytes sin confirmación impide cerrar la reserva, pero no autoriza la reversión.
    pendientes.modlist_sin_revertir |= pendientes.modlist_escrito
    if isinstance(causa, LockError) or not await gp.siguen_las_leases(tx, lo_tx):
        return _sin_exclusividad()
    problemas: list[str] = []
    cancelacion: asyncio.CancelledError | None = None
    try:
        if pendientes.modlist_escrito:
            # D-L3: el mod de caché trae los INIs de consumo. Si NO estaba habilitado antes de esta transición,
            # se deshabilita junto con GCH (una sola escritura por el embudo); si ya lo estaba, sólo GCH.
            retirar = not _estaba_habilitado(modlist_antes, prep.mod)
            if not await gp.siguen_las_leases(tx, lo_tx):
                return _sin_exclusividad()
            with esperar_reemplazo_de_modlist():
                await mo2.aplicar_transicion_grass(
                    profile=prep.perfil,
                    mod_de_cache=prep.mod,
                    gch=prep.gch,
                    activar=False,
                    retirar_mod_de_cache=retirar,
                )
            pendientes.modlist_sin_revertir = False
        elif pendientes.modlist_sin_revertir:
            # Fallo sin confirmación: un cambio sólo impide acreditar el cierre, nunca autoriza escribir.
            pendientes.modlist_sin_revertir = await asyncio.to_thread(modlist.read_bytes) != modlist_antes
            if pendientes.modlist_sin_revertir:
                problemas.append("el modlist.txt cambió sin confirmación de la escritura; revisá el perfil")
    except asyncio.CancelledError as exc:
        # Cancelación directa de esta tarea: el reemplazo ya terminó, pero sin confirmación
        # se retiene la reserva. El apartado todavía se puede restaurar bajo ambas leases.
        cancelacion = exc
    except Exception as exc:  # noqa: BLE001 — se informa; la reserva queda retenida
        problemas.append(f"no se pudo deshabilitar Grass Cache Helper NG: {exc}")
    if apartado is not None:
        if not await gp.siguen_las_leases(tx, lo_tx):
            if cancelacion is not None:
                logger.warning("Grass Cache: reversión cancelada sin lease; el apartado queda para el arranque.")
                raise cancelacion
            return _sin_exclusividad()
        try:
            await mutar_hasta_terminal(apartado.restaurar)
            pendientes.apartado_abierto = False
        except OSError as exc:
            if cancelacion is not None:
                logger.exception("Grass Cache: reversión cancelada; el arranque recuperará overwrite/Grass.")
            problemas.append(f"overwrite/Grass no se restauró (lo restaura el arranque): {exc}")
    if cancelacion is not None:
        raise cancelacion
    detalle = f"La activación falló ({causa}); el mod publicado se conserva."
    if problemas:
        return _resultado(_A.ROLLBACK_PENDIENTE, f"{detalle} {'; '.join(problemas)}.", **extra)
    if not pendientes.modlist_escrito:
        return _resultado(_A.REVERTIDA, f"{detalle} La reversión no escribió el modlist.txt.", **extra)
    return _resultado(
        _A.REVERTIDA,
        f"{detalle} Se restauró overwrite/Grass y se deshabilitó la entrada de GCH (y el mod de caché, si no estaba habilitado antes).",
        **extra,
    )


async def _desactivar_bajo_locks(
    tx: Any,
    lo_tx: Any,
    *,
    mo2: MO2Controller,
    perfil_mo2: str,
    process_lister: Callable[[], Iterable[str]],
) -> dict[str, Any]:
    try:
        perfil = await asyncio.to_thread(gp.resolver_perfil, mo2.data_root / "profiles", perfil_mo2)
        await asyncio.to_thread(gp._exigir_procesos_cerrados, process_lister)
        modlist = mo2.data_root / "profiles" / perfil / "modlist.txt"
        lineas = await asyncio.to_thread(_leer_lineas, modlist)
        await asyncio.to_thread(_exigir_sin_gch_fisico, mo2)
        activos = [n for n in mods_habilitados(lineas).values() if es_gch_o_no_inspeccionable(mo2.mods_dir, n)]
        mod = gp.nombre_del_mod(perfil)
        previos = await asyncio.to_thread(read_enabled_mods, modlist)
        # Hermano del paso 4 de la activación: sin las DOS leases no se escribe (review Codex #1212).
        await tx.assert_owned(verify_db=True)
        await lo_tx.assert_owned(verify_db=True)
        lo_tx.iniciar_mutacion()
        # D-L3: el mod de caché trae los INIs de consumo (`Use-grass-cache=true`): desactivar lo apaga
        # junto con GCH, en la MISMA escritura del embudo. Si el mod no figura, sólo se apaga GCH. TODOS los
        # proveedores de GCH van en esa escritura: de a uno, el siguiente quedaba habilitado sin caché y el
        # embudo rechazaba la vía de escape (review Codex #1212).
        with esperar_reemplazo_de_modlist():
            if activos:
                await mo2.aplicar_transicion_grass(
                    profile=perfil,
                    mod_de_cache=mod,
                    gch=activos[0],
                    activar=False,
                    retirar_mod_de_cache=True,
                    gch_adicionales=tuple(activos[1:]),
                )
            if not activos and _coincidencias_de_mod(previos, mod):
                # GCH ya estaba apagado pero el mod seguía imponiendo sus INIs: se apaga por el embudo.
                await mo2.toggle_mod_in_modlist(mod, perfil, enable=False)
        restantes = await asyncio.to_thread(read_enabled_mods, modlist)
        if any(_coincidencias_de_mod(restantes, nombre) for nombre in activos):
            raise ActivacionNoVerificadaError("Grass Cache Helper NG sigue habilitado tras escribir")
        if _coincidencias_de_mod(restantes, mod):
            raise ActivacionNoVerificadaError(f"'{mod}' sigue habilitado tras escribir")
        await asyncio.to_thread(_exigir_sin_gch_fisico, mo2)
        resultado = _resultado(_A.DESACTIVADA, perfil=perfil, gch=activos)
    except gp.RechazoDePublicacionError as exc:
        resultado = _resultado(_mapear_rechazo_de_publicacion(exc).estado, str(exc))
    except (
        OSError,
        ValueError,
        ActivacionNoVerificadaError,
        VfsAttestationError,
        GrassCacheHelperSinCacheError,  # un rechazo del embudo es un resultado, nunca una excepción
    ) as exc:
        resultado = _resultado(_A.PRECONDICION_FALLIDA, f"No se desactivó: {exc}")
    # Lo único que muta es una escritura atómica que ya terminó. Se acredita acá y no en el que espera: si lo
    # cancelaron, la reserva de ``load-order`` quedaba tomada con GCH ya apagado.
    lo_tx.acreditar_cierre()
    return resultado


async def desactivar_grass_cache(
    *,
    mo2: MO2Controller,
    perfil_mo2: str,
    lock_manager: Any,
    snapshot_manager: Any,
    process_lister: Callable[[], Iterable[str]] = gp.listar_procesos,
    lock_factory: Callable[..., SnapshotTransactionLock] = SnapshotTransactionLock,
) -> dict[str, Any]:
    """Deja de consumir la caché en ``perfil_mo2``: deshabilita GCH (la vía de escape, siempre permitida por el
    embudo y sin exigir caché) y, en la misma escritura, el mod de caché, que trae los INIs de consumo (D-L3)."""
    try:
        gp.validar_nombre_de_perfil(perfil_mo2)
    except ValueError as exc:
        return _resultado(_A.PRECONDICION_FALLIDA, f"No se desactiva: {exc}")
    tx = lock_factory(
        lock_manager=lock_manager,
        snapshot_manager=snapshot_manager,
        resource_id=gp.RECURSO,
        agent_id=AGENT_ID,
        metadata={"source": "grass_activacion"},
    )
    autoridad = LoadOrderCoordination()
    lo_tx = autoridad.transaccion(
        agent_id=AGENT_ID, snapshot_manager=snapshot_manager, metadata={"source": "grass_activacion"}
    )
    resultado: dict[str, Any] | None = None
    try:
        async with tx, autoridad, lo_tx:
            lo_tx.acreditar_cierre()
            resultado = await completar_hasta_terminal(
                _desactivar_bajo_locks(
                    tx,
                    lo_tx,
                    mo2=mo2,
                    perfil_mo2=perfil_mo2,
                    process_lister=process_lister,
                )
            )
    except LockAcquisitionError as exc:
        return _resultado(_A.LOCK_NO_DISPONIBLE, f"No se pudo tomar el lock de Grass Cache: {exc}")
    except LockError as exc:
        return _resultado(_A.LEASE_PERDIDA, f"Se perdió la exclusión de Grass Cache: {exc}")
    assert resultado is not None
    return resultado
