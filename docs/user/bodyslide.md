# Armar cuerpos con BodySlide

> **Audiencia:** usuarios de Sky-Claw con Mod Organizer 2.
>
> **Estado:** Implementado. La construcción desde la ventana y desde el agente se
> probó en un rig real el 2026-12-25
> ([resultados](../validation/2026-12-24_bodyslide_rig_activacion/RESULTADOS.md)).
>
> **Fuentes canónicas:** `sky_claw/local/tools/bodyslide_service.py`,
> `sky_claw/local/tools/bodyslide_binarios.py`,
> `sky_claw/local/tools/bodyslide_salida.py`,
> `sky_claw/local/tools/bodyslide_cableado.py` y
> `sky_claw/app/gui/controllers/bodyslide_traba_controller.py`.
>
> **Última verificación:** 2026-12-27 sobre `origin/main` `35450203` más este cambio.

## Preparación, una sola vez

1. **BodySlide and Outfit Studio 6.2.0**, instalado como mod en MO2. Es la única
   versión probada: con otra, Sky-Claw no construye y te lo dice.

   Instalarlo no alcanza: Sky-Claw necesita saber dónde está. Con Sky-Claw cerrado,
   abrí `%USERPROFILE%\.sky_claw\config.toml` con el Bloc de notas, buscá la línea
   que empieza con `bodyslide_exe` y poné tu ruta entre comillas simples. Si no está,
   agregala arriba de todo ([configuración](configuration.md)):

   ```toml
   bodyslide_exe = 'D:\MO2Portable\mods\BodySlide and Outfit Studio\CalienteTools\BodySlide\BodySlide.exe'
   ```

2. **El puente con MO2.** Con MO2 cerrado:

   ```powershell
   .\SkyClawApp.exe --mode install-vfs-bridge --mo2-root "D:\MO2Portable"
   ```

   Si al abrir MO2 Sky-Claw no se conecta, mirá la sección `[pluginBlacklist]`
   de `ModOrganizer.ini`: no tiene que figurar `plugin_python` ni el puente.
3. **Dos mods vacíos en MO2** (clic derecho en la lista → *Create empty mod*),
   con estos nombres exactos, también las mayúsculas:

   | Mod | Para qué | ¿Habilitado? |
   |---|---|---|
   | `Sky-Claw BodySlide Output` | Ahí quedan los cuerpos y la ropa construidos | Sí |
   | `Sky-Claw BodySlide Scratch` | Recibe los archivos sueltos que escribe BodySlide, como su log | Sí |

4. Acomodalos en la lista de MO2: `Sky-Claw BodySlide Scratch` **arriba de todo**,
   para que no tape nada, y `Sky-Claw BodySlide Output` **debajo** de los mods de
   cuerpo y de ropa, para que gane sobre ellos.

## Construir desde la ventana

1. Abrí MO2 y dejalo abierto. Cerrá BodySlide y Outfit Studio.
2. En el Panel, entrá a **Forjar Cuerpos**.
3. Elegí el grupo y el preset.
4. Si dos prendas del grupo escriben la misma malla, elegí cuál gana.
5. Tocá **Guardar y forjar** y aprobá la solicitud.

La elección queda guardada para la próxima vez.

## Construir desde el agente

Pedíselo en el chat, por ejemplo: «armá los cuerpos del grupo CBBE con
BodySlide». Si no le decís qué preset usar, te pregunta, aunque el grupo ya tenga
uno guardado. Pide aprobación antes de construir, salvo en el chat de la ventana
con «Modo local» prendido.

## Qué cuida Sky-Claw

- Construye en una carpeta aparte y pasa el resultado al mod de salida solo si
  está completo. Si algo falla antes, tu mod de salida queda como estaba.
- Deja la configuración de BodySlide como la tenías.
- Solo reemplaza archivos que construyó. **No guardes ni edites nada dentro de
  `Sky-Claw BodySlide Output`:** si encuentra algo que no es suyo, no lo pisa y
  no construye.

## Si no construye

El mensaje dice qué falta. Los más comunes:

| Qué dice | Qué hacer |
|---|---|
| Que cierres BodySlide u Outfit Studio | Cerralos y volvé a intentar |
| Que falta un mod, o que está deshabilitado | Crealo o habilitalo en MO2 (F5 actualiza la lista) |
| Que tu `BodySlide.exe` no es uno de los probados | Instalá la 6.2.0 |
| Que hay un conflicto en el grupo | Elegí qué prenda gana en **Forjar Cuerpos** |
| Que otro mod tapa lo construido | Bajá `Sky-Claw BodySlide Output` en la lista de MO2 |
| Que hay otra copia de la configuración de BodySlide | Mové los archivos que nombra a la carpeta que te indica. Pasa si antes usaste BodySlide a mano: MO2 los deja en su carpeta `overwrite` |
| Nada: sigue en «Ejecutando…» | Mirá la ventana de MO2. Con Steam cerrado pregunta «Launch Steam» y espera: elegí *Continue without starting Steam*. Si nadie contesta, a los 11 minutos y medio Sky-Claw corta y hay que hacer los pasos de abajo |

### Si la construcción se cortó por la mitad

Pasa si Sky-Claw, MO2 o la PC se cierran mientras BodySlide está construyendo. No se
publica nada, y Sky-Claw no vuelve a construir hasta que lo resuelvas:

1. Cerrá Sky-Claw, MO2 y BodySlide, si alguno quedó abierto. Después abrí Sky-Claw.
2. En el Panel, entrá a **Forjar Cuerpos**. Arriba de todo te dice qué pasó.
3. Tocá **Volver a la configuración anterior** y confirmá. Sky-Claw guarda una copia de
   la configuración que quedó y repone la que tenías antes de construir.
4. Si ahí mismo dice que MO2 está en cuarentena, tocá **Liberar cuarentena** y escribí
   qué revisaste en el Administrador de tareas. Eso lo mirás vos, no Sky-Claw.

Ya podés volver a forjar.

El botón del paso 3 aparece solo si Sky-Claw comprueba que la construcción terminó. Si
falta, el mensaje te dice qué cerrar: cerralo y volvé a entrar a **Forjar Cuerpos**.

**Si lo que se cerró fue MO2**, en el paso 4 no hay botón, sino un comando. Copialo,
cerrá Sky-Claw, MO2 y BodySlide, corré el comando y volvé a abrir Sky-Claw.

Todo esto también se puede hacer sin la ventana. Con los tres programas cerrados, y con
tu carpeta de MO2:

```powershell
$que = "Cerre todo; el Administrador de tareas no muestra BodySlide"
.\SkyClawApp.exe --mode vfs-quarantine --mo2-root "D:\MO2Portable" --vfs-quarantine-action release --vfs-evidence $que
.\SkyClawApp.exe --mode bodyslide-recovery --bodyslide-recovery-action confirm-terminal --bodyslide-evidence $que
```

Después abrí Sky-Claw **antes que BodySlide**: al arrancar, restaura sola la
configuración de BodySlide. Para comprobarlo, construí de nuevo: si te dice que hay
una corrida anterior sin recuperar, no la restauró. El mensaje dice qué hacer.

### Si dice que la configuración de BodySlide cambió

Pasa si algo cambió la configuración de BodySlide después de una construcción cortada;
puede alcanzar con abrirlo y cerrarlo. Sky-Claw no pisa ese cambio sin tu permiso y no
vuelve a construir hasta que lo resuelvas:

1. Cerrá BodySlide y Outfit Studio.
2. En el Panel, entrá a **Forjar Cuerpos**. Arriba de todo te dice qué pasó.
3. Tocá **Volver a la configuración anterior** y confirmá.

Sky-Claw guarda una copia de la configuración actual, te dice en qué carpeta y repone la
que tenías antes de construir. Ya podés volver a forjar.

Si el aviso está pero el botón no, seguí lo que dice el mensaje. Lo más común es que la
construcción se haya cortado sin que cerraras Sky-Claw: cerralo, volvé a abrirlo y
entrá de nuevo a **Forjar Cuerpos**.

Si querés recuperar algo de la copia, hacelo a mano desde BodySlide. No reemplaces
`Config.xml` por el de la copia: puede tener carpetas temporales de Sky-Claw.

También se puede sin la ventana. Cerrá Sky-Claw, BodySlide y Outfit Studio, corré esto y
después abrí Sky-Claw **antes que BodySlide**:

```powershell
.\SkyClawApp.exe --mode bodyslide-recovery --bodyslide-recovery-action restore-original --bodyslide-evidence "Cerre BodySlide; quiero la configuracion de antes"
```

### Si dice que una construcción quedó a medias

Pasa si Sky-Claw o la PC se cortan justo cuando está poniendo lo construido en el mod.
Cerrá Sky-Claw, MO2 y el juego, y volvé a abrir Sky-Claw: lo resuelve solo al arrancar.
Si vuelve a decirlo, seguí lo que dice el mensaje.

`Sky-Claw BodySlide Output` vuelve a la versión de antes. Lo que se estaba poniendo no se
borra: queda entero en `.skyclaw\bodyslide\rescate`, al lado de tu carpeta `mods`.

**Si habías cambiado ese mod a mano, tus cambios también están ahí, pero ya no están
activos.** Si probás construir antes de reabrir, el mensaje te da la ruta completa. Si
Sky-Claw ya lo resolvió al abrirse, te lo dice arriba de **Forjar Cuerpos**, con la ruta,
hasta que toques **Entendido** o cierres Sky-Claw. También queda en su registro.
Copiá lo que quieras a un mod tuyo, no a `Sky-Claw BodySlide Output`.
Sky-Claw no vuelve a usar esa carpeta: cuando no la necesites, borrala para liberar espacio.

Para ver si quedó algo a medias, con Sky-Claw cerrado:

```powershell
.\SkyClawApp.exe --mode bodyslide-recovery
```

El detalle está en la [referencia de CLI](../api/cli_ref.md).

## Límites

- La física de los archivos `.tri` no se verifica: el resultado lo avisa.
- Dos grupos que escriben la misma malla no se combinan: el segundo no se publica.
- Si abrís y cerrás BodySlide durante la construcción, Sky-Claw puede no notarlo.
