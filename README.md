# Sky-Claw — asistente de modding con IA para Skyrim y Mod Organizer 2

**Local AI-assisted control plane for Skyrim SE/AE modding on top of Mod Organizer 2 (MO2): Nexus Mods downloads, FOMOD, LOOT, xEdit, Wrye Bash, DynDOLOD and Pandora.**

[![CI](https://github.com/FacundoSu1986/Sky-Claw/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/FacundoSu1986/Sky-Claw/actions/workflows/ci.yml?query=branch%3Amain)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-blue)
![License: GPL-3.0-or-later](https://img.shields.io/badge/License-GPLv3-blue)

Sky-Claw es un plano de control local para modear Skyrim SE/AE con Mod Organizer 2.
**No reemplaza** MO2, LOOT ni xEdit: los maneja por vos, con lenguaje natural o con
una GUI. Además de descargar, instalar y ordenar mods, lanza las herramientas que
generan el Bashed Patch, los LOD y las animaciones (Wrye Bash, DynDOLOD, Pandora). Por defecto, las descargas, la instalación de mods y los rituales de la
GUI piden aprobación humana antes de ejecutarse, y también LOOT, Pandora y BodySlide
cuando los pide el agente LLM (ver *Seguridad* más abajo). El LLM es por API (Anthropic, OpenAI o DeepSeek). **Ollama (local, sin API key) todavía no
funciona**: el gateway de red bloquea `localhost` (pendiente P6 en [`docs/pending_ooda_status.md`](docs/pending_ooda_status.md)).

**Estado:** en desarrollo activo. Abajo está qué tiene evidencia hoy y qué no.

---

## Estado real

Cada fila dice **cómo** se sabe, no solo qué se afirma. Si la evidencia es un test,
corre en el [CI de `main`](https://github.com/FacundoSu1986/Sky-Claw/actions/workflows/ci.yml?query=branch%3Amain)
en Windows con Python 3.11 y 3.12 (el badge de arriba es ese CI). Los tests de CI
**no** tienen MO2, Skyrim ni LOOT reales: usan dobles en los bordes. Lo que se probó
contra un juego y un MO2 reales figura aparte, como *rig real*.

| Qué | Estado | Evidencia |
|---|---|---|
| Buscar mods en Nexus y registro local (SQLite) | ✅ CI | [`test_search_nexus.py`](tests/test_search_nexus.py), [`test_async_registry.py`](tests/test_async_registry.py) |
| Descargar mods con aprobación humana (HITL) | ✅ CI | [`test_nexus_downloader.py`](tests/test_nexus_downloader.py), [`test_hitl_wiring.py`](tests/test_hitl_wiring.py) |
| Instalar FOMOD | ✅ CI | [`test_fomod_installer.py`](tests/test_fomod_installer.py), [`test_fomod.py`](tests/test_fomod.py) |
| Leer y ordenar el `modlist.txt` de MO2 | ✅ CI | [`test_mo2_modlist_priority.py`](tests/test_mo2_modlist_priority.py) |
| Ordenar plugins con LOOT (lock, journal, rollback) | ✅ CI · 🟡 rig real | [`test_loot_service.py`](tests/test_loot_service.py); [smoke R0–R8](docs/operations/loot_smoke_rig.md) en PASS en rig real ([r0_loot_2](docs/audits/2026-12-04_loot_smoke_r0_loot_2.md), [r0_loot_2b](docs/audits/2026-12-05_loot_smoke_r0_loot_2b.md)) y [rig de contención](docs/validation/2026-12-12_loot_contencion/final-report.md), con límites declarados (timeout del broker sin medir) |
| xEdit desde el agente, solo lectura (`run_xedit_script`) | ✅ CI | [`test_xedit_agent_readonly_policy.py`](tests/test_xedit_agent_readonly_policy.py) |
| [Consultas, conflictos, propuestas y parches con xEdit Bridge 2.0](docs/user/xedit_bridge.md) | 🟡 validación parcial con SSEEdit real | [Catálogo, permisos y trabajos](tests/test_xedit_bridge_20.py) |
| Auditoría y admisión de plugins con el xEdit Bridge (con HITL) | ✅ CI · 🟡 rig real | [`test_xedit_bridge_service.py`](tests/test_xedit_bridge_service.py), [`test_xedit_bridge_superficies.py`](tests/test_xedit_bridge_superficies.py); [aceptación real con SSEEdit 4.1.5f](docs/validation/2026-11-17_xedit_bridge_aceptacion_real_post_955.md), con limitaciones |
| Armar cuerpos con BodySlide (preset por grupo, publicación al mod de salida) | ✅ CI · 🟡 rig real | [`test_bodyslide_servicio_publicacion.py`](tests/test_bodyslide_servicio_publicacion.py), [`test_bodyslide_selector_ganador_gui.py`](tests/test_bodyslide_selector_ganador_gui.py); rigs reales [N1](docs/validation/2026-12-06_bodyslide_rig_n1/ADDENDUM_2026-12-09.md) y [4c](docs/validation/2026-12-12_bodyslide_rig_4c/RESULTADOS.md) en PASS, llamando al servicio desde un arnés. La prueba desde la ventana y el agente está [pendiente](docs/validation/2026-12-24_bodyslide_rig_activacion/PREREGISTRO.md). Solo con BodySlide 6.2.0; [guía](docs/user/bodyslide.md) |
| Ejecutar tools dentro del VFS de MO2 (USVFS) | ✅ CI · 🟡 rig real | [`test_vfs_broker.py`](tests/test_vfs_broker.py); [validación en rig real](docs/operations/real_rig_validation.md) parcial |
| Mantener la versión de Skyrim que elegiste aunque Steam actualice (*Frozen Runtime* / Golden Master): MO2 lanza SKSE y el juego desde una copia propia, independiente de Steam | ✅ CI · 🟡 rig real | `tests/test_frozen_runtime_*.py`; [certificación P7](docs/validation/golden_master_final_certification.md) (`GOLDEN_MASTER_CERTIFIED`, 2026-11-28): Steam actualizó `SkyrimSE.exe` 1.6.1170 → 1.7.104 y la copia quedó byte-idéntica y siguió arrancando desde MO2. El procedimiento operativo está en el [runbook P7](docs/operations/p7_golden_master_runbook.md). Sin garantía ante corte de energía |
| **Guardar en el cofre** desde el Panel (T-32) | ✅ Tests automatizados · 🟡 rig real pendiente | La tarjeta guía la preparación de una copia de Skyrim con SKSE y muestra la versión guardada, la ruta de MO2 y la versión de Steam. Cada paso se autoriza en el chat privado del propietario. Sellar una copia preparada requiere una sola aprobación. [Uso en la GUI](docs/user/gui.md#guardar-skyrim-en-el-cofre) |
| Allowlist de red (`NetworkGateway`) | ✅ CI | [`test_network_gateway.py`](tests/test_network_gateway.py) |
| GUI, CLI y Telegram | ✅ CI | [`test_cli_modes.py`](tests/test_cli_modes.py), [`test_telegram.py`](tests/test_telegram.py), `tests/test_gui_*.py` |
| Proveedores LLM (Anthropic, OpenAI, DeepSeek, Ollama) | ✅ CI, sin APIs reales | [`test_providers.py`](tests/test_providers.py), [`test_router.py`](tests/test_router.py) |
| Ejecutable `.exe` | 🟡 | Último publicado: [`v0.3.0`](https://github.com/FacundoSu1986/Sky-Claw/releases/tag/v0.3.0) (2026-12-15), con variantes base y `native-parallax`, SBOM SPDX y paquete de fuentes de cumplimiento. Firma, cold boot y smokes reales no verificados para esta versión |

**Leyenda:** ✅ CI = cubierto por tests automáticos · 🟡 = probado en parte o con
limitaciones documentadas.

**Flujo completo en un MO2 real:** *descargar → instalar → LOOT → jugar* pasó una vez de
punta a punta en el rig, con un solo mod de prueba y la evidencia fuera del repo
([repetición del MVP, 2026-12-11](docs/validation/2026-12-11_repeticion_mvp_descarga_asistida.md),
`DONE_WITH_LIMITATIONS`). Es una corrida, no una garantía: usá Sky-Claw sobre un
**perfil descartable** de MO2 con backup.

**Pruebas posteriores en Windows.** Probamos etapas por separado con distintas
revisiones del código fuente. Estas pruebas no validan el paquete publicado
`v0.3.0` ni un recorrido desatendido hasta el juego.

- **LOOT y Wrye Bash (WB315).** En [G70 y G71](docs/validation/2026-12-27_wb315_mo2_loot.md),
  LOOT ordenó dos perfiles con **92 y 89 mods habilitados** (86 y 83 plugins activos,
  respectivamente). Ambos incluían mods sintéticos. En cuatro construcciones desde
  el Panel, los parches de 392 y 389 registros quedaron verificados e inactivos.
  No iniciamos Skyrim.
- **Activación del parche.** En [G73](docs/validation/2026-12-29_nexus_loot_wb315.md#activación-y-lectura-posterior),
  tras aprobar la activación y reabrir MO2 y Sky-Claw, el control de entrada de
  Synthesis aceptó la etapa 6. En [G74](docs/validation/2026-12-31_wb315_asistente_local.md),
  probamos una compilación local del asistente en dos copias independientes de
  Skyrim con la misma muestra
  de 92 mods habilitados (60 sintéticos) y 86 plugins activos. En cada copia,
  LOOT ordenó los plugins y WB315 generó un parche de 392 registros. Aprobamos
  la activación por separado y comprobamos que el parche seguía vigente al reabrir.
  En G73 y G74 no ejecutamos Synthesis ni Skyrim.
- **[Nexus Mods](docs/validation/2026-12-29_nexus_loot_wb315.md#descargas-de-nexus-mods).**
  Descargamos e instalamos **3 mods** con confirmación humana (G41). Después
  verificamos con Nexus **10 descargas de 10 mods distintos** en dos tandas
  (G73). Entre ellos estaban los tres de G41. Ocho paquetes
  pasaron el filtro de datos simples y dos incluían FOMOD. Los diez quedaron
  comprimidos, sin instalar.

### Wrye Bash con MO2 original

El modo asistido sigue disponible. Para probar la construcción desatendida de listas niveladas en una **copia independiente**, elegí **Preparar parche automático** en el Panel del programa de Windows. El asistente revisa la copia, compila en tu PC la [edición de lectura](auxiliares/wb315_lectura/README.md) y abre el Panel de esa copia, sin comandos. Ahí aprobás la construcción y verificás el parche sin activarlo. La [guía de uso](docs/user/wb315.md) explica cada paso. El paquete de la aplicación no incluye el auxiliar, MO2 ni archivos del juego.

El [ensayo anterior en GitHub](docs/validation/2026-12-30_asistente_wb315_windows.md) usó un juego de prueba. En los siguientes ensayos de construcción se prepararon las copias [por consola](docs/user/wb315_consola.md).

El inventario completo de pendientes, verificado contra el código, está en
[`docs/pending_ooda_status.md`](docs/pending_ooda_status.md).

---

## Probarlo (Windows, desde el código fuente)

Requisitos: Windows, Python ≥ 3.11, [`uv`](https://docs.astral.sh/uv/) en el `PATH`
(`pip install uv`; `build.bat` corta si no lo encuentra) y MO2 configurado para
Skyrim SE/AE.

```batch
git clone https://github.com/FacundoSu1986/Sky-Claw.git && cd Sky-Claw && build.bat
.venv\Scripts\python local_scripts\scripts\first_run.py
.venv\Scripts\python -m sky_claw --mode gui
```

1. `build.bat` crea el entorno virtual `.venv\` e instala dependencias.
2. `first_run.py` es un asistente: te pide proveedor de LLM (elegí uno por API key;
   Ollama todavía no funciona, ver arriba), detecta las rutas de MO2 y Skyrim, y deja Nexus y Telegram
   como opcionales. Guarda todo en `~/.sky_claw/config.toml`.
3. Abre la GUI. También existen `--mode cli` y `--mode telegram`.

Guía paso a paso y problemas comunes: [`QUICKSTART.md`](QUICKSTART.md).

En **Panel → Asistente Arcano** podés [dictar con Whisper local y escuchar las respuestas en español](docs/user/gui.md#voz-en-el-asistente-arcano).
Tocá **Dictar** para obtener el instalador opcional de Windows x64. **Leer respuestas** usa una voz
instalada en la PC y también funciona si preferís escribir.

---

## Cómo está armado

```
Usuario (GUI / CLI / Telegram)
         |
    LLMRouter  ->  LLMProvider (Anthropic | OpenAI | DeepSeek | Ollama)
         |
   AsyncToolRegistry
   |-- search_mod        -> AsyncModRegistry (SQLite)
   |-- check_load_order  -> MO2Controller (modlist.txt)
   |-- detect_conflicts  -> SQL JOIN sobre dependencias
   |-- run_loot_sort     -> VfsExecutionBroker -> worker LOOT bajo MO2/USVFS
   |-- run_xedit_script  -> allowlist read-only -> XEditRunner
   |-- xedit_*           -> XEditBridgeService -> xEdit Bridge 2.0
   |-- download_mod      -> NexusDownloader + HITLGuard
         |
    MO2 / Skyrim SE
```

Seguridad, en corto: la red sale solo a dominios autorizados (`NetworkGateway`),
las descargas, la instalación de mods y los rituales de la GUI esperan aprobación humana
(`HITLGuard`) salvo que actives la auto-aprobación de la GUI («Modo local» para rituales,
`gui_auto_approve_downloads` para descargas; ambas apagadas por defecto), las
escrituras se limitan a MO2 y a carpetas autorizadas, y `run_xedit_script` solo corre scripts de diagnóstico de una allowlist.
El [bridge 2.0](docs/user/xedit_bridge.md) también permite crear parches en la carpeta que habilite el operador.
La captura del orden completo, su actualización y la publicación de parches siempre piden confirmación. Cuando el agente LLM (chat de la
GUI, CLI, Telegram, `/api/chat`) va a correr LOOT, Pandora o BodySlide, o a desinstalar un mod, primero pide
aprobación al operador por su canal (el mismo `HITLGuard` de la instalación de mods); si
no hay canal, nadie contesta a tiempo o el operador dice que no, no corre. La única
excepción es el chat de la GUI con «Modo local» prendido en esa ventana: ahí LOOT, Pandora y
BodySlide corren sin preguntar (desinstalar pregunta siempre, y el mod va a una papelera de la que
se puede [restaurar](docs/user/safe_workflows.md#desinstalar-un-mod-y-deshacer)). Por Telegram, `/api/chat` o la CLI siguen preguntando aunque la PC tenga
«Modo local» prendido. El detalle, con sus límites, está en
[fronteras de seguridad](docs/architecture/security_boundaries.md) y
[`SECURITY.md`](SECURITY.md).

Lo que sostiene esa seguridad es **lo que el agente LLM puede hacer**, no un filtro de
texto: el modelo no toca disco ni red por su cuenta, solo pide tools de una lista cerrada,
con parámetros validados y las aprobaciones de arriba. La detección de prompt injection
(`sanitize_for_prompt`, `AgentGuardrail`) es una capa extra basada en patrones: ayuda,
pero no es la garantía.

---

## Qué leer después

| Si querés… | Leé |
|---|---|
| Usarlo | [`QUICKSTART.md`](QUICKSTART.md), [`docs/user/`](docs/user/) |
| Entender la arquitectura | [`ARCHITECTURE.md`](ARCHITECTURE.md), [`docs/architecture/`](docs/architecture/) |
| Contribuir (personas) | [`CONTRIBUTING.md`](CONTRIBUTING.md) |
| Trabajar en el repo con un agente de código | [`AGENTS.md`](AGENTS.md) (`CLAUDE.md` solo lo importa) |
| Todo lo demás, por audiencia | [Portal de documentación](docs/README.md) |

Para usar Sky-Claw no hace falta leer `AGENTS.md` ni `CLEAN_ROOM.md` (política del
generador nativo de parallax).

---

## Acknowledgements

Sky-Claw incorporates architectural inspiration from
[Hermes Agent](https://github.com/NousResearch/hermes-agent) by Nous Research,
particularly around LLM tool-calling protocols.

See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for details.

---

## 📄 Licencia

`GPL-3.0-or-later` para el código propio del repositorio (ver [LICENSE](LICENSE)).
Toda distribución que incluya la transcripción atribuida
`sky_claw/local/assets/auto_parallax_regla.py` (`GPL-3.0-only`) se distribuye como conjunto bajo
**`GPL-3.0-only`**: el ejecutable `SkyClawApp.exe` y también el wheel y el sdist.
Las atribuciones de terceros, obligaciones copyleft (LGPL/MPL) y textos verbatim están en
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
