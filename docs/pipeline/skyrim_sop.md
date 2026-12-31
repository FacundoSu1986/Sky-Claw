# Skyrim Modding Pipeline — Manual de Operaciones (SOP)

> **Audiencia:** Usuarios avanzados, modders y desarrolladores que necesitan comprender la lógica de dominio y el orden de operaciones del pipeline de modding que Sky-Claw orquesta.
> **Nota Técnica:** Este documento extrae el conocimiento de dominio del [AGENTS.md operativo](../../sky_claw/local/AGENTS.md). Para reglas de edición de código y directivas de agentes IA, consultar ese archivo directamente.
> **Estado:** SOP humano; `sky_claw/local/AGENTS.md` conserva el orden canónico.
> **Fuente canónica:** `sky_claw/local/AGENTS.md`.
> **Última verificación:** 2026-07-25 sobre `origin/main` `c6ab35e`.

---

## 1. Arquitectura del Pipeline

El proceso de modding no es una colección de scripts aislados; es un **Grafo Dirigido Acíclico (DAG)** estricto. Cada etapa consume el estado estabilizado por la etapa anterior. Saltar, reordenar o re-ejecutar una etapa intermedia invalida todos los artefactos subsiguientes, resultando en corrupción de guardadas, texturas faltantes o crashes silenciosos.

### 1.1 Orden Cronológico de Ejecución

| Etapa | Herramienta | Propósito Principal | Artefactos de Salida |
| :--- | :--- | :--- | :--- |
| **1** | **xEdit (QuickAutoClean)** | Sanitizar archivos maestros (Update.esm, DLCs). Eliminar ITMs y reparar UDRs. | Plugins maestros limpios. |
| **2** | **Cathedral Assets Optimizer** | Optimización de assets por mod individual. Compresión de texturas, generación de mipmaps, empaquetado `.bsa`. | Texturas comprimidas, `.bsa` generados. |
| **3** | **BodySlide + Outfit Studio** | Construcción de bases morfológicas y conformado de armaduras al preset corporal. | Meshes 3D (`.nif`), armaduras adaptadas. |
| **4** | **Pandora Behaviour Engine** | Compilación de comportamientos de IA, animaciones y esqueletos al formato del motor gráfico. | Grafos de comportamiento inyectados. |
| **5** | **LOOT** | **Estabilización del Load Order.** Verificación de dependencias maestras y reporte de conflictos. | `loadorder.txt` y `plugins.txt` actualizados. |
| **6** | **Wrye Bash** | Consolidación de Listas de Niveles (Leveled Lists) en un parche unificado. | `Bashed Patch, 0.esp`. La [copia portable](../user/wb315.md) requiere verificar y autorizar la activación por separado antes de comprobar la entrada de la etapa 7. |
| **7** | **Synthesis** | Generación de parches dinámicos y mutadores algorithmicos (clima, IA, luces). | `Synthesis.esp`. |
| **8** | **No Grass In Objects** | Precacheo de métricas espaciales para prevenir que el pasto atraviese caminos y ruinas. | Caché de pasto (`\Grass\`). |
| **9** | **TexGen ➔ DynDOLOD 3** | Generación paramétrica de LODs (Level of Detail) dinámicos para el horizonte geográfico. | Paquetes de LOD, plugins `.esp`/`.esm` espaciales. |

> **CAO no es una barrera global:** la numeración lo ubica en la secuencia de
> dominio, pero cada mod se procesa de forma independiente. CAO no requiere
> completar xEdit y no bloquea globalmente las demás etapas.

### 1.2 Matriz de Dependencias Críticas

- **LOOT (Etapa 5) es el prerrequisito universal:** Ningún generador de parches (Wrye Bash, Synthesis) ni generador de LODs (DynDOLOD) puede ejecutarse antes de que LOOT haya estabilizado el orden. Un parche construido sobre un orden inestable es basura.
- **TexGen/DynDOLOD (Etapa 9) es el nodo sumidero:** Debe ejecutarse **ABSOLUTAMENTE AL FINAL**. Requiere que Wrye Bash, Synthesis y No Grass In Objects hayan completado sus tareas. Si DynDOLOD corre antes, los LODs generados ignorarán los parches dinámicos, causando "pop-in" y referencias faltantes.
- **No Grass In Objects (Etapa 8) precede a DynDOLOD:** Revertir este orden causa que el pasto se renderice incorrectamente sobre geometría de LOD.

### 1.3 Contrato de sandbox y promoción

`ProfileSandbox` clona dos áreas: el perfil completo
`<MO2>/profiles/<nombre>` y el overwrite compartido `<MO2>/overwrite`. También
crea baselines byte-fieles para calcular qué cambió el ritual y detectar drift
del estado real durante la aprobación.

La promoción:

1. falla cerrada si el perfil/overwrite reales cambiaron o apareció un symlink;
2. recalcula el diff dentro de la misma operación síncrona derivada a thread;
3. respalda los targets afectados antes de aplicar cambios;
4. revierte en orden inverso ante un fallo intermedio;
5. preserva el backup y el clon si también falla el rollback, para recuperación manual.

`SandboxPromotionFlow` presenta el diff mediante HITL. Sólo
`Decision.APPROVED` promueve; fallo del ritual, diff vacío, denegación o timeout
descartan el clon. Esta protección está cableada actualmente para el ritual de
Synthesis, no debe extrapolarse a todos los runners sin verificar sus callers.

Fuentes: `local/mo2/profile_sandbox.py`,
`orchestrator/sandbox_promotion.py`, ADR 0005 y ADR 0007.

---

## 2. Protocolo de Resolución de Conflictos

El motor de Skyrim no resuelve todas las colisiones por simple sobreescritura en disco. Existen tres capas conceptuales de resolución que Sky-Claw respeta.

### Capa 1: La Regla del Uno (Bases de Datos de Plugins)
Si dos mods (`.esp` / `.esm` / `.esl`) alteran el mismo registro (ej. la salud de un NPC), el mod que carga **físicamente al final** en el load order anula permanentemente los cambios del anterior. No hay fusión aditiva en esta capa sin un parcheador externo.

### Capa 2: Gestión Sistemática de Registros (Parches)
Para escapar de la "Regla del Uno", se utilizan dos herramientas que **no deben superponerse**:

| Clase de Conflicto | Herramienta | Comportamiento |
| :--- | :--- | :--- |
| **Leveled Lists** (Inventarios inyectados en NPCs/Contenedores) | **Wrye Bash** | Fusión aditiva. El motor **SUMA** las entradas en lugar de sobrescribirlas. |
| **Sobreescrituras Masivas** (IA, condiciones lógicas, clima) | **Synthesis** | Mutadores paramétricos en tiempo real unifican todas las anulaciones en un solo plugin. |

> **Regla de Oro:** Nunca delegar Leveled Lists a Synthesis si Wrye Bash ya las fusionó. Nunca delegar lógica de IA/Clima a Wrye Bash. La separación es canónica.
> **Advertencia de Wrye Bash:** Jamás utilizar Wrye Bash para fusionar efectos mágicos, parámetros acústicos o costes de hechizos. Hacerlo multiplicará los costos de maná en overhauls de magia. **Solo Leveled Lists.**

### Capa 3: Gestión de Assets Físicos (Archivos Sueltos y BSAs)
Los conflictos gráficos (ej. dos texturas para el mismo ladrillo) se resuelven **en runtime** manipulando la jerarquía de prioridad en el panel izquierdo del Mod Organizer 2 (VFS).
- En el archivo en disco de MO2 (``modlist.txt``), las líneas se escriben en orden de prioridad **descendente** (la primera línea habilitada es la de mayor prioridad **entre mods regulares**). La primitiva interna ``read_enabled_mods()`` de Sky-Claw normaliza esta lectura a orden de prioridad **creciente** (donde el último elemento es el de mayor prioridad regular / "último gana"). El overlay conserva el orden ``overwrite`` > mod regular de mayor prioridad > mods regulares restantes > ``Data`` físico.
- No existe fusión a nivel de registros para assets.
- **Recomendación:** Usar Cathedral Assets Optimizer (CAO) para comprimir archivos sueltos en `.bsa`. Esto previene lecturas de disco innecesarias. Cargas con archivos sueltos sin comprimir son un defecto de rendimiento.

> **Promoción de perfil vs. prioridad en runtime (caja negra de vuelo):** La prioridad del panel izquierdo afecta **qué assets se cargan en runtime**, pero no modifica el perfil real de MO2. Los archivos que determinan el perfil real (`plugins.txt`, `modlist.txt`, `overwrite`) solo se tocan al **promover un diff aprobado** tras el preview HITL. `overwrite` no es un path filesystem `<MO2>/overwrite`; en el broker USVFS debe proporcionarse como el **nombre validado del mod** de overwrite, nunca como ruta absoluta. No mutar el perfil real directamente.

---

## 3. Restricciones y Anomalías por Herramienta

Documentación de los modos de fallo conocidos y reglas operativas específicas.

### 3.1 xEdit / QuickAutoClean (QAC)
- **Regla:** Limpiar EXACTAMENTE UN archivo por ejecución. La limpieza por lotes causa contaminación cruzada de NavMesh.
- **Anomalía Crítica (Dawnguard.esm):** Requiere **DOS** pasadas automáticas de QAC, seguidas de limpieza manual de tres celdas específicas (`CELL 00016BCF`, `CELL 0001FA4C`, `CELL 0006C3B6`). Una sola pasada se considera un defecto.

### 3.2 LOOT
- **Error "Something went wrong!":** El archivo `plugins.txt` está marcado como Solo Lectura. Quitar el atributo y reintentar.
- **Error "Cero mods detectados":** La ruta VFS del juego está construida sobre symlinks. LOOT no puede resolver mods a través de un VFS con symlinks. Reconfigurar el VFS para usar rutas directas.
- **Plugins habilitados que desaparecen tras ordenar (`active_plugins_changed`):** LOOT no vio esos plugins (el VFS no proyectó su mod o el mod no está instalado) y los descartó al reescribir `plugins.txt`. Sky-Claw no acepta ese resultado: restaura el snapshot. **Solución:** habilitar/reinstalar el mod en MO2 y volver a ordenar. Un sort de LOOT sólo reordena; nunca activa ni desactiva plugins. Detalle canónico en `sky_claw/local/AGENTS.md` §2.5.

### 3.3 Wrye Bash
- **Error "FILE NOT FOUND":** Un archivo maestro fue movido o eliminado entre ejecuciones. **Solución:** Re-ejecutar LOOT para refrescar la lista de maestros, luego reconstruir el parche.
- **Si Wrye Bash rechaza un plugin con cabecera 1.71**, anotá el nombre del plugin, su cabecera y la versión de Wrye Bash. Revisá el registro antes de reconstruir. El [lector de Skyrim SE de Wrye Bash](https://github.com/wrye-bash/wrye-bash/blob/dev/Mopy/bash/game/skyrimse/__init__.py) contempla la cabecera 1.71. Skyrim SE incorpora el rango ampliado de ESL desde 1.6.1130. [BEES](https://github.com/Nukem9/skyrimse-backported-esl-support/blob/master/README.md) adapta ese soporte a versiones anteriores compatibles del juego y no modifica el lector de Wrye Bash.

### 3.4 Synthesis
- **Entorno:** Debe instalarse en un directorio virgen fuera de MO2 y del juego (ej. `C:\Tools\Synthesis`). Requiere el **.NET SDK** (x64), no solo el Runtime.
- **Error "DotNet SDK Not Detected":** Colisión con vestigios x86 (32-bit) de dotnet. Desinstalar el runtime x86 con la herramienta oficial e instalar el SDK x64.
- **Fallo "Max Masters Exceeded":** Skyrim rechaza cualquier `.esp` con más de 254 maestros. En cargas con ~1000+ mods, es **OBLIGATORIO** habilitar la directiva `Split Files if Max Masters Exceeded` (Auto-Split) en Synthesis.

### 3.5 DynDOLOD 3
- **Error "Resources SE version information not found":** Jerarquía de DLL incorrecta. La carpeta de DynDOLOD DLL NG debe ubicarse **DEBAJO** del directorio oficial Resources SE en la jerarquía de prioridad.
- **Crash por desbordamiento de punteros:** Configurar `Temporary=1` en `DynDOLOD_SSE.ini` para liberar límites de referencias en el límite del motor.

### 3.6 No Grass In Objects (Precache)
- **Fallo "Zero-bounds":** Carpetas de salida vacías. Un mod de terceros contiene registros con límites nulos `(0,0,0)`. Purgar la dependencia de mesh rota vía Creation Kit antes de reintentar.
- **Tolerancia Térmica:** Limitar temporalmente la resolución a 800x400 y desactivar ENB/Shaders durante el precacheo para tolerar los escaneos reiterados de celdas sin colgar la GPU.
- **Muerte dura del proceso y `PrecacheGrass.txt` huérfano:** Un hard-kill (p. ej. `kill -9` o cierre forzoso) durante el precache puede dejar el flag `PrecacheGrass.txt` junto a `SkyrimSE.exe`. Si el juego se lanza con ese flag presente, entrará de nuevo en modo precache y puede entrar en un crash-loop. **Regla idempotente de arranque:** antes de iniciar o reintentar un ritual de grass, Sky-Claw barre el flag `PrecacheGrass.txt` si no hay un ritual de grass activo (lock).

---

## 4. Tabla de Referência Rápida de Fallos Críticos

| Síntoma | Causa Raíz | Solución Obligatoria |
| :--- | :--- | :--- |
| Pasto atraviesa caminos tras DynDOLOD | Precache de pasto corrió DESPUÉS de DynDOLOD | Re-ejecutar pipeline: Precache PRIMERO, DynDOLOD ÚLTIMO |
| Costs de maná multiplicados | Wrye Bash fusionó efectos mágicos | Reconstruir parche con Leveled Lists ONLY |
| Crash de Skyrim por >254 maestros | Synthesis excedió el límite | Habilitar Auto-Split en Synthesis |
| LOOT no detecta mods | VFS usa symlinks | Reconfigurar VFS sin symlinks |
| Synthesis no detecta .NET SDK | Conflicto con dotnet x86 | Desinstalar x86, instalar SDK x64 |
| Wrye Bash rechaza un plugin con cabecera 1.71 | La cabecera por sí sola no identifica la causa | Revisar la versión de Wrye Bash y el registro del plugin antes de reconstruir (§3.3) |
