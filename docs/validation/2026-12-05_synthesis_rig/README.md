# Paquete de evidencia — Synthesis en rig real (2026-12-05)

Base: `5b9a10667ad33f6def5d375a61a988c00e0da177`. Worktree limpio. HOLD en `False` en el repo.

- [Informe final](final-report.md)
- [Entorno](environment.json)
- [Aislamiento](isolation.json)
- [Hashes de binarios](binary-hashes.json)

Por paquete:

- **S-A** (`s-a/`): C1' preset, C2' frío (FAIL) y tibio (PASS), C2'' preset ajeno, C3 Fase 1,
  C4 Fase 2, C5 shims, C6a cancelación en Fase 1 (desde S-C), C7 ADR 0017, C8 repetición.
- **S-B** (`s-b/`): C6b cancelación en Fase 2 ×3, listados de procesos y log.
- **S-C** (`s-c/`): S4 5 ciclos + cancelación mid-build.
- **S-D** (`s-d/`): S3a FormIDs estables, S3b split >254 masters y el patcher local no commiteado.

Los JSON son extractos redactados de la evidencia cruda del rig; los logs son extractos. No hay tokens,
nombre de usuario, host ni SID. La evidencia cruda queda en el rig del operador.
