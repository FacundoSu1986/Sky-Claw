# RC5 — selección explícita de etapa 6

Contrato de implementación dentro del sandbox autorizado; todavía no acredita
integración ejecutada ni habilita el piloto.

La decisión pertenece al servicio Wrye existente, compartido por dispatcher,
supervisor y herramienta LLM. Las APIs de preparar/verificar se conservan.
Ausencia de configuración significa asistido; configuración inválida rechaza.
El camino experimental requiere modo, consentimiento del operador y perfil
explícitos. Un backend no disponible o ligado a otro perfil/instancia falla
antes de mutar. No habrá fallback silencioso después de seleccionar headless.

Los parámetros del modelo permanecen limitados a `fase`: no incluyen modo,
consentimiento, perfil, ejecutable, argv ni rutas. La invocación del agente se
identifica en el handler/registry, y requiere consentimiento adicional del
operador para ese origen. La GUI/supervisor reciben la misma instancia de
servicio publicada por AppContext. La configuración se copia y valida una vez;
el modelo no puede modificar esa decisión mediante argumentos.

El backend experimental reutiliza la receta de proceso, el bridge allowlisted
y la transacción WB315. Debe ligar el perfil y la instancia realmente seleccionados
en el resolver a la admisión congelada de VM. No podrá redirigir silenciosamente
la solicitud a otro clon/perfil. La preparación de fixtures es trabajo del arnés,
separado de la ejecución de etapa 6. Un runtime sin ese binding devuelve handler
no disponible. Producción continúa asistida según ADR 0016.

Construcción y activación son operaciones separadas. Preparar en modo opt-in
construye y verifica dejando el ESP inactivo; verificar no reconstruye ni activa.
La activación productiva no se cablea. Su prueba VM usará una autorización y
transacción separadas sobre el perfil descartable.

El éxito del build no completa el ritual: el resultado público declara
`build_success=true`, `success=false`, `pendiente=true` y activación pendiente.
Así el state machine existente conserva `AWAITING_OPERATOR` y no adelanta la
cadena a Synthesis con un parche todavía inactivo. Un exit 0 sin prueba del
artefacto e inactividad no satisface el contrato del backend.

CLAIM: la misma selección del operador gobierna las tres superficies sin dar al
LLM autoridad para cambiarla. EXTRACT: servicio, composición, registry y handlers.
DOUBT: tests enumeran todos los callers y prueban default/ausente/inválido,
opt-in, origen no autorizado, perfil incorrecto y handler ausente.
RECONCILE: la revisión independiente reprodujo bases de coordinación distintas,
drift del master dentro de run, doble cancelación del cleanup y cuarentena
durable leída después del preflight. Cada uno tuvo RED y corrección. El diseño sigue las decisiones expresas del pedido RC5;
se ejecuta sin una ronda adicional de aprobación, como pidió el operador.

## Binding ejecutable del checkpoint del 12 de noviembre

`PreparedWryeBackend` liga las raíces del resolver al UUID ya preparado por el
arnés. Valida perfil/INI, MO2 fijado por hash, manifest LL ONLY, tags, fuentes,
orden, master y ausencia de parche activo. No clona ni selecciona otro perfil.
Recibe el mismo broker, manager de locks, snapshots y journal de AppContext;
GUI/supervisor y registry reciben esa misma instancia de servicio. Toma la lease
`load-order` además del ownership del broker durante captura y recuperación.

`--mode stage6 preparar|verificar` usa AppContext y el adaptador existente de la
GUI. Antes de Config/logging exige VM congelada admitida, rutas explícitas y
`cwd=<root>/controller`, HOME/USERPROFILE en `controller/home`, APPDATA en
`controller/roaming`, LOCALAPPDATA en `controller/local` y TEMP/TMP en
`controller/temp`. El backend rechaza brokers o DBs fuera de esa base canónica;
un instance_id igual con otra base no da exclusión. También rechaza cuarentena
durable después de adquirir ownership, aunque el estado en memoria fuera viejo.

El lector de evidencia revalida el evento terminal del Job, la atestación de
perfil/nieto, los cinco outputs, los inputs físicos, identidad del ejecutable,
engine/merger, request, baseline y comparación semántica del ESP. El journal no
barre automáticamente transacciones `wb315-native-*` a ROLLED_BACK por edad.
La recuperación usa el snapshot especializado; el manifiesto no registra un
rollback genérico que pudiera restaurar sobre procesos de terminalidad incierta.

Ruling: la exclusión exige bases canónicas y directorios de laboratorio privados
confiables. No es una barrera contra un proceso hostil con los mismos permisos.
Los subárboles runtime de run son temporales propios; game/Mopy/adapter y las
solicitudes siguen siendo inputs. Nuevas entradas ajenas en la raíz de run u
overwrite vetan rollback y preservan postimagen. No se afirma confinamiento de
escrituras por el SO a partir de un inventario de archivos.

La activación VM independiente, reconciliación entre procesos y campaña completa
del candidato RC5 siguen pendientes. Este checkpoint no acredita esos gates.

La admisión lee el TOML privado antes de construir Config; vuelve a validar la
configuración efectiva antes de cualquier autodetección/recovery. Stage6 exige
instancia portable y juego ya preparados, nunca autodetecta una sustitución y
valida las tres raíces resueltas del INI. Cada preparación relee los redirects
del INI antes de instalar/arrancar MO2; perfiles/overwrite personalizados quedan
fuera de esta receta. El recibo valida el contexto y su destino antes de dispatch
y mkdir. No se admiten abreviaturas CLI que eludan el preflight.

El resultado público conserva estado terminal y veto de rollback. Una excepción
o contrato inválido del backend informa desconocido y veta recuperación. Las
tuplas contradictorias se rechazan; el journal sólo terminaliza una TX si hay
prueba nativa consistente, además de los indicadores de éxito/rollback.
