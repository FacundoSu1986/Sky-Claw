# Repetición del MVP asistido de descarga en el rig (2026-12-11)

**Estado:** `DONE_WITH_LIMITATIONS`. El flujo completo pasó de punta a punta. Las limitaciones son del entorno
(Windows, Skyrim) o pendientes anotados, no fallos de Sky-Claw.

**Evidencia:** fuera del repo, en la máquina del operador (`G:\Tests_Agentes\Claude\mvp-repeticion\evidencia`).
Manifiesto `MANIFIESTO_SHA256.txt`, SHA-256
`118243EFF75F1B1027EC8135828CFCEC54B8E9B571CC1B82E437AC0D93F3E6D4`. No se puede auditar desde este repo.

## Contexto

La primera corrida (rig del 2026-12-07, commit `7ade9a21`) quedó cancelada: la descarga no llegó a instalarse,
«Ordenar Mods» no pudo correr LOOT y el arranque necesitó rodeos manuales. De ahí salió un plan de 11 PRs. Esta
repetición valida los arreglos con el exe compilado desde `main` en `c74b7601` (después de #1152).

## Entorno

- Exe de `scripts/build_controlado.py --profile base` (build certificable, 0 bloqueos legales), SHA-256
  `0e59ee37…9005e7`.
- Perfil aislado: `SKYCLAW_ISOLATED=1`, `HOME`/`USERPROFILE`/`LOCALAPPDATA`/`TEMP` propios del rig, y
  `SKY_CLAW_GUI_NO_BROWSER=1`.
- MO2 2.5.2 portable del rig, perfil `Default`, juego en `G:\SkyClaw_R0_Rig_G\skyrim`.
- Mod de prueba: Star Tower Shield (Nexus 202000, un `.esp`).

## Resultado por paso

| Paso | Resultado | PR que lo destrabó |
|---|---|---|
| Puente VFS instalado con el exe | OK | #1150 (P1) |
| GUI sin navegador; LOOT y MO2 detectados; sin mods de ejemplo | OK | #1138, #1132, #1140 |
| Rechazar la descarga no cambia el perfil | OK | #1136 |
| Descarga aprobada, validada con `md5_search`, ruta real visible | OK | #1136 |
| Instalar desde Sky-Claw | OK | #1150 (P19) |
| «Recuperar orden de carga» sobre una reserva trabada a propósito | OK; queda en el log como `CRITICAL` con la evidencia | #1152 (P24) |
| «Ordenar Mods» con MO2 abierto | OK: orden aplicado, testigo fresco, plugins activos preservados | #1152 (P23) |
| Lanzar por SKSE hasta el menú | OK, tras permitir SKSE en Defender (ver abajo) | — |
| El mod carga en el juego | OK: `help "star tower" 4` lista 7 armaduras `FE001xxx` | — |
| `plugins.txt` y `loadorder.txt` reales intactos | OK: fechas del 2/11 y 31/10, previas a la prueba | — |

Comparación de snapshots `03_tras_instalar` → `04_tras_loot`: mods habilitados y archivos en `mods\` idénticos;
cambió el conjunto de plugins activos, porque apareció `Star Tower Shield.esp`. LOOT no activa plugins: lo más
probable es que lo activara MO2 al abrirse, como hace con los plugins nuevos. No se verificó.

## Observaciones del entorno (sin cambio de código)

- **Defender, «acceso controlado a carpetas»:** bloqueó a `skse64_loader.exe` al escribir en Documentos.
  SKSE mostró `SHGetFolderPath … failed (80070005)`. Se resolvió permitiendo SKSE en Defender.
- **Aviso de la Anniversary Edition:** el juego no deja salir sin tocar «Download»; hubo que cerrarlo desde la
  barra de tareas.
- **Preflight de LOOT:** avisa que no pudo detectar la versión de LOOT. Es un aviso conocido y no frena.
- **Log de LOOT:** `Failed to find the style sheet for the "default-light-fusion-windows" theme`. Es cosmético
  y propio de LOOT.

## Hallazgos durante la repetición, ya arreglados

- **P22:** el modal de la cuarentena se cerraba solo cada 2,5 s. Arreglado en #1152.
- **P23:** LOOT con MO2 cerrado dejaba un rollback vetado y la reserva trabada. Arreglado en #1152.
- **P24:** una reserva de load-order pendiente no tenía salida. Arreglado en #1152 con «Recuperar orden de carga».
- **P21:** no había forma de cerrar limpio el exe sin navegador. Arreglado en #1158 con «Cerrar Sky-Claw»; no se
  probó todavía en el rig.

## Pendientes

Anotados con su motivo en `docs/pending_ooda_status.md`, sección «Rig MVP asistido de descarga — pendientes».
