# Third-Party Notices

Sky-Claw incorporates or redistributes third-party open-source software, fonts,
frontend libraries and icon geometry. Original verbatim license texts, `NOTICE` files, and
machine-verifiable SHA-256 hashes are stored in `licenses/third_party/`. Together with this file
and Sky-Claw's own `LICENSE` (GPLv3), they travel under `sky_claw/legal/` inside both executables
(`SkyClawApp.exe` and `SkyClawApp-native-parallax.exe`) and the wheel, and at the root of the sdist.
Both executables and an installed wheel export them with `--export-licenses <DIR>`
(`SkyClawApp.exe --export-licenses <DIR>` or `python -m sky_claw --export-licenses <DIR>`).

> **Alcance legal y técnico de este documento:** Este archivo y `licenses/third_party/`
> documentan las atribuciones y textos verbatim verificados hasta `PR-LIC-07`, re-verificados en
> `P1-D` (`nicegui==4.2.0`) y ampliados en `LIC-AUDIT-2026-12` (geometría de íconos, §8). El código
> propio de Sky-Claw se distribuye bajo **`GPL-3.0-or-later`** (ver `LICENSE`). Toda distribución que
> incluye `sky_claw/local/assets/auto_parallax_regla.py` (`GPL-3.0-only`) se distribuye como conjunto
> bajo **`GPL-3.0-only`**: los ejecutables `SkyClawApp.exe` y `SkyClawApp-native-parallax.exe`, el
> wheel y el sdist.
> **No constituye certificación jurídica externa** (`legal_certification=False`): tras
> `PKG-02`, `PKG-02B`, `PKG-02C`, `PR-LIC-05`, `PR-LIC-05b`, `PR-LIC-06`, `PR-LIC-07` y `P1-D`, **las
> 16 entradas frontend de NiceGUI efectivamente redistribuidas en `SkyClawApp.exe`** alcanzan
> `FULL_TEXT_VERIFIED` (incluidos `js:codemirror@6.0.2` [92/92 paquetes] y `js:mermaid@11.17.2`
> [80/80 paquetes runtime]), mientras que **`js:plotly@4.2.0` queda excluido de `SkyClawApp.exe`**
> en ambos perfiles (`base` y `native-parallax`) vía `sky_claw.spec` (módulo `nicegui.elements.plotly`
> y subárbol `nicegui/elements/plotly/` ausentes de los inventarios 03B), conservando sus textos
> históricos y estado `PENDING_DOCUMENTARY_EVIDENCE` únicamente para artefactos históricos
> previos. Las obligaciones de disponibilidad de código fuente y reemplazo/relinking de
> bibliotecas `LGPL-2.1-or-later` (`py7zr`, `inflate64`, `multivolumefile`, `pybcj`, `pyppmd`)
> y `MPL-2.0 §3.2` (`bidict`, `certifi`, `grpcio`, `meteorjson`) se satisfacen en cada release
> publicando junto al ejecutable el paquete acompañante `SkyClawApp-<version>-<profile>-compliance-sources.zip`
> (`.github/workflows/release.yml`, **PR-LIC-07**).

> **Normalización de hashes en `manifest.json`:** Los hashes SHA-256 de `licenses/third_party/manifest.json`
> corresponden a **texto canónico normalizado a LF (`\n`)** para garantizar paridad entre checkouts Git
> de Windows y Linux. Son distintos de los hashes binarios originales de procedencia preservados en los
> respaldos de auditoría (`LIC-MIG-AUDIT`).

---

## 1. Hermes Agent (Conceptual & Protocol Attribution)

Sky-Claw includes design ideas and protocol-level inspiration from
[Hermes Agent](https://github.com/NousResearch/hermes-agent), developed by
Nous Research.

In particular, Sky-Claw's LLM tool-calling compatibility layer, including
XML `<tool_call>` handling (`sky_claw/app/agent/xml_tool_call_parser.py` and
the compatibility shim `sky_claw/app/agent/hermes_parser.py`), was informed by
conventions used by Hermes Agent. Sky-Claw is an independent implementation.
No Hermes source files are redistributed by this repository.

- Project: [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent)
- Copyright: © 2025 Nous Research
- License: [MIT](https://github.com/NousResearch/hermes-agent/blob/main/LICENSE)

Sky-Claw is not affiliated with, endorsed by, or maintained by Nous Research.

---

## 2. Bundled GUI Fonts (SIL Open Font License 1.1)

The 11 `.woff2` font files in `sky_claw/app/gui/assets/fonts/` remain licensed
under **SIL Open Font License, Version 1.1 (`OFL-1.1`)** and are **not**
relicensed under Sky-Claw's software license. Full license text is provided in
`sky_claw/app/gui/assets/fonts/OFL.txt` and `licenses/third_party/texts/`.

| Family | Files | Copyright | Reserved Font Name (RFN) | Upstream |
|---|---:|---|---|---|
| **Cinzel** | 2 | Copyright 2020 The Cinzel Project Authors | `"Cinzel Decorative"` (does not affect `Cinzel`) | https://github.com/NDISCOVER/Cinzel |
| **EB Garamond** | 4 | Copyright 2017 The EB Garamond Project Authors | None declared | https://github.com/octaviopardo/EBGaramond12 |
| **Noto Sans Runic** | 3 | Copyright 2022 The Noto Project Authors | None declared | https://github.com/notofonts/runic |
| **Spline Sans Mono** | 2 | Copyright 2022 The Spline Sans Mono Project Authors | None declared | https://github.com/SorkinType/SplineSansMono |

---

## 3. Native Runtime & Bootloader Components

| Component | Version | Concluded License | Notes |
|---|---|---|---|
| **PyInstaller Bootloader & Hooks** | `6.22.3` | `GPL-2.0-or-later WITH PyInstaller-Bootloader-Exception` (Bootloader Exception; runtime hooks: `Apache-2.0`) | See verbatim `COPYING.txt` in `licenses/third_party/texts/` |
| **CPython Runtime** | `3.11.9` | `PSF-2.0` | Copyright © 2001-2024 Python Software Foundation |
| **OpenSSL (`libcrypto-3.dll`, `libssl-3.dll`)** | `3.0.x` | `Apache-2.0` | Copyright © 1998-2024 The OpenSSL Project |
| **SQLite (`sqlite3.dll`)** | `3.x` | `Public-Domain` | Public Domain (blessing) |
| **libffi (`libffi-8.dll`)** | `3.4.x` | `MIT` | Copyright © 1996-2024 Anthony Green, Red Hat, Inc. and others |
| **Microsoft Windows Runtime (`ucrtbase.dll`, `api-ms-win-*.dll`, `ext-ms-win-*.dll`, `VCRUNTIME140.dll`, `VCRUNTIME140_1.dll`, `MSVCP140.dll`, `MSVCP140_1.dll`, `MSVCP140_2.dll`, `CONCRT140.dll`, `VCOMP140.dll`)** | Windows OS / MSVC Runtime | External prerequisite | Excluded from both executable profiles. The **GPLv3 §1 System Library Exception** concerns Corresponding Source. It does not grant redistribution rights for Microsoft files. |

---

## 4. Python Dependencies — Base Profile (88 redistributed packages)

Original verbatim license/NOTICE texts for every package are indexed by SHA-256 in
`licenses/third_party/manifest.json`.

| Package | Version | Concluded License | Source Obligation / Notes |
|---|---|---|---|
| `aiofiles` | `24.1.0` | `Apache-2.0` | NO |
| `aiohappyeyeballs` | `2.6.1` | `PSF-2.0` | NO |
| `aiohttp` | `3.14.4` | `Apache-2.0 AND MIT` | NO |
| `aiosignal` | `1.4.0` | `Apache-2.0` | NO |
| `aiosqlite` | `0.22.1` | `MIT` | NO |
| `annotated-doc` | `0.0.4` | `MIT` | NO |
| `annotated-types` | `0.7.0` | `MIT` | NO |
| `anyio` | `4.14.2` | `MIT` | NO |
| `attrs` | `26.1.0` | `MIT` | NO |
| `backports-tarfile` | `1.2.0` | `MIT` | NO |
| `backports-zstd` | `1.5.0` | `PSF-2.0 AND BSD-3-Clause` | NO |
| `bidict` | `0.23.1` | `MPL-2.0` | YES_MPL_2_0_SEC_3_2 (PR-LIC-02) |
| `brotli` | `1.2.1` | `MIT` | NO |
| `certifi` | `2026.10.19` | `MPL-2.0` | YES_MPL_2_0_SEC_3_2 (PR-LIC-02) |
| `cffi` | `2.0.0` | `MIT-0` | NO |
| `click` | `8.3.3` | `BSD-3-Clause` | NO |
| `colorama` | `0.4.6` | `BSD-3-Clause` | NO |
| `comtypes` | `1.4.16` | `MIT` | NO |
| `cryptography` | `50.0.0` | `Apache-2.0 OR BSD-3-Clause` | NO |
| `defusedxml` | `0.7.1` | `PSF-2.0` | NO |
| `docutils` | `0.23.1` | `Public-Domain AND BSD-2-Clause AND BSD-0-Clause AND PSF-2.0` | NO |
| `fastapi` | `0.168.1` | `MIT` | NO |
| `frozenlist` | `1.8.0` | `Apache-2.0` | NO |
| `googleapis-common-protos` | `1.75.0` | `Apache-2.0` | NO |
| `grpcio` | `1.80.0` | `Apache-2.0 AND BSD-3-Clause AND MPL-2.0` | YES_MPL_2_0_SEC_3_2 (PR-LIC-02) |
| `h11` | `0.16.0` | `MIT` | NO |
| `httpcore2` | `2.18.1` | `BSD-3-Clause` | NO |
| `httptools` | `0.7.1` | `MIT` | NO |
| `httpx2` | `2.18.1` | `BSD-3-Clause` | NO |
| `idna` | `3.22` | `BSD-3-Clause` | NO |
| `ifaddr` | `0.2.0` | `MIT` | NO |
| `importlib-metadata` | `8.7.1` | `Apache-2.0` | NO |
| `inflate64` | `1.0.4` | `LGPL-2.1-or-later` | YES_LGPL_2_1_SEC_6 (PR-LIC-02) |
| `itsdangerous` | `2.2.0` | `BSD-3-Clause` | NO |
| `jaraco-classes` | `3.4.0` | `MIT` | NO |
| `jaraco-context` | `6.1.2` | `MIT` | NO |
| `jaraco-functools` | `4.4.0` | `MIT` | NO |
| `jinja2` | `3.1.6` | `BSD-3-Clause` | NO |
| `keyring` | `25.7.0` | `MIT` | NO |
| `markdown2` | `2.5.5` | `MIT` | NO |
| `markupsafe` | `3.0.3` | `BSD-3-Clause` | NO |
| `meteorjson` | `3.13.0` | `MPL-2.0 AND (Apache-2.0 OR MIT)` | YES_MPL_2_0_SEC_3_2 (PR-LIC-02, P1-D) |
| `more-itertools` | `11.0.1` | `MIT` | NO |
| `multidict` | `6.9.1` | `Apache-2.0` | NO |
| `multivolumefile` | `0.2.3` | `LGPL-2.1-or-later` | YES_LGPL_2_1_SEC_6 (PR-LIC-02) |
| `nicegui` | `4.2.0` | `MIT` | NO |
| `opentelemetry-api` | `1.45.2` | `Apache-2.0` | NO |
| `opentelemetry-exporter-otlp-common` | `0.66b2` | `Apache-2.0` | NO |
| `opentelemetry-exporter-otlp-proto-common` | `1.45.2` | `Apache-2.0` | NO |
| `opentelemetry-exporter-otlp-proto-grpc` | `1.45.2` | `Apache-2.0` | NO |
| `opentelemetry-proto` | `1.45.2` | `Apache-2.0` | NO |
| `opentelemetry-sdk` | `1.45.2` | `Apache-2.0` | NO |
| `opentelemetry-semantic-conventions` | `0.66b2` | `Apache-2.0` | NO |
| `pefile` | `2024.8.26` | `MIT` | NO |
| `prometheus-client` | `0.25.0` | `Apache-2.0 AND BSD-2-Clause` | NO |
| `propcache` | `0.4.1` | `Apache-2.0` | NO |
| `protobuf` | `6.33.6` | `BSD-3-Clause` | NO |
| `psutil` | `7.2.2` | `BSD-3-Clause` | NO |
| `py7zr` | `1.1.3` | `LGPL-2.1-or-later` | YES_LGPL_2_1_SEC_6 (PR-LIC-02) |
| `pybcj` | `1.0.7` | `LGPL-2.1-or-later` | YES_LGPL_2_1_SEC_6 (PR-LIC-02) |
| `pycparser` | `3.0` | `BSD-3-Clause` | NO |
| `pycryptodomex` | `3.23.0` | `Public-Domain AND BSD-2-Clause` | NO |
| `pydantic` | `2.12.5` | `MIT` | NO |
| `pydantic-core` | `2.41.5` | `MIT` | NO |
| `pygments` | `2.20.0` | `BSD-2-Clause` | NO |
| `pyppmd` | `1.3.1` | `LGPL-2.1-or-later` | YES_LGPL_2_1_SEC_6 (PR-LIC-02) |
| `python-dotenv` | `1.2.2` | `BSD-3-Clause` | NO |
| `python-engineio` | `4.13.3` | `MIT` | NO |
| `python-json-logger` | `3.3.0` | `BSD-2-Clause` | NO |
| `python-multipart` | `0.0.32` | `Apache-2.0` | NO |
| `python-socketio` | `5.16.3` | `MIT` | NO |
| `pywin32-ctypes` | `0.2.3` | `BSD-3-Clause` | NO |
| `pyyaml` | `6.0.3` | `MIT` | NO |
| `rarfile` | `4.2` | `ISC` | NO |
| `starlette` | `1.10.0` | `BSD-3-Clause` | NO |
| `tenacity` | `9.1.4` | `Apache-2.0` | NO |
| `tinycss2` | `1.5.1` | `BSD-3-Clause` | NO |
| `tomli-w` | `1.2.0` | `MIT` | NO |
| `truststore` | `0.10.5` | `MIT` | NO |
| `typing-extensions` | `4.15.0` | `PSF-2.0` | NO |
| `typing-inspection` | `0.4.2` | `MIT` | NO |
| `uvicorn` | `0.46.0` | `BSD-3-Clause` | NO |
| `watchfiles` | `1.1.1` | `MIT` | NO |
| `webencodings` | `0.5.1` | `BSD-3-Clause` | NO |
| `websockets` | `16.0` | `BSD-3-Clause` | NO |
| `wsproto` | `1.3.2` | `MIT` | NO |
| `yarl` | `1.25.1` | `Apache-2.0` | NO |
| `zipp` | `3.23.1` | `MIT` | NO |

## 5. Python Dependencies — Optional `native-parallax` Profile (+2 packages)

| Package | Version | Concluded License | Notes |
|---|---|---|---|
| `numpy` | `2.4.6` | `BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 AND Apache-2.0` | Full aggregated verbatim LICENSE preserved in `licenses/third_party/texts/` |
| `pillow` | `13.1.0` | `MIT-CMU` | Full aggregated verbatim LICENSE preserved in `licenses/third_party/texts/` |

Both executable profiles exclude Microsoft runtime DLLs. The native-parallax
build compiles unmodified NumPy 2.4.6 sources for Windows x64, using NumPy's
internal linear algebra routines and standard C floating-point checks. The
additional OpenBLAS notices from the PyPI wheel are retained for provenance.
That wheel's library and renamed Microsoft runtime are absent from this build.
See [NumPy's source distribution](https://pypi.org/project/numpy/2.4.6/#files),
the matching `uv.lock` entry and `scripts/compilar_numpy_windows.py` in the source bundle.

---

## 6. Vendored Frontend Libraries & Fonts (via `nicegui==4.2.0`, 17 entries)

Each vendored library/font below is registered individually in `licenses/third_party/manifest.json`
and verified directly against the exact `nicegui-4.2.0-py3-none-any.whl` bundle (`SHA-256: 1db6273da264ccd3db676549a1b4a88976c9d0e94fb65aa40d73c3d91bfdaab5`,
the hash pinned in `requirements.lock`), its distributed `.js` bundles, the embedded `nicegui/elements/*/package-lock.json`
files, and official npm tarballs downloaded from `registry.npmjs.org` and checked against their SRI `sha512` integrity
(`P1-D`: 233 tarballs, 0 integrity mismatches). nicegui 4.x ships no `.js.map` files, so transitive coverage is the
conservative runtime superset of each `package-lock.json` (excluding compile-time `@types/*`). Full verbatim upstream
license texts and `NOTICE` files are bundled for components with verified exact versions and complete transitive bundle
coverage (`FULL_TEXT_VERIFIED`); a short JS/CSS banner or top-level `LICENSE` alone is **not** treated as complete
transitive bundle coverage. Texts that are byte-identical (LF SHA-256) to a previously audited version keep the file name
under which they were first recorded (e.g. `vendored_xterm_5.5.0_LICENSE_*` also covers `@xterm/xterm@6.0.0`).
`nicegui` 4.x no longer ships `sass` nor `immutable`; both entries and their texts were retired in `P1-D`.

| Library | Version | Concluded License | Evidence Status | Document Coverage | Phase |
|---|---|---|---|---|---|
| quasar | `2.35.3` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `P1-D` |
| vue | `3.5.44` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `P1-D` |
| socket.io-client | `4.8.4` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `P1-D` |
| DOMPurify (`dompurify`) | `3.5.1` | `Apache-2.0` (elected from `Apache-2.0 OR MPL-2.0`) | `SUPPORTED_BY_METADATA` | `FULL_TEXT_VERIFIED` | `P1-D` |
| leaflet + leaflet.draw | `1.9.4 / 1.0.4` | `BSD-2-Clause AND MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `PR-LIC-01-IMPL` |
| three.js + `@tweenjs/tween.js` | `r187 (three 0.187.0) / tween.js 25.0.0` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `P1-D` |
| sortablejs | `1.15.7` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `PR-LIC-01-IMPL` |
| xterm.js + addons | `6.0.0 / addon-fit 0.11.0 / addon-web-links 0.12.0` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `P1-D` |
| tailwindcss (`@tailwindcss/browser`) | `4.3.4` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `P1-D` |
| unocss (`core`, `runtime`, `preset-mini`, `preset-wind3`, `preset-wind4`, `extractor-arbitrary-variants`) | `66.12.0` | `MIT` | `SUPPORTED_BY_METADATA` | `FULL_TEXT_VERIFIED` | `P1-D` |
| mermaid | `11.17.2` | `MIT AND ISC AND BSD-3-Clause AND Apache-2.0 AND Unlicense` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `P1-D` |
| codemirror | `6.0.2` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `P1-D` |
| apache-echarts + echarts-gl (+ `zrender`, `claygl`, `tslib`) | `echarts 6.1.0 / echarts-gl 2.1.0` | `Apache-2.0 AND BSD-3-Clause AND BSD-2-Clause AND 0BSD` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `P1-D` |
| plotly.js | `4.2.0` | `NOASSERTION` | `NOT_REDISTRIBUTED_IN_EXECUTABLES` | `PENDING_DOCUMENTARY_EVIDENCE` (histórico; excluido en `base` y `native-parallax`) | `PR-LIC-04-PKG02C` |
| ag-grid-community + ag-charts-types + ag-stack | `36.2.0` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `P1-D` |
| uplot | `1.6.32` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `P1-D` |
| Roboto & Material Icons/Symbols (via NiceGUI) | `Material Icons 1.017 / Symbols 2.911 / Roboto 3.009` | `Apache-2.0` | `SUPPORTED_BY_METADATA` | `FULL_TEXT_VERIFIED` | `PR-LIC-01-IMPL` |

### 6.1. Original Copyright Notices, `NOTICE` Files & Transitive Bundle Audit (`PR-LIC-04 / PKG-02`, re-verified in `P1-D`)

- **Static banners (`nicegui/static/`):** `Quasar Framework v2.35.3` (Razvan Stoenescu), `vue v3.5.44` (Yuxi (Evan) You and
  Vue contributors), `Socket.IO v4.8.4` (Guillermo Rauch) and `DOMPurify 3.5.1` (Cure53 and other contributors) match the
  manifest versions; the extracted banners are preserved in the `nicegui_vendored_frontend_notices_*` index together with the
  `tgz_sha256` of every audited npm tarball.
- **`@tailwindcss/browser` (`4.3.4`, `MIT`):** Copyright (c) Tailwind Labs, Inc. Full verbatim `LICENSE` preserved.
- **`unocss` (`66.12.0`, `MIT`):** `nicegui/static/unocss/{core,preset-mini,preset-wind3,preset-wind4}.global.js` are
  byte-identical to `@unocss/runtime@66.12.0` (plus a trailing newline). The `66.12.0` npm tarballs no longer ship a
  `LICENSE` file (`package.json`: `MIT`; README: "MIT License © 2021-PRESENT Anthony Fu"), so the verbatim MIT `LICENSE`
  audited from the `66.6.0` tarballs (same upstream monorepo and holder, Copyright (c) 2021-PRESENT Anthony Fu) is retained
  (`SUPPORTED_BY_METADATA`).
- **`xterm.js` (`@xterm/xterm@6.0.0`, `@xterm/addon-fit@0.11.0`, `@xterm/addon-web-links@0.12.0`, `MIT`):** All 3 individual
  verbatim `LICENSE` files are preserved (byte-identical to those audited for 5.5.0/0.10.0/0.11.0): Copyright (c) 2017-2019
  The xterm.js authors; Copyright (c) 2014-2016 SourceLair Private Company; Copyright (c) 2012-2013 Christopher Jeffrey.
- **`three.js` (`three@0.187.0`) + `@tweenjs/tween.js@25.0.0` (`MIT`):** Copyright © 2010-2026 three.js authors;
  Copyright (c) 2010-2012 Tween.js authors. Both runtime packages of `elements/scene/package-lock.json` are covered.
- **`apache-echarts` (`echarts@6.1.0`) & `echarts-gl` (`2.1.0`) + bundled transitives (`Apache-2.0 AND BSD-3-Clause AND BSD-2-Clause AND 0BSD`):**
  the 5 runtime packages of `elements/echart/package-lock.json`, each with its individual verbatim license and required
  `NOTICE` preserved in `licenses/third_party/texts/`:
  - **Apache ECharts (`echarts@6.1.0`, `Apache-2.0` + `BSD-3-Clause` subcomponent `d3.js`):**
    `Apache ECharts — Copyright 2017-2026 The Apache Software Foundation. This product includes software developed at The Apache Software Foundation (https://www.apache.org/).`
    Includes verbatim `LICENSE`, `NOTICE`, and `licenses/LICENSE-d3` (`licenses/third_party/texts/vendored_echarts_6.0.0_LICENSE_d3_e1211892da0b.txt`, Copyright 2010-2016 Mike Bostock).
  - **`echarts-gl@2.1.0` (`BSD-3-Clause`):** Copyright (c) 2017, Baidu Inc. (its `package.json` declares `MIT`, but the
    verbatim `LICENSE` in the tarball is `BSD-3-Clause`; the text is retained as concluded).
  - **`zrender@6.1.0` (`BSD-3-Clause`):** Copyright (c) 2017, Baidu Inc.
  - **`claygl@1.3.0` (`BSD-2-Clause`):** Copyright (c) 2014, Yi Shen.
  - **`tslib@2.3.0` (`0BSD`):** Copyright (c) Microsoft Corporation.
- **`ag-grid-community` (`36.2.0`) + `ag-charts-types@14.2.0` + `ag-stack@36.2.0` (`MIT`):** the 3 runtime packages of
  `elements/aggrid/package-lock.json` carry the same verbatim `LICENSE.txt`, Copyright (c) 2015-2026 AG GRID LTD.
- **`uplot` (`1.6.32`, `MIT`, new in nicegui 4.x):** Copyright (c) 2022 Leon Sorokin. Full verbatim `LICENSE` preserved.
- **`codemirror` (`6.0.2`, `MIT` — `FULL_TEXT_VERIFIED`, `PR-LIC-04 / PKG-02B`, re-verified in `P1-D`):**
  all **92** runtime packages of `elements/codemirror/package-lock.json` (100% `MIT`):
  - **55 non-`@uiw` packages (`1 + 32 + 17 + 1 + 1 + 3 = 55`):** `codemirror@6.0.2` (1), 32 `@codemirror/*`, 17 `@lezer/*`,
    `@babel/runtime@7.29.10` (1), `@marijn/find-cluster-break@1.0.4` (1), and 3 unscoped packages (`crelt@1.0.7`,
    `style-mod@4.1.4`, `w3c-keyname@2.2.8`) — all 55 npm tarballs audited, yielding **13 deduplicated verbatim MIT
    `LICENSE` files** preserved in `licenses/third_party/texts/` (individual copyright holders: Marijn Haverbeke and others,
    Arun Srinivasan, Sebastian McKenzie and other contributors).
  - **37 `@uiw/*` packages (`@uiw/codemirror-themes@4.25.12`, `@uiw/codemirror-themes-all@4.25.12` + 35
    `@uiw/codemirror-theme-*@4.25.12`):** their tarballs ship no `LICENSE` file (README: "Licensed under the MIT License");
    they are governed by the root verbatim `LICENSE` of the upstream monorepo `https://github.com/uiwjs/react-codemirror`
    audited at tag `v4.25.2` (`licenses/third_party/texts/vendored_uiw_react_codemirror_4.25.2_LICENSE_fd1f049b3bb5.txt`,
    `MIT License — Copyright (c) 2021 uiw`), which is retained.
- **`mermaid` (`11.17.2`, `MIT AND ISC AND BSD-3-Clause AND Apache-2.0 AND Unlicense` — `FULL_TEXT_VERIFIED`, `P1-D`):**
  all **80/80** runtime packages in `nicegui/elements/mermaid/package-lock.json` (excluding compile-time `@types/*`) are
  covered by verbatim texts from their npm tarballs, deduplicated by exact LF SHA-256 into **54 files** (**0 GPL/LGPL/proprietary**).
  `fastdom@1.0.12` and `strictdom@1.0.1` (Copyright (c) 2016 / 2013 Wilson Page) ship no `LICENSE` file: the verbatim MIT text
  of the `## License` section of their tarball `README.md` is bundled. For bundled `dompurify@3.5.1`, the owner election of
  `Apache-2.0` from `PR-LIC-05` is carried forward (`source_obligation: NONE`); its `LICENSE-MPL` file is preserved verbatim
  as part of the tarball's notices.
- **`plotly.js` (`4.2.0` in nicegui 4.2.0, `NOASSERTION` — `NOT_REDISTRIBUTED_IN_EXECUTABLES` / `PENDING_DOCUMENTARY_EVIDENCE` histórico, `PR-LIC-04 / PKG-02C`):**
  **Excluido de `SkyClawApp.exe` en ambos perfiles (`base` y `native-parallax`)** mediante `sky_claw.spec` (`excludes` para
  `nicegui.elements.plotly` y filtro acotado a `nicegui/elements/plotly/` antes de exportar el Analysis TOC y construir el
  ejecutable; Sky-Claw tiene `0` consumidores de Plotly). `P1-D` no re-audita `plotly.js@4.2.0` porque no se redistribuye.
  Los textos verbatim ya recolectados se preservan únicamente como antecedente histórico para artefactos previos a `PKG-02C`:
  - **Resueltos y preservados verbatim (histórico):** `plotly.js@3.1.1` (`MIT`, Copyright (c) 2016-2024 Plotly Technologies Inc.),
    **`@plotly/mapbox-gl@1.13.4` and `mapbox-gl@1.13.3`** (`vendored_plotly_mapbox_gl_1.13.4_LICENSE_dcd8c5e27012.txt`:
    Mapbox GL JS v1.13.x, `BSD-3-Clause` Copyright (c) 2020 Mapbox + `glfx.js` `MIT` + `d3-color` `BSD-3-Clause`, pre-v2 y
    GPL-compatible), **`maplibre-gl@4.7.1`** (`BSD-3-Clause`, `vendored_maplibre_gl_4.7.1_LICENSE_ee5fc05a0677.txt`), y los 5
    paquetes con `LICENSE` en tarball confirmados por banners (`ieee754`, `safe-buffer`, `object-assign`, `polybooljs`, `@plotly/d3`).
  - **Pendientes solo para artefactos históricos pre-`PKG-02C`:** `buffer`, `pad-left`, `repeat-string` (embebidos con banner
    inline MIT en `plotly.min.js`, sin entrada propia en `package-lock.json`), `native-promise-only@0.8.1` (sin archivo `LICENSE`
    en tarball), y los 33 paquetes no-dev del lock de Plotly sin archivo `LICENSE` en tarball — incluidos
    **`@mapbox/jsonlint-lines-primitives@2.0.2`** (`license=None`), **`xtend@2.2.0`** (`license=None`) y **`weak-map@1.0.8`**
    (`Apache-2.0` sin `LICENSE` en tarball). No se redistribuyen en los ejecutables `base` ni `native-parallax` de `PKG-02C`.

### 6.2. Non-Redistributed PyPI Reconciliation (`lxml-html-clean==0.4.7`)

- `lxml-html-clean==0.4.7` (`BSD-3-Clause`, updated in lockfiles via `#1061`) remains classified under
  `verified_not_redistributed_pypi` in `licenses/third_party/manifest.json` after real executable inventory verification
  confirms it is not packaged in `SkyClawApp.exe` (neither `base` nor `native-parallax` profile).

---

## 7. Retained Legal Reviews & Pending Phases

- **PR-LIC-02 (Copyleft Source & Relinking Mechanisms — Technical Preparation):**
  - Companion source & recombination package format: `SkyClawApp-<version>-<profile>-compliance-sources.zip`
    (profiles `base` and `native-parallax`), assembled via `scripts/empaquetar_fuentes_copyleft.py`
    and recombined via `scripts/recombinar_lgpl.py` following `docs/compliance/REBUILD_WITH_MODIFIED_LGPL.md`.
  - Covers the 5 `LGPL-2.1-or-later` libraries (`py7zr==1.1.3`, `inflate64==1.0.4`, `multivolumefile==0.2.3`,
    `pybcj==1.0.7`, `pyppmd==1.3.1` — LGPL-2.1 §6(a) materials; upstream vendored notices preserved verbatim
    inside their source archives, including `inflate64` `docs/LICENSES.txt` [Zlib] and `pyppmd`
    `docs/license_notices.rst` [7-zip/p7zip & pyzstd]) and the 4 `MPL-2.0` / composite libraries
    (`bidict==0.23.1`, `certifi==2026.10.19`, `grpcio==1.80.0` [full sdist preserving consolidated `LICENSE`
    and `etc/roots.pem`], `meteorjson==3.13.0` [68/81 `src/*.rs` MPL-2.0, 13 `Apache-2.0 OR MIT`, + 28 permissive
    vendored crates in `include/cargo` and `include/yyjson` (MIT)]). `meteorjson` is the Trail of Bits fork of `orjson`
    that `nicegui>=4.2` depends on; it replaces `orjson==3.11.9` (removed from every lockfile in `P1-D`).
  - `js:dompurify@3.5.1` and `js:mermaid@11.17.2` (bundled `dompurify@3.5.1`): owner elected `Apache-2.0` from their dual license (`Apache-2.0 OR MPL-2.0`) in `PR-LIC-05` (`B-LIC02-03` dual-license election resolved; carried forward in `P1-D`).
  - **Public distribution policy:** `GPL_MIGRATION_HOLD` is **CLOSED** (`PR-LIC-06`) and `RELEASE_PUBLICATION_HOLD` is **CLOSED** (`PR-LIC-07`).
    Tagged GitHub Releases (`.github/workflows/release.yml`) publish verified `SkyClawApp.exe`,
    `sbom.spdx.json`, Cosign keyless signature bundles and the companion `SkyClawApp-<version>-<profile>-compliance-sources.zip`
    with equivalent access from the same distribution point (LGPL-2.1 §6(d) and MPL-2.0 §3.2(a)) for both
    `base` and `native-parallax` profiles. `.github/workflows/ci.yml` remains restricted to build/verification
    without public executable uploads. Technical bundle readiness (`technical_bundle_valid`) does **not** grant
    external legal certification (`legal_certification=False`).
- **Owner Decisions Recorded in PR-LIC-05 & PR-LIC-06:**
  - `sky_claw/app/gui/assets/dragon_hero_bg.jpg`: generated by the owner with Grok Imagine; does not depict the Skyrim character (`OWNER_DECLARED_AI_ORIGIN`).
  - `sky_claw/app/gui/assets/emblema_draconato.webp`: brand emblem (winged dragon over a sword) generated by the owner with an AI tool (tool not specified by the owner); declared original, not derived from Bethesda/Skyrim marks; background removed and resized to 256 px for the bundle (`OWNER_DECLARED_AI_ORIGIN`, 2026-12-12).
  - `sky_claw/app/gui/assets/sky_claw.ico`: application icon, built by `scripts/generar_icono.py`; from 48 px up it is a crop of `dragon_hero_bg.jpg` inside a drawn frame, up to 32 px it is an eye drawn in that script (`OWNER_DECLARED_AI_ORIGIN`, same source image).
  - `sky_claw/app/gui/ornaments.py`, entries `cofre` (chest), `cuervo` (raven), `pandora` (runner) and `wrye_bash` (riveted shield) of `EMBLEMAS`: emblems generated as SVG by the owner with Google Gemini; for the bundle their colors were replaced with the theme's inks, and the shapes of `cuervo` were retouched (`OWNER_DECLARED_AI_ORIGIN`, 2026-12-24).
  - `parchment.png` (unused) and `stone_bg.png` (unknown origin): removed from the repository; stone backdrop replaced by pure CSS gradients.
  - `sky_claw/local/assets/auto_parallax_regla.py`: declared transcription of `src/XSEPlugin.cpp` from `doodlum/skyrim-auto-parallax` (`https://github.com/doodlum/skyrim-auto-parallax`, `GPL-3.0-only`), retained with SPDX header and attribution (`GPL3_ONLY_ATTRIBUTED`). First-party repository code is licensed under `GPL-3.0-or-later` (`LICENSE`, `pyproject.toml`, `PR-LIC-06`), and the combined frozen binary `SkyClawApp.exe` is distributed as a whole under **`GPL-3.0-only`**.
  - `skyclaw-mo2-bridge-plugin` (`sky_claw/local/mo2/plugin_bundle/skyclaw_bridge`): runs in-process inside Mod Organizer 2 (GPL) without bundling `mobase` or `PyQt6`; not a redistribution blocker.
  - Windows 10/11 supplies the Universal CRT. Install the [Microsoft Visual C++ x64 runtime](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist?view=msvc-170) separately when needed. The build excludes these DLLs and rejects their presence in the deliverable inventory. See [Microsoft redistribution terms](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files?view=msvc-170).
- **Remaining Pending Scope:** None in the `PR-LIC-01..07` compliance migration pipeline (`js:plotly` excluded from `SkyClawApp.exe` in `base` and `native-parallax` via `PKG-02C`; `GPL_MIGRATION_HOLD` closed in `PR-LIC-06`; `RELEASE_PUBLICATION_HOLD` closed in `PR-LIC-07`).

---

## 8. Embedded GUI Icon Geometry (Lucide `ISC` / Feather `MIT`)

Some GUI icons are not shipped as an icon package: their SVG path geometry is embedded as inline
strings in Sky-Claw source files, so it travels wherever that code does (both executables, the wheel
and the sdist). Components `icons:lucide` and `icons:feather` of `licenses/third_party/manifest.json`
register them; their verbatim license texts are listed below. Provenance was checked against the
published npm packages (tarball integrity verified against the registry in `LIC-AUDIT-2026-12`).

- **Lucide** (`lucide-static`, checked against `0.565.0`; `ISC`). Copyright (c) Lucide Contributors;
  the portions of Lucide derived from Feather are Copyright (c) Cole Bemis and licensed under `MIT`.
  Full text (`ISC` plus the `MIT` text for the Feather-derived portions):
  `licenses/third_party/texts/icons_lucide-static_0.565.0_LICENSE_668dcc528034.txt`.
  - `sky_claw/app/gui/icons.py`: `_ICON_ROCKET` (`rocket`), `_ICON_SWORDS` (`swords`),
    `_ICON_SHIELD_CHECK` (`shield-check`, arc radius rounded), `_ICON_LOCK` (`lock`) and
    `_ICON_UNLOCK` (`lock-open`). `lock` and `lock-open` are Feather-derived portions of Lucide.
  - `sky_claw/app/gui/views/forge_dashboard.py`: the search-field magnifier (`search`, as published in
    earlier releases such as `0.279.0` and `0.489.0`).
- **Feather** (`feather-icons`, checked against `4.29.2`; `MIT`). Copyright (c) 2013-2023 Cole Bemis.
  Full text: `licenses/third_party/texts/icons_feather-icons_4.29.2_LICENSE_308028e93fcf.txt`.
  - `sky_claw/app/gui/views/forge_dashboard.py`: the `_NAV` navigation icons (`box`, `alert-triangle`,
    `download` and `sliders`, some with coordinates rounded; the house of `Panel` is redrawn), the
    header gear (`settings`, with arcs merged) and the chat send button (`send`).

The remaining inline SVGs are Sky-Claw's own drawings: the startup screen icons of
`sky_claw/app/gui/icons.py` (`_ICON_ETAPA_LISTA`, `_ICON_ETAPA_EN_CURSO`, `_ICON_ETAPA_PENDIENTE` and
`_ICON_ALERTA`), the emblems of `sky_claw/app/gui/ornaments.py` (except the four declared in §7), and
the divider diamonds and the textures of `sky_claw/app/gui/styles.css` (brushed iron, vellum with its
four torn edges, braid, embers and three flame curtains).

The Hielo y fuego theme includes three standalone SVG files drawn for Sky-Claw with OpenAI Codex.
`sky_claw/app/gui/assets/dragon_hielo.svg` contains the dragon emblem,
`sky_claw/app/gui/assets/esquina.svg` the corner ornament, and
`sky_claw/app/gui/assets/medallas.svg` the sheet of 15 card emblems.
They use original SVG paths and gradients with no embedded images or third-party icon sets.

The Enterprise theme includes a wing emblem, line icons and a mountain landscape in
`sky_claw/app/gui/views/enterprise.py`. These inline SVGs were drawn for Sky-Claw with OpenAI Codex
using original paths and shapes.

---

## 9. Wrye Bash 315 headless laboratory

The experimental Stage 6 configuration uses a separately built Wrye Bash
sidecar and a pinned Mod Organizer 2 runtime. These notices identify the
components exercised by the laboratory.

- **Wrye Bash 315 and the headless sidecar** use GPL-3.0-or-later. The
  laboratory stages the Wrye Bash source, headless adapter, and license from
  the separate GPL build. The sidecar source corresponding to an executable
  must identify the exact revision, local changes, and build instructions.
  [Wrye Bash license](https://github.com/wrye-bash/wrye-bash/blob/v315/LICENSE.md)
- **Mod Organizer 2 2.5.2 and USVFS** use GPL-3.0. The laboratory pins the
  actual MO2 executable and USVFS DLLs by SHA-256. Their source records must
  identify the exact builds used, including any patches or build scripts.
  [Mod Organizer 2](https://github.com/ModOrganizer2/modorganizer/releases/tag/v2.5.2)
  [USVFS](https://github.com/ModOrganizer2/usvfs)
- **PyInstaller 6.10.0** uses GPL-2.0-or-later with a bootloader exception.
  Its wheel includes the license and exception text.
  [PyInstaller 6.10.0 license](https://pyinstaller.org/en/v6.10.0/license.html)
- **CPython 3.11.9 for Windows** includes its PSF and bundled-component
  notices in the embeddable archive.
  [CPython 3.11.9 license](https://github.com/python/cpython/blob/v3.11.9/LICENSE)
  [Official Windows archive](https://www.python.org/ftp/python/3.11.9/)

The stock MO2 profile-copy path uses the Sky-Claw plugin with the user's own
[MO2 2.5.2](https://github.com/ModOrganizer2/modorganizer/releases/tag/v2.5.2).
Neither executable profile includes MO2, USVFS, [LOOT](https://github.com/loot/loot/releases),
the game, mods, a prepared profile, or a Wrye Bash executable. Installing the
application alone does not enable the experimental unattended patch builder.
The separate leveled-list engine was checked against [upstream v315](https://github.com/wrye-bash/wrye-bash/tree/9b3e1c57a28f60580a6f15a7c0f5650a91781c89).
That reference identifies the upstream base. Local adapters, modifications
and the exact build recipe would also be required for a corresponding source offer.

These are the recorded revisions of the earlier experimental laboratory.
They do not identify the stock MO2 binary or a new auxiliary build.

| Component | Recorded source revision |
| --- | --- |
| Wrye Bash headless sidecar | `0b180a7c8d08da0bed4aad64d0b248ff1e618b9a` |
| Mod Organizer 2 | `5b6a443662320fb3788aefc045d7a5093c91abb8` |
| USVFS | `2d77ca77964b14eede3c68067e245090e70e9592` |

The earlier sidecar source seal records a test resource submodule. The copy of the
source included in the laboratory runtime has an empty submodule manifest.
Keep the separate source seal with the build records when reviewing this
component.

The [Stage 6 ADR](docs/adr/0020-etapa-6-desatendida-headless.md) records the
release boundary. Any proposed distribution requires a package-specific
inventory, the applicable license texts, and a review of the corresponding
source for the exact GPL binaries. This laboratory inventory is a draft for
that review.

---

## 10. Optional local speech tools

Sky-Claw ships two first-party scripts for the Asistente Arcano.
`sky_claw/app/gui/assets/voz.js` records microphone input and selects a local
Spanish voice through the browser's speech synthesis API.
`sky_claw/app/gui/assets/PrepararVoz.ps1` lets the user install the following
components separately. Sky-Claw distributions contain neither the recognition
engine nor the model weights or speech synthesis voices.

- [whisper.cpp b5907](https://github.com/ggml-org/whisper.cpp/releases/tag/b5907)
  for Windows x64, copyright (c) 2023–2026 The ggml authors,
  [MIT License](https://github.com/ggml-org/whisper.cpp/blob/b5907/LICENSE).
- [Whisper Base multilingual weights](https://huggingface.co/ggerganov/whisper.cpp/blob/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-base.bin)
  in GGML format, copyright (c) 2022 OpenAI,
  [MIT License](https://github.com/openai/whisper/blob/main/LICENSE).
