# Runbook P7 — provisionar un Golden Master desde una copia Stock verificada

- **Estado:** **implementado y certificado**. Preparado por P7-A1 (2026-11-05) como
  procedimiento no ejecutado; las fases A1–A4 se ejecutaron el 2026-11-07, A5 el 2026-11-23 y la
  certificación P7-A…P7-G cerró el 2026-11-28 con `GOLDEN_MASTER_CERTIFIED`. El procedimiento de
  este documento sigue vigente para **provisionar un Golden Master nuevo**; los resultados
  certificados y sus límites están en
  [el certificado consolidado](../validation/golden_master_final_certification.md) y el protocolo
  reproducible del rig en [el protocolo del RIG](../validation/golden_master_certification_rig.md).
- **Alcance:** `Stock verificado → Generation registrada → Runtime Clone independiente`.
  El **Desired Runtime** y el **binding a MO2** siguen siendo operaciones del binder
  con aprobación del propietario y **NO** forman parte de este runbook.
- **Regla de oro:** nada de este runbook se ejecuta sin aprobación explícita del
  propietario para cada mutación (§4). Steam, MO2, Skyrim, la copia Stock y el
  runtime manual existente **no se modifican**.

## 1. Modelo mental y límites

```text
preparación (operador, aprobada)                provisionamiento (código P7-A1)
──────────────────────────────────              ───────────────────────────────────
Stock (intacto, sólo lectura)                   adoptar_copia_stock()
  + copia NUEVA "fuente candidata"  ──hash──►   verifica contra una REFERENCIA
    (copia de contenido, sin                   independiente (TreeDigest +
     hardlinks/reparse; + SKSE                  RuntimeIdentity + críticos +
     del build exacto, etc.)                    membership de directorios)
                                                publicar_generation_desde_stock()
                                                └─► versions/<generation-id>/
                                                    + sidecar v2 (referencia
                                                      completa embebida)
                                                    + metadata provider="stock"
                                                crear_runtime_clone_desde_generation()
                                                └─► Clone en <clone-parent>/<id>/
                                                    PROVISIONED (setup SKSE
                                                    content-bound)
```

La referencia y el sidecar son **schema v2**: el sidecar embebe la referencia
completa y el loader recomputa `reference_digest`, así que un sidecar con sólo
64 caracteres (v1) no se acepta: hay que **re-publicar la Generation** con el
código actual. La `directory_membership` (incluye directorios vacíos) se
verifica a tres vías: referencia == sidecar == árbol observado.

**Qué NO implementa P7-A1 (gaps declarados, no disimulados):**

1. **`RuntimeSetupManifest` completo (SFR-22).** Existe una evidencia mínima
   `RuntimeSetupEvidence` (hashes de `SkyrimSE.exe` + loader y DLL de SKSE del
   build exacto) y `PROVISIONED` exige esa compatibilidad, pero **no** hay store
   de manifests ni aplicación/reproducción de setup por versión. En este
   runbook, los archivos de setup (SKSE, root files) se incorporan a la **fuente
   candidata** antes de la referencia; no se "inventan" al crear el Clone.
2. **Desired Runtime / binder productivo.** `active.json` no se toca;
   `EMISION_PRODUCTIVA_HABILITADA=False`. El binding a MO2 requiere un paso
   posterior con aprobación y, para el preflight actual, **Managed Source IDLE**.
3. **Procedencia Steam de la copia Stock.** La referencia es un ancla del
   operador: detecta drift y evita que el escritor auto-autorice otro árbol, pero
   por sí sola no demuestra que la copia provenga de Steam. Debe cruzarse contra
   una captura de Managed Source cuando Steam esté IDLE (paso futuro, P7-A2 /
   P3b) y quedar registrado así.

## 2. Preconditions (verificar, no asumir)

| # | Chequeo | Evidencia |
|---|---|---|
| P1 | Storage Frozen Runtime **no existe** o está explícitamente aprobado para inicializarse | `C:\Users\Facu2\.sky_claw\frozen-runtime` ausente en P7-A0 |
| P2 | No hay MO2/Skyrim/SKSE running | `Get-CimInstance Win32_Process` |
| P3 | Steam no está siendo manipulado por el operador; estado actual informativo (puede estar ACTIVE: el provisionamiento local **no** lo necesita) | appmanifest + `steamapps\downloading` (sólo lectura) |
| P4 | Backup de MO2/config/Steam-manifest ya hecho y hashes verificados (§5) | manifest de hashes |
| P5 | Espacio libre suficiente (§3) | `Get-PSDrive` / `shutil.disk_usage` |
| P6 | Referencia Stock independiente construida, revisada y aprobada (§6, A1) | JSON de referencia + `reference_digest` |
| P7 | Aprobaciones A1–A4 registradas (§4) | registro de aprobación del propietario |

> **Conciliación operativa 2026-11-07 (A1–A4 ejecutadas, A5/A6 pendientes):**
> la referencia histórica de P1 (`C:\Users\Facu2\.sky_claw\frozen-runtime`
> ausente en P7-A0) corresponde al chequeo previo al bootstrap. En las fases
> A1–A4 ejecutadas el 2026-11-07 quedaron creados la referencia A1, el
> almacenamiento A2 en `G:\Modding\FrozenRuntime`, la Generation
> `1.6.1170.0__7949c58cfd27` y el clon `clone-p7-01` en `G:\Modding\FrozenClones\clone-p7-01`.
> No repetir esas operaciones ni alterar esos artefactos sin nueva aprobación.

## 3. Elegir storage root y estimar espacio

**Admisión (`admitir_storage_root`):** ruta absoluta; sin symlink/junction/reparse
en root ni ancestros; si existe debe ser directorio; nombre no reservado de
Windows; **fuera** de `steamapps` / `steamapps\common`; sin solape con la Managed
Source. El **Clone no puede vivir dentro del storage root** (ni el storage dentro
del Clone). Tampoco puede estar dentro de `steamapps`.

El operador debe verificar **antes de A2** que `<storage-root>` no esté contenido
en ni contenga la fuente Stock ni la Managed Source. `admitir_storage_root`
rechaza `steamapps/common` (y el root/ancestros `steamapps`), pero **no todos los
subdirectorios de `steamapps`**: una ruta dentro de `steamapps/staging`,
`steamapps/downloading` o `steamapps/temp` es área administrada por Steam y debe
rechazarse manualmente (§7, gates previos a A2).

Sugerencias de layout (una vez aprobado; **no crear todavía**):

```text
<storage-root>\            p. ej. G:\Modding\FrozenRuntime   (~17–20 GiB)
  versions\<generation>\
  state\{active.json, generations\, clones\, ...}
<clone-parent>\            p. ej. G:\Modding\FrozenClones     (~17–20 GiB)
  <clone-id>\
```

`<clone-parent>` **no** lo crea el provisionador: se crea y se admite en la
**preparación de A4** (§7, paso A4-prep), antes de publicar la Generation. El
código exige que exista, sea directorio y no esté redirigido; sin ese paso A4b
fallaría después de haber publicado la Generation.

**Estimación conservadora (árbol Stock = 16,96 GiB / 16.207 archivos):**

| Operación | Espacio requerido | Nota |
|---|---|---|
| Fuente candidata preparada (Stock + SKSE) | ≈ 17 GiB | copia de contenido, sin hardlinks |
| Publicar Generation | ≈ 17 GiB + margen 512 MiB | copia completa desde la fuente |
| Crear Runtime Clone | ≈ 17 GiB + margen 512 MiB | copia completa desde la Generation |
| Referencia Stock (JSON) | < 5 MiB | fuera de la fuente |
| **Total recomendado libre** | **≈ 36–38 GiB en el volumen del storage + 17 GiB en el del clone-parent** | pueden ser el mismo volumen: ≈ 55 GiB |

La API estima antes de copiar (`ProvisioningSpaceError` si no alcanza). Un ENOSPC
a mitad deja un árbol parcial **sin metadata** (UNKNOWN, no destructivo): no se
borra automáticamente.

## 4. Autorizaciones explícitas (una por mutación)

| ID | Operación | Escribe en | Aprobación requerida |
|---|---|---|---|
| A1 | Construir la **referencia independiente** y aprobar su `reference_digest` | archivo de referencia fuera de Stock | propietario (firma/digest registrado) |
| A2 | Inicializar el **storage** (`initialize_frozen_runtime_storage`) | `<storage-root>` | propietario (es una mutación productiva) |
| A3 | Preparar la **fuente candidata** (copia Stock + SKSE/root files) | directorio nuevo fuera de Stock/Steam | propietario |
| A4 | **Publicar Generation** y **crear Clone** (dos comandos separados) | storage + clone-parent | propietario; backup previo verificado |
| A5 | Registrar **Desired Runtime** / **binding MO2** (binder) | `active.json`, `modorganizer.ini`, config Sky-Claw | **fuera de P7-A1**: requiere emisión productiva habilitada (hoy `True`), Steam IDLE + HITL |
| A6 | Ejecutar P7-A…P7-G reales | lanzamientos MO2/SKSE/Skyrim | propietario; sólo en ventana controlada |

> **Nota histórica (P7-A1, 2026-11-05):** `EMISION_PRODUCTIVA_HABILITADA` no se cambia en
> este runbook. El cambio de esa constante fue un PR propio con auditoría y ya está aplicado:
> hoy vale `True` (ver §10.1).

## 5. Backups con hashes SHA-256 (antes de cualquier mutación)

| Objeto | Contenido | Verificación |
|---|---|---|
| Instancia MO2 | `…\ModOrganizer\Skyrim Special Edition\ModOrganizer.ini` + `profiles\prueva huevo 3\` | copia + `Get-FileHash` SHA-256 por archivo |
| Base MO2 | `G:\Modding\MO2\SkyrimSE\{profiles,overwrite}` (y `mods/downloads` si se respalda completo) | conteo + hashes de texto; tamaños de binarios |
| Config Sky-Claw | `C:\Users\Facu2\.sky_claw\config.toml` | copia + SHA-256 |
| `appmanifest_489830.acf` | copia de **evidencia**; **nunca** editar | SHA-256 |
| Runtime/Stock actuales | inventario + hashes de archivos críticos (evidencia P7-A0) | `inventory_*.jsonl` + `backup_hashes.json` |
| Fuente candidata (nueva) | referencia JSON + SHA de los binarios de setup | `reference_digest` + hashes |

Destino sugerido: `I:\Skyclaw_Backups\P7-A1_<fecha>\` (607 GB libres en P7-A0) o
`E:\Skyclaw_A1_Evidence\`. **Restauración:** con MO2 cerrado, copiar el snapshot y
comparar SHA-256; para `active.json`/journal usar sólo el recovery del binder
(nunca edición manual); Steam no se restaura.

## 6. Construir la referencia independiente (A1, READ-ONLY sobre la fuente)

```powershell
$py = "E:\Skyclaw_Main_Sync\.venv\Scripts\python.exe"
$wt = "E:\Skyclaw_Main_Sync\.worktrees\<worktree-P7-A1>"   # o el checkout aprobado
& $py -c @"
import json, pathlib, sys
sys.path.insert(0, r'$wt')
from sky_claw.local.frozen_runtime import construir_referencia_stock
fuente = pathlib.Path(r'<RUTA_FUENTE_CANDIDATA>')
salida = pathlib.Path(r'<RUTA_EVIDENCIA>\stock_reference.json')
ref = construir_referencia_stock(fuente, reference_kind='p7-a1-owner-approved')
salida.write_text(json.dumps(ref.como_dict(), indent=2), encoding='utf-8')
print('reference_digest=', ref.reference_digest)
print('tree_digest=', ref.expected_tree.digest, 'files=', ref.expected_tree.files, 'bytes=', ref.expected_tree.bytes)
print('membership_digest=', ref.directory_membership.digest, 'dirs=', ref.directory_membership.directory_count)
print('runtime=', ref.expected_runtime)
"@
Get-FileHash '<RUTA_EVIDENCIA>\stock_reference.json' -Algorithm SHA256
```

El propietario revisa `reference_digest`, árbol/identidad, **membership de
directorios** y **aprueba A1**. Sin esa aprobación no se sigue. La referencia se
guarda fuera de la fuente; si la fuente cambia un solo byte **o un directorio
vacío** (que el TreeDigest no ve), `adoptar_copia_stock` la rechaza. Una
referencia capturada con schema v1 es incompatible: recapturarla con el código
actual (schema v2) y volver a aprobar A1.

**Registro de la aprobación:** el propietario guarda el `reference_digest`
aprobado en un archivo aparte (`<RUTA_EVIDENCIA>\stock_reference.approved_digest.txt`)
y hashea también ese archivo. `cargar_referencia_stock` sólo prueba la
integridad interna de la referencia; **no** puede probar que sea la aprobada en
A1, así que A2/A3 comparan explícitamente contra ese registro (§7).

## 7. Provisionamiento (A2–A4, comandos separados)

```powershell
$py = "E:\Skyclaw_Main_Sync\.venv\Scripts\python.exe"
$wt = "E:\Skyclaw_Main_Sync\.worktrees\<worktree-P7-A1>"
& $py -c @"
import json, pathlib, sys
sys.path.insert(0, r'$wt')
from sky_claw.local.frozen_runtime import (
    initialize_frozen_runtime_storage, cargar_referencia_stock,
    adoptar_copia_stock, publicar_generation_desde_stock,
    admitir_clone_root_path,
)

storage = pathlib.Path(r'<STORAGE_ROOT>')
fuente  = pathlib.Path(r'<RUTA_FUENTE_CANDIDATA>')
managed_source = pathlib.Path(r'<MANAGED_SOURCE_ROOT>')
padre = pathlib.Path(r'<CLONE_PARENT>')

# Gate A1: comparar contra el digest aprobado por separado (el loader sólo prueba
# integridad interna). Si no coincide, abortar sin tocar storage.
aprobado = pathlib.Path(r'<RUTA_EVIDENCIA>\stock_reference.approved_digest.txt').read_text(encoding='utf-8').strip()
ref = cargar_referencia_stock(
    json.loads(pathlib.Path(r'<RUTA_EVIDENCIA>\stock_reference.json').read_text(encoding='utf-8'))
)
if ref.reference_digest != aprobado:
    raise SystemExit('reference_digest no coincide con el aprobado en A1: ABORTAR')
if not managed_source.is_dir():
    raise SystemExit(f'Managed Source no es directorio: {managed_source!r}')

# Gates previos a A2: storage no solapa fuente/Managed Source ni queda en steamapps.
for otro in (fuente, managed_source):
    if storage == otro or otro in storage.parents or storage in otro.parents:
        raise SystemExit(f'solape storage/otro: {storage} vs {otro}')
if any(p.casefold() == 'steamapps' for p in storage.parts):
    raise SystemExit('storage dentro de steamapps: área administrada por Steam')

# A2 (sólo si el propietario aprobó la inicialización; idempotente y no destructivo)
print(initialize_frozen_runtime_storage(storage))

# A3 verificación de la fuente contra la referencia (READ-ONLY; rechaza solapes)
copia = adoptar_copia_stock(fuente, ref, storage_root=storage, managed_source_root=managed_source)
print('ADOPTADA', copia.reference_digest, copia.tree_digest)

# A4-prep (aprobación A4): ADMITIR la ruta ANTES de crear nada (no crear dentro de
# steamapps ni bajo un ancestro junction); luego crear el padre si falta y RE-ADMITIR.
admitido = admitir_clone_root_path(
    padre / '<CLONE_ID>', storage_root=storage, managed_source_root=managed_source
)
if not padre.exists():
    padre.mkdir(parents=True, exist_ok=False)
if not padre.is_dir():
    raise SystemExit(f'el padre del Clone no es directorio: {padre!r}')
admitido = admitir_clone_root_path(
    padre / '<CLONE_ID>', storage_root=storage, managed_source_root=managed_source
)
contenido = {p.name for p in padre.iterdir()}
if not contenido <= {'<CLONE_ID>'}:
    raise SystemExit(f'el padre del Clone tiene contenido ajeno al Clone: {sorted(contenido)}')
print('clone_parent_admitido=', admitido.parent)

# A4a publicar Generation (sólo si A4-prep pasó)
res = publicar_generation_desde_stock(storage, copia)
print(res.success, res.message)
if not res.success:
    raise SystemExit(res.message)
print('generation_id=', res.generation_id)
"@
```

Luego (A4b, en una invocación separada):

```powershell
& $py -c @"
import pathlib, sys
sys.path.insert(0, r'$wt')
from sky_claw.local.frozen_runtime import crear_runtime_clone_desde_generation
managed_source = pathlib.Path(r'<MANAGED_SOURCE_ROOT>')
if not managed_source.is_dir():
    raise SystemExit(f'Managed Source no es directorio: {managed_source!r}')
res = crear_runtime_clone_desde_generation(
    pathlib.Path(r'<STORAGE_ROOT>'),
    '<GENERATION_ID>',
    pathlib.Path(r'<CLONE_PARENT>'),
    '<CLONE_ID>',
    managed_source_root=managed_source,
)
print(res.success, res.message)
if not res.success:
    raise SystemExit(res.message)
print('clone_root=', res.clone_root)
print('runtime_setup_id=', res.runtime_setup_id)
print('lifecycle=', res.clone_record.lifecycle)
"@
```

Verificaciones posteriores (READ-ONLY):

```powershell
& $py -c @"
import json, pathlib, sys
sys.path.insert(0, r'$wt')
from sky_claw.local.frozen_runtime import (
    StockSourceError, adoptar_copia_stock, cargar_referencia_stock, leer_runtime_clone_record,
    verificar_generation, verificar_runtime_clone, verificar_runtime_setup,
)
storage = pathlib.Path(r'<STORAGE_ROOT>')
fuente = pathlib.Path(r'<RUTA_FUENTE_CANDIDATA>')
managed_source = pathlib.Path(r'<MANAGED_SOURCE_ROOT>')
ref = cargar_referencia_stock(
    json.loads(pathlib.Path(r'<RUTA_EVIDENCIA>\stock_reference.json').read_text(encoding='utf-8'))
)
# Re-verificar la fuente tras A4: si cambió (bytes O membership), adoptar falla.
try:
    adoptar_copia_stock(fuente, ref, storage_root=storage, managed_source_root=managed_source)
except StockSourceError as exc:
    raise SystemExit(f'FUENTE CAMBIÓ tras A4: {exc}')
print(verificar_generation(storage, '<GENERATION_ID>').state)
print(verificar_runtime_clone(storage, '<CLONE_ID>', managed_source_root=managed_source).state)
# El setup observado debe coincidir con el verificado al publicar el registro:
# un cambio de SKSE compatible-pero-distinto dejaría VALID sin este chequeo.
registro = leer_runtime_clone_record(storage, '<CLONE_ID>')
setup_id = verificar_runtime_setup(pathlib.Path(registro.root_path)).setup_id
if setup_id != registro.verified_runtime_setup_id:
    raise SystemExit('setup ID observado no coincide con el registro: ABORTAR')
print(setup_id)
"@
```

**Criterio de éxito de A4:** Generation `VALID`; Clone `PROVISIONED` y
`verificar_runtime_clone` `VALID`; `st_nlink==1` en todo el Clone; sin reparse;
sin inodos compartidos con la Generation ni con la Managed Source; el árbol de la
fuente **y su membership** no cambiaron (la re-adopción post-A4 lo demuestra);
`reference_digest` aprobado == cargado.

**Atomicidad y procedencia (P7-A1):** publicación y creación corren dentro de
**una sola** sección de `participant_lock` (copy → verificación → sidecar →
metadata → verificación final). El **sidecar se escribe antes que la metadata**:
si el sidecar falla, no queda una Generation “válida” sin procedencia. El sidecar
v2 embebe la referencia completa y se cruza contra la metadata de autoridad
(provider `stock`, tree, runtime, críticos) y contra la membership observada.
Qué revisar en el mensaje si falla: “sidecar … obsoleto” ⇒ re-publicar con el
código actual; “no coincide con la referencia/metadata” ⇒ drift o tamper,
detenerse y restaurar desde backup, **no** editar el JSON a mano.

## 8. Cierre/aborto y recuperación

- **Abortar antes de A2/A4** si falla cualquier precondición, la referencia no
  está aprobada, el espacio es insuficiente, hay journal/recovery pendiente o un
  proceso MO2/Skyrim/SKSE está vivo.
- **Fallo al publicar Generation:** el sidecar se escribe antes que la metadata;
  un fallo previo deja árbol y/o sidecar sin metadata (`UNKNOWN`/no
  descubrible), sin borrado automático. Decidir con el propietario si se retira
  manualmente tras verificar que no hay metadata asociada. `state/` no queda con
  journal: el provisionamiento no escribe journal.
- **Fallo al crear Clone:** si el árbol quedó copiado y el registro quedó en
  `PROVISIONING` (fallo entre registrar y publicar `PROVISIONED`), **reintentar
  con el mismo id/Generation/parent completa el mismo Clone** (recupera y
  re-verifica; no lo pide borrar). Si quedó un árbol **sin registro**, o un
  registro `PROVISIONED` **sin árbol**, el reintento falla cerrado con
  “reconciliación manual requerida”: no se borra ni se adopta nada solo.
- **Nunca** borrar/reemplazar archivos de Steam, MO2, Stock o del runtime manual
  como parte de este runbook.
- **Crash/kill testing:** SÓLO en entorno desechable (storage y árboles sintéticos
  en `%TEMP%`/`tmp_path`), nunca sobre instalaciones reales.

### 8.1 Taxonomía de recuperación y rollback del binder (P7-A5 PR 2, P7-F Incremento 1)

**Regla de autoría (única para las tres superficies persistidas).** Una superficie se restaura sólo si
su contenido actual es idéntico, byte a byte, a la huella de lo que el **escritor** de esta transición
publicó:

- INI: los bytes leídos por el handle de exclusión antes de liberarlo (`ini_bytes_tras_escritura`).
- `config.toml`: la huella que devuelve `persistir_campo` (sha256 del temporal propio antes del
  `os.replace`), y además esos bytes tienen que diferir del snapshot sólo en `skyrim_path`. Si no, el
  merge-on-save metió dentro de la escritura un cambio ajeno.
- `active.json`: la huella que el CAS avisa con `al_publicar` antes de su readback.

La forma del contenido (TOML equivalente, mismos IDs de Generation/Clone) **no** prueba autoría. Un
readback posterior tampoco: entre el reemplazo y la relectura puede escribir un proceso que no participa
de ningún lock de Sky-Claw.

1. **Rollback en proceso con autoría acreditada:**
   - Ocurre dentro del ciclo de vida del mismo proceso cuando se intercepta un fallo antes de `FINALIZE` (p. ej. error de preflight bajo lock, fallo en persistencia de config o divergencia de readback tras liberar la exclusión).
   - **Guard fail-closed de evidencia suficiente:** si la transición mutó el INI pero no se pudo obtener `ini_bytes_tras_escritura` bajo exclusión, el binder aborta con `BinderVerificationError` antes de CAS/FINALIZE, y en el rollback la autoría del INI se degrada a desconocida por **cualquier** camino (también cuando el escritor falla).
   - **Decisión de conjunto:** primero se clasifican todas las superficies mutadas sin escribir nada. Si alguna no es atribuible, no se restaura ninguna: restaurar sólo una parte dejaría INI, config y Desired apuntando a runtimes distintos.
   - Si todas son atribuibles, se restauran en orden. Cada una se re-verifica justo antes de escribirla; la de `config.toml` lo hace bajo el lock por archivo de `Config.save()`.
   - Una anomalía a mitad de camino (fallo de escritura, o escritura ajena posterior a la clasificación) **detiene** las escrituras restantes y queda declarada. Es una secuencia de escrituras independientes, **no** una transacción atómica.
   - Si el rollback no deja todo en su estado previo, la excepción original lleva una nota con las superficies sin restaurar y la ruta de la evidencia.

2. **Recuperación en frío sin autoría demostrable:**
   - Ocurre al invocar `recuperar_transicion_interrumpida()` desde un proceso nuevo tras reinicio, crash inesperado o terminación abrupta.
   - No hay huellas en memoria, así que **ninguna** superficie que difiera del snapshot es atribuible: se clasifica como `escritura_ajena = True`. Vale igual para INI, config y `active.json`. Antes, config y `active.json` se atribuían por forma, y la recuperación dejaba el INI en el Clone con config y Desired de vuelta en el previo.
   - **No se sobrescribe el archivo en disco.** El contenido divergente se preserva en `storage/recovery_evidence/<transition_id>/` y se emite `requiere_dueno = True`. La recuperación es repetible: no escribe superficies ni altera la evidencia en pasadas siguientes.

3. **Intervención explícita del propietario (P7-F Incremento 2 PR 1, ADR 0012 §48):**
   - Ni el binder ni la recuperación automática resuelven escrituras ajenas sin autorización humana.
   - Ante clasificaciones de `escritura_ajena` o journals en `PENDING_*`, el propietario audita la evidencia forense archivada y el snapshot del registro (`state/recovery/<transition_id>.json`).
   - **Salida productiva del `PENDING` (sin reserva C6 ni registro `FINALIZED` C7):** `abortar_transicion_pendiente(storage_root, transition_id=..., identidad=..., motivo=..., confirmaciones=...)` (o por Telegram `/gm_abortar_pendiente`) persiste intención durable single-winner en `state/aborted_transitions/<tid>.json`, revalida superficies y quiescencia, restaura únicamente con confirmaciones exactas `PRESENTE(sha256)` / `AUSENTE` (sin etiquetarlo como autoría) y rota `PENDING → NONE` mediante `_abortar_pendiente_locked` sin crear `FINALIZED` artificiales.
   - **Fronteras C6 y C7:** si existe reserva en `state/finalization-seqs/` (C6) o registro `FINALIZED` (C7), el aborto falla cerrado; la operación separada para completar hacia adelante (`completar_transicion_pendiente`) corresponde al PR 2. Nunca editar journals a mano.

Exclusión real: el `participant_lock` coordina a los participantes de Sky-Claw, y la restauración de
`config.toml` toma además el lock por archivo de `Config.save()` (mismo proceso). Ninguno excluye a otro
proceso ni a un editor humano: entre la re-verificación y el `os.replace` queda una ventana de
microsegundos frente a ellos.

4. **Garantías de corte eléctrico no establecidas:**
   - `POWER_LOSS_GUARANTEE = NOT_CLAIMED`.
   - El sistema garantiza y verifica recuperación ante caídas de proceso (`PROCESS_CRASH_RECOVERY = DEMONSTRATED`) mediante `os.replace` atómico dentro del mismo volumen.
   - **No se promete ni reclama durabilidad ante cortes de energía o caídas del kernel** (sin WAL transaccional, sin `fsync` a nivel de directorio ni barreras de caché en controlador físico).

## 9. Después del Clone: uso con MO2 (fases posteriores, no este runbook)

1. **A5 (binder):** registrar `Desired Runtime` y repuntar `gamePath` de MO2 con
   el binder existente, con aprobación HITL y `EMISION_PRODUCTIVA_HABILITADA`
   habilitada en un PR propio.
   - **Nota P7-A5 PR 1 (solo lectura):** `evaluar_binder_preflight` y
     `scripts/p7_readonly_inspection.py` incorporan `BinderTransitionPolicy.STOCK_INDEPENDENT_TRANSITION`
     (procedencia Stock v2 + digest externo A1 aprobado), admisión explícita de
     `outgoing_manual_runtime_root` e identidad activa de instancia MO2
     (`MO2_INSTANCE_IDENTITY`), manteniendo `STRICT_PROVIDER_IDLE` por defecto y
     `EMISION_PRODUCTIVA_HABILITADA = False`. La migración transaccional de
     `[customExecutables]` y la habilitación productiva pertenecen a PRs posteriores.
   - **Nota P7-A5 PR 3 / PR 4 (cableado y transporte Telegram, emisión cerrada):**
     - **PR 3 + #909 + #914 (consumidor autorizado):** desde 2026-11-11 existe
       `sky_claw/local/frozen_runtime/autorizacion_hitl_transicion.py`
       (`HITL_PRODUCTIVE = WIRED_BUT_GATED`), ampliado con **#909**
       (`2146a27f82de1651cd431d0508ac818502d54a2c`: evidencia de config con
       `config_path`/`skyrim_path` obligatorio, diagnóstico y
       `abandonar_transicion_consumida` pre-PENDING en
       `transition_abandonment.py`) y **#914**
       (`a076ec2ce5f5b437fac76e0879d42cb3bcf5a242`: vínculo criptográfico
       `mo2auth=<sha256>` en `mo2_authorization.py` que liga instancia,
       identidad, bytes completos de `modorganizer.ini`, política y runtime
       saliente en `ejecutar()` y `reanudar()`).
     - **PR 4 (adaptador de transporte Telegram):**
       `sky_claw/app/comms/golden_master_hitl.py` cablea el protocolo sobre
       `TelegramWebhook`, `TelegramPolling`, `TelegramSender` y
       `owner_consent.verificar_identidad_telegram` desde updates crudos, con
       coordinador single-flight fuera del event loop en `AppContext`,
       `telegram_mode` y `frontend_bridge` (`TRANSPORT_ADAPTER = WIRED_BUT_GATED`).
     - **Estado real de cada gate (verificado contra el código el 2026-11-29):**

       | Gate | Valor vigente | Lectura |
       |---|---|---|
       | `EMISION_PRODUCTIVA_HABILITADA` | **`True`** (`approval.py:163`, única definición, desde `b31203ec` / PR #989) | Gobierna **solo** la emisión de autorizaciones nuevas. En `False` actúa como kill-switch reversible; diagnóstico, consumo, abandono y recuperación sobre artefactos existentes siguen operativos |
       | `HITL_PRODUCTIVE` | `WIRED_AND_ENABLED` | Emisión HITL cableada con consumidor autorizado |
       | `TRANSPORT_ADAPTER` | `WIRED_AND_ENABLED` | Adaptador Telegram single-flight cableado en `AppContext`. **Nunca ejercido en una transición productiva real**: las campañas usaron las operaciones subyacentes |
       | `PRIMERA_TRANSICION_REAL` | `NOT_EXECUTED` | **Alcance histórico del PR que cableó el HITL**, no estado vigente. AP-5 (2026-11-23) ejecutó la primera transición real: `7181077f-…` quedó `FINALIZED`, aprobación `CONSUMED` seq 1, journal `NONE`, `active.json` sobre `clone-p7-01`. La constante se conserva en código |
       | `CANDIDATE_OBJECT` | `NOT_CREATED` | El camino Stock → Generation no crea un Candidate de P3; usa un surrogate content-bound `cand_<32 hex>` |
       | `REANUDACION_POST_PENDING` | `REQUIERE_DUENO` | Con `PENDING` publicado, `reanudar` es solo diagnóstico y no escribe |
       | `MODORGANIZER_EXE_COMPAT` | `P7_A5_REAL_MO2_GO` | Certificado en VM aislada con `ModOrganizer.exe` 2.5.2 (PR `#985`); requiere ventana acotada con MO2 cerrado |
       | `POWER_LOSS_GUARANTEE` | `NOT_CLAIMED` | Decisión de alcance, no deuda (#911). Ver §8.1.4 |
       | `P7F_PASS` / `P7G_PASS` | **certificados** | `8faa7eba` y `b896517a`, ambos ancestros de `main`. Resultados y límites en [el certificado consolidado](../validation/golden_master_final_certification.md) |
     - **Restricción `ACTIVE_GLOBAL` vs MO2 portable:** el preflight y la
       autorización (`evaluar_binder_preflight`, `MO2_INSTANCE_IDENTITY`) exigen
       que `mo2_instance_dir` coincida con la instancia activa global registrada
       en HKCU/AppData (`ACTIVE_GLOBAL`); una instancia portable no registrada
       como activa global queda clasificada `AMBIGUOUS` y falla cerrado en el
       selector de instancia.
     **Corrección de este runbook (§9.1):** el requisito de A5 **no** es
     uniformemente «Steam IDLE». Bajo `STRICT_PROVIDER_IDLE` (por defecto) Steam
     debe estar IDLE; bajo `STOCK_INDEPENDENT_TRANSITION` se admite Steam
     **ACTIVE** siempre que haya digest externo A1 aprobado, procedencia Stock v2
     y se conserven las comprobaciones de independencia física del Clone (un
     hardlink sigue bloqueando). La política efectiva que se aprueba viaja en el
     `approval_provenance` de la aprobación.
     **Reanudación:** si un fallo ocurre **antes** de publicar el `PENDING`, la
     misma aprobación consumida completa la transición
     (`reanudar(transition_id)`) — y sólo si el estado actual sigue coincidiendo
     campo por campo con lo que el propietario aprobó (instancia de MO2, hash
     del INI, política, procedencia); si algo cambió, se rechaza.
     Si el `PENDING` ya está publicado, la aprobación está gastada y el caso
     requiere al dueño: `reanudar` en ese estado es **sólo diagnóstico y no
     escribe nada**, y la recuperación se pide explícitamente
     (`binder_recovery.recuperar_transicion_interrumpida` +
     `journal.reconciliar_journal` + nueva aprobación). No existe re-emisión
     automática.
     **Alcance de `EMISION_PRODUCTIVA_HABILITADA`:** gobierna **exclusivamente**
     la emisión de autorizaciones **nuevas** (`approval.emitir_aprobacion` /
     `owner_consent.emitir_aprobacion_autorizada`). Mientras permanezca en
     `False`, cualquier solicitud `/gm_preparar` + Aprobar queda bloqueada sin
     mutar la autoridad durable; en cambio, las operaciones de diagnóstico,
     consumo/abandono y recuperación sobre artefactos ya existentes siguen
     operativas: `/gm_estado` (`diagnosticar_estado_durable`), `/gm_reanudar`
     pre-PENDING sobre una aprobación ya consumida (`reanudar`),
     `/gm_abandonar` (`abandonar_transicion_consumida`),
     `binder_recovery.recuperar_transicion_interrumpida` (restauración de
     superficies con journal `PENDING`), `journal.reconciliar_journal`,
     `pending_reconciliation.abortar_transicion_pendiente` (`/gm_abortar_pendiente`),
     `pending_reconciliation.completar_transicion_pendiente` (`/gm_completar_pendiente`
     para fronteras recuperables C3/C4/C6/C7 sin consumir una nueva aprobación),
     `approval.reconciliar_aprobacion` y `approval.revocar_aprobacion` sobre
     emisiones previas aún no consumidas (tras `PENDING`, completar una nueva
     transición sí exige nueva aprobación y queda bloqueado hasta habilitar la
     bandera).
2. **P7-A … P7-G (ver §10).** El inspector P7 quedó `BLOCKED` mientras A5 no se ejecutó
   (`listo_para_p7=False`: `desired_runtime`/`clone_record`/`version.skyrim`/`mo2.game_path`);
   A5 se ejecutó el 2026-11-23 (§10.1).

## 10. Matriz P7 y umbrales

| ID | Prueba | Evidencia requerida | PASS | Abortar si |
|---|---|---|---|---|
| P7-A | lanzar el juego desde MO2 con `gamePath` = Clone | log `mo_interface.log` «using game plugin … at <clone>»; INI `gamePath`; captura UI | abre y `gamePath`=Clone | persiste defaults, error visible, gamePath≠Clone |
| P7-B | SKSE desde MO2 | `mo_interface.log` + `usvfs-*.log` con `skse64_loader.exe` y `SkyrimSE.exe` desde el Clone | cadena MO2→SKSE arranca | arranca desde Steam/launcher |
| P7-C | ruta real del proceso | `Win32_Process`/psutil: `ExecutablePath` de `SkyrimSE.exe` y loader | ruta = `<clone>\SkyrimSE.exe` | ruta fuera del Clone |
| P7-D | arranques repetidos sin pasos manuales | N arranques consecutivos; logs/PIDs; estado Steam; sin interacción manual | **N≥5** arranques OK (umbral propuesto; requiere aprobación) | prompt de Steam, downgrade manual, falla un arranque |
| P7-E | update de Steam no toca el Clone | inventario + hashes del Clone antes/después; appmanifest/manifest sólo lectura; hash del appmanifest antes/después | inventario/hashes del Clone idénticos; **Steam puede cambiar sus propios hashes** sin contar como fallo | cambia un archivo del Clone o Sky-Claw escribió una superficie de Steam |
| P7-F | recuperación/rollback reales | journal/transiciones/recovery; hashes de las 4 superficies; pruebas de kill en entorno **desechable** | journal restaura runtime operativo y superficies | journal corrupto/UNKNOWN, superficies divergentes |
| P7-G | SFR-21 sin manipular Steam | **atribución de escrituras por proceso** (p. ej. handles/ETW) sobre `appmanifest_*.acf`, `steamapps/staging/**`, `steamapps/downloading/**`, `steamapps/temp/**` y config del cliente; inventario del Clone antes/después; sin solo-lectura ni restauración. Hashes antes/después **NO** alcanzan: si Steam escribe durante la prueba no identifican al autor | Sky-Claw no escribió ninguna superficie de Steam (atribuido por proceso) y SFR-21 se cumple | cualquier escritura de Sky-Claw a Steam o dependencia de downgrade manual |

**Umbral D:** N no está definido por el repo; la propuesta `N≥5` (al menos 2 con
update pendiente y 3 después de la actualización real, o secuencia equivalente
aprobada por el propietario) debe quedar aprobada antes de ejecutar P7-D.

### 10.1 Resultado certificado (2026-11-28)

La matriz de §10 es el contrato de aceptación; esto es lo que efectivamente se observó. Los
detalles, las reconciliaciones y los límites están en
[el certificado consolidado](../validation/golden_master_final_certification.md).

| ID | Resultado | Evidencia acotada |
|---|---|---|
| P7-A | `PASS` | `gamePath` del INI = Clone; `active.json` sobre `clone-p7-01` / `1.6.1170.0__7949c58cfd27` |
| P7-B | `PASS` | MO2 desde su instalación; `skse64_loader.exe` y `SkyrimSE.exe` desde el Clone |
| P7-C | `PASS` | `ExecutablePath` = `<clone>\SkyrimSE.exe`, `FileVersion 1.6.1170.0` |
| P7-D | `PASS` 5/5 | 5 arranques consecutivos sin elevar, `39/39` hooks USVFS en loader y juego. Umbral D resuelto con `N = 5` |
| P7-E | `FAIL` histórico → `PASS_AFTER_REMEDIATION` | Steam actualizó `buildid 13189953 → 24914197`; Clone byte-idéntico (`16.215/16.215`, 0 cambios). El criterio 5 falló por etiqueta MIC `Low` heredada y se remedió (`MIC_FIX_PASS`, 9/9) |
| P7-F | `P7F_PASS` | 75/75 escenarios, 14/14 criterios, 4 kills externos reales. RIG sintético con procesos Windows reales |
| P7-G | `P7G_PASS` | 382,46 s; 1.729/1.729 búferes; 0 eventos perdidos; controles 13/13 al inicio y al cierre; Sky-Claw: 123 eventos atribuidos, **0 escrituras atribuidas** sobre superficies protegidas |

**Lo que este resultado no autoriza.** Un `PASS` de P7-G es un dictamen sobre **una ventana
observada**, no un permiso permanente. Repetir la certificación exige una ventana nueva, con
autorización nueva, y el protocolo de
[el rig](../validation/golden_master_certification_rig.md).

## 11. Responsables y trazabilidad

- Operador: `Facundo` (propietario de las instalaciones reales y aprobador).
- Ejecución técnica: sesión P7 con un worktree propio y el PR de P7-A1 como base.
- Evidencia: carpeta `E:\Skyclaw_A1_Evidence\` (referencia, hashes, salidas de
  cada comando, manifest de evidencias).
- Este runbook **no autoriza** por sí mismo ninguna mutación: cada paso remite a
  una aprobación A1–A6.

## 12. Guía operativa: usar el Golden Master ya provisionado

Esta sección es para el uso diario, una vez que existe una Generation y un Clone
`PROVISIONED`. No repite el provisionamiento (§6–§7): describe cómo operar, qué verificar y qué
hacer cuando algo se desvía.

### 12.1 Arrancar el juego desde el Clone

MO2 **no vive dentro del Clone**: se ejecuta desde su instalación existente. Lo que el Clone
aporta es el runtime del juego —`skse64_loader.exe` y `SkyrimSE.exe`—, y lo que hace que la
cadena de lanzamiento termine ahí es el `gamePath` de la instancia, no la ubicación del
ejecutable de MO2.

1. Abrir MO2 desde su instalación, sin elevarlo. La elevación no es un requisito del producto.
2. Verificar que el `gamePath` de la instancia apunta al Clone, no a la instalación de Steam.
3. Lanzar `SKSE` desde MO2. La cadena esperada es `ModOrganizer.exe` (instalación) →
   `skse64_loader.exe` (Clone) → `SkyrimSE.exe` (Clone): **solo los dos últimos** resuelven
   dentro del Clone.
4. Comprobar la ruta real del proceso: `SkyrimSE.exe` debe resolver a `<clone>\SkyrimSE.exe` con
   la versión que declara la Generation.

**Sobre el incidente MIC (2026-11-23).** La causa registrada no fue la elevación de MO2: el Clone
había heredado una etiqueta de integridad `Low` de una ACL aplicada sobre su directorio padre por
un script de sandbox ajeno a Sky-Claw. Con esa etiqueta, USVFS no se inyectaba en el juego
(`AccessCheck` → `ERROR_ACCESS_DENIED` sobre `__shm_sink_usvfs`, `mod_organizer_instance` y
`C:/ProgramData/USVFS`) aunque sí se podía escribir dentro del Clone, también `Low`. La
remediación fue operativa (`icacls /setintegritylevel M` sobre los dos ejecutables del Clone) y la
prevención es el gate de #1014: rechaza `Low`/`Untrusted` en `skse64_loader.exe` y
`SkyrimSE.exe`, y bloquea un `clone_parent` con etiqueta `Low` heredable **antes** de copiar. Ese
gate verifica integridad; Sky-Claw no aplica ni restaura ACL (`ACL_UPDATE_GUARD=NO`).

**Por qué importa el orden:** USVFS se inyecta en el árbol de procesos. Un lanzamiento directo
del ejecutable (sin MO2) arranca el juego sin VFS; sirve como diagnóstico, no como operación.

### 12.2 Por qué Steam puede actualizar normalmente

El runtime que ejecutás no está en la instalación de Steam: es una copia propia, en otra ruta,
sin inodos compartidos. Cuando Steam actualiza, escribe en **sus** archivos; el Clone no los
referencia. Eso se verificó de forma directa: Steam pasó de `buildid 13189953` a `24914197`
(`SkyrimSE.exe` 1.6.1170.0 → 1.7.104.0, 28 archivos) y el Clone quedó byte-idéntico y siguió
ejecutándose en 1.6.1170.0.

**Consecuencia operativa:** no hay que impedir la actualización, ni posponerla, ni hacer
downgrade. Si querés quedarte en una versión concreta de Skyrim, esa versión vive en tu
Generation y en tu Clone, no en el estado de Steam.

### 12.3 Por qué el appmanifest debe permanecer escribible

`steamapps/appmanifest_489830.acf` es el descriptor de estado que Steam escribe para registrar
`LastPlayed`, `StateFlags`, `buildid` y el resultado de sus actualizaciones. Si se marca como
solo lectura:

- Steam registra `Failed to write app state file … Access Denied` cada pocos segundos y muestra
  un diálogo de «registro de Steam» al iniciar;
- el cliente queda en un estado que el usuario no puede reparar sin intervención manual;
- y **no** se gana nada: el Clone ya es independiente.

Por eso el atributo se retiró una sola vez (autorización `G-A3`) y **no se restaura**. Una
escritura de Steam sobre su propio manifiesto **no** viola SFR-21.

### 12.4 Verificar el runtime efectivo

El runtime efectivo es lo que realmente se está ejecutando, y puede diferir del deseado. Para
comprobarlo, sin mutar nada:

- `desired_runtime_from_storage(<STORAGE_ROOT>)` devuelve el Desired Runtime registrado en
  `state/active.json` (Generation + Clone);
- `assess_effective_runtime(...)` contrasta ese deseo contra la observación del sistema
  (procesos vivos, rutas, identidad del runtime) y emite un veredicto. Un desacuerdo entre deseo
  y observación **no se resuelve por sí solo**: se clasifica y se decide;
- `verificar_generation(<STORAGE_ROOT>, <GENERATION_ID>)` y
  `verificar_runtime_clone(<STORAGE_ROOT>, <CLONE_ID>, managed_source_root=<MANAGED_SOURCE>)`
  confirman integridad del árbol e independencia física;
- `diagnosticar_estado_durable(<STORAGE_ROOT>)` resume journal, lock, aprobación y recuperación
  pendiente. Es la primera llamada ante cualquier duda.

Regla de lectura: **`UNKNOWN` no es `COMPATIBLE`.** Si una verificación no puede observar la
identidad física, el veredicto es `INDETERMINATE`, nunca `VALID`.

### 12.5 Si aparece drift

Drift es que el árbol observado no coincide con lo registrado. Se detecta, no se repara a mano.

1. **No editar JSON, sidecar ni metadata.** Un sidecar o un registro editado a mano convierte un
   problema detectable en un problema silencioso.
2. Identificar el alcance: ¿cambió Stock, la Generation, el Clone, o solo un artefacto dinámico?
   Un log del juego con el mismo tamaño y el mismo SHA-256 pero `mtime` distinto **no** es drift:
   es un artefacto dinámico legítimo.
3. Si cambió la **fuente** (Stock o la fuente candidata), `adoptar_copia_stock` falla cerrado y
   hay que decidir con el propietario: restaurar desde backup o construir una referencia nueva
   con su aprobación A1.
4. Si cambió la **Generation**, `verificar_generation` deja de dar `VALID` y esa Generation deja
   de ser fuente de Clones (`DRIFTED`, SFR-17). No se parchea **ni se sobrescribe**: el
   `generation_id` se deriva de `(versión, tree_digest)` y `publicar_generation_desde_stock` es
   no-clobber, así que una fuente distinta produce una Generation **nueva**, con su propio ID y
   su propia aprobación A1/A4. La drifted se conserva como evidencia; no se borra.
5. Si cambió el **Clone**, **no se recrea con el mismo `clone_id`**. El registro es no-clobber:
   `crear_runtime_clone_desde_generation` rechaza un `clone_id` ya ocupado por un linaje o un
   root incompatible. El procedimiento es: (a) preservar el Clone anterior y su registro; (b)
   provisionar un Clone **nuevo** con `clone_id` distinto en un `clone_parent` **distinto,
   vacío y admitido** —el Clone conservado no puede seguir en ese padre, porque el guard de
   A4-prep aborta cuando encuentra contenido ajeno al Clone—, con el journal en `NONE`, porque
   el provisionamiento exige que no haya transición pendiente; (c) verificarlo
   (`verificar_runtime_clone` → `VALID`, `st_nlink == 1`, setup del build exacto);
   (d) ejecutar una **transición autorizada** (A5) que lo registre como Desired Runtime. El
   provisionamiento por sí solo no escribe `active.json`, no toca MO2 y no ejecuta el binder.
   Ningún registro existente se borra ni se sobrescribe.

### 12.6 Transición pendiente: recuperar, abortar o continuar

Ante un journal distinto de `NONE`, el orden es siempre el mismo:

```text
1. diagnosticar_estado_durable(<STORAGE_ROOT>)      → ¿qué hay?
2. reconciliar_journal(...)                          → solo lectura, no escribe
3. decidir según la frontera (§12.7)
```

- **Recuperación en frío** (`recuperar_transicion_interrumpida`, desde un proceso nuevo): no hay
  huellas en memoria, así que **ninguna** superficie que difiera del snapshot es atribuible. No
  sobrescribe el archivo en disco: preserva el contenido divergente en
  `<STORAGE_ROOT>/recovery_evidence/<transition_id>/` y emite `requiere_dueno = True`. Es
  repetible y no altera la evidencia en pasadas siguientes.
- **Aborto autorizado** (`abortar_transicion_pendiente`): aplica cuando el propietario decide no
  completar la transición. Persiste intención durable, revalida superficies y quiescencia, y
  rota `PENDING → NONE` sin crear un `FINALIZED` artificial. Falla cerrado si existe reserva C6
  o registro C7.
- **Continuación hacia adelante** (`completar_transicion_pendiente`): aplica cuando la transición
  es recuperable. Completa C3/C4/C6/C7 **sin consumir una aprobación nueva**.

**Nunca editar journals a mano.** Un journal editado deja de ser autoridad.

### 12.7 Qué corresponde en cada frontera

La recuperación hacia adelante existe **solo** en C3, C4, C6 y C7. Fuera de esas cuatro
fronteras no hay «continuar»: hay diagnóstico, recuperación conservadora o aborto autorizado.

| Estado observado | Acción |
|---|---|
| `PENDING` sin registro de recuperación (`IP-0`) | **Aborto autorizado**, y solo con evidencia causal positiva: `contexto_ip0` válido, `approval_provenance` recomputada idéntica, `active.json` coherente con `source_activation`, oráculo observando el **origen** y ausencia de C6/C7. Sin esa evidencia, HOLD fail-closed sin mutaciones (`AbortoIp0EvidenciaInsuficienteError`) |
| Registro de recuperación `PREPARADO` (`IP-1`) | Recuperación en frío (`recuperar_transicion_interrumpida`): no atribuye autoría, preserva lo divergente en `<STORAGE_ROOT>/recovery_evidence/<transition_id>/` y emite `requiere_dueno` |
| Marcador persistido, superficie **sin** escribir (`IP-2a`, `IP-3a`, `IP-4a`) | **No** es frontera de continuación. Diagnóstico del estado efectivo y, según lo observado, recuperación conservadora o aborto autorizado |
| Superficie escrita (`IP-2`, `IP-3`, `IP-4`) | Igual que el caso anterior: diagnóstico y decisión. La escritura ya ocurrió y no se repite a ciegas |
| `active.json` sin CAS (`IP-5a`/`C3`) | Continuar hacia adelante (C3): exige quiescencia, Clone `VALID`, setup del build exacto y oráculo autorizando el destino; persiste `active.json` y finaliza |
| Superficie escrita, POST pendiente (`IP-5`/`C4`) | Continuar hacia adelante (C4): POST idempotente sin reescribir `active.json` |
| Reserva propia sin `FINALIZED` (`C6`) | Continuar hacia adelante (C6): una sola reserva huérfana del mismo `transition_id` con `seq == next_seq`; reutiliza la reserva sin renumerar |
| `FINALIZED` presente, journal sin rotar (`C7`) | Continuar hacia adelante (C7): completa **solo F2**; jamás recrea `FINALIZED` |
| `UNKNOWN`, journal corrupto, store ilegible | **Detener**. No se resuelve "para seguir": se escala al propietario |

**Lo que la continuación hacia adelante no hace.** No ejecuta las escrituras faltantes de INI,
config ni entorno: si la transición se interrumpió antes de escribirlas, esas superficies siguen
en el origen y `completar_transicion_pendiente` falla cerrado al revalidarlas en lugar de
completarlas por su cuenta. Tampoco emite ni consume una aprobación nueva, y no repara un aborto
incompleto: mientras exista un aborto sin cerrar, la continuación queda bloqueada.

Desde Telegram, las operaciones equivalentes son `/gm_estado`, `/gm_reanudar`,
`/gm_abandonar`, `/gm_abortar_pendiente` y `/gm_completar_pendiente`. Estas operaciones siguen
disponibles aunque `EMISION_PRODUCTIVA_HABILITADA` esté en `False`: la bandera gobierna **solo**
la emisión de autorizaciones nuevas.

### 12.8 Registrar y aprobar una Generation nueva

Una Generation nueva se crea cuando cambia el runtime de origen (otra versión de Skyrim, otro
build de SKSE). El procedimiento es el de §3–§7, con estas reglas adicionales:

1. **No se reutiliza la aprobación anterior.** Cada Generation exige su propia referencia
   aprobada (A1) y su propia autorización de publicación (A4).
2. La referencia se construye sobre una **fuente candidata nueva**, nunca sobre la Generation
   existente ni sobre el Clone en uso.
3. `reference_digest` se aprueba y se registra en un archivo **aparte**; el loader solo prueba
   integridad interna de la referencia, no que sea la aprobada.
4. Se publica la Generation, se verifica `VALID`, y **después** se crea el Clone con un
   `clone_id` nuevo.
5. El Clone nuevo se verifica (`verificar_runtime_clone` → `VALID`, `st_nlink == 1`) **antes** de
   registrarlo como Desired Runtime (A5).

### 12.9 Conservar la Generation anterior

- **No se borra** una Generation al publicar la siguiente: es la autoridad de rollback.
- El storage admite varias `versions/<generation-id>/`; el espacio se planifica con §3.
- El Clone anterior puede retirarse cuando ya no sea el Desired Runtime **y** el propietario lo
  autorice; su registro se conserva y la Generation que lo originó también.
- `state/finalization-seqs/` y `state/transitions/` son historia durable: no se limpian para
  "hacer lugar".

### 12.10 Prácticas que este runbook **no** recomienda

| No hacer | Por qué |
|---|---|
| Marcar el appmanifest como `ReadOnly` | Rompe el estado legítimo de Steam, no protege el runtime y genera fricción permanente (§12.3) |
| Manipular `StateFlags` del appmanifest | Es estado del proveedor; editarlo produce un cliente inconsistente sin ganar independencia |
| Bloquear la red o poner Steam en offline | No aporta nada al aislamiento y degrada el diagnóstico |
| Downgrade manual repetitivo | El runtime fijo vive en la Generation; repetir downgrades reintroduce el problema que el aislamiento elimina |
| ACL restrictivas sobre el Clone | El Clone **debe** ser escribible: el juego escribe su propio log ahí. Restringirlo reproduce el incidente MIC |
| Ejecutar Sky-Claw o MO2 permanentemente como administrador | No es un requisito del producto, amplía el radio de impacto de cualquier error y deja el entorno fuera de la configuración certificada (P7-D: 5/5 arranques sin elevar) |

## 13. Referencias

- [Certificado consolidado P7-A…P7-G](../validation/golden_master_final_certification.md)
- [Protocolo reproducible del RIG](../validation/golden_master_certification_rig.md)
- [ADR 0012 — Frozen Runtime](../adr/0012-frozen-runtime.md)
- [ADR 0015 — oráculo de Effective Runtime](../adr/0015-effective-runtime-oracle.md)
- [ADR 0017 — exclusión MO2](../adr/0017-mo2-exclusion-gate.md)
- [Recuperación](recovery.md)
