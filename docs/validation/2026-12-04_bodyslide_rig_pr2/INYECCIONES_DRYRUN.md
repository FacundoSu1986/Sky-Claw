# INYECCIONES_DRYRUN — seco de las inyecciones de falla del rig PR 2

> **Qué es:** corridas **en seco** (preparación, **no evidencia de escenario**) ejecutadas el
> **2026-12-04** con el arnés local no commiteado (`G:\Tests_Agentes\lead\bodyslide_rig_pr2\harness\`),
> para validar que cada inyección del preregistro alcanza el desenlace que el preregistro declara
> **antes de sellar**. No sustituye a `RESULTADOS` y no corre ninguno de los escenarios §7.
>
> **Resultado global:** C-ID, A2, A13/A14, `P0-FIX` y A16 **validados**; **A1 no reproducible** con
> procesos reales sin modificar el bridge/worker → pasa a **NO MEDIDO** en el preregistro (§8.4).
>
> **Entorno:** `main` `251f35f4`; exe congelado `exe_33fae74d` (SHA-256 `33fae74d…31cb`); MO2 2.5.2
> rev `9c130cbf`; rig `G:\SkyClaw_Rigs\BodySlide_Rig`; `SKYCLAW_ISOLATED=1` en todos los procesos;
> HOME aislado del rig. Identidad sintética constante inyectada en memoria en daemon y recuperación.
> El bridge ya no necesita `MachineGuid`; el worker congelado no lee identidad.

## Fixtures usados (además de los del preregistro §7)

| Fixture | Valor |
|---|---|
| Sustituto `BodySlide.exe` **dormir** | `harness\bin\dormir.exe`, SHA-256 `69e14c8b…218c`; duerme 300 s; ignorante del argv |
| Sustituto **dormir+huérfano** (solo A1) | `harness\bin\dormir_huerfano.exe`, SHA-256 `b037aa1d…f3ac`; crea un nieto `cmd.exe /c timeout` y duerme |
| Sustituto **build-fixture** (`P0-FIX`/A16) | `harness\bin\build_fixture.exe`, SHA-256 `8a50dc1d…a712`; escribe 40 `.nif` de 1 MiB en el `-t` y un `Log_BS.txt` benigno (`[#Log …]`, sin marcadores de conflicto) |
| Plazos del broker (arnés) | `fence_grace=5 s`, `worker_exit_deadline=15 s`, `post_result_cancel_grace=2 s`, `replay=2 s` |
| TTL de lease del lock | 30 s |
| Lanzamiento de MO2 | desde `explorer.exe` con un `.cmd` que fija `SKYCLAW_ISOLATED=1` y el HOME del rig (el agente corre en un Job sin `BREAKAWAY_OK` y el preflight del bridge exige salir de él) |
| MO2 del rig | se retiró `[pluginBlacklist] plugin_python` para que cargue el bridge |

## Resultados por caso

### C-ID — control negativo de identidad — **VALIDADO**

- `service-noidentity`: `estado=PRECONDITION_FAILED` — "Sin identidad de máquina no se journalea la
  publicación: BodySlide no se lanzó." (0,0 s).
- `runner-noidentity`: `estado=CONFIG_PRECONDITION_FAILED` — "No se pudo establecer la identidad de
  la máquina o de la instalación de BodySlide…" (sin spawn).
- Escenario y capas: `hash_arbol` **sin cambios** en `mod_body_slide`, `mod_cbbe`, `mod_output`,
  `scratch`, `overwrite`, `staging_skyclaw` y `scenario`; `procesos_vivos=[]`; `journals=[]`.
- Evidencia: `seco\CID\resumen.json`, `seco\CID\resultado_*.json`, `seco\CID\capas*`.

### A1 — `job_empty=False` — **NO MEDIDO (no reproducible)**

- Se lanzó el sustituto dormir+huérfano y, con el sustituto vivo, se mató el worker
  `SkyClawApp.exe --vfs-worker` (misma bandera de Job: kill-on-close del worker alcanza al
  sustituto y a su nieto).
- Bridge (`mo_interface.log`): `worker_exit confirmed … exit_code=15 wait_ms=3650 … job_empty=True`.
- Daemon: `estado=EXECUTION_ERROR`, mensaje "worker … terminó sin resultado (exit_code=15)";
  el journal quedó cerrado y la config restaurada (fallo **causal**, no terminalidad desconocida).
- Conclusión: no se produce `job_empty=False` matando el worker; las únicas ramas que lo producen
  son fallos del `_terminate_and_confirm_empty` del bridge (no inducibles con procesos reales desde
  fuera) y el alcance prohíbe tocar el bridge/worker. **A1 NO MEDIDO** en el preregistro §8.4.
- Evidencia: `seco\A1\daemon\resultado.json`, `seco\A1\evidencia\mo2_mo_interface.log`,
  `seco\A1\antes.json`/`despues.json`.

### A2 — bridge perdido a mitad de corrida — **VALIDADO**

- Se mató `ModOrganizer.exe` con el sustituto dormir vivo; el broker venció el plazo del job
  (`timeout_seconds=45`; hitos `launch_ack +0.125 s`, `worker_hello +3.515 s`) y el lanzador brokered
  convirtió la excepción con veto en `TerminalidadDesconocidaError`.
- Resultado del servicio: `estado=HOLD_TERMINALITY_UNKNOWN`, `success=false`, duración 50,4 s;
  journal en `LANZADO` (no restaurado). La limpieza del seco (`confirm-terminal` + recuperación)
  lo cerró: la recuperación devolvió `RESTAURADO`.
- Evidencia: `seco\A2\daemon\resultado.json`, `seco\A2\cleanup_recovery_config\informe.json`,
  `seco\A2\evidencia\`. (El `informe.json` de `confirm-terminal` de esa corrida no se capturó por un
  bug de serialización del arnés, corregido antes de A13; el journal igual terminó `RESTAURADO`.
  El informe de `confirm-terminal` sí está en A13.)

### A13 / A14 — crash en `LANZADO` y recuperación con evidencia del operador — **VALIDADO**

- Watcher externo: mató el daemon (`TerminateProcess`) al observar journal `LANZADO` y el sustituto
  vivo (rc del daemon: 15). Muerte dura: sin `finally` ni restauración.
- `A13` (recuperación **sin** evidencia): `veredicto=HOLD_TERMINALITY_UNKNOWN`, detalle "la corrida
  pidió el spawn y no hay terminalidad registrada (el reinicio no alcanza)", `omitido_por_lock=false`;
  el `Config.xml` de `scenario\A13\` quedó con los bytes sembrados; journal intacto.
- `A14` (`confirm-terminal` con evidencia escrita): `LANZADO → TERMINAL`, `cambio=true`; journal
  del operador con estado `TERMINAL`.
- `A14-rec` (reconciliación): `veredicto=RESTAURADO`; `Config.xml` de `scenario\A13\` de vuelta a su
  hash original `decc27d4…`; sin cuarentena.
- Evidencia: `seco\A13\recovery_config\informe.json`, `seco\A13\recovery_confirm-terminal\informe.json`,
  `seco\A13\a14_recovery_config\informe.json`, `seco\A13\watcher_journal\eventos.json`.

### P0-FIX — preparación de la ventana de A16 — **VALIDADO (fixture, no es evidencia §7)**

- Corrida de publicación exitosa con el sustituto build-fixture y el manifiesto fixture
  (`nif_requeridos=40`, `verificado=True`, procedencia `rig-harness:fixture`) +
  `preset_verified=True`.
- Resultado: `estado=PUBLISHED`, `success=true`, 5,516 s, `published_shadowed=[]`; mod
  `Sky-Claw BodySlide Output` con 40 `.nif` + manifiesto de propiedad (41 archivos). **No mide** la
  certificación PR 3 del preset/manifiesto.

### A16 — muerte entre move-aside y commit — **VALIDADO**

- Watcher de directorio: detectó el move-aside (`backups\<run_id>\Sky-Claw BodySlide Output`,
  `mod_movido=true`) a los 6,094 s y mató el daemon (rc 15) **antes del rename**.
- Recuperación de publicación: `veredicto=RESTAURADO`, detalle "backup restaurado";
  `omitido_por_lock=false`.
- `mods\Sky-Claw BodySlide Output`: 41 archivos, `hash_arbol` **idéntico** antes y después
  (`9094d2bc…5421`), mod habilitado y con carpeta. `Config.xml` de `scenario\A16\` con su hash
  original `decc27d4…`. El mod BodySlide real no participa de A16.
- Evidencia: `seco\A16\resumen.json`, `seco\A16\watcher_backup\eventos.json`,
  `seco\A16\recovery_publicacion\informe.json`, `seco\A16\antes.json`/`despues.json`.

## Consecuencias para el preregistro

1. **A1 pasa a NO MEDIDO** y se quita de la serie de corridas (§8.4 y §9 del preregistro).
2. **A2/A13/A14/A16/C-ID mantienen sus criterios**; el seco confirmó los desenlaces y las ventanas
   de los watchers.
3. Se agregan los fixtures al §7 del preregistro (plazos del broker, TTL 30 s, lanzamiento por
   Explorer, `plugin_python` habilitado) y los cambios de preparación al §4.7.
4. **No se corrieron escenarios §7** en este seco; R-Q, N1 y A7 siguen como estaban (N1 BLOCKED,
   A7 NO MEDIDO, R-Q en la serie). La serie real se corre recién con el CI del PR en verde y el visto
   bueno del propietario sobre este seco.

## Límites declarados

- Sustitutos `csc` declarados; **no** miden BodySlide real (eso es R-Q y N1).
- Identidad sintética; **no** se mide la rama real `HOLD_IDENTIDAD` (sí el fail-closed de C-ID).
- Plazos del broker y TTL del lock acortados: se mide el mecanismo, no el reloj de producción.
- `P0-FIX` publica con manifiesto fixture: **no** certifica PR 3.
- Los crudos (JSON/logs completos) quedan en `G:\Tests_Agentes\lead\bodyslide_rig_pr2\seco\` y no se
  commitean; este documento los resume. El rig se restauró al estado canónico antes de la re-captura
  del estado inicial que se sella.
