# RESULTADOS — Rig real BodySlide PR 2 (N1, A1, A2, A7, A13/A14 y A16)

> **Fecha de la serie:** 2026-12-04 (America/Montevideo, 18:18–18:23). 
> **Preregistro:** `PREREGISTRO.md` sellado el 2026-12-04T17:57:29-03:00, SHA-256
> `a255114dd1a926992cb36c6bfe4ea92a5ba085b3dee903d1ab5a34bfbd9e505e` (PR #1074).
> **Addendum de la serie:** [ADDENDUM_2026-12-04.md](ADDENDUM_2026-12-04.md)
> (PR #1074; no se editó el preregistro).
> **Base de código:** `main` `251f35f4d27a89b80bfde72e8a8c9b8949a2cf28`; exe congelado
> `exe_33fae74d` SHA-256 `33fae74d44e63b2bd7668499ceb5b55cbfb506da9539a4ba3d47fd38f44a31cb`.
> **CI del head sellado `4d9c37bb`:** verde antes de empezar la serie (`Sky-Claw CI/CD`, `Main en
> verde`, lint, mypy 3.11/3.12, security, CodeQL, 6/6 shards y `Tests (Pytest)` en success).
> **Rig:** `G:\SkyClaw_Rigs\BodySlide_Rig` (MO2 2.5.2 rev `9c130cbf`, USVFS 0.5.6.1, perfil `PR2`,
> `SKYCLAW_ISOLATED=1` en todo proceso Sky-Claw). No se corrió el rig de Synthesis en paralelo.
> **Evidencia:** este directorio (`serie.json`, por corrida, y `MANIFIESTO_EVIDENCIA.sha256`).

## Veredictos

| Escenario §7 | Veredicto | Detalle |
|---|---|---|
| **N1** (job brokered con preset verificado y manifiesto → `PUBLISHED`) | **BLOCKED** | Sin PR 3 no hay productor legítimo de `preset_verified`/`ManifiestoArtefactos(verificado=True)`; el servicio nunca llega a `PUBLISHED` por un camino de producción. No se simuló la certificación. |
| **A1** (`worker_exit` con `job_empty=False`) | **NO MEDIDO** | El seco mostró que matar el worker deja `job_empty=True` y un fallo causal; no hay inyección real de `job_empty=False` sin modificar bridge/worker. Aceptado por el propietario. |
| **A2** (bridge perdido a mitad de la corrida) | **PASS** (con limitación evidenciaria) | `HOLD_TERMINALITY_UNKNOWN`, `success=false`, 50,5 s; journal en `LANZADO` (evidenciado por `confirm-terminal` → `TERMINAL` y recuperación `RESTAURADO`). Faltó la copia cruda del journal antes de la limpieza (addendum, desvío 1). |
| **A7** (malla en el scratch → `WRITE_OUTSIDE_STAGING`) | **NO MEDIDO** | `WRITE_OUTSIDE_STAGING` no tiene emisor en el código; D3 quedó fuera de PR 2. |
| **A13** (crash real entre `SEEDED` y `TERMINAL`) | **PASS** | Watcher mató el daemon con journal `LANZADO`; recuperación sin evidencia → `HOLD_TERMINALITY_UNKNOWN`, sin escribir, journal intacto (copia cruda en la evidencia). |
| **A14** (con evidencia del operador) | **PASS** | `confirm-terminal`: `LANZADO → TERMINAL` (`cambio=true`); recuperación → `RESTAURADO`; `Config.xml` de vuelta a `decc27d4…`. |
| **A14 automática** (`worker_exit` tardío) | **NO MEDIDO** | Opción (a) del §13.6: no se automatiza; no se forzó. |
| **A16** (muerte entre move-aside y commit) | **PASS** | Watcher detectó el move-aside y mató el daemon antes del rename; reconciliador de publicación → `RESTAURADO`; mod de salida byte-idéntico al previo (41 archivos, hash `9094d2bc…5421`); `Config.xml` de `scenario\A16\` con su hash original. |
| **C-ID** (control negativo de identidad) | **PASS** | `PRECONDITION_FAILED` / `CONFIG_PRECONDITION_FAILED`, sin spawn, sin mutación, capas y escenario intactos. |
| **R-Q** (observación de `-q`) | **OBSERVADO** | Corrida real de BodySlide 6.2.0: terminó rc=0 en 22,2 s, sin cuelgue; estado del servicio `EVIDENCE_INCOMPLETE` (sin manifiesto y log no atribuible, contrato esperado). No es PASS/FAIL de §7. |
| **P0-FIX** (preparación de ventana A16, fixture) | **PASS (fixture)** | `PUBLISHED`, `success=true`, 5,95 s, 40 `.nif` + manifiesto, `published_shadowed=[]`. **No** es evidencia §7 ni certifica PR 3. |

**Estado de cierre:** `DONE_WITH_LIMITATIONS` — los escenarios ejecutables pasan; N1 queda bloqueado
por PR 3 y A1/A7/A14-automática quedan NO MEDIDOS por las razones declaradas.

## Serie y evidencia por corrida

Orden sellado, sin repeticiones de escenarios (la serie se reanudó desde A13-1 tras el desvío 1 del
addendum, reutilizando la evidencia de C-ID-1 y A2-1):

| Corrida | Inicio | Resultado | Evidencia |
|---|---|---|---|
| `C-ID-1` | 18:19:03 | `PRECONDITION_FAILED` / `CONFIG_PRECONDITION_FAILED`; escenario y capas intactos; sin procesos ni journals | `C-ID/resumen.json`, `resultado_*.json`, `restauracion_*` |
| `A2-1` | 18:19:11 | `HOLD_TERMINALITY_UNKNOWN` (job 0c77e5f4…, 45 s de plazo, hitos `launch_ack +0,235 s`, `worker_hello +3,235 s`); MO2 asesinado a 9 s del stand-in | `A2/resultado_servicio.json`, `resumen.json`, `recovery_confirm-terminal/`, `primer_intento_DETENIDA.json` |
| `A13-1`/`A14-1` | 18:20:53 | `HOLD_TERMINALITY_UNKNOWN`; `LANZADO → TERMINAL`; `RESTAURADO`; `Config.xml`=`decc27d4…` | `A13/resumen.json`, `journals_lanzado/`, `recovery_*/`, `watcher_journal/` |
| `R-Q-1` | 18:21:39 | real: rc=0, 22,36 s, `EVIDENCE_INCOMPLETE`; sin cuelgue; sin journals pendientes | `R-Q/resumen.json`, `resultado_servicio.json`, `biopsia_bodyslide_mod.json` (`mo2_mo_interface.log`: solo local, ver abajo) |
| `P0-FIX-1` | 18:22:12 | `PUBLISHED` (fixture), 5,95 s, `published_shadowed=[]` | `P0-FIX/resumen.json`, `resultado_servicio.json` |
| `A16-1` | 18:22:22 | daemon muerto (rc 15) tras el move-aside; recuperación `RESTAURADO` ("backup restaurado"); mod previo restaurado byte a byte | `A16/resumen.json`, `watcher_backup/eventos.json`, `recovery_publicacion/`, `journals/` |

`serie.json` resume la serie completa y `ci_4d9c37bb_checks.txt` deja la foto del CI verde previo.

## Restauración verificada entre corridas (§11)

La restauración completa y su verificación se aplicaron **después de cada corrida o par dependiente
(A13→A14, P0-FIX→A16)**, nunca *entre* los miembros de un par: A14 necesita el journal `LANZADO` de
A13 y A16 necesita el mod `Sky-Claw BodySlide Output` poblado por P0-FIX. Esto **corrige** la frase
«después de cada corrida» del addendum anterior, que ya está mergeado y no se reedita. Evidencia:
`restauracion_pre.json`/`restauracion_post.json` por corrida/pare y `restauracion_final.json`, todos
con `ok=true` y `errores=[]`. La verificación incluye:

- las 6 capas de mallas contra sus manifiestos (BodySlide mod 9, CBBE 37, Output 0, Scratch 0,
  `overwrite` 0 y `Data` 4.825 archivos/109,8 MB);
- las 3 configs del mod BodySlide, `ModOrganizer.ini` y los 10 archivos del perfil `PR2`;
- Output/scratch/`overwrite` vacíos, sin `mo2\.skyclaw`, sin journals, sin `Datameshes`, sin
  `*.rollback-*` y sin procesos vivos.

El rig quedó restaurado y sin MO2/BodySlide/SkyClawApp al terminar.

## Límites de la evidencia y NO MEDIDO (obligatorio)

- **N1:** BLOCKED por PR 3 (catálogo/preset/manifiesto certificados). No se inyectó un manifiesto
  para simular la certificación.
- **A1:** NO MEDIDO. El seco mostró que matar el worker deja `job_empty=True` (`exit_code=15`) y el
  runner da `EXECUTION_ERROR` causal, no HOLD; `job_empty=False` solo se produce por fallos
  defensivos del bridge no inducibles desde fuera sin modificar el bridge/worker.
- **A7:** NO MEDIDO: `WRITE_OUTSIDE_STAGING` no tiene emisor y D3 quedó fuera del alcance de PR 2.
- **A14 automática** (transición por `worker_exit` tardío): NO MEDIDA; la opción (a) de §13.6 no la
  automatiza. La variante medida es `confirm-terminal` + reconciliación, la implementada.
- **Identidad:** en el arnés se inyectó una **identidad sintética constante** (no se lee
  `MachineGuid` ni se toca keyring/registro). **No se mide** la rama real `HOLD_IDENTIDAD`; sí se
  midió el fail-closed por ausencia de identidad (C-ID). Los workers congelados heredan
  `SKYCLAW_ISOLATED=1` y no leen identidad.
- **BodySlide real:** solo en R-Q. A2/A13/A14/A16 usan el **exe sustituto declarado** (`dormir`,
  `dormir+huérfano`, `build-fixture`); no miden el binario real ni el comportamiento de build.
- **Manifiesto fixture:** A16/P0-FIX usan `ManifiestoArtefactos(verificado=True,
  procedencia="rig-harness:fixture")` y `preset_verified=True` **solo** para medir el crash-recovery
  de la publicación; **no** certifican PR 3.
- **Plazos del broker** acortados en el arnés (`fence_grace=5 s`, worker_exit 15 s, etc.) y TTL de
  lease 30 s: se mide el mecanismo, no el reloj de producción.
- **A2:** falta la copia cruda del journal en `LANZADO` previa a la limpieza (addendum, desvío 1);
  el estado y el desenlace quedan evidenciados por `confirm-terminal` y las capturas del arnés.
- **Configuración del rig:** `plugin_python` se habilitó en el MO2 del rig y MO2 se lanzó desde
  `explorer.exe` (el agente corre en un Job sin breakaway). Son cambios de preparación del rig
  (§4.7 del preregistro), no del producto.
- **Exe congelado:** build local con el venv del checkout principal; único desvío de dependencias
  `lxml-html-clean 0.4.5` (main pide ≥0.4.7). El código del exe es `251f35f4`.
- **Pares dependientes sin restauración §11 intermedia:** A13→A14 y P0-FIX→A16 se corrieron como
  pares dependientes: A14 necesita el journal `LANZADO` que deja A13 y A16 necesita el mod
  `Sky-Claw BodySlide Output` poblado por P0-FIX. No hay restauración §11 completa *entre* los dos
  miembros del par (sería incompatible con el escenario). La restauración completa y su verificación
  se aplicaron antes y después de cada par (`A13/restauracion_pre.json` + `A13/restauracion_post.json`;
  `P0-FIX/restauracion_pre.json` + `A16/restauracion_post.json`). La recolección de evidencia y el
  censo de procesos se mantuvieron en ambas transiciones. (Review CodeRabbit #1074.)
- **Censo de procesos en las transiciones de los pares:** en **P0-FIX→A16** sí quedó un censo
  persistido al cerrar P0-FIX y antes de abrir A16 (`P0-FIX/procesos_transicion_a_A16.json` = `[]`).
  En **A13→A14** el arnés ejecutó la espera de cierre tras matar el daemon y cerrar MO2, antes de
  `confirm-terminal`, pero **no persistió un censo JSON en esa transición**: `A13/procesos_post_par.json`
  (`[]`) es posterior al par. Límite declarado.
- **Alcance de la verificación de capas:** `restauracion_*.json` compara los manifiestos de **mallas**
  (CBBE 37, `Data` 4.825, mod BodySlide 9, Output/Scratch/overwrite) más las configs y el perfil
  listados en `ESTADO_INICIAL.json`. Los archivos no-malla de CBBE (p. ej. `CBBE.osp`) y de `Data`
  **no tienen digest**, así que el criterio “cualquier cambio” de §10.7 se aplicó solo sobre lo
  inventariado. No afecta A2/A13/A14/A16 (el sustituto escribe solo en `-t`); es un límite de la
  observación R-Q. Para un próximo rig: inventariar la capa completa. (Review CodeRabbit #1074.)
- **Evidencia cruda**: los JSON/logs completos viven en el rig/arnés local; este PR incluye la
  selección declarada en `MANIFIESTO_EVIDENCIA.sha256`. Los logs de USVFS por corrida quedaron
  vacíos (0 B) y no aportan.
- **Logs solo locales (no versionados):** estos seis logs se citaron como evidencia pero no entran
  al repo (los excluye la regla `*.log` del `.gitignore` raíz y no se revisaron por datos
  personales). Quedan en `corridas\` del rig con estos SHA-256, para verificarlos allí; no
  figuran en `MANIFIESTO_EVIDENCIA.sha256`, que lista solo archivos versionados. (Review Codex #1076.)

  | Archivo | SHA-256 |
  |---|---|
  | `A13/mo2_mo_interface.log` | `4f4a5f2273c1176d7c8de3e9fd04571edd77f5c432663067718f47b9965f7189` |
  | `A16/mo2_mo_interface.log` | `3e17bf16d933f3ab0338d5db6ab30024e6d1d4bec9ce973c632761d0dbb42bbc` |
  | `A2/daemon_stdout.log` | `9b491bd15d5079de0edf9c012b71d5c57d7ac437eac33545987fe94050223f9f` |
  | `A2/mo2_mo_interface.log` | `97a4bdba407d57ac0344d9eac6ef9fd17f96350a8b42c6d37c4c0a4670eda364` |
  | `R-Q/daemon_stdout.log` | `6ce7ff22dce84eb4ad40b9663bd57da48afd403781d66d1f8150f5e41bb9a87a` |
  | `R-Q/mo2_mo_interface.log` | `f68d9086eb78d2d5b4d3d8abf79ba3b42d1048675bfffa839d531eee12265770` |

## Hallazgos para PR 4 (guía del operador) y para el diseño

1. **`plugin_python` en `[pluginBlacklist]` impide que cargue el bridge.** El `ModOrganizer.ini` del
   rig traía esa entrada; sin el plugin de Python, MO2 no carga `skyclaw_bridge` y el broker nunca
   conecta. La guía del operador de PR 4 tiene que exigir revisar/eliminar esa entrada. (Se retiró en
   la preparación de este rig; el inventario sellado ya la incluye como ausente.)
2. **Siembra y restauración bajo USVFS:** el `Config.xml` sembrado y los `BodySlide.xml`/
   `BuildSelection.xml` se restauraron en las seis corridas; el journal cerró `RESTAURADO`/`TERMINAL`
   y el `Config.xml` de la carpeta escenario quedó byte-idéntico al original. Refuerza D4.
3. **`-q` y el modal «Choose output set» (R-Q):** con el grupo `CBBE` real, BodySlide terminó
   `rc=0` en ~22 s sin que el arnés tuviera que matarlo; **no se observó cuelgue por modal**. El
   veredicto fue `EVIDENCE_INCOMPLETE` porque no había manifiesto y el log no fue atribuible. Queda
   como evidencia parcial: el **cuelgue** no apareció; la **supresión explícita del modal por `-q`**
   no se puede afirmar desde este run (conviene repetirlo con manifiesto de PR 3 y atribución de
   log). El `-q` no se evadió: la corrida corrió con el argv productivo completo.
4. **A2 con plazo de job:** el bridge perdido no falla por el fence del bridge sino que el `submit`
   espera el plazo del job; con 600 s de producción el HOLD tarda hasta 600 s. Relevante para la
   guía/observabilidad de PR 4.
5. **A1 no es alcanzable sin tocar bridge/worker** en el código actual (queda como deuda de
   verificación de la rama defensiva `_terminate_and_confirm_empty`).

## Desvíos declarados

- Ver [`ADDENDUM_2026-12-04.md`](ADDENDUM_2026-12-04.md)
  (PR #1074): falso negativo de evidencia en A2-1 (no fue un desenlace distinto y no se repitió),
  excepción cosmética de logging al final de la serie reanudada, y R-Q tratado como observación.
- No se editó `PREREGISTRO.md` después del sello; el hash firmado sigue siendo
  `a255114d…9e505e`.

## Reproducción

El arnés es **local y no se commitea** (`G:\Tests_Agentes\lead\bodyslide_rig_pr2\harness\`):
`serie.py`/`resume.py` para la serie, `harness.py` para MO2/broker/daemon, con los fixtures del
preregistro §7. Los resultados crudos quedan en `G:\Tests_Agentes\lead\bodyslide_rig_pr2\corridas\`.
La evidencia versionada acá es la selección declarada; el manifiesto de integridad está en
`MANIFIESTO_EVIDENCIA.sha256`.
