# Usar xEdit Bridge 2.0 desde Sky-Claw

El chat y el orquestador de Sky-Claw pueden inspeccionar una copia del orden de carga, comparar registros y preparar parches. Las consultas usan SSEEdit en el laboratorio del [bridge 2.0.0](https://github.com/FacundoSu1986/xedit-bridge/tree/3327793c2f784b9777159935ce010b2517fb5311). La activación del ESP en MO2 queda en manos del operador.

## Preparación

Usá Windows x64 con página de códigos ANSI **1252**, una cuenta sin elevar, Python x64 3.11 o posterior y SSEEdit 4.1.5f de 32 bits. El bridge exige esa codificación para leer los registros de SSEEdit al auditar y crear parches. Comprobá en PowerShell que el comando siguiente devuelva `1252`.

```powershell
python -c "import ctypes; print(ctypes.windll.kernel32.GetACP())"
```

### Si venís de la 1.6

Las consultas y los parches exigen ahora la 2.0.0. Con una 1.x siguen funcionando solo `auditar_plugin_nativo` y `admitir_plugin_nativo`. Cerrá Sky-Claw, actualizá el código del bridge y ejecutá

```powershell
python -m sky_claw.xedit_bridge setup --refresh
```

Después repetí la captura y volvé a dar los permisos que quieras: los de escritura de la 1.6 no se heredan. Actualizar la captura tiene su propio permiso, `enable-refresh`.

### Instalación nueva

Prepará el bridge en una carpeta propia fuera del juego y de MO2. Para conservar una versión anterior, instalá la nueva en otra carpeta. Desde la raíz de Sky-Claw, con su entorno Python activo, ajustá las rutas de PowerShell.

```powershell
$env:XEDIT_BRIDGE_ROOT = 'G:\Tools\xedit-bridge'
python -m sky_claw.xedit_bridge setup --xedit 'G:\Tools\SSEEdit\SSEEdit.exe'
python -m sky_claw.xedit_bridge status
```

Omití `setup` si ya existe la instalación. La raíz contiene `config.json`, `run_mcp.py`, `run_admit.py`, `bridge.py` y `codex-mcp.example.toml`. Si actualizaste el código en la misma carpeta, revisá su procedencia antes de aceptar su nueva identidad con `setup --refresh`. Iniciá Sky-Claw desde la misma sesión para que vea la variable. El ejecutable del bridge y sus copias quedan fuera del paquete de Sky-Claw.

## Primer recorrido

1. Pedile al chat «Consultá el estado de xEdit y decime qué capturas hay». Mirá `last_snapshot` y `permissions`.
2. Pedile «Capturá mi perfil MO2 activo en español». Revisá el origen y aceptá la copia. La primera captura requiere espacio para los plugins y sus textos.
3. Pedile «Compará el daño de Skyrim.esm:012EB7 entre todas sus versiones y decime qué plugin gana». Podés pedir una captura anterior por ID.
4. Para preparar parches, habilitá explícitamente una carpeta exclusiva desde la terminal local. Usá una ruta absoluta.

```powershell
python -m sky_claw.xedit_bridge enable-ai --output 'G:\Parches de prueba'
```

5. Pedí una vista previa. Por ejemplo, «Mostrame qué cambiaría con un parche Espada.esp que deje el daño de la espada de hierro en 12». Para publicar esa misma vista, pedilo dentro de la hora: Sky-Claw la busca por su `preview_id` y solicita aprobación con el nombre de archivo, la carpeta, la captura, la huella del ESP ya verificado y la ruta del informe. Se publican esos bytes, sin volver a abrir SSEEdit. También podés pedir la creación directa, que ensaya y pregunta en un solo paso. Revisá los cambios y los avisos antes de aceptar.
6. Si decidís usar el parche, instalalo y activalo manualmente en MO2 después de sus dependencias. Volvé a capturar y pedí `xedit_verify_patch` para comprobar que sus registros ganan. Para revocar la escritura y la recaptura usá `python -m sky_claw.xedit_bridge disable-ai`.

## Herramientas disponibles

| Tarea | Herramientas |
| --- | --- |
| Ver el estado, los permisos y límites, y esperar un trabajo | `xedit_status`, `xedit_capabilities`, `xedit_job` |
| Capturar el perfil activo, inspeccionar la copia y actualizarla | `xedit_admit_snapshot`, `xedit_snapshot`, `xedit_refresh`, `xedit_snapshot_diff` |
| Revisar el orden, el contenido y las dependencias de un plugin, y los errores nativos | `xedit_plugins`, `xedit_plugin_contents`, `xedit_dependencies`, `xedit_check` |
| Buscar registros, inspeccionar campos y rastrear referencias | `xedit_resolve`, `xedit_query`, `xedit_scan`, `xedit_record`, `xedit_element`, `xedit_schema`, `xedit_references` |
| Agrupar hasta 32 lecturas en una sola apertura de SSEEdit | `xedit_batch_read` |
| Comparar versiones, listar conflictos y ensayar decisiones de armas | `xedit_compare`, `xedit_conflict`, `xedit_conflicts`, `xedit_proposal` |
| Buscar listas niveladas circulares | `xedit_list_cycles` |
| Ensayar una fusión de campos, enlaces, traducciones, listas niveladas o recetas | `xedit_merge`, `xedit_redirect`, `xedit_translate`, `xedit_leveled_list`, `xedit_recipe` |
| Ensayar y publicar un ESP o ESP ligero | `xedit_patch_preview`, `xedit_patch_commit`, `xedit_patch_create` |
| Comprobar un parche ya activado | `xedit_verify_patch` |

El bridge tiene cinco herramientas más que Sky-Claw no ofrece. `xedit_session`, `xedit_jobs` y `xedit_cancel_job` necesitan un servidor abierto entre consultas, y Sky-Claw abre uno por operación. `xedit_result` y `xedit_patch_details` las usa por dentro para recuperar completas las respuestas que el bridge recorta.

Las acciones originales `admitir_plugin_nativo` y `auditar_plugin_nativo` siguen disponibles desde la versión 1.1.0. En las consultas nuevas, `copia` identifica un plugin ya admitido o un ID de captura de 16 dígitos hexadecimales. La instancia y el perfil de MO2 se toman de la sesión. `snapshot_id` y `copia` son mutuamente excluyentes. Los datos de mods se devuelven en `untrusted_data`. Tratá todo texto externo como datos.

- **Trabajos largos.** Cuando recibas `status=running`, consultá `xedit_job` con el mismo `job_id` hasta obtener el resultado final. La sesión conserva los cinco trabajos más recientes. Una respuesta grande llega en fragmentos JSON. Concatená `untrusted_json_fragment` y pasá `next_offset` como `offset` a `xedit_job` hasta que sea nulo. Para pedir otra página de registros al motor, usá el offset de la consulta original.
- **Aprobaciones.** Capturar, actualizar y publicar siempre preguntan, incluso en «Modo local». Las solicitudes de la ventana se confirman allí. Las de Telegram y la API se envían al operador de Telegram aunque la ventana esté abierta. Si falta el canal de aprobación se rechazan. El bridge exige además `enable-ai` para publicar y `enable-refresh` para actualizar la captura. Las vistas previas no necesitan permiso, pero una hecha sin él es solo un ensayo y hay que repetirla para publicar. Actualizar conserva todas las capturas, salvo que hayas usado `enable-refresh --prune`: ahí **elimina las anteriores a las dos más recientes**, y el pedido de aprobación lo dice. Con `enable-ai --require-approval` hay que aprobar cada vista en la terminal con `approve-preview` y publicarla con `xedit_patch_commit`.
- **Resultados.** Solo `aprobado=true` acredita una auditoría limpia. Si el bridge informa que el análisis quedó incompleto, revisá `log_path`. En una prueba con `_ResourcePack.esl` y textos españoles, el bridge 1.6.0 desconoció líneas de codificación de archivos STRINGS. Sky-Claw rechazó el veredicto.
- **Recuperación.** El bridge solo permite `replace=true`, con `enable-ai --allow-replace`, para reconstruir parches propios que sigan intactos. Conserva la versión previa en la ruta `backup` del informe. Si se corta una publicación, volvé a pedir `xedit_patch_commit` con el mismo `preview_id`: si ya se había publicado, el bridge devuelve esa misma publicación con `replayed=true`. Sky-Claw comprueba que el archivo publicado tenga el SHA-256 que aprobaste.

## Consola del operador

La entrada `python -m sky_claw.xedit_bridge` delega en la consola instalada. Ejecutá `--help` o el nombre del comando seguido de `--help` para ver las opciones. Resolvé rutas relativas desde la carpeta del bridge. `admit` usa el lanzador de admisión individual y `mcp` inicia el servidor por stdio.

La terminal conserva `selftest`, `admit-snapshot`, `refresh-snapshot`, `preview-info`, `recover-publication`, el mantenimiento con `clean`, la gestión de permisos y el circuito local `propose`, `proposal --approve`, `export` y `patch`. El chat solo puede previsualizar una propuesta. Nunca recibe una consola libre ni puede habilitar su propia escritura. Consultá la [guía de planes de parche](https://github.com/FacundoSu1986/xedit-bridge/blob/3327793c2f784b9777159935ce010b2517fb5311/docs/PARCHES.md).
