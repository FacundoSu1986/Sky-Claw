# F0 — Contrato real de Grass Cache en el rig (2026-12-06)

> **Estado:** evidencia de rig, cerrada. Alimenta el
> [plan de Grass Cache](../design/plans/2026-12-06-grass-cache-ngio-gch.md).
>
> **Rig:** `G:\SkyClaw_R0_Rig_G` (Skyrim AE 1.6.1170, MO2 portable), perfil descartable
> `NGIO_Descartable`. Las observaciones visuales (pasto sí/no) las hizo el propietario y quedaron
> registradas con capturas en la evidencia local (`G:\Tests_Agentes\claude\grass-cache-f0\`, fuera
> del repo).
>
> **Licencias:** este informe nombra claves y registra hashes; no reproduce INIs, código ni binarios
> de upstream.

## Resumen

| Exp. | Pregunta | Resultado |
|---|---|---|
| E1 | ¿GCH activo sin caché deja el juego sin pasto? | **Sí**, sin ningún error (confirmado visualmente) |
| E2 | NGIO 2.3.1 frente a 1.0.17 | Detecta GCH; reescribe `GrassControl.ini` agregando claves y conservando valores; diálogo modal único |
| E3 | ¿Se genera con GCH presente? | Sí (113/113 celdas de WhiterunWorld); las Force actúan; NGIO borra `PrecacheGrass.txt` |
| E4 | ¿Hay modo tolerante? | **Sí**, con `SetGrassLoadCreate=0` y `bAllow*Grass=1`; el propietario lo eligió |
| E5 | ¿GCH persiste sus ajustes en los INIs? | **No**, ni al aceptar el menú de opciones |
| E6 | ¿USVFS monta un mod nuevo sin refrescar MO2? | **No**, y MO2 borra la línea escrita en `modlist.txt` |
| E7 | Seasons 1.9.2, pasada de invierno | Caché estacional obligatoria; nombres normales; el juego no se cierra solo |
| N5 | ¿Qué hook cede NGIO ante GCH? | Sin verificar |

Identidad de los artefactos (SHA-256 de los 7z de Nexus): GCH 1.0.3 `9BFE7646…31B6`, NGIO-NG 2.3.1
`C0867258…06B6`, Seasons of Skyrim 1.9.2 `AA178FFB…6F4A`.

## F0 — E1 (06/12/2026, desatendido)
Rig: G:\SkyClaw_R0_Rig_G (AE 1.6.1170), perfil NGIO_Descartable, NGIO 1.0.17 + Address Library + SKSE.
Auto-entrada con sStartingConsoleCommand=coc riverwood en el Skyrim.ini del perfil (revertido desde el respaldo).

### E1A — sin GCH
- NGIO 1.0.17 CREÓ overwrite\SKSE\Plugins\GrassControl.ini al arrancar (N2 confirmado para 1.0.17).
- Defaults: Use-grass-cache=false, Only-load-from-cache=false, Extend-grass-distance=false.

### E1B — con GCH 1.0.3 habilitado, sin .cgid
- Log GCH: "Changing settings for: Using precache" ⇒ modo juego con SetGrassLoadCreate=1 (fuerza carga desde .cgid inexistentes).
- Aplicó Force*: quitó NoGrass a WhiterunWorld, agregó NoGrass a KatariahWorld.
- NGIO 1.0.17 no registra detección de GCH (comparar con 2.3.1 en E2).
- CONFIRMADO VISUALMENTE por Facundo (06/12): con GCH activo y sin .cgid, Riverwood queda SIN pasto y sin error (captura_sin_pasto.webp); sin GCH hay pasto (E1A_sin_gch\captura_con_pasto.webp).

### Estado del rig al cerrar
- GCH vuelto a deshabilitado (-F0 GCH-NG...). Skyrim.ini: quitada la línea sStartingConsoleCommand agregada (copia con la línea en E1B_con_gch). MO2/Skyrim cerrados.
- Queda overwrite\SKSE\Plugins\GrassControl.ini creado por NGIO (copia en E1A_sin_gch); no se borró.

## F0 — E2 (06/12/2026, desatendido): NGIO-NG 2.3.1 (Nexus) + GCH 1.0.3, sin caché
Perfil NGIO_Descartable: NGIO 1.0.17 deshabilitado; habilitados F0 NGIO-NG 2.3.1, F0 GCH-NG 1.0.3, Address Library v13, SKSE 2.2.6. Auto-entrada coc riverwood.

### Resultados
- NGIO 2.3.1 carga en AE 1.6.1170 (handle 2, versión 02030010) y su log dice "Grass Cache Helper NG detected." (1.0.17 no lo registraba).
- NGIO 2.3.1 log: "Grass Cache is Disabled" (Use-grass-cache=false), placement compartido con workers.
- GCH: mismo comportamiento que E1B ("Using precache", Force Whiterun/Katariah).
- N2: NGIO 2.3.1 REESCRIBIÓ el GrassControl.ini existente en overwrite (sha 7B6F0E21… → A65F542A…): agregó claves nuevas
  (raycast, Grass-cliffs-*, Collision-preload-grid, Overwrite-grass-fade-in-time, Freeze-check-*, Updating-Cache,
  Load-from-BSA, Threaded-grass-placement, Smooth-grass-placement…) y CONSERVÓ los valores de Use-grass-cache,
  Only-load-from-cache, Extend-grass-distance, Skip-pregenerate-world-spaces y DynDOLOD-Grass-Mode.
  ⇒ PR-G: el escritor debe incluir el set de claves de la versión fijada de NGIO, o NGIO lo reescribe en overwrite.
- N5 (qué hook cede): no observable en los logs; queda NO_VERIFICADO.
- Ojo: Smooth-grass-placement=true en 2.3.1 → "regenerar cachés tras cambiarlo": entra en la huella del manifiesto (PR-H).

### Estado del rig
- Perfil restaurado desde modlist.antes.txt / Skyrim.ini.antes (solo NGIO 1.0.17 + AL + SKSE habilitados). MO2 y Skyrim cerrados.
- overwrite\SKSE\Plugins\GrassControl.ini queda en la versión reescrita por 2.3.1 (copias antes/después en esta carpeta). No se borró.

### Aviso modal de NGIO 2.3.1 (captura de Facundo: aviso_raycast_menu.webp)
- En el menú principal, NGIO 2.3.1 muestra UNA VEZ un diálogo Sí/No: "¿mostrar aviso cuando fallan consultas de física repetidas?" (Ray-cast-error-message).
- Tras mostrarlo escribe Asked-Enable-Raycast-Warning = true en GrassControl.ini (por eso apareció en la reescritura).
- RIESGO para generación desatendida: un modal en el menú puede trabar el arranque del clon. ⇒ PR-G: el GrassControl.ini del mod de config/caché debe traer Asked-Enable-Raycast-Warning=true y Ray-cast-error-message explícitos.

## F0 — E3 (06/12/2026, desatendido): generación con GCH activo
Perfil NGIO_Descartable: GCH 1.0.3 + NGIO 2.3.1 + AL + SKSE. GrassControl.ini (overwrite): Use-grass-cache=true, Only-pregenerate-world-spaces=WhiterunWorld. PrecacheGrass.txt en G:\SkyClaw_R0_Rig_G\skyrim (cwd de SKSE en MO2).

### Resultados
- GCH: "Changing settings for: Generating precache" (modo generación detectado por PrecacheGrass.txt en el cwd). Aplicó igual Force (quitó NoGrass a WhiterunWorld) ⇒ confirma que Force actúa en ambos modos.
- NGIO: 113/113 celdas de WhiterunWorld, "Grass generation finished successfully!", y el juego se cerró solo (~20 s de generación).
- Salida: 315 .cgid WhiterunWorldx..y...cgid (10.9 MB) en overwrite\Grass (con MAYÚSCULA esta vez; antes el rig tenía "grass": confirma trampa #13, comparar sin mayúsculas).
- NGIO BORRÓ PrecacheGrass.txt al terminar (no estaba al revisar). PR-D: no asumir que el flag sigue ahí; recrearlo por corrida.
- WhiterunWorld (vanilla con NoGrass) solo se genera porque GCH participa: confirma que el estado de GCH en el clon debe ser igual al del perfil.

### Estado
- Only-pregenerate-world-spaces vuelto a vacío. Use-grass-cache=true se deja para E4. overwrite\Grass queda para E4.

## F0 — E4 (06/12/2026, con Facundo): ¿existe un modo tolerante?
Caché solo de WhiterunWorld (315 .cgid de E3). GCH 1.0.3 + NGIO 2.3.1 (Use-grass-cache=true, Only-load-from-cache=false).

### E4a — GCH de fábrica (SetGrassLoadCreate=1)
- GCH "Using precache"; NGIO indexó 315 .cgid.
- Whiterun (con caché): HAY pasto. Riverwood (Tamriel, sin caché): NO hay pasto (capturas E4a_*).
- ⇒ GCH estricto manda aunque NGIO tenga Only-load-from-cache=false (N1: el valor de NGIO no rescata).

### E4b — GCH SetGrassLoadCreate=0 + Skyrim.ini del perfil bAllowCreateGrass=1, bAllowLoadGrass=1
- GCH ya no cambia los settings de carga (no aparece "Changing settings for: Using precache").
- Whiterun: HAY pasto. Riverwood (sin caché): HAY pasto (capturas E4b_*).
- ⇒ EXISTE modo tolerante: carga la caché donde la hay y crea pasto en vivo donde falta.
- Límite: no se verificó que en E4b Whiterun use el .cgid y no pasto creado en vivo (visualmente indistinguible); los logs de NGIO lo indexaron igual.

### Implicancias para el plan
- La regla "GCH estricto ⇒ cobertura W obligatoria (PR-I)" depende de SetGrassLoadCreate. Con el modo tolerante, una caché incompleta degrada a pasto en vivo en lugar de dejar el mundo pelado.
- **Decidido el 2026-12-06: modo tolerante.** Pregunta original (afecta PR-G/L): ¿publicar el GCH ini con SetGrassLoadCreate=0 + bAllow*=1 (tolerante) o mantener 1 (estricto, rendimiento máximo, exige cobertura completa)?
- Ojo: SetGrassLoadCreate=0 deja de poner bGenerateGrassDataFiles; para generar, el clon tiene que fijarlos explícitamente.

### Estado del rig
- GCH ini restaurado (sha 89BB3AA5… = original), Skyrim.ini del perfil y modlist restaurados (NGIO 1.0.17 + AL + SKSE), GrassControl.ini vuelto a la versión previa a E3 (Use-grass-cache=false).
- Queda overwrite\Grass con 315 .cgid de WhiterunWorld (10.9 MB) generados en E3: no se borró.

## F0 — E5 (06/12/2026, desatendido): ¿GCH persiste ajustes en los INIs?
Perfil NGIO_Descartable (LocalSettings=true): GCH 1.0.3 + NGIO 1.0.17 + AL + SKSE, coc riverwood, ~75 s en juego, cierre por CloseMainWindow.
Hash de TODOS los .ini del perfil y de My Games\Skyrim Special Edition antes/después (hashes_antes.csv, copias en antes\).

### Resultado
- GCH activo ("Using precache", cambió fGrassFadeRange 3000→1024 en memoria).
- NINGÚN INI cambió (perfil ni My Games), salvo la línea sStartingConsoleCommand que agregué yo (verificado por diff).
- ⇒ En arranque/salida normal GCH NO persiste sus ajustes. Parcial: NO se probó abrir y aceptar el menú de opciones,
  que es cuando Skyrim reescribe SkyrimPrefs.ini (necesita a Facundo). I-5/N6: completado en E5b (no persiste).

### Estado
- Perfil restaurado desde las copias (0 diferencias de hash). MO2 y Skyrim cerrados.

## F0 — E5b (06/12/2026, con Facundo): menú de opciones dentro de la partida con GCH activo
- GCH activo ("Using precache"). Facundo cambió ajustes en el menú de opciones dentro del juego (desde el menú principal no deja).
- Único INI cambiado: SkyrimPrefs.ini del perfil, solo fGamma (1.0→1.4) y fMouseHeadingSensitivity: lo que tocó Facundo.
- No aparece fGrassFadeRange=1024 ni ningún ajuste de pasto ⇒ GCH NO persiste sus cambios ni al guardar el menú. I-5/N6: VERIFICADO (no persiste).
- Perfil restaurado (modlist y SkyrimPrefs desde las copias; 0 diferencias de hash).

## F0 — E6 (06/12/2026, desatendido): ¿USVFS monta un mod nuevo sin refrescar MO2? (N3)
Sonda: mods\F0 E6 Sonda\E6Sonda_NGIO.ini (NGIO 2.3.1 carga *_NGIO.ini del Data y lo anota en su log).

### Corrida 1 — MO2 YA ABIERTO; creo la carpeta y escribo +F0 E6 Sonda en modlist.txt; lanzo SKSE (moshortcut a la instancia abierta)
- NGIO: "No .ini files with _NGIO suffix were found" ⇒ USVFS NO montó el mod nuevo.
- Peor: al lanzar, MO2 REESCRIBIÓ modlist.txt desde su estado en memoria y BORRÓ la línea "+F0 E6 Sonda" (modlist.tras_lanzar.txt, 18:09:16).
### Corrida 2 (control) — MO2 cerrado, misma línea, MO2 nuevo
- NGIO: "Loading object config ...\Data\E6Sonda_NGIO.ini" ⇒ la sonda funciona; con MO2 recién abierto se monta.

### Conclusión
- N3 REFUTADO: sin refrescar MO2 un mod nuevo no se ve, y la escritura de modlist.txt con MO2 abierto SE PIERDE en silencio.
- ⇒ D2 (PR-K/L): publicar/activar exige MO2 CERRADO (comprobar antes) y verificar modlist después; trampa #21 confirmada.

### Estado
- Perfil restaurado (modlist.antes / Skyrim.ini.antes). MO2/Skyrim cerrados.
- Queda la carpeta mods\F0 E6 Sonda (1 archivo .ini de texto, creada por mí) sin borrar; MO2 la listará como deshabilitada.

- Carpeta mods\F0 E6 Sonda borrada con permiso de Facundo (06/12).

## F0 — E7 (06/12/2026, desatendido): Seasons of Skyrim 1.9.2 (po3), pasada forzada a invierno
Mod F0 Seasons 1.9.2 (Nexus): DLL AE1170 + SnowOverSkyrim.esp + .pex. GCH 1.0.3 + NGIO 2.3.1. Sin datos de estación de terceros (_WIN/_SPR… formswaps).

### Arranque 1 (sin GCH)
- El 7z NO trae INI: la DLL CREA overwrite\SKSE\Plugins\po3_SeasonsOfSkyrim.ini y además overwrite\Seasons\MainFormSwap_WIN.ini (72 KB, autogenerado) y Seasons\Serialization.ini (uLoadOrderHash).
- Defaults: Season Type = 5 (por meses), mapa de meses 1/2/3/4, y [Winter]/[Spring]/[Summer]/[Autumn] con Grass = true (texto exacto "true") ⇒ con Seasons instalado GCH SIEMPRE buscará .WIN/.SPR/.SUM/.AUT.cgid (sin fallback al normal): la caché estacional es OBLIGATORIA, no opcional (refuerza decisión S en v1).
- Worldspaces por defecto: Tamriel|MarkarthWorld|RiftenWorld|SolitudeWorld|WhiterunWorld|DLC1HunterHQWorld|DLC2SolstheimWorld.

### Generación invierno (Season Type = 1, Only-pregenerate=WhiterunWorld)
- Seasons: "Season mode is 1", Winter. GCH: "Generating precache". NGIO: 113/113, "finished successfully".
- NGIO escribe nombres NORMALES (*.cgid); el renombre a .WIN.cgid lo tiene que hacer Sky-Claw (confirmado).
- Contenido distinto al normal: 307 archivos / 5.6 MB vs 315 / 10.9 MB; 276 distintos, 31 iguales, 0 nuevos.
  ⇒ En invierno NGIO NO escribe .cgid para 8 celdas (sin pasto invernal). Trampa #16: "celda sin archivo" ≠ "corrida incompleta"; la cobertura por estación necesita el progreso del log de NGIO (113/113), no contar archivos.
- DIFERENCIA con E3: el juego NO se cerró solo al terminar (seguía respondiendo >6 min; lo cerré con CloseMainWindow). PR-D/S: con Seasons, terminar la pasada por la línea "Grass generation finished successfully!" del log + cierre ordenado, no por salida del proceso.
- NGIO volvió a borrar PrecacheGrass.txt.

### Estado del rig
- modlist/plugins/loadorder y GrassControl.ini restaurados; Seasons y GCH deshabilitados; po3 ini vuelto a Season Type = 5.
- Quedan en overwrite (creados por Seasons/NGIO, no borrados): Seasons\*.ini, SKSE\Plugins\po3_SeasonsOfSkyrim.ini y Grass\ con los 307 .cgid de invierno. Copias en esta carpeta; la caché normal de E3 está en E3_generacion_con_gch\cache_whiterun_normal.
- Mod F0 Seasons 1.9.2 (Nexus) queda instalado y deshabilitado.
