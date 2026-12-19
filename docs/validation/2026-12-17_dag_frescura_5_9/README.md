# Frescura del DAG 5→9 y Etapa 9 en rig real — 2026-12-17 (Etapa 2)

**Estado en el inventario:** **Parcial** (no cerrado). **Veredicto de la corrida:** FAIL / NO-GO de cierre: 3 defectos reproducibles bloquean F-01/G5, F-02/G2 y F-08/G9; F-03 queda sujeta a Grass Cache.

- [Resultados de la corrida](RESULTADOS.md)
- [Resultados estructurados](resultados.json)
- [Verdad de terreno MO2](recon_mo2.md) · [Auditoría de código](recon_code.md)
- [Registros de etapa/tx](stage_records.json)
- [Evidencia de frescura de etapa 8](08_mtimes_grass.txt)
- Sondas: [checklist bloqueado](probe_checklist_block_output.json), [configuración real](probe_config_resolution.json), [readiness](probe_readiness_output.json), [logs](probe_logs_output.json), [servicio](probe_service_output.json)
- Soporte de tests: [D4](pytest_d4_support.log), [etapa 9](pytest_stage9_support.log)

**Defectos bloqueantes:** F-01/G5 (`SKYRIM_PATH` inexistente dentro del sandbox → etapa 6 `MISSING` sin `RAIZ_FALTANTE_ETAPA6`/mensaje); F-02/G2 (`lod_tools.py` sin `pipeline_stage=9`/`tx_id` en denegado/sin canal/checklist); F-08/G9 (`interaction_mode` inválido asimétrico en `lod_tools.py`). **F-03** (etapa 8 sólo prueba visibilidad) queda sujeta al cierre de Grass Cache (PR-N).

**Alcance:** perfil real inyectado + rig `NGIO_Descartable`; escenarios 1–5 de la corrida de Etapa 2 (perfil/frescura, paridad GUI/agente, `SKYRIM_PATH`, D4 e integridad). No se tocó el rig real. Evidencia cruda (incluidos harness y logs de pytest) queda en el rig, fuera del repo.

**Sanitización:** rutas de usuario local y nombre del perfil personal sustituidos por placeholders; se conservan raíces `G:` del rig. Sin scripts `.py`, binarios, backups ni `.hkx` en el paquete.
