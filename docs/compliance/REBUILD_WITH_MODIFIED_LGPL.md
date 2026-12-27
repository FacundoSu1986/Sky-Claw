# Reconstrucción y Recombinación de Bibliotecas LGPL-2.1 en `SkyClawApp.exe`

> **Alcance:** Esta guía acompaña al paquete `SkyClawApp-<version>-<profile>-compliance-sources.zip`
> y documenta el procedimiento técnico para modificar cualquiera de las 5 bibliotecas `LGPL-2.1-or-later`
> redistribuidas (`py7zr`, `multivolumefile`, `pybcj`, `inflate64`, `pyppmd`) y recombinarlas en un
> ejecutable `SkyClawApp.exe` (`onefile`) funcional en Windows x64, sin acceso al checkout del
> desarrollador, sin credenciales y sin elevar privilegios durante la recombinación.
>
> **Nota de estado:** Este documento describe el mecanismo técnico de **LGPL-2.1 §6(a)** y la
> entrega de fuentes **MPL-2.0 §3.2(a)** (`bidict`, `certifi`, `grpcio`, `meteorjson`). No constituye
> asesoramiento jurídico ni certificación legal (`legal_certification=False`; sin bloqueos jurídicos
> retenidos en `PR-LIC-01..07`, ver §7 de `THIRD_PARTY_NOTICES.md`). El binario
> reconstruido por el usuario se etiqueta `EXPERIMENTAL_USER_MODIFIED` (no es un build oficial
> certificado ni firmado).

---

## 1. Contenido del paquete acompañante

Al descomprimir `SkyClawApp-<version>-<profile>-compliance-sources.zip` (o al pasarlo directamente
a `recombinar_lgpl.py`), el paquete contiene:

- `compliance_manifest.json`: identidad exacta del commit, perfil (`base` o `native-parallax`),
  SHA-256 del EXE de referencia, lista de los 9 componentes copyleft, hashes y bloqueos jurídicos retenidos.
- `SHA256SUMS.txt`: hashes binarios SHA-256 de todos los demás archivos del paquete.
- `app_source/sky_claw_<commit12>.zip`: código fuente íntegro de Sky-Claw, con los avisos de cada componente.
  El código propio se ofrece bajo `GPL-3.0-or-later`. El ejecutable combinado `SkyClawApp.exe` que incorpora
  `auto_parallax_regla.py` se distribuye bajo `GPL-3.0-only`. Se conservan los permisos de modificación
  para uso propio e ingeniería inversa para depurar dichas modificaciones. El archivo también contiene
  `sky_claw.spec`, `pyproject.toml`, `requirements-build.lock` y `requirements*.lock`.
- `sources/lgpl/`: los 5 `sdist` exactos (`py7zr-1.1.3.tar.gz`, `multivolumefile-0.2.3.tar.gz`,
  `pybcj-1.0.7.tar.gz`, `inflate64-1.0.4.tar.gz`, `pyppmd-1.3.1.tar.gz`).
- `sources/mpl/`: los 4 `sdist` exactos (`bidict-0.23.1.tar.gz`, `certifi-2026.10.19.tar.gz`,
  `grpcio-1.80.0.tar.gz` — señalando `etc/roots.pem` — y `meteorjson-3.13.0.tar.gz` — con `68/81`
  archivos `src/*.rs` MPL-2.0, 28 crates permisivos vendorizados en `include/cargo/` y `yyjson` (MIT) en
  `include/yyjson/`; reemplaza a `orjson-3.11.9.tar.gz` desde `P1-D`).
- `licenses/`: `THIRD_PARTY_NOTICES.md`, `pr_lic_01_manifest.json` y los textos íntegros de
  `licenses/third_party/texts/`.
- `recombinar_lgpl.py`: script autocontenido (solo biblioteca estándar de Python).

---

## 2. Prerrequisitos oficiales externos (no redistribuidos)

La recombinación normal **no** requiere privilegios de administrador ni desactivar mecanismos de seguridad:

1. **Python 3.11.9 (64-bit, ABI `cp311-win_amd64`):**
   Instalador oficial en https://www.python.org/downloads/release/python-3119/ (PSF-2.0).
2. **Si elegís `native-parallax` o modificás una extensión C (`pybcj`, `inflate64` o `pyppmd`)**
   **Microsoft Visual C++ Build Tools** (carga *Desktop development with C++*, con compilador MSVC
   x64 y **Windows 10/11 SDK** oficial) desde https://visualstudio.microsoft.com/visual-cpp-build-tools/
   (herramientas externas sujetas a las condiciones de Microsoft).
3. **Acceso de red a PyPI** (o caché local verificada) para descargar las ruedas binarias no modificadas
   fijadas por `--hash=sha256` en `requirements-build.lock` y `requirements*.lock`. Si no hay red y no
   se provee caché local, `pip` fallará de forma explícita y cerrada sin instalar paquetes sin verificar.
   También hace falta `api.nuget.org`: `sky_claw.spec` baja de ahí el `sqlite3.dll` fijado por SHA-256 en
   `scripts/sqlite_fijado.py` (dominio público) y corta la compilación si no lo consigue.
4. En Windows 10/11 x64, instalar si hace falta el [runtime oficial de Visual C++](https://learn.microsoft.com/es-es/cpp/windows/latest-supported-vc-redist?view=msvc-170).
   El script `scripts/runtime_windows.py` se incluye en las fuentes y el `.spec` lo usa
   para excluir esas DLL también durante la recombinación.

### Receta adicional para `native-parallax` en Windows x64

La rueda de NumPy 2.4.6 de PyPI depende de una copia de MSVCP140 con un nombre privado.
El instalador oficial de Microsoft proporciona la DLL con su nombre estándar. El constructor y
el recombinador usan `scripts/compilar_numpy_windows.py` en sus entornos virtuales nuevos.
Se necesita conexión a PyPI, incluida la descarga desde `files.pythonhosted.org`.

El script toma la [fuente de NumPy](https://files.pythonhosted.org/packages/d0/ad/fed0499ce6a338d2a03ebae59cd15093910c8875328855781952abf6c2fe/numpy-2.4.6.tar.gz)
de `uv.lock` y coteja su SHA-256 con `requirements-native-parallax.lock`. Crea un entorno
temporal para las herramientas fijadas en `scripts/numpy_build_windows.txt`. Compila con
MSVC y las [rutinas internas de NumPy](https://numpy.org/doc/2.4/building/blas_lapack.html).
El código fuente se conserva intacto. Las opciones de compilación usan las funciones de C
para verificar valores finitos, infinitos y NaN. Algunas operaciones de álgebra lineal pueden
ser más lentas que con OpenBLAS.

Para comprobar el EXE de este perfil, ejecutar desde la carpeta de fuentes extraídas
`python scripts/smoke_frozen_executable.py RUTA_AL_EXE --profile native-parallax`.
Además de abrir la ayuda, procesa dos píxeles en memoria y comprueba una transformada de
Fourier y la clasificación de números. El perfil `base` conserva su prueba de arranque.

---

## 3. Paso a paso: modificar una o más bibliotecas LGPL y compilar sus ruedas

1. **Verificar origen confiable e integridad externa del paquete (antes de ejecutar cualquier script):**
   Los checksums internos (`SHA256SUMS.txt`) detectan corrupción o incoherencia interna, pero **no**
   autentican un paquete proveniente de un origen hostil. Antes de extraer o ejecutar `recombinar_lgpl.py`,
   comprobá el SHA-256 externo del archivo `SkyClawApp-<version>-<profile>-compliance-sources.zip` contra
   la publicación oficial (y pasalo luego vía `--expected-bundle-sha256 <SHA256>`):

   ```powershell
   Get-FileHash .\SkyClawApp-0.3.0-base-compliance-sources.zip -Algorithm SHA256
   ```

2. **Extraer `app_source` y el `sdist` de la biblioteca LGPL que deseás modificar** en directorios de
   trabajo nuevos (sin modificar el paquete original):

   ```powershell
   Expand-Archive .\SkyClawApp-0.3.0-base-compliance-sources.zip -DestinationPath .\paquete_extraido
   Expand-Archive .\paquete_extraido\app_source\sky_claw_*.zip -DestinationPath .\app_src
   mkdir .\src_lgpl
   tar -xzf .\paquete_extraido\sources\lgpl\pybcj-1.0.7.tar.gz -C .\src_lgpl
   ```

3. **Aplicar tus modificaciones** compatibles con la interfaz pública de la biblioteca.

4. **Compilar tu `.whl` modificada en un entorno virtual limpio** usando el `requirements-build.lock`
   extraído de `app_source` (incluye `setuptools==84.2.1`, requerido por PEP 639 en `py7zr==1.1.3`, y
   `setuptools-scm==10.3.4`):

   ```powershell
   # Crear venv aislado para compilar la wheel modificada
   python -m venv .\wheel_venv
   .\wheel_venv\Scripts\python.exe -m pip install --require-hashes --no-deps --only-binary=:all: -r .\app_src\requirements-build.lock

   # Fijar SETUPTOOLS_SCM_PRETEND_VERSION solo para el subproceso de compilación (sin carpeta .git)
   $env:SETUPTOOLS_SCM_PRETEND_VERSION = "1.0.7"   # usar la versión exacta de la biblioteca modificada
   .\wheel_venv\Scripts\python.exe -m pip wheel --no-deps --no-build-isolation -w .\mis_wheels .\src_lgpl\pybcj-1.0.7
   Remove-Item Env:SETUPTOOLS_SCM_PRETEND_VERSION
   ```

   *(Notas técnicas verificadas: `sky-claw` se instala internamente con `pip install --no-deps --no-build-isolation -e .`
   y `SETUPTOOLS_SCM_PRETEND_VERSION=<app_version>` porque `hatchling==1.33.0` y `hatch-vcs` operan sin `.git`.)*

---

## 4. Recombinar `SkyClawApp.exe` (`onefile`) con `recombinar_lgpl.py`

Ejecutá `recombinar_lgpl.py` desde un directorio limpio pasando el ZIP del paquete acompañante, su
SHA-256 externo esperado (`--expected-bundle-sha256`), un directorio de trabajo nuevo y exclusivo y
de **1 a 5** opciones `--wheel` (con SHA-256 opcional `RUTA=SHA256`):

```powershell
python .\paquete_extraido\recombinar_lgpl.py `
  --bundle ".\SkyClawApp-0.3.0-base-compliance-sources.zip" `
  --expected-bundle-sha256 "<SHA256_PUBLICADO_DEL_BUNDLE>" `
  --work-dir ".\recombinacion_salida" `
  --wheel ".\mis_wheels\pybcj-1.0.7-cp311-cp311-win_amd64.whl"
```

Para sustituir **varias** bibliotecas LGPL en una misma recombinación (composición `1..N`), repetí `--wheel`:

```powershell
python .\paquete_extraido\recombinar_lgpl.py `
  --bundle ".\SkyClawApp-0.3.0-base-compliance-sources.zip" `
  --expected-bundle-sha256 "<SHA256_PUBLICADO_DEL_BUNDLE>" `
  --work-dir ".\recombinacion_multi" `
  --wheel ".\mis_wheels\py7zr-1.1.3-py3-none-any.whl" `
  --wheel ".\mis_wheels\pybcj-1.0.7-cp311-cp311-win_amd64.whl"
```

*(Si deliberadamente compilás una versión distinta a la fijada en `compliance_manifest.json`, agregá
`--allow-different-lgpl-version`. Si necesitás correr en modo diagnóstico local sin hash externo, usá
`--allow-unauthenticated-local-bundle`, sabiendo que los checksums internos quedan etiquetados como
`UNAUTHENTICATED_LOCAL_INTEGRITY_ONLY`. Nunca instales ruedas de terceros que no hayas revisado o compilado
vos mismo: el `venv` aislado **no es un sandbox de seguridad**, la wheel modificada y el código fuente del
usuario son código elegido por el receptor, y este flujo no protege contra código hostil ni contra un
adversario local concurrente con los mismos privilegios del usuario.)*

Qué hace `recombinar_lgpl.py` de forma fail-closed:
- Exige `--expected-bundle-sha256` (o consentimiento explícito `--allow-unauthenticated-local-bundle`) y
  verifica el contrato íntegro del paquete (seguridad ZIP/TAR, `SHA256SUMS.txt` no vacío ni duplicado,
  `compliance_manifest.json` estricto sin claves duplicadas, documentos obligatorios, coherencia contra
  `app_source`, `PKG-INFO` + hash en el lock del perfil para los 9 `sdist` anidados) **antes** de crear
  salidas o ejecutar subprocesos.
- Comprueba identidad real del intérprete (**CPython 3.11.x Windows AMD64 64-bit**, rechazando ARM64,
  Linux, 32-bit o versiones incompatibles) y crea el `venv` con entorno saneado (`-I`, `PYTHONNOUSERSITE=1`,
  sin `PYTHONPATH`/`PYTHONHOME`/`PIP_*`).
- Valida cada wheel aportada por el usuario (seguridad ZIP, único `.dist-info` coherente, `METADATA`,
  `WHEEL` ABI `cp311-win_amd64` / `py3-none-any`, versión contra manifiesto, cobertura 100 % y sin
  duplicados de `RECORD` con hashes SHA-256 y tamaños exactos, y ausencia de colisiones entre ruedas `1..N`).
- Copia el paquete y las ruedas a un snapshot privado antes de instalar y re-verifica sus hashes (mitiga TOCTOU).
- Instala `requirements-build.lock` y `requirements*.lock` con `--require-hashes --no-deps --only-binary=:all:`
  en el `venv` aislado.
- Sobrescribe únicamente las bibliotecas LGPL indicadas con `--no-deps --no-index --force-reinstall`
  (impide fallback silencioso a PyPI), ejecuta `pip check` y verifica cada archivo instalado en
  `site-packages` contra su hash `RECORD`.
- Genera `.\recombinacion_salida\dist\SkyClawApp.exe` (`onefile`), ejecuta `smoke_frozen_executable.py`
  y `--export-licenses`, re-verifica el SHA-256 final del EXE y emite `.\recombinacion_salida\recombination_report.json`.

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
