# Operaciones

> **Audiencia:** operadores, responsables de release y soporte.
>
> **Estado:** Parcial; el runtime dispone de controles operativos, pero no hay
> una release GA firmada.
>
> **Fuentes canónicas:** `DEPLOYMENT.md`, `sky_claw/logging_config.py`,
> `sky_claw/app_context.py` y `.github/workflows/`.
>
> **Última verificación:** 2026-07-25 sobre `origin/main` `c6ab35e`.

## Runbooks

- [Standalone y USVFS](deployment_standalone_usvfs.md) — **leer antes del primer
  ritual**: Sky-Claw no hereda la VFS de MO2, y esa invariante decide qué ven y
  dónde escriben las herramientas.
- [Observabilidad](observability.md)
- [Recuperación](recovery.md)
- [Synthesis en la etapa 7](synthesis.md) — instalación, ejecución en segundo plano, estado
  de activación en MO2 y verificación pendiente en Windows.
- [Release](release.md)
- [Validación en rig real](real_rig_validation.md)
- [Caché de pasto desatendida de la etapa 8](grass_cache_desatendida.md) — cómo analizar el
  perfil, generar o reanudar, interpretar la certificación y activar desde la Forja o el agente.
- [R0: re-certificación de la etapa 9 en rig real](r0_recertificacion_en_rig.md) — runbook de
  mediciones y plantilla de evidencia para la sesión de rig que precede al levantamiento del HOLD.
- [Smoke de la etapa 6 asistida en el rig Windows](etapa6_smoke_rig.md) — procedimiento y
  resultado de la corrida de Wrye Bash asistido (MO2 + USVFS); el informe completo queda fuera
  del repo.
- [Smoke de LOOT desatendido en el rig Windows (R0–R8)](loot_smoke_rig.md) — **ejecutado** en rig
  real (R0–R8 en PASS, corridas r0_loot_2 y r0_loot_2b); checklist por superficie (GUI y agente) con
  verificación física y estado del journal.
- [Smoke de Pandora en el rig Windows (U-04, P0–P6b)](pandora_smoke_rig.md) — **especificación, no
  ejecutada**: preregistro falsable de H1–H6 (vector CLI, `--auto_run` sin caché, ubicación de `Engine.log`,
  severidad de la reversión, `--output` y restauración de la salida); la evidencia va a un PR posterior.
- [Alta de un build nuevo de TexGen/DynDOLOD en el contrato de UI](dyndolod_alta_de_build_uia.md) —
  procedimiento con el script de medición de **solo lectura**; probado solo con una GUI simulada, nunca
  contra la GUI real de un build.
- [Prueba del generador nativo de parallax en un rig real](native_parallax_prueba_en_rig.md)
- [Parallax nativo (beta): estado y cómo ajustar la profundidad](native_parallax_beta.md)
- [Parallax automático: pruebas que faltan en local](native_parallax_pruebas_locales.md)
- [Runbook P7: provisionar un Golden Master](p7_golden_master_runbook.md) — provisionamiento
  Stock → Generation → Clone, con guía operativa (§12); **certificado** el 2026-11-28
  (`GOLDEN_MASTER_CERTIFIED`). Cada mutación exige aprobación explícita del propietario.
- [Cutover en frío de la base de coordinación (D-01)](d01_cutover_base_de_coordinacion.md) —
  procedimiento **propuesto**, no ejecutado: inventario de solo lectura, declaración de raíces,
  backup consistente y límites (binarios viejos, sweep por antigüedad).
- [Deployment y preflight](../../DEPLOYMENT.md)

## Regla operativa

Separar siempre:

- verificado por lectura;
- verificado por tests o CI;
- verificado en un MO2/USVFS real;
- pendiente de verificación.

Un artifact de CI que arranca no demuestra firma, instalador, VFS, rollback ni
ausencia de procesos nietos.
