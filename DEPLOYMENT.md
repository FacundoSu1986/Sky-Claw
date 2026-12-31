# Sky-Claw — Deployment & Operations Runbook

> **Audiencia:** operadores y responsables de release.
> **Fuente canónica:** runtime, CI y packaging del árbol actual.
> **Última verificación integral:** 2026-07-26 sobre
> `codex/crash-logging-async-safe` `74bdb8f`.
> **Sincronización CredentialVault/release:** 2026-08-16 sobre `main` `f6d502c`;
> limitada al wiring de secretos y al estado público de `v0.2.4`.

Operational guide for deploying, running and recovering Sky-Claw. For the
quick-start install flow see [QUICKSTART.md](QUICKSTART.md); this document
covers the production/operations gap: configuration, secrets, observability,
failure handling and the pre-flight checklist for a real end-to-end run.

> **Estado:** existen releases publicadas hasta `v0.2.4`. El árbol actual está
> cortado como `[0.3.0]` en el CHANGELOG y se publica al empujar el tag `v0.3.0`. Los cimientos (locks, rollback, redacción,
> SSRF, HITL) son de grado producción; lo que sigue abierto está en
> [Limitaciones conocidas](#9-limitaciones-conocidas).

---

## 1. Requisitos

| Componente | Versión / nota |
|---|---|
| Python | **3.11 – 3.12** (versiones validadas por CI; `pyproject.toml` exige `>=3.11`). |
| OS | Windows 10/11 (target primario; `file_permissions.py` usa DACL de Windows). Linux/WSL2 corre el core async pero no es la plataforma de entrega. |
| MO2 | Mod Organizer 2 instalado y configurado para Skyrim Special Edition. |
| Node.js | Sólo para desplegar el gateway Node opcional en `sky_claw/app/comms/telegram_gateway_node/`; el modo `telegram` de Python usa polling. |
| Red | Salida a Nexus / proveedor LLM. El egress está restringido por allowlist (`config.py:ALLOWED_HOSTS`). |

---

## 2. Instalación y empaquetado

### Ejecución desde fuente (desarrollo / operador)
```bat
build.bat              :: crea .venv\ e instala dependencias
```

### Bridge MO2/USVFS (obligatorio para LOOT productivo)

Instala o actualiza el plugin antes del primer run. El comando no arranca el
daemon ni ejecuta herramientas:

```bat
python -m sky_claw --mode install-vfs-bridge --mo2-root "D:\MO2Portable"
```

Con el build empaquetado:

```bat
SkyClawApp.exe --mode install-vfs-bridge --mo2-root "D:\MO2Portable"
```

El instalador hace staging + swap con rollback y deja el bundle en
`<MO2>\plugins\skyclaw_bridge`. No guarda el token IPC en el plugin: solo fija
el executable del worker, su prefijo y la ruta del descriptor efimero bajo
`~\.sky_claw\vfs_bridge\<instance-id>`. Reinicia MO2 para que cargue un plugin
nuevo. Si el executable de Sky-Claw cambia de ubicacion, reinstala el bridge.

**Instalá y corré Sky-Claw con el mismo perfil de usuario.** El `~` de arriba es
el perfil de Windows (`USERPROFILE`) de quien corre el instalador, y esa ruta
queda fija en `<MO2>\plugins\skyclaw_bridge\bridge_config.json`. El broker
publica el descriptor bajo el perfil de quien corre Sky-Claw. Si el bridge se
instaló con otra cuenta o con otro `USERPROFILE` (un `runas`, un lanzador que
cambia el perfil), el plugin nunca encuentra el descriptor. Al arrancar, el
broker compara las dos rutas. Si difieren, deja las dos en su log y el error de
espera dice que el bridge «se instaló con otro perfil de usuario
(USERPROFILE)». Se arregla reinstalando el bridge desde la misma cuenta y el
mismo `USERPROFILE` con el que corre Sky-Claw, y reabriendo MO2. Si lo que
cambia es el nombre del descriptor, el error dice en cambio que el bridge «es
de otra instancia de MO2»: se instaló con otro `--mo2-root`, y se reinstala
apuntando a esta instancia.

Si la instalación falla, el error dice en qué paso y en qué ruta, con el error
original de Windows. Los bloqueos transitorios de antivirus o del indexador
(`WinError 5`/`32`) se reintentan cinco veces antes de fallar. Si el bridge
anterior no pudo volver a su lugar, el error dice dónde quedó apartado
(`<MO2>\plugins\.skyclaw_bridge.<id>.backup`): renombralo a `skyclaw_bridge`
con MO2 cerrado. Si el bridge nuevo quedó instalado pero no se pudo borrar el
anterior, la instalación termina bien y el log avisa el residuo, que se puede
borrar a mano con MO2 cerrado.

Al iniciar Sky-Claw, el broker publica una sesion owner-only en loopback. El
plugin reconecta cuando el descriptor aparece. Cada ejecucion usa un perfil
explicito y falla cerrada si el bridge no conecta, si el perfil cambia o si no
hay un canary elegible: al menos un archivo de un mod habilitado que no exista
en el `Data` fisico.

Smoke obligatorio en la instalacion real (primero un perfil descartable):

1. Abrir MO2 y confirmar en su log que `Sky-Claw VFS Bridge` cargo.
2. Con MO2 abierto y el daemon Sky-Claw detenido, ejecutar
   `python -m sky_claw --mode vfs-health --mo2-root "D:\MO2Portable"`
   (agregar `--skyrim-path` y `--vfs-profile` si no estan en config). Worker y
   nieto deben ver el mismo canary/hash.
3. Cambiar al perfil incorrecto y comprobar que no se lanza la tool.
4. Ejecutar LOOT con un snapshot conocido, comprobar stdout/stderr, exit code y
   que el load order real corresponde al perfil.
5. Forzar timeout/cancelacion y verificar que `worker_exit` llega antes del
   rollback y que no quedan worker ni nietos.
6. Inyectar un fallo despues de escritura y comparar byte a byte el target
   restaurado.

Si una corrida deja la instancia en cuarentena (el broker perdio la certeza de que
el job termino), no se borran dotfiles a mano: con Sky-Claw cerrado y comprobado en
el Administrador de tareas que no queda ningun proceso del job, correr
`python -m sky_claw --mode vfs-quarantine --mo2-root "D:\MO2Portable"` para ver el
motivo y luego `--vfs-quarantine-action release --vfs-evidence "<que verificaste>"`.

Este smoke no se sustituye por pytest/PyInstaller: depende de la version real
de MO2 y USVFS. La decision completa esta en
[`docs/adr/0007-mo2-broker-usvfs.md`](docs/adr/0007-mo2-broker-usvfs.md).

Lockfiles reproducibles: `requirements.lock` (pip) y `uv.lock` (uv). Para un
entorno bloqueado: `uv sync --locked --extra dev`.

### Binario empaquetado (.exe)
`build.bat` construye el ejecutable vía PyInstaller (`sky_claw.spec`). El binario
arranca en **modo GUI por defecto** (`__main__.py` fija `mode=gui` cuando
`sys.frozen`).

> La release `v0.2.4` publicó `SkyClawApp.exe`, su SBOM y el bundle de firma
> Cosign `SkyClawApp.exe.bundle.json`. Los cambios del árbol actual permanecen
> en `[Unreleased]`; no forman parte de esa release.

---

## 3. Configuración

La config se carga desde **`~/.sky_claw/config.toml`**
(`Config.DEFAULT_CONFIG_FILE`). `Config` combina defaults, TOML y keyring; no
implementa un override genérico `SKY_CLAW_*`. Las variables de rutas que se
enumeran abajo pertenecen a `PathResolver`.

> El asistente interactivo existe en **`local_scripts/scripts/first_run.py`**.
> Corré `python local_scripts/scripts/first_run.py`, editá
> `~/.sky_claw/config.toml` a mano / usá las env vars de abajo.

### Paths de herramientas (excepción Zero-Trust documentada)
`path_resolver.py` es el **único** punto que lee estas variables de entorno
(ver `docs/pending_ooda_status.md` §2.3 — migración a `config.toml` pendiente,
sin fecha); ningún otro módulo debe leerlas directo. Nombres
reales según `sky_claw/app/core/path_resolver.py`:

| Variable de entorno | Uso |
|---|---|
| `SKYRIM_PATH` | Raíz de Skyrim SE (**requerida** para el chain de herramientas) |
| `MO2_PATH` | Instalación de Mod Organizer 2 |
| `MO2_MODS_PATH` / `MO2_PROFILE` | Carpeta de mods / perfil activo de MO2 |
| `XEDIT_PATH` | Ejecutable de xEdit/SSEEdit (**requerida** para dry-run/preview) |
| `LOOT_EXE` | Ejecutable de LOOT |
| `DYNDLOD_EXE` / `TEXGEN_EXE` | DynDOLOD / TexGen |
| `SYNTHESIS_EXE` / `WRYE_BASH_PATH` | Synthesis / Wrye Bash |

Algunos paths también se pueden pasar por **flags de CLI** (distintos de las env
vars, resueltos por argparse, no por `path_resolver`): `--xedit-exe`,
`--install-dir`, `--mo2-root`, `--staging-dir`. Todos los paths pasan por
`PathValidator` (sandbox anti-traversal) antes de cualquier subprocess.

---

## 4. Secretos

**Nunca** en código ni en `config.toml` plano (si aparecen ahí, `Config` los
migra a keyring y los borra del TOML — `config.py:96-102`).

### Secretos de runtime (LLM / Nexus / Telegram) → OS keyring
El bootstrap real lee las credenciales desde el **keyring del SO** bajo el
servicio **`sky_claw`** mediante `Config._load_from_keyring()` (`config.py:67-81`).
Esa sigue siendo la fuente inicial para LLM/Nexus/Telegram. `CredentialVault` no
la sustituye: cuando `SKYCLAW_VAULT_MASTER_KEY` está configurada,
`AppContext.start_full()` provisiona la bóveda, siembra **sólo si falta** la
credencial del provider activo y la inyecta en `LLMRouter`.

Hay dos rutas de cambio de provider y no son equivalentes:

- `AppContext.reload_llm_provider()` es la ruta usada por la configuración viva:
  toma una clave explícita o la lee del keyring y llama `LLMRouter.set_provider()`
  directamente. **No consulta `CredentialVault`.**
- `LLMRouter.reload_provider()` es una API separada, respaldada por la bóveda:
  obtiene la credencial desde `CredentialVault`. En el árbol verificado no se
  observó un caller productivo de esta ruta.

Por lo tanto, sin `SKYCLAW_VAULT_MASTER_KEY` queda `vault=None` y se deshabilita
la ruta **vault-backed** de `LLMRouter.reload_provider()`; el reload por
settings/keyring mediante `AppContext.reload_llm_provider()` puede seguir
funcionando.

| Clave keyring (`service="sky_claw"`) | Uso |
|---|---|
| `llm_api_key` | API key genérica: se usa solo para el proveedor guardado en `llm_provider`, si no tiene la suya |
| `<provider>_api_key` (`anthropic_api_key`, `deepseek_api_key`) | API key específica por proveedor (tiene precedencia) |
| `nexus_api_key` | API de Nexus Mods |
| `telegram_bot_token` | Bot de Telegram |

Cargá cada uno con el wizard (`first_run.py`) o `keyring.set_password("sky_claw", "<clave>", "<valor>")`.

**Proveedores LLM soportados** (`agent/providers.py:create_provider`,
`--provider`, los selectores gráficos y el ops-hub web): **`anthropic`, `deepseek`,
`openai`, `ollama`**. El asistente de consola no ofrece `ollama` mientras siga abierto P6.
El modelo es **provider-scoped**: cada provider tiene su campo
`{provider}_model` en `config.toml` (`anthropic_model`, `deepseek_model`,
`openai_model`, `ollama_model`), y el asistente de consola carga el del que elegís; vacío → el
`DEFAULT_MODEL` del provider (p.ej. `gpt-6-sol` para OpenAI). Así cambiar de
provider nunca arrastra un modelo incompatible. **`ollama` hoy no funciona**: el gateway
de red bloquea `localhost` (pendiente P6 en [`docs/pending_ooda_status.md`](docs/pending_ooda_status.md)). El `llm_model` global es legacy
(se migra al `{provider}_model` activo al cargar). No existe flag `--model` en
la CLI. Si el modelo no está disponible en tu cuenta, la API devuelve un 4xx
claro (se loguea) y elegís otro.

### Token WS — dos flujos distintos
1. **Gateway Node ↔ bridge Python**: el server Node lee `WS_AUTH_TOKEN` de
   `process.env` (`telegram_gateway_node/server.js:98`); el bridge Python lo lee
   de `WS_AUTH_TOKEN` y, si no está, cae a keyring (`frontend_bridge.py:301`).
2. **WS Daemon ↔ NiceGUI (interno)**: `AuthTokenManager` lee/escribe un
   **token-file rotativo** en `~/.sky_claw/tokens/` (`read_token_file(token_dir)`),
   con TTL/rotación. La rotación es del archivo, no del keyring.

### CredentialVault (almacén cifrado, ruta vault-backed del router)
`sky_claw/app/security/credential_vault.py` es un almacén **cifrado con
Fernet**. La clave Fernet se deriva con PBKDF2HMAC desde la master-key y un salt
aleatorio persistido con backup; en el wiring de `AppContext`, el salt efectivo
se guarda bajo `<directorio-del-db>/vault_salt/vault_salt.bin` y su backup es
`vault_salt.bin.backup`. El ciphertext se persiste en SQLite. API `get_secret(name)` /
`set_secret(name, value)`.

El keyring sigue alimentando el bootstrap. Si existe
`SKYCLAW_VAULT_MASTER_KEY`, `AppContext` provisiona la bóveda e inyecta `vault`
en el router; la credencial activa se siembra con semántica
**seed-if-absent**, de modo que una credencial ya rotada en la bóveda no se pisa
con la credencial de bootstrap leída vía Config/keyring. Esa bóveda puede ser
consumida por `LLMRouter.reload_provider()`; la ruta productiva
`AppContext.reload_llm_provider()` usa keyring/clave explícita y
`LLMRouter.set_provider()` en forma independiente.

---

## 5. Modos de ejecución

```bash
python -m sky_claw --mode gui                 # interfaz NiceGUI (default del binario)
python -m sky_claw --mode telegram            # bot HITL desde el celular
python -m sky_claw --mode cli                 # terminal interactiva
python -m sky_claw --mode oneshot "<comando>" # ejecución única (command es POSICIONAL)
python -m sky_claw --mode security "<comando>"# utilidades de seguridad
python -m sky_claw --mode cli -v              # -v / --verbose → logging DEBUG
python -m sky_claw --provider anthropic       # anthropic | deepseek | openai | ollama
```
`command` es un argumento **posicional** (`__main__.py::_parse_args`,
`nargs="?"`) — **no existe `--command`**. El modo Telegram vigente construye
`TelegramPolling`; el gateway Node es una superficie separada y no es
precondición de `_run_telegram()`.

---

## 6. Observabilidad — ¿dónde queda registrado si algo falla?

`setup_logging()` se invoca antes de crear el event loop en todos los modos.
El productor sólo redacta, enriquece y usa `put_nowait()` sobre una cola
acotada; un listener dedicado realiza la apertura, escritura, flush y rotación.
Produce **logs JSON rotativos (10 MB × 5 backups)** bajo
`~/.sky_claw/logs/`, con `correlation_id`, `trace_id`, PID, hilo, rol de proceso
y task por línea. La **redacción de secretos** (API keys, tokens, Bearer, PII y
query-strings) ocurre antes de cruzar al listener.

| Archivo | Contenido |
|---|---|
| `~/.sky_claw/logs/sky_claw.log` | App principal: todos los niveles, incluido `ERROR`. Es el log a mirar primero. |
| `~/.sky_claw/logs/crash.log` | Todos los eventos `ERROR+`, incluidos watcher y seguridad. |
| `~/.sky_claw/logs/watcher.log` | Subsistema `SkyClaw.Watcher`. |
| `~/.sky_claw/logs/watcher_security.log` | Eventos de `SkyClaw.Security`. |
| `~/.sky_claw/logs/workers/vfs-worker-<job_id>.log` | Evidencia y traceback del worker VFS aislado por job. |

La cola principal admite 8192 eventos. Si se satura, los productores nunca
esperan: los eventos `WARNING` y menores pueden perderse y la pérdida se
contabiliza. Un deque de emergencia conserva como máximo 256 eventos
`ERROR/CRITICAL` para reinyección; si también se llena, expulsa el evento
`ERROR/CRITICAL` más antiguo. Un fallo de permisos, disco lleno, apertura o
rotación marca el runtime de logging como degradado y aplica reintentos
espaciados; no se escribe un fallback síncrono desde asyncio ni se propaga el
fallo a la aplicación. Cualquier mecanismo futuro de health-check o
recuperación debe mantener el I/O bloqueante fuera del event loop.
Si Windows bloquea el renombrado de una rotación (`WinError 32/5`), el rollover
se difiere y el listener continúa escribiendo en el archivo base hasta el
siguiente intento.

Garantías relevantes para un run real:
- **Excepciones no manejadas del event loop (incluida GUI)**:
  `install_loop_exception_handler()` se instala en `_main()` y también en el
  bootstrap del loop de NiceGUI. Las tasks creadas por `AppContext._track_task()`
  consumen inmediatamente su excepción y registran nombre, contexto y traceback;
  las tasks huérfanas caen al handler del loop. La cancelación normal no se
  registra como crash.
- **Subprocesos y VFS**: LOOT y xEdit registran los non-zero como `ERROR` con
  `exit_code` y `stderr`. Hasta 64 KiB se conserva completo; para salidas mayores
  se guarda el tail, tamaño original, SHA-256 y `stderr_truncated=true`. Un
  `worker_exit` sin `job_result` queda atribuido al job y tool en el broker.
- **GUI empaquetada**: si `stdout`/`stderr` son `None`, se conectan a adaptadores
  de texto del pipeline con `write()`, `flush()`, `isatty()`, `writable()` y
  `fileno()` compatibles con `TextIOBase`. Ya no se crea el archivo lateral
  `sky_claw_startup.log`. El watchdog registra `gui_watchdog_shutdown` antes de
  solicitar `app.shutdown`; el `finally` exterior drena y cierra el listener
  después de los hooks de NiceGUI y `AppContext.stop()`. El stdout del probe VFS
  sigue reservado exclusivamente para su hash de protocolo.
- **Audit trail en SQLite** (aparte de los logs de texto), en
  `sky_claw/app/db/journal.py`: la tabla `journal_entries` registra cada
  operación con estado `started/completed/failed/rolled_back`; la tabla
  `transactions` agrupa con estado `pending/committed/rolled_back`. El registry
  además anota tareas vía `log_tasks_batch`.
- **Métricas/tracing** (opcional): Prometheus (`prometheus-client`) y OpenTelemetry
  (`OTEL_EXPORTER_OTLP_ENDPOINT`) si se configura un collector.

### Diagnóstico rápido de un fallo
```bash
# correr con DEBUG
python -m sky_claw --mode cli -v
# filtrar errores del log JSON
grep '"level": "ERROR"' ~/.sky_claw/logs/sky_claw.log
Select-String '"level": "ERROR"' "$HOME\.sky_claw\logs\sky_claw.log"
# seguir el hilo de una operación por su correlation_id
grep '<correlation_id>' ~/.sky_claw/logs/sky_claw.log
```

---

## 7. Manejo de fallos y recuperación

| Mecanismo | Comportamiento |
|---|---|
| **Rollback de una operación de `sync_engine`** | **No está conectado en producción:** `AppContext` arma `SyncEngine` sin `rollback_manager`, así que por esta vía nada se deshace solo. Con uno conectado, la operación que falla se deshace con `rollback_manager.undo_operation()`; si no se puede, queda `failed` con el motivo en el log y hay que restaurar el archivo a mano. |
| **Snapshots de archivos** | `SnapshotTransactionLock` crea snapshots **antes** de mutar el VFS; el rollback restaura en orden inverso. Recuperación manual: `snapshot_manager.restore_snapshot()` (API async, no CLI). |
| **Journal de transacciones** | Filas PENDING huérfanas de una sesión previa se barren al arrancar (`journal.sweep_stale_pending()`); `rollback_transaction()` marca ROLLED_BACK. |
| **Locks distribuidos** | TTL con heartbeat (renovación a TTL/3). Si se pierde el lease mid-operación, `LockLeaseLostError` aborta en salida limpia en vez de competir con otro escritor. |
| **Procesos externos huérfanos** | Los runners (xEdit/DynDOLOD/BodySlide/Pandora/Wrye Bash) hacen `kill()` + reap en timeout — no quedan procesos reteniendo handles del VFS/Data. |
| **Shutdown graceful** | `SIGTERM` se traduce a `KeyboardInterrupt` (`__main__.py:178`) → `AppContext.stop()` corre el cleanup y cancela runners. No matar con `kill -9` salvo último recurso. |
| **Gate HITL** | Los handlers y middleware que reciben `HITLGuard` requieren aprobación y fallan cerrados; no es una garantía implícita de toda ruta. |

---

## 8. Pre-flight checklist — primer run end-to-end real

Antes de soltar el agente sobre un Skyrim+MO2 real (idealmente en VM o perfil de
MO2 descartable la primera vez):

- [ ] `~/.sky_claw/config.toml` creado; `SKYRIM_PATH` y `XEDIT_PATH` válidos (los exige el chequeo de paths en runtime), `MO2_PATH` dentro del sandbox.
- [ ] Secretos en **keyring** (`service="sky_claw"`): `llm_api_key` o `<provider>_api_key`; `nexus_api_key`; `telegram_bot_token` si usás Telegram. Esa es la fuente de bootstrap. Si habilitás `SKYCLAW_VAULT_MASTER_KEY`, el provider activo puede sembrarse en `CredentialVault` para la ruta vault-backed de `LLMRouter.reload_provider()`; el reload de configuración viva mediante `AppContext.reload_llm_provider()` sigue usando clave explícita/keyring.
- [ ] Proveedor LLM elegido entre los soportados: `anthropic` / `deepseek` / `openai`. `ollama` se acepta en la config pero hoy no funciona: el gateway bloquea `localhost` (pendiente P6 en [`docs/pending_ooda_status.md`](docs/pending_ooda_status.md)).
- [ ] Suite local en verde: `pytest -q`.
- [ ] Gates: `ruff check sky_claw/ scripts/ tests/`, `ruff format --check sky_claw/ scripts/ tests/` y `mypy sky_claw/ scripts/`.
- [ ] `~/.sky_claw/logs/` escribible; correr con `-v` la primera vez. Si no lo
  está, Sky-Claw debe continuar y el logging queda degradado.
- [ ] Perfil de MO2 respaldado (el rollback cubre operaciones del agente, pero un backup externo es barato).
- [ ] Validar preview y dry-run siguiendo el orden canónico de `sky_claw/local/AGENTS.md` **antes** de un run con mutaciones reales.
- [ ] Tras el run: revisar `~/.sky_claw/logs/crash.log`; en el journal,
  `transactions` con estado `pending`/`rolled_back` (transacción no confirmada)
  y `journal_entries` con estado `failed` (operación caída).

---

## 9. Limitaciones conocidas

Honestidad operativa — esto sigue abierto y conviene saberlo antes de producción:

- **Validación de rig real parcial** — existe evidencia histórica del canary
  brokerizado, pero no cubre todos los runners ni todos los escenarios; ver
  `docs/operations/real_rig_validation.md`.
- **Evidencia de publisher de Windows pendiente** — Cosign no equivale a
  Authenticode. El workflow incluye `Cosign sign-blob`, pero no un paso de
  Authenticode ni `signtool`; esta tarea no inspeccionó la firma PE histórica.
  Los cambios actuales siguen en `[Unreleased]`.
- **Frontera de tipos parcial** — algunos módulos (GUI, agente, db, runners de `local/tools/`, entre otros; la lista es `DEUDA_DE_MYPY`) todavía tienen errores de mypy y callan, cada uno, solo los códigos de su bloque `disable_error_code`; ninguno sale entero sin type-check, y el resto del árbol, y todo módulo nuevo, pasa por mypy con los flags estrictos. mypy (2.5.0) y ruff (0.15.11) están fijados en una versión exacta, igual en CI, `uv.lock` y pre-commit. Anclas: `tests/test_mypy_exencion_explicita.py` y `tests/test_gates_version_fijada.py`.
- **Estado vivo** — consultar `docs/pending_ooda_status.md` y reverificar cada
  ítem contra el árbol actual; un roadmap o auditoría fechada no sustituye esa
  comprobación.

---

## 10. Proceso de Release y Empaquetado Final

Workflow estándar para publicar una nueva versión de Sky-Claw. El empaquetado se realiza con PyInstaller usando el spec `sky_claw.spec` (que autoderiva el `VERSIONINFO` de la versión del paquete en `pyproject.toml`).

> **Estado actual:** GitHub contiene releases publicadas hasta `v0.2.4`; el
> árbol actual está cortado como `[0.3.0]` en el CHANGELOG y se publica al
> empujar el tag `v0.3.0` (los cambios posteriores van a `[Unreleased]`). El pipeline de publicación
> en `.github/workflows/release.yml` fue reactivado en `PR-LIC-07` (cerrando
> `RELEASE_PUBLICATION_HOLD`): ejecuta `scripts/build_controlado.py` para los
> perfiles `base` y `native-parallax`, exige el gate técnico y legal
> (`technical_build_valid=True`, `legal_gate_passed=True`, `legal_blockers=[]`),
> genera y verifica el zip acompañante de fuentes copyleft
> (`SkyClawApp-<ver>-<profile>-compliance-sources.zip`), firma con Cosign
> keyless (OIDC) tanto los ejecutables como los zips de fuentes, y publica en
> GitHub Releases únicamente ante `push` de tags `v*`. `workflow_dispatch`
> corre el pipeline completo como dry-run sin publicar release público.
> `.github/workflows/ci.yml` mantiene suspendida la subida pública del `.exe`.

> **Límites de la evidencia histórica:** lo que se sabe de `v0.2.4` sigue
> acotado a lo que publicó el workflow. Esta documentación
> no verificó criptográficamente el bundle publicado,
> no hizo cold boot de `SkyClawApp.exe` ni inspeccionó de forma independiente la
> firma PE/Authenticode del artefacto histórico. Que la release exista y haya
> adjuntado su SBOM y su `SkyClawApp.exe.bundle.json` no sustituye esos smokes.

### 10.1 Checklist de Release

Antes de invocar el empaquetado, **todos** los gates de CI deben estar en verde y la pre-flight checklist (§8) validada en una instalación real:

1.  **Verificar versión del paquete:** Bump de `version` en `pyproject.toml` (semver: `MAJOR.MINOR.PATCH`).
2.  **Actualizar CHANGELOG:** Mover los cambios de `[Unreleased]` a la nueva sección de versión con fecha.
3.  **Gates locales:**
    - `ruff check sky_claw/ scripts/ tests/` (sin errores).
    - `ruff format --check sky_claw/ scripts/ tests/`.
    - `mypy sky_claw/ scripts/` (bloqueante).
    - `pytest --cov=sky_claw --cov=scripts --cov-fail-under=60 tests/`.
4.  **Smoke del VFS Bridge:** Ejecutar el flujo de la sección §2 (Bridge MO2/USVFS) en un perfil descartable para confirmar que el bridge funciona con el binario empaquetado.

### 10.2 Empaquetado con PyInstaller

El script `build.bat` orquesta la construcción del entorno y el binario. Para invocar PyInstaller directamente (debug):

```bash
# Asegurar venv activo y dependencias instaladas
pyinstaller sky_claw.spec --noconfirm --clean
```

El binario resultante se deposita en `dist/SkyClawApp/` (o equivalente según el spec). Después de compilar, ejecutar el smoke sin instalarlo:

```bash
python scripts/smoke_frozen_executable.py dist/SkyClawApp.exe
```

CI lo corre antes de dar por válido el build; la receta de release lo ejecuta
vía `scripts/build_controlado.py` antes del gate legal, el empaquetado de
fuentes copyleft, la firma Cosign y la publicación. El `.spec` maneja:
- Inclusión de assets (plantillas, recursos estáticos de NiceGUI).
- Autoderivación del `VERSIONINFO` de Windows desde `pyproject.toml`.
- Hidden imports de dependencias dinámicas (ej. plugins de Pydantic).

### 10.3 Post-Build y Validación

Tras generar el `.exe`:

1.  **Arranque en modo GUI:** Ejecutar `SkyClawApp.exe` en una máquina limpia (sin Python instalado). Debe arrancar en modo GUI por defecto (`sys.frozen`).
2.  **Arranque en modo CLI:** Probar `SkyClawApp.exe --mode cli -v` para verificar logs y que el handler de excepciones del loop funciona.
3.  **Validación de Bridge:** Correr `SkyClawApp.exe --mode install-vfs-bridge --mo2-root "D:\MO2Portable"` y validar el smoke de §2.
4.  **Artifact Tagging:** antes de cortar un tag, se recomienda ejecutar un
    dry-run mediante `workflow_dispatch` en `.github/workflows/release.yml`
    (verifica ambos perfiles sin publicar release). Luego, sustituir `<version>`
    por la versión SemVer declarada, crear el tag
    (`git tag -a "v<version>" -m "Release v<version>"`) y pushearlo
    (`git push origin "v<version>"`). El push del tag dispara
    `.github/workflows/release.yml`, que publica los ejecutables (`base` y
    `native-parallax`), sus SBOMs SPDX, los zips de fuentes copyleft
    (`-compliance-sources.zip`) y los bundles Cosign en GitHub Releases. Los
    comandos con `<version>` son plantillas, no deben ejecutarse literalmente.

> **Firmas distintas:** Cosign no equivale a Authenticode. El workflow firma el
> blob y publica el material en `SkyClawApp.exe.bundle.json`, pero no incluye un
> paso de Authenticode ni `signtool`. Esta tarea no inspeccionó la firma PE del
> artefacto histórico; la identidad de publisher y SmartScreen permanecen sin
> verificación independiente.

La separación entre operación diaria, observabilidad, recuperación, release y
smoke real se mantiene en [docs/operations](docs/operations/README.md).