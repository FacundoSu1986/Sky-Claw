# Lista de comprobación de distribución y licencias (Releases de Sky-Claw)

> **Alcance:** guía operativa reutilizable para publicar futuras versiones de Sky-Claw mediante
> **GitHub Releases** con entrega simultánea del ejecutable y sus fuentes correspondientes.
> No constituye asesoramiento jurídico ni certificación legal (`legal_certification=false`).

## Modelo de licencia vigente

- **Código propio del repositorio:** `GPL-3.0-or-later` (`LICENSE`, `pyproject.toml`, `README.md`).
- **Distribución combinada de Sky-Claw (`SkyClawApp.exe`, wheel y sdist con `auto_parallax_regla.py`):**
  **`GPL-3.0-only`** (`THIRD_PARTY_NOTICES.md` §7).
- **Bridge de Mod Organizer 2 (`skyclaw_bridge`):** se ejecuta en proceso dentro de MO2 sin empaquetar
  `mobase` ni `PyQt6`. Sus fuentes viajan en el repositorio / snapshot `app_source/`.
- **Bibliotecas copyleft en el ejecutable `onefile` (perfil `base` y `native-parallax`):**
  - 5 bibliotecas `LGPL-2.1-or-later`: `py7zr`, `multivolumefile`, `pybcj`, `inflate64`, `pyppmd`.
  - 4 bibliotecas `MPL-2.0` / compuestas: `bidict`, `certifi`, `grpcio`, `meteorjson`.
- **Auxiliar GPL externo (`SkyClawWB315LL.exe`, derivado de Wrye Bash 315, `GPL-3.0-or-later`):**
  **no** se compila ni se incluye dentro de `SkyClawApp.exe` ni en `.github/workflows/release.yml`.
- **Prerrequisitos externos.** Se obtienen por separado [Mod Organizer 2](https://github.com/ModOrganizer2/modorganizer/releases/tag/v2.5.2),
  [LOOT](https://github.com/loot/loot/releases) y [Visual C++ x64](https://learn.microsoft.com/es-es/cpp/windows/latest-supported-vc-redist?view=msvc-170).
  Windows 10 y 11 proporcionan UCRT. La definición de biblioteca de sistema de GPLv3 §1
  delimita el código fuente correspondiente. Para copiar DLL de Microsoft se necesitan
  [derechos de redistribución propios](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files?view=msvc-170).
  Se excluyen esas DLL del ejecutable y se vuelve a comprobar el inventario antes del empaquetado.

---

## 1. Controles exigidos por el proyecto al distribuir binarios

La entrega conjunta y gratuita es la modalidad elegida por el proyecto. Se basa en
[GPLv3 §§1 y 6(d)](https://spdx.org/licenses/GPL-3.0-only.html),
[LGPL 2.1 §6(a) y (d)](https://spdx.org/licenses/LGPL-2.1-or-later.html) y
[MPL 2.0 §3.2](https://www.mozilla.org/en-US/MPL/2.0/). Conservar el acceso a las
fuentes y las instrucciones durante todo el período en que se ofrezca el binario.
Permitir la modificación y la depuración de los cambios en bibliotecas LGPL.

Marcar cada ítem **antes** de publicar un tag `v*` o subir ejecutables:

- [ ] **Publicación simultánea EXE + fuentes en la misma GitHub Release**
  *(GPL-3.0 §6(d), LGPL-2.1 §6(d), MPL-2.0 §3.2(a))*:
  el ejecutable y `SkyClawApp-<ver>-<profile>-compliance-sources.zip` deben ofrecerse desde el mismo
  lugar de descarga y con acceso equivalente, sin exigir solicitud por correo ni pago adicional.
- [ ] **Avisos y textos de licencia intactos y visibles** *(GPL-3.0 §4, §5(d), §6)*:
  `LICENSE`, `THIRD_PARTY_NOTICES.md` y `licenses/third_party/texts/*` coinciden con el manifiesto y
  la pantalla «Acerca de Sky-Claw» / `--help` / `--export-licenses` muestran el aviso legal vigente.
- [ ] **Código fuente correspondiente de Sky-Claw + recetas de build** *(GPL-3.0 §6)*:
  `app_source/sky_claw_<commit12>.zip` incluye el commit exacto del tag, `sky_claw.spec`,
  `pyproject.toml` y todos los `requirements*.lock` con hashes. El snapshot selecciona
  código de la aplicación y del bridge, licencias, documentación y recetas desde Git.
  Se omiten los fixtures y los expedientes de pruebas. Revisar los nuevos recursos y
  comprobar que la selección permita repetir la construcción completa.
- [ ] **Recombinación LGPL-2.1 operativa** *(LGPL-2.1 §6(a))*:
  `compliance-sources.zip` contiene los 5 `sdist` LGPL, los 4 `sdist` MPL, `recombinar_lgpl.py` y
  `docs/compliance/REBUILD_WITH_MODIFIED_LGPL.md`, verificado contra `compliance_manifest.json` y
  `SHA256SUMS.txt`.
- [ ] **Preservación de avisos de terceros** *(MIT / ISC / BSD / Apache-2.0 / MPL-2.0)*:
  `THIRD_PARTY_NOTICES.md` y `licenses/third_party/manifest.json` cubren todos los componentes
  redistribuidos (incluidos iconos Lucide/Feather en §8 y orígenes de arte en §7).
- [ ] **Regla condicional para el auxiliar `SkyClawWB315LL.exe`** *(GPL-3.0 §6(d))*:
  - Si **NO** se distribuye `SkyClawWB315LL.exe` en la Release: dejarlo documentado en las notas.
  - Si **SÍ** se distribuye: publicar en la **misma Release** su ZIP de fuentes completo
    (`SkyClawWB315LL-<ver>-gpl-sources.zip` con Wrye Bash + `ll315/` + `portable315/` + licencia +
    `source-inventory.json` + `SHA256SUMS.txt` + instrucciones/versiones exactas de build, incluyendo
    cualquier submódulo de código necesario para compilar) y actualizar `THIRD_PARTY_NOTICES.md` §9 y
    `.github/workflows/release.yml` **antes** de subir el binario.
- [ ] **Sin binarios ni assets no redistribuibles:**
  ningún archivo de Bethesda/Skyrim (`Skyrim.esm`, `.bsa`, `.esp` ajenos), ejecutables de MO2/LOOT ni
  credenciales se adjuntan al ejecutable, su ZIP de fuentes o las notas. Las copias de
  perfiles y la plantilla privada de laboratorio quedan fuera de la distribución.
- [ ] **Indicadores honestos (no falsificar cumplimiento):**
  mantener `legal_certification=false` en los manifiestos generados por herramientas automáticas.

## 2. Recomendaciones técnicas (no exigidas por las licencias)

- [ ] **Prueba del perfil opcional.** Usar la [receta de NumPy](REBUILD_WITH_MODIFIED_LGPL.md)
  para Windows. Confirmar que el EXE de `native-parallax` pasa la prueba de cálculo y que el
  instalador de Visual C++ se obtiene por separado. La salida de `--help` solo prueba el arranque.
- [ ] **Firma Cosign keyless vía OIDC** (ya integrada en `.github/workflows/release.yml`).
- [ ] **Comprobación previa.** Ejecutar `workflow_dispatch` sobre el mismo commit. Se comprueban
  cinco archivos por perfil sin subirlos a Actions. Solo un tag `v*` inicia la publicación.
  Por cada perfil verificar EXE, SPDX, ZIP de fuentes y firmas Cosign del EXE y del ZIP.
  El verificador de adjuntos coteja archivos y hashes. La firma se genera en el paso de Cosign.
- [ ] **Comprobación pública.** Se prepara un borrador nuevo con diez adjuntos. Si falta un archivo,
  difiere su tamaño o SHA-256, o ya existe la versión, no publicar ni sobrescribir. Después de
  publicar verificar el acceso anónimo a cada descarga y cotejar los SHA-256 de las notas.
  Si las fuentes dejan de estar disponibles, suspender la entrega de binarios hasta restaurarlas.
- [ ] **Publicar `SHA256SUMS`** en las notas de la Release para verificación externa del ZIP antes de
  ejecutar `recombinar_lgpl.py --expected-bundle-sha256`.
- [ ] **Prueba de arranque en Windows limpio** (sin Python ni entorno de desarrollo) del EXE publicado
  y validación periódica del procedimiento de `REBUILD_WITH_MODIFIED_LGPL.md`.
- [ ] **Firma Authenticode comercial** *(opcional)*: solo reduce avisos de Windows SmartScreen; no es
  una obligación legal de GPLv3/LGPL/MPL ni un requisito para proyectos independientes sin presupuesto.

## 3. Decisiones del propietario por cada versión

- [ ] Definir si la versión publica solo `SkyClawApp.exe` (`base` y `native-parallax`) o también
  incorpora el auxiliar separado `SkyClawWB315LL.exe`.
- [ ] Confirmar que `workflow_dispatch` (dry-run sin Release público) pasó en verde antes de empujar
  el tag `v*` definitivo.
- [ ] Confirmar que los textos de las notas de la Release indican dónde obtener MO2, LOOT y VC++
  Redistributable desde sus canales oficiales.
- [ ] Registrar explícitamente cualquier limitación técnica conocida en las notas de la Release
  (p. ej. tope de 2.048 recursos ya filtrados en el bridge de Wrye Bash 315).

---

## Entrega independiente de las fuentes de WB315

La receta de `auxiliares/wb315/` reconstruye la edición 315.0.61.2 con el
[commit fijado de Wrye Bash](https://github.com/wrye-bash/wrye-bash/tree/9b3e1c57a28f60580a6f15a7c0f5650a91781c89).
Se distribuye separada de la aplicación. Las indicaciones de este apartado son
para ofrecer **sólo la receta en código fuente**.

- [ ] Identificar el SHA revisado del repositorio y ejecutar
  `tests/test_wb315_fuentes_publicas.py` y `tests/test_packaging.py`.
  Revisar los 17 archivos de adaptación, las fechas, atribuciones, el texto
  de GPL y el inventario de dependencias. No mezclar con el código de la
  aplicación ni con los adjuntos generados por el flujo de Release.
- [ ] Desde la raíz del repositorio, usar
  `git -c core.autocrlf=false archive --format=zip -o <salida-nueva> <SHA> -- auxiliares/wb315`
  con un SHA completo y una ubicación externa nueva. Comprobar el comentario
  del ZIP, los 22 archivos contra los blobs revisados y el SHA-256 del ZIP.
  No comprimir el directorio de trabajo o la salida de la compilación.
- [ ] Extraer esa receta en un directorio limpio. Desde la carpeta
  `auxiliares` extraída, seguir su guía. Contrastar las huellas del ZIP
  reconstruido, del ejecutable y del árbol completo con las publicadas en la
  guía. Los resultados de una compilación local quedan en la máquina del
  usuario. El ZIP de la receta no reemplaza el código correspondiente de un
  ejecutable ni el análisis de sus dependencias.
- [ ] Revisar las condiciones de uso locales del juego y los mods por separado.
  La receta no habilita el controlador ni requiere una copia del juego.

## Impedimentos concretos que permanecen abiertos al distribuir

- **Distribución del auxiliar `SkyClawWB315LL.exe` (`GPL-3.0-or-later` §6(d)):**
  `.github/workflows/release.yml` hoy **solo** empaqueta y publica `SkyClawApp.exe` (`base` y
  `native-parallax`) con su `compliance-sources.zip`; **no** genera ni sube todavía
  `SkyClawWB315LL-<ver>-gpl-sources.zip`. Por lo tanto, no se debe adjuntar `SkyClawWB315LL.exe` a
  una Release pública hasta integrar su fuente completa (y revisar la entrada vacía del submódulo de
  recursos de prueba documentada en `THIRD_PARTY_NOTICES.md` §9) junto con el binario en la misma
  Release.
- **Publicación simultánea efectiva (`GPL-3.0` §6(d), `LGPL-2.1` §6(d), `MPL-2.0` §3.2(a)):**
  `public_distribution_satisfied` permanece en `false` en los artefactos locales hasta que la Release
  real en GitHub exista y sirva públicamente el EXE y su `compliance-sources.zip` con acceso equivalente desde la misma página.
- **Reconstrucción de `SkyClawWB315LL.exe` por terceros (`GPL-3.0` §1 *Corresponding Source*):**
  para una futura distribución pública del auxiliar, verificar que las fuentes publicadas permitan
  compilar el binario sin rutas locales del laboratorio y con sus dependencias/versiones exactas
  (PyInstaller, Python, `requirements.txt`).
- **Nota sobre asesoramiento y certificados:** no existe ninguna cláusula en GPLv3, LGPL-2.1 ni
  MPL-2.0 que obligue a contratar un abogado ni a adquirir un certificado Authenticode comercial.
