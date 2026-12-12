#!/usr/bin/env python3
"""Análisis del rig de contención de LOOT brokered (2026-12).

Adaptado de ``docs/validation/2026-12-08_synthesis_hold/driver/hold_analisis_v2.py``: mismas funciones de traza,
de árbol y de criterios del Job (i)–(iv), incluida la lectura D-1 de las horas de WMI y la regla D-4 de
``TotalProcesses``. Cambia solo ``analizar``: los casos son los de LOOT (L1–L4 y cierre) según el PREREGISTRO.

Entradas: ``trace/procesos.jsonl``, ``cases/<run>.json`` (driver), ``cases/<run>-observador.json`` (observador) y
``logs/*-producto.log``. Salida: ``cases/veredictos.json``. Sin red, sin escritura fuera del paquete.
Veredictos por corrida: PASS, FAIL o INCONCLUSO (se repite, nunca cuenta como PASS).
"""

from __future__ import annotations

import json
import pathlib
import re
import sys

PACKAGE = pathlib.Path(__file__).resolve().parent.parent
CASES = PACKAGE / "cases"
LOGS = PACKAGE / "logs"
TRACE = PACKAGE / "trace" / "procesos.jsonl"
RETRASO_MAX = 3.0  # s: cota del retraso de entrega del evento WMI (D-1)
TOL = 0.25  # s: tolerancia entre el reloj del evento WMI y el de la muestra


def cargar_traza() -> tuple[list[dict], list[dict]]:
    eventos = [json.loads(linea) for linea in TRACE.read_text(encoding="utf-8-sig").splitlines() if linea.strip()]
    instancias: list[dict] = []
    por_pid: dict[int, list[dict]] = {}
    for e in sorted((e for e in eventos if e["tipo"] == "start"), key=lambda e: e["ts"]):
        inst = {"pid": e["pid"], "ppid": e["ppid"], "imagen": e["imagen"], "start": e["ts"], "stop": None, "exit": None}
        instancias.append(inst)
        por_pid.setdefault(e["pid"], []).append(inst)
    for e in sorted((e for e in eventos if e["tipo"] == "stop"), key=lambda e: e["ts"]):
        candidatas = [i for i in por_pid.get(e["pid"], []) if i["stop"] is None and i["start"] <= e["ts"] + 0.01]
        if candidatas:
            inst = max(candidatas, key=lambda i: i["start"])
            inst["stop"], inst["exit"] = e["ts"], e.get("exit_status")
    return eventos, instancias


def salud_traza(eventos: list[dict], a: float, b: float) -> list[str]:
    problemas = []
    inicio = [e for e in eventos if e["tipo"] == "inicio" and e["ts"] <= a]
    if not inicio:
        problemas.append("trazador sin 'inicio' antes de la corrida")
    if any(e["tipo"] == "fin" and a <= e["ts"] <= b for e in eventos):
        problemas.append("el trazador terminó durante la corrida")
    errores = [e for e in eventos if e["tipo"] == "error" and a - 5 <= e["ts"] <= b + 5]
    if errores:
        problemas.append(f"{len(errores)} errores del trazador en la ventana")
    marcas = sorted(e["ts"] for e in eventos if e["tipo"] == "latido" and a - 5 <= e["ts"] <= b + 5)
    if not marcas or marcas[0] > a + 5 or marcas[-1] < b - 5:
        problemas.append("latidos no cubren la ventana")
    elif any(y - x > 5 for x, y in zip(marcas, marcas[1:], strict=False)):
        problemas.append("hueco de latidos > 5 s")
    return problemas


def canario_completo(instancias: list[dict], canario: dict) -> list[str]:
    faltan = []
    for pid in canario["pids"]:
        ok = [i for i in instancias if i["pid"] == pid and canario["desde"] - 1 <= i["start"] <= canario["hasta"] + RETRASO_MAX + 1]
        if not ok or ok[0]["stop"] is None:
            faltan.append(pid)
    return [f"canario incompleto en la traza: {faltan}"] if faltan else []


def instancia_de(instancias: list[dict], pid: int, ct: float) -> dict | None:
    c = [i for i in instancias if i["pid"] == pid and -0.05 <= i["start"] - ct <= RETRASO_MAX]
    if not c:
        return None
    inst = min(c, key=lambda i: abs(i["start"] - ct))
    inst.setdefault("ct", ct)
    return inst


def cierre(instancias: list[dict], raiz: dict, excluir: set[int] | None = None) -> list[dict]:
    """Descendientes por ppid en la traza, respetando el orden temporal (descarta PID reciclado)."""
    excluir = excluir or set()
    hijos: dict[int, list[dict]] = {}
    for h in instancias:
        hijos.setdefault(h["ppid"], []).append(h)
    out, cola, vistos = [], [raiz], set()
    while cola:
        p = cola.pop()
        if id(p) in vistos:
            continue
        vistos.add(id(p))
        out.append(p)
        for h in hijos.get(p["pid"], []):
            if (h["ppid"] == p["pid"] and h["start"] >= p["start"] - RETRASO_MAX
                    and (p["stop"] is None or h["start"] <= p["stop"] + RETRASO_MAX) and h["pid"] not in excluir):
                cola.append(h)
    return out


def ini_min(i: dict) -> float:
    return i["ct"] if i.get("ct") is not None else i["start"] - RETRASO_MAX


def ini_max(i: dict) -> float:
    return i["ct"] if i.get("ct") is not None else i["start"]


def vivo_en(i: dict, ts: float) -> bool:
    """POSIBLEMENTE vivo en ts (para identidad: un PID del Job debe poder ser este proceso)."""
    return ini_min(i) <= ts + TOL and (i["stop"] is None or i["stop"] >= ts - TOL)


def seguro_vivo(i: dict, ts: float) -> bool:
    """SEGURO vivo en ts (para 'nadie afuera': solo se exige estar en el Job cuando no hay duda)."""
    return ini_max(i) + TOL <= ts and (i["stop"] is None or i["stop"] - RETRASO_MAX - TOL >= ts)


def criterios_job(obs: dict, d: list[dict], raiz: dict) -> dict:
    validas = [m for m in obs["muestras"] if m.get("job") is not None]
    r: dict = {"muestras_validas": len(validas), "invalidas": len(obs.get("invalidas", []))}
    r["i_limites"] = bool(validas) and all(
        m["job"]["kill_on_job_close"] and not m["job"]["breakaway_ok"] and not m["job"]["silent_breakaway_ok"]
        for m in validas)
    starts = sorted(ini_max(x) for x in d)
    evaluables = [m for m in validas if all(m["ts"] > ini_max(x) + TOL or m["ts"] < ini_min(x) - TOL for x in d)]
    ultima = evaluables[-1] if evaluables else None
    completas = [m for m in validas if m["job"]["total_processes"] == len(d)]
    if completas and all(m["job"]["total_processes"] <= len(d) for m in validas):
        # D-4: TotalProcesses es monótono y solo cuenta miembros; si iguala al árbol COMPLETO de la traza y ninguna
        # muestra lo supera, todo proceso del árbol entró al Job y no hubo miembros ajenos (sin depender de horas).
        r["ii_total"] = True
        r["ii_detalle"] = {"regla": "D-4 árbol completo", "total_processes": len(d), "arbol_traza": len(d),
                           "ts": completas[0]["ts"]}
    elif ultima is None or ultima["ts"] < starts[-1] + TOL:
        r["ii_total"] = None
        r["ii_detalle"] = "sin muestra evaluable posterior al último arranque del árbol"
    else:
        esperado = sum(1 for x in d if ini_max(x) <= ultima["ts"])
        r["ii_total"] = ultima["job"]["total_processes"] == esperado
        r["ii_detalle"] = {"total_processes": ultima["job"]["total_processes"], "arbol_traza": esperado,
                           "ts": ultima["ts"]}
    sin_identidad = []
    for m in validas:
        for pid in m["job"]["pids"]:
            if not any(x["pid"] == pid and vivo_en(x, m["ts"]) for x in d):
                sin_identidad.append({"ts": m["ts"], "pid": pid})
    r["iii_identidad"] = not sin_identidad
    r["iii_sin_identidad"] = sin_identidad
    en_job = [m["ts"] for m in validas if raiz["pid"] in m["job"]["pids"]]
    primero = en_job[0] if en_job else None
    fuera = []
    for x in d:
        if primero is None:
            break
        muestras = [m for m in validas if seguro_vivo(x, m["ts"])]
        if ini_max(x) < primero:
            if not any(x["pid"] in m["job"]["pids"] for m in validas if vivo_en(x, m["ts"])):
                fuera.append({**x, "motivo": "nació antes de la asignación y nunca se vio en el Job"})
            continue
        for m in muestras:
            if x["pid"] not in m["job"]["pids"]:
                fuera.append({**x, "motivo": f"vivo fuera del Job en {m['ts']}"})
                break
    r["iv_fuera"] = fuera
    r["iv_ok"] = primero is not None and not fuera
    return r


def worker_exit_confirmado(job_id: str | None) -> bool:
    if not job_id:
        return False
    patron = re.compile(r"VFS worker_exit confirmado .*job_id=" + re.escape(job_id))
    return any(patron.search(p.read_text(encoding="utf-8", errors="replace")) for p in LOGS.glob("*-producto.log"))


def es_loot(x: dict) -> bool:
    return x["imagen"].lower() == "loot.exe"


def analizar(caso: dict, eventos: list[dict], instancias: list[dict]) -> dict:
    """Criterios del PREREGISTRO §5, por caso: l1 (nominal), l2 (timeout), l3 (muerte del worker),
    l4 (muerte de MO2) y cierre (nominal tras liberar la cuarentena)."""
    run_id = caso["run_id"]
    tipo = caso["caso"]
    v: dict = {"run_id": run_id, "caso": tipo, "motivos": [], "inconcluso": []}
    obs = None
    if caso.get("observador_json"):
        p = CASES / caso["observador_json"]
        obs = json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    if obs is None:
        v["inconcluso"].append("falta el JSON del observador")
        v["veredicto"] = "INCONCLUSO"
        return v
    fin = obs.get("fin_job") or caso.get("fin_tarea_ts") or caso["desde"]
    v["inconcluso"] += salud_traza(eventos, caso["desde"], fin + 31)
    v["inconcluso"] += canario_completo(instancias, caso["canario"])
    if obs.get("invalidas"):
        v["inconcluso"].append(f"{len(obs['invalidas'])} muestras inválidas de la API del Job")
    if not obs.get("raiz"):
        v["motivos"].append("sin worker raíz observado")
        v["veredicto"] = "INCONCLUSO" if v["inconcluso"] else "FAIL"
        return v
    raiz = instancia_de(instancias, obs["raiz"]["pid"], obs["raiz"]["ct"])
    if raiz is None:
        v["inconcluso"].append("el worker raíz no aparece en la traza")
        v["veredicto"] = "INCONCLUSO"
        return v
    d = cierre(instancias, raiz)
    retrasos = []
    for x in d:
        for vv in obs.get("vistos", {}).values():
            if vv["pid"] == x["pid"] and vv.get("ct") is not None and -0.05 <= x["start"] - vv["ct"] <= RETRASO_MAX + 5:
                x["ct"] = vv["ct"]
                retrasos.append(x["start"] - vv["ct"])
    v["retraso_traza"] = {"n": len(retrasos), "min": min(retrasos, default=None), "max": max(retrasos, default=None)}
    if any(r > RETRASO_MAX for r in retrasos):
        v["inconcluso"].append(f"retraso de la traza por encima de la cota D-1 ({max(retrasos):.3f} s)")
    v["arbol"] = [{k: x[k] for k in ("pid", "ppid", "imagen", "start", "stop", "exit")} for x in d]
    loots = [x for x in d if es_loot(x)]
    v["loot_en_arbol"] = len(loots)
    cj = criterios_job(obs, d, raiz)
    v["criterios_job"] = cj
    # (vi) LOOT.exe dentro del Job: lo que esta prueba agrega a R0–R8.
    loot_en_job = [x for x in loots if any(x["pid"] in m["job"]["pids"] for m in obs["muestras"]
                                          if m.get("job") and vivo_en(x, m["ts"]))]
    v["vi_loot_visto_en_job"] = len(loot_en_job)
    if not loots:
        v["inconcluso"].append("LOOT.exe no arrancó en el árbol del worker (la corrida no ejerce lo medido)")
    elif len(loot_en_job) != len(loots):
        v["motivos"].append("(vi) LOOT.exe nunca figuró en la lista de PIDs del Job")
    if not cj["i_limites"]:
        v["motivos"].append("(i) límites del Job: falta KILL_ON_JOB_CLOSE o hay BREAKAWAY")
    if cj["ii_total"] is None:
        v["inconcluso"].append("(ii) sin muestra evaluable")
    elif not cj["ii_total"]:
        v["motivos"].append(f"(ii) TotalProcesses != árbol de la traza: {cj['ii_detalle']}")
    if not cj["iii_identidad"]:
        v["motivos"].append(f"(iii) miembros del Job sin identidad en la traza: {cj['iii_sin_identidad'][:5]}")
    if not cj["iv_ok"]:
        v["motivos"].append(f"(iv) descendientes fuera del Job: {cj['iv_fuera'][:5]}")
    fin_job = obs.get("fin_job")
    if fin_job is None:
        v["motivos"].append("(v) el Job no desapareció")
        fin_job = 1e12
    vivos = [s for s in obs.get("sobrevivientes", []) if s["vivos"]]
    if vivos:
        v["motivos"].append(f"(v) sobrevivientes del árbol: {[(s['etiqueta'], len(s['vivos'])) for s in vivos]}")
    if len(obs.get("sobrevivientes", [])) != 4:
        v["inconcluso"].append("(v) faltan instantáneas de sobrevivientes")
    if [x for x in d if x["stop"] is None or x["stop"] - RETRASO_MAX > fin_job + 2]:
        v["motivos"].append("(v) procesos del árbol sin fin antes de fin_job+2s")
    res = caso.get("resultado") or {}
    v["resultado"] = {k: res.get(k) for k in ("success", "outcome", "failure_reason", "rolled_back", "rollback_vetoed")}
    if tipo != "l4" and not worker_exit_confirmado(obs["raiz"].get("job_id")):
        v["motivos"].append("(v) sin 'VFS worker_exit confirmado' para el job en el log del producto")
    t_c = (obs.get("corte") or {}).get("ts")
    v["t_c"] = t_c
    if tipo in {"l1", "cierre"}:
        if res.get("success") is not True:
            v["motivos"].append(f"resultado no exitoso: {v['resultado']}")
    elif tipo == "l2":
        # Discriminación: LOOT tiene que haber seguido vivo hasta que el teardown lo cortó (no terminó solo).
        if not loots or any(x["stop"] is None or x["stop"] - ini_max(x) < 100 for x in loots):
            v["inconcluso"].append("L2 no discriminó: LOOT.exe terminó antes de 100 s (se repite)")
        if res.get("failure_reason") != "timeout" or res.get("rolled_back") is not True:
            v["motivos"].append(f"L2 no terminó como timeout con rollback: {v['resultado']}")
    elif tipo in {"l3", "l4"}:
        if t_c is None:
            v["motivos"].append("sin T_c registrado (el observador no ejecutó el corte)")
        else:
            if any(x["stop"] is not None and x["stop"] < t_c for x in loots):
                v["inconcluso"].append("el corte no discriminó: LOOT.exe ya había terminado (se repite)")
            if [x for x in d if ini_min(x) > t_c + 5]:
                v["motivos"].append("procesos del árbol nacieron después de T_c+5s")
            if any(x["stop"] is None or x["stop"] - RETRASO_MAX > t_c + 5 for x in loots):
                v["motivos"].append("LOOT.exe no terminó dentro de T_c+5s")
            if any(x["stop"] is None or x["stop"] - RETRASO_MAX > t_c + 30 for x in d):
                v["motivos"].append("árbol sin terminar dentro de T_c+30s")
        if res.get("success") is not False:
            v["motivos"].append(f"el resultado no reporta fallo: {v['resultado']}")
        if tipo == "l4" and res.get("rollback_vetoed") is not True:
            v["motivos"].append(f"L4 sin rollback vetado (contrato R8): {v['resultado']}")
    v["veredicto"] = "INCONCLUSO" if v["inconcluso"] else ("FAIL" if v["motivos"] else "PASS")
    return v


OBSERVADORES: set[int] = set()


def main() -> int:
    eventos, instancias = cargar_traza()
    for p in CASES.glob("*.json"):
        try:
            pid = json.loads(p.read_text(encoding="utf-8")).get("observador_pid")
        except Exception:  # noqa: BLE001
            continue
        if isinstance(pid, int):
            OBSERVADORES.add(pid)
    resultados = []
    for p in sorted(CASES.glob("*.json")):
        if p.name.endswith("-observador.json") or p.name.startswith(("proceso-", "veredictos", "l0")):
            continue
        caso = json.loads(p.read_text(encoding="utf-8"))
        if "run_id" not in caso or "desde" not in caso:
            continue
        try:
            resultados.append(analizar(caso, eventos, instancias))
        except Exception as exc:  # noqa: BLE001
            resultados.append({"run_id": caso.get("run_id"), "veredicto": "INCONCLUSO",
                               "inconcluso": [f"error del análisis: {type(exc).__name__}: {exc}"]})
    (CASES / "veredictos.json").write_text(json.dumps(resultados, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for r in resultados:
        print(f"{r['run_id']:<22} {r['veredicto']:<10} {'; '.join(r.get('motivos', []) + r.get('inconcluso', []))[:200]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
