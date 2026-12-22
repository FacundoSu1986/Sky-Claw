# Resultados — Revalidación real DAG 5→9 sobre `#1224` (`290829ed`)

- **Fecha:** `2026-12-19`
- **Commit bajo prueba:** `290829ed0433ad9125306099819e7bf55fb5572a` (merge de `#1224`, que incluye el sub-PR `#1225`)
- **Entorno:** Windows, `Python 3.11.9`, `uv 0.12.5`, `SKYCLAW_ISOLATED=1`, `HOME`/`TEMP`/`UV_CACHE_DIR` aislados fuera del perfil del usuario ([`entorno.txt`](entorno.txt))
- **Efectos secundarios sobre el juego/herramientas:** `0` (`execute_calls: []`, `execute_calls_empty: true`)
- **Veredicto global:** **`PASS`** (habilita el cierre de la fila «Frescura del DAG de etapas 5→9» con salvedad conocida **F-03**)

## 1. F-01 / G5 — `SKYRIM_PATH` vacío o inexistente (`overall_pass: true`)

| Caso | Ruta resuelta | Estado etapa 6 | Motivo / resultado |
|---|---|---|---|
| `a_baseline_valido_ngio` | `G:\SkyClaw_R0_Rig_G\skyrim` (`existe=true`) | `MISSING` | `BASHED_PATCH_NO_HABILITADO` (sin falso `RAIZ_FALTANTE_ETAPA6`) |
| `b_skyrim_vacio_ngio` | `None` | `STALE` | `RAIZ_FALTANTE_ETAPA6` + mensaje accionable (`pass=true`) |
| `c_skyrim_inexistente_sandbox_ngio` | `G:\SkyClaw_R0_Rig_G\skyrim_NO_EXISTE` (`existe=false`) | `STALE` | `RAIZ_FALTANTE_ETAPA6` + mensaje accionable (`pass=true`) |
| `d_path_real_inexistente_mo2_real` | `G:\Modding\FrozenClones\clone-p7-01` (`existe=false`, perfil `<perfil-real>`) | `STALE` | `RAIZ_FALTANTE_ETAPA6` + mensaje accionable (`pass=true`) |
| `e_fixture_bashed_habilitado_con_recibo` | válido / inexistente | `COMMITTED_FRESH` / `STALE` | Con recibo válido pasa; con `SKYRIM_PATH` inexistente cae a `STALE` (`pass=true`) |

## 2. F-02 / G2 — Cortes remotos de etapa 9 en `lod_tools.py` (`overall_pass: true`)

| Caso | `pass` | `warnings` | `pipeline_stage` | `tx_id` | Logger |
|---|---|---|---|---|---|
| `a_denegado_hitl` | `true` | `1` | `9` | `None` | `sky_claw.app.agent.tools.lod_tools` |
| `b_sin_canal_aprobacion` | `true` | `1` | `9` | `None` | `sky_claw.app.agent.tools.lod_tools` |
| `c_checklist_bloqueado` | `true` | `1` | `9` | `None` | `sky_claw.app.agent.tools.lod_tools` |
| `d1_corrida_en_curso_servicio` | `true` | `1` | `9` | `None` | `sky_claw.app.agent.tools.lod_tools` |
| `d2_trabajo_remoto_activo` | `true` | `1` | `9` | `None` | `sky_claw.app.agent.tools.lod_tools` |
| `e_backend_no_listo` | `true` | `1` | `9` | `None` | `sky_claw.app.agent.tools.lod_tools` |
| `f_error_canal_aprobacion` | `true` | `1` | `9` | `None` | `sky_claw.app.agent.tools.lod_tools` |
| `g1_sin_servicio_gestor` (`#1225`) | `true` | `1` | `9` | `None` | `sky_claw.app.agent.tools.lod_tools` |
| `g2_generate_lods_sin_gestor` (`#1225`) | `true` | `1` | `9` | `None` | `sky_claw.app.agent.tools.lod_tools` |
| `h_control_negativo_lods_status_sin_gestor` | `true` | `0` | `—` | `—` | — |

## 3. F-08 / G9 — Validación de `interaction_mode` (`overall_pass: true`)

Todos los valores inválidos fallan cerrado **antes** de crear el trabajo o consultar al aprobador (`llamadas_aprobador=0`, `trabajo_creado=false`, `warnings=1`):

| Entrada | Mensaje |
|---|---|
| `'unattended'` | `modo de interacción desconocido: 'unattended'; valores admitidos: ['asistido', 'desatendido']` |
| `''` | `modo de interacción desconocido: ''; valores admitidos: ['asistido', 'desatendido']` |
| `1` | `modo de interacción desconocido: 1; valores admitidos: ['asistido', 'desatendido']` |
| `'ASISTIDO'` | `modo de interacción desconocido: 'ASISTIDO'; valores admitidos: ['asistido', 'desatendido']` |
| `None` | `modo de interacción desconocido: None; valores admitidos: ['asistido', 'desatendido']` |

## 4. D4, paridad asistido/remoto y salvedad F-03 (`overall_pass: true`)

| Perfil | Claves en captura D4 | UTF-8 (`plugins`/`modlist`) | Mapa asistido | Mapa remoto |
|---|---|---|---|---|
| `NGIO_Descartable` | `loadorder.txt`, `modlist.txt`, `plugins.txt` | `true` / `true` | `6: MISSING`, `7: MISSING`, `8: COMMITTED_FRESH` | `6: MISSING`, `7: MISSING`, `8: COMMITTED_FRESH` |
| `<perfil-real>` | `loadorder.txt`, `modlist.txt`, `plugins.txt` | `true` / `true` | `6: STALE`, `7: MISSING`, `8: MISSING` | `6: STALE`, `7: MISSING`, `8: MISSING` |

- **F-03 (salvedad conocida):** en `NGIO_Descartable`, etapa 8 reporta `COMMITTED_FRESH` porque hoy sólo comprueba visibilidad; su frescura queda sujeta al cierre de Grass Cache (PR-N).

## 5. Integridad SHA-256 (antes y después)

Los `4/4` archivos de configuración y testigos registrados en [`hashes_before.json`](hashes_before.json) y [`hashes_after.json`](hashes_after.json) resultaron **`Identical: true`**:
- `C:\Users\<usuario>\.sky_claw\config.toml`
- `G:\SkyClaw_R0_Rig_G\home\.sky_claw\config.toml`
- `C:\Users\<usuario>\.sky_claw\state\.etapa6_testigos.json.lock`
- `C:\Users\<usuario>\.sky_claw\state\etapa6_testigos.json`

## 6. Salvedades y backlog fuera de este cierre

- **F-03:** frescura de etapa 8 (sujeta al cierre de Grass Cache, PR-N).
- **Backlog aparte:** `F-04/G1`, `F-05`, `G3`, `G4`, `G6`.
- **Fuera de alcance:** la ejecución bajo MO2/USVFS corresponde a `T-27`.
