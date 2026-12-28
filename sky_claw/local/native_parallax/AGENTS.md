# AGENTS.md — generador nativo de parallax (clean-room)

Aplican las reglas raíz de [`../../../AGENTS.md`](../../../AGENTS.md) y, sobre todo, la política
[`CLEAN_ROOM.md`](../../../CLEAN_ROOM.md)
([ADR 0013](../../../docs/adr/0013-clean-room-native-parallax.md)).

**Agentes que OPERAN el generador (no que lo modifican):** el estado es **beta** y qué ajustar si el operador pide más
o menos profundidad está en [`docs/operations/native_parallax_beta.md`](../../../docs/operations/native_parallax_beta.md).
Hoy no hay un parámetro directo de profundidad: leé esa guía antes de proponer valores.

## Fuentes obligatorias

La política clean-room, `docs/design/research/native-parallax/` y
`docs/design/research/2026-09-21-native-parallax-battle/`.

## Invariantes

- **No leas** las secciones en cuarentena: `docs/design/plans/2026-08-19-pre-lod-material-pipeline-v3.md`
  §2.2 y §2.4, y `docs/design/research/2026-09-19-pre-lod-material-p0-evidence.md` §6.2. Contienen
  material derivado de herramientas cerradas y no son fuente de este paquete.
- Si necesitás un contrato de integración (entrypoint, markers, orden de stages, permisos), usá
  `sky_claw/local/tools/parallaxr_assisted.py`, `sky_claw/local/tools/material_contract.py` y el
  registro B1 (`docs/audits/2026-10-07_b1_permisos_r_suite.md`).
- Cada heurística, umbral o exclusión cita fuente pública o experimento propio.
- Comparar contra la salida de una herramienta cerrada es **evaluación** y nunca retroalimenta el
  diseño; usarla como etiqueta de entrenamiento o para ajustar umbrales está prohibido.
- Hoy ningún camino de producción importa `native_parallax.research`.
- El producto (todo lo que no es `research/`; hoy `decode.py`, `espectral.py`, `export.py`, `gates.py`, `integrate.py`, `metrics.py`, `_extra.py`, `bench/` y `experiments/`) **no importa** `research` y carga `numpy` y
  Pillow de forma perezosa: pertenecen al extra opcional `native-parallax` (lock propio
  `requirements-native-parallax.lock`, ver su cabecera para regenerarlo), no al runtime base. Ancla:
  `tests/test_native_parallax_producto_invariant.py` (ADR 0014, decisiones 2 y 3).
- `bench/sintetico.py` (NP-D0) reimplementa las fórmulas de `research/synthetic_height.py` y
  `research/normal_from_height.py`; `tests/test_native_parallax_bench_sintetico.py` las compara con research
  como oráculo y congela la especificación del corpus. Cambiar una fórmula en un lado sin el otro rompe ese
  test a propósito: decidí cuál manda.
- `bench/matsynth.py` admite originales de MatSynth solo con evidencia CC0 por fila y la revisión fijada.
  `experiments/calibracion.py` usa `medicion.medir_textura` y reserva la prueba antes de evaluar el candidato.
  Las anclas son `test_native_parallax_matsynth.py`, `test_native_parallax_calibracion_real.py` y
  `test_native_parallax_ensayo_real.py` en `tests/`. El [informe](../../../docs/design/research/native-parallax/np-d0b-matsynth-2026-12-27.md)
  conserva las mediciones y huellas. Las imágenes se mantienen fuera del repositorio.

- `integrate.py` (NP-I0) reimplementa el solver de research; `tests/test_native_parallax_integrate.py` lo compara
  con research como oráculo. La convención de frecuencias vive SOLO en `espectral.py` y numpy se importa de forma
  perezosa SOLO por `_extra.py` (y `decode.py`, que además necesita Pillow): ambos puntos están congelados por AST
  en `tests/test_native_parallax_producto_invariant.py`. No agregues otra llamada a `fftfreq` ni otro
  `import numpy` dentro de una función: rompe el ancla a propósito.
  **El producto no integra con la uniforme** (Frankot–Chellappa, la del oráculo): usa `PONDERACION_DEL_PRODUCTO`
  (`Ponderacion.NZ`, mínimos cuadrados ponderados por `nz`, relleno suave donde `nz` cae bajo el piso). Con la uniforme, 7
  píxeles con `nz < 0` de un `_n` BC7 real (wrcitywall01) bastaban para borrar las piedras. Todo llamador de producto de
  `integrar` pasa `ponderacion=PONDERACION_DEL_PRODUCTO` (hoy el lote y la medición: lo que se publica y lo que mide el gate
  salen del MISMO integrador); el ancla por AST y la enumeración de los formatos de entrada aceptados están en
  `tests/test_native_parallax_normales_fuera_de_dominio.py`. Ver ADR 0014, "Actualización: integración ponderada".
- `--filtro coherencia` es experimental. `_coherencia.py` recibe la grilla, los pesos y las pendientes de
  `integrate.py` después de converger. El filtro se aplica antes de medir y normalizar. Se registra al activarlo,
  tiene una clave de caché distinta y queda en `REVIEW` aunque el decisor anterior aceptara el material.
  La calibración y las simulaciones separan sus mediciones. Anclas en `test_native_parallax_coherencia.py`,
  `test_native_parallax_ensayo_coherencia.py` y el censo de llamadores de `integrar`.
  [Experimento NP-D1](../../../docs/design/research/native-parallax/np-d1-coherencia.md).
- `research/np_d2_*.py` y `research/run_np_d2.py` (NP-D2) son el ensayo de la red correctora. Necesitan `torch` y
  `pyarrow`, que no son dependencias del proyecto, y el producto no los importa. **La reserva de NP-D2 no se mide ni
  se mira** hasta tener un candidato congelado con `apto_para_reserva: true`: sirve una sola vez. `medir` y `pareja`
  la rechazan. Al abrirla, `medir` escribe junto al registro `np-d2-red-periodica.reserva-abierta.json`, que la ata a ese
  candidato: se commitea y no se borra. Cada medición lleva las huellas de sus redes y `congelar` exige que coincidan.
  `experiments/seleccion.py` elige el corte con cota de muestra finita y no publica umbrales.
  **No reduzcas una normal antes de integrarla**: integrá a la resolución original y reducí la altura (de 126 a 172
  aciertos sobre 390). Anclas en `test_native_parallax_np_d2_*.py`, `test_native_parallax_seleccion.py` y
  `test_native_parallax_ensayo_red.py`. [Informe](../../../docs/design/research/native-parallax/np-d2-red-periodica.md).
- `metrics.py` (NP-Q0a) son métricas que DESCRIBEN, no deciden: no hay umbrales ni gates ahí (se derivan del
  benchmark, ADR 0014 §6) y `rango_dinamico` exige los percentiles. La derivada H → gradientes y la inversa
  normal → gradientes tienen UNA definición (`espectral.gradientes_espectrales`, `integrate.gradientes_de_normal`):
  no las copies, importalas. Un módulo nuevo que importe de `espectral` rompe el ancla hasta que se le escribe su
  receta en `CONSUMIDORES_DE_ESPECTRAL`. `amplitud` (NP-V0) declara en el informe del lote los percentiles 2/98 y la
  desviación de la altura que se exporta (`lote.PERCENTILES_DE_LA_AMPLITUD`): describe, sin umbral ni objetivo, y no
  cambia el default `min_max` (ese default se decide con más de una textura juzgada en el juego).
  `centrado` (#834 ítem 8, `integrate.Centrado`, `--centrado`) es **opt-in** y por defecto `ninguno`: apagado, la altura y la procedencia (y con ella la clave de caché de toda salida
  ya escrita) son exactamente las de antes (ausente de la procedencia = `ninguno`); `media` lleva la media a 0,5 con un reescalado afín y simétrico (factor entre 0,5 y 1, sin recortar). Las métricas
  del gate se calculan sobre la altura integrada, no sobre la exportada, así que no cambian; la `amplitud` del informe sí. Ancla: `test_los_llamadores_de_produccion_del_centrado_estan_enumerados`
  (`tests/test_native_parallax_lote.py`, por AST) y la enumeración de `Centrado` en los tests de `integrate` y `lote`. El A/B del rig (2026-11-06) y la prueba en el juego real (2026-11-08) no justificaron cambiar el default (`ninguno`): ver `docs/operations/native_parallax_beta.md`.
- `gates.py` (NP-Q0b) es el gate de calidad y es **fail-closed**: sin un registro de umbrales validado contra un
  corpus REAL, todo va a `REVIEW` (`UMBRALES_VIGENTES is None`, congelado por igualdad). `AUTO_ACCEPT` exige
  evidencia calculada (conteos → cota binomial), no un booleano; el corpus sintético no puede validar; la evidencia
  va atada por huella al candidato que midió (si tocás límites, signo o versión, hay que volver a validar); una
  medición fuera de su dominio (`DOMINIO_DE_LAS_METRICAS`) es `REVIEW`; la confianza va en `[0.5, 1)`; el signo
  esperado y `VERSION_DE_METRICAS` viajan en el registro. No hay `REJECT`. Una métrica pública nueva en `metrics.py`
  rompe el ancla hasta que se la clasifica en `METRICAS_GATEADAS` o `METRICAS_NO_GATEADAS` (con motivo); si cambiás
  la definición de una métrica, subí `VERSION_DE_METRICAS`. Solo `gates.py` conoce `UMBRALES_VIGENTES`: los demás
  llaman a `decidir`, no comparan por su cuenta. Publicar el primer registro es una decisión de política del
  operador (tolerancia, confianza, tasa de revisión máxima) y cambia el ancla: no lo hagas de pasada.
- `export.py` (NP-E0a) es el núcleo puro del exportador DDS y **fail-closed**: sin `TEXCONV_PIN_VIGENTE` (versión + SHA-256
  del binario oficial; hoy el `texconv` `may2026`, congelado por igualdad) no se ejecuta `texconv`; cambiarlo es una decisión
  del operador con evidencia nueva, y cambia el ancla. Los mips son promedio de área en float64 redondeado una vez a float32 (nunca POINT ni
  curva sRGB sobre la altura); el validador de contenedor acepta SOLO BC4 UNORM 2-D con payload exacto. El ÚNICO módulo que
  ejecuta `texconv` es `sky_claw/local/tools/texconv_runner.py` (NP-E0b; ancla `tests/test_texconv_invariant.py`), con los
  flags verificados ejecutando (`ARGUMENTOS_BC4`): no inventes flags, verificalos contra el binario real
  (`tests/test_texconv_real.py`, Windows, con `SKYCLAW_TEXCONV_EXE`). Tests en
  `tests/test_native_parallax_export.py` (el helper de DDS es independiente del módulo; no lo reemplaces por código de `export.py`).
- `experiments/convencion.py` (NP-X0a) MIDE la convención del canal G leyendo solo píxeles y no corrige nada: la
  convención la fija la fuente del archivo y la lectura solo puede corroborarla. Es un indicio con abstención
  (`tiene_senal`, `elegida` puede ser `None`): solo 7 de los 15 casos sintéticos son detectables (la detectabilidad es
  la derivada mixta), la inversión global X+Y no se distingue por ninguna métrica y con ruido σ >= 2/255 o cuantización
  de dos canales el margen cae al de los no detectables (ADR 0014, "Actualización de NP-X0a"). No fijes un umbral de
  margen de pasada: se deriva contra el benchmark y se valida con texturas reales.
- `experiments/medicion.py` y `experiments/revision.py` (NP-X0b) miden y simulan: derivar un candidato NO es validarlo.
  La simulación no compara límites por su cuenta, se apoya en los motivos de `decidir_con` (la partición de `Motivo` está
  congelada por igualdad), y solo `gates.py` puede nombrar `ValidacionContraCorpusReal` (ancla por AST). La etiqueta «mala»
  y su tolerancia son declaradas, sin valor por defecto; para estimar sin fuga usá `simular_dejando_un_caso_fuera`. Los
  números salen del corpus sintético y no son la tasa de revisión del producto (que es 100 % sin registro validado). El
  gate no detecta una inversión global X+Y cuando la altura sale de la misma normal; ver ADR 0014, "Actualización de NP-X0b".
- `output.py` (NP-O0a) es el núcleo puro de la salida gestionada: decide, sin tocar el disco, quién es dueño de qué
  (`Manifiesto`), cuándo se saltea un archivo (`clave_de_cache`) y qué hacer con cada ruta (`planificar`). **El manifiesto es
  la única prueba de propiedad**: un archivo que no figura en él, o que figura pero cambió de contenido, no se pisa
  (`PRESERVE_EXISTING`). La tabla estado → acción se enumera entera (15 estados) por igualdad literal en
  `tests/test_native_parallax_output.py`; no agregues una dimensión de estado sin ampliarla. Solo `output.py` puede nombrar
  `NOMBRE_DEL_MOD_DE_SALIDA` y es puro por imports (ambos anclados por AST): el disco, la hora y el entorno los trae el
  llamador. Todo campo nuevo de `Procedencia` o de `EncoderUsado` tiene que entrar a la clave (el test lo enumera por
  introspección), y cambiar el formato de la clave o del manifiesto exige subir `ESQUEMA_DEL_MANIFIESTO`. **Lo que NO hace** y
  debe resolver el escritor (NP-O0b): tomar el lock cross-process (solo protege si TODOS los mutadores participan), volver a
  comprobar la huella `sha256_autorizado` justo antes de tocar un archivo, publicar por etapas y escribir el manifiesto al
  final, y recuperarse de un corte a mitad. Ver ADR 0014, "Actualización de NP-O0a".
  **`reconciliar_tras_corte` (NP-O0b1)** es la mitad pura de «recuperarse de un corte»: dado el manifiesto vigente, el pendiente y lo que el
  escritor vio en disco y en su papelera, decide qué manifiesto queda, qué devolver y qué descartar. Su tabla de 75 estados se enumera
  por igualdad literal en `tests/test_native_parallax_output_recuperacion.py`; no agregues una dimensión sin ampliarla. Parte del
  protocolo del escritor (intención antes de tocar, apartar y verificar, compromiso al final, pendiente borrado último, nunca borrar de la
  papelera lo que no sea una huella vigente y volver a calcularla justo antes de borrar, devolver a su ruta vacía lo apartado aunque no
  sea nuestro, y rechazar antes de tocar nada el lote cuya `cota_del_manifiesto_tras_un_corte` no quepa): ver ADR 0014,
  "Actualización de NP-O0b1". La propiedad de la papelera es una sola para el camino sin corte y para la recuperación: lo apartado que
  no es lo autorizado vuelve a su ruta si está vacía y no se borra nunca; arreglar uno sin el otro es el defecto del hermano.
- `output_writer.py` (NP-O0b2) es el **único** módulo que toca el mod de salida y cumple ese protocolo. Todo cambio al mod pasa por una
  `SesionDeSalida` (`abrir_sesion_de_salida`: toma el lock cross-process, recupera y recién ahí deja planificar y aplicar); no hay otra puerta, y
  el ancla `tests/test_native_parallax_output_writer.py` lo enumera por AST: una función nueva que toque el disco, o una que nombre una unidad
  que escribe fuera de la sesión, rompe el test a propósito (decidí si participa del lock). Una ruta cuyo disco cambió entre planificar y aplicar
  no levanta: queda `CONFLICTO` y no se pisa. Los puntos de corte (`_punto_de_corte`) están congelados y el test corta el proceso en cada uno;
  agregar uno sin cubrirlo rompe el ancla. Cuatro propiedades más, de la revisión de #782 y con su ancla en el mismo archivo: toda carpeta que
  crea dentro del mod, de salida o de control, pasa por `_crear_carpeta_contenida` (contención antes y después; al abrir se rechaza una
  `staging/` o `trash/` que sea un enlace o un junction); todo borrado de la papelera rehace la huella en ese instante
  (`_borrar_si_es_el_autorizado`) y no poder borrar no aborta el lote; todo lo que corre en un hilo pasa por `_en_hilo`, que no suelta el lock
  hasta que el hilo termina aunque cancelen la tarea; y toda ortografía de la misma carpeta física compite por un solo lock (`realpath`). Un
  lote interrumpido después de escribir su intención inutiliza la sesión hasta reabrirla. Lo que queda en la papelera no se borra solo y se
  avisa en toda apertura (`_avisar_de_sobrantes`), nombrando de qué ruta es cada resto y por qué quedó ahí: lo anota
  `_registrar_resto` (la ÚNICA puerta; `trash-registry.json`, solo diagnóstico) desde los nueve sitios que dejan uno, por los dos
  caminos (`_reemplazar`, `_retirar`, `_recuperar`). Las anclas congelan esas llamadas (una décima sin declarar rompe el test) pero NO
  enumeran todo lo que podría dejar un archivo en `trash/`: un camino nuevo que lo haga por fuera de esas formas lo decide la revisión; el tope de 1 GiB por archivo es uno solo (`output.TAMANO_MAXIMO_DEL_ARCHIVO`). No crea
  `meta.ini` ni habilita el mod (es de NP-A0).
  Ver ADR 0014, "Actualización de NP-O0b2".
- `lote.py` y `cli.py` (NP-A0a) arman la tubería completa sobre las piezas de arriba (leer → integrar → medir → gate → exportar → escritor) y NO
  agregan matemática: componen. Cinco propiedades, con su ancla en `tests/test_native_parallax_lote.py`, `tests/test_native_parallax_cli.py` y, la última, `tests/test_native_parallax_cli_identidad_de_la_corrida.py`:
  el lote es de DOS FASES (se calcula todo sin tocar la salida y recién después se abre UNA sesión del escritor, se planifica y se aplica); el gate
  sigue siendo fail-closed y la política es explícita (una salida en `REVIEW` no se escribe salvo `escribir_revision`, que NO entra a la clave
  de caché); la procedencia es la de lo que corrió (huella de la normal antes y después de decodificar, encoder que DEVOLVIÓ el exportador, parámetros
  que cambian los bytes) y `bordes`/`escala_x`/`escala_y` viajan IGUALES a `integrar` y a cada métrica; las salidas de corridas anteriores se
  conservan salvo `retirar_no_incluidas` (que exige una enumeración COMPLETA: lo no visto no se da por ausente); el informe en disco es el de la corrida
  vigente desde antes de la primera textura (`corrida.estado`: `EN_CURSO` al empezar, `TERMINADA` al terminar), porque `cli._correr_lote` es el ÚNICO camino a `procesar_lote` y le pasa `al_empezar`; las dos veces se pide que llegue al disco
  (`_guardar_informe`: contenido, reemplazo, y recién ahí el nombre y la carpeta), para que un corte de luz no haga reaparecer el informe anterior. La raíz de salida se valida
  ANTES de procesar nada (`validar_raiz_de_salida`), y el informe nunca se escribe dentro del mod. Solo `ERRORES_POR_ARCHIVO` (tipados) hace fallar UNA ruta: nunca `except Exception`. `MemoryError` está en la lista, y
  el error de medir se vuelve texto DENTRO del hilo que lo sufrió: si cruza al bucle de eventos, su traceback puede retener los arrays cuando ya empezó la textura siguiente. La carpeta de
  entrada la enumera `provider.py` (`cli.descubrir_normales_de_carpeta` es un adaptador delgado); el exportador real se ata al `texconv` verificado con `crear_exportador_texconv` y
  `cli.py`/`lote.py` están en el censo de `tests/test_texconv_invariant.py` (nombran `texconv` como dato o como argumento; no lanzan procesos).
  Se reserva también el nombre del informe entre sus dos escrituras. Se coteja la normal con la huella de la enumeración y se
  vuelve a comprobar la selección antes de abrir la sesión. Para retirar se exigen **cero omisiones** en ambas lecturas.
  Un fallo de cálculo cancela el retiro. El informe toma las huellas del manifiesto final y distingue la `salida_anterior`
  conservada de la medición que no se escribió. Las anclas en `test_native_parallax_cli.py`, `test_native_parallax_cli_generar_perfil.py`, `test_native_parallax_lote.py` y
  `test_parallax_unattended_corrida.py` cubren cambios de prioridad, caché y sustitución de archivos.
  DXT5/BC3 exige canales explícitos. Solo las normales de ese formato incorporan la opción a su clave de caché
  (`test_dxt5_explicito_cambia_solo_la_procedencia_y_la_cache_de_las_normales_bc3`).
  El ejecutable reenvía `--parallax` a la misma CLI y reserva `verificar` para la entrada de solo lectura.
  Guía para probarlo en un rig real: `docs/operations/native_parallax_prueba_en_rig.md`. Ver ADR 0014, "Actualización de NP-A0a".
  `cli.py perfil` (NP-A0e) es un diagnóstico de SOLO lectura sobre el `modlist.txt` de un perfil MO2 (usa `mo2/ganadores.py`): dice si
  otro mod, `overwrite` o un mod de control tapa la entrada que se mediría o la salida que se publicaría (#792 H12), y si la salida tapa el
  `*_p.dds` que otro mod ya trae (`TIPO_TAPA_PARALLAX_AJENO`), también el que el propio mod revisado trae en una versión nueva: esa normal ya no se mide, pero lo publicado antes le sigue ganando. No pide `texconv`, no coordina ni escribe, y no nombra `procesar_lote` ni
  `exportar_altura_bc4` (el censo de llamadores sigue siendo solo `cli.py`). Sale con 4 si hay algún hallazgo. Ancla: `tests/test_native_parallax_cli_perfil.py` (congela los subcomandos y cuáles piden `texconv`).
  `cli.py generar --data-root … --mod … [--perfil …]` (NP-A0f) usa ese MISMO diagnóstico: no mide una `*_n.dds` que otro mod tapa o que el overlay
  no entrega (la deja en `omitidas_al_enumerar` del informe) y AVISA antes de escribir si la salida va a quedar tapada o sin habilitar, o si va a
  tapar el parallax de otro mod, pero no bloquea (la primera corrida todavía no tiene el mod de salida ordenado en MO2). **Todo lo que se avisa queda
  en el informe**: lo de la entrada en `omitidas_al_enumerar` y lo de la salida en `perfil.avisos`; `perfil: null` es que no se miró ninguno, y la
  consola lo dice. `test_todo_lo_que_se_avisa_del_perfil_queda_en_el_informe_una_sola_vez` lo comprueba con todos los tipos a la vez. No se combina con
  `--retirar-no-incluidas` (lo omitido no es «ausente»).
- `diagnostico_perfil.py` (NP-A0g) es LA pieza que contesta «¿qué gana, en el perfil de MO2, la entrada y la salida de un mod?»: `cargar_perfil`
  (lee el `modlist.txt` y resuelve quién gana cada ruta y a quién tapa), `hallazgos_del_perfil` (qué de eso es un problema; un tipo nuevo de la SALIDA
  va también a `AVISOS_DEL_PERFIL_CONOCIDOS` de `parallax_unattended`, y un test de paridad lo exige), `descubrir_normales_del_mod` (la
  enumeración, con `exigir_completa`) y `diagnosticar_perfil` (las tres juntas, para las superficies). Es de **solo lectura**, falla cerrado con
  `PerfilError` y NO importa `cli.py` (arrastraría el lote, el exportador y la CLI): la línea de comandos (`perfil` y `generar`) y toda superficie
  que lo muestre lo importan. Si cada una resolviera el perfil por su cuenta contestarían distinto (el hermano de AGENTS.md). Ancla por AST en
  `tests/test_native_parallax_diagnostico_perfil.py`: el resolutor `indexar_ganadores` se llama SOLO desde este módulo y los consumidores de
  `diagnosticar_perfil` están congelados por igualdad literal (una superficie nueva rompe el ancla hasta que se la declare y se cablee junto a las demás).
  NP-A0h: `diagnostico_como_resultado` lo convierte en resultado de tool (`success`/`message` + hallazgos acotados + `impide_medir` + la leyenda
  `ALCANCE_DEL_DIAGNOSTICO`: vista estructural, no prueba nada in-game) y lo sirven DOS superficies, congeladas por AST: la tool `diagnosticar_parallax_perfil`
  del dispatcher de la GUI (`app/orchestrator/tool_strategies/diagnosticar_perfil_parallax.py`) y la del agente LLM (`app/agent/tools/parallax_tools.py`,
  que sanea lo que sale del disco). Las dos son de solo lectura, usan el perfil de la sesión (el payload solo lleva `mod`) y reciben las raíces del MISMO
  resolver (`PathResolutionService.raices_de_instancia_mo2`, que `AppContext` también usa para el `MO2Controller`).
  Diferencia de momento, a propósito: la GUI consulta el resolver en cada llamada (como sus otras tools) y el agente usa las raíces que `AppContext` fijó al
  arrancar (como todas sus tools); si la instancia de MO2 se reconfigura con la app abierta, se reconcilian al reiniciar.
  NP-A0i (#817): el botón «Diagnosticar parallax» de cada fila de la lista de mods de la GUI llega a la tool por el ÚNICO camino de la GUI al dispatcher
  (`controllers/ritual_runner.py`, `run_diagnostico_parallax`) y publica el resultado en el slot de su pestaña del store (un slot por `tab_id`: lo de una pestaña no pisa lo de otra).
  Anclas en `tests/test_parallax_diagnostico_gui.py`: `dispatch_tool` solo se llama desde `ritual_runner`, el slot se escribe desde un único lugar y la tool se llama igual en las tres superficies.
- `provider.py` (NP-A0b) descubre los `*_n.dds` de una carpeta o de un mod y es **puro y de solo lectura**: sus imports (stdlib, `output.py` y
  `links.py`) y sus llamadas al disco están congelados por AST; no decodifica, no sabe del exportador, del gate, del escritor ni de MO2. Nueve
  propiedades con su test: nunca sigue enlaces (los ancestros de la raíz sí se aceptan: los elige el operador) y revalida cada carpeta, la raíz
  incluida, después de abrirla; un `*_p.dds` autoral no se pisa y se compara por `clave_de_ruta` en TODO el árbol, no por carpeta física; **lo no observado no se da por ausente** (`Descubrimiento.completo` es `False` si hubo `CARPETA_ILEGIBLE` o `ILEGIBLE`: quien retira salidas
  por «ya no figura» la necesita completa); la huella se lee acotada por el tamaño validado y solo de lo que sobrevive; un archivo que falla no aborta
  pero un exceso de entradas sí (nunca trunca); es determinista (orden por `clave_de_ruta`); el vocabulario de `MotivoDeOmision` está cerrado y clasificado
  por igualdad literal (un motivo nuevo obliga a decidir si deja lo no observado). `NormalDescubierta` cumple `lote.NormalAProcesar`. La CLI lo usa (los tests de
  su sección «Enumeración» son el contrato que cumple) y el lote le delega la lectura acotada (`huella_acotada`, UNA sola; la del lote se borró). Anclas por AST en
  `tests/test_native_parallax_producto_invariant.py`: solo `provider.py` y `output_writer.py` enumeran carpetas y los lectores de archivo con huella están
  congelados. Ver ADR 0014, "Actualización de NP-A0b" y "Cableado del proveedor a la CLI".
- `diagnostico_texconv.py` (NP-A0c) es el diagnóstico PREVIO del `texconv` configurado: dice, en español y antes de exportar, si el binario
  existe, si es un archivo, si se puede leer y si su huella es la del pin. Es puro y **no calcula ninguna huella**: delega en
  `export.verificar_texconv` y traduce sus cuatro fallos (más «sin versión fijada») a un vocabulario CERRADO de siete estados con un mensaje
  accionable. La ruta sale del argumento o de `SKYCLAW_TEXCONV_EXE` (el mismo nombre que lee `cli._resolver_texconv`), solo un valor vacío
  cuenta como no configurado (la misma regla que la CLI; una tabla de entradas ancla que las dos elijan la misma ruta) y **la ruta no se recorta**: se usa como la escribió el llamador y el mensaje la muestra entre comillas angulares
  con los controles escapados (recortarla aprobaría rutas que el exportador rechaza). `EstadoDeTexconv`, la superficie pública y las dos
  validaciones del dato están congeladas por igualdad en `tests/test_native_parallax_diagnostico_texconv.py` (un estado nuevo sin escenario
  rompe el test), y el módulo está en el censo de `tests/test_texconv_invariant.py` como módulo que nombra `texconv` sin lanzar procesos.
  La CLI ya lo usa (`crear_exportador_texconv` diagnostica antes de exportar y `_resolver_texconv` delega en `ruta_configurada`: el nombre de la variable y la regla de la ruta viven SOLO en este módulo, con un ancla por AST); todavía NO lo usa el registro de herramientas (NP-A0). Ver ADR 0014, "Actualización de NP-A0c" y "Cableado del diagnóstico a la CLI".
- **Elegibilidad: ¿hay alguna malla donde el plugin de relieve use lo que publicamos? (NP-A0j, #816).** Dos piezas genéricas de SOLO lectura, fuera de
  este paquete porque no saben del generador: `sky_claw/local/assets/nif_materiales.py` (`leer_materiales`: shader, flags, propiedad de alfa y
  texturas de cada forma de un NIF de Skyrim LE/SE; se apoya en la tabla de tamaños de bloque, NO interpreta geometría y falla cerrado con `NifError`)
  y `sky_claw/local/assets/auto_parallax_regla.py` (`evaluar_forma`, `candidatos_de_relieve`, `buscar_el_relieve`: la regla del plugin Auto Parallax,
  transcripta de su código fuente público con el SHA-256 del archivo citado en el docstring). Cuatro propiedades, con su ancla en
  `tests/test_auto_parallax_regla.py` y `tests/test_nif_materiales.py`: la regla enumera TODOS los tipos de shader (solo el 0 enciende, solo el 3 es de
  fábrica) y congela por igualdad literal las exclusiones y el vocabulario de motivos; una ruta cuyo resultado depende de las mayúsculas del original (que
  distingue) o de una carpeta `textures` implícita se declara **ambigua** y nunca se adivina; el lector declara en `formas_no_soportadas` la geometría que
  no sabe abrir en vez de ignorarla; y los NIFs de los tests son sintéticos (`tests/_nif_sintetico.py`, escrito desde la especificación pública NifTools, sin
  importar nada del repo): prueban concordancia con la especificación, NO lectura de un archivo real. **Verificado ejecutando:** un NIF de Skyrim LE escrito
  por una librería ajena (pyffi, con su propio `nif.xml`) se lee con el mismo shader, flags (posiciones de bit incluidas), alfa y texturas. **También verificado:**
  las posiciones de bit de los flags coinciden con la cabecera pública de CommonLibSSE (registro 1 = bits 0-31, registro 2 = bits 32-63). **NO verificado:**
  el diseño de `BSTriShape` (Skyrim SE) contra un archivo real (solo contra la especificación; lo cruza la tabla que devuelve el rig), y que la versión del
  plugin instalada se comporte como la rama citada. Alcance que el NIF no muestra y que quien consuma esto debe decir: el plugin solo actúa sobre objetos
  base Static, Movable Static y Container (eso no se ve en el NIF). No lee mallas dentro de un `.bsa`. **El INI sí se lee** (#834 ítem 3, `plugin_relieve.py`): el que GANA en el
  overlay (`SKSE/Plugins/AutoParallax.ini`, resuelto por `diagnostico_perfil.cargar_plugin_del_perfil`, el tercer uso del resolutor de ganadores). Solo un INI legible con
  `bAutoEnableParallax` apagado baja un `SI` a `NO`; ausente o sin determinar (valor no booleano, clave o sección repetidas, ilegible, mayor que `MAXIMO_DEL_INI`) avisa y no cambia el
  veredicto. La DLL se comprueba por presencia (solo aviso). Ancla: `tests/test_native_parallax_elegibilidad_plugin.py` (enumera los estados de `AjusteDelIni` y su decisión sobre un
  `SI`). **Visto en el rig una vez** (02/11, **reportado**, `docs/design/research/native-parallax/np-prueba-rig-v32-resultados.md` §11): con la DLL 1.0.6.0, una textura y una celda de prueba, INI activo ⇒
  relieve en Static, Movable Static y Container y no en Door ni Activator (la elegibilidad da `SI` igual: no ve el tipo base); INI apagado ⇒ ninguno. **NO verificado:** otras versiones de la DLL, el INI
  ausente o indeterminado en el juego y la versión de la DLL como dato de la herramienta (no la lee).
  NP-A0j parte 2: `elegibilidad.py` (`evaluar_elegibilidad`) cruza esas dos piezas con el perfil de MO2 y contesta, por cada `*_p.dds` que el generador publicaría,
  `EFECTO_POSIBLE = SI | NO | NO_VERIFICADO` (`EfectoPosible`, vocabulario cerrado). Tres propiedades, con su ancla en `tests/test_native_parallax_elegibilidad.py` y
  `tests/test_native_parallax_cli_elegibilidad.py`: `SI` solo si una forma elegible terminaría USANDO esa salida siguiendo el orden de búsqueda del plugin (si antes
  encuentra otra textura suelta, es `NO`); `NO` solo si TODAS las formas que la referencian quedan fuera por una razón nombrada y nada de lo leído quedó incompleto (una malla
  ilegible baja TODO `NO` a `NO_VERIFICADO`; una con geometría que el lector no abre, solo los de las texturas que nombra un `BSShaderTextureSet` de su
  mismo archivo: `juegos_de_las_formas_no_soportadas`, y si esos juegos no se pueden leer, contagia a todas: #834 ítem 4); y lo que depende de un archivo que no se puede comprobar (¿dentro de un `.bsa`?) o de las
  mayúsculas de una ruta es `NO_VERIFICADO`, nunca `NO`. Cuenta la malla que GANA en el overlay (el índice de `meshes/` lo arma `diagnostico_perfil.cargar_mallas_del_perfil`: el
  resolutor se sigue llamando SOLO desde ese módulo) y no abre archivos por su cuenta (la lectura acotada vive en `assets/nif_materiales.leer_materiales_de_archivo`). Una salida que
  el generador publicaría pero el juego no cargaría (otra capa de mayor prioridad gana su ruta, o el mod de salida no está habilitado: #792 H12) es `NO` y NO cuenta como «presente»
  en la búsqueda del plugin: la forma elegible usaría el archivo que SÍ gana, no el nuestro.
  NP-A0k: la elegibilidad se sirve por TRES caminos y los tres contestan con la misma pieza: `cli elegibilidad` (texto), la estrategia `evaluar_parallax_elegibilidad` del dispatcher de
  la GUI (`SupervisorAgent` → `tool_dispatcher`) y la tool del mismo nombre del agente LLM (`AsyncToolRegistry`); las dos últimas llaman a `elegibilidad_como_resultado`
  (`success`/`message` canónico + texturas acotadas a 50, con los `SI` primero, + `conteo` + la leyenda de `alcance`), con las raíces y el perfil de la SESIÓN (ni el payload ni el
  modelo eligen perfil ni plazo), solo lectura y sin gate HITL (política base lock-only, #217). El agente sanea todo texto con `sanitize_for_prompt`: rutas de mallas y de texturas
  salen del disco y de dentro de NIFs descargados. La lectura de mallas es lo único que escala con el perfil y corre en un hilo que quien cancela su espera no puede detener:
  `evaluar_elegibilidad(plazo=…)` falla cerrado (sin veredicto parcial) y `elegibilidad_como_resultado` trae un plazo acotado por defecto (`PLAZO_DE_LAS_SUPERFICIES`, 100 s), así que las
  superficies no lo pasan; tiene que vencer ANTES que el presupuesto por tool del router (`DEFAULT_TOOL_ROUND_TIMEOUT`, 120 s) o el router cancelaría su espera con el hilo todavía
  leyendo (un test los ata); un perfil que necesite más usa `cli elegibilidad`, que no tiene plazo. El plazo se comprueba ANTES de empezar cada malla: una lectura ya empezada no se interrumpe (la acota el tamaño, no el tiempo, y un disco o una unidad de red colgados la bloquean), así que el hilo termina como mucho una lectura después del plazo, y una evaluación que ya leyó todas las mallas se devuelve completa aunque la última pase del plazo. El router también recorta A MANO, por el final, todo resultado de tool de más de 4000
  caracteres: las dos tools de parallax del agente (esta y el diagnóstico del perfil) pasan por `_para_el_modelo`, que pone el resumen y la leyenda de `alcance` primero y le saca
  entradas del final al detalle hasta que cabe en `PRESUPUESTO_DE_CARACTERES_DE_LA_RESPUESTA` (atado por test al literal del router), marcando `truncado`; la GUI recibe el resultado
  completo. Una tool de parallax nueva que serialice por su cuenta rompe el censo de `tests/test_parallax_superficies_invariant.py`. Anclas: `tests/test_parallax_superficies_invariant.py` ENUMERA —por AST, quién llama a cada función de resultado (una GUI y un agente cada una) y, por
  introspección, qué tools de parallax hay en cada registro— y `tests/test_evaluar_parallax_elegibilidad_superficies.py` verifica que las dos superficies dan LA MISMA respuesta sobre
  la misma instancia. Sin cablear todavía: el botón de la GUI que la invoque (como NP-A0i hizo con el diagnóstico del perfil).
- **Piso de contenido (NP-NO-EMPTY, #792 H1/H3).** `lote.tiene_contenido` / `DESVIACION_MINIMA_DE_ALTURA` (8/255, la misma de
  `parallax_unattended.auditor.SD_MINIMA`; un test las ata): una altura cuya desviación queda bajo el piso (o no es finita) pasa a
  `EN_REVISION` con el motivo `SIN_CONTENIDO` y veredicto `REVIEW`, **aunque el gate la aceptara y aunque se pida `--incluir-revision`**; no
  se exporta ni se abre la salida, y no retira la salida vigente de esa textura. No es un umbral de calidad: no aprueba nada, solo impide
  publicar un `_p.dds` válido en formato que el juego carga sin efecto. Es política: no entra a la procedencia (no invalida cachés). Límite: el
  piso sale de un censo de tres mapas planos contra doce con contenido (hueco entre sd 1.3 y 20.2 sobre 255), no de un benchmark.

## Verificación segura

`tests/test_clean_room_invariant.py` y `tests/test_native_parallax_*.py`.
