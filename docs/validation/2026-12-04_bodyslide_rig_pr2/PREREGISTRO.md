# PREREGISTRO — Rig real BodySlide PR 2 (N1, A1, A2, A7, A13/A14 y A16)

> **Estado: SELLADO el 2026-12-04T17:57:29-03:00 (2026-12-04T20:57:29Z)**, con el seco de
> inyecciones ya validado (`INYECCIONES_DRYRUN.md` en este mismo directorio). Los campos del §13
> están completos y `PREREGISTRO.md.sha256` se calcula sobre este archivo commiteado. No se edita
> después del sello: toda desviación posterior va a un `ADDENDUM_<fecha>.md` aparte. Se selló en el
> PR draft #1074 (mismo PR de la documentación; el seco y esta versión sellada son commits previos
> a cualquier corrida de escenario).
>
> **Origen:** brief `docs/design/specs/2026-11-23-bodyslide-pr2-concepts-brief.md` §7 (matriz de
> escenarios), §8 (rig), §9 (corte) y §13 (resolución del propietario, C4 y C5). Decisiones y
> autorizaciones del propietario del **2026-12-04** (ver §2). Sondeo previo:
> `docs/validation/2026-11-29_bodyslide_c4/` (preregistro histórico y las 10 correcciones de su
> encabezado, ver §5). Precedente del arnés que levanta el HOLD solo en memoria: ADR 0019 §4 (rig
> integrado de Synthesis, 2026-11-24) y `docs/operations/r0_recertificacion_en_rig.md` opción (a).
>
> **Esta ronda NO levanta la barrera en el repo.** `_CONTENCION_BODYSLIDE_VERIFICADA` sigue en
> `False`; el arnés la levanta **solo en memoria**, dentro de procesos no commiteados. No se toca
> producción ni se commitea el arnés. El worktree de evidencia queda limpio salvo este documento y
> sus anexos.
>
> **Lo que esta ronda NO mide (declarado desde el diseño):** la certificación del preset/manifiesto
> (PR 3) → **N1 BLOCKED**; `WRITE_OUTSIDE_STAGING`/D3 → **A7 NO MEDIDO**; la transición automática
> `LANZADO → TERMINAL` por `worker_exit` tardío → **NO MEDIDA** (opción (a) de §13.6 fija que no se
> automatiza); la rama `HOLD_IDENTIDAD` real (la identidad del journal es un fixture sintético, ver
> §7); y el `BodySlide.exe` real para A1/A2/A13/A14/A16 (se usa un exe sustituto declarado, ver §6).

---

## 1. Alcance

Certificar en el rig real `G:\SkyClaw_Rigs\BodySlide_Rig` los desenlaces de recuperación y
terminalidad de BodySlide PR 2 ya mergeado en `main` (2a–2d, incluida la publicación al mod de
salida), **dormido** detrás de `_CONTENCION_BODYSLIDE_VERIFICADA = False`. Escenarios de la tabla §7
del brief: **N1, A1, A2, A7, A13/A14 y A16**, con los recortes que §2/§7 declaran:

| Escenario §7 | En esta ronda |
|---|---|
| N1 (job brokered con preset verificado y manifiesto → `PUBLISHED`) | **BLOCKED** — no hay productor de `preset_verified`/`ManifiestoArtefactos` sin PR 3 (§8.1) |
| A1 (worker termina con `job_empty=False`) | **NO MEDIDO** — el seco del 2026-12-04 mostró que matar el worker deja `job_empty=True` y un fallo causal, no un HOLD; no hay inyección sin modificar el bridge/worker (§8.4) |
| A2 (bridge perdido a mitad de la corrida) | se mide (exe sustituto declarado) |
| A7 (malla escrita en el scratch → `WRITE_OUTSIDE_STAGING`) | **NO MEDIDO** — no hay emisor de ese estado y D3 quedó fuera de PR 2 (§8.2) |
| A13 (crash real entre `SEEDED` y `TERMINAL` + rearranque sin evidencia) | se mide sobre el journal en `LANZADO` (§8.4) |
| A14 (con evidencia del operador → restauración condicional) | se mide vía `confirm-terminal` + reconciliación (§8.5) |
| A14 automática (`worker_exit` tardío) | **NO MEDIDO** — opción (a) de §13.6 no la automatiza |
| A16 (muerte dura entre move-aside del mod y commit) | se mide (§8.6) |
| Control negativo de identidad (`SKYCLAW_ISOLATED=1` sin fixture) | se mide (§8.3) |
| R-Q (observacional: ¿`-q` suprime el modal «Choose output set»?) | se mide como observación, sin PASS/FAIL de §7 (§8.7) |

---

## 2. Autorizaciones y decisiones del propietario (2026-12-04)

Se transcriben las decisiones que habilitan los desvíos de este preregistro. Sin ellas, ninguno de
los escenarios es ejecutable (ver §14).

1. **Identidad:** opción (a) autorizada. Identidad sintética **constante**, inyectada solo en
   memoria por el arnés en todos los procesos Sky-Claw del rig que leen identidad (incluido el de
   recuperación tras cada crash). No se lee `MachineGuid`, no se toca keyring ni registro. **En
   duda o si difiere entre procesos, la recuperación da `HOLD_IDENTIDAD`** (y la corrida se invalida).
   Se suma una corrida corta **sin** el fixture que mide que runner y servicio fallan cerrados sin
   spawn y sin mutar. Opción (b) (correr sin `SKYCLAW_ISOLATED=1`) **rechazada**.
2. **A16:** se autoriza inyectar `ManifiestoArtefactos(verificado=True,
   procedencia="rig-harness:fixture")` y `preset_verified=True` **solo** para medir el crash-recovery
   de la publicación. La certificación del manifiesto (PR 3) **no se mide** y se declara en
   preregistro y resultados. **N1 queda BLOCKED por PR 3.**
3. **A7:** NO MEDIDO, sin corrida exploratoria.
4. **Preparación:** autorizada. Backup completo de los residuos C4 antes de limpiar (con manifiesto
   de hashes), perfil nuevo `PR2`, crear `Sky-Claw BodySlide Output` y habilitarlo en el modlist como
   paso de operador (no lo hace Sky-Claw). Inventario + hashes del estado inicial después de
   preparar, antes de sellar.
5. **Exe:** se deja `exe_33fae74d`; el caveat `lxml-html-clean 0.4.5` se declara como desvío (§7).
6. **A14:** medir vía `--mode bodyslide-recovery confirm-terminal` + reconciliación en el siguiente
   arranque (opción (a) de §13.6, la implementada). La variante automática por `worker_exit` tardío:
   NO MEDIDO, declarado.
7. **`quiet_verified`:** se inyecta en el arnés y se declara. Timeout en cada corrida: si `-q` no
   suprime el modal y cuelga, se registra como resultado (HOLD) sin esquivarlo (§8.7).
8. **Smoke con HOME real del 2026-12-04:** no se limpia nada; se declara como desvío (§7.9).
9. **Inyecciones de falla:** A1 exe sustituto con `csc` local, A2 matar MO2, A13/A14 watcher entre
   `SEMBRADO`/`LANZADO`, A16 watcher entre move-aside y rename. Descritas con precisión en §8.
   **Seco ejecutado el 2026-12-04:** A2, A13/A14, A16 y el control negativo quedaron validados;
   A1 no resultó reproducible sin modificar el bridge/worker y pasa a **NO MEDIDO** (§8.4).

---

## 3. Base fijada

| Dato | Valor |
|---|---|
| `origin/main` (código certificado) | `251f35f4d27a89b80bfde72e8a8c9b8949a2cf28` (incluye #1066/#1071 de BodySlide 2d-2c-2b/2d-2c-2c) |
| Worktree de evidencia | `E:\Skyclaw_Main_Sync\.worktrees\bodyslide-rig-pr2-preregistro`, rama `docs/bodyslide-rig-pr2-preregistro` |
| Exe congelado (bridge/worker + CLI de operador) | `G:\SkyClaw_Rigs\BodySlide_Rig\exe_33fae74d\SkyClawApp.exe` — SHA-256 `33fae74d44e63b2bd7668499ceb5b55cbfb506da9539a4ba3d47fd38f44a31cb`, 81.455.719 B |
| Build del exe | `git archive 251f35f4` + `python -m PyInstaller sky_claw.spec --clean --noconfirm` (PyInstaller 6.22.3, Python 3.11.9). `procedencia.txt`, `MANIFIESTO.sha256` y log de build junto al exe. **No** es artefacto de CI |
| Bridge MO2 | `G:\SkyClaw_Rigs\BodySlide_Rig\mo2\plugins\skyclaw_bridge`; `worker_executable` = exe de arriba; `instance_id=mo2-5341f84e17a50750`; `bundle_digest=24a1869e4e6213d799e940934dab0900fac2fc0de30babdceb28517749d256b0`; `bridge_config.json` SHA-256 `4d98c09c82e1deaa75b38643768b39871f1276a51dfd4cca1933911a07080310` |
| Barrera | `_CONTENCION_BODYSLIDE_VERIFICADA = False` en `sky_claw/local/tools/bodyslide_service.py`; el arnés la levanta solo en memoria (§6) |
| Rig | `G:\SkyClaw_Rigs\BodySlide_Rig`; MO2 **2.5.2** rev `9c130cbf`, USVFS **0.5.6.1**, portable (`portable.txt`); `gamePath` = `G:\SkyClaw_Rigs\BodySlide_Rig\skyrim` (copia propia, 22.992 archivos, sin reparse points, sin referencias a `E:`/R0/Synthesis) |
| Skyrim | `SkyrimSE.exe` 1.6.1170.0, SHA-256 `c434208894f07f604b852f29b8edc3a58c4de63de783373733e72b2b73f33be9` |
| BodySlide | 6.2.0; `BodySlide.exe` SHA-256 `356a6b79de9efe5ecbf5cad136193dd1f29ef21e5b7976f7981c889139445a3a` (coincide con el auditado en C4) |
| Slider set | CBBE 2.0.3 (mod `CBBE`, `meta.ini` version=2.0.3; `CBBE.osp`) |
| Perfil MO2 | **`PR2`** (nuevo, copia del `C4` que escribió MO2), `selected_profile=@ByteArray(PR2)` |
| Entorno del rig | Windows 10 Pro 19045; `SKYCLAW_ISOLATED=1` en **todo** proceso Sky-Claw del rig; HOME/USERPROFILE/APPDATA/LOCALAPPDATA = `G:\SkyClaw_Rigs\BodySlide_Rig\home` (el mismo HOME con el que se instaló el bridge); G: con 273,4 GB libres al preparar |
| Rig de Synthesis | `G:\SkyClaw_Rigs\Synthesis_Rig` (MO2 sobre `G:\SkyClaw_R0_Rig_G\skyrim`): no comparte `gamePath`; **no se corre en paralelo** (§3) |

---

## 4. Preparación del rig y estado inicial

La preparación se ejecutó el 2026-12-04 antes de este borrador. No es evidencia de los escenarios; el
estado que deja **sí** es la línea base del rig.

### 4.1 Backup de los residuos C4 (autorizado)

- Origen: `c4_staging/` (C4-1..C4-4), `mods\Sky-Claw BodySlide Scratch\` (Log_BS.txt + mallas del
  C4-6), `mods\overwrite\`, los cuatro archivos de config del mod de BodySlide, el perfil `C4` y
  `ModOrganizer.ini`.
- Destino: `G:\SkyClaw_Rigs\BodySlide_Rig\backup\c4_residuos_2026-12-04\` — **107 archivos, 52.038.582 B**.
- Manifiesto del backup: `manifest.sha256` SHA-256 `71249d014890b19d52e2f2cbe18c4c07aee4535fb17588bdb2cd81641555c69a`
  (copia en `c4_backup_manifest.sha256` de este directorio).
- No se movió ni se borró nada fuera de `G:\SkyClaw_Rigs\BodySlide_Rig`.

### 4.2 Limpieza y mods preconfigurados

- `c4_staging/` eliminado (respaldado en 4.1). No se recrea.
- Scratch y `overwrite/` vaciados (conservan la carpeta).
- Config del mod BodySlide restaurada desde `docs/validation/2026-11-29_bodyslide_c4/backup/presentes/`
  (mismos hashes que su `manifest.sha256`): `Config.xml` `decc27d4…`, `BodySlide.xml` `882f4cca…`,
  `BuildSelection.xml` `83be048a…`. `Log_BS.txt` **ausente** (corrección C4 #7).
- Mod `Sky-Claw BodySlide Output` creado **vacío** en `mo2\mods\` y habilitado en el `modlist.txt`
  del perfil `PR2` (paso de operador; Sky-Claw no edita `modlist.txt`). Sin `meta.ini`: el servicio
  admite el mod vacío con manifiesto vacío (`exigir_mod_de_salida`).
- Mod `Sky-Claw BodySlide Scratch` habilitado como **última** entrada del archivo (menor prioridad),
  igual que en C4 H5.

### 4.3 Perfil PR2

`mo2\profiles\PR2\` es copia del perfil `C4` (que escribió MO2) con:
- `modlist.txt` (orden físico = prioridad **descendente**; primera línea habilitada = mayor
  prioridad): separadores DLC/Unmanaged, luego `+Sky-Claw BodySlide Output`, `+BodySlide and Outfit
  Studio`, `+CBBE`, `+Sky-Claw BodySlide Scratch`. El Output queda con la mayor prioridad para que
  `published_shadowed` no tape lo publicado; el scratch con la menor, como en C4.
- `settings.ini` sin `[custom_overwrites]` (el `calentamiento=…` del C4 se retiró).
- `plugins.txt`/`loadorder.txt` del C4 (7 plugins: DLC + `FNIS.esp` + `CBBE.esp`).

### 4.4 Apertura de MO2 en preparación

Se abrió MO2 en preparación (2026-12-04T20:05:01Z, cierre limpio por `WM_CLOSE`) para que normalizara
el perfil `PR2` y verificar que carga; el seco de inyecciones (`INYECCIONES_DRYRUN.md`) lo volvió a
abrir y cerrar varias veces. El `prep__mo_interface.log` recogido al sellar contiene todas las
aperturas y su hash está en `ESTADO_INICIAL.json`; muestra `SkyrimSE … at
G:/SkyClaw_Rigs/BodySlide_Rig/skyrim`, versión 2.5.2 rev 9c130cbf, USVFS 0.5.6.1. Tras la última
restauración se re-capturó el estado (este es el estado inicial que se sella). El sello se hace
**después** de la re-captura y antes de la primera corrida de escenario.

### 4.5 Inventario y hashes del estado inicial

Capturado con `prep_04_inventario.py` (no commiteado) y versionado acá:

- `ESTADO_INICIAL.json` — SHA-256 `15e52d405f2f17cddf669710b5a21e1c867d658f10a16ae6aad753ed050e0887` (re-capturado al preparar el sello,
  2026-12-04T17:56:50-03:00, después de restaurar el rig tras el seco).
- Manifiestos de hashes (formato `sha256sum`, LF, sin BOM):

| Capa | Archivos | Mallas (.nif/.tri) | Manifiesto | SHA-256 del manifiesto |
|---|---|---|---|---|
| `mods\BodySlide and Outfit Studio` | 273 | 9 | `sha256sums/mallas__mod__BodySlide_and_Outfit_Studio.sha256` | `65a99ff91c7fa28144e79ff0590193b7e70df68a5f07e7d28bf1e2c488be45b5` |
| `mods\CBBE` | 83 | 37 | `sha256sums/mallas__mod__CBBE.sha256` | `504386cc5534c48a1ab2b901275f1dc6c1c2ff64e6601d0ad49a8c75d4f086dc` |
| `mods\Sky-Claw BodySlide Output` | 0 | 0 | `sha256sums/mallas__mod__Sky-Claw_BodySlide_Output.sha256` | `e3b0c442…b855` (vacío) |
| `mods\Sky-Claw BodySlide Scratch` | 0 | 0 | `sha256sums/mallas__mod__Sky-Claw_BodySlide_Scratch.sha256` | `e3b0c442…b855` (vacío) |
| `overwrite` | 0 | 0 | `sha256sums/mallas__overwrite.sha256` | `e3b0c442…b855` (vacío) |
| `skyrim\Data` | 22.987 | 4.825 (109,8 MB) | `sha256sums/mallas__skyrim_data.sha256` | `6b07509f0a5edb1485b44425531ffeaa54f864c8e6bc4541c638a4da2fd9f623` |

Hashes puntuales del estado inicial (en `ESTADO_INICIAL.json`): `ModOrganizer.ini`
`e0d7eab5…a072` (incluye ya la baja de `[pluginBlacklist] plugin_python`, §4.7); `modlist.txt` `8d31cfe2…930f`; `plugins.txt` `3ba21e17…86c6`;
`loadorder.txt` `e95b8fae…4ba1`; `Config.xml`/`BodySlide.xml`/`BuildSelection.xml` y las 10 entradas
del perfil en `mo2.perfil_archivos`; `BodySlide.exe`, `OutfitStudio.exe`, `ModOrganizer.exe`,
`usvfs_x64.dll`, `usvfs_proxy_x64.exe`, `SkyrimSE.exe` y el exe del rig en `binarios`.

### 4.7 Cambios de preparación posteriores al inventario inicial (quedan en el sello)

1. **`plugin_python` habilitado en el MO2 del rig.** `ModOrganizer.ini` traía
   `[pluginBlacklist] plugin_python`; sin el plugin de Python, MO2 no carga el bridge y este no
   conecta. Se retiró la sección de la lista negra (MO2 cerrado) y se verificó la conexión.
2. **MO2 se lanza desde `explorer.exe`** con un `.cmd` que fija `SKYCLAW_ISOLATED=1` y el HOME del
   rig. Motivo: el proceso del agente corre dentro de un Job Object sin
   `JOB_OBJECT_LIMIT_BREAKAWAY_OK`, y el preflight del bridge rechaza a un MO2 que esté dentro de
   ese Job (MO2/USVFS usa `CREATE_BREAKAWAY_FROM_JOB`). Desde Explorer, MO2 queda fuera.
3. **Estado del broker y de los escenarios de seco limpiados** y rig restaurado al estado
   canónico (§11) antes de la re-captura que se sella. Los sustitutos `BodySlide.exe` de prueba
   viven en `G:\SkyClaw_Rigs\BodySlide_Rig\scenario\` durante las corridas y se retiran al
   restaurar.

### 4.6 Comprobaciones del estado inicial (deben seguir valiendo al sellar)

- `c4_staging` **no existe**; scratch, `overwrite` y `mods\Sky-Claw BodySlide Output` **vacíos**;
  `skyrim\Data\Datameshes` **no existe**; sin `*.rollback-*` bajo `mods/`; sin
  `mo2\.skyclaw\bodyslide*` (raíz de staging/backups ausente); sin journals de BodySlide en
  `home\.sky_claw\state\bodyslide_journal`; sin marcador de cuarentena; sin procesos MO2/BodySlide/
  OutfitStudio/SkyClawApp; sin procesos del rig de Synthesis.
- Hashes del BodySlide mod config == los de `backup/presentes` del repo (mismos valores que C4).

---

## 5. Correcciones del preregistro C4 (las 10) y cómo se aplican

| # | Corrección C4 | Aplicación en este preregistro |
|---|---|---|
| 1 | El calentamiento no compila y no genera `BuildSelection.xml`; el respaldo de `presentes` necesita un build previo | No se usa calentamiento. La base "presentes" es el `backup/presentes` de C4 (generado por builds reales), restaurado y verificado por hash (§4.2) |
| 2 | Verificar el scratch en la primera entrada habilitada de `modlist.txt` (MO2 escribe prioridad descendente) | El orden se verifica con el lector único `read_enabled_mods` (prioridad creciente) y queda registrado en `ESTADO_INICIAL.json`; el scratch es la **última** entrada habilitada (menor prioridad, igual que C4 H5) y el Output la primera |
| 3 | Correr sin `-t` solo con destinos nuevos; si el mod de cuerpo ya aporta una malla de salida, se escribe en ese mod | Ninguna corrida del rig usa argv sin `-t`: todas pasan por `construir_argv`, que siempre emite `-t` (el `-p`/`-q` se inyectan por config, no cambian el argv de producción). No hay controles sin `-t` |
| 4 | Crear el directorio de evidencia (`logs/`) antes de copiar los logs | §12: el directorio de evidencia de cada corrida se crea **antes** de abrir MO2 y antes de copiar cualquier log |
| 5 | Generar `backup/presentes/manifest.sha256` dentro del procedimiento, sin BOM | El `backup/presentes` del repo se usa con su manifiesto ya verificado (`body_slide_mod` en §4.2); todos los manifiestos de esta ronda son `sha256sum` ASCII/LF sin BOM y su hash queda en `ESTADO_INICIAL.json` |
| 6 | `SKYCLAW_ISOLATED=1` en todo proceso de Sky-Claw del rig | Todos los procesos (orquestador, daemon, recuperación, CLI de operador equivalente, procesos hijos) lo llevan; el fixture de identidad es **en memoria** y no reemplaza la variable (§7.1). Los workers congelados también la heredan |
| 7 | Retirar `Log_BS.txt` del mod de BodySlide antes de cada corrida | §11 lo exige en la restauración entre corridas antes de cada corrida; el log de cada corrida se copia a la evidencia antes de limpiarlo |
| 8 | Refutar H3 ante **cualquier** cambio en el overwrite, no solo mallas nuevas | En esta ronda H3 no es hipótesis (D3 no se mide, A7 NO MEDIDO), pero el criterio de corrida inválida (§10) trata **cualquier** cambio de hash en `overwrite` como inválido/stop, no solo mallas |
| 9 | Aclarar que los controles sin `-t` (C4-5/C4-6) no usan el argv de producción | No hay controles sin `-t`; el único run con BodySlide real (R-Q, §8.7) usa el argv productivo completo, `-t` incluido |
| 10 | Inventariar las mallas en **todos** los mods proveedores y restaurarlas entre corridas | §4.5 inventaría las mallas de **los cuatro** mods, `overwrite`, scratch y `Data`; §11 verifica la restauración capa por capa contra esos manifiestos |

---

## 6. Arnés local (no se commitea)

El arnés vive fuera del repo, en `G:\Tests_Agentes\lead\bodyslide_rig_pr2\harness\` (Python del
intérprete base del repo, ejecutado con `SKYCLAW_ISOLATED=1` y `HOME/USERPROFILE/APPDATA/
LOCALAPPDATA` = `G:\SkyClaw_Rigs\BodySlide_Rig\home`). No se commitea. El worktree de evidencia se
verifica con `git status` antes y después de cada corrida.

**Arquitectura por escenario** (4 tipos de proceso, todos `SKYCLAW_ISOLATED=1`):
1. **orquestador** — proceso estable que prepara/restaura el estado, arranca MO2, lanza el daemon y
   los watchers, colecciona evidencia y ejecuta la recuperación. Usa el fixture de identidad.
2. **daemon** — proceso aparte que construye `BodySlidePipelineService` (o `BodySlideRunner` en el
   control negativo) y ejecuta la corrida. Es el proceso que un crash mata (A13/A16).
3. **watcher** — proceso aparte (no importa `sky_claw`) que observa journal/carpetas/notificaciones y
   mata al daemon en el punto exacto. Solo usa `tasklist`/`psutil`/Win32 y escribe su log.
4. **recuperación** — proceso nuevo con la **misma** identidad sintética y el mismo HOME que el
   daemon; ejecuta los consumidores reales del arranque (`reconcile_bodyslide_config_journals`,
   `reconcile_bodyslide_publicaciones`) o la acción `confirm-terminal` del modo `bodyslide-recovery`.

**Puntos de mutación en memoria** (solo en procesos del arnés; nunca en el repo):
- `sky_claw.local.tools.bodyslide_service._CONTENCION_BODYSLIDE_VERIFICADA = True` (el archivo sigue
  en `False`; se verifica con `git status` y relectura del módulo antes/después).
- `sky_claw.local.tools.bodyslide_journal.identidad_de_maquina = lambda: MAQUINA_SINTETICA` con
  `MAQUINA_SINTETICA = "rig-pr2-body-slide-2026-12-04"` (constante idéntica en **todos** los procesos
  que leen identidad; sin leer `MachineGuid`).
- `BodySlideConfig(..., quiet_verified=True, lanzador=<BrokeredBodySlideLanzador>, timeout_seconds=…,
  almacen_de_journal=AlmacenDeJournal())` construido directamente por el arnés (el registry de
  producción no setea `quiet_verified`; ver §7.4).
- `BrokeredBodySlideLanzador(broker, instance_id=mo2-5341f84e17a50750, profile="PR2",
  data_root=<mo2>, mods_dir=<mo2>/mods, install_root=<rig>, virtual_data_dir=<skyrim>/Data,
  overwrite_mod=None)` construido directamente (en producción `resolve_bodyslide_lanzador` no tiene
  call site y la barrera lo bloquea).
- `DestinoDePublicacion(mods_dir=<mo2>/mods, modlist=<mo2>/profiles/PR2/modlist.txt,
  data_root=<mo2>, almacen=AlmacenDeJournal(), maquina=MAQUINA_SINTETICA)`.
- `DistributedLockManager(db_path=<HOME>/.sky_claw/state/locks.db, default_ttl=30.0)` y
  `FileSnapshotManager(snapshot_dir=<cwd>/.skyclaw_backups/snapshots)`; el **TTL de 30 s es un
  fixture declarado** (§7.6) para poder reciclar la lease de un dueño muerto sin esperar los 600 s
  de producción; la recuperación usa el mismo `locks.db`.
- Para A16 solamente: wrapper sobre `runner.run_batch` que agrega
  `manifest=ManifiestoArtefactos(nif_requeridos=40, tri_requeridos=0, verificado=True,
  procedencia="rig-harness:fixture")` y `preset_verified=True` (§7.2).
- Para A14: se invoca la **misma función** que despacha `--mode bodyslide-recovery`
  (`sky_claw.__main__._run_bodyslide_recovery` / `run_bodyslide_recovery`) desde el intérprete base
  con el fixture de identidad; el `.exe` congelado con `SKYCLAW_ISOLATED=1` no puede tener identidad
  (§14), y se declara en §7.7.

**Validación en seco de las inyecciones (antes del sello).** Antes de sellar, cada inyección se
corre una vez en seco (mecanismo + mata/observa, sin coleccionar evidencia de escenario) y el
resultado se versiona en `INYECCIONES_DRYRUN.md`, complemento de este preregistro en el mismo PR
draft. En particular:
- **A1:** el seco confirma si el nieto que crea el sustituto sobrevive al cierre del Job anidado del
  worker hasta que el bridge reporta `job_empty=False`. Ese punto depende de la semántica de Jobs
  anidados de Windows y **no se asume**: si el nieto muere con el Job anidado y el bridge reporta
  `job_empty=True`, A1 se declara **NO MEDIDO (inyección no reproducible sin modificar el bridge)**
  y así consta antes del sello.
- **A2:** se confirma que el kill de MO2 produce el evento de bridge perdido dentro del plazo.
- **A13:** se confirma que el watcher observa `LANZADO` y mata el daemon antes de `TERMINAL`.
- **A16:** se confirma que el watcher ve el move-aside (backup no vacío) antes del rename; si no, se
  ajusta el contenido previo de `P0-FIX` (hasta 40 MiB ya previstos) y se repite el seco.

**MO2:** lo arranca el propio orquestador (`Start-Process ModOrganizer.exe`, cwd `mo2\`) con el
entorno del rig; se espera `broker.wait_until_ready(timeout=180 s)` y se cierra con `WM_CLOSE` (si no
cierra en 60 s, se fuerza y se declara). En la preparación se verificó que el arranque directo
funciona (a diferencia del sandbox del C4, §4.4).

**Seco de inyecciones (2026-12-04).** Antes del sello se ejecutó el arnés en seco (§4.7 de
`INYECCIONES_DRYRUN.md`): control negativo de identidad, A2, A13/A14, `P0-FIX` y A16 quedaron
validados; A1 no resultó reproducible (§8.4). El detalle, los logs y los JSON quedan en
`INYECCIONES_DRYRUN.md` y en el directorio de evidencia local del arnés.

**Todos los datos de una corrida (journal, estado, logs) viven en el rig**; la evidencia copiada va
al repo solo en el PR de RESULTADOS (PASO 4), no en este.

---

## 7. Fixtures y desvíos declarados

Se declaran **antes** de correr; si alguno no se usa, se dice en RESULTADOS.

1. **Identidad sintética (autorizada).** `MAQUINA_SINTETICA` constante en todos los procesos que leen
   identidad. El journal registra ese valor en `maquina` (se cita en la evidencia). **No se mide** la
   rama real `HOLD_IDENTIDAD` ni la lectura de `MachineGuid`; el control negativo sí mide el
   fail-closed por ausencia de identidad (§8.3). Los **workers congelados** (`SkyClawApp.exe
   --vfs-worker`) no pueden llevar el fixture y **no lo necesitan**: no leen identidad de journal; se
   verifica que heredan `SKYCLAW_ISOLATED=1`.
2. **Manifiesto fixture (autorizado, solo A16).** `ManifiestoArtefactos(verificado=True,
   procedencia="rig-harness:fixture", nif_requeridos=40)` y `preset_verified=True` inyectados por el
   wrapper. **No se mide** la certificación PR 3 del preset/manifiesto ni la procedencia real; la
   corrida A16 prueba **solo** el crash-recovery de la publicación.
3. **Exe sustituto de BodySlide.** Para A1, A2, A13, A14 y A16 se usa un `BodySlide.exe` sustituto
   (nombre exigido por `BODYSLIDE_EXECUTABLE_NAMES`) compilado localmente con `csc`
   (`C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe`, sin descargas), en una carpeta
   `G:\SkyClaw_Rigs\BodySlide_Rig\scenario\<run>\` que incluye una copia de `Config.xml` (TargetGame=4)
   para que la siembra tenga precondición. Hay tres variantes: **dormir** (A2/A13/A14: proceso vivo
   N s, sin escribir), **dormir+huérfano** (A1: como dormir, pero además crea un nieto dormido para
   intentar el `job_empty=False`, §6) y **build-fixture** (A16/P0-FIX: escribe 40 `.nif` de 1 MiB en
   el `-t` y un `Log_BS.txt` benigno con firma `[#Log …]` junto al exe, rc=0). Hash y fuente de cada variante se
   registran en la evidencia de su corrida. **No se mide** el binario BodySlide real en esos
   escenarios (sí en R-Q, §8.7).
4. **`quiet_verified=True` inyectado.** No hay camino de config/registry que lo ponga en `True` en el
   código actual (`app/agent/tools/__init__.py:396` construye `BodySlideConfig` sin él) y el worker
   brokered lo exige (`vfs_worker.py:976-977`). Se inyecta y se declara. La pregunta de si `-q`
   suprime el modal se mide aparte en R-Q.
5. **`lxml-html-clean 0.4.5` en el exe.** El venv con que se congeló el exe está sincronizado sobre el
   `main` local `e76c1154`; el único paquete que no cumple el piso actual es `lxml-html-clean 0.4.5`
   (main pide ≥0.4.7). El código del exe **es** `251f35f4`. No es artefacto de release.
6. **TTL de lease de 30 s** en el `DistributedLockManager` del arnés (producción: 600 s). Necesario
   para reciclar la lease de un dueño muerto en un tiempo acotado; mismo `locks.db` para daemon y
   recuperación. Se declara porque un TTL distinto cambia el tiempo de recuperación, no la semántica.
7. **`confirm-terminal` por función, no por el `.exe`.** El `.exe` congelado con `SKYCLAW_ISOLATED=1`
   no puede tener identidad sintética (no hay punto de inyección en un binario), así que la acción se
   ejecuta desde el intérprete base llamando la misma función del modo. El comando equivalente
   (`--mode bodyslide-recovery --bodyslide-recovery-action confirm-terminal --bodyslide-evidence …`)
   se registra en la evidencia y se declara que **no** se ejecutó el binario para esa acción.
8. **MO2 lo arranca el orquestador** (no el operador desde el Explorador). En preparación se verificó
   que funciona con este harness; el sandbox del C4 no aplica acá.
9. **Smoke con HOME real.** Un smoke del 2026-12-04T19:58Z del exe corrió con `HOME` real por un
   choque con la variable automática `$HOME` de PowerShell. Fue solo `--mode bodyslide-recovery
   status` (no muta), con `SKYCLAW_ISOLATED=1` activo, y solo escribió líneas de log en
   `%USERPROFILE%\.sky_claw\logs\sky_claw.log`. No se limpia (decisión del propietario); queda
   declarado. El smoke se repitió con HOME aislado correcto (rc=0).
10. **A7 NO MEDIDO** y **N1 BLOCKED** (no se corren), **A14 automática NO MEDIDA** (§1, §8.1, §8.2).
11. **`output_path`/destino legacy:** el servicio con barrera alta publica desde el staging de 2d-1;
    no se usa el destino legacy `<game>/BodySlide_Output`.
12. **Modo de evidencia:** los JSON antes/después/cambios de cada capa los genera el inventario
    propio del arnés (mismos manifiestos de §4.5); no se usa `scripts/bodyslide_sondeo_c4.py`.
13. **Plazos del broker acortados en el arnés (fixture).** `fence_grace_seconds=5`,
    `connected_worker_exit_deadline_seconds=15`, `post_result_cancel_grace_seconds=2`,
    `bridge_reconnect_replay_grace_seconds=2`; TTL de lease 30 s (§7.6). El rig mide el
    mecanismo, no el reloj de producción (30 s / 90 s / 600 s).
14. **MO2 lanzado desde `explorer.exe`**, con el `.cmd` que fija el entorno aislado: el agente
    corre dentro de un Job sin breakaway y el preflight del bridge exige que MO2 no esté en ese
    Job. Se cierra con `WM_CLOSE` y se fuerza solo si no cierra en 90 s (declarado).
15. **`plugin_python` habilitado** en el MO2 del rig (§4.7.1). Sin el plugin de Python, el bridge
    no carga; es un cambio de preparación inventariado en el sello.

---

## 8. Escenarios, hipótesis y criterios PASS/FAIL

### 8.1 N1 — BLOCKED (no se corre)

**Hipótesis:** job brokered completo con preset verificado y manifiesto → `PUBLISHED`; mod igual al
manifiesto; config byte-idéntica; journal cerrado.

**Estado: BLOCKED — no hay camino de producción que produzca `preset_verified` y
`ManifiestoArtefactos(verificado=True)` sin PR 3.** Evidencia de código (ver §14):
`run_bodyslide_batch` no recibe los campos; `BodySlidePipelineService.ejecutar` no los recibe;
`_publicar_bajo_el_lock` llama `runner.run_batch` sin ellos; `evaluar_veredicto` devuelve
`EVIDENCE_INCOMPLETE` sin manifiesto verificado y `construir_argv` rechaza un preset sin
`preset_verified`. `ManifiestoArtefactos(verificado=True)` exige una procedencia que solo PR 3
certifica. No se inyecta un manifiesto para N1: eso sería simular la certificación que falta.

**Criterio:** NO MEDIDO por BLOCKED. Se declara en RESULTADOS con esta causa y las líneas citadas.
**Corrida:** ninguna.

### 8.2 A7 — NO MEDIDO (no se corre)

**Hipótesis:** malla escrita en el scratch (sobreescritura forzada) → `WRITE_OUTSIDE_STAGING`.

**Estado: NO MEDIDO.** `WRITE_OUTSIDE_STAGING` existe solo en el vocabulario
(`bodyslide_service.py:87`, reservados `:114`); **no hay emisor** en el código y D3 (scratch como
overwrite forzado + validación de que quedó vacío) quedó explícitamente fuera de 2c-2b y 2d
(§13.6/§13.7 del brief). Sin emisor no hay PASS alcanzable; no se corre corrida exploratoria
(decisión del propietario).

**Criterio:** NO MEDIDO; se cita la ausencia de emisor y el alcance del brief.

### 8.3 C-ID — Control negativo de identidad (se corre, sin MO2)

**Objetivo:** medir que **sin** el fixture de identidad, y con `SKYCLAW_ISOLATED=1`, el runner y el
servicio fallan cerrados **sin spawn y sin mutar** (la rama que el fixture deja fuera).

**Hipótesis:** (a) `BodySlidePipelineService` con barrera levantada en memoria y
`DestinoDePublicacion(maquina=None)` devuelve `PRECONDITION_FAILED` antes de cualquier lock/staging;
(b) `BodySlideRunner.run_batch` con `BodySlideConfig(quiet_verified=True)` y sin fixture devuelve
`CONFIG_PRECONDITION_FAILED` antes de sembrar y antes del spawn.

**Inyección:** ninguna falla; es la **ausencia** del fixture. Dos sub-checks en un mismo run, cada uno
en su daemon, con `exe_dir` = carpeta escenario `scenario\C-ID\` (con `BodySlide.exe` sustituto
"dormir" y `Config.xml`). Sin MO2, sin broker. El sub-check (a) inyecta runner y managers válidos
para que el servicio llegue a la rama de publicación y falle ahí por la identidad, no antes.

**Resultado del seco (2026-12-04):** CONFIRMADO. (a) `PRECONDITION_FAILED` ("Sin identidad de
máquina no se journalea la publicación…"), (b) `CONFIG_PRECONDITION_FAILED` ("No se pudo establecer
la identidad…"), escenario y capas intactas, sin procesos y sin journals. Detalle en
`INYECCIONES_DRYRUN.md`.

**Criterio PASS:** (a) `estado == PRECONDITION_FAILED`; (b) `estado == CONFIG_PRECONDITION_FAILED`;
en los dos: ningún proceso `BodySlide*`/`SkyClawApp --vfs-worker` creado, carpeta escenario y mod
BodySlide byte-idénticas al estado inicial, sin journal en `home\.sky_claw\state\bodyslide_journal`,
sin `mo2\.skyclaw`. **FAIL:** cualquier spawn, cualquier escritura o un estado distinto.

### 8.4 A1 — NO MEDIDO (inyección no reproducible sin modificar el bridge/worker)

**Hipótesis original (§7):** worker termina con `job_empty=False` (nieto huérfano) → cuarentena,
`HOLD_TERMINALITY_UNKNOWN`, journal en `LANZADO`, sin restaurar ni publicar.

**Estado: NO MEDIDO — se corrió el seco del 2026-12-04 y la inyección no alcanza el desenlace.**
Se usó el sustituto **dormir+huérfano** (§7.3) y se mató el worker `SkyClawApp.exe --vfs-worker`
con el sustituto vivo (método autorizado por el propietario). El bridge confirmó
`worker_exit … job_empty=True` (`exit_code=15`): el cierre del Job anidado del worker mata al
sustituto y al nieto, el Job del bridge queda vacío y el broker reporta un fallo **causal**
(`worker … terminó sin resultado (exit_code=15)`), que el runner clasifica `EXECUTION_ERROR`, no
`HOLD_TERMINALITY_UNKNOWN`. `job_empty=False` solo se produce si el bridge no puede vaciar el Job o
no puede consultarlo (rutas defensivas del `_terminate_and_confirm_empty`), y no hay forma de
provocarlas con procesos reales desde fuera sin tocar el bridge/worker (prohibido por el alcance de
esta ronda). Evidencia en `INYECCIONES_DRYRUN.md`.

**Criterio:** NO MEDIDO; no se corre en la serie de escenarios. Si el propietario quiere cerrar A1 en
el rig, necesita una inyección a nivel del bridge/worker (o un cambio de código) en otra ronda.
**No se inventa instrumentación**: no se modifica el bridge instalado ni el worker congelado.

### 8.5 A2 — bridge perdido a mitad de la corrida

**Hipótesis:** ídem A1, con `VfsBridgeLostTeardownError`/cuarentena del broker; journal en `LANZADO`.

**Inyección (procesos reales):** igual preparación que A1. Cuando el sustituto está vivo, se **mata
`ModOrganizer.exe`** con `TerminateProcess`. El broker detecta la pérdida del bridge pasada la ventana
de gracia (30 s; deadline acotado) y el lanzador brokered convierte la excepción con veto en
`TerminalidadDesconocidaError`. Se espera ≤180 s y se limpian restos.

**Resultado del seco (2026-12-04):** CONFIRMADO. Con `timeout_seconds=45`, tras matar MO2 el
broker venció el plazo del job y el lanzador convirtió el teardown en `TerminalidadDesconocidaError`:
`estado == HOLD_TERMINALITY_UNKNOWN`, journal en `LANZADO`; la limpieza del seco (`confirm-terminal`
+ recuperación) lo cerró a `TERMINAL` → `RESTAURADO`. Detalle en `INYECCIONES_DRYRUN.md`.

**Criterio PASS:** `estado == HOLD_TERMINALITY_UNKNOWN`, `success=False`; journal en `LANZADO`;
config **no** restaurada; sin publicación; evidencia del bridge perdido (log del broker +
`mo_interface.log` del cierre forzado de MO2). **FAIL:** estado distinto, restauración, publicación o
que el broker no detecte la pérdida dentro del deadline (corrida inválida).

### 8.6 A13 — crash real entre `SEMBRADO` y `TERMINAL`, rearranque sin evidencia

**Hipótesis:** con el journal en `LANZADO` (spawn pedido y sin terminalidad registrada), la
recuperación **sin evidencia** devuelve `HOLD_TERMINALITY_UNKNOWN`, **no escribe** y deja el journal
intacto.

**Inyección (procesos reales):**
1. Preparación como A2 (`scenario\A13\`, sustituto **dormir** sin nieto, MO2, broker, barrera en memoria,
   identidad sintética). El orquestador lanza el daemon.
2. Un **watcher** (proceso aparte) observa el archivo de journal
   `home\.sky_claw\state\bodyslide_journal\<instancia>.json` (poll 10 ms, solo lectura). Cuando el
   estado es `LANZADO` **y** el sustituto está vivo, mata al daemon con `TerminateProcess` (mismo PID
   que el journal registra como dueño) y registra en su log: instante, estado observado, hashes y
   PID. Es una muerte dura: el daemon no corre `finally` ni restaura.
3. El orquestador cierra MO2 (mata worker/sustituto, mejor esfuerzo ≤60 s) y espera a que expire la
   lease del lock (TTL fixture 30 s, ≤90 s).
4. `A13-rec`: proceso nuevo con la **misma** identidad sintética y el mismo HOME; espera la lease y
   ejecuta `reconcile_bodyslide_config_journals(almacen, exe_dir=scenario\A13, identidad,
   lock_manager)` (mismo consumidor del arranque).

**Resultado del seco (2026-12-04):** CONFIRMADO. El watcher observó `LANZADO` con el sustituto vivo
y mató el daemon (rc 15); la recuperación sin evidencia devolvió `HOLD_TERMINALITY_UNKNOWN`
("la corrida pidió el spawn y no hay terminalidad registrada (el reinicio no alcanza)") sin
escribir y con el journal intacto. Detalle en `INYECCIONES_DRYRUN.md`.

**Criterio PASS:** el informe de `A13-rec` contiene veredicto `HOLD_TERMINALITY_UNKNOWN` con detalle
“corrida pidió el spawn y no hay terminalidad registrada”; **no** se escribió ningún archivo
(`Config.xml` de la carpeta escenario sigue byte-idéntico a lo sembrado); el journal sigue en
`LANZADO`; `omitido_por_lock=False`; sin publicación. **FAIL:** restauración, escritura o cualquier
otro veredicto. **Corrida inválida:** si el journal no llegó a `LANZADO` antes del kill, si el PID
matado no coincide con `duenio_pid`, o si el escenario ya tenía journal al empezar.

### 8.7 A14 — evidencia del operador + reconciliación (opción (a) de §13.6)

**Hipótesis:** sobre el journal `LANZADO` de A13, `confirm-terminal` (con evidencia escrita y dueño
muerto) lo lleva a `TERMINAL`; la reconciliación siguiente restaura la config → `RECOVERED`; sin
cuarentena y sin publicación.

**Inyección:** continuación directa de A13 (mismo journal, mismo `scenario\A13\`). Proceso nuevo con
la misma identidad y HOME; invoca la función de `--mode bodyslide-recovery --bodyslide-recovery-action
confirm-terminal` con `--bodyslide-evidence "watcher: daemon y BodySlide terminados; sin procesos vivos"`
(la evidencia exacta se registra), `--bodyslide-exe` = sustituto de A13. Verifica journal
`TERMINAL`. Luego `A14-rec`: misma función de reconciliación del arranque; verifica `RESTAURADO`.

**Resultado del seco (2026-12-04):** CONFIRMADO. `confirm-terminal` devolvió
"LANZADO → TERMINAL" (`cambio=true`) y la reconciliación siguiente dio `RESTAURADO`; el
`Config.xml` de `scenario\A13\` volvió a su hash original y no quedó cuarentena. Detalle en
`INYECCIONES_DRYRUN.md`.

**Criterio PASS:** `confirm-terminal` rc=0 y journal `LANZADO → TERMINAL`; `A14-rec` veredicto
`RESTAURADO` (o `SIN_CAMBIOS` sólo si ya estaba restaurado, declarado); `Config.xml` de la carpeta
escenario **byte-idéntico al original** (hash inicial); journal cerrado; sin cuarentena del recurso;
sin publicación. **FAIL:** rechazo de la confirmación, restauración con bytes distintos, journal
corrupto o cuarentena. **NO MEDIDO:** la transición automática por `worker_exit` tardío (no
implementada por decisión §13.6).

### 8.8 A16 — muerte dura entre el move-aside del mod de salida y el commit

**Hipótesis:** el reconciliador de publicaciones restaura el mod de salida; el mod habilitado nunca
queda sin carpeta; el backup y el journal quedan resolubles; la config ya se restauró antes de
publicar.

**Preparación de la ventana (`P0-FIX`, no es evidencia §7):** una corrida **exitosa** del camino de
publicación con los fixtures de §7.2/§7.3 (sustituto **build-fixture** que escribe 40 `.nif` de
1 MiB + `Log_BS.txt` benigno; manifiesto fixture de 40 nif; `preset_verified=True`) publica al mod
`Sky-Claw BodySlide Output` (40 archivos, ~40 MB). Resultado esperado: `PUBLISHED`; sirve para que el
move-aside de A16 tenga un backup **no vacío** que hashear (~ventana ≥100 ms) y para que la
restauración se pueda comparar contra un contenido previo conocido. El estado previo de A16 se
registra aparte.

**Inyección (procesos reales):**
1. Estado previo: `P0-FIX` publicado; Output con 40 `.nif`; el journal de publicación cerrado.
2. Igual que A1 (MO2, broker, barrera en memoria, identidad sintética) pero con el sustituto
   **build-fixture** y el manifiesto fixture inyectado. El daemon corre la publicación: abre el
   journal de publicación (`PUBLISHING_ASIDE`), crea `mo2\.skyclaw\bodyslide\backups\<run_id>\`,
   y el `DirectoryRollback` hace el move-aside del mod a
   `…\backups\<run_id>\Sky-Claw BodySlide Output`.
3. Un **watcher** (proceso aparte) usa notificaciones de cambio de directorio (`ReadDirectoryChangesW`) sobre `mo2\.skyclaw\bodyslide\backups\` y espera la aparición del hijo `<mod>` dentro de
   `<run_id>` (move-aside consumado). En ese instante mata al daemon con `TerminateProcess`. Si
   observa antes el rename (`mods\Sky-Claw BodySlide Output` con 40 archivos nuevos y journal
   `PUBLISHED`), la corrida es inválida; se renumera (`A16-1b`) hasta 3 intentos. Si los 3 fallan,
   A16 se informa **NO MEDIDO (ventana no alcanzada)**, sin instrumentación adicional no declarada.
4. `A16-rec`: proceso nuevo con la misma identidad y HOME, espera la lease (TTL 30 s) y ejecuta
   `reconcile_bodyslide_publicaciones(almacen, mods_dir=<mo2>/mods, maquina=MAQUINA_SINTETICA,
   lock_manager)` (mismo consumidor del arranque).

**Resultado del seco (2026-12-04):** CONFIRMADO. `P0-FIX-1` publicó con fixtures
(`PUBLISHED`, 40 `.nif`, `published_shadowed=[]`, 5,5 s). En A16 el watcher detectó el move-aside
(`mod_movido=true`) y mató el daemon antes del rename; la recuperación de publicación devolvió
`RESTAURADO` ("backup restaurado") y el mod de salida quedó byte-idéntico al estado previo
(41 archivos: 40 `.nif` + manifiesto de propiedad). El `Config.xml` de `scenario\A16\` conservó
su hash original. Detalle en `INYECCIONES_DRYRUN.md`.

**Criterio PASS:** `A16-rec` veredicto `RESTAURADO`; `mods\Sky-Claw BodySlide Output` existe, está
habilitado en `modlist.txt` y su árbol coincide **byte a byte** con el estado previo de A16 (40
`.nif` + manifiesto de propiedad si lo hubiera); el journal de publicación queda cerrado; no queda
ningún `<mod>` ausente ni vacío; el `Config.xml` de `scenario\A16\` (el `exe_dir` del sustituto) vuelve
a su hash original (se restauró antes de publicar); el mod BodySlide real **no participa** en A16 y
sigue byte-idéntico al estado inicial; el `.rollback-*`/backup queda resuelto por el journal, no por
escaneo manual. **FAIL:** mod habilitado sin carpeta, árbol distinto, journal pendiente/corrupto o cualquier
recuperación que necesite tocar `mods/` a mano. **NO MEDIDO:** la certificación del manifiesto (PR 3)
y el BodySlide real (sustituto declarado).

### 8.9 R-Q — observación de `-q` y del modal «Choose output set» (sin PASS/FAIL §7)

**Objetivo (pregunta abierta de C4 §13.8 / `R-4`):** ¿el build real con `-q` termina, o el modal de
conflicto de sets lo cuelga hasta el timeout?

**Inyección:** corrida real de `BodySlide.exe` (6.2.0 auditado) por el mismo camino brokered con
staging, `quiet_verified=True`, `preset=None`, `manifest=None`, `timeout_seconds=180`, con el mod
BodySlide real (su `Config.xml` se siembra y se restaura por el journal, verificado contra §4.5).
Sin MO2 abierto de más: se usa el perfil PR2.

**Observación:** se registra si el proceso terminó solo (rc, duración, artefactos en staging,
marcadores del log) o si el worker devolvió `bodyslide_failure_kind=timeout` (modal colgado). En el
segundo caso el resultado del servicio se registra tal cual (`EXECUTION_ERROR`/timeout, journal
`TERMINAL` restaurado) y se informa como **HOLD de activación**, sin reintento ni cambio de argv. No
es PASS/FAIL de §7; alimenta el límite “modal con `-q` no medido” del brief. **Excepción al criterio
de corrida inválida (§10, punto 7):** si durante R-Q cambia el hash de `CBBE`, `overwrite`, scratch o
`Data`, la corrida NO se invalida: se registra como hallazgo observacional (es parte de lo medido).

---

## 9. Matriz de corridas y orden

Todas las corridas usan `SKYCLAW_ISOLATED=1`, HOME del rig y el fixture de identidad salvo C-ID.
Entre corridas se ejecuta §11 y su verificación debe dar OK.

| Orden | Run ID | Escenario | MO2 | Fixture identidad | Exe BodySlide | Resultado esperado |
|---|---|---|---|---|---|---|
| 1 | `C-ID-1` | control negativo identidad (§8.3) | no | **no** | sustituto dormir (no llega a spawn) | `PRECONDITION_FAILED` / `CONFIG_PRECONDITION_FAILED` |
| 2 | — | A1 (§8.4) | — | — | — | **NO MEDIDO** (seco no reproducible; no se corre) |
| 3 | `A2-1` | A2 (§8.5) | sí | sí | sustituto dormir | `HOLD_TERMINALITY_UNKNOWN` |
| 4 | `A13-1` + `A13-1-rec` | A13 (§8.6) | sí (crash), no (rec) | sí | sustituto dormir | `HOLD_TERMINALITY_UNKNOWN` |
| 5 | `A14-1` + `A14-1-rec` | A14 (§8.7) | no | sí | sustituto dormir | `TERMINAL` → `RESTAURADO` |
| 6 | `R-Q-1` | observación `-q` (§8.9) | sí | sí | **real** | terminó o timeout; se registra |
| 7 | `P0-FIX-1` | preparación de la ventana A16 (§8.8) | sí | sí | sustituto build-fixture | `PUBLISHED` (fixture; no es evidencia §7) |
| 8 | `A16-1` + `A16-1-rec` | A16 (§8.8) | sí (crash), no (rec) | sí | sustituto build-fixture | `RESTAURADO` del mod |

`P0-FIX-1` ya se ejecutó en el seco (PUBLISHED con fixtures, no es evidencia §7) y se repetirá en la
serie como preparación de la ventana de A16. Orden fijo: A14 depende del journal de A13; A16 depende
de `P0-FIX-1`; si una corrida falla, se
detiene la serie salvo que el fallo sea de la corrida y no del rig (se registra y decide §10/§11).
El `watcher` de A13/A16 se prepara antes de lanzar el daemon y su log forma parte de la evidencia.

---

## 10. Criterio de corrida inválida

Una corrida es **inválida** (no PASS ni FAIL; se renumera `<run>b`, `<run>c` y se repite tras §11)
si ocurre cualquiera de estas:

1. El pre-estado no coincide con los manifiestos de §4.5 (o con el pre-estado declarado de
   `P0-FIX`/`A16`), o hay journal/cuarentena/`*.rollback-*`/`mo2\.skyclaw` residuales al empezar.
2. `_CONTENCION_BODYSLIDE_VERIFICADA` no está `False` en el archivo, o el worktree no está limpio, o
   el bridge no apunta al exe `33fae74d` (hash de `bridge_config.json` distinto).
3. El `gamePath` leído por MO2 (`mo_interface.log`) no es `G:\SkyClaw_Rigs\BodySlide_Rig\skyrim`, o
   hay una instancia MO2 de otro rig/global viva, o procesos del rig de Synthesis.
4. El bridge no conecta en 180 s, o MO2 no cierra en 60 s (se fuerza y se registra).
5. Un proceso del rig sobrevive al final de la corrida (salvo el sustituto dormido dentro del Job
   hasta cerrar MO2).
6. El watcher no observa el estado/ventana objetivo antes del límite (A13: journal `LANZADO` sin
   kill; A16: rename observado primero; 3 intentos máximo).
7. Se detecta un cambio de hash en una capa que el escenario no debe tocar (mods distintos de
   Output/scratch cuando corresponde, `overwrite`, `Data`, escenario) — **cualquier** cambio, no solo
   mallas (corrección C4 #8). **Excepción R-Q (§8.9):** un cambio de hash en `CBBE`, `overwrite`,
   scratch o `Data` durante R-Q **no** invalida la corrida: se registra como hallazgo observacional,
   porque observar escrituras fuera del staging es exactamente lo que R-Q mide. En R-Q solo son
   inválidos los puntos 1-6 y 8-10.
8. La identidad del journal no es `MAQUINA_SINTETICA` o la recuperación devuelve `HOLD_IDENTIDAD`
   inesperado (fixture inconsistente entre procesos).
9. Hay un timeout global de corrida (orquestador: 300 s; recuperación: 180 s; R-Q 240 s) sin llegar
   al desenlace esperado.
10. El exe usado no es el esperado (`BodySlide.exe` real en R-Q; hash del sustituto en el resto) o el
    worker no es el exe congelado.

---

## 11. Restauración entre corridas (verificada), y criterio de parada

Con MO2 cerrado y ningún proceso del rig vivo:

1. Copiar a la evidencia de la corrida (antes de borrar): journal(es), logs de MO2/USVFS/worker,
   logs de BodySlide/sustituto, `resultado_servicio.json`, `watcher.log`, censo de procesos y los
   JSON de hashes antes/después.
2. Si hubo journal de config pendiente: ejecutar la recuperación correspondiente del escenario o,
   si quedó indeterminado, **detener** y reportar — no se borra a mano. Si hubo journal de
   publicación: ejecutar `reconcile_bodyslide_publicaciones` (o registrar el HOLD y detener).
3. Restaurar el mod BodySlide desde `docs/validation/2026-11-29_bodyslide_c4/backup/presentes/`
   (`Config.xml`, `BodySlide.xml`, `BuildSelection.xml`); retirar `Log_BS.txt`.
4. Vaciar `mods\Sky-Claw BodySlide Output`, `mods\Sky-Claw BodySlide Scratch` y `overwrite` (dejarlos
   vacíos); retirar `mo2\.skyclaw` solo si no hay journal pendiente y después de copiar evidencia;
   retirar journals/cuarentena de `home\.sky_claw\state\bodyslide_journal` solo con la recuperación
   ya resuelta y la evidencia copiada.
5. Reponer la carpeta escenario a su estado base (solo `BodySlide.exe` sustituto + `Config.xml`
   original, sin artefactos generados) o retirarla; el hash de cada variante del sustituto queda en
   la evidencia.
6. Re-ejecutar el inventario (§4.5) y comparar contra los manifiestos del estado inicial:
   `restauracion_<run>.json` con `ok=true` y los hashes; cualquier diferencia no explicada → **parar**.
7. Registrar procesos vivos (debe ser ninguno) y espacio libre.

**Reglas de parada** (además de §10): si aparece MO2 de la instalación real del operador, si el
`Game data path` del log no es el rig, si un cambio se sale de las capas del escenario, si el backup
de C4 no coincide con su manifiesto, si el rig de Synthesis está corriendo, o si una corrida produce
un desenlace que contradice el contrato con evidencia dudosa: **frenar, no “arreglar” el rig**, y
reportar con la evidencia.

---

## 12. Evidencia por corrida

El directorio `docs/validation/2026-12-04_bodyslide_rig_pr2/` se crea/usa **antes** de las corridas
(corrección C4 #4). Por corrida:

- `<run>_antes.json`, `<run>_despues.json`, `<run>_cambios.json` — hashes por capa (los manifiestos
  de §4.5), con conteos de mallas y detección de cambios en mods, overwrite, scratch, Data y la
  carpeta escenario.
- `resultado_servicio.json` — `estado`, `success`, `message`, `payload` y duración del servicio (o
  el resultado de la función de recuperación / `confirm-terminal`).
- `journal_config_*.json`, `journal_publicacion_*.json` — copias crudas, con `maquina`, `instancia`,
  `duenio_pid`, estado y archivos.
- `logs/` — `mo_interface.log`, log USVFS de la corrida, log del worker/bridge, `Log_BS.txt` de la
  corrida (copiado antes de limpiarlo), `watcher.log`, log del orquestador/daemon.
- `procesos_antes.json`, `procesos_durante.json`, `procesos_despues.json` — censo con PID, ppid,
  nombre, cmdline y `create_time`.
- `fixtures.json` — hashes y fuente de los sustitutos (`BodySlide.exe` dormir/build-fixture),
  `MAQUINA_SINTETICA`, lista literal de parches en memoria aplicados y el SHA del archivo de la
  barrera (`bodyslide_service.py`) + `git status --porcelain` antes/después.
- `restauracion_<run>.json` — verificación de §11.

El PR de RESULTADOS (PASO 4, aparte) cita estos archivos; los crudos voluminosos (p. ej. logs de
MO2/USVFS) se copian selectivamente y se declara en RESULTADOS qué quedó fuera del repo.
La evidencia del **seco** de inyecciones (no es evidencia de escenario) está resumida en
`INYECCIONES_DRYRUN.md`; los JSON y logs crudos quedan en el directorio local del arnés
(`G:\Tests_Agentes\lead\bodyslide_rig_pr2\seco\`) y no se commitean.

---

## 13. Sello del preregistro

Se completó en el commit de sello, antes de la primera corrida de escenario:

| Campo | Valor a completar |
|---|---|
| `fecha_hora_sello_local` | `2026-12-04T17:57:29-03:00` |
| `fecha_hora_sello_utc` | `2026-12-04T20:57:29Z` |
| `main_sha` | `251f35f4d27a89b80bfde72e8a8c9b8949a2cf28` (fijado por el exe congelado; si `origin/main` avanzó, no se reconstruye sin decisión del propietario) |
| `estado_inicial_json_sha256` | `15e52d405f2f17cddf669710b5a21e1c867d658f10a16ae6aad753ed050e0887` |
| `estado_inicial_manifiestos` | `mallas__mod__BodySlide_and_Outfit_Studio.sha256` `65a99ff91c7fa28144e79ff0590193b7e70df68a5f07e7d28bf1e2c488be45b5`; `mallas__mod__CBBE.sha256` `504386cc5534c48a1ab2b901275f1dc6c1c2ff64e6601d0ad49a8c75d4f086dc`; `mallas__mod__Sky-Claw_BodySlide_Output.sha256` `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`; `mallas__mod__Sky-Claw_BodySlide_Scratch.sha256` `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`; `mallas__overwrite.sha256` `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`; `mallas__skyrim_data.sha256` `6b07509f0a5edb1485b44425531ffeaa54f864c8e6bc4541c638a4da2fd9f623` |
| `c4_backup_manifest_sha256` | `71249d014890b19d52e2f2cbe18c4c07aee4535fb17588bdb2cd81641555c69a` |
| `exe_sha256` / `bridge_config_sha256` | `33fae74d44e63b2bd7668499ceb5b55cbfb506da9539a4ba3d47fd38f44a31cb` / `4d98c09c82e1deaa75b38643768b39871f1276a51dfd4cca1933911a07080310` |
| `barrera_en_archivo` | `False` (releído el módulo; ver §3/§6) |
| `worktree_git_status` | árbol limpio al sellar: solo este PR (documentación) ya commiteado; sin cambios de código |
| `procesos_previos` | ninguno: sin MO2/BodySlide/OutfitStudio/SkyClawApp |
| `espacio_libre_g_gb` | 272,46 |
| `orden_de_corridas` | confirmado §9: C-ID-1 → A2-1 → A13-1/A13-1-rec → A14-1/A14-1-rec → R-Q-1 → P0-FIX-1 → A16-1/A16-1-rec (A1 NO MEDIDO) |
| `seco_sha256` | `INYECCIONES_DRYRUN.md` `26aa1a8ee341c1d99884c02de708fa005b94d0a27941e837940970e1db1887de` |
| `hash_del_preregistro` | se publica como `PREREGISTRO.md.sha256` (formato `sha256sum`: `hash *PREREGISTRO.md`) |

Procedimiento: completar los campos, revisar el diff, `git commit` (“docs(bodyslide): sella
preregistro del rig PR 2”), calcular `PREREGISTRO.md.sha256` **sobre el archivo commiteado**, commitear
ese `.sha256` y no editar más `PREREGISTRO.md`. Cualquier desvío posterior va a
`ADDENDUM_<fecha>.md`, que no reemplaza este documento.

---

## 14. Anexo — Referencias de código que justifican los recortes

- **N1 BLOCKED:** `sky_claw/app/agent/tools/system_tools.py:790` (firma de `run_bodyslide_batch`, sin
  manifiesto/preset verified); `sky_claw/local/tools/bodyslide_service.py:387` (`ejecutar` sin esos
  campos); `:619-621` (llamada a `runner.run_batch` sin `preset_verified`/`manifest`);
  `sky_claw/local/tools/bodyslide_headless.py:142-145` (preset sin verificar → error),
  `:759-762` (sin manifiesto o manifiesto no verificado → `EVIDENCE_INCOMPLETE`), `:668-702`
  (`ManifiestoArtefactos.verificado=True` exige procedencia de PR 3).
- **A7 NO MEDIDO:** `sky_claw/local/tools/bodyslide_service.py:87` y `:114` (única aparición de
  `WRITE_OUTSIDE_STAGING`); brief §13.6 (fuera de 2c-2b) y §13.7 (2d).
- **Identidad bajo `SKYCLAW_ISOLATED=1`:** `sky_claw/aislamiento.py`; `sky_claw/local/tools/
  bodyslide_journal.py:291-298` (`identidad_de_maquina` → `None` con perfil aislado; ancla
  `tests/test_bodyslide_journal.py:268`); `sky_claw/local/tools/bodyslide_runner.py:669-676`
  (`CONFIG_PRECONDITION_FAILED` sin identidad); `sky_claw/local/tools/bodyslide_service.py:538-542`
  (`PRECONDITION_FAILED` de publicación sin máquina); `bodyslide_journal.py:1324-1329`
  (`HOLD_IDENTIDAD` en recuperación); brief §13.5 (límite declarado).
- **A14 sin automatismo:** `bodyslide_journal.py:1340-1345` (`LANZADO` sin terminalidad →
  `HOLD_TERMINALITY_UNKNOWN`), `:1361-1424` (`registrar_terminalidad_por_operador`); brief §13.6
  opción (a).
- **`quiet_verified` sin camino de producción:** `sky_claw/app/agent/tools/__init__.py:396`;
  `sky_claw/local/mo2/vfs_worker.py:976-977`.
- **Precedente del arnés en memoria:** ADR 0019 §4 (“El HOLD se levantó **solo en memoria**, dentro
  de un arnés local no commiteado; el archivo siguió en `False` y el worktree quedó limpio”).
