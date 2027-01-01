"""Contrato ejecutable del inventario vivo de pendientes OODA.

El documento no es fuente canónica por sí solo: estas pruebas cruzan sus filas
con las anclas de familia que enumeran el código productivo.
"""

from __future__ import annotations

import copy
import pathlib
import re
from typing import Any

import pytest
import yaml
from scripts.vigencia_excepcion_sca import VENCE

from tests.test_borrado_recursivo import MECANISMO_DE_BORRADO, MECANISMO_DE_MEDICION
from tests.test_rollback_reconciler import (
    PRODUCTORES_DEL_NOMBRE,
    RECONCILIADORES_DE_ARRANQUE,
)
from tests.test_rollback_salida import MECANISMO_DE_ROLLBACK, MOTIVO

_RAIZ = pathlib.Path(__file__).resolve().parent.parent
_INVENTARIO = _RAIZ / "docs" / "pending_ooda_status.md"
_SOP = _RAIZ / "sky_claw" / "local" / "AGENTS.md"
_ESTADOS = {"Cerrado", "Parcial", "Abierto", "Bloqueado (rig humano)"}
_COLUMNAS = ["Ítem", "Estado", "Cerrado en", "Qué falta", "Verificado por"]
_ITEMS = frozenset(
    {
        "T-10",
        "T-11",
        "T-12",
        "T-16c",
        "T-22",
        "T-23",
        "T-24",
        "T-25",
        "T-26",
        "T-27",
        "T-28",
        "T-29",
        "T-30",
        "T-31",
        "T-32",
        *(f"U-{numero:02d}" for numero in range(1, 13)),
        *(f"F{numero}" for numero in range(1, 10)),
        "F8 USVFS",
        "Detección de enlaces",
        "Borrado recursivo",
        "Medición de árboles",
        "Fugas de lifecycle en tests",
        "Smoke real de QuickAutoClean",
        # ADR 0018: el xEdit Bridge (auditoría nativa CheckForErrors + admisión de plugins reales) está en main
        # desde #912 y tiene aceptación real (2026-11-17, 19/19 PASS) pero no tenía fila. Va al lado de QAC
        # porque el ritual «Limpiar Archivos» NO usa el bridge: son dos caminos de xEdit distintos.
        "xEdit Bridge — auditoría nativa y admisión de plugins (ADR 0018)",
        # BodySlide: PR 2 a 4c, rigs N1 y 4c, y la Activación (#1265), que levantó la barrera de producción.
        # La crónica estaba en la sección de contratos CLI, sin fila propia.
        "BodySlide — build headless con publicación al mod de salida",
        "Smokes reales restantes",
        "Residuos OODA de bajo valor",
        "Residuos de crash logging",
        "Contrato de argumentos CLI",
        "Contrato de veredicto de éxito",
        "Etapa 6 (Wrye Bash) sin build headless",
        "Etapa 6 (Wrye Bash) — vigencia del testigo durable y simetría M-04 (#866)",
        "Orden de masters sin validar",
        "Segundo parser TES4 sin gate",
        # PR-0 (fix/mo2-resolve-instance-mods-dir): la instalación del programa
        # (ModOrganizer.exe) y los datos de la instancia pueden vivir en discos
        # distintos; get_mo2_mods_path() resuelve mods/ desde la metadata de la
        # instancia. Ancla de la deuda hermanada en test_path_resolution_service.py.
        "MO2 executable path != MO2 instance base_directory",
        # #555 separó INSTALL/DATA/MODS/PROFILE en la superficie de lectura del
        # resolver; MO2Controller (launch=INSTALL, modlist/mods=DATA) y el ritual
        # grass siguen con una raíz única — deuda bloqueante issue #557.
        "MO2Controller monorraíz (grass y surface agente)",
        # Rig T5 2026-08-11 (`INFORME_T5_ARGV_DYNDOLOD_ALPHA209.md` §7.3): el preset
        # persistido de TexGen pre-llena el campo Output de la GUI y desvía las
        # escrituras fuera del root del `-o:`, aunque el argv se parsee exacto. El
        # informe lo rotula "F1"; acá lleva ID descriptivo porque `F1` ya está tomado
        # por la auditoría de resiliencia #319 (cerrado en #328).
        "Preset de TexGen desvía `OutputPath`",
        # Los dos defectos de post-check que el rig 2026-08-10 midió sobre
        # Alpha-209 y que hasta ahora no tenían fila propia: el gate `not errors`
        # rechaza todo éxito real (121 líneas `Error:` en una corrida buena) y el
        # candidato único de TexGen apunta a un directorio que no existe nunca.
        # `U-06` rozaba la completitud de la etapa 9 pero no nombraba ninguno, así
        # que ninguno tenía gate. Plan de cierre en
        # `docs/design/plans/2026-08-16-dyndolod-roadmap-v2.md`.
        "Clasificación del log de la etapa 9",
        "Candidato de salida de TexGen",
        # Los tres agujeros que destapó corregir el candidato: el gate roto los
        # contenía por accidente (TexGen fallaba SIEMPRE, así que nunca se llegaba
        # a empaquetar su salida ni a leerla desde DynDOLOD). Fila propia y no un
        # apéndice de la anterior porque son propiedades distintas —ownership del
        # namespace compartido, propiedad del staging y visibilidad en el Data
        # físico— y cada una tiene su propio conjunto de anclas.
        "Fronteras del handoff TexGen → DynDOLOD",
        # Fail-stop gate del PR #567: TexGen fallido —por proceso, excepción,
        # salida no atribuible o empaquetado roto— corta ANTES del spawn de
        # DynDOLOD, evitando 30+ min de corrida y un mod efímero que el rollback
        # retiraba.
        "DynDOLOD ya no se lanza tras una etapa TexGen fallida",
        # P2.3 (PR-2 candidato): el residuo move-aside de los ACTIVE_TARGET
        # externos se reconcilia al arrancar desde el registro durable, con el
        # legacy en su propio productor recovery-only.
        "Recovery de arranque de los ACTIVE_TARGET externos (PR-2 P2.3)",
        # PR #637: la deuda NO se cierra, se declara. `quick_auto_clean` reporta
        # `manual_pending` cuando Dawnguard entra en `cleaned`, pero ninguna
        # superficie bloquea el master hasta que el operador confirme la limpieza
        # y el handoff no sobrevive un reinicio. Anclas hermanas:
        # `test_xedit_quick_clean.py` (contraste con el texto del SOP) y
        # `test_quick_auto_clean_strategy.py` (pass-through del campo en el camino
        # de la estrategia).
        "Deuda manual de Dawnguard en QuickAutoClean (SOP `local/AGENTS.md` §2.1)",
        # PR #670 (rig P0 de #661): el P2 del runner —una segunda cancelación
        # interrumpe el cleanup de `_execute_process` antes de `close_job`— tiene
        # fila propia con dos dimensiones separadas en `Qué falta`
        # (resolution_status/evidence_status/evidence_kind). Reproducción dinámica
        # R1 cerró con su PR dedicado: el worker mutante de packaging se espera
        # a terminalidad antes de que la cancelación libere al caller. R2 cerró y
        # se mergeó en #686 (merge commit 7684c92a), que resolvió el finding 3 de
        # #592; R3 permanece abierto.
        "Runner P1 — cancelación del packaging libera al caller con el writer vivo (`RUNNER_P1_PACKAGING_CANCEL`)",
        # R2 es el finding 3 exacto de #592: FIXED por #686 y MERGED (merge commit
        # 7684c92a), así que la fila pasó de Parcial a Cerrado. #592 sigue OPEN
        # por sus otros findings. El plan canónico vive en
        # `docs/validation/2026-10-02_p0_uia_alpha209/p0b/runner-defects-plan.md`.
        "Runner P1 — packaging rechaza descendientes reparse antes de copiar (`RUNNER_P1_REPARSE_COPY`)",
        # determinista sobre flujo simulado (`test_runner_defects_p1_p2.py`) +
        # contraste AST contra el handler productivo; el plan canónico vive en
        # `docs/validation/2026-10-02_p0_uia_alpha209/p0b/runner-defects-plan.md` y
        # R1/R2 son hermanos en #592.
        "Runner P2 — doble cancelación interrumpe el cleanup (`RUNNER_P2_DOUBLE_CANCEL`)",
        # #592 finding 2 (PR #709): el packaging dejó de borrar el mod previo ANTES
        # de medir ENOSPC —ahora mide primero y sustituye bajo `DirectoryRollback`—,
        # así que este censo de inventario y los dos de familia
        # (`test_rollback_salida.py`, `test_rollback_reconciler.py`) se mueven juntos.
        # Fila "Parcial" porque #592 sigue ABIERTO por
        # sus otros findings.
        "Runner P2.2 — el packaging preserva el mod anterior ante ENOSPC y fallos de copia (`RUNNER_P2_PACKAGING_PRESERVE_PREVIOUS`, #592 finding 2)",
        # #726: el contrato de errores del dispatcher (ErrorWrapping +
        # DictResultGuard + gate) se extendió a las TRES estrategias destructivas
        # que #722 dejó fuera cuando lo cerró sólo para `generate_lods`. Fila con
        # alcance acotado a propósito: distingue el hueco MEDIDO
        # (`quick_auto_clean`, cuyo servicio no tiene el `except Exception → dict`
        # de la Regla T11) de la defensa en profundidad (Pandora y Wrye Bash, que
        # sí lo tienen), para que nadie la lea como "tres escapes demostrados".
        "Contrato de errores de las estrategias destructivas restantes (#726)",
        # #661: etapa 9 desatendida (driver UIA por build medido) y operable desde
        # Telegram. Parcial a propósito: el desatendido ya se validó en rig real
        # (2026-10-19, standalone y brokered; evidencia versionada en
        # docs/validation/2026-10-19_pr661_unattended_windows_real_rig/) y lo que queda
        # abierto son los residuales (Telegram, dynamic LOD, etapas 6–8) a adjudicar.
        "Etapa 9 desatendida y operable en remoto (#661)",
        # Fila del rig real 2026-10-19: sus dos PASS (standalone y brokered), los
        # defectos F1/F2/F3 que destapó y los residuales declarados. La evidencia está
        # commiteada en docs/validation/2026-10-19_pr661_unattended_windows_real_rig/,
        # así que la fila NO se declara como evidencia externa (`fuera del repo`).
        "Etapa 9 desatendida — defectos medidos en la corrida real 2026-10-19 (F1/F2/F3)",
        "Golden Master P7 — adaptador HITL Telegram (PR 4) y transición MO2",
        # Decisión de producto, no defecto: el botón maestro del home pre-Forge era un esqueleto
        # (#101) y el «PREPARAR JUEGO» del Forge sólo navega. Ver la fila.
        "GUI — «Preparar Juego» (secuencia completa en un clic)",
        # #997: la capa de guía del asistido (checklist, fase en vivo, cortes en criollo). Parcial hasta verla en
        # un navegador y en una corrida asistida real (rig humano).
        "Guía al operador del modo asistido de la etapa 9 (#997)",
        # PR-A del plan de Grass Cache: el embudo del modlist rechaza habilitar Grass Cache Helper NG sin
        # caché (deja Skyrim sin pasto y sin error). El resto del plan (PR B–N) queda declarado en la fila.
        "Grass Cache Helper NG: nuevas activaciones sin caché bloqueadas (PR-A grass cache)",
        # PR-H del plan de Grass Cache: manifiesto v1 cerrado, flag No Grass en xEdit (WSNOGRASS) y cobertura W.
        "Grass Cache: Manifiesto v1 cerrado y cobertura W (PR-H grass cache)",
        # PR-I del plan de Grass Cache: Fase A xEdit bajo VFS Broker sobre el clon autorizado (rig real pendiente).
        "Grass Cache: Fase A bajo VFS Broker sobre el clon (PR-I grass cache)",
        # P1-B: el ciclo de frescura del DAG (#1169..#1224, sub-PR #1225) se cierra tras la revalidación real
        # del 2026-12-19 sobre 290829ed; F-03 queda sujeta a Grass Cache (PR-N).
        "Frescura del DAG de etapas 5→9 (guards por evidencia, P0-B/P0-C/P1-C)",
        # P1-B abrió la fila de la excepción SCA de orjson (#1191); P1-D la cierra. La fila se cruza con el
        # job `security` de CI (sin su excepción) y con los locks (sin `orjson`).
        "Excepción SCA temporal de `orjson` (P1-A)",
        # Pillow 13.0.0 (extra native-parallax) tiene un aviso sin versión corregida; la fila se cierra al retirarla.
        "Excepción SCA temporal de `pillow` (CVE-2026-137940)",
        # P1-D: lo único que el lote no puede verificar desde CI es la GUI con NiceGUI 4.2.0 en Windows real.
        "GUI sobre NiceGUI 4.2.0 — validación visual en Windows real (P1-D)",
        # PR-K del plan de Grass Cache: queda pendiente el ensayo de interrupción de la publicación.
        "Grass Cache: publicación P4 por perfil (PR-K grass cache)",
        # PR-L del plan de Grass Cache: queda pendiente la comprobación visual en partida.
        "Grass Cache: estado y activación por perfil (PR-L grass cache)",
        # PR-D del plan de Grass Cache: invariante I-2 (clon sin proveedores de grass/, PR_D_RIG_PASS).
        "Grass Cache: clon sin proveedores de `grass/` (PR-D grass cache)",
        # PR-E del plan de Grass Cache: seguridad USVFS, EvidenciaI2Autenticada y HOLD por incidente (PR_E_RIG_PASS).
        "Grass Cache: seguridad de borrado USVFS y levantamiento de HOLD (PR-E grass cache)",
        # PR-M comparte el trabajo de la Forja y el agente. El diagnóstico usa los mismos INI que la generación.
        "Grass Cache: generación desatendida en la Forja y el agente (PR-M grass cache)",
    }
)


def _celdas(linea: str) -> list[str]:
    """Normaliza el espaciado exterior de una fila Markdown."""
    return [celda.strip() for celda in linea.strip().strip("|").split("|")]


def _tabla() -> dict[str, dict[str, str]]:
    """Lee la tabla de estado sin acoplarla al espaciado Markdown."""
    lineas = _INVENTARIO.read_text(encoding="utf-8").splitlines()
    inicio = next(indice for indice, linea in enumerate(lineas) if _celdas(linea) == _COLUMNAS)
    filas: dict[str, dict[str, str]] = {}
    for linea in lineas[inicio + 2 :]:
        if not linea.strip().startswith("|"):
            break
        valores = _celdas(linea)
        assert len(valores) == len(_COLUMNAS), linea
        fila = dict(zip(_COLUMNAS, valores, strict=True))
        assert fila["Ítem"] not in filas
        filas[fila["Ítem"]] = fila
    return filas


def test_la_tabla_tiene_estados_cerrados_y_anclas_externas() -> None:
    texto = _INVENTARIO.read_text(encoding="utf-8")
    filas = _tabla()

    assert {fila["Estado"] for fila in filas.values()} <= _ESTADOS
    assert "## 2.3 Zero-Trust" in texto
    assert "## Decide — recomendación de próximo frente" in texto
    assert "audits/2026-07_historial_ooda.md" in texto
    assert set(filas) == _ITEMS


_FILA_DE_661 = "Etapa 9 desatendida y operable en remoto (#661)"
_FILA_DE_DEFECTOS = "Etapa 9 desatendida — defectos medidos en la corrida real 2026-10-19 (F1/F2/F3)"


def test_la_fila_de_661_repite_el_estado_de_cada_defecto_de_la_fila_f1_f2_f3() -> None:
    """Las dos filas hablan de los MISMOS defectos del rig y no pueden contradecirse.

    La fila larga de #661 siguió llamando «defectos abiertos» a F1 y F2 (con su mecanismo viejo) cuando la fila
    F1/F2/F3 ya los declaraba implementados con la validación en rig pendiente: dos descripciones del mismo hecho
    en dos celdas que nadie comparaba. El estado vive en la fila de los defectos como pares ``Fn_FIX = …`` /
    ``Fn_RIG = …``; se enumeran de ahí (no de una lista) y la fila de #661 tiene que repetir cada par TAL CUAL,
    así que cambiar uno solo de los dos lados rompe este test.
    """
    filas = _tabla()
    estados = re.findall(r"F\d_(?:FIX|RIG) = [A-Z_]+", filas[_FILA_DE_DEFECTOS]["Qué falta"])

    assert estados, "la fila de los defectos ya no declara pares Fn_FIX / Fn_RIG: el ancla quedaría vacía"
    celda_661 = filas[_FILA_DE_661]["Qué falta"]
    sin_repetir = [estado for estado in estados if estado not in celda_661]
    assert sin_repetir == [], f"la fila de #661 no repite el estado de la fila F1/F2/F3: {sin_repetir}"
    assert "no está en `NO_FATALES_DEL_DOMINIO`" not in celda_661
    assert "aborta sin reintento" not in celda_661


def test_el_parser_tolera_espacios_exteriores_en_la_tabla() -> None:
    assert _celdas("  | Ítem | Estado | Cerrado en | Qué falta | Verificado por |   ") == _COLUMNAS


def test_u04_cerrado_con_salvedades_tras_el_smoke_real_de_pandora() -> None:
    """U-04 se cerró con el smoke real P0–P6a (Pandora 5.0.0-beta, H1 adaptada,
    contrato #1215): H5/H6 en P4 y P6a, H5 también en P1. BodySlide se había
    cerrado vía subárbol administrado por grupo; no queda ningún módulo
    clasificado ``"pendiente"``. El cierre conserva las salvedades, el finding
    de cierre normal para triage y T-27 (MO2/USVFS) abierto."""
    fila = _tabla()["U-04"]
    pendientes = {modulo for modulo, mecanismo in MECANISMO_DE_ROLLBACK.items() if mecanismo == "pendiente"}

    assert pendientes == set()
    assert set(MOTIVO) == {"sky_claw/local/tools/vramr_service.py"}
    assert fila["Estado"] == "Cerrado"
    que_falta = fila["Qué falta"]
    cerrado = fila["Cerrado en"]
    assert "T-27" in que_falta and "MO2/USVFS" in que_falta
    assert "BodySlide" not in que_falta
    assert "cierre_controller.py" in que_falta and "cierre normal" in que_falta
    assert "SKY_CLAW_GUI_EXIT_GRACE_SECONDS=0.3" in que_falta
    assert "P6a" in cerrado and "P0–P4 y P6a" in cerrado
    assert "P5 y P6b NO EJECUTADAS" in cerrado
    assert "H1 adaptada" in cerrado and "5.0.0" in cerrado and "#1215" in cerrado
    assert "docs/validation/2026-12-17_pandora_smoke_rig" in cerrado
    assert (_RAIZ / "docs" / "validation" / "2026-12-17_pandora_smoke_rig" / "RESULTADOS.md").is_file()
    assert "test_rollback_salida.py" in fila["Verificado por"]
    assert "test_pandora_service.py" in fila["Verificado por"]
    assert "test_bodyslide_lock.py" in fila["Verificado por"]
    assert "test_estado_ooda.py" in fila["Verificado por"]


def test_pandora_documenta_la_salida_administrada_sin_cerrar_el_sandbox() -> None:
    sandbox = (_RAIZ / "sky_claw" / "local" / "mo2" / "sandbox_run.py").read_text(encoding="utf-8")
    adr = (_RAIZ / "docs" / "adr" / "0005-sandbox-promocion-sincrona-hitl.md").read_text(encoding="utf-8")
    deployment = (_RAIZ / "docs" / "operations" / "deployment_standalone_usvfs.md").read_text(encoding="utf-8")

    assert "<game>/Pandora_Output" in sandbox
    assert "<game>/Pandora_Output" in adr
    assert "<juego resuelto>/Pandora_Output" in deployment
    for texto in (sandbox, adr, deployment):
        assert "USVFS" in texto
    assert "supersedida" in adr.lower()


def test_t25_nombra_t27_antes_del_rig_humano() -> None:
    fila = _tabla()["T-25"]
    que_falta = fila["Qué falta"]

    assert fila["Estado"] == "Parcial"
    assert "T-27" in que_falta
    assert que_falta.index("T-27") < que_falta.index("matriz E2E")
    assert "TECHNICAL_REVIEW_TASKS.md" in fila["Verificado por"]


def test_t27_sigue_parcial_hasta_aislar_los_mutadores_restantes() -> None:
    fila = _tabla()["T-27"]

    assert fila["Estado"] == "Parcial"
    assert "USVFS" in fila["Qué falta"]
    assert "Pandora" in fila["Qué falta"]
    assert "DynDOLOD" in fila["Qué falta"]
    assert "Wrye Bash" in fila["Qué falta"]
    assert "test_pandora_service.py" in fila["Verificado por"]


def test_u08_cerrado_se_apoya_en_el_reconciliador_enumerativo() -> None:
    fila = _tabla()["U-08"]

    assert PRODUCTORES_DEL_NOMBRE
    assert RECONCILIADORES_DE_ARRANQUE
    assert fila["Estado"] == "Cerrado"
    assert "test_rollback_reconciler.py" in fila["Verificado por"]


def test_deteccion_de_enlaces_delega_en_un_solo_modulo() -> None:
    fila = _tabla()["Detección de enlaces"]
    ancla = (_RAIZ / "tests" / "test_links.py").read_text(encoding="utf-8")

    assert 'implementan == {"sky_claw/app/security/links.py"}' in ancla
    assert fila["Estado"] == "Cerrado"
    assert "test_links.py" in fila["Verificado por"]


def test_borrado_recursivo_no_puede_cerrarse_con_modulos_pendientes() -> None:
    fila = _tabla()["Borrado recursivo"]
    pendientes = {modulo for modulo, mecanismo in MECANISMO_DE_BORRADO.items() if mecanismo == "pendiente"}

    assert not pendientes
    assert fila["Estado"] == "Cerrado"
    assert "test_borrado_recursivo.py" in fila["Verificado por"]


def _ruta_del_test_citado(nombre: str) -> pathlib.Path:
    """Resuelve un ``.py`` citado en la tabla, conservando su directorio.

    Acepta tanto el nombre pelado (``test_links.py``, que es como está citada
    hoy toda la tabla) como una ruta con subdirectorio (``bdd/test_x.py``) o con
    el prefijo ``tests/`` explícito.

    **No se colapsa a ``.name``**: quedarse con el nombre del archivo haría que
    un ``tests/test_x.py`` cualquiera satisficiera una cita de
    ``bdd/test_x.py``, y el gate diría que existe un test que no existe — el
    mismo error que este gate existe para atajar, un nivel más abajo. Con
    ``tests/bdd/`` ya en el árbol, la ruta con subdirectorio es una cita
    plausible.
    """
    ruta = pathlib.Path(nombre)
    return _RAIZ / (ruta if ruta.parts[0] == "tests" else "tests" / ruta)


def test_todo_test_citado_como_verificacion_existe() -> None:
    """Ningún ``.py`` citado en «Verificado por» puede ser un archivo inexistente.

    Una fila que se apoya en un test borrado sigue diciendo «Cerrado» y ya no la
    respalda nada: el inventario pasa de consolidar estado a inventarlo, que es
    exactamente lo que este documento existe para no hacer.

    Pasó en #415: la fila de lifecycle citaba ``test_lifecycle_de_la_sesion.py``,
    que el propio PR eliminó al cambiar de un hook defensivo al fix de raíz. Los
    gates de Python siguieron verdes —ninguno lee este documento— y lo atajó un
    revisor automático. Este test lo convierte en rojo.

    Se enumeran **todas** las filas en vez de revisar la que se acaba de tocar:
    un caso escrito a mano para la fila de hoy no ataja a la de mañana.
    """
    citados = {nombre for fila in _tabla().values() for nombre in re.findall(r"[\w/]+\.py", fila["Verificado por"])}
    faltantes = {nombre for nombre in citados if not _ruta_del_test_citado(nombre).is_file()}

    assert not faltantes, f"el inventario cita tests que no existen: {sorted(faltantes)}"


# Co-ocurrencia de "rig" y una fecha dentro de una ventana corta, **en cualquiera
# de los dos órdenes**: cubre `rig 2026-08-10`, `rig del …`, `rig, en la corrida
# del …` y también `el 2026-08-10 el rig midió …`, sin enumerar conectores a mano.
# La ventana es corta a propósito: es lo único que evita emparejar un "rig humano"
# con una fecha que vive en otra parte de la misma celda.
#
# `IGNORECASE` porque "Rig" con mayúscula inicial es lo natural al empezar una
# celda, y sin el flag esa fila no disparaba nada: evidencia de rig externa sin
# declarar, con la suite en verde. Los negativos no se alteran — no llevan fecha.
_CITA_DE_RIG_FECHADO = re.compile(
    r"\brig\b.{0,25}?\d{4}-\d{2}-\d{2}|\d{4}-\d{2}-\d{2}.{0,25}?\brig\b",
    re.IGNORECASE,
)


def _seccion_29_del_sop() -> str:
    """El texto de §2.9 y nada más.

    Leer el archivo entero deja el ancla afirmando menos de lo que su nombre
    promete: si §2.9 pierde la declaración pero la misma frase aparece en otra
    sección, el test sigue verde y el drift pasa. Se recorta desde el encabezado
    de §2.9 hasta el siguiente de nivel igual o mayor.
    """
    texto = _SOP.read_text(encoding="utf-8")
    inicio = texto.index("### 2.9 TexGen & DynDOLOD 3")
    # Se busca DESPUÉS de la línea del propio encabezado: arrancando en `inicio`,
    # el primer match del patrón es ese mismo encabezado y la sección sale vacía.
    cuerpo = texto.index("\n", inicio) + 1
    siguiente = re.search(r"^#{1,3} ", texto[cuerpo:], re.MULTILINE)
    return texto[inicio:] if siguiente is None else texto[inicio : cuerpo + siguiente.start()]


_MARCA_DE_EVIDENCIA_EXTERNA = "fuera del repo"

# Las filas que se apoyan en un informe de rig que NO está en el árbol. Igualdad
# literal en las dos direcciones: quitarle la marca a una de estas rompe el test
# aunque el patrón no la detecte, y una fila nueva que el patrón SÍ detecte rompe
# hasta que se la declare acá o se la reformule.
#
# Este conjunto es el gate; el patrón es la red. La distinción importa porque la
# propiedad "esta fila afirma un hecho de rig" NO es decidible por regex sobre
# prosa: en el PR #485 el patrón se corrigió tres veces —formato canónico, luego
# falsos positivos cruzando celdas, luego orden inverso— y cada vuelta movió el
# hueco en vez de cerrarlo. Con el conjunto congelado, el caso conocido queda
# anclado sin depender de cómo esté redactado.
_FILAS_CON_EVIDENCIA_DE_RIG_EXTERNA = frozenset(
    {
        "U-06",
        "Preset de TexGen desvía `OutputPath`",
        "Clasificación del log de la etapa 9",
        "Candidato de salida de TexGen",
        # Etapa 6: la guía de smoke resume la corrida (E1–E7), pero el informe completo y los
        # JSON crudos viven en la máquina del operador.
        "Etapa 6 (Wrye Bash) sin build headless",
        # R0 brokered 1 (rig G:): el FAIL de la primera corrida brokered real se afirma
        # en la fila, y su evidencia queda en la máquina del operador (decisión del
        # propietario, igual que la evidencia del levantamiento del HOLD).
        "F8 USVFS",
        "Etapa 6 (Wrye Bash) — vigencia del testigo durable y simetría M-04 (#866)",
        # LOOT r0_loot_1 (rig G:, 2026-11-26): el BLOCKED por F-01/F-04 se afirma en la
        # fila; el informe y la evidencia quedan en la máquina del operador.
        "Contrato de veredicto de éxito",
        # PR-D rig smoke (rig G:, 14bc306b): el informe JSON vive en G:\Tests_Agentes\ fuera del repo.
        "Grass Cache: clon sin proveedores de `grass/` (PR-D grass cache)",
        # PR-E rig R1+R2 (rig G:, a5696761c): el informe JSON vive en G:\Tests_Agentes\ fuera del repo.
        "Grass Cache: seguridad de borrado USVFS y levantamiento de HOLD (PR-E grass cache)",
        # PR-M ejercitó el flujo normal de K y L. Los registros y los JSON completos quedan en la copia de R0.
        "Grass Cache: publicación P4 por perfil (PR-K grass cache)",
        "Grass Cache: estado y activación por perfil (PR-L grass cache)",
        "Grass Cache: generación desatendida en la Forja y el agente (PR-M grass cache)",
    }
)


def test_el_patron_de_cita_de_rig_reconoce_las_variantes_que_se_escriben() -> None:
    """La red vale lo que valga su patrón, y su límite tiene que estar escrito.

    Un oráculo que solo reconoce el formato canónico deja el agujero justo donde
    importa: la fila futura que escriba la fecha con otro conector pasa sin marca y
    nadie se entera. Se enumeran las variantes que SÍ deben disparar y las frases
    de trabajo pendiente que NO, porque las dos mitades son el contrato.
    """
    afirman_un_hecho = (
        "rig 2026-08-10",
        "rig T5 2026-08-11",
        "rig del 2026-08-10",
        "rig, 2026-08-10",
        "rig de 2026-08-10",
        "rig, en la corrida del 2026-08-10, midió",
        "el 2026-08-10 el rig midió que DynDOLOD persiste el .esp",
        "Rig 2026-08-10 midió que DynDOLOD persiste el .esp",
    )
    for cita in afirman_un_hecho:
        assert _CITA_DE_RIG_FECHADO.search(cita), f"debería exigir la marca: {cita!r}"

    trabajo_pendiente = (
        "Bloqueado (rig humano)",
        "Verificar contra rig real qué severidad usa Pandora",
        "humano",
        # `rig` como SUBSTRING no es una cita de rig. Sin `\b`, "trigger" la
        # dispara y una fila que hable de triggers con fecha queda obligada a
        # declarar evidencia externa que no tiene.
        "trigger 2026-08-05",
        "2026-08-05 trigger",
    )
    for frase in trabajo_pendiente:
        assert not _CITA_DE_RIG_FECHADO.search(frase), f"no afirma un hecho de rig: {frase!r}"


def test_el_sop_declara_que_su_evidencia_de_rig_es_externa() -> None:
    """La misma regla que el inventario, en el archivo que los agentes SÍ cargan.

    `sky_claw/local/AGENTS.md` §2.9 apoya un **blocker de merge** en corridas de
    rig cuyos informes viven en la máquina del operador. Sin declararlo, un agente
    —o un maintainer— lee «Rig 2026-08-11 measured …» como hecho establecido y no
    tiene cómo auditarlo desde el árbol.

    Pasó en el PR #485, y de la peor forma: ese PR introdujo la regla, la cableó
    sobre la tabla del inventario, y en el MISMO diff escribió una cita fechada
    nueva en el SOP sin la marca. La regla propia, violada por su propio autor, en
    el commit que la creaba. Lo atajó el revisor Regression & Test Oracle.

    Se enumeran las fechas: una cita de rig con una fecha no declarada rompe el
    test hasta que se la agregue a la declaración de la sección. `_tabla()` no
    cubre este archivo —solo lee el inventario—, así que sin este ancla el SOP no
    tenía ningún gate equivalente.
    """
    texto = _seccion_29_del_sop()

    assert "Rig evidence in this section is EXTERNAL and not auditable from this repo." in texto, (
        "§2.9 dejó de declarar que su evidencia de rig es externa"
    )

    # `\brig\b` en las dos: sin los límites, «trigger 2026-08-05» se lee como cita
    # de rig y el ancla exige declarar una evidencia que no existe.
    citadas = {m.group(1) for m in re.finditer(r"\brig\b[^.\n]{0,25}?(\d{4}-\d{2}-\d{2})", texto, re.IGNORECASE)}
    citadas |= {m.group(1) for m in re.finditer(r"(\d{4}-\d{2}-\d{2})[^.\n]{0,25}?\brig\b", texto, re.IGNORECASE)}
    declaradas = {"2026-08-05", "2026-08-10", "2026-08-11"}

    assert citadas == declaradas, (
        f"el SOP cita corridas de rig fechadas que su declaración no cubre: {sorted(citadas - declaradas)}; "
        f"o declara fechas que ya no cita: {sorted(declaradas - citadas)}"
    )

    # T5-v2 (2026-09-10) cerró el gate con un informe COMMITEADO en el árbol: se
    # ancla por su ruta explícita y NO por el patrón rig+fecha, que queda reservado
    # para los informes históricos "fuera del repo". Enumerado, no muestreado: si
    # §2.9 deja de citar el informe, o el archivo deja de existir, el ancla se rompe
    # y obliga a releer el estado del gate.
    informe_t5v2 = "docs/validation/2026-09-10_t5v2_dyndolod_stage9.md"
    assert informe_t5v2 in texto, "§2.9 dejó de citar el informe commiteado del cierre T5-v2"
    assert (_RAIZ / "docs" / "validation" / "2026-09-10_t5v2_dyndolod_stage9.md").is_file(), (
        "el informe T5-v2 citado por §2.9 no existe en el árbol"
    )


def test_la_cita_de_rig_no_se_arma_cruzando_dos_celdas() -> None:
    """Dos celdas vecinas no pueden fabricar una cita que ninguna contiene.

    Uniendo las celdas con un espacio —como hacía la primera versión— un «rig» al
    final de una columna y una fecha al principio de la siguiente caen dentro de la
    ventana del patrón y producen un match espurio: la fila termina obligada a
    declarar evidencia externa que nunca citó (revisor adversarial, PR #485).
    """
    celdas = ("Bloqueado por rig", "2026-09-01 queda pendiente")

    assert not any(_CITA_DE_RIG_FECHADO.search(celda) for celda in celdas)
    assert _CITA_DE_RIG_FECHADO.search(" ".join(celdas)), (
        "si unir las celdas dejara de producir el match, este test ya no estaría "
        "probando nada y habría que revisar el patrón"
    )


def test_toda_fila_que_afirma_un_hecho_de_rig_declara_que_la_evidencia_es_externa() -> None:
    """Una corrida de rig fechada respalda una AFIRMACIÓN, y su informe no está en el árbol.

    Los informes viven en la máquina del rig operador (hallazgo del revisor Codex
    en el PR #463): un maintainer no puede auditarlos ni reproducirlos desde este
    repo. Una fila que cita una corrida fechada sin decirlo convierte el inventario
    en fuente de hechos que nadie puede verificar — justo lo que este documento
    existe para no hacer.

    Pasó en el PR #485: las dos filas nuevas de la etapa 9 llevaban la marca y
    `U-06` —que en el MISMO diff pasó a afirmar que el rig había cerrado su
    incógnita— quedó sin ella. El defecto hermano de `AGENTS.md` dentro de una sola
    tabla, y lo atajó un revisor automático.

    Se enumeran TODAS las filas: un caso escrito a mano para la que se acaba de
    tocar no ataja a la próxima. Las filas que nombran trabajo de rig PENDIENTE
    («rig humano», «rig real», sin fecha) no afirman ningún hecho y quedan fuera
    por construcción del patrón, no por una excepción escrita a mano.

    La cita se busca **celda por celda**, nunca sobre las celdas unidas: uniéndolas,
    un «rig» al final de una columna y una fecha al principio de la siguiente caían
    dentro de la ventana del patrón y disparaban un match que no existe en ninguna
    de las dos. La marca sí se acepta en cualquier celda de la fila, porque hoy
    unas la llevan en «Qué falta» y otras en «Verificado por».

    LIMITACIÓN CONOCIDA del detector, y es deliberado no taparla con vocabulario:
    el patrón reconoce la CO-OCURRENCIA de «rig» y una fecha, no distingue afirmar
    de planificar. Una fila futura que diga «correr el rig el 2026-09-01» —un plan,
    sin hecho afirmado— va a pedir la marca sin corresponderle. La respuesta
    correcta ahí es **reformular la fila**, no agregarle un «fuera del repo» que
    sería falso: no hay informe todavía. Se descartó discriminar por verbo de
    resultado («midió»/«confirmó»/…) porque es la misma trampa que este patrón ya
    tuvo una vez: una lista cerrada de conectores dejó pasar «rig del 2026-08-10»
    (PR #485), y una lista cerrada de verbos dejaría pasar «según el rig» igual.

    Por eso el patrón NO es el gate: lo es
    `_FILAS_CON_EVIDENCIA_DE_RIG_EXTERNA`, que se afirma en las dos direcciones.
    Una fila declarada tiene que llevar la marca aunque el patrón no la vea, y una
    fila que el patrón vea tiene que estar declarada. Lo que queda afuera —una fila
    nueva, con evidencia de rig, redactada de una forma que el patrón no reconozca y
    sin declarar— es el límite irreducible de medir esto sobre prosa, y está acá
    escrito en vez de disimulado detrás de una regex cada vez más larga.
    """
    filas = _tabla()

    declaradas_sin_marca = sorted(
        item
        for item in _FILAS_CON_EVIDENCIA_DE_RIG_EXTERNA
        if not any(_MARCA_DE_EVIDENCIA_EXTERNA in celda for celda in filas[item].values())
    )
    assert not declaradas_sin_marca, (
        f"estas filas se apoyan en un informe de rig fuera del repo y dejaron de declararlo: {declaradas_sin_marca}"
    )

    detectadas_sin_declarar = sorted(
        item
        for item, fila in filas.items()
        if item not in _FILAS_CON_EVIDENCIA_DE_RIG_EXTERNA
        and any(_CITA_DE_RIG_FECHADO.search(celda) for celda in fila.values())
    )
    assert not detectadas_sin_declarar, (
        "estas filas citan una corrida de rig fechada y no están declaradas en "
        f"_FILAS_CON_EVIDENCIA_DE_RIG_EXTERNA: {detectadas_sin_declarar}. Si afirman un hecho "
        "medido, declaralas y poneles la marca; si solo planifican una corrida, reformulalas."
    )


def test_los_smokes_sin_ancla_automatizable_declaran_verificacion_humana() -> None:
    filas = _tabla()

    for item in ("Smoke real de QuickAutoClean", "Smokes reales restantes"):
        assert filas[item]["Estado"] == "Bloqueado (rig humano)"
        assert filas[item]["Verificado por"] == "humano"


def test_medicion_de_arboles_se_apoya_en_el_censo_de_medidores() -> None:
    """La fila sólo cierra con un censo poblado y de vocabulario cerrado.

    El docstring anterior decía que la fila «no puede decir Cerrado con un
    medidor sin clasificar», y la aserción no verificaba eso: un medidor sin
    clasificar no está en el dict, así que no aporta ningún valor y la
    comprobación de vocabulario seguía verde. Afirmaba más de lo que probaba,
    que es el defecto que este archivo persigue.

    La cobertura —que ningún medidor quede afuera— la verifica
    ``test_borrado_recursivo.py::test_la_enumeracion_cubre_a_todo_el_que_mide_arboles``,
    que es a lo que apunta la celda «Verificado por». Acá se ata lo que sí es
    comprobable desde este archivo: que el censo no esté vacío y que todo lo
    declarado ``"sin-contraparte-que-borre"`` efectivamente no borre.
    """
    fila = _tabla()["Medición de árboles"]
    eximidos = {m for m, mecanismo in MECANISMO_DE_MEDICION.items() if mecanismo == "sin-contraparte-que-borre"}

    assert MECANISMO_DE_MEDICION
    assert set(MECANISMO_DE_MEDICION.values()) <= {"link-aware", "sin-contraparte-que-borre"}
    assert not (eximidos & set(MECANISMO_DE_BORRADO))
    assert fila["Estado"] == "Cerrado"
    assert "test_borrado_recursivo.py" in fila["Verificado por"]


def test_dyndolod_fail_stop_registrado_en_ooda() -> None:
    """DynDOLOD fail-stop gate registrado como cerrado con sus verificaciones."""
    fila = _tabla()["DynDOLOD ya no se lanza tras una etapa TexGen fallida"]
    assert fila["Estado"] == "Cerrado"
    assert "test_dyndolod_service.py" in fila["Verificado por"]
    assert "fail-stop" in fila["Verificado por"]


def test_runner_r2_reparse_copy_registrado_como_cerrado_tras_merge() -> None:
    """R2 quedó FIXED y MERGED por #686 (`7684c92a`), y el finding 3 de #592 resuelto.

    Contrato post-merge: la fila deja de ser ``Parcial``, cita el merge commit y no
    puede volver a declarar el estado pre-merge. Además el tracking conserva lo que
    NO se cerró: #592 sigue abierto por sus otros findings, y R3 —que sí tiene fix—
    quedó en ``Parcial`` (smoke de rig pendiente) con ``merge_status=MERGED`` tras #693.
    """
    fila = _tabla()["Runner P1 — packaging rechaza descendientes reparse antes de copiar (`RUNNER_P1_REPARSE_COPY`)"]
    estado = fila["Qué falta"]

    assert fila["Estado"] == "Cerrado"
    assert "#686" in fila["Cerrado en"]
    assert "7684c92a4205a2d53aa47972be126282e093cecf" in fila["Cerrado en"], (
        "la fila debe citar el merge commit, no sólo el número de PR"
    )
    assert "#592 finding 3" in fila["Cerrado en"]
    assert "resolution_status=FIXED" in estado
    assert "evidence_status=REPRODUCED" in estado
    assert "merge_status=MERGED" in estado
    assert "antes de `rmtree`, `mkdir` y `copytree`" in estado
    assert "cancel #1/#2" in estado
    assert "scan terminal" in estado
    assert "rollback/liberación de lease" in estado
    # La trazabilidad post-merge incluye las dos mejoras focales del merge.
    assert "retry" in estado, "F1: el retry acotado de inspecciones transitorias debe quedar registrado"
    assert "test_links.py" in estado, "F2: los tests directos del primitivo deben quedar registrados"
    # El límite sigue declarado: el pre-scan no es race-proof.
    assert "no se declara race-proof" in estado
    assert "entre pre-scan y `copytree`" in estado
    # #592 permanece OPEN por los demás findings (acá, su finding 2 sin tocar).
    assert "#592 sigue" in estado or "#592 permanece" in estado
    assert "finding 2" in estado
    assert "test_runner_defects_p1_p2.py" in fila["Verificado por"]
    assert "test_r2_cancel_durante_prescan_espera_terminal_y_no_muta" in fila["Verificado por"]

    # El contrato pre-merge no puede reaparecer para R2.
    for frase_obsoleta in (
        "pendiente de merge",
        "espera merge",
        "no se declara cerrado hasta merge",
        "listo para review",
    ):
        assert frase_obsoleta not in estado, f"frase pre-merge reintroducida en R2: {frase_obsoleta!r}"
        assert frase_obsoleta not in fila["Cerrado en"], f"frase pre-merge reintroducida en R2: {frase_obsoleta!r}"

    # R3 se mergeó (#693, `3e0c0670`): la fila cita el merge commit. Sigue `Parcial`
    # porque le falta el smoke runtime real en rig con MO2, que ningún test cierra.
    fila_r3 = _tabla()["Runner P2 — doble cancelación interrumpe el cleanup (`RUNNER_P2_DOUBLE_CANCEL`)"]
    assert fila_r3["Estado"] == "Parcial"
    assert "3e0c0670" in fila_r3["Cerrado en"], "la fila debe citar el merge commit de #693"
    assert "pendiente de merge" not in fila_r3["Cerrado en"]
    assert "resolution_status=FIXED" in fila_r3["Qué falta"]
    assert "evidence_status=REPRODUCED" in fila_r3["Qué falta"]
    assert "merge_status=MERGED" in fila_r3["Qué falta"]
    assert "merge_status=PENDING" not in fila_r3["Qué falta"]
    assert "smoke runtime real en rig con MO2" in fila_r3["Qué falta"], (
        "el residuo de rig no puede desaparecer al mergear"
    )


def test_runner_p22_conserva_el_previo_y_no_se_adelanta_al_merge() -> None:
    """#592 finding 2 tiene fix y evidencia, y #709 ya está mergeado.

    Mismo contrato que R2/R3: ``Parcial`` mientras ``#592`` siga abierto por sus
    otros findings, con el merge commit citado. Y los dos límites que el fix
    declara —la promoción no es atómica y no se reclama crash-safety desde
    ``Path.rename``— no pueden desaparecer de la fila: son justamente lo que
    distingue «el previo sobrevive» de «el previo nunca corrió riesgo».

    La ronda de revisión sumó un tercer hallazgo (F3, CodeRabbit P1: el descarte
    del backup necesitaba autoridad VIGENTE, no sólo la del fence). La fila tiene
    que declarar las dos mitades de ese fix —el veto fusionado con el borrado y la
    preservación de ``commit()``— y citar sus anclas, igual que F1/F2.

    El bloqueo final de integridad sumó F4: F3 propagaba el resultado a
    ``finalization_completed``, pero NADIE lo consumía, así que el runner seguía
    declarando éxito con una copia completa que ya no era atribuible a la corrida.
    La fila tiene que declarar que el fail-closed vive en el RUNNER —no en
    ``DirectoryRollback.__aexit__``, cuyo contrato best-effort queda intacto— y
    citar las anclas de los tres niveles (runner, servicio, protocolo) más M25–M28.
    """
    item = (
        "Runner P2.2 — el packaging preserva el mod anterior ante ENOSPC y fallos de copia "
        "(`RUNNER_P2_PACKAGING_PRESERVE_PREVIOUS`, #592 finding 2)"
    )
    fila = _tabla()[item]
    estado = fila["Qué falta"]

    assert fila["Estado"] == "Parcial"
    assert "74054f51" in fila["Cerrado en"], "la fila debe citar el merge commit de #709"
    assert "pendiente de merge" not in fila["Cerrado en"]
    assert "resolution_status=FIXED" in estado
    assert "evidence_status=REPRODUCED" in estado
    assert "merge_status=MERGED" in estado
    # El doc escribe la negación en mayúsculas ("NO es atómica"): se compara sin
    # distinguir caso para que una edición de estilo no rompa el ancla.
    assert "no es atómica" in estado.lower()
    assert "no se reclama crash-safety" in estado.lower()
    assert "test_runner_defects_p1_p2.py" in fila["Verificado por"]
    assert "test_592_p1_enospc_conserva_el_mod_anterior_byte_exacto" in fila["Verificado por"]
    assert "test_592_f2_perdida_de_lease_durante_la_copia_no_descarta_el_backup" in fila["Verificado por"]
    # F3: el veto fusionado con el borrado y ``commit()`` intacto.
    assert "_descartar_backup_sync" in estado
    assert "permitir_restore=True" in estado
    assert "test_592_f3_el_cleanup_no_descarta_el_backup_sin_lease_vigente" in fila["Verificado por"]
    assert "test_dir_rollback.py" in fila["Verificado por"]
    assert "test_ancla_ast_el_veto_del_descarte_esta_fusionado_con_el_borrado" in fila["Verificado por"]
    # F4: el RUNNER consume ``finalization_completed`` y no declara un éxito falso.
    assert "finalization_completed" in estado
    assert "rollback.backup" in estado
    assert "cleanup_error" in estado
    assert "el fail-closed es del RUNNER, no del protocolo" in estado
    assert "test_592_f4_el_runner_no_declara_exito_si_la_finalizacion_no_se_confirmo" in fila["Verificado por"]
    assert "test_592_f4_un_packaging_de_texgen_no_confirmado_no_habilita_el_spawn_de_dyndolod" in fila["Verificado por"]
    assert "test_592_f4_el_oserror_del_descarte_real_queda_inspeccionable_y_no_escapa" in fila["Verificado por"]
    assert "test_592_f4_la_primera_instalacion_confirma_la_finalizacion_sin_backup" in fila["Verificado por"]
    assert "test_592_f4_la_propiedad_backup_nombra_el_residuo_durante_el_move_aside" in fila["Verificado por"]
    assert "M25" in fila["Verificado por"] and "M28" in fila["Verificado por"]
    # El límite que impide vender el fix como atomicidad global del filesystem.
    assert "transacción globalmente atómica" in estado.lower()
    assert "no la del sistema de archivos" in estado.lower()
    # El barrido de mutación se extendió con la ronda F3: si la fila vuelve a
    # decir sólo M01–M18, la evidencia de F3 quedó sin declarar. Vive en la
    # columna de verificación, junto a los tests.
    assert "M19" in fila["Verificado por"] and "M24" in fila["Verificado por"]


def test_recovery_de_arranque_de_los_roots_externos_registrado_en_ooda() -> None:
    """P2.3: la fila del recovery externo cita sus anclas reales y su cierre.

    La implementación dejó de ser un candidato: #580 mergeó por squash
    (`1801a1ba`) y el rig post-PR-2 cerró T5-v2 10/10. El estado honesto es
    Cerrado, sin "DRAFT" en la fila, y la fila tiene que seguir apuntando a los
    tests que la respaldan.
    """
    fila = _tabla()["Recovery de arranque de los ACTIVE_TARGET externos (PR-2 P2.3)"]
    assert fila["Estado"] == "Cerrado"
    assert "DRAFT" not in fila["Qué falta"]
    assert "1801a1ba" in fila["Cerrado en"]
    assert "test_rollback_reconciler.py" in fila["Verificado por"]
    assert "test_dyndolod_workspace.py" in fila["Verificado por"]


# ---------------------------------------------------------------------------
# Guías de operación: el inventario y el índice no pueden ignorarlas
# ---------------------------------------------------------------------------

_OPERACIONES = _RAIZ / "docs" / "operations"

#: Las dos filas de la etapa 6. Igualdad literal: una tercera fila con el mismo prefijo rompe el
#: test hasta que se decida si también depende de la guía de smoke.
_FILAS_DE_LA_ETAPA_6 = frozenset(
    {
        "Etapa 6 (Wrye Bash) sin build headless",
        "Etapa 6 (Wrye Bash) — vigencia del testigo durable y simetría M-04 (#866)",
    }
)

_ENLACE_A_LA_GUIA_DE_SMOKE = "operations/etapa6_smoke_rig.md"


def test_toda_guia_de_smoke_de_rig_esta_citada_por_el_inventario() -> None:
    """Una guía de smoke que el inventario no cita deja el estado diciendo lo contrario de lo medido.

    Pasó con ``etapa6_smoke_rig.md`` (#878): documentó una corrida E1–E7 con resultado PASS y nada la
    enlazaba, así que ``pending_ooda_status.md`` siguió diciendo «falta únicamente el smoke en rig» y
    el estado de la etapa quedó por detrás de la evidencia. El defecto no era de redacción sino de
    estructura: una guía huérfana no tiene quién la mantenga sincronizada con el inventario.

    Se enumeran TODAS las guías ``*smoke_rig*``: una guía de smoke nueva sin cita rompe el test, en vez
    de depender de que alguien se acuerde de la fila que corresponde.
    """
    guias = sorted(ruta.name for ruta in _OPERACIONES.glob("*smoke_rig*.md"))
    assert guias, "el glob dejó de encontrar guías de smoke: el ancla ya no prueba nada"

    inventario = _INVENTARIO.read_text(encoding="utf-8")
    sin_citar = [guia for guia in guias if guia not in inventario]

    assert not sin_citar, f"guías de smoke que el inventario no cita: {sin_citar}"


def test_las_filas_de_la_etapa_6_citan_la_guia_y_declaran_lo_que_sigue_sin_validar() -> None:
    """Las filas de la etapa 6 apuntan a la guía y nombran lo que la corrida no cubrió.

    La guía es la fuente de qué escenarios pasaron y cuáles faltan: duplicar esa lista en el inventario
    es lo que lo hizo envejecer. Lo que sí tiene que decir la fila principal, porque no depende de
    ninguna repetición de la corrida, es el bridge USVFS sin validar (H-7), que es lo que impide dar la
    etapa por cerrada.
    """
    filas = _tabla()

    assert {item for item in filas if item.startswith("Etapa 6 (Wrye Bash)")} == _FILAS_DE_LA_ETAPA_6

    for item in sorted(_FILAS_DE_LA_ETAPA_6):
        celdas = " ".join(filas[item].values())
        assert _ENLACE_A_LA_GUIA_DE_SMOKE in celdas, f"{item!r} no cita la guía de smoke"

    principal = filas["Etapa 6 (Wrye Bash) sin build headless"]
    assert principal["Estado"] == "Parcial"
    assert "bridge USVFS" in principal["Qué falta"]
    assert "no validado" in principal["Qué falta"]


def test_toda_guia_de_operaciones_esta_en_el_indice_de_su_carpeta() -> None:
    """Una guía en ``docs/operations/`` que el índice no enlaza no se descubre por navegación.

    El README de la carpeta es el único índice del que cuelgan los runbooks; ``etapa6_smoke_rig.md`` y
    ``p7_golden_master_runbook.md`` existían sin entrada. Se enumera la carpeta entera en vez de
    revisar las dos que se descubrieron: una guía nueva sin enlace rompe este test.
    """
    guias = {ruta.name for ruta in _OPERACIONES.glob("*.md") if ruta.name != "README.md"}
    assert guias, "el glob dejó de encontrar guías: el ancla ya no prueba nada"

    indice = (_OPERACIONES / "README.md").read_text(encoding="utf-8")
    enlazadas = set(re.findall(r"\]\(([\w.-]+\.md)\)", indice))

    assert guias <= enlazadas, f"guías sin entrada en docs/operations/README.md: {sorted(guias - enlazadas)}"


def test_fila_golden_master_refleja_gates_reales_y_cierres() -> None:
    """La fila acotada de Golden Master declara habilitación HITL y mantiene los gates abiertos."""
    fila = _tabla()["Golden Master P7 — adaptador HITL Telegram (PR 4) y transición MO2"]
    assert fila["Estado"] == "Parcial"
    assert "#909" in fila["Cerrado en"]
    assert "#914" in fila["Cerrado en"]
    assert "TRANSPORT_ADAPTER = WIRED_AND_ENABLED" in fila["Cerrado en"]
    assert "EMISION_PRODUCTIVA_HABILITADA = True" in fila["Cerrado en"]
    assert "PRIMERA_TRANSICION_REAL = NOT_EXECUTED" in fila["Qué falta"]
    assert "#911" in fila["Qué falta"]
    assert "AMBIGUOUS" in fila["Qué falta"]
    assert "P7_A5_REAL_MO2_GO" in fila["Cerrado en"]
    assert "test_telegram_golden_master_hitl.py" in fila["Verificado por"]


# ---------------------------------------------------------------------------
# P1-B: frescura del DAG; P1-D: cierre de la excepción SCA de orjson
# ---------------------------------------------------------------------------

_FILA_DEL_DAG = "Frescura del DAG de etapas 5→9 (guards por evidencia, P0-B/P0-C/P1-C)"
_PRS_DEL_CICLO_DEL_DAG = ("#1169", "#1170", "#1177", "#1183", "#1188", "#1194", "#1218", "#1224")
#: «Verificado por» se congela por IGUALDAD, no por muestreo: una celda que perdiera (o ganara) un test
#: dejaría al inventario citando una cobertura distinta de la real sin que el ancla lo note.
_TESTS_DE_LA_FILA_DEL_DAG = frozenset(
    {
        "test_wrye_bash_guard_loot.py",
        "test_etapa6_recibo_dag.py",
        "test_synthesis_guard_dag.py",
        "test_loot_evidencia_misma_transaccion.py",
        "test_loot_frescura_flight_report.py",
        "test_stage_guard_mensajes.py",
        "test_stage9_readiness_tipado.py",
        "test_stage9_motivos_estructurados.py",
        "test_etapas_previas_lods.py",
        "test_etapa6_captura_compartida.py",
        "test_dyndolod_desatendido_remoto.py",
    }
)
_FILA_DE_ORJSON = "Excepción SCA temporal de `orjson` (P1-A)"
_FILA_VISUAL_NICEGUI = "GUI sobre NiceGUI 4.2.0 — validación visual en Windows real (P1-D)"
_WORKFLOWS = _RAIZ / ".github" / "workflows"
_LOCKS_SIN_ORJSON = ("uv.lock", "requirements.lock", "requirements-native-parallax.lock")
#: Los pasos de auditoría del job ``security``, enumerados por igualdad: un paso nuevo, uno perdido o uno
#: que sume una excepción (``--ignore-vuln``) rompe el ancla. La única autorizada es la de ``pillow`` en el
#: lock del extra, y sólo junto al paso que controla su vigencia (tests/test_excepcion_sca_pillow.py).
_PASOS_PIP_AUDIT = frozenset(
    {
        "pip-audit --strict --skip-editable -r requirements.lock",
        "pip-audit --strict --skip-editable -r requirements-native-parallax.lock --ignore-vuln CVE-2026-137940",
        "pip-audit --skip-editable -r requirements-native-parallax.lock --format json"
        " --output sca-native-parallax.json"
        " python scripts/vigencia_excepcion_sca.py sca-native-parallax.json",
        "pip-audit --strict --skip-editable -r requirements-build.lock",
    }
)
#: Toda mención de ``--ignore-vuln`` por workflow, con lo que ignora. El que no figura no admite ninguna.
_IGNORADOS_AUTORIZADOS = {"ci.yml": ["--ignore-vuln CVE-2026-137940"]}
_FILA_DE_PILLOW = "Excepción SCA temporal de `pillow` (CVE-2026-137940)"
_TESTS_DE_LA_FILA_DE_ORJSON = frozenset(
    {"test_estado_ooda.py", "test_third_party_notices_invariant.py", "test_copyleft_compliance_bundle.py"}
)


def _workflow_de_ci() -> dict[str, Any]:
    """El workflow real de CI, parseado (no se busca texto suelto)."""
    return yaml.safe_load((_WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))


def _violacion_de_verificado_por(fila: dict[str, str], esperados: frozenset[str]) -> str | None:
    """Compara por igualdad los ``.py`` citados en «Verificado por» con los esperados (None = conforme)."""
    citados = set(re.findall(r"[\w/]+\.py", fila["Verificado por"]))
    if citados == esperados:
        return None
    return f"«Verificado por» difiere: faltan {sorted(esperados - citados)}, sobran {sorted(citados - esperados)}"


def test_la_fila_del_dag_registra_el_ciclo_completo_y_su_cierre_con_salvedades() -> None:
    """La fila del DAG nombra cada PR del ciclo, el cierre de D4 y la revalidación real del 2026-12-19.

    Se enumeran los PRs del ciclo: una fila que perdiera uno volvería a dejar al inventario por detrás del
    código. Tras #1224 (incluido el sub-PR #1225) y la revalidación real del 2026-12-19 sobre 290829ed,
    F-01/G5, F-02/G2, F-08/G9 y D4 pasaron; la fila pasa a ``Cerrado`` dejando únicamente la salvedad
    F-03 (sujeta a Grass Cache, PR-N) y el backlog aparte.
    """
    fila = _tabla()[_FILA_DEL_DAG]

    assert fila["Estado"] == "Cerrado"
    faltantes = [pr for pr in _PRS_DEL_CICLO_DEL_DAG if pr not in fila["Cerrado en"]]
    assert not faltantes, f"la fila del DAG no registra: {faltantes}"

    que_falta = fila["Qué falta"]
    # D4 está cerrado: la etapa 6 se evalúa con la captura del llamador, en los DOS llamadores.
    assert "D4" not in que_falta
    cerrado = fila["Cerrado en"]
    assert "D4" in cerrado and "evaluar_etapa6" in cerrado and "`captura`" in cerrado
    assert "etapas_previas_lods.py" in cerrado and "synthesis_service.py" in cerrado
    assert "#1224" in cerrado and "#1225" in cerrado and "RAIZ_FALTANTE_ETAPA6" in cerrado
    assert "2026-12-19" in cerrado and "290829ed" in cerrado
    assert "docs/validation/2026-12-19_dag_frescura_5_9_revalidacion" in cerrado
    assert (_RAIZ / "docs" / "validation" / "2026-12-19_dag_frescura_5_9_revalidacion" / "RESULTADOS.md").is_file()
    # Salvedades vigentes: F-03 (etapa 8 sólo visibilidad) y backlog separado.
    assert "F-03" in que_falta and "Grass Cache" in que_falta
    assert "F-04/G1" in que_falta and "F-05" in que_falta
    assert "G3" in que_falta and "G4" in que_falta and "G6" in que_falta
    assert "F-01/G5" not in que_falta and "F-02/G2" not in que_falta and "F-08/G9" not in que_falta

    assert _violacion_de_verificado_por(fila, _TESTS_DE_LA_FILA_DEL_DAG) is None


def _pasos_de_auditoria(workflow: dict[str, Any]) -> list[str]:
    """Los ``run`` del job ``security`` que invocan ``pip-audit``, normalizados a un espacio."""
    pasos = workflow["jobs"]["security"].get("steps") or []
    corridas = [" ".join(str(paso.get("run", "")).split()) for paso in pasos]
    return [corrida for corrida in corridas if "pip-audit" in corrida and not corrida.startswith("pip install")]


def _violaciones_del_cierre_de_orjson(
    fila: dict[str, str], workflow: dict[str, Any], textos_de_workflows: dict[str, str]
) -> list[str]:
    """Contrasta el cierre de la fila de orjson con el CI real (vacía = conforme).

    La propiedad: *la excepción está retirada sólo si NINGÚN paso de auditoría la conserva*. Por eso los
    pasos se enumeran por igualdad y se revisa el texto de TODOS los workflows, no sólo el job ``security``.
    La excepción de ``pillow`` es otra y está enumerada aparte: cualquier aviso distinto rompe el ancla.
    """
    errores: list[str] = []
    if fila["Estado"] != "Cerrado":
        errores.append(f"la fila de orjson debe estar Cerrado: {fila['Estado']!r}")
    for marca in ("#1191", "P1-D", "meteorjson", "nicegui"):
        if marca not in fila["Cerrado en"]:
            errores.append(f"«Cerrado en» no nombra {marca!r}")
    if fila["Qué falta"] != "—":
        errores.append(f"«Qué falta» de una fila cerrada debe ser '—': {fila['Qué falta']!r}")
    violacion = _violacion_de_verificado_por(fila, _TESTS_DE_LA_FILA_DE_ORJSON)
    if violacion is not None:
        errores.append(violacion)

    env = workflow["jobs"]["security"].get("env") or {}
    if env:
        errores.append(f"el job security conserva variables de excepción: {sorted(env)}")
    pasos = _pasos_de_auditoria(workflow)
    if sorted(pasos) != sorted(_PASOS_PIP_AUDIT) or len(pasos) != len(_PASOS_PIP_AUDIT):
        errores.append(f"pasos de pip-audit distintos de los esperados: {pasos}")
    for nombre, texto in sorted(textos_de_workflows.items()):
        ignorados = re.findall(r"--ignore-vuln\S*(?:[ \t]+\S+)?", texto)
        if ignorados != _IGNORADOS_AUTORIZADOS.get(nombre, []) or "ORJSON_SCA" in texto:
            errores.append(f"{nombre} conserva una excepción SCA no autorizada: {ignorados}")
    return errores


def _textos_de_workflows() -> dict[str, str]:
    return {ruta.name: ruta.read_text(encoding="utf-8") for ruta in sorted(_WORKFLOWS.glob("*.y*ml"))}


def test_la_excepcion_de_orjson_esta_cerrada_en_el_inventario_y_en_el_ci() -> None:
    """P1-D: la fila dice Cerrado y el CI audita los tres locks con ``--strict``, sin la excepción de orjson."""
    errores = _violaciones_del_cierre_de_orjson(_tabla()[_FILA_DE_ORJSON], _workflow_de_ci(), _textos_de_workflows())
    assert errores == []


def test_la_excepcion_de_pillow_esta_abierta_en_el_inventario_mientras_el_ci_la_aplique() -> None:
    """La fila declara el vencimiento que hace cumplir CI y cómo se cierra."""
    fila = _tabla()[_FILA_DE_PILLOW]
    assert fila["Estado"] == "Abierto"
    assert VENCE.isoformat() in fila["Qué falta"]
    assert (
        _violacion_de_verificado_por(fila, frozenset({"test_excepcion_sca_pillow.py", "test_estado_ooda.py"})) is None
    )


@pytest.mark.parametrize(
    ("mutacion", "fragmento"),
    [
        ("fila_parcial", "Cerrado"),
        ("fila_sin_p1d", "P1-D"),
        ("fila_con_pendiente", "Qué falta"),
        ("fila_sin_test", "Verificado por"),
        ("ci_con_env", "variables de excepción"),
        ("ci_con_ignore", "pasos de pip-audit"),
        ("ci_sin_un_lock", "pasos de pip-audit"),
        ("ci_paso_duplicado", "pasos de pip-audit"),
        ("ci_otro_aviso_en_el_extra", "pasos de pip-audit"),
        ("ci_sin_control_de_vigencia", "pasos de pip-audit"),
        ("ci_texto_con_otro_ignore", "ci.yml conserva una excepción SCA"),
        ("otro_workflow_con_ignore", "conserva una excepción SCA"),
        ("otro_workflow_con_el_ignore_de_pillow", "release.yml conserva una excepción SCA"),
    ],
)
def test_el_ancla_del_cierre_de_orjson_detecta_cada_desvio(mutacion: str, fragmento: str) -> None:
    """Cada desvío, del inventario o del CI, rompe el ancla (el caso real está en verde arriba)."""
    fila = dict(_tabla()[_FILA_DE_ORJSON])
    workflow = copy.deepcopy(_workflow_de_ci())
    textos = _textos_de_workflows()
    pasos = workflow["jobs"]["security"]["steps"]
    if mutacion == "fila_parcial":
        fila["Estado"] = "Parcial"
    elif mutacion == "fila_sin_p1d":
        fila["Cerrado en"] = fila["Cerrado en"].replace("P1-D", "un lote aparte")
    elif mutacion == "fila_con_pendiente":
        fila["Qué falta"] = "Retirar la excepción"
    elif mutacion == "fila_sin_test":
        fila["Verificado por"] = "`test_estado_ooda.py`"
    elif mutacion == "ci_con_env":
        workflow["jobs"]["security"]["env"] = {"ORJSON_SCA_IGNORE_VULNS": "PYSEC-2026-4403"}
    elif mutacion == "ci_con_ignore":
        paso = next(p for p in pasos if str(p.get("run", "")).endswith("-r requirements.lock"))
        paso["run"] = str(paso["run"]) + " --ignore-vuln PYSEC-2026-4403"
    elif mutacion == "ci_sin_un_lock":
        workflow["jobs"]["security"]["steps"] = [
            p for p in pasos if "requirements-build.lock" not in str(p.get("run", ""))
        ]
    elif mutacion == "ci_paso_duplicado":
        pasos.append(copy.deepcopy(next(p for p in pasos if str(p.get("run", "")).endswith("-r requirements.lock"))))
    elif mutacion == "ci_otro_aviso_en_el_extra":
        paso = next(p for p in pasos if "--ignore-vuln" in str(p.get("run", "")))
        paso["run"] = str(paso["run"]) + " --ignore-vuln CVE-2099-1"
    elif mutacion == "ci_sin_control_de_vigencia":
        workflow["jobs"]["security"]["steps"] = [p for p in pasos if "vigencia" not in str(p.get("run", ""))]
    elif mutacion == "ci_texto_con_otro_ignore":
        textos["ci.yml"] += "\n# --ignore-vuln CVE-2099-1\n"
    elif mutacion == "otro_workflow_con_el_ignore_de_pillow":
        textos["release.yml"] = "run: pip-audit --strict --ignore-vuln CVE-2026-137940"
    elif mutacion == "otro_workflow_con_ignore":
        textos["release.yml"] = "run: pip-audit --strict --ignore-vuln PYSEC-2026-4403"

    errores = _violaciones_del_cierre_de_orjson(fila, workflow, textos)
    assert any(fragmento in error for error in errores), (mutacion, errores)


@pytest.mark.parametrize("lock", _LOCKS_SIN_ORJSON)
def test_ningun_lock_resuelve_orjson(lock: str) -> None:
    """La excepción se retiró porque ``orjson`` ya no se instala: ningún lock puede volver a traerlo."""
    texto = (_RAIZ / lock).read_text(encoding="utf-8")
    assert re.search(r"(?im)^(orjson==|name = \"orjson\")", texto) is None
    assert re.search(r"(?im)^(meteorjson==|name = \"meteorjson\")", texto) is not None


def test_la_fila_visual_de_nicegui_cerrada_en_windows_real() -> None:
    """P1-D se cerró con el smoke visual real del 2026-12-17 (GUI vía `python -m sky_claw`;
    no se ejecutó el `.exe` empaquetado). Las salvedades aceptadas quedan registradas."""
    fila = _tabla()[_FILA_VISUAL_NICEGUI]
    cerrado = fila["Cerrado en"]
    assert fila["Estado"] == "Cerrado"
    assert "P1-D" in cerrado and "4.2.0" in cerrado
    assert "docs/validation/2026-12-17_nicegui_4_2_0" in cerrado
    assert "salvedades" in cerrado.lower()
    assert "9 WARNING" in cerrado and "nicegui.js" in cerrado
    assert "Abrir la GUI" not in fila["Qué falta"]
    assert "humano" in fila["Verificado por"]
    assert "test_estado_ooda.py" in fila["Verificado por"]
    assert (_RAIZ / "docs" / "validation" / "2026-12-17_nicegui_4_2_0" / "RESULTADOS.md").is_file()


@pytest.mark.parametrize("quitado", sorted(_TESTS_DE_LA_FILA_DEL_DAG))
def test_la_fila_del_dag_sin_uno_de_sus_tests_rompe_el_ancla(quitado: str) -> None:
    """Quitar cualquiera de los nueve tests de la celda (o agregar uno ajeno) rompe la igualdad."""
    fila = dict(_tabla()[_FILA_DEL_DAG])
    fila["Verificado por"] = fila["Verificado por"].replace(f"`{quitado}`", "")
    assert quitado in (_violacion_de_verificado_por(fila, _TESTS_DE_LA_FILA_DEL_DAG) or "")

    fila = dict(_tabla()[_FILA_DEL_DAG])
    fila["Verificado por"] += ", `test_ajeno.py`"
    assert "test_ajeno.py" in (_violacion_de_verificado_por(fila, _TESTS_DE_LA_FILA_DEL_DAG) or "")


def test_decide_ya_no_tiene_deuda_con_vencimiento() -> None:
    """Cerrado P1-D, «Decide» no puede seguir anunciando el vencimiento de la excepción de orjson."""
    texto = _INVENTARIO.read_text(encoding="utf-8")
    decide = texto[texto.index("## Decide — recomendación de próximo frente") :]

    assert "P1-D" in decide
    assert "2027-01-31" in decide  # se nombra la fecha que se evitó, no una vigente
    assert "deuda con vencimiento:**" not in decide
    assert _FILA_VISUAL_NICEGUI in " ".join(decide.split())
