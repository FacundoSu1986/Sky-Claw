# Desvíos del rig (para final-report.md)

- D-01 (2026-12-12, antes de L0): `preparar_lab.ps1` copió `mo2\plugins\skyclaw_bridge` de r0_loot_2b: el
  `/XD "plugins\skyclaw_bridge"` de robocopy no matchea rutas relativas. Se apartó a
  `_desvios\skyclaw_bridge_copiado_de_r0_loot_2b` (sin borrar) antes de L0. Sin efecto en la medición: L0
  reinstala desde el exe candidato y exige digest de la fuente == instalado y `worker_executable` == exe del lab.
- D-02 (2026-12-12, antes de L0): el primer arranque del trazador falló sin dejar archivo porque `trace\` no
  existía (el StreamWriter no crea la carpeta). Se creó `trace\`, `cases\` y `logs\` en el paquete y el operador
  relanzó el trazador. Ningún script sellado cambió.
- D-03 (2026-12-12 12:05–12:42): la serie L1 `A01` (6 corridas, l1-A01-01..06) falló en `precondition_failed`
  (cutover de orden de carga no provisionado en el HOME nuevo del lab; LOOT nunca se lanzó). Corrida inválida de
  preparación, no medición: el operador la cortó. Se provisionó con el exe candidato
  (`--mode load-order-cutover --cutover-action provision`, logs en `logs\cutover-*.txt`) y la serie se repite como
  `A02`. Los JSON de A01 se conservan en `cases\` y el análisis los debe excluir como inválidos de preparación.
- D-04 (2026-12-12 12:43–13:14): al cortar el host de A01 quedó un lock huérfano y la instancia entró en cuarentena
  (fail-closed correcto). La serie `A02` no arrancó ninguna corrida (`CUARENTENA: el driver no la libera`) y su
  proceso quedó colgado tras la excepción; se cerró a mano. Verificado sin LOOT/SkyClawApp/drivers vivos, se liberó
  con `--mode vfs-quarantine --vfs-quarantine-action release --vfs-evidence …` (log `logs\cuarentena-release-1.txt`).
  El README decía `vfs-quarantine release` (posicional), que el CLI rechaza: corregir el README. La serie se repite
  como `A03`.
- D-05: L2 no discriminó (el userlist cíclico no colgó a LOOT 0.29.2: `outcome=no_change` en segundos). Determinista,
  no se repite: el camino de timeout queda SIN medir. El corte forzado lo cubren L3 y L4.
- D-06: l1-A03-02 y su primera repetición dieron INCONCLUSO por huecos de latido del trazador (5–12 s, 7 en ~1 h, con
  carga). Segunda repetición (A03R2) PASS. Dentro del máximo de 2 repeticiones de §6.
- D-07: el cierre `cierre-A01` dio `precondition_failed` por la reserva de load-order que dejó L4 (veto de rollback,
  contrato R8). Recuperación: `plugins.txt`/`loadorder.txt` idénticos al origen; `reservation-release` con evidencia;
  `cierre-A02` success. README: agregar este paso y usar `--vfs-quarantine-action release`.
