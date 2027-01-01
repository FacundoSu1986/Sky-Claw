# Evidencia de validación

> **Audiencia:** operadores y responsables de aceptación.
>
> **Estado:** índice de evidencia fechada; no reemplaza el runbook.
>
> **Fuente canónica:** [validación en un rig real](../operations/real_rig_validation.md).

Cada paquete registra lo observado en un rig concreto. Un estado `Bloqueado` o
`No ejecutado` es evidencia de precondiciones incompletas, no una validación del
runner.

- [Inventario GA del 2026-07-30](2026-07-30_ga_rig_inventory.md)
- [Gate T5-v2 DynDOLOD etapa 9 — 2026-09-10](2026-09-10_t5v2_dyndolod_stage9.md)
- [Gate UIA de Output (T5-v2.1) — rig limitado 2026-09-15](2026-09-15_uia_gate_v2_rig.md)
- [P7-A5-COMPAT — MO2 2.5.2 vs FILE_SHARE_NONE — 2026-11-17 (INCONCLUSIVE; MO2 real no ejecutado)](2026-11-17_p7_a5_compat_report.md)
- [Golden Master — certificación final P7-A…P7-G (2026-11-28)](golden_master_final_certification.md) — `P7F_PASS` · `P7G_PASS` · `GOLDEN_MASTER_CERTIFIED`; baselines, reconciliaciones y límites
- [Protocolo reproducible del RIG de certificación Golden Master](golden_master_certification_rig.md) — preflight, escenarios S1–S9, fronteras IP0–IP6, C3/C4/C6/C7, ETW acreditado y criterios PASS/FAIL
- [xEdit Bridge — auditoría independiente de aceptación — 2026-11-15](2026-11-15_xedit_bridge_acceptance.md) — `XEDIT_BRIDGE_ACCEPTED_WITH_LIMITATIONS`
- [xEdit Bridge — plan y gate de la aceptación real con LLM/HITL — 2026-11-15](2026-11-15_xedit_bridge_llm_real_plan_gate.md) — borrador de plan, sin ejecución
- [xEdit Bridge — aceptación real post-#945 (HITL real + SSEEdit 4.1.5f) — 2026-11-15](2026-11-15_xedit_bridge_aceptacion_real_post_945.md) — `XEDIT_BRIDGE_ACCEPTED_WITH_LIMITATIONS`; reemplazada por la del 2026-11-17
- [xEdit Bridge — aceptación real post-#955 (HITL real + SSEEdit 4.1.5f) — 2026-11-17](2026-11-17_xedit_bridge_aceptacion_real_post_955.md) — oráculo 19/19 `PASS`, `XEDIT_BRIDGE_ACCEPTED_WITH_LIMITATIONS` 🟡
- [R0 ronda 6 — R0-2, identidad del bundle del bridge en MO2 real — 2026-11-21 (pasos 1, 3 y 4 PASS; paso 2 FAIL contra el preregistro: rechazo verificado, sin `rc≠0`; exe `ef7777c1…9e55`)](2026-11-21_r0_recertificacion/final-report.md) · [addendum](2026-11-21_r0_recertificacion/addendum-reclasificacion-paso2.md)
- [BodySlide C4 — ubicaciones físicas bajo USVFS — 2026-12-02 (resultados exploratorios; el preregistro no llegó a sellarse)](2026-11-29_bodyslide_c4/RESULTADOS_C4.md) · [preregistro en BORRADOR](2026-11-29_bodyslide_c4/PREREGISTRO.md) · [guía del operador](2026-11-29_bodyslide_c4/GUIA_DEL_OPERADOR.md)
- [BodySlide rig real PR 2 — 2026-12-04](2026-12-04_bodyslide_rig_pr2/RESULTADOS.md) — A2 (con limitación evidenciaria), A13, A14 con evidencia del operador, A16 y C-ID `PASS`; N1 `BLOCKED` hasta PR 3; A1, A7 y A14 automática no medidos; `DONE_WITH_LIMITATIONS` 🟡
- [BodySlide rig N1 — serie 2026-12-09](2026-12-06_bodyslide_rig_n1/ADDENDUM_2026-12-09.md) — 4/4 `PASS`, primer `PUBLISHED` por camino de producción · [preregistro sellado](2026-12-06_bodyslide_rig_n1/PREREGISTRO.md)
- [BodySlide rig 4c — ganadores bajo MO2/USVFS — 2026-12-12](2026-12-12_bodyslide_rig_4c/RESULTADOS.md) — 3/3 `PASS` + selector de la GUI (D5); barrera de producción todavía en `False`
- [BodySlide rig de Activación — 2026-12-24](2026-12-24_bodyslide_rig_activacion/PREREGISTRO.md) — seis casos desde la ventana y el agente, sin arnés. Primera serie (2026-12-25): **FAIL en AC-1**; segunda, corregido el problema (2026-12-25): **PASS en los seis casos** ([resultados](2026-12-24_bodyslide_rig_activacion/RESULTADOS.md)). Auditoría de otra sesión: **APTO CON LIMITACIONES** ([informe](2026-12-24_bodyslide_rig_activacion/AUDITORIA.md)), con la firma del propietario (2026-12-26) · [guía del operador](2026-12-24_bodyslide_rig_activacion/GUIA_DEL_OPERADOR.md)
- [BodySlide, salidas cuando queda trabado — 2026-12-27](2026-12-27_bodyslide_rig_salidas/RESULTADOS.md) — comando `restore-original`, botón de la ventana y rescate de una publicación cortada. C1–C4 **PASS**; C5 **FAIL** si se reabría antes de 10 minutos y **PASS** al repetirlo con #1315 y #1316. Queda un hallazgo menor
- [Synthesis en rig real Windows + MO2/USVFS — 2026-12-05](2026-12-05_synthesis_rig/final-report.md) — S-A C1'–C8, S-B C6b, S-C S4 y S-D S3a/S3b; C2' frío FAIL, C4 con inyección declarada; estado `DONE_WITH_LIMITATIONS` 🟡
- [Synthesis — evidencia de contención E3-R3 para levantamiento del HOLD — 2026-12-08](2026-12-08_synthesis_hold/final-report.md) — E0, E1 10/10, E2 3/3, E3, E4 2/2 (+2 nominales), E5, E6 y cierre PASS sobre exe candidato `44aeb434…` de C1 `4fd7d48e` (desvíos D-1..D-5 declarados); HOLD sigue `False` en `main` hasta APTO del auditor independiente; estado `DONE_WITH_LIMITATIONS` 🟡
- [NiceGUI 4.2.0 — smoke visual real en Windows 10 — 2026-12-17](2026-12-17_nicegui_4_2_0/RESULTADOS.md) — PASS con salvedades aceptadas (9 WARNING de backend aislado, 2 advertencias amarillas de Firefox en `nicegui.js`, cartel de cierre por timing); GUI real vía `python -m sky_claw` (no `.exe` empaquetado); 115 untracked del checkout principal no tocados
- [Frescura del DAG 5→9 y Etapa 9 en rig real — 2026-12-17](2026-12-17_dag_frescura_5_9/RESULTADOS.md) — **Parcial**: 3 defectos reproducibles (F-01/G5, F-02/G2, F-08/G9); F-03 queda sujeta a Grass Cache
- [Revalidación real de frescura del DAG 5→9 tras #1224 — 2026-12-19](2026-12-19_dag_frescura_5_9_revalidacion/RESULTADOS.md) — **Cerrado** (`PASS` sobre `290829ed`, incluido sub-PR `#1225`): F-01/G5, F-02/G2, F-08/G9 y D4 verificados; `F-03` sujeta a Grass Cache (PR-N) y backlog aparte (`F-04/G1`, `F-05`, `G3`, `G4`, `G6`)
- [Pandora bajo MO2 y USVFS en Windows · 2026-12-31](2026-12-31_pandora_smoke_rig/RESULTADOS.md) — M0–M5 con dos desenlaces de cierre de MO2. T-27 sigue parcial.
- [Pandora U-04 — smoke real P0–P6a en sandbox — 2026-12-17](2026-12-17_pandora_smoke_rig/RESULTADOS.md) — **Cerrado con salvedades**: H5/H6 en P4 + P6a; Pandora 5.0.0-beta, H1 adaptada y contrato #1215; P5/P6b no ejecutadas; hallazgo de cierre normal para triage
- [MO2, LOOT y WB315 con 92 y 89 mods — 2026-12-27](2026-12-27_wb315_mo2_loot.md) — cuatro construcciones con el parche inactivo.
- [QuickAutoClean con SSEEdit 4.1.5f — 2026-12-31](2026-12-31_quickautoclean.md) — cinco pasadas sobre cuatro masters en copias independientes. Queda revisión manual.
- [Nexus, LOOT y WB315 — 2026-12-29](2026-12-29_nexus_loot_wb315.md) — descargas verificadas, activación aprobada y entrada de Synthesis tras reabrir.
- [Asistente de WB315 en el Windows de GitHub — 2026-12-30](2026-12-30_asistente_wb315_windows.md) — recorrido completo dos veces con MO2 y LOOT oficiales, un juego de prueba y un Sky-Claw con tres huellas cambiadas para admitirlo.
- [G74 · WB315 en Windows con archivos reales de Skyrim — 2026-12-31](2026-12-31_wb315_asistente_local.md) — compilación local, asistente, MO2 original, LOOT, activación en copia y vigencia con salidas simuladas.
