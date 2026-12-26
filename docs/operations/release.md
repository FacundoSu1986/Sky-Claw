# Release

> **Audiencia:** maintainers y responsables de entrega.
>
> La referencia con ambos perfiles y sus paquetes de fuentes es
> [v0.3.0](https://github.com/FacundoSu1986/Sky-Claw/releases/tag/v0.3.0).
> Consultar [Releases](https://github.com/FacundoSu1986/Sky-Claw/releases) para la versión vigente.
> La sección `[Unreleased]` de [CHANGELOG.md](../../CHANGELOG.md) reúne cambios pendientes.
> Para confirmar qué recibió el usuario, cotejar el tag publicado y los adjuntos de esa versión.
>
> **Fuentes canónicas:** `.github/workflows/ci.yml`,
> `.github/workflows/release.yml`, `sky_claw.spec`, `build.bat`,
> `CHANGELOG.md` y `DEPLOYMENT.md`.
>
> Seguir la [lista de distribución y licencias](../compliance/RELEASE_CHECKLIST.md) antes de crear un tag.

## Qué existe

- Cinco gates en CI: Lint, Mypy, Tests, Security y Build. Ruff, mypy, Bandit y
  coverage incluyen `scripts/` además de sus rutas anteriores.
- El job `Build` verifica ambos ejecutables en un perfil temporal. La subida de binarios
  desde `ci.yml` está suspendida. Los adjuntos descargables se preparan en `release.yml`.
- Lockfiles `requirements.lock` y `uv.lock`.
- Runbook de deployment y checklist de rig real.
- La release `v0.2.4`, cuyo workflow terminó correctamente, publicó
  `SkyClawApp.exe`, el SBOM SPDX y `SkyClawApp.exe.bundle.json`.
- `.github/workflows/release.yml` (reactivado en `PR-LIC-07`) construye los
  perfiles `base` y `native-parallax` con `scripts/build_controlado.py`,
  reconcilia el SBOM SPDX contra `licenses/third_party/manifest.json`, genera y
  verifica el paquete de fuentes copyleft
  (`SkyClawApp-<ver>-<profile>-compliance-sources.zip`), ejecuta
  `Cosign sign-blob` keyless mediante OIDC sobre ejecutables y zips, y publica
  los artefactos en GitHub Releases solo en tags `v*` (`workflow_dispatch` corre
  como dry-run). `.github/workflows/ci.yml` mantiene suspendida la subida de
  `SkyClawApp.exe`.

## Cosign no equivale a Authenticode

El bundle Cosign aporta material para verificar la firma del blob descargado,
pero no establece una identidad de publisher de Windows. El workflow contiene
`Cosign sign-blob`, pero no incluye un paso de Authenticode ni `signtool`; esa
ausencia describe el pipeline actual, no la firma PE del artefacto histórico.

## Qué no debe afirmarse todavía

Esta actualización documental no verificó criptográficamente el bundle de
`v0.2.4`, no hizo cold boot de `SkyClawApp.exe` y no inspeccionó la firma PE del
artefacto histórico. Authenticode, identidad de publisher y comportamiento de
SmartScreen permanecen sin verificación independiente aquí. La existencia del
workflow, sus assets y una ejecución exitosa no sustituye esos smokes.

## Pruebas automáticas del ejecutable

El job `Build` de CI ejecuta la ayuda del binario en un perfil temporal aislado.
Para `native-parallax` comprueba también las dependencias cargadas bajo demanda
mediante una operación de imagen, cálculo y verificación de valores finitos.
En Windows, cada prueba usa un Job propio con plazo acotado. Se comprueba
el cierre y se acota la lectura de los diagnósticos.

El workflow `release.yml` (reactivado en `PR-LIC-07`, cerrando
`RELEASE_PUBLICATION_HOLD`) ejecuta `scripts/build_controlado.py` para los
perfiles `base` y `native-parallax` (entorno aislado con `--require-hashes`,
PyInstaller `sky_claw.spec`, registro SHA-256, smoke test, inventario efectivo
y reconciliación SBOM contra `licenses/third_party/manifest.json`), exige
`technical_build_valid=True` y `legal_gate_passed=True`, empaqueta y verifica
el zip acompañante de fuentes copyleft (`scripts/empaquetar_fuentes_copyleft.py`
`fetch-sources` + `pack`), firma con `Cosign sign-blob` (keyless OIDC) tanto el
ejecutable como el zip de fuentes, y publica el GitHub Release únicamente en
tags `v*`. El ensayo manual `workflow_dispatch` comprueba los cinco archivos por perfil
sin subirlos como artefactos. El tag reúne los diez archivos y crea un borrador nuevo.
Se cotejan los nombres, tamaños y SHA-256 de GitHub antes de publicar. Si falla el
cotejo, revisar y conservar la evidencia. No completar ni reemplazar adjuntos a mano.
`.github/workflows/ci.yml` mantiene suspendida la subida de `SkyClawApp.exe`.

El alcance es deliberadamente acotado: no arranca la GUI, no verifica el cold
boot en una máquina Windows limpia y no prueba MO2/USVFS, herramientas externas,
rollback ni firma. Esos gates manuales siguen vigentes; el smoke automatizado no
los sustituye.

## Gate documental previo

1. El SHA candidato es único y la rama está sincronizada.
2. CI terminó verde sobre ese SHA.
3. Los archivos de ensayo corresponden al SHA y el ensayo manual pasó en ese commit.
4. Se realiza cold boot en Windows limpio.
5. Se ejecuta el smoke de MO2/USVFS cuando la release lo promete.
6. README, CHANGELOG, DEPLOYMENT y SECURITY describen el mismo estado.
7. Checksums, firmas y SBOM se publican sólo si fueron generados y verificados.

CI y rig real son gates distintos; ninguno sustituye al otro.
