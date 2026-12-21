# MO2 JobList: consumidores MIT y gates pendientes

Fecha: 2026-11-14. Base de código `c1dfee01`, rama aislada
`codex/mo2-joblist-native`. **N1/N2 abiertos; NO-GO para RC5, WB y producción.**
No push, PR, merge, reconstrucción de RC5 ni liberación de cuarentena.

## Revisión de consistencia solicitada

1. El export ausente producía un `AttributeError` fuera de la lista de errores
   de `IPlugin.init`. Se convierte únicamente ese error de lookup en
   `NativeLaunchError`, con causa enlazada, en `kernel_launch.py`. No se amplía
   indiscriminadamente el catch del plugin. El MO2 2.5.2 fijado declara `usvfs`
   como dependencia directa del target `organizer` (`src/CMakeLists.txt`) y su
   `OrganizerCore` contiene un `UsvfsConnector` que invoca exports USVFS. Esto
   respalda exigir el módulo cargado en init para esa copia; no acredita el orden
   de carga de otros builds. Ausencia del módulo rechaza, sin LoadLibrary de
   reemplazo. Los smokes anteriores ejecutaron la factory después de init, desde
   un temporizador: no constituyen un test de `SkyClawBridgePlugin.init` completo.
2. `_regular_confined` convierte a ruta absoluta léxica antes de recorrer `lstat`;
   resolver primero y recorrer sólo el resultado ocultaría reparse points.
   Después de validar el ejecutable MO2 se usa su padre canónico para `mods`:
   una raíz relativa no puede eludir la exclusión del worker bajo mods.
3. La cancelación iniciaba reap en el cuerpo y podía repetirlo en finally si
   fallaba. Ahora sólo finally lo inicia. Se cancelan los drenajes, se termina y
   recoge el hijo propio, se libera transporte y después se espera `gather`.
   Fallo de reap conserva incertidumbre; cerrar transporte no la convierte en
   terminación confirmada. Se reprodujeron los dos defectos con tests de error y
   un drenaje que espera la terminación en su propio finally.
4. No confundir los seis archivos de `legacy-consumer-tests-c1dfee01` con las
   seis familias Windows de `regression-scope.json`. Los primeros ya fueron
   parcialmente migrados y conservan sus blobs originales; las segundas estaban
   excluidas del host y tenían callers incompatibles. Su migración está en curso,
   sin presentar el fixture falso de lifecycle como evidencia del kernel.

`user-review-red.xml`: seis fallos iniciales. Tras separar el guard de laboratorio,
`loader-red2.xml` reproduce específicamente export ausente y las dos rutas
relativas: tres fallos, un aprobado. `user-review-green.xml`: **62 PASS** con
los cambios. Estos son tests de lógica/dobles; aún deben revalidarse nativamente.

**Actualización posterior:** probar la factory desde IPlugin.init reveló que
managedGame todavía era None. Se difirió sólo el binding del juego efectivo a
execute, antes del callback; los controles estáticos y del módulo siguen en
init. `managed-init-red/green`: 1 FAIL → 63 PASS.
`regression-managed-init.xml`: 908 PASS, 21 SKIP (sin las seis familias nativas
del host). `mit-worker-16-proof.zip` pasa los cuatro casos del worker actual y
verifica 467 hashes. Las seis familias Windows, con USVFS real como componente,
tienen 48 PASS y dos omisiones del congelado en `windows-tests-08-proof.zip`;
no equivalen a toda la CI ni al plugin integrado. El detalle y los intentos
fallidos están en `2026-11-14_contraste_auditoria_joblist.md`.

## Evidencia y alcance

Raíz externa de evidencia:
`C:/SkyClaw_Spike_Sandbox/mo2-joblist-20261113-01/evidence`.

| Evidencia | Resultado ejecutado | Límite |
|---|---|---|
| `regression-fourth.xml` | 893 PASS, 21 SKIP | Anterior a restauración de clasificación y cambios actuales; seis familias nativas excluidas |
| `classification-restored.xml` | 22 PASS | Matriz de errores, conservación de tipo y ancla restauradas |
| `mit-consumer-02-proof.zip` | Cinco casos C, 63 hashes verificados | Controller/factory reales en MO2; timeout invoca cancel manual y disconnect invoca stop, no fallo de socket |
| `mit-worker-03-proof.zip` | Cuatro casos Python, 466 hashes y tres pares de overwrite verificados | Identidad propia y run_brokered_process; sin sesión broker; código anterior al nuevo fix de reap/rutas/export |
| `mit-consumers-review-02.*` | Revisión estática independiente, tres hallazgos cerrados | Anterior al delta actual; no es ejecución nativa |
| `mit-test-migration-review.*` | P1 Windows abierto; clasificación restaurada | Revisión de tests, no certificación de todo el gate |

El intento `mit-consumer-01-proof.zip` permanece **fallido**: cancel/disconnect
cortaron entre la escritura raw y virtual del fixture. El segundo espera ambas
escrituras de preparación; no se cambió producto entre esos intentos. El arnés
MO2 anterior basado en assert bajo optimize=2 permanece rechazado en su evidencia.

Los smokes no ejecutaron WB. No equivalen a reconstruir un candidato integral ni
a levantar `_CONTENCION_DEL_WORKER_VERIFICADA`. ADR0016 sigue asistida y ADR0018
sigue propuesta. La cuarentena previa permanece con SHA256
`b5f971f9c7af3822d3a2b0e8c7e36f81ad0d6c2f5a16de795ed7f02806ece534`.

## Custodia de tests y CRLF/LF

Los seis RED históricos de autoridad se preservan en el archivo original
`wb315-identity-20261113-01/test_identity_authority_red.py` y sus logs. Retirar una
API insegura no vuelve verdes esos RED por AttributeError: se conserva el archivo
y se añaden pruebas del mecanismo nuevo, sin shims, xfail ni skips para esconder
el defecto. El control parametrizado con seis etiquetas en
`test_vfs_kernel_authority.py` usa una misma trampa: **no representa seis
simulaciones distintas** de reciclaje/PPID. Las anclas AST de ausencia de APIs
mutantes complementan ese control.

`legacy-consumer-tests-c1dfee01` y `native-tests-c1dfee01` conservan blobs Git y
hashes raw. Los tres tests de clasificación restaurados ya no deben figurar como
cobertura retirada en el mapa de migración.

La revisión N3 comparó nueve cuerpos seleccionados con `c1dfee01` mediante AST y
texto con saltos normalizados. **Esto prueba preservación de esos cuerpos, no
identidad byte a byte de archivos completos ni equivalencia de todos sus callers.**
Git puede convertir CRLF/LF en el checkout. Los hashes de cápsulas, binarios,
artefactos y bytes archivados siempre se calculan sin normalizar. Los hashes
normalizados de fuente no reemplazan los pins de ejecución, ni demuestran un
build reproducible. Una revisión que precede a cambios nuevos no los cubre.

## GPL y redistribución

Fuentes GPL aisladas:
`C:/SkyClaw_Spike_Sandbox/mo2-joblist-20261113-01/sources/`.
MO2 base `9c130cbf2fc7225fb2916e46419af50671772aa0` (2.5.2), sin cambios al
core; USVFS base `9f7fd9660d51784aa2117cb45f2095e87312d558`, prototipo
`6baeaf388237be5be50e4cdb6f6a9fb13dc6e62b` más cambios de fixtures pendientes.
El adaptador MIT describe el ABI; no copia el merger ni la implementación GPL.

El `LICENSE` de USVFS fijado declara GPL-3.0-or-later y permisos adicionales de
sección 7 para enlazar y distribuir **binarios sin modificar**, sujetos a software
FOSS, atribución/licencia/enlace en UI y documentación, y ausencia de software
propietario en esa vinculación/distribución. No se debe invocar el permiso de
binarios sin modificar para este proveedor modificado. Conservar el texto exacto
de esos permisos y avisos; no sustituirlo por una etiqueta genérica MIT/GPL.

Antes de distribuir binarios GPL modificados se deberá entregar el código fuente
correspondiente de la versión distribuida, sus modificaciones identificadas y
fechadas, licencias/avisos, dependencias y material de build pertinente, bajo la
GPL aplicable. Las secciones 4–6 de la
[GPLv3](https://www.gnu.org/licenses/gpl-3.0.html) distinguen copias, fuentes
modificadas y distribución en forma no fuente. La revisión local se apoya también
en los textos completos de LICENSE de ambos repos fijados; no se certifica aquí
un paquete redistribuible ni se presume que separar procesos resuelva por sí solo
la compatibilidad de un conjunto.

No empaquetar credenciales VMware, Skyrim, perfiles personales, SDKs propietarios
ni instalaciones reales. Los SDKs privados usados para compilar son herramientas
del laboratorio: su hash no concede derechos de redistribución. Revisar también
licencias y avisos de submódulos/terceros. Mantener separados los paquetes y fuentes
MIT/GPL; documentar los comandos y pins de build antes de publicar. **No se ha
autorizado ninguna publicación o distribución de candidato.**

## Siguientes gates

- Terminar migración de seis familias Windows, con productor nativo real pinneado
  y sin reapertura mutante de PID. Ausencia del proveedor requerido es fallo de
  setup, no una omisión que cierre el gate. El fixture de componente no sustituye
  el lanzamiento completo de MO2.
- Ejecutar esa colección exclusivamente en la VM aislada; revalidar después los
  consumidores corregidos por esta revisión, incluyendo init/export ausente.
- Completar fault injection nativa de creación, inyección, resume y cierres del
  proveedor/proxy, además de las revisiones estáticas existentes.
- Revisar de forma independiente el delta actual, conservar evidencia y fijar
  commits locales. No reconstruir RC5 ni ejecutar WB antes de cerrar N1/N2.
