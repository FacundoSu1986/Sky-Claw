# RC5 — contrato y gates de continuación

Estado inicial: rama MIT `codex/wb315-rc5`, base histórica
`2f1c4d5b42e4053207336cb99b301552259c601b`. GPL sin cambios,
`0b180a7c8d08da0bed4aad64d0b248ff1e618b9a`. RC4 permanece recuperable.

## Gates

- [x] A: verificar ZIP RC4, CRC, manifiestos, 1063 archivos de bundle, 477 fuentes,
  merger GPL y correspondencia de nueve reportes/binario. Recibo independiente
  `rc4-baseline-receipt.json` en evidencia RC5. Ninguna prueba heredada es RC5 PASS.
- [ ] B: observar mutaciones nativas por fases; clasificar recursos y protegerlos
  con ownership anterior al snapshot, sin restaurar toda la instancia MO2.
- [ ] C: selección del operador en el servicio compartido por las tres superficies;
  ausencia = asistido, inválido = rechazo, LLM sin selección de modo/rutas/argv.
- [ ] D: construcción inactiva y activación independiente sólo en perfil VM;
  rollback condicionado a terminación y ownership verificables.
- [ ] E: TDD adversarial, regresiones hermanas y censo de callers completo.
- [ ] F: paquete ONEDIR nuevo, instalación VM nueva y matriz de cinco escenarios;
  fallos, cuarentena entre procesos, reinicio y reconciliación.
- [ ] Revisión independiente de siete vectores y entrega reproducible.

## CLAIM → EXTRACT → DOUBT → RECONCILE

CLAIM B: un snapshot sólo permite recuperación segura si el mismo owner sigue
poseyendo los recursos al restaurarlo y todos los escritores terminaron.

EXTRACT: `wb315_candidate_lab.execute`, `vfs_broker` y contrato WB; lectura
independiente delegada sin compartir esta conclusión.

DOUBT: pruebas RED deben demostrar el fallo de lock liberado antes de rollback,
estado incompleto, cambios concurrentes, crash y falsa prueba de terminalidad.

RECONCILE: pendiente de hallazgos y pruebas. No se habilita el piloto por tests
unitarios ni por exit code/ESP presente.

### Primer incremento ejecutado

La revisión separada confirmó tres P1 preexistentes: rollback posterior al
unlock, perfil/INI fuera del contrato y carrera al reclamar metadata huérfana.
Los dos primeros siguen abiertos hasta completar el censo y la transacción.

La carrera de reclamación se reprodujo con dos procesos reales (RED). Se agregó
una guardia del kernel por instancia, mantenida durante la vida del owner.
El `.guard` persistente es estado supervisor, no un lock activo después de cerrar
su descriptor. Una segunda revisión detectó cancelación del arranque con hilo
adquirente vivo; un segundo RED reprodujo ese riesgo. `start()` ahora drena ese
trabajo bajo el mismo mutex que `close()` antes de propagar cancelación.

GREEN: 111 tests de ownership/broker/teardown/terminalidad, con warnings de hilos
como errores (`start-green.xml`). Son pruebas del checkout MIT en Windows host,
incluyendo kernel y procesos reales; no son validación del paquete RC5 en VM.
No se modificaron pruebas históricas para permitir la corrección.

El scope `hold_instance_ownership()` permite drenar el transporte conservando
la lease hasta terminar la recuperación. El fence `assert_instance_owned()`
comprueba identidad de guardia, sesión, PID y create_time antes de restaurar.
La cancelación durante admisión también cierra el broker creado. Tres RED y
el GREEN de `hold-final.xml` acreditan 114 tests; mypy de las cuatro fuentes
del incremento no informa errores. La revisión separada de este scope no halló
contraejemplos bajo el modelo de directorio privado confiable. No se ejecutó
un CLI externo de revisión: se conserva la ejecución autónoma solicitada.

La observación inicial de RC4 en la copia VM capturó 15.635 eventos nativos, sin
overflow/errores, y un build merge con terminalidad confirmada y paridad. Demuestra
escrituras de perfil, INI y temporales de MO2, además de actividad en
`ProgramData/USVFS` y estado de Windows. La atribución por PID no está disponible
en FileSystemWatcher; las escrituras externas aún deben clasificarse. El censo
de fallos y su reconciliación continúan pendientes.

## Límites operativos

Sólo copia de VM descartable, red y carpetas compartidas deshabilitadas. Snapshot
`codex-rc4-final-preserved-20261111` antes de restaurar su sesión conocida.
Sin CUA/RPA, drivers, elevación, cambios productivos, push, PR o merge.
El observador de eventos de archivos de Windows no prueba confinamiento del SO;
los errores/overflow invalidan el censo. El audit Python es complementario.

ADR 0016 no cambia; ADR 0018 continúa propuesta. GPL separado y merger intacto.

## Continuación del 12 de noviembre: checkpoint C

Se verificó el recibo de pausa antes de editar: los once archivos WIP coincidían.
Se cableó el backend preparado al servicio compartido y se agregó entrada
operativa VM-only, sin clonar durante la solicitud de Stage6. No hay selección
de ejecutable/argv/modo desde el modelo ni activación automática.

La revisión separada reprodujo y corrigió: master/fuentes de run tratados como
salidas recuperables; nota ajena nueva desplazada por rollback; bases diferentes
de broker/lease para una misma instancia; cuarentena durable refrescada después
del preflight; segunda cancelación que saltaba el cierre de MO2. Las pruebas RED
y GREEN están en `wb315-rc5-20261112-01`. El cleanup completo y los trabajos de
disco se drenan en tasks propias antes de propagar cancelación o liberar locks.

El journal conserva PENDING para el namespace WB hasta reconciliación explícita;
la antigüedad no prueba recuperación. El lector de resultados tiene un control
positivo con ESP baseline sintético y negativos de drift/atestación/outputs/
evento/exit bool; no se presenta ese test como ejecución del motor.

El 12 de noviembre el servicio VMAuthdService se observó detenido (PID 0, código
1077), `vmrun start ... nogui` falló con `Unknown error` y Start-Service desde esta
sesión fue rechazado por permisos. La VM no se inició ni se elevó la sesión.
Continuar build/checks independientes; Gate F queda bloqueado hasta disponer
de un servicio operativo. Activación y reconciliación no se marcan completadas.

La revisión independiente final reprodujo hermanos de CLI/config: abreviaturas,
posicional de fase, override efectivo antes del recovery, mkdir previo a validar
scope, instancia ausente con autodetección y redirects frescos del INI. Se
cerraron con pruebas RED/GREEN y relectura independiente en memoria. La última
actualización del archivo del revisor quedó interrumpida por su límite de uso;
se conserva intacta y se registra la reconciliación del implementador por
separado. No se declara firma final independiente ni validación del binario.

`integration-final.xml`: **1525 PASS, 28 SKIP, 1 FAIL** (59 archivos). El fallo
es el censo de siete worktrees ajenos fuera de convención: no se relajan las
anclas ni se mueven/borran checkouts ajenos. Tras los últimos guards de startup,
`selected-green2.xml`: **315 PASS** en 15 archivos. Ruff check, format-check de
1081 archivos y mypy de 444 fuentes pasaron. Son evidencias de Windows host;
la campaña nativa de RC5 en VM sigue bloqueada.

Últimos incrementos: `last-green.xml` **235 PASS** y `contract-last.xml` **98
PASS**, sin warnings de threads. Cubren redirects del INI revalidados al preparar,
propagación de terminalidad/veto, rechazo de estados contradictorios y journal
que conserva PENDING sin prueba terminal. No se suman los conteos de suites que
se solapan. `latest-static-gates.json` registra Ruff/format/mypy del checkpoint.
