"""Servicio de auditoría nativa de plugins con el xEdit Bridge (ADR 0018).

Lo consumen las dos superficies: el agente LLM (``auditar_plugin_nativo`` /
``admitir_plugin_nativo`` en ``AsyncToolRegistry``) y la GUI (estrategias homónimas en
``tool_dispatcher``). La aprobación humana de la admisión vive en cada superficie, no acá.

Contrato de resultado (``success``/``message``, ver ``tool_result.py``):

* ``success`` = la auditoría es CONFIABLE: chequeo nativo completo, integridad prospectiva PASS y
  respuesta sin recortar. Un plugin con errores auditado por completo es ``success=True``.
* ``aprobado`` = la regla de aprobación del bridge: confiable **y** ``clean``. Es el único campo
  que permite tratar un plugin como sin errores; ``success`` por sí solo nunca alcanza.
* Todo texto que sale de un plugin (nombres de registro, rutas, descripciones) se sanea con
  ``sanitize_for_prompt`` y se acota antes de llegar a un prompt.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any, Protocol, TypeGuard

from sky_claw.app.core.bootstrap_lock import BootstrapLockError, async_bootstrap_lock
from sky_claw.app.security.sanitize import sanitize_for_prompt
from sky_claw.local.tools.xedit_bridge_catalogo import CATALOGO, CON_APROBACION, VISTAS_PREVIAS
from sky_claw.local.tools.xedit_bridge_client import (
    MARGEN_TIMEOUT_S,
    BridgeError,
    InstalacionBridge,
    ReciboAdmisionIlegibleError,
    RespuestaAuditoria,
    admitir_plugin,
    admitir_snapshot,
    auditar_plugin,
    llamar_mcp,
    nombre_visible,
    validar_plugin,
)

logger = logging.getLogger("SkyClaw.XEditBridge")

TIMEOUT_POR_DEFECTO = 60
LIMITE_HALLAZGOS = 50
_LARGO_TEXTO = 300
_LARGO_NOMBRE = 255
_LARGO_RUTA_LOG = 500
_CAMPOS_HALLAZGO = ("signature", "formid", "record_name", "path", "description")
_PATRON_IDENTIFICADOR = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SALTOS_RE = re.compile(r"[\r\n\t\u0085\u2028\u2029]+")


class _Rutas(Protocol):
    def get_xedit_bridge_root(self) -> Path | None: ...
    def get_mo2_instance_ini_dir(self) -> Path | None: ...
    def get_active_profile(self) -> str: ...


def _texto(valor: Any, largo: int = _LARGO_TEXTO) -> str:
    return sanitize_for_prompt(str(valor), max_length=largo)


def texto_una_linea(valor: Any, largo: int = _LARGO_TEXTO) -> str:
    """Sanea ``valor`` con ``sanitize_for_prompt`` y lo aplana a una sola línea sin controles."""
    en_linea = _SALTOS_RE.sub(" ", _texto(valor, largo))
    return "".join(c for c in en_linea if unicodedata.category(c) != "Cc").strip()


_texto_una_linea = texto_una_linea


def _lista(valor: Any) -> list[Any]:
    """Un campo de lista del bridge; cualquier otro tipo cuenta como vacío (nunca se itera un str)."""
    return valor if isinstance(valor, list) else []


def _lista_textos(valor: Any, largo: int = _LARGO_NOMBRE) -> list[str]:
    """Extrae solo elementos ``str`` de una lista del bridge y los sanea en una línea."""
    return [_texto_una_linea(n, largo) for n in _lista(valor) if isinstance(n, str)]


def _es_entero_no_negativo(valor: Any) -> TypeGuard[int]:
    """Entero estricto >= 0 (rechaza ``bool``, ``float``, strings y negativos)."""
    return isinstance(valor, int) and not isinstance(valor, bool) and valor >= 0


def _validar_identificador(valor: Any) -> str | None:
    """Valida ``run_id`` / ``admission_id`` externos sin saltos, espacios ni traversal."""
    if not isinstance(valor, str) or ".." in valor:
        return None
    return valor if _PATRON_IDENTIFICADOR.fullmatch(valor) else None


def _tiene_controles_o_formato(valor: str) -> bool:
    return any(unicodedata.category(c) in {"Cc", "Cf", "Zl", "Zp"} for c in valor)


def _es_traversal(ruta: str) -> bool:
    partes = [*ruta.replace("\\", "/").split("/"), *PureWindowsPath(ruta).parts]
    return any(parte == ".." or parte.lstrip(":") == ".." for parte in partes)


def _validar_ruta_log(valor: Any) -> str | None:
    """Valida y sanea ``log_path`` para impedir saltos de rol, controles e intentos de traversal."""
    if not isinstance(valor, str):
        return None
    if not valor.strip() or _tiene_controles_o_formato(valor) or _es_traversal(valor):
        return None
    saneado = _texto_una_linea(valor, _LARGO_RUTA_LOG)
    if not saneado or _tiene_controles_o_formato(saneado) or _es_traversal(saneado):
        return None
    return saneado


def _validar_hallazgos(crudo: Any) -> tuple[list[dict[str, str]], str | None]:
    if not isinstance(crudo, list):
        return [], "findings debe ser una lista"
    normalizados: list[dict[str, str]] = []
    for item in crudo:
        if not isinstance(item, dict):
            return [], "findings contiene elementos que no son objetos"
        limpio: dict[str, str] = {}
        for campo in _CAMPOS_HALLAZGO:
            val = item.get(campo)
            if val is None:
                continue
            if not isinstance(val, str):
                return [], f"findings.{campo} debe ser texto"
            limpio[campo] = _texto_una_linea(val)
        if len(normalizados) < LIMITE_HALLAZGOS:
            normalizados.append(limpio)
    return normalizados, None


def _validar_fallas(crudo: Any) -> tuple[list[str], str | None]:
    if not isinstance(crudo, list):
        return [], "execution_failures debe ser una lista"
    fallas: list[str] = []
    for item in crudo:
        if not isinstance(item, str):
            return [], "execution_failures contiene elementos no textuales"
        if len(fallas) < 10:
            fallas.append(_texto_una_linea(item))
    return fallas, None


@dataclass(frozen=True)
class ContextoAdmision:
    """De DÓNDE se copia una admisión: la instancia MO2 (carpeta de su INI) y el perfil.

    Es lo que el operador aprueba. Se captura al pedir la aprobación y se pasa a :meth:`XEditBridgeService.admitir`,
    que lo compara con el contexto vigente al copiar: si cambió durante la espera, no se copia nada.
    """

    ini_dir: Path | None
    perfil: str

    def resumen(self) -> str:
        """Texto para el operador: el perfil y la instancia exactos de los que se copiaría."""
        instancia = f"«{self.ini_dir.name}» ({self.ini_dir})" if self.ini_dir is not None else "sin instancia MO2"
        return f"perfil «{self.perfil}» de la instancia MO2 {instancia}"


@dataclass(frozen=True)
class EstadoBridge:
    """Captura vigente y permisos locales. Se compara entero: cualquier cambio invalida la aprobación."""

    snapshot: str
    salida: str | None
    crear: bool
    recapturar: bool
    podar: bool
    aprobacion_en_consola: bool


@dataclass(frozen=True)
class VistaPrevia:
    """Huellas del ESP ya verificado. Es lo que aprueba el operador y lo único que se publica."""

    preview_id: str
    snapshot: str
    nombre: str
    destino: str
    artefacto: str
    anterior: str | None
    token: str

    def pedido(self) -> dict[str, Any]:
        return {
            "preview_id": self.preview_id,
            "snapshot_id": self.snapshot,
            "artifact_sha256": self.artefacto,
            "expected_target_sha256": self.anterior,
            "review_token": self.token,
            # Una clave por vista: repetir tras un corte devuelve la misma publicación, no hace otra.
            "idempotency_key": f"sky-claw-{self.preview_id}",
        }


@dataclass(frozen=True)
class PermisoBridge:
    """Vincula la acción, el plan y su destino al pedido que vio el operador."""

    nombre: str
    plan: str
    instalacion: InstalacionBridge
    contexto: ContextoAdmision | None
    detalle: str
    estado: EstadoBridge | None = None
    vista: VistaPrevia | None = None


def _externo(valor: Any, nivel: int = 0) -> Any:
    """Conservar la estructura sin inyectar texto de plugins en el prompt."""
    if nivel > 32:
        raise BridgeError("respuesta demasiado anidada")
    if isinstance(valor, dict):
        return {_texto(k, 1024): _externo(v, nivel + 1) for k, v in valor.items()}
    if isinstance(valor, list):
        return [_externo(v, nivel + 1) for v in valor]
    return _texto(valor, 8192) if isinstance(valor, str) else valor


def _datos(respuesta: RespuestaAuditoria) -> dict[str, Any]:
    p = respuesta.payload
    datos = p.get("untrusted_data")
    if p.get("ok") is not True or not isinstance(datos, dict) or not datos or datos.get("ok", True) is not True:
        problemas = p.get("errors") or (datos.get("errors") if isinstance(datos, dict) else None)
        raise BridgeError(texto_una_linea(problemas or "el bridge no entregó datos válidos"))
    if p.get("mcp_response_truncated", False) is not False or datos.get("mcp_response_truncated", False) is not False:
        raise BridgeError("respuesta MCP recortada: reducí el alcance y revisá el informe antes de repetir")
    return datos


def _snapshot(valor: Any) -> str:
    if not isinstance(valor, str) or not re.fullmatch("[0-9a-f]{16}", valor):
        raise BridgeError("el bridge no confirmó un snapshot válido")
    return valor


def _huella(valor: Any) -> str:
    if not isinstance(valor, str) or not re.fullmatch("[0-9a-f]{64}", valor):
        raise BridgeError("el bridge no entregó una huella SHA-256 válida")
    return valor


def _validar_vista(datos: dict[str, Any], args: dict[str, Any]) -> None:
    """La vista acredita las cuatro etapas del motor y, si hubo un pedido, corresponde a él."""
    etapas = datos.get("stages")
    registros = datos.get("records")
    if (
        datos.get("ok") is not True
        or datos.get("preview") is not True
        or datos.get("review_complete") is not True
        or datos.get("errors") != []
        or not isinstance(datos.get("name"), str)
        or datos["name"] != args.get("name", datos["name"])
        or not isinstance(registros, list)
        or not registros
        or ("records" in args and len(registros) != len(args["records"]))
        or not isinstance(etapas, dict)
        or any(
            not isinstance(etapas.get(k), dict) or etapas[k].get("ok") is not True
            for k in ("inputs", "create", "verify", "native_check")
        )
    ):
        raise BridgeError("el informe del parche no acredita todas las etapas")
    if _snapshot(datos.get("snapshot_id")) != args.get("snapshot_id", datos["snapshot_id"]):
        raise BridgeError("la vista previa se hizo sobre otra captura")


def _vista_publicable(datos: dict[str, Any], estado: EstadoBridge) -> VistaPrevia:
    if datos.get("publishable") is not True:
        raise BridgeError(
            "la vista previa es solo un ensayo: "
            + texto_una_linea(datos.get("publication_note") or "repetila con permiso y la última captura")
        )
    if datos["snapshot_id"] != estado.snapshot or estado.salida is None:
        raise BridgeError("la vista previa no corresponde a la última captura, repetila")
    # Primero el nombre: con una ruta adentro, comparar el destino no alcanzaría.
    nombre = validar_plugin(datos["name"])
    destino = str(Path(estado.salida) / nombre)
    if datos.get("target") != destino:
        raise BridgeError("la vista previa apunta a otra carpeta de publicación")
    anterior = datos.get("expected_target_sha256")
    return VistaPrevia(
        preview_id=_snapshot(datos.get("preview_id")),
        snapshot=estado.snapshot,
        nombre=nombre,
        destino=destino,
        artefacto=_huella(datos.get("artifact_sha256")),
        anterior=None if anterior is None else _huella(anterior),
        token=_huella(datos.get("review_token")),
    )


def _comprobar_esp(datos: dict[str, Any], vista: VistaPrevia) -> None:
    """El archivo publicado es, byte a byte, el que se verificó y aprobó."""
    destino = Path(vista.destino)
    parche = datos.get("patch")
    if (
        datos.get("preview_id") != vista.preview_id
        or datos.get("snapshot_id") != vista.snapshot
        or not isinstance(parche, dict)
        or parche.get("path") != vista.destino
        or parche.get("sha256") != vista.artefacto
        or type(parche.get("bytes")) is not int
        or parche["bytes"] <= 0
        or destino.is_symlink()
        or not destino.is_file()
        or destino.stat().st_size != parche["bytes"]
    ):
        raise BridgeError("no se pudo verificar el ESP publicado, revisá la salida antes de reintentar")
    with destino.open("rb") as archivo:
        if hashlib.file_digest(archivo, "sha256").hexdigest() != vista.artefacto:
            raise BridgeError("la huella del ESP no coincide con la vista aprobada")


def _plan(args: dict[str, Any]) -> str:
    return json.dumps(args, sort_keys=True, allow_nan=False, ensure_ascii=False, separators=(",", ":"))


async def _estado(inst: InstalacionBridge) -> EstadoBridge:
    datos = _datos(await llamar_mcp(inst, "xedit_status", {}, plazo=30))
    permisos, escritura = datos.get("permissions"), datos.get("ai_writing")
    if (
        not isinstance(permisos, dict)
        or not isinstance(escritura, dict)
        or any(type(permisos.get(k)) is not bool for k in ("create", "refresh", "prune", "approval_required"))
        or escritura.get("enabled") is not permisos["create"]
    ):
        raise BridgeError("el bridge no informó sus permisos")
    salida = escritura.get("output")
    if permisos["create"]:
        if not isinstance(salida, str) or not Path(salida).is_absolute() or _es_traversal(salida):
            raise BridgeError("carpeta de publicación inválida")
    else:
        salida = None
    return EstadoBridge(
        snapshot=_snapshot(datos.get("last_snapshot")),
        salida=salida,
        crear=permisos["create"] is True,
        recapturar=permisos["refresh"] is True,
        podar=permisos["prune"] is True,
        aprobacion_en_consola=permisos["approval_required"] is True,
    )


#: Publicar y recapturar no abren SSEEdit, pero vuelven a leer y verificar todos los plugins de la captura.
PLAZO_SIN_MOTOR_S = 1800.0


def _plazo(args: dict[str, Any], *, parche: bool = False) -> float:
    # El parche abre tres sesiones independientes: creación, reapertura y Check for Errors.
    return float((args.get("timeout", 300) + MARGEN_TIMEOUT_S) * (3 if parche else 1))


def _recibo_ilegible() -> dict[str, Any]:
    return {
        "success": False,
        "message": "El recibo no es UTF-8 válido. La copia pudo haberse realizado. Antes de auditar, verificá el laboratorio.",
        "admission_id": None,
        "estado_admision": "ambigua",
    }


class XEditBridgeService:
    """Auditoría nativa (lectura) y admisión (copia al laboratorio del bridge) de un plugin."""

    def __init__(self, path_resolver: _Rutas) -> None:
        self._rutas = path_resolver

    def perfil_activo(self) -> str:
        """Perfil de MO2 del que se resolvería una admisión (para el pedido de aprobación)."""
        return self._rutas.get_active_profile()

    def _instalacion(self) -> InstalacionBridge:
        raiz = self._rutas.get_xedit_bridge_root()
        if raiz is None:
            raise BridgeError(
                "xEdit Bridge no configurado: definí XEDIT_BRIDGE_ROOT con la carpeta de la instalación "
                "que contiene config.json y codex-mcp.example.toml"
            )
        return InstalacionBridge.desde_raiz(raiz)

    async def preparar_operacion(self, nombre: str, args: dict[str, Any]) -> PermisoBridge:
        """Preparar el pedido sin publicar ni cambiar el inventario de copias."""
        inst = self._instalacion()
        contexto = None
        estado = None
        vista = None
        plan = _plan(args)
        if nombre == "xedit_admit_snapshot":
            contexto = self.contexto_de_admision()
            if contexto.ini_dir is None:
                raise BridgeError("falta el ModOrganizer.ini del perfil activo")
            _datos(await llamar_mcp(inst, "xedit_status", {}, plazo=30))
            detalle = (
                f"Copiar el orden completo del {nombre_visible(contexto.resumen())} al laboratorio "
                f"{nombre_visible(str(inst.raiz))}. Idioma: {args.get('language', 'del juego')}."
            )
        elif nombre in {"xedit_refresh", "xedit_patch_create", "xedit_patch_commit"}:
            estado = await _estado(inst)
            if nombre == "xedit_refresh":
                if not estado.recapturar:
                    raise BridgeError(
                        "recaptura desactivada: solo el operador puede habilitar enable-refresh localmente"
                    )
                snapshot = estado.snapshot
                inventario = _datos(await llamar_mcp(inst, "xedit_snapshot", {"snapshot_id": snapshot}, plazo=360))
                origen = inventario.get("snapshot")
                if (
                    not isinstance(origen, dict)
                    or origen.get("snapshot_id") != snapshot
                    or origen.get("source") not in ("mo2", "data")
                    or not isinstance(origen.get("instance"), str)
                ):
                    raise BridgeError("no se pudo determinar el origen de la captura")
                if origen["source"] == "mo2":
                    contexto = self.contexto_de_admision()
                    if contexto.ini_dir != Path(origen["instance"]) or contexto.perfil != origen.get("profile"):
                        raise BridgeError("la última captura corresponde a otro perfil, usá xedit_admit_snapshot")
                desde = contexto.resumen() if contexto else origen["instance"]
                detalle = (
                    f"Actualizar la captura {snapshot} desde {nombre_visible(desde)} en {nombre_visible(str(inst.raiz))}. "
                    + (
                        "El bridge conserva las dos últimas capturas y ELIMINA las más antiguas."
                        if estado.podar
                        else "Se conservan todas las capturas anteriores."
                    )
                )
            else:
                if not estado.crear:
                    raise BridgeError("escritura desactivada: solo el operador puede habilitar enable-ai localmente")
                if nombre == "xedit_patch_create":
                    if estado.aprobacion_en_consola:
                        raise BridgeError(
                            "esta instalación exige aprobar en la consola: usá xedit_patch_preview, "
                            "approve-preview en la terminal y después xedit_patch_commit"
                        )
                    respuesta = await llamar_mcp(inst, "xedit_patch_preview", args, plazo=_plazo(args, parche=True))
                    informe = _datos(respuesta)
                    _validar_vista(informe, args)
                else:
                    informe = await self._informe_de_vista(inst, args["preview_id"])
                    _validar_vista(informe, {})
                vista = _vista_publicable(informe, estado)
                if not isinstance(informe.get("report_path"), str):
                    raise BridgeError("la vista previa no trae su informe")
                accion = "REEMPLAZAR" if vista.anterior else "Crear sin sobrescribir"
                detalle = (
                    f"{accion} {nombre_visible(vista.destino)} desde {vista.snapshot}. "
                    f"Registros: {len(informe['records'])}. Avisos: {len(informe.get('warnings') or [])}. "
                    f"Revisá antes de aprobar: {nombre_visible(informe['report_path'])}. "
                    f"SHA-256 del ESP verificado: {vista.artefacto}. No se activa en MO2."
                )
        else:
            raise BridgeError("operación no autorizable")
        return PermisoBridge(nombre, plan, inst, contexto, detalle, estado, vista)

    @staticmethod
    async def _informe_de_vista(inst: InstalacionBridge, preview_id: str) -> dict[str, Any]:
        """El informe completo de una vista ya hecha, con el ``review_token`` de su última página."""
        respuesta = await llamar_mcp(inst, "xedit_patch_details", {"preview_id": preview_id}, plazo=120)
        informe = _datos(respuesta)
        if informe.get("preview_id") != preview_id:
            raise BridgeError("el bridge entregó otra vista previa")
        return informe

    async def operar(self, nombre: str, args: dict[str, Any], permiso: PermisoBridge | None = None) -> dict[str, Any]:
        """Punto común de ejecución. Las escrituras exigen un contexto de aprobación vigente."""
        try:
            if nombre not in CATALOGO or nombre == "xedit_job":
                raise BridgeError("operación fuera del catálogo")
            inst = self._instalacion()
            if nombre in CON_APROBACION:
                async with async_bootstrap_lock(inst.config, timeout=5):
                    if (
                        permiso is None
                        or permiso.nombre != nombre
                        or permiso.instalacion != inst
                        or permiso.plan != _plan(args)
                        or (permiso.contexto is not None and permiso.contexto != self.contexto_de_admision())
                    ):
                        raise BridgeError("falta aprobación o cambió el contexto de xEdit Bridge")
                    if nombre == "xedit_admit_snapshot":
                        ctx = permiso.contexto
                        if ctx is None or ctx.ini_dir is None:
                            raise BridgeError("falta contexto de MO2")
                        datos = await admitir_snapshot(inst, ctx.ini_dir, ctx.perfil, args.get("language"))
                        if datos.get("ok") is not True:
                            raise BridgeError(str(datos.get("error") or "no se pudo copiar el perfil"))
                    else:
                        if permiso.estado is None or permiso.estado != await _estado(inst):
                            raise BridgeError("cambió la captura, el destino o los permisos después de prepararlo")
                        if nombre == "xedit_refresh":
                            datos = _datos(await llamar_mcp(inst, nombre, args, plazo=PLAZO_SIN_MOTOR_S))
                        elif permiso.vista is None:
                            raise BridgeError("falta la vista previa aprobada")
                        else:
                            # Las dos herramientas de Sky-Claw publican por la misma del bridge: los bytes de la
                            # vista aprobada, nunca un plan.
                            datos = _datos(
                                await llamar_mcp(
                                    inst, "xedit_patch_commit", permiso.vista.pedido(), plazo=PLAZO_SIN_MOTOR_S
                                )
                            )
                    if permiso.vista is not None:
                        await asyncio.to_thread(_comprobar_esp, datos, permiso.vista)
                    else:
                        _snapshot(datos.get("snapshot_id"))
                        if (
                            type(datos.get("count")) is not int
                            or datos["count"] < 1
                            or not isinstance(datos.get("load_order"), list)
                            or len(datos["load_order"]) != datos["count"]
                        ):
                            raise BridgeError("la captura no acredita el inventario completo")
            else:
                previo = nombre in VISTAS_PREVIAS
                respuesta = await llamar_mcp(inst, nombre, args, plazo=_plazo(args, parche=previo))
                if nombre == "xedit_check":
                    crudo = respuesta.payload.get("untrusted_data")
                    scope = crudo.get("scope") if isinstance(crudo, dict) else None
                    objetivo = scope.get("target") if isinstance(scope, dict) else None
                    if objetivo and args.get("plugin") and str(objetivo).casefold() != args["plugin"].casefold():
                        raise BridgeError("el bridge auditó otro plugin")
                    veredicto = self._veredicto(str(objetivo or args.get("plugin") or ""), respuesta)
                    if veredicto["success"]:
                        # La vista canónica resume 50 hallazgos. Las páginas permiten consultar
                        # además el detalle completo solicitado (max_errors llega hasta 500).
                        veredicto["untrusted_data"] = _externo(crudo)
                    return veredicto
                datos = _datos(respuesta)
                if previo:
                    _validar_vista(datos, args)
            return {"success": True, "message": "", "untrusted_data": _externo(datos)}
        except ReciboAdmisionIlegibleError:
            return _recibo_ilegible()
        except (BootstrapLockError, BridgeError, ValueError, OSError, RecursionError) as exc:
            return {
                "success": False,
                "message": texto_una_linea(exc),
                **({"aprobado": False} if nombre == "xedit_check" else {}),
            }

    async def auditar(
        self, plugin: str, timeout: int | None = None, *, margen_s: float = MARGEN_TIMEOUT_S
    ) -> dict[str, Any]:
        """Chequeo nativo de SSEEdit sobre la copia admitida de ``plugin``.

        ``margen_s`` se suma al timeout del motor para el plazo total del proceso; una superficie con su
        propio plazo (el round del router del agente) pasa uno menor para vencer antes que él.
        """
        base: dict[str, Any] = {"plugin": _texto_una_linea(plugin, _LARGO_NOMBRE), "aprobado": False}
        try:
            validar_plugin(plugin)
            respuesta = await auditar_plugin(
                # ``is None``, no ``or``: un 0 explícito tiene que llegar a la validación de rango y rechazarse.
                self._instalacion(),
                plugin,
                timeout=TIMEOUT_POR_DEFECTO if timeout is None else timeout,
                margen_s=margen_s,
            )
        except (BridgeError, ValueError) as exc:
            logger.warning("Auditoría nativa sin veredicto para %r: %s", plugin, exc)
            return {**base, "success": False, "message": _texto_una_linea(exc)}
        return self._veredicto(plugin, respuesta)

    def _veredicto(self, plugin: str, respuesta: RespuestaAuditoria) -> dict[str, Any]:
        payload = respuesta.payload
        crudo = payload.get("untrusted_data")
        if crudo is not None and not isinstance(crudo, dict):
            return {
                "plugin": _texto_una_linea(plugin, _LARGO_NOMBRE),
                "success": False,
                "message": "respuesta del bridge con esquema inválido: untrusted_data no es un objeto",
                "aprobado": False,
                "no_admitido": False,
            }
        datos: dict[str, Any] = crudo if isinstance(crudo, dict) else {}
        # Si no llegó a auditar, la 1.x no manda datos y la 2.x manda solo estos dos negativos.
        sin_auditar = (
            payload.get("ok") is False
            and bool(_lista(payload.get("errors")))
            and set(datos) <= {"clean", "check_complete"}
            and all(valor is False for valor in datos.values())
        )
        if not datos or sin_auditar:
            # El bridge real informa las fallas en ``errors`` (lista); ``error`` se acepta por robustez.
            errores = [str(e) for e in _lista(payload.get("errors"))] or [str(payload.get("error") or "")]
            error = "; ".join(e for e in errores if e) or "el bridge no devolvió datos de auditoría"
            no_admitido = "not admitted" in error
            mensaje = (
                f"{plugin} no está admitido en el xEdit Bridge: usá admitir_plugin_nativo (requiere aprobación)"
                if no_admitido
                else f"el xEdit Bridge no auditó {plugin}: {error}"
            )
            return {
                "plugin": _texto_una_linea(plugin, _LARGO_NOMBRE),
                "success": False,
                "message": _texto_una_linea(mensaje),
                "aprobado": False,
                "no_admitido": no_admitido,
            }

        errores_esquema: list[str] = []
        ok_crudo = payload.get("ok")
        if not isinstance(ok_crudo, bool):
            errores_esquema.append("ok debe ser booleano")

        check_complete_crudo = datos.get("check_complete")
        if not isinstance(check_complete_crudo, bool):
            errores_esquema.append("check_complete debe ser booleano")
        completo = check_complete_crudo is True

        clean_crudo = datos.get("clean")
        if not isinstance(clean_crudo, bool):
            errores_esquema.append("clean debe ser booleano")
        limpio = clean_crudo is True

        truncated_crudo = datos.get("truncated")
        if not isinstance(truncated_crudo, bool):
            errores_esquema.append("truncated debe ser booleano")
        mcp_recortado = datos.get("mcp_response_truncated")
        if mcp_recortado is not None and not isinstance(mcp_recortado, bool):
            errores_esquema.append("mcp_response_truncated debe ser booleano")
        recortado = (
            (truncated_crudo is True)
            or (mcp_recortado is True)
            or payload.get("mcp_response_truncated", False) is not False
        )

        integridad_cruda = datos.get("prospective_integrity")
        integridad_saneada: str | None
        if (
            not isinstance(integridad_cruda, str)
            or not integridad_cruda.strip()
            or _tiene_controles_o_formato(integridad_cruda)
        ):
            errores_esquema.append("prospective_integrity inválido o ausente")
            integridad_saneada = None
        else:
            integridad_saneada = _texto_una_linea(integridad_cruda, 40)

        contador_crudo = datos.get("native_counter_records")
        errores_nativos: int | None = contador_crudo if _es_entero_no_negativo(contador_crudo) else None
        if errores_nativos is None:
            errores_esquema.append("native_counter_records debe ser entero >= 0")

        procesados_crudo = datos.get("native_processed_records")
        registros_procesados: int | None = procesados_crudo if _es_entero_no_negativo(procesados_crudo) else None
        if registros_procesados is None:
            errores_esquema.append("native_processed_records debe ser entero >= 0")

        avisos: int | None
        if "check_warning_count" in datos:
            avisos_crudo = datos.get("check_warning_count")
            avisos = avisos_crudo if _es_entero_no_negativo(avisos_crudo) else None
            if avisos is None:
                errores_esquema.append("check_warning_count debe ser entero >= 0")
        else:
            avisos = 0

        hallazgos_crudo_raw = datos.get("findings")
        hallazgos, err_hallazgos = _validar_hallazgos(hallazgos_crudo_raw)
        if err_hallazgos is not None:
            errores_esquema.append(err_hallazgos)

        fallas_crudo_raw = datos.get("execution_failures")
        fallas, err_fallas = _validar_fallas(fallas_crudo_raw)
        if err_fallas is not None:
            errores_esquema.append(err_fallas)

        run_id = _validar_identificador(datos.get("run_id"))
        if run_id is None:
            errores_esquema.append("run_id inválido o ausente")

        log_path = _validar_ruta_log(datos.get("log_path"))
        if log_path is None:
            errores_esquema.append("log_path inválido o ausente")

        # Coherencia entre campos del propio bridge: nunca derivar aprobación de datos contradictorios.
        incoherencias = []
        if limpio and errores_nativos is not None and errores_nativos > 0:
            incoherencias.append(f"clean=true con {errores_nativos} errores nativos")
        if limpio and isinstance(hallazgos_crudo_raw, list) and hallazgos_crudo_raw:
            incoherencias.append(f"clean=true con {len(hallazgos_crudo_raw)} hallazgos")
        if limpio and isinstance(fallas_crudo_raw, list) and fallas_crudo_raw:
            incoherencias.append("clean=true con fallas de ejecución")
        if limpio and completo and integridad_cruda == "PASS" and not recortado and ok_crudo is False:
            incoherencias.append("ok=false con clean=true")

        tiene_fallas_ejecucion = isinstance(fallas_crudo_raw, list) and len(fallas_crudo_raw) > 0
        confiable = (
            ok_crudo is True
            and completo
            and integridad_cruda == "PASS"
            and not recortado
            and not tiene_fallas_ejecucion
            and not incoherencias
            and not errores_esquema
        )

        # De la causa más específica a la más general: incoherencias -> esquema -> recorte -> integridad -> incompleto.
        if confiable:
            mensaje = ""
        elif incoherencias:
            mensaje = "resultado incoherente del bridge, no se aprueba: " + "; ".join(incoherencias)
        elif errores_esquema:
            mensaje = "respuesta del bridge con esquema inválido: " + "; ".join(errores_esquema[:5])
        elif recortado:
            mensaje = "respuesta del bridge recortada: revisar el log crudo en log_path"
        elif integridad_cruda != "PASS":
            mensaje = f"auditoría nativa sin integridad prospectiva PASS (integridad={integridad_saneada})"
        else:
            razones_incompleto = list(fallas)
            if ok_crudo is False and not razones_incompleto:
                razones_incompleto.append("el bridge informó ok=false")
            mensaje = "auditoría nativa incompleta: " + (
                "; ".join(razones_incompleto) or "el chequeo no terminó de forma verificable"
            )

        aprobado = (ok_crudo is True) and confiable and limpio
        return {
            "plugin": _texto_una_linea(plugin, _LARGO_NOMBRE),
            "success": confiable,
            "message": _texto_una_linea(mensaje) if mensaje else "",
            "aprobado": aprobado,
            "clean": limpio,
            "check_complete": completo,
            "errores_nativos": errores_nativos,
            "registros_procesados": registros_procesados,
            "avisos": avisos,
            "hallazgos": hallazgos,
            "hallazgos_omitidos": (
                max(0, len(hallazgos_crudo_raw) - LIMITE_HALLAZGOS)
                if err_hallazgos is None and isinstance(hallazgos_crudo_raw, list)
                else 0
            ),
            "fallas": fallas,
            "integridad": integridad_saneada,
            "recortado": recortado,
            "bridge_version": _texto_una_linea(respuesta.version, 40),
            "run_id": run_id,
            "log_path": log_path,
            "no_admitido": False,
        }

    def contexto_de_admision(self) -> ContextoAdmision:
        """El contexto del que se copiaría hoy: instancia MO2 (carpeta del INI) y perfil activo."""
        return ContextoAdmision(self._rutas.get_mo2_instance_ini_dir(), self._rutas.get_active_profile())

    async def admitir(
        self,
        plugin: str,
        *,
        contexto: ContextoAdmision | None = None,
        requerir_contexto: bool = False,
    ) -> dict[str, Any]:
        """Copia ``plugin`` y sus masters del MO2 de Sky-Claw al laboratorio del bridge (MO2 no se toca).

        Solo debe llamarse después de una aprobación humana: la impone cada superficie. ``contexto`` es el que
        se mostró al operador al pedirla: si el vigente es otro, no se copia nada (la aprobación era para ese).

        Las DOS superficies productivas pasan ``requerir_contexto=True`` explícitamente. El default sigue
        siendo ``False`` porque este método también es la primitiva de bajo nivel que usan los tests con el
        bridge falso y el smoke real opt-in (sin operador en el loop, por diseño): cambiarlo rompería ese
        contrato legítimo. ``requerir_contexto`` NO reemplaza la aprobación HITL: es defensa en profundidad
        para que una ruta productiva no pueda copiar sin el contexto que el operador aprobó.
        """
        base: dict[str, Any] = {"plugin": _texto_una_linea(plugin, _LARGO_NOMBRE)}
        if requerir_contexto and contexto is None:
            logger.warning("Admisión de %r rechazada: falta el contexto de autorización obligatorio", plugin)
            return {
                **base,
                "success": False,
                "message": "admisión rechazada: falta el contexto de autorización de MO2 aprobado",
            }
        # El bridge re-deriva la instancia (base, mods, perfiles, juego) de su ModOrganizer.ini: se le
        # pasa la carpeta del MISMO INI que usa Sky-Claw, no la instalación (que en MO2 2.4+ no tiene INI)
        # ni la raíz de datos (que puede guardar una copia vieja).
        vigente = self.contexto_de_admision()
        if contexto is not None and contexto != vigente:
            logger.warning("Admisión de %r cancelada: el contexto cambió (%s -> %s)", plugin, contexto, vigente)
            return {
                **base,
                "success": False,
                "message": _texto_una_linea(
                    f"el contexto de MO2 cambió durante la espera de la aprobación (se aprobó {contexto.resumen()}; "
                    f"ahora es {vigente.resumen()}): no se copió nada, volvé a pedir la admisión",
                    largo=500,
                ),
            }
        mo2 = vigente.ini_dir
        if mo2 is None:
            return {
                **base,
                "success": False,
                "message": "MO2 no configurado: no se encontró el ModOrganizer.ini de la instancia activa",
            }
        try:
            datos = await admitir_plugin(self._instalacion(), mo2, vigente.perfil, plugin)
        except ReciboAdmisionIlegibleError:
            return {**base, **_recibo_ilegible()}
        except (BridgeError, ValueError) as exc:
            logger.warning("Admisión de %r no realizada: %s", plugin, exc)
            return {**base, "success": False, "message": _texto_una_linea(exc)}
        if datos.get("ok") is not True:
            return {
                **base,
                "success": False,
                "message": _texto_una_linea(datos.get("error") or "el bridge rechazó la admisión"),
            }
        admission_id = _validar_identificador(datos.get("admission_id"))
        clausura = _lista_textos(datos.get("closure"))
        copiados = _lista_textos(datos.get("copied"))
        reutilizados = _lista_textos(datos.get("reused"))
        reemplazados = _lista_textos(datos.get("replaced"))
        if admission_id is None:
            logger.warning(
                "Admisión en estado ambiguo para %s en el xEdit Bridge: ok=True sin admission_id válido",
                plugin,
            )
            return {
                **base,
                "success": False,
                "message": (
                    "admisión con resultado ambiguo: el bridge respondió ok=true sin admission_id válido "
                    "(la copia pudo haberse realizado; verificá el laboratorio antes de auditar)"
                ),
                "admission_id": None,
                "estado_admision": "ambigua",
                "clausura": clausura,
                "copiados": copiados,
                "reutilizados": reutilizados,
                "reemplazados": reemplazados,
            }
        logger.info("Plugin %s admitido en el xEdit Bridge (%s)", plugin, admission_id)
        return {
            **base,
            "success": True,
            "message": "",
            "admission_id": admission_id,
            "clausura": clausura,
            "copiados": copiados,
            "reutilizados": reutilizados,
            "reemplazados": reemplazados,
            "siguiente": "auditar_plugin_nativo",
        }


__all__ = ["LIMITE_HALLAZGOS", "EstadoBridge", "VistaPrevia", "PermisoBridge", "ContextoAdmision", "XEditBridgeService"]
