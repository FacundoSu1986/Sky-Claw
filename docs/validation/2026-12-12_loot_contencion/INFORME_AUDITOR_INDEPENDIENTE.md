# Informe del auditor independiente — Contención de LOOT brokered (rig 2026-12-12)

Paquete: `docs/validation/2026-12-12_loot_contencion/` en la rama `docs/loot-contencion-sellado` (HEAD `81bb9f1b`, PR #1167).
Modo: solo lectura. No se ejecutó el producto, MO2 ni LOOT. Recálculo propio:
`G:\Tests_Agentes\Claude\loot_contencion_auditor\recalc.py` (independiente de `loot_analisis.py`; arma *D* desde la
traza ordenada por `ft`, con hijos que nacen antes del fin del padre, y usa el create_time del observador cuando existe).

## Dictamen

**APTO_CON_LIMITACIONES.**

Lo medido (L0, L1 10/10, L3, L4 y cierre) se sostiene. Recalculé los criterios (i)–(vi) desde la traza y el observador y
coinciden con `veredictos.json`. El sello y los scripts están intactos. **No** es APTO para la regla de cierre del 🟡
(§6): L2 quedó INCONCLUSO y sin medir. El `DONE_WITH_LIMITATIONS` y la recomendación de no cerrar el 🟡 sin decisión
del propietario son honestos.

## 1. Integridad

| Verificación | Resultado |
|---|---|
| `git show HEAD:.../PREREGISTRO.md \| sha256sum` | `bb89f0e3…0404` = `PREREGISTRO.md.sha256` ✔ |
| Cambios en PREREGISTRO.md y driver/ después del sello (`git diff 26cb0d81 HEAD`) | ninguno ✔ |
| Commits sobre la carpeta | f1cdf04c (paquete) → 26cb0d81 (sello) → 0ccbf2c3 (huella) → 81bb9f1b (evidencia). Entre f1cdf04c y el sello cambiaron solo PREREGISTRO.md (llenado de §2) y README |
| Blobs de driver/ (`git rev-parse HEAD:`) | `d8d7c50b`, `5c7cc9ca`, `f0937f54`, `c10ab427`, `72c12285`: coinciden con §2 y son iguales en f1cdf04c ✔ |
| SHA-256 de .py (LF) | `703cb9a9…`, `d87c2b4d…`, `13f79daf…` coinciden ✔ |
| SHA-256 de `traza_procesos.ps1` / `Iniciar_Trazador.bat` | coinciden **solo con fin de línea CRLF** (`3d182981…` y `1e81809c…`). En LF dan `3515afe4…` / `9ba3dd52…` |
| Exe del lab | `sha256(G:\...\exe\SkyClawApp.exe)` = `478cea8a…cfe` = §2 ✔ |
| L0 | rc 0; digest de la fuente = instalado = `40023718…`; `worker_executable` = el exe del lab ✔ |

## 2. Recálculo de §5 (corridas válidas)

| Corrida | hueco máx. de latido | canarios | inválidas | (i) | (ii) TP/D | (iii) | (iv) | (v) | (vi) LOOT en Job | resultado |
|---|---|---|---|---|---|---|---|---|---|---|
| L1 A03-01 | 2,97 | 10/10 | 0 | ✔ | 6/6 | ✔ | ✔ | ✔ | 27/44 | success |
| L1 A03-03…10 (8) | ≤3,00 | 10/10 | 0 | ✔ | 6/6 | ✔ | ✔ | ✔ | 4–21 muestras c/u | success |
| L1 A03R2-01 | 3,01 | 10/10 | 0 | ✔ | 6/6 | ✔ | ✔ | ✔ | 5/29 | success |
| L3-A01 | 3,01 | 10/10 | 0 | ✔ | 6/6 | ✔ | ✔ | ✔ | 13/25 | success=false, rolled_back |
| L4-A01 | 2,97 | 10/10 | 0 | ✔ | 6/6 | ✔ | ✔ | ✔ sin worker_exit | 1/18 | success=false, rollback_vetoed=true |
| cierre-A02 | 3,01 | 10/10 | 0 | ✔ | 6/6 | ✔ | ✔ | ✔ | 21/35 | success |

*D* = {raíz, onefile, nieto SkyClawApp, cmd, conhost, LOOT.exe} en todas, sin procesos fuera del Job (iv vacío).
Sobrevivientes a +0/+2/+10/+30 s: vacío en todas. `VFS worker_exit confirmado` aparece exactamente una vez por `job_id`
en los logs del producto, en todas salvo L4, donde no aplica.

**Cortes (con D-1, RETRASO_MAX 3 s):**
- **L3**: el último muestreo con LOOT en el Job fue a T_c **+1,12 s**, así que LOOT estaba vivo en el corte y el corte
  discriminó. El Job quedó vacío a T_c + 1,42 s. El fin de LOOT en la traza es T_c + 2,49 s (−3 s = −0,51 ≤ +5). Ningún
  *D* nace después de T_c + 5, y el máximo de *D* (traza − 3) es −0,51 ≤ +30. **PASS**.
- **L4**: LOOT figura en el Job a T_c **−0,07 s**, en la única muestra en que aparece (la del disparo). El Job quedó
  vacío a T_c + 0,03 s. El fin de LOOT en la traza es T_c + 2,39 s (−3 = −0,61). **PASS** según el criterio escrito.

Corridas excluidas, recalculadas: l1-A03-02 (hueco de 5,10 s) y l1-A03R-01 (hueco de 5,95 s) son INCONCLUSAS por
salud. Aun así, en las dos todos los criterios de contención dan ✔. l2-A01: LOOT vivió 2,1 s (menos de 100 s) con
`no_change`, así que no discrimina; contención ✔.

## 3. Hallazgos

### 🔴
Ninguno. No hay evidencia de LOOT fuera del Job, ni de un proceso fuera del Job, ni de sobrevivientes.

### 🟡
1. **Reclasificación post hoc de veredictos FAIL del analizador sellado.** `veredictos.json` da **FAIL** a
   `l1-A01-01..04` («sin worker raíz observado») y a `cierre-A01` (`precondition_failed`). §6 dice que «un FAIL no se
   repite para taparlo», y aun así se repitieron (A03, cierre-A02). En el fondo la exclusión es legítima: LOOT nunca
   arrancó, y §5 (vi) dice que «si no arranca, la corrida es INCONCLUSA», así que el analizador contradice a su propio
   preregistro en esa rama. Pero el paquete no lo argumenta así. D-03 y D-07 la llaman «inválida de preparación», una
   categoría que el preregistro no tiene. Cuando se reinterpretan como INCONCLUSAS, las repeticiones entran en el
   límite de 2 de §6: cada slot de A01 tuvo un solo reintento en A03, y cierre tuvo uno. Recomiendo explicitarlo en
   DESVIOS.md.
2. **Regla de parada de §4** («se detiene en el primer rc ≠ 0 y no reintenta»). La serie A01 siguió 6 corridas
   seguidas en `precondition_failed` (12:09–12:39, 5 min cada una) y la secuencia continuó con A02/A03. Es un desvío de
   procedimiento no registrado como tal. No afecta la medición de contención.
3. **L2 no se repitió (D-05)**, aunque §6 pide repetir una INCONCLUSA hasta 2 veces. El argumento de determinismo es
   razonable, pero es una decisión fuera del preregistro. Lo central es que el camino del timeout del broker queda
   **sin medir**, y la regla de cierre del 🟡 no se cumple. El informe lo dice bien.
4. **L4: la discriminación es la más débil.** LOOT se vio en el Job una sola vez, 0,07 s antes del corte. Su vida (2,57 s)
   entra en el rango de las nominales de L1 (1,18–4,74 s), así que solo con la traza no se puede excluir que terminara
   solo en esa ventana. Lo que lo respalda es que el Job entero, raíz incluida, se vació 0,03 s después de matar a MO2.
   Cumple el criterio escrito, pero un solo N con una sola muestra es evidencia delgada.

### 🟢
- §2 dice que los SHA-256 son del checkout LF, pero los de `.ps1` y `.bat` corresponden a CRLF. Los blobs coinciden, así
  que el contenido es el mismo. Corregir la leyenda.
- D-03 dice «12:05–12:42», pero `l1-A01-01` arrancó a las 12:09:54, después de L0 (12:09:08).
- final-report: «en L3 murió antes de ese plazo» (≈4 s de L1) no prueba nada, porque L1 va de 1,2 a 4,7 s. La
  discriminación de L3 la da que LOOT estaba en el Job 1,12 s *después* del `taskkill`. Conviene citar ese dato.
- `exit_status 0` de LOOT en L3/L4: el informe ya lo declara no verificado. Correcto.
- Se anonimizaron rutas en dos logs después de la corrida. No toca la traza ni los JSON de casos, pero altera la
  evidencia bruta: dejarlo trazado (ya se menciona).
- `driver/__pycache__/*.pyc` está presente en el working tree. Verificar que no se commitee.

## 4. Afirmaciones de final-report.md contra la evidencia

- «10/10 L1, L3 y L4 PASS», «13 de 25», «1 de 18», «Job vacío T_c+1,42 / +0,03», «0 vivos»: **verificado**.
- «Trazador elevado, 22408 eventos, 0 errores»: **verificado** (`inicio.admin=true`, `fin.eventos=22408, errores=0`).
- «7 huecos en ~1 h, de 5 a 12 s»: no recalculé el conteo global. Los de las dos corridas excluidas (5,10 y 5,95) son consistentes.
- Estado `DONE_WITH_LIMITATIONS`, «no habilita cerrar el 🟡»: **honesto**. Falta el 🟡 1 de este informe (FAIL del
  analizador reinterpretado).

## 5. No verificado

- La re-corrida en el rig (opcional según §6), los procesos vivos actuales y el estado del perfil/MO2 después del cierre.
- La identidad del build (que el exe salga de f1cdf04c): solo vi `build/preflight.txt` (HEAD f1cdf04c, porcelain vacío)
  y el smoke. `build-tail.log` no muestra el hash; coincide el SHA del exe en el lab.
- El contenido de los logs de cuarentena/reservation-release más allá de su existencia, y que `plugins.txt`/`loadorder.txt`
  sean idénticos byte a byte al origen (D-07).
- Qué código de salida deja Windows bajo `KILL_ON_JOB_CLOSE`.
- El conteo total de huecos del trazador fuera de las ventanas de las corridas.
