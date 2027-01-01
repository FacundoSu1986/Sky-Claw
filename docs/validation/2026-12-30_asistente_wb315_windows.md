# Recorrido del asistente de WB315 en el Windows de GitHub

> **Audiencia:** desarrollo y responsables de aceptación.
>
> **Estado de estas corridas:** parcial. MO2, LOOT y Windows son reales. El juego y los mods son de prueba. El [ensayo posterior en una PC](2026-12-31_wb315_asistente_local.md) utilizó archivos reales del juego.
>
> **Fuente canónica:** los registros de las corridas enlazadas abajo.

El recorrido completo de la [guía](../user/wb315.md) terminó bien **dos veces seguidas**, en la [corrida 52870916526](https://github.com/FacundoSu1986/Sky-Claw/actions/runs/52870916526) y en la [52870944727](https://github.com/FacundoSu1986/Sky-Claw/actions/runs/52870944727). Un guion usó la ventana y el Panel como lo haría una persona, con clics y sin comandos.

Se probaron juntas la rama del asistente (`649b89b0`) y la que reconoce las salidas posteriores (`357e2401`). El árbol unido es `b2f46e93f34471d895eb3fd047f6d199010e28df`.

## Qué era real y qué no

| Parte | Cómo se probó |
|---|---|
| Windows | Windows Server 2025, 10.0.26100, en un equipo de GitHub. |
| MO2 2.5.2 | El paquete oficial. SHA-256 `e6376efd87fd5ddd95aee959405e8f067afa526ea6c2c0c5aa03c5108bf4a815`. |
| LOOT 0.29.2 | El paquete oficial. SHA-256 `10685b03a43a77a7644b5c417eb757f6b405425f3c4d9abeaab4faaa967fb6e0`. |
| Auxiliar de WB315 | Lo compiló el asistente en ese equipo. Salió el resultado B, `5042704c130915e55b42d32827cfeab7830461ed789806eb9ea37c1ba955cf86`. |
| `SkyClawApp.exe` | Compilado de ese árbol con **un cambio de laboratorio**: tres huellas de `wb315_copia.py` admiten un BSA de prueba en lugar del de Survival Mode. |
| Skyrim y mods | **De prueba.** Un juego mínimo, dos mods y doce plugins sin contenido de Bethesda. |
| Salidas de Synthesis, TexGen y DynDOLOD | **De prueba.** Son archivos mínimos con los nombres que usan esas etapas. |
| Skyrim, Synthesis, TexGen y DynDOLOD | **No se ejecutaron.** |

## Qué se recorrió

| Parte | Resultado |
|---|---|
| Elegir la copia | La encontró con **Examinar…**. Rechazó la instalación de siempre y una copia incompleta, y dijo qué faltaba. |
| Detener y repetir | Se detuvo durante la descarga y durante la compilación, en dos segundos o menos. No quedaron programas en marcha y el intento siguiente aprovechó las fuentes. |
| Preparar | Terminó en 42 y 62 segundos. La copia quedó lista y otra carpeta reconoció el auxiliar ya compilado. |
| Abrir | El Panel de la copia apareció en el navegador de siempre. MO2 y su puente respondieron. |
| Ordenar y crear | LOOT terminó, MO2 mostró el mismo orden que el disco y el parche quedó construido e inactivo. |
| Activar | Cancelar no cambió nada. Después de aprobar, MO2 encendió el parche al final del orden. |
| Comprobar y reabrir | Las etapas 5 y 6 dieron `COMMITTED_FRESH`, con el mismo SHA-256, generación, operaciones y ganador antes y después de cerrar todo. |
| Salidas posteriores | Reconoció las tres, también al reabrir. Rechazó seis cambios ajenos y un nuevo orden de LOOT sin tocar el parche ni su recibo. |
| Al terminar | La instalación de siempre y los archivos del MO2 original quedaron iguales. |

## Qué se encontró

- **El Panel de la copia abría un navegador vacío.** Está corregido: ahora se abre en el navegador de siempre.
- **La activación quedaba a medias si LOOT no cambiaba el orden.** MO2 completa recién entonces su `archives.txt` y Sky-Claw lo tomaba por un cambio ajeno. Con el código de activación anterior falló en [dos](https://github.com/FacundoSu1986/Sky-Claw/actions/runs/52865157722) de [dos](https://github.com/FacundoSu1986/Sky-Claw/actions/runs/52865175370) corridas. Lo corrige la rama de las salidas posteriores.
- **MO2 a veces cambia de lugar un plugin al sumar `DynDOLOD.esm`.** En una medición sin Sky-Claw pasó en [4 de 18 intentos](https://github.com/FacundoSu1986/Sky-Claw/actions/runs/52869024617). Sky-Claw lo rechaza y dice qué plugin devolver a su lugar.
- **El primer LOOT puede negarse** si MO2 todavía no había guardado su lista en ese perfil. El perfil queda como estaba y el segundo intento pasa. El paso 8 de [Armar la copia](../user/wb315.md#armar-la-copia) lo evita.
- **Volver a ordenar con LOOT después de activar deja esa copia sin poder seguir.** El orden y el parche no cambian, pero Sky-Claw deja de reconocerlo. Hay que preparar otra copia.

## Qué falta

La [validación local del 31 de diciembre](2026-12-31_wb315_asistente_local.md) cubrió las tablas originales de Survival Mode, el ejecutable compilado sin el cambio de laboratorio y las salidas simuladas. Quedan pendientes las salidas reales de Synthesis, TexGen y DynDOLOD, y el comportamiento en el juego.
