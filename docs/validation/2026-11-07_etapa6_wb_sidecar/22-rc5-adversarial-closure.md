# RC5 — cierre adversarial y campaña integral

Continuación del checkpoint MIT `c593c2d4a67774d1f666f809b884aae663767f7d`.
La entrega y RC4 se conservan inmutables. ADR 0016 sigue vigente; ADR 0018 sigue
Propuesta. No se activa el ESP ni se modifica el algoritmo GPL.

## Inventario

CLAIM: un inventario sólo puede acreditar integridad si cualquier error relevante
de enumeración invalida toda la operación. EXTRACT: `inventory`, sus dos modos,
captura/verificación de copias y recuperación previa a mover destinos.

DOUBT: 17 RED reprodujeron acceso denegado, desaparición real de directorio, EIO,
omisión en raíz/subdirectorios, copia vacía ilegible y verificación live/backup/
stage. GREEN: 138 tests de inventario/transacción/binding/cleanup. La revisión
independiente ejecutó 50 tests y reproducciones adicionales de error durante
`next(scandir)`; retirar `onerror` en memoria volvió a aceptar inventarios parciales.

RECONCILE: `os.walk(... onerror=...)` propaga el error. No se cambian ownership,
terminalidad ni política de restauración. Junction NTFS preexistente sigue
rechazado. Los fallos inyectados no constituyen evidencia de una ACL real ni
confinamiento contra un escritor hostil con los mismos permisos.

## Trazabilidad

`wb315_candidate_lab.py` del recibo/build-source anterior tiene 899 CRLF,
41.543 bytes y SHA256
`2a8c27a52679b13a978d6befe5149002172ee5a76d183f6452027350acc762b5`.
El blob Git y source ZIP tienen LF, 40.644 bytes y SHA256
`4e2498d932aeacbcca4642661d3e9023b00fb78fda66b47ed101ba69d46a4850`.
La conversión exclusivamente CRLF→LF produce igualdad byte a byte. El recibo
identificaba la copia de compilación, no los bytes del ZIP fuente entregado.
También había hashes de specs calculados sobre strings LF, frente a archivos CRLF.
No se corrigen esos recibos históricos para ocultar la discrepancia.

La revisión independiente confrontó 1.611 fuentes, 480 archivos del snapshot y
1.063 del bundle, y comparó 299 objetos de código propios del PYZ más `__main__`
contra Git/source ZIP/build-source con CPython 3.11.9. El namespace restante es
sintético. Esto acredita correspondencia estática de código, no arranque/USVFS.
El código corregido debe reconstruirse: la entrega anterior conserva el defecto.

El nuevo sello usa blobs Git canónicos, sin filtros de checkout ni replacement
refs, y recorre el árbol completo aunque se invoque desde un subdirectorio.
El mismo ZIP se extrae para compilar y se entrega. Se verifican sus SHA256 raw y
todos los archivos/directorios antes/después del build; no se normalizan hashes.
RED/GREEN cubren WT CRLF/modificado, drift, faltantes, extras vacíos, ZIP alterado,
reproducibilidad, no reemplazo de entregas y refs Git de sustitución.

## Regresión y entorno

El gate real de worktrees del host sigue detectando siete rutas ajenas fuera de
convención; los 22 casos de política pasan. No es un defecto del inventario ni
se relaja la ancla. No se eliminan, mueven ni modifican worktrees históricos.

Resolución de validación: ejecutar la misma revisión comprometida en un clon
Git independiente de integración, con registro propio y
`SKYCLAW_WORKTREE_ROLE=integracion`, como permite AGENTS.md. El gate permanece
activo y enumera todo ese registro. Se conservan por separado FAIL del host y
resultado de integración; no se declara saneado el registro original.

## Gates todavía sujetos a ejecución

La evidencia nueva vive en `wb315-rc5-closure-20261112-01`. Los resultados finales
deben citar revisión, fuentes selladas y hashes binarios exactos. No se suman
suites solapadas ni se atribuye evidencia RC4 al RC5 corregido.

VM exclusiva: copia descartable con red/HGFS/clipboard deshabilitados; snapshot
`codex-rc5-before-final-20261112` anterior a la campaña. Al escribir este documento
VMAuthdService está Running pero no se ha iniciado la campaña del binario nuevo.
Sólo las evidencias posteriores pueden acreditar instalación, arranque integral,
cinco escenarios y fallos/recuperación del RC5. Activación transaccional sigue
siendo un gate separado; no se implementa activación productiva para cerrar RC5.

## Fallos encontrados por la ejecución integral

Se instaló en VM el EXE reconstruido desde `510e1922`, SHA256
`415447596af46a2edfaed725c3b47c08b23d8ad75dcc0de9aa6eab2609f59a2b`.
La fuente sellada y el árbol antes/después del build coincidieron. La regresión
de integración sobre esa revisión dio **1575 PASS, 28 SKIP** con el gate de
worktrees activo. Los SKIP de frozen no sustituyen la prueba VM.

El arranque real del modo asistido devolvió `SinRutasResolubles`: AppContext
seleccionaba el juego en Config pero el resolver sólo leía `SKYRIM_PATH`. Después,
opt-in sobre el mismo perfil falló con `FileExistsError 183` porque el recibo
asistido ya había creado `reports/<run>`. No se clasifican esas corridas como
builds USVFS exitosos ni se borra su evidencia para obtener verde.

Correcciones con RED/GREEN: la composición inyecta el juego, tanto getter validado
como raw usan esa selección sin fallback inválido; el directorio de prueba admite
el recibo del operador previo, lo conserva y reserva una única ejecución nativa
mediante creación no reemplazante. Dos procesos que vieron el directorio vacío
compiten por el mismo claim; sólo uno gana. La captura/recovery mantiene sus locks.

La revisión adversarial encontró dos hermanos de pérdida de recibos: fallo al
archivar y publicaciones concurrentes. Ahora se preserva la respuesta anterior
antes de dispatch y cada respuesta nueva en un historial exclusivo antes de
publicar atómicamente el canónico. El I/O se drena antes de propagar cancelación.
`native-wiring-reviewed.xml`: **124 PASS**. Estas correcciones requieren otro
binario RC5 sellado y repetir los gates integrales; el EXE 510e no queda aprobado.

La continuación ejecutó db52 integral en VM y quedó **RC5_BLOCKED** por identidad
de descendientes en el primer health. Evidencia, suites nativas, regresión y
condiciones de recuperación: [23-rc5-native-blocked.md](23-rc5-native-blocked.md).
