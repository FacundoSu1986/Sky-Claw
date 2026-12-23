# Sidecar WB 315 — transacción, activación y rollback

**Audiencia:** ingeniería / QA adversarial.
**Estado:** **prototipo verificado parcialmente**. Paridad GUI y bridge no verificados.
**Fecha:** 2026-11-07.
**Base:** sidecar GPL-3 `C:\SkyClaw_WB_Sidecar\wb-v315-headless`, rama
`sidecar/wb315-headless`, commits `2a03568159` + esta evidencia; Sky-Claw
`research/etapa6-headless-wb` (docs, sin push). Sin tocar `main`/producción.

## 1. Transacción implementada

`skyclaw_wb_sidecar/transaction.py`:
- snapshot byte-fiel de artefacto y `plugins.txt`;
- lock exclusivo (`O_CREAT|O_EXCL`, PID, release en `finally`);
- escritura atómica (tmp + `os.replace`);
- rollback si el bloque falla;
- activación idempotente del BP preservando BOM/CRLF, comentarios MO2 y sin
  duplicar líneas.

El manifiesto admite `activation.plugins_txt` (opcional, absoluto y existente).
En ese modo, el builder envuelve build + verificación + activación en la
transacción; si algo falla, restaura artefacto y plugins.

## 2. Resultados ejecutados

### Activación exitosa

- `exit=0`, 2,4 s, artefacto 1 863 B sha `A0582D7E…`, masters Skyrim+Dawnguard,
  grupos LVLN/LVLI.
- `result.activation = {plugins_txt, changed: true, patch_name}`.
- La copia de `plugins.txt` quedó con `*Bashed Patch, 0.esp`.
- Evidencia: `evidence/sidecar-activation-test/result.json`,
  `plugins-activated-preserved.txt`.

### Fuente inexistente (preflight)

- `exit=2`, `success=false`, `message = "source no existe en Data/: 'NoExiste.esp'"`.
- Artefacto y `plugins.txt` **sin cambios**.
- Evidencia: `evidence/sidecar-cli-test/result-missing.json`.
- Bug corregido: antes el sidecar **auto-seleccionaba fuentes** y reportaba
  éxito; ahora `autoIsChecked=False` y las fuentes del manifiesto deben existir.

### Target no-BP (seguridad)

- `patch_name` debe empezar con `Bashed Patch`; si el target existe debe ser TES4
  con `CNAM="BASHED PATCH"`. Si no, aborta **antes de ejecutar WB**.
- Verificado: target `Bogus.esp` (texto inválido) ⇒ `exit=2`, artefacto/plugins/
  Bogus sin cambios.
- Bug detectado: WB podía **recrear** un plugin no-BP con nombre arbitrario;
  bloqueado por preflight.
- Evidencia: `result-safe.json`.

### Rollback con fallo de build forzado (test inyectado)

- Ejecutor inyectado escribe artefacto corrupto y devuelve exit 2.
- Resultado: `success=false`; artefacto restaurado byte a byte; `plugins.txt`
  restaurado; lock liberado.
- Test: `tests/test_builder_rollback.py::test_fallo_de_build_restaura_artefacto_y_plugins`.
- También: target no-BP no ejecuta WB y no muta archivos.

## 3. Tests

```text
cd C:\SkyClaw_WB_Sidecar\wb-v315-headless
python -m pytest tests -q   -> 32 passed
```

Cubren: contrato JSON, paths, patch_name, sources/tags, duplicados, parser TES4
independiente, exit codes CLI, activación (BOM/CRLF, idempotencia), lock,
rollback, preflight de target y rollback del builder.

## 4. Límites

- El lock es **local del sidecar**; no es el lock/journal de Sky-Claw ni el de
  `ProfileSandbox`. La integración productiva debe reutilizar el mecanismo de
  Sky-Claw y registrar mutation targets en el job.
- La activación se prueba sobre una **copia** de `plugins.txt`; no se tocó un
  perfil MO2 real ni producción.
- **Fallo real end-to-end verificado:** el target `Bashed Patch, 0.esp` quedó
  abierto por otro proceso con `FileShare.Read` (deniega write/delete). WB
  terminó `exit 4`; el sidecar reportó `success=false`, `exit_code=4`, y
  **artefacto + plugins quedaron sin cambios**. Evidencia:
  `evidence/sidecar-locked-target/result.json`. La restauración es idempotente:
  si los bytes no cambiaron, no reescribe el target bloqueado.
- No hay timeout/cancelación desde Sky-Claw; el sidecar puede colgarse.
- No hay bridge/MO2/USVFS (F3/H-7).
- No hay paridad GUI 315 todavía.

## 5. Próxima acción

1. Timeout/cancelación desde Sky-Claw y verificación del árbol de procesos.
2. Integrar verificación/activación con `ProfileSandbox`/journal de Sky-Claw y
   mutation targets del bridge (diseño, sin cablear a producción).
3. Baseline GUI 315 manual + comparación semántica.
4. Bridge `wrye_bash`: validador y handler propios cuando haya MO2 descartable.
