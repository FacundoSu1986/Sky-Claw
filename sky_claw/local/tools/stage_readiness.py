"""Primitivas de identidad para la evaluación de frescura del DAG.

La huella por sí sola no acredita que una etapa haya sido completada.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import enum
import hashlib
import logging
import os
import pathlib
import re
import stat
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sky_claw.local.tools.etapa6_testigos import ReciboEtapa6

from sky_claw.app.security.links import link_kind_or_raise
from sky_claw.local.loot.outcome import entradas_de_plugins, parse_load_order_bytes
from sky_claw.local.mo2.plugins_txt import codificacion_de_plugins
from sky_claw.local.tools.grass_salida_dag import capturas_sin_cache_propia
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME

logger = logging.getLogger(__name__)

#: Esquema canónico de la huella de perfil. El MISMO literal que ``huella_de_captura``
#: mezcla en el digest; se expone para que la evidencia del ``FlightReport`` pueda
#: declarar su versión sin duplicar el hash ni depender de ``Path.cwd()``.
ESQUEMA_HUELLA_PERFIL = "skyclaw/dag/perfil/v1"

#: Outputs de plugins de etapas POSTERIORES a LOOT. Nunca se infieren del disco:
#: se pasan explícitamente a ``huella_de_captura`` para que regenerar el Bashed
#: Patch, correr Synthesis, generar grass o LODs no invalide la frescura de LOOT.
#: ``BASHED_PATCH_NAME`` ya lo excluye ``huella_de_captura`` de forma incondicional.
#: Fuentes canónicas: ``wrye_bash_runner.BASHED_PATCH_NAME``,
#: ``validators.etapas_previas_lods.PLUGIN_DE_SYNTHESIS`` y
#: ``dyndolod_guia.PLUGINS_DE_SALIDA_DE_DYNDOLOD``.
OUTPUTS_PLUGINS_POSTERIORES: tuple[str, ...] = (
    "Synthesis.esp",
    "NoGrassIAS.esp",
    "DynDOLOD.esm",
    "DynDOLOD.esp",
    "Occlusion.esp",
)

#: Mods/directorios administrados de salida (``modlist.txt``). Fuentes:
#: ``output_targets.SYNTHESIS_MOD_NAME`` / ``SYNTHESIS_MANAGED_MOD_NAME``,
#: ``mo2.grass_profile._DEFAULT_CONFIG_MOD``, ``tools_installer.GRASS_CACHE_HELPER_MOD_NAME``
#: y ``dyndolod_runner.TEXGEN_MOD_NAME`` / ``DYNDOLLOD_MOD_NAME`` / ``DYNDOLLOD_OUTPUT_NAME``.
OUTPUTS_MODS_POSTERIORES: tuple[str, ...] = (
    "Synthesis Output",
    "Sky-Claw Synthesis Output",
    "SkyClaw - Grass Precache Config",
    "Grass Cache Helper NG",
    "TexGen Output",
    "TexGen_Output",
    "DynDOLOD Output",
    "DynDOLOD_Output",
)

_NOMBRES_CAPTURA = ("plugins.txt", "loadorder.txt", "modlist.txt")
_CLAVES_EVIDENCIA = frozenset({"esquema", "huella_base", "huella", "outputs_plugins", "outputs_mods", "captura"})


class StageReadinessState(enum.StrEnum):
    """Estado tipado de la evidencia de una etapa."""

    COMMITTED_FRESH = "COMMITTED_FRESH"
    STALE = "STALE"
    MISSING = "MISSING"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    SKIPPED_EXPLICIT = "SKIPPED_EXPLICIT"


def _leer_archivo(ruta: pathlib.Path, *, obligatorio: bool) -> bytes | None:
    """Lee solo archivos regulares; una ausencia opcional es distinta de un fallo."""
    try:
        info = ruta.lstat()
    except FileNotFoundError:
        if obligatorio:
            raise
        return None
    if link_kind_or_raise(ruta) is not None or not stat.S_ISREG(info.st_mode):
        raise OSError(f"No es un archivo regular sin enlaces: {ruta}")
    fd = os.open(
        ruta, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        archivo = os.fdopen(fd, "rb")
    except BaseException:
        with contextlib.suppress(OSError):
            os.close(fd)
        raise
    with archivo:
        abierto = os.fstat(archivo.fileno())
        if not stat.S_ISREG(abierto.st_mode) or (abierto.st_dev, abierto.st_ino) != (info.st_dev, info.st_ino):
            raise OSError(f"El archivo cambió al abrirlo: {ruta}")
        return archivo.read()


def capturar_perfil(perfil: pathlib.Path) -> dict[str, bytes | None]:
    """Captura las entradas observadas para poder filtrar outputs nombrados después."""
    for componente in (perfil, *perfil.parents):
        if link_kind_or_raise(componente) is not None:
            raise OSError(f"La ruta del perfil contiene un enlace: {componente}")
    return {
        nombre: _leer_archivo(perfil / nombre, obligatorio=nombre == "plugins.txt")
        for nombre in ("plugins.txt", "loadorder.txt", "modlist.txt")
    }


def huella_de_captura(
    captura: dict[str, bytes | None], *, outputs_plugins: Iterable[str], outputs_mods: Iterable[str] = ()
) -> str:
    """Calcula la identidad de la captura con outputs explícitos, nunca inferidos."""
    nombres = ("plugins.txt", "loadorder.txt", "modlist.txt")
    if set(captura) != set(nombres) or not isinstance(captura["plugins.txt"], bytes):
        raise ValueError("captura de perfil incompleta")
    # ``lower`` y no ``casefold``: éste iguala ``ß`` con ``ss`` y sacaría de la huella un plugin ajeno.
    excluidos = {nombre.lower() for nombre in outputs_plugins}
    excluidos.add(BASHED_PATCH_NAME.lower())
    mods_excluidos = {nombre.casefold() for nombre in outputs_mods}
    digest = hashlib.sha256(b"skyclaw/dag/perfil/v1\n")
    for nombre in nombres:
        datos = captura[nombre]
        digest.update(nombre.encode("ascii") + b"\0")
        if datos is None:
            digest.update(b"ausente\0")
            continue
        if not isinstance(datos, bytes):
            raise ValueError("captura de perfil inválida")
        digest.update(b"presente\0")
        datos = datos.removeprefix(b"\xef\xbb\xbf").replace(b"\r\n", b"\n")
        if nombre != "modlist.txt":
            entradas = []
            try:
                codificacion = codificacion_de_plugins(datos)
            except UnicodeDecodeError:
                codificacion = "utf-8"  # la huella identifica cualquier captura, también una ilegible
            for entrada, activo in parse_load_order_bytes(datos):
                if entrada.strip().decode(codificacion, errors="replace").lower() not in excluidos:
                    entradas.append((b"+" if activo else b"-") + entrada.strip())
            datos = b"\n".join(entradas)
        elif mods_excluidos:
            lineas = []
            for linea in datos.splitlines():
                nombre_mod = linea.strip()
                if nombre_mod[:1] in (b"+", b"-", b"*"):
                    nombre_mod = nombre_mod[1:]
                if nombre_mod.decode("utf-8", errors="replace").strip().casefold() not in mods_excluidos:
                    lineas.append(linea)
            datos = b"\n".join(lineas)
        digest.update(len(datos).to_bytes(8, "big"))
        digest.update(datos)
    return digest.hexdigest()


def huella_perfil(perfil: pathlib.Path, *, outputs_plugins: Iterable[str], outputs_mods: Iterable[str] = ()) -> str:
    """Identifica entradas, excluyendo únicamente outputs nombrados explícitamente."""
    return huella_de_captura(capturar_perfil(perfil), outputs_plugins=outputs_plugins, outputs_mods=outputs_mods)


def evaluar_etapa6(
    *,
    perfil: pathlib.Path,
    game: pathlib.Path,
    mo2: pathlib.Path,
    mods_dir: object,
    outputs_plugins: Iterable[str],
    almacen: object,
    captura: dict[str, bytes | None],
    outputs_mods: Iterable[str] = (),
    recibo: ReciboEtapa6 | None = None,
    grupos_synthesis: Iterable[str] = (),
) -> StageReadinessState:
    """Evalúa el recibo y el parche ganador; no convierte E/S incierta en éxito.

    ``captura`` es la foto del perfil que el llamador YA tomó con :func:`capturar_perfil` y con la
    que evalúa las demás etapas (D4): es la ÚNICA lectura del load order con la que se acredita la
    etapa 6, así que un verificador no puede evaluar 7/8 sobre una foto y la 6 sobre otra. La única
    lectura propia es la relectura final de estabilidad, que compara el disco contra ESA foto: un
    perfil que cambió desde que el llamador lo capturó —o una foto de otro perfil— es ``STALE``.
    Una captura mal formada también es ``STALE`` (``huella_de_captura`` la rechaza). La captura del
    llamador no se muta.
    """
    from sky_claw.local.mo2.vfs_attestation import VfsAttestationError, parsear_modlist_bytes
    from sky_claw.local.tools.etapa6_testigos import AlmacenDeTestigos, clave_de_testigo
    from sky_claw.local.tools.output_targets import bashed_patch_en_overlay

    if not isinstance(almacen, AlmacenDeTestigos):
        return StageReadinessState.MISSING
    clave = clave_de_testigo(plugins_txt=perfil / "plugins.txt", destino_data=game / "Data" / BASHED_PATCH_NAME)
    if recibo is None:
        recibo = almacen.leer_recibo(clave)
    if recibo is None or recibo.captura is None:
        return StageReadinessState.MISSING
    try:
        if huella_de_captura(recibo.captura, outputs_plugins=()) != recibo.huella_contexto:
            return StageReadinessState.STALE
        if not isinstance(captura, dict):
            raise TypeError("la captura del perfil no es un dict")
        actual = dict(captura)
        # Las salidas de Synthesis pueden cambiar de cantidad en ambas direcciones.
        # Sólo se excluye el grupo declarado y sus splits exactos en las dos fotos.
        grupos = tuple(grupos_synthesis)
        dinamicos = nombres_de_salida_synthesis((recibo.captura, actual), grupos) if grupos else set()
        outputs = (*outputs_plugins, *dinamicos)
        mods_salida = tuple(outputs_mods)
        if recibo.wb315 is not None or mo2.name == "MO2":
            from sky_claw.local.mo2 import wb315_salida as salida

            if salida.es_almacen_copia(mo2, almacen) and recibo.wb315 is None and salida.contiene_mod(actual):
                return StageReadinessState.STALE
        if recibo.wb315 is not None:
            if (
                not salida.es_almacen_copia(mo2, almacen)
                or mods_dir != salida.destino(mo2).parent.parent
                or almacen.leer_recibo(clave) != recibo
            ):
                return StageReadinessState.STALE
            # El llamador sólo declara su propia salida. Las demás se acreditan contra el disco y se apartan
            # igual en los dos lados: una de DynDOLOD no puede invalidar la entrada de Synthesis.
            vista = salida.inspeccionar(mo2, game, perfil, recibo.wb315, recibo.captura, actual=actual, plugins=outputs)
            outputs = (*outputs, *vista.salidas.plugins)
            mods_salida = (*mods_salida, *vista.salidas.mods)
        comparada, previa = capturas_sin_cache_propia(
            perfil, actual, recibo.captura, mods_dir=mods_dir, wb315=recibo.wb315 is not None
        )
        if huella_de_captura(comparada, outputs_plugins=outputs, outputs_mods=mods_salida) != huella_de_captura(
            previa, outputs_plugins=outputs, outputs_mods=mods_salida
        ):
            return StageReadinessState.STALE
        plugins = actual["plugins.txt"]
        if plugins is None:
            return StageReadinessState.STALE
        if not any(
            activo and nombre.casefold() == BASHED_PATCH_NAME.casefold()
            for nombre, activo in entradas_de_plugins(plugins)
        ):
            return StageReadinessState.STALE
        mods = () if actual["modlist.txt"] is None else parsear_modlist_bytes(actual["modlist.txt"])
        raiz_mods = mods_dir if isinstance(mods_dir, pathlib.Path) else None
        ganador = bashed_patch_en_overlay(game=game, mo2=mo2, mods_dir=raiz_mods, mods_habilitados=mods)
        if ganador is None or not ganador.cobertura_completa:
            return StageReadinessState.STALE
        for componente in (ganador.ruta.parent, *ganador.ruta.parent.parents):
            if link_kind_or_raise(componente) is not None:
                logger.warning("Etapa 6 STALE: la ruta del parche ganador contiene un enlace: %s", componente)
                return StageReadinessState.STALE
        contenido = _leer_archivo(ganador.ruta, obligatorio=True)
        if contenido is None or not contenido or hashlib.sha256(contenido).hexdigest() != recibo.sha256_salida:
            return StageReadinessState.STALE
        if capturar_perfil(perfil) != actual:
            return StageReadinessState.STALE
        if recibo.wb315 is not None and almacen.leer_recibo(clave) != recibo:
            return StageReadinessState.STALE
        return StageReadinessState.COMMITTED_FRESH
    except OSError as exc:
        logger.warning("Etapa 6 STALE: no se pudo inspeccionar el perfil o el parche: %s", exc)
        return StageReadinessState.STALE
    except VfsAttestationError as exc:
        logger.warning("Etapa 6 STALE: modlist inválida: %s", exc)
        return StageReadinessState.STALE
    except (ValueError, TypeError, RuntimeError) as exc:
        logger.warning("Etapa 6 STALE: error interno al evaluar frescura: %s", exc)
        return StageReadinessState.STALE


# ---------------------------------------------------------------------------
# Frescura de LOOT (Stage 5): evidencia autenticada en el FlightReport
# ---------------------------------------------------------------------------


def construir_evidencia_frescura(
    captura: dict[str, bytes | None],
    *,
    outputs_plugins: Iterable[str] = (),
    outputs_mods: Iterable[str] = (),
) -> dict[str, Any]:
    """Compone la evidencia durable del perfil al commitear el sort de LOOT.

    La ``captura`` viaja en base64 (mismo patrón que ``ReciboEtapa6``) y queda
    autenticada por ``huella_base``: el lector puede re-hashearla con las listas
    de outputs que correspondan en CADA borde, sin volver a leer el disco para
    reconstruir el lado histórico. ``journal_entries.metadata`` es ``TEXT`` sin
    CHECK ni límite de longitud, así que la captura no requiere migración.
    """
    huella_base = huella_de_captura(captura, outputs_plugins=(), outputs_mods=())
    plugins = tuple(dict.fromkeys((*OUTPUTS_PLUGINS_POSTERIORES, *outputs_plugins)))
    mods = tuple(dict.fromkeys((*OUTPUTS_MODS_POSTERIORES, *outputs_mods)))
    return {
        "esquema": ESQUEMA_HUELLA_PERFIL,
        "huella_base": huella_base,
        "huella": huella_de_captura(captura, outputs_plugins=plugins, outputs_mods=mods),
        "outputs_plugins": list(plugins),
        "outputs_mods": list(mods),
        "captura": {
            nombre: None if datos is None else base64.b64encode(datos).decode("ascii")
            for nombre, datos in captura.items()
        },
    }


def _decodificar_evidencia(
    evidencia: object,
) -> tuple[dict[str, bytes | None], str, str, tuple[str, ...], tuple[str, ...]]:
    """Valida la forma de la evidencia; cualquier anomalía es ``ValueError`` → STALE."""
    if not isinstance(evidencia, Mapping) or set(evidencia) != _CLAVES_EVIDENCIA:
        raise ValueError("evidencia de frescura con forma inválida")
    if evidencia["esquema"] != ESQUEMA_HUELLA_PERFIL:
        raise ValueError(f"esquema de frescura desconocido: {evidencia['esquema']!r}")
    huella_base, huella = evidencia["huella_base"], evidencia["huella"]
    for valor in (huella_base, huella):
        if not isinstance(valor, str) or not re.fullmatch(r"[0-9a-f]{64}", valor):
            raise ValueError("huella de frescura inválida")
    plugins, mods, codificada = (
        evidencia["outputs_plugins"],
        evidencia["outputs_mods"],
        evidencia["captura"],
    )
    for lista in (plugins, mods):
        if not isinstance(lista, (list, tuple)) or not all(isinstance(n, str) for n in lista):
            raise ValueError("lista de outputs de frescura inválida")
    if not isinstance(codificada, Mapping) or set(codificada) != set(_NOMBRES_CAPTURA):
        raise ValueError("captura de frescura incompleta")
    captura: dict[str, bytes | None] = {}
    for nombre in _NOMBRES_CAPTURA:
        valor = codificada[nombre]
        if valor is None:
            captura[nombre] = None
        elif isinstance(valor, str):
            captura[nombre] = base64.b64decode(valor, validate=True)
        else:
            raise ValueError("entrada de captura de frescura inválida")
    return captura, huella_base, huella, tuple(plugins), tuple(mods)


def nombres_de_salida_synthesis(
    capturas: tuple[dict[str, bytes | None], ...], grupos_synthesis: Iterable[str]
) -> set[str]:
    """Nombres concretos de los grupos y splits en las capturas, sin releer el perfil.

    Los grupos llegan por parámetro explícito. Las salidas de DynDOLOD nunca se
    infieren por prefijo: los nombres de terceros cuentan como entradas (#1183, M1).
    """
    from sky_claw.local.tools.synthesis_runner import es_output_de_grupo

    grupos = tuple(dict.fromkeys(grupos_synthesis))
    nombres: set[str] = set()
    for captura in capturas:
        for archivo in ("plugins.txt", "loadorder.txt"):
            datos = captura.get(archivo)
            if not isinstance(datos, bytes):
                continue
            for nombre, _ in entradas_de_plugins(datos):
                if any(es_output_de_grupo(nombre, grupo) for grupo in grupos):
                    nombres.add(nombre)
    return nombres


def _nombres_de_salida_dinamicos(
    capturas: tuple[dict[str, bytes | None], ...], grupos_synthesis: Iterable[str]
) -> set[str]:
    """LOOT y WB315 reconocen la familia canónica aun sin settings de Synthesis."""
    return nombres_de_salida_synthesis(capturas, ("Synthesis", *grupos_synthesis))


def evaluar_frescura_de_informe(
    evidencia: object,
    *,
    perfil: pathlib.Path,
    grupos_synthesis: Iterable[str] = (),
    outputs_plugins_extra: Iterable[str] = (),
    outputs_mods_extra: Iterable[str] = (),
    tx_loot: int | None = None,
    mods_dir: object = None,
) -> StageReadinessState:
    """Compara la captura autenticada del informe contra el perfil VIVO.

    Fail-closed: sin evidencia ⇒ ``MISSING``; evidencia inválida, captura
    manipulada o perfil cambiado ⇒ ``STALE``. Sólo ``COMMITTED_FRESH`` libera.
    """
    if evidencia is None:
        return StageReadinessState.MISSING
    try:
        guardada, huella_base, huella, plugins, mods = _decodificar_evidencia(evidencia)
        # Autenticar la captura persistida con las DOS huellas commiteadas: la
        # base (sin exclusiones) y la de las listas ORIGINALES con las que se
        # construyó la evidencia. No se usa la lista EXTENDIDA acá: un split que
        # YA existía al sortear LOOT no estaba en ``plugins`` y por eso la huella
        # original lo incluye; exigirle que coincida con exclusiones dinámicas
        # producía un ``STALE`` permanente (review P0-C).
        if huella_de_captura(guardada, outputs_plugins=(), outputs_mods=()) != huella_base:
            logger.warning("Etapa 5 STALE: la captura del FlightReport no coincide con su huella base")
            return StageReadinessState.STALE
        if huella_de_captura(guardada, outputs_plugins=plugins, outputs_mods=mods) != huella:
            logger.warning("Etapa 5 STALE: la huella commiteada no coincide con las listas de outputs declaradas")
            return StageReadinessState.STALE
        actual = capturar_perfil(perfil)
        dinamicos = _nombres_de_salida_dinamicos((guardada, actual), grupos_synthesis)
        efectivos = tuple(sorted({*plugins, *outputs_plugins_extra, *dinamicos}))
        efectivos_mods = tuple(sorted({*mods, *outputs_mods_extra}))
        comparada = actual
        if perfil.parent.name == "profiles" and perfil.parent.parent.name == "MO2":
            # Nunca añadir el nombre del mod de WB315 a las exclusiones. Hace falta
            # demostrar el proveedor y la transformación inversa del mismo sort.
            from sky_claw.local.mo2.wb315_salida import comprobar_salida_de_loot

            comparada = comprobar_salida_de_loot(perfil, actual, tx_loot, huella_base, efectivos)
        comparada, guardada = capturas_sin_cache_propia(perfil, comparada, guardada, mods_dir=mods_dir)
        # Frescura SIMÉTRICA (mismo patrón que ``evaluar_etapa6``): se re-hashean
        # AMBOS lados con las mismas exclusiones. Los nombres dinámicos salen de
        # las dos capturas, así que un output preexistente o uno nuevo se excluye
        # parejo; un cambio real de load order/modlist sigue dando ``STALE``.
        if huella_de_captura(comparada, outputs_plugins=efectivos, outputs_mods=efectivos_mods) != huella_de_captura(
            guardada, outputs_plugins=efectivos, outputs_mods=efectivos_mods
        ):
            logger.warning("Etapa 5 STALE: el perfil vivo difiere de la captura autenticada del FlightReport")
            return StageReadinessState.STALE
        if capturar_perfil(perfil) != actual:
            logger.warning("Etapa 5 STALE: el perfil cambió mientras se evaluaba la frescura")
            return StageReadinessState.STALE
        return StageReadinessState.COMMITTED_FRESH
    except (OSError, binascii.Error) as exc:
        logger.warning("Etapa 5 STALE: no se pudo inspeccionar el perfil o la captura: %s", exc)
        return StageReadinessState.STALE
    except (ValueError, TypeError, RuntimeError) as exc:
        logger.warning("Etapa 5 STALE: error interno al evaluar frescura: %s", exc)
        return StageReadinessState.STALE


_RITUAL_LOOT = re.compile(r"loot-sort-([1-9][0-9]*)")


def _tx_id_del_ritual(ritual_id: object) -> int | None:
    """``loot-sort-<tx>`` ⇒ ``tx``; cualquier otra forma ⇒ ``None`` (nunca se inventa)."""
    if not isinstance(ritual_id, str):
        return None
    coincidencia = _RITUAL_LOOT.fullmatch(ritual_id)
    return int(coincidencia.group(1)) if coincidencia else None


@dataclass(frozen=True, slots=True)
class VeredictoEtapa5:
    """Veredicto de la capa compartida: estado tipado + correlación para logs."""

    estado: StageReadinessState
    detalle: str
    tx_id: int | None = None


def _grupos_de_synthesis_configurados(perfil: pathlib.Path) -> tuple[str, ...]:
    """Grupos del perfil de Synthesis para el perfil MO2 ``perfil`` (sin ``cwd``).

    Misma resolución que la etapa 9 (``descubrir_grupos_de_synthesis``). Sin settings o con
    settings inválidos no se agrega nada: sólo la familia ``Synthesis`` canónica queda
    excluida y cualquier otro plugin nuevo sigue siendo un cambio real (fail-closed).
    """
    from sky_claw.local.validators.etapas_previas_lods import descubrir_grupos_de_synthesis

    try:
        return descubrir_grupos_de_synthesis(profile_identifier=perfil.name, usar_cwd=False) or ()
    except Exception as exc:  # noqa: BLE001 — sin grupos verificables no se excluye nada
        logger.warning("Etapa 5: no se pudieron leer los grupos de Synthesis: %s", exc)
        return ()


async def _orden_confirmado(journal: object, agent_id: str, raiz: pathlib.Path) -> tuple[Any, Any]:
    """Una sola consulta de mismo manifiesto y último informe, también durante la transición."""
    from sky_claw.app.db.journal_contracts import evaluar_evidencia_loot_con_informe

    return await evaluar_evidencia_loot_con_informe(journal, agent_id=agent_id, raiz=raiz)


async def exigir_mismo_sort_wb315(journal: object, perfil: pathlib.Path, tx_loot: int, huella_base: str) -> None:
    """Sólo continuidad del journal entre la mutación y el recibo. No da frescura a consumidores."""
    from sky_claw.app.db.journal_contracts import EvidenciaLoot

    estado, informe = await _orden_confirmado(journal, "loot-sorting-service", perfil)
    metadata = getattr(informe, "metadata", None)
    if (
        estado is not EvidenciaLoot.VIGENTE
        or not isinstance(metadata, Mapping)
        or _tx_id_del_ritual(metadata.get("ritual_id")) != tx_loot
    ):
        raise ValueError("LOOT ya no identifica la operación aprobada.")
    guardada, base, huella, plugins, mods = _decodificar_evidencia(metadata.get("evidencia_frescura"))
    if (
        base != huella_base
        or huella_de_captura(guardada, outputs_plugins=()) != base
        or huella_de_captura(guardada, outputs_plugins=plugins, outputs_mods=mods) != huella
    ):
        raise ValueError("La evidencia original de LOOT no corresponde al perfil aprobado.")


async def evaluar_guard_etapa5(
    *,
    journal: object,
    agent_id: str,
    raiz: pathlib.Path,
    perfil: pathlib.Path,
    grupos_synthesis: Iterable[str] = (),
    outputs_plugins_extra: Iterable[str] = (),
    outputs_mods_extra: Iterable[str] = (),
    mods_dir: object = None,
) -> VeredictoEtapa5:
    """Regla ÚNICA de los guards 5→6 y 5→8 (y de la etapa 9).

    Exige la evidencia LOOT ``COMMITTED`` de la MISMA transacción que el último
    manifiesto del perfil (#1177) **y** la frescura vigente del perfil. Es la
    capa compartida que invocan las dos etapas del patrón doble (pre-lock de
    solo lectura y re-evaluación autoritativa bajo el lock).
    """
    from sky_claw.app.db.journal_contracts import EvidenciaLoot

    try:
        veredicto, informe = await _orden_confirmado(journal, agent_id, raiz)
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        logger.warning("Etapa 5 MISSING: no se pudo consultar el journal de LOOT: %s", exc)
        return VeredictoEtapa5(StageReadinessState.MISSING, f"no se pudo consultar el journal de LOOT ({exc})")
    if veredicto is not EvidenciaLoot.VIGENTE:
        detalles = {
            EvidenciaLoot.SIN_ACTIVIDAD: "Stage 5 (LOOT) no consta como completado en el journal",
            EvidenciaLoot.SIN_INFORME_COMMITEADO: (
                "Stage 5 (LOOT) no consta como completado Y commiteado: la última operación "
                "journalizada de LOOT no es el informe de vuelo de un sort exitoso"
            ),
            EvidenciaLoot.INFORME_DE_OTRA_TRANSACCION: (
                "Stage 5 (LOOT) no está estabilizado: el último informe commiteado no pertenece "
                "al sort LOOT más reciente del perfil"
            ),
        }
        return VeredictoEtapa5(StageReadinessState.MISSING, detalles[veredicto])
    metadata = getattr(informe, "metadata", None)
    # ``JournalEntry`` no expone ``transaction_id`` (CodeRabbit #1183): la identidad
    # de la TX sale del ``ritual_id`` canónico ``loot-sort-<tx>`` que la primitiva
    # de misma TX ya validó contra el manifiesto. Sin esa forma, ``None`` honesto.
    tx_id = _tx_id_del_ritual(metadata.get("ritual_id") if isinstance(metadata, Mapping) else None)
    # Los grupos del perfil de Synthesis configurado se descubren ACÁ, en la capa
    # compartida, y no en cada llamador: la exclusión de sus salidas sólo es
    # pareja si TODOS los guards (5→6 y 5→8) la aplican (CodeRabbit #1183). Sin
    # esto, un grupo propio (``Gameplay.esp``/``Gameplay_2.esp``) aparecido tras
    # LOOT dejaba el guard en STALE sin salida para el usuario.
    grupos = (*grupos_synthesis, *(await asyncio.to_thread(_grupos_de_synthesis_configurados, perfil)))
    estado = await asyncio.to_thread(
        evaluar_frescura_de_informe,
        metadata.get("evidencia_frescura") if isinstance(metadata, Mapping) else None,
        perfil=perfil,
        grupos_synthesis=grupos,
        outputs_plugins_extra=outputs_plugins_extra,
        outputs_mods_extra=outputs_mods_extra,
        tx_loot=tx_id,
        mods_dir=mods_dir,
    )
    if estado is StageReadinessState.COMMITTED_FRESH:
        detalle = "el sort de LOOT está commiteado y el perfil activo sigue fresco"
    elif estado is StageReadinessState.MISSING:
        detalle = "el FlightReport commiteado no porta la huella de frescura del perfil activo"
    else:
        detalle = "el perfil activo ya no coincide con la huella commiteada por LOOT"
    return VeredictoEtapa5(
        estado=estado,
        detalle=detalle,
        tx_id=tx_id,
    )
