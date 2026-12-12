# Informe final — Contención de LOOT brokered en el Job Object del worker (rig 2026-12-12)

**Estado: `DONE_WITH_LIMITATIONS`. Auditor independiente: `APTO_CON_LIMITACIONES`, sin 🔴 ([informe](INFORME_AUDITOR_INDEPENDIENTE.md)).**

`LOOT.exe` corrió dentro del Job de la corrida y murió con él en todos los casos que se pudieron medir: corrida
normal (L1, 10/10), worker matado con LOOT vivo (L3) y MO2 matado con LOOT vivo (L4). El caso del timeout del broker
(L2) **no discriminó** y queda **sin medir** (D-05). El preregistro pide que pasen todos los casos, así que este
informe **no** habilita por sí solo cerrar el 🟡 «LOOT brokered sin barrera»: la decisión es del propietario, con el
dictamen del auditor.

## 1. Identidad

| Pieza | Valor |
|---|---|
| Commit medido | `f1cdf04c` (`origin/main`, squash de #1164) |
| Exe | `SkyClawApp.exe`, SHA-256 `478cea8a2597610bcd3a63817168b380066f4b9ae14c3a53de4ef975fcceacfe`, 56590123 bytes. BUILD_RC=0, smoke rc=0 (`build/`) |
| Preregistro | sellado antes de L0; `PREREGISTRO.md.sha256` = `bb89f0e3…0404` (verificado `OK` en el checkout del rig) |
| Host | `.venv` de `.worktrees/rig-loot-contencion`; `sky_claw.__file__` salió de ese worktree |
| Lab | `G:\Tests_Agentes\Claude\loot_contencion`, aislado, `config.toml` sin claves |
| Trazador | elevado (`admin: true`), 22408 eventos, 0 errores, detenido con `trace\DETENER` |

## 2. Veredictos (`cases/veredictos.json`)

| Caso | Corridas válidas | Veredicto |
|---|---|---|
| L0 — bridge desde el exe candidato | `l0.json` | **PASS** (digest fuente = instalado; `worker_executable` = exe del lab) |
| L1 — 10 nominales | `l1-A03-01`, `-03`…`-10`, `l1-A03R2-01` (repetición de `-02`) | **PASS 10/10** |
| L2 — timeout | `l2-A01` | **INCONCLUSO, no discrimina** (D-05) |
| L3 — matar el worker al ver `loot.exe` | `l3-A01` | **PASS** |
| L4 — matar `ModOrganizer.exe` al ver `loot.exe` | `l4-A01` | **PASS** (`failure_reason=timeout`, `rollback_vetoed=true`, cuarentena) |
| Cierre | `cierre-A02` | **PASS** |

Corridas que **no** son medición y el análisis igual lista (ver §3): `l1-A01-*` (FAIL/INCONCLUSO: LOOT nunca se lanzó,
`precondition_failed`), `l1-A03-02` y `l1-A03R-01` (INCONCLUSO por huecos de latido del trazador), `cierre-A01`
(FAIL: `precondition_failed` por la reserva de load-order que dejó L4).

### Lo que muestran L3 y L4

| | L3 | L4 |
|---|---|---|
| Disparo | `LOOT.exe` pid 21300 visto en el árbol | `LOOT.exe` pid 20952 visto en el árbol |
| Corte (T_c) | `taskkill` del worker 6276, rc=0 | `taskkill` de MO2 10208, rc=0 |
| Job vacío (`fin_job`) | T_c + 1,42 s | T_c + 0,03 s |
| Vivos del árbol en +0/+2/+10/+30 s | ninguno | ninguno |
| `LOOT.exe` en la lista de PIDs del Job (vi) | 13 de 25 muestras | 1 de 18 muestras (LOOT recién nacido) |

En la traza, `LOOT.exe` termina en el mismo instante que el último proceso del Job, en los dos cortes. Lo registra
con `exit_status 0`. **No verificado** qué código deja Windows al terminar un proceso por `KILL_ON_JOB_CLOSE`;
el auditor debe tomar como evidencia la simultaneidad con el fin del Job y el observador (Job vacío, sin vivos), no
el código de salida. La discriminación de L3 la prueba el observador: la última muestra con LOOT dentro del Job es de
T_c + 1,12 s. La de L4 es más delgada: una sola muestra con LOOT, 0,07 s antes del corte, y su vida (2,57 s) cae
dentro del rango nominal (1,2–4,7 s); la respalda que el Job entero quedó vacío 0,03 s después de matar a MO2.

## 3. Desvíos (`DESVIOS.md`)

- **D-01** `preparar_lab.ps1` copió el bridge viejo (el `/XD` de robocopy no matchea rutas relativas). Se apartó sin
  borrar antes de L0; L0 reinstala y verifica digest y exe.
- **D-02** el trazador no crea `trace\`: primer arranque sin archivo. Se creó la carpeta; ningún script cambió.
- **D-03** (12:09:54) el HOME nuevo del lab no tenía habilitado el orden de carga (cutover): serie `A01` inválida, LOOT nunca
  lanzado. Se provisionó con el exe candidato y se repitió como `A03`.
- **D-04** cortar el host de `A01` dejó un lock huérfano y cuarentena (fail-closed correcto); `A02` no corrió. Se
  liberó con evidencia.
- **D-05** **L2 no discriminó**: con el `userlist.yaml` cíclico, LOOT 0.29.2 terminó en segundos con
  `outcome=no_change`, sin colgarse. Es determinista: repetir no sirve. **El camino del timeout del broker queda sin
  medir.**
- **D-06** huecos de latido del trazador de 5–12 s con la máquina cargada (7 en ~1 h). `l1-A03-02` necesitó las 2
  repeticiones que permite §6; la segunda dio PASS.
- **D-07** después de L4 hay que liberar también la reserva de load-order (`reservation-release`) antes del cierre;
  el README no lo decía. `plugins.txt` y `loadorder.txt` quedaron idénticos byte a byte al origen.

- **D-11** el observador de `cierre-A01` capturó el árbol de `cierre-A02` (mismo `job_id`): `cierre-A01` no aporta
  evidencia propia.
- **D-08–D-10** (del auditor): los FAIL de A01 y `cierre-A01` son INCONCLUSO según §5 (vi); la serie A01 no respetó
  la regla de parada de §4; los SHA-256 de `.ps1`/`.bat` son del archivo CRLF. Ninguno cambia la medición.

Las rutas con el nombre de la cuenta Windows se anonimizaron como `C:\Users\<usuario>` en dos logs.

## 4. Qué no certifica

- **El timeout del broker** (D-05). Para medirlo hace falta un L2 que de verdad cuelgue a LOOT; nuevo preregistro.
- **La superficie de la GUI**: se midió por el agente (`run_loot_sort`). La GUI recibe el mismo
  `ctx.vfs_loot_runner`, pero ningún test lo congela (§8 del preregistro): es otro 🟡.
- Un solo binario, una sola máquina, LOOT 0.29.2 y MO2 2.5.2.

## 5. Tarjeta de semáforo

- 🔴 Ninguno: no hubo un solo caso medido donde LOOT quedara fuera del Job o sobreviviera al corte.
- 🟡 L2 sin medir (D-05); GUI sin ancla; README desactualizado (D-04, D-07: se corrige en este PR).
- 🟢 Huecos del trazador (D-06): salud del instrumento, cubierta por la regla de repetición.

Estado final: **`DONE_WITH_LIMITATIONS`**. **Decisión del propietario (2026-12-12): se cierra el 🟡** aceptando la contención probada en L1/L3/L4, con el
timeout del broker sin medir como límite declarado.
