# Guía del operador — rig de BodySlide

> **Audiencia:** el propietario, que corre el rig en su Windows.
>
> **Cuándo:** el sondeo C4 se puede correr **ya**: no depende de 2d-2. El rig completo (N1, A1,
> A2, A7, A13/A14, A16) va **después** de que 2d-2 esté mergeado.

## Fase 0 — Preparar el rig (una vez)

1. **Carpeta propia** `G:\SkyClaw_Rigs\BodySlide_Rig` (P-5). No reusar `G:\SkyClaw_R0_Rig_G`
   tal cual: comparte `gamePath` con el rig de Synthesis (brief §8).
2. **Skyrim:** copiar `G:\SkyClaw_R0_Rig_G\skyrim` a `G:\SkyClaw_Rigs\BodySlide_Rig\skyrim` con
   `robocopy`, igual que se hizo de E: a G:.
3. **MO2 portable** en `G:\SkyClaw_Rigs\BodySlide_Rig\mo2` (`portable.txt`), con un perfil nuevo
   `C4` y `gamePath` apuntando al Skyrim del paso 2.
4. **BodySlide and Outfit Studio:** antes de descargarlo, pasame archivo, origen, versión,
   licencia y tamaño y lo autorizás por escrito (P-5). Se instala como el mod
   `BodySlide and Outfit Studio`. Anotá el SHA-256 de `BodySlide x64.exe`.
5. **Slider set de prueba:** uno sintético propio, o uno de un mod cuya licencia permita uso
   local. Anotá grupo, origen y licencia.
6. **Mod scratch:** crear la carpeta vacía `mods\Sky-Claw BodySlide Scratch` y habilitarla al
   final del orden de carga.
7. **Respaldo:** copiar `mods\BodySlide and Outfit Studio\CalienteTools\BodySlide\` a
   `docs\validation\2026-11-29_bodyslide_c4\backup\` en tu checkout (para restaurar entre corridas).

## Fase 1 — Sondeo C4 (ahora)

Todos los comandos son de **`cmd.exe`** (no PowerShell: `set` y `^` no funcionan igual) y se corren
desde la raíz de tu checkout de Sky-Claw.

1. Completá los campos `<completar>` de `PREREGISTRO.md` y sellalo **antes** de abrir MO2:
   `certutil -hashfile docs\validation\2026-11-29_bodyslide_c4\PREREGISTRO.md SHA256 > docs\validation\2026-11-29_bodyslide_c4\PREREGISTRO.md.sha256`.
2. Creá los dos ejecutables de MO2 que describe el preregistro (overwrite normal y forzado).
3. Por cada corrida, con MO2 **cerrado**. Los comandos muestran la C4-1: en las demás reemplazá
   `c4-1` por `c4-2`, `c4-3` o `c4-4` en **todas** las rutas (capturas, comparación y staging).

   ```
   set SKYCLAW_ISOLATED=1
   python -I scripts\bodyslide_sondeo_c4.py captura --mo2 G:\SkyClaw_Rigs\BodySlide_Rig\mo2 ^
       --mod-bodyslide "BodySlide and Outfit Studio" --mod-scratch "Sky-Claw BodySlide Scratch" ^
       --staging G:\SkyClaw_Rigs\BodySlide_Rig\c4_staging\c4-1 ^
       --salida docs\validation\2026-11-29_bodyslide_c4\c4-1_antes.json
   ```

   Abrí MO2, lanzá el ejecutable de la corrida, esperá que BodySlide termine y cerrá MO2.
   Repetí la captura con `--salida ...\c4-1_despues.json` y después:

   ```
   python -I scripts\bodyslide_sondeo_c4.py comparar ^
       docs\validation\2026-11-29_bodyslide_c4\c4-1_antes.json ^
       docs\validation\2026-11-29_bodyslide_c4\c4-1_despues.json ^
       --salida docs\validation\2026-11-29_bodyslide_c4\c4-1_cambios.json
   ```

4. Entre corridas, restaurá desde `backup/` y vaciá el overwrite, el scratch y el staging.
5. Pasame los `*_cambios.json` (o subilos en una rama): yo escribo `final-report.md` contra el
   preregistro y, si alguna hipótesis falla, propongo el rediseño de D3/D4 antes de cablear.

## Fase 2 — Rig completo (después de 2d-2)

Cuando 2d-2 esté mergeado te preparo el preregistro de N1, A1, A2, A7, A13/A14 y A16 con un exe
nuevo de la rama. No se corre antes: sin la publicación no hay `PUBLISHED` que verificar.
