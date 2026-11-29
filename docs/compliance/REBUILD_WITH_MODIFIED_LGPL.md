# Reconstrucción y Recombinación de Bibliotecas LGPL-2.1 en `SkyClawApp.exe`

> **Alcance:** Esta guía acompaña al paquete `SkyClawApp-<version>-<profile>-compliance-sources.zip`
> y documenta el procedimiento técnico para modificar cualquiera de las 5 bibliotecas `LGPL-2.1-or-later`
> redistribuidas (`py7zr`, `multivolumefile`, `pybcj`, `inflate64`, `pyppmd`) y recombinarlas en un
> ejecutable `SkyClawApp.exe` (`onefile`) funcional en Windows x64, sin acceso al checkout del
> desarrollador, sin credenciales y sin elevar privilegios durante la recombinación.
>
> **Nota de estado:** Este documento describe el mecanismo técnico de **LGPL-2.1 §6(a)** y la
> entrega de fuentes **MPL-2.0 §3.2(a)** (`bidict`, `certifi`, `grpcio`, `orjson`). No constituye
> asesoramiento jurídico ni certificación legal (`B-LIC02-03` y `PR-LIC-04` pendientes). El binario
> reconstruido por el usuario se etiqueta `EXPERIMENTAL_USER_MODIFIED` (no es un build oficial
> certificado ni firmado).

---

## 1. Contenido del paquete acompañante

Al descomprimir `SkyClawApp-<version>-<profile>-compliance-sources.zip` (o al pasarlo directamente
a `recombinar_lgpl.py`), el paquete contiene:

- `compliance_manifest.json`: identidad exacta del commit, perfil (`base` o `native-parallax`),
  SHA-256 del EXE de referencia, lista de los 9 componentes copyleft, hashes y bloqueos jurídicos retenidos.
- `SHA256SUMS.txt`: hashes binarios SHA-256 de todos los demás archivos del paquete.
- `app_source/sky_claw_<commit12>.zip`: snapshot íntegro del código fuente de Sky-Claw (`MIT`, que
  permite modificación para uso propio e ingeniería inversa para depurar dichas modificaciones),
  `sky_claw.spec`, `pyproject.toml`, `requirements-build.lock` y `requirements*.lock`.
- `sources/lgpl/`: los 5 `sdist` exactos (`py7zr-1.1.3.tar.gz`, `multivolumefile-0.2.3.tar.gz`,
  `pybcj-1.0.7.tar.gz`, `inflate64-1.0.4.tar.gz`, `pyppmd-1.3.1.tar.gz`).
- `sources/mpl/`: los 4 `sdist` exactos (`bidict-0.23.1.tar.gz`, `certifi-2026.10.19.tar.gz`,
  `grpcio-1.80.0.tar.gz` — señalando `etc/roots.pem` — y `orjson-3.11.9.tar.gz` — con `73/88`
  archivos `src/*.rs` MPL-2.0 y 34 crates permisivos vendorizados en `include/cargo/`).
- `licenses/`: `THIRD_PARTY_NOTICES.md`, `pr_lic_01_manifest.json` y los textos íntegros de
  `licenses/third_party/texts/`.
- `recombinar_lgpl.py`: script autocontenido (solo biblioteca estándar de Python).

---

## 2. Prerrequisitos oficiales externos (no redistribuidos)

La recombinación normal **no** requiere privilegios de administrador ni desactivar mecanismos de seguridad:

1. **Python 3.11.9 (64-bit, ABI `cp311-win_amd64`):**
   Instalador oficial en https://www.python.org/downloads/release/python-3119/ (PSF-2.0).
2. **Solo si modificás una extensión nativa C (`pybcj`, `inflate64` o `pyppmd`):**
   **Microsoft Visual C++ Build Tools** (carga *Desktop development with C++*, con compilador MSVC
   x64 y **Windows 10/11 SDK** oficial) desde https://visualstudio.microsoft.com/visual-cpp-build-tools/
   (licencia Microsoft; exento de redistribución conforme a la excepción de componentes del SO/compilador
   de LGPL-2.1 §6).
3. **Acceso de red a PyPI** (o caché local verificada) para descargar las ruedas binarias no modificadas
   fijadas por `--hash=sha256` en `requirements-build.lock` y `requirements*.lock`. Si no hay red y no
   se provee caché local, `pip` fallará de forma explícita y cerrada sin instalar paquetes sin verificar.

---

## 3. Paso a paso: modificar una o más bibliotecas LGPL y compilar sus ruedas

1. **Verificar integridad del paquete:**
   Asegurate de que el SHA-256 de `SkyClawApp-<version>-<profile>-compliance-sources.zip` coincida
   con el publicado junto al ejecutable.

2. **Extraer el `sdist` de la biblioteca LGPL que deseás modificar** (por ejemplo, `sources/lgpl/pybcj-1.0.7.tar.gz`
   o `sources/lgpl/py7zr-1.1.3.tar.gz`) en un directorio de trabajo nuevo (sin modificar el paquete original).

3. **Aplicar tus modificaciones** compatibles con la interfaz pública de la biblioteca.

4. **Compilar tu `.whl` modificada en un entorno virtual limpio** usando el `requirements-build.lock`
   incluido en `app_source/sky_claw_<commit12>.zip` (incluye `setuptools==84.2.1`, requerido por PEP 639
   en `py7zr==1.1.3`, y `setuptools-scm==10.3.4`):

   ```powershell
   # Crear venv aislado para compilar la wheel modificada
   python -m venv .\wheel_venv
   .\wheel_venv\Scripts\python.exe -m pip install --require-hashes --no-deps --only-binary=:all: -r .\app\requirements-build.lock

   # Fijar SETUPTOOLS_SCM_PRETEND_VERSION solo para el subproceso de compilación (sin carpeta .git)
   $env:SETUPTOOLS_SCM_PRETEND_VERSION = "1.0.7"   # usar la versión exacta de la biblioteca modificada
   .\wheel_venv\Scripts\python.exe -m pip wheel --no-deps --no-build-isolation -w .\mis_wheels .\ruta_fuente_modificada
   Remove-Item Env:SETUPTOOLS_SCM_PRETEND_VERSION
   ```

   *(Notas técnicas verificadas: `sky-claw` se instala internamente con `pip install --no-deps --no-build-isolation -e .`
   y `SETUPTOOLS_SCM_PRETEND_VERSION=<app_version>` porque `hatchling==1.33.0` y `hatch-vcs` operan sin `.git`.)*

---

## 4. Recombinar `SkyClawApp.exe` (`onefile`) con `recombinar_lgpl.py`

Ejecutá `recombinar_lgpl.py` desde un directorio limpio pasando el ZIP del paquete acompañante, un
directorio de trabajo nuevo y de **1 a 5** opciones `--wheel` (con SHA-256 opcional `RUTA=SHA256`):

```powershell
python .\recombinar_lgpl.py `
  --bundle ".\SkyClawApp-0.2.4-base-compliance-sources.zip" `
  --work-dir ".\recombinacion_salida" `
  --wheel ".\mis_wheels\pybcj-1.0.7-cp311-cp311-win_amd64.whl"
```

Para sustituir **varias** bibliotecas LGPL en una misma recombinación (composición `1..N`), repetí `--wheel`:

```powershell
python .\recombinar_lgpl.py `
  --bundle ".\SkyClawApp-0.2.4-base-compliance-sources.zip" `
  --work-dir ".\recombinacion_multi" `
  --wheel ".\mis_wheels\py7zr-1.1.3-py3-none-any.whl" `
  --wheel ".\mis_wheels\pybcj-1.0.7-cp311-cp311-win_amd64.whl"
```

Qué hace `recombinar_lgpl.py` de forma fail-closed:
- Verifica `SHA256SUMS.txt` y `compliance_manifest.json` del paquete.
- Valida `METADATA`, `WHEEL` (compatibilidad ABI `cp311-win_amd64` / `py3-none-any`) y `RECORD` SHA-256
  de cada wheel aportada por el usuario (rechaza ABI incompatible o paquetes fuera de las 5 LGPL).
- Instala todas las demás dependencias con `--require-hashes --no-deps --only-binary=:all:` en un venv aislado.
- Sobrescribe únicamente las bibliotecas LGPL indicadas con `--no-deps --force-reinstall --no-index`
  (impide fallback silencioso a PyPI) y comprueba los hashes instalados contra `RECORD`.
- Genera `.\recombinacion_salida\dist\SkyClawApp.exe` (`onefile`), ejecuta `smoke_frozen_executable.py`
  y `--export-licenses`, y emite `.\recombinacion_salida\recombination_report.json`.

---

## 5. Verificación funcional recomendada y límites de reproducibilidad

- No se promete ni se exige identidad binaria bit-a-bit del EXE completo frente al binario oficial
  (los timestamps de ZIP, compilador local y cambios del usuario alteran el hash global).
- Para comprobar que tu biblioteca modificada está efectivamente empaquetada, inspeccioná el EXE con
  `scripts/inventario_ejecutable.py` y verificá el `extracted_sha256` del `.pyd` o módulo `.pyc`.
- **Nota sobre códecs en pruebas de extracción `.7z`:**
  - `pybcj`: usar un archivo `.7z` con `FILTER_X86` + `FILTER_BZIP2` (`FILTER_X86` + `FILTER_LZMA2` delega a `lzma` de stdlib).
  - `pyppmd`: usar un archivo `.7z` con `FILTER_PPMD`.
  - `inflate64`: usar un stream `Deflate64` vía `inflate64.Deflater` / `inflate64.Inflater`.
  - `multivolumefile`: usar volúmenes `.7z.0001..000N` vía `multivolumefile.open()`.
