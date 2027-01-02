---
name: revision-antes-del-pr
description: Revisa un cambio de Sky-Claw contra las doce familias de defectos que CodeRabbit repitió más en este repo (afirmaciones sin comprobar, cancelación que deja journals o locks a medias, lo ilegible tomado por bueno, datos que cambiaron durante una espera, fuente distinta a la de la herramienta real, tests que pasan por el motivo equivocado, etc.) y corrige lo que encuentre. Usala al escribir código que toque journals, locks, leases, hilos, aprobaciones, rutas, parsers, mensajes al usuario o documentación de resultados, y siempre antes de abrir o actualizar un PR. También sirve para clasificar hallazgos de CodeRabbit ya recibidos.
---

# Revisión antes del PR

Los mismos defectos vuelven PR tras PR. Esta lista sale de leer 726 hallazgos de CodeRabbit en
159 PRs; los números y los ejemplos están en `.claude/skills/revision-antes-del-pr/evidencia.md`.
Las familias 1 a 5 juntan 3 de cada 4 hallazgos graves: si hay poco tiempo, empezá por ahí.

## Cómo usarla

1. Mirá el cambio completo: `git fetch origin main` y `git diff origin/main...HEAD`, más lo que
   todavía no commiteaste (`git diff HEAD`).
2. Elegí las familias según lo que toca:

   | El cambio toca… | Familias |
   |---|---|
   | Docs, CHANGELOG, evidencia de rig, cuerpo del PR | 1, 6, 12 |
   | Journal, lock, lease, hilo, proceso, staging, backup | 2, 3, 4, 10, 11 |
   | Detección, preflight, diagnóstico, guard de etapa | 3, 4, 5, 9, 11 |
   | Aprobación del usuario o tool del agente | 4, 5, 6, 10 |
   | Parser, log, INI, XML, FOMOD, `plugins.txt` | 3, 5, 7 |
   | GUI o textos que ve el usuario | 1, 4, 6 |
   | Tests o anclas | 8 |

3. Contestá la pregunta de cada familia **mirando el código**, no de memoria. Para la 5, usá
   además el subagente `auditor-de-hermanos`.
4. Corregí lo que esté dentro del alcance del cambio: primero el test en rojo, después el arreglo.
5. Cerrá con la tabla de salida del final.

## Familias

### 1. Afirmar más de lo que se comprobó

**Pregunta:** ¿cada afirmación dice solo lo que el código o la evidencia demuestran?

- Buscá «siempre», «nunca», «garantiza», «cero», «restaura», «verificado», «cerrado». Por cada
  una, encontrá la rama donde no se cumple (lease perdida, restauración fallida, archivo que
  cambió). Si existe, nombrala en el texto o sacá la palabra.
- «No lo vi» no es «no pasó». Decí qué se midió, con qué build y en qué momento.
- Una ruta o función escrita pero sin call site de producción está «cableada» o «lista», no «activa».
- Si cambia una conclusión, actualizá también el resumen, la tabla y
  `docs/pending_ooda_status.md`: la contradicción entre dos párrafos es el caso más común.
- Recontá los totales contra la lista que resumen.

### 2. Cancelación y limpieza a medias

**Pregunta:** si cancelan o falla en **cada** `await`, ¿qué queda en disco, en la base y en memoria?

- Un hilo no se cancela. Si escribe algo que el llamador protege o borra, no uses
  `asyncio.to_thread` pelado: usá `sky_claw/local/thread_bridge.py:esperar_hilo_ininterrumpible` o
  `sky_claw/local/tools/synthesis_shim.py:hilo_hasta_terminar`, y soltá el lock después.
- Lo que no se puede perder (incidente, HOLD, resultado de una verificación) se guarda **dentro**
  de la operación que no se abandona, no en la línea siguiente al `await`.
- Abrir puede fallar después de escribir: ante un error, mirá si el journal quedó en disco antes de
  dar por libre la reserva. Armá la limpieza antes de crear el recurso.
- La limpieza sigue aunque falle un paso, borra solo lo que creó esta corrida y no tapa el error
  original.
- Si no consta que el proceso terminó, no restaures ni borres nada suyo.

### 3. Tomar lo desconocido por bueno

**Pregunta:** ¿qué devuelve esto si no pudo leer, no encontró o leyó solo una parte?

- Separá siempre tres respuestas: sí, no y **no se pudo saber**. Un `OSError`, un `None` o una lista
  a medias nunca terminan en «fresco», «sano», «vacío» ni «no hay».
- Ausente, ilegible y vacío son estados distintos, con mensajes distintos.
- Un solo elemento ilegible no anula lo que sí se leyó, pero la conclusión queda como no confirmada.
- No atribuyas una causa que no comprobaste. Si quedó un mod sin revisar, el diagnóstico es «no
  concluyente», no «es el driver».
- «Salió con código 0» no es «el resultado existe y se ve»: comprobá la salida.
- Un éxito que no quedó registrado lo tiene que decir: `sky_claw/local/tools/cierre_historial.py:commitear_o_avisar`.

### 4. Decidir con un dato que ya cambió

**Pregunta:** entre que miré y que actúo, ¿hubo una espera? ¿Sigue siendo lo mismo?

- Después de cada espera (aprobación, lock, copia, hilo) volvé a comprobar **justo antes** de cada
  efecto. Para la lease, `sky_claw/app/db/locks.py:assert_owned`. Si se perdió: no muevas, no restaures,
  no borres, y dejá el journal para la recuperación.
- La aprobación vale para **lo que se mostró**. Guardá la identidad de ese objeto (carpeta, archivo,
  preset) y, si cambió durante la espera, pedila de nuevo.
- Leé cada fuente una sola vez por decisión y derivá todo de esa lectura (instancia de MO2, perfil,
  rutas). Dos lecturas pueden mezclar dos estados.
- La evidencia es de **esta** corrida: atala a su transacción o intento. Un informe de una corrida
  revertida o anterior no habilita la siguiente etapa.
- En la GUI, descartá la respuesta de un pedido viejo si ya salió uno más nuevo.

### 5. Mirar otra fuente que la herramienta real

**Pregunta:** ¿uso la misma carpeta, perfil y regla que va a usar MO2, LOOT, BodySlide o el juego?

- Verificá la regla en el código o la documentación de la herramienta y citala. No la deduzcas del
  nombre de un archivo ni de un caso que funcionó.
- El guard lee las mismas raíces y el mismo perfil que recibe el runner, incluidos `overwrite`, el
  `Data` físico, los mods excluidos y Creation Club.
- «Está en `Data`» no es «está activo»; «está el mod» no es «gana el conflicto».
- Dos lectores del mismo formato comparten una función. El esquema de entrada no es más estricto
  que lo que acepta el guardado.
- Pasá el `auditor-de-hermanos`: GUI y agente LLM, y las funciones gemelas del mismo archivo.

### 6. Mensajes que no le sirven al usuario

**Pregunta:** si alguien que no programa hace exactamente lo que dice el mensaje, ¿sale del problema?

- Decí qué pasó, qué quedó a salvo y **una** acción que esté disponible en ese estado. No ofrezcas
  un botón ni una recuperación que va a fallar.
- Si hay más de una causa posible, el consejo depende de la causa o da un paso siguiente.
- Un comando sugerido lleva todas las opciones que usó la corrida (`--mo2-root`,
  `--bodyslide-exe`…) y la sintaxis de PowerShell.
- En las guías, seguí los pasos en orden desde cero: requisitos, reinicio necesario, ruta real.
- En la GUI: contraste en todos los temas, nombre accesible en diálogos y botones, y limpiar el
  mensaje de éxito viejo cuando la siguiente lectura falla.

### 7. Texto y formatos leídos a medias

**Pregunta:** ¿qué pasa con BOM, acentos, bytes rotos, duplicados, mayúsculas y un archivo cortado?

- `plugins.txt` y `modlist.txt` no siempre son UTF-8. Para la lista de plugins usá
  `sky_claw/local/mo2/plugins_txt.py:texto_de_plugins` (o su variante tolerante), no un `read_text` con
  la codificación fija.
- Identidad y validación se calculan sobre el valor **completo**, antes de recortar o sanear para
  mostrar.
- Validá la forma antes de usarla: tipo, campos obligatorios, fecha con zona, número finito. Un dato
  mal formado sale como error tipado, no como `KeyError` ni `RecursionError`.
- Un recorte conserva el cierre de la etiqueta o del JSON y deja marcado que hubo recorte.
- Para buscar un dato en un log, anclá el patrón al formato del renglón: un nombre de mod puede
  contener cualquier texto.

### 8. Tests que pasan por el motivo equivocado

**Pregunta:** si rompo la línea que este test protege, ¿falla? Probalo.

- Comprobá el motivo del rechazo (código, tipo, mensaje), no solo que hubo un error.
- El test no depende de la máquina: ni reloj, ni tiempo encendido, ni orden de CI, ni `HOME`,
  `APPDATA` o `GIT_*` heredados. Un PID falso nunca llega a una función que mata procesos.
- Un subproceso de test se valida por código de salida **y** por salida.
- Para simular Windows usá `ntpath`, no `str.lower`; lo que solo existe en Windows lleva `skipif`.
- Un ancla por AST cubre alias, imports relativos y ramas, compara rutas y no nombres sueltos, y
  trae un caso sintético que la rompe.
- Un test **nuevo** nace con el nombre de la convención:
  `test_<metodo>_<escenario>_<resultado>`.

### 9. Rutas, enlaces y nombres en Windows

**Pregunta:** ¿y si es un junction, trae `..`, cambia solo en mayúsculas o pasa los 248 caracteres?

- Mirá los enlaces en **toda** la cadena y **antes** de `resolve()`, que los sigue y los esconde:
  `sky_claw/app/security/links.py:exigir_contencion_fisica` y
  `sky_claw/app/security/links.py:link_kind_or_raise`.
- Un nombre que viene de afuera pasa por
  `sky_claw/app/security/path_validator.py:assert_safe_component`; una ruta relativa, por
  `sky_claw/app/security/path_validator.py:safe_join`. Normalizá `./` y `\` antes de comparar.
- Identidad de mod y de plugin con `lower()`, **nunca** `casefold()`: junta `ß` con `ss` y son
  carpetas distintas en NTFS.
- Para borrar un árbol, `sky_claw/app/security/links.py:rmtree_link_aware`. El largo de una ruta se
  mide en unidades UTF-16.

### 10. Plazos y topes

**Pregunta:** ¿cuánto puede tardar el peor caso, sumando todo, y quién lo corta?

- Aprobación + espera del lock + herramienta tienen que entrar en
  `sky_claw/app/agent/router.py:presupuesto_del_round`. El plazo sigue corriendo durante la limpieza
  y se vuelve a mirar antes de lanzar.
- Nada espera sin límite: ni un `await` de limpieza ni un `timeout(None)`.
- El resultado de una tool entra en `sky_claw/app/agent/router.py:MAX_TOOL_RESULT_CHARS`. Lo que
  decide (éxito, código, próximo paso) va primero y las listas largas se acotan con aviso.
- Un archivo de tamaño desconocido se mide antes de leerlo entero. Lectura grande o lenta, fuera
  del event loop.

### 11. Registros de fallo sin etapa

**Pregunta:** ¿cada fallo deja **un** registro con `pipeline_stage` y `tx_id`?

- Los rechazos de un guard salen por `sky_claw/local/tools/stage_guard_messages.py:registrar_denegacion`.
- `tx_id=None` se escribe explícito si todavía no hay transacción; si la hay, no se pierde en el
  camino de error.
- Registra el que maneja el error o el que lo lanza, no los dos.
- Los servicios sin esta cobertura están declarados en `tests/test_dyndolod_service.py`: en esos,
  sumarla es otro cambio.

### 12. Secretos y datos de la cuenta

**Pregunta:** ¿esto puede mostrar una clave, un `chat_id` o una ruta con el nombre de la cuenta?

- La evidencia que se versiona va sin usuario, sin `chat_id` y sin rutas de `C:\Users\…`.
- Un filtro de logs reconoce claves con prefijo (`telegram_bot_token`) y no convierte a texto el
  objeto que no supo filtrar.
- Permisos: si no se pudo identificar a un usuario de la lista, se trata como ajeno.
- Un script del rig solo toca procesos y carpetas del rig.

## Qué no corregir

El equipo ya descartó estos reclamos. Corregirlos reinicia unos 40 minutos de CI sin ganar nada:

- Renombrar tests que ya existen, o pulir logs duplicados sin efecto en la decisión.
- Editar scripts o preregistros de una corrida de rig ya sellada: se anota la aclaración aparte.
- Ampliar el cambio a una primitiva compartida por todos los runners: va en otro PR.
- Casos que exigen un atacante con acceso a la máquina, o que no pueden darse en Windows, cuando el
  resultado ya falla cerrado.

Ante la duda manda el semáforo de `docs/agents/completion_policy.md`. Un comentario del bot es una
hipótesis: reproducila antes de tocar nada.

## Salida

```markdown
| Familia | Revisado en | Resultado |
|---|---|---|
| 2. Cancelación y limpieza a medias | ruta.py:123 | 🔴 corregido — test_… |
| 4. Decidir con un dato que ya cambió | ruta.py:200 | 🟢 reverifica antes de mover |
| 10. Plazos y topes | — | no aplica: no hay esperas nuevas |

Pendiente para el propietario (🟡): <nada, o una línea por ítem>
```

Una fila por familia elegida. Sin `archivo:línea` no cuenta como revisada.
