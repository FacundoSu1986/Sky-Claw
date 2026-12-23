# Diagnóstico inicial — Wrye Bash desatendido (sidecar) para Sky-Claw

**Audiencia:** ingeniería / revisión arquitectónica.
**Estado:** **diagnóstico inicial**. No hay implementación de sidecar ni integración.
**Fecha:** 2026-11-07.
**Base:** rama `research/etapa6-headless-wb`, worktree
`E:\Skyclaw_Main_Sync\.worktrees\etapa6-headless-spike`, HEAD `7e39f610`
(13 commits sobre `origin/main`; `origin/main` avanzó 2 commits; sin push).
**Alcance:** verificación de premisas, upstream Wrye Bash, viabilidad del bridge MO2/USVFS.
**Fuentes canónicas:** ADR 0016, ADR 0018, `final-report.md` del spike 2026-11-07,
código del bridge y evidencia del sandbox. Este diagnóstico no reemplaza esos documentos.

## 1. Objetivo y restricciones

Construcción **desatendida** del Bashed Patch de Wrye Bash, **solo Leveled Lists**
(ADR 0001/SOP), sin RPA por coordenadas ni `Shift+F10` en la solución final, sin
modificar la instalación real de Skyrim ni perfiles de producción, manteniendo la
etapa asistida de ADR 0016 como fallback. Sky-Claw MIT; código derivado de WB
separado bajo GPL-3; no implementar otro motor de merge.

## 2. Documentos locales verificados

Existen y coinciden con el estado de la rama:

- `docs/adr/0016-etapa-6-wrye-bash-asistida.md` — decisión operativa vigente.
- `docs/adr/0020-etapa-6-desatendida-headless.md` — Propuesta; A completo descartado,
  A estrecho candidato, B largo plazo; no implementar todavía.
- `docs/validation/2026-11-07_etapa6_headless_wb_spike/final-report.md` — evidencia
  del spike (headless dev, seed, UIA, known-folder, límites).
- `sky_claw/local/tools/wrye_bash_headless.py` + `tests/test_wrye_bash_headless_build.py`
  — contrato del build headless endurecido (62 tests, 1 skip).

## 3. Upstream Wrye Bash (2026-11-07)

Repositorio: https://github.com/wrye-bash/wrye-bash.git

- **`v315`** es tag y `origin/master` (`9b3e1c57`, 2026-09-14). No incluye
  `patcher/patch_cli.py` ni `--build-bashed-patch`.
- **`e9439a34`** (“Add command line Bashed Patch build”) **no está mergeado**:
  3 archivos, +258 líneas (`barg.py`, `bash.py`, `patcher/patch_cli.py`). Es la base
  del prototipo que corre en el sandbox.
- Issue **#600** (2021, abierto): “Headless mode”; lista el trabajo de boot/init y
  confirma que el objetivo es operar sin importar las librerías GUI.
- Issue **#750** (2026-07-18, abierto): “Headless Bashed Patch builds”; plan explícito:
  `config_patchers.py`, `patcher_types`, separar `gui_patchers.py` y construir sin
  importar GUI. Menciona `ut-750-patcher-config-hierarchy` como primeros pasos.
- Ramas remotas relevantes:
  - `origin/ut-750-patcher-config-hierarchy`: agrega `config_patchers.py`,
    `PatchBuilder`, `HeadlessProgress`, `--build-bashed-patch` y
    `_run_bashed_patch_cli` (construye con `bosh.init_stores` + `PatchBuilder.build_patch()`).
  - `origin/ut-750-III-boot`: refactors de boot/arranque sin wx (game detection,
    single-instance, init order, `HeadlessProgress`).
  - **Ninguna de las dos es descendiente de `v315`** (`v315` no es ancestro; base
    divergente). Para un sidecar 315 hay que **rebasear/mergear** esas ramas sobre
    `v315` o portar los commits; no alcanza con “usar la rama”.
- El `patch_cli.py` del prototipo importa `basher.constants`, `basher.gui_patchers` y
  `basher.patcher_dialog`; el trabajo de `ut-750` va en dirección a quitarlos, pero
  no está terminado ni mergeado.

**Conclusión upstream:** el camino sidecar es el correcto, y hay trabajo upstream
aprovechable (`ut-750-*`), pero **no existe hoy una base mergeada y estable en 315**.
Hay que portar y mantener.

## 4. Bridge MO2/USVFS — verificación intentada

Estado real del sandbox:

- Bridge instalado en `C:\SkyClaw_Spike_Sandbox\mo2-install\plugins\skyclaw_bridge\`;
  `bridge_config.json` apunta a un worker `SkyClawApp.exe` existente y a un descriptor
  bajo `C:\Users\<operador>\.sky_claw\vfs_bridge\mo2-d2847a8ef70134fd\...`.
- **El descriptor no existe** (se crea cuando arranca el broker). Los logs del sandbox
  muestran reconexiones a una ruta con **`C:\Users\USERNAME\...` literal**, señal de
  una instalación/configuración previa inconsistente.
- Se intentó `SkyClawApp.exe --mode vfs-health --mo2-root <sandbox> --skyrim-path
  <sandbox> --vfs-profile Etapa6Smoke`. El comando **quedó colgado >240 s**, se movió a
  background, se canceló y se mató únicamente los `SkyClawApp` lanzados.
- La instancia MO2 sandbox **no quedó abierta/inyectable** al lanzarla desde shell no
  interactivo; el único MO2 vivo era una instancia de **producción** en
  `E:\Sectores\Sector_Skyclaw_evidencia\Modding\ModOrganizer...`, que **no se tocó**.
- **F3/H-7 sigue vigente:** MO2 lanzado por un proceso no interactivo no inyecta USVFS;
  el operador debe abrirlo desde el Explorador. Sin ese paso no hay forma válida de
  verificar `launch_worker`/USVFS en este entorno.

**Conclusión bridge:** **BLOQUEADO / NO VERIFICADO** para integración. No se enviaron
comandos a la instancia de producción y no se creó descriptor. Cualquier avance de
integración queda detenido hasta que el operador abra una instancia MO2 descartable
desde el Explorador y se repita `vfs-health`.

## 5. Seguridad y efectos observados

- `plugins.txt` real: **75 B, mtime 2026-11-02, sha `967DB8C8…`**, sin cambios.
- `Documents` real: hay escrituras de SKSE/Skyrim a las 20:21 (juego/producción
  abierta), **no atribuibles a este probe**: no se creó descriptor, no se ejecutó
  Wrye Bash y no se enviaron comandos al bridge de producción.
- Solo se terminaron procesos `SkyClawApp` del worktree `vfs-bridge-robusto`; el MO2 de
  producción sigue abierto y no fue intervenido.
- El sandbox de Wrye Bash quedó restaurado de las pruebas previas (`Bashed Patch, 0.esp`
  15 197 B, sha `040D468E…`).

## 6. Alternativas y próximo paso

1. **Sidecar GPL-3 offline (no integración):** trabajar en un workspace GPL separado
   fuera del repo MIT, sobre **v315 + port/merge de `ut-750-*` + CLI prototipo**;
   separar init/config/build/errores de GUI; salida estructurada; tests nativos.
   Avanza sin bridge y sin producción.
2. **Bridge cuando haya MO2 descartable:** el operador abre una instancia sandbox desde
   el Explorador; se corre `vfs-health`; si pasa, se registra `wrye_bash` como tool GUI
   allowlisted (tool id + familia de ejecutable + handler + cliente runner + mutation
   targets/attestation/tests), no argv arbitrario.
3. **Upstream:** coordinar #750/ut-750 para no duplicar; mantener el port como fork GPL
   separado y pinneado a 315.
4. **MCP:** descartado como solución; es una capa de exposición al agente, no ejecuta WB.

## 7. Dictamen de esta ronda

- **Integración bridge/USVFS: BLOQUEADA** por F3/H-7 (requiere MO2 descartable abierto
  por el operador).
- **Sidecar y paridad GUI/sidecar: NO VERIFICADOS** (no implementados aún).
- **Dictamen global: NO VERIFICADO.** No hay `APTO`; no se reemplaza el fallback
  asistido de ADR 0016.

## 8. Evidencia

- Logs MO2 sandbox: `C:\SkyClaw_Spike_Sandbox\mo2-install\logs\mo_interface.log`
  (reconexión a descriptor `...USERNAME...` inexistente).
- Bridge instalado: `C:\SkyClaw_Spike_Sandbox\mo2-install\plugins\skyclaw_bridge\`.
- WB clone/ramas: `C:\SkyClaw_Spike_Sandbox\spike-headless-wb\wrye-bash`
  (`v315`, `e9439a34`, `origin/ut-750-*`).
- Intento `vfs-health`: comando en la sesión; sin descriptor creado; job cancelado.
- Documentos locales citados en §2.

## 9. Correcciones ronda 3 (2026-11-07)

- **C1:** el commit `e9439a34e30dfe11f49b78709d4a83e42541f201` existe y fue
  inspeccionado (`barg.py`, `bash.py`, `patcher/patch_cli.py`; +258 líneas). No está
  mergeado en `v315`; el sidecar usa `ut-750-patcher-config-hierarchy` + v315, no un
  cherry-pick. Ver `03-paquete-cli-e1-e2.md`.
- **C2:** el bridge tiene allowlist de sesiones, pero `_validate_session_launch` es
  específico de TexGen/DynDOLOD (`-sse`, `-d:`, `-p:`, `-m:`, `-o:`). Agregar
  `wrye_bash` exige validador y handler propios, no solo allowlist. No se modificó
  el bridge.
