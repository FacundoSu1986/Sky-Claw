# Cierre N1/N2 — laboratorio JobList, 15/11/2026

**N1/N2 cerrados exclusivamente para la cadena dev x64 ensayada.** Campaña
integral: **18/18 PASS**, con revisión independiente de fuentes y evidencia.
Puede solicitarse autorización para reconstruir RC5 en la VM. El piloto, el
ejecutable congelado y Wrye Bash siguen pendientes de esa fase; producción no
está habilitada.

No hubo reconstrucción de RC5, ejecución de WB, push, PR, merge, despliegue ni
activación de parches. La VM terminó apagada mediante shutdown suave, después
de recoger la evidencia de terminación. Las cuarentenas permanecen guardadas.

## Cortes trazables

| Componente | Commit local | Uso acreditado |
|---|---|---|
| MIT, `codex/mo2-joblist-native` | `6ccb87dbf62b27d2906e4d5a8219891510fa177f` | Cápsula de 1182 archivos; campañas 11/12 con plugin instalado, cliente, broker y worker actuales |
| MIT, custodia posterior | `53e7cb32291c11c7c58dd04ec6f339488bfcbf97` | Sólo añade verificador de custodia y cuatro tests; conserva los bytes de la campaña |
| USVFS GPL, `codex/joblist-native` | `2d77ca77964b14eede3c68067e245090e70e9592` | Build normal x64/x86 y build de fallos x64; campaña integral x64 |
| MO2 GPL, `codex/joblist-native` | `5b6a443662320fb3788aefc045d7a5093c91abb8` | MO2 2.5.2 aislado, extensión de retorno sin diálogo y opción de catálogo congelado |

EXE MO2 ejecutado: SHA256
`2338a2ac324975017cc852461bb61506a0d4d694d35a27525d95feda4d1e5d36`.
Manifiesto del EXE y CRT privado, fijado en el código del arnés:
`993042918118877e9b38d0859aae1203a81988b241ced26b40c302d9fe2b3880`.
USVFS normal x64: `140acbabcd13bc7234cb03138ab987c7f468d3b0915301608ba70c6625c31132`.
USVFS de fallos x64: `78013ce48c26d3fae98f97d47d642dcdf0185c615d5f8678b8aaeeab5945a370`.

Los cortes iniciales `63610eab`/`ccb92ce6`, `c1dfee01`, N3 y las evidencias
anteriores se conservan. No se reescribieron ramas históricas. El engine WB
`mergers.py` conserva SHA256
`9867946a48a96010d2b4cbbe3266cd7194297e9535ecd62f24fb3d96dc511b4a`;
su worktree sigue en `0b180a7c8d08da0bed4aad64d0b248ff1e618b9a`.

## Cambio mínimo de MO2/USVFS

`usvfsJobLaunchActiveV1` informa el alcance TLS del callback nativo. MO2 consulta
la DLL ya cargada: un error dentro de ese alcance retorna al bridge sin abrir
el diálogo modal ni intentar elevación alternativa. Fuera del alcance o sin el
export se mantiene el comportamiento interactivo existente.

El lanzamiento sigue pasando por `IOrganizer.startApplication`, `beforeRun`,
selección efectiva de perfil, mappings, overwrite, forced libraries e inyección.
El Job se asocia durante CreateProcess; la autoridad son handles originales y
objetos de kernel. No se incorporó reapertura de PID para adopción o terminación.
Se mantienen el drenaje de raíz/Job, cierre por ownership y cuarentena ante
incertidumbre. La DLL normal no exporta los selectores de fault injection.

## Evidencia ejecutada

Raíz: `C:/SkyClaw_Spike_Sandbox/mo2-joblist-20261113-01/evidence/`.

| Ensayo | Resultado | Evidencia |
|---|---|---|
| Plugin completo y cadena integral | 18/18 PASS, campaña completa | `chain-integral-proof-12.zip`, `chain-report-12.json` |
| Reproducción del diálogo de creación | RED con MO2 original; GREEN con el candidato, retorno anterior a quit | `chain-integral-proof-07.zip`, `chain-report-11.json` |
| Proveedor nativo como componente | 13/13 PASS, control y teardown finalizados | `native-fault-proof-03.zip` |
| Consulta TLS y helper C++ | Dentro=1, fuera/otro hilo=0; compatibilidad sin export | `scope-query-kit-01-report.json` |
| Seis familias Windows | 48 PASS, 2 SKIP; cero monitores restantes | `windows-tests-10-proof.zip` |
| Regresión host final | 145 PASS, 1 SKIP de caso exclusivo fuera de Windows | `host-final-green-15.xml` |
| Gates completos | Ruff check PASS; format 1115 archivos PASS; mypy 460 archivos PASS | `ruff-final-*.txt`, `mypy-final-15.txt` |
| Custodia histórica | Un marcador anidado; hash original conservado | `historical-custody-13.zip`, `audit-history-13.json` |

Windows10 se ejecutó desde MIT `863d2e2fdfc34d67ecee6bf0cf3bcce41f494fdc`.
Los 485 archivos de producto, seis familias y fixture coinciden **raw** con el
corte integral: `windows10-final-candidate-raw-identity.json`. No se presenta
esa comparación como una nueva ejecución ni como equivalencia de todo el árbol.
Los filtros de warnings de threads/unraisable fueron bloqueantes. Los dos SKIP
son los casos del ejecutable congelado ausente: **no ejecutados**.
Las exclusiones de mypy del repositorio siguen vigentes; su PASS no amplía esa
cobertura.

La campaña integral acredita init/configuración/socket/preflight reales; A/B
obtienen canarios distintos y attestation coincidente en worker y nieto. La
identidad ajena se rechaza dejando vivo e intacto el control. Cancelación usa
Task.cancel del caller, deadline usa el temporizador real, socket-loss corta TCP.
Los tres disparadores ocurren después del hello real, con downstream retenido
antes de autorizar el trabajo. **Acreditan cleanup del worker conectado; queda
pendiente cancelación durante una herramienta/nieto ya despachado.**

Los doce puntos cubren creación, atributos/asociación JobList, inyección tardía,
resume, devolución de handles, cierres y duplicación de raíz/Job. Todos retornan
antes del quit, con `fixture_cleanup=false`, raíz señalada cuando existe, Job
observado vacío, ownership y controles ajenos verificados. Los puntos 1–11
conservan cuarentena/veto; el 12 falla antes del callback y no crea raíz. El corte
TCP conserva cuarentena aunque el observador local acredite árbol terminado.
Esto no autoriza liberación automática ni rollback sobre terminalidad incierta.

## Defectos encontrados y correcciones conservadas

- **Diálogo modal:** el fallo de creación original sólo retornaba al cerrar el
  arnés. Se conserva como FAIL; la extensión aislada lo hizo pasar sin ese cierre.
- **Falso cierre confirmado:** el arnés contaba la entrada al CloseHandle. La
  extracción del comportamiento anterior reprodujo tres fallos; ambos gates
  expusieron 23 fallos antes del fix. Ahora se exigen intento único y retorno
  normal del wrapper sin error. También se prueba el desenrollado por excepción,
  KeyboardInterrupt/SystemExit y retorno None. Campaña 12 confirma ese cierre.
- **Fuentes alteradas por lupdate:** el empaquetado rechazó un catálogo reescrito.
  Se conserva la salida y se añadió una opción de build default ON; en el lab se
  usa OFF con catálogos de plantilla. El build final pasó el hash de sus fuentes.
- **Colector de custodia:** `audit-final-12.json` buscó sólo en raíz y registró
  false. Permanece intacto. El test anidado reprodujo el fallo; el addendum 13
  ejecutó el verificador congelado y exportó los bytes históricos para contraste.

El marcador histórico sigue en
`mo2-18529470f8140e1d/.mo2-18529470f8140e1d.quarantine`, con SHA256
`b5f971f9c7af3822d3a2b0e8c7e36f81ad0d6c2f5a16de795ed7f02806ece534`.
No fue liberado, restaurado ni reescrito. La fuente/artefactos se comparan por
bytes; no se normaliza CRLF/LF para admitir pins de ejecución.

## Dictamen independiente y siguiente gate

El revisor independiente contrastó hashes, protocolo, ledger, cierres, fuentes,
pins y cuarentenas. Admite cierre N1/N2 **dev x64** sin P0/P1 abiertos en ese
alcance. La transcripción está en `independent-safety-review-15.md` de evidencia.

**GO para solicitar la reconstrucción aislada de RC5. NO-GO para piloto o
producción todavía.** Con autorización corresponde construir el candidato real,
ejecutar el worker congelado, repetir los cinco fixtures WB y los gates de
instalación, arranque, cancelación activa, timeout, desconexión, rollback y
cuarentena desde ese candidato. Los PASS WB del 11/11 se conservan como evidencia
histórica; no acreditan el nuevo candidato. ADR 0016 sigue asistida y ADR 0018
sigue propuesta; no se cambia el flag productivo de contención.

## Licencias y entrega

MIT, USVFS GPL y MO2 GPL permanecen separados. El ZIP del laboratorio conserva
fuentes, avisos, pins, scripts y evidencia; no es un release RC5 ni un instalador.
No contiene SDKs propietarios, CRT/Qt de distribución, credenciales VMware,
Skyrim ni perfiles personales. Los binarios de ensayo siguen en el laboratorio.

Una eventual distribución de MO2/USVFS modificados debe conservar GPL/avisos,
identificar cambios y proporcionar la fuente correspondiente exacta, incluyendo
material necesario de compilación/instalación y las obligaciones de dependencias.
Un diff o separar procesos/carpetas no sustituye esas obligaciones. Ver
`GPL-MO2/source/modorganizer/JOBLIST-LAB.md` en la entrega y las licencias
originales. El permiso actual no incluye publicación ni despliegue.
