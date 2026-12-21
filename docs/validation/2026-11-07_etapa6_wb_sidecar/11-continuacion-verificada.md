# Continuación verificada — 2026-11-09

**Dictamen actualizado:** port estrecho v315 y paridad contra su diálogo
instrumentado **PASS** en cinco fixtures; launcher stock, bridge y producción
**NO VERIFICADOS**. Ver «Port estrecho v315» al final. ADR 0016 sigue vigente.

Lo que sigue hasta esa sección conserva el snapshot de la continuación anterior.

Se continuó el worktree `research/etapa6-headless-wb` en `e41b22ce` y el
sidecar GPL separado `sidecar/wb315-headless` en `e769515311`. No se reinició
el spike, no se hizo merge/cherry-pick/push ni se modificó FrozenRuntime.
El ref local `main` se comprobó al comienzo y al cierre:
`6f10b31b6e9af47b80516e1d7d8e28d7ac86635f`; el `b0e30bbc` del handoff era histórico.

## Correcciones y procedencia del motor

**C1 confirmado:** [e9439a34e30dfe11f49b78709d4a83e42541f201](https://github.com/wrye-bash/wrye-bash/commit/e9439a34e30dfe11f49b78709d4a83e42541f201)
existe. Se inspeccionó el diff completo de sus tres archivos: 258 inserciones
en `barg.py`, `bash.py` y `patcher/patch_cli.py`. Introduce
`--build-bashed-patch` y llama a `build_bashed_patch`. Este último ya existía
en su padre, blob `c0a84c91cf211bc5028acb6b54e715208e2cd9db` de
`Mopy/bash/patcher/patch_builder.py`; **no existe en v315**.
La prueba pertinente de contención es
`git merge-base --is-ancestor e9439a34 v315` → **1**.
Comprobar sólo la relación inversa no demostraba esa afirmación.

**C2 confirmado contra el principal actual y el spike:** las allowlists son
`{health, loot_sort, texgen, dyndolod}` y `{texgen, dyndolod}` para sesiones.
`vfs_worker._validate_session_launch` exige game mode y switches de
TexGen/DynDOLOD, vincula `-p:` al perfil y `-o:` a su único mutation target.
`brokered_dyndolod` revalida el handoff; `vfs_attestation` y el probe del nieto
prueban visibilidad de la vista virtual. Nada de eso permite añadir un
ejecutable arbitrario. El handler específico sigue siendo diseño: no se cambió
ninguna allowlist, validación ni mecanismo de estas herramientas.

**Corrección adicional del informe heredado:** `d6590f895b` es un merge de
la rama experimental con v315. Respecto de v315 cambia **91 archivos,
5813 inserciones y 4362 eliminaciones**. Sólo en `patcher/` son siete archivos,
1294 inserciones y 213 eliminaciones; `mergers.py` cambia 173/102 líneas.
Es incorrecto llamarlo adaptación mínima o motor 315 sin modificaciones.
Se conserva como prototipo heredado, sin repetir ese merge.

Refs oficiales contrastados con `git ls-remote`:

| Base | SHA |
|---|---|
| v315 | `9b3e1c57a28f60580a6f15a7c0f5650a91781c89` |
| ut-750-patcher-config-hierarchy | `6a0988fdab571b0f58915dd6dac99e2124e68013` |
| ut-750-III-boot | `40305986da7a3b4e75363e06e77282b85827bfe2` |

Las issues [600](https://github.com/wrye-bash/wrye-bash/issues/600) y
[750](https://github.com/wrye-bash/wrye-bash/issues/750) siguen abiertas.
La actividad de #750 registra además el merge de III-boot a `dev` el 8 de
noviembre (`f016399`). No se incorporó ese cambio al motor evaluado.

## Qué se puede reutilizar y qué exige adaptación

| Pieza | Contrato y diferencia relevante |
|---|---|
| CLI e9439a34 | `_init_settings` importa `basher.constants/gui_patchers`; `_load_gui_patchers` importa `basher.patcher_dialog`. Además importa `bosh` antes de seleccionar juego. No sirve como entrada libre de GUI ni puede aplicarse intacto sobre v315. |
| `build_bashed_patch` de su padre | Separa ejecución, límites de masters, split, guardado y log mediante callbacks. El default de guardado/readme aún puede usar shell; el CLI lo reemplaza y desactiva shell. Requiere port porque v315 conserva esa orquestación en el diálogo. |
| `config_patchers.py` | `PatcherConfig.get_config/saveConfig` persisten atributos; `ListPatcherConfig` convierte nombres, valida candidatos y ordena; `ListMergerConfig` conserva elecciones de tags; `LeveledLists` instancia el patcher real. No importa GUI directamente, pero depende transitivamente del juego inicializado, `bosh`, defaults y APIs recientes de patchers. |
| `PatchBuilder` actual | La construcción pasó a `config_patchers.PatchBuilder.build_patch`: usa `PatchFile.init_patchers_data/initFactories/scanLoadMods/buildPatch`, guarda partes y persistencia. Ya no llama al módulo histórico `patch_builder.py`, ausente en este árbol. |
| ABI de `LeveledListsPatcher` | En v315 recibe lista de fuentes, `remove_empty` y `tag_choices`; en el árbol experimental recibe mapa fuente→tags y `remove_empty`. Copiar sólo `LeveledLists` nuevo sobre v315 pasa argumentos incompatibles. |

El port estrecho candidato debe conservar el merger de v315 y adaptar únicamente
configuración de `ListsMerger`, bootstrap cerrado, progreso, driver de construcción
y callbacks de guardado sin shell. No necesita todos los paneles ni otros patchers.
Eso es una propuesta concreta de recorte, **todavía no un port probado**.
No hay evidencia que justifique declarar mínimo el merge heredado.

`sources` configura las elecciones de tags del merger; no limita todos los
registros leídos a esos plugins. WB combina las listas del load order activo.
La fidelidad de tags automáticos en una modlist arbitraria sigue pendiente.

## Diff de esta continuación

Todo el código GPL permanece en `C:/SkyClaw_WB_Sidecar/wb-v315-headless`:

- `builder.py`: extrae la aplicación de config, deshabilita toda la familia
  salvo `ListsMerger` y rechaza que WB descarte una fuente del manifiesto.
- `builder.py`: reemplaza la autodetección del sidecar por reconocimiento
  exclusivamente dentro del juego declarado; nunca consulta registro ni cae a
  otra instalación. La instalación del hook respeta la inicialización de locale.
- `cli.py`: un JSON con `success=true` exige exit 0 tanto del proceso como del
  propio JSON. Ya no oculta un worker fallido. Aún falta impedir replays de un
  result preexistente cuando el worker termina 0 sin escribirlo.
- Tests reales de configuración y detección, y regresiones de exit codes.
- `experiments/continuation_probe.py`: fixture, copia privada, auditoría,
  ejecución y chequeo de registros. Es laboratorio, no bypass productivo.

No se modificó el motor WB en esta continuación. El frozen `dist/` heredado
**no contiene estos fixes**, no se reconstruyó y no queda validado por los tests
de fuente. El repo MIT recibe sólo documentación y evidencia JSON.

## E1 ejecutado

`tests/test_headless_config.py` carga las **32 clases reales** de Skyrim SE y
congela por igualdad literal sus identificadores. Usa metadata mínima de un
`PatchFile` como fixture; las clases, validación, lectura de config y serializador
son reales. Sólo `ListsMerger` queda habilitado; fuentes y tags explícitos
coinciden y sobreviven a `saveConfig → PickleDict.save/load → get_config`.
El import hook rechaza `wx`, `tkinter`, `bash.basher`, `bash.balt` y `bash.gui`.

Persistencia privada comprobada: `PickleDict.save` serializa `VDATA3`, `vdata`
y `pickled_data`, hace backup y reemplaza por temporal. `load` intenta el
backup ante corrupción. Es pickle confiable **sólo dentro de la copia privada**;
no debe importarse un Table.dat externo ni presentarse como API estable.

TDD: ocho fallos esperados iniciales (dos de config y seis de exit codes),
seguidos por tres fallos esperados al añadir la detección cerrada.
Suite final de fuente: **49 passed**, incluido roundtrip y detección inválida.

## E2 ejecutado en Windows nativo

La sonda crea un root nuevo, verifica reparse points en destinos, ancestros e
inputs, copia Mopy/Skyrim.esm/ejecutables desde el sandbox anterior y redirige
personal, local appdata, roaming, home, temporales y persistencia de WB.
Los ejecutables del juego sólo se copian: **no se ejecutan**. Antes del build
guarda preflight, inputs y snapshot SHA-256. No hay activación ni restauración
de producción; la copia y sus resultados se conservan para inspección.

Dos fixtures pisan **las mismas LVLI y LVLN** de `SkyClawListBase.esp`.
Cada uno agrega una referencia Skyrim distinta al elemento base; el chequeo
de resultado exige los tres IDs conocidos, sin implementar otro merger.

| Evidencia | Resultado real |
|---|---|
| `continuation-20261109-e2-v4` | exit **0**, build **1,344 s**, ESP **598 B** |
| Masters | `Skyrim.esm`, `SkyClawListBase.esp` |
| LVLI `0x01000800` | entradas `1099618`, `1100906`, `1107019` |
| LVLN `0x01000801` | entradas `3762`, `3763`, `3764` |
| SHA-256 ESP | `4B7CBE3F8317C0B6AB06B484FD94FE988526606E751D3502612E938DDE9180BC` |
| Verificador independiente de Sky-Claw | `success=true`, además del chequeo de las entradas |
| Imports gráficos | ninguno; hook activo durante toda la construcción |
| Auditoría Python | 81 eventos mutantes, todos dentro del root privado |
| `continuation-20261109-boot-error` | fallo inducido en `_import_deps`; exit del proceso 3, exit WB 1, sin GUI |
| `continuation-20261109-invalid-game` | falta launcher; rechazo sin autodetección ni GUI; proceso 3 |
| `continuation-20261109-final` | rechazo nativo por mutex WB, proceso 3/exit WB 2; otra sesión tenía WB abierto |

Root de evidencias: `C:/SkyClaw_Spike_Sandbox/spike-headless-wb/evidence/`.
Cada caso conserva manifest, preflight, before/after, stdout/stderr, JSON,
imports y terminación observada. El último intento incluye hashes de las
fuentes de la sonda y sidecar. Las instancias WB de la otra sesión quedaron intactas.

**Intentos fallidos conservados:** el primer fixture omitió el launcher que WB
usa para reconocer Skyrim SE. Su autodetección intentó seleccionar el juego
registrado en Steam. Se detuvieron exclusivamente los dos PIDs de esa sonda
(redirector del venv e intérprete), sin construir un parche. El hook de rechazo
de mutaciones Python fuera del root estaba instalado. No hay snapshot global
de producción que permita afirmar integridad exhaustiva de APIs nativas para
ese intento: no se lo presenta como aislamiento exitoso. Originó la corrección
de detección cerrada. Otro intento (`e2-v3`) agotó 45 s y terminó con exit 124;
la causa no quedó determinada. No se realizó rollback ni se ocultó el timeout.

La comprobación final del `plugins.txt` real dio
`967DB8C867492C03D1475071255FB839805E749C4BCD713B34149EC26AA3C13E`, igual
al handoff. Es un sentinel acotado, no prueba de ausencia de toda mutación.

**Mutaciones observadas adicionales:** aun con `activation=null`, WB normalizó
el `plugins.txt` privado (quitó el master implícito y agregó BP inactivo), creó
su backup, `Table.dat`, `BashSettings.dat`, backups del ESP, readmes, log y
temporales. El diseño anterior que enumeraba sólo ESP y activación era insuficiente.
El audit hook de Python es una defensa del experimento, no un sandbox del SO.

## E3, E4 y dependencias pendientes

**E3 NO VERIFICADO:** no hay baseline GUI de igual revisión/config/load order.
El merge altera incluso el merger; comparar este ESP con GUI 315 no demostraría
paridad de versión. No se ejecutó xEdit en esta continuación. El parser
independiente y las referencias esperadas validan E2, no reemplazan ese oráculo.

**E4 NO VERIFICADO:** se inspeccionó la configuración descartable
`mo2-install/ModOrganizer.ini` (juego sandbox, perfil `Etapa6Smoke`), pero no
había una sesión MO2/USVFS validada ni handler Wrye para lanzar el experimento.
No se lanzaron MO2, bridge ni build contra producción. El F3/H-7 histórico
es evidencia anterior; no se afirma que se haya reproducido hoy.

El código oficial de [MO2 RunCommand](https://github.com/ModOrganizer2/modorganizer/blob/master/src/commandline.cpp)
admite instancia `-i`, perfil `-p`, `run`, ejecutable configurado `-e`, argumentos
`-a` y cwd `-c`. Espera con `ForCommandLine`, pero devuelve 0 si `ProcessRunner`
no reporta `Error`; **no propaga aquí el código arbitrario del hijo**. Sirve de
diagnóstico con resultado del hijo y atestación separados. No se añade como bypass.
En WB, `-l/-p` siguen significando raíces de usuario, no `plugins.txt`.

En la revisión experimental el boot headless y sus errores probados no importan
GUI. Quedan `_import_wx`, `_main` y `_show_boot_popup` en el camino GUI;
el CLI histórico e943 aún importa basher y el boot/config de v315 necesita port.
El fixture final también probó que el mutex global impide otra instancia WB,
incluso entre copias/perfiles distintos. No se elimina esa protección.

Entorno real: Python **3.11.9 x64**, wxPython instalado **4.2.5** pero no importado,
pywin32 **311**, vdf **3.4**, PyYAML **6.0.3**, lxml **6.1.0**.
No se demuestra compatibilidad con otros entornos ni distribución frozen limpia.
El sidecar conserva la licencia GPL del árbol externo; no se copió código GPL
al repositorio MIT. La preparación de una distribución con sus fuentes sigue pendiente.

## Validación, riesgos y siguiente acción

- Sidecar: suite completa **49 passed**; ruff check y format de los cinco
  archivos Python tocados, aprobados; `git diff --check`, aprobado.
- Sky-Claw: **73 passed, 1 skipped** en verificador, comparador y
  `test_wrye_bash_headless_build.py`; sin cambios Python en este repo.
- No se ejecutó la suite completa de Sky-Claw ni se declara un gate global.

Antes de cualquier integración faltan: port estrecho con merger v315 inmutable
o decisión explícita de otra revisión; baseline GUI y oráculo; validación USVFS;
transacción sobre **todos** los escritores, lock compartido por recurso,
cancelación/kill tree verificados y cuarentena durable. El supervisor heredado
todavía ignora el resultado de `taskkill`, puede limpiar un lock ajeno y toma
snapshots antes del lock. El manifiesto aún no garantiza rechazo de reparse
points ni encierra todos los paths por sí mismo. El verificador no vincula
config/load order a una solicitud atestada y admite grupos vacíos; no certifica
intención de merge en una modlist arbitraria. Son barreras de producción,
no razones para descartar los experimentos ejecutados.

**Próxima acción concreta:** portar sólo la configuración de `ListsMerger`
y el driver al ABI de v315, fijar el hash de `mergers.py`, y repetir esta misma
fixture LVLI/LVLN antes de construir el baseline GUI de esa revisión.
Después validar el handler cerrado bajo MO2, con todos los mutation targets
anteriores, y mantener activación separada tras verificación independiente.
Ningún T-XX se cierra con esta continuación; no se reemplaza el fallback asistido.

## Port estrecho v315 — continuación del 2026-11-09

**Objetivo inmediato demostrado:** construir un Bashed Patch con el motor
auténtico de v315, sólo Leveled Lists, sin importar módulos gráficos en la
rama headless. No se adaptó el merge experimental de 91 archivos.

### Reconocimiento y preservación — PASS

El spike existe en `research/etapa6-headless-wb`, ahora `3fddad2b`, con
29 commits locales y 14 commits de `origin/main` ausentes. Se conservó íntegro,
incluido su untracked. `main` y `origin/main` se mantuvieron en `6f10b31b`;
`git ls-remote` confirmó ese SHA remoto. El sidecar heredado sigue en
`903cf7ed0b`. Baselines ejecutados: sidecar heredado **49 passed**;
Sky-Claw **73 passed, 1 skipped** en las tres suites de headless, resultado
del sidecar y comparador.

El trabajo nuevo está en dos worktrees registrados y ramas locales:

- Sky-Claw: `.worktrees/etapa6-wb-port`, `codex/etapa6-wb-port`.
- GPL: `.worktrees/wb315-ll-port`, `codex/wb315-ll-port`, del repo de WB.
  Commits `17bdd30a6b` (configuración) y `a54c6c6c3b` (laboratorio/paridad).

La creación gestionada de Codex quedó pendiente aun con el checkout materializado;
se usó el fallback manual permitido. El checkout gestionado nuevo, sin cambios
de contenido, quedó conservado; no se retiraron worktrees históricos.
No hubo merge, rebase, push, PR ni promoción.

### Implementación y motor — PASS acotado

Base oficial v315 `9b3e1c57a28f60580a6f15a7c0f5650a91781c89`.
El diff de **todo Mopy** se congela por enumeración: sólo `bash/parsers.py`,
que difiere el import de `balt.Progress` a su único consumidor gráfico,
`ScriptText.readFromMod`. No se reemplaza su clase de progreso en la GUI.
`mergers.py` mantiene SHA-256
`9867946a48a96010d2b4cbbe3266cd7194297e9535ecd62f24fb3d96dc511b4a`.

El paquete GPL `ll315/` permanece fuera de Sky-Claw MIT. Incluye contrato
cerrado del laboratorio, adaptación al ABI real de cinco argumentos de
`LeveledListsPatcher`, bootstrap exclusivo del juego declarado, driver PBash,
fixtures y oráculo. No necesita portar `PatcherConfig` ni las ramas ut-750.
Su vocabulario admite tags explícitos vacíos, Relev y Delev; una fuente ausente
o inactiva falla sin filtrado silencioso. La ejecución construye exactamente un
patcher. Los imports `wx`, `tkinter`, `basher`, `balt` y `gui` están vetados
durante toda la rama headless, no simulados con módulos falsos.

Cada corrida usa un destino nuevo dentro de `evidence/`, copia Mopy y el
adaptador, congela hashes y snapshot antes de ejecutar y conserva los resultados.
El master y ejecutables se copian del sandbox histórico; los ejecutables del
juego nunca se ejecutan. Los conflictos son plugins sintéticos. No se distribuye
el master de Skyrim con el código GPL.

### Build nativo y comparación GUI — PASS en las fixtures

Cinco escenarios, cada uno con LVLI, LVLN y LVSP del mismo plugin base:

| Caso | Propiedad ejercitada | Bytes headless / GUI |
|---|---|---|
| merge | Unión de inserciones de dos plugins | 762 / 762 |
| delev | Elimina una entrada del master y conserva el agregado del otro plugin | 708 / 708 |
| delev-control | Misma fixture sin Delev conserva aquella entrada | 762 / 762 |
| relev | Cambia nivel a 9 y cantidad a 2 en una referencia existente | 762 / 762 |
| relev-control | Misma fixture sin Relev conserva nivel/cantidad originales | 762 / 762 |

El tamaño es sólo inventario. El oráculo de fixture exige firma, dueño y FormID
exactos, masters `[Skyrim.esm, SkyClawListBase.esp]`, referencias, niveles y
cantidades; rechaza registros adicionales y duplicados. El comparador MIT de
Sky-Claw se ejecutó aparte y confirmó igualdad de inputs, masters, flags del
header, grupos y **todos los payloads** de los tres registros en los cinco pares;
ignora SNAM del header, que contiene la fecha del build. No compara todos los
campos de cabecera de cada registro ni certifica otras modlists.

El oráculo GUI crea controles wx reales y usa `PatchDialog.PatchExecute`
mediante el evento del botón Build Patch. Deshabilita por construcción toda
la familia salvo ListsMerger y observa la configuración efectiva. Los tags
vienen de SNAM de las fixtures. La GUI **no llama** al adaptador de patchers
de consola; comparte bootstrap privado de juego/bosh y esquema de entrada.
Se instrumentan el host de refresh, presentación final y errores. No se usaron
coordenadas ni Shift+F10. Esto acredita **diálogo instrumentado**, no smoke del
launcher stock ni interacción/configuración de un operador real.

### Verificación, fallos y límites

- Suite final Windows: **42 passed, 1 skipped**, **150,10 s**. El skip es el
  symlink real: Windows devolvió WinError 1314. Junction real y ancestro con
  junction sí se probaron. No se presenta el skip como cobertura nativa.
- TDD: fallos de import GUI/ABI, contrato, LVSP, tags originales y veredicto
  precedieron a sus correcciones. Dos mutantes en copias separadas fueron
  **KILLED** por tests específicos (identidad del override y falso éxito);
  baseline de mutación limpio y checkout sin mutar.
- El resultado del hijo se separa del veredicto final: exit 0 del motor con
  discrepancia semántica produce exit 6 y `success=false`. Un GRUP de tamaño
  cero ya no hace bucle. Se conservaron los fallos anteriores.
- Juego sin launcher: rechazo nativo, hijo exit **3**, sin autodetección ni GUI.
- Hubo un timeout exterior a 55 s durante la preparación de una copia: quedaron
  `game/` y `Mopy/` parciales, sin `before.json` ni registro del hijo. No había
  procesos coincidentes al auditar. Se conservó; el watchdog del test ahora
  contempla preparación y deadline del hijo (180 s frente a 45 s del hijo).
- Auditoría: **53** eventos mutantes por headless y **58** por GUI, todos dentro
  de su root. Los callbacks de archivos evitan shell/UAC. Es defensa Python,
  **no sandbox del SO** ni prueba exhaustiva de APIs nativas.
- Tests unitarios iniciales usaron el temporal predeterminado de pytest; se
  corrigió fijándolo en el worktree. No se afirma «cero escrituras fuera» de
  toda la sesión. El sentinel del `plugins.txt` real conserva `967DB8C8…`.
- Ruff check/format del laboratorio y `git diff --check` aprobaron.
  No se presenta este prototipo dinámico como tipado o distribución frozen
  certificados. No se ejecutó la suite completa de Sky-Claw.
- Sky-Claw final: Ruff check y format (**1055 archivos**) aprobados;
  `mypy sky_claw/ scripts/` (**437 archivos**) aprobado; suites relevantes
  **73 passed, 1 skipped** en **1,39 s**. Aplican las exenciones de mypy del
  repositorio; no se extrapola ese gate al adaptador GPL dinámico.

Comandos ejecutados desde cada checkout, con los venv existentes:

```powershell
# Checkout GPL (el -c evita heredar la configuración de Sky-Claw).
& 'C:/SkyClaw_Spike_Sandbox/spike-headless-wb/venv/Scripts/python.exe' -B -m pytest -c pyproject.toml -q tests --tb=short
& 'E:/Skyclaw_Main_Sync/.venv/Scripts/python.exe' -m ruff check --isolated ll315 tests
& 'E:/Skyclaw_Main_Sync/.venv/Scripts/python.exe' -m ruff format --isolated --check ll315 tests
# Checkout Sky-Claw.
& 'E:/Skyclaw_Main_Sync/.venv/Scripts/python.exe' -B -m pytest -q tests/test_wrye_bash_headless_build.py tests/test_wrye_bash_sidecar_result.py tests/test_plugin_semantic_compare.py --basetemp=.final-verification-tmp
& 'E:/Skyclaw_Main_Sync/.venv/Scripts/python.exe' -m ruff check sky_claw/ scripts/ tests/
& 'E:/Skyclaw_Main_Sync/.venv/Scripts/python.exe' -m ruff format --check sky_claw/ scripts/ tests/
& 'E:/Skyclaw_Main_Sync/.venv/Scripts/python.exe' -m mypy sky_claw/ scripts/
```

Evidencia central: [13-evidencia-port-v315.json](13-evidencia-port-v315.json).
Los roots de las diez corridas, hashes y comparaciones están enumerados allí;
en disco se conservan manifiestos, código congelado, before/after, audit,
imports, logs, `worker-result.json`, `verification.json` y `result.json`.
Las utilidades reproducibles son `tests/collect_parity.py` y
`tests/mutation_probe.py` del checkout GPL.

### VM por CLI — PASS de health nativo; WB bajo USVFS aún NOT VERIFIED

El operador prohibió Computer Use después del fallo de captura: la continuación
usa exclusivamente archivos, PowerShell y `vmrun`; no automatiza pantallas.
El operador inició `VMAuthdService` como administrador. Se observó el servicio
Running/Manual, sin modificarlo desde esta sesión.

El primer disco no tenía GPT ni instalación. La inspección de `boot.wim`
encontró el driver SAS, pero no el Parallel configurado en la VM; la ISO ya
usaba `efisys_noprompt.bin`. No se alteró su arranque. Con la VM apagada y
snapshot previo se cambió `lsilogic` a `lsisas1068`. El primer intento falló
por falta de slot PCIe; se conservó su resultado y se añadió el root port
necesario, dejando que VMware asigne el slot SCSI. El siguiente `start ...
nogui` terminó con éxito y comenzó a escribir en el disco virtual.

Una lectura XML demasiado amplia expuso en el output una credencial de la
cuenta descartable anterior. Antes de instalar se rotaron los dos valores en
una **copia privada** de la ISO. La comparación de los 4.898.324.480 bytes
permitió únicamente el cambio del XML; el medio original quedó intacto.
Los secretos nuevos no se imprimen ni se versionan. La utilidad GPL opcional
`tests/prepare_vm_cli_media.py` y sus cinco tests están en `ac714ec444`;
**5 passed en 0,17 s**, Ruff aislado check y format aprobados. No pertenece
al runtime del sidecar ni cambia las seis fuentes usadas en la paridad.

`guest-preflight.json` acredita a las 22:56:09 UTC: Windows 10 Enterprise LTSC
Evaluation, build 19044, `IMAGE_STATE_COMPLETE`, VMware Tools Running,
`MO2-AUDIT/Audit` sin administración, integridad media y Explorer en sesión 2.
No hay adaptadores de red y Defender sigue activo. Red, shares, USB, clipboard
y drag/drop de VMware siguen deshabilitados. No se restauró sobre un proceso
vivo. Esto verifica el SO invitado, **no** la salud del bridge.

Evidencia CLI centralizada en
`C:/SkyClaw_Spike_Sandbox/spike-headless-wb/evidence/v315-vm-cli-20261109-01/`:
pruebas de disco/boot, configuración, intentos de arranque, medio y preflight
del invitado. Se preparó un kit separado con MO2 oficial 2.5.2, Python embebido
3.11.9 firmado, fuente Sky-Claw fijada en `b3bf5e62`, masters sintéticos y perfil
`Etapa6CLI`. Usa el worker de desarrollo explícito, no acredita la distribución
congelada productiva. No copia configuraciones ni perfiles MO2 del host.

#### Health y negativos nativos

La copia oficial de MO2 2.5.2 falló primero con `0xc0000005` antes de conectar
el bridge. La VM tenía CRT 14.36 y la release exige 14.40. Se añadieron DLL
redistribuibles de Microsoft **sólo a la carpeta MO2 invitada** (14.51.36247.0,
firmas válidas; inventario en `crt-app-local-proof.json`). Se comprobó que MO2
cargaba esas versiones. No se modificó System32 ni se instaló CRT en el host.

La fixture tenía además un error propio: `Python Proxy/tryInit=true` no habilita
Python, sino que señala un inicio anterior fallido y abre una confirmación.
Se corrigió a `false` tras contrastarlo con el commit oficial `e11d5ec0`.
Los cierres de esos intentos habían dejado `plugin_loadcheck.tmp`; se preservó
completo fuera del directorio activo, con MO2 terminado y confirmando que su
última línea era `plugin_python`. No se automatizaron ni aceptaron diálogos.

El intento r4 conectó bridge y worker, pero falló cerrado por drift del perfil
durante el primer arranque de MO2. En r5 se usó la **misma instancia ya abierta**,
sin reinstalar el plugin ni iniciar otro MO2:

- **PASS nativo**, job `e8797e20-c01e-48a8-b878-0b66e0e907bb`, exit 0 y mensaje
  canónico vacío. Perfil `Etapa6CLI`, mod `AuditCanary`, ruta virtual
  `meshes/SkyClawAudit/only-in-overlay.txt`.
- Worker y nieto devolvieron el mismo SHA-256 `453bc5058c7bcb536c31b5dbf9e0686a95e83c5facdc32403b7ee08d77732e17`.
  El archivo siguió ausente del Data físico y los cinco masters sintéticos
  mantuvieron sus hashes.
- Los archivos del fingerprint conservaron sus hashes. MO2 creó además
  `lockedorder.txt`, fuera del conjunto que el contrato vigente fingerprinta;
  **no** se afirma que el perfil completo permaneció byte a byte idéntico.
- **4 negativos nativos aprobados**: lectura física sin USVFS y perfil incorrecto
  rechazados por la función real de atestación; segundo broker en otro proceso
  rechazado por exclusión; worker fuera del Job nombrado terminó con código 72.
  Los primeros dos son llamadas reales de lectura fuera de MO2, no launches
  negativos completos a través del bridge.
- Estado final: sólo MO2 seguía vivo; ningún Python/worker/SkyrimSE, sin lock de
  instancia ni loadcheck pendiente. Cero adaptadores de red y Defender activo.
  `vmrun stop ... soft` confirmó exit 0 y después **0 VMs activas**; no se
  restauró ningún snapshot ni se dejó la VM consumiendo memoria.

Evidencia: `health-r5-result.json`, `native-negative-result.json`,
`guest-final-state.json`, `shutdown.json`, scripts y logs del mismo root CLI.
`health_driver_r5.py` usa el broker/worker/atestación de Sky-Claw sin reemplazar
su lógica. `native_negative.py` registra separadamente el alcance de cada caso.
El comando oficial `run` se investigó en `src/commandline.cpp` de la release:
retorna 0 cuando el runner no devuelve `Error`; no se tomó como código del hijo.

**Límite:** se acredita health con Python embebido de desarrollo. No acredita
el ejecutable PyInstaller onefile, la carrera de su bootloader, un build WB
bajo USVFS ni la contención de todas las escrituras nativas. No se levantó H-7/F3
ni se amplió ninguna allowlist. Esta prueba no cierra toda la fase D.

Falta certificar el worker congelado, implementar el handler cerrado de WB y
verificar allí visibilidad de plugins,
proceso, cancelación, todos los escritores, activación y rollback. Las
allowlists TexGen/DynDOLOD no cambiaron. No se cableó un runner productivo.
**Stage 6 sigue ASISTIDA en producción. ADR 0018 sigue Propuesta.**
