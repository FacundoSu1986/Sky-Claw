# RC5: identidad de procesos y cierre de handles

> Ejecución inline con TDD y revisión adversarial independiente. No delegar implementación.

Objetivo: cerrar N1/N2/N3 mediante procedencia kernel, o documentar el bloqueo
exacto si el API MO2 2.5.2 impide asociar antes de ejecutar código capaz de crear
hijos. Consigna: attachment `4240f187-3c43-457a-bf40-2e9bf083257e/Texto pegado.txt`.

Base documental `135f9503`; candidato congelado previo db52, GPL0b180a7c intactos.
Evidencia nueva: `wb315-identity-20261113-01`. No reconstruir candidato ni correr
WB mientras N1/N2 sigan abiertos. Mantener la cuarentena anterior.

- [x] Recuperar fuente/tag MO2 2.5.2, usvfs y PyInstaller 6.10.0.
- [x] Registrar ciclo de handles/Jobs y comparación A/B/C con límites reales.
- [x] RED/GREEN N3 en todos los cierres hermanos de bridge e identidad worker.
- [x] Reproducir N1/N2 sintéticamente sin mutar procesos reales.
- [x] Pruebas Windows A/B con procesos creados y handles originales propios;
      herencia, breakaway, espera, cierre y cancelación durante asociación.
- [x] Regresión enumerada health/LOOT/TexGen/DynDOLOD/Wrye Bash y análisis estático.
- [x] Auditoría independiente final y estado N1/N2/N3, sin extrapolar db52.

Resultado final: fuente N3 `c1dfee01`; 577 PASS/6 SKIP de regresión seleccionada,
19 PASS N3 simulados en VM y trece casos Win32 propios A/B más dos errores
reales CloseHandle(0). N1/N2 siguen rojos. Revisión final emitida para eb1496
halló un caso noconsole: corregido con RED/GREEN y prueba durable en VM,
y recheck posterior detectó el import liviano agregado. Se retiró ese import sin
debilitar el censo ni Ruff; diez tests independientes pasan sobre c1dfee01.
N3 cerrado en el alcance comprobado; N1/N2 abiertos, dictamen global BLOCKED.
El paquete nativo v5 acredita los bytes finales; VM suspendida, cuarentena intacta. Ver informe
`docs/validation/2026-11-07_etapa6_wb_sidecar/24-rc5-process-identity.md`.

Decisión preliminar: A/B están documentadas en Windows, pero startApplication
no expone flags/STARTUPINFOEX/hThread; MO2 cierra hThread y USVFS reanuda antes
del retorno. C cooperativa queda por verificar: el código de inyección/DLLs
forzadas puede correr antes del gate del bootstrap. No inferir seguridad de un
INI vacío, del nombre del ejecutable ni de un censo sin residuos.

Cambios de código acotados si N1/N2 bloqueados: propagar cierre fallido de todos
los handles de consulta/retención de `runtime.py` y `vfs_job_identity.py`, con
un intento por handle propio y ningún cierre del root prestado. Esto no hace
segura la selección por PID, que sigue siendo un bloqueo explícito.

Tests/comentarios en español y AAA. Pruebas nuevas de permisos son simuladas;
los ensayos nativos sólo usan procesos descartables creados por el arnés. No
abrir procesos protegidos, no elevar, no SeDebugPrivilege, no CUA, no tocar
instalaciones o perfiles reales, main, Golden Master ni FrozenRuntime. No push,
PR, merge ni promoción. Si un gate no se puede ejecutar, declararlo pendiente.
