# Continuación ejecutada — 2026-11-11

**Dictamen: PASS de la demostración de laboratorio.** Sky-Claw operó el sidecar
GPL de WB 315 por el bridge oficial, dentro de MO2/USVFS, sin GUI de WB ni acciones
humanas durante el build. Se ejecutaron separadamente el worker de desarrollo y
un worker VFS congelado onefile. Ambos generaron un parche LL ONLY semánticamente
equivalente al baseline GUI WB 315 existente. No se activó ninguno.

Esto no habilita producción: etapa 6 conserva ADR 0016 y ADR 0018 sigue propuesta.

## 1. Estado real del bridge y trazabilidad

- MIT: rama nueva `codex/wb315-native-bridge`, base `86c895ba`. Commits locales:
  `a216022a` (terminalidad), `48f75631` (contrato/handler), `3f9dfd7c` (cleanup de
  procesos) y `8e1d1fc0` (wiring y correcciones encontradas bajo USVFS).
- GPL: rama nueva `codex/wb315-usvfs-native`, commits `420ab2f528` y `0b180a7c8d`.
- Históricos preservados: `codex/etapa6-wb-port = 48d1d7adc3fc`,
  `codex/wb315-ll-port = ac714ec444c3`, continuación anterior `57437884ee64`.
- `mergers.py` sigue en
  `9867946a48a96010d2b4cbbe3266cd7194297e9535ecd62f24fb3d96dc511b4a`.
- Se usó VMware CLI; ningún Computer Use, RPA, push, merge ni cambio a main,
  Golden Master, FrozenRuntime o perfiles de producción.
- Health nativo del 10/11: job `ba04bf2f-6c50-4891-9d80-8185aa421b7d` PASS.
  Los builds siguientes acreditan además el bridge con el protocolo endurecido.

El nuevo ID `wrye_bash` tiene handler y validador propios. No admite executable,
argv, shell ni env en el payload. El catálogo opt-in fija versión, inventario
completo, perfil y raíces; está ausente por defecto. TexGen y DynDOLOD conservan
su contrato y validador. No se incorporó este camino a GUI, agente LLM o pipeline
productivo. Código GPL y sus fuentes/licencia permanecen en el sidecar separado.

## 2. Build bajo USVFS

VM: `MO2 Audit rc.2 - isolated test`, MO2 2.5.2, perfil portátil `WB315Native`.
El único master en Data físico era `Skyrim.esm`. Los tres ESP sintéticos estaban
en `MO2/mods/SyntheticLists`; fueron visibles en worker, nieto de atestación y
sidecar. El Data físico no recibió los plugins ni el parche. El ESP apareció en
el overwrite físico y en la vista virtual del sidecar.

| Ejecución | Job | Resultado |
|---|---|---|
| Desarrollo, Python embebido 3.11.9 | `5b040508-2386-40c7-a9e3-3dae3bb15b9c` | PASS |
| Worker VFS onefile congelado | `b314e7de-7be5-4152-83ad-8a3ded73e0d9` | PASS |

Configuración efectiva en ambos: sólo `LeveledListsPatcher`, fuentes
`SkyClawFixtureA.esp` y `SkyClawFixtureB.esp`, sin tags, y
`remove_empty_sublists=false`. Orden efectivo:
`Skyrim.esm`, `SkyClawListBase.esp`, `SkyClawFixtureA.esp`, `SkyClawFixtureB.esp`.

Sidecar onedir final SHA-256:
`b88c04f22c8ec683a6f9e5d667eac0b8e147d9f1262dcf8cde4ba8c82e06ef65`.
Worker VFS congelado final SHA-256:
`960277a6e569566dfcfa137919db28227c7d069e43d12d095623c38bcea89f2b`.

## 3. Comparación semántica independiente

Se verificó en el worker, en el controlador fuera de USVFS y nuevamente en el
host sobre los ESP exportados, usando exclusivamente el parser/comparador MIT.
No se ejecutó el motor WB experimental en el host en esta continuación.

Los dos ESP tienen 762 bytes, masters `Skyrim.esm` y `SkyClawListBase.esp`, y
exactamente tres overrides: LVLI `0x01000800`, LVLN `0x01000801`, LVSP `0x01000802`.
Masters, flags, estructura de grupos, FormIDs y payloads coinciden con el baseline
`v315-gui-06ab2eee3ee3413d95aa1bccf4f2de60`. Sólo se omite TES4/SNAM neutral,
con la receta de comparación ya usada por la evidencia anterior.

Los hashes binarios difieren, lo que no se ocultó ni se tomó como equivalencia:

- Desarrollo: `ccf63ac505ace1cd9caf2073e3249dd303ef095a6a63b0ffcab461545eb69397`.
- Congelado: `c650fb89ad6916c0ba19a4e5769d02b0aad865727f8263865b20a39531efa8db`.

La conclusión proviene de la comparación estructural, no del tamaño, exit code
o existencia del archivo. Esta fase ejercitó el fixture merge bajo USVFS; los
cinco fixtures de paridad previos se conservaron, sin volver a ejecutarlos por GUI.

## 4. Pruebas ejecutadas y regresiones

| Prueba | Evidencia ejecutada |
|---|---|
| Cancelación del sidecar congelado vivo | PASS; `VfsJobCancelledError`, Job vacío confirmado, rollback de los tres destinos verificado |
| Timeout nativo | PASS; `VfsJobTimeoutError`, terminalidad confirmada y rollback verificado |
| Drift real del EXE después del pin | PASS; rechazado antes de tool_started; original y snapshots restaurados y hasheados |
| Pérdida real del bridge durante la ejecución | PASS; sin worker_exit inventado, rollback vetado y cuarentena durable |
| Reinicio del broker después de la pérdida | PASS; nuevo job rechazado con `VfsInstanceQuarantinedError` |
| Kernel Windows: Job Objects, pertenencia y carrera de arranque | 35 PASS en VM; incluye worker congelado, con advertencia de teardown del arnés detallada debajo |
| Regresión MIT de esta fase | 432 PASS, `final-regression-short.xml` |
| Contrato GPL, motor falso | 55 PASS; no se confunden con el build nativo |
| Ruff | check y format --check de sky_claw/scripts/tests PASS, 1065 archivos |
| Mypy | 439 módulos PASS; además strict aislado de los 3 módulos nuevos PASS |

Las recetas adversariales enumeran las familias de tools/fences. Cubren perfil
incorrecto, pérdida de VFS, drift, timeout/cancelación, árbol incompleto, lock
ajeno, escrituras fuera de scope, error de build, falso positivo, rollback y
cuarentena. No toda combinación de esa matriz es una prueba nativa: la matriz
completa usa tests unitarios y de IPC; las filas nativas son las indicadas arriba.

Los 35 tests kernel usaron el primer worker onefile de esta fase, SHA-256
`8c1fdc705a659df1f3ed97c2f50e0b7bd630f9d5a33ae2f40fe681b9dde7afeb`.
Después se reconstruyó por la corrección del contrato de rutas; el EXE final
`960277a6...` se ejecutó realmente en el build WB y los cuatro casos adversariales.
No se atribuyen los 35 tests a otro binario por equivalencia supuesta.

## 5. Seguridad de procesos, archivos y snapshots

Se exige un worker_exit autenticado con espera acreditada, código real, Job
vacío y nombre ligado al launch. Desconectar el bridge, fallar la espera/cierre
o fallar después del spawn no libera el fence como si el proceso hubiera muerto.
La cuarentena se conserva hasta reconciliar; no se reescribe un lock ajeno.

Los snapshots se tomaron con el broker exclusivo abierto y cubrieron exactamente
R completo, overwrite y MO2/mods. Los proveedores físicos importan: una escritura
virtual puede terminar en ellos. Cancelación y timeout restauraron los tres
destinos y verificaron sus hashes. La prueba de incertidumbre **no** restauró:
dejó la reserva durable correcta en una instancia de laboratorio separada.

En ambos builds positivos: inputs y Data físico sin drift, parche sin activar,
árbol terminado y sin procesos residuales ni lock de instancia pendiente. La
auditoría Python registró 54 mutaciones sin violaciones por build. Se conservaron
los diffs de snapshots y los intentos rechazados. No es una traza kernel de todas
las escrituras nativas: ctypes, extensiones y carreras del filesystem son un
límite explícito; no se certifica confinamiento frente a un atacante de la misma
cuenta por estos hashes/guardas.

La VM mantuvo red y USB ausentes, cero shares, HGFS/clipboard deshabilitados.
Final: cero procesos propios, ningún lock en la instancia positiva y un marcador
de cuarentena deliberado en la instancia de crash. Se apagó por CLI con `soft`;
`vmrun list` confirmó cero VMs encendidas. No se escribieron experimentos en
instalaciones reales ni carpetas personales del host.

## 6. Defectos encontrados, resueltos y pendientes

Resueltos: falsa terminalidad por bridge-loss/espera fallida, errores post-spawn
clasificados como rechazo previo, orden inseguro de reconciliación/cuarentena,
poison lock sin identidad o sobre lease ajena y fallo de cleanup que perdía veto.
Se fijó taskkill a System32 por API y se evitó actuar sobre PIDs ya salidos en los
dos adaptadores. También se cerraron drift del INI efectivo, catálogo real mayor
a 64KiB, targets incompletos y falsos positivos del comparador.

La ejecución nativa encontró dos defectos de aliases USVFS: `resolve()` devuelve
`\\?\C:\...` para archivos del overlay, y el artefacto tiene identidad virtual
distinta de su ruta física resuelta. Se corrigieron con tests rojos/verdes en GPL
y MIT, normalizando sólo el namespace DOS local y conservando la ruta declarada
exacta. No se amplió la admisión a namespaces arbitrarios.

Pendientes y límites para la siguiente fase:

1. En errores post-spawn anteriores al monitor puede quedar un HANDLE del proceso
   abierto en MO2. La cuarentena sigue siendo conservadora, pero falta cerrar ese
   recurso sin espera bloqueante. La revisión estática lo identificó; esta fase
   no lo presenta como higiene total del camino de error.
2. Los 35 tests kernel emitieron una advertencia de callback del monitor contra
   event loop ya cerrado en el **arnés** E2E. No falló ninguna aserción de proceso,
   pero hay que sincronizar ese teardown antes de exigir cero warnings.
3. Un primer gate con basetemp muy profundo falló por icacls (exit 3). Negó acceso
   y retiró temporales; con la misma suite y asserts, basetemp `.nf1` dio 432 PASS.
   No se afirma soporte general de rutas largas ni se ocultó ese log fallido.
4. Se probó un worker VFS onefile dedicado con el arranque oficial, no el paquete
   completo de la aplicación ni FrozenRuntime productivo. No equivale a F3/H-7
   de un release completo. Tampoco se ejecutaron cinco fixtures USVFS nuevos.

## 7. Evidencia y siguiente paso

Raíz del host:
`C:/SkyClaw_Spike_Sandbox/spike-headless-wb/evidence/v315-native-usvfs-20261110-01/`.

- `executed-proof.zip`: 120 archivos exportados, inventario rehasheado completo.
  SHA-256 `151032d65240882511946ade6179ecb36f651d39ab36a9f6a20ff6ad4f6c797b`.
- `executed-summary.json`: verificación host de ambos ESP y cuatro casos nativos.
- `executed/artifacts/`: los dos ESP; `executed/*-proof/`: reports, snapshots
  hasheados, logs y estado final; el contenido binario de snapshots queda en VM.
- `final-regression-short.xml`, `mypy-final.txt`, `mypy-strict-final.txt`,
  logs de freeze e inventarios GPL conservan comandos/resultados.
- Los scripts del controlador, preparación, exportación y verificación permanecen
  en esa raíz; no son un nuevo runner de producción.

**Siguiente paso técnico:** cerrar los pendientes de higiene y del arnés, construir
un candidato completo aislado y repetir los gates de empaquetado/matriz nativa.
La demostración pedida quedó ejecutada. La promoción productiva requiere otra
fase y autorización; ADR 0016 permanece operativo y ADR 0018 sigue propuesta.
