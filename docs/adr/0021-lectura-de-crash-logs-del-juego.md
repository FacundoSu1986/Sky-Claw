# ADR 0021 — Lectura de los crash logs de Skyrim

**Fecha:** 2026-12-23
**Estado:** Aceptada el 2026-12-23 por el operador en sesión («Si autorizo», sobre el diseño de la tool de
diagnóstico de crashes y su PR-1). Están implementadas la lectura, la correlación con MO2, el diagnóstico
(`sky_claw/local/crash_juego/`) y su conexión con la ventana y el chat. Las pruebas en el disco y la remediación van en
PRs aparte.
**Enmienda (2026-12-24):** logs dañados (issue #1261). Cambian §2.1, §2.2, §2.3, §2.6 y lo que queda sin confirmar.
**Enmienda (2026-12-24):** correlación con MO2. Agrega §2.10 y dos límites.
**Enmienda (2026-12-24):** diagnóstico. Agrega §2.11 y §2.12, y suma las DLL a la comparación de §2.10.
**Enmienda (2026-12-25):** la ventana y el chat. Agrega §2.13.
**Enmienda (2026-12-27):** Trainwreck no lista los plugins. Agrega §2.14 y cambian §2.1, §2.3, §2.11, §2.12, la evidencia
de su formato y lo que queda sin confirmar.
**Enmienda (2026-12-27):** crashes al cargar un script. Agrega §2.15 y la causa `script` en §2.12.
**Base:** `origin/main` `981acf5f`.
**Rama:** `claude/optimistic-fermi-58rn08`

## 1. Contexto

Cuando Skyrim se cierra solo, lo único que explica qué pasó es el log que deja un mod: Crash Logger,
Trainwreck o .NET Script Framework. Sky-Claw no leía ninguno, así que el agente solo podía opinar sobre
lo que el usuario le pegara en el chat.

Esos logs tienen tres problemas para quien los lee con un programa:

- **No hay especificación.** Cada logger escribe a su manera y agrega secciones en cada versión.
- **Pueden estar cortados.** Se escriben mientras el proceso se muere.
- **El texto lo eligen terceros.** Los nombres de objetos, plugins y DLL los decide cada mod.

Además están en `Documentos\My Games\…`, fuera de MO2. `path_resolver.py` ya advertía que derivar esa
carpeta exige un ADR, porque Documentos puede estar redirigida y el nombre depende de la edición del juego.

No confundir con `~/.sky_claw/logs/crash.log`, que es el registro de errores **de Sky-Claw**. Por eso el
paquete se llama `crash_juego`.

## 2. Decisión

### 2.1 Un log se lee entero, o se dice por qué no

La lectura es determinista y sin LLM. Devuelve lo que se pudo leer y, si no alcanza para diagnosticar, un
motivo de una lista cerrada:

| Motivo | Cuándo |
| --- | --- |
| `ilegible` | No existe, es una carpeta o un enlace, o Windows no deja leerlo |
| `vacio` | Sin contenido, o lleno de nulos |
| `demasiado_grande` | Más de 16 MB o de 250.000 líneas |
| `en_escritura` | Cambió mientras se leía |
| `formato_desconocido` | No es de un logger soportado, no dice qué falló, tiene más de un crash o la numeración de plugins no cierra |
| `truncado` | Lo último que escribe el logger falta, tiene un renglón roto o no cierra con lo demás que dice el log: la lista de plugins (§2.3) o, en Trainwreck, la de DLL (§2.14) |

Si alcanza, pero algo quedó afuera, la lectura lo avisa: que un dato no figure no prueba que no estaba. Pasa con una línea
demasiado larga, con un renglón que no se entiende y con los nulos que deja un corte de luz donde no se llegó a escribir.

### 2.2 El formato se decide por la cabecera

El nombre del archivo lo cambia cualquiera. Se exige que la cabecera diga qué logger escribió, qué versión de
Skyrim SE o AE corría y qué falló. Sin eso no hay interpretación: Trainwreck también escribe logs de Starfield, y
Crash Logger también guarda volcados de hilos a pedido, sin que haya habido un crash.

La cabecera es lo que está antes de la primera sección, hasta 40 líneas. Más abajo hay textos de la memoria, que
pueden decir cualquier cosa: también que son otro crash o de otro logger.

Las tres cosas tienen que salir del mismo log. Si alguna aparece repetida, en el archivo hay más de un crash, aunque
del primero haya quedado un solo renglón, y no se interpreta ninguno. Hay un caso que no se distingue: si de un log de
Crash Logger queda solo la línea `CRASH TIME:`, entera, y le sigue otro que no la escribe, el conjunto es igual a un
log sano y da la hora del primero.

El nombre sí se usa para **no perder** un crash: un archivo vacío o ilegible con nombre de crash log figura
en la lista. Saltearlo haría pasar por «el último crash» a uno anterior.

### 2.3 La lista de plugins es la prueba de que el log está entero

Vale para Crash Logger y .NET Script Framework; Trainwreck no la trae y tiene su propia prueba (§2.14). Cada formato declara cuál es
la suya en `lo_ultimo`, y `tests/test_crash_juego_formatos.py` los enumera: uno nuevo que no lo diga rompe el test.

Es lo último que se escribe. Si el log declara un total, tiene que coincidir con lo leído, y la numeración
tiene que ser correlativa. Con un renglón de menos, todos los FormID siguientes apuntarían a otro mod. Se numera en
hexadecimal o en decimal, pero todos igual: mezclando las dos, `[F]` y `[16]` parecerían seguidos aunque falten seis.
Los plugins comunes y los light se numeran aparte.

Además, cada renglón se tiene que entender entero, también el encabezado y el del total. Un renglón roto no pasa aunque
la cuenta cierre: es un plugin que el juego tenía cargado, así que la cuenta está mal.

Las versiones que no declaran un total solo permiten comprobar que cada renglón termine en un plugin, que esté al
menos `Skyrim.esm` y que la numeración cierre. Hay tres faltantes que no se ven acá: un corte justo al final de una
línea; otro dentro de un nombre como `Parche.esp - Otro.esp`, justo después del primer `.esp`; y los seis plugins de
`[A]` a `[F]`, si después quedan hasta diez, porque lo que queda es igual a una lista en decimal. Los detecta la
comparación con el perfil activo, que es parte de la correlación con MO2.

### 2.4 Lo que no se conoce se saltea

Una sección desconocida se descarta completa, hasta la siguiente. Así una versión nueva del logger no
ensucia lo que sí se sabe leer.

### 2.5 Cada dato queda con su objeto

Debajo de un objeto, el log también describe los que cuelgan de él: una referencia y su objeto base, una malla y su
dueño. Mezclarlos culparía a un mod por el objeto de otro. Por eso el FormID, la clase y los plugins salen siempre de
la misma descripción, y el objeto de abajo figura aparte con lo suyo.

La única que toma datos de otro es una malla, porque no tiene FormID: los toma todos de su dueño, que es el que tiene
más cerca. Se la reconoce por cómo empieza su clase: `Ni` o `BS`, del motor gráfico, y `bhk` o `hk`, de la física. Un
personaje sí tiene FormID. Si el log no lo dice, queda sin él, y la malla que cuelga de él también: lo que sigue abajo
es su objeto base, que figura aparte.

Un FormID es de un solo objeto. Lo que el log diga de él en distintas partes se junta, aunque lo llame de otra manera.

De quién es cada dato lo dice la sangría o, en .NET Script Framework, el paréntesis. Un dato que no se sabe de quién
es, o un renglón que no se entiende, no se le adjudica a ninguno, y la lectura avisa que quedó evidencia afuera.

### 2.6 La hora de la última partida sale de la cabecera de SKSE

`skse64.log` guarda en su primera línea la hora de arranque como `FILETIME` de Windows, que por definición es UTC.
No encontré dónde esté documentado: se dedujo de doce cabeceras publicadas. Todas dan una fecha posible, entre 2018
y 2026, y cada versión del juego aparece después que la anterior.

Se usa ese dato y no la fecha del archivo. Tampoco hace falta suponer que SKSE lo reescribe en cada arranque: si
hay varias corridas, vale la última. Si su cabecera está cortada, no se entiende o no da una hora posible, no hay
sesión: contestar con la anterior sería decir cuándo arrancó otra partida.

Un corte de luz puede dejar dos corridas en un mismo renglón, con nulos en el medio. Lo que sigue a los nulos se lee
aparte, y lo que le falta a una corrida no se avisa en la otra. Si nada las separa, no se contesta con ninguna de las dos.

De cada DLL queda la frase de SKSE, tal cual. Que no la haya aceptado no alcanza para culparla:
`does not appear to be an SKSE plugin` quiere decir que no usa SKSE, y Windows puede haberla cargado igual. Un renglón
roto no se da por un rechazo: la DLL no figura, y la lectura avisa que falta algo. Lo mismo el último, si no termina en
un salto de línea: quedó a medio escribir.

SKSE anuncia cada DLL y después dice qué pasó con ella. Si el log termina antes, le falta el final. Si no nombra ninguna,
puede ser eso o que el juego se haya abierto sin los mods: no se distingue, y también se avisa. Un solo corte no se nota:
justo después de un renglón que dice qué pasó con una DLL.

### 2.7 El texto del log no es confiable

Los modelos guardan nombres y rutas **crudos**, porque la correlación los compara letra por letra. Quien los
muestre o se los mande a un LLM los pasa antes por `sanitize_for_prompt`. Las rutas quedan relativas a `Data`; de
una que suba con `..`, o que esté en otra carpeta del disco, queda solo el nombre del archivo. Las repeticiones de
las expresiones regulares tienen tope, para que un nombre armado a propósito no cuelgue al lector.

### 2.8 Diagnosticar no puede escribir

Ningún módulo del paquete cambia nada en el disco. No es una recomendación:
`tests/test_crash_juego_solo_lectura.py` enumera qué importa cada módulo y qué usa de `os`, y falla ante cualquier
agregado y ante cualquier llamada que escriba.

### 2.9 De `My Games` solo se lee

La carpeta se resuelve por la identidad que da Windows (`app/security/known_folders`) y no armando el
nombre a mano. Con el perfil aislado no se busca. Ese permiso vale solo para leer logs: no cambia la política de
`DYNDLOD_INI_DIR`, que sigue exigiendo una carpeta declarada por el operador.

### 2.10 De qué mod es cada cosa

El log nombra DLL, plugins y archivos; el usuario instala mods. Se responde mirando el disco con la prioridad de MO2:
`overwrite`, los mods activados de mayor a menor y la carpeta del juego. Quién está activado lo dicen los lectores que
ya usa el resto del repo. Además del que gana se informan los que tapa: si se apaga el primero, el juego pasa a usar el
siguiente.

- **El texto del log no arma rutas.** Solo elige entre nombres que ya están en el disco, así que un nombre con `..` o
  con una carpeta no lleva a ningún lado.
- **«No lo tiene» no es «no lo pude mirar».** Un enlace, una carpeta que Windows no deja abrir o una `overwrite` que no
  está donde debería se informan aparte, estén donde estén: también pueden ser los que sigan cuando se apague el primero.
- **Un pedazo de ruta no se busca.** `skeleton.nif` está en cientos de mods.
- **Un mod apagado se nombra** solo si no lo tiene nadie más. Suele ser el que el usuario ya apagó después del crash.

De qué plugin es un objeto lo dice el FormID, con la numeración del propio log y no con la del perfil, que pudo cambiar.
Los que empiezan con `FF` se crearon durante la partida y no son de ninguno.

También se comparan los plugins del log con los que el juego cargaría ahora, que son los activados que están en el disco.
Si difieren, el perfil cambió, es otro o al log le faltan renglones.

- `plugins.txt` solo no alcanza: si un mod se apaga desde afuera de MO2, su plugin sigue figurando como activado.
- Los masters oficiales y los que declara `Skyrim.ccc` cuentan como activados aunque MO2 no los escriba ahí. Los demás
  que estén en la carpeta del juego, no: que estén no quiere decir que se carguen.
- Si no se pudo mirar en todos lados, no se dice que falte ninguno.
- Si el log no tiene ninguno, el juego se cerró al arrancar, antes de cargarlos, y no hay con qué comparar.
- De las DLL de SKSE solo se mira si alguna ya no está. Muchos mods son nada más que eso, y apagarlos no cambia los plugins.

### 2.11 Un crash viejo no explica lo de recién

Se diagnostica el último crash log de todas las carpetas donde escribe un logger, o el que se pida. Vale solo si:

1. se leyó entero (§2.1);
2. la fecha que escribió el logger, adentro o en el nombre, es la del archivo. Se toleran cinco minutos, y que esté en
   hora local o en UTC, porque ninguno lo aclara. Sin fecha no se sabe de cuándo es;
3. SKSE no arrancó después de esa fecha. Si arrancó, hubo otra partida, y pudo cerrarse por otra cosa sin dejar log. No se
   compara con la hora del archivo, que puede terminar de escribirse con el juego ya abierto otra vez;
4. el perfil tiene activado lo mismo que el juego tenía cargado. No todos los logs listan las DLL de SKSE: alcanza con
   que la que falló, o una de la pila, esté ahora solo en un mod apagado. Trainwreck lista las DLL pero no los plugins: de esos
   no se puede comprobar nada, y la respuesta lo dice (§2.14).

Si algo de eso falla, la respuesta es `INCONCLUSIVE`: dice el motivo y dónde se cerró, tal como está en el log, y no
señala a nadie. Si una carpeta no se puede mirar tampoco se contesta, porque el último podría estar ahí. Si lo que
falta es `skse64.log`, no hay nada en contra pero tampoco cómo comprobarlo: no se pasa de `LOW`. Lo mismo si el de alguna
edición está pero no se puede leer, porque la última partida pudo ser esa.

### 2.12 Dónde falló es un dato; lo demás, una pista

| Qué dice el log | Causa | Confianza |
| --- | --- | --- |
| Falló una DLL que trae un solo mod activado | `dll_de_un_mod` | `MEDIUM` |
| La traen varios, o quedó algún mod sin revisar | `dll_de_un_mod` | `LOW` |
| Falló una DLL que está en `overwrite` o en la carpeta del juego | `fuera_de_los_mods` | `MEDIUM` |
| Falló una que no se encuentra (Windows, el driver) y ningún mod la llamó | `fuera_de_los_mods` | `LOW` |
| Lo mismo, pero quedó algún mod sin revisar: puede ser de ese | ninguna | `INCONCLUSIVE` |
| Falló `SkyrimSE.exe` en un lugar conocido por la falta de memoria | `memoria` | `MEDIUM` |
| Falló el juego o Windows mientras cargaba un script de un mod (§2.15) | `script` | `LOW` |
| Falló el juego o Windows, con una DLL de un mod en la pila | `mod_en_la_pila` | `LOW` |
| Falló el juego, y usaba un objeto o un archivo de un mod | `en_uso` | `LOW` |

Se prueban en ese orden, salvo el script y la DLL de la pila, que se miran juntos. Si las pistas llevan a más de un mod no se
elige ninguno: es `INCONCLUSIVE`, con hasta cinco nombrados y cuántos son en total.

Toda respuesta que no llega a `MEDIUM` dice, además, por qué el culpable podría ser otro: que al log le falta una parte,
que algún mod no se pudo revisar, que el log no lista los plugins, o que el juego usaba archivos que ahora solo están en mods
apagados. Esto último no
prueba que el perfil cambió, porque pudo leerlos de un `.bsa`, así que se cuenta y no se acusa a nadie.

No son pistas el jugador ni el mundo de Skyrim, que están en casi todos los crashes, ni los objetos que vienen con el
juego: los de los masters oficiales y los del contenido de Creation Club.

`HIGH` queda para cuando haya, además, una prueba en el disco que no dependa del log. Todavía ninguna regla llega.

Cada respuesta dice qué probar, y ningún consejo puede empeorar las cosas:

- De la carpeta de Skyrim no se manda a sacar nada que pueda ser del juego. Sin `steam_api64.dll` ni siquiera abre.
- Tampoco se manda a verificar los archivos en Steam: a quien volvió a la 1.5.97 le actualiza el juego y le rompe los mods.
- Al desactivar un mod se avisa que otro lo puede necesitar, y que no se guarde encima de la partida.

Las firmas conocidas están congeladas en un test. Cada una vale para una sola versión del juego, porque la misma función
tiene otro offset en cada una, y agregar otra exige su fuente en §3.

### 2.13 La ventana y el chat contestan lo mismo

`diagnosticar_crash_de_la_sesion` es la única puerta al diagnóstico. La llaman la tarjeta «¿Por qué se cerró Skyrim?» del
Panel y la tool `diagnosticar_crash` del agente, así que no pueden diferir ni en el perfil, que es el de la sesión.
`tests/test_crash_juego_superficies_invariant.py` enumera quién llama a cada función: un tercer llamador lo rompe.

- **No pide permiso**, porque no cambia nada (§2.8).
- **Al modelo le llega saneado y acotado.** Si no entra, se pierden primero los otros crashes y después la evidencia; el
  veredicto, el motivo y qué probar van siempre. `truncado` avisa que faltó algo.
- **Si no se sabe dónde está MO2 o Skyrim, lo dice** y explica cómo configurarlo, sin repetir el texto del error, que trae rutas.

### 2.14 Trainwreck no dice qué plugins había, y no por eso está cortado

Trainwreck 1.4.0 termina en `SCRIPT EXTENDER PLUGINS:`, la lista de las DLL de SKSE, y nunca escribe la de plugins. Exigírsela daba
por cortados todos sus logs: 14 de 14 en la PC del operador. Por eso la prueba de que el log está entero es esa otra lista. No dice
cuántas DLL son, pero se la puede comparar con lo demás del mismo log. Tiene que cumplir todo esto:

1. Cada renglón, con nombre y versión, dice lo mismo que `MODULES`. Uno a medio escribir, o dos pegados, no coinciden.
2. Después no hay nada: ni el principio de otro renglón, ni los nulos que deja un corte de luz.
3. Figura `trainwreck.dll`, que seguro estaba cargada. La lista va en orden alfabético, así que hasta ahí no falta nada.
4. Las versiones van en una columna que deja lugar justo para el nombre más largo. Si sobra lugar, ese nombre falta. Con nombres
   que no son ASCII no se mira, porque no se sabe cuántas letras contó el logger.

Queda un corte que el log solo no deja ver: justo al final de un renglón de los que van después de `trainwreck.dll`. Lo delata el
perfil. Si `MODULES` nombra una DLL que iría más abajo y es de un mod, el juego la tenía cargada y el log no llegó a anotarla: es
`truncado`. Solo cuentan las que terminan en `.dll` en minúsculas, que son las que Trainwreck anota: `DynDOLOD.DLL` no figura
nunca, aunque esté cargada. Si además ese mod ya no está en el disco, o no se pudo revisar, el corte no se nota; lo que se pierde
son nombres de DLL del final de la lista, porque la excepción, la pila y los módulos van antes.

Con el log entero se contesta con lo que trae: dónde falló, la pila de llamadas y los archivos que nombra la memoria. De los plugins
no se afirma nada. `CrashLog.plugins` es `None`, que no es lo mismo que una lista vacía («el juego se cerró antes de cargarlos»):

- Si falló una DLL de un mod, la confianza es la de siempre, porque eso no depende de los plugins. El detalle técnico avisa que
  no se sabe si cambiaron.
- En cualquier otro caso el resumen dice que el culpable puede ser un plugin y que Trainwreck no los anota, y la guía recomienda
  Crash Logger, que sí.

La lista trae también a `skse64_1_6_1170.dll`. No cuenta como plugin de SKSE: es SKSE, y puede estar en la pila de llamadas sin tener la culpa.

### 2.15 Si se cerró al cargar un script, los nombres están en la memoria

Skyrim lee los scripts con `BSScript::CompiledScriptLoader` y los une a los que usan con `BSScript::LinkerProcessor`. Si alguno de los
dos está en los registros, en la pila o entre los objetos relevantes, el crash fue mientras hacía eso. Falla su propio código, así que
sin esto la respuesta era que el log no señala a nadie. Pero los textos de al lado, `(char*)`, nombran al script: suelto
(`ejemplo_faro`) o con el archivo del que salió (`Ejemplo_Faro.psc`).

- **Se busca `Scripts/<nombre>.pex` en el perfil**, y el sospechoso es el mod del que lo lee el juego. Es una pista: `LOW`.
- **Fuera del cargador esos textos no se miran.** La máquina de scripts está en la pila de muchos crashes que no tienen que ver.
- **No se culpa a nadie** si ninguno de los nombres es de un mod. Si son de mods distintos, tampoco: es un empate, como cualquier otro.
  Una DLL de otro mod en la pila también empata, porque elegir una de las dos cosas sería esconder la otra.
- **No cuentan los scripts que trae el juego o SKSE**, como `Actor` o `Quest`: los usan todos los demás, así que aparecen siempre. Los de
  SKSE suelen instalarse como un mod más, y a ese mod lo delata `skse.pex`. Vale aunque otro mod traiga su versión de uno de ellos.
- **Los que vienen dentro de un `.bsa` no se ven.** Si el log nombra un script con su extensión y no está suelto, el detalle lo dice con
  el nombre, para poder buscarlo a mano. Una palabra suelta no se cita: puede ser cualquier cosa.
- **Lo que además estaba en uso se cuenta y no se acusa.** Estar cerca no explica un script que no se pudo cargar.

De `C:\Users\…\Ejemplo_Faro.psc` queda solo el nombre: la carpeta es la de quien compiló el script y lleva su usuario de Windows.

## 3. Evidencia de los formatos

Las formas salen de logs que usuarios publicaron. No se leyó el código de ningún logger: esto es lo que se ve en
los logs, no una especificación. Las fixtures de `tests/fixtures/crash_juego/` son sintéticas y sus mods no existen.

| Qué | Dónde se vio |
| --- | --- |
| Cabecera de Crash Logger, excepción y módulo con offset | [tTzCSQEW](https://pastebin.com/tTzCSQEW) (1.15) |
| `CRASH TIME:` como primera línea | [5M0DNpsQ](https://pastebin.com/5M0DNpsQ) |
| Orden de las secciones, con los plugins al final | [guía de Steam](https://steamcommunity.com/sharedfiles/filedetails/?id=3243076806) |
| Marcos de la pila con `[P]` | [eTG5dDwi](https://pastebin.com/eTG5dDwi) |
| Propiedades de un objeto (`FormID`, `File`, `Modified by`) | [2GexqTZr](https://pastebin.com/2GexqTZr), [eLYCT0iF](https://pastebin.com/eLYCT0iF) |
| `Light: 55 Regular: 63 Total: 118` | [SPmzyuri](https://pastebin.com/SPmzyuri) |
| Índices de los plugins | [gVsudYmn](https://pastebin.com/gVsudYmn) |
| Trainwreck 1.4.0, de punta a punta: secciones, pila (`[0 ]`), `RAM:`, `MODULES` y `SCRIPT EXTENDER PLUGINS`, sin plugins | [A8pftfur](https://pastebin.com/A8pftfur), [7h9b0qr9](https://pastebin.com/7h9b0qr9) (1.5.97), [X22zr9V0](https://pastebin.com/X22zr9V0) (1.6.640), [211SQ052](https://pastebin.com/211SQ052), [QUzC8SHG](https://pastebin.com/QUzC8SHG) (1.6.1130), [9Miqu9GR](https://pastebin.com/9Miqu9GR), [1CRbfA4E](https://pastebin.com/1CRbfA4E), [W6TyGH8Q](https://pastebin.com/W6TyGH8Q), [zMSRucqZ](https://pastebin.com/zMSRucqZ) (1.6.1170) |
| Trainwreck: `DynDOLOD.DLL` cargada y sin listar; una DLL con `Version:` en blanco | [QUzC8SHG](https://pastebin.com/QUzC8SHG); [A8pftfur](https://pastebin.com/A8pftfur) |
| .NET Script Framework: cabecera, objetos y `Game plugins (903)` | [vh5y4rNm](https://pastebin.com/vh5y4rNm), [Z41aGBrN](https://pastebin.com/Z41aGBrN) |
| .NET Script Framework: plugins light (`[FE 01C]`) | [foro de Nexus](https://forums.nexusmods.com/topic/10507268-help-reading-crash-log/) |
| `skse64.log`: cabecera y estado de cada DLL | [LSMU2iXD](https://pastebin.com/LSMU2iXD), [cH5GFz5e](https://pastebin.com/cH5GFz5e) |
| `skse64.log`: la versión del juego empaquetada (`01050170`) junto a la legible (`1.5.23.0`) | [mhnJX0qW](https://pastebin.com/mhnJX0qW) |
| `skse64.log`: `does not appear to be an SKSE plugin`, y por qué no es una falla | [Nexus 31146](https://www.nexusmods.com/skyrimspecialedition/mods/31146) |
| Volcado de hilos de Crash Logger | [Nexus 59818](https://www.nexusmods.com/skyrimspecialedition/mods/59818) |
| `SkyrimSE.exe+D6DDDA` en 1.5.97: falta de memoria | [Nolvus](https://www.nolvus.net/catalog/crashlog), [Wildlander](https://wiki.wildlandermod.com/01Support/CTDs/) |
| Dónde escribe cada logger | Crash Logger: [Nexus 59818](https://www.nexusmods.com/skyrimspecialedition/mods/59818). Trainwreck: [Nexus 106440](https://nexusmods.com/skyrimspecialedition/mods/106440). .NET Script Framework con MO2: [Nexus 199712](https://www.nexusmods.com/skyrimspecialedition/mods/199712?tab=description) |

En esos nueve logs de Trainwreck, los 390 renglones de la lista de DLL coinciden en nombre y versión con `MODULES`, van en orden, están
en la misma columna y ninguno falta. Cortados en cada renglón, y letra por letra en el final, solo pasan los cortes que dice §2.14.

**Sin confirmar.** De Crash Logger y .NET Script Framework solo se pudieron leer extractos y no los archivos enteros:

- La sangría exacta de cada sección. Sin ella, el lector reconoce las secciones pero no de qué objeto es cada dato, y
  lo avisa.
- Cómo nombran Trainwreck y .NET Script Framework a los dos objetos del cargador de scripts. El caso visto es de Crash Logger 1.25, un
  log del operador que no se publica. Se espera que igual, porque a otros de la misma familia, como
  `(BSScript::Internal::VirtualMachine*)`, Trainwreck los nombra así. Si no, la respuesta es la de antes. En los nueve logs de
  Trainwreck no figura ninguno de los dos, ni siquiera en los que tienen la máquina de scripts por toda la pila.
- Si otra versión de Trainwreck escribe distinto. Todos los logs vistos son de la 1.4.0; uno con otra forma sale `truncado`.
- Cómo se numeran los plugins comunes a partir del décimo. Se acepta hexadecimal o decimal, pero no las dos.
- El nombre de las secciones que Crash Logger agregó desde la 1.26, entre ellas la de los últimos modelos
  pedidos. Hoy se saltean, y sería la evidencia más directa de una malla dañada.
- Que la hora de `skse64.log` sea UTC y no la local. Importa al compararla con la del crash, que no dice su zona.
- Si `init complete` va siempre después de la última DLL. Entonces, que falte delataría también el corte que hoy se
  escapa.

Dos o tres logs reales de esos dos loggers alcanzan para cerrarlo.

## 4. Alternativas descartadas

- **Que el LLM lea el log crudo.** Un log pesa cientos de KB, y su texto lo escriben los mods.
- **Decidir por la fecha del archivo.** Copiarlo, sincronizarlo o restaurarlo la cambia.
- **Usar `Papyrus.0.log`.** Registra scripts, no crashes: casi siempre tiene errores que no cerraron el juego.
- **Sacarle a Trainwreck la exigencia de los plugins y nada más.** Un log cortado pasaría por entero, y la respuesta diría que
  Skyrim se cerró antes de cargar los plugins.
- **Leer lo que se pueda de un log cortado y diagnosticar igual.** El dato que falta es, justamente, el que
  dice de qué mod es cada objeto.

## 5. Límites

- Skyrim VR queda para después: cambian las carpetas, los offsets y SKSE. Sus logs salen
  `formato_desconocido`. `skse64.log` de VR sí se reconoce, para poder decirlo.
- «Crash Log SE» tiene otro formato y no está soportado.
- Los cierres sin excepción (congelamientos, cargas infinitas) no dejan crash log.
- Lo que está dentro de un `.bsa` no se atribuye a ningún mod: solo se miran archivos sueltos.
- El log guarda los nombres en el idioma de Windows. Un plugin con acentos en el nombre puede no encontrarse.
- `CrashLogger.ini` puede mandar los logs a otra carpeta. Ahí no se busca: se contesta que no hay ninguno, o que el último
  no es de la última partida.
- Lo que Root Builder copia al juego al abrirlo, y saca al cerrarlo, figura como que no se encuentra. Puede ser SKSE o ENB.
- Falta probarlo en una PC con Windows, MO2 y logs reales.
