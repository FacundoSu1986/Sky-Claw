"""REV-02/C-R1 — participante de la carrera de bootstrap (proceso hijo).

Uso:
    python carrera_worker.py <request.json> <result.json>

Qué cambió respecto de C5 (y por qué)
=====================================

C5 tenía tres defectos que la auditoría midió:

1. **El ganador estaba predeterminado por el nombre.** El padre lanzaba primero
   al rol ``"ganador"`` y le daba ``sleep(0.05)``. Quién ganaba lo decidía el
   arnés, no el mecanismo.
2. **La espera era un ``sleep`` fijo**, no un rendezvous semántico: en 21/40
   carreras de locks y 21/40 de journal la primera conexión ya estaba cerrada
   cuando el segundo terminó su bootstrap.
3. **La contención se infería** de ``duración total - duración protegida``.

Ahora:

* Los dos participantes son idénticos salvo ``id`` (``"A"``/``"B"``): no hay
  rol de ganador. El que gana lo decide el byte-lock del mecanismo.
* Ambos escriben ``ready_<id>.json`` y esperan ``GO``. El padre escribe ``GO``
  UNA vez, después de confirmar los DOS ``ready``. Ningún ``sleep`` decide nada.
* El intento y la contención se registran por la seam privada del mecanismo
  (``bootstrap_lock._observador``): eventos ``intento`` y ``contencion`` con
  reloj de pared. No se infieren de duraciones.
* Tras bootstrap + verificación real, cada uno escribe ``hecho_<id>.json`` y
  espera a que existan los DOS. Así **el primero conserva su conexión abierta**
  hasta que el segundo completó su bootstrap Y sus consultas de verificación.
* Apertura, consultas y cierre corren en el MISMO event loop, sobre la conexión
  del producto. No se abre ninguna conexión auxiliar ``sqlite3``.

Aislamiento
===========

``async_bootstrap_lock`` deriva su carpeta de ``SystemPaths.runtime_state_dir()``,
NO de la ruta de la base. Cada hijo hereda ``USERPROFILE``/``HOME``/``LOCALAPPDATA``
del padre y ADEMÁS verifica el efecto: si el aislamiento heredado no se observa,
lo aplica explícitamente y lo demuestra. Si ninguna de las dos vías funciona,
FALLA en vez de escribir en el perfil del usuario.
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys
import time
import traceback
from typing import Any

RESULTADO: dict[str, Any] = {
    "id": None,
    "mecanismo": None,
    "pid": None,
    "eventos": [],
    "errores_sqlite": [],
    "errores_mecanismo": [],
    "completado": False,
    "esquema_verificado": False,
    "esquema_detalle": {},
    "cierre_ok": False,
    "excepcion_terminal": None,
    "aislamiento": {},
}

_T0 = time.monotonic()


def evento(nombre: str, **datos: Any) -> None:
    """Registra un evento con DOS relojes.

    ``t`` es monótono RELATIVO al arranque de este proceso: sirve para duraciones
    dentro del proceso, pero NO es comparable entre procesos (cada
    ``time.monotonic()`` de Windows arranca de una base distinta).

    ``t_abs`` es ``time.time()``: reloj de pared, comparable ENTRE procesos. Es
    el único que permite decidir si un participante intentó adquirir mientras el
    otro sostenía la exclusión. Sin él, esa afirmación no estaría demostrada.
    """
    RESULTADO["eventos"].append({"t": time.monotonic() - _T0, "t_abs": time.time(), "evento": nombre, **datos})


def clasificar(exc: BaseException) -> dict[str, Any]:
    """Ficha de la excepción con su cadena causal completa."""
    cadena: list[dict[str, Any]] = []
    actual: BaseException | None = exc
    vistos: set[int] = set()
    while actual is not None and id(actual) not in vistos:
        vistos.add(id(actual))
        codigo = getattr(actual, "sqlite_errorcode", None)
        cadena.append(
            {
                "clase": type(actual).__name__,
                "mensaje": str(actual),
                "modulo": type(actual).__module__,
                "sqlite_errorcode": codigo,
                "sqlite_errorname": getattr(actual, "sqlite_errorname", None),
                "codigo_primario": None if codigo is None else codigo & 0xFF,
            }
        )
        actual = actual.__cause__ or actual.__context__
    principal = cadena[0] if cadena else {}
    es_sqlite = principal.get("modulo") == "sqlite3" or any(c.get("modulo") == "sqlite3" for c in cadena)
    return {"cadena": cadena, "es_sqlite": es_sqlite}


def registrar_error(exc: BaseException) -> None:
    ficha = clasificar(exc)
    destino = "errores_sqlite" if ficha["es_sqlite"] else "errores_mecanismo"
    RESULTADO[destino].append(ficha)
    evento("error", destino=destino, clase=ficha["cadena"][0]["clase"] if ficha["cadena"] else None)


def _esta_debajo(ruta: pathlib.Path, raiz: pathlib.Path) -> bool:
    try:
        ruta.resolve().relative_to(raiz.resolve())
    except (ValueError, OSError):
        return False
    return True


def _esperar_archivo(ruta: pathlib.Path, limite_s: float, *, muerte: Any = None) -> bool:
    """Espera SEMÁNTICA: sondea la existencia de ``ruta``.

    No decide nada por tiempo: el ``sleep`` sólo espacia el sondeo. Si el
    proceso par está muerto antes de que el archivo aparezca, se corta.
    """
    inicio = time.monotonic()
    while time.monotonic() - inicio < limite_s:
        if ruta.exists():
            return True
        if muerte is not None and not muerte():
            return False
        time.sleep(0.002)
    return False


def _preparar_aislamiento(peticion: dict[str, Any]) -> None:
    """Aísla ``runtime_state_dir`` y DEMUESTRA el efecto.

    Se prefiere el aislamiento HEREDADO (env del padre). Si no se observa, se
    aplica explícitamente. Si ninguna vía funciona, se falla: escribir en el
    perfil del usuario es el defecto que este arnés existe para no repetir.
    """
    from sky_claw.config import Config, SystemPaths

    state_dir = peticion.get("state_dir")
    raiz = peticion.get("raiz")
    if not state_dir or not raiz:
        raise RuntimeError("peticion sin 'state_dir'/'raiz': la carrera escribiría en el perfil real")

    aislado = pathlib.Path(str(state_dir)).resolve()
    raiz_resuelta = pathlib.Path(str(raiz)).resolve()
    aislado.mkdir(parents=True, exist_ok=True)
    if not _esta_debajo(aislado, raiz_resuelta):
        raise RuntimeError(f"state_dir {aislado} fuera de la raíz de la carrera {raiz_resuelta}")

    perfil_real = (pathlib.Path(str(Config.DEFAULT_CONFIG_DIR)) / "state").resolve()
    heredado = pathlib.Path(str(SystemPaths.runtime_state_dir())).resolve()
    heredado_ok = _esta_debajo(heredado, raiz_resuelta) and heredado != perfil_real

    if not heredado_ok:
        SystemPaths.runtime_state_dir = classmethod(lambda cls: aislado)  # type: ignore[method-assign]

    efectivo = pathlib.Path(str(SystemPaths.runtime_state_dir())).resolve()
    explicito_ok = efectivo == aislado
    if efectivo == perfil_real or not _esta_debajo(efectivo, raiz_resuelta):
        raise RuntimeError(f"aislamiento NO efectivo: efectivo={efectivo} perfil={perfil_real}")

    RESULTADO["aislamiento"] = {
        "state_dir": str(aislado),
        "heredado": heredado_ok,
        "heredado_efectivo": str(heredado),
        "explicito": explicito_ok,
        "efectivo": str(efectivo),
        "perfil_real": str(perfil_real),
    }
    evento("estado_aislado", heredado=heredado_ok, explicito=explicito_ok, efectivo=str(efectivo))


def _instalar_observador() -> None:
    """Registra intento/contención/adquisición/liberación desde el MECANISMO.

    ``_observador`` es una seam privada de diagnóstico de ``bootstrap_lock``, no
    contrato público. Es la única fuente honesta de "hubo contención": inferirla
    de duraciones fue el defecto que la auditoría señaló.
    """
    from sky_claw.app.core import bootstrap_lock as bl_mod

    def observador(nombre: str, meta: dict[str, Any]) -> None:
        if nombre in ("intento", "contencion", "contencion_intraproceso", "adquirido", "liberado"):
            evento(f"lock:{nombre}", recurso=meta.get("recurso"), lockfile=meta.get("lockfile"))

    bl_mod._observador = observador


async def _verificar_locks(manager: Any, id_: str) -> dict[str, Any]:
    """Operación de NEGOCIO + verificación de esquema sobre la conexión propia."""
    info = await manager.acquire_lock("recurso-carrera", f"agente-{id_}")
    evento("lease_adquirida", recurso=info.resource_id)
    await manager.release_lock("recurso-carrera", f"agente-{id_}", acquired_at=info.acquired_at)
    evento("lease_liberada")

    conn = manager._conn  # noqa: SLF001 — la conexión del producto es el sujeto de la prueba
    if conn is None:
        raise RuntimeError("initialize() devolvió sin publicar conexión")
    detalle: dict[str, Any] = {}
    cursor = await conn.execute("PRAGMA journal_mode")
    try:
        fila = await cursor.fetchone()
    finally:
        await cursor.close()
    detalle["journal_mode"] = str(fila[0]).lower() if fila else None

    cursor = await conn.execute("SELECT COUNT(*) FROM resource_locks")
    try:
        fila = await cursor.fetchone()
    finally:
        await cursor.close()
    detalle["filas_resource_locks"] = int(fila[0]) if fila else -1

    cursor = await conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='resource_locks'")
    try:
        tablas = [r[0] for r in await cursor.fetchall()]
    finally:
        await cursor.close()
    detalle["tablas"] = tablas

    detalle["ok"] = (
        detalle["journal_mode"] == "wal" and "resource_locks" in tablas and detalle["filas_resource_locks"] >= 0
    )
    evento("esquema_verificado", **detalle)
    return detalle


async def _verificar_journal(journal: Any, id_: str) -> dict[str, Any]:
    """Transacción de NEGOCIO + verificación de esquema sobre la conexión propia."""
    tx = await journal.begin_transaction(f"carrera-{id_}")
    await journal.commit_transaction(tx)
    evento("transaccion_commiteada", tx=tx)

    conn = journal._db  # noqa: SLF001 — la conexión del producto es el sujeto de la prueba
    if conn is None:
        raise RuntimeError("open() devolvió sin publicar conexión")
    detalle: dict[str, Any] = {"tx": tx}
    cursor = await conn.execute("PRAGMA journal_mode")
    try:
        fila = await cursor.fetchone()
    finally:
        await cursor.close()
    detalle["journal_mode"] = str(fila[0]).lower() if fila else None

    cursor = await conn.execute("SELECT COUNT(*) FROM transactions WHERE transaction_id = ?", (tx,))
    try:
        fila = await cursor.fetchone()
    finally:
        await cursor.close()
    detalle["tx_persistida"] = int(fila[0]) if fila else -1

    cursor = await conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='transactions'")
    try:
        tablas = [r[0] for r in await cursor.fetchall()]
    finally:
        await cursor.close()
    detalle["tablas"] = tablas

    detalle["ok"] = detalle["journal_mode"] == "wal" and "transactions" in tablas and detalle["tx_persistida"] == 1
    evento("esquema_verificado", **detalle)
    return detalle


async def correr(peticion: dict[str, Any]) -> None:
    mecanismo = peticion["mecanismo"]
    id_ = peticion["id"]
    db = pathlib.Path(peticion["db"])
    hecho = pathlib.Path(peticion["hecho"])
    hechos = [pathlib.Path(p) for p in peticion["hechos"]]
    limite_par = float(peticion.get("limite_par_s", 120.0))

    if mecanismo == "locks":
        from sky_claw.app.db.locks import DistributedLockManager

        producto: Any = DistributedLockManager(db)
        abrir = producto.initialize
        cerrar = producto.close
    else:
        from sky_claw.app.db.journal import OperationJournal

        producto = OperationJournal(db)
        abrir = producto.open
        cerrar = producto.close

    evento("bootstrap_inicio")
    await abrir()
    evento("bootstrap_fin")
    RESULTADO["completado"] = True

    if mecanismo == "locks":
        detalle = await _verificar_locks(producto, id_)
    else:
        detalle = await _verificar_journal(producto, id_)
    RESULTADO["esquema_detalle"] = detalle
    RESULTADO["esquema_verificado"] = bool(detalle.get("ok"))
    evento("verificacion_fin")

    # RENDEZVOUS: se anuncia y se espera a que el OTRO también haya terminado
    # bootstrap + verificación. Es lo que garantiza que la primera conexión siga
    # ABIERTA mientras el segundo completa, sin ningún sleep de por medio.
    hecho.write_text(json.dumps({"id": id_, "t_abs": time.time()}, ensure_ascii=False), encoding="utf-8")
    evento("hecho_publicado")
    if not all(_esperar_archivo(p, limite_par) for p in hechos):
        raise RuntimeError(f"timeout esperando el rendezvous con el par: {[str(p) for p in hechos]}")
    evento("par_completo")

    evento("cierre_inicio")
    await cerrar()
    evento("cierre_fin")
    RESULTADO["cierre_ok"] = True


def principal(peticion: dict[str, Any]) -> None:
    RESULTADO["id"] = peticion.get("id")
    RESULTADO["mecanismo"] = peticion.get("mecanismo")
    RESULTADO["pid"] = os.getpid()

    _preparar_aislamiento(peticion)
    _instalar_observador()

    ready = pathlib.Path(peticion["ready"])
    go = pathlib.Path(peticion["go"])
    limite_barrera = float(peticion.get("limite_barrera_s", 120.0))

    ready.write_text(
        json.dumps({"id": RESULTADO["id"], "pid": RESULTADO["pid"], "t_abs": time.time()}), encoding="utf-8"
    )
    evento("ready")
    if not _esperar_archivo(go, limite_barrera):
        evento("barrera_timeout")
        RESULTADO["excepcion_terminal"] = "timeout esperando GO"
        return
    evento("go_recibido")

    try:
        asyncio.run(correr(peticion))
    except BaseException as exc:  # noqa: BLE001 - se clasifica y se reporta
        registrar_error(exc)
        RESULTADO["excepcion_terminal"] = f"{type(exc).__name__}: {exc}"
        RESULTADO["traceback"] = traceback.format_exc()
        evento("fallo_terminal")


def main() -> int:
    peticion = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
    salida = pathlib.Path(sys.argv[2])
    try:
        principal(peticion)
    except BaseException as exc:  # noqa: BLE001 - el resultado debe salir igual
        RESULTADO["excepcion_terminal"] = f"{type(exc).__name__}: {exc}"
        RESULTADO["traceback"] = traceback.format_exc()
    salida.write_text(json.dumps(RESULTADO, indent=2, ensure_ascii=False), encoding="utf-8")
    limpio = (
        RESULTADO["completado"]
        and RESULTADO["esquema_verificado"]
        and RESULTADO["cierre_ok"]
        and not RESULTADO["errores_sqlite"]
        and not RESULTADO["errores_mecanismo"]
        and RESULTADO["excepcion_terminal"] is None
    )
    return 0 if limpio else 1


if __name__ == "__main__":
    raise SystemExit(main())
