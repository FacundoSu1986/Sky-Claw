# Política de Seguridad / Security Policy

> **Audiencia:** usuarios, investigadores de seguridad y maintainers.
> **Fuente canónica:** controles del runtime, workflows y releases publicadas.
>
> **English summary:** please report vulnerabilities privately via **GitHub → Security →
> Advisories → "Report a vulnerability"**. Do not disclose exploit details in public
> issues. The latest public release observed is `v0.3.0`; only the latest published
> release receives security fixes. GitHub publishes executables, SPDX SBOMs and Cosign
> bundles for `v0.3.0`, but their existence does not independently verify
> cryptographic validity, Authenticode status or cold-boot behavior.
>
> **Estado:** controles de runtime cubiertos por la verificación integral previa;
> `v0.2.4` se verificó como release pública con `SkyClawApp.exe`, SBOM SPDX y
> `SkyClawApp.exe.bundle.json`. La validez criptográfica del bundle, la firma
> Authenticode y el cold boot del ejecutable permanecen fuera de esta verificación.
> **Última verificación integral:** 2026-07-25 sobre `origin/main` `c6ab35e`.
> **Sincronización release/security:** 2026-08-16 sobre `main` `f6d502c`;
> limitada al estado público de `v0.2.4` y a las garantías explícitamente no verificadas.

## Versiones soportadas

Solo la última release publicada recibe correcciones de seguridad.

| Versión | Soportada |
| ------- | --------- |
| `v0.3.0` | ✅ |
| `0.2.x` (incluida `v0.2.4`) | ❌ |
| < 0.2 | ❌ |

## Cómo reportar una vulnerabilidad

- Usá el reporte privado de GitHub: **Security → Advisories → "Report a vulnerability"**.
  (Si la opción no aparece, el mantenedor debe habilitarla en *Settings → Code security →
  Private vulnerability reporting*.)
- **No publiques detalles de explotación en issues públicos.**
- Incluí: versión afectada, pasos para reproducir e impacto estimado.

**Expectativas:** acuse de recibo en ~72 h y evaluación best-effort (proyecto de un solo
mantenedor). Si el reporte se confirma, el fix sale en la siguiente release, con crédito
al reporter salvo que pida lo contrario.

## Alcance

Sky-Claw es una aplicación local de escritorio que orquesta herramientas de modding
(MO2, SSEEdit, LOOT, DynDOLOD…).

**En alcance** — todo lo que comprometa la máquina del usuario o sus secretos:

- Escapes del sandbox de rutas (`PathValidator`).
- Inyección de comandos hacia los ejecutables orquestados.
- Fuga de API keys o de otros secretos gestionados por la app.
- Prompt injection que derive en acciones destructivas del agente LLM.

**Fuera de alcance** — vulnerabilidades propias de los ejecutables de terceros que
Sky-Claw invoca (SSEEdit, LOOT, DynDOLOD, MO2, etc.): reportalas a sus proyectos.

## Medidas existentes

- CI con **Bandit** (SAST) y **pip-audit --strict** sobre `requirements.lock` con hashes
  enforced; `npm audit` para el gateway de Telegram.
- El workflow de release (`.github/workflows/release.yml`, reactivado en
  `PR-LIC-07`) ejecuta `scripts/build_controlado.py` para los perfiles `base` y
  `native-parallax`, exige gate técnico y legal en verde, empaqueta y verifica
  el zip de fuentes copyleft, firma ejecutables y zips con Cosign keyless
  (OIDC), y publica solo ante tags `v*` (`workflow_dispatch` corre como dry-run
  sin publicar). La release pública `v0.3.0` (2026-12-15) contiene los ejecutables
  `SkyClawApp.exe` y `SkyClawApp-native-parallax.exe`, un SBOM SPDX y un zip de fuentes
  de cumplimiento por perfil, y un bundle Cosign por artefacto; no se verificaron
  como parte de este documento. La release histórica pública `v0.2.4` contiene
  `SkyClawApp.exe`, `sky-claw-v0.2.4-sbom.spdx.json` y
  `SkyClawApp.exe.bundle.json`. La presencia de esos artefactos no equivale a una
  verificación criptográfica independiente, firma Authenticode ni cold boot; no deben
  anunciarse como garantías hasta validarlos específicamente.
- Secretos vía el backend de keyring del sistema; directorios de estado con
  DACLs restrictivas (`.sky_claw/`) donde el control está cableado.
- Sandboxing de rutas con `PathValidator`
  (`sky_claw/app/security/path_validator.py`) relativo a `SystemPaths`.
- Aprobación humana de las corridas del agente LLM: cuando el agente pide LOOT, Pandora,
  BodySlide, el build headless de Bashed Patch o la etapa 9 de LODs en modo asistido, Sky-Claw le pregunta al operador por su
  canal (`HITLGuard`, categoría `tool_execution`) antes de tomar el lock o de lanzar el
  trabajo. Sin canal, con un rechazo, sin respuesta a tiempo o con un error del canal, no
  corre (falla cerrado). La etapa 9 muta el perfil (snapshot, move-aside de los mods de
  salida, publicación), así que su pedido va antes de ocupar el lugar del trabajo y su
  detalle dice qué pasa con los mods de LOD anteriores si falla y si termina bien. En modo `desatendido` la
  etapa 9 **no** se pregunta en esa capa: la configuración exacta la pide el propio pipeline
  (categoría `dyndolod_desatendido`, nunca auto-aprobada) y no se le pregunta dos veces lo
  mismo al operador. «Modo local» solo vale en la PC: si el pedido sale del chat de la GUI
  con el toggle prendido, corre sin preguntar (salvo `toggle_mod` y `uninstall_mod`, que
  preguntan siempre); por Telegram, `/api/chat` o la CLI sigue preguntando. El toggle viaja
  en el frame de `/ws/ui` (autenticado, atado a `127.0.0.1`) y se arma solo para ese turno.
  Anclas: `tests/test_aprobacion_corridas_agente.py`, `tests/test_etapa9_pide_aprobacion.py`
  y `tests/test_modo_local_del_pedido.py`.
- Defensas del agente LLM: sanitización del mensaje, del historial y de los resultados de
  tools (`sanitize_for_prompt`). La detección de patrones de prompt injection (`TextInspector`)
  cubre el historial y los resultados de tools.
  `AgentGuardrail` está cableado en el `LLMRouter` de producción
  (`construir_guardrail_del_agente`): sobre el mensaje del usuario en vivo corre la detección
  de prompt injection (`TextInspector` más patrones propios) y de PII (SSN, tarjetas, API keys,
  contraseñas) antes de que llegue al modelo, y un mensaje bloqueado no se envía. La detección
  corre sobre el texto crudo y otra vez sobre el saneado, porque el saneo (NFKC, invisibles,
  delimitadores) puede reconstruir un patrón camuflado. El detector
  de rutas absolutas de la salida está **apagado** a propósito, porque las respuestas normales
  nombran rutas de MO2: la salida del modelo no tiene un filtro de contenido propio. Sí se
  recorta a `max_output_length` (16 384 caracteres) en las dos rutas de salida, la nativa y la
  de tool calling XML: la puerta de salida inspecciona el texto crudo completo y el recorte se
  aplica al texto visible, después de quitar el razonamiento. El historial guarda la salida original del
  modelo, porque esos bloques
  hacen falta en los turnos con tools y el tamaño del contexto ya lo acota el presupuesto de
  tokens. El seam
  `complete_simple` del advisor de parches no pasa por el guardrail (su prompt no es texto del
  usuario y su respuesta se valida contra un esquema). Ancla:
  `tests/test_agent_guardrail_cableado.py`.
  Estas defensas son por patrones y un texto nuevo puede esquivarlas: son una capa extra,
  **no** la garantía. La garantía es la restricción de capacidades: el modelo no toca disco ni
  red por su cuenta, solo pide tools de una lista cerrada, con parámetros validados por
  schema, red por `NetworkGateway` y las aprobaciones `HITLGuard` descritas arriba.

Los límites implementados y parciales se detallan en
[security_boundaries.md](docs/architecture/security_boundaries.md). El estado
de empaquetado y release vive en [DEPLOYMENT.md](DEPLOYMENT.md) y
[release.md](docs/operations/release.md).
