# Guías de usuario

> **Audiencia:** usuarios de Sky-Claw y operadores de una instalación local.
>
> **Estado:** Parcial; el flujo base está implementado y las ejecuciones reales
> dependen de la instalación local de Skyrim, MO2 y sus herramientas.
>
> **Fuentes canónicas:** `sky_claw/__main__.py`,
> `sky_claw/app/gui/` y `sky_claw/local/AGENTS.md`.
>
> **Última verificación:** 2026-08-09 sobre `origin/main` `272d4953`.

## Ruta recomendada

1. [Instalación](installation.md).
2. [Configuración](configuration.md).
3. [Interfaz gráfica](gui.md) o [CLI](cli.md).
4. [Community Shaders](community_shaders.md), capacidad opt-in de preparación del
   entorno que no hace falta para el flujo base.
5. [BodySlide](bodyslide.md), para armar cuerpos y ropa. También es opcional.
6. [Flujo seguro](safe_workflows.md) antes de ejecutar un ritual.
7. [Diagnóstico](troubleshooting.md) si el preflight o una operación falla.

Para crear un Bashed Patch sin abrir Wrye Bash, en una copia independiente, seguí la
[guía del parche automático](wb315.md). Para desarrollo está el
[recorrido por consola](wb315_consola.md).

Para inspeccionar registros o crear parches con SSEEdit, consultá [xEdit Bridge 1.6](xedit_bridge.md).

El modo [Telegram](telegram.md) es opcional. La documentación de usuario no
reemplaza el [SOP técnico del pipeline](../pipeline/skyrim_sop.md), que define
el orden canónico de herramientas.

## Límites

- Sky-Claw es un plano de control, no un agente autónomo irrestricto. La
  aprobación humana depende de la operación y de la ruta concreta; consultar
  el [flujo seguro](safe_workflows.md) antes de ejecutar una mutación.
- Una ejecución desde fuente o un test con subprocess mockeado no demuestra
  visibilidad USVFS.
- El primer uso de herramientas externas debe hacerse sobre un perfil
  descartable y con evidencia recuperable.
