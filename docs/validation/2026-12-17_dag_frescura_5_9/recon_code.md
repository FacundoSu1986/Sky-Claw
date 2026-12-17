# Recon de código — Etapa 2 (DAG 5→9), harness real sin tocar código

Worktree: `G:\Tests_Agentes\deepseek\skyclaw_rig_2026-12-17\etapa2_dag\repo` @ `e88b186a9ead679db8ea72ef06ff7fc3a587a48e` (sin cambios; `git status` limpio).
Solo lectura sobre repo, MO2 y configs. Escritura únicamente en `evidence/` y `tmp/` de este rig.
Los "Verificado" de este informe salen de `tmp/code_audit/probe.py` (+ `probe_utf8.py`, `probe_invalid_mode.py`), que corren con `.venv` y un fixture MO2 aislado en `tmp/code_audit/work/`; no levantaron GUI ni ejecutaron DynDOLOD/TexGen/Synthesis. Sus salidas: `tmp/code_audit/probe_output.json`, `probe_utf8_output.json`, `probe_invalid_mode_output.json`. También se usaron como contraste los probes ya existentes del lead (`evidence/probe_service_output.json` / `probe_readiness_output.json`).

---

## 0. Resumen ejecutivo (para el harness)

- **Sí se puede usar el servicio real de producción** (`DynDOLODPipelineService`) con un `PathResolutionService` real + `PathValidator` y un MO2/game de prueba. Para los métodos de solo lectura (`verificar_etapas_previas`, `verificar_checklist`, `verificar_backend_listo`, `rechazo_si_hay_corrida_en_curso`) las dependencias de escritura (`lock_manager`, `snapshot_manager`, `journal`, `event_bus`) no se tocan: alcanza con `object()`/`None` y `spawn_strategy=None` (se normaliza a `StandaloneDynDOLODSpawnStrategy`, backend local `ok`). Verificado en `tmp/code_audit/probe.py`.
- **Mejor combinación**: servicio real para paridad/checklist/guard; llamada directa a `verificar_etapas_previas_de_lods` + `descubrir_plugins_de_synthesis` + `AlmacenJSON` para la matriz de estados/códigos, D4 y UTF-8 (permite inyectar `almacen`, `perfil`, `game`, `mo2`, `plugins_de_synthesis`).
- **Paridad real**: las dos superficies publican `etapas_faltantes` + `estados_etapas_previas` en sus cortes por guard (verificado: mismos estados desde el mismo servicio). Pero el corte temprano `checklist_temprano` **no** publica ninguno de los dos (la ficha `ETAPAS_PREVIAS` es ⚠️ AVISO, nunca bloquea; el corte ocurre por otro ❌). Sí hay asimetrías reales: el agente no emite `reason/assisted/interaction_mode` en ese corte, no loguea `pipeline_stage/tx_id` en varios caminos y con `interaction_mode` inválido pregunta al operador mientras la GUI no.
- **D4 verificado**: una verificación completa lee el perfil **2 veces** (la foto del verificador y la relectura final de estabilidad dentro de `evaluar_etapa6`), y la etapa 6 recibe **exactamente el mismo dict** que usan 7/8. Etapa 8 usa `modlist_bytes` capturados; `parsear_modlist_bytes` se llama 3 veces con los mismos bytes; nunca `read_enabled_mods`. El escenario TOCTOU está anclado en `tests/test_etapa6_captura_compartida.py`.
- **`SKYRIM_PATH` vacío** → etapa 6 `STALE` + `RAIZ_FALTANTE_ETAPA6` (verificado). **`SKYRIM_PATH` inexistente pero dentro del sandbox** (como lo registra `_construir_raices_sandbox` desde config) → `ETAPA6_SIN_FRESCURA` `MISSING`/`STALE` (verificado: `MISSING`, sin mensaje criollo que apunte a Skyrim). **Inexistente fuera de raíces** → el resolver devuelve `None` → `RAIZ_FALTANTE_ETAPA6`.
- **Logs**: la consola no muestra `pipeline_stage/tx_id`; hay que capturar atributos del `LogRecord` o usar el log JSON. Todos los cortes de la **GUI** tienen 1 WARNING con `pipeline_stage=9`, `tx_id=None` (presente). En el **agente** solo el override aprobado lo tiene; checklist/in-progress no llevan `extra`; sin canal, denegado y backend-no-list **no emiten** registro de etapa.

---

## 1. Construir/instanciar el verificador real

### 1.1 Firmas exactas

`sky_claw/local/tools/dyndolod_service.py:500-515`:
```python
def __init__(
    self, *,
    lock_manager: DistributedLockManager,
    snapshot_manager: FileSnapshotManager,
    journal: OperationJournal,
    path_resolver: PathResolutionService,
    event_bus: CoreEventBus,
    preflight: PreflightService | None = None,
    mo2_profile: str | None = None,
    stage9_coordination: Stage9Coordination | None = None,
    workspace: WorkspaceResuelto | None = None,
    readiness: CapacidadDeReadinessUIA | ReadinessMode | None = None,
    spawn_strategy: DynDOLODSpawnStrategy | None = None,
    desatendido: CapacidadDesatendidaUIA | None = None,
) -> None
```
Atributos que fija y que importan acá: `_path_resolver` (519), `_mo2_profile` (526), `_workspace` (533), `_spawn_strategy = normalize_dyndolod_spawn_strategy(spawn_strategy)` (560), `_data_visibility_domain = resolve_data_visibility_domain(...)` (570), `_corrida_en_curso` (clase, 498), `_runner` perezoso (573).

`sky_claw/local/tools/dyndolod_service.py:698`: `def verificar_etapas_previas(self, *, run_texgen: bool = True) -> EvidenciaDeEtapasPrevias`
`sky_claw/local/tools/dyndolod_service.py:770`: `async def verificar_checklist(self, *, run_texgen: bool = True) -> ChecklistDeEtapa9`
`sky_claw/local/tools/dyndolod_service.py:689`: `async def verificar_backend_listo(self) -> PreflightDeBackend`
`sky_claw/local/tools/dyndolod_service.py:3442`: `def rechazo_si_hay_corrida_en_curso(self, *, interaction_mode: object) -> dict[str, Any] | None`

Verificador puro, `sky_claw/local/validators/etapas_previas_lods.py:546-557`:
```python
def verificar_etapas_previas_de_lods(
    *, plugins_txt, modlist_txt, mods_dir, overwrite_dir,
    plugins_de_synthesis=None, perfil=None, game=None, mo2=None, almacen=None,
) -> EvidenciaDeEtapasPrevias
```
`descubrir_plugins_de_synthesis(*, settings_path=None, profile_identifier=None, carpetas_de_salida=(), usar_cwd=True)` (`:387-393`).
`almacen_por_defecto() -> AlmacenJSON` (`etapa6_testigos.py:989`) = `SystemPaths.runtime_state_dir()/etapa6_testigos.json` = `~/.sky_claw/state/etapa6_testigos.json` (`config.py:184-201`, `etapa6_testigos.py:75`).

### 1.2 Qué usa realmente `verificar_etapas_previas` (`dyndolod_service.py:698-768`)

1. `_plugins_txt_del_perfil_activo()` (`:940-1006`): `data_root = get_mo2_instance_data_root_estricto()`; `perfil = assert_safe_component(get_active_profile())`; candidato `data_root/profiles/<perfil>/plugins.txt`; resuelve y exige que no escape de la raíz de datos; devuelve el path resuelto. Si no hay instancia → `None` (standalone).
2. `data_root` estricto (best-effort → `None`), `mods_dir = get_mo2_mods_path()` (best-effort → `None`).
3. `game = self._leer_del_resolver("get_skyrim_path")` (best-effort → `None`; `_leer_del_resolver` `:883-891` captura `RuntimeError/OSError/ValueError/PathViolationError`).
4. `perfil = plugins_txt.parent`; `modlist_txt = plugins_txt.parent/"modlist.txt"`; `mo2 = data_root`; `overwrite_dir = data_root/"overwrite"`.
5. `SYNTHESIS_PROFILE_IDENTIFIER` o `_mo2_profile` o `resolver.get_active_profile()` → `descubrir_plugins_de_synthesis(profile_identifier=..., carpetas_de_salida=carpetas_de_salida_de_synthesis(data_root, mods_dir), usar_cwd=False)`.
6. `verificar_etapas_previas_de_lods(...)` **sin `almacen`** → adentro usa `almacen_por_defecto()` (`etapas_previas_lods.py:699-717`).
7. `marcar_corrida_parcial(evidencia, run_texgen=run_texgen)`.

Por eso, para el servicio real alcanza con `_path_resolver` + `_mo2_profile` reales; `_data_visibility_domain` no se usa en `verificar_etapas_previas` (sí en `checklist`: `SALIDA_VIEJA` cambia de AVISO a BLOQUEA si `!= "physical"`, `:853-855`). `_workspace` solo lo usa el checklist (`OUTPUT_DEL_PRESET`); con `None` queda `NO_VERIFICABLE`, que no bloquea (`dyndolod_guia.py:19-22`). `_spawn_strategy=None` ⇒ `StandaloneDynDOLODSpawnStrategy` ⇒ `verificar_backend_listo()` = `ok` (`dyndolod_runner.py:2296-2316`).

### 1.3 Receta de construcción (la más fiel sin GUI/supervisor)

```python
from sky_claw.app_context import _construir_raices_sandbox
from sky_claw.app.core.path_resolver import PathResolutionService
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.local.tools.dyndolod_service import DynDOLODPipelineService

roots = _construir_raices_sandbox(mo2_root, install_dir, skyrim_path)  # app_context.py:578-632
resolver = PathResolutionService(PathValidator(roots), profile_name="Default", mo2_install_dir=mo2_root)
svc = DynDOLODPipelineService(
    lock_manager=object(), snapshot_manager=object(), journal=object(),
    path_resolver=resolver, event_bus=object(),
    mo2_profile="Default",           # mismo que el composition root (orchestration_composition.py:272-284)
)
```
- Para que el checklist **no** corte antes del guard, el fixture debe tener `DYNDLOD_EXE`/`TEXGEN_EXE` apuntando a archivos existentes dentro de una raíz del sandbox, fuera del juego, sin `DynDOLOD.esp`/`Occlusion.esp` activos (o `spawn_strategy` físico), sin `SKSE/Plugins/DynDOLOD.dll` en las capas. Verificado: con exes dummy en el fixture, `checklist.listo == True` y `avisos == []`; los 3 estados `COMMITTED_FRESH`.
- `PathResolver` (`Protocol`, `path_resolver.py:454-528`) es insuficiente para el checklist: éste necesita `raices_del_sandbox`, getters `*_raw` y `get_dyndolod_ini_dir`. Usar `PathResolutionService` real (o un doble que implemente todo); **no** `MagicMock` para el camino de paridad.
- El receipt store: `verificar_etapas_previas` usa `almacen_por_defecto()`. Para fixture, en el proceso del harness:
  `etapa6_testigos.almacen_por_defecto = lambda: AlmacenJSON(tmp_store)` (se importa dentro de `verificar_etapas_previas_de_lods:699`, así que el patch de módulo aplica). Alternativa más fiel: `monkeypatch.setattr(SystemPaths, "runtime_state_dir", classmethod(lambda cls: tmp_state))` y sembrar el recibo ahí (así lo aísla `tests/conftest.py:228-257`). Para el probe de solo lectura contra el perfil real, **no** escribir el store real: leer `leer_recibo` es read-only y no crea lockfile (`etapa6_testigos.py:691-705`), o copiar el JSON a `tmp/` y apuntar el patch ahí.
- Evitar `setup_logging()` en el harness: escribe `~/.sky_claw/logs` y resuelve Telegram vía `Config()` (`logging_config.py:572-695`). Capturar con un `logging.Handler` propio sobre el root logger (ver §3.3).
- **Directo vs servicio**: para `REAL` end-to-end usar servicio; para la matriz de códigos/D4/UTF-8, llamar directo al validador con `almacen`, `perfil`, `game`, `mo2`, `plugins_de_synthesis` explícitos (como `tests/test_stage9_motivos_estructurados.py:182-193`).

---

## 2. Perfil activo, `SKYRIM_PATH`, `mods_dir`, `data_root`, `overwrite` en producción

| Dato | Fuente real |
|---|---|
| Perfil activo | `AppContext._resolve_mo2_profile(args)` = `--profile` → `MO2_PROFILE` → `Default`, validado (`app_context.py:296-307`); inyectado en `PathResolutionService(profile_name=active_profile)` (`app_context.py:1864-1868`) y en el servicio (`orchestration_composition.py:272-284`). `resolver_perfil_activo` (`path_resolver.py:34-78`) hace el perfil inyectado mandar sobre `MO2_PROFILE`. El guard usa `_mo2_profile` o `resolver.get_active_profile()` (`dyndolod_service.py:741-746`). |
| `mo2_root` / instalación | `--mo2-root` (default `config.mo2_root` o `C:/MO2Portable`, `__main__.py:534-539`) → `AppContext` `mo2_root`; `MO2_PATH` es el fallback del resolver si no se inyecta (`path_resolver.py:734-756`, `:1197-1211`). `ModOrganizer.ini` portable / `MO2_PATH` de datos / instancia global (`path_resolver.py:292-411`). |
| `data_root` | `resolver.get_mo2_instance_data_root_estricto()` (`path_resolver.py:1277-1292`): `base_directory` del INI o dir del INI (portable), `MO2_PATH` de datos, o instalación si es legacy; propaga `RuntimeError` ante metadata corrupta; `None` si no hay nada. |
| `mods_dir` | `resolver.get_mo2_mods_path()` (`:944-1028`): `MO2_MODS_PATH` → `[Settings] mod_directory` (con `%BASE_DIR%`) → `<instalación>/mods` legacy → `RuntimeError`. En el servicio es best-effort (`:721-724`). |
| `overwrite` | Se deriva en el servicio: `data_root / "overwrite"` (`dyndolod_service.py:762`). No hay getter de overwrite en el resolver. |
| `plugins.txt` / perfil | `_plugins_txt_del_perfil_activo()` (`:940-1006`): `data_root/profiles/<perfil>/plugins.txt`, resuelto y contenido en `data_root`; `perfil = plugins_txt.parent`; `modlist_txt = perfil/modlist.txt`. `plugins_txt` es el mismo archivo que alimenta `-p:`. |
| `SKYRIM_PATH` | `get_skyrim_path()` lee **solo** `os.environ["SKYRIM_PATH"]` validado (`path_resolver.py:1163-1165`). En la GUI, `_bootloader._build_environment_scanner` lee `Config.skyrim_path` y `_hydrate_tool_env_from_snapshot` hace `os.environ.setdefault("SKYRIM_PATH", str(snapshot.skyrim.path))` (`_bootloader.py:150-222`); el scanner solo reporta Skyrim si `SkyrimSE.exe`/`Skyrim.exe` existe (`scanner.py::_find_skyrim`). `MO2_PATH` se hidrata igual desde `snapshot.mo2.path` (`_bootloader.py:213-216`). `AppContext` no escribe `SKYRIM_PATH`; con `SKYCLAW_ISOLATED=1` se apaga la autodetección de la máquina y no persiste config (`app_context.py:1740-1765`, `scanner.py` `_find_skyrim`). |
| Settings de Synthesis | `descubrir_grupos_de_synthesis(..., usar_cwd=False)`: `SYNTHESIS_PIPELINE_SETTINGS` → si no hay, `None` → `("Synthesis.esp",)` (`etapas_previas_lods.py:322-413`). **Nada en `sky_claw/` setea `SYNTHESIS_PIPELINE_SETTINGS`**; el `SynthesisPipelineService` usa `<cwd>/PipelineSettings.json` como fallback (`synthesis_service.py:224-229`). Ver gap G6. |

### 2.1 `SKYRIM_PATH` / `game` en `verificar_etapas_previas` (verificado)

En `verificar_etapas_previas_de_lods`:
- `raices_faltantes` = nombres de `game`/`mo2` que no son `pathlib.Path` (`etapas_previas_lods.py:660-664`).
- Con `perfil` y captura OK, si falta alguna raíz: **no** cae al legado; agrega `RAIZ_FALTANTE_ETAPA6` STALE (`:681-697`), y si el Bashed Patch está deshabilitado agrega además `BASHED_PATCH_NO_HABILITADO` MISSING (el estado 6 queda STALE: "no verificable domina"; `evidencia_desde_motivos` `:224-245`).
- Sin `perfil` (legado) `game`/`mo2` se ignoran y la etapa 6 se conforma con el plugin habilitado.

Casos verificados en `tmp/code_audit/probe_output.json` (fixture con recibo vigente y perfil con 6 FRESH; 7 sin Synthesis para forzar faltante):

| Escenario | `get_skyrim_path()` | Estado 6 | Motivo 6 |
|---|---|---|---|
| `SKYRIM_PATH=""` (env vacío) | `None` | `STALE` | `RAIZ_FALTANTE_ETAPA6` STALE |
| `SKYRIM_PATH` a dir inexistente **registrado como raíz** (como `config.skyrim_path` en `_construir_raices_sandbox`) | `Path` (no existe) | `MISSING`* | `ETAPA6_SIN_FRESCURA` MISSING* |
| `SKYRIM_PATH` a dir inexistente **fuera** de raíces | `None` | `STALE` | `RAIZ_FALTANTE_ETAPA6` STALE |
| `game=None` directo al validador con `perfil` | n/a | `STALE` | `RAIZ_FALTANTE_ETAPA6` STALE |

\* Con un recibo que sí matchee ese `game` (clave `game/Data/…`) y el parche ausente, `evaluar_etapa6` termina en `OSError` y devuelve `STALE` con el mismo `ETAPA6_SIN_FRESCURA` (`stage_readiness.py:226-234`). En ambos casos el texto es *"el recibo, la huella o el SHA-256 del ganador no acreditan frescura para la etapa 9"*: **no** es el mensaje criollo de configuración de Skyrim.
- **Hallazgo G5**: la condición "inexistente" no se trata como raíz faltante si el path está en el sandbox; el RAIZ (con *"revisala en la configuración de Sky-Claw"*) solo sale si el resolver devuelve `None` (vacío, fuera de raíces, symlink inválido, `RuntimeError`).
- El mensaje criollo del operador en el corte por guard es el del guard (`"la etapa 9 … faltan etapas previas (SOP §5.2): <faltantes>. Completalas, o …"`) y el del checklist (`"Faltan pasos anteriores: <faltantes>."` + arreglo `"Elegí «Asistido» …"`), no el de la causa.

---

## 3. Paridad GUI vs agente (camino real)

### 3.1 Orden de decisión y condiciones para llegar al mapa

`GenerateLodsStrategy.execute` (`generate_lods.py:107-161`):
1. `_filter_payload` (solo `preset, run_texgen, create_snapshot, texgen_args, dyndolod_args, interaction_mode`; `:38`).
2. `rechazo_temprano_por_corrida_en_curso` (`:112-118`).
3. Si el modo es un modo válido (`asistido`/ausente → `_pide_modo_asistido`, `desatendido` → `_pide_modo_desatendido`, `:297-315`): `checklist_temprano(self.service, run_texgen=...)`; si `checklist is not None and not checklist.listo` → `_corte_por_checklist` (`:122-124`). **El modo inválido saltea checklist y guards** y va directo a `service.execute`; lo rechaza el servicio (`dyndolod_service.py:1795-1812`).
4. `asistido` → `_guard_de_etapas_previas_del_asistido` (`:129`); `desatendido` → `evidencia_de_etapas_previas(self.service.verificar_etapas_previas)` (`:137`).
5. Si el guard no corta/None → `await self.service.execute(**filtered)` (`:161`).

`GestorDeTrabajosDeLods.iniciar` (`lod_tools.py:238-325`):
1. lock `_lanzamiento`; si hay trabajo vivo → error con `trabajo_id` (`:247-253`).
2. `proveedor` None → `MOTIVO_SIN_SERVICIO` (`:254-256`).
3. `rechazo_temprano_por_corrida_en_curso` (`:259-262`).
4. `checklist_temprano`; si no listo → corte con `checklist`/`guia` (`:265-274`).
5. `_evidencia_de_etapas_previas` (`:275`); si faltan y **no hay aprobador** → corte con `etapas_faltantes` + `estados_etapas_previas` (`:277-286`).
6. Con aprobador: crea `TrabajoDeLods` (estado `esperando_aprobacion` si faltan) y lanza `_correr` en task (`:287-302`); responde YA (`:309-325`). El operador es consultado **después**, dentro de `_correr` (`:331-343`) → `_operador_aprueba_seguir` (`:355-381`).
7. `_correr`: si faltan, primero `verificar_backend_listo()`; si no listo → `_resultado_por_backend_no_listo` (`:185-198`, sin preguntar); luego `_operador_aprueba_seguir`: APROBADA → override + log + `servicio.execute`; cualquier otra → `trabajo.resultado = {success: False, message}` y `_terminar` (`:351-353`). `lods_status`/`estado()` publica el resumen (`TrabajoDeLods.resumen` `:112-145`; `estados_etapas_previas` `:147-156`).

**Condición para que `checklist_temprano` bloquee**: `ChecklistDeEtapa9.listo` = no hay ítems con `Estado.FALLA` + `Severidad.BLOQUEA` (`dyndolod_guia.py:282-290`). En `CATALOGO` (`:121-190`) son BLOQUEA: `DYNDOLOD_ENCONTRADO`, `TEXGEN_ENCONTRADO` (solo si `run_texgen=True`), `HERRAMIENTAS_EN_CARPETA_PERMITIDA`, `HERRAMIENTAS_FUERA_DEL_JUEGO`, `SALIDA_VIEJA_DESACTIVADA` (BLOQUEA solo si la estrategia es no física y hay `DynDOLOD.esp`/`Occlusion.esp` activos, `:466-490`). `ETAPAS_PREVIAS` es **AVISO** (`:164-171`), `OUTPUT_DEL_PRESET` y `DLL_NG_Y_MASTERS` son AVISO. `Estado.NO_VERIFICABLE` nunca bloquea.
→ **Faltar 6/7/8 por sí solo nunca dispara `_corte_por_checklist`**: se llega al guard. Para probar el guard con el servicio real, el checklist debe estar `listo=True` (fixture de §1.3).

### 3.2 Campos que devuelve cada camino (verificado con fixture; `tmp/code_audit/probe_output.json`)

| Camino | Campos devueltos |
|---|---|
| GUI `_corte_por_checklist` (`generate_lods.py:226-240`) | `success=False, message` (técnico), `errors=[message]`, `reason="ChecklistBloqueado"`, `checklist` (`to_dict`), `guia` (criollo), `assisted`, `interaction_mode`. **No** `etapas_faltantes` ni `estados_etapas_previas` (aunque el ítem `etapas_previas` del `checklist` tiene los faltantes en `detalle_tecnico`). |
| Agente corte por checklist (`lod_tools.py:266-274`) | `success=False, message`, `checklist`, `guia`. **No** `reason`, `assisted`, `interaction_mode`, `etapas_faltantes`, `estados_etapas_previas`. |
| GUI asistido — denegado/TIMEOUT/sin canal/canal roto (`:198-223`) | `success=False, message, errors, etapas_faltantes, estados_etapas_previas, confirmacion` (`denegada`/`timeout`/`canal_no_disponible`), `assisted=True, interaction_mode="asistido"`. |
| GUI asistido — backend no listo (`:243-264`) | `success=False, message` (`BACKEND_NOT_READY: …`), `errors, etapas_faltantes, estados_etapas_previas, backend_no_listo, assisted=True, interaction_mode`. |
| GUI asistido — aprobado (`:180-197`) | `None` (sigue a `execute`); WARNING con `SKIPPED_EXPLICIT` y el mapa (ver logs). |
| GUI desatendido — faltan (`:138-160`) | `success=False, message, errors, etapas_faltantes, estados_etapas_previas, assisted=False, interaction_mode="desatendido"`; jamás `SKIPPED_EXPLICIT`. |
| Agente sin canal (`iniciar` `:277-286`) | `success=False, message, etapas_faltantes, estados_etapas_previas`; sin `assisted`/`interaction_mode`/`reason`. |
| Agente `iniciar` con aprobador y faltantes (`:309-325`) | `success=True, estado="esperando_aprobacion", trabajo_id, instrucciones, etapas_faltantes, estados_etapas_previas, avisos` (si checklist tiene avisos). El mapa es el **pre-override**. |
| Agente denegado (post `_correr`) | `estado="fallido"`; `estado()` trae `etapas_faltantes` + `estados_etapas_previas` (sin `SKIPPED_EXPLICIT`); `resultado={success: False, message}` (sin mapa ni `etapas_faltantes` adentro). |
| Agente backend no listo (`_resultado_por_backend_no_listo`) | `success=False, message, errors, etapas_faltantes, estados_etapas_previas, backend_no_listo`; sin `assisted`/`interaction_mode`. |
| Agente aprobado | `estado()` con `estados_etapas_previas` = `SKIPPED_EXPLICIT` en las dependencias bloqueantes; log de override. |
| GUI desatendido con etapas completas / asistido aprobado | llama a `execute` (en el harness, `execute` envenenado). |

El mapa se arma siempre con `estados_para_publicar` (`etapas_previas_lods.py:262-282`): `{"6","7","8"}` siempre presentes; `texgen` = `NOT_APPLICABLE` si `run_texgen=False`; `SKIPPED_EXPLICIT` solo con override aprobado en asistido/remoto. Verificado: `{"6":"MISSING","7":"COMMITTED_FRESH","8":"COMMITTED_FRESH"}` / `{"6":"COMMITTED_FRESH","7":"MISSING","8":"COMMITTED_FRESH"}` idéntico en GUI y agente para el mismo servicio; `run_texgen=False` agrega `"texgen":"NOT_APPLICABLE"` (test `test_stage9_readiness_tipado.py:468-489`).

**Respondiendo la pregunta puntual**: el corte por `checklist_temprano` **no** devuelve `estados_etapas_previas`/`etapas_faltantes`, y no es porque haya otra rama para faltantes de 6–8: los faltantes solos no cortan por checklist (son ⚠️) y llegan al guard, que sí publica ambos. El caso en que el checklist corta **y** faltan 6–8 (hay además un ❌ bloqueante, p.ej. DynDOLOD no encontrado) deja el diagnóstico de etapas solo dentro de `checklist.items[etapas_previas].detalle_tecnico` y del `message`; ninguna superficie publica el mapa tipado. No es una asimetría GUI↔agente en ese punto (ambas carecen), pero sí es un **gap de cobertura**: el ancla AST `test_cada_respuesta_con_etapas_faltantes_publica_su_mapa_tipado` (`test_stage9_readiness_tipado.py:736-749`) solo mira respuestas que publiquen `etapas_faltantes`, y este corte no lo hace (vacío). Verificado con checklist real bloqueante (`DYNDLOD_EXE=""`, `TEXGEN_EXE=""`): GUI keys `success,message,errors,reason,checklist,guia,assisted,interaction_mode`; agente keys `success,message,checklist,guia`; `checklist` y `guia` idénticos.

### 3.3 Logs `pipeline_stage=9` / `tx_id` (verificado con handler sobre `LogRecord`)

`_EXTRA_DE_LA_ETAPA = {"pipeline_stage": 9, "tx_id": None}` (`generate_lods.py:44`, `lod_tools.py:69`). `tx_id=None` es honesto: estos registros ocurren antes de abrir TX; el `tx_id` entero aparece dentro de `execute` tras `begin_transaction` (y en el runner vía `pipeline_tx_id_var`/`correlacion_de_transaccion`, `logging_config.py:61-92`).

| Registro | ¿`pipeline_stage`? | ¿`tx_id`? | Verificado |
|---|---|---|---|
| GUI en curso (`generate_lods.py:117`) | 9 | None | sí |
| GUI checklist (`:229`) | 9 | None | sí |
| GUI desatendido faltan (`:145`) | 9 | None | sí |
| GUI asistido backend no listo (`:251`) | 9 | None | sí |
| GUI asistido denegado/sin canal/canal roto (`:205-211`) | 9 | None (con `exc_info` si el canal lanzó) | sí |
| GUI asistido override aprobado (`:190-196`) | 9 | None | sí |
| Agente override aprobado (`lod_tools.py:366-372`) | 9 | None | sí |
| Agente checklist (`:268`) | **no** | **no** | sí |
| Agente en curso (`:261`) | **no** | **no** | sí |
| Agente sin canal (`:277-286`) | **no hay registro** | — | sí |
| Agente denegado (sin log en `_operador_aprueba_seguir`; solo `_avisar` INFO `"etapa 9 remota: …"` si no hay notificador) | **no** | — | sí (0 WARNING/ERROR) |
| Agente backend no listo (`_resultado_por_backend_no_listo`; solo `_avisar` INFO/notificador) | **no** | — | sí (0 WARNING/ERROR) |
| `execute` checklist bloqueante (`dyndolod_service.py:1849-1853`) | 9 | None | sí (código) |
| `execute` en curso (`:250`) | 9 | None | código |
| `evidencia_de_etapas_previas` si el verificador lanza (`etapas_previas_lods.py:818`) | **no** | **no** | código |
| `checklist_temprano` si la consulta falla (`dyndolod_guia.py:331`) | **no** | **no** | código |
| `preflight_del_backend` si la capability lanza (`dyndolod_runner.py:2176-2182`) | **no** (exención documentada) | sí (`tx_id` del contexto) | código |

**Cómo capturarlos**: la consola (`setup_logging` console handler) no imprime `extra` (`logging_config.py:628-633`); el JSON de archivo sí serializa los extras (o capturar con un `Handler` y leer `record.pipeline_stage`/`record.tx_id`/`vars(record)`). En el probe se usó un handler propio; los resultados están en `probe_output.json`. Evitar `setup_logging` en el harness (escribe en `~/.sky_claw/logs` y consulta `Config()`); si se quiere JSON de archivo, hacerlo con `log_dir` dentro de `tmp/` y `HOME` aislado.

**Asimetría de logging (G2)**: en el camino del agente solo el override aprobado cumple SOP §5 regla 5; el resto de los cortes no emite registro con `pipeline_stage=9`/`tx_id`. Además, el corte por checklist del agente no loguea con `extra`.

### 3.4 Rutas HITL reales y cómo probar la denegación sin ejecutar DynDOLOD

1. **GUI real por dispatcher** (no es `GenerateLodsStrategy.execute` directo): `supervisor.dispatch_tool("generate_lods", payload)` → `build_orchestration_dispatcher` registra la strategy con `ErrorWrapping + DictResultGuard + HitlGateMiddleware` (`tool_dispatcher.py:293-304`; `_destructive_middleware` `:186-205`). El gate llama `prepare_for_approval` **antes** de pedir `tool_execution` (`middleware.py:303-313`, `:362-364`). `prepare_for_approval` (`generate_lods.py:78-105`) verifica: en curso → checklist → backend; **no** verifica etapas previas. Si el operador deniega `tool_execution`, devuelve `{"status":"error","reason":"HITLApprovalDenied","details":…}` (`middleware.py:330-344`) sin ejecutar. Si el checklist/backend/preparación falla, `DynDOLODExecutionError` sube y `ErrorWrappingMiddleware` lo convierte en `{"status":"error","reason":"DynDOLODPipelineExecutionFailed","details":str(exc)}` (`middleware.py:113-124`; ancla `test_dyndolod_preflight_del_backend.py:557-567`). **G3**: en la ruta real GUI, un checklist bloqueante o un backend no listo **no** devuelve el dict estructurado (`checklist`/`guia`/`estados`); llega como `details` textual. Los tests de paridad de `GenerateLodsStrategy.execute` (`test_dyndolod_guia_superficies.py:87-127`) no cubren el dispatcher.
2. **Guard de etapas de la GUI asistida**: `_guard_de_etapas_previas_del_asistido` pide confirmación por `_aprobar_sin_etapas_previas` (`generate_lods.py:163-223`). En producción es `AprobadorDesatendidoHITL(hitl_guard=hitl).aprobar_sin_etapas_previas_asistido` (`orchestration_composition.py:435`), categoría `dyndolod_etapas_previas_asistido` (`dyndolod_desatendido_hitl.py:198-228`); `make_gui_hitl_notify` la estaciona como modal y **nunca** la auto-aprueba (`ritual_runner.py:802-…`; test `test_dyndolod_etapas_previas_asistido.py:69-96`). Denegación/TIMEOUT/canal roto → dict con mapa; no se llama `execute`.
3. **Guard del agente remoto**: `_operador_aprueba_seguir` (`lod_tools.py:355-381`) recibe `AprobadorDesatendidoHITL(...).aprobar_sin_etapas_previas` (`app_context.py:2769-2774`), categoría `dyndolod_desatendido` (`dyndolod_desatendido_hitl.py:171-196`). Denegación → `estado="fallido"`; sin `execute`.
4. **Cómo probarlo sin `execute`**:
   - **Poison execute**: sobre el servicio real, `svc.execute = poison` (async que registra kwargs y devuelve/levanta). Las superficies llaman `service.execute(...)`; el poison demuestra que la denegación no llegó y que la aprobación sí, sin tocar runner/lock/TX. Verificado: `execute_calls` = 0 en denegaciones, 1 en aprobaciones; nunca se ejecutó DynDOLOD.
   - **Aprobadores falsos**: `async def aprobar(faltantes)` que registra y devuelve `ResultadoConfirmacion.DENEGADA` / `TIMEOUT` / `CANAL_NO_DISPONIBLE` / `APROBADA`, o lanza `RuntimeError`/`CancelledError`.
   - **Aprobador real sin Telegram/GUI**: `HITLGuard(timeout=5)` + reemplazar `guard._notify` por un async que llama `await guard.respond(req.request_id, False/True)`; `AprobadorDesatendidoHITL(hitl_guard=guard)`; invocar `aprobar_sin_etapas_previas_asistido(faltantes)` / `aprobar_sin_etapas_previas(faltantes)` (patrón `test_dyndolod_etapas_previas_asistido.py:124-173`).
   - **Backend no listo**: `spawn_strategy` falsa con `data_visibility_domain = "physical"` y `async preflight_backend() -> PreflightDeBackend.bloqueado("motivo")`; el guard asistido/agente corta sin preguntar. Para el "ok" usar `spawn_strategy=None` (real standalone) o `PreflightDeBackend.ok()`.
   - **Gate HITL del dispatcher**: `build_orchestration_dispatcher(crear_dependencias_dispatcher(dyndolod_service=svc), hitl_gate=HitlGateMiddleware(hitl_guard=GuardFalso(Decision.DENIED)))` (helper de tests `tests/_orchestration_dispatcher_dependencies.py`; es el mismo builder de producción) y `await dispatcher.dispatch("generate_lods", payload)`; comprobar `HITLApprovalDenied` y `execute_calls == []`. Para etapas previas vía dispatcher, el guard debe aprobar `tool_execution` y luego la strategy necesita `aprobar_sin_etapas_previas` en `OrchestrationDispatcherDependencies` (el helper de tests no lo recibe; construir/reemplazar ese campo).
   - **`prepare_for_approval` directo**: `await GenerateLodsStrategy(svc, aprobar_sin_etapas_previas=...).prepare_for_approval(payload)`; verifica en curso/checklist/backend y lanza `DynDOLODExecutionError` (ancla `test_dyndolod_guia_superficies.py:75-85`). No ejecuta nada.
   - **En curso**: `svc._corrida_en_curso = True` (atributo de instancia) y restaurar; `rechazo_si_hay_corrida_en_curso` y las dos superficies devuelven rechazo temprano; no requiere corrida real. Alternativa: un `execute` lento envenenado que mantenga el flag? El flag solo lo toca el decorador real; el set manual es el camino de harness.
   - **Cancelación**: `_Aprobador` que lanza `asyncio.CancelledError`; debe propagarse (test `:475-484`).

---

## 4. D4 (#1218): misma captura para 6/7/8, sin relectura TOCTOU

### 4.1 Mecanismo (código)

- `verificar_etapas_previas_de_lods` con `perfil`: captura **una vez** con `stage_readiness.capturar_perfil(perfil)` (`etapas_previas_lods.py:594-621`; `capturar_perfil` lee `plugins.txt` obligatorio, `loadorder.txt`, `modlist.txt` opcionales; `stage_readiness.py:107-115`). Si `plugins_txt != perfil/"plugins.txt"` (p. ej. enlace) no captura y es `CAPTURA_DE_PERFIL_FALLIDA` (`etapas_previas_lods.py:597-611`); si `capturar_perfil` falla, 6/7/8 STALE (`:612-621`, `:667-676`, `:748-756`).
- Etapa 7: desde `captura["plugins.txt"]` con `_plugins_habilitados_de_bytes` (`:638-657`) — sin releer disco.
- Etapa 6: `evaluar_etapa6(..., captura=captura)` (`:698-718`). `evaluar_etapa6` usa `captura` para la comparación de huellas y el load order; la única lectura propia es `capturar_perfil(perfil)` **final** para comparar contra `actual` (estabilidad) (`stage_readiness.py:229-230`); el docstring lo explicita (`:176-185`). Un cambio del perfil entre la foto y la relectura final → `STALE`; una foto de otro perfil → `STALE`; captura mal formada → `STALE` (`:197-240`).
- Etapa 8: `captura["modlist.txt"]` → `parsear_modlist_bytes` (validación) y `hay_cache_de_pasto_visible(..., modlist_bytes=...)` (`etapas_previas_lods.py:757-789`). `None` = ausencia probada, sin fallback a disco (`grass_overlay.py:232-264`); nunca se llama `read_enabled_mods` con `perfil` (`grass_overlay.py:250-264`).
- Chequeo de `modlist_bytes` inválido → `MODLIST_CAPTURADA_INVALIDA` STALE (`etapas_previas_lods.py:760-779`). `plugins.txt` capturado ausente/ilegible → `PLUGINS_TXT_ILEGIBLE` STALE para 6 y 7 (`:288-303`, `:642-653`).
- `evaluar_etapa6` también usa el `captura["modlist.txt"]` para `mods_habilitados` del ganador (`stage_readiness.py:218-219`), así que el overlay de 6 y 8 sale de los mismos bytes.

### 4.2 Instrumentación no invasiva (verificada en `probe_output.json` → `d4`)

Con monkeypatches de proceso (sin tocar repo):
- `stage_readiness.capturar_perfil`: contar llamadas y guardar `id(foto)`/sha de cada archivo. Resultado con perfil completo: **2 llamadas** (verificador y estabilidad), mismo perfil, mismos sha de `plugins.txt`/`modlist.txt`.
- `stage_readiness.evaluar_etapa6`: wrapper que registra `id(kwargs["captura"])`. Resultado: recibe **el mismo objeto** de la 1.ª captura (id 2221419715712) que usó el verificador; misma huella.
- `etapas_previas_lods.hay_cache_de_pasto_visible`: wrapper que registra `modlist_bytes`; resultado: sha de la captura.
- `parsear_modlist_bytes` (el de `etapas_previas_lods` y el de `vfs_attestation`): 3 invocaciones totales (etapa 6, validación de etapa 8, overlay de etapa 8), **todas con el mismo sha** de `modlist.txt`.
- Test existente que prohíbe relectura: `test_stage9_readiness_tipado.py:292-311` monkeypatchea `vfs_attestation.read_enabled_mods` para que explote; `test_stage9_motivos_estructurados.py:493-536` prueba que la etapa 7 sale de la foto y no del disco (dirigido en ambas direcciones); `test_etapas_previas_lods.py` cubre `plugins.txt` enlazado.
- TOCTOU real: patrón de `test_etapa6_captura_compartida.py:60-75` (`_mutar_tras_la_primera_captura`): disco = A, la 1.ª captura lee A y justo después el wrapper escribe B (que es lo que dice el recibo); 7/8 se evalúan sobre A; la 6 debe dar `STALE`. Correrlo para el llamador `verificar_etapas_previas_de_lods` y (si se quiere el censo completo) para `SynthesisPipelineService._readiness_etapa6`. El censo AST que congela los dos únicos llamadores está en `test_etapa6_captura_compartida.py:83-153`; la firma keyword-only de `captura` en `:156-161`.
- ParaTOCTOU "de verdad" en un perfil real sin mutarlo: no se puede inducir el cambio; la evidencia es (a) identidad de la foto + conteo de lecturas, (b) que todas las decisiones usan el mismo sha, y (c) el escenario sintético sobre una **copia** del perfil. No hay escritura en el perfil real.

### 4.3 UTF-8 / CRLF (verificado en `probe_output.json` → `variantes_utf8_crlf` y `probe_utf8_output.json`)

- `plugins.txt` y `loadorder.txt`: `_plugins_habilitados_de_bytes` quita BOM y exige UTF-8 **estricto** de todo el archivo; luego delega en `parse_load_order_bytes` (bytes; corta solo en `\n`, ignora `#`/vacías, `*`=activo; `stage_readiness.py`/`etapas_previas_lods.py:288-303`, `loot/outcome.py:177-196`). `huella_de_captura` quita BOM, normaliza `\r\n`→`\n`, filtra outputs y hashea entradas (`stage_readiness.py:118-156`).
- `modlist.txt`: `parsear_modlist_bytes` decodifica `utf-8-sig` estricto y usa `splitlines()`; `+X` habilitado; `-`/`#`/`*` se ignoran; cualquier otra línea → `VfsAttestationError`; invierte prioridad (`vfs_attestation.py:446-461`). `huella_de_captura` normaliza BOM/CRLF y filtra mods de salida por nombre exacto.
- Resultados: BOM+CRLF en `plugins/loadorder/modlist` → 7 y 8 `COMMITTED_FRESH`; con fixture completo, 6/7/8 `COMMITTED_FRESH`; un recibo sembrado con perfil LF y luego perfil reescrito BOM+CRLF sigue `COMMITTED_FRESH` (misma huella `2b6631…`). O sea, cambios solo de BOM/EOL **no** vuelven STALE (representación; comportamiento intencional por el docstring de `huella_de_captura`). Un `plugins.txt` con UTF-8 inválido → `PLUGINS_TXT_ILEGIBLE` STALE para 6/7; `modlist.txt` con UTF-8 inválido o línea inválida → `MODLIST_CAPTURADA_INVALIDA` STALE para 8. **G7**: un plugin con nombre no-UTF-8 (p. ej. Windows-1252) hace fallar 6/7 por `PLUGINS_TXT_ILEGIBLE` aunque el parser de bytes lo toleraría; verificar bytes reales del perfil.
- Para "reales": copiar los bytes del perfil real a `tmp/` (nunca escribir el original), correr la matriz; si se quiere comprobar el perfil real sin copiar, `capturar_perfil` + hash + estados es solo lectura.

---

## 5. Simular `SKYRIM_PATH` vacío/inexistente de forma reversible sin tocar config real

- **No hace falta tocar `config.toml`**: `get_skyrim_path` lee solo entorno. En el harness (o en un proceso hijo) hacer `os.environ["SKYRIM_PATH"] = ""` (o `del`) y, si se prueba el caso "inexistente dentro del sandbox", registrar el dir en las raíces del `PathValidator` (equivalente a `_construir_raices_sandbox(..., skyrim_path)`) y setear `SKYRIM_PATH` a ese path. Restaurar en `finally` o, mejor, correr cada escenario en subproceso con `env=` (aislamiento total, reversible por construcción). El probe usó mutación en proceso + `try` implícito; es seguro.
- **Aislar el resto**: `HOME`/`USERPROFILE` a `tmp/home`, `TEMP`/`TMP` a `tmp/`, `SKYCLAW_ISOLATED=1`, `cwd` a un dir sin `PipelineSettings.json`, no importar/arrancar `AppContext`, no `setup_logging`, no `Config.save`, no `Config` en general. Con `SKYCLAW_ISOLATED=1` la autodetección de Skyrim/MO2 se apaga y no se persiste config (`app_context.py:1740-1765`; `scanner.py::_find_skyrim`). Si se usa `_construir_raices_sandbox`, importar `app_context` es seguro (no ejecuta `start_full`), como en el probe.
- **`SKYRIM_PATH` se inyecta desde config en el arranque de la GUI** sí, indirectamente: `_bootloader._build_environment_scanner` lee `Config.skyrim_path` → `EnvironmentScanner` → `_hydrate_tool_env_from_snapshot` → `os.environ.setdefault("SKYRIM_PATH", ...)` (`_bootloader.py:150-222`). Requisito: que exista `SkyrimSE.exe`/`Skyrim.exe` en el path; `setdefault` no pisa un env preexistente (un `SKYRIM_PATH=""` preexistente queda vacío). `AppContext` no lo setea. Para el harness, setear el env directamente es equivalente a lo que ve el resolver; no usar el bootloader.
- **Qué esperar** (tabla §2.1): vacío → 6 `STALE` + `RAIZ_FALTANTE_ETAPA6` con texto *"falta la carpeta de Skyrim… (revisala en la configuración de Sky-Claw)"*; si además el Bashed Patch está deshabilitado → también `BASHED_PATCH_NO_HABILITADO` MISSING, estado 6 STALE. `game=None` directo → ídem RAIZ (si `perfil` presente). Inexistente en sandbox → `ETAPA6_SIN_FRESCURA` MISSING/STALE (sin RAIZ). En el guard, el mensaje de más arriba es el de etapas faltantes; el checklist muestra `Faltan pasos anteriores: etapa 6 (Wrye Bash): STALE — falta la carpeta de Skyrim…`.
- `mo2` faltante: `RAIZ_FALTANTE_ETAPA6` nombra *"la carpeta de la instancia de MO2"*; ambas faltantes se unen con " y " (`etapas_previas_lods.py:660-697`).

---

## 6. Riesgos y hallazgos previsibles para la Etapa 2

Ordenados por impacto para el harness:

1. **G1 (paridad/cobertura)**: corte por `checklist_temprano` con ❌ + etapas faltantes no publica `etapas_faltantes`/`estados_etapas_previas` en ninguna superficie; el diagnóstico de 6–8 queda solo en texto dentro de `checklist`/`message`. El ancla AST no lo cubre. Si el harness exige "mismo diagnóstico tipado en todo corte", falla.
2. **G2 (logs/paridad)**: el agente no cumple `pipeline_stage/tx_id` en checklist, en curso, sin canal, denegado y backend-no-list; el checklist del agente tampoco devuelve `reason/assisted/interaction_mode` (la GUI sí). El `test_todo_registro_con_etapa_de_la_strategy_lleva_tx_id` solo cubre `generate_lods.py`, no `lod_tools.py`.
3. **G3 (GUI real)**: por el dispatcher, los cortes de `prepare_for_approval` (checklist, backend, en curso) llegan como `status=error, reason=DynDOLODPipelineExecutionFailed, details=<texto>` (`ErrorWrappingMiddleware`), no como `ChecklistBloqueado`/`checklist`/`guia`/mapa; el agente devuelve dict estructurado. El test de paridad prueba la strategy directa, no `dispatch_tool`. Si el harness valida la GUI real, debe recorrer `build_orchestration_dispatcher` + `HitlGateMiddleware` y esperar esta shape.
4. **G4 (frescura 5→9)**: el guard 6/7/8→9 corre en las superficies **antes** de `execute`, sobre una captura; `execute` no re-evalúa ese guard bajo lock. El `checklist` que `execute` corre sí verifica 6–8, pero `ETAPAS_PREVIAS` es ⚠️ y no bloquea; un cambio de perfil entre la evidencia del guard y el lock (o un llamador directo de `execute`) no corta. Además cada intento hace hasta 3 verificaciones independientes (checklist temprano, evidencia del guard, checklist de `execute`), cada una con su propia foto: dentro de cada una D4 vale, pero el diagnóstico del checklist y el del guard pueden discrepar si el perfil cambia en el medio. Los guards 5→6/5→8 sí tienen doble evaluación (pre-lock + bajo lock, tests `test_stage_readiness_etapa5.py:356-377`); el 9 no. Comparar con `test_guard_5_a_8_reevalua_bajo_lock_y_bloquea_toctou`.
5. **G5 (SKYRIM_PATH)**: configurado a un path inexistente pero dentro de raíces → `ETAPA6_SIN_FRESCURA` (MISSING/STALE) y mensaje no criollo; solo vacío/fuera de raíces da `RAIZ_FALTANTE_ETAPA6`. Si la Etapa 2 espera `RAIZ_FALTANTE` para "inexistente", el resultado real será otro código (la etapa 6 igual queda bloqueante).
6. **G6 (Synthesis)**: `usar_cwd=False` + ausencia de `SYNTHESIS_PIPELINE_SETTINGS` en el wiring productivo → el guard espera `Synthesis.esp` aunque la corrida real de Synthesis use un `PipelineSettings.json` en cwd con grupos propios (o `Profiles` con otro nickname). En el rig no había `PipelineSettings.json` bajo `G:\SkyClaw_R0_Rig_G` (búsqueda de solo lectura); si el rig real de modding lo tiene en otra carpeta, el guard puede dar falso MISSING/STALE. Para el harness: setear `SYNTHESIS_PIPELINE_SETTINGS` explícitamente y probar grupos/splits; para el rig real, confirmar con task 1 dónde corre Synthesis.
7. **G7 (UTF-8)**: `plugins.txt` debe ser UTF-8 estricto para 6/7; nombres no-UTF-8 derivan en `PLUGINS_TXT_ILEGIBLE` STALE. Revisar bytes reales del perfil (los del rig empiezan con `#` ASCII).
8. **G8 (BOM/EOL)**: BOM/CRLF no invalidan 6/5 (normalización). No es fallo, pero el harness no debe esperar `STALE` por cambiar solo EOL/BOM; y la relectura final de `evaluar_etapa6` compara bytes crudos **dentro** de la corrida (un cambio de EOL entre la foto y la relectura sí da STALE).
9. **G9 (modo inválido + faltantes)**: **verificado** (`probe_invalid_mode_output.json`): con `interaction_mode="unattended"` y etapa 7 faltante, la GUI no pregunta (va a `execute`, que rechaza el modo) y el agente **sí** consulta al aprobador, crea un trabajo `esperando_aprobacion`, y si aprueba registra `SKIPPED_EXPLICIT` + intenta `execute` con modo inválido. `iniciar` no valida el modo antes del guard. Asimetría real; el test `test_un_modo_invalido_con_etapas_faltantes_no_le_pregunta_al_operador` solo cubre la GUI.
10. **G10 (backend-no-list del agente)**: `_resultado_por_backend_no_listo` no incluye `assisted`/`interaction_mode` ni log de etapa; la GUI sí los incluye y loguea. El resumen de `lods_status` sí conserva `backend_no_listo` y el mapa.
11. **G11 (menor)**: `checklist` de `checklist_temprano` lee `plugins.txt` por ruta para `SALIDA_VIEJA` (no la captura), y el ítem `etapas_previas` se recalcula en cada verificación; no hay una foto única a través de todo el intento.
12. **G12 (D4 en `SynthesisPipelineService`)**: el censo de llamadores es `verificar_etapas_previas_de_lods` + `_readiness_etapa6`; el segundo usa `almacen_por_defecto` y su propia captura (`synthesis_service.py:935-1000`). Si la Etapa 2 valida D4 para el flujo de Synthesis, replicar el escenario de `test_etapa6_captura_compartida.py:226-252` sobre `_readiness_etapa6`; no es el camino de la etapa 9.

---

## 7. Plan concreto de harness (scripts, funciones, datos)

Todo en `tmp/` (p. ej. `tmp/harness/`), con `HOME`/`TEMP` aislados y `SKYCLAW_ISOLATED=1`; sin GUI, sin `AppContext.start_full`, sin `setup_logging`, sin `execute` real. Dos modos:

### A. Matriz determinista (fixture, sin perfil real)
1. `build_fixture(work)`: MO2 portable (`ModOrganizer.ini` con `[Settings] mod_directory=%BASE_DIR%/mods`), `profiles/Default/{plugins,loadorder,modlist}.txt` (bytes LF), `mods/`, `overwrite/Grass/Tamrielx0001y0002.cgid`, `game/Data/Bashed Patch, 0.esp`, `tools/DynDOLOD/{DynDOLODx64,TexGenx64}.exe` dummy; `AlmacenJSON(work/state/etapa6_testigos.json)`.
2. `seed_receipt(fx)`: `clave_de_testigo` + `guardar` + `_verificar_con_almacen` (patrón tests) → recibo CAS con `captura`.
3. `matrix()`: llamar directo `verificar_etapas_previas_de_lods` con `(perfil, game, mo2, mods_dir, overwrite_dir, almacen, plugins_de_synthesis)` y variantes: plugins sin Bashed / deshabilitado / sin Synthesis; grass ausente / estacional / vacío / en mod deshabilitado; `modlist` inválida; `plugins` inválido; raíces `game=None`/`mo2=None`; `perfil=None` (legado); `plugins_txt != perfil/plugins.txt` (enlace), `captura` fallida por monkeypatch. Registrar `{estados, motivos(codigo,dep,estado,texto), faltantes, completas}` y comparar contra `CodigoDeMotivo`/`CLASIFICACION_DE_MOTIVOS` y la tabla de `test_stage9_motivos_estructurados.py:273-287`.
4. `d4()`: wrappers de §4.2; asserts: capturas=2, `id` de `evaluar_etapa6 == id(captura[0])`, `modlist_bytes` de stage 8 == sha de captura, `parse_modlist` todos iguales, `read_enabled_mods` prohibido (monkeypatch que lanza). TOCTOU sobre copia (`_mutar_tras_la_primera_captura`) → `STALE` para etapa 6 y 7/8 según la foto.
5. `utf8()`: variantes BOM/CRLF/UTF-8 inválida/mods; asserts de §4.3.
6. `skyrim()`: `SKYRIM_PATH=""`; path inexistente registrado en raíces; inexistente fuera de raíces; `game=None` directo; asserts de §2.1.
7. `synthesis()`: `SYNTHESIS_PIPELINE_SETTINGS` a `PipelineSettings.json` en `tmp` (grupos propios, splits en `overwrite`/`mods/Synthesis Output`); `descubrir_plugins_de_synthesis` y estados 7 (`SYNTHESIS_V2_NO_VERIFICABLE`, `SPLITS_*`, `ORDEN_DE_GRUPOS`). `SYNTHESIS_PROFILE_IDENTIFIER` para precedencia.

### B. Paridad/servicio/logs (servicio real; fixture o perfil real en solo lectura)
8. `build_service(fx)`: resolver real (§1.3); `svc = DynDOLODPipelineService(...)`; `etapa6_testigos.almacen_por_defecto = lambda: AlmacenJSON(store)` (o `SystemPaths.runtime_state_dir` a `tmp`); `svc.execute = poison`.
9. `parity()`: con etapas completas → `aprobar` no se llama, `execute` sí (poison). Con una etapa faltante:
   - GUI: `asistido` denegado / timeout / sin canal / canal que lanza / aprobado; `desatendido`; correr `GenerateLodsStrategy(svc, aprobar_sin_etapas_previas=...)`.
   - Agente: `GestorDeTrabajosDeLods(proveedor_de_servicio=lambda: svc, aprobar_sin_etapas_previas=...)`; `iniciar(...)`; esperar `trabajo.tarea`; `gestor.estado()`.
   - Checklist bloqueante: `DYNDLOD_EXE=""`/`TEXGEN_EXE=""` (o una `ChecklistDeEtapa9` inyectada) y repetir GUI/agente; registrar shapes (G1/G2/G3).
   - `run_texgen=False`: `NOT_APPLICABLE` en el mapa y en el checklist.
   - Backend no listo: `spawn_strategy` falsa; repetir; esperar `BACKEND_NOT_READY` y que no se pregunte.
   - En curso: `svc._corrida_en_curso = True`; repetir; restaurar.
   - Modo inválido (`unattended`, `None`, `1`, `"ASISTIDO"`): documentar G9 y congelar el comportamiento actual o marcarlo como xfail.
   - Asserts de paridad: para cada evidencia de faltantes, `set(keys)` de `etapas_faltantes` y `estados_etapas_previas` iguales entre GUI y agente; `estado_de(dep)` consistente con `codigo→estado`; sin `SKIPPED_EXPLICIT` sin override; con override aprobado, `SKIPPED_EXPLICIT` solo en bloqueantes y solo en asistido/remoto.
10. `hitl()`: `HITLGuard` real + `_notify` fake + `AprobadorDesatendidoHITL` para `aprobar_sin_etapas_previas_asistido`/`aprobar_sin_etapas_previas` (APPROVED/DENIED/TIMEOUT/guard None/guard que lanza/CancelledError); `make_gui_hitl_notify` con `auto_approve_getter=lambda: True` para verificar que la categoría `dyndolod_etapas_previas_asistido` no se auto-aprueba y se parkea; `HitlGateMiddleware` + `build_orchestration_dispatcher` con guard falso `DENIED` para `HITLApprovalDenied`; `prepare_for_approval` directo.
11. `logs()`: instalar handler; por cada escenario limpiar y registrar; asserts:
    - GUI: para cada corte (en curso, checklist, desatendido, asistido denegado/sin canal/canal roto, backend, override) exactamente 1 registro WARNING con `pipeline_stage==9` y `tx_id is None`.
    - Agente: override aprobado → 1 registro WARNING stage 9 tx None; documentar como gap los demás (checklist, en curso, sin canal, denegado, backend) y no fallar el harness por eso si el objetivo es medir; o marcar `xfail`/expected-failure.
    - `evidencia_de_etapas_previas` que lanza: el mensaje de falla no lleva stage; verificar que el corte del guard sí.
12. `live_readonly()` (opcional, contra el perfil/instancia real que determine task 1): sin `execute`; `resolver.get_*` y `svc.verificar_etapas_previas()`; comparar con los `expected` de task 1 (los probes del lead ya vieron: `NGIO_Descartable` 6 MISSING, 7 MISSING, 8 COMMITTED_FRESH; `<perfil-real>` 6/7/8 MISSING). Leer recibo real en modo solo lectura **sin** `_verificar_con_almacen`; si se quiere reproducir FRESH, hacerlo solo en fixture. Correr checklist y guard denegado con `aprobar` falso y `execute` poison para capturar el diagnóstico real sin tocar nada.

### Datos a capturar por escenario
`{escenario, perfil, resolved({profile,data_root,mods_dir,overwrite,skyrim,exes}), evidencia{estados,faltantes,motivos}, checklist{listo,bloqueantes,avisos,guia,items}, resultado, execute_calls, aprobar_calls, logs[{logger,level,msg,pipeline_stage,tx_id,exc}], d4{capturas,evaluar,stage8,parse}, timings}` en JSON en `tmp/harness/output/`.

### Reglas de seguridad del harness
- Nunca llamar `DynDOLODPipelineService.execute` real ni `_ensure_runner`/`DynDOLODRunner`; `execute` envenenado desde antes de cualquier escenario.
- Nunca `AppContext.start_full/start_minimal`, bootloader, `setup_logging` con default, `Config.save`, `_verificar_con_almacen` sobre el store real, ni escritura en el perfil/MO2 real. Fixtures siempre bajo `tmp`.
- `PathValidator` y `_construir_raices_sandbox` reales para el fixture (los exes dummy dentro de una raíz); no `MagicMock` para `PathResolutionService` en paridad.
- Subprocesos: `TEMP`/`TMP`/`HOME`/`USERPROFILE` a `tmp`, `SKYCLAW_ISOLATED=1`, `cwd` sin `PipelineSettings.json`; env `SKYRIM_PATH`/`MO2_PATH`/`MO2_PROFILE`/`DYNDLOD_EXE`/`TEXGEN_EXE` explícitos; restaurar/aislar por proceso.
- Verificar que el perfil real no cambió (`sha256` de `plugins/loadorder/modlist` antes/después del live probe) como evidencia de solo lectura.

---

## 8. Evidencia ejecutada en esta auditoría

- `tmp/code_audit/probe.py` / `probe_output.json`: fixture MO2 portable + receipt real; servicio real con `PathResolutionService`; D4 (2 capturas, misma identidad, 3 parseos); guard all-complete, missing-7, denegado/sin canal/aprobado GUI y agente, logs por rama; checklist bloqueante real; `SKYRIM_PATH` vacío/inexistente; variantes UTF-8/CRLF.
- `tmp/code_audit/probe_utf8.py` / `probe_utf8_output.json`: recibo LF vs perfil BOM+CRLF → 6/7/8 FRESH y misma huella.
- `tmp/code_audit/probe_invalid_mode.py` / `probe_invalid_mode_output.json`: asimetría de modo inválido (G9).
- Tests leídos/contrastados: `test_etapas_previas_lods.py`, `test_stage9_readiness_tipado.py`, `test_stage9_motivos_estructurados.py`, `test_etapa6_captura_compartida.py`, `test_dyndolod_etapas_previas_asistido.py`, `test_stage_readiness_huella.py`, `test_stage_readiness_etapa5.py`, `test_dyndolod_guia_superficies.py`, `test_dyndolod_preflight_del_backend.py`, `test_dyndolod_desatendido_remoto.py`.
- Probes previos del lead: `evidence/probe_readiness_output.json` (estados reales de `NGIO_Descartable` y `<perfil-real>`), `evidence/probe_service_output.json` (paridad GUI/agente con el perfil del rig).

**Conclusión**: el harness puede ser fiel y seguro con el servicio real + fixture y, para el rig, un live probe de solo lectura. Los puntos que van a "fallar" contra una expectativa ideal de paridad/logs son G1–G7/G9; conviene fijarlos como observaciones explícitas (con `xfail`/expected-failure o assertions separadas) en vez de ocultarlos, y no tocar código en esta etapa.
