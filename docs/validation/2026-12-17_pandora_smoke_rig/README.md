# Pandora U-04 — smoke real P0–P6a en sandbox — 2026-12-17 (Etapa 3)

**Veredicto:** **U-04 CERRADO con salvedades documentadas** (H5/H6 confirmadas en P4 y P6a; H5 también en P1). P5 y P6b **NO EJECUTADAS**; P6b no decide U-04.

- [Resultados finales P0–P6b, H1–H6 y veredicto](RESULTADOS.md)
- [P0 (H1/H3)](p0_result.json)
- P1–P4: [p1](p1.json) · [p2](p2.json) · [p3](p3.json) · [p4](p4.json)
- P6a: [baseline](p6a_baseline.json) · [verificación](p6a_verification.json) · [resumen](p6a_verification_summary.json)
- [Log GUI de P6a](p6a_gui.log) · [inicio](p6a_gui_process_start.txt) · [fin](p6a_gui_process_end.txt)
- [Auditoría del SHA agregado](audit_aggregate_sha.json) · [limpieza de user.config](userconfig_cleanup.json)

**Salvedades:** Pandora 5.0.0-beta (H1 adaptada; contrato #1215); waiver D2 (sin XPMSSE, 1 mod Pandora); P5/P6b NO EJECUTADAS; P6a con `SKY_CLAW_GUI_EXIT_GRACE_SECONDS=0.3` (override temporal autorizado; el default de 15 s y el botón «Cerrar Sky-Claw» que se niega con ritual quedan como finding de producto para triage aparte); T-27 (MO2/USVFS) sigue abierto.

**Alcance:** P0 manual (copia B) y P1–P4 por servicio real en sandbox descartable; P6a por GUI real (Firefox) con HOME aislado. **No se tocó el rig real** (`G:\Modding\Skyrim_Runtime_1.6.1170`, `G:\Modding\MO2\SkyrimSE`, perfil real). No se incluyen backups (197.8 MB), `.hkx`, ejecutables, sandbox, copies ni outputs; quedan en el rig. No se editaron código, workflows ni licencias.

**Sanitización:** rutas de usuario local reemplazadas por placeholders; se conservan raíces `G:` del rig y el texto literal `DOVAHKIIN` cuando aparece en evidencia de GUI. `p6a_gui.log` es el log sanitizado de la corrida con override; el monitor casero de P6a no se incluye (tuvo falsos positivos de wrapper y un bug de puertos; el informe documenta la limitación y la validez se sostiene en el log, el journal y las comprobaciones directas).
