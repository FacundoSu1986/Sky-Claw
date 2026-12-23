# MO2 2.5.2: Job desde creación, plan de implementación

> Ejecución inline con TDD y revisión independiente acotada. Sin delegar implementación.

**Objetivo:** acreditar con procesos sintéticos la contención desde CreateProcess
del lanzamiento auténtico MO2/USVFS y sustituir luego las dos autoridades por PID.

**Base:** código MIT c1dfee01, documentación a96e41a0, N3 preservado. Rama nueva
`codex/mo2-joblist-native`; la rama RC5 histórica no se mueve. Fuentes GPL nuevas
en `C:/SkyClaw_Spike_Sandbox/mo2-joblist-20261113-01/sources/`, con worktrees
propios `.worktrees/joblist`, MO2 9c130cb y USVFS 9f7fd96. No escribir en las
copias anteriores, instalaciones reales, Golden Master o FrozenRuntime.

**Propiedad:** ni PPID, snapshot, PID/TID ni creation time autorizan una apertura
mutante. Cada operación usa el HANDLE original de su creador o un duplicado del
mismo objeto. Windows debe acreditar el Job antes del stub de inyección, DLLs
forzadas y entry point, incluidos los hijos que éstos creen.

## Secuencia y gates

- [x] Verificar bases, N3 idéntico y preservar seis RED históricos de autoridad.
- [x] Obtener fuentes completas pinned y revisar todos los cruces de inyección.
- [ ] Compilar USVFS baseline con SDK privado, sin reparar el SDK del sistema.
- [ ] TDD del proveedor nativo JobList y ownership. Probar inicialización de
      atributos, error de spawn, inyección, resume, cierre y reentrada.
- [ ] Integrar en el punto real de creación de MO2/USVFS conservando
      `beforeRun`, mappings, perfil, overwrite y forced libraries. Comparar
      export nativo contextual en proveedor USVFS contra cambio del core MO2.
      Un export scoped sólo permite un spike con TCB cerrado: callback directo
      síncrono, exactamente una creación, comparación de objeto de HANDLE de
      captura contra el devuelto, rechazo de reentrada/mismatch/740. No equivale
      a soportar todas las ramas Steam/admin/shell de MO2 sin guards adicionales.
- [ ] Eliminar reapertura del hilo en `tinjectlib/injectlib.cpp`; handles
      prestados no se cierran. La ruta nueva exige hThread original válido y
      no cae en enumeración de hilos ni en remote-thread fallback.
- [ ] Transferir hProcess/hThread originales al proxy cross-bitness mediante
      duplicados heredables y HANDLE_LIST; no OpenProcess/OpenThread por ids.
      Esperar proxy propio, comprobar exit code, cerrar cada recurso propio.
- [ ] VM aislada, instancia nueva, procesos sintéticos: pertenencia pre-entry
      desde DLL forzada, herencia, breakaway, canary de overlay y overwrite,
      timeout/cancelación/bridge-loss y ningún recurso ajeno mutado.
- [ ] Sólo tras esa prueba, reemplazar adopción del bridge y limpieza PID del
      worker. Mantener RED históricos sin borrarlos y añadir el censo completo
      de aperturas/terminaciones. Revalidar N3 en ambos caminos y sus callers.
- [ ] Revisión independiente, fuentes/binarios sellados, evidencia nativa,
      obligaciones GPL y dictamen N1/N2. Sin reconstruir RC5 ni ejecutar WB.

Si JobList falla realmente bajo USVFS, evaluar devolver los objetos originales
de proceso/hilo aún suspendidos. El proveedor USVFS puede retener un duplicado
del objeto original antes de que MO2 cierre su copia de hThread; eso se
identifica como duplicado, nunca se afirma transferencia del mismo valor raw.

## Evidencia y licencias

Evidencia nueva en `C:/SkyClaw_Spike_Sandbox/mo2-joblist-20261113-01/evidence`.
No se retocan resultados previos. Los tests de API falsa, lectura estática,
compilación y ejecución nativa se informan por separado. No se libera cuarentena
ni se hace rollback sin terminación acreditada.

MO2 y USVFS GPL-3.0-or-later permanecen fuera del árbol MIT. Cualquier binario
modificado distribuido exige conservar avisos/licencias, señalar modificaciones,
y entregar el código fuente correspondiente con scripts/material de build bajo
la GPL aplicable. El plan no promueve ni publica binarios. ADR0016 sigue asistida;
ADR0018 propuesta. No se invoca otro modelo/CLI externo en esta ejecución autónoma.
