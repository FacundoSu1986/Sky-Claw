# Diseño del handler `wrye_bash` en el bridge MO2/USVFS

**Estado:** **diseño, no implementado**. El bridge no se modificó.
**Fecha:** 2026-11-07.
**Base:** `research/etapa6-headless-wb`; sidecar GPL-3 v315.
**Precondición bloqueante:** F3/H-7 (MO2 descartable abierto por el operador) y
validación USVFS. Sin eso no se implementa ni se prueba en vivo.

## 1. Por qué un validador propio

`vfs_worker._validate_session_launch` es específico de TexGen/DynDOLOD:
exige un game mode (`-sse`/`-tes5vr`), `-d:`/`-p:`/`-m:`/`-o:` y compara el
output con `job.mutation_targets`. **No sirve para el sidecar**: el sidecar no
recibe switches de xEdit ni un output root; recibe un manifiesto JSON y un
result JSON. Agregar `wrye_bash` a `ALLOWED_VFS_SESSION_TOOL_IDS` sin un
validador propio sería una puerta para argumentos no cerrados.

## 2. Contrato propuesto

- `tool_id`: `wrye_bash`.
- Ejecutable: **sidecar congelado** (`SkyClawWBSidecar.exe`, nombre exacto),
  nunca `Wrye Bash.exe` GUI.
- Payload cerrado (sin `argv` libre):
  ```
  {
    "executable": "<absoluto, basename exacto>",
    "cwd": "<absoluto, real, no symlink>",
    "manifest_path": "<absoluto dentro del job>",
    "result_path": "<absoluto dentro del job, no existente>",
    "expected_plugins": ["...", ...]   # opcional, evidencia de load order
  }
  ```
- El bridge construye internamente el argv exacto:
  `[exe, "--manifest", manifest_path, "--result", result_path]`.
- `mutation_targets` declarados por el job: artefacto esperado, `plugins.txt`
  del perfil y, si aplica, `local_appdata` de la sesión.
- El manifiesto se valida de nuevo en el sidecar (fuentes existentes, tags,
  patch_name `Bashed Patch*`); el bridge no confía en el payload.

## 3. Validador propuesto (`_validate_wrye_bash_session_launch`)

1. `tool_id == "wrye_bash"`; pertenece a `ALLOWED_VFS_SESSION_TOOL_IDS`.
2. `executable` absoluto, basename exacto, archivo real, no symlink.
3. `cwd` absoluto, directorio real, no symlink.
4. `manifest_path` y `result_path` absolutos, dentro del `jobs_root` del job,
   sin `..`, sin symlink; `result_path` no debe existir todavía.
5. Payload sin claves extra; sin argv/command/env/script.
6. `expected_plugins`, si existe, debe ser lista de strings y coincidir con la
   evidencia del load order del job.
7. `mutation_targets` debe incluir el artefacto y, si el manifiesto activa,
   el `plugins.txt` declarado; ningún target fuera del perfil/Data permitido.
8. No fallback a subprocess directo ni a la GUI de Wrye Bash.

## 4. Handler

- Corre el sidecar con `run_brokered_process` bajo USVFS, captura exit code,
  stdout/stderr acotados y el árbol de procesos (Job Object).
- No interpreta `success=true` por sí solo: el resultado del proceso es
  **entrada** para la verificación independiente de Sky-Claw:
  - leer `result.json` con schema cerrado;
  - verificar artefacto (TES4, masters, grupos LVLI/LVLN, hash/size);
  - comparar `mutation_targets` con la evidencia;
  - recién entonces activar/proponer el diff.
- Timeout y cancelación: matar el árbol completo; si la terminación es
  desconocida, **no rollback** y cuarentena del perfil/job.
- Activación: fuera del bridge, con `ProfileSandbox`/journal de Sky-Claw y
  lock compartido; el bridge solo aporta evidencia del proceso.

## 5. Tests adversariales obligatorios

- `argv` libre/command/env/script ⇒ rechazo.
- `executable` con basename incorrecto, symlink o fuera del root ⇒ rechazo.
- `manifest_path` con `..`, symlink o fuera del job ⇒ rechazo.
- `result_path` existente o fuera del job ⇒ rechazo.
- `mutation_targets` faltante o fuera del perfil ⇒ rechazo.
- Sidecar exit 0 con artefacto inválido ⇒ Sky-Claw debe fallar, no activar.
- Timeout ⇒ kill tree, sin activación, cuarentena si terminación desconocida.
- Proceso hijo huérfano ⇒ falla cerrada.
- No regresión para `texgen`/`dyndolod`/`loot_sort`/`health`.

## 6. Estado y límites

- No se modificó `vfs_contracts.py`, `vfs_worker.py` ni `brokered_*`.
- No hay prueba en vivo: MO2/USVFS no está validado (F3/H-7).
- No hay activación productiva ni feature flag; ADR 0016 sigue vigente.
- Implementar recién cuando exista una MO2 descartable abierta por el operador
  y el sidecar congelado; sin eso el dictamen del bridge sigue **BLOQUEADO**.
