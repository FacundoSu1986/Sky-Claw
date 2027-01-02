# OODA — inventario vivo de pendientes

> **Audiencia:** maintainers, reviewers y agentes.
>
> **Estado:** Parcial.
>
> **Fuentes canónicas:** código y tests del árbol actual; ADRs aceptados para
> decisiones; este documento únicamente consolida su estado.
>
> **Última verificación:** 2026-08-08 en la rama actual, basada en
> `origin/main` `53083c0`; los cambios posteriores de esta rama no se afirman
> integrados en `origin/main`.
>
> **Re-baseline parcial 2026-12-17 (Etapas 1–3, sobre `origin/main` `cf908ac`):** cierra
> **GUI sobre NiceGUI 4.2.0 — validación visual en Windows real (P1-D)** y **U-04** con las
> salvedades documentadas (`docs/validation/2026-12-17_nicegui_4_2_0/`,
> `docs/validation/2026-12-17_pandora_smoke_rig/`); **Frescura del DAG de etapas 5→9** sigue
> **Parcial** con la evidencia del 2026-12-17 (`docs/validation/2026-12-17_dag_frescura_5_9/`):
> F-01/G5, F-02/G2 y F-08/G9 se corrigieron en #1224 (falta revalidar en Windows + MO2 real) y F-03 queda sujeta a Grass Cache. **No** es una
> reverificación integral del resto de la tabla; T-27 (USVFS) sigue abierto.
>
> **Re-baseline parcial 2026-12-16 (P1-D, sobre `main` `2fc0d48`):** la fila «Excepción SCA temporal de
> `orjson` (P1-A)» pasa a **Cerrado** (la excepción se retiró de `ci.yml`) y se agrega la fila «GUI sobre
> NiceGUI 4.2.0 — validación visual en Windows real (P1-D)» (**Parcial**). «Decide» deja de listar la deuda
> con vencimiento. **No** es una reverificación integral del resto de la tabla.
>
> **Re-baseline parcial 2026-12-15 (P1-B, sobre `main` `f3681e6`):** registra de una sola vez el
> ciclo de frescura del DAG y la gobernanza SCA que el inventario no nombraba: agrega la fila «Frescura
> del DAG de etapas 5→9» (**Parcial**: #1169, #1170, #1177, #1183, #1188 y #1194) y la fila «Excepción
> SCA temporal de `orjson` (P1-A)» (**Parcial**: #1191, vence `2027-01-31`, cierre en el lote P1-D),
> suma #1172 a «Cerrado en» de la fila de Grass PR-I y agrega P1-D a «Decide». #1190 (reloj inyectado en
> los pasos síncronos de la suite UIA) es estabilización de tests sin deuda pendiente: se nombra acá y no
> tiene fila. Verificada por lectura del código, de `ci.yml` y de los PRs mergeados; las dos filas nuevas
> se cruzan con sus anclas en `tests/test_estado_ooda.py`. **No** es una reverificación integral del
> resto de la tabla.
>
> **Re-baseline parcial 2026-12-14 (sobre `main` `e2627ee`):** agrega exclusivamente la fila
> «BodySlide — build headless con publicación al mod de salida» (**Parcial**) y una entrada fechada en
> la crónica de BodySlide de la sección de contratos de argumentos, que terminaba en el rig del
> 2026-12-04. Verificada por lectura del código (`_CONTENCION_BODYSLIDE_VERIFICADA = False` en
> `bodyslide_service.py:66`) y de los informes de rig commiteados. **No** es una reverificación integral
> del resto de la tabla.
>
> **Re-baseline parcial 2026-12-13 (sobre `main` `240e45ee`):** agrega exclusivamente la fila
> «xEdit Bridge — auditoría nativa y admisión de plugins (ADR 0018)» (**Parcial**), que faltaba aunque
> el bridge está en `main` desde #912 y tiene aceptación real del 2026-11-17. Verificada por lectura
> del código y de la evidencia commiteada. **No** es una reverificación integral del resto de la tabla.
>
> **Re-baseline parcial 2026-12-06 (`PR-LIC-07` sobre `main` `c1ab6214`):** cubre exclusivamente
> la reactivación del workflow controlado de release (`.github/workflows/release.yml`) para ambos
> perfiles (`base` y `native-parallax`) usando `scripts/build_controlado.py`, verificación fail-closed
> del gate técnico y legal (`technical_build_valid`, `certifiable_controlled_build`, `legal_gate_passed`,
> `legal_blockers=[]`), descarga verificada por hash (`scripts/empaquetar_fuentes_copyleft.py fetch-sources`)
> y empaquetado/verificación del zip acompañante de fuentes copyleft (`pack`), firma Cosign keyless de
> ambos artefactos (`.exe` y `-compliance-sources.zip`), y cierre de `RELEASE_PUBLICATION_HOLD` en
> `THIRD_PARTY_NOTICES.md` (con hash actualizado en `manifest.json`). Mantiene `.github/workflows/ci.yml`
> sin publicar artefactos de ejecutable. **No** es una reverificación integral del resto de la tabla.
>
> **Re-baseline parcial 2026-12-06 (`PR-LIC-06` sobre `main` `fca6d9ae`):** cubre exclusivamente
> la migración de licencia del proyecto de `MIT` a `GPL-3.0-or-later` (`LICENSE`, `pyproject.toml`,
> `README.md`, `scripts/inventario_ejecutable.py`, `scripts/reconciliar_sbom.py`), aclarando que el
> ejecutable combinado `SkyClawApp.exe` concluye `GPL-3.0-only` por incluir `auto_parallax_regla.py`
> (`NOASSERTION` si hay revisiones jurídicas pendientes, incertidumbres de licencia, entradas no
> identificadas, atribuciones ambiguas, contenedores opacos o errores de esquema del inventario),
> cerrando `GPL_MIGRATION_HOLD` y documentando la *System Library Exception* de GPLv3 §1 para las
> DLLs de Windows Runtime (`THIRD_PARTY_NOTICES.md` + hash actualizado en `manifest.json`). Mantiene
> activo `RELEASE_PUBLICATION_HOLD` y no toca `.github/workflows/release.yml` ni `.github/workflows/ci.yml`
> (eso es `PR-LIC-07`). **No** es una reverificación integral del resto de la tabla.
>
> **Re-baseline parcial 2026-12-06 (`PR-LIC-05b` sobre `main` `d780eee8`):** cubre exclusivamente
> la conexión del gate SBOM (`scripts/reconciliar_sbom.py`, `scripts/build_controlado.py` y
> `.github/workflows/ci.yml`) con `licenses/third_party/manifest.json` (`--license-manifest`,
> `--profile`): concluye licencias verificadas (`FULL_TEXT_VERIFIED` + `VERIFIED_*` + SPDX válido)
> preservando `licenseDeclared` y manteniendo fail-closed ante ausencias/versiones distintas/cobertura
> pendiente, levanta la incertidumbre fija de `nicegui-vendored-frontend-assets` solo si todos los
> componentes vendorizados activos del perfil tienen `FULL_TEXT_VERIFIED` y no hay archivos bajo
> `nicegui/elements/plotly/`, y registra paquetes `REMEDIATION_REQUIRED` (LGPL/MPL) en
> `source_obligations_pending` sin bloqueante nuevo (el zip de fuentes queda en `PR-LIC-07`). No toca
> `LICENSE`, `pyproject.toml`, `.github/workflows/release.yml` ni los textos de licencia; mantiene
> `legal_certification=False`. **No** es una reverificación integral del resto de la tabla.
>
> **Re-baseline parcial 2026-12-05 (`PR-LIC-05` sobre `main` `692b257e`):** cubre exclusivamente
> la limpieza de assets GUI y el registro de decisiones del propietario para desbloquear el gate
> SBOM — imagen hero renombrada a `dragon_hero_bg.jpg` (`OWNER_DECLARED_AI_ORIGIN`),
> retiro de `parchment.png` y reemplazo de `stone_bg.png` por fondo CSS, elección `Apache-2.0` en
> `js:dompurify`/`js:mermaid`, atribución `SPDX-License-Identifier: GPL-3.0-only` en
> `auto_parallax_regla.py` (`GPL3_ONLY_ATTRIBUTED`) y cierre del bloqueante del bridge MO2 en
> `scripts/reconciliar_sbom.py`. No modifica `LICENSE`, `pyproject.toml` (eso es `PR-LIC-06`) ni
> `.github/workflows/release.yml` (eso es `PR-LIC-07`); mantiene activos `GPL_MIGRATION_HOLD` y
> `RELEASE_PUBLICATION_HOLD`. **No** es una reverificación integral del resto de la tabla.
>
> **Re-baseline parcial 2026-08-16 sobre `main` `f8e8a4f`:** cubre las filas de la
> etapa 9 de DynDOLOD y nada más —
> «Clasificación del log de la etapa 9», «Candidato de salida de TexGen», la
> corrección de `U-06`, y la fila «Preset de TexGen desvía `OutputPath`» **con su
> sección propia**, donde se corrigió el alcance de la contención del gate de
> frescura. **Todas** las referencias a línea de esas cuatro filas y de esa sección
> —incluidas las de `run_full_pipeline` y los dos call sites de
> `_package_output_as_mod`— se releyeron contra `f8e8a4f`; ninguna arrastra el
> baseline de 2026-08-08. **No** es una reverificación integral del resto de la
> tabla.
>
> **Re-baseline parcial 2026-08-30 sobre `main` `89d81ad2` (#522):** cubre exclusivamente
> las filas `T-22` y `T-24` — `prefers-reduced-motion` sobre animaciones decorativas y
> foco visible de teclado (incluyendo inputs Quasar), ancladas en
> `tests/test_gui_theme_contracts.py`. Ambas pasan a **Parcial**; no afirma el cierre
> integral de transiciones ni el inventario exhaustivo de formularios/labels. **No** es una
> reverificación integral del resto de la tabla.
>
> **Re-baseline parcial 2026-09-04 sobre `main` `c4df8ce`:** cubre exclusivamente la
> fila `F9` (Strangler Fig del composition root de `SupervisorAgent`), revalidada contra
> los PR mergeados #518, #520, #524, #526/#527, #540 y **#545** —este último ya mergeado
> por squash en `c4df8ce`, con `RecordConflictScanner` integrado en `main`
> (`sky_claw/app/orchestrator/record_conflict_scan.py`)— y contra el árbol actual de
> `sky_claw/app/orchestrator/`. Pasa de **Abierto** a **Parcial**. **No** es una
> reverificación integral del resto de la tabla.
>
> **Re-baseline parcial 2026-09-08 sobre `main` `cafea4d` (#552):** cubre
> exclusivamente la fila `F9` (cierre del Strangler Fig de *dominio* de
> `SupervisorAgent`), re-auditada contra el `main` actual con el stack de #552 ya
> mergeado (`fix(mo2): resolve mods directory from instance metadata`), que amplió
> el wiring del composition root (`mo2_install_dir` → `_make_path_resolver` →
> `PathResolutionService`) **sin** reintroducir lógica de dominio, y congelada por
> el guardrail arquitectónico de #553 (PR7). La auditoría final confirma
> `DOMAIN_LOGIC = ∅` sobre las cuatro vías de reingreso (import de
> `sky_claw.local.*`/parser, construcción de runners/analyzers/servicios de la
> composición, `self` como service-locator, y routing inline de `tool_name` en
> `dispatch_tool`), verificado por la mutation matrix M1–M16 sobre el `supervisor.py`
> mergeado. La fila `F9` pasa de **Parcial** a **Cerrado** en su eje de dominio; el
> re-baseline previo 2026-09-04 sobre `c4df8ce` queda como histórico. **No** es una
> reverificación integral del resto de la tabla.
>
> **Re-baseline parcial 2026-09-09 sobre `main` `5e5e9448` (#569):** cubre
> exclusivamente la redacción del blocker de staging externo por herramienta en
> las filas «Fronteras del handoff TexGen → DynDOLOD» y «DynDOLOD ya no se lanza
> tras una etapa TexGen fallida»: la decisión de lifecycle/ownership del work
> root externo (`external_work_root`) pasó de pendiente a documentada en
> [ADR 0011](adr/0011-dyndolod-external-work-root.md) y su
> [spec](design/specs/2026-09-09-dyndolod-external-work-root.md). **No** cierra
> el gate de aceptación de rig ni reverifica el resto de la tabla.
>
> **Re-baseline parcial 2026-09-10 sobre `main` `87706321` (#570):** cubre
> exclusivamente el cierre del gate de aceptación de rig de §2.9 (T5-v2,
> **PASS** — informe commiteado:
> [`validation/2026-09-10_t5v2_dyndolod_stage9.md`](validation/2026-09-10_t5v2_dyndolod_stage9.md)):
> la fila «Preset de TexGen desvía `OutputPath`» registra la precedencia medida
> en los dos binarios (decidir el mecanismo sigue abierto), y las filas
> «Fronteras del handoff TexGen → DynDOLOD» y «DynDOLOD ya no se lanza tras una
> etapa TexGen fallida» actualizan su blocker de staging externo: el gate de rig
> quedó cerrado y el bloqueo restante es P0. **No** es una reverificación
> integral del resto de la tabla y **no** cierra P0, PR-2, freshness ni #528.
>
> **Re-baseline parcial 2026-09-11 sobre `main` `a497fd51` (#571):** cubre
> exclusivamente el cierre de **P0** (prerrequisito de PR-2) en las filas
> «Fronteras del handoff TexGen → DynDOLOD» y «DynDOLOD ya no se lanza tras una
> etapa TexGen fallida». P0 entrega la CAPACIDAD del work root externo —
> preferencia `external_work_root`, binding v1 con creación single-winner
> cross-process, admisión con Known Folders por identificador, máquina de
> estados A–H enumerada, coordinación durable de etapa 9 y transición
> restart-only fail-closed (`sky_claw/local/tools/dyndolod_workspace.py`,
> `sky_claw/app/security/known_folders.py`) — y **no** la activa:
> `P0 CAPABILITY != PR-2 ACTIVATION`, con el `-o:` productivo verificado sin
> cambios sobre el argv real. **No** cierra PR-2 (no iniciado), ni los criterios
> 8–10 del checklist T5-v2 (sigue **PARCIAL 7/10**), ni la precedencia de
> presets, ni freshness, ni #528, ni T-PR2-23 (familia de recovery legacy, que
> pertenece a PR-2). **No** es una reverificación integral del resto de la tabla.
>
> **Re-baseline parcial 2026-09-11 sobre `main` `6dff0117` (#573):** cubre
> exclusivamente el cierre de **P2.0 — gate de ownership del root vivo**
> (bloqueante de activación de PR-2) en las filas «Fronteras del handoff
> TexGen → DynDOLOD» y «DynDOLOD ya no se lanza tras una etapa TexGen fallida».
> P2.0 agrega la mitad de la unicidad que P0.2 dejó fuera de alcance a
> propósito: la exclusividad del `WorkspaceResuelto` VIVO, no sólo la del
> registro durable. Lease larga `dyndolod-ownership-<clave>` (namespaced por
> `ResourceBinding.clave()`, identidad de owner por proceso), reutilizando
> `SnapshotTransactionLock` (heartbeat, `lease_lost`, `assert_owned`), adquirida
> dentro del boundary del lock corto y liberada en el shutdown de `AppContext`;
> `WorkspaceResuelto.assert_owned()` fail-closed para el snapshot viejo; dos
> procesos reales con cwd distinto demostrando que B rechaza OCUPADO mientras A
> conserva ownership, y readquisición tras muerte dura + expiración de lease con
> TODAS las validaciones P0 de transición intactas. **No** cierra PR-2 —P2.1
> (derivación + per-tool `-o:`), P2.2 (servicio + packaging) y P2.3 (recovery)
> siguen NO IMPLEMENTADOS, el `-o:` productivo no cambió—, ni los criterios
> 8–10 del checklist T5-v2 (**PARCIAL 7/10**), ni la precedencia de presets, ni
> freshness, ni #528 (draft preservado, no integrado), ni T-PR2-23. **No** es
> una reverificación integral del resto de la tabla.
>
> **Re-baseline parcial 2026-09-11 sobre `main` `c000dc4d` (#578) — P2.1
> CANDIDATO (rama `feat/dyndolod-pr2-external-staging`, PR-2 DRAFT):** cubre
> exclusivamente la **derivación y el modelo de outputs externos** de P2.1 en
> `sky_claw/local/tools/output_targets.py` y `dyndolod_runner.py`. El layout
> productivo pasa a
> `external_work_root/DynDOLOD/{TexGen,DynDOLOD}`: TexGen y DynDOLOD reciben
> ``-o:`` a subroots EXCLUSIVOS y hermanos (nunca la familia, nunca el root del
> juego), `DynDOLODConfig` deja de derivar de ``game_path`` y toma
> ``external_work_root`` (ausencia = NO CONFIGURADO, fail-closed antes del spawn),
> el target legacy `<game>/Sky-Claw/DynDOLOD` queda marcado
> ``LEGACY_RECOVERY_ONLY`` (`dyndolod_legacy_recovery_target`, consumido sólo por
> el reconciliador). **REABRE el gate de lanzamiento T5** al cambiar los subroots
> de ``-o:``: la autorización de T5-v2 (2026-09-10) es sobre el builder/root
> VIEJO y no certifica el nuevo. **No** cierra PR-2: P2.2 (servicio/transacción/
> packaging: wiring de producción del `WorkspaceResuelto` al servicio, born-empty,
> rollback) y P2.3 (recovery/migración de la familia legacy) siguen NO
> IMPLEMENTADOS; tampoco los criterios 8–10 del checklist T5-v2 (**PARCIAL
> 7/10**), ni la precedencia de presets, ni freshness, ni #528 (draft preservado,
> no integrado). **PR-2 NOT READY TO MERGE.** **No** es una reverificación
> integral del resto de la tabla.
>
> **Re-baseline parcial 2026-09-11 sobre `origin/main` `1954aa5d` (#577) — P2.2
> CANDIDATO (misma rama `feat/dyndolod-pr2-external-staging`, PR-2 DRAFT):**
> cubre exclusivamente el **servicio, la transacción y el packaging** de P2.2 en
> `dyndolod_service.py`, `dyndolod_runner.py`, la composición
> (`orchestration_composition.py`, `dispatcher_dependencies.py`,
> `chain_preview_service.py`), `supervisor.py` y `_bootloader.py`. El
> `WorkspaceResuelto` del arranque (root + lease de ownership vivo) se cablea
> desde `AppContext` hasta `DynDOLODPipelineService` (el censo de constructores
> exige `workspace=`, y un layout que no derive de `workspace.root` falla
> cerrado); antes de move-aside, de crear el root vacío, de cada spawn y de cada
> packaging corre `assert_owned` fail-closed. El born-empty pasa al **root
> completo** de cada herramienta (`<external>/DynDOLOD/{TexGen,DynDOLOD}`, no
> `root/textures`), con `run_texgen=False` dejando el root de TexGen byte-exacto;
> el move-aside deja sus backups como hermanos bajo la familia, nunca sobre la
> familia, el sibling ni el legacy. El packaging sólo acepta fuentes que
> resuelven dentro del subroot de su herramienta (familia/sibling/legacy/enlace
> = fail-closed), conserva `textures/` para TexGen, acepta el root directo de
> DynDOLOD, mide ENOSPC antes de copiar y no borra el raw ante fallo de copia.
> `_permission_targets` sondea los subroots derivados del workspace, y el veto de
> los `DirectoryRollback` suma la lease del workspace. **No** cierra PR-2: P2.3
> (recovery de arranque de los `ACTIVE_TARGET` externos) sigue NO IMPLEMENTADO y
> su deuda queda explícita — los backups `<family>/<Tool>.rollback-*` de una
> muerte dura no se barren todavía —, el rig real sobre el candidato completo
> (P2.1+P2.2+P2.3) sigue pendiente, el gate de lanzamiento continúa **REOPENED**,
> el checklist T5-v2 sigue **PARCIAL 7/10**, y #528 sigue abierto y sin tocar.
> **PR-2 NOT READY TO MERGE.** **No** es una reverificación integral del resto de
> la tabla.
>
> **Nota del blocker P1 de P2.2 (2026-09-12, misma rama/PR):** un
> symlink o junction introducido en un **ancestro** después del boot podía
> redirigir una mutación administrada fuera del `WorkspaceResuelto.root` aunque
> la contención lógica (`resolve().is_relative_to`) diera verde y la lease de
> P2.0 siguiera viva. Se cerró con una primitiva única
> (`links.exigir_contencion_fisica`: cadena de componentes por `lstat`, sin
> seguir enlaces, con revalidación de identidad) cableada en las cuatro
> fronteras —pre move-aside, pre born-empty, pre spawn y pre packaging— con
> tests de junction reales (T1–T5) y mutaciones M11/M11b/M11c/M12 en rojo. La
> clasificación es la del módulo (symlink + `IO_REPARSE_TAG_MOUNT_POINT`), no
> una detección universal de todos los reparse tags posibles. La
> deuda de P2.3 (recovery de arranque de los `ACTIVE_TARGET` externos) sigue
> intacta.
>
> **Re-baseline parcial 2026-09-12 — P2.3 CANDIDATO (misma rama
> `feat/dyndolod-pr2-external-staging`, PR #580 DRAFT):** cubre exclusivamente
> el **recovery de arranque de los `ACTIVE_TARGET` externos** en
> `rollback_reconciler.py` y `app_context.py`. El productor `dyndolod` declara
> los dos mods y los dos roots crudos (`<family>/TexGen`, `<family>/DynDOLOD`);
> el `LEGACY_RECOVERY_ONLY_TARGET` pasa a su propio productor
> `dyndolod-legacy-recovery` con el mismo lock del ritual. Las raíces externas
> se inyectan desde el `RegistroDeRootActivo` (root activo + `desde` de una
> transición pendiente) porque el barrido corre ANTES de resolver el workspace;
> editar la preferencia no pierde la referencia a los backups del root anterior.
> Los crash entre move-aside/mkdir/copia se cubren por target (restaurar con
> target ausente; preservar la ambigüedad con destino presente) y la familia
> A–H del recovery legacy se enumera caso por caso contra
> `reconcile_orphan_rollback_backups`. **No** cierra PR-2: el rig real del
> candidato completo sigue pendiente, el gate de lanzamiento continúa
> **REOPENED**, el checklist T5-v2 sigue **PARCIAL 7/10** y #528 sigue intacto.
> **PR-2 NOT READY TO MERGE.**
>
> **ESTADO CONSOLIDADO PR-2 (2026-09-13, post-merge) — los bloques anteriores
> de P2.1/P2.2/P2.3 quedan HISTÓRICOS:** #580 mergeó por squash en `main`
> `1801a1ba`; el gate de lanzamiento quedó **CLOSED — PASS** con el rig real del
> candidato completo (T5-v2 **10/10**, informe commiteado:
> `validation/2026-09-13_pr580_real_rig/final-report.md`) y P2.1/P2.2/P2.3
> quedaron **COMPLETE**. Los "DRAFT / REOPENED / PARCIAL 7/10 / NOT READY TO
> MERGE" de esos bloques describen el estado del CANDIDATO en su momento, no el
> vigente.
>
> **Re-baseline parcial 2026-09-13 sobre `main` `1801a1ba` (#580) — PR-3:** cubre
> exclusivamente la **retirada de la comparación pre/post de firma del artefacto**
> en `dyndolod_runner.py` (PR-3). Con el root completo born-empty, la exclusividad
> por herramienta y el fence de ownership que PR-2 dejó implementados y el rig
> real T5-v2 10/10 verificó
> (`validation/2026-09-13_pr580_real_rig/final-report.md`), el predicado ∃ ("el
> artefacto cambió") quedó arquitectónicamente redundante y se eliminó
> (`_firma_de_veredicto`, `_firmas_de_salida`, la comparación pre/post y los
> errores exclusivos de "artefacto rancio"). **La atribución del log por corrida
> se conserva** (`_firma_del_log`, `_validar_completitud_de_la_corrida`,
> `_digest_de_stream`): el log no vive dentro del root born-empty. El veredicto
> sigue exigiendo rc válido AND artefacto requerido presente en el subroot
> exclusivo AND completitud de ESTA corrida AND sin terminales de ESTA corrida.
> **No** cierra el volcado del log real completo contra la taxonomía, ni la
> precedencia de presets, ni #528. **No** es una reverificación integral del resto
> de la tabla.
>
> **Re-baseline parcial 2026-09-24 sobre `main` `b30421f` (#630):** cubre
> exclusivamente la fila `T-24` y **corrige** la nota del 2026-08-30: el foco de los
> inputs Quasar que se atribuía a #522 **nunca se veía**. La pisa del outline era
> unlayered con `!important`, y el reset `outline:0!important` de Quasar entra en
> `layer(quasar_importants)`; para `!important` una capa siempre le gana a lo
> unlayered, así que el reset la tapaba en silencio y el ancla de entonces —que sólo
> buscaba el string de la declaración— seguía en verde. #630 mueve la regla a
> `@layer theme` (medido en Chromium: `outline: none` antes, `2px solid` después) y
> la ancla contra el reset real del paquete nicegui instalado, enumerando todas las
> hojas de estilo del GUI. `T-24` sigue **Parcial**: el inventario de labels y
> formularios no entra. **No** es una reverificación integral del resto de la tabla.

> **GP2-S4D (finalización de la transacción de protección del Golden) — slice
> implementado sobre `main` `6c7ff0c9` (#660):** cubre exclusivamente S4-D —
> post-verificación fresca → backup durable → `COMMITTED` → liberación del lock.
> El estado autoritativo sigue siendo el journal durable y las verificaciones se
> **re-observan** tras cada crash, en vez de recordarse con flags.
>
> **Lo que S4-D NO cubre, y hay que leer antes de assuming que sí:**
>
> - **GP1 y quiescence final NO están probados de verdad por el RIG.** Endurecer
>   un árbol o abrirle handles de escritura exige elevación y un Golden real, y
>   el RIG de S4-D usa un árbol descartable en `%TEMP%` que deja intacto. El RIG
>   los reporta como PASS **degradado**, y queda escrito en el `detail` del
>   veredicto y en el body del PR. RV-2 y NodeSet sí se ejercitan de verdad
>   sobre el árbol físico.
> - **POWER LOSS no está probado.** Lo demostrado es `PROCESS_CRASH_RECOVERY`:
>   `taskkill /T /F` sobre procesos reales, no corte de energía.
>   `FlushFileBuffers` sobre el handle del archivo no demuestra la durabilidad de
>   la entrada de directorio frente a power-loss.
> - **El backup no declara el directorio donde vive.** El store falla cerrado si
>   el padre no existe, y crearlo es jurisdicción del namespace de confianza, no
>   de la finalización. Aprovisionar `golden_backups/<scope>/<policy_version>/`
>   queda para el bootstrap.
> - **GP3 no está implementado.** S4-D sólo garantiza que el manifiesto de backup
>   contiene la evidencia que una restauración necesitaría (PRE SD por nodo,
>   identidad física, `policy_version`, `TreeDigest`), y que su esquema es
>   cerrado y versionado para que GP3 pueda rechazar lo que no conozca.
> - **El eje de identidad de runtime de RV-2 no se verifica.** El plan
>   autoritativo (S4-A) no tiene campo de runtime, así que GP2 sólo compara el
>   eje de contenido. Fabricar un `expected_runtime` copiando el observado sería
>   el tautología que el ADR prohíbe; degradar el `UNKNOWN` a `VERIFIED`, peor.
>
> **Discrepancias ADR ↔ código registradas durante S4-D:** (1) §19.2/§22
> presuponen un `expected_runtime` en el plan que el esquema S4-A no tiene; (2)
> §19.1.5 dibuja fases en la metadata del lock (`APPLYING`, `COMMITTED`) que
> `GoldenLockMetadata` deliberadamente no declara —la fase autoritativa es el
> journal—, y S4-D respetó la decisión del código; (3) §23.2 llama "manifiesto"
> al backup, y S4-D produjo un manifiesto JSON canónico y no un contenedor
> binario.
>
> **Re-baseline parcial 2026-11-16 sobre `main` `12973ea6`:** agrega exclusivamente la fila
> «GUI — «Preparar Juego» (secuencia completa en un clic)» (**Abierto**): inventario de una decisión de
> producto, verificado por historia de git y por lectura del código del Forge. **No** es una
> reverificación integral del resto de la tabla.

> **Avance parcial de T-27 y T-25 (2027-01-02).** La activación de pasto
> en el perfil de prueba invalidaba el orden de LOOT, el parche de Wrye Bash
> y la publicación de Synthesis. Las comparaciones de las etapas 5, 6 y 7
> conservan la captura original y sólo apartan la caché del propio perfil
> tras comprobar su certificado, manifiesto y contenido. El guard de
> Synthesis reconoce también la activación del consumidor de la caché si
> su carpeta sólo aporta los archivos previstos. WB315 sigue comprobando
> las fuentes y el parche ganador. El contraste con 315 archivos reales
> acredita las huellas de entrada. Faltan la cadena completa con LOD, el
> aislamiento por herramienta y la aceptación de la matriz de T-25.
> Ver `tests/test_cache_propia_etapas_previas.py`.

La narrativa fechada, las refutaciones y la secuencia completa de decisiones se
preservan en el [historial OODA de julio de
2026](audits/2026-07_historial_ooda.md). Antes de iniciar un ítem, volver a
confirmarlo contra código y tests.

## Estado consolidado

<!-- markdownlint-disable MD013 -->

| Ítem | Estado | Cerrado en | Qué falta | Verificado por |
|---|---|---|---|---|
| T-10 | Parcial | `local/tools/` | Retirar BLE001 incrementalmente del resto del árbol | `pyproject.toml` |
| T-11 | Parcial | `local/xedit/` | Retirar BLE001 incrementalmente del resto del árbol | `pyproject.toml` |
| T-12 | Parcial | `local/fomod/`, `local/loot/`; exención invertida a lista explícita sin comodines (2026-12-20): de 220 módulos exentos quedan 77 y todo módulo nuevo nace chequeado; mypy fijado en 2.5.0 en pip, `uv.lock` y pre-commit (2026-12-22); ningún módulo sale ya entero sin type-check: `ignore_errors` pasó a una deuda por módulo y código, y 7 módulos salieron; `app/security/` completo, el validador anti-SSRF y el agente Purple Team quedaron sin deuda (2026-12-30); también `app/db/` completo, `core/bootstrap_lock.py`, `core/database.py`, `rollback_factory` y `_dir_rollback` (2026-12-30); también el arranque y la orquestación: `app_context.py`, `supervisor.py`, `event_bus.py`, `telemetry_daemon.py`, el middleware del dispatcher, los modos `gui`, `web` y `telegram` y `comms/interface.py` (2027-01-01) | Pagar la deuda de los 41 módulos que todavía tienen errores (255 con mypy 2.5.0 en win32); orden sugerido por riesgo: herramientas locales, agente y comunicaciones, GUI | `pyproject.toml`, `tests/test_mypy_exencion_explicita.py`, `tests/test_gates_version_fijada.py` |
| T-16c | Cerrado | #288, #306, #323 | — | tests de preflight por ritual |
| T-22 | Parcial | #522 para `prefers-reduced-motion` | Revisar/cerrar el resto del contrato de transiciones | `test_gui_theme_contracts.py` y humano |
| T-23 | Abierto | — | Virtualizar listas grandes de mods | humano |
| T-24 | Parcial | #522 para foco visible de teclado; #630 para el de los inputs Quasar (en #522 era una regla muerta) | Inventario exhaustivo de labels y formularios accesibles | `test_gui_theme_contracts.py` y humano |
| T-25 | Parcial | — | Cerrar T-27 y después ejecutar la matriz E2E con Skyrim, MO2 y herramientas reales | `TECHNICAL_REVIEW_TASKS.md:247-249`; humano |
| T-26 | Cerrado | #309, #318 y cierres posteriores | — | productores de `persist_action_manifest` |
| T-27 | Parcial | Synthesis (ADR 0005/0019), LOOT y BodySlide bajo MO2/USVFS. **Pandora** pasó [M0–M5 en Windows](validation/2026-12-31_pandora_smoke_rig/RESULTADOS.md) con el cliente corregido. La barrera sigue en `False` en el repositorio y `standalone` sigue como opción predeterminada. **DynDOLOD** tiene la barrera levantada (fila F8 USVFS). **Wrye Bash** usa la vía asistida del ADR 0016, separada del ADR 0020 | Aprobación del propietario y PR de habilitación de Pandora. Corridas productivas en Windows con MO2/USVFS de Wrye Bash asistido y DynDOLOD y verificación del aislamiento de cada herramienta | [Evidencia de Pandora](validation/2026-12-31_pandora_smoke_rig/evidencia.json), `test_brokered_pandora.py`, `test_pandora_service.py` y ADR 0005/0016/0019 |
| T-28 | Cerrado | #309, #318 y cierres posteriores | — | productores de `persist_flight_report` |
| T-29 | Cerrado | Oleada 7 | — | historial Git y tests |
| T-30 | Cerrado | Oleada 7 | — | historial Git y tests |
| T-31 | Cerrado | #436 — lock cross-process por `install_dir`/`mod_dir` en `ToolsInstaller` (8 rutas de instalación incl. `ensure_skse` + wiring en `app_context.py`; ancla de familia e introspección) | — | `test_tools_installer_lock_scoping.py`, `test_tools_installer_lock_contencion.py` |
| U-01 | Cerrado | #381, #388 y documentación operativa | — | `test_output_targets.py` |
| U-02 | Cerrado | #360 | — | tests de Job Object |
| U-03 | Cerrado | #356 | — | tests de reconciliación de precache |
| U-04 | Cerrado | #397, #399, salida administrada de Pandora y subárbol administrado por grupo de BodySlide; #1207/#1215 (guía y fix de Settings/ActiveMods) y cierre de Pandora 5.0.0-beta en la corrida real del 2026-12-17 (P0–P4 y P6a; P5 y P6b NO EJECUTADAS): H1 adaptada a 5.0.0, H2–H6 confirmadas; evidencia en [`docs/validation/2026-12-17_pandora_smoke_rig/`](validation/2026-12-17_pandora_smoke_rig/RESULTADOS.md) | **Salvedades aceptadas:** waiver D2 (sin XPMSSE, 1 mod Pandora), P5 y P6b NO EJECUTADAS, P6a con `SKY_CLAW_GUI_EXIT_GRACE_SECONDS=0.3`; T-27 (ejecución de Pandora bajo MO2/USVFS) sigue abierto; finding de cierre normal (`cierre_controller.py` se niega con ritual; `ExitWatchdog` 15 s por defecto) para triage aparte. Procedimiento: [`operations/pandora_smoke_rig.md`](operations/pandora_smoke_rig.md) | `test_rollback_salida.py`, `test_pandora_service.py`, `test_bodyslide_lock.py`, `test_estado_ooda.py` y humano |
| U-05 | Cerrado | #354 | — | `test_vramr_service.py` |
| U-06 | Parcial | #375 para DynDOLOD; post-check de artefacto de BodySlide; veredicto por `Engine.log` de Pandora; post-check por LOG **+ gate de artefacto** de DynDOLOD/TexGen (binarios GUI sin stdout: ni el exit code ni la mera existencia alcanzan; desde PR-3 el subroot exclusivo nace vacío y la comparación pre/post de firma del artefacto quedó retirada, mientras la atribución del log por corrida permanece) | Post-check de Wrye Bash; aceptación humana de QuickAutoClean tras contrastar el log propio, el último estado LOOT y el CRC del archivo por pasada; **completitud** de la etapa 9: el gate de artefacto prueba que la salida existe y es estructuralmente válida, no que la corrida terminó. el rig 2026-08-10 midió que DynDOLOD persiste el `.esp` al final (t3 > t4), lo que abre la puerta a apretar el criterio con marcadores de completitud del log. **Esa medición no es auditable desde el árbol** — informe fuera del repo, una sola corrida — así que la fila NO la da por cerrada: es la premisa que T2 tiene que re-verificar con la fixture del log commiteada, no un hecho establecido. Los marcadores **ya están cableados** en los dos lanzadores y TexGen tiene el suyo (`TexGen completed successfully`): ver la fila «Clasificación del log de la etapa 9» para el estado vigente, que es donde vive ese contrato | tests de cada runner, `test_bodyslide_postcheck_artefacto.py`, `test_pandora_runner.py`, `test_dyndolod_service.py` (post-check por log, artefacto y ancla enumerativa de la familia) |
| U-07 | Cerrado | #355 | — | tests de Job Object de DynDOLOD |
| U-08 | Cerrado | #378 y reconciliador de arranque | — | `test_rollback_reconciler.py` |
| U-09 | Cerrado | #376 | — | tests del journal de grass |
| U-10 | Cerrado | #357 | — | tests de timeouts dedicados |
| U-11 | Cerrado | #359 | — | tests de `_process.run_capture` |
| U-12 | Cerrado | #358 | — | tests de limpieza del script xEdit |
| F1 | Cerrado | #328 | — | auditoría de resiliencia #319 |
| F2 | Cerrado | #320 y #322 | — | auditoría de resiliencia #319 |
| F3 | Cerrado | #321 | — | auditoría de resiliencia #319 |
| F4 | Cerrado | #342 | — | auditoría de resiliencia #319 |
| F5 | Cerrado | #332 | — | auditoría de resiliencia #319 |
| F6 | Cerrado | #331 | — | auditoría de resiliencia #319 |
| F7 | Cerrado | #343 | — | auditoría de resiliencia #319 |
| F8 | Cerrado | #343 | — | auditoría de resiliencia #319 |
| F9 | Cerrado | #518, #520, #524, #526/#527, #540, #545, #553 | **Strangler Fig de dominio: cerrado** con PR7/#553. PR1–PR6 (#518, #520, #524, #526/#527, #540, #545) extrajeron los seams de dominio del composition root de `SupervisorAgent`: dispatcher deps tipadas, composición de servicios, grass runtime deps, asset conflict scan, plugin-limit y —desde #545— `RecordConflictScanner` para `scan_record_conflicts`; la generación de Wrye Bash quedó extraída a `WryeBashPipelineService`. #553 (PR7) no extrae un séptimo seam —ya no queda dominio residual— sino que **congela la frontera** con un guardrail que enumera por AST la familia de reingresos (import de `sky_claw.local.*`/parser, construcción de runners/analyzers/servicios de la composición, `self` como service-locator, routing inline de `tool_name` en `dispatch_tool`), anclado sobre la CLASE `SupervisorAgent` vía `inspect.getsourcefile`. La re-auditoría final sobre `main` `cafea4d` (post-#552, que amplió el wiring `mo2_install_dir` → `PathResolutionService` sin reintroducir dominio) confirma `DOMAIN_LOGIC = ∅`, verificado por la mutation matrix M1–M16. Las fachadas que restan delegan en los seams y no son dominio: (a) `asset_detector`/`scan_record_conflicts` tienen callers productivos reales en la GUI (`sky_claw/app/gui/sky_claw_gui.py:808` y `:860`); (b) `scan_asset_conflicts`/`scan_asset_conflicts_json` y `execute_wrye_bash_pipeline` conservan compatibilidad con tests/harness BDD (late-binding). **Fuera del roadmap de dominio** (no lo cierra #553, no es dominio): lifecycle/UI (`start`, demonios, bridges de evento/interfaz), rollback (`execute_rollback`/`get_rollback_manager`) y HITL siguen siendo responsabilidades legítimas del composition root; su rediseño (`LifecycleCoordinator`/rollback) es trabajo posterior que la auditoría #319 cedió al eje de lifecycle. `SupervisorAgent` **no** fue eliminado ni se le extrajo el lifecycle: conserva lifecycle, wiring de composición, bridges de evento/interfaz y fachadas de compatibilidad. | `test_supervisor_architecture_boundary.py` (guardrail de frontera: imports/invocación/service-locator/routing + ancla sobre la clase; mutation matrix M1–M16), `test_dispatcher_dependencies.py`, `test_orchestration_composition.py`, `test_grass_runtime_deps_provider.py`, `test_asset_conflict_scan.py`, `test_plugin_limit_guard.py`, `test_record_conflict_scan_wiring.py`, `test_scan_record_conflicts.py` |
| F8 USVFS | Parcial | ADR 0007 y smoke `vfs-health`. **Cuarentena operable (H-4):** `--mode vfs-quarantine` (`status`/`release` con evidencia, sin broker vivo; cubre marcador, lock envenenado y lock huérfano) y `cuarentena_vfs` en `lods_status` del agente. **E3-R3 (cableado):** el backend brokered de TexGen/DynDOLOD tiene su cableado completo y se pide con `dyndolod_backend = "brokered"` en `config.toml` (default `standalone`: sin la clave nada cambia). El `WIRING_SECURITY_HOLD` que lo bloqueaba en código **se levantó el 2026-11-22** (ver abajo). Un único `resolve_dyndolod_spawn_strategy` arma la strategy en `AppContext` y la lleva por `Bootloader → SupervisorAgent → composición → DynDOLODPipelineService`, el servicio que comparten la GUI y el agente LLM. Pedir `brokered` sin poder cumplirlo —o con un valor desconocido— devuelve un guard que falla cerrado: jamás cae a standalone **Identidad del bundle del bridge (H-5, B-1):** el `hello` del bridge declara el SHA-256 de todo su bundle (`protocol.bundle_digest`, calculado una vez al cargar el plugin), el broker rechaza un bridge sin él o con otro con la instrucción de reinstalar (`--mode install-vfs-bridge`) y reabrir MO2, y el instalador lo registra en `bridge_config.json` y verifica la copia contra la fuente; `PROTOCOL_VERSION` no cambia. **Orden de eventos del bridge (H-14, B-2):** el evento que no se pudo enviar vuelve al frente del outbox (`BridgeEventOutbox.requeue_front`) y `runtime.flush_outbox` es su único consumidor, así que tras reconectar `worker_exit` ya no adelanta a `launch_ack`; cerrar MO2 a mitad de una corrida puede dejar la instancia en cuarentena y es lo esperado (se libera con `vfs-quarantine`). **Preflight del backend (H-6, B-3):** el runner, el guard de etapas previas de la GUI asistida, el del agente remoto y la compuerta HITL del dispatcher (`prepare_for_approval`) prueban que el backend puede servir la corrida (`preflight_del_backend`: brokered mira la cuarentena de la instancia y espera al bridge con `wait_until_ready`) ANTES de pedirle algo al operador; si no puede, cortan con `BACKEND_NOT_READY` y el motivo y no preguntan — con la barrera de contención puesta, el operador ya no aprueba una corrida que el `spawn` iba a refutar. **Cerrado en código; no verificado contra un MO2 real sin bridge**. **«DynDOLOD solo» bajo brokered (H-13, B-4):** no spawnea sin prueba de visibilidad del load order a nivel de plugins —`spawn` arma el job con `expected_plugins` en todas sus rutas y el worker rechaza el dispatch si alguno no es visible en el Data virtual— y ahora está anclado por AST; **queda abierto, y vale para las dos rutas, la visibilidad de los archivos que no son plugins (H-2), que se mide en rig (S-2)**. **LOOT brokered (C2, 2026-11-24):** el job `loot_sort` también lleva `expected_plugins` (antes su handler rechazaba la clave y LOOT corría sólo con canary + nieto) y el censo AST de todos los `VfsJob.create` lo exige a todo job que no sea `health` | Migrar runners restantes y completar smokes reales de cancelación, perfil y rollback. **De la cuarentena falta:** liberarla desde un broker vivo (la GUI ya la **muestra**, solo lectura, con el motivo y el procedimiento: P-3c-2; liberar sigue siendo `vfs-quarantine` con Sky-Claw cerrado), y correr `vfs-quarantine` en un rig Windows real (se verificó con el broker real en POSIX, no en Windows). **`WIRING_SECURITY_HOLD` (E3-R3):** el hueco que lo originó (el worker podía crear descendientes —el nieto de la attestation y la herramienta— antes de que el bridge lo asignara al Job Object) quedó cerrado en `main` con el fence de supervisión del broker (#856), el Job con nombre e identidad verificada por el worker (#860/#872) y, en el diseño previo, la adopción de descendientes por el bridge (#877); la caracterización original de `test_vfs_supervision_fence.py` pasó a regresión de la barrera. **El HOLD se levantó el 2026-11-22** en un PR aparte que cambia solo la constante y sus anclas: `_CONTENCION_DEL_WORKER_VERIFICADA` vale `True` y pedir `brokered` con todo válido construye la strategy real (con algo inválido sigue siendo un guard, jamás standalone). Se cumplieron las cuatro condiciones: evidencia sobre el binario final de `91d234f7` (`.exe` `62eb6d4c…`, R0-1 24/24 en rig real y laboratorio congelado 7/7), el APTO del auditor independiente con evidencia propia, el bundle del bridge ejercido en rig (R0-2 4/4) y la política de teardown del #987. **La evidencia de rig y el informe del auditor quedan fuera del repo** por decisión del propietario (se identifican por SHA-256 en el informe). **Cambio post-levantamiento (#1246) y SEC-01 de contención VFS (2026-12-25; no es el SEC-01 de `generate_lods` de la fila de la etapa 9):** `#1246` retiró la adopción de descendientes por PID/PPID (#877) y el chequeo/terminación de descendientes en el worker compartido; las barreras vigentes son el fence de supervisión (#856), la auto-verificación del Job nombrado con contabilidad consistente y salida `72` delegando la terminación al bridge (`vfs_job_identity.py`/`vfs_arranque.py`), y la cuarentena (#980). Tanto `_CONTENCION_DEL_WORKER_VERIFICADA` (DynDOLOD, 2026-11-22) como `_CONTENCION_SYNTHESIS_VERIFICADA` (Synthesis, 2026-12-08) permanecen en `True` por decisión del propietario (SEC-01), con re-verificación en rig real Windows + MO2/USVFS pendiente sobre el árbol post-#1246. La misma re-verificación le falta a LOOT brokered: no tiene barrera propia y su rig (2026-12-12, exe de `f1cdf04c`) también es anterior a #1246. Volver el literal a `False` reimpone el HOLD; el guard y sus anclas siguen probados con la barrera reimpuesta. **LOOT brokered sin barrera: cerrado por decisión del propietario (2026-12-12)** con el rig de contención ([informe](validation/2026-12-12_loot_contencion/final-report.md), auditor independiente APTO_CON_LIMITACIONES): sobre el exe de `f1cdf04c`, `LOOT.exe` corrió dentro del Job del worker y murió con él en corrida normal (10/10), al matar el worker y al matar MO2; se acepta la contención común sin barrera propia de LOOT. **Límite aceptado:** el corte por timeout del broker (L2) no se midió. **Abiertos (🟡, decisión del propietario):** `worker_executable` fuera del digest del bundle y las vías COM/WMI/padre falso sin declarar como límite. Informe: [docs/audits/2026-11-01_e3r3_job_object_supervision_fence.md](audits/2026-11-01_e3r3_job_object_supervision_fence.md). Smoke real del cableado, pendiente de ejecución humana. **Primera corrida brokered real (R0 brokered 1, 2026-11-22, rig G:, exe de `6b1d707e`): FAIL antes del spawn de TexGen** —el move-aside dejaba los mods de salida habilitados sin carpeta y la atestación VFS fallaba cerrada—, sin cuarentena y con el rig restaurado (evidencia local en G:, fuera del repo). Corregido en código (los mods apartados se recrean vacíos; ver CHANGELOG); **falta re-correrla con un exe que incluya el arreglo** **Identidad del bundle (condición 3 del HOLD) — EJERCIDA EN RIG REAL** (R0-2 de la ronda 6 de re-certificación, corrida fechada el 2026-11-21; evidencia en el árbol): con el exe congelado de `676f4c29` (SHA-256 `ef7777c1…9e55`) en MO2 portable aislado, pasos 1, 3 y 4 PASS y **paso 2 FAIL contra el criterio preregistrado** (el rechazo se verificó, pero el proceso no salió con `rc≠0`: hubo que matarlo; ver `docs/validation/2026-11-21_r0_recertificacion/addendum-reclasificacion-paso2.md`). El `hello` llega con el digest esperado (`24a1869e…`), un byte alterado del bundle (`18e25d59d7c3`) lo rechaza el broker con la instrucción de reinstalar, reinstalar con MO2 abierto no cambia el digest del proceso vivo (sigue rechazado) y reinstalar y reabrir vuelve a ser aceptado; 0 cuarentenas, instancia global de MO2 intacta (evidencia: `docs/validation/2026-11-21_r0_recertificacion/final-report.md`). **Límites:** una sola alteración (un byte de `__init__.py`) y solo por `--mode vfs-health`; no ejercita la ruta de etapa 9. **Condición 1** sigue apoyada en la evidencia del exe `918a…`: R0-1 con `ef7777c1…` **no se corrió**. **Hallazgo corregido en código, falta el rig:** `--mode vfs-health` no terminaba después de un rechazo del bridge (2 de 2 corridas; el hijo onefile quedaba vivo e inactivo). La causa no era el broker: el `.exe` es `console=False` y toda excepción que escapaba del script abría el diálogo modal «Unhandled exception in script» del bootloader de PyInstaller, que espera a que alguien lo cierre. Lo corrige `_despachar_sin_dialogo` (`sky_claw/__main__.py`): los cuatro despachos del exe y los modos no interactivos salen con `SystemExit(1)` y, si el proceso tiene stderr, el traceback ahí (`tests/test_main.py`; e2e sobre el binario en `tests/test_vfs_job_identity_e2e_windows.py`). El FAIL del paso 2 se cierra con una re-corrida del paso 2 en el rig con un exe que incluya el arreglo. **De la identidad del bundle falta:** mostrarla en la tarjeta de la GUI (H-17, con P-3c). **Del orden de eventos falta:** verificarlo con una reconexión real contra MO2 (se probó con un enlace falso que falla y se recupera, en POSIX) | historial OODA, addendum F8 USVFS; `tests/test_vfs_quarantine.py`, `tests/test_vfs_quarantine_anclas.py`; `test_dyndolod_brokered_wiring.py`, `test_dyndolod_brokered_hold.py`, `test_vfs_supervision_fence.py`, `tests/test_mo2_bridge_identidad_del_bundle.py`, `tests/test_mo2_bridge_orden_de_eventos.py`, `tests/test_loot_visibilidad_brokered.py` |
| Detección de enlaces | Cerrado | #404 y #405 | — | `test_links.py` |
| Borrado recursivo | Cerrado | #405 y #416 | — | `test_borrado_recursivo.py` |
| Medición de árboles | Cerrado | #416 | — | `test_borrado_recursivo.py` |
| Fugas de lifecycle en tests | Cerrado | #408, #409 y #415 | — | `test_atribucion_de_warnings.py`, `test_project_config.py` |
| Contrato de argumentos CLI | Parcial | LOOT (un solo lanzador, `local/loot/cli.py`: el legacy de `windows_interop.py` se retiró y la versión se lee del `VERSIONINFO` del PE sin lanzar `--version` — ancla `test_loot_lanzador_unico.py`), BodySlide, Pandora, Wrye Bash, DynDOLOD, xEdit; fuentes upstream de Synthesis `0.36.6` (`d8150fb`) y `HEAD` (`14cf3fa`) verificadas por lectura de código en [ADR 0019](adr/0019-synthesis-two-phase-usvfs.md) (PR-0, PR-1, transporte IPC PR-2a, PR-3a..k, PR-2b1 (raíz administrada `Sky-Claw Synthesis Output`, timeout de la corrida, preflight de sombra del `overwrite`) y PR-2b2 (promoción de la raíz administrada con `DirectoryRollback`, preservación de grupos no seleccionados, re-chequeo de sombra antes de confirmar, productor `synthesis` del reconciliador) y PR-2b3 (strategy sin clon en brokered decidida por la misma función que el servicio, cableado del backend en la composición con censo AST de constructores, diff de activación/contigüidad en solo lectura) y PR-4a (claves `synthesis_backend`/`synthesis_dotnet_path`/`synthesis_git_path`, `PreparadorFase1` con rutas reales y caché durable, cadena `AppContext → bootloader → SupervisorAgent → composición` anclada por AST) y PR-4b1 (`run_synthesis`/`synthesis_status` del agente LLM como trabajo en segundo plano sobre la misma entrada del dispatcher de la GUI) y PR-4b2 (`setup_tools(tool="synthesis")` agent-only sobre `ensure_synthesis_cli`; `SYNTHESIS_EXE` sólo en la sesión hasta el PR de siembra coordinado con D-01) y PR-4b3 (`SynthesisPreset` por `(settings, perfil)` en `runtime_state_dir()/synthesis_presets/`, cargado por `PreparadorFase1.preparar` en cada corrida, resolvedor de settings/perfil compartido y tool agent-only `fijar_preset_synthesis` como trabajo del mismo gestor) y F2 (el runner brokered recibe `dotnet_root` del `PreparadorFase1` ya validado; standalone sigue con el `dotnet` del sistema) y F1 (la Fase 1 resuelve todo commit Git contra el preset antes de compilar o bajar: sin preset falla sin red) aterrizados en código, todo lo brokered dormido bajo hold E3-R3 `_CONTENCION_SYNTHESIS_VERIFICADA = False`; rig integrado bajo MO2/USVFS real del 2026-11-24 en PASS salvo C6b (no medida); **medición sobre `5b9a106` (exe `0b729785…`), paquete en `docs/validation/2026-12-05_synthesis_rig/`**: S-A C1', C2'', C3–C5, C6a, C7 y C8 PASS; **C2' FAIL en caché fría** (egress HITL antes de fallar cerrado) y PASS en tibia; S-B C6b PASS ×3 (0 huérfanos, 0 WinError 32); S-C S4 5/5 PASS (su cancelación y la de C6a ocurrieron antes del build: la cancelación con build en curso no quedó medida); S-D S3a y S3b (>254 masters, split 254+6) PASS por CLI directo, sin `.exe` congelado ni USVFS; C4 con inyección declarada de `dotnet_root` (F2, corregido después en #1096) — ver ADR 0019 §4; **rig E2E sobre `4fc5c67b` (con F1 y F2), paquete en `docs/validation/2026-12-06_synthesis_rig_e2e/` (#1112), `DONE_WITH_LIMITATIONS`**: E0 PASS (el hold corta antes de construir el runner brokered desde la composición productiva, no desde la GUI del `.exe`); E1 PASS 3/3 con el candidato y **caché caliente** (hold invertido sólo en el binario de prueba; `Synthesis.esp` estable; pertenencia al Job medida sólo en la corrida 2, 5 de 7 pids identificados; **sin corrida fría verde**: las frías fallaron por setup y el requisito de primera corrida fría queda no cumplido); E2 PASS (el runner usa el `dotnet_root` del rig, no el global); E3 PASS (sin preset falla en Fase 1 sin red ni HITL); E4 PASS (cancelación durante `restore` con estado `cancelado` y sin `committed` falso; el output ya faltaba antes de la prueba) y E4b 3/3 PASS (cancelación en Fase 2 a 3/5/8 s con estado `cancelado` y output previo preservado); en ambos, **huérfanos tras `cerrar()` no medidos**; E5 PASS; la TX 10 `pending` queda como reconstrucción del operador no verificable desde el paquete y el driver del rig no está en el repo; **HOLD E3-R3 levantado el 2026-12-08 (`_CONTENCION_SYNTHESIS_VERIFICADA = True`, C1 `4fd7d48e`)**: evidencia preregistrada sobre el binario final `SkyClawApp_hold_44aeb434.exe` (SHA-256 `44aeb434…`) mergeada en #1142 (`docs/validation/2026-12-08_synthesis_hold/final-report.md`: E0 PASS, E1 **10/10 PASS** con `e1-A01..A02` + `nominal-e1-B01..B08`, `TotalProcesses = 16/16` nombrando el `dotnet --info` de vida corta; `e1-A03..A10` `NO_EJECUTADA` por D-3; E2 **3/3 PASS**, E3 PASS, E4 **2/2 PASS** + 2/2 nominales post-E4, E5 PASS, E6 PASS con cuarentena esperada liberada por el operador y cierre PASS `16/16`, desvíos D-1..D-5 en `DESVIO_D1.md`) + veredicto **`APTO`** del auditor independiente en `docs/validation/2026-12-08_synthesis_hold/INFORME_AUDITOR_INDEPENDIENTE_E3R3.md` (SHA-256 `3125e0cf…`, re-derivación 19/19 y re-corrida propia en rig real: E1 16/16, E2 patcher 12/12 en +0,222 s, E5 10/10 en +0,548 s, sin cuarentena); quedan `PR-4c..PR-5` y la promoción de la persistencia de FormIDs) | Aterrizar el cableado productivo y la operación USVFS/promoción de Synthesis (`PR-2b..PR-5`) y sacar el resto de entradas de `SIN VERIFICAR` por fuente en `test_contrato_argumentos_cli.py`; ejecutar los spikes empíricos `S1–S5` y `Synthesis.Bethesda.CLI.exe` en rig real Windows+MO2; verificar contra fuente MO2 y VRAMr; re-verificar Pandora contra el binario 4.3.1-beta pinneado (el README de `main` puede no describirlo) | `test_contrato_argumentos_cli.py`, [ADR 0019](adr/0019-synthesis-two-phase-usvfs.md) |
| Contrato de veredicto de éxito | Parcial | Veredicto por `Engine.log` de Pandora; cruce con errores parseados en el call site de xEdit; ancla que enumera. **LOOT (PR-2):** `CHANGED`/`NO_CHANGE`/`FAIL` tipado — rc 0 sólo es éxito con testigo de ejecución fresco (`LOOTDebugLog.txt` recreado por `LootState`, loot/loot 0.29.1 `loot_state.cpp:105-106`) y estado del load order observable; CHANGED vs NO_CHANGE por comparación semántica (libloadorder 18.8.1, incluida la semántica exacta de `str::lines()`), no por mtime. Settings gestionados en el data root aislado: `useNoSortingChangesDialog = false`, `enableLootUpdateCheck = false` (un release nuevo o un error de red agregan un mensaje de error que cancela el auto-sort, `main_window.cpp:2830-2846/3062-3102`) y `lastVersion` = versión atestiguada del `VERSIONINFO` de `LOOT.exe` (sin ella, "First-Time Tips" `main_window.cpp:366-368` bloquea todo root nuevo y toda corrida tras actualizar LOOT); versión no atestiguable → `PRECONDITION_FAILED` sin lanzar. Resultado del worker USVFS fuera de contrato → `PROTOCOL_ERROR`. **LOOT desatendido (PR-A, 2026-11-24):** (C1) un sort que cambia el conjunto de plugins HABILITADOS es `FAIL`/`active_plugins_changed` con rollback, nunca `CHANGED` (libloadorder 18.8.1 descarta de `plugins.txt` los plugins que LOOT no ve; semántica canónica de MO2 de `vfs_attestation`); (C2) el job brokered lleva `expected_plugins` y el worker rechaza el dispatch si un plugin habilitado no es visible en el Data virtual (`PRECONDITION_FAILED` sin lanzar LOOT; censo AST de todos los `VfsJob.create`); (A1) un rollback VETADO por terminalidad desconocida o INCOMPLETO deja la TX del journal `PENDING` con `critical`, `rollback_vetoed` y los `snapshots` en la respuesta (antes marcaba `ROLLED_BACK` siempre); (A4) el `LOOTDebugLog.txt` de la corrida se lee: firma fatal con salida 0 y testigo fresco ⇒ `PROCESS_ERROR`, el resto de `[error]` viaja saneado en `loot_log` y el `TIMEOUT` cita el log; (A3) `preview_chain` ya no ejecuta un LOOT a ciegas (sin broker ni data root); (M2) el agente reenvía `message` y la evidencia | Pandora: verificar contra rig real qué severidad usa para la reversión de un nodo inválido — ver nota abajo. **LOOT: rig real R0–R8 ejecutado** con la guía [`operations/loot_smoke_rig.md`](operations/loot_smoke_rig.md) (root nuevo sin "First-Time Tips", CHANGED, NO_CHANGE, GUI ya abierta/mutex, fallo de sort, sin red, visibilidad parcial, perfil incorrecto y MO2 cerrado a mitad de corrida): todos en PASS entre r0_loot_2 y r0_loot_2b (R5, BLOCKED en r0_loot_2, pasó en r0_loot_2b); ninguno queda pendiente. Detalle abajo. **Precondición de atribución:** el `--loot-data-path` debe ser de uso exclusivo de una invocación; **cerrada por D-01** (#1043, #1055): `locks.db` y `journal.db` viven en la base durable `SystemPaths.lock_state_dir()`, no en el cwd. Rig Windows R3 (2026-12-03, `bf2ee9f6`): GUI y agente desde cwd distintos se excluyen en los dos órdenes, máximo un `LOOT.exe` vivo, journal terminal y ningún `locks.db` en los cwd (detalle en `audits/2026-11-28_d01_r6_remediacion.md` §R7.5.8). El preflight marcaba `loot_version` amarillo con LOOT fuera de las raíces del sandbox (H1); **corregido**: `_construir_raices_sandbox` suma la carpeta de cada ejecutable declarado que el resolver valida (`LOOT_EXE`, `XEDIT_PATH`, `PANDORA_EXE`, `WRYE_BASH_PATH`, `SYNTHESIS_EXE`, `DYNDLOD_EXE`, `TEXGEN_EXE`; nunca la raíz de una unidad), familia enumerada por AST en `test_raiz_de_ejecutables_sandbox.py`. **H1 verificado en rig (2026-12-04, r0_loot_2, exe `6908de09…` sobre `261c3090` con #1070):** con `LOOT.exe` en `G:\Tools\LOOT\LOOT.exe` (fuera de MO2/Skyrim) el preflight de la GUI queda **VERDE** (`loot_version=green`), la carpeta hermana `G:\Tools\otra` sigue fuera del sandbox (`PathViolationError`) y `XEDIT_PATH` fuera de MO2 también suma su carpeta; detalle en [audits/2026-12-04_loot_smoke_r0_loot_2.md](audits/2026-12-04_loot_smoke_r0_loot_2.md). `updateMasterlist`: **PR-B implementado** — `updateMasterlist = false` como clave gestionada; el daemon descarga masterlist y prelude por el `NetworkGateway` (rama por versión atestiguada del binario, tabla congelada `{(0,29): "v0.29"}`; TTL 24 h; sin red reutiliza sólo una copia previa de la MISMA fuente) y el worker no lanza LOOT si faltan (`PRECONDITION_FAILED`); las dos superficies cablean el egress (ancla AST). Rig real r0_loot_1 (2026-11-26, informe y evidencia fuera del repo, en la máquina del operador): **BLOCKED** por F-01 (fetcher de un solo chunk) y F-04 (LOOT ordenaba el Skyrim del host: sin `[[games]]` gestionado `--game-path` no se aplica; además el brokered snapshoteaba el `%LOCALAPPDATA%` del host); **PR-C corrige ambos** (lectura hasta EOF + clave top-level exigida; `[[games]]` con `path`/`local_path`; targets sólo del perfil; `wrong_game` si el log muestra otro juego). F-03 (MO2 normaliza un perfil no escrito por él y la atestación falla cerrada) queda 🟡 documentado en el runbook. **Rig real r0_loot_2 (2026-12-04, exe `6908de09…` desde `261c3090` con #1070):** R0, R1, R2 (GUI física + agente con dict) y R3, R4, R6, R7, R8 (superficie agente con `BrokeredLootRunner` de producción) **PASS**; H1 verificado en rig (ver arriba); **R5 BLOCKED** (sesión no elevada, sin regla de firewall autorizada). Hallazgos H-02..H-11 y evidencia fuera del repo en [audits/2026-12-04_loot_smoke_r0_loot_2.md](audits/2026-12-04_loot_smoke_r0_loot_2.md). **PR-1 (#1085) + rig corto r0_loot_2b (2026-12-05, exe `a12ae5e1…` sobre `7615d517`):** **H-03 cerrado** en código y rig (`system_tools.run_loot_sort` reenvía `masterlist` vía `_CLAVES_DEL_SERVICIO`, anclado por partición completa AST en `test_loot_tool_agente_claves.py`); **R5(a) y R5(b) PASS** en sesión elevada con regla de firewall acotada + control negativo + limpieza (`3 → 0`); **H-05 (×3) PASS** sin reproducción (`3/3` verdes, 4 archivos raw + `plugins.txt` byte-idénticos en los 3 ciclos; solo normalización inicial one-time de `modlist.txt` al primer arranque de MO2), por lo que **no se abre PR-2** y se conserva el diagnóstico por sección de `VfsAttestationChallenge` / `TexGenHandoffApproval` (`test_vfs_attestation_section_diagnostics.py`). Informe en [audits/2026-12-05_loot_smoke_r0_loot_2b.md](audits/2026-12-05_loot_smoke_r0_loot_2b.md). **H-02 (paridad visual GUI de LOOT):** implementado en código (`sky_claw/app/gui/controllers/loot_resultado.py` + panel `_ritual_loot_result_panel` en `forge_dashboard.py` suscripto a `STORE_KEY_RITUAL_LAST_RESULT` con aislamiento multi-owner por pestaña; ancla `test_gui_loot_resultado.py` congela `CLAVES_ESTRUCTURADAS_LOOT == frozenset(_CLAVES_DEL_SERVICIO)` en paridad exacta con la tool del agente; verificado en el rig de la repetición del MVP del 2026-12-11, evidencia fuera del repo: el panel mostró «Orden de carga actualizado», testigo fresco, plugins activos preservados, plugins sucios, Bash Tags y el log de LOOT). **H-06 cerrado (alineación de contrato R7):** [`operations/loot_smoke_rig.md`](operations/loot_smoke_rig.md) alinea R7 con el guard real (perfil de la sesión y canario USVFS entre `prepare_vfs_attestation` y `sort_load_order`, con rechazo ya ejercitado en `r0_loot_2` TX9 mediante mutación de `loadorder.txt` → diagnóstico sin sufijo `fingerprint del perfil cambió después del preview`, sin lanzar LOOT y journal `ROLLED_BACK`; el sufijo por sección agregado en #1085 está cubierto en `test_vfs_attestation_section_diagnostics.py`) y documenta como límite explícito que `skyclaw_bridge/runtime.py` no consulta el selector visual de perfil activo de MO2 (sin tocar `plugin_bundle/` ni invalidar `bundle_digest`). **Telemetría del masterlist (PR-C):** `sky_claw/local/loot/masterlist_telemetry.py` (bajo `mypy` estricto) extrae plugins sucios confirmados por CRC32 real (`overwrite` > `modlist.txt` > `game/Data`, cero falsas alarmas tras limpiar con SSEEdit) y Bash Tags incondicionales (separando condicionales y degradando fail-open ante YAML ausente/corrupto); adjuntada como `masterlist_telemetria` en `LootSortingService.sort_load_order` y expuesta en paridad exacta en agente (`_CLAVES_DEL_SERVICIO`) y GUI (`CLAVES_ESTRUCTURADAS_LOOT` + panel `_ritual_loot_result_panel`), anclado en `test_loot_masterlist_telemetry.py`, `test_loot_tool_agente_claves.py` y `test_gui_loot_resultado.py`. **LOOT: MVP cerrado** — repetición del MVP asistido de descarga (2026-12-11, [informe](validation/2026-12-11_repeticion_mvp_descarga_asistida.md), evidencia fuera del repo): «Ordenar Mods» desde la GUI del exe con MO2 abierto, recuperación de una reserva pendiente (#1152) y `plugins.txt`/`loadorder.txt` reales intactos. La fila sigue **Parcial sólo por Pandora** (nota de abajo); «LOOT brokered sin barrera» se cerró el 2026-12-12 por decisión del propietario con el rig de contención (fila F8 USVFS; límite: timeout del broker sin medir) | `test_contrato_veredicto_de_exito.py` (inventario congelado en vacío), `test_pandora_runner.py`, `test_xedit_service.py`, `test_loot_verified_outcome.py`, `test_loot_integridad_de_activos.py`, `test_loot_tool_agente_claves.py`, `test_gui_loot_resultado.py`, `test_loot_masterlist_telemetry.py`, `test_vfs_attestation_section_diagnostics.py`, `test_loot_visibilidad_brokered.py`, `test_loot_journal_veto.py`, `test_loot_debug_log.py`, `test_loot_masterlist_provision.py`, `test_chain_preview_service.py`; humano (rig) |
| Etapa 6 (Wrye Bash) sin build headless | Parcial | [ADR 0016](adr/0016-etapa-6-wrye-bash-asistida.md): etapa **ASISTIDA** de dos fases, con contrato y veredicto en `sky_claw/local/tools/wrye_bash_asistida.py`, las dos fases en `WryeBashPipelineService`, **las tres superficies de producción cableadas** al punto único de enrutado `ejecutar_fase_asistida` (PR B, #853: `dispatcher_dependencies.build_wrye_bash_pipeline`, `SupervisorAgent.execute_wrye_bash_pipeline` y `system_tools.generate_bashed_patch` con `path_resolver` y perfil de sesión H-1; `IdempotencyMiddleware` mapea `pendiente=True` a `AWAITING_OPERATOR`), **camino headless retirado** (PR C, #862: sin `execute_pipeline` ni lock `Bashed Patch, 0.esp`, mapeo de 36 tests en ADR 0016 §7.1), **testigo previo durable entre sesiones** (PR D, #864, ADR 0016 §7.2: `etapa6_testigos` en `SystemPaths.runtime_state_dir() / "etapa6_testigos.json"`, claveado por slot virtual `(plugins_txt, destino_data)`, transacción atómica `sincronizar_preparacion` con época `generacion` de 128 bits, rechazo de enlaces y de archivos especiales/directorios con `S_ISREG` + `O_NONBLOCK` + `fstat(fd)`, `decidir_testigo_de_preparacion` conserva el testigo previo al build al reabrir la GUI en frío y `verificar_etapa_asistida` cae a `durable` y consume condicionalmente con `olvidar_si_coincide` exigiendo `generacion` explícita sin que replays viejos ni payloads sin `generacion` pisen preparaciones posteriores) y **compuerta HITL retirada sobre `generate_bashed_patch`** (PR E, ADR 0016 §7: ninguna de las dos fases muta el artefacto, el perfil ni `plugins.txt`, por lo que `generate_bashed_patch` sale de `DESTRUCTIVE_TOOL_PATTERNS`, conserva `[ErrorWrappingMiddleware, DictResultGuardMiddleware]` en `OrchestrationToolDispatcher`, retira `describe_for_approval` sin consumidor y opera en dispatcher sin `HITLGuard` y en GUI con «Modo local» apagado sin abrir modales de aprobación, simétrico con `AsyncToolRegistry`) | Smoke en rig Windows **parcial**: la corrida del 2026-11-07 (sandbox, `main` `749c9716`) dio E1–E7 PASS con los límites declarados (E1 por la GUI es derivado: la GUI no persiste el JSON, H-5); resumen, límites y hallazgos en la [guía de smoke](operations/etapa6_smoke_rig.md) §9, y el informe completo con los JSON crudos queda fuera del repo. **Falta:** el bridge USVFS (**no validado**, H-7), el contenido real del merge (el perfil no tenía leveled lists: Bashed Patch de 230 B) y verificar en hardware la tarjeta de la GUI con `wrye_bash_exe` (#882); los demás escenarios no ejecutados o heredados los declara la guía, que es la fuente y que esta fila no duplica | `tests/test_wrye_bash_asistida.py`; `tests/test_wrye_bash_cableado_asistido.py` (ancla por AST que enumera las superficies + E2E sin `HITLGuard` y GUI con `auto_approve=False`); `test_wrye_bash_retiro_headless.py` (ancla del retiro); `tests/test_etapa6_testigo_durable.py` (53 funciones / 79 casos + anclas AST y de firma, incluido en `test-posix-core`); `tests/test_hitl_destructive_gate.py`; `tests/test_dispatcher_dependencies.py`; `tests/test_destructive_strategies_error_contract.py`; `tests/bdd/test_mapa_sop_features.py`; `tests/test_ci_platform_policy.py`; `test_contrato_argumentos_cli.py`; `test_contrato_veredicto_de_exito.py`; humano |
| Contrato de errores de las estrategias destructivas restantes (#726) | Cerrado | `generate_animations`, `quick_auto_clean` y `generate_bashed_patch` pasaron a registrar `ErrorWrappingMiddleware` + `DictResultGuardMiddleware` (+ gate HITL en aquel corte, en el mismo orden que `generate_lods`, #722, #592 finding 6); tras el retiro del camino headless de Wrye Bash (#862) y de su gate HITL (ADR 0016 §7), `generate_animations` y `quick_auto_clean` siguen en `DESTRUCTIVE_TOOL_PATTERNS` con la tripleta completa y `generate_bashed_patch` conserva `[ErrorWrappingMiddleware, DictResultGuardMiddleware]` sin `HitlGateMiddleware` | Residual **documentado y fuera de alcance** (no lo cierra esta fila): con `allow_unattended=True` el gate devuelve `next_call()` ANTES de invocar `_validate_for_approval`, así que ese atajo no valida payload. No es un camino de producción — `orchestration_composition.py:372` inyecta siempre un `hitl_guard` y el flag sólo se usa en tests — pero queda registrado | `test_destructive_strategies_error_contract.py` (contrato de wrapping/dict-guard sobre las 3 + ancla sobre `DESTRUCTIVE_TOOL_PATTERNS` + ancla exacta `[ErrorWrappingMiddleware, DictResultGuardMiddleware]` en `generate_bashed_patch`) |
| Etapa 9 desatendida y operable en remoto (#661) | Parcial | #661 (PR #740, **mergeado en `main`** como `3e89ff3a`, 2026-10-18): `interaction_mode` explícito (`asistido` default / `desatendido`, sin fallback entre modos); contratos de UI por `(tool, exe_sha256)` para Alpha-209 SSE; driver UIA con helper descartable por paso, ledger exactly-once y re-validación anti-TOCTOU; guarda durable de presets; aprobación remota de la configuración y de los modales conocidos (categoría `dyndolod_desatendido`, nunca auto-aprobada); tool `generate_lods`/`lods_status` del agente como trabajo en segundo plano delegando en el servicio del supervisor; la aprobación remota se toma ANTES del lock de etapa 9 y del move-aside (un "no" no muta nada); y desde la auditoría SEC-01 (2026-12-25) la tool del agente, en modo **asistido**, pide además la autorización de la corrida en el gestor del trabajo —después del checklist y de la evidencia de etapas previas, antes de `create_task`— con el mismo aprobador de LOOT/Pandora/BodySlide (`tests/test_etapa9_pide_aprobacion.py`); guard de etapas previas (SOP §5 regla 2) en toda superficie que pida el modo desatendido: remota (con override del operador) y dispatcher (sin override) | **PASS STANDALONE REAL (2026-10-19)**: corrida desatendida TexGen→DynDOLOD de punta a punta sobre Alpha-209 real en rig aislado, con `Ignore`/`Start`/`Advanced >>>`/`OK`/`Save and Exit` pulsados por UIA **exactly-once** por el código productivo (sin operador local), post-check del runner verde, presets restaurados byte-exactos y handoff `completed` (evidencia: `docs/validation/2026-10-19_pr661_unattended_windows_real_rig/final-report.md`). **PASS BROKERED REAL (2026-10-19)**: segunda corrida desatendida completa sobre MO2 2.5.2 (rev `9c130cbf`) + USVFS 0.5.6.1 en instancia **portable aislada** con perfil `UnattendedBroker`: `data_visibility_domain=virtual_usvfs`, bridge real, canary atestado por worker + nieto, `startApplication` real, TexGen y DynDOLOD bajo USVFS con todas las acciones UIA exactly-once (`texgen_start`/`texgen_exit`/`dyndolod_modal_ignore`/`dyndolod_advanced`/`dyndolod_begin_ok`/`dyndolod_save_exit`) y **handoff brokered automático** (sin materialización manual) ⇒ `UNATTENDED_BROKERED_PASS`. **No ejercitado**: Telegram como canal (no configurado en la máquina: se sustituyó sólo el TRANSPORTE del `HITLGuard`, el adaptador/categoría/900 s son los productivos) y dynamic LOD (DLL NG ausente). Límite de entorno nuevo: **F3** lanzar MO2 desde un proceso no interactivo hace fallar la inyección USVFS (`ERROR_ACCESS_DENIED` con cualquier exe), así que en esta máquina MO2 se abre una vez por el operador como setup (las GUIs de las herramientas las opera Sky-Claw). Defectos que el rig destapó (el detalle y el estado de cada uno viven en la fila F1/F2/F3 de esta tabla): **F1** `F1_FIX = IMPLEMENTADO` / `F1_RIG = PENDIENTE` — el `Error:` del modal *stitched object LOD textures* ya está en `NO_FATALES_DEL_DOMINIO` con la instrucción completa (#793), así que no tumba una corrida que el operador autorizó continuar; **F2** `F2_FIX = IMPLEMENTADO` / `F2_RIG = PENDIENTE` — el `INVOCAR` del modal (#775) y el `ESCRIBIR_OUTPUT` (#790) reobservan con presupuesto finito antes de actuar, así que un hueco transitorio de observación UIA se relee dentro de ese presupuesto en vez de abortar el paso. Ninguno de los dos arreglos se ejercitó todavía en un rig Windows real. Pendientes: (a) medir los controles de worldspace (hoy no hay `WORLDSPACE_MISMATCH`: se aprueba la huella del preset en disco); (b) **cerrado (P-3c-1)**: la tarjeta de DynDOLOD tiene un selector de modo por conexión (`asistido` por defecto, `desatendido` aprobado por el canal remoto), `on_ritual_run` despacha `{"interaction_mode": …}` explícito y «Continuar DynDOLOD» hereda el modo de la corrida (`tests/test_gui_modo_de_interaccion.py`; falta verlo en un navegador real); (c) `--mode telegram` no levanta supervisor y la tool lo informa; (d) **cerrado (D-3, decisión del owner del 2026-11-11)**: la corrida ASISTIDA de `GenerateLodsStrategy` también verifica las etapas previas y, si faltan, pide la confirmación del operador de la GUI (modal con categoría propia `dyndolod_etapas_previas_asistido`, nunca auto-aprobada por «Modo local»; sin confirmación o sin canal no arranca; el «Continuar DynDOLOD» pasa por el mismo guard); `test_dyndolod_etapas_previas_asistido.py`, `test_etapas_previas_lods.py`. **Base:** los rigs se ejecutaron sobre `6abf20d0`; `main` avanzó después (PR #750 mergeado como `99aaba03`, más #753/#755) y **no se re-ejecutó** sobre esos commits **Progreso visible (H-11):** el latido del runner entrega por un callback una muestra de hechos (herramienta, segundos, tamaño del log, segundos sin cambios) que el servicio guarda como `progreso_actual` (de UNA corrida) y publica como `pipeline.dyndolod.progress`; `lods_status` la expone como `progreso`, con la edad de la muestra, solo con el trabajo vivo. Sin veredicto «colgado»: son hechos. **H-11 en la GUI (P-3c-2):** la tarjeta de rituales muestra el progreso del trabajo vivo con los mismos hechos que `lods_status` (`dyndolod_progreso.progreso_en_hechos`, una sola función; los consumidores de `progreso_actual` siguen congelados por AST: `lods_status` y la lectura de la GUI). **Falta de H-11:** verlo en un navegador real, un aviso periódico por Telegram, y medir en un rig si bajo USVFS el log aparece en la ruta que mide el runner (si no, tamaño y antigüedad quedan en `null` y solo vale el tiempo) **Alta de builds (H-8):** `scripts/dyndolod_medir_contrato_uia.py` mide (solo lectura, por el puerto `ObservadorUIA`) la UI de un proceso vivo y diagnostica qué piezas del contrato congelado valen en ese build (`compatible`/`difiere`/`incompleto`; sin observarlo todo nunca es «compatible»; cada captura se clasifica como el driver, con un test de paridad); procedimiento en `docs/operations/dyndolod_alta_de_build_uia.md`. **Falta de H-8:** correrlo sobre la GUI REAL de Alpha-209 y obtener `compatible` (hasta hoy solo se probó con una GUI simulada derivada del propio contrato), y el alta de cualquier build nuevo, que es un PR con evidencia del rig (el script no decide `mecanismo_output`, la política de los modales ni la evidencia) | corrida real 2026-10-19 `docs/validation/2026-10-19_pr661_unattended_windows_real_rig/`; `test_dyndolod_uia_contrato.py`, `test_dyndolod_uia_driver.py`, `test_dyndolod_uia_driver_superficie.py`, `test_dyndolod_presets.py`, `test_dyndolod_desatendido_integracion.py`, `test_dyndolod_desatendido_remoto.py`, `test_etapas_previas_lods.py`; `test_dyndolod_progreso.py`, `test_dyndolod_progreso_servicio.py`, `test_dyndolod_progreso_lods_status.py`; `test_dyndolod_medir_contrato_uia.py`; `test_dyndolod_uia_driver_superficie.py` (los scripts que tocan la superficie UIA, enumerados); humano |
| Etapa 6 (Wrye Bash) — vigencia del testigo durable y simetría M-04 (#866) | Parcial | [ADR 0016](adr/0016-etapa-6-wrye-bash-asistida.md) §7.3. **H-1:** `TestigoDurable.huella_contexto` (`huella_de_contexto`: `plugins.txt` sin la entrada del Bashed Patch + `modlist.txt`) gobierna `preparar` (si solo cambia el contexto conserva la generación y actualiza la huella; abre época nueva sin afirmar build solo cuando el artefacto apareció o cambió su digest y el contexto durable no coincide con el actual) y `verificar` (sin testigo si no coincide; campo `testigo_contexto`); registros de PR D = contexto desconocido; sin TTL por reloj. **H-2:** el agente LLM corre el guard M-04 como las otras dos superficies. **H-3:** anclas del retiro cerradas (funciones de módulo y símbolos de subproceso). **H-4/L-2/L-3:** reintento de `os.replace` en Windows (`winerror` 5/32), errores envueltos y barrido de `.tmp` huérfanos. **L-4:** cifra del retiro corregida (1231 → 676, −555) | Smoke en rig **parcial** (corrida del 2026-11-07 en sandbox; [guía de smoke](operations/etapa6_smoke_rig.md) §9; informe completo fuera del repo): E2 (vigencia) pasó provocando el cambio de contexto con `modlist.txt`, sin un segundo sort real de LOOT; el estado de E6 (Defender activo, H-4) lo lleva la guía. **Falta:** E2 con un segundo sort real de LOOT y lo que la guía deje abierto de E6; límite declarado: crear un mod desde `overwrite` cambia `modlist.txt` y obliga a volver a preparar (dirección segura) | `tests/test_etapa6_vigencia_contexto.py`; `tests/test_wrye_bash_retiro_headless.py`; `tests/test_etapa6_testigo_durable.py`; `tests/test_wrye_bash_lock.py`; humano |
| Etapa 9 desatendida — defectos medidos en la corrida real 2026-10-19 (F1/F2/F3) | Abierto | — (no se corrigió durante el rig: la certificación es del código de `origin/main` sin cambios) | **F1 — `F1_FIX = IMPLEMENTADO` / `F1_RIG = PENDIENTE`** (el ítem sigue Abierto por el rig y por F3): la línea `Error: Found stitched object LOD textures from earlier TexGen generation installed in game folder.` entra a `NO_FATALES_DEL_DOMINIO` con la instrucción **COMPLETA** del modal `texgen_stitched_lod_previo` —no un prefijo— y el ancla enumerativa `test_todo_modal_conocido_del_contrato_es_no_fatal_en_el_log_de_su_herramienta` recorre `CONTRATOS_DE_UI`, así que un tercer modal rompe el test hasta que se le escriba su categoría. El defecto no era «falta un string» sino **dos enumeraciones del mismo hecho que no se hablaban**: el contrato ya sabía que ese modal es benigno y el log lo emite como `Error:`, y la taxonomía exentaba al hermano (`dyndolod_dll_ng_ausente`, vía `("DynDOLOD.DLL", "not found")`) y no a éste — mecanismo medido dos veces (`pr580_real_rig/dyndolod-log.txt:69` y `pr661…/tool-log-excerpt.txt:3`). Se descartó retirar el modal del contrato: fingerprint 3/3 y `Ignore` funciona. Falta la validación en rig Windows real, que este PR no ejecutó; **F2 — `F2_FIX = IMPLEMENTADO` / `F2_RIG = PENDIENTE`** (el ítem sigue Abierto por el rig y por F3; antes decía «CERRADO», etiqueta equivocada para un fix cuya aceptación no corrió): el `INVOCAR` del modal ya reobserva antes de invocar (F2, #775, en `main` como `bc8d8944`) y el `ESCRIBIR_OUTPUT` reobserva antes de la ÚNICA escritura (F2b, #781, PR #790); los dos con presupuesto finito, identidad revalidada en cada vuelta y como máximo una primitiva. Lo que resta de F2 es la validación en rig Windows real, que ni #775 ni #790 ejercitaron; **F3** lanzar MO2 desde un proceso no interactivo hace fallar la inyección USVFS (`ERROR_ACCESS_DENIED` con cualquier ejecutable): el rig brokered exige instancia **portable aislada** y MO2 abierto una vez por el operador; **prohibido** usar o modificar la instancia global de MO2 (el contacto accidental está documentado y revertido). Cada uno con test RED propio / validación de entorno propia | `docs/validation/2026-10-19_pr661_unattended_windows_real_rig/final-report.md` §11; `tests/test_dyndolod_uia_driver.py`, `tests/test_dyndolod_taxonomia_log.py` (anclas existentes) |
| Orden de masters sin validar | Cerrado | `master_order.py`, cableado en Wrye Bash / Synthesis / DynDOLOD | — | `test_master_order.py` (ancla de cableado); auditoría 2026-08-04 (V-7) |
| Segundo parser TES4 sin gate | Cerrado | `test_tes4_parser_invariant.py` | — | auditoría 2026-08-04 |
| MO2 executable path != MO2 instance base_directory | Cerrado | Resolución de `mods/` desde la metadata de la instancia (`ModOrganizer.ini` `[Settings] base_directory`/`mod_directory`, contrato PathSettings de MO2 verificado contra `src/settings.cpp`): `get_mo2_mods_path()` pasa de derivar `<exe>/mods` a la precedencia `MO2_MODS_PATH` → metadata de instancia (portable junto al exe, global bajo `%LOCALAPPDATA%\ModOrganizer`, o deferencia por `MO2_PATH` explícito de datos) → legacy portable → fail-closed; misma fuente para `resolve_modlist_path` (sin split-brain); path final exige `is_dir()` (rechaza archivo). **Wiring de producción cerrado**: `AppContext._construir_raices_sandbox` registra la base de instancia (vía `_raiz_datos_instancia_para_sandbox`, trust boundary explícito: canonicalizar, excluir drive root, exigir `is_dir`); `PathValidator` resultante permite que `get_mo2_mods_path`/`resolve_modlist_path` operen. **Separación INSTALL/DATA/MODS/PROFILE cerrada en #555 (superficie de lectura)**: `get_mo2_path()` es solo INSTALL ROOT con capability gate `is_dir` real sobre el hint inyectado, `get_mo2_instance_data_root()` deriva la raíz de datos de la metadata, los destinos de escritura respetan `mod_directory` por severidades separadas (`get_mo2_mods_path` / `_best_effort` / `_para_destino`), un hint inválido NO degrada a auto-detección (`has_explicit_mo2_install_selection`), el raw del hint se sanitiza igual que el del entorno, y una ancla semántica por AST fuerza a clasificar la raíz que necesita todo consumer nuevo — la superficie MUTANTE monorraíz (`MO2Controller`/grass) sigue abierta en la fila siguiente. La detección del ejecutable (`detect_mo2_path`/`AutoDetector`) y los constructores manuales `<raíz>/mods` de otras superficies siguen enumerados como deuda hermanada en `tests/test_path_resolution_service.py` (ancla) | — | `test_path_resolution_service.py` (incluye `TestWiringProductivoAppContext`, `TestRaizDeDatosDeInstanciaSeparada`, `TestAnclaSemanticaDeRaicesMo2`) |
| MO2Controller monorraíz (grass y surface agente) | Abierto | — | En progreso / implementación integrada en #552, pendiente merge final | Issue #557: MO2Controller split en install_root, data_root y mods_dir (rechaza combinaciones parciales, fail-closed); VFS manifest y broker actualizados a protocolo v2 con data_root y mods_dir explícitos; ritual de grass (GrassProfileManager y GrassRuntimeDepsProvider) consume get_mo2_instance_data_root() y get_mo2_mods_path_para_destino() (write-safe, fail-closed ante mod_directory inválido, MODS_DIR_UNAVAILABLE jamás llega a controller/profile manager); test end-to-end con topología install != data != mods (TestRaizDeDatosDeInstanciaSeparada), anclas semánticas de getters y de constructores manuales de mods actualizadas; test_grass_runtime_deps_provider.py, test_grass_profile.py, test_vfs.py, test_path_resolution_service.py |
| Smoke real de QuickAutoClean | Bloqueado (rig humano) | [Dos ensayos sobre copias en Windows](validation/2026-12-31_quickautoclean.md) con SSEEdit 4.1.5f, cinco pasadas cada uno. Rechazo sin cambios, CRC final y SHA-256 verificados por pasada. Registros brutos fuera del repo. | Confirmar con el operador el recorrido integrado tras T-27 y revisar los pendientes manuales. | humano |
| xEdit Bridge — auditoría nativa y admisión de plugins (ADR 0018) | Parcial | #912, #922, #938, #955; aceptación real en #954 ([validación 2026-11-17](validation/2026-11-17_xedit_bridge_aceptacion_real_post_955.md): oráculo 19/19 `PASS`, `XEDIT_BRIDGE_ACCEPTED_WITH_LIMITATIONS`) | Los límites que declara esa aceptación: sin LLM real en el lazo sobre el código post-#955 y una admisión real por plugin sobre fixtures mínimos (no certifica mods grandes, MO2 en ejecución ni admisiones concurrentes). La GUI no tiene un control que invoque `auditar_plugin_nativo` ni `admitir_plugin_nativo`: hoy se usan desde el agente y el dispatcher. Desde el bridge 2.0.0 (2026-12-30) también consume consultas, vistas previas y publicación de parches por huella; la auditoría y la admisión pasaron el harness de aceptación contra la 2.0.0 real (2026-12-30, 19/19 `PASS` en un laboratorio descartable, sin evidencia versionada). El harness no cubre el catálogo ni la publicación, y falta su aceptación en un perfil MO2 real completo. El ritual «Limpiar Archivos» de la Forja corre QuickAutoClean por `XEditPipelineService`, **no** por el bridge: su smoke real es la fila «Smoke real de QuickAutoClean» | `test_xedit_bridge_client.py`, `test_xedit_bridge_service.py`, `test_xedit_bridge_superficies.py`, `test_xedit_bridge_contexto_obligatorio.py`, `test_qa_xedit_bridge_acceptance_oraculo.py`; evidencia en `docs/validation/evidence-xedit-bridge-real-post955-20261117/` |
| BodySlide — build headless con publicación al mod de salida | Cerrado | PR 2 (2a–2d-2c-2c), PR 3 (#1088, #1091, #1092, #1097, #1101), PR 4 (#1118, #1120, #1122, #1126, #1131), log bajo MO2 (#1139), 4c (#1151, #1161, #1166, #1171), aprobación en el agente (#1187), Activación (#1217, #1244, #1265); rigs reales: [PR 2 2026-12-04](validation/2026-12-04_bodyslide_rig_pr2/RESULTADOS.md) (`DONE_WITH_LIMITATIONS`), [N1 2026-12-09](validation/2026-12-06_bodyslide_rig_n1/ADDENDUM_2026-12-09.md) (4/4 `PASS`, #1173) y [4c 2026-12-12](validation/2026-12-12_bodyslide_rig_4c/RESULTADOS.md) (3/3 `PASS` + selector de la GUI, #1175) | **La barrera `_CONTENCION_BODYSLIDE_VERIFICADA` está en `True` desde el PR C** de la [Activación](design/specs/2026-12-16-bodyslide-activacion-plan.md) (A #1217, B #1244): la GUI y el agente construyen, y el servicio tiene un solo camino, que siempre publica (el legacy se retiró). El rig real, desde la ventana y el agente y sin arnés, corrió dos series el 2026-12-25 ([resultados](validation/2026-12-24_bodyslide_rig_activacion/RESULTADOS.md)). La primera dio `FAIL` en AC-1: MO2 no acepta `Sky-Claw BodySlide Scratch` deshabilitado. El PR C ahora lo exige habilitado y rechaza una copia de la configuración de BodySlide que tape la sembrada, y la segunda dio `PASS` en los seis casos. Un auditor distinto dio APTO CON LIMITACIONES ([informe](validation/2026-12-24_bodyslide_rig_activacion/AUDITORIA.md)) y el propietario firmó el 2026-12-26. Nada bloquea el cierre; quedan límites aceptados. **Salidas cuando queda trabado, probadas con MO2 real el 2026-12-27** ([resultados](validation/2026-12-27_bodyslide_rig_salidas/RESULTADOS.md)): el comando (#1296) y el botón (#1302) cumplen. La prueba mostró dos defectos, ya corregidos y repetidos en el rig con **PASS** (4/4): el rescate (#1299) se salteaba si Sky-Claw se reabría antes de 10 minutos (#1315), y el broker descartaba una construcción buena si el lanzador tardaba más de 5 s en cerrar (#1316). Queda **abierto** uno menor: tras una restauración fallida, abrir BodySlide lo muestra vacío y con avisos de permisos engañosos. El presupuesto del build sigue en 600 s hasta medir un grupo grande. Límites aceptados por el plan (§3) o abiertos (§8): A7 (`WRITE_OUTSIDE_STAGING` reservado, sin emisor), A1 (no alcanzable en rig sin tocar bridge/worker), A14 automática, `CONFLICT_BETWEEN_GROUPS` en HOLD, los `.tri` sin verificar, D7 con el exe pisado por otro mod (falla cerrado en el worker) y un BodySlide abierto y cerrado durante la construcción | `test_bodyslide_servicio.py`, `test_bodyslide_servicio_publicacion.py`, `test_bodyslide_journal.py`, `test_brokered_bodyslide.py`, `test_bodyslide_censo_de_procesos.py`, `test_vfs_teardown_deadline.py`, `test_bodyslide_selector_ganador_gui.py`; humano (rig) |
| Grass Cache Helper NG: nuevas activaciones sin caché bloqueadas (PR-A grass cache) | Cerrado | PR-A (este PR) | Un GCH que YA estaba habilitado sin caché queda habilitado: `setup_tools` solo lo advierte e informa `gch: habilitado_previamente` (apagarlo es decisión del operador). Resto del plan de Grass Cache (PR B–N: lector del overlay, preflight, clon sin proveedores, instalador con pin, contratos INI, manifiesto, publicación, estado/activación, Seasons, superficies, Stage 9). La regla fija de PR-A (nunca habilitar GCH) se reemplaza en PR-L por la política por estado. GCH físico en `Data/` (fuera de MO2) no lo ve el embudo: lo cubre el preflight de PR-C. | `test_grass_consumo_embudo.py` (embudo de `modlist.txt` con censos AST de escritores, llamadores y lectores; superficies `setup_tools`, `toggle_mod` e `install_mod_from_archive`; módulos `*grass*.py` en mypy estricto) |
| Grass Cache: Manifiesto v1 cerrado y cobertura W (PR-H grass cache) | Cerrado | PR-H (rama `feat/grass-pr-h-manifiesto`) | `grass_manifiesto.py` implementa el esquema v1 cerrado (`SCHEMA_VERSION_MANIFIESTO=1`), huella SHA-256 (plugins y orden, `[Grass]` efectivo, SHA de DLLs NGIO/GCH/Seasons, `GrassControl.ini` con `Smooth-grass-placement` por F0-E2, `gch_ini` y `seasons_ini` con consumo productivo anclado, y alcance `W`), inventario y verificación fail-closed de `.cgid`. `list_grass_worldspaces.pas` + `grass_analyzer.py` reportan `No Grass` vía prefijo `WSNOGRASS` (4 campos) y `no_grass_worldspaces=` sin romper la sincronía de 4 campos de `WSGRASS`. `grass_cache_verdict.py` integra `cobertura_w` como métrica de calidad (`completa_w`/`parcial_w`) respetando F0-E4 (no bloqueante). Pendiente en slices siguientes: Fase A bajo broker (PR-I, rig obligatorio) y publicación P4 (PR-J/K). | `test_grass_manifiesto.py` (incluye ancla de consumo productivo de `gch_ini`/`seasons_ini` y I-6 mypy estricto), `test_grass_scripts_sync.py`, `test_grass_analyzer.py`, `test_grass_cache_verdict.py` |
| Grass Cache: Fase A bajo VFS Broker sobre el clon (PR-I grass cache) | Parcial | PR-I, #1172 (rama `feat/grass-cache-pr-i-fase-a-broker`, `PR_I_IMPLEMENTED_RIG_PENDING`) | `BrokeredXEditGrassRunner` (`sky_claw/local/mo2/brokered_xedit_grass.py`, mypy estricto) + `tool_id="xedit_grass"` en `vfs_contracts.py` / `vfs_worker.py` (solo lectura, `mutation_targets == ()`, allowlist cerrada de ejecutables y scripts canónicos verificados por SHA-256, `-D:` virtual, `-P:`, `-M:` e `-I:` del clon, `-R:` en directorio nuevo y detección de fallos silenciosos). `GrassCacheService.analyze_prerequisites` exige `vfs_broker`, adquiere locks `grass-cache` → `load-order`, clona el perfil, aplica `conflicting_mods` solo en el clon, prepara el modlist brokered y ejecuta `teardown()` en `finally` (incluida cancelación). Superficie hermana `xedit_readonly_tool.run_xedit_script` rechaza `XEditRunner` standalone para scripts de grass. La prueba de PR-M cubre los dos scripts. Queda el caso exclusivo de un plugin del overlay con un mundo propio de `scripts/qa/grass_pr_i_rig_smoke.py` en Windows/MO2/USVFS. | `test_brokered_xedit_grass.py`, `test_vfs_worker.py`, `test_vfs_fence_de_supervision.py`, `test_vfs_job_identity_broker.py`, `test_loot_visibilidad_brokered.py`, `test_grass_cache_service.py`, `test_grass_preflight.py`, `test_grass_overlay.py`, `test_xedit_agent_readonly_policy.py` y la validación de PR-M |
| Grass Cache: publicación P4 por perfil (PR-K grass cache) | Parcial | PR-K (rama `feat/grass-pr-k-publicacion`, `PR_K_IMPLEMENTED_RIG_PENDING`) | `grass_publicacion.py` (mypy estricto) publica el caché certificado en `mods/SkyClaw - Grass Cache [<P>]` sobre la mecánica genérica de PR-J. **D-K1:** `generate` captura el manifiesto v1 bajo el lock y antes del teardown, y sólo si la corrida quedó certificada escribe de forma atómica el certificado en `.skyclaw/grass/certificados/<hash16>.json`; `publicar` exige que `overwrite/Grass` sea idéntico y que la COPIA tenga el SHA certificado. **D-K2:** el arranque (`reconcile_grass_publicaciones`, lock `grass-cache`, almacén propio `grass_publicacion`) recupera cada journal y deja en `HOLD_IDENTIDAD` sin tocar todo `grass-*` sin un único perfil. **D-K3:** prefijo `grass-<sha256(perfil.casefold())[:16]>-`. **D-K5:** nombre de perfil validado contra Windows y `MAX_PATH` sobre la ruta más larga (staging, backup o mod). Procesos (MO2 y juego), journal pendiente, certificado y `overwrite/Grass` se verifican DENTRO de `grass-cache` → `load-order`; inventario, SHA y copia corren en hilos. **D-K4 levantado por PR-L:** los INIs de consumo, el apartado de `overwrite/Grass` y la activación en `modlist.txt` los hace `grass_activacion` (ver fila de PR-L); la entrada pública `publicar_grass_cache` sigue publicando sin INIs y deja el mod deshabilitado. **Limitaciones 🟡:** la huella certificada no incluye todavía `[Grass]` efectivo ni los SHA de las DLL (sólo puede volver *obsoleta* la caché, nunca fresca); ~~sin la guarda de PR-D, regenerar en modo NEW con el mod habilitado a mano puede borrar los `.cgid` publicados vía USVFS~~ **resuelto en PR-D:** el clon apaga el mod de caché antes de generar y lo re-verifica (ver fila de PR-D); la detección de MO2 abierto es por nombre de proceso; una caída entre el rename y `PUBLISHED` deja el journal en `HOLD` (`CONCURRENT_MODIFICATION`) **y** la reserva durable de `load-order` retenida, que bloquea LOOT y toda mutación del orden de carga hasta `--mode load-order-cutover --cutover-action reservation-release` (asimetría con BodySlide, que no participa de `load-order` y sólo deja el journal en `HOLD`; una cancelación ANTES del journal sí libera la reserva, review Codex #1209). **Pendientes 🟡 (review CodeRabbit #1209):** abrir y cerrar el journal usa `asyncio.to_thread` y no `mutar_hasta_terminal`, igual que su hermano BodySlide (`bodyslide_service._confirmar`): se corrige en un PR que cubra a los dos; ~~un `ROLLBACK_PENDIENTE` acredita el cierre con el journal abierto~~ **resuelto en PR-L (D-L5):** con el journal abierto, `ROLLBACK_PENDIENTE` y `LEASE_PERDIDA` ya no acreditan el cierre (`cierre_acreditable`); la reserva queda retenida y el mensaje nombra el comando de liberación. La huella lee `plugins.txt` con `latin-1` (encoding `System` de MO2, igual que `vfs_attestation`). La Forja y el agente acceden por el servicio compartido de PR-M. La pasada normal del rig de PR-M publicó 315 archivos y verificó sus SHA-256. Falta interrumpir y recuperar una publicación en el rig. | `test_grass_publicacion.py` (contrato, recuperación, guardarraíles TOCTOU/loop/casefold, censo de call sites, anclas anti-INI y de arranque), `test_grass_cache_service.py` (certificado), `test_rollback_reconciler.py`, `test_publicacion_de_mod.py`, `test_bodyslide_journal.py`, `test_grass_overlay.py`, `test_borrado_recursivo.py`; [prueba de publicación](validation/2026-12-31_grass_cache_desatendida.md) con registros fuera del repo |
| Grass Cache: estado y activación por perfil (PR-L grass cache) | Parcial | PR-L (rama `feat/grass-pr-l-activacion`, `PR_L_IMPLEMENTED_RIG_PENDING`) | `grass_activacion.py` (mypy estricto). **D-L4:** `estado_grass` con vocabulario cerrado y precedencia congelada (`bloqueada_por_journal` > `bloqueada_por_reserva` > `consumidor_sin_cache` > `conflicto_multi_perfil` > `sin_cache` > `no_certificada` > `obsoleta` > `sombreada` > `sin_publicar` > `fresca`); informa TODOS los diagnósticos, incluido journal en HOLD + reserva retenida con token y comando de liberación. **D-L1:** `MO2Controller.aplicar_transicion_grass` deduplica el mod de caché y lo deja en la prioridad máxima (debajo de los `#`), conservando BOM, en UNA escritura por el embudo; la política del embudo (`grass_consumo`) exige el invariante **estructural** (habilitado, ganador, certificado, manifiesto) y sólo con `PermisoDeActivacionGrass` admite habilitar GCH; deshabilitar GCH siempre pasa; con GCH activo se rechaza todo lo que rompa o empeore el invariante, y se preserva el precedente de PR-A para mods ajenos. **D-L3:** `GrassControl.ini` (`Use-grass-cache=True`, `Only-load-from-cache=False` en modo tolerante (F0-E4), claves del usuario conservadas) y `GrassCacheHelperNG.ini` (`SetGrassLoadCreate=0`, validado con el parser de GCH; se crea si GCH no trae uno) viajan DENTRO del mod publicado, con el gate de sombra compartido. **D-L2:** apartado de los `.cgid` certificados en `<data_root>/.skyclaw/grass/apartados/<run_id>/` con journal propio (mismo volumen, SHA antes y después, ajeno/alterado ⇒ fail-closed, no-`.cgid` intactos); el arranque lo recupera (`reconcile_grass_apartados`, lock `grass-cache`). **D-L6:** una sola toma `grass-cache` → `load-order` y `_publicar_bajo_locks` sin anidar; fallo en pasos 4–6 revierte el apartado y el modlist por el embudo (deshabilita GCH y, si no estaba habilitado antes de la transición, también el mod de caché, que trae los INIs de consumo), nunca el mod `PUBLISHED`. **D-L5:** fix de `grass_publicacion.py:717` (ver fila de PR-K). **Limitaciones 🟡:** CRLF depende de la primitiva compartida `_write_modlist_atomic` (modo texto: CRLF sólo en Windows); no se modela `overwrite_directory` personalizado de MO2; los mutadores del modlist siguen sin participar de `load-order` (trampa #22); la exención del clon por marcador queda para PR-D; el INI base de GCH sale de la carpeta del propio GCH; la huella sigue sin `[Grass]` ni SHA de DLLs. La Forja y el agente acceden por el servicio compartido de PR-M. En el rig de PR-M se verificó el estado fresco al activar y al desactivar, y la persistencia del mod. Queda ver el pasto en partida. | `test_grass_activacion.py` (estado, activación, reversión, apartado y recuperación, E2E con `os._exit` real, política del embudo, anclas de llamadores y arranque), `test_grass_publicacion.py` (D-L5), `test_grass_consumo_embudo.py`, `test_mo2_modlist_priority.py`, `test_grass_ini_contracts.py`, `test_rollback_salida.py`, `test_borrado_recursivo.py`, `test_bodyslide_journal.py`, `test_grass_overlay.py` (I-4), `test_mo2_gates_grafia_read_enabled_mods.py` y `test_mo2_modlist_identidad_sin_mayusculas.py` (identidad canónica #852); [prueba de activación](validation/2026-12-31_grass_cache_desatendida.md) con registros fuera del repo |
| Grass Cache: clon sin proveedores de `grass/` (PR-D grass cache) | Cerrado | PR-D (#1222, squash `4757c60b`, `PR_D_RIG_PASS`) | **Invariante I-2:** al generar, el `grass/` que ve NGIO en el clon es exactamente `overwrite` (con flag vacío NGIO hace `remove()` de todo `.cgid`/`.dgid`/`.fail` que ve vía USVFS). `grass_overlay.clasificar_proveedores_de_grass` (mypy estricto) clasifica cada proveedor con la tabla `TABLA_I2` congelada: `overwrite` permitido; mod de caché propio legítimo (`grass/`, manifiesto, `meta.ini` y los dos INIs de consumo) y mods solo-caché excluibles; mod de caché de otro perfil, mod híbrido, enlace (raíz, `grass/` o anidado; `ganador_del_overlay` tampoco lee a través de una raíz de capa enlazada), ilegible y caché en `Data` real bloqueantes (**D-D3:** híbrido ⇒ fail-closed). **D-D4:** el mismo clasificador corre en el preflight (`proveedor_grass_no_excluible`, `cache_fisico_en_data`) y sobre el clon vía `GrassProfileManager.excluir_proveedores_de_grass`; `generate()` apaga `conflicting_mods` antes, excluye `[P]` y recién entonces corre `build_config_mod` (corrige el loop D2). **D-D6:** con GCH habilitado se exige `SetGrassLoadCreate=1` y el VFS Broker. **Smoke real Windows/MO2 (`PR_D_RIG_PASS`):** validado sobre `14bc306b` (358 passed en NTFS incluyendo 8 tests de junction, escenarios 1 y 2a–2d PASS, rollback SHA-256 100 % intacto, 0 clones huérfanos). **Limitaciones 🟡:** `.bsa` sin inspeccionar; GCH físico en `Data` (#1228 #3); canario/inyección INI de GCH diferidos (D-E5); D-D7 diferida; `grass_activacion.py:467` (D-D9, #1219). | `test_grass_overlay.py`, `test_grass_profile.py`, `test_grass_cache_service.py`, `test_grass_preflight.py`; rig real Windows/MO2 (`14bc306b`, `G:\Tests_Agentes\pr-d-rig-smoke-20261219-084550\pr_d_rig_smoke_report.json`, informe fuera del repo) |
| Grass Cache: seguridad de borrado USVFS y levantamiento de HOLD (PR-E grass cache) | Parcial | PR-E, #1231 (rama `feat/grass-pr-e-seguridad-usvfs`, `PR_E_RIG_PASS`, commit `a5696761c`) | #1246 bloqueó la generación sin atribución del proceso de Skyrim. PR-M exige un broker con esta capacidad y mantiene el rechazo `NGIO_BROKERED_UNAVAILABLE` si falta. R1 y R2 midieron la cobertura de archivos sin lanzar Skyrim. La evidencia sobre el proceso individual se sigue en PR-M. Pendientes 🟡 menores en #1235. **D-E1/D-E2 (re-verificación anti-TOCTOU pre-lanzamiento y pre-probe + cierre de `#1228` #2):** `vfs_attestation` expone `digest_seccion_modlist`, `capturar_modlist_bytes_seguro` y `exigir_challenge_con_modlist` reusando exactamente el framing de `_state_section` y `_raw_bytes_payload` del fingerprint v2. `ganador_del_overlay` acepta `modlist_bytes`; `_clasificar_clon`, `_gch_del_clon` (sin `read_text` directo) y `autenticar_evidencia_i2` (post-`preparar_modlist_brokered`) consumen bytes autenticados link-safe; `GrassCacheRunner` re-verifica `Data\Grass`/enlaces en `_corte_del_primer_lanzamiento` y valida `challenge.section_digests["modlist.txt"]` en **cada** invocación de `_lanzar_ngio_brokered` (incluido el 2.º relanzamiento). **D-E3:** `NEW` y `REBUILD` levantan `ack_usvfs_no_verificado` solo con `EvidenciaI2Autenticada` + `vfs_broker` + identidad de perfil/clon + sin `hold_usvfs_incidente.json` (`cobertura_usvfs="i2_broker_verificada"`); `REBUILD` sigue exigiendo token y respaldo verificado; sin broker el `ack` sigue siendo obligatorio; `describe_for_approval` es honesto antes de clonar. **D-E4:** snapshot previo y verificación post-corrida incondicional de `[P]` y `mods_excluidos` (incluso tras `cancelled`/`timeout`/excepción); cualquier alteración invalida certificación (`integridad_proveedor_excluido_violada`) y persiste atómicamente `hold_usvfs_incidente.json` (válido o corrupto/ilegible bloquea con `usvfs_incidente_integridad`). Si falla la lectura del snapshot PREVIO, la corrida se corta sin HOLD (NGIO no se lanzó) y se puede reintentar. Log de incidentes I-2/GCH antes del teardown (`#1228` #1). **Cierre `D-E6` (`PR_E_RIG_PASS`, MO2 `2.5.2` / USVFS `0.5.6.1`):** R1a demostró borrado físico directo en mod activo sin tombstone/CoW (R1b borró `overwrite`, R1c borró copia B preservando A); R2a–R2d verificaron `cobertura_usvfs="i2_broker_verificada"` sin `ack`, atestación de `modlist.txt` (`b3925095…`), aislamiento I-2 (`FileNotFoundError`), integridad post-corrida y prueba negativa `hold_usvfs_incidente.json` → `usvfs_incidente_integridad`, con rollback `307/307` SHA-256 (`docs/validation/2026-12-19_usvfs_remove_pr_e.md`). **Limitación 🟡 operativa:** en el 1.º intento de R2 MO2 `2.5.2` reescribió `modlist.txt` (`LF→CRLF` + `-F0 Seasons 1.9.2 (Nexus)` sin listar en `NGIO_Descartable`), atrapado fail-closed por `VfsAttestationError`; en `R2a intento 0` el cold start del worker no congelado superó el timeout del nieto (`10 s`). | `test_grass_overlay.py`, `test_grass_profile.py`, `test_grass_cache_safety.py`, `test_grass_cache_runner.py`, `test_grass_cache_service.py`, `test_grass_cache_strategy.py`, `test_grass_cache_verdict.py`; [docs/validation/2026-12-19_usvfs_remove_pr_e.md](validation/2026-12-19_usvfs_remove_pr_e.md); evidencia cruda `G:\Tests_Agentes\pr-e-usvfs-remove-20261219-211450\pr_e_rig_report.json` (fuera del repo) |
| Grass Cache: generación desatendida en la Forja y el agente (PR-M grass cache) | Cerrado | PR-M (`PR_M_RIG_PASS`, pasada normal) | La Forja y el agente envían las cinco operaciones al mismo dispatcher. Comparten trabajo, progreso y aprobación vinculada al perfil y al análisis. El worker verifica la imagen, la pertenencia al Job y la salida de Skyrim con el mismo handle. El flujo normal requiere LOOT en el perfil, el puente, NGIO y una única pasada. Las pasadas estacionales (PR-S) y la integración con la etapa 9 (PR-N) siguen pendientes. En la copia de R0 se completaron ambos scripts, la generación certificada de 315 `.cgid` nuevos de `WhiterunWorld`, la publicación, la activación y la desactivación con verificación SHA-256. Un intento inicial con error de SKSE se rechazó sin certificar. | [Guía de uso](operations/grass_cache_desatendida.md), [validación](validation/2026-12-31_grass_cache_desatendida.md), registros de R0-g fuera del repo. `test_grass_despacho.py`, `test_grass_trabajos.py`, `test_grass_panel.py`, `test_grass_generacion_e2e_windows.py`, `test_vfs_ngio_handler.py` |
| Smokes reales restantes | Bloqueado (rig humano) | — | Scripts `.pas`, GUI/FOMOD y Telegram end-to-end. El rig Windows + MO2 sobre `d780eee8` (NEW, cancelación y RESUME) levantó `NGIO_B4_HOLD_PENDING_D01` para ese recorrido (`docs/audits/2026-11-28_d01_r6_remediacion.md` §R7.5.15). La comprobación de identidad y salida de Skyrim introducida después de #1246 se sigue en PR-M. La prueba de PR-E cubrió USVFS sin lanzar Skyrim. | humano |
| Residuos OODA de bajo valor | Abierto | — | Solo retomar agrupados si cambia su relación esfuerzo/impacto | historial OODA §3 |
| Residuos de crash logging | Abierto | #383 cerró F1/F2 reales | Cinco deudas sin víctima productiva actual | historial OODA, addendum #372 |
| Preset de TexGen desvía `OutputPath` | Parcial | #661 (PR #740, **mergeado en `main`** como `3e89ff3a`), **sólo para el modo desatendido**: el driver escribe el campo Output con el root administrado, lo relee antes de Start y no arranca si no coincide (`OUTPUT_READBACK_MISMATCH`); el preset se snapshotea durable antes del spawn y se restaura verificado por SHA al terminar | La precedencia quedó **medida en los dos binarios** por T5-v2 (informe commiteado: `validation/2026-09-10_t5v2_dyndolod_stage9.md`): TexGen pre-carga el preset al abrir el wizard; DynDOLOD la aplica al entrar en Advanced. En modo **asistido** (default) sigue sin mecanismo: lo corrige el operador. El **modo desatendido quedó validado en rig real (2026-10-19, standalone y brokered)**: escritura + readback del Output por UIA, convergencia tras la recarga de preset y restauración verificada por SHA (evidencia: `docs/validation/2026-10-19_pr661_unattended_windows_real_rig/`). El **modo asistido** sigue sin mecanismo (lo corrige el operador) y la fila queda **OPEN** para ese modo — ver sección propia abajo y la fila «Etapa 9 desatendida y operable en remoto (#661)» | rig T5 2026-08-11 (`INFORME_T5_ARGV_DYNDOLOD_ALPHA209.md` §7.3 — informe fuera del repo, ver la sección propia abajo); T5-v2 2026-09-10 midió la precedencia en ambos binarios con corrección asistida y cero escrituras al decoy (informe commiteado: `validation/2026-09-10_t5v2_dyndolod_stage9.md`) |
| Clasificación del log de la etapa 9 | Parcial | T2: taxonomía de tres cajas (`MARCADORES_DE_COMPLETITUD`, `NO_FATALES_DEL_DOMINIO`, `PATRONES_TERMINALES` + `clasificar_log`), veredicto `rc == 0` **AND** artefacto requerido presente en el subroot exclusivo **AND** completitud **AND** sin terminales en los DOS lanzadores, decodificación utf-8→cp1252→`replace`, y SOP §2.9 punto 3 enmendado (el log ausente pasa de warning a fallo). **La taxonomía del veredicto entera —completitud, terminales y warnings/no-fatales— se evalúa sobre la evidencia atribuible a ESTA corrida, y la atribución se DEMUESTRA:** el log se firma antes de lanzar con `(tamaño, sha256 del contenido)`, después de la corrida se re-firma el prefijo, y sólo si sigue intacto se clasifican los bytes que la corrida agregó, así que ni un marcador ni un terminal heredados influyen el veredicto cuando el binario apendea (dyndolod.info: el log normal apendea entre sesiones; el debug log es por-sesión); y si la frontera temporal es indeterminada (el log no se pudo sondear antes o después), la corrida falla por ese motivo sin atribuirle ninguna línea histórica | **Volcar el log real completo contra la taxonomía.** Las fixtures se armaron desde las CATEGORÍAS del §11.4 del informe, no desde las 121 ocurrencias: si alguna cae fuera de la lista de no-fatales, la regla fail-closed la clasifica terminal y una corrida buena sale roja. Requiere el log de rig, que no está en el árbol. **Volcado ejecutado el 2026-10-24 sobre los dos logs reales que SÍ están en el árbol** (`docs/validation/2026-09-13_pr580_real_rig/`): DynDOLOD 10.937 líneas, sesión única (`[00:00]`→`[05:39]`, un solo `Using Output Path`, un solo marcador), **118 líneas `Error:` → 0 terminales**; TexGen 623 líneas, 1 `Error:` → **0 terminales**. La taxonomía no sobrerrechaza ninguno de los dos. La única categoría fuera de la lista apareció en el rig 2026-10-19 —el `Error:` del modal de arranque que el operador había autorizado— y es F1, corregida en la fila hermana de esta tabla. Lo que sigue fuera del árbol es el log **íntegro** de ese rig: los recortes commiteados alcanzan para la línea, no para el volcado completo. Los dos residuales de la firma mtime+tamaño quedaron CERRADOS: (a) mtime sin crecer y (b) reemplazo que termina más grande ya no se toman por evidencia de esta corrida, porque la firma previa incluye el digest sha256 del contenido y el prefijo se re-firma después de la corrida — el recorte sólo procede con el append DEMOSTRADO, y si no se puede demostrar la corrida falla cerrado. Lo único que sigue abierto de esta fila es el volcado del log de rig | `test_dyndolod_taxonomia_log.py` (dict congelado, tres cajas, caso aislado sin marcador, marcador rancio con y sin append + su contracara, `test_un_terminal_de_una_sesion_anterior_no_enrojece_esta_corrida` parametrizado TexGen+DynDOLOD, `test_con_frontera_indeterminada_no_se_atribuyen_terminales_historicos`, los dos encodings y el byte que ningún codec acepta), `test_dyndolod_service.py` (gate de terminales aislado por lanzador); rig 2026-08-10 (informe fuera del repo) |
| Candidato de salida de TexGen | Cerrado | `DynDOLODRunner.TEXGEN_OUTPUT_NAME = "textures"`; preflight, manifest, frescura y packaging comparten `root/textures`; el mod conserva `textures/` como raíz Data-relative | —; el desvío por `OutputPath=` del preset sigue abierto en la fila anterior (T5) | `test_dyndolod_service.py`, `test_output_targets.py`; rig T5-B Alpha-209: escritura física observada en `<administered_root>/textures` (evidencia aportada para T3, informe fuera del repo) |
| Fronteras del handoff TexGen → DynDOLOD | Cerrado | Las TRES, fail-closed. El layout físico correcto destapó tres agujeros que el candidato roto contenía por accidente, y los tres se cierran negándose a afirmar lo que no se puede probar. **A — ownership:** la raíz administrada la comparten las dos herramientas, así que empaquetarla entera absorbía `root/textures` dentro de "DynDOLOD Output"; ahora la raíz NO es una unidad empaquetable (la detección sigue reconociéndola: se prohíbe el ownership, no el hallazgo), y la regla es abstracta —*namespace compartido ≠ namespace empaquetable*— no un filtro por el nombre `textures`. **B — propiedad:** el staging de TexGen entra al move-aside del servicio ANTES de lanzar, así que nace vacío y "lo que hay adentro" pasa a ser "lo que esta corrida generó"; la frescura era un predicado ∃ y nunca pudo ser ∀. El destino exacto quedó declarado en `rollback_reconciler` para que su residuo no quede huérfano tras una muerte dura. **C — visibilidad:** empaquetar en `mods/` no demuestra nada sobre lo que DynDOLOD lee; el gate (mode-aware desde PR-586D) demuestra el handoff en el namespace del backend que consume el artifact — standalone, contra el `-d:<Data>` físico: TODO el staging visible ahí con los mismos bytes (identidad física o sha256, sin muestreo); brokered, contra el perfil MO2/USVFS: perfil idéntico al del job, mod habilitado y efectivo byte-exact sobre el overlay completo, identidad del artifact y evidencia runtime USVFS (probe `health` worker+nieto) — y si no, DynDOLOD no se lanza | **No se materializa nada automáticamente**: el gate mide y falla cerrado, la materialización sigue siendo del operador — pero desde el fix F1 el corte por visibilidad PRESERVA `mods/TexGen Output` (el resto de la corrida revierte igual), así que lo que hay que desplegar sobrevive y la continuación con `run_texgen=False` lo verifica —byte a byte contra el `Data` físico en standalone, contra el overlay perfil/USVFS en brokered— antes de lanzar DynDOLOD. Antes el rollback borraba justo ese artefacto y el default de la GUI quedaba sin salida. La TX queda PENDIENTE, nunca ROLLED_BACK, y el registro nombra el directorio vivo. `mutation_coverage_complete` sigue en `False` (el dir del exe y el temp quedan fuera del move-aside). Los subroots exclusivos por herramienta —el fix definitivo de A, que elimina la clase en vez de la instancia— **se implementaron en PR-2 (#580, squash `1801a1ba`)**, con el rig post-PR-2 en T5-v2 **10/10** (informe commiteado: `validation/2026-09-13_pr580_real_rig/final-report.md`); la decisión de lifecycle/ownership del work root externo quedó documentada en [ADR 0011](adr/0011-dyndolod-external-work-root.md), y PR-3 retiró la comparación pre/post de firma del artefacto. | `test_dyndolod_service.py` (T-A + ancla de política, T-B, T-B-rollback ×2, T-C, T-C-positive, T-C-stale), `test_rollback_reconciler.py` (destino exacto), `test_borrado_recursivo.py` (política de medición del gate) |
| DynDOLOD ya no se lanza tras una etapa TexGen fallida | Cerrado | Antes, un TexGen que fallaba —por proceso, por excepción, sin output atribuible o con su empaquetado roto— dejaba el pipeline en `success=False` pero DynDOLOD arrancaba igual: 30+ min de corrida y un "DynDOLOD Output" recién empaquetado que el rollback del servicio retiraba. El gate del spawn ahora corta ANTES de `run_dyndolod` cuando `run_texgen=True` y la cadena no quedó completa: veredicto TexGen válido → output contractual → packaging exitoso → visibilidad demostrada. `dyndolod_result` queda en `None` (evidencia honesta de que la herramienta no se ejecutó), `needs_deployment` sigue reservado al corte por visibilidad tras packaging exitoso (F1), y `texgen_packaging_attempted` conserva su semántica (el boundary de reemplazo del artifact se cruzó o no). `run_texgen=False` conserva el camino de Resume/sin-TexGen: con "TexGen Output" preservado se re-verifica contra el `Data`; sin él, DynDOLOD corre como antes | **Abiertos, no tocados por este PR:** external per-tool staging (subroots exclusivos; la decisión de lifecycle/ownership está documentada en [ADR 0011](adr/0011-dyndolod-external-work-root.md) y su prerrequisito **P0 quedó implementado el 2026-09-11** —preferencia, binding, admisión y coordinación durable, sin tocar `-o:`— **y su gate de activación P2.0 (ownership vivo del root) el 2026-09-11**, así que P2.1 quedó habilitado y **PR-2 mergeó en #580** (squash `1801a1ba`), con el rig post-PR-2 en T5-v2 **10/10** (informe commiteado: `validation/2026-09-13_pr580_real_rig/final-report.md`)); el gate de aceptación de §2.9 quedó cerrado por T5-v2); preset `OutputPath=` (sección propia arriba); volcado del log real completo contra la taxonomía; freshness cleanup (hecho en PR-3: retirada la comparación pre/post; la atribución del log se conserva); #528 (UIA output gate, downstream de este trabajo); rigs finales | `test_dyndolod_service.py` (T1–T8 del fail-stop: success=False, excepción, output None, packaging fallido, visibilidad, happy path, `run_texgen=False` con/sin mod preservado, efectos laterales sobre `mods/`, y el corte atravesando `DynDOLODPipelineService.execute` por el camino estándar) |
| Recovery de arranque de los ACTIVE_TARGET externos (PR-2 P2.3) | Cerrado | #580 (squash `1801a1ba`): antes de PR-2 el residuo move-aside de los roots externos no se barría: una muerte dura entre el move-aside y su restauración dejaba `<family>/<Tool>.rollback-*` huérfano — la única copia del staging previo. P2.3 declara los dos roots crudos por herramienta como ACTIVE_TARGET del productor `dyndolod`, mantiene el `LEGACY_RECOVERY_ONLY_TARGET` en su propio productor recovery-only con el mismo lock, e inyecta las raíces desde el `RegistroDeRootActivo` (root activo + `desde` de una transición pendiente) porque el barrido corre antes de resolver el workspace. Los casos de crash entre move-aside/mkdir/copia se cubren por target y la familia A–H del legacy se enumera caso por caso. | —; rig post-PR-2 T5-v2 10/10 (informe commiteado: `validation/2026-09-13_pr580_real_rig/final-report.md`) | `test_rollback_reconciler.py` (T-PR2-06 y T-PR2-23), `test_dyndolod_workspace.py` (helper de registro del arranque) |
| Deuda manual de Dawnguard en QuickAutoClean (SOP `local/AGENTS.md` §2.1) | Parcial | PR #637 (rama actual, sin merge): `XEditPipelineService.quick_auto_clean` sostiene las DOS pasadas automáticas y, cuando `Dawnguard.esm` entra en `cleaned`, **declara la deuda manual** como campo estructurado `manual_pending` (y además en `logs`) en vez de reportar el master como limpio; `CELDAS_MANUALES_DAWNGUARD` se contrasta contra el texto del SOP por test (editar uno sin el otro rompe el ancla), y el camino de la estrategia (`QuickAutoCleanStrategy`, dispatcher de orquestación/GUI) quedó anclado como **pass-through** para que el campo no desaparezca justo donde el operador lee el resumen. El runner coteja cada artefacto con el CRC final de su log. El servicio también informa las mallas y referencias eliminadas pendientes por master | **Integración con el ritual**: ninguna superficie bloquea el uso del master hasta que el operador confirme la limpieza de esas celdas, y el handoff no se persiste (un reinicio pierde el aviso). El ensayo automático en copias y la aceptación humana se distinguen en «Smoke real de QuickAutoClean» | `test_xedit_quick_clean.py` (`test_exito_de_dawnguard_declara_la_deuda_manual_del_sop`, `test_las_celdas_manuales_de_dawnguard_coinciden_con_el_sop`, `test_pasadas_qac_congela_el_special_case_de_dawnguard`, `test_exito_sin_dawnguard_no_declara_deuda_manual`) y `test_quick_auto_clean_strategy.py` (identidad del dict) |
| Runner P1 — cancelación del packaging libera al caller con el writer vivo (`RUNNER_P1_PACKAGING_CANCEL`) | Cerrado | — | PR R1 dedicado. `await asyncio.to_thread(_empaquetar_sincrono)` no es cancelable: cancelar el `await` soltaba al caller mientras el hilo nativo seguía borrando el mod previo, copiando el árbol y escribiendo `meta.ini`, así que rollback/cleanup/liberación de lease podían correr contra bytes todavía vivos. El worker ahora vive en una Task propia y se espera por `_esperar_terminalidad_del_worker`, que protege el worker con `asyncio.shield` **desde el primer await** y absorbe cancelaciones REPETIDAS hasta `worker.done()` —`shield` por sí sólo no alcanza: el `await` externo sigue recibiendo `CancelledError` y una segunda cancelación interrumpiría el handoff—; recién entonces se propaga la cancelación. Sin timeout, sin kill del hilo, sin abandono del worker: `resolution_status=FIXED`, `evidence_status=REPRODUCED` (la reproducción de #670 quedó convertida en invariante de regresión). Design canónico: `docs/validation/2026-10-02_p0_uia_alpha209/p0b/runner-defects-plan.md`. **R2 (`RUNNER_P1_REPARSE_COPY`) se corrigió en su PR independiente y se mergeó en #686 (merge commit `7684c92a4205a2d53aa47972be126282e093cecf`), que resolvió el finding 3 de #592; R3 (`RUNNER_P2_DOUBLE_CANCEL`) se corrigió en su PR dedicado (#693, merge commit `3e0c0670`; tracker #692) y también está mergeado** — el PR R1 no los toca. Relacionado con #592 (mismo rig) pero **no cierra ningún finding de #592** | `tests/test_runner_defects_p1_p2.py::test_r1_cancel_durante_el_worker_ret_al_caller_hasta_terminal`, `::test_r1_cancelaciones_repetidas_no_liberan_al_caller_antes_de_terminal`, `::test_r1_exito_sin_cancelacion_devuelve_el_mod`, `::test_r1_excepcion_del_worker_sin_cancel_se_propaga_como_antes`, `::test_r1_excepcion_del_worker_con_cancel_se_consume_y_encadena`, `::test_r1_ancla_ast_el_worker_de_packaging_pasa_por_el_handoff_terminal`; #592 (tracker hermano) |
| Runner P1 — packaging rechaza descendientes reparse antes de copiar (`RUNNER_P1_REPARSE_COPY`) | Cerrado | #686 — merge commit `7684c92a4205a2d53aa47972be126282e093cecf`; resuelve #592 finding 3 | `resolution_status=FIXED`, `evidence_status=REPRODUCED`, `merge_status=MERGED` (PR #686): el runner valida el árbol fuente completo con `exigir_arbol_copiable_sin_reparse` de `app/security/links.py`, clasificando cada entrada sin seguirla; symlink, junction y reparse tag no clasificado fallan cerrado, y sólo se admiten directorios reales/archivos regulares. El pre-scan corre en una Task privada protegida por la primitiva terminal común `_esperar_terminalidad_del_worker`, también usada por R1. Si se cancela durante el scan, cancel #1/#2 quedan absorbidas hasta scan terminal; recién después se propaga `CancelledError`, antes de rollback/liberación de lease y sin iniciar el worker mutante (rmtree/mkdir/copytree/copy2/meta.ini en cero; `previous.txt` intacto). La prueba congela por igualdad el orden scan terminal → propagación → rollback → lease. El gate sigue antes de `rmtree`, `mkdir` y `copytree`, preserva inventory == packaged y TexGen `textures/`. Sobre esa base, el merge de #686 incorporó dos mejoras focales: retry acotado de las inspecciones transitorias del pre-scan (`link_kind_and_identity_or_raise_with_retry` + `_scandir_con_reintento`, para locks `WinError 5/32` de AV/indexer) y tests directos del primitivo (`TestExigirArbolCopiableSinReparse` en `tests/test_links.py`, incluidos transitorio-que-pasa y persistente-que-falla-cerrado). Trazabilidad: el defecto se reprodujo como `inventory != copyable` (junction descendiente arrastraba bytes ajenos) → pre-scan no-follow fail-closed → handoff terminal del scan contra cancelaciones → merge `7684c92a`. Límite explícito que sigue vigente: la lease coordina productores Sky-Claw cooperantes, no bloquea un actor externo que cambie entradas entre pre-scan y `copytree`; no se declara race-proof y una copia con validación por entrada/handles queda como follow-up. El finding 3 de #592 queda resuelto por #686; #592 sigue **abierto** por sus otros findings (el finding 2, borrado previo a ENOSPC, no se toca acá). | `tests/test_runner_defects_p1_p2.py` (junction, symlink, tag desconocido, fail-before-copy, bytes exactos, TexGen y `test_r2_cancel_durante_prescan_espera_terminal_y_no_muta`); `tests/test_links.py` (primitivo directo: árbol limpio, raíz inexistente/archivo/enlace, descendiente symlink/junction, reparse desconocido, tipo especial, entrada desaparecida, cambio de identidad, retry) |
| Runner P2 — doble cancelación interrumpe el cleanup (`RUNNER_P2_DOUBLE_CANCEL`) | Parcial | #693 — mergeado en `main` (merge commit `3e0c0670`, 2026-10-09); tracker #692 | `resolution_status=FIXED`, `evidence_status=REPRODUCED`, `merge_status=MERGED` (#693, rama `fix/dyndolod-r3-double-cancel`; sigue Parcial sólo por el smoke runtime real en rig con MO2). Antes, la rama `except asyncio.CancelledError` de `_execute_process` hacía el cleanup inline: una segunda cancelación durante `await kill_and_reap` interrumpía el cleanup y `close_job(job)` nunca corría — Job Object abierto, nietos vivos y helpers sin terminalidad. Ahora las CUATRO ramas de excepción comparten **una sola unidad cancellation-resistant**: la limpieza corre en su propia Task y se espera por `_handoff_terminal` —el núcleo común extraído de la primitiva de R1—, que con `asyncio.shield` absorbe cancelaciones repetidas (#1/#2/#N) hasta la terminalidad real; cada etapa se intenta aunque la anterior falle, y la primera falla real se re-lanza para viajar como `__cause__` del veredicto. `close_job` se movió al `finally` del try del proceso: corre en TODA salida —incluido el camino de éxito— exactamente una vez. Evidencia PRE-FIX determinista sobre el `_execute_process` real: `cancel #2 liberó al caller antes de que la limpieza fuera terminal … close_job=0`. **Follow-up de la revisión pre-merge de #693 (F1–F4, cada uno con test rojo propio y mutante muerto):** **F1** la intención de cancelación absorbida durante el cleanup se descartaba, así que las ramas de error/timeout/genérica devolvían un veredicto ordinario después de que el caller pidió cancelación — ahora `_cerrar_recursos_del_proceso` devuelve `(intención, falla)` y la cancelación del caller GANA como resultado externo, con el veredicto tipado como `__cause__` y la falla de limpieza encadenada detrás: los TRES hechos sobreviven; **F2** cancelar la Task de limpieza —o la de una etapa— abandonaba el reap y `close_job` corría con el proceso sin reapear y el cleanup "exitoso": ahora cada etapa corre en su propia Task esperada por el handoff y una etapa cancelada se re-conduce (su `done()` no prueba trabajo hecho), y una limpieza que termina cancelada se reporta como falla en vez de declararse exitosa; **F3** `gather(return_exceptions=True)` convertía la falla de un helper en un valor que nadie inspeccionaba: ahora se clasifica (`CancelledError` esperado vs falla real) y se encadena al veredicto; **F4** la misma falla se registraba dos veces —en la etapa y otra vez al cerrar—, violando *log once*. Mutation testing 8/8 sobre el código nuevo. **Integración post-#695:** contratos brokered integrados y validados (teardown deadline acotado con bridge conectado, terminalidad desconocida tipada con `terminality_unknown`, veto de rollback en `DirectoryRollback` y log-once verificado end-to-end). Pendiente de smoke runtime real en rig con MO2. **No** toca #592 (ningún finding) ni #661 P1–P9. Diseño canónico: `docs/validation/2026-10-02_p0_uia_alpha209/p0b/runner-defects-plan.md` | `tests/test_runner_defects_p1_p2.py::test_r3_cancelacion_repetida_no_interrumpe_la_limpieza`, `::test_r3_cancelaciones_repetidas_n_no_liberan_al_caller`, `::test_r3_cierra_el_job_una_vez_cuando_el_handle_es_none`, `::test_r3_cancel_durante_la_limpieza_de_otra_rama_tampoco_saltea_el_cierre`, `::test_r3_cancel_durante_la_limpieza_de_la_rama_tipada_propaga_cancelacion`, `::test_r3_cancel_durante_la_limpieza_de_la_rama_generica_propaga_cancelacion`, `::test_r3_cancel_y_falla_de_limpieza_conservan_los_tres_hechos`, `::test_r3_cancelar_la_task_de_limpieza_no_abandona_el_reap`, `::test_r3_cancelar_la_task_de_etapa_no_cuenta_como_terminal`, `::test_r3_una_limpieza_cancelada_no_se_declara_exitosa`, `::test_r3_una_falla_de_helper_no_queda_como_valor_del_gather`, `::test_r3_una_falla_se_registra_exactamente_una_vez`, `::test_r3_una_falla_real_de_la_limpieza_no_se_traga_y_el_cierre_ocurre`, `::test_r3_camino_normal_sin_cancelacion_no_cambia`, `::test_r3_la_clasificacion_de_error_no_cambia`, `::test_r3_ancla_ast_la_rama_cancelled_delega_en_la_limpieza_protegida`, `::test_r3_ancla_ast_el_terminal_handoff_es_una_sola_primitiva`, `::test_r3_integracion_brokered_teardown_deadline_con_rollback_veto`; `tests/test_dyndolod_t5v21_mutation_matrix.py::test_m16_el_rechazo_del_protocolo_limpia_proceso_y_job`; #692 (tracker dedicado) |
| Runner P2.2 — el packaging preserva el mod anterior ante ENOSPC y fallos de copia (`RUNNER_P2_PACKAGING_PRESERVE_PREVIOUS`, #592 finding 2) | Parcial | #709 — mergeado en `main` (merge commit `74054f51`, 2026-10-11); #592 finding 2 | `resolution_status=FIXED`, `evidence_status=REPRODUCED`, `merge_status=MERGED` (PRE-FIX reproducido con sonda determinista sobre `origin/main` sin modificar; #592 sigue Parcial por sus otros findings). **Defecto:** `_empaquetar_sincrono` ejecutaba `rmtree_link_aware(mod_path, limpiar_readonly=True)` → medir ENOSPC → `copytree` → `meta.ini`, así que el mod anterior se destruía ANTES de saber si el nuevo podía empaquetarse. Con `create_snapshot=True` lo cubría el `DirectoryRollback` del servicio; con `create_snapshot=False` —renuncia válida del operador— no había red: ENOSPC, copia parcial o `meta.ini` fallido dejaban al operador sin la última generación de LODs (varios GB y horas de cómputo). Reproducido: ENOSPC ⇒ `mod_path` ausente y `previous.nif` perdido; copia parcial ⇒ ídem; `meta.ini` fallido ⇒ `previous.nif` perdido Y un artefacto incompleto publicado como si fuera exitoso. **Fix:** (1) el presupuesto se mide ANTES de cualquier mutación y es de **COEXISTENCIA** — no se libera espacio borrando el previo, porque el caso crítico (500 MiB libres, 2 GiB previos, 3 GiB nuevos) daría 2,5 GiB "recuperables" y seguiría rechazando, pero habiendo ya destruido el previo; (2) la sustitución corre bajo `DirectoryRollback` —move-aside O(1) con nombre exclusivo, restore ante CUALQUIER fallo, descarte sólo tras copia + `meta.ini` completos— reutilizando el protocolo ya probado en vez de una promoción de dos `rename`, que en Windows **no** son una transacción: la ventana entre ambos la cubre el residuo `<name>.rollback-<nonce>`, que es exactamente la familia que `rollback_reconciler` ya barre para el productor `dyndolod` (no se inventa un segundo sistema de recovery); (3) el veto de lease del servicio (`_conserva_las_leases`) se cablea a los DOS call sites de packaging (TexGen y DynDOLOD), así que sin exclusividad no se restaura sobre la salida de un dueño concurrente (Codex #399); (4) `DirectoryRollback` gana `limpiar_readonly_al_borrar` —default `False`, ningún otro caller cambia de comportamiento— porque sin él el descarte del backup falla en el camino de ÉXITO con `PermissionError` sobre la salida `FILE_ATTRIBUTE_READONLY` que deja una herramienta externa de Windows, `__aexit__` traga el `OSError` por diseño y el residuo queda huérfano. **No debilita R1/R2/R3:** los dos terminal handoffs del packaging se conservan (ancla AST) y el orden `worker_terminal < rollback < lease_released` se mantiene porque el `__aexit__` corre después del handoff; con `create_snapshot=True` el servicio ya apartó el mod, así que el rollback interno no mueve nada (sin doble move-aside ni doble rollback). **Dos hallazgos P1 de la revisión de Codex en el PR #709, ambos CONFIRMADOS y cerrados con test rojo propio:** **F1** el scan del presupuesto (`_bytes_del_arbol`, que recorre TODO el árbol fuente) era un `to_thread` pelado — cancelar el `await` no detiene el hilo, que seguiría con handles dentro de un root que el unwind va a renombrar mientras las leases se sueltan; ahora corre en Task propia bajo la MISMA primitiva terminal, y el ancla de R1 pasó de fijar el CONTEO de handoffs (`== 2`) a enumerar los dos lados por conjunto (el conteo era superficie mutante: agregar un worker legítimo la rompía); **F2** `should_rollback` sólo se consultaba en el camino de EXCEPCIÓN, así que perder la lease DURANTE la copia con el worker terminando bien tomaba el camino de éxito y descartaba el backup del mod previo sin consultar nada — la corrida declaraba éxito sobre bytes ya no atribuibles a ella y borraba la última copia buena; ahora hay un fence FRESCO tras la terminalidad del worker y antes del `__aexit__`, que convierte la pérdida de lease en excepción, activa el veto y preserva el backup (el conteo de fences de `test_tp02_50` pasó de 4 a 6). **F3 — el hallazgo P1 de CodeRabbit en la MISMA ronda, CONFIRMADO y cerrado con test rojo propio:** el fence de F2 acota la ventana pero NO la elimina, porque entre el fence y el descarte quedan varios `await` (`_final_target_is_valid`, `path_present`, `link_kind_or_raise` con hasta `_FS_RETRIES` reintentos y backoff, `_sin_regenerar`); si la lease se pierde ahí, el proceso ya sin exclusividad borraba la última copia del mod previo por el camino de ÉXITO. El veto se consultaba en la rama de excepción y en el restore de target vacío, pero NO en el descarte: era el hermano que faltaba. El chequeo va **fusionado con el borrado** en `_descartar_backup_sync` —una sola unidad síncrona dentro de un `asyncio.to_thread`, sin `await` entre el veto y el `rmtree`, igual que `_restaurar_target_vacio_sync` cierra el mismo TOCTOU en el restore— y sólo cuando `permitir_restore=True`: `commit()` (punto de no-retorno explícito del caller) conserva exactamente su comportamiento previo. Un veto que niega devuelve `False` sin tocar nada y el backup queda en disco con nombre determinista para recuperación manual; el llamador lo propaga a `finalization_completed`, así que ningún consumidor puede leer ese cleanup como completado ni declarar un éxito falso. **F4 — el bloqueo final de integridad sobre el MISMO defecto, CONFIRMADO y cerrado con test rojo propio:** F3 hizo que el veto negara el descarte y que el resultado viajara a `finalization_completed`, pero NADIE consumía ese `False`: `_package_output_as_mod` seguía registrando «Mod empaquetado exitosamente» y devolviendo `mod_path` como éxito confirmado, y el propio test de F3 lo afirmaba. Una copia COMPLETA no demuestra una finalización AUTORIZADA — los bytes en `mod_path` podían ya no ser atribuibles a esta corrida, así que el contrato de éxito era falso. El fix captura la INSTANCIA (`async with DirectoryRollback(...) as rollback`) e inspecciona su resultado REAL al salir del contexto: si `finalization_completed` es `False`, lanza `DynDOLODValidationError` en vez de declarar éxito, NOMBRA el residuo recuperable con la nueva propiedad `rollback.backup` —para recuperación manual, sin alcanzar `self._backup`— y encadena la causa original del descarte fallido (`raise error from rollback.cleanup_error`), que `__aexit__` traga por diseño y sin el encadenado se evaporaba. El contrato de `DirectoryRollback.__aexit__` NO se toca —sigue best-effort y sin enmascarar excepciones, porque otros consumidores dependen de él—: el fail-closed es del RUNNER, no del protocolo. El gate de TexGen consume el fallo igual que el de DynDOLOD, así que un packaging de TexGen no confirmado no habilita el spawn de DynDOLOD ni el `commit` del journal (30+ min de cómputo ahorrados sobre bytes no atribuibles). **Límites explícitos:** la pre-validación de capacidad es un filtro, no una garantía contra carreras posteriores; la ventana entre los dos `rename` de la promoción NO es atómica (se cubre por recuperación en el arranque, no por atomicidad); no se reclama crash-safety desde `Path.rename`; la lease coordina productores Sky-Claw cooperantes, no bloquea a un actor externo; y fusionar el veto con el borrado elimina los puntos de suspensión (`await`) entre «verificado» y «mutado», pero NO convierte al filesystem en una transacción globalmente atómica — cierra la ventana COOPERATIVA, no la del sistema de archivos | `tests/test_runner_defects_p1_p2.py` (`::test_592_p1_enospc_conserva_el_mod_anterior_byte_exacto`, `::test_592_p14_el_presupuesto_es_de_coexistencia_y_no_libera_borrando_el_previo`, `::test_592_p2_copia_parcial_conserva_el_mod_anterior`, `::test_592_p3_fallo_de_meta_ini_no_publica_un_mod_incompleto`, `::test_592_p4_primera_instalacion_sin_mod_previo`, `::test_592_p5_texgen_sustituye_el_mod_previo_conservando_textures`, `::test_592_p9_doble_cancelacion_durante_la_copia_restaura_el_previo`, `::test_592_p10_veto_de_lease_no_restaura_sobre_un_nuevo_dueno`, `::test_592_p11_rename_del_move_aside_fallido_no_destruye_el_previo`, `::test_592_p12_residuos_de_otros_destinos_no_se_borran`, `::test_592_p15_muerte_dura_entre_el_move_aside_y_la_copia_es_recuperable`, `::test_592_p16_falla_el_descarte_del_backup_sin_perdida_ni_falso_exito`, `::test_592_readonly_el_descarte_del_backup_no_deja_residuo`, `::test_592_ancla_ast_el_previo_solo_se_aparta_bajo_el_protocolo_y_tras_el_presupuesto`, `::test_592_f1_cancel_durante_el_scan_del_presupuesto_no_libera_al_caller`, `::test_592_f2_perdida_de_lease_durante_la_copia_no_descarta_el_backup`, `::test_592_f3_el_cleanup_no_descarta_el_backup_sin_lease_vigente`, `::test_r1_ancla_ast_el_worker_de_packaging_pasa_por_el_handoff_terminal`); `tests/test_dyndolod_service.py` (`::test_592_f2_sin_snapshot_el_mod_previo_sobrevive_al_enospc`, `::test_592_f2_con_snapshot_el_rollback_del_servicio_no_se_duplica`, `::test_592_f2_el_servicio_cablea_el_veto_de_lease_al_packaging`, `::test_592_f2_el_veto_cableado_llega_a_los_dos_packagings_y_es_el_predicado_vivo`); `tests/test_dir_rollback.py` (`::test_descarte_no_borra_el_backup_si_el_lease_se_pierde_en_el_cleanup`, `::test_commit_descarta_el_backup_aunque_el_veto_niegue`, `::test_ancla_ast_el_veto_del_descarte_esta_fusionado_con_el_borrado`, `::test_el_descarte_reintenta_un_oserror_transitorio_del_borrado`); barrido de mutación M01–M18: 18/18 KILLED (M01 y M13 sobrevivieron a la primera pasada y cerraron con ancla de ejecución y test del segundo call site; M17/M18 son los revertientes de F1/F2) y M19–M24 (ronda CodeRabbit #709): 6/6 KILLED con restauración byte-idéntica verificada por md5 —M24 sobrevivió a la primera pasada (el reintento del borrado síncrono no tenía ancla) y cerró con `::test_el_descarte_reintenta_un_oserror_transitorio_del_borrado`—; F4 (bloqueo final de integridad): anclas `tests/test_runner_defects_p1_p2.py` (`::test_592_f4_el_runner_no_declara_exito_si_la_finalizacion_no_se_confirmo`), `tests/test_dyndolod_service.py` (`::test_592_f4_un_packaging_de_texgen_no_confirmado_no_habilita_el_spawn_de_dyndolod`) y `tests/test_dir_rollback.py` (`::test_592_f4_el_oserror_del_descarte_real_queda_inspeccionable_y_no_escapa`, `::test_592_f4_la_primera_instalacion_confirma_la_finalizacion_sin_backup`, `::test_592_f4_la_propiedad_backup_nombra_el_residuo_durante_el_move_aside`); barrido de mutación M25–M28: 4/4 KILLED con restauración byte-idéntica verificada por md5 —M25 omite la comprobación de `finalization_completed`; M26 invierte la polaridad y convierte `False` en éxito; M27 pierde la causa encadenada; M28 deja de registrar `cleanup_error`— y cada uno muere por tests ESPECÍFICOS (set-diff de IDs contra la MISMA corrida de baseline, nunca por conteo) y no por errores del entorno: `desaparecidos=[]` en las cuatro pasadas sobre un baseline de 1 failed / 317 passed; #592 (finding 2) |
| Golden Master P7 — adaptador HITL Telegram (PR 4) y transición MO2 | Parcial | PR #909 (`2146a27f82de1651cd431d0508ac818502d54a2c`: `config_path`/`skyrim_path` obligatorio fail-closed + abandono durable pre-PENDING en `transition_abandonment.py`); PR #914 (`a076ec2ce5f5b437fac76e0879d42cb3bcf5a242`: segmento verificable `mo2auth=<sha256>` que liga instancia/INI de MO2, política y runtime en `ejecutar()` y `reanudar()`); P7-A5 PR 4 (`sky_claw/app/comms/golden_master_hitl.py`: adaptador Telegram single-flight cableado en `AppContext`, `telegram_mode` y `frontend_bridge`, entrega fail-closed de presentación completa con `approval_scope_digest` y verificación de `message_id`, `TRANSPORT_ADAPTER = WIRED_AND_ENABLED`); PR #985 (`P7_A5_REAL_MO2_GO`, comportamiento de `ModOrganizer.exe` 2.5.2 medido frente a `FILE_SHARE_NONE` en VM aislada); `EMISION_PRODUCTIVA_HABILITADA = True` en `approval.py` (habilita emisión HITL autorizada tras consentimiento Telegram; poner en `False` sigue actuando como kill-switch); PR #1029 (`52a6f4b1`: P7-F Incremento 1 — recuperación conservadora con autoría por huella del escritor, guarda semántica de config y decisión de conjunto); P7-F Incremento 2 PR 1 (rama `fix/frozen-runtime-pending-reconciliation`, ADR 0012 §48): salida productiva de `PENDING` por aborto autorizado (`abortar_transicion_pendiente`, `state/aborted_transitions/`, `_abortar_pendiente_locked`, IP-0 con evidencia causal positiva, veto permanente de `transition_id`, guard de `consumir_aprobacion` bajo `participant_lock` y `/gm_abortar_pendiente` en Telegram); P7-F Incremento 2B (rama `fix/frozen-runtime-forward-recovery`, ADR 0012 §49): recuperación hacia adelante de `PENDING` en fronteras C3/C4/C6/C7 (`completar_transicion_pendiente`, `_completar_rotacion_f2_locked` F2-only para C7, endurecimiento de reservas huérfanas en `_finalizar_locked`, `SesionTransicionGoldenMaster.completar_pendiente` y `/gm_completar_pendiente` en Telegram, 10/10 mutantes muertos y laboratorio Windows de kill real en C6/C7); certificación P7-A…P7-G (2026-11-28): `P7F_PASS` sobre `8faa7eba` y `P7G_PASS` sobre `b896517a`, ambos ancestros de `main` — 75/75 escenarios, 14/14 criterios, 4 kills reales, 382,46 s de observación productiva con 1.729/1.729 búferes y 0 eventos perdidos; ver `docs/validation/golden_master_final_certification.md` | La fila sigue **Parcial** por una razón concreta, no por deuda de certificación: `TRANSPORT_ADAPTER = WIRED_AND_ENABLED` nunca se ejerció en una transición productiva real —las campañas P7 usaron las operaciones subyacentes, no el transporte Telegram—. `PRIMERA_TRANSICION_REAL = NOT_EXECUTED` es el **alcance histórico del PR #914**, no el estado vigente: AP-5 ejecutó la primera transición real el 2026-11-23 (`7181077f-…` `FINALIZED`, aprobación `CONSUMED` seq 1, journal `NONE`, `active.json` sobre `clone-p7-01`). `CANDIDATE_OBJECT = NOT_CREATED` no es bloqueante: el camino Stock→Generation usa un surrogate content-bound, no un Candidate de P3. `ACTIVE_GLOBAL` limita instancia automática de MO2 (instancia portable `AMBIGUOUS`). `POWER_LOSS_GUARANTEE = NOT_CLAIMED` (#911, escritura in-place/backups sin WAL ni `fsync` de directorio) es **decisión de alcance**, no deuda: no se implementó durabilidad ante apagones. P7-F y P7-G **sí** están certificados; lo que no está certificado es la carga de una partida, el corte de energía y el transporte Telegram productivo | `tests/test_telegram_golden_master_hitl.py`, `tests/test_frozen_runtime_p7_a5_pr3_hitl_wiring.py`, `tests/test_frozen_runtime_p7_authorization_boundary.py`, `tests/test_frozen_runtime_p7f_recuperacion_conservadora.py`, `tests/test_frozen_runtime_p7f_pending_reconciliation.py`, `tests/test_frozen_runtime_p7f_forward_recovery.py`, `docs/operations/p7_golden_master_runbook.md` |
| T-32 | Parcial | **Guardar en el cofre.** El Panel configura las ubicaciones, guía las aprobaciones A3, A1, A2, A4a y A4b y ofrece Sellar cuando la copia para jugar está verificada. GUI y Telegram comparten coordinador y registro de transición. La tarjeta distingue recuperación pendiente, reanudación, copia con arranque confirmado y avance de Steam. Consultarla no relee el juego; «Verificar el cofre» lo relee completo a pedido y sellar lo comprueba siempre. Si una copia se corta, la tarjeta nombra lo que quedó a medias y, borrado eso, el paso se retoma aunque el proceso haya muerto con el lock tomado. | Las aprobaciones se confirman en el chat privado del propietario. Hace falta una copia de Skyrim con SKSE que ya esté en disco y una instancia global de MO2. Un MO2 que arranca Skyrim desde la carpeta de Steam, el caso más común, queda rechazado al configurar: sus lanzadores registrados en Steam no se pueden migrar a la copia (`planificar_migracion_ejecutables` los bloquea). Admitirlo cambia el motor certificado y pide rig; decide el propietario. Aprobar desde la misma tarjeta, sin Telegram, tampoco está. Las ubicaciones guardadas solo se cambian editando `config.toml`. Pendiente verificar el recorrido completo en un rig con Steam, MO2 y Telegram reales. | `tests/test_cofre.py`, `tests/test_cofre_revision.py`, `tests/test_cofre_preparacion.py`, `tests/test_telegram_cofre_hitl.py`, `tests/test_gui_cofre.py` |
| GUI — «Preparar Juego» (secuencia completa en un clic) | Abierto | — (#101 retiró el único cableado: `_on_prepare_game` sólo mostraba un aviso y listaba la secuencia prevista en el chat, sin ejecutar nada; el módulo huérfano que lo contenía se retira en #962) | Decisión de producto: implementar la secuencia (backup → LOOT → xEdit → Wrye Bash → Pandora → DynDOLOD) con aprobación HITL por etapa y el single-flight de rituales, o renombrar/retirar el botón. Hoy el «PREPARAR JUEGO» del Forge sólo navega a la sección de mods (`handle_cta_primary`) y promete más de lo que hace. No hay ADR ni tarea que lo planifique; sólo queda el comentario `is_critical  # True = blocks "Preparar Juego"` en `local/discovery/environment.py`. Boceto recuperable: `git show f4908b7f^:sky_claw/antigravity/gui/app.py` | humano; búsqueda en el árbol (sin ancla automatizable: es una decisión de producto) |
| Guía al operador del modo asistido de la etapa 9 (#997) | Parcial | Mergeado en #1007: checklist compartido `dyndolod_guia` hecho cumplir por `DynDOLODPipelineService.execute` antes de cualquier efecto y consultado por la GUI y el agente antes de preguntar o lanzar; fases del asistido en vivo (`fase_actual`, GUI y `lods_status`); cortes explicados en criollo (`guia`). Seguimiento: una etapa 9 a la vez para la GUI y el agente — el turno lo toma el servicio en el límite de `execute` y una segunda corrida se rechaza (`reason="EtapaEnCurso"`) sin pisar el paso, el corte ni el progreso de la dueña; las dos superficies lo consultan antes de preguntar o lanzar | Verlo en un navegador real (la GUI es `sky_claw.app.gui.*`, donde varios módulos todavía callan códigos de mypy) y en una corrida asistida real en Windows con MO2/USVFS (rig humano). Del catálogo, dos fichas se apoyan en supuestos sin medir: que la salida vieja activa sea fatal en standalone (hoy es aviso) y la ruta del DLL de DynDOLOD DLL NG (`SKSE/Plugins/DynDOLOD.dll`). Los arreglos de bajo nivel del Anexo B (preset contra `-o:`, compuerta de Output ante `ERROR_UIA`) siguen fuera de este ítem | `tests/test_dyndolod_guia_catalogo.py`, `tests/test_dyndolod_guia_superficies.py`, `tests/test_dyndolod_guia_fases.py`, `tests/test_dyndolod_guia_chequeos.py`, `tests/test_gui_guia_etapa9.py`, `tests/test_dyndolod_una_etapa9_a_la_vez.py`; humano |
| Frescura del DAG de etapas 5→9 (guards por evidencia, P0-B/P0-C/P1-C) | Cerrado | #1169 (Wrye Bash exige el informe de LOOT commiteado); #1170 (P0-B: guard 6→7 con recibo CAS durable); #1177 (guards 5→6 y 5→8 exigen informe y manifiesto de la MISMA transacción: cierra el TOCTOU del informe post-lock); #1183 (P0-C: frescura completa 5→6, 5→8 y etapa 9 con `StageReadinessState` tipado, paridad de `mods_dir` bajo lock y mensajes de denegación accionables); #1188 (L1: el checklist deja de cargar estados que nunca publica); #1194 (P1-C: motivos estructurados `CodigoDeMotivo` en vez de deducir el estado del texto, mapa `estados_etapas_previas` con el mismo esquema en la GUI y en el agente, etapa 7 leída de la captura del perfil sin TOCTOU y etapa 6 fail-closed con perfil legible y raíz faltante); #1218 (D4: rama `claude/festive-hypatia-o78pcl`: `stage_readiness.evaluar_etapa6` exige por parámetro la `captura` que el llamador ya tomó y sólo relee el disco para comprobar que el perfil no cambió desde esa foto; sus dos llamadores productivos, el verificador de la etapa 9 en `etapas_previas_lods.py` y su hermano `_readiness_etapa6` de `synthesis_service.py`, que también leía el perfil dos veces, le pasan la misma foto con la que evalúan lo demás; el censo AST de llamadores y el TOCTOU de cada uno los fija `test_etapa6_captura_compartida.py`); #1224 (incluido el sub-PR #1225; F-01/G5: `game`/`mo2` deben ser directorios utilizables, si no la etapa 6 queda `STALE` con `RAIZ_FALTANTE_ETAPA6` y el mensaje que pide revisar la configuración; F-02/G2: cada corte remoto de la etapa 9 en `lod_tools.py` deja un único `WARNING` con `pipeline_stage=9` y `tx_id=None`, anclado por AST en `lod_tools.py` y `generate_lods.py`; F-08/G9: `GestorDeTrabajosDeLods.iniciar` rechaza un `interaction_mode` inválido antes de crear el trabajo o consultar al aprobador, igual que la GUI); revalidación real del 2026-12-19 en Windows + MO2 sobre `290829ed` (`PASS`, evidencia en [`docs/validation/2026-12-19_dag_frescura_5_9_revalidacion/`](validation/2026-12-19_dag_frescura_5_9_revalidacion/RESULTADOS.md)) | Salvedades vigentes: F-03 (etapa 8 sólo prueba visibilidad; su frescura queda sujeta al cierre de Grass Cache, PR-N) y backlog aparte (`F-04/G1`, `F-05`, `G3`, `G4`, `G6`). La ejecución bajo MO2/USVFS pertenece a T-27. | `test_wrye_bash_guard_loot.py`, `test_etapa6_recibo_dag.py`, `test_synthesis_guard_dag.py`, `test_loot_evidencia_misma_transaccion.py`, `test_loot_frescura_flight_report.py`, `test_stage_guard_mensajes.py`, `test_stage9_readiness_tipado.py`, `test_stage9_motivos_estructurados.py`, `test_etapas_previas_lods.py`, `test_etapa6_captura_compartida.py`, `test_dyndolod_desatendido_remoto.py` |
| Excepción SCA temporal de `orjson` (P1-A) | Cerrado | #1191 abrió la excepción (job `security` de CI, vencía `2027-01-31`). P1-D la retiró: `nicegui>=4.2,<5` cambia `orjson` por `meteorjson` 3.13.0 y `orjson` desaparece de `uv.lock`, `requirements.lock` y `requirements-native-parallax.lock`; los tres pasos de `pip-audit --strict` del job quedaron sin su `--ignore-vuln` y sin variables de excepción (la de `pillow` es posterior y tiene fila propia). `THIRD_PARTY_NOTICES`, el manifiesto de licencias (SBOM) y el censo copyleft se re-verificaron para nicegui 4.2.0 | — | `test_estado_ooda.py`, `test_third_party_notices_invariant.py`, `test_copyleft_compliance_bundle.py` |
| Excepción SCA temporal de `pillow` (CVE-2026-137940) | Abierto | — | `pillow` 13.0.0, sólo en el extra `native-parallax`, tiene CVE-2026-137940 (división entera en `ImageMath`) y no hay versión corregida. El job `security` ignora ese único aviso en la auditoría de `requirements-native-parallax.lock`; Sky-Claw no usa `ImageMath`. El paso siguiente del job falla en cuanto haya versión corregida, el aviso deje de reportarse o pase el `2027-01-31`. Cierre: subir `pillow` en los locks, retirar la excepción de `ci.yml`, `scripts/vigencia_excepcion_sca.py` y su test, y cerrar esta fila | `test_excepcion_sca_pillow.py`, `test_estado_ooda.py` |
| GUI sobre NiceGUI 4.2.0 — validación visual en Windows real (P1-D) | Cerrado | P1-D: la suite de GUI, web y licencias pasa con `nicegui==4.2.0`; los contratos de NiceGUI 3.12 que asume `sky_claw/app/gui` (bucle secuencial de `on_shutdown`, capa CSS `quasar_importants`, `has_socket_connection` como `tab_id is not None`) se verificaron en el código de 4.2.0. En 4.2.0, `handle_disconnect` conserva `tab_id` mientras quede un socket vivo: la defensa de `sky_claw_gui.py` sigue siendo correcta y pasa a ser redundante; #1214 y cierre de Etapa 1 (corrida real del 2026-12-17): PASS con salvedades aceptadas (9 WARNING de backend aislado, 2 advertencias amarillas de Firefox en `nicegui.js:2:11`, observación de timing del cartel de cierre; 0 ERROR/tracebacks; GUI real vía `python -m sky_claw`, no el `.exe` empaquetado); evidencia en [`docs/validation/2026-12-17_nicegui_4_2_0/`](validation/2026-12-17_nicegui_4_2_0/RESULTADOS.md) | — | `test_gui_theme_contracts.py`, `test_third_party_notices_invariant.py`, `test_estado_ooda.py`; humano |

<!-- markdownlint-enable MD013 -->

## Golden Master P7 — certificación final y conciliación de estado

> **Estado:** `GOLDEN_MASTER_CERTIFIED` (2026-11-28). Evidencia consolidada en
> [`docs/validation/golden_master_final_certification.md`](validation/golden_master_final_certification.md).
>
> La fila «Golden Master P7 — adaptador HITL Telegram (PR 4) y transición MO2» conserva el
> estado **Parcial** porque el adaptador de transporte Telegram nunca se ejerció en una
> transición productiva real, no porque falte certificación. Su celda «Qué falta» conserva
> los literales `PRIMERA_TRANSICION_REAL = NOT_EXECUTED` y `CANDIDATE_OBJECT = NOT_CREATED`
> como **alcance histórico** de los PR que cablearon el HITL: no describen el estado vigente.
> AP-5 (2026-11-23) ejecutó la primera transición real y su estado durable lo acredita
> (`FINALIZED`, aprobación consumida exactamente una vez, journal `NONE`, `active.json` sobre
> `clone-p7-01`).
>
> **Deuda documental declarada:** cerrar esa fila exige cambiar
> `tests/test_estado_ooda.py::test_fila_golden_master_refleja_gates_reales_y_cierres`, que
> congela `Estado == "Parcial"` y los literales citados. Es un cambio de test, fuera del
> alcance de un PR documental.

## TexGen: preset persistido puede desviar `OutputPath` fuera del staging administrado

> **Estado:** `UNATTENDED VALIDATED IN REAL RIG (2026-10-19) / ASISTIDO OPEN — precedencia
> medida en los DOS binarios (T5-v2 2026-09-10, informe commiteado:
> validation/2026-09-10_t5v2_dyndolod_stage9.md)`. El **modo desatendido**, mergeado en
> `main` por PR #740 (`3e89ff3a`), quedó validado por ejecución real en los dos backends:
> escritura + readback del campo Output por UIA, convergencia después de la recarga de
> preset de Advanced y snapshot/restore verificado por SHA (evidencia:
> `docs/validation/2026-10-19_pr661_unattended_windows_real_rig/`). En modo **asistido** el
> mecanismo sigue sin diseñar: lo corrige el operador.
> **Prioridad sugerida:** P1 para el modo asistido, antes de automatizar completamente la GUI de
> TexGen.
>
> **Nota de nomenclatura:** el informe de rig lo rotula **F1**. En este inventario
> `F1` ya está tomado (fila `F1 | Cerrado | #328`, auditoría de resiliencia #319),
> así que acá lleva ID descriptivo. Al citarlo, referenciar el informe y no el
> número suelto.

### Evidencia

Medido sobre **Alpha-209 real** (rig 2026-08-11). **Evidencia externa, no
committeada a este repo**: el informe `INFORME_T5_ARGV_DYNDOLOD_ALPHA209.md`
(§6.1 y §7.3, citado abajo) y los dumps UIA que respaldan las afirmaciones sobre
el campo Output viven en la máquina del rig operador (`_rig_test\evidence\`),
no en el árbol de Sky-Claw. Un maintainer no puede auditarlos ni reproducirlos
directamente desde este repo; quien retome este ítem debería pedir el informe
o reproducir la corrida en su propio rig antes de tomar decisiones de diseño
apoyado solo en esta descripción (hallazgo del revisor Codex en el PR #463).

- el preset persistido `Edit Scripts\DynDOLOD\Presets\DynDOLOD_SSE_TexGen.ini`
  guarda una clave `OutputPath=` con el root de la corrida anterior;
- Sky-Claw pasó `-o:<root administrado>` correctamente, y el **argv se parseó
  bien**: el encabezado del log del binario ecoó `Using Output Path:` igual al
  root del argv;
- pero la GUI **pre-cargó el campo Output desde el preset**, no desde el argv
  (verificado por dump UIA del campo antes de pulsar Start);
- al pulsar Start, las **escrituras reales fueron al path del preset**, no al root
  administrado. Exit 0.
- quitando/aislando el preset, TexGen volvió a usar el root esperado (§6.3: campo
  GUI = valor del argv, escrituras en el root del argv, `Using Output Path:`
  exacto).

DynDOLOD no exhibió el comportamiento en el mismo rig, pero **no se probó con un
preset de DynDOLOD rancio**: la corrida fue sin preset. La asimetría no está
verificada, solo no observada.

**Actualización T5-v2 (2026-09-10, informe commiteado:
`validation/2026-09-10_t5v2_dyndolod_stage9.md`):** la asimetría quedó observada.
Con `Presets\DynDOLOD_SSE_Default.ini` rancio presente al lanzar por el runner,
el wizard simple mantuvo el campo Output en el root del `-o:`; al entrar en
**Advanced** el campo pasó al `OutputPath` del preset; el operador corrigió
únicamente el campo Output y las escrituras fueron al root administrado (cero
archivos en el decoy). TexGen replicó su auto-carga (campo = `OutputPath` del
preset al abrir) y con la corrección asistida escribió solo en el root
administrado. La precedencia está medida; lo que sigue abierto de este ítem es
decidir e implementar el mecanismo para el modo asistido, y validar en rig el
candidato del modo desatendido (#661, fila «Etapa 9 desatendida y operable en
remoto (#661)»).

### Riesgo

Sky-Claw puede **creer que controla la superficie de salida mediante `-o:`**
mientras TexGen escribe fuera del staging administrado. El log no delata la
divergencia: el encabezado sigue ecoando el argv.

**Lo que Sky-Claw SÍ contiene hoy (mecanismo vigente post-PR-2/PR-3)** —
verificado leyendo `_post_check`, `_tiene_artefacto` y el gate de empaquetado en
`run_full_pipeline`: el servicio aparta el root **completo** de la herramienta
(`DirectoryRollback`), lo recrea vacío y verifica 0 entradas antes del spawn
(`_preparar_root_vacio`), con la lease de ownership viva; el runner revalida esa
precondición justo antes de spawnear. Si el preset desvía las escrituras, el
candidato administrado (`<tool_root>/textures` para TexGen) no recibe el
artefacto requerido: `_tiene_artefacto == False` → `success=False`, y **el
empaquetado de TexGen** no corre. Por diseño, esto descarta dos consecuencias
que una lectura apresurada del hallazgo sugeriría: un output previo **no puede**
pasar por fresco (el root nace vacío, no hay versión anterior adentro), y
Sky-Claw **no puede** empaquetar a MO2 una superficie distinta de la generada —
la corrida falla cerrada, no en silencio (hallazgo del revisor Codex en el PR
#463, verificado contra el código antes de aceptarlo — no se listan acá como
riesgos).

> **HISTÓRICO (pre-PR-3):** hasta PR-3 la contención se apoyaba en el gate de
> frescura del artefacto: el candidato administrado se firmaba antes y después de
> lanzar y, si las escrituras reales iban al path del preset, esa firma no
> cambiaba y el post-check lo marcaba "artefacto rancio" → `success=False`. PR-2
> volvió redundante esa comparación (born-empty del root completo) y PR-3 la
> retiró; el mecanismo vigente es el de arriba: ausencia del artefacto requerido
> en el candidato administrado.

**Precisión sobre el alcance de esa contención** (revisor Codex, PR #485,
verificado contra el código): el `_package_output_as_mod` que no corre es el de
TexGen y **solo ese** — en su momento `run_full_pipeline` no cortaba ahí y
DynDOLOD seguía corriendo y empaquetando su salida a `mods/` aunque la fórmula
de `success` terminara en rojo. **Eso cambió con el gate fail-stop del PR
fail-stop**: cuando `run_texgen=True`, DynDOLOD solo se lanza después de la
cadena completa —veredicto TexGen válido → output atribuible → packaging
exitoso → visibilidad demostrada en el `Data`—, así que un preset que desvía
las escrituras (el candidato administrado no contiene el artefacto requerido,
su packaging no corre) ahora corta ANTES del spawn: no hay corrida de DynDOLOD
ni mod recién empaquetado que el rollback deba retirar. El corte sigue sin resolver el
defecto de fondo (el `OutputPath` del preset manda sobre el `-o:`), que es lo
que este ítem persigue.

Consecuencias **derivadas, no reproducidas** en el rig, que ningún gate de
Sky-Claw cubre porque ocurren en el path del preset — fuera de cualquier
superficie que Sky-Claw mire:

- las escrituras reales quedan **fuera del alcance del rollback**: nada en
  `_dir_rollback.py`/`DirectoryRollback` conoce ese path, así que un
  cancel/timeout no las revierte ni las limpia;
- si el path del preset coincide con el staging de una corrida **de Sky-Claw**
  anterior (un root administrado viejo que el operador no limpió), las
  escrituras nuevas se mezclan ahí sin que Sky-Claw se entere — contaminación
  invisible de un árbol que Sky-Claw sí cree gestionar, aunque en ese momento
  no lo esté mirando;
- el diagnóstico no nombra al preset: el veredicto sólo informa que el candidato
  administrado no contiene el artefacto requerido, mientras TexGen sí generó
  texturas —solo que en otro lugar—. Es un problema de diagnóstico/UX, no de
  integridad.

### Investigación previa al fix

Antes de implementar nada:

1. determinar el **contrato exacto de precedencia** entre el `OutputPath` del
   preset y el `-o:` del argv (¿el argv solo alimenta el encabezado del log y la
   GUI gana siempre? ¿depende de si el preset existe?);
2. decidir el mecanismo entre: limpiar/aislar el preset, sembrar un preset
   administrado, detectar el conflicto en preflight, o verificar el campo Output
   antes de Start;
3. **preservar backup/restore del preset** si se decide modificarlo;
4. **no tocar presets del usuario en silencio** — es estado suyo;
5. agregar test o rig que demuestre que **TexGen Y DynDOLOD** escriben dentro
   del staging administrado incluso cuando existe estado persistido previo en
   SU PROPIO preset. `Presets\DynDOLOD_SSE_Default.ini` persiste su propia
   clave `OutputPath` (mismo mecanismo `Save/LoadPreset`, verificado por
   análisis del binario en la investigación previa de este ítem) — mismo
   riesgo potencial, y el rig de este hallazgo no lo ejercitó: corrió DynDOLOD
   sin preset presente. Cerrar el ítem verificando solo TexGen y dejando a
   DynDOLOD con el mismo defecto sin probar es el patrón que `AGENTS.md`
   nombra como el más repetido del repo — arreglar un hermano y no al otro
   (hallazgo del revisor Codex en el PR #463).

### Qué NO es

No es un defecto del contrato de argv del PR #462: en ese mismo rig el `-o:` se
parseó exacto en los dos binarios y el acceptance gate de quoting quedó cerrado
(informe §7.1). No bloquea ese merge.

### Avance parcial — diagnóstico y política de procedencia (Findings 4 y 5 de #592)

> **Estado del ítem: `OPEN / FOLLOW-UP`, sólo por el modo ASISTIDO.** Lo de abajo es un avance
> de la mitad *diagnóstico/UX* del bullet "el diagnóstico no nombra al preset", NO el mecanismo
> de precedencia (sin diseñar en modo asistido: lo corrige el operador). El **modo desatendido**
> ya quedó validado en rig real (2026-10-19, standalone y brokered; evidencia en
> `docs/validation/2026-10-19_pr661_unattended_windows_real_rig/`), incluido el snapshot/restore
> del preset y el readback del Output: esta nota histórica **no** debe leerse como "candidato sin
> validar".

El post-check consume el eco de rutas del propio binario
(`Using Output Path:`, `Using Skyrim Special Edition Data Path:`) **sobre la
ventana atribuible a la corrida** (`_validar_completitud_de_la_corrida`) y compone
un diagnóstico cuando falta el artefacto: qué artefacto falta, de qué herramienta,
en qué subroot administrado se lo buscó y —sólo si hay evidencia verificable—
qué ruta declaró el binario. Distingue la **discrepancia confirmada** (el eco
declara una ruta distinta de la administrada, y las dos rutas quedan nombradas) de
la **causa no demostrada**: el eco acredita el argumento que el binario parseó, no
el destino físico de escritura, así que una ruta distinta confirma la divergencia
pero no que haya causado la ausencia del artefacto. Sin evidencia, el mensaje
sugiere revisar el campo Output de la GUI sin atribuir el fallo al preset.

**Las dos claves no comparten política, y la asimetría es deliberada.** El desvío
de `-o:` con el artefacto presente **advierte**: viaja al resultado estructurado
(`ToolExecutionResult.warnings`) además del registro, porque el eco mide el parse
del argv y el artefacto físico en el subroot born-empty sigue siendo la autoridad
del destino. El desvío de `-d:` es **fail-closed**: la corrida no se acepta ni se
empaqueta, porque el artefacto prueba el destino y la forma de la salida, no que
los LODs se hayan generado sobre el árbol de datos configurado. `AUSENTE` e
`INDETERMINADO` no bloquean —sólo una contradicción afirmativa lo hace—, así que
un binario que no emita el formato, o una config sin `data_dir`, siguen su curso.

La comparación de rutas usa `ntpath` y no `os.path`: el eco de estos binarios es
siempre una ruta Windows y `os.path` sólo es `ntpath` en Windows, de modo que en
POSIX la misma evidencia se clasificaba `DIFIERE` —una discrepancia fabricada por
el host que corre los tests—. No se agregó ningún lector de presets ni escritura
en UIA.

## Rig MVP asistido de descarga — pendientes

La repetición del MVP pasó de punta a punta
([informe](validation/2026-12-11_repeticion_mvp_descarga_asistida.md); la evidencia está fuera del repo). Quedan
estos pendientes, cada uno con su motivo:

1. **P6 — Ollama local.** Bloqueado por la allow-list de red y `SafeResolver`, que no admiten un modelo en
   `localhost` como proveedor. Abrirlo es una decisión de seguridad aparte.
2. **P16 — aviso del puente en cada reintento.** El puente de MO2 repite el aviso de conexión en cada intento.
   Cambiarlo modifica el bundle del puente y su digest, así que va con la próxima versión del puente.
3. **P17 — LOOT lanzado a mano fuera de MO2.** Lee el `plugins.txt` de `%LOCALAPPDATA%` y no el del perfil. Es
   diseño de LOOT; la SOP del pipeline lo advierte. Sky-Claw siempre lo lanza dentro del VFS.
4. **P18 — arrastrar archivos a Sky-Claw.** No está implementado; #1150 sacó el texto que lo prometía. Instalar se
   hace desde el chat o desde Descargas.
5. **Marca «job no remitido» en Synthesis, BodySlide y DynDOLOD.** Solo LOOT traduce un job que nunca se remitió
   (MO2 cerrado) a una precondición sin rollback vetado (#1152). Los otros runners con VFS no leen la marca todavía.
6. **Resultado de Grass sin botón de recuperación.** Si Grass deja una operación pendiente, la GUI no ofrece la
   salida guiada que sí tiene LOOT; hoy se recupera por la línea de comandos.
7. **«Cerrar Sky-Claw» sin probar en el rig.** #1158 se probó con tests; falta usarlo con el exe recompilado.

## 2.3 Zero-Trust — 2 ítems residuales

Persisten dos trabajos no urgentes heredados del inventario Zero-Trust:

1. migrar las lecturas centralizadas de `PathResolutionService` desde variables
   de entorno a `config.toml`;
2. consolidar secretos bajo una API única de `CredentialVault` con backend de
   keyring. El vault ya está conectado al `LLMRouter`, pero esa consolidación no
   existe todavía.

La escritura de una variable de entorno tras instalar una herramienta no
contradice por sí sola el primer punto: la deuda pendiente es la fuente
centralizada de lectura.

## Argumentos CLI verificados contra fuente

Cuatro runners salían a producción pasando flags que las herramientas **no
declaran**. Se verificó leyendo el parser de cada herramienta, no informes:

- **LOOT** (`src/gui/qt/main.cpp`) declara `--auto-sort`; el repo pasaba `--sort`
  desde **dos** lanzadores (`local/loot/cli.py` y `app/core/windows_interop.py`).
  El legacy de `windows_interop.py` se retiró el 2026-11-24 (M3): hoy hay un solo
  lanzador, anclado por `test_loot_lanzador_unico.py`.
  `--auto-sort` exige que se pase también `--game` (los dos lanzadores lo hacen) y
  cierra la GUI al terminar si no hubo errores (`main_window.cpp`,
  `handlePluginsAutoSorted` → `on_actionQuit_triggered`), así que esperar la
  terminación del proceso es correcto para este runner.
- **Wrye Bash** (`Mopy/bash/barg.py`): `-b` es el switch `--backup` de settings
  (`store_true`, con destino en `-f`). **No existe flag de build headless**; el
  comando que usaba el repo ni siquiera parseaba, así que la etapa 6 fallaba con
  un exit code de `argparse` sin causa legible.
- **BodySlide** (`src/bodyslide/BodySlideApp.cpp`, descriptor en `BodySlideApp.h::g_cmdLineDesc`,
  upstream v6.2.0 tag `99103c3`) declara `gbuild`/`b`/`f`/`regex`/`t`/`p`/`tri`/
  `conformaddons`/`q`/`preview` como nombres **cortos** de `wxCmdLineParser`
  (de ahí el guion simple). El repo pasaba `-b`/`-o`. `-gbuild` y `-t` se cablearon
  con `-tri` por defecto (sin él, `GroupBuild` pasa `cmdTri=false` y no se emiten
  los `.tri` que OBody NG / RaceMenu cargan en memoria). `-q`/quiet se emite
  **sólo con capacidad verificada** y `-p` **sólo con preset explícitamente
  verificado** — sin verificación, el runner aborta antes del spawn. Flags
  declarados upstream pero fuera del contrato aprobado (`b`, `f`, `regex`,
  `conformaddons`, `preview`) NO se emiten por defecto.
- **Pandora** (README, "Startup Arguments"): `--game` y `--auto` no existen; los
  documentados para correr desatendido son `--auto_run`/`--auto_close`.
- **BodySlide PR 1 (2026-11-22, auditoría interna CHANGES_REQUESTED):** correcciones
  P0-1/P0-2/P0-3/P1-5/P1-6/P1-7/P1-8 implementadas en el árbol (snapshot original antes
  de la siembra; restore byte a byte a través de enlaces; atribución de log al run
  real con re-read acotado; expected_target_game; manifiesto verificado vs. solo
  conteo; conflictos sin ganador vs. verificables). El hallazgo de worktree (P0-4)
  quedó resuelto (rama `feat/bodyslide-pr1-headless`, worktree exclusivo, Draft PR
  #1003) y la revisión independiente de #1003 cerró P1-A (destino = target canónico
  del grupo), P1-B (log ilegible ≠ ausente), P1-C (siembra cancelada no escribe
  tras el restore) y P1-D (grupo que no es carpeta Win32 independiente: punto o
  espacio final, dispositivos reservados). El cierre contractual del propietario
  cerró además: preset efectivo desconocido ⇒ nunca SUCCESS, Job Object obligatorio
  (`require_job=True`, falla cerrada sin Job), grupos que difieren sólo en mayúsculas
  de una carpeta existente (runner y tool, antes del move-aside) y log manipulado.
  **Sin ejecución productiva** hasta PR 2 (`CAPABILITY_UNKNOWN` sin `quiet_verified`);
  rig Windows/MO2 pendiente. Pendiente para PR 2: binario real, USVFS, terminalidad
  brokered, concurrencia con BodySlide/Outfit Studio, revalidación física, journal y
  espera acotada de la siembra; para PR 3: catálogo, conflictos pre-spawn, procedencia
  del manifiesto y estados tipados al agente. Evidencia:
  `docs/validation/2026-11-22_bodyslide-pr1-audit-corrections.md`.
- **BodySlide PR 2a (2026-11-23, cierre PARCIAL de PR 2 — sólo el servicio):** diseño
  `docs/design/specs/2026-11-23-bodyslide-pr2-concepts-brief.md` aprobado con cambios
  (`DESIGN_APPROVED_WITH_CHANGES / IMPLEMENTATION_PR2A_ONLY`). PR 2a extrae
  `BodySlidePipelineService` (`sky_claw/local/tools/bodyslide_service.py`, mypy
  estricto) como servicio compartido de la tool del agente y de la futura GUI; la
  tool `run_bodyslide_batch` sólo delega, **sin cambio de conducta** (payload JSON
  idéntico, mismos lock/move-aside). Vocabulario cerrado `EstadoBodySlide` con 16
  estados reservados que 2a no puede construir; barrera productiva
  `_CONTENCION_BODYSLIDE_VERIFICADA = False` anclada por AST. Anclas:
  `tests/test_bodyslide_servicio.py` (vocabulario, reservados, barrera, censo de
  superficies/importadores, delegación) y censos de rollback/ejecutores/cobertura de
  etapa actualizados. **Sigue pendiente de PR 2:** journal y recuperación (2b),
  broker USVFS y espera acotada de la siembra (2c, incl. paridad `_SAFE_NAME_PATTERN`
  y background job), publicación MO2 con move-aside externo (2d), rig
  `G:\SkyClaw_Rigs\BodySlide_Rig` (C4). Activación productiva sólo tras PR 3 + rig (C5).
- **BodySlide PR 2b (2026-11-24, cierre PARCIAL de PR 2 — journal y recuperación, dormidos):**
  `sky_claw/local/tools/bodyslide_journal.py` (mypy estricto) implementa el journal durable de la
  config (D5/C1/P-4): uno por instancia bajo `runtime_state_dir()`, `O_EXCL`, schema v1 cerrado con
  checksum, escritura atómica verificada, transiciones congeladas; la recuperación restaura sólo con
  identidad de máquina e instancia, dueño muerto, carpeta física idéntica, terminalidad probada y bytes
  esperados, y si no, HOLD preservando todo. Consumidor `bodyslide-config` del reconciliador bajo el
  lock `bodyslide-meshes`, **sin call site productivo** (ancla AST). Anclas:
  `tests/test_bodyslide_journal.py` (crash en proceso real en 6 puntos, dos procesos reales para
  iniciar y recuperar, corrupción enumerada) y censo de `winreg` en `test_aislamiento_perfil.py`.
  Pendiente de 2c: cablear journal y consumidor, plazo de siembra y marcador de cuarentena, evidencia de
  terminalidad del broker. Brief §13.4.
- **BodySlide PR 2c-1 (2026-11-24, cierre PARCIAL de PR 2 — journal en la corrida):** el runner usa el
  journal de 2b (PREPARADO antes de mutar, LANZADO antes del spawn, TERMINAL + restauración en un hilo
  retenido); la siembra tiene plazo con cuarentena persistente del recurso (C3), liberación automática
  verificada o manual con evidencia; config enlazada rechazada; cancelación con el proceso lanzado =
  HOLD sin restaurar; el arranque corre el consumidor `bodyslide-config`. Anclas:
  `tests/test_bodyslide_corrida_con_journal.py` y censos congelados de call sites/importadores en
  `tests/test_bodyslide_journal.py`. Pendiente de 2c-2: broker USVFS y `worker_exit`, paridad de
  `_SAFE_NAME_PATTERN`, trabajo en segundo plano. Brief §13.5.
- **BodySlide PR 2c-2a (2026-11-25, cierre PARCIAL de PR 2 — schema y segundo plano):** el validador
  de `group` en `BodySlideBatchParams` delega en `bodyslide_headless.validar_nombre_de_grupo` (el schema
  rechaza exactamente lo que rechaza el contrato), y `run_bodyslide` corre como trabajo en segundo plano
  (`sky_claw/app/agent/tools/bodyslide_tools.py`, mypy estricto): responde con `trabajo_id`, una corrida a
  la vez, aviso por `notify_operator`, y `AppContext` registra `cerrar()` en el cleanup. Sin gestor, la
  tool falla cerrada. Anclas: `tests/test_bodyslide_schema_paridad.py` (corpus enumerado desde el
  contrato y ancla AST de la delegación) y `tests/test_bodyslide_segundo_plano.py` (gestor, tool y censo
  de constructores productivos del registry). Pendiente de 2c-2b: broker USVFS dormido, `worker_exit` →
  `TERMINAL` y liberación de `LANZADO` por el operador. Brief §13.6.
- **BodySlide PR 2c-2b (2026-11-25, cierre PARCIAL de PR 2 — broker USVFS dormido y salida del
  operador):** el spawn del runner pasa a un lanzador inyectable (`bodyslide_lanzador`): el lanzador
  reporta, el runner decide, y solo una excepción con veto de rollback (`TerminalidadDesconocidaError`)
  deja el journal en `LANZADO` sin restaurar (`HOLD_TERMINALITY_UNKNOWN`). `tool_id="bodyslide"` con
  payload cerrado (sin argv), destino canónico, `-q` verificado exigido también en el worker, re-hash del
  exe por un handle retenido (`exe_retenido`, D7 mitad del worker) y `expected_plugins` (C2).
  `brokered_bodyslide.py` dormido: barrera en `False` y sin call site productivo. Salida del operador
  (decisión del propietario): `registrar_terminalidad_por_operador` y `--mode bodyslide-recovery`
  (`status`, `release-quarantine`, `confirm-terminal`, con evidencia y log CRITICAL). Anclas:
  `tests/test_bodyslide_lanzador.py` (tabla de terminalidad), `tests/test_brokered_bodyslide.py` (tabla del
  broker, payload, worker, resolvedor y censo de call sites), `tests/test_exe_retenido.py`,
  `tests/test_bodyslide_terminalidad_operador.py` y `tests/test_bodyslide_operador.py`; censos de
  `tool_id`, handlers, `VfsJob.create` e importadores del journal actualizados. Pendiente de 2d y del rig:
  registro de binarios atestiguados (D7), censo de procesos (D8), staging con handles (D2/D9), scratch
  como overwrite forzado (D3, hipótesis hasta C4) y publicación al mod de salida. Brief §13.6.
- **BodySlide PR 2d-1 (2026-11-29, cierre PARCIAL de PR 2 — staging dormido):** primitiva
  `sky_claw/local/tools/bodyslide_staging.py` (mypy estricto). `crear_staging` crea un staging vacío por
  corrida en `<padre de mods_dir>/.skyclaw/bodyslide/<run_id>/out`, owner-only. Falla cerrado si queda en
  otro volumen que `mods_dir` o si algún componente es un enlace. `retener_staging` retiene handles de la
  salida y sus ancestros sin `FILE_SHARE_DELETE` (solo Windows; en POSIX solo verifica identidad).
  `revalidar_staging` recorre con `lstat` y rechaza raíz reemplazada, enlaces, junctions, hardlinks,
  extensiones fuera de `{.nif, .tri}` y ADS. Sin llamador productivo hasta 2d-2. Ancla:
  `tests/test_bodyslide_staging.py` (tabla de alteraciones con su motivo y censo de importadores).
  Pendiente de 2d-2: publicación con `DirectoryRollback(backup_dir=...)`, journal de publicación propio
  (`PUBLISHING_ASIDE`), manifiesto de propiedad, `CONFLICT_BETWEEN_GROUPS`, productor del reconciliador,
  `PUBLISHED` e informe `published_shadowed`. Brief §13.7.
- **BodySlide PR 2d-2c-2a (2026-12-03, cierre PARCIAL de PR 2 — destino en el staging, dormido):** el
  runner acepta `staging=` y entonces escribe, confina el argv y siembra `OutputDataPath` sobre
  `staging.salida`; el worker VFS deriva esa misma ruta con su `mods_dir` y el `run_id` del payload
  (`bodyslide_staging.salida_de_corrida`, derivación única) y rechaza cualquier otro destino, incluida la
  carpeta legacy. Ancla: `tests/test_bodyslide_destino_staging.py` (censo de validadores del destino con
  su receta, censo de la derivación). Pendiente de 2d-2c-2b: el servicio crea, retiene y revalida el
  staging, arma y publica el mod de salida (`PUBLISHED` como único éxito) e informa `published_shadowed`,
  detrás de `_CONTENCION_BODYSLIDE_VERIFICADA`. Brief §13.7.
- **BodySlide PR 2d-2c-2b (2026-12-03, cierre PARCIAL de PR 2 — el servicio publica, dormido):** con la
  barrera alta, `BodySlidePipelineService` crea, retiene y revalida el staging, arma `mod_nuevo`, abre el
  journal de publicación, aplica el fence de lease, aparta el mod con `DirectoryRollback(backup_dir=...)`,
  renombra, verifica y emite `PUBLISHED`, el único éxito de ese camino; informa `published_shadowed`. Se
  liberan ocho estados reservados; siguen reservados `WRITE_OUTSIDE_STAGING`, `TIMEOUT` y `CANCELLED`. Con
  la barrera baja, el camino legacy no cambia. Anclas: `tests/test_bodyslide_servicio_publicacion.py`
  (desenlaces enumerados) y los censos de `bodyslide_publicacion`, `bodyslide_salida` y
  `bodyslide_staging`. Tras la revisión de Codex, el commit tiene un fence de lease antes de `PUBLISHED`,
  retiene las cancelaciones con `mutar_hasta_terminal` (ancla AST sobre todo `await` del commit) y exige
  que `meta.ini` no haya cambiado. Tras CodeRabbit: fence de lease antes del rename y
  `limpiar_readonly_al_borrar=True` en el rollback de la publicación. Brief §13.7.
- **BodySlide PR 2d-2c-2c (2026-12-04, cierre PARCIAL de PR 2 — cableado, dormido):** la tool del agente
  (`run_bodyslide` → `iniciar_run_bodyslide` → `run_bodyslide_batch`) le pasa al servicio el
  `DestinoDePublicacion` de la instancia MO2 del registry (`destino_de_instancia`: `mods_dir`, `data_root`,
  `profiles/<perfil>/modlist.txt`, `AlmacenDeJournal()` e identidad de máquina), resuelto al correr y en un
  hilo; sin `mo2` el destino es `None`. La barrera sigue en `False`: el camino legacy no cambia. El
  informe `published_shadowed` ya no convierte una excepción no declarada del índice en
  `EXECUTION_ERROR` tras una publicación verificada. Anclas:
  `test_todo_constructor_productivo_del_servicio_recibe_el_destino` (censo AST por igualdad: la GUI de
  PR 4 lo rompe hasta decidir su destino) y `test_el_registry_construye_el_destino_desde_la_instancia_mo2`.
  **Rig real (2026-12-04): ejecutado — `DONE_WITH_LIMITATIONS`.** Serie sellada en el rig
  `G:\SkyClaw_Rigs\BodySlide_Rig` con el preregistro sellado y la evidencia en
  [RESULTADOS.md](validation/2026-12-04_bodyslide_rig_pr2/RESULTADOS.md). PASS: C-ID (fail-closed
  sin identidad), A2 (con limitación evidenciaria: falta la copia cruda del journal en `LANZADO`),
  A13 y A14 (HOLD → `confirm-terminal` → `RESTAURADO`) y A16 (move-aside + reconciliación del mod de
  salida). Observación R-Q: BodySlide real con `-q` terminó `rc=0` en ~22 s sin cuelgue y veredicto
  `EVIDENCE_INCOMPLETE` esperado sin manifiesto. **Siguen abiertos:** N1 (bloqueado por PR 3: no hay
  productor legítimo de `preset_verified`/manifiesto verificado), A7 (falta el emisor de
  `WRITE_OUTSIDE_STAGING`; D3 quedó fuera de PR 2), A1 (la rama defensiva
  `_terminate_and_confirm_empty` del bridge no es alcanzable en rig sin modificar bridge/worker),
  A14 automática (no implementada: la opción (a) del brief usa `confirm-terminal`) y la activación
  (PR 3 + firma del propietario). **PRE-ACTIVACIÓN (decisión del propietario: corregir o aceptar):**
  con el bridge perdido el HOLD espera el plazo del job (hasta 600 s en producción) en vez de fallar
  rápido por el fence del bridge. **Guía del operador (PR 4):** el bridge no carga si `plugin_python`
  figura en `[pluginBlacklist]` del `ModOrganizer.ini` (el rig lo traía y hubo que retirarlo).
- **BodySlide PR 3, PR 4 y 4c + rigs N1 y 4c (2026-12-05 → 2026-12-13; entrada del 2026-12-14):** el
  bloqueo de N1 de la entrada anterior quedó resuelto. PR 3 (#1088, #1091, #1092, #1097, #1101) agregó el
  catálogo como lo ve MO2, el preset verificado y el manifiesto certificado; PR 4 (#1118, #1120, #1122,
  #1126, #1131) el preset elegido por el operador en la GUI y el agente; #1139 la atribución del
  `Log_BS.txt` bajo MO2; 4c (#1151, #1161, #1166, #1171) los ganadores ante `CONFLICT_IN_GROUP` y su
  selector en la GUI. **Rig N1 (serie 2026-12-09): 4/4 `PASS`**, primer `PUBLISHED` por un camino de
  producción ([addendum](validation/2026-12-06_bodyslide_rig_n1/ADDENDUM_2026-12-09.md), #1173). **Rig 4c
  (2026-12-12): 3/3 `PASS`** más el selector de la GUI (D5) y la marca «applied saved BuildSelection» que
  el brief de 4c pedía medir antes de la Activación ([resultados](validation/2026-12-12_bodyslide_rig_4c/RESULTADOS.md), #1175).
  Todo con la barrera en `False`. Siguen abiertos A7, A1, A14 automática y la Activación; la decisión
  PRE-ACTIVACIÓN quedó tomada el 2026-12-14: cortar a ~30 s tras perder el bridge, sólo en BodySlide
  (fila «BodySlide — build headless con publicación al mod de salida»).
- **BodySlide Activación, PR A (2026-12-16, cierre PARCIAL — cableado y versión atestiguada, dormido):**
  [plan](design/specs/2026-12-16-bodyslide-activacion-plan.md). La producción queda cableada para resolver el
  lanzador brokered bajo MO2, pero **inactivo**: con la barrera en `False` el resolver devuelve la guardia
  `VfsRequiredBodySlideLanzador` y no se lanza nada (antes nadie resolvía el backend y la tool habría corrido
  fuera de la VFS al levantar la barrera). `quiet_verified`
  sale del registro de binarios atestiguados (`bodyslide_binarios.py`, hoy solo BodySlide 6.2.0 por
  SHA-256) y el lanzador rechaza cualquier otro. La barrera sigue en `False`. Faltan el censo de
  procesos y el corte a ~30 s (PR B), la Activación (PR C), el rig y la firma del propietario.
  Ancla: `tests/test_bodyslide_cableado_productivo.py`.
- **BodySlide Activación, PR B (2026-12-22, cierre PARCIAL — protecciones previas, dormido):** el runner,
  por donde pasan la GUI y el agente, mira si hay un BodySlide u Outfit Studio abierto antes de sembrar
  (`PRECONDITION_FAILED`, sin tocar nada) y al terminar (`CONCURRENT_MODIFICATION`, nunca éxito); si no puede
  mirar, falla cerrado (`bodyslide_procesos.py`, D8/A9). El broker corta la espera del resultado al vencer la
  gracia de 30 s sin bridge, sólo con `tool_id="bodyslide"` (hallazgo A2 del rig del 2026-12-04): antes
  esperaba el plazo del job, hasta 600 s. La barrera sigue en `False`. Faltan la Activación (PR C), el rig
  y la firma del propietario. Anclas: `tests/test_bodyslide_censo_de_procesos.py` y
  `tests/test_vfs_teardown_deadline.py`.
- **BodySlide Activación, PR C (2026-12-26, cierre — activa la construcción):**
  barrera en `True` y camino legacy del servicio retirado: sin barrera no se construye, con ella siempre se
  publica. El rig aislado ya puede construir: declara su identidad de máquina con
  `SKYCLAW_ISOLATED_MACHINE_ID`, que solo vale con `SKYCLAW_ISOLATED=1`. Las carpetas de staging se borran
  también cuando el rechazo fue anterior al lanzamiento, si el runner probó que no queda un BodySlide vivo. El
  mensaje del `HOLD` nombra las dos trabas que deja cerrar MO2 a mitad (cuarentena de la instancia y journal en
  `LANZADO`). El rig dio PASS en la segunda serie (2026-12-25), con auditoría de otra sesión y firma del propietario. Anclas:
  `tests/test_bodyslide_servicio_publicacion.py`,
  `tests/test_bodyslide_journal.py` y `tests/test_bodyslide_lanzador.py`. Guía: [BodySlide](user/bodyslide.md).
- **BodySlide, salida del journal con la configuración cambiada (2026-12-26, cierre en código — sin rig real):** con un
  contenido ajeno en `Config.xml`, `BodySlide.xml` o `BuildSelection.xml`, cada arranque repetía
  `CONCURRENT_MODIFICATION` y ninguna acción cerraba el journal: BodySlide quedaba sin poder construir.
  `--mode bodyslide-recovery --bodyslide-recovery-action restore-original` copia lo actual y autoriza volver a los
  originales; los mensajes del runner y `status` dicen cuál es la salida de cada journal pendiente. El botón «Volver a
  la configuración anterior» de **Forjar Cuerpos** hace lo mismo y restaura en el acto, bajo una sola toma de
  `bodyslide-meshes`; aparece solo si puede funcionar. El agente del chat no tiene esta acción. Limitaciones 🟡: si la
  traba se produjo en la sesión abierta, el dueño del journal sigue vivo y hay que cerrar y reabrir Sky-Claw; falta
  probarlo con BodySlide real. Los dos casos parecidos del journal de **publicación** se reprodujeron y tienen salida:
  ver el punto que sigue. Anclas: `tests/test_bodyslide_restaurar_original.py` y
  `tests/test_bodyslide_boton_destrabar.py`.
- **BodySlide, corte con la construcción en marcha resuelto desde la ventana (2026-12-27, cierre en código — sin rig
  real):** el journal quedaba en `LANZADO` y la única salida eran dos comandos. Decisión del propietario (2026-12-27):
  dos clics. «Volver a la configuración anterior» cierra también ese caso, y «Liberar cuarentena» se ve además en
  **Forjar Cuerpos**. La terminalidad la prueba Sky-Claw con tres hechos en orden: el dueño del journal está muerto, no
  hay ningún worker de Sky-Claw y, recién ahí, no hay ningún BodySlide. Si falta uno o no se puede medir, el botón no
  aparece. `confirm-terminal` ahora se niega si ve vivo un worker o un BodySlide. Limitaciones 🟡: si lo que se cerró
  fue MO2, su cuarentena tiene un trabajo registrado y sigue pidiendo `--mode vfs-quarantine`; el panel no se
  actualiza solo al cerrar BodySlide, hay que volver a entrar; falta probarlo con BodySlide y MO2 reales. Ancla:
  `tests/test_bodyslide_boton_destrabar.py`.
- **BodySlide y Grass Cache, publicación cortada antes de confirmar (2026-12-26, cierre en código — sin rig real):**
  con la salida nueva ya en `mods/` y el journal en `PUBLISHING_ASIDE`, el arranque preservaba los dos mods y repetía
  `CONCURRENT_MODIFICATION` para siempre; se reprodujo en las dos herramientas, con y sin versión anterior. Decisión
  del propietario (2026-12-26): automático. El arranque mueve la salida entera a `.skyclaw/<herramienta>/rescate/` y
  vuelve la versión anterior, con las mismas pruebas de siempre y sin borrar nada. El rechazo de una corrida nueva, los
  desenlaces a medias y `bodyslide-recovery status` dicen qué hacer y dónde queda (`publicacion_de_mod.diagnosticar`).
  Si el arranque ya resolvió una de BodySlide, **Forjar Cuerpos** lo avisa con la ruta. Limitaciones 🟡: el rescate del
  caché de pasto queda solo en el log; `rescate/` ocupa disco hasta que el usuario la borre; un journal de una carpeta
  de mods que ya no existe sigue sin salida automática; falta la prueba con BodySlide y MO2 reales. Ancla:
  `tests/test_publicacion_rescate.py`.

Causa raíz común: ningún smoke con binario real, y tests que **muestreaban** un
flag en vez de enumerar el vector. El ancla `test_contrato_argumentos_cli.py`
congela el inventario de módulos que spawnean y exige procedencia declarada por
lanzador. Verificados contra fuente: xEdit (`xeInit.pas` — `-T:`/`-P:`, game
mode) y DynDOLOD (doc oficial `Command-Line-Argument` + doc del paquete
`DynDOLOD-Shortcut.txt` + strings del binario, y por efecto en rig 2026-08-05:
`Game Mode: SSE`, `Using Temp Path:`; la etapa 9 es asistida — sin modo
desatendido). Quedan marcados `SIN VERIFICAR` en esa tabla: Synthesis, MO2 y
VRAMr (scripts en Nexus).

`vramr_service.py` además no usa Job Object, a diferencia de DynDOLOD (U-07) y
grass: si VRAMr spawnea compresores externos, un timeout deja huérfanos.

Deudas que deja abiertas el fail-closed de la etapa 6 (la primera ya se cobró), para
no confundirlas con el defecto ya cerrado:

- ~~`WryeBashPipelineService.execute_pipeline` **no** cortocircuitaba~~ — **cerrada
  (PR C de ADR 0016 §7).** El método corría el preflight, tomaba los locks
  `bashed-patch` + `load-order` y persistía un `ActionManifest` que declaraba una
  mutación, y recién ahí el runner elevaba `WryeBashHeadlessUnsupportedError` con la TX
  `rolled_back`. El PR B lo dejó sin callers de producción y el PR C **lo retiró** con
  sus 8 helpers, sus 3 clases module-level y sus 4 dependencias: sin camino que
  devuelva la salida cruda de un subproceso, el saneo de `stdout`/`stderr` que había
  quedado anotado **se cierra por retiro** en vez de por parche (ADR 0016 §7.1).
- `--auto_run` de Pandora corre "using the same active mods as cached from the last
  successful run": en una instalación sin corrida previa exitosa no hay caché, y no
  está verificado en rig real qué hace el motor en ese caso. Es el escenario que
  cubriría el smoke pendiente de U-04.
- **Sintaxis CLI de Pandora y soporte por versión: sin verificar.** El vector
  actual está verificado contra el README de la rama `main` del repositorio
  upstream, pero el repo pinnea el binario **4.3.1-beta**, que es otra cosa. La
  wiki de STEP documenta una sintaxis **distinta** para el mismo motor
  (`-autorun`, `-autoclose`, `-tesv:{path}`: guion simple y dos puntos en vez de
  `--auto_run`/`--tesv <ruta>`) y afirma además que *"command line arguments are
  not supported on newer Pandora versions"*. No fue posible verificarlo desde el
  entorno de desarrollo (403 tanto en STEP como en la API de GitHub). Si la
  afirmación fuera cierta, la automatización degrada **en silencio**: Pandora
  abriría la GUI y esperaría, hasta el timeout de 300 s y el rollback
  consiguiente, sin ninguna señal de que la causa fue el vector de argumentos.
- **Severidad exacta de la reversión de un nodo inválido: sin verificar.** El
  veredicto de `pandora_runner.py` (contrato de veredicto de éxito) hace fallar
  la corrida ante `ERROR`/`FATAL` en `Engine.log`, dejando `WARN` afuera a
  propósito. La lectura más literal de la definición del README para `ERROR`
  (*"prevented [this] work from completing"*) es justamente la reversión de un
  nodo —el motor no completó ESE nodo— así que bajo esa lectura el veredicto SÍ
  cierra el escenario que lo motiva (mods de animación descartados en
  silencio). Pero ninguna fuente cita explícitamente qué severidad usa la
  reversión, y si resultara ser `WARN` en vez de `ERROR`, este fix **no
  cerraría** el escenario original (hallazgo qodo, PR #439): una corrida que
  sólo revierte nodos —sin ningún `ERROR`/`FATAL`— seguiría reportando
  `success=True` con los mods descartados igual. El smoke de rig real (ídem
  U-04) es lo único que puede confirmarlo; hasta entonces `WARN` se cuenta y se
  surface en `PandoraResult.warnings`, no decide el veredicto.
  El mismo smoke de rig de U-04 debería empezar por confirmar qué acepta el
  binario pinneado.
- **Ventana de lectura de 8 MiB, sólo el PRIMER tramo del apéndice: cerrado.**
  `_MAX_BYTES_DE_LECTURA` truncaba el escaneo a un `read()` único desde la
  marca; una corrida que registrara más de 8 MiB de mensajes `INFO` antes de un `ERROR`
  final lo perdía en silencio (hallazgo qodo, PR #439, insistido en una
  segunda ronda con un fix concreto). A diferencia de la severidad de `WARN` o
  la sintaxis CLI, esto NO dependía de ningún supuesto sobre el binario — era
  enteramente una limitación de la propia estrategia de lectura, así que se
  corrigió: `_escanear_severidades` (`pandora_runner.py`) recorre el tramo
  ENTERO en bloques de `_TAMANO_DE_BLOQUE` (1 MiB) sin cargarlo completo en
  memoria, cortando siempre en un salto de línea para no partir un match a la
  mitad. Sólo el RESULTADO retenido queda acotado (`_MAX_LINEAS_REPORTADAS`/
  `_MAX_BYTES_DE_COLA`), no la entrada escaneada. Test de regresión con >8 MiB
  de `INFO` antes de un `ERROR`, y de corrección de límite con el corte de
  bloque cayendo exactamente dentro de la línea que matchea
  (`test_pandora_runner.py`). La identidad del archivo (inode/device, cerrada
  en la ronda anterior de este mismo PR) sigue siendo el ejemplo hermano: una
  propiedad verificable sin depender de ningún supuesto sobre el binario.
  También cerrados en la misma ronda: el veredicto se combinaba de la
  PRIMERA candidata que crecía en vez de las DOS (`exe.parent` y `output`),
  dejando un `ERROR` real en la segunda sin escanear si la primera sólo tenía
  `INFO`/`WARN`; y una línea sin salto que empieza con `ERROR:` y supera
  `_MAX_BYTES_DE_LINEA_PENDIENTE` se descartaba sin clasificar.
- **Truncado IN PLACE (`open(ruta, "w")`), mismo inode: cerrado.** El chequeo
  de identidad (inode/device) sólo detecta un archivo RECREADO (borrado +
  creado, o rotado). Un truncado in-place —abrir en modo escritura sin
  truncar-y-recrear— conserva el MISMO inode en POSIX (verificado
  experimentalmente), así que ese chequeo no lo veía: si el contenido
  reescrito crecía más allá de la marca vieja con un `ERROR` en los primeros
  bytes, el escaneo arrancaba en un offset sin relación con el contenido real
  (hallazgo qodo, PR #439, quinta ronda). Igual que el resto de esta familia
  de fixes, no depende de ningún supuesto sobre CÓMO abre Pandora su log —
  es una propiedad general de cualquier mecanismo de truncado. Cerrado con
  una huella (`hashlib.sha256`) de una muestra acotada (64 KiB) del contenido
  justo antes de la marca: si esa ventana cambió entre la medición y la
  lectura, la candidata queda no atribuible, igual que un cambio de
  identidad. Test con `open("w")` real (no fabricado) reescribiendo contenido
  más grande con `ERROR` al principio.
- **Ambas rutas candidatas de `Engine.log` sin verificar: si las dos están
  mal, el mecanismo se apaga sin ninguna señal.** El breadcrumb de formato no
  reconocido (`sky_claw/local/tools/pandora_runner.py`, tarea del contrato de
  veredicto) sólo se emite cuando ALGUNA candidata existe y creció; si Pandora
  escribe el log en un tercer lugar (`Data`, `%TEMP%`, AppData), ninguna marca
  crece nunca y el veredicto cae al exit code en silencio absoluto —el mismo
  desenlace que el mecanismo tenía antes de este PR, sin regresión, pero
  tampoco con la mejora que promete (hallazgo qodo, PR #439). No se agregó un
  warning para "ninguna candidata creció" porque no hay forma de distinguir
  eso de una corrida sana que simplemente no logueó nada — sin un rig no se
  sabe si Pandora escribe algo en un run limpio, y advertir en ese caso podría
  ser ruido en el 100% de las corridas sanas. Confirmar la ruta real es parte
  del mismo smoke de U-04.
- **Ubicación de `Engine.log`: asumida, no verificada.** El veredicto por log de
  Pandora (`pandora_runner._leer_engine_log`) sondea `<dir del exe>/Engine.log` y
  `<Pandora_Output>/Engine.log`. Ninguna de las dos está confirmada contra una
  instalación real. La consecuencia de errarle está acotada por diseño —un log
  que no aparece deja el veredicto en el exit code, o sea el comportamiento
  previo, nunca un falso rojo—, pero mientras no se confirme, el mecanismo puede
  estar apagado en producción sin que nada lo indique. Va al smoke de U-04.
- **Rig U-04 del 15/12/2026 con Pandora 5.0.0-beta (sha 1f26bbc2), sin MO2.**
  Responde varios de los puntos de arriba; evidencia fuera del repo en
  `G:\Tests_Agentes\claude\pandora5_rig\evidencia\` (informe e incidente).
  - *CLI:* las opciones existen en el binario, pero **se ignoran** (espacio,
    `:` y `-o`). Pandora lee `games.SkyrimSE.gameDataPath`/`outputPath` de
    `<dir del exe>/Settings.json`; si el archivo falta, lo crea copiando el de
    `%LOCALAPPDATA%\Pandora Behaviour Engine\`. Si `outputPath` no existe, escribe
    en `gameDataPath` y fija `outputPath = gameDataPath`. En la primera corrida del
    rig eso escribió en un proyecto ajeno y borró lo listado en su
    `PreviousOutput.txt`. **Corregido** en `pandora_settings.py`: el runner fija
    el archivo, crea la salida, verifica `outputPath` tras la corrida (si cambió,
    la corrida falla y el mensaje nombra la carpeta afectada) y restaura el
    archivo también ante timeout y cancelación. No lo restaura si la corrida
    perdió la lease (podría pisar a otra corrida) y la restauración puede
    fallar: en esos casos el original queda en una copia nueva
    `Settings.json.antes-de-sky-claw[.N]` y la TX queda pendiente para recovery.
  - *`Engine.log`:* va a la carpeta de salida efectiva (la candidata
    `<Pandora_Output>/Engine.log` es la correcta). Formato `ERROR : ...`,
    reconocido por `_PATRON_DE_SEVERIDAD`. Un patch roto da exit 0 + `ERROR`, y
    el servicio restauró la salida anterior idéntica.
  - *Caché de `--auto_run`:* es `Pandora_Output/Pandora_Engine/ActiveMods.json`.
    Sin él Pandora activa todos los mods; con `active:false` el mod queda
    apagado. El move-aside lo apartaba: ahora el servicio lo siembra en la salida
    nueva y el validador no lo cuenta como salida generada. Si la lista existe
    pero no se puede copiar, la corrida no sigue.
  - *Revisión adversarial (17/12/2026):* el validador tampoco cuenta
    `Engine.log` ni `Pandora_Engine/**` (Pandora los deja en toda corrida); el
    servicio verifica la lease antes de lanzar, como DynDOLOD, Grass Cache y
    LOOT; la carpeta de salida se crea con `mutar_hasta_terminal`; y si el
    `Settings.json` no vuelve a su estado previo, el original queda en
    `Settings.json.antes-de-sky-claw` y la TX queda pendiente.
  - *Timeout y cancelación:* sin procesos residuales, lock liberado y salida
    anterior restaurada. Pandora se cortó a los 0,8–1 s, probablemente antes de
    escribir: el descarte de una salida parcial real no quedó demostrado.
  - *Verificación del arreglo (16/12/2026, código de la rama, Pandora real):*
    con el `Settings.json` apuntando a una carpeta señuelo antes de cada
    corrida, éxito, primera corrida, patch roto, timeout y cancelación
    escribieron sólo en `Pandora_Output`, sin tocar el señuelo, y el archivo
    volvió byte a byte. En éxito con la lista sembrada con `active:false`, el
    mod quedó apagado (sólo "Pandora Base" en el log). Sin un `SkyrimSE.exe`
    junto a `Data`, Pandora no corre sola: espera en su ventana hasta el
    timeout (explica el señuelo que se colgó el 15/12).
  - La [prueba M0–M5 en Windows](validation/2026-12-31_pandora_smoke_rig/RESULTADOS.md)
    confirmó que Pandora ve un mod exclusivo de MO2. La habilitación va en un cambio
    separado. Sigue sin observarse una reversión de nodo registrada como `WARN`.
    En M2 se usó un XML que no carga.

Las seis incógnitas de esta lista (vector CLI del binario fijado, `--auto_run` sin caché, ubicación de
`Engine.log`, severidad de la reversión, `--output` en los cuatro desenlaces y restauración de la salida)
quedan preregistradas como H1–H6 en [`operations/pandora_smoke_rig.md`](operations/pandora_smoke_rig.md),
con qué evidencia confirma y cuál refuta cada una. La corrida real del 2026-12-17 ejecutó ese protocolo
(P0–P4 y P6a; P5 y P6b **no ejecutadas**): H1 quedó adaptada a Pandora 5.0.0-beta (contrato #1215) y
H2–H6 confirmadas, con lo que U-04 cerró con salvedades (fila U-04; evidencia en
[`validation/2026-12-17_pandora_smoke_rig/`](validation/2026-12-17_pandora_smoke_rig/RESULTADOS.md)).
Antes, el rig parcial del 15–16/12/2026 (fuera del protocolo, sin MO2 ni journal; ver el ítem al final
de esta lista) había respondido H1 y H3 y dejado evidencia parcial de H4–H6.

## Decide — recomendación de próximo frente

El frente de cierres mecánicos verificables íntegramente por un agente está
agotado. Lo pendiente se divide en cuatro clases:

1. **prueba humana en rig real:** T-25, aceptación de QuickAutoClean tras los ensayos
   en copias y las demás herramientas. Pandora U-04 quedó cerrado con Pandora 5.0.0-beta (H1 adaptada,
   contrato #1215; evidencia en `docs/validation/2026-12-17_pandora_smoke_rig/`);
   la ejecución de Pandora bajo MO2/USVFS pertenece a T-27, que sigue abierto;
2. **aislamiento pendiente.** T-27 requiere integrar la habilitación de Pandora y
   comprobar Wrye Bash asistido y DynDOLOD bajo MO2/USVFS en Windows. Falta
   también conciliar los destinos y las garantías de aislamiento por herramienta.
3. **deuda incremental no bloqueante:** T-10/T-11/T-12 y los residuales de
   bajo valor;
4. **decisión de diseño pendiente, bloqueante solo para su propio alcance:**
   "Preset de TexGen desvía `OutputPath`" (arriba). No encaja en las otras
   tres — la evidencia dinámica ya existe (no es prueba de rig pendiente), no
   es aislamiento USVFS, y es P1, no deuda de bajo valor. Requiere primero
   decidir el contrato de precedencia preset/`-o:` y el mecanismo (limpiar,
   sembrar, preflight o verificar antes de Start) antes de que un agente
   pueda tocar código, y el criterio de cierre exige a DynDOLOD y TexGen por
   igual (ver "Investigación previa al fix" del ítem).

Ya no hay deuda con vencimiento: el lote **P1-D** (`nicegui>=4.2` +
`meteorjson`) retiró la excepción SCA de `orjson` antes del `2027-01-31`. La
validación visual de la GUI con NiceGUI 4.2.0 en Windows real también quedó
cerrada (fila «GUI sobre NiceGUI 4.2.0 — validación visual en Windows real
(P1-D)»; evidencia en `docs/validation/2026-12-17_nicegui_4_2_0/`).

El próximo PR debería partir de evidencia nueva del rig, del aislamiento
pendiente y de la revalidación en Windows + MO2 real de F-01/F-02/F-08 de la frescura 5→9 (corregidos en #1224). Este inventario no declara GA. No conviene abrir otra caza general de
hallazgos sobre este snapshot.
