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
- **Dependencias oficiales no redistribuidas:** Mod Organizer 2, LOOT y Microsoft Visual C++ Runtime
  (DLLs de sistema cubiertas por la *System Library Exception* de `GPL-3.0` §1).

---

## 1. Obligaciones legales (obligatorias al distribuir binarios)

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
  `pyproject.toml` y todos los `requirements*.lock` con hashes.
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
  credenciales viaja en el repo ni en la Release.
- [ ] **Indicadores honestos (no falsificar cumplimiento):**
  mantener `legal_certification=false` en los manifiestos generados por herramientas automáticas.

## 2. Recomendaciones técnicas (no exigidas por las licencias)

- [ ] **Firma Cosign keyless vía OIDC** (ya integrada en `.github/workflows/release.yml`).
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
  real en GitHub exista y sirva públicamente el EXE y su `compliance-sources.zip` desde la misma URL.
- **Reconstrucción de `SkyClawWB315LL.exe` por terceros (`GPL-3.0` §1 *Corresponding Source*):**
  para una futura distribución pública del auxiliar, verificar que las fuentes publicadas permitan
  compilar el binario sin rutas locales del laboratorio y con sus dependencias/versiones exactas
  (PyInstaller, Python, `requirements.txt`).
- **Nota sobre asesoramiento y certificados:** no existe ninguna cláusula en GPLv3, LGPL-2.1 ni
  MPL-2.0 que obligue a contratar un abogado ni a adquirir un certificado Authenticode comercial.
