# RC4 integral para VM — cierre ejecutado, 2026-11-11

**PASS de los gates de esta fase. GO limitado al piloto sintético controlado en
VM descartable, usando la distribución onedir. NO-GO para producción.**

Evidencia central:
`C:/SkyClaw_Spike_Sandbox/spike-headless-wb/evidence/wb315-rc-20261111-05/`.
La revisión independiente contrastó hashes, XML, estados y artefactos y no
encontró defectos importantes dentro de este alcance.

## 1. Candidatos e identidad

| Componente | Commit de fuente del ejecutable | SHA-256 del ejecutable |
|---|---|---|
| Sky-Claw MIT, app completa onedir | `80c380b852a2bc4422ac55764b15d8cd96793f14` | `f4a42bd097835efcc803d6379cab72737c3867f05a6ed8b71b0f265b3ee883b8` |
| Sidecar WB 315 GPL | `0b180a7c8d08da0bed4aad64d0b248ff1e618b9a` | `b88c04f22c8ec683a6f9e5d667eac0b8e147d9f1262dcf8cde4ba8c82e06ef65` |

Paquetes probados desde instalación nueva:

- `SkyClaw-MIT-RC4.zip`: `1f8be2ec28d1b79c8905db1183e5273b378148ca8657a12b9710cc7ea2f5d40c`.
- `WB315-GPL-RC4.zip`: `fa06480b1714d54db76176e2ba27b6f8d976ebae38fa6e57d398ac43e03074b1`.

Se utilizó el spec oficial completo, conservando `Analysis` y `PYZ`; todos sus
179 binarios y 883 datos pasan a `COLLECT`, junto con 2991 módulos puros. El
bundle contiene 1063 archivos. El instalador verificó 2087 archivos entre app,
fixtures y distribución GPL. El mismo `SkyClawApp.exe` fue controlador y worker;
no se sustituyó por un worker reducido ni por ejecución directa de módulos.

El modo de laboratorio es opt-in y exige máquina, raíz, imagen e inventario
admitidos. El motor GPL continúa en otro proceso y paquete, con fuentes y
licencias separadas. `mergers.py` permanece sin cambios, SHA-256
`9867946a48a96010d2b4cbbe3266cd7194297e9535ecd62f24fb3d96dc511b4a`.

## 2. Bridge y build real bajo USVFS

La aplicación preparó perfiles portables nuevos `WB315RC`, lanzó MO2 por CLI,
instaló su bridge oficial y comprobó worker y nieto con health/atestación antes
de despachar `wrye_bash`. Los plugins sintéticos eran visibles virtualmente y
estaban ausentes del Data físico. No hubo GUI de WB ni intervención humana en
los builds. Los cinco ESP quedaron inactivos.

| Escenario | Job real | Comparación GUI 315 desde host |
|---|---|---|
| merge | `875c1df9-d18a-481a-a39d-5377c82b423d` | PASS |
| Delev | `e8cb030a-685e-48fc-b6a6-4edc6701ae39` | PASS |
| Delev control | `c3b63ba9-f728-4600-a48b-248ba095035f` | PASS |
| Relev | `8ad78332-51fd-4f23-88c4-acb51e951f2e` | PASS |
| Relev control | `e8bbcc45-ff66-4bf3-99fc-4ee347dc5b68` | PASS |

Cada artefacto tiene tres registros LVLI/LVLN/LVSP. El comparador MIT del host
leyó los ESP exportados y los baselines GUI versionados, comprobando masters,
cabecera salvo SNAM, grupos, FormIDs y contenido. Verificó también patcher único,
hash del merger, ausencia de imports GUI, hashes de inputs/mods, Data físico e
inventario de evidencia. Cada audit Python registró 54 eventos y cero
violaciones. No se aceptó éxito sólo por código de salida o presencia del ESP.

## 3. Fallos, terminalidad y rollback

| Caso del paquete real | Resultado | Estado final | Rollback |
|---|---|---|---|
| Cancelación con sidecar vivo | `VfsJobCancelledError` | confirmed / true / false | Verificado por hashes |
| Timeout 0.6 s | `VfsJobTimeoutError` | confirmed / true / false | Verificado por hashes |
| Drift del EXE GPL | `VfsSessionProtocolError` | confirmed / true / false | Verificado por hashes |
| Pérdida del bridge/MO2 | `VfsJobTimeoutError` | unknown / false / true | Vetado; no ejecutado |

Los booleanos de la columna son `confirmed_terminal / terminality_unknown`.
La pérdida del bridge dejó una cuarentena durable, exportada como evidencia.
Reinstanciar el broker sobre el mismo estado rechazó la admisión con
`VfsInstanceQuarantinedError`. El censo final confirmó cero procesos del
candidato, cero nombres no inspeccionables y cero locks de estado; la cuarentena
intencional se conservó. Los nueve reportes verificaron el candidato sin drift.

## 4. Correcciones y tests realmente ejecutados

- HANDLE con dueño único desde post-spawn, incluyendo assign/adopción/ack,
  excepción antes del monitor, fallo de monitor y cierre fallido. Esperar no
  consume el HANDLE; el controlador lo cierra una sola vez. Drenaje de launches,
  monitores y envío terminal antes de cerrar el event loop, sin esperar en Qt.
- Estado público único pending/confirmed/unknown, sincronizado aunque el caller
  no consuma el driver. Errores de teardown/envío incierto conservan veto de
  rollback en submit, sesión y adaptadores. Se corrigió el false/false histórico.
- Cierre del MO2 propio también si health rechaza antes de lanzar WB. Búsqueda
  DLL saneada sólo durante su Popen síncrono y restauración comprobada; el dueño
  queda retenido si falla esa restauración.
- Arnés tardío basado en salida observada, no en dormir 8/12 segundos. Exige
  código 72 también en frozen. Un timeout recoge hijos antes de matar la raíz;
  el nuevo padre/hijo real reprodujo el leak en rojo y pasó tras la corrección.

| Validación | Resultado ejecutado |
|---|---|
| Regresión fuente VFS/MO2/WB/TexGen, commit 80c380b8 | 1445 PASS, 31 SKIP |
| Regresión adicional DynDOLOD, módulos sin cambios posteriores | 464 PASS, 4 SKIP |
| Windows VM, procesos/Jobs y worker congelado del RC4 | 35 PASS, 0 SKIP |
| Windows VM, timeout del árbol del arnés | 1 PASS, 0 SKIP |
| Integrales desde RC4 instalado | 5 builds + 4 fallos PASS |
| Ruff check/format | PASS, 1071 archivos |
| Mypy de módulos modificados | PASS |

Los tests nativos se ejecutaron con
`-W error::pytest.PytestUnhandledThreadExceptionWarning`; los XML y logs no tienen
ese warning. Los adversariales de perfil, pérdida de visibilidad, locks ajenos,
escrituras, error de build y falso resultado también están en las suites fuente;
no se presentan todos ellos como pruebas integrales nativas de MO2.

## 5. Evidencia, seguridad y límites

`executed-proof.zip` contiene 136 archivos; SHA-256
`ccf6ebfa66f9caa92e87bf0c584030d1e21eb86171dfec082ab3678e36a914cd`.
`independent-verification.json` confirma los cinco artefactos y cuatro fallos;
`final-process-proof.json` contiene el censo y la cuarentena retenida.

Se usó una copia de la VM descartable, sin red, USB, HGFS ni clipboard. La VM
original no se revirtió. Antes de restaurar la copia se guardaron un snapshot y
la evidencia exportada verificada. No hubo acceso del sidecar a instalaciones ni
carpetas del host. El audit Python y los hashes de destinos no equivalen a una
traza de todos los syscalls nativos ni habilitan ejecución fuera de esa VM.

Las ramas históricas conservan sus SHA: MIT etapa6 `48d1d7ad`, continuación
`57437884`, GPL LL port `ac714ec4`. No se modificaron main, Golden Master,
FrozenRuntime ni perfiles productivos. No hubo push, PR, merge o despliegue.
No se usó Computer Use, RPA por coordenadas ni UIA.

## 6. Pendientes y dictamen

**GO únicamente para piloto sintético controlado en VM con este RC4 onedir.**
No certifica modpacks/perfiles reales, activación del parche, GUI completa ni
otros pipelines productivos. ADR 0016 sigue asistido; ADR 0018 sigue Propuesta.

Los onefile anteriores fallaron health/arranque bajo MO2; se conservan sus
reportes. Onefile con la última corrección DLL no fue revalidado y no se declara
resuelto. No se heredan sus PASS al paquete final. La variante onedir y su
empaquetador íntegro fueron revisados antes de repetir todos los gates.

Windows evaluativo de la VM expira y provoca apagados; un piloto prolongado
requiere Windows válido. Las pruebas, exportación y censo terminaron antes del
apagado posterior de la VM. No se alteró su activación.

La corrección DLL sigue el mecanismo documentado por
[PyInstaller 6.10](https://pyinstaller.org/en/v6.10.0/common-issues-and-pitfalls.html#launching-external-programs-from-the-frozen-application).
Freezer fijado en 6.10.0; wheel, URL y SHA están en `freezer-pin.json`.
