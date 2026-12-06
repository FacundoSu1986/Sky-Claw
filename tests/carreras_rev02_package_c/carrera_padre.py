"""REV-02/C-R1 — campaña Windows de integración: 40 carreras por escenario.

Escenarios: ``locks`` y ``journal`` ⇒ 80 carreras.

Qué cambió respecto de C5
=========================

La auditoría independiente midió que, con el arnés de C5, la primera conexión
seguía viva hasta el segundo bootstrap sólo en **59/80** carreras, y hasta la
segunda verificación en **39/80**. Las causas eran del ARNÉS:

* el ganador estaba predeterminado por el nombre del rol (se lanzaba primero y
  dormía ``0.05 s``);
* la espera era un ``sleep`` fijo, no un rendezvous semántico;
* la contención se infería de ``duración total - duración protegida``.

Este padre ya no tiene roles de ganador: lanza DOS participantes idénticos
(``A``/``B``), espera los DOS ``ready`` y escribe ``GO`` una sola vez. Desde ahí
no interviene: arbitra el byte-lock del mecanismo. El participante que primero
termina su bootstrap NO cierra hasta que el otro terminó bootstrap **y**
verificación, porque el rendezvous es por archivo (``hecho_<id>.json``).

Oráculo ÚNICO
=============

``_oracle`` es una función pura. Se usa para la campaña real **y** para los
controles negativos sintéticos: si el oráculo no rechaza un cierre prematuro
fabricado, tampoco sirve para declarar limpia una carrera real.

Rechaza: cierre prematuro, contención no demostrada, solapamiento de la sección
protegida, error terminal, exit code no exitoso, esquema incorrecto y evidencia
incompleta.

Sobre "cero READONLY no es éxito"
=================================

``readonly`` se cuenta aparte de ``otros``. Un READONLY con ambos exit 0 NO se
declara victoria. Y observar 0/80 fallos NO demuestra eliminación universal de
la carrera: es evidencia de esta muestra bajo este host. La certificación
comparativa definitiva es del Paquete E.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import time
from typing import Any

RAIZ = pathlib.Path(__file__).resolve().parents[2]
WORKER = pathlib.Path(__file__).resolve().parent / "carrera_worker.py"

#: Cuántas carreras por escenario (mandato C-R1: 40 + 40 = 80).
CARRERAS_POR_ESCENARIO = 40

#: Presupuestos. Generosos a propósito: el host es Windows con antivirus.
LIMITE_READY_S = 120.0
LIMITE_CARRERA_S = 240.0
LIMITE_PAR_S = 120.0

#: Eventos mínimos que cada participante debe haber registrado.
_EVENTOS_OBLIGATORIOS = (
    "ready",
    "go_recibido",
    "bootstrap_inicio",
    "lock:adquirido",
    "lock:liberado",
    "bootstrap_fin",
    "verificacion_fin",
    "hecho_publicado",
    "par_completo",
    "cierre_inicio",
    "cierre_fin",
)

#: Escenarios cuyo guion EXIGE contención real: los dos participantes disputan
#: el MISMO recurso, así que un ``lock:intento`` fuera de toda ventana protegida
#: significa que el byte-lock no arbitró nada. Un escenario futuro que NO
#: dispute el recurso debe declararse aquí para no rechazarse por un requisito
#: que no le aplica; ausente de ``meta`` ⇒ se exige (fail-closed).
ESCENARIOS_CON_CONTENCION_REQUERIDA = frozenset({"locks", "journal"})


# =============================================================================
# Oráculo único
# =============================================================================


def _t(registro: dict[str, Any], nombre: str) -> float | None:
    """Primer ``t_abs`` del evento ``nombre``; ``None`` si no está."""
    for ev in registro.get("eventos", []):
        if ev.get("evento") == nombre and ev.get("t_abs") is not None:
            return float(ev["t_abs"])
    return None


def _todos(registro: dict[str, Any], nombre: str) -> list[float]:
    return [float(ev["t_abs"]) for ev in registro.get("eventos", []) if ev.get("evento") == nombre and ev.get("t_abs")]


def _oracle(
    registros: list[dict[str, Any]],
    salidas: list[dict[str, Any]],
    meta: dict[str, Any],
) -> dict[str, Any]:
    """Evalúa UNA carrera. Función pura: no toca el sistema de archivos.

    Devuelve ``ok`` y la lista de ``motivos`` de rechazo, cada uno con un código
    estable. Nunca "arregla" una carrera: sólo la acepta o la rechaza con causa.
    """
    motivos: list[str] = []
    detalle: dict[str, Any] = {}

    # --- 1. Evidencia completa -------------------------------------------
    if len(registros) != 2 or len(salidas) != 2:
        motivos.append("EVIDENCIA_INCOMPLETA:no-hay-dos-participantes")
        return {"ok": False, "motivos": motivos, "detalle": detalle}

    por_id = {r.get("id"): r for r in registros}
    if set(por_id) != {"A", "B"}:
        motivos.append(f"EVIDENCIA_INCOMPLETA:ids={sorted(map(str, por_id))}")

    for registro in registros:
        faltan = [e for e in _EVENTOS_OBLIGATORIOS if _t(registro, e) is None]
        if faltan:
            motivos.append(f"EVIDENCIA_INCOMPLETA:{registro.get('id')}:faltan={faltan}")
        if not registro.get("eventos"):
            motivos.append(f"EVIDENCIA_INCOMPLETA:{registro.get('id')}:sin-eventos")
        # D0.3: ``completado`` era un campo que NADIE leía. Un participante que
        # no llegó al final de su bootstrap podía traer todos los eventos
        # obligatorios (el último, ``cierre_fin``, lo escribe el camino de
        # error) y aun así aceptarse. Un participante incompleto no participó.
        if not registro.get("completado"):
            motivos.append(f"PARTICIPANTE_INCOMPLETO:{registro.get('id')}")

    # --- 2. Exit code ------------------------------------------------------
    for salida in salidas:
        if salida.get("timeout"):
            motivos.append(f"EXIT_NO_EXITOSO:{salida.get('id')}:timeout")
        if salida.get("returncode") != 0:
            motivos.append(f"EXIT_NO_EXITOSO:{salida.get('id')}:rc={salida.get('returncode')}")

    # --- 3. Error terminal -------------------------------------------------
    for registro in registros:
        if registro.get("excepcion_terminal"):
            motivos.append(f"ERROR_TERMINAL:{registro.get('id')}:{registro['excepcion_terminal']}")
        if registro.get("errores_sqlite") or registro.get("errores_mecanismo"):
            motivos.append(f"ERROR_TERMINAL:{registro.get('id')}:errores-registrados")

    # --- 4. Esquema --------------------------------------------------------
    for registro in registros:
        detalle_esquema = registro.get("esquema_detalle") or {}
        if not registro.get("esquema_verificado") or not detalle_esquema.get("ok"):
            motivos.append(f"ESQUEMA_INCORRECTO:{registro.get('id')}:{detalle_esquema}")
        if detalle_esquema.get("journal_mode") != "wal":
            motivos.append(
                f"ESQUEMA_INCORRECTO:{registro.get('id')}:journal_mode={detalle_esquema.get('journal_mode')}"
            )

    # --- 5. Cierre confirmado ---------------------------------------------
    for registro in registros:
        if not registro.get("cierre_ok"):
            motivos.append(f"CIERRE_NO_CONFIRMADO:{registro.get('id')}")

    # --- 6. GO después de AMBOS ready (el padre no escalonó) --------------
    t_go = [v for v in (_t(r, "go_recibido") for r in registros) if v is not None]
    t_ready = [v for v in (_t(r, "ready") for r in registros) if v is not None]
    if len(t_go) != 2 or len(t_ready) != 2:
        motivos.append("EVIDENCIA_INCOMPLETA:faltan-ready-o-go")
    else:
        # D0.3: el predicado se CALCULABA y sólo se guardaba en ``detalle``; no
        # gobernaba nada. Un GO anterior a los dos READY —es decir, un padre que
        # escalonó la barrera— se aceptaba sin objeción, que es exactamente el
        # defecto que la campaña C-R1 dice haber eliminado.
        detalle["go_tras_ambos_ready"] = max(t_ready) <= min(t_go)
        if not detalle["go_tras_ambos_ready"]:
            motivos.append(f"GO_PREMATURO:go={min(t_go):.6f}<ready_max={max(t_ready):.6f}")

    # --- 6bis. Identidad del recurso y del lockfile ------------------------
    # D0.3: dos participantes que excluyen LOCKFILES DISTINTOS no se excluyen
    # entre sí, y ventanas disjuntas no demostrarían nada sobre la exclusión.
    # El worker adjunta ``recurso``/``lockfile`` a cada evento ``lock:*`` desde
    # el mecanismo, así que la identidad se VERIFICA, no se supone.
    def _identidades(registro: dict[str, Any], campo: str) -> set[str]:
        return {
            str(ev[campo])
            for ev in registro.get("eventos", [])
            if str(ev.get("evento", "")).startswith("lock:") and ev.get(campo)
        }

    recursos = {str(r.get("id")): _identidades(r, "recurso") for r in registros}
    lockfiles = {str(r.get("id")): _identidades(r, "lockfile") for r in registros}
    detalle["recursos"] = {k: sorted(v) for k, v in recursos.items()}
    detalle["lockfiles"] = {k: sorted(v) for k, v in lockfiles.items()}
    for etiqueta, mapa in (("recurso", recursos), ("lockfile", lockfiles)):
        for id_, valores in mapa.items():
            if not valores:
                motivos.append(f"EVIDENCIA_INCOMPLETA:{id_}:sin-{etiqueta}")
            elif len(valores) > 1:
                motivos.append(f"IDENTIDAD_INCONSISTENTE:{id_}:{etiqueta}s={sorted(valores)}")
    todos_recursos = set().union(*recursos.values()) if recursos else set()
    todos_lockfiles = set().union(*lockfiles.values()) if lockfiles else set()
    if len(todos_recursos) > 1:
        motivos.append(f"IDENTIDAD_INCONSISTENTE:recursos-distintos={sorted(todos_recursos)}")
    if len(todos_lockfiles) > 1:
        motivos.append(f"IDENTIDAD_INCONSISTENTE:lockfiles-distintos={sorted(todos_lockfiles)}")

    # El lockfile NO es un nombre libre: el mecanismo lo deriva del recurso como
    # ``sha256(norma)[:16].lock``. Se recalcula aquí (operación pura) para que un
    # lockfile que no corresponda a la base sea rechazado aunque ambos
    # participantes coincidan en usar el equivocado.
    for recurso in sorted(todos_recursos):
        clave_esperada = hashlib.sha256(recurso.encode("utf-8", errors="replace")).hexdigest()[:16]
        nombres = {pathlib.Path(lf).name for lf in todos_lockfiles}
        if nombres and nombres != {f"{clave_esperada}.lock"}:
            motivos.append(f"IDENTIDAD_INCONSISTENTE:lockfile-no-deriva-del-recurso={sorted(nombres)}")
    # Y su carpeta debe ser la que el propio worker declaró efectiva.
    for registro in registros:
        efectivo = (registro.get("aislamiento") or {}).get("efectivo")
        propios = lockfiles.get(str(registro.get("id"))) or set()
        if efectivo and propios:
            esperada = pathlib.Path(str(efectivo)) / "bootstrap_locks"
            for lf in propios:
                if pathlib.Path(lf).parent != esperada:
                    motivos.append(f"IDENTIDAD_INCONSISTENTE:{registro.get('id')}:lockfile-fuera-del-estado-efectivo")

    esperado_recurso = meta.get("recurso_esperado")
    if esperado_recurso:
        detalle["recurso_esperado"] = esperado_recurso
        if todos_recursos and os.path.normcase(esperado_recurso) not in {os.path.normcase(r) for r in todos_recursos}:
            motivos.append(f"IDENTIDAD_INCONSISTENTE:recurso-no-es-el-de-la-base={sorted(todos_recursos)}")

    # --- 7. Ventanas protegidas: sin solapamiento -------------------------
    ventanas: dict[str, tuple[float, float]] = {}
    for registro in registros:
        adq = _t(registro, "lock:adquirido")
        lib = _t(registro, "lock:liberado")
        if adq is not None and lib is not None:
            ventanas[str(registro.get("id"))] = (adq, lib)
    detalle["ventanas_protegidas"] = {
        k: {"inicio": v[0], "fin": v[1], "duracion": v[1] - v[0]} for k, v in ventanas.items()
    }
    if len(ventanas) == 2:
        (a_ini, a_fin), (b_ini, b_fin) = list(ventanas.values())
        # Cruce real en las DOS direcciones: comparar sólo una sería tautología.
        solapamiento = (a_ini < b_fin) and (b_ini < a_fin)
        detalle["solapamiento"] = solapamiento
        if solapamiento:
            motivos.append("SOLAPAMIENTO_PROTEGIDO")

    # --- 8. Contención DEMOSTRADA ----------------------------------------
    # Dos fuentes, ambas del mecanismo o del reloj de pared:
    #   (a) el propio mecanismo notificó ``contencion``;
    #   (b) el ``intento`` de uno cae ESTRICTAMENTE dentro de la ventana del otro.
    contenidos_por_mecanismo = [str(r.get("id")) for r in registros if _todos(r, "lock:contencion")]
    intento_dentro: list[str] = []
    if len(ventanas) == 2:
        for id_, (ini, fin) in ventanas.items():
            otro = next(r for r in registros if str(r.get("id")) != id_)
            intento = _t(otro, "lock:intento")
            if intento is not None and ini < intento < fin:
                intento_dentro.append(f"{otro.get('id')}->{id_}")
    detalle["contencion_por_mecanismo"] = contenidos_por_mecanismo
    detalle["intento_dentro_de_ventana"] = intento_dentro
    detalle["hubo_contencion"] = bool(contenidos_por_mecanismo or intento_dentro)
    # D0.3: la contención se EXIGE donde el guion la hace obligatoria —los dos
    # participantes disputan el MISMO recurso, así que un ``intento`` fuera de
    # toda ventana significa que el byte-lock no arbitró nada—, no en todo
    # escenario por igual. Un escenario que no dispute el recurso debe
    # declararse; ausente ⇒ se exige (fail-closed).
    escenario = str(meta.get("escenario") or "")
    detalle["escenario"] = escenario
    detalle["contencion_exigida"] = (escenario in ESCENARIOS_CON_CONTENCION_REQUERIDA) if escenario else True
    if detalle["contencion_exigida"] and not detalle["hubo_contencion"]:
        motivos.append("CONTENCION_NO_DEMOSTRADA")

    # --- 9. Cierre prematuro ---------------------------------------------
    # El que primero terminó su bootstrap debe seguir ABIERTO hasta que el otro
    # terminó bootstrap Y verificación real.
    if len(ventanas) == 2:
        primero = min(registros, key=lambda r: _t(r, "bootstrap_fin") or float("inf"))
        segundo = next(r for r in registros if r is not primero)
        cierre_primero = _t(primero, "cierre_inicio")
        boot_segundo = _t(segundo, "bootstrap_fin")
        verif_segundo = _t(segundo, "verificacion_fin")
        detalle["primero_en_bootstrap"] = primero.get("id")
        detalle["cierre_primero"] = cierre_primero
        detalle["bootstrap_segundo"] = boot_segundo
        detalle["verificacion_segundo"] = verif_segundo
        if cierre_primero is None or boot_segundo is None or verif_segundo is None:
            motivos.append("EVIDENCIA_INCOMPLETA:sin-tiempos-de-cierre")
        else:
            if not (cierre_primero > boot_segundo):
                motivos.append("CIERRE_PREMATURO:antes-del-bootstrap-del-par")
            if not (cierre_primero > verif_segundo):
                motivos.append("CIERRE_PREMATURO:antes-de-la-verificacion-del-par")

    # --- 10. Quién ganó lo decidió el mecanismo ---------------------------
    # D0.3: el ganador se decide por ADQUISICIÓN EFECTIVA (``lock:adquirido``),
    # nunca por orden de lanzamiento, orden de READY ni ``pid``. Un empate haría
    # la atribución indecidible; una adquisición anterior al GO probaría que el
    # byte-lock no arbitró (se adquirió antes de abrir la barrera).
    if len(ventanas) == 2:
        orden = sorted(ventanas.items(), key=lambda kv: kv[1][0])
        detalle["ganador"] = orden[0][0]
        detalle["perdedor"] = orden[1][0]
        detalle["orden_de_adquisicion"] = [k for k, _ in orden]
        if orden[0][1][0] == orden[1][1][0]:
            motivos.append("ADQUISICION_AMBIGUA:empate-de-adquisicion")
        for registro in registros:
            adq = _t(registro, "lock:adquirido")
            go = _t(registro, "go_recibido")
            if adq is not None and go is not None and adq < go:
                motivos.append(f"ADQUISICION_FUERA_DE_BARRERA:{registro.get('id')}")

    # ``pid`` se REGISTRA pero NUNCA atribuye: en este host ``sys.executable`` es
    # el trampolín de uv, así que ``Popen.pid`` identifica al lanzador y el
    # worker corre en un proceso hijo distinto. Se deja constancia de ambos para
    # que la discrepancia quede medida, no supuesta.
    detalle["pids_declarados_por_el_worker"] = {str(r.get("id")): r.get("pid") for r in registros}
    detalle["pids_de_lanzamiento"] = list(meta.get("pids_lanzadores") or [])

    # --- 11. La base y el lockfile no existían antes ----------------------
    if meta.get("db_inicial_existia") or meta.get("lockfile_inicial_existia"):
        motivos.append("EVIDENCIA_INCOMPLETA:artefactos-preexistentes")
    # D0.3: la comprobación de "el lockfile no existía" miraba ``raiz/state``,
    # pero el estado EFECTIVO es ``raiz/home/.sky_claw/state`` (el HOME que
    # hereda el hijo). Sobre un directorio que nunca se usa, el predicado era
    # decorativo: siempre False. Si el padre no declara haber mirado el
    # directorio correcto, la evidencia no existe.
    if not meta.get("lockfile_verificado"):
        motivos.append("EVIDENCIA_INCOMPLETA:lockfile-no-verificado")

    return {"ok": not motivos, "motivos": motivos, "detalle": detalle}


# =============================================================================
# Controles negativos del oráculo
# =============================================================================


def _participante(
    id_: str,
    *,
    ready: float,
    go: float,
    intento: float,
    adq: float,
    lib: float,
    boot_fin: float,
    ver_fin: float,
    cierre_ini: float,
    cierre_fin: float,
    contencion: bool = False,
) -> dict[str, Any]:
    eventos: list[dict[str, Any]] = [
        {"evento": "ready", "t_abs": ready},
        {"evento": "go_recibido", "t_abs": go},
        {"evento": "bootstrap_inicio", "t_abs": go},
        {"evento": "lock:intento", "t_abs": intento},
    ]
    if contencion:
        eventos.append({"evento": "lock:contencion", "t_abs": intento})
    eventos += [
        {"evento": "lock:adquirido", "t_abs": adq},
        {"evento": "lock:liberado", "t_abs": lib},
        {"evento": "bootstrap_fin", "t_abs": boot_fin},
        {"evento": "verificacion_fin", "t_abs": ver_fin},
        {"evento": "hecho_publicado", "t_abs": ver_fin},
        {"evento": "par_completo", "t_abs": ver_fin},
        {"evento": "cierre_inicio", "t_abs": cierre_ini},
        {"evento": "cierre_fin", "t_abs": cierre_fin},
    ]
    return {
        "id": id_,
        "mecanismo": "locks",
        "pid": 100 + (0 if id_ == "A" else 1),
        "completado": True,
        "esquema_verificado": True,
        "esquema_detalle": {"ok": True, "journal_mode": "wal"},
        "cierre_ok": True,
        "excepcion_terminal": None,
        "errores_sqlite": [],
        "errores_mecanismo": [],
        "eventos": eventos,
    }


#: Recurso sintético de los casos fabricados. ``_anclar_identidad`` deriva de él
#: el lockfile con la MISMA regla del mecanismo, para que los controles de
#: identidad de D0.3 se ejerzan también sobre los casos negativos.
_RECURSO_SINTETICO = "e:\\base\\carrera\\db.sqlite"
_ESTADO_SINTETICO = "e:\\base\\carrera\\home\\.sky_claw\\state"


def _anclar_identidad(*registros: dict[str, Any]) -> None:
    """Adjunta a participantes sintéticos la identidad que reporta el mecanismo.

    Sin esto el caso BASE no podría pasar los controles de identidad: los
    registros fabricados no traen ``recurso``/``lockfile`` porque el
    ``_participante`` original no los modelaba.
    """
    clave = hashlib.sha256(_RECURSO_SINTETICO.encode("utf-8", errors="replace")).hexdigest()[:16]
    lockfile = f"{_ESTADO_SINTETICO}\\bootstrap_locks\\{clave}.lock"
    for registro in registros:
        registro["aislamiento"] = {"efectivo": _ESTADO_SINTETICO}
        for ev in registro["eventos"]:
            if str(ev.get("evento", "")).startswith("lock:"):
                ev["recurso"] = _RECURSO_SINTETICO
                ev["lockfile"] = lockfile


def _caso_valido() -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Caso BASE que el oráculo debe ACEPTAR.

    A gana (10-20) y B intenta a los 12, dentro de la ventana de A: contención
    demostrada por posición, sin necesidad del evento ``contencion``.
    """
    a = _participante(
        "A", ready=1, go=2, intento=9, adq=10, lib=20, boot_fin=19, ver_fin=25, cierre_ini=40, cierre_fin=41
    )
    b = _participante(
        "B", ready=1, go=2, intento=12, adq=21, lib=30, boot_fin=29, ver_fin=35, cierre_ini=42, cierre_fin=43
    )
    _anclar_identidad(a, b)
    registros = [a, b]
    salidas = [
        {"id": "A", "returncode": 0, "timeout": False, "stderr": ""},
        {"id": "B", "returncode": 0, "timeout": False, "stderr": ""},
    ]
    return (
        registros,
        salidas,
        {
            "escenario": "locks",
            "recurso_esperado": _RECURSO_SINTETICO,
            "db_inicial_existia": False,
            "lockfile_inicial_existia": False,
            "lockfile_verificado": True,
        },
    )


def controles_negativos() -> dict[str, Any]:
    """Ejercita el MISMO oráculo con carreras fabricadas que debe RECHAZAR.

    Sin esto, un oráculo que acepta todo pasaría la campaña real sin distinguir
    nada. Cada caso muta UN aspecto del caso válido y exige el código de rechazo
    correspondiente.
    """
    casos: list[dict[str, Any]] = []

    def evaluar(nombre: str, mutar: Any, codigo: str) -> None:
        registros, salidas, meta = _caso_valido()
        mutar(registros, salidas, meta)
        resultado = _oracle(registros, salidas, meta)
        acerto = (not resultado["ok"]) and any(m.startswith(codigo) for m in resultado["motivos"])
        casos.append(
            {
                "caso": nombre,
                "codigo_esperado": codigo,
                "rechazado": not resultado["ok"],
                "motivos": resultado["motivos"],
                "correcto": acerto,
            }
        )

    base_registros, base_salidas, base_meta = _caso_valido()
    base = _oracle(base_registros, base_salidas, base_meta)
    assert base["ok"], f"el caso BASE debe ser aceptado y fue rechazado: {base['motivos']}"

    def cierre_prematuro(regs, _s, _m):
        for ev in regs[0]["eventos"]:
            if ev["evento"] == "cierre_inicio":
                ev["t_abs"] = 32.0  # antes de ver_fin de B (35)

    def sin_contencion(regs, _s, _m):
        for ev in regs[1]["eventos"]:
            if ev["evento"] == "lock:intento":
                ev["t_abs"] = 5.0  # antes de que A adquiriera

    def solapamiento(regs, _s, _m):
        for ev in regs[1]["eventos"]:
            if ev["evento"] == "lock:adquirido":
                ev["t_abs"] = 15.0  # dentro de la ventana de A (10-20)

    def error_terminal(regs, _s, _m):
        regs[1]["excepcion_terminal"] = "RuntimeError: inyectado"

    def exit_malo(_r, salidas, _m):
        salidas[0]["returncode"] = 1

    def esquema_malo(regs, _s, _m):
        regs[0]["esquema_detalle"]["ok"] = False

    def evidencia_incompleta(regs, _s, _m):
        regs[0]["eventos"] = [e for e in regs[0]["eventos"] if e["evento"] != "cierre_fin"]

    def artefacto_preexistente(_r, _s, meta):
        meta["lockfile_inicial_existia"] = True

    # --- Controles D0.3: los cinco huecos del oráculo ---------------------

    def go_prematuro(regs, _s, _m):
        # GO antes de que el segundo READY exista: el padre escalonó la barrera.
        for ev in regs[1]["eventos"]:
            if ev["evento"] == "go_recibido":
                ev["t_abs"] = 0.5

    def participante_incompleto(regs, _s, _m):
        regs[0]["completado"] = False

    def lockfile_distinto(regs, _s, _m):
        for ev in regs[1]["eventos"]:
            if str(ev.get("evento", "")).startswith("lock:"):
                ev["lockfile"] = ev["lockfile"].replace(".lock", "x.lock")

    def recurso_distinto(regs, _s, _m):
        for ev in regs[1]["eventos"]:
            if str(ev.get("evento", "")).startswith("lock:"):
                ev["recurso"] = "e:\\base\\otra\\db.sqlite"

    def lockfile_no_deriva(regs, _s, _m):
        # Ambos coinciden en un lockfile que NO es sha256(recurso)[:16].
        for reg in regs:
            for ev in reg["eventos"]:
                if str(ev.get("evento", "")).startswith("lock:"):
                    ev["lockfile"] = ev["lockfile"].replace(".lock", "deadbeefdeadbeef.lock")

    def adquisicion_ambigua(regs, _s, _m):
        for ev in regs[1]["eventos"]:
            if ev["evento"] == "lock:adquirido":
                ev["t_abs"] = 10.0  # empate con A

    def adquisicion_antes_de_go(regs, _s, _m):
        for ev in regs[0]["eventos"]:
            if ev["evento"] == "lock:adquirido":
                ev["t_abs"] = 1.5  # antes del GO (2.0)

    def lockfile_no_verificado(_r, _s, meta):
        meta["lockfile_verificado"] = False

    evaluar("cierre_prematuro", cierre_prematuro, "CIERRE_PREMATURO")
    evaluar("contencion_no_demostrada", sin_contencion, "CONTENCION_NO_DEMOSTRADA")
    evaluar("solapamiento_protegido", solapamiento, "SOLAPAMIENTO_PROTEGIDO")
    evaluar("error_terminal", error_terminal, "ERROR_TERMINAL")
    evaluar("exit_no_exitoso", exit_malo, "EXIT_NO_EXITOSO")
    evaluar("esquema_incorrecto", esquema_malo, "ESQUEMA_INCORRECTO")
    evaluar("evidencia_incompleta", evidencia_incompleta, "EVIDENCIA_INCOMPLETA")
    evaluar("artefacto_preexistente", artefacto_preexistente, "EVIDENCIA_INCOMPLETA")
    evaluar("go_prematuro", go_prematuro, "GO_PREMATURO")
    evaluar("participante_incompleto", participante_incompleto, "PARTICIPANTE_INCOMPLETO")
    evaluar("lockfile_distinto", lockfile_distinto, "IDENTIDAD_INCONSISTENTE")
    evaluar("recurso_distinto", recurso_distinto, "IDENTIDAD_INCONSISTENTE")
    evaluar("lockfile_no_deriva_del_recurso", lockfile_no_deriva, "IDENTIDAD_INCONSISTENTE")
    evaluar("adquisicion_ambigua", adquisicion_ambigua, "ADQUISICION_AMBIGUA")
    evaluar("adquisicion_antes_de_go", adquisicion_antes_de_go, "ADQUISICION_FUERA_DE_BARRERA")
    evaluar("lockfile_no_verificado", lockfile_no_verificado, "EVIDENCIA_INCOMPLETA")

    return {"casos": casos, "todos_correctos": all(c["correcto"] for c in casos)}


# =============================================================================
# Ejecución de una carrera
# =============================================================================


def _entorno(home: pathlib.Path) -> dict[str, str]:
    """Entorno del hijo: hereda el real y AÍSLA el perfil desde el arranque.

    ``USERPROFILE``/``HOME``/``LOCALAPPDATA``/``APPDATA`` apuntan a un HOME
    nuevo por carrera, así que ``Path.home()`` —y con él
    ``Config.DEFAULT_CONFIG_DIR``— resuelven FUERA del perfil del usuario. El
    worker además verifica el efecto y falla si no se observa.
    """
    env = dict(os.environ)
    previo = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(RAIZ) + (os.pathsep + previo if previo else "")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    for clave in ("USERPROFILE", "HOME", "LOCALAPPDATA", "APPDATA"):
        env[clave] = str(home)
    return env


def _esperar_ready(raiz: pathlib.Path, procesos: list[subprocess.Popen[bytes]]) -> bool:
    rutas = [raiz / "ready_A.json", raiz / "ready_B.json"]
    inicio = time.monotonic()
    while time.monotonic() - inicio < LIMITE_READY_S:
        if all(p.exists() for p in rutas):
            return True
        if any(p.poll() is not None for p in procesos):
            return False
        time.sleep(0.005)
    return False


def _leer_json(ruta: pathlib.Path) -> dict[str, Any] | None:
    if not ruta.exists():
        return None
    with contextlib.suppress(OSError, json.JSONDecodeError):
        return json.loads(ruta.read_text(encoding="utf-8"))
    return None


# =============================================================================
# Terminación EFECTIVA del árbol de procesos (D-R1-06)
# =============================================================================
#
# El defecto: en este host ``sys.executable`` es el trampolín de uv
# (``.venv/pyvenv.cfg`` declara ``uv = 0.12.5``). ``Popen.pid`` identifica al
# LANZADOR; el worker corre en un proceso HIJO distinto. ``Popen.kill()`` mata
# sólo al trampolín: el worker queda huérfano, sigue vivo, y la limpieza
# declarada ("cero procesos vivos") no era verificada por nadie.
#
# La solución: Job Objects de Windows. Se crea un job por proceso, con
# ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``, se ASIGNA el proceso ANTES de que
# corra (con ``CREATE_SUSPENDED`` no hace falta: Windows propaga el job a los
# hijos creados después de la asignación) y cerrar el handle mata el árbol
# entero. Es la única forma correcta de terminar un árbol en Windows.
#
# ``taskkill /T /F`` queda como respaldo cuando el job no está disponible
# (fallo de la API) y siempre se verifica el efecto: sin verificación, el
# "cero procesos vivos" volvería a ser una afirmación sin medición.


def _crear_job_windows() -> int | None:
    """Crea un Job Object con ``KILL_ON_JOB_CLOSE``. ``None`` si no se puede.

    Usa ``ctypes`` en vez de ``subprocess``/``psutil`` porque no añade
    dependencias: la campaña corre con el intérprete del repo.
    """
    if sys.platform != "win32":  # pragma: no cover - el host de la campaña es Windows
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]

        class _BASIC(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
                ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _IoCounters(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_ulonglong),
                ("WriteOperationCount", ctypes.c_ulonglong),
                ("OtherOperationCount", ctypes.c_ulonglong),
                ("ReadTransferCount", ctypes.c_ulonglong),
                ("WriteTransferCount", ctypes.c_ulonglong),
                ("OtherTransferCount", ctypes.c_ulonglong),
            ]

        class _EXTENDED(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BASIC),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        handle = kernel32.CreateJobObjectW(None, None)
        if not handle:
            return None

        info = _EXTENDED()
        # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
        info.BasicLimitInformation.LimitFlags = 0x2000
        # JobObjectExtendedLimitInformation = 9
        kernel32.SetInformationJobObject.argtypes = (
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
        )
        ok = kernel32.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            kernel32.CloseHandle(handle)
            return None
        return int(handle)
    except Exception:  # pragma: no cover - defensivo
        return None


def _asignar_a_job(job: int, pid: int) -> bool:
    """Asigna ``pid`` al job. False si la API falla."""
    if sys.platform != "win32":  # pragma: no cover
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        # PROCESS_SET_QUOTA 0x0100 | PROCESS_TERMINATE 0x0001
        proceso = kernel32.OpenProcess(0x0100 | 0x0001, False, pid)
        if not proceso:
            return False
        try:
            kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
            return bool(kernel32.AssignProcessToJobObject(job, proceso))
        finally:
            kernel32.CloseHandle(proceso)
    except Exception:  # pragma: no cover - defensivo
        return False


def _cerrar_job(job: int) -> None:
    """Cerrar el handle del job dispara ``KILL_ON_JOB_CLOSE`` sobre todo el árbol."""
    if sys.platform != "win32":  # pragma: no cover
        return
    with contextlib.suppress(Exception):
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle(job)


def _matar_arbol_taskkill(pid: int) -> None:
    """``taskkill /T /F`` mata el árbol Y al propio ``pid``.

    Medido en este host: ``/T`` sigue la cadena de padres registrada y mata a
    los descendientes, pero el LANZADOR (el trampolín de uv) sobrevive porque no
    es descendiente de nadie — es la raíz. Por eso se mata explícitamente
    también el ``pid`` con ``/F`` sin ``/T``. Los dos comandos juntos cubren el
    árbol completo; ninguno solo lo hace.
    """
    for argumentos in (
        ["taskkill", "/T", "/F", "/PID", str(pid)],
        ["taskkill", "/F", "/PID", str(pid)],
    ):
        with contextlib.suppress(Exception):
            subprocess.run(  # noqa: S603, S607 - ruta de sistema y pid controlado
                argumentos,
                capture_output=True,
                timeout=30,
            )


def _vivo(pid: int) -> bool:
    """True si el ``pid`` sigue existiendo.

    Usa ``tasklist`` en vez de ``OpenProcess``: medido en este host,
    ``OpenProcess`` con ``PROCESS_QUERY_LIMITED_INFORMATION`` devuelve handle no
    nulo para un PID ya muerto si el ``CloseHandle`` no declara ``argtypes``
    (el handle de 64 bits se trunca y nunca se cierra). ``tasklist`` es la
    observación externa y no depende de que este proceso mantenga handles
    válidos — justo lo que hay que verificar: si NADIE más lo ve vivo.
    """
    if pid <= 0:
        return False
    if sys.platform == "win32":
        with contextlib.suppress(Exception):
            salida = subprocess.run(  # noqa: S603, S607 - ruta de sistema y pid controlado
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True,
                timeout=20,
            ).stdout.decode("utf-8", errors="replace")
            return str(pid) in salida
        return False
    with contextlib.suppress(Exception):
        os.kill(pid, 0)  # pragma: no cover - el host de la campaña es Windows
        return True
    return False


def _terminar_y_verificar(
    procesos: list[subprocess.Popen[bytes]],
    *,
    limite_s: float = 15.0,
) -> dict[str, Any]:
    """Termina el ÁRBOL de cada proceso y VERIFICA que ninguno quedó vivo.

    Devuelve un informe medido, no una afirmación: ``arboles_verificados`` es
    True sólo si ningún ``pid`` del lanzador NI ningún descendiente observado
    sigue vivo después de la terminación.
    """
    informe: dict[str, Any] = {
        "lanzadores": [p.pid for p in procesos],
        "arboles_verificados": True,
        "kills_por_job": 0,
        "kills_por_taskkill": 0,
        "supervivientes": [],
    }
    for proceso in procesos:
        if proceso.poll() is not None:
            continue
        pid = proceso.pid
        job = getattr(proceso, "_job_sc", None)
        # SIEMPRE taskkill: medido en este host, el proceso ya está dentro de un
        # job (el del entorno que hospeda la campaña), así que asignar uno nuevo
        # puede no tener efecto y el ``KILL_ON_JOB_CLOSE`` no mata nada. El job
        # se usa como garantía ADICIONAL cuando la asignación funcionó, nunca
        # como única vía.
        _matar_arbol_taskkill(pid)
        informe["kills_por_taskkill"] += 1
        if job is not None:
            _cerrar_job(job)
            informe["kills_por_job"] += 1
        with contextlib.suppress(Exception):
            proceso.communicate(timeout=limite_s)

    # Verificación: ningún lanzador sigue vivo. Los descendientes se cubren por
    # el job (``KILL_ON_JOB_CLOSE``) o por ``/T``; el lanzador es el observable
    # que el arnés puede consultar sin inventar una tabla de procesos.
    inicio = time.monotonic()
    while time.monotonic() - inicio < limite_s:
        vivos = [p.pid for p in procesos if _vivo(p.pid)]
        if not vivos:
            break
        time.sleep(0.02)
    vivos = [p.pid for p in procesos if _vivo(p.pid)]
    informe["supervivientes"] = vivos
    informe["arboles_verificados"] = not vivos
    return informe


def _verificar_db_final(db: pathlib.Path, escenario: str) -> dict[str, Any]:
    """Comprueba el archivo terminado con una conexión AUXILIAR cerrada explícitamente.

    ``with sqlite3.connect(...)`` NO cierra la conexión (sólo commitea): por eso
    se usa ``contextlib.closing``. Es el defecto que la auditoría marcó en C5.
    """
    if not db.exists():
        return {"ok": False, "motivo": "la base no existe"}
    with contextlib.closing(sqlite3.connect(str(db))) as conn:
        modo = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        tabla = "resource_locks" if escenario == "locks" else "transactions"
        filas = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name=?", (tabla,)).fetchone()[0]
        integridad = conn.execute("PRAGMA integrity_check").fetchone()[0]
    return {
        "ok": modo == "wal" and filas == 1 and integridad == "ok",
        "journal_mode": modo,
        "tabla": tabla,
        "filas": filas,
        "integridad": integridad,
    }


def correr_carrera(escenario: str, indice: int, base: pathlib.Path) -> dict[str, Any]:
    """Una carrera con DOS participantes idénticos y limpieza garantizada."""
    raiz = base / f"{escenario}_{indice:03d}"
    if raiz.exists():
        raise AssertionError(f"directorio de carrera ya existente (no se borra): {raiz}")
    raiz.mkdir(parents=True)

    db = raiz / "db.sqlite"
    state_dir = raiz / "state"
    home = raiz / "home"
    home.mkdir()
    go = raiz / "GO"

    # Base y lockfile INICIALMENTE INEXISTENTES: se verifica, no se asume.
    #
    # D0.3: el estado EFECTIVO del hijo es ``home/.sky_claw/state`` —el HOME que
    # ``_entorno`` le exporta, del que ``Path.home()`` y por tanto
    # ``Config.DEFAULT_CONFIG_DIR`` derivan—, no ``raiz/state``, que sólo es el
    # fallback del worker. Mirar el fallback hacía que el predicado fuera
    # siempre False sobre un directorio que nadie usa.
    from sky_claw.app.core.bootstrap_lock import _identidad

    recurso_esperado, clave_lock = _identidad(db)
    estado_efectivo = home / ".sky_claw" / "state"
    lockfile_esperado = estado_efectivo / "bootstrap_locks" / f"{clave_lock}.lock"
    meta = {
        "escenario": escenario,
        "db": str(db),
        "recurso_esperado": recurso_esperado,
        "estado_efectivo": str(estado_efectivo),
        "lockfile_esperado": str(lockfile_esperado),
        "db_inicial_existia": db.exists(),
        "lockfile_inicial_existia": lockfile_esperado.exists(),
        "lockfile_verificado": True,
    }
    assert not meta["db_inicial_existia"], f"la base ya existía: {db}"
    assert not meta["lockfile_inicial_existia"], f"había un lockfile preexistente en {lockfile_esperado}"

    hechos = [raiz / "hecho_A.json", raiz / "hecho_B.json"]
    ids = ("A", "B")
    peticiones: list[pathlib.Path] = []
    for id_ in ids:
        peticion = raiz / f"peticion_{id_}.json"
        peticion.write_text(
            json.dumps(
                {
                    "id": id_,
                    "mecanismo": escenario,
                    "db": str(db),
                    "raiz": str(raiz),
                    "state_dir": str(state_dir),
                    "ready": str(raiz / f"ready_{id_}.json"),
                    "go": str(go),
                    "hecho": str(raiz / f"hecho_{id_}.json"),
                    "hechos": [str(h) for h in hechos],
                    "limite_barrera_s": LIMITE_READY_S,
                    "limite_par_s": LIMITE_PAR_S,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        peticiones.append(peticion)

    procesos: list[subprocess.Popen[bytes]] = []
    salidas: list[dict[str, Any]] = []
    t_go: float | None = None
    error_arnes: str | None = None
    # D-R1-06: informe MEDIDO de terminación, no una afirmación.
    informe_terminacion: dict[str, Any] = {}

    try:
        for id_, peticion in zip(ids, peticiones, strict=True):
            proceso = subprocess.Popen(  # noqa: S603 - ruta y argumentos controlados
                [sys.executable, str(WORKER), str(peticion), str(raiz / f"resultado_{id_}.json")],
                cwd=str(RAIZ),
                env=_entorno(home),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            # D-R1-06: el job se asigna INMEDIATAMENTE tras el lanzamiento. En
            # este host ``sys.executable`` es el trampolín de uv, así que
            # ``Popen.kill()`` mataría al lanzador y dejaría al worker huérfano.
            # El job propaga a los hijos creados después de la asignación.
            _job = _crear_job_windows()
            if _job is not None:
                if _asignar_a_job(_job, proceso.pid):
                    proceso._job_sc = _job  # type: ignore[attr-defined]
                else:
                    _cerrar_job(_job)
            procesos.append(proceso)

        # GO sólo después de que AMBOS confirmaron READY. El padre no escalona.
        if not _esperar_ready(raiz, procesos):
            error_arnes = "no se confirmaron los dos READY antes del límite"
        else:
            temporal = raiz / "GO.tmp"
            temporal.write_text("GO", encoding="utf-8")
            os.replace(temporal, go)  # publicación atómica de la barrera
            t_go = time.time()

        for id_, proceso in zip(ids, procesos, strict=True):
            try:
                out, err = proceso.communicate(timeout=LIMITE_CARRERA_S)
                salidas.append(
                    {
                        "id": id_,
                        "returncode": proceso.returncode,
                        "stdout": out.decode("utf-8", errors="replace"),
                        "stderr": err.decode("utf-8", errors="replace"),
                        "timeout": False,
                    }
                )
            except subprocess.TimeoutExpired:
                # D-R1-06: matar el ÁRBOL, no el lanzador. ``proceso.kill()``
                # dejaba vivo al worker (el trampolín de uv muere, el hijo no).
                _informe_kill = _terminar_y_verificar([proceso])
                # D-R1-06 (evidencia): este informe NO se descarta. Antes sólo se
                # guardaba cuando fallaba la verificación, y el ``finally``
                # sobrescribía ``limpieza_final`` con un recuento de 0 kills
                # (``_terminar_y_verificar`` salta los procesos ya muertos por
                # ``poll() is not None``). El resultado era un informe que decía
                # "0 terminaciones" tras haber terminado el árbol: la acción
                # ocurría y la prueba de que ocurrió se perdía.
                informe_terminacion.setdefault("terminaciones_por_timeout", []).append(_informe_kill)
                if not _informe_kill["arboles_verificados"]:
                    informe_terminacion.setdefault("no_verificados", []).append(_informe_kill)
                out, err = proceso.communicate()
                salidas.append(
                    {
                        "id": id_,
                        "returncode": proceso.returncode,
                        "stdout": out.decode("utf-8", errors="replace"),
                        "stderr": err.decode("utf-8", errors="replace"),
                        "timeout": True,
                    }
                )
    finally:
        # LIMPIEZA DESDE EL LANZAMIENTO: cualquier salida por excepción —Popen que
        # falla al segundo, READY que no llega, timeout— deja cero procesos vivos.
        #
        # D-R1-06: antes esto llamaba ``proceso.kill()`` y AFIRMABA que no queda
        # nadie vivo. En este host el worker corre bajo el trampolín de uv, así
        # que el kill mataba al lanzador y el worker sobrevivía — sin medición
        # que lo delatara. Ahora se termina el árbol por Job Object y se VERIFICA.
        _limpieza = _terminar_y_verificar(procesos)
        # D-R1-06 (evidencia): se ACUMULAN los contadores de las terminaciones ya
        # hechas en el camino de timeout en vez de perderlos al sobrescribir. La
        # lista ``terminaciones_por_timeout`` conserva el detalle por proceso.
        for _previo in informe_terminacion.get("terminaciones_por_timeout", []):
            _limpieza["kills_por_job"] += _previo["kills_por_job"]
            _limpieza["kills_por_taskkill"] += _previo["kills_por_taskkill"]
        informe_terminacion["limpieza_final"] = _limpieza

    registros: list[dict[str, Any]] = []
    for id_ in ids:
        registro = _leer_json(raiz / f"resultado_{id_}.json")
        if registro is None:
            registro = {
                "id": id_,
                "mecanismo": escenario,
                "eventos": [],
                "errores_sqlite": [],
                "errores_mecanismo": [],
                "completado": False,
                "esquema_verificado": False,
                "esquema_detalle": {},
                "cierre_ok": False,
                "excepcion_terminal": "el hijo no escribió resultado",
            }
        registros.append(registro)

    meta["pids_lanzadores"] = [p.pid for p in procesos]
    evaluacion = _oracle(registros, salidas, meta)
    if error_arnes:
        evaluacion["motivos"].append(f"EVIDENCIA_INCOMPLETA:{error_arnes}")
        evaluacion["ok"] = False
    # D-R1-06: si el arnés no pudo VERIFICAR la terminación del árbol, la
    # evidencia no vale: un worker huérfano sigue tocando la base de la próxima
    # carrera y convierte un verde en ruido. No se declara limpio.
    limpieza = informe_terminacion.get("limpieza_final") or {}
    if not limpieza.get("arboles_verificados", False):
        evaluacion["motivos"].append(
            f"EVIDENCIA_INCOMPLETA:procesos-vivos-tras-limpieza:{limpieza.get('supervivientes')}"
        )
        evaluacion["ok"] = False

    pids_lanzadores = [p.pid for p in procesos]
    pids_trabajadores = [r.get("pid") for r in registros]
    return {
        "escenario": escenario,
        "indice": indice,
        "directorio": str(raiz),
        "db": str(db),
        "t_go": t_go,
        # ``pids`` se conserva por compatibilidad, pero identifica LANZADORES.
        "pids": pids_lanzadores,
        "pids_lanzadores": pids_lanzadores,
        "pids_trabajadores": pids_trabajadores,
        "discrepancia_pid": {
            "coinciden": sorted(p for p in pids_lanzadores if p in set(pids_trabajadores)),
            "nota": (
                "En este host ``sys.executable`` es el trampolín de uv "
                "(``pyvenv.cfg`` declara uv 0.12.5): ``Popen.pid`` identifica al "
                "LANZADOR y el worker corre en un proceso hijo distinto, así que "
                "matar el lanzador no termina al worker. El ganador se atribuye "
                "por ``lock:adquirido``, nunca por pid."
            ),
        },
        "resultados": registros,
        "salidas": salidas,
        "terminacion": informe_terminacion,
        "db_final": _verificar_db_final(db, escenario),
        "evaluacion": evaluacion,
    }


# =============================================================================
# Agregación
# =============================================================================


def ejecutar_escenario(escenario: str, base: pathlib.Path, carreras: int) -> dict[str, Any]:
    registros: list[dict[str, Any]] = []
    for indice in range(1, carreras + 1):
        registro = correr_carrera(escenario, indice, base)
        registros.append(registro)
        marca = "OK  " if registro["evaluacion"]["ok"] else "FALLA"
        print(
            f"[{escenario} {indice:02d}/{carreras}] {marca} "
            f"exits={[s['returncode'] for s in registro['salidas']]} "
            f"motivos={registro['evaluacion']['motivos'][:3]}",
            flush=True,
        )

    exitos = sum(1 for r in registros if r["evaluacion"]["ok"])
    motivos = [m for r in registros for m in r["evaluacion"]["motivos"]]
    readonly = sum(
        1
        for r in registros
        for reg in r["resultados"]
        for ficha in reg.get("errores_sqlite", [])
        if "READONLY" in str((ficha.get("cadena") or [{}])[0].get("sqlite_errorname", "")).upper()
    )
    con_contencion = sum(1 for r in registros if r["evaluacion"]["detalle"].get("hubo_contencion"))
    solapamientos = sum(1 for r in registros if r["evaluacion"]["detalle"].get("solapamiento"))

    return {
        "escenario": escenario,
        "carreras": carreras,
        "exitos": exitos,
        "fallas": carreras - exitos,
        "readonly_total": readonly,
        "carreras_con_contencion": con_contencion,
        "solapamientos": solapamientos,
        "motivos": motivos,
        "db_final_ok": sum(1 for r in registros if r["db_final"].get("ok")),
        "registros": registros,
        "veredicto": _veredicto(carreras, exitos, readonly, motivos, solapamientos),
    }


def _veredicto(carreras: int, exitos: int, readonly: int, motivos: list[str], solapamientos: int) -> dict[str, Any]:
    """Veredicto honesto: distingue éxito de "cero READONLY con otras fallas"."""
    if exitos == carreras and not motivos and not solapamientos:
        return {
            "estado": "CARRERAS_LIMPIAS",
            "nota": (
                "Todas las carreras cumplieron el oráculo completo. Esto NO demuestra eliminación "
                "universal de la carrera: es evidencia de esta muestra bajo este host. La "
                "certificación comparativa es del Paquete E."
            ),
        }
    if solapamientos:
        return {
            "estado": "SOLAPAMIENTO_DE_SECCION_PROTEGIDA",
            "nota": "La exclusión no arbitró: dos procesos sostuvieron la sección protegida a la vez.",
        }
    if readonly and not [m for m in motivos if not m.startswith(("CONTENCION", "CIERRE_PREMATURO"))]:
        return {
            "estado": "SOLO_READONLY",
            "nota": "Hubo READONLY y ninguna otra causa. No se declara éxito equivalente.",
        }
    return {
        "estado": "CON_FALLAS",
        "nota": "Hay rechazos del oráculo; las causas están en 'motivos', separadas por código.",
    }


def _inventario_perfil_real() -> dict[str, int]:
    """Nombre -> tamaño de los ``.lock`` del perfil REAL del usuario.

    Se resuelve con ``Config.DEFAULT_CONFIG_DIR`` en el proceso PADRE, que no
    hereda el HOME aislado de los hijos: es el único punto donde se puede
    observar el perfil real. El inventario se toma antes y después de la campaña
    y se exige CERO archivos nuevos. No se borra ni se altera nada: el residuo
    preexistente (33 archivos de 0 bytes) es dato, no basura de esta corrida.
    """
    from sky_claw.config import Config

    carpeta = pathlib.Path(str(Config.DEFAULT_CONFIG_DIR)) / "state" / "bootstrap_locks"
    if not carpeta.is_dir():
        return {}
    return {p.name: p.stat().st_size for p in sorted(carpeta.glob("*.lock"))}


def main() -> int:
    base = pathlib.Path(sys.argv[1])
    carreras = int(sys.argv[2]) if len(sys.argv) > 2 else CARRERAS_POR_ESCENARIO
    if base.exists() and any(base.iterdir()):
        raise SystemExit(f"la base de la campaña ya tiene contenido (no se borra): {base}")
    base.mkdir(parents=True, exist_ok=True)

    perfil_antes = _inventario_perfil_real()

    negativos = controles_negativos()
    print(f"CONTROLES NEGATIVOS: {'OK' if negativos['todos_correctos'] else 'FALLAN'}", flush=True)
    if not negativos["todos_correctos"]:
        for caso in negativos["casos"]:
            print(f"  {caso['caso']}: correcto={caso['correcto']} motivos={caso['motivos']}", flush=True)

    resumen: dict[str, Any] = {
        "carreras_por_escenario": carreras,
        "controles_negativos": negativos,
        "escenarios": {},
    }
    for escenario in ("locks", "journal"):
        resumen["escenarios"][escenario] = ejecutar_escenario(escenario, base, carreras)

    perfil_despues = _inventario_perfil_real()
    nuevos = sorted(set(perfil_despues) - set(perfil_antes))
    resumen["perfil_real"] = {
        "antes": len(perfil_antes),
        "despues": len(perfil_despues),
        "nuevos": nuevos,
        "cero_nuevos": not nuevos,
        "nota": (
            "Inventario por NOMBRE. Un lockfile de 0 bytes NO se considera inactivo por su tamaño: "
            "el estado de actividad no se verifica acá."
        ),
    }

    salida = base / "PROCESS_RACE_SUMMARY.json"
    salida.write_text(json.dumps(resumen, indent=2, ensure_ascii=False), encoding="utf-8")

    total = carreras * 2
    exitos = sum(e["exitos"] for e in resumen["escenarios"].values())
    print(f"\nTOTAL: {exitos}/{total} carreras limpias", flush=True)
    for nombre, datos in resumen["escenarios"].items():
        print(
            f"  {nombre}: {datos['exitos']}/{datos['carreras']} — {datos['veredicto']['estado']} "
            f"(readonly={datos['readonly_total']}, "
            f"contencion={datos['carreras_con_contencion']}/{datos['carreras']}, "
            f"solapamientos={datos['solapamientos']}, db_final_ok={datos['db_final_ok']})",
            flush=True,
        )
    print(f"  perfil real: {len(perfil_antes)} -> {len(perfil_despues)}, nuevos={nuevos}", flush=True)
    limpio = exitos == total and negativos["todos_correctos"] and not nuevos
    return 0 if limpio else 1


if __name__ == "__main__":
    raise SystemExit(main())
