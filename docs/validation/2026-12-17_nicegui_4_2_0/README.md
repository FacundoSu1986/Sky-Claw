# NiceGUI 4.2.0 — smoke visual real en Windows 10 (Etapa 1, #1214)

**Fecha:** 2026-12-17 · **Veredicto:** PASS con salvedades aceptadas por el operador.

Paquete sanitizado de la evidencia de Etapa 1. La evidencia cruda (logs, capturas PNG, bases de la corrida) queda en el rig, fuera del repo.

- [Resultados](RESULTADOS.md)
- [Entorno y hashes](entorno.json)
- [Evidencia y confirmaciones](evidencia.json)
- [Auditoría final](AUDITORIA.md)

**Alcance:** arranque, render, navegación, diálogo de cierre, toggle «Modo local», F12 y cierre limpio de la GUI real con `nicegui==4.2.0` / `meteorjson==3.13.0` (sin `orjson`). No valida build empaquetado ni otras versiones.

**Salvedades aceptadas:** 9 WARNING de backend en entorno aislado; 2 advertencias amarillas de Firefox en `nicegui.js`; el cartel transitorio de cierre no apareció en la corrida final (cierre limpio igualmente); el checkout principal no estaba en `origin/main` y tenía 115 untracked preexistentes que no se tocaron.

**Sanitización:** se sustituyeron rutas de usuario local y el nombre del perfil personal por placeholders; se conservan las raíces `G:` del rig y el texto literal `DOVAHKIIN` de la GUI. Sin PNG en el repo: se registran SHA-256 y confirmaciones.
