# Cierre de seguridad y candidato integral — 2026-11-11

Spec vinculante: pedido del operador «Cierre de seguridad y candidato de release».
Se parte de MIT 1133cb3d y GPL 0b180a7c8d, conservando entrega y ZIP anteriores.
No motor nuevo, no producción/main/FrozenRuntime, no push/PR/merge, sin Computer Use.

## Tareas y gates

1. P0 handles y monitor: propiedad única de HANDLE desde spawn hasta cierre,
   cierre exactamente una vez en cada fallo y ruta terminal; nunca esperar en Qt.
   Rojo/verde de creación, antes del monitor, monitor.start, ack, timeout,
   cancelación y bridge-loss. Teardown nativo une monitores antes de cerrar loop.
2. P1 terminalidad: reproducir false/false de frozen-disconnect. Un estado
   pendiente no se confunde con una terminación fallida; error de teardown implica
   unknown y veto de rollback para todos los consumidores. Matriz enumerada.
3. Fixtures reproducibles: cinco escenarios y baselines GUI permitidos, sin
   redistribuir Skyrim.esm ni ejecutables de Bethesda. Inventario y comparador MIT.
4. Candidato integral: spec oficial de Sky-Claw, con entrypoint de aplicación
   real y todas las dependencias, más distribución GPL separada. Opt-in de
   laboratorio con comandos cerrados; instalar desde paquete nuevo en VM.
5. Gates nativos: 35 tests sin warning de hilo; cinco builds bajo USVFS con
   comparador; arranque del EXE integral, cancelación, timeout, rollback y
   cuarentena. Ningún PASS heredado ni ejecución directa de módulos como sustituto.
6. Revisión, hashes de ambos candidatos, evidencia y GO/NO-GO de piloto. ADR 0016
   asistido y ADR 0018 propuesto. Si un gate falla, conservarlo y emitir NO-GO.

## Interfaces y decisiones

| Interfaz | Propiedad requerida |
|---|---|
| 1→2 | Error de cierre/espera no puede liberar terminalidad ni permitir rollback |
| 1→5 | API de drenaje/join de monitores, finito y fuera de Qt, preserva eventos |
| 2→4→5 | Estado explícito del broker/sesión usado también por candidato y reportes |
| 3→5 | Cinco baselines/fixtures verificados por hash; master sólo aportado en VM |
| 4→5 | Mismo EXE integral como controlador y worker, sin árbol source/Python auxiliar |
| 6 | Evidencia nueva en raíz rc, anteriores inmutables; revisión de rama completa |

Se pueden desarrollar 1 y 2 aisladamente. Controlador integra commits locales
sin merge antes de congelar; no se reconstruye el candidato mientras esos cambios
sigan incompletos. La falta de privilegios del host para encender la VM no impide
preparar y verificar código/paquete.

## Variante integral de empaquetado, 2026-11-11

Los candidatos onefile completos no superaron el health de forma estable bajo
MO2/USVFS. Sus fallos quedan conservados y no se consideran resueltos por probar
otro formato. Se habilita una variante **onedir integral** para el piloto en VM:
misma entrada de aplicación, `Analysis` y `PYZ` oficiales completos y `COLLECT`
de todos los binarios y datos; ningún worker reducido ni filtro adicional.
Paquete/inventario incluyen EXE y `_internal`; el sidecar GPL sigue separado.
Se repiten los 35 tests, el cleanup de árbol, cinco builds y cuatro fallos sobre
el nuevo SHA. Ningún PASS de onefile se hereda. La búsqueda DLL del controlador
se restaura de forma comprobada tras el Popen síncrono de MO2 externo.
