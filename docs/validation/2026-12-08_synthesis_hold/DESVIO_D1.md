# DESVÍO D-1 — Las horas de la traza WMI llegan tarde (declarado durante el rig, 2026-12-08 ~18:35)

**Qué pasó.** Al analizar la PRIMERA corrida (`e1-A01`) con `hold_analisis.py` (v1, sellado), el veredicto fue
INCONCLUSO con motivos (iii)/(iv) y «el host no aparece en la traza». Revisando los datos crudos, la causa es del
instrumento, no del producto: `Win32_ProcessStartTrace`/`Win32_ProcessStopTrace` estampan `TIME_CREATED` cuando
WMI **entrega** el evento, no cuando nace o muere el proceso. Cruzando los 16 procesos del árbol que el observador
vio con su `create_time` real (psutil), la traza llega **entre 0,64 y 2,25 s tarde (mediana 1,09 s), nunca antes**.
Ejemplo: el hijo onefile del worker (PID 18916) nació a `…368,53` y la traza lo fecha `…369,61`. El preregistro
suponía un reloj común con 0,25 s de tolerancia.

**Lo que NO cambia.** Casos, N, oráculos (i)–(v), discriminación, reglas de parada y de levantamiento, driver,
observador y trazador. La medición sigue igual. El análisis v1 se conserva tal cual y su salida
(`cases/veredictos.json`) se publica junto a la de v2.

**Lo que cambia (solo la lectura de horas, `driver/hold_analisis_v2.py` → `cases/veredictos_v2.json`).**
- Cada hora de la traza `t` se toma como el intervalo `[t − 3,0 s, t]`. La cota de 3,0 s es la máxima medida (2,25 s)
  con margen. **La cota se verifica contra los datos**: si en cualquier corrida un retraso medido (traza − create_time
  de psutil) cae fuera de `[−0,05 s, 3,0 s]`, esa corrida queda INCONCLUSA.
- Cuando el observador vio el proceso, su `create_time` exacto reemplaza al arranque de la traza.
- (iii) identidad: un PID del Job tiene que poder ser un proceso del árbol **posiblemente** vivo en ese instante.
- (iv) nadie afuera: se exige estar en el Job solo en las muestras en que el proceso está **seguro** vivo.
- (ii) conteo: una muestra es evaluable si ningún arranque del árbol puede caer a ±0,25 s de ella, considerando el
  intervalo completo.
- Plazos de los cortes (+5 s / +30 s) y fin del árbol: falla solo lo que **seguro** llegó tarde.

**Efecto esperado y por qué no favorece al PASS.** Las reglas de (iii) y (iv) quedan más laxas en la ventana
ambigua, pero (ii) sigue exigiendo igualdad **exacta** entre `TotalProcesses` y el árbol de la traza, y esa igualdad
no depende de las horas. En `e1-A01` (ii) dio 16 = 16 con la v1. Un proceso de vida corta que no entrara al Job
seguiría rompiendo (ii).

**Cronología para el auditor.** Este desvío y `hold_analisis_v2.py` se empujan a `docs/synthesis-hold-evidencia`
habiendo visto solamente el veredicto v1 de `e1-A01`. El resto de las corridas (`e1-A02` en adelante) se analiza
recién después de ese push.

## D-2 — El análisis no aplicaba el «durante la corrida» del preregistro (declarado ~18:45)

El PREREGISTRO §5 define *host-desc* como los descendientes del host **nacidos durante la corrida**, sin el
observador. `hold_analisis.py` (y la primera versión de v2) solo aplicaba la cota inferior (`desde`). En la serie E1
(10 corridas en un mismo host) eso le imputaba a cada corrida los procesos de las siguientes (su Fase 1 y su
observador, lanzado por el trampolín `python.exe` del venv, cuyo hijo real no estaba excluido). Con eso, `e1-A01` y
`e1-A02` dieron FAIL por «procesos del host sin fin» que pertenecían a `e1-A03`.

Corrección en `hold_analisis_v2.py`, que alinea el código con el texto sellado y no cambia el criterio: cota superior
= fin de la corrida, y se excluyen los subárboles de **todos** los observadores registrados en el paquete. Se publica
habiendo visto los veredictos de `e1-A01` y `e1-A02` (v1 y v2 previos), que quedan en el historial de la rama.

Veredictos v2 previos a D-2 (salida de consola, el archivo se sobrescribió): `e1-A01` FAIL «(v) 27 procesos del host sin fin»; `e1-A02` FAIL «(v) 3 procesos del host sin fin». En ambas, (ii) 16 = 16.

## D-3 — La serie E1 en un solo proceso choca con el cortacircuitos anti-bucle (declarado ~18:40)

`e1-A03` terminó `fallido` en 0 s con `CircuitBreakerTripped`. Es el `LoopGuardrailMiddleware` del dispatcher
(`tool_strategies/middleware.py`, `max_repeats=3`): la tercera llamada idéntica consecutiva a
`execute_synthesis_pipeline` en el mismo proceso abre el circuito, y queda abierto hasta un rearme humano o un
reinicio. No se lanzó ningún worker. El diseño «10 corridas en un proceso» del preregistro era incompatible con esa
guarda del producto. Que exista la guarda es intencional; no es un defecto de contención.

- `e1-A03` a `e1-A10` quedan como **NO_EJECUTADA**: no son evidencia en ningún sentido y no cuentan para N.
  Mientras el proceso de la serie siguió vivo, se cerraron a mano SUS observadores en espera para no perder 300 s por
  corrida rechazada. Quedan registrados en `logs/observadores_cortados_D3.jsonl`, y el host no se tocó.
- E1 se completa hasta N = 10 con **8 corridas nominales, una por proceso** (`nominal --label e1-Bxx`), con el mismo
  driver, observador y criterios. Se suman a `e1-A01` y `e1-A02`.
- **Hallazgo de producto 🟡 (fuera del alcance, no verificado en la GUI):** si la GUI comparte este dispatcher, un
  usuario que corre Synthesis tres veces seguidas en una sesión quedaría bloqueado hasta reiniciar.

## D-4 — (ii) también se prueba con el árbol COMPLETO (declarado ~18:42, visto `e2-cli`)

En los cortes, el teardown lanza procesos (por ejemplo el `taskkill` del worker) a décimas del fin del Job, y WMI
entrega los eventos en paquetes. Con la cota de D-1 no queda ninguna muestra «lejos» de un arranque, y (ii) daba
«sin muestra evaluable» aunque los datos eran inequívocos: en `e2-cli`, la última muestra (+0,10 s) tenía
`TotalProcesses = 9` y la traza, 9 procesos en el árbol.

Regla agregada, que se suma a la original y no la reemplaza: (ii) se cumple si alguna muestra válida tiene
`TotalProcesses` igual al tamaño del árbol completo de la traza y **ninguna** muestra lo supera. Es suficiente,
porque `TotalProcesses` es monótono y solo cuenta procesos asignados: igualar el árbol entero prueba que cada
proceso del árbol entró al Job, y no superarlo excluye miembros ajenos (que además verifica (iii)). Si no se cumple,
rige la regla original de muestra evaluable.

## D-5 — El chequeo de texto de E3 no reconocía «timed out» (declarado ~18:43, visto `e3-1`)

`e3-1` terminó `fallido` con `"Synthesis timed out after 5s"` (`return_code -1`). El criterio sellado («estado
`fallido` con motivo de timeout») se cumple, pero el código buscaba solo las subcadenas `timeout` o `plazo`. Se
agrega `timed out`. Es un error de implementación del análisis; el criterio no cambia. Antes de la corrección,
`e3-1` daba FAIL con el único motivo «E3 no terminó como fallido por timeout». La contención dio (ii) 9 = 9.
