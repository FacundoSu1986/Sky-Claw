# Sidecar WB 315 — empaquetado congelado (onedir)

**Audiencia:** ingeniería / QA adversarial.
**Estado:** **prototipo congelado verificado parcialmente**. Paridad GUI y bridge no verificados.
**Fecha:** 2026-11-07.
**Base:** sidecar GPL-3 `C:\SkyClaw_WB_Sidecar\wb-v315-headless`, rama
`sidecar/wb315-headless`; Sky-Claw `research/etapa6-headless-wb` (docs, sin push).
**Sin tocar** `main`/producción.

## 1. Build

`sidecar.spec` + `sidecar_entry.py`:
- PyInstaller **onedir** (`dist\SkyClawWBSidecar\SkyClawWBSidecar.exe`).
- `Mopy` completo empaquetado en `_internal/Mopy`; en frozen,
  `bass.is_standalone=False` para que WB derive `Mopy` de `_MEIPASS/Mopy`.
- `--worker` en el entrypoint: el supervisor lanza el mismo exe como worker.
- `wx`, `wxPython`, `tkinter` **excluidos** del bundle; el camino headless no los
  necesita y así no se puede “colar” una GUI.
- `bash.game` se recolecta por enumeración de archivos (imports dinámicos de
  `default_tweaks`, etc.); no `collect_submodules` porque el paquete no está en
  `sys.path` al ejecutar el spec.
- Build reproducible local: `python -m PyInstaller sidecar.spec --noconfirm --clean`
  (~25–34 s en el rig).
- Tamaño: exe ~9,1 MB + `_internal` con `Mopy` (el árbol de fuente WB ~27 MB).

## 2. Resultados ejecutados

### Ejecutable congelado, camino normal

- `SkyClawWBSidecar.exe --manifest ... --result ... --timeout 60`.
- `exit=0`, 3,3 s (worker + WB), result JSON `success=true`.
- Artefacto 1 863 B sha `B0C71DE9…`, masters Skyrim+Dawnguard, grupos LVLN/LVLI.
- Sin ventana; el worker es un proceso hijo del exe.
- Evidencia: `evidence/sidecar-frozen/result4.json`, `cli4.log`.

### Ejecutable congelado, timeout

- `--timeout 0.2` ⇒ `exit=124`, 0,4 s.
- Artefacto y `plugins.txt` **byte a byte iguales**; lock ausente.
- Evidencia: `evidence/sidecar-frozen/result-ft.json`, `cli-ft.log`.

## 3. Límites

- Es **onedir**: hay que distribuir la carpeta completa, no un único `.exe`.
  Falta evaluar onefile (extracción más lenta) y firma de código.
- El spec tiene paths absolutos del rig (`C:\SkyClaw_WB_Sidecar...`); para un
  build reproducible hay que parametrizarlo.
- `pkg_resources` deprecation warnings de PyInstaller; no bloquean.
- No hay prueba en un Windows limpio sin Python instalado; el frozen incluye su
  runtime, pero falta validarlo en una máquina/VM limpia.
- No hay bridge/MO2/USVFS (F3/H-7), ni paridad GUI 315, ni activación productiva.
- El bundle excluye `wx` deliberadamente; cualquier regresión que importe GUI
  fallará en el frozen (lo cual es deseable para el sidecar).

## 4. Próxima acción

1. Parametrizar el spec y evaluar onefile + firma.
2. Probar en un Windows limpio/VM sin Python.
3. Integrar el frozen como tool `wrye_bash` en el bridge (diseño ya cerrado) solo
   con MO2 descartable.
4. Baseline GUI 315 manual + comparación semántica.
