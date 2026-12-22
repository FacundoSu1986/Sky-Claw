# Revalidación real de frescura del DAG 5→9 tras #1224 — 2026-12-19

**Estado en el inventario:** **Cerrado** (con salvedad conocida **F-03** sujeta a Grass Cache y backlog separado). **Veredicto de la corrida:** `PASS` — los tres defectos hallados el `2026-12-17` (**F-01/G5**, **F-02/G2**, **F-08/G9**) y el control de paridad **D4** pasaron en Windows + MO2 sobre `290829ed` (`#1224`, incluido el sub-PR `#1225`).

- [Resultados de la corrida](RESULTADOS.md)
- [Resultados estructurados](resultados_etapa2.json)
- [Entorno aislado de ejecución](entorno.txt)
- Integridad de archivos de configuración y testigos: [hashes previos](hashes_before.json) · [hashes posteriores](hashes_after.json)

**Resumen de verificación:**
- **F-01/G5 (`overall_pass: true`):** `SKYRIM_PATH` vacío o inexistente (tanto en `NGIO_Descartable` como en `<perfil-real>`) deja etapa 6 en `STALE` con `RAIZ_FALTANTE_ETAPA6` y mensaje accionable.
- **F-02/G2 (`overall_pass: true`):** cada corte remoto de etapa 9 en `lod_tools.py` emite un único `WARNING` con `pipeline_stage=9` y `tx_id=None` (incluido el caso sin servicio gestor de `#1225`, con control negativo `lods_status` sin `WARNING`).
- **F-08/G9 (`overall_pass: true`):** `interaction_mode` inválido (`'unattended'`, `''`, `1`, `'ASISTIDO'`, `None`) falla cerrado antes de crear el trabajo o consultar al aprobador (`llamadas_aprobador=0`, `trabajo_creado=false`, 1 `WARNING`).
- **D4 y paridad (`overall_pass: true`):** misma foto de perfil (`loadorder.txt`, `modlist.txt`, `plugins.txt`) y paridad exacta de `estados_etapas_previas` entre flujo asistido y remoto; `execute_calls` vacío (`execute_calls_empty: true`).
- **Integridad:** `4/4` archivos de configuración/testigos idénticos por SHA-256 antes y después.

**Salvedades vigentes (no bloquean el cierre):**
- **F-03:** etapa 8 sólo prueba visibilidad (`COMMITTED_FRESH` en `NGIO_Descartable`); su frescura queda sujeta al cierre de Grass Cache (PR-N).
- **Backlog aparte:** `F-04/G1`, `F-05`, `G3`, `G4`, `G6`. La ejecución bajo MO2/USVFS pertenece a `T-27`.

**Sanitización:** usuario local (`C:\Users\<usuario>`), nombre de perfil personal (`<perfil-real>` / `perfil_real`) y hostname (`<host>`) reemplazados por placeholders. Sin scripts `.py`, binarios ni backups en este paquete.
