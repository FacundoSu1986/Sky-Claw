# Resultados del rig de Activación de BodySlide

> **Resultado global: FAIL** (2026-12-25). AC-3a dio PASS y AC-1 dio FAIL. La serie se frenó ahí: AC-2, AC-4, AC-5, AC-6 y
> M5 **no se corrieron**. Según el [preregistro](PREREGISTRO.md) §4, la barrera vuelve a `False` y el PR no se mergea.
> Falta la auditoría de otra sesión y la firma del propietario.
>
> **Barrera:** en `main` sigue en `False`. En la rama del PR sigue en `True`, porque con `False` la prueba no se puede
> repetir. Mientras no haya una serie en PASS, el PR no se mergea.

Preregistro sellado `eb20b22f74f0d75039fee0d73a85a6221b25079deb49da71ca9f6a3453712c0f`, en el commit `47f54ba46`. Antes de cada
caso se comprobaron los SHA-256 de §2 y las condiciones de §3: todo coincidía. Los botones los tocó el agente (§4).

| Caso | Resultado | Qué pasó |
|---|---|---|
| **AC-3a** | **PASS** | El mensaje nombra `femalebody` y los siete candidatos. Cero `BodySlide.exe` en 360 muestras (75 s). Mods, `overwrite`, perfil y los tres XML iguales byte a byte |
| **AC-1** | **FAIL** | No construyó nada. MO2 mostró «The designated write target "Sky-Claw BodySlide Scratch" is not enabled» y no lanzó el proceso. Cero `BodySlide.exe` en 861 muestras (3 min) |
| AC-2, AC-4, AC-5, AC-6, M5 | No corridos | AC-2 y AC-5 necesitan que BodySlide se lance, y con el mod deshabilitado no se lanza |

## Qué falló en AC-1

1. Sky-Claw le pide a MO2 que use el mod Scratch como carpeta de escritura. **MO2 2.5.2 no acepta un mod deshabilitado** y
   abre una ventana de error. Es la respuesta a **M1**.
2. La guía de usuario dice que habilitar ese mod «no hace falta». Quien la siga llega al mismo error.
3. El programa probado no lo detecta antes. `_exigir_habilitado` controla el mod de salida; de Scratch,
   `motivo_de_entorno_invalido` solo controlaba que la carpeta existiera. BodySlide es la única herramienta que pasa `overwrite_mod` en producción.
4. Mientras la ventana de MO2 estuvo abierta (unos 90 s), Sky-Claw siguió en «Ejecutando…» sin decir que MO2 esperaba.
5. Al cerrarla, MO2 no devolvió ningún proceso. El puente lo trata como terminalidad desconocida: puso la instancia en
   cuarentena, dejó el journal en `LANZADO` y no restauró `Config.xml` ni `BuildSelection.xml`. No se publicó nada.
6. El mensaje dice «BodySlide se lanzó», y no es cierto. Pide dos comandos de consola para volver a construir.

**Por qué es FAIL y no corrida inválida.** §6.7 habla de MO2 esperando la respuesta de una ventana suya, y acá la hubo. Pero
M1 anota este caso como una falla posible de AC-1, y la causa es una configuración que la guía da por buena. No se aplicó §6.7.

## Recuperación

Con todo cerrado, `vfs-quarantine release` y `confirm-terminal` liberaron la cuarentena y pasaron el journal a `TERMINAL`. El
arranque siguiente restauró los tres XML byte a byte, sin journals pendientes, y el puente reconectó. Quedaron dos límites:

- Los códigos de salida **no se midieron**: el agente usó un script temporal, con el texto de evidencia para AC-1, que los
  perdía. `3_recuperar.cmd` no tiene ese problema. Esto no reemplaza a AC-5.
- La carpeta de la corrida (26 archivos, `out` vacía) seguía en `mo2\.skyclaw\bodyslide` después de recuperar y reabrir.

## Mediciones

- **M1.** No: MO2 rechaza un mod deshabilitado como carpeta de escritura.
- **M2, M3, M4.** Sin dato: BodySlide no llegó a abrirse.
- `archives.txt` del perfil quedó vacío después de AC-1 y al cerrar MO2. Se repuso de la copia.

## Evidencia y estado

En `G:\Tests_Agentes\claude\bodyslide-rig-activacion-serie1\evidencia` (`AC-3a`, `AC-1`, `AC-1-recuperacion`), con índice
`SHA256SUMS.txt`: SHA-256 `d00e926ae595796efc58d96b94f5b606551ac1e994356e68b741ecd1bec04022`. No contiene la clave.

El rig quedó cerrado, con el perfil, los XML y `BodySlide.exe` iguales a la copia, y salida, Scratch y `overwrite` vacíos. No
es el cierre de §7: siguen el `config.toml` con la clave y el `ModOrganizer.ini` de la serie, hasta que el propietario decida.

## Para volver a probar

1. Rechazar antes de lanzar si Scratch no está habilitado. **Corregido** en este PR, sin probar todavía en el rig.
   También se rechaza si la carpeta está escrita con otras mayúsculas. Eso no se midió: sale del código de MO2 2.5.2,
   que compara la carpeta de escritura letra por letra
   ([`organizercore.cpp`, línea 2054](https://github.com/ModOrganizer2/modorganizer/blob/v2.5.2/src/organizercore.cpp#L2054)).
2. Corregir la guía de usuario y el mensaje «BodySlide se lanzó». **Corregido** en este PR.
3. Programa nuevo, ensayo en seco **con una construcción completa** y sello nuevo. Este seco no la tuvo: por eso el problema
   recién apareció en AC-1.
