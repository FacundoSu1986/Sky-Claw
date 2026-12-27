# Auditoría de seguridad — matriz de capacidades del agente LLM

> **Estado:** auditoría ejecutada sobre el foco §1 del
> [brief de alcance](2026-12-25_alcance_auditoria_seguridad.md). Evidencia estática
> (lectura de código + censo por AST). **La auditoría no corrió tests**: su entorno no tenía
> las dependencias del proyecto (ver §5). Los tests y mutantes que cita SEC-01 son de la
> **remediación**, posterior y en otro entorno (PR #1290).
>
> **Base:** `main` `4050df8` (2026-12-25). Cada línea citada vale contra ese commit.
>
> **Alcance de esta corrida:** las 34 tools del `AsyncToolRegistry` (la superficie del
> agente LLM) y el cableado que decide si cada una pide autorización humana.
>
> **Remediación:** SEC-01 corregido el 2026-12-25 en esta misma rama
> (`sky_claw/app/agent/tools/lod_tools.py`, cableado en `__init__.py`, ancla
> `tests/test_etapa9_pide_aprobacion.py`, 26 casos). SEC-02, SEC-03 y SEC-04 siguen
> abiertos: no hay código que los cierre todavía.
> **Fuera:** §2 prompt injection adversarial, §4 rutas/archives, §5 secretos, §6
> suministro, §7 servicios locales (siguen abiertos en el brief).

---

## Veredicto en cuatro líneas

1. **El mecanismo de autorización es sólido donde está cableado**: falla cerrado sin
   `HITLGuard`, el `request_id` es de un solo uso, y las aprobaciones llevan los
   parámetros que el operador necesita para decidir.
2. **Había una tool de las 34 que mutaba el perfil sin autorización por corrida y saltaba
   la compuerta que su hermano sí usa**: `generate_lods` (SEC-01, **Alta**). **Remediada**
   el 2026-12-25: la compuerta vive ahora en el gestor del trabajo y pregunta en modo
   `asistido`, con el mismo `Aprobador` de LOOT/Pandora/BodySlide.
3. **El candado que congela los gates mira el subconjunto, no el registro**: sumar una
   tool mutante nueva no rompe ningún test (SEC-02, **Media**). Es un defecto de proceso
   con impacto real: es exactamente cómo nació SEC-01.
4. Cinco hipótesis del brief quedaron **refutadas con evidencia** (§3), incluida la más
   sospechosa a priori (`setup_tools`), que sí pregunta antes de instalar.

---

## 1. Matriz de capacidades (34 tools)

Leyenda de **Gate**: `HITL-h` = el handler pide aprobación · `HITL-w` = la aprobación se
inyecta desde el cableado del registro (closure) · `HITL-d` = el handler delega en el
dispatcher, que tiene `HitlGateMiddleware` · `—` = no pide.

| # | Tool | Efecto | Gate | Dónde está el gate / evidencia |
|---|---|---|---|---|
| 1 | `search_mod` | Lee (SQLite local) | — | `db_tools.py` |
| 2 | `install_mod` | **Muta** (registro SQLite local) | — | `db_tools.py:86-117` (sin HITL; solo registra en SQLite local, no toca MO2 ni red) |
| 3 | `download_mod` | **Muta** (descarga) | HITL-h | `nexus_tools.py:79-86` (gateway obligatorio), `:141` |
| 4 | `search_nexus` | Red (egress) | — | `nexus_tools.py` (solo lectura remota) |
| 5 | `check_load_order` | Lee | — | `system_tools.py` |
| 6 | `detect_conflicts` | Lee | — | `system_tools.py` |
| 7 | `run_loot_sort` | **Muta** (load order) | HITL-w | `__init__.py:709` → `_aprobador_de_loot()` |
| 8 | `run_xedit_script` | Lee (allowlist fija) | — | `xedit_readonly_tool.py:178`; TOCTOU declarado (ver R-04) |
| 9 | `auditar_plugin_nativo` | Lee (laboratorio) | — | `xedit_bridge_tools.py` |
| 10 | `admitir_plugin_nativo` | **Muta** (copia al lab) | HITL-h | `xedit_bridge_tools.py:136` (sin guard, corta) + `__init__.py:741` |
| 11 | `preview_mod_installer` | Lee (preview FOMOD) | — | `system_tools.py` |
| 12 | `install_mod_from_archive` | **Muta** (instala) | HITL-h | `system_tools.py:309`, frontera de ruta antes del HITL en `:313` |
| 13 | `resolve_fomod` | Lee (resolución) | — | `system_tools.py:463` |
| 14 | `analyze_esp_conflicts` | Lee (análisis xEdit) | — | `system_tools.py:523` |
| 15 | `run_pandora` | **Muta** (behavior graphs) | HITL-w | `__init__.py:808` |
| 16 | `run_bodyslide` | **Muta** (mallas) | HITL-w | `__init__.py:532` (detalle con grupo/preset/morphs) |
| 17 | `save_bodyslide_preset` | **Muta** (preset) | HITL-h | `bodyslide_tools.py:383` |
| 18 | `save_bodyslide_winner` | **Muta** (ganador) | HITL-h | `bodyslide_tools.py:404`+ |
| 19 | `bodyslide_status` | Lee | — | `bodyslide_tools.py` |
| 20 | `run_synthesis` | **Muta** (patchers) | **HITL-d** | `app_context.py:1214` → `supervisor.dispatch_tool(...)`: misma strategy, middleware, sandbox y HITL post-run que la GUI |
| 21 | `synthesis_status` | Lee | — | `synthesis_tools.py:450` |
| 22 | `fijar_preset_synthesis` | **Muta** (pins) | HITL-h | `synthesis_tools.py:541` (`MOTIVO_SIN_HITL`) + aprobación de egress en el trabajo |
| 23 | `generate_bashed_patch` | **Muta** solo en build headless | HITL-w | `__init__.py:950` (`aprobar_construccion`) |
| 24 | `generate_lods` | **Muta** (etapa 9 completa) | HITL-w *(sólo `asistido`)* | **SEC-01, remediado**: `lod_tools.py` `_rechazo_de_aprobacion` antes de `create_task`; el aprobador entra desde `__init__.py`; en `desatendido` pregunta el pipeline |
| 25 | `lods_status` | Lee | — | `lod_tools.py:553` |
| 26 | `uninstall_mod` | **Muta** (papelera) | HITL-w | `__init__.py:999`; pregunta **siempre** (`aprobacion_corridas.py:75`) |
| 27 | `restore_mod` | **Muta** (reactiva) | — | `system_tools.py:658`; declarado (SEC-03) |
| 28 | `toggle_mod` | **Muta** (on/off) | HITL-w | `__init__.py:1024`; pregunta **siempre** |
| 29 | `launch_game` | Ejecuta (SKSE/MO2) | — | `system_tools.py:763` |
| 30 | `close_game` | Mata procesos | — | `system_tools.py:776` (SEC-04) |
| 31 | `diagnosticar_crash` | Lee | — | `crash_tools.py:31` (sanea y recorta a 3800 chars) |
| 32 | `diagnosticar_parallax_perfil` | Lee | — | `parallax_tools.py` |
| 33 | `evaluar_parallax_elegibilidad` | Lee | — | `parallax_tools.py` |
| 34 | `setup_tools` | **Muta** (instala/ejecuta binarios) | HITL-h | `tools_installer.py`: 7 sitios de `request_approval`; `hitl` **obligatorio** en el constructor (`:1416-1424`) |

**Resultado del censo:** 34 tools · 17 mutan · 15 piden autorización por corrida (14 antes de SEC-01) ·
de las otras dos sin gate, `install_mod` solo registra en SQLite local y `restore_mod` es SEC-03;
**`generate_lods` era la única que mutaba el perfil MO2 en disco sin autorización y sin que ninguna
superficie alterna la cubriera**.

---

## 2. Hallazgos

### SEC-01 — `generate_lods` desde el agente muta el perfil sin autorización por corrida y salta la compuerta de su hermano

| Campo | Contenido |
|---|---|
| **Severidad** | **Alta** |
| **Estado** | `REMEDIADO` el 2026-12-25 (era `CONFIRMADO` estático) |
| **Superficie** | agente LLM: chat de la GUI, Telegram, `/api/chat`, CLI |
| **Recurso** | la corrida de etapa 9 (TexGen + DynDOLOD) y el perfil de MO2 que toca |

**Qué pasa.** La tool `generate_lods` del agente crea una tarea en segundo plano y llama
`servicio.execute(**parametros)` **directo** (`sky_claw/app/agent/tools/lod_tools.py:359`,
lanzada en `:314`). No pasa por el `OrchestrationToolDispatcher`, así que no atraviesa el
`HitlGateMiddleware` (`sky_claw/app/orchestrator/orchestration_composition.py:453`). El
estado del trabajo arranca en `"iniciado"` y no en `"esperando_aprobacion"`
(`lod_tools.py:310`): solo espera aprobación **si faltan etapas previas**, y esa pregunta
es por *seguir sin las etapas previas*, no por la corrida.

**El hermano que sí lo hace.** `run_synthesis`, que es la misma forma (trabajo en segundo
plano que muta el perfil), se cablea **por el dispatcher**:
`sky_claw/app_context.py:1214` → `supervisor.dispatch_tool("execute_synthesis_pipeline", …)`
con el comentario «la MISMA strategy, middleware, sandbox, HITL post-run y HOLD que la
GUI». Y la GUI de la etapa 9 sí pregunta: el test de paridad lo afirma en
`tests/test_dyndolod_preflight_del_backend.py:570-577`
(`[p["category"] for p in guard.pedidos] == ["tool_execution"]`).

El propio registro reconoce la paridad **parcial** en el comentario de alta de la tool:
«Delega en el mismo `DynDOLODPipelineService` que el dispatcher de la GUI: **mismo lock de
etapa 9**, coordinación y workspace» (`__init__.py:956-957`) — paridad de *serialización*,
no de *autorización*.

**Por qué importa.** El modelo puede llamar esta tool porque se lo pidió un texto que
leyó (una descripción de mod, un log de crash, un mensaje reenviado). Es literalmente el
escenario que `SECURITY.md` declara **en alcance**: «prompt injection que derive en
acciones destructivas del agente LLM». La corrida hace snapshot del perfil, aparta los
mods de LOD previos, escribe los mods de salida y los publica; y el operador se entera
cuando termina (`lods_status` / aviso).

**Agravante concreto.** `create_snapshot` es un parámetro que **elige el modelo**
(`sky_claw/app/agent/tools/schemas.py:400-402`: «Apartar los mods de LOD previos para poder
revertir si la corrida falla»). Con `false`, la reversibilidad que el esquema promete deja
de existir, y esa decisión también la toma el modelo.

**Matiz honesto.** En modo `desatendido` el servicio **sí** pide aprobación de la
configuración (`AprobadorDesatendidoHITL`, categoría `dyndolod_desatendido`, cableado en
`orchestration_composition.py:264-268` y consumido por el servicio, así que cubre las dos
superficies). El hueco es el modo **`asistido`**, que es el *default* del schema, más todo
lo que ocurre antes/después de esa aprobación si el modo es `desatendido` y el operador no
está.

**Mutante que lo ancla.** Test que arme el gestor de etapa 9 con un `HITLGuard` falso y
verifique que `iniciar(...)` **no** ejecuta el servicio sin una decisión `APPROVED`; debe
fallar hoy. Simétrico al de `tests/test_aprobacion_corridas_agente.py` para LOOT.

**Arreglo aplicado (opción 2 del brief, con una corrección de diseño).** Enrutar por
`supervisor.dispatch_tool` no era viable sin perder la forma de trabajo en segundo plano: el
round del router corta a los 120 s y la etapa 9 dura horas, que es justamente por lo que el
gestor existe. La compuerta se puso entonces donde está el recurso:

- `sky_claw/app/agent/tools/lod_tools.py` — `_rechazo_de_aprobacion()` en
  `GestorDeTrabajosDeLods.iniciar`, **después** del checklist y de la evidencia de etapas
  previas (no se le pide al operador aprobar algo que va a cortar igual) y **antes** de
  `create_task`. Sin aprobador, falla cerrado (`MOTIVO_SIN_APROBACION`).
- Sólo en modo `asistido`: en `desatendido` la configuración exacta la pide el pipeline
  (`dyndolod_desatendido`) y no se pregunta dos veces lo mismo. La condición vive en el
  gestor, no en el cableado, para que un segundo caller de `iniciar` no la saltee.
- `detalle_de_la_corrida()` arma el texto del pedido con los argumentos **ya validados** por
  el schema (preset, TexGen, snapshot) y dice qué pasa con los mods de LOD anteriores si la
  corrida falla y si termina bien.
- `sky_claw/app/agent/tools/__init__.py` pasa `aprobar=self._aprobador_de_corrida(
  "generate_lods", …)` con `PLAZO_APROBACION_EN_ROUND_S`, y `generate_lods` se sumó a
  `HERRAMIENTAS_CON_APROBACION_DE_CORRIDA` y a
  `HERRAMIENTAS_QUE_ESPERAN_APROBACION_EN_EL_ROUND` (el router le reserva los 60 s).
- Ancla nueva: `tests/test_etapa9_pide_aprobacion.py` (26 casos), incluido el que exige que
  el valor devuelto por la compuerta sea el que se retorna, y el que verifica que en
  `desatendido` esta capa **no** pregunta.

**Segunda vuelta, sobre la revisión del PR #1290.** Dos hallazgos del revisor, verificados
contra el código y corregidos en el mismo PR:

1. *La compuerta preguntaba antes del preflight.* El `_correr` del gestor sólo probaba el
   backend cuando faltaban etapas previas, así que una corrida asistida sin faltantes le pedía
   al operador autorizar algo que el backend podía no poder servir, y la ventana quedaba abierta
   hasta el plazo. Es la regla H-6/B-3 del repo (`sky_claw/local/mo2/AGENTS.md:104-112`, la misma
   que cumple `GenerateLodsStrategy.prepare_for_approval`). Ahora
   `_rechazo_antes_de_lanzar` prueba `servicio.verificar_backend_listo()` **antes** de preguntar:
   sin veredicto (o con la verificación rota) no se pregunta ni se lanza, y el corte devuelve el
   mismo payload `BACKEND_NOT_READY` que devolvía el trabajo al fallar. En `desatendido` no se
   repite: ese preflight es el del pipeline que pregunta.
2. *Un cierre a mitad de la espera dejaba lanzar.* `cerrar()` leía `_actual` (todavía `None`)
   mientras `iniciar` esperaba la aprobación; si el operador aprobaba después, la tarea se creaba
   igual, fuera de `_background_tasks` y sin que nadie la esperara ni la cancelara, mutando el
   perfil contra recursos que el apagado estaba desarmando. Ahora el gestor tiene una bandera
   `_cerrado` que `cerrar()` marca **antes** de leer el trabajo vivo y sin `await` en el medio; el
   lanzamiento la mira al entrar a la compuerta y otra vez al volver de la aprobación. Se pagó con
   un solo chequeo (no dos copias): entre ese último chequeo y `create_task` no hay `await`, así
   que la ventana no existe.

Correcciones menores del mismo review: el test de la corrida aprobada usa el MISMO preset en el
pedido y en la ejecución (antes «High» se aprobaba y «Medium» corría), y el CHANGELOG nombra la
excepción de «Modo local».

**Tercera vuelta, sobre la misma revisión.** El pedido decía «se puede revertir» con snapshot y
«no se apartan» sin él, y ninguna de las dos era cierta: tras un éxito el servicio descarta los
backups (`_commit_directory_rollbacks`), y sin snapshot el empaquetado igual aparta cada mod
mientras lo reemplaza. Lo que el snapshot cubre es una corrida que **falla**. El texto sale ahora
de un solo lugar (`efecto_sobre_los_mods_de_lod`, `sky_claw/local/tools/dyndolod_guia.py`) para el
pedido asistido y el desatendido.

Verificación de esta remediación, en el entorno de desarrollo del PR #1290 (no en el de la
auditoría): `tests/test_etapa9_pide_aprobacion.py`, `tests/test_aprobacion_corridas_agente.py` y
`tests/test_dyndolod_desatendido_remoto.py` en verde sobre la rama del PR; el CI de Windows es la
verificación canónica.

**Mutantes ejecutados durante la remediación, sobre el árbol corregido** (criterio del brief: un hallazgo no se cierra
porque el control exista, sino porque hay un test que falla cuando se lo saca del caller de
producción). Cada mutante se aplicó, se corrió el ancla y se revirtió:

| Mutante | Cómo se aplicó | Resultado |
|---|---|---|
| A. Compuerta eliminada del caller | se borró el bloque `rechazo = await self._rechazo_de_aprobacion(...)` de `GestorDeTrabajosDeLods.iniciar` | 10 de 16 fallan (fail-closed, DENIED/TIMEOUT, canal roto, snapshot, orden, contrato) |
| B. Compuerta después de `create_task` | se movió el mismo bloque debajo de `trabajo.tarea = asyncio.create_task(...)` | falla el ancla de orden (`test_la_compuerta_corre_antes_de_lanzar_el_trabajo`); los casos de comportamiento **no** lo ven, porque la tarea queda huérfana de `gestor.actual` y la corrida se pierde: el orden se ancla por estructura a propósito |
| C. Cableado sin aprobador | `aprobar=None` en la lambda de `generate_lods` (`tools/__init__.py`) | 10 fallan entre el ancla nueva y la parametrización de `test_aprobacion_corridas_agente.py` (`[generate_lods-*]`) |
| D. Preflight eliminado de la compuerta | se borró el bloque de `verificar_backend_listo` de `_rechazo_antes_de_lanzar` | 3 fallan (sin backend, preflight roto, y el que cuenta un solo preflight) |
| E. Cierre sin re-chequeo | se borró el `if self._cerrado` posterior a la aprobación | falla el caso del cierre a mitad de la espera |
| F. Bandera marcada tarde | `trabajo = self._actual` antes de `self._cerrado = True` en `cerrar` | falla el ancla de orden del cierre |

Sin cambio en el resto: la selección `-k "lod or dyndolod or aprobacion or hitl"` (3.4 k casos)
da el mismo conjunto de fallos antes y después de la corrección (22, todas de entorno: GUI sin
pantalla, rutas de Windows, oracle del runtime congelado).

---

### SEC-02 — El candado de autorizaciones congela el subconjunto, no el registro: una tool mutante nueva nace sin gate y sin test rojo

| Campo | Contenido |
|---|---|
| **Severidad** | **Media** (defecto de proceso con impacto real ya materializado en SEC-01) |
| **Estado** | `CONFIRMADO` (estático) |

**Qué pasa.** El ancla que enumera la familia de tools gateadas verifica una **inclusión**,
no una equivalencia:

```python
# tests/test_aprobacion_corridas_agente.py:325-327
def test_las_tools_con_aprobacion_estan_registradas() -> None:
    reg = _registry(pathlib.Path("."), None)
    assert set(reg.tools) >= HERRAMIENTAS_CON_APROBACION_DE_CORRIDA
```

`>=` significa: *toda tool gateada está en el registro*. Falta la dirección que importa:
*toda tool del registro que muta tiene una decisión de gate*. El censo más cercano es
**parcial**: 5 tools con argumentos reales en
`tests/test_candado_de_mods.py:222-233` (`PEDIDOS_DEL_AGENTE`, con
`CAMBIAN_MODS_SIN_PREGUNTAR = {"restore_mod", "setup_tools"}`).

Consecuencia medible: agregar una tool al registro con `self._tools["x"] = ToolDescriptor(...)`
y un `fn` que mute **no rompe ningún test**. Así es como `generate_lods` (SEC-01) convive
con seis tools gateadas sin que el CI lo note.

**Mutante que lo ancla.** Censo por AST del registro (parsear `self._tools["…"]`) cruzado
contra una tabla `MUTA | GATE | READ_ONLY` congelada por igualdad, del mismo estilo que
`test_xedit_summary_contract_invariant.py` o el guardrail de `SupervisorAgent` (#553): una
tool nueva obliga a declarar su clase, y una tool declarada `MUTA` sin gate falla.

---

### SEC-03 — `restore_mod` reactiva sin preguntar, mientras `toggle_mod` (mismo efecto neto sobre el perfil) pregunta siempre

| Campo | Contenido |
|---|---|
| **Severidad** | **Baja** (límite declarado, pero con un efecto que no está en la declaración) |
| **Estado** | `LÍMITE ACEPTADO` + matiz nuevo |

`restore_mod` no pide aprobación y está documentado así
(`system_tools.py:663-664`: «no borra ni pisa nada… y deja las cosas como el operador las
tenía»), y `tests/test_candado_de_mods.py:233` lo clasifica explícitamente.

El matiz que la auditoría sí marca: restaurar **vuelve a poner el mod habilitado, con su
prioridad, en todos los perfiles** — es decir, el efecto neto sobre lo que el operador armó
a mano es el mismo que `toggle_mod`, que pregunta **siempre**, incluso con «Modo local»
(`aprobacion_corridas.py:75`). La declaración cubre «no borra ni pisa»; no cubre «re-enable
un mod que el operador había sacado», que es la razón por la que `toggle_mod` es de las que
preguntan siempre.

**Recomendación:** que `restore_mod` pregunte cuando el estado guardado era *habilitado*
(si era *deshabilitado*, restaurarlo no cambia nada y puede seguir sin preguntar), o
declarar el caso explícitamente en `security_boundaries.md` §HITL. No es un bug de
implementación: es una decisión que hoy no está escrita donde se lee.

---

### SEC-04 — `close_game` mata MO2 y Skyrim sin gate; interacción con transacciones en curso no verificada

| Campo | Contenido |
|---|---|
| **Severidad** | **Baja** / a verificar |
| **Estado** | `ABIERTO` (hipótesis, sin evidencia de daño) |

`close_game` (`system_tools.py:776`) llama `mo2.close_game()` sin aprobación. Matar MO2 en
medio de una corrida es un estado que el repo trata como serio en otros lugares (el
`broker` puede dejar la instancia en cuarentena; los cierres a mitad de transición
duermen recuperación). Lo que **no** se verificó acá: si `close_game` consulta el estado de
los locks/journal antes de matar. Si no lo hace, un modelo inyectado puede convertir una
corrida aprobada en un cierre sucio. Requiere seguir `MO2Controller.close_game` y el
`stage9_coordination`/`vfs` — trabajo de §8 del brief, no de §1.

---

## 3. Hipótesis refutadas (evidencia positiva)

Estas cinco eran sospechosas razonables al abrir el árbol. Se refutan con evidencia, no con
prosa, y quedan registradas para que no se re-investiguen:

- **R-01 — `setup_tools` no pide aprobación.** *Falso.* El handler no recibe `hitl`, pero
  `ToolsInstaller` lo exige en el constructor (`tools_installer.py:1416-1424`, sin default
  → no se puede construir sin guard) y pide aprobación en 7 sitios: `loot` (`:1477`),
  `xedit` (`:1541`), `pandora` (`:1636`), `skse` (`:1872`), `bodyslide` (`:2484`),
  `github-mod` (`:2957`), `nexus-mod` (`:3092`). `ensure_ngio` y `ensure_community_shaders`
  no tienen gate propio **porque delegan** en `_ensure_github_mod` / `_ensure_nexus_mod`
  (`:2653`, `:2666`, `:2680`, `:2795`, `:2805`, `:2824`). Único residual, ya declarado: la
  *reactivación* de NGIO/Community Shaders si ya estaban (`test_candado_de_mods.py:233`).
- **R-02 — `run_synthesis` muta sin gate.** *Falso.* Va por
  `supervisor.dispatch_tool("execute_synthesis_pipeline", …)` (`app_context.py:1204-1219`),
  con la misma strategy, middleware, sandbox y HITL post-run que la GUI. El
  `MOTIVO_SIN_HITL` de `synthesis_tools.py:541` es una segunda barrera, no la única.
- **R-03 — `download_mod` / `install_mod_from_archive` degradan sin guard.**
  *Falso.* Los dos cortan sin `HITLGuard` (`nexus_tools.py:68`,
  `system_tools.py:309`) y `download_mod` corta además sin `NetworkGateway`
  (`nexus_tools.py:79-86`, con el comentario de que ni una sesión inyectada lo saltea).
  `install_mod` no entra acá: no recibe guard ni pregunta, porque solo registra en SQLite
  (`db_tools.py:86-117`, fila 2 de la matriz).
- **R-04 — `run_xedit_script` ejecuta scripts arbitrarios.** *Falso, y el límite conocido
  sigue siendo el único:* allowlist de nombres en schema **y** runtime
  (`xedit_readonly_tool.py:178`, `:181-183` bloquea si el runner no puede stagear). La
  ventana TOCTOU declarada en `security_boundaries.md` se confirma tal cual: `:31` invoca
  `ensure_scripts_staged` y **descarta su resultado** antes de `run_script` por nombre.
  Nada nuevo; sigue siendo pre-staging canónico, no provenance.
- **R-05 — «Modo local» es un flag global o libera cualquier tool.** *Falso.* Solo lo arma
  `/ws/ui` con `activo is True` y únicamente alrededor de ese turno
  (`app/web/app.py:359`, `security/modo_local_del_pedido.py`); `toggle_mod` y
  `uninstall_mod` están excluidas por `HERRAMIENTAS_QUE_PREGUNTAN_SIEMPRE`
  (`aprobacion_corridas.py:75`). **Residual real, para §3 del brief:** el flag lo manda el
  cliente en el frame, así que la confianza es el token; cualquier proceso local con acceso
  al token puede auto-liberar esas 5 corridas. El token se escribe atómico y con permisos
  cerrados antes de exponerse (`auth_token_manager.py:79-93`), así que el control existe —
  lo que no existe es un segundo factor. Declararlo, no arreglarlo.

---

## 4. Orden recomendado de trabajo

1. **SEC-01** (Alta): **remediado** en el PR #1290 (§2). Queda por verificar en un rig Windows
   con MO2 que el pedido llega por cada canal y que la corrida aprobada arranca.
2. **SEC-02** (Media): censo AST registro↔gate. Barato, y es el que evita que SEC-01 se
   repita con otra tool.
3. **SEC-03 / SEC-04** (Baja): decidir y **escribir** la decisión donde se lee
   (`security_boundaries.md` §HITL); el código de `restore_mod` no necesita cambiar si la
   decisión es «así está bien».
4. Después, §2 del brief (inyección adversarial) con el corpus que este informe dejó
   armado: ya sabemos **qué** alcanza el modelo cuando esquiva el saneo.

---

## 5. Límites de esta corrida

- **La auditoría no ejecutó la suite** (`pytest` y las dependencias no están en el entorno de
  auditoría; el proyecto apunta a Windows con MO2). Toda la severidad es estática. Lo único con
  evidencia ejecutable es SEC-01, por los tests y mutantes de su remediación (§2).
- La clasificación de la matriz sale de leer cada `fn=` y su wiring; los gates que viven en
  closures (`_aprobador_de_corrida`) **no se ven** escaneando el handler. Eso es parte del
  hallazgo SEC-02: un revisor que lea solo `system_tools.py` va a creer que `run_loot_sort`
  no pregunta.
- No se auditó el camino GUI↔agente para `install_mod` (Nexus) ni el detalle de
  `/api/chat` vs `/ws/ui` en cuanto a identidad de sesión: fuera del foco §1.

---

## Anexo — comandos usados (reproducibles)

```bash
# 1. Registro real de tools con su handler (34)
python - <<'EOF'
import re, pathlib
src = pathlib.Path("sky_claw/app/agent/tools/__init__.py").read_text()
for m in re.finditer(r'self\._tools\["([a-z_0-9]+)"\]\s*=\s*ToolDescriptor\((.*?)\n        \)\n', src, re.S):
    print(m.group(1), "->", re.search(r"fn=(?:lambda[^:]*:\s*)?(?:self\.)?([A-Za-z_]\w*)", m.group(2)).group(1))
EOF

# 2. Gates que viven en el wiring, no en el handler
grep -n "hitl=\|crear_aprobador_de\|_aprobador_de_corrida\|gateway=self._resolve_gateway" \
  sky_claw/app/agent/tools/__init__.py

# 3. Gates dentro de los handlers
grep -rn "request_approval" sky_claw/app/agent/tools sky_claw/local/tools_installer.py

# 4. ¿La etapa 9 remota pasa por el dispatcher?
grep -n "servicio.execute\|create_task" sky_claw/app/agent/tools/lod_tools.py
grep -n "dispatch_tool" sky_claw/app_context.py

# 5. El candado: ¿inclusión o equivalencia?
sed -n '325,327p' tests/test_aprobacion_corridas_agente.py
```
