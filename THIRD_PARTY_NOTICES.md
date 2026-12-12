# Third-Party Notices

Sky-Claw incorporates or redistributes third-party open-source software, fonts,
and frontend libraries. Original verbatim license texts, `NOTICE` files, and
machine-verifiable SHA-256 hashes are stored in `licenses/third_party/` and
bundled inside `SkyClawApp.exe` (exportable via `SkyClawApp.exe --export-licenses <DIR>`).

> **Alcance legal y técnico de este documento:** Este archivo y `licenses/third_party/`
> documentan las atribuciones y textos verbatim verificados hasta `PR-LIC-07`
> (`nicegui==3.12.0`). El código propio de Sky-Claw se distribuye bajo **`GPL-3.0-or-later`**
> (ver `LICENSE`), y el ejecutable combinado `SkyClawApp.exe` bajo **`GPL-3.0-only`** por
> incluir `sky_claw/local/assets/auto_parallax_regla.py` (`GPL-3.0-only`).
> **No constituye certificación jurídica externa** (`legal_certification=False`): tras
> `PKG-02`, `PKG-02B`, `PKG-02C`, `PR-LIC-05`, `PR-LIC-05b`, `PR-LIC-06` y `PR-LIC-07`, **las
> 17 entradas frontend de NiceGUI efectivamente redistribuidas en `SkyClawApp.exe`** alcanzan
> `FULL_TEXT_VERIFIED` (incluidos `js:codemirror@6.0.2` [89/89 paquetes] y `js:mermaid@11.15.0`
> [83/83 paquetes runtime]), mientras que **`js:plotly@3.1.1` queda excluido de `SkyClawApp.exe`**
> en ambos perfiles (`base` y `native-parallax`) vía `sky_claw.spec` (módulo `nicegui.elements.plotly`
> y subárbol `nicegui/elements/plotly/` ausentes de los inventarios 03B), conservando sus textos
> históricos y estado `PENDING_DOCUMENTARY_EVIDENCE` únicamente para artefactos históricos
> previos. Las obligaciones de disponibilidad de código fuente y reemplazo/relinking de
> bibliotecas `LGPL-2.1-or-later` (`py7zr`, `inflate64`, `multivolumefile`, `pybcj`, `pyppmd`)
> y `MPL-2.0 §3.2` (`bidict`, `certifi`, `grpcio`, `orjson`) se satisfacen en cada release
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
| **Microsoft Windows Runtime (`ucrtbase.dll`, `api-ms-win-*.dll`, `ext-ms-win-*.dll`, `VCRUNTIME140.dll`, `VCRUNTIME140_1.dll`, `MSVCP140.dll`, `MSVCP140_1.dll`, `MSVCP140_2.dll`, `CONCRT140.dll`, `VCOMP140.dll`)** | Windows OS / MSVC Runtime | `PROPRIETARY_REDISTRIBUTABLE` | Covered by **GPLv3 §1 System Library Exception** (`PR-LIC-06`): standard OS UCRT and MSVC compiler runtime DLLs excluded from Corresponding Source; does **not** extend to third-party libraries outside the OS/compiler toolchain. |

---

## 4. Python Dependencies — Base Profile (87 redistributed packages)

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
| `docutils` | `0.22.4` | `Public-Domain AND BSD-2-Clause AND BSD-0-Clause AND PSF-2.0` | NO |
| `fastapi` | `0.136.1` | `MIT` | NO |
| `frozenlist` | `1.8.0` | `Apache-2.0` | NO |
| `googleapis-common-protos` | `1.75.0` | `Apache-2.0` | NO |
| `grpcio` | `1.80.0` | `Apache-2.0 AND BSD-3-Clause AND MPL-2.0` | YES_MPL_2_0_SEC_3_2 (PR-LIC-02) |
| `h11` | `0.16.0` | `MIT` | NO |
| `httpcore` | `1.0.9` | `BSD-3-Clause` | NO |
| `httptools` | `0.7.1` | `MIT` | NO |
| `httpx` | `0.28.1` | `BSD-3-Clause` | NO |
| `idna` | `3.15` | `BSD-3-Clause` | NO |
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
| `more-itertools` | `11.0.1` | `MIT` | NO |
| `multidict` | `6.9.1` | `Apache-2.0` | NO |
| `multivolumefile` | `0.2.3` | `LGPL-2.1-or-later` | YES_LGPL_2_1_SEC_6 (PR-LIC-02) |
| `nicegui` | `3.12.0` | `MIT` | NO |
| `opentelemetry-api` | `1.45.2` | `Apache-2.0` | NO |
| `opentelemetry-exporter-otlp-common` | `0.66b2` | `Apache-2.0` | NO |
| `opentelemetry-exporter-otlp-proto-common` | `1.45.2` | `Apache-2.0` | NO |
| `opentelemetry-exporter-otlp-proto-grpc` | `1.45.2` | `Apache-2.0` | NO |
| `opentelemetry-proto` | `1.45.2` | `Apache-2.0` | NO |
| `opentelemetry-sdk` | `1.45.2` | `Apache-2.0` | NO |
| `opentelemetry-semantic-conventions` | `0.66b2` | `Apache-2.0` | NO |
| `orjson` | `3.11.9` | `MPL-2.0 AND (Apache-2.0 OR MIT)` | YES_MPL_2_0_SEC_3_2 (PR-LIC-02) |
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
| `starlette` | `1.3.1` | `BSD-3-Clause` | NO |
| `tenacity` | `9.1.4` | `Apache-2.0` | NO |
| `tinycss2` | `1.5.1` | `BSD-3-Clause` | NO |
| `tomli-w` | `1.2.0` | `MIT` | NO |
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
| `pillow` | `13.0.0` | `MIT-CMU` | Full aggregated verbatim LICENSE preserved in `licenses/third_party/texts/` |

---

## 6. Vendored Frontend Libraries & Fonts (via `nicegui==3.12.0`, 18 entries)

Each vendored library/font below is registered individually in `licenses/third_party/manifest.json`
and verified directly against the exact `nicegui-3.12.0-py3-none-any.whl` bundle (`SHA-256: 1bdc6ef423f091afddc05ea3bcf5beac1b3c3d27081b0df243aaccf03e612434`),
its distributed `.js`/`.js.map` bundles, and official npm tarballs (not merely `package-lock.json`).
Full verbatim upstream license texts and `NOTICE` files are bundled for components with verified
exact versions and complete transitive bundle coverage (`FULL_TEXT_VERIFIED`); components whose
distributed bundles embed transitive dependencies lacking complete verbatim license coverage remain
explicitly marked `PENDING_DOCUMENTARY_EVIDENCE` (a short JS/CSS banner or top-level `LICENSE` alone
is **not** treated as complete transitive bundle coverage).

| Library | Version | Concluded License | Evidence Status | Document Coverage | Phase |
|---|---|---|---|---|---|
| quasar | `2.18.5` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `PR-LIC-01-IMPL` |
| vue | `3.5.22` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `PR-LIC-01-IMPL` |
| socket.io-client | `4.8.1` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `PR-LIC-01-IMPL` |
| immutable | `5.1.5` | `MIT` | `VERIFIED_EXACT_ARTIFACT` | `FULL_TEXT_VERIFIED` | `PR-LIC-04-PKG02` |
| DOMPurify (`dompurify`) | `3.4.0` | `Apache-2.0` (elected from `Apache-2.0 OR MPL-2.0`) | `SUPPORTED_BY_METADATA` | `FULL_TEXT_VERIFIED` | `PR-LIC-05` |
| leaflet + leaflet.draw | `1.9.4 / 1.0.4` | `BSD-2-Clause AND MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `PR-LIC-01-IMPL` |
| three.js | `r180` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `PR-LIC-01-IMPL` |
| sortablejs | `1.15.7` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `PR-LIC-01-IMPL` |
| xterm.js + addons | `5.5.0 / addon-fit 0.10.0 / addon-web-links 0.11.0` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `PR-LIC-04-PKG02` |
| tailwindcss (`@tailwindcss/browser`) | `4.1.13` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `PR-LIC-04-PKG02` |
| sass (dart-sass) | `1.94.0` | `MIT AND BSD-3-Clause AND Apache-2.0` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `PR-LIC-04-PKG02` |
| unocss (`core`, `runtime`, `preset-mini`, `preset-wind3`, `preset-wind4`, `extractor-arbitrary-variants`) | `66.6.0` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `PR-LIC-04-PKG02` |
| mermaid | `11.15.0` | `MIT AND ISC AND BSD-3-Clause AND Apache-2.0 AND Unlicense` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `PR-LIC-05` |
| codemirror | `6.0.2` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `PR-LIC-04-PKG02B` |
| apache-echarts + echarts-gl (+ `zrender`, `claygl`, `tslib`) | `echarts 6.0.0 / echarts-gl 2.0.9` | `Apache-2.0 AND BSD-3-Clause AND BSD-2-Clause AND 0BSD` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `PR-LIC-04-PKG02` |
| plotly.js | `3.1.1` | `NOASSERTION` | `NOT_REDISTRIBUTED_IN_EXECUTABLES` | `PENDING_DOCUMENTARY_EVIDENCE` (histórico; excluido en `base` y `native-parallax`) | `PR-LIC-04-PKG02C` |
| ag-grid-community | `34.2.0` | `MIT` | `VERIFIED_PRIMARY_SOURCE` | `FULL_TEXT_VERIFIED` | `PR-LIC-04-PKG02` |
| Roboto & Material Icons/Symbols (via NiceGUI) | `Material Icons 1.017 / Symbols 2.911 / Roboto 3.009` | `Apache-2.0` | `SUPPORTED_BY_METADATA` | `FULL_TEXT_VERIFIED` | `PR-LIC-01-IMPL` |

### 6.1. Original Copyright Notices, `NOTICE` Files & Transitive Bundle Audit (`PR-LIC-04 / PKG-02`)

- **`immutable` (`5.1.5`, `MIT`):** Verified directly from `nicegui/static/immutable.es.js` (`version="5.1.5"`).
  Copyright (c) 2014-present, Lee Byron and other contributors. Full verbatim license preserved in `licenses/third_party/texts/`.
- **`@tailwindcss/browser` (`4.1.13`, `MIT`):** Copyright (c) Tailwind Labs, Inc. Full verbatim `LICENSE` preserved.
- **`sass` (`1.94.0`, `MIT AND BSD-3-Clause AND Apache-2.0`):** Copyright (c) 2016, Google Inc. (Dart Sass) and
  Copyright 2012-2023 the Dart project authors and third-party Dart library authors. Full consolidated 86,113-byte
  `LICENSE` (covering Dart Sass, Dart SDK, and 40 compiled Dart dependencies including `MIT`, `BSD-3-Clause`, and
  `Apache-2.0` sections) preserved verbatim.
- **`unocss` (`66.6.0`, `MIT`):** Distributed files `nicegui/static/unocss/{core,preset-mini,preset-wind3,preset-wind4}.global.js`
  embed `@unocss/core`, `@unocss/runtime`, `@unocss/preset-mini`, `@unocss/preset-wind3`, `@unocss/preset-wind4`, and
  `@unocss/extractor-arbitrary-variants` (all `66.6.0`). All npm tarballs carry the byte-identical MIT `LICENSE`:
  Copyright (c) 2021-PRESENT Anthony Fu.
- **`xterm.js` (`@xterm/xterm@5.5.0`, `@xterm/addon-fit@0.10.0`, `@xterm/addon-web-links@0.11.0`, `MIT`):**
  Source map verification of `nicegui/elements/xterm/dist/index.js.map` confirms exactly those 3 packages. All 3
  individual verbatim `LICENSE` files are preserved: Copyright (c) 2017-2019 The xterm.js authors; Copyright (c) 2014-2016
  SourceLair Private Company; Copyright (c) 2012-2013 Christopher Jeffrey.
- **`apache-echarts` (`echarts@6.0.0`) & `echarts-gl` (`2.0.9`) + bundled transitives (`Apache-2.0 AND BSD-3-Clause AND BSD-2-Clause AND 0BSD`):**
  Source map verification of `nicegui/elements/echart/dist/*.js.map` confirms exactly 5 bundled npm packages, each
  with its individual verbatim license and required `NOTICE` preserved in `licenses/third_party/texts/`:
  - **Apache ECharts (`echarts@6.0.0`, `Apache-2.0` + `BSD-3-Clause` subcomponent `d3.js`):**
    `Apache ECharts — Copyright 2017-2025 The Apache Software Foundation. This product includes software developed at The Apache Software Foundation (https://www.apache.org/).`
    Includes verbatim `LICENSE`, `NOTICE`, and `licenses/LICENSE-d3` (`licenses/third_party/texts/vendored_echarts_6.0.0_LICENSE_d3_e1211892da0b.txt`, Copyright 2010-2016 Mike Bostock).
  - **`echarts-gl@2.0.9` (`BSD-3-Clause`):** Copyright (c) 2017, Baidu Inc.
  - **`zrender@6.0.0` (`BSD-3-Clause`):** Copyright (c) 2017, Baidu Inc.
  - **`claygl@1.3.0` (`BSD-2-Clause`):** Copyright (c) 2014, Yi Shen.
  - **`tslib@2.3.0` (`0BSD`):** Copyright (c) Microsoft Corporation.
- **`ag-grid-community` (`34.2.0`, `MIT`):** Source map confirms single bundled package `ag-grid-community@34.2.0`.
  Copyright (c) 2015-2025 AG GRID LTD. Full verbatim `LICENSE.txt` preserved.
- **`codemirror` (`6.0.2`, `MIT` — `FULL_TEXT_VERIFIED`, `PR-LIC-04 / PKG-02B`):**
  Source maps (`nicegui/elements/codemirror/dist/*.js.map`) confirm exactly **89** bundled npm packages (100% `MIT`,
  0 missing licenses):
  - **53 non-`@uiw` packages (confirmed in source maps — `1 + 30 + 17 + 1 + 1 + 3 = 53`):** `codemirror@6.0.2` (1),
    30 `@codemirror/*`, 17 `@lezer/*`, `@babel/runtime@7.28.4` (1), `@marijn/find-cluster-break@1.0.2` (1), and
    3 unscoped packages (`crelt@1.0.6`, `style-mod@4.1.2`, `w3c-keyname@2.2.8`)
    — all 53 npm tarballs audited (`0` unmapped), yielding **12 deduplicated verbatim MIT `LICENSE` files** preserved in
    `licenses/third_party/texts/` (preserving individual copyright holders: Marijn Haverbeke and others, Arun Srinivasan,
    Sebastian McKenzie and other contributors).
  - **36 `@uiw/*` packages (`@uiw/codemirror-themes@4.25.2` + 35 `@uiw/codemirror-theme-*@4.25.2`, confirmed in source maps):**
    upstream monorepo `https://github.com/uiwjs/react-codemirror` at exact tag **`v4.25.2`** declares `"workspaces": ["themes/**", ...]`
    and `"license": "MIT"` in `themes/*/package.json`, governed by the root verbatim `LICENSE`
    (`licenses/third_party/texts/vendored_uiw_react_codemirror_4.25.2_LICENSE_fd1f049b3bb5.txt`, `MIT License — Copyright (c) 2021 uiw`).
- **`mermaid` (`11.15.0`, `MIT AND ISC AND BSD-3-Clause AND Apache-2.0 AND Unlicense` — `FULL_TEXT_VERIFIED`, `PR-LIC-04 / PKG-02B` + `PR-LIC-05`):**
  Direct bundle inspection of `nicegui/elements/mermaid/dist/*.js` (47 chunks, imported from `mermaid/dist/mermaid.esm.min.mjs`)
  differentiates:
  - **Confirmed embedded in bundle:** `mermaid@11.15.0` (Copyright (c) 2014 - 2022 Knut Sveidqvist, `MIT`), `cytoscape@3.33.1`,
    `lodash-es`, `js-yaml@4.1.1`, `dompurify@3.4.0` (`Apache-2.0` elected from `Apache-2.0 OR MPL-2.0`, `PR-LIC-05`), `d3` / `d3-*` (`ISC` / `BSD-3-Clause`),
    `dagre-d3-es@7.0.14`, `katex@0.16.25`, `chevrotain`, `dayjs@1.11.19`, `marked@16.3.0`, `khroma@2.1.0` (`MIT`, verified verbatim
    from npm tarball `license` file despite omitted `package.json` metadata).
  - **Conservative verified runtime superset (inferred — no transitive `node_modules` source maps in upstream `mermaid.esm.min.mjs`):**
    all **83/83** runtime packages in `nicegui/elements/mermaid/package-lock.json` (excluding compile-time `@types/*`) have
    verbatim `LICENSE` files in their npm tarballs (**0 missing**, **0 `NOTICE` files**, **0 GPL/LGPL/proprietary**), deduplicated
    by exact LF SHA-256 into **58 verbatim `LICENSE` files** preserved in `licenses/third_party/texts/`. For bundled `dompurify@3.4.0`,
    the owner elected `Apache-2.0` in `PR-LIC-05` (`source_obligation: NONE`, `B-LIC02-03` dual-license election resolved).
- **`plotly.js` (`3.1.1`, `NOASSERTION` — `NOT_REDISTRIBUTED_IN_EXECUTABLES` / `PENDING_DOCUMENTARY_EVIDENCE` histórico, `PR-LIC-04 / PKG-02C`):**
  **Excluido de `SkyClawApp.exe` en ambos perfiles (`base` y `native-parallax`)** mediante `sky_claw.spec` (`excludes` para
  `nicegui.elements.plotly` y filtro acotado a `nicegui/elements/plotly/` antes de exportar el Analysis TOC y construir el
  ejecutable; Sky-Claw tiene `0` consumidores de Plotly). Los textos verbatim ya recolectados se preservan únicamente como
  antecedente histórico para artefactos previos a `PKG-02C`:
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
    and `etc/roots.pem`], `orjson==3.11.9` [73/88 `src/*.rs` MPL-2.0 + 34 permissive vendored crates]).
  - `js:dompurify@3.4.0` and `js:mermaid@11.15.0` (bundled `dompurify@3.4.0`): owner elected `Apache-2.0` from their dual license (`Apache-2.0 OR MPL-2.0`) in `PR-LIC-05` (`B-LIC02-03` dual-license election resolved).
  - **Public distribution status:** `GPL_MIGRATION_HOLD` is **CLOSED** (`PR-LIC-06`) and `RELEASE_PUBLICATION_HOLD` is **CLOSED** (`PR-LIC-07`).
    Tagged GitHub Releases (`.github/workflows/release.yml`) publish verified `SkyClawApp.exe`,
    `sbom.spdx.json`, Cosign keyless signature bundles and the companion `SkyClawApp-<version>-<profile>-compliance-sources.zip`
    with equivalent access from the same distribution point (LGPL-2.1 §6(d) and MPL-2.0 §3.2(a)) for both
    `base` and `native-parallax` profiles. `.github/workflows/ci.yml` remains restricted to build/verification
    without public executable uploads. Technical bundle readiness (`technical_bundle_valid`) does **not** grant
    external legal certification (`legal_certification=False`).
- **Owner Decisions Recorded in PR-LIC-05 & PR-LIC-06:**
  - `sky_claw/app/gui/assets/dragon_hero_bg.jpg`: generated by the owner with Grok Imagine; does not depict the Skyrim character (`OWNER_DECLARED_AI_ORIGIN`).
  - `sky_claw/app/gui/assets/emblema_draconato.webp`: brand emblem (winged dragon over a sword) generated by the owner with an AI tool (tool not specified by the owner); declared original, not derived from Bethesda/Skyrim marks; background removed and resized to 256 px for the bundle (`OWNER_DECLARED_AI_ORIGIN`, 2026-12-12).
  - `parchment.png` (unused) and `stone_bg.png` (unknown origin): removed from the repository; stone backdrop replaced by pure CSS gradients.
  - `sky_claw/local/assets/auto_parallax_regla.py`: declared transcription of `src/XSEPlugin.cpp` from `doodlum/skyrim-auto-parallax` (`https://github.com/doodlum/skyrim-auto-parallax`, `GPL-3.0-only`), retained with SPDX header and attribution (`GPL3_ONLY_ATTRIBUTED`). First-party repository code is licensed under `GPL-3.0-or-later` (`LICENSE`, `pyproject.toml`, `PR-LIC-06`), and the combined frozen binary `SkyClawApp.exe` is distributed as a whole under **`GPL-3.0-only`**.
  - `skyclaw-mo2-bridge-plugin` (`sky_claw/local/mo2/plugin_bundle/skyclaw_bridge`): runs in-process inside Mod Organizer 2 (GPL) without bundling `mobase` or `PyQt6`; not a redistribution blocker.
  - Microsoft Windows Runtime DLLs (`ucrtbase.dll`, `api-ms-win-*.dll`, `ext-ms-win-*.dll`, `VCRUNTIME140*.dll`, `MSVCP140*.dll`, `CONCRT140.dll`, `VCOMP140.dll`): standard Windows OS UCRT and MSVC compiler runtime libraries covered strictly by the **GPLv3 §1 System Library Exception** (`PR-LIC-06`), excluded from Corresponding Source; does not exempt any third-party library outside the OS/compiler toolchain.
- **Remaining Pending Scope:** None in the `PR-LIC-01..07` compliance migration pipeline (`js:plotly` excluded from `SkyClawApp.exe` in `base` and `native-parallax` via `PKG-02C`; `GPL_MIGRATION_HOLD` closed in `PR-LIC-06`; `RELEASE_PUBLICATION_HOLD` closed in `PR-LIC-07`).
