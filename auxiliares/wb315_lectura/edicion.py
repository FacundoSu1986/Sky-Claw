# SPDX-License-Identifier: GPL-3.0-or-later
# Sky-Claw, 30-12-2026. Segundo resultado admitido, el que sale con el Python de python.org.
"""Nueva edición de lectura, derivada sólo del ZIP de fuentes verificado.

Las modificaciones fechadas del 26 de diciembre de 2026 se aplican en memoria.
La edición anterior y los archivos originales permanecen intactos.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path

from auxiliares.wb315 import compilar as base

VERSION = "315.0.63.1"
ZIP_SHA = "173d12efd357beb17bebdc68032a48bca85bb58ecf075508f277ea91b3ecc98e"
# El primero salió de la PC donde se probó con MO2. El otro sale con el Python de python.org en cualquier Windows.
EXE_SHA = "cd854c15d2ae0a8662aa29f9f863f7ce76a04d31a1be2d9a0a3f40f4b72c729a"
ARBOL_SHA = "70a59563e81a0ddc4dd67a2303d715f942cb2da5f584833718ef31e8fb57dc99"
EXE_UNICO_SHA = "5042704c130915e55b42d32827cfeab7830461ed789806eb9ea37c1ba955cf86"
ARBOL_UNICO_SHA = "aed8f0a0134cceda69c88dfc427c3d0ffa7a786d4899be92856d7454d0e06453"
CANTIDAD = 327
PROTOCOLO = "wb315-ll-read/1"
EDICION = "wb315-lectura-v1"
_RAIZ = Path(__file__).absolute().parent
_MODULOS = ("motor", "vista", "recursos")
_BOLT = "Mopy/bash/bolt.py"
_CAMBIO = "Sky-Claw 26-12-2026. Lectura de tablas en memoria en StringTable.loadFile."
_FECHA = "# Sky-Claw 26-12-2026. Edición de lectura en sitio, GPL-3.0-or-later.\n"


def _mod(texto: str, antes: str, despues: str, n: int = 1) -> str:
    if texto.count(antes) != n:
        raise ValueError("La base no coincide con la edición esperada")
    return texto.replace(antes, despues)


def _json(doc: object) -> bytes:
    return (json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def adaptar_entrada(texto: str) -> str:
    texto = _mod(texto, "wb315-ll-profile/1", PROTOCOLO)
    texto = _mod(
        texto,
        '    "inputs_sha256",\n    "output_root",',
        '    "inputs_sha256",\n    "view_sha256",\n    "output_root",',
    )
    texto = _mod(
        texto, '("profile_fingerprint", "manifest_sha256")', '("profile_fingerprint", "manifest_sha256", "view_sha256")'
    )
    texto = _mod(
        texto,
        '    actual = {name: digest(root / "game/Data" / name) for name in request["load_order"]}',
        """    from portable315.vista import exigir_primarios, leer
    view = leer(root, request["view_sha256"])
    exigir_primarios(root,view["active"])
    if view["active"] != request["load_order"] or view["profile"] != request["profile"]:
        raise ValueError("El perfil o el orden no coincide con la vista")
    actual = {name: view["files"][name]["sha256"] for name in request["load_order"]}""",
    )
    texto = _mod(
        texto,
        'merger = root / "Mopy/bash/patcher/patchers/mergers.py"',
        'merger = Path(sys.executable).parent / "sources/Mopy/bash/patcher/patchers/mergers.py"',
    )
    texto = _mod(
        texto,
        """            from portable315.build import build

            builder = build""",
        """            from portable315.motor import construir
            from portable315.vista import leer

            def builder(root):
                return construir(root, leer(root, request["view_sha256"]))""",
    )
    texto = _mod(
        texto,
        '            resources=built["resources"],',
        '            resources=built["resources"],\n            view_sha256=request["view_sha256"],',
    )
    texto = _mod(
        texto,
        '                        "artifact",\n',
        '                        "artifact",\n                        "resources",\n',
    )
    return _FECHA + texto.replace("una copia física", "una vista de entradas externas")


def _layout(texto: str) -> str:
    texto = _mod(texto, "wb315-perfiles-v2", EDICION)
    texto = _mod(
        texto,
        '    datos = json.loads(pj.read_text(encoding="utf-8"))',
        '''    from portable315.bridge_entry import digest, read_json
    datos = read_json(pj)
    session = root / "runs" / ident / "snapshot"''',
    )
    texto = _mod(
        texto,
        '        or datos.get("run_id") != ident',
        """        or set(datos) != {"edition", "run_id", "manifest_sha256", "view_sha256"}
        or datos.get("run_id") != ident
        or datos.get("manifest_sha256") != digest(session / "manifest.json")
        or datos.get("view_sha256") != digest(session / "vista.json")""",
    )
    # La sesión de lectura no crea una instancia de MO2 ni una copia del juego.
    texto = _mod(
        texto,
        """    portable = root / "instances" / ident / "mo2/portable.txt"
    regular(portable)
    info = portable.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("se exige MO2 portable")""",
        """    data = game / "Data"
    regular(data)
    if not data.is_dir() or set(game.iterdir()) != {data, game / "Skyrim.ccc"}:
        raise ValueError("se exige un directorio de trabajo sin juego")
    if any(p.name != "Bashed Patch, 0.esp" for p in data.iterdir()):
        raise ValueError("la salida contiene otras entradas")""",
    )
    return _FECHA + texto.replace("import json\n", "")


def _tabla(origen: bytes) -> bytes:
    texto = origen.decode().replace("\r\n", "\n")
    texto = _mod(
        texto,
        "    def loadFile(self, path, progress, lang=u'english'):",
        "    # "
        + _CAMBIO
        + "\n    def loadFile(self, path, progress, lang=u'english'):\n        from io import BytesIO",
    )
    texto = _mod(
        texto,
        """            canon_path = canonize_ci_path(path)
            with open(canon_path, u'rb') as ins:""",
        """            memoria = isinstance(path, BytesIO)
            canon_path = path.stail if memoria else canonize_ci_path(path)
            with (path if memoria else open(canon_path, u'rb')) as ins:""",
    )
    texto = _mod(
        texto,
        "            deprint(u'Error loading string file:',",
        "            if isinstance(path, BytesIO):\n                raise\n            deprint(u'Error loading string file:',",
    )
    return texto.replace("\n", "\r\n").encode()


def adaptar_reconstruccion(texto: str) -> str:
    """Una generación anterior puede haber creado un paquete ajeno a la rueda de comtypes."""
    texto = _mod(
        texto,
        "    installed = list(metadata.distributions())",
        """    if os.path.lexists(Path(sys.prefix) / "Lib/site-packages/comtypes/gen"):
        raise ValueError("comtypes already has generated modules, use a fresh venv")
    installed = list(metadata.distributions())""",
    )
    texto = _mod(
        texto,
        "    if not required.issubset(modules)",
        '    if "comtypes.gen" in modules or not required.issubset(modules)',
    )
    extras = ", ".join('"portable315.' + n + '"' for n in _MODULOS)
    return _FECHA + _mod(texto, '"portable315.build"}', '"portable315.build", ' + extras + "}")


def adaptar(paquete: bytes) -> dict[str, bytes]:
    """Construir la variante desde el inventario exacto de la edición independiente."""
    if _sha(paquete) != base.ZIP_SHA:
        raise ValueError("ZIP de la edición base no reconocido")
    with zipfile.ZipFile(io.BytesIO(paquete)) as z:
        archivos = {n: z.read(n) for n in z.namelist()}
    inventario = json.loads(archivos.pop("source-inventory.json"))
    archivos.pop("SHA256SUMS.txt")
    if inventario["files"] != {k: _sha(v) for k, v in archivos.items()}:
        raise ValueError("Inventario base inválido")
    for nombre in _MODULOS:
        codigo = base._leer(_RAIZ / (nombre + ".py")).replace(b"\r\n", b"\n")
        archivos[f"portable315/{nombre}.py"] = codigo
    archivos["portable315/bridge_entry.py"] = adaptar_entrada(archivos["portable315/bridge_entry.py"].decode()).encode()
    archivos["portable315/layout.py"] = _layout(archivos["portable315/layout.py"].decode()).encode()
    archivos[_BOLT] = _tabla(archivos[_BOLT])
    repo = json.loads(archivos["upstream.json"])
    repo["files"][_BOLT]["included_sha256"] = _sha(archivos[_BOLT])
    repo["modified"][_BOLT] = {"change": _CAMBIO, "normalized_sha256": _sha(archivos[_BOLT].replace(b"\r\n", b"\n"))}
    archivos["upstream.json"] = _json(repo)
    recursos = _mod(archivos["version.txt"].decode(), "315, 0, 61, 2", "315, 0, 63, 1", 2)
    archivos["version.txt"] = (
        _mod(recursos, base.VERSION, VERSION, 2).replace("Source edition 61", "Read edition 63").encode()
    )
    guia = _mod(archivos["REBUILD_WB315_AUX.md"].decode(), base.VERSION, VERSION, 2)
    archivos["REBUILD_WB315_AUX.md"] = _mod(
        _mod(guia, "wb315-ll-profile/1", PROTOCOLO), "wb315-perfiles-v2", EDICION
    ).encode()
    archivos["CHANGELOG.md"] += (
        "\n- 26 de diciembre de 2026, edición "
        + VERSION
        + ". Derivada del ZIP "
        + base.ZIP_SHA
        + ". Nuevo adaptador para leer ganadores externos de MO2, BSA y tablas en memoria. "
        "Se cambian contrato de entrada, validación de sesión, recursos de versión, reconstrucción, "
        "verificación e inventarios. Se conserva el algoritmo v315. " + _CAMBIO + "\n"
    ).encode()
    modulos = ", ".join('"portable315/' + n + '.py"' for n in _MODULOS)
    ver = _mod(archivos["verify_wb315.py"].decode(), base.VERSION, VERSION)
    archivos["verify_wb315.py"] = (
        _FECHA + _mod(ver, "REQUIRED = frozenset({", "REQUIRED = frozenset({\n    " + modulos + ",")
    ).encode()
    archivos["rebuild_wb315.py"] = adaptar_reconstruccion(archivos["rebuild_wb315.py"].decode()).encode()
    inventario.update(version=VERSION, protocol=PROTOCOLO, edition=EDICION, parent_zip_sha256=base.ZIP_SHA)
    inventario["modified"].append(_BOLT)
    inventario["files"] = {k: _sha(v) for k, v in archivos.items()}
    archivos["source-inventory.json"] = _json(inventario)
    archivos["SHA256SUMS.txt"] = "".join(f"{_sha(v)}  {k}\n" for k, v in sorted(archivos.items())).encode()
    return archivos
