# Verificador independiente del result del sidecar WB

**Audiencia:** ingeniería / QA adversarial.
**Estado:** **módulo MIT verificado en tests y contra un result real**. No cableado
a producción ni a `verificar_etapa_asistida`.
**Fecha:** 2026-11-07.
**Base:** `research/etapa6-headless-wb`, worktree local; sin push.
**Sin tocar** `main`/producción.

## 1. Qué hace

`sky_claw/local/tools/wrye_bash_sidecar_result.py`:

- Lee el result JSON del sidecar con **schema cerrado** (`schema=1`,
  `success`, `message`, `exit_code`, engine, artifact, config, activation).
- Si el sidecar reporta `success=false`, devuelve una verificación fallida con el
  motivo; no inspecciona el artefacto.
- Si reporta `success=true`, **no lo cree**:
  - exige `config.patcher == "Leveled Lists"`, `patch_name` Bashed Patch y
    `sources` no vacías;
  - comprueba que el artefacto sea absoluto y (opcionalmente) esté dentro de la
    raíz permitida;
  - recalcula `bytes` y `sha256`, y los compara con el result;
  - parsea el header TES4 con el parser canónico de Sky-Claw
    (`validators/plugin_header.py`) y compara masters;
  - enumera los `GRUP` de nivel superior y exige `LVLI` y/o `LVLN`;
  - si hay activation, valida `plugins_txt` absoluto y, con `changed=true`, que
    el patch esté realmente activo.

Devuelve `VerificacionSidecar(success, motivos, artefacto, config, activation)`.
Contrato inválido/mentira del result ⇒ `ContratoSidecarInvalidoError` (fail
closed), nunca un falso `success`.

## 2. Resultados

- Tests: **7 passed** (`tests/test_wrye_bash_sidecar_result.py`), cubren result
  válido, sha256 falso, grupos faltantes, artefacto fuera de raíz, masters
  inconsistentes, schema desconocido y `success=false` por timeout.
- `ruff check`/`format` limpios; `mypy` sin issues en el módulo.
- **Result real del sidecar verificado**:
  - artefacto 1 863 B sha `0771D555…`;
  - masters `Skyrim.esm`, `Dawnguard.esm`;
  - grupos `LVLN`, `LVLI`;
  - config Leveled Lists con fixtures A/B;
  - activation `changed=true` con `*Bashed Patch, 0.esp`;
  - `verificar_resultado_sidecar` ⇒ `success=True`, sin motivos.
- Evidencia: `evidence/sidecar-verifier/` (result, artefacto, plugins).
- Relacionados: `test_wrye_bash_headless_build.py` + verifier ⇒ 69 passed,
  1 skipped.

## 3. Límites

- No está cableado a `verificar_etapa_asistida` ni al servicio de etapa 6.
- No valida semántica de registros LVLI/LVLN (solo grupos/masters/hash); para
  paridad GUI se necesita comparación de registros y baseline GUI.
- No verifica el proceso que generó el result (eso es bridge/handler).
- No hay activación productiva: `activation` se valida, no se ejecuta aquí.
- Sin bridge/MO2/USVFS (F3/H-7); sin paridad GUI 315.

## 4. Próxima acción

1. Cablear el verificador al flujo de etapa 6 **detrás de feature flag
   desactivada**, sin reemplazar ADR 0016.
2. Baseline GUI 315 manual + comparación semántica de registros.
3. Implementar `wrye_bash` en el bridge cuando haya MO2 descartable.
