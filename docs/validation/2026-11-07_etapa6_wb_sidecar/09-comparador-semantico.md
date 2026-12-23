# Comparador semántico TES4 para paridad GUI/sidecar

**Audiencia:** ingeniería / QA adversarial.
**Estado:** **módulo MIT verificado en tests y con artefactos reales**. No cableado
a producción ni a `verificar_etapa_asistida`.
**Fecha:** 2026-11-07.
**Base:** `research/etapa6-headless-wb`, worktree local; sin push.
**Sin tocar** `main`/producción.

## 1. Qué hace

`sky_claw/local/tools/plugin_semantic_compare.py` compara dos plugins TES4 sin
depender de sha256 ni de `mtime`:

- masters;
- flags y `form_version`;
- header TES4 **excluyendo `SNAM`** (timestamp de build);
- grupos de nivel superior;
- registros por `(firma, FormID)` y payload crudo, con detección de registros
  sólo en A/B y payload distinto.

Devuelve `ComparacionPlugins(equivalentes, diferencias, solo_en_a, solo_en_b,
registros_distintos)`. No implementa merge ni interpreta leveled lists.

## 2. Resultados

- Tests: **4 passed** (idénticos; SNAM distinto sigue equivalente; payload
  distinto se reporta; registro faltante + masters distintos se reportan).
- `ruff` limpio; `mypy` sin issues en el módulo.
- **Artefactos reales**: dos builds del sidecar de corridas distintas, ambos
  1 863 B pero con **sha distinto por SNAM** (`D9E064BD…` vs `0771D555…`),
  resultaron **semánticamente equivalentes** (mismos masters `Skyrim.esm` +
  `Dawnguard.esm`, grupos `LVLN`/`LVLI`, mismos registros/payloads).
- Evidencia: `evidence/sidecar-cli-test/artifact-explicit.esp` y
  `evidence/sidecar-verifier/artifact-post.esp`.

## 3. Límites

- **No hay baseline GUI 315**: el comparador está listo, pero E3 sigue
  **NO VERIFICADA**. La paridad requiere que el operador construya el artefacto
  GUI con la misma config/load order.
- No compara semántica de registros LEVELED LIST más allá del payload crudo; si
  GUI y sidecar difieren por orden de subrecords o normalización, lo reportará
  como payload distinto (correcto para investigar, no como falso verde).
- No está cableado a producción ni a `verificar_etapa_asistida`.
- Sin bridge/MO2/USVFS (F3/H-7).

## 4. Próxima acción

1. Baseline GUI 315 manual con los fixtures; comparar GUI vs sidecar y reportar
   diferencias reales.
2. Cablear comparador/verificador a la etapa 6 detrás de feature flag
   desactivada, sin reemplazar ADR 0016.
3. Bridge `wrye_bash` cuando haya MO2 descartable.
