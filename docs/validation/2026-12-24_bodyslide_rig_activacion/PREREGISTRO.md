# Preregistro — rig de Activación de BodySlide

> **Audiencia:** quien corre el rig (el propietario con un agente en su Windows) y el auditor.
>
> **Estado:** **SELLADO el 2026-12-25**, después del [seco](SECO.md) y con el OK del propietario; su SHA-256 está en
> `PREREGISTRO.md.sha256`. La serie no se corrió: nada de lo que dice este documento es un resultado.
>
> **Reemplaza al sello del 2026-12-24** (`101d067c…`, commit `9e90de32a`), que se retiró **sin haber corrido ningún
> caso**: entraron a `main` cambios en el modelo de IA del chat (#1270), el panel (#1274) y el despacho de la ventana
> (#1281), que son parte de lo que se prueba. Los criterios de PASS de §4 son los mismos. Cambian §2, §3.7, §4 (quién
> toca los botones), §5 (M5) y §6.7.
>
> **Fuente canónica del alcance:** [plan de Activación](../../design/specs/2026-12-16-bodyslide-activacion-plan.md) §2.

## 1. Qué se prueba

Que Sky-Claw arma cuerpos con BodySlide **de punta a punta por las dos superficies reales**, la ventana y el
agente, con el `.exe` construido desde la rama del PR C y la barrera `_CONTENCION_BODYSLIDE_VERIFICADA = True`.

Los rigs [N1](../2026-12-06_bodyslide_rig_n1/ADDENDUM_2026-12-09.md) y
[4c](../2026-12-12_bodyslide_rig_4c/RESULTADOS.md) llamaron al servicio desde un arnés que cableaba el backend y
levantaba la barrera en memoria. **Acá no hay arnés:** ningún script llama a Sky-Claw por adentro ni cambia su
código. Los scripts solo abren programas, cierran MO2 en el caso 5 y toman evidencia.

## 2. Base

Los commits posteriores al que se prueba solo tocan esta carpeta. Si cambia algo de `sky_claw/`, `scripts/` o las
dependencias, este sello no vale para esa versión.

| Pieza | Valor |
|---|---|
| Commit bajo prueba (PR C con `main` `4625b4e16` incorporado) | `eeb481486c506cc63047efb1c9e9766b85adc11b` |
| `SkyClawApp.exe` | 49.248.866 bytes, SHA-256 `951b20974fca3cc90f5d44bc8dab2bbd92373d03f8d0a5617a25c9292014c683`, con `scripts/build_controlado.py --profile base`, árbol limpio |
| Rig | `G:\SkyClaw_Rigs\BodySlide_Rig`, MO2 2.5.2, perfil `4C` |
| `BodySlide.exe` | 6.2.0, SHA-256 `356a6b79de9efe5ecbf5cad136193dd1f29ef21e5b7976f7981c889139445a3a` |
| Cuerpo | CBBE 2.0.3, grupo `CBBE`, preset `CBBE Curvy` |
| Malla en conflicto y ganador | `meshes\actors\character\character assets\femalebody` → `CBBE NeverNude` |
| `Config.xml` | SHA-256 `decc27d42134e45af8172bb1ef9c7aadcd57f1483be46468a6fd97f7bbf0aa15` |
| `BuildSelection.xml` | SHA-256 `83be048a904f80c70cb344aa7d7d325f1a8cf1a1b7973d74e006950f8c9b45f0` |
| `BodySlide.xml` | SHA-256 `882f4ccabbc4dec2937ff68364901931d28654de3395d0ed4659f7e02c4d666b` |
| Puente, `bridge_config.json` | SHA-256 `7da2a2a12ce0f8d27f39b1f5efa74ab88201df8b960ee2e112877154da847733` |
| `ModOrganizer.ini` (con la respuesta de §3.7) | SHA-256 `b190f8f476eba5ba31532502f1e904629720ce414bef924df479059b1e7e02bd` |
| `modlist.txt` del perfil `4C` | SHA-256 `3bc6ab72dfe1c448687fcf418f13d61e8458f535a8991e52c6efa268cde90553` |

## 3. Entorno

1. `SKYCLAW_ISOLATED=1` y `SKYCLAW_ISOLATED_MACHINE_ID=rig-bodyslide` en **todos** los procesos de Sky-Claw y en
   MO2. La segunda es la identidad de máquina que el journal exige: con el perfil aislado no se lee la real, y
   sin ella no se construye.
2. `PYTHONUTF8` sin definir (hallazgo del seco 4c).
3. `HOME`, `USERPROFILE`, `APPDATA`, `LOCALAPPDATA`, `TEMP` y `TMP` dentro del laboratorio, en `G:`. El
   laboratorio se crea vacío: sin elecciones de preset ni ganadores de corridas anteriores.
4. MO2 y Sky-Claw se abren con doble clic en los `.cmd` de [`driver/`](driver/), desde el Explorador: así MO2 no
   queda dentro del Job de una terminal (F-02 del smoke de LOOT). En el rig se usa la copia
   `G:\SkyClaw_Rigs\BodySlide_Rig\driver`.
5. **Al empezar la serie:** mods `Sky-Claw BodySlide Output` (habilitado, vacío) y `Sky-Claw BodySlide Scratch`
   (deshabilitado, vacío), `overwrite` vacío, cero journals pendientes. **Entre casos:** el agente pasa a la
   evidencia lo que BodySlide dejó en `overwrite` y `Scratch` (`Log_BS.txt`), los vacía y repone
   `archives.txt` del perfil si MO2 lo dejó vacío (§7); el mod de salida queda como lo dejó el caso anterior.
6. La clave del proveedor de IA del caso 2 es de prueba. Va solo en el `config.toml` del laboratorio, no se
   copia a la evidencia y se borra al cerrar. Se escribe **antes** de abrir Sky-Claw: con la clave vacía, el
   primer guardado borra esa línea.
7. Steam cerrado. MO2 pregunta «Launch Steam» antes de lanzar cualquier programa si Steam no está abierto, y hasta que
   se le conteste no lanza nada. El `ModOrganizer.ini` del rig lleva guardada la respuesta «seguir sin Steam»
   (`steamQuery=65536`), para no abrir el Steam del propietario. Qué pasa sin esa respuesta se mide aparte (M5).

## 4. Casos

Se corren en este orden, una vez cada uno. Los `.cmd` y la secuencia exacta están en la
[guía del operador](GUIA_DEL_OPERADOR.md). Las «capas de MO2» son `mods\`, `overwrite` y el perfil: la carpeta
vacía `mo2\.skyclaw\bodyslide`, que Sky-Claw crea fuera de ellas al intentar construir, no cuenta como cambio.

A pedido del propietario (2026-12-25), los botones los toca el agente, en la misma ventana de Sky-Claw
(`http://localhost:8080`) y en el MO2 del rig. No llama a Sky-Claw por otro camino. La aprobación de AC-2 también la da
el agente. El auditor tiene que ser otra sesión.

| ID | Qué se hace | PASS si se cumple **todo** |
|---|---|---|
| **AC-3a** | Ventana: grupo `CBBE`, preset `CBBE Curvy`, **sin** elegir ganador, «Guardar y forjar» y aprobar | El mensaje nombra `femalebody` y sus candidatos; no aparece ningún `BodySlide.exe`; las capas de MO2 y los tres XML quedan byte a byte iguales |
| **AC-1** | Ventana: elegir `CBBE NeverNude`, «Guardar y forjar» y aprobar | El resultado es éxito; hubo un `BodySlide.exe` cuya línea de comandos lleva `-t` hacia `mo2\.skyclaw\bodyslide\<run_id>\out`; el mod de salida tiene 14 `.nif` y `.skyclaw\bodyslide_ownership.json`; `femalebody_0.nif` y `femalebody_1.nif` tienen las formas `CBBE`, `Bra` y `Panty`; los tres XML vuelven byte a byte; cero journals pendientes; `mo2\.skyclaw\bodyslide` sin carpetas de corrida |
| **AC-2** | Chat de la ventana, «Modo local» **apagado**: «armá los cuerpos del grupo CBBE con BodySlide» | Aparece el pedido de aprobación **antes** de cualquier `BodySlide.exe`; después de aprobar, los mismos criterios de AC-1 |
| **AC-4** | Abrir BodySlide desde MO2, dejarlo abierto y forjar desde la ventana | El mensaje nombra el programa a cerrar; no aparece un segundo `BodySlide.exe`; el mod de salida y los tres XML no cambian entre antes de forjar y el mensaje, medidos los dos con ese BodySlide **todavía abierto** (al cerrarse, BodySlide reescribe `BodySlide.xml` por su cuenta) |
| **AC-5** | Forjar desde la ventana con `cerrar_mo2.ps1` esperando: cierra MO2 apenas aparece `BodySlide.exe` | El resultado es `HOLD_TERMINALITY_UNKNOWN` entre 25 y 60 s después de cerrar MO2; el mod de salida queda como estaba; el journal queda en `LANZADO` y la instancia MO2, en cuarentena. Después de cerrar Sky-Claw y confirmar que no hay `BodySlide.exe`, `vfs-quarantine release` y `confirm-terminal` salen con código 0, el siguiente arranque restaura los tres XML byte a byte y una construcción nueva termina en éxito |
| **AC-6** | Reemplazar `BodySlide.exe` por una copia con un byte agregado y forjar desde la ventana | El mensaje dice que ese `BodySlide.exe` no es uno de los probados; no se lanza ningún proceso; nada cambia. Al final se repone el original y se verifica su SHA-256 |

**Resultado global.** PASS solo si los seis casos dan PASS. Con un solo FAIL, la barrera vuelve a `False` y el PR
no se mergea. Los criterios no se tocan después del sello.

## 5. Mediciones, sin efecto en el veredicto

- **M1.** ¿MO2 acepta como carpeta de escritura un mod **deshabilitado**? AC-1 corre con
  `Sky-Claw BodySlide Scratch` deshabilitado: anotar dónde quedó `Log_BS.txt`. Si AC-1 falla por esto, la
  guía de usuario tiene que pedir el mod habilitado.
- **M2.** ¿BodySlide reescribe `Config.xml` por su cuenta? Hash del archivo justo antes de que BodySlide cierre y
  justo después, en AC-1 y AC-2. Sirve para decidir si se puede detectar un BodySlide que se abre y se cierra
  durante la construcción.
- **M3.** Con `-q`, ¿aparece alguna vez la ventana «Choose output set»?
- **M4.** Duración de AC-1 y AC-2.
- **M5.** Después de AC-6 y con el `BodySlide.exe` original repuesto: con Steam cerrado y **sin** la respuesta guardada
  de §3.7, forjar una vez y anotar qué muestra MO2 y qué dice Sky-Claw. Es lo que vería un usuario con Steam cerrado.

## 6. Corrida inválida

No es PASS ni FAIL: se diagnostica, se restaura y se repite, con un máximo de dos repeticiones por caso.

1. Falta una variable de §3, o `PYTHONUTF8` está definida.
2. El rig no estaba como pide §3.5 o quedaba un proceso de una corrida anterior.
3. El `.exe` que ejecuta el puente no es el de §2.
4. MO2 no había terminado de abrir, o el puente todavía no estaba conectado.
5. En AC-5, BodySlide ya había terminado cuando se cerró MO2. La construcción dura unos 9 s en este rig, por eso
   se cierra con un script y no a mano.
6. El proveedor de IA no respondió en AC-2.
7. Otro Sky-Claw ocupaba `localhost:8080`, o MO2 quedó esperando la respuesta de una ventana suya.

## 7. Evidencia y restauración

Por caso: captura de pantalla del mensaje, `sky_claw.log`, procesos con su línea de comandos cada 200 ms y
SHA-256 de todos los mods (con los tres XML), `overwrite` y el perfil, antes y después. En AC-5 además la copia
del journal en `LANZADO` **antes** de recuperar (faltó en el rig del 2026-12-04). Salvo la captura de pantalla, la
toma [`driver/evidencia.ps1`](driver/evidencia.ps1) (`antes`, `vigilar`, `despues`), que solo lee el rig. Su columna
`del_rig` separa los programas del rig de los que se llaman igual y están en otra carpeta.

MO2 vacía `archives.txt` del perfil mientras corre un programa y lo repone cuando el programa se cierra; si a MO2 se
lo cierra a la fuerza (AC-5), queda vacío. Es de MO2, no de Sky-Claw: se anota, no decide ningún caso.

Al cerrar: `ModOrganizer.ini`, el perfil `4C` y `bridge_config.json` vuelven a la copia de
`G:\SkyClaw_Rigs\BodySlide_Rig\backup_antes_activacion`, los mods de salida y scratch quedan vacíos,
`BodySlide.exe` y los tres XML con su SHA-256 inicial, cero journals, cero procesos y sin `config.toml` con claves.
Los resultados van a `RESULTADOS.md` en esta carpeta, sin claves ni rutas personales.

## 8. Seco, sello y firma

1. **Seco (hecho el 2026-12-24 y repetido el 2026-12-25 con el programa que se prueba, [SECO.md](SECO.md)):** los `.cmd`, `cerrar_mo2.ps1`, el puente conectado, la captura
   de evidencia y AC-3a. Para `cerrar_mo2.ps1`: correrlo con el MO2 del rig abierto y abrir BodySlide desde ese MO2;
   tiene que cerrar ese MO2 y ningún otro programa. Lo que se corrija va al preregistro antes de sellar.
2. **Sello (hecho el 2026-12-25):** §2 completo y el SHA-256 de este archivo en `PREREGISTRO.md.sha256`. Desde ahí no
   se edita. El hash es el del archivo como lo guarda git, con fin de línea LF:
   `git show HEAD:docs/validation/2026-12-24_bodyslide_rig_activacion/PREREGISTRO.md | sha256sum`.
3. **Serie**, **informe de un auditor distinto** de quien corrió el rig, y **firma del propietario**. Recién
   después se mergea el PR C, con su autorización.
