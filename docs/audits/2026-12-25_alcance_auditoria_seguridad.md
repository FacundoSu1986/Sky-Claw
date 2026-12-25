# Alcance propuesto para una auditoría de seguridad — dónde tiene que mirar el agente

> **Estado:** brief de alcance, **no** una auditoría ejecutada. No declara hallazgos:
> propone hipótesis falsables y los lugares del árbol donde se refutan o se confirman.
>
> **Audiencia:** el agente/humano que va a ejecutar la auditoría y quien la va a leer.
>
> **Fuentes canónicas que este brief NO reemplaza:** `SECURITY.md`,
> [`../architecture/security_boundaries.md`](../architecture/security_boundaries.md),
> [`../pending_ooda_status.md`](../pending_ooda_status.md) y el código.
>
> **Base:** `main` `4050df8` (2026-12-25). Toda línea citada vale contra ese commit.
>
> **§1 ejecutado:** 2026-12-25 →
> [`2026-12-25_auditoria_capacidades_agente_llm.md`](2026-12-25_auditoria_capacidades_agente_llm.md).
> Resultado: `generate_lods` era la única de las 34 tools que mutaba sin autorización por
> corrida (Alta) — **remediada el mismo día**, con ancla `tests/test_etapa9_pide_aprobacion.py` —;
> el candado de gates no cubre el registro (Media) y sigue abierto. §2, §4, §5, §6 y §7
> siguen abiertos.

---

## 0. Las tres reglas que ordenan todo lo demás

La auditoría tiene que respetar la doctrina que el propio repo ya escribió, o va a
producir un informe que no se puede accionar:

1. **Un control definido pero no inyectado no protege ese camino.** La pregunta no es
   «¿existe `NetworkGateway`?» sino «¿este caller productivo lo recibe?». Ya está
   escrito en `security_boundaries.md` §Garantías parciales.
2. **Dos superficies, un recurso.** Casi toda operación mutante se alcanza desde la GUI
   (rituales, `SupervisorAgent`, `tool_dispatcher`) **y** desde el agente LLM
   (`AsyncToolRegistry` → `LLMRouter`). Un control que cubre una y no la otra es el
   defecto dominante del repo (ver `.claude/agents/auditor-de-hermanos.md`).
3. **Evidencia fechada con `archivo:línea` y comando reproducible.** Una fila sin
   comando que la respalde no cuenta; escribir «esto no aplica» no es verificarlo.

Y una regla de alcance, tomada de `SECURITY.md`: es hallazgo lo que comprometa **la
máquina del usuario o sus secretos** (escape de rutas, inyección hacia ejecutables
orquestados, fuga de secretos, prompt injection que derive en acción destructiva). Las
vulnerabilidades propias de SSEEdit, LOOT, DynDOLOD o MO2 no son de este repo.

---

## 1. Foco prioritario: la autorización del agente LLM (la garantía real)

`SECURITY.md` lo dice explícitamente: los filtros por patrones son una capa extra, **no**
la garantía; la garantía es la **restricción de capacidades** — el modelo no toca disco ni
red, solo pide tools de una lista cerrada, con parámetros validados por schema, red por
gateway y aprobaciones HITL.

Si eso es la garantía, ahí se gasta el primer día de la auditoría. Entregable: una
**matriz de capacidades** de las 34 tools del registro
(`sky_claw/app/agent/tools/__init__.py`, `search_mod` … `setup_tools`), con una columna
por control: schema Pydantic · middleware de ruta/`PathValidator` · `NetworkGateway` ·
`HITLGuard` · reversibilidad del efecto.

Anclas para arrancar:

- `sky_claw/app/agent/tools/aprobacion_corridas.py:62` — solo **6** tools piden
  aprobación (`run_loot_sort`, `run_pandora`, `run_bodyslide`, `generate_bashed_patch`
  cuando construye, `toggle_mod`, `uninstall_mod`), y de esas, 2 preguntan siempre.
- `sky_claw/app/agent/tools/lod_tools.py:32` — «Política HITL de esta capa: lock-only,
  sin middleware general (#217)».
- `sky_claw/app/agent/tools/synthesis_tools.py:80` — `MOTIVO_SIN_HITL` (falla cerrado solo
  **si falta el guard**, no pide aprobación por corrida).
- `sky_claw/app/agent/tools/__init__.py:260` — `_resolve_gateway()` y el fail-closed
  cuando devuelve `None`.

**Hipótesis a refutar, no a asumir** (cada una es un test, no un párrafo):

- H1.1 `generate_lods` desde el agente (`interaction_mode="asistido"`) mueve mods de
  salida, snapshot del perfil y escribe en `mods/` **sin aprobación humana por corrida**.
  ¿El operador aprueba algo antes del `spawn`, o solo el *override* de etapas previas
  (`lod_tools.py:370`)? ¿Qué pasa si el pedido lo originó texto de un mod?
- H1.2 `setup_tools` descarga y **ejecuta** binarios de terceros; ¿pide aprobación, o
  alcanza con que el modelo lo pida? ¿Qué impide instalar un binario durante un turno
  inyectado?
- H1.3 `launch_game` / `close_game` / `restore_mod` / `resolve_fomod` /
  `save_bodyslide_preset` / `fijar_preset_synthesis` / `admitir_plugin_nativo`: ¿mutan
  sin gate? Si mutan, ¿el daño es reversible y está declarado?
- H1.4 La lista de tools con aprobación está congelada por igualdad en
  `tests/test_aprobacion_corridas_agente.py`; verificar que **sumar una tool al registro
  no pueda quedar fuera de ese conjunto sin que el test grite**. Hoy el candado es sobre
  el conjunto, no sobre el registro: ¿una tool nueva mutante nace sin gate y sin ancla?
- H1.5 La aprobación, ¿liga la operación concreta (tool + parámetros + instancia) o es un
  «sí» genérico reutilizable? Comparar con el binding fuerte que ya existe en P7
  (`approval_scope_digest`, `docs/audits/2026-11-12_p7_authorization_boundary.md`) y ver
  si el mismo estándar aplica a las 6 tools del agente o quedó solo en Golden Master.

---

## 2. Prompt injection: de texto no confiable a acción

El repo ya sabe que el modelo puede llamar una tool «porque se lo pidió un texto que
leyó» (`aprobacion_corridas.py`, cabecera). El foco no es *si* el saneo se puede esquivar
—es por patrones, se puede— sino **qué alcanza el modelo cuando lo esquiva**.

Superficies de entrada no confiables, todas reales en este producto: descripciones y
nombres de mods de Nexus (`nexus_tools.py`), logs de crash del juego
(`agent/tools/crash_tools.py`, `local/crash_juego/`), stdout de xEdit/LOOT/Wrye,
nombres de archivos dentro de archives, HTML scrapeado (`app/scraper/`) y mensajes de
Telegram.

Anclas de la defensa actual: `security/sanitize.py`, `security/text_inspector.py`,
`security/prompt_armor.py`, `security/agent_guardrail.py:305`
(`construir_guardrail_del_agente`, con `detect_paths=False` a propósito: `:318`).

**Hipótesis:**

- H2.1 ¿Existe un corpus adversarial en el repo? Si no, construirlo: un mod cuyo
  `description` pide desinstalar el load order, un crash log con instrucciones, un
  nombre de archivo con delimitadores. Medir: ¿el guardrail lo corta? ¿y si no lo corta,
  la tool que llega pide aprobación? La segunda medición es la que importa.
- H2.2 ¿El saneo cubre **todas** las salidas de tool que vuelven al prompt, o hay
  hermanos sin sanear? (censo por AST de los handlers que devuelven texto de terceros).
- H2.3 Los resultados de tool se recortan a `MAX_TOOL_RESULT_CHARS` en el router: ¿el
  recorte puede cortar el JSON a medias y **ocultar** el veredicto de una tool,
  empujando al modelo a reintentar una acción destructiva? (`crash_tools` lo previene
  recortando antes; ¿los demás?)

---

## 3. «Modo local» y el binding de aprobaciones

Es el atajo más delicado del producto: un ContextVar que auto-aprueba 4 tools cuando el
pedido viene del chat de la GUI con el toggle prendido
(`sky_claw/app/security/modo_local_del_pedido.py`, armado desde `/ws/ui`).

**Hipótesis:**

- H3.1 Herencia de contexto: `create_task` copia el contexto, así que el trabajo en
  segundo plano de BodySlide hereda el modo local. ¿Puede un turno **no-GUI** (Telegram,
  `/api/chat`, CLI) heredar el contexto de un turno de GUI por compartir task/lock/cola?
  Buscar todo `asyncio.create_task` en el camino de `/ws/ui`.
- H3.2 ¿El toggle viaja en un frame autenticado y **por turno**, o puede quedar pegado en
  el daemon? ¿Qué pasa si el socket se reconecta o rota el token en medio del turno?
- H3.3 Fail-closed: cualquier valor que no sea `True` debe preguntar. Verificar con
  mutantes (`"true"`, `1`, `{}`, `None`).
- H3.4 Simetría con los Rituales de la GUI (`HitlGateMiddleware`): ¿una misma operación
  pide distinto según la superficie? Es el patrón «hermano» clásico.

---

## 4. Rutas, archivos y contenido de terceros que se escribe en disco

- `sky_claw/app/security/path_validator.py`, `security/links.py` (reparse/junction),
  `app/core/path_resolver.py` (≈76 KB: el archivo con más superficie de decisión).
- Extracción de archives de **mods** (contenido 100 % no confiable):
  `local/fomod/installer.py:158` (`_extract_zip`), `:188` (7z), `:220` (rar) — ya validan
  zip-slip, symlink y tamaño (`extraccion_acotada`). **Auditar los hermanos**, no el
  archivo: `local/tools_installer.py:973` (`_extract_7z_safe` **con fallback al `7z` del
  sistema**, `:894` y `:1004`), `local/native_parallax/research/fetch_exp_m3_primary_corpus.py:363`.
- Papelera y restauración (`local/mo2/papelera.py`): ¿`restore_mod` puede escribir fuera
  de `mods/`? ¿Qué pasa si el nombre del mod trae separadores, `..`, o un junction?
- Ventana TOCTOU ya declarada: `run_xedit_script` ignora el resultado de
  `ensure_scripts_staged()` y ejecuta por nombre de archivo
  (`security_boundaries.md` §xEdit). **No es hallazgo nuevo**: es el límite conocido.
  Confirmar que sigue siendo el único.
- Higiene a clasificar (probablemente ruido, hay que decirlo con evidencia):
  `PRAGMA`/`ALTER TABLE` interpolados en `app/core/db_lifecycle.py` y `app/db/journal.py:251`.
- Symlinks/junctions: el rig real corre en Windows; en POSIX los tests no ven reparse
  points. ¿Qué se probó realmente en NTFS?

---

## 5. Egress y secretos

- Egress: `security/network_gateway.py:270`. Censo de todo caller que hace red **sin**
  gateway (el único `urllib` crudo detectado está en
  `local/native_parallax/research/fetch_exp_m3_primary_corpus.py` — ¿es research-only y
  alcanzable en producción?). Verificar que `GatewayTCPConnector` (`app/comms/telegram_polling.py:178`) no sea
  una puerta lateral. Y revisar los `aiohttp.ClientSession` que se crean a mano
  (`agent/tools/nexus_tools.py:88`, `:186`; `agent/tools/external_tools.py:349`): ¿cada
  request sobre esas sesiones pasa por `authorize()`, o la sesión por sí sola salta el
  control?
- Secretos: keyring (`security/keyring_reader.py`) y `security/credential_vault.py`
  (61 KB: cripto propia). Revisar KDF, nonce/IV, formato del vault, y sobre todo **el
  fallback**: ¿existe un camino que guarde una API key en `config.toml` plano?
- Permisos: `security/file_permissions.py` (`restrict_to_owner`, DACL) — ¿qué pasa en
  POSIX y en un Windows sin privilegios? `auth_token_manager.py:79` escribe el token con
  escritura atómica + permisos restrictivos; verificar el archivo temporal y el
  directorio.
- Fuga por logs: `logger.*` con headers, URLs con `api_key` en query (Nexus usa `apikey=`),
  trazas de excepción con el payload. Buscar `apikey`, `Authorization`, `token` en logs.
  Candidato ya detectado a clasificar (probablemente inocuo): `sky_claw/__main__.py:935`
  loguea `previo.token` de la reserva de load-order — ¿es un identificador o un secreto?

---

## 6. Cadena de suministro y ejecución de binarios

- `local/tools_installer.py:205` descarga de `api.github.com/.../releases/latest` y
  verifica `sha256` que viene **de la misma respuesta de la API** (`:1183`): es TOFU
  dentro del mismo canal, no una firma. SKSE sí está pinneado con hash (`:253`).
  Pregunta concreta: **si el repo upstream publica un release malicioso, ¿qué frena a
  Sky-Claw?** (respuesta esperada: nada — entonces decirlo como límite y no como bug).
- `v0.3.0` publicada con SBOM y bundles Cosign **no verificados**: `SECURITY.md` ya lo
  declara. Autenticode, cold boot y validez del bundle siguen abiertos: no re-abrir como
  hallazgo, sino verificar que la documentación no afirme más de lo probado.
- Gateway de Telegram en Node (`app/comms/telegram_gateway_node/`): `npm audit` en CI,
  pero **¿quién autentica al agente que se conecta al gateway?** Ver
  `docs/audits/2026-11-21_pr977_gateway_agent_reconnect.md` y sus dos hallazgos ya
  refutados, para no repetirlos.
- CI: `.github/workflows/ci.yml:321` (bandit `-ll`), `:330`/`:344`/`:356`
  (`pip-audit --strict` sobre los 3 locks), `:369` (`npm audit`). Excepciones abiertas y
  fechadas: `orjson` (cerrada) y **`pillow` CVE-2026-137940** (abierta, vence
  2027-01-31, `pending_ooda_status.md`). ¿El script de vigencia falla solo?
- Lo que **no** cubre el CI y vale más que el SAST: `bandit -ll` no ve inyección de
  argumentos hacia ejecutables ni confusión de rutas. Eso se audita a mano.

---

## 7. Servicios locales y canales

- `/ws/ui` y `/api/chat` (`app/web/app.py:143`, `:273`): token en header, rotación con
  cierre 1008 de sockets vivos. Verificar carreras de la rotación (socket validado con el
  token viejo justo cuando rota) y que el token no viaje por query string ni por
  `localStorage` persistente.
- Alcance de red: todo debe estar atado a `127.0.0.1` (el gateway Node escucha :8080).
  **DNS rebinding y CSRF** sobre endpoints locales: ¿se valida `Origin`? ¿Un sitio web
  abierto en el navegador puede hablarle al daemon?
- Telegram (`app/comms/telegram.py:513`, `:668`): autorización por chat privado del
  propietario y rechazo de mensajes reenviados. Verificar: allowlist, `/start` de
  terceros, callbacks de botones (¿el callback también se autoriza?), replay de un
  `message_id` ya consumido.
- DoS local barato: mensajes gigantes, archive bomb (¿`extraccion_acotada` tiene tope de
  ratio?), cientos de conexiones WS, jobs de BodySlide/Synthesis en paralelo.

---

## 8. Contención de procesos (mirar poco y quirúrgico)

El broker MO2/USVFS, los Job Objects y la identidad del bundle ya tienen auditorías
propias (`docs/audits/2026-11-01_*`, `2026-11-02_*`, `2026-11-03_*`). No re-litigar sin
evidencia nueva. Sí verificar dos cosas:

- Que las barreras declaradas sigan cableadas: `_CONTENCION_DEL_WORKER_VERIFICADA = True`
  solo debe valer mientras el fence, el Job nombrado y la adopción de descendientes
  existan (si alguien borró uno y el literal quedó, es un hallazgo grave).
- Los límites **abiertos ya aceptados por el propietario**, que la auditoría debe
  *repetir como límite*, no como bug nuevo: `worker_executable` fuera del digest del
  bundle; vías COM/WMI/padre falso; timeout del broker sin medir; `POWER_LOSS_GUARANTEE =
  NOT_CLAIMED`.

---

## 9. Lo que NO debería ser el foco (para no gastar el presupuesto)

- Volver a auditar el gateway zero-trust de punta a punta: ya tiene informe
  (`2026-07-18_zero_trust_network_gateway_audit.md`). Solo buscar **callers nuevos** que
  lo esquiven.
- Tratar `TextInspector` / `PurpleScanner` / regex de inyección como la defensa: el propio
  `SECURITY.md` dice que un texto nuevo las esquiva. Medirlas está bien; apoyarse en
  ellas para cerrar un hallazgo, no.
- Vulnerabilidades de LOOT/xEdit/DynDOLOD/MO2 (fuera de alcance declarado).
- Re-verificar `pillow`/`orjson` a mano: ya hay job y test de vigencia.

---

## 10. Entregable y criterio de cierre

Una tabla por hallazgo, sin prosa:

| Campo | Contenido |
|---|---|
| ID / título | `SEC-01 …` |
| Severidad | Crítica / Alta / Media / Baja, justificada por «¿cruza la frontera de la máquina o sus secretos?» |
| Superficie | GUI · agente LLM (Telegram / `/api/chat` / `/ws/ui` / CLI) · ambos |
| Evidencia | `archivo:línea` + comando reproducible |
| Explotación | pasos mínimos, incluido el texto inyectado exacto si aplica |
| Hermanos | los otros caminos que alcanzan el mismo recurso (¿participa / FALTA / excluido con motivo?) |
| Mutante | qué test falla si se reintroduce el defecto |
| Estado | `CONFIRMADO` / `REFUTADO` / `LÍMITE ACEPTADO` (con quién lo aceptó) |

Criterio de cierre: un hallazgo no se cierra porque el control exista; se cierra porque
hay un test que **falla** cuando se lo quita del caller productivo.

**Orden sugerido (3 jornadas):** J1 → §1 + §3 (matriz de capacidades y modo local).
J2 → §2 + §4 (inyección hasta la acción, y rutas/archives). J3 → §5 + §6 + §7.
§8 solo si J1–J3 dejan tiempo o si aparece evidencia nueva.

---

## 11. Arranque en 10 minutos (comandos, no memoria)

```bash
# 1. Inventario de tools del agente y cuáles piden aprobación
grep -n 'name="' sky_claw/app/agent/tools/__init__.py | wc -l
sed -n '60,80p' sky_claw/app/agent/tools/aprobacion_corridas.py

# 2. ¿Qué tool toca rutas sin pasar por el validador?
grep -rn "PathValidator\|assert_safe_component" --include=*.py sky_claw/app/agent/tools

# 3. ¿Qué tool hace red sin gateway?
grep -rn "aiohttp\|requests\.\|urllib" --include=*.py sky_claw/app/agent/tools sky_claw/local

# 4. ¿Dónde se arma «Modo local» y qué tasks heredan el contexto?
grep -rn "modo_local_del_pedido\|create_task" --include=*.py sky_claw/app/comms sky_claw/app/web

# 5. Secretos en logs
grep -rniE "logger\\.[a-z]+\\(.*(apikey|api_key|token|authorization)" --include=*.py sky_claw | head -40
```

Cada comando produce filas de la matriz. Las filas sin evidencia son el trabajo de la
auditoría, no su conclusión.
