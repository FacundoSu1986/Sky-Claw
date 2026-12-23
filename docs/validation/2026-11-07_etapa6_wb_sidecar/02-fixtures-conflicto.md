# Sidecar WB 315 — fixtures de conflicto LVLI y merge real

**Audiencia:** ingeniería / QA adversarial.
**Estado:** **verificación parcial de merge**. No hay baseline GUI aún; no es `APTO`.
**Fecha:** 2026-11-07.
**Base:** sidecar GPL-3 `C:\SkyClaw_WB_Sidecar\wb-v315-headless` (rama
`sidecar/wb315-headless`, merge `d6590f895b`), Sky-Claw `research/etapa6-headless-wb`
(evidencia; sin push). Sin tocar producción.

## 1. Fixtures

Se generaron dos plugins TES4 válidos (`SkyClawFixtureA.esp`, `B.esp`, 367 B cada uno),
cada uno sobrescribiendo el mismo registro `LVLI 0x15c6e` (`ClothesFarm`) con una entrada
extra distinta:

- A agrega `LVLO {level=1, formID=0x6c1db, count=1}`.
- B agrega `LVLO {level=1, formID=0x6c1dc, count=1}`.
- Ambos llevan `{{BASH:Relev,Delev}}` en `CNAM` y masters `Skyrim.esm`.

Generador: `C:\SkyClaw_WB_Sidecar\tools\make_fixtures.py` (copia en evidencia).
Fixtures: `C:\SkyClaw_WB_Sidecar\fixtures\` (no en `main` ni en producción).

## 2. Requisito de load order (fallo encontrado)

Primer intento: fixtures al final del `plugins.txt`, después de `Bashed Patch`.
`ListsMerger` no los incluyó (`configItems` quedaba `[]` tras `valid_srcs`) porque
`valid_srcs` solo admite plugins **anteriores** al Bashed Patch. No era un problema de
merge ni de tags.

Corrección: `plugins.txt` con fixtures **antes** de `Bashed Patch, 0.esp`:

```
*... masters ...
*SkyClawFixtureA.esp
*SkyClawFixtureB.esp
Bashed Patch, 0.esp
Bashed Patch, 1.esp
```

## 3. Corrida exitosa

Config JSON explícita (`ListsMerger` con `configItems` = fixtures, `configChecks` true,
`configChoices` Relev/Delev), wrapper con `SIDECAR_BLOCK_WX=1`.

Resultado:
- `exit=0`, 2,7 s, sin ventana, sin importar `wx`.
- Log: `Leveled Lists` escanea **SkyClawFixtureA.esp** y **SkyClawFixtureB.esp**.
- Artefacto: **1 863 B**, sha `FD8F9CA7…` (vs 1 827 B sin fixtures).
- `LVLI 0x15c6e` (`ClothesFarm`): `LLCT=10` (8 originales + 1 de A + 1 de B);
  `LVLO` incluye `0x6c1db` y `0x6c1dc`.
- `esp_census`: `LVLI: 4`, `LVLN: 2`, 6 records.

**Conclusión:** el motor de Wrye Bash 315, vía sidecar headless, **mergea conflictos
reales de leveled lists** sin GUI ni RPA.

## 4. Fallos y ruido observados

- El primer intento falló por **BOM UTF-8** en el JSON; corregido usando `utf-8-sig`.
- El segundo falló por load order (arriba); corregido.
- Ruido no bloqueante: `windows.py` intenta parsear `MicrosoftGame.Config` de Age of
  Empires IV y loguea traceback; es un warning del entorno, no del build.
- `mtime` del artefacto se preserva; no sirve para detectar rebuild. La identidad debe
  ser contenido + parseo semántico.

## 5. Límites

- **No hay baseline GUI 315**: falta que el operador abra WB GUI con estos fixtures,
  la misma config y load order, y genere el artefacto de referencia para comparar.
- **No hay sidecar empaquetado/test TDD**: el wrapper y la subclase son laboratorio.
- **No hay activación/rollback** ni bridge (F3/H-7 sigue bloqueado).
- Los fixtures usan un registro del artifact de referencia; no son mods de producción.
- No se modificó la instalación real de Skyrim; todo en sandbox.

## 6. Evidencia

- `C:\SkyClaw_Spike_Sandbox\spike-headless-wb\evidence\fixtures-leveled-conflict\`:
  fixtures, plugins pre, config, logs, `artifact-fixtures3.esp`, `make_fixtures.py`.
- `C:\SkyClaw_WB_Sidecar\fixtures\`: fixtures y artefacto de referencia.
- `docs/validation/2026-11-07_etapa6_wb_sidecar/01-sidecar-v315-viabilidad.md`: viabilidad
  base del sidecar.

## 7. Próximo paso

1. **Baseline GUI 315 manual** con los mismos fixtures/config/load order.
2. Comparación semántica GUI vs sidecar (registros LVLI/LVLN, masters, LLCT/LVLO).
3. Empaquetar el sidecar (CLI/JSON versionado, validación, exit codes, tests TDD).
4. Bridge y activación cuando el operador abra MO2 descartable.
