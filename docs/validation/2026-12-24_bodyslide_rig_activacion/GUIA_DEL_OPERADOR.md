# Guía del operador — prueba final de BodySlide

> **Audiencia:** el propietario. No hace falta saber programar.
>
> **Estado:** la prueba está hecha (2026-12-25). La primera serie dio FAIL en AC-1 y la segunda, con el problema corregido,
> PASS en los seis casos ([RESULTADOS.md](RESULTADOS.md)). Otra sesión la auditó ([informe](AUDITORIA.md)). A pedido del
> propietario, los pasos 2 y 3 los hizo el agente; quedan escritos para quien quiera repetirlos a mano.
>
> **Criterios de la prueba:** [PREREGISTRO.md](PREREGISTRO.md). Si algo no coincide, manda el preregistro.

Qué vas a hacer: abrir MO2 y Sky-Claw de prueba, tocar los botones como cualquier usuario y contar qué dice la
pantalla. La parte técnica la hace un agente en tu PC.

No toca tu Skyrim ni tu MO2 de todos los días: usa la copia de `G:\SkyClaw_Rigs\BodySlide_Rig`.

## Paso 1 — Que el agente prepare todo

Abrí Claude Code en tu PC, en la carpeta de Sky-Claw, y pegá esto:

```text
Prepará el rig de Activación de BodySlide siguiendo
docs/validation/2026-12-24_bodyslide_rig_activacion/PREREGISTRO.md, en la rama claude/lucid-rubin-oypoou.
1. Trabajá en un worktree propio. Verificá que G:\SkyClaw_Rigs\BodySlide_Rig cumple los puntos 2 y 3 y hacé
   copia de ModOrganizer.ini, bridge_config.json y los tres XML de BodySlide.
2. Construí SkyClawApp.exe con scripts/build_controlado.py --profile base y copialo a
   G:\SkyClaw_Rigs\BodySlide_Rig\exe_activacion. Instalá el puente con --mode install-vfs-bridge, con el
   entorno de driver/entorno.cmd. Dejá habilitados y vacíos los dos mods de Sky-Claw: "Sky-Claw BodySlide Output" y
   "Sky-Claw BodySlide Scratch", este arriba de todo en la lista. Con Scratch deshabilitado, MO2 no abre BodySlide.
3. Escribí el config.toml del laboratorio con mo2_root, skyrim_path, bodyslide_exe y first_run = false.
   La clave de IA la pongo yo: decime en qué archivo y en qué línea.
4. Hacé el ensayo en seco (punto 8 del preregistro), con cerrar_mo2.ps1 y una construcción completa. Si un script de
   driver/ falla, corregilo. Después mostrame qué cambió, sellá el preregistro y avisame que puedo empezar.
No mergees nada, no cambies código de sky_claw/ y no toques mi MO2 ni mi Skyrim reales.
```

Cuando te avise, seguí. Dejá esa sesión abierta: toma la evidencia de cada caso y después revisa los archivos.

## Paso 2 — Abrir los programas

Antes, cerrá tu MO2 y tu BodySlide de todos los días: con otro MO2 abierto, el de prueba puede no abrir. Tampoco puede
haber otro Sky-Claw abierto (por ejemplo, el de una prueba de otro agente): usan la misma dirección y verías el ajeno. El
tuyo dice «Perfil MO2: 4C».

**Una sola vez, antes de abrir nada: la clave de IA.** Abrí con el Bloc de notas
`G:\Tests_Agentes\claude\bodyslide-rig-activacion\home\.sky_claw\config.toml` y pegala en la **línea 3**, entre las
comillas de `deepseek_api_key = ""`. Guardá y cerrá. Si tu clave no es de DeepSeek, avisale al agente antes.

Desde el Explorador de Windows, en `G:\SkyClaw_Rigs\BodySlide_Rig\driver`:

1. Doble clic en `1_abrir_mo2.cmd`. Esperá a que MO2 termine de abrir.
2. Doble clic en `2_abrir_skyclaw.cmd`. No abre ninguna ventana: esperá unos 10 segundos.
3. Abrí <http://localhost:8080> en tu navegador.

## Paso 3 — Los seis casos, en este orden

Antes de cada uno decile al agente «voy con AC-…» y esperá su OK. Después contale qué dijo la pantalla.

**Dónde está cada cosa.** En el Panel, bajá hasta la tarjeta **Forjar Cuerpos** y tocá **Elegir y forjar**. Se abre un
recuadro con el grupo, los presets y los botones. Los ganadores (`CBBE NeverNude` y los demás) están **más abajo** de
**Guardar y forjar**: bajá dentro del recuadro para verlos.

| Caso | Qué hacés | Qué tiene que pasar |
|---|---|---|
| **AC-3a** | **Elegir y forjar** → grupo `CBBE` → preset `CBBE Curvy` → **Guardar y forjar** → aprobar. **No** elijas ganador | No construye y te dice qué prendas chocan |
| **AC-1** | Lo mismo, pero antes elegí `CBBE NeverNude` como ganador | Construye (unos 10 segundos) y dice que salió bien |
| **AC-2** | En el chat, con «Modo local» **apagado**: `armá los cuerpos del grupo CBBE con BodySlide`. Te pregunta qué preset usar: contestá `CBBE Curvy` | Te pide permiso, aprobás y construye |
| **AC-4** | Abrí BodySlide desde MO2: elegí `C4-1` en la lista de programas y ejecutalo. **No** uses `calentamiento`, que construye solo. Dejalo abierto y forjá desde la ventana. Cerralo recién cuando el agente te diga que ya tomó la evidencia | No construye y te pide que cierres BodySlide |
| **AC-5** | El agente corre `cerrar_mo2.ps1`. Forjá desde la ventana. MO2 se cierra solo: **es a propósito** | En menos de un minuto avisa que no pudo confirmar cómo terminó |
| **AC-6** | El agente cambia el `BodySlide.exe` de prueba por una copia alterada. Forjá desde la ventana | No construye y dice que ese BodySlide no es uno de los probados |

**Después de AC-5:** cerrá Sky-Claw con el botón **Cerrar Sky-Claw** (a la izquierda), esperá a que el agente copie el registro, y hacé doble clic en
`3_recuperar.cmd`. Son dos pasos y los dos tienen que decir `Codigo de salida: 0`. Volvé a abrir los programas (paso 2) y forjá una vez
más: ahora tiene que salir bien.

## Paso 4 — Cerrar

Decile al agente: «terminamos, restaurá el rig, borrá la clave del config.toml y escribí RESULTADOS.md». Después
abrí **otra sesión** y pedile que audite esos resultados contra el preregistro, sin haber participado.

## Si algo sale distinto

No lo repitas ni lo arregles: decile al agente qué viste. Un caso que falla también sirve. Quiere decir que
BodySlide sigue apagado hasta corregirlo.
