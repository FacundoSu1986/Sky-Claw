# RC5 JobList — candidato y gates exclusivamente en VM

Autorización explícita del usuario: «Autorizar sólo en la VM», seguida de
«continua». Base MIT `20b3bf9a`, N1/N2 dev x64 cerrados. No habilitar producción,
push, PR, merge, flag de contención ni liberar cuarentenas históricas.

El código y sus sellos se preparan en este worktree registrado, rama nueva
`codex/wb315-rc5-joblist-candidate`. Toda compilación y ejecución del candidato,
MO2 y WB ocurre en `MO2-AUDIT`, VM descartable sin red/HGFS, mediante CLI.
Nada de CUA. El port GPL `0b180a7c` y el merger 315 permanecen sin cambios.

- [x] TDD de la receta RC5: pins MO2/USVFS JobList, configuración nativa del
  plugin compartida por ejecución directa/preparada y ninguna terminación por
  PID en cleanup. Las enumeraciones por PID sólo aportan diagnóstico.
- [ ] Congelar fuentes nuevas en commits locales y materializar sus bytes raw.
  Dependencias y spec derivados se inventarían por separado. No usar módulos
  vivos del worktree ni el candidato RC5 anterior como sustituto del nuevo.
- [ ] Preparar Python/dependencias privados en VM; construir MIT integral ONEDIR
  y sidecar GPL separado. Verificar código/PYZ/datos, fuentes antes/después,
  versiones y hashes efectivos. Conservar todos los intentos fallidos.
- [ ] Instalar el candidato real en raíz nueva de la VM con MO2 `5b6a443`,
  USVFS normal `2d77ca7`, fixtures sintéticos/baselines permitidos y master ya
  admitido por el laboratorio. Arranque y health por el plugin/broker reales.
- [ ] Ejecutar los cinco escenarios LL ONLY: merge, Delev/control y Relev/control;
  comparar semánticamente contra GUI315, auditar destinos e inactividad del ESP.
- [ ] Ejecutar cancelación con herramienta activa, deadline, desconexión TCP,
  drift, errores y escrituras inesperadas; terminalidad, rollback bajo ownership
  o cuarentena durable. No sustituir por cancelación previa a preflight/dispatch.
- [ ] Ejecutar seis familias Windows con SKYCLAW_FROZEN_EXE del candidato nuevo:
  los dos casos antes SKIP se ejecutan o se informa el fallo real.
- [ ] Revisión independiente final de evidencia y seguridad; SHA de candidatos,
  informe/ZIP y dictamen GO/NO-GO para piloto. Apagar la VM en punto seguro.

Decisión de formato: ONEDIR integral reproduce la receta de RC5 existente y
permite separar fuente/sidecar GPL. No acreditará un futuro build onefile.
La regeneración de traducciones de MO2 y el funcionamiento de producción no
forman parte de esta autorización.

## Ledger

Inicio: servicio VMware Running; VM apagada tras cierre anterior y encendida
por CLI para inventario. El Python de pruebas del invitado es 3.11.9; faltan
PyInstaller/NiceGUI/WB deps de build en ese intérprete. Se preparan dependencias
privadas, sin instalación global ni acceso de red desde la VM.

Receta: nueve RED observados; 41 tests focales PASS. Regresión ampliada: 130
PASS y un fallo del doble antiguo de instalación en el test de doble cancelación:
la nueva validación nativa impedía alcanzar su monitor simulado. Se actualizó
exclusivamente ese doble a la frontera `install_native_bridge`; test PASS.
Ruff check y format sobre los tres árboles: PASS, 1117 archivos; mypy: PASS,
461 fuentes. Se conserva XML del intento fallido; no representa un gate verde.
El relay ejecutado en N1/N2 se mueve sin cambiar su lógica al paquete congelable;
el arnés histórico importa esa misma implementación.

Candidato inicial `2a779601`: ambos builds ONEDIR ejecutados en VM con Python
3.11.9/PyInstaller6.10.0. MIT EXE `74265c57…`; sidecar `ac2a9e3c…`.
Cinco fixtures PASS con worker congelado. La revisión independiente detectó que
`relay_close_error` no vetaba el veredicto final de cuarentena esperada.
Reproducción válida: `rc5-relay-review-red3-15.xml`; dos intentos anteriores tenían
dobles incompletos y NO acreditan RED. Se añade veto en todos los consumidores
de terminalidad/cleanup/veredicto, con 99 tests PASS y gates Ruff/mypy PASS.
El candidato se reconstruirá para incluirlo; el binario inicial no contiene el fix.

Windows intento1:43PASS/7FAIL por `_pth` incompleto del Python embebido de tests,
que ignoraba PYTHONPATH en sus hijos. Cero monitores residuales. Se conserva el
intento y se repite desde las mismas fuentes congeladas, corrigiendo únicamente
el runtime de pruebas; no equivale a modificar el candidato.

Ruling: no añadir un oplock/hook al motor para fabricar una demora. La fase
autorizada exige cancelación tras herramienta activa (open_session sólo vuelve
tras tool_started/preflight real); el deadline0.6 se rotulará estrictamente como
deadline del worker previo a WB si no alcanza tool_started. Un futuro gate de
timeout de WB activo queda distinguido, nunca acreditado por ese resultado.
