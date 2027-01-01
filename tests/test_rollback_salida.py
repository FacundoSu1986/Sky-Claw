"""Rollback de la SALIDA ante un resultado fallido — ancla de familia de U-04.

**Las dos mitades, y por qué ninguna alcanza sola.** Que un ritual pase su destino
real como ``target_files`` al :class:`SnapshotTransactionLock` —o que envuelva su
directorio en un :class:`DirectoryRollback`— es condición necesaria pero **no
suficiente**: los dos mecanismos restauran solo ante excepción o ante un rollback
forzado. Un subproceso que sale non-zero (o que agota su timeout y se traduce a
``success=False``) hace que el ``async with`` salga *limpio*, así que el backup se
**descarta** y el output parcial queda en disco — con la agravante de que el caller
cree que hubo rollback. Wrye Bash (#397) y Pandora (#399) cerraron eso elevando una
excepción interna DENTRO del context; este archivo ancla la **clase**, no los casos.

**Enumera la familia, no muestrea un caso** (patrón ``RITUAL_TOOL_MAP`` de
``tests/test_ritual_dispatch.py`` y ``SERVICIOS_CON_SALIDA`` de
``tests/test_output_targets.py``): **todo módulo del paquete** que construya un
``SnapshotTransactionLock`` debe estar clasificado con su mecanismo de rollback, y
los que hoy no tienen uno figuran con el motivo **nombrado**.

El alcance del barrido es en sí mismo la lección: la primera versión de este archivo
enumeraba ``local/tools/*_service.py`` y por eso no veía a ``run_bodyslide_batch``,
que toma el lock desde ``app/agent/tools/system_tools.py`` — un ancla de familia que
muestrea el directorio equivocado reproduce el defecto que existe para atajar.
"""

from __future__ import annotations

import ast
import pathlib

_PAQUETE = pathlib.Path(__file__).resolve().parent.parent / "sky_claw"

#: Módulos que construyen el lock SIN ser un mutador de salida — se excluyen de la
#: familia con su motivo, no por omisión.
_NO_SON_MUTADORES: dict[str, str] = {
    "sky_claw/app/db/locks.py": "define la clase; no la usa sobre un output.",
    "sky_claw/app/orchestrator/preview/chain_preview_service.py": (
        "es el dry-run: toma la reserva pero no escribe ni restaura nada — el "
        "caso que este archivo cubre es el de un ritual que sí produce salida."
    ),
    "sky_claw/app/db/load_order_coordination.py": (
        "provee la autoridad durable de load-order (B4): compone el lock para "
        "que los mutadores reales —loot_service, que sí figura abajo como "
        "'snapshot'— lo sostengan. No produce salida propia que revertir."
    ),
    "sky_claw/app/db/rollback_manager.py": (
        "es el ejecutor de rollback (toma LoadOrderCoordination para restaurar "
        "archivos del orden de carga); no es un ritual productor de salida."
    ),
    "sky_claw/local/tools/grass_cache_service.py": (
        "el caché de grass en overwrite/Grass se conserva ante cancelación o "
        "fallo para permitir RESUME (decisión explícita de diseño); el clon "
        "temporal se limpia por teardown bajo fence/B4."
    ),
    "sky_claw/local/tools/dyndolod_workspace.py": (
        "provee la COORDINACIÓN de etapa 9 (P0 de ADR 0011): compone el lock "
        "con target_files=[] para que el mutador real —dyndolod_service, que "
        "sí figura abajo con su mecanismo 'directorio'— lo sostenga. No produce "
        "salida propia que revertir: su única escritura es el binding de "
        "propiedad, que nace por creación exclusiva y jamás se reemplaza."
    ),
}

#: Módulos que construyen un ``DirectoryRollback`` **por encargo** de un mutador de
#: salida ya clasificado: no toman el lock, no eligen el target y no tienen output
#: propio que revertir — ejecutan el move-aside sobre el destino que otro decidió.
#:
#: Igual que ``_NO_SON_MUTADORES``, se excluyen con el motivo ESCRITO, nunca por
#: omisión. La exclusión es inocua por construcción y el guard de abajo la cruza: si
#: un excluido tomara el lock, ``test_la_enumeracion_cubre_todos_los_mutadores`` ya
#: lo obligaría a estar declarado con su mecanismo, y estaría en las dos listas.
_LO_CONSTRUYEN_POR_ENCARGO: dict[str, str] = {
    "sky_claw/local/tools/dyndolod_runner.py": (
        "el packaging de etapa 9 es un paso DENTRO de `dyndolod_service.py`, que "
        "figura arriba como 'directorio': el servicio toma el lock, decide el "
        "`mod_path` y cablea el `veto_de_rollback` desde sus leases — el runner sólo "
        "ejecuta la sustitución con ese veto ya recibido. Su residuo move-aside cae "
        "bajo `mods/`, la familia que ya barre el productor `dyndolod` de "
        "`rollback_reconciler` (declarado en tests/test_rollback_reconciler.py)."
    ),
}

#: Módulo → mecanismo con el que revierte su SALIDA ante un run fallido.
#:
#: ``"snapshot"``    — ``target_files`` reales en el ``SnapshotTransactionLock``.
#: ``"directorio"``  — move-aside O(1) de ``DirectoryRollback``.
#: ``"snapshot+directorio"`` — los dos, por camino: el servicio elige según adónde escribe
#:                     (Synthesis: snapshot en standalone/sandbox, move-aside de la raíz
#:                     administrada en brokered, PR-2b2). Cuenta como ``"directorio"`` para
#:                     el ancla del move-aside: si lo declara, tiene que construirlo.
#: ``"papelera"``    — move-aside POR RUTA del protocolo de salida gestionada (ADR
#:                     0014, NP-O0b): cada ruta se publica entera o su original
#:                     vuelve; la que falla queda nombrada en el resultado (no hay
#:                     "salida limpia" que esconda un fallo) y tras un corte la
#:                     recuperación (``reconciliar_tras_corte``) devuelve lo apartado.
#: ``"snapshot-de-corrida"`` — RC6: delega en ``lab.execute`` con la corrida preparada, que captura el snapshot
#:                     de esa corrida antes de lanzar y lo restaura sólo con terminalidad confirmada (si no, veta y
#:                     preserva la postimagen en cuarentena).
#: ``"apartado"``    — move-aside POR ARCHIVO con journal propio en la raíz de la instancia
#:                     (PR-L de Grass Cache, D-L2): el journal se escribe ANTES de mover, la
#:                     operación revierte al fallar y, tras un corte, el barrido de arranque
#:                     (``rollback_reconciler``) restaura lo apartado bajo el mismo lock.
#: ``"no-muta"``     — no produce salida propia que revertir (motivo nombrado).
#: ``"pendiente"``   — U-04 sigue ABIERTO acá, con el motivo nombrado. NO es un
#:                     "ya lo miramos": es deuda declarada, y el test de abajo
#:                     exige que el motivo esté escrito.
#: PR C de ADR 0016 §7: ``wrye_bash_service.py`` salió de esta tabla porque dejó de
#: construir ``SnapshotTransactionLock`` — sus dos fases asistidas son de sólo lectura,
#: así que no hay salida propia que revertir. La familia se detecta por ese constructor:
#: si el servicio volviera a mutar, reaparecería acá y el guard de completitud lo exige.
MECANISMO_DE_ROLLBACK: dict[str, str] = {
    "sky_claw/local/tools/synthesis_service.py": "snapshot+directorio",
    "sky_claw/local/tools/xedit_service.py": "snapshot",
    "sky_claw/local/tools/loot_service.py": "snapshot",
    "sky_claw/local/tools/dyndolod_service.py": "directorio",
    "sky_claw/local/tools/pandora_service.py": "directorio",
    "sky_claw/local/tools/vramr_service.py": "no-muta",
    # BodySlide PR 2a: el lock y el move-aside se mudaron de la tool del agente al servicio compartido.
    "sky_claw/local/tools/bodyslide_service.py": "directorio",
    # PR-K: la publicación del caché de pasto aparta el mod previo a un backup journaleado.
    "sky_claw/local/tools/grass_publicacion.py": "directorio",
    # PR-L: la activación aparta los `.cgid` de `overwrite/Grass` con journal y los devuelve si
    # los pasos 4–6 fallan (el mod publicado no se deshace: su journal ya llegó a PUBLISHED).
    "sky_claw/local/tools/grass_activacion.py": "apartado",
    # NP-O0b2: el escritor de la salida del generador nativo de parallax toma el
    # lock con target_files=[] porque su rollback no es el snapshot: es el
    # protocolo propio de papelera + pendiente, que el lote no puede saltear.
    "sky_claw/local/native_parallax/output_writer.py": "papelera",
    # RC6: la etapa 6 headless toma el lock con target_files=[] porque su rollback es el snapshot ESPECÍFICO de la
    # corrida (reports/<run_id>/snapshot.json) que restaura el laboratorio, vetado si la terminalidad no se confirmó.
    "sky_claw/local/mo2/wrye_bash_binding.py": "snapshot-de-corrida",
    # Respaldo de listas y ausencias. Desde el envío al gestor se retiene la reserva ante incertidumbre.
    "sky_claw/local/mo2/wb315_activacion.py": "alta-con-reserva",
}

#: Motivo, para los que no revierten su salida. Escribir el racional NO cuenta como
#: cerrarlo (#318/#373): estos siguen contando como U-04 abierto en
#: ``docs/pending_ooda_status.md``.
MOTIVO: dict[str, str] = {
    "sky_claw/local/tools/vramr_service.py": (
        "VRAMr optimiza texturas hacia su propio output y no muta la entrada; el "
        "lock serializa, no snapshotea. Anclado en tests/test_vramr_service.py."
    ),
}


def _modulos_que_toman_el_lock() -> set[str]:
    """Familia a clasificar: TODO módulo que construya el lock transaccional.

    Se detecta por el uso de ``SnapshotTransactionLock(`` o ``LoadOrderCoordination(``:
    tomar el lock es, literalmente, declarar "esta operación muta estado compartido".
    Se barre el paquete entero a propósito — acotarlo a ``local/tools`` fue lo que
    dejó a BodySlide fuera de la primera versión de este ancla.
    """
    resultado: set[str] = set()
    for ruta in _PAQUETE.rglob("*.py"):
        texto = ruta.read_text(encoding="utf-8")
        if "SnapshotTransactionLock(" in texto or "LoadOrderCoordination(" in texto:
            resultado.add(ruta.relative_to(_PAQUETE.parent).as_posix())
    return resultado - set(_NO_SON_MUTADORES)


def test_la_enumeracion_cubre_todos_los_mutadores() -> None:
    """Guard de completitud: un mutador nuevo obliga a declarar CÓMO revierte su
    salida, en vez de heredar en silencio el ``target_files=[]``."""
    assert _modulos_que_toman_el_lock() == set(MECANISMO_DE_ROLLBACK)


def test_el_alta_de_wb315_solo_se_deshace_antes_del_despacho_a_mo2() -> None:
    ruta = "sky_claw/local/mo2/wb315_activacion.py"
    assert {m for m, v in MECANISMO_DE_ROLLBACK.items() if v == "alta-con-reserva"} == {ruta}
    arbol = ast.parse((_PAQUETE.parent / ruta).read_text(encoding="utf-8"))
    (metodo,) = [n for n in ast.walk(arbol) if isinstance(n, ast.AsyncFunctionDef) and n.name == "ejecutar"]
    (deshacer,) = [n for n in ast.walk(arbol) if isinstance(n, ast.Attribute) and n.attr == "deshacer"]
    (cierre,) = [n for n in ast.walk(metodo) if isinstance(n, ast.If) and ast.unparse(n.test) == "not self.enviada"]
    assert any(deshacer in ast.walk(s) for s in cierre.body)
    pasos = [n.lineno for n in ast.walk(metodo) if isinstance(n, ast.Call) and ast.unparse(n.func) == "copias.guardar"]
    (respaldo,) = pasos
    (creacion,) = [
        n.lineno for n in ast.walk(metodo) if isinstance(n, ast.Attribute) and ast.unparse(n) == "alta.crear"
    ]
    (envio,) = [
        n.lineno for n in ast.walk(metodo) if isinstance(n, ast.Assign) and ast.unparse(n) == "self.enviada = True"
    ]
    (despacho,) = [
        n.lineno for n in ast.walk(metodo) if isinstance(n, ast.Call) and ast.unparse(n.func) == "_comprobar_despacho"
    ]
    assert respaldo < creacion < envio < despacho < deshacer.lineno


def test_todo_mutador_sin_rollback_nombra_su_motivo() -> None:
    """ "Pendiente" sin motivo escrito es indistinguible de un olvido."""
    sin_rollback = {m for m, mecanismo in MECANISMO_DE_ROLLBACK.items() if mecanismo in {"pendiente", "no-muta"}}

    assert sin_rollback == set(MOTIVO)
    assert all(MOTIVO[m].strip() for m in sin_rollback)


def test_quien_dice_revertir_por_directorio_usa_el_move_aside() -> None:
    """La clasificación no es prosa: quien figura como ``"directorio"`` tiene que
    construir un ``DirectoryRollback`` de verdad, y quien lo construye tiene que
    estar clasificado así. Sin esto, un servicio podría quedar etiquetado como
    protegido sin tener el mecanismo."""
    declarados = {m for m, mecanismo in MECANISMO_DE_ROLLBACK.items() if "directorio" in mecanismo.split("+")}
    reales = (
        {
            ruta.relative_to(_PAQUETE.parent).as_posix()
            for ruta in _PAQUETE.rglob("*.py")
            if "DirectoryRollback(" in ruta.read_text(encoding="utf-8")
        }
        - {"sky_claw/local/tools/_dir_rollback.py"}  # define la clase
        - set(_LO_CONSTRUYEN_POR_ENCARGO)  # por encargo de un mutador, con motivo escrito
    )

    assert declarados == reales


def test_quien_dice_revertir_por_papelera_ejecuta_la_recuperacion_del_protocolo() -> None:
    """Igual que ``"directorio"``, ``"papelera"`` no es prosa: quien figura así tiene
    que ejecutar la recuperación del protocolo de salida gestionada
    (``reconciliar_tras_corte``), y quien la ejecuta tiene que estar clasificado así.
    Como todo clasificado toma el lock (``test_la_enumeracion_cubre_todos_los_mutadores``),
    un módulo que recuperara la salida SIN el lock también rompe este ancla."""
    declarados = {m for m, mecanismo in MECANISMO_DE_ROLLBACK.items() if mecanismo == "papelera"}
    reales = {
        ruta.relative_to(_PAQUETE.parent).as_posix()
        for ruta in _PAQUETE.rglob("*.py")
        if "reconciliar_tras_corte(" in ruta.read_text(encoding="utf-8")
    } - {"sky_claw/local/native_parallax/output.py"}  # define la reconciliación pura

    assert declarados == reales


def test_quien_dice_revertir_por_apartado_lo_recupera_en_el_arranque() -> None:
    """``"apartado"`` tampoco es prosa: quien figura así define ``recuperar_apartados_*`` y el
    reconciliador de arranque la importa; quien la define tiene que estar clasificado así."""
    declarados = {m for m, mecanismo in MECANISMO_DE_ROLLBACK.items() if mecanismo == "apartado"}
    reales: set[str] = set()
    for ruta in _PAQUETE.rglob("*.py"):
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        if any(
            isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name.startswith("recuperar_apartados_")
            for n in arbol.body
        ):
            reales.add(ruta.relative_to(_PAQUETE.parent).as_posix())
    assert declarados == reales

    reconciliador = ast.parse((_PAQUETE / "local" / "tools" / "rollback_reconciler.py").read_text(encoding="utf-8"))
    importados = {
        (n.module or "").rsplit(".", 1)[-1]
        for n in ast.walk(reconciliador)
        if isinstance(n, ast.ImportFrom) and any(a.name.startswith("recuperar_apartados_") for a in n.names)
    }
    assert importados == {pathlib.PurePosixPath(m).stem for m in declarados}


def test_quien_construye_el_move_aside_por_encargo_nombra_su_motivo() -> None:
    """Una exclusión sin motivo escrito es indistinguible de un olvido (#318/#373).

    Y no puede tapar a un mutador de salida real: si el excluido tomara el lock,
    ``test_la_enumeracion_cubre_todos_los_mutadores`` ya lo exigiría declarado con su
    mecanismo, así que la exclusión dejaría de ser inocua. Las dos direcciones del
    censo quedan cruzadas y ninguna se relaja por escribir prosa.
    """
    assert all(motivo.strip() for motivo in _LO_CONSTRUYEN_POR_ENCARGO.values())
    assert not set(_LO_CONSTRUYEN_POR_ENCARGO) & _modulos_que_toman_el_lock()


def test_quien_revierte_por_snapshot_de_corrida_delega_en_la_transaccion_del_laboratorio() -> None:
    """``"snapshot-de-corrida"`` no es prosa: quien figura así llama a ``lab.execute`` con ``prepared_run_id``
    (el que captura y restaura el snapshot de ESA corrida), y quien lo hace tiene que estar clasificado así."""
    declarados = {m for m, mecanismo in MECANISMO_DE_ROLLBACK.items() if mecanismo == "snapshot-de-corrida"}
    reales = {
        ruta.relative_to(_PAQUETE.parent).as_posix()
        for ruta in _PAQUETE.rglob("*.py")
        if "lab.execute(" in (texto := ruta.read_text(encoding="utf-8")) and "prepared_run_id=" in texto
    }

    assert declarados == reales


def test_grass_y_stage6_conservan_sus_dos_protocolos_de_recuperacion() -> None:
    """La tabla AST distingue el apartado por archivo de la instantánea de corrida."""
    assert MECANISMO_DE_ROLLBACK["sky_claw/local/tools/grass_activacion.py"] == "apartado"
    assert MECANISMO_DE_ROLLBACK["sky_claw/local/mo2/wrye_bash_binding.py"] == "snapshot-de-corrida"
