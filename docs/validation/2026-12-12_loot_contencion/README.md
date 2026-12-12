# Rig de contención de LOOT brokered — paquete preparado

Este paquete mide si `LOOT.exe` corre dentro del Job Object del worker y muere con él. Es lo único que R0–R8 no
midió para cerrar el 🟡 «LOOT brokered sin barrera» de la fila F8 USVFS. Qué se mide, los criterios y las reglas de
decisión están en [PREREGISTRO.md](PREREGISTRO.md), sellado el 2026-12-12. Resultado en [final-report.md](final-report.md).

## Qué hay

| Archivo | Para qué |
|---|---|
| `driver/preparar_lab.ps1` | Crea un lab nuevo en `G:\Tests_Agentes\Claude\loot_contencion`, copiado del MO2 ya normalizado de r0_loot_2b. No copia claves |
| `driver/entorno_lab.ps1` | Carga el entorno aislado en la terminal: `. .\entorno_lab.ps1` |
| `driver/abrir_mo2.cmd` | Abre el MO2 del lab con el entorno aislado (lanzarlo vía WMI) |
| `driver/Iniciar_Trazador.bat` | Abre el trazador elevado. La UAC la acepta el operador |
| `driver/loot_driver.py` | Corre los casos L0–L4 y el cierre |
| `driver/loot_observador.py` | Lo lanza el driver en cada corrida. Ejecuta los cortes de L3 y L4 |
| `driver/loot_analisis.py` | Calcula los veredictos (`cases/veredictos.json`) |

## Pasos del día del rig

1. **Build.** Compilar el exe desde `origin/main` en un worktree limpio. Anotar el commit, el SHA-256 y los bytes en
   §2 del PREREGISTRO.
2. **Sellar.** Completar los SHA-256 de los scripts en §2 y escribir `PREREGISTRO.md.sha256`. Desde acá no se
   cambia nada.
3. **Lab.** Correr `driver\preparar_lab.ps1` y copiar el exe al lab. Verificar que no quedó
   `mo2\plugins\skyclaw_bridge` (D-01) y habilitar el orden de carga del HOME nuevo, **con el entorno del lab cargado en la misma terminal**
   (`. .\driver\entorno_lab.ps1`; si no, el cutover cae en el perfil real del operador), con
   `SkyClawApp.exe --mode load-order-cutover --cutover-action provision --cutover-evidence "…"` (D-03). Si la superficie del agente pide la clave del
   LLM, el operador la pega a mano en `home\.sky_claw\config.toml` del lab.
4. **Trazador.** Crear antes `trace\`, `cases\` y `logs\` en el paquete (el trazador no crea la carpeta: D-02 del
   rig 2026-12-12). Doble clic en `Iniciar_Trazador.bat` y aceptar la UAC. Dejar abierta la ventana.
5. **L0.** Con MO2 cerrado: `python driver\loot_driver.py l0 --exe <exe del lab>`.
6. **Abrir MO2** con `abrir_mo2.cmd` (vía WMI) y correr en orden, cada comando con el entorno cargado:
   - `python driver\loot_driver.py serie --n 10`
   - `python driver\loot_driver.py l2`
   - `python driver\loot_driver.py l3`
   - `python driver\loot_driver.py l4`: MO2 muere y la instancia queda en cuarentena, como se espera.
7. **Recuperación de L4** (la decide el operador):
   1. Verificar que no quede ningún proceso de MO2, LOOT, Sky-Claw ni usvfs.
   2. Liberar la cuarentena con `SkyClawApp.exe --mode vfs-quarantine --vfs-quarantine-action release --vfs-evidence "…"`.
   3. Restaurar el perfil desde los snapshots si hace falta.
   4. Liberar la reserva de load-order que deja el veto: `--mode load-order-cutover --cutover-action
      reservation-status` y después `reservation-release --reservation-token <token> --cutover-evidence "…"` (D-07).
   5. Reabrir MO2.
8. **Cierre:** `python driver\loot_driver.py cierre`. Después, crear el archivo `trace\DETENER` para cerrar el
   trazador.
9. **Análisis:** `python driver\loot_analisis.py`. El informe va a `final-report.md` y después pasa a revisión del
   auditor independiente.

El host corre desde la fuente del worktree medido: se usa el `python` del `.venv` de **ese** worktree, no el del
checkout principal.
