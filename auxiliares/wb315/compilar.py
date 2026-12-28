# SPDX-License-Identifier: GPL-3.0-or-later
# Sky-Claw, 26-12-2026. Selección explícita de la edición de lectura y su inventario.
"""Reconstruye localmente la edición independiente de WB315. No instala herramientas ni abre el juego."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import stat
import struct
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, NamedTuple

VERSION = "315.0.61.2"
COMMIT = "9b3e1c57a28f60580a6f15a7c0f5650a91781c89"
URL = "https://codeload.github.com/wrye-bash/wrye-bash/zip/" + COMMIT
META_SHA = "3ac1680a345520fa7ee9c50e2a752616e7058db360dccf553c51e2952ffa5862"
ZIP_SHA = "e044b7a595f32bf6936c966bac633a1aa803fff57bcb17eb192e2113c343370d"
EXE_SHA = "1f49fc4e29b1d618c88e3c47720b3b7f071d7f74088be4245d3771f979ef3ace"
ARBOL_SHA = "f76520dc517eb89b2437fa7b7a9239680a14614d3b36ab97f6d4800086bf4904"
PRODUCTO = "SkyClawWB315LL"
ARCHIVOS_PRODUCTO = 324
RAIZ = Path(__file__).absolute().parent
LIMITE = 64 * 1024**2
PARSER = "Mopy/bash/parsers.py"


class _Referencia(NamedTuple):
    version: str
    fuentes: str
    exe: str
    arbol: str
    cantidad: int


def _referencia(lectura: bool) -> _Referencia:
    if not lectura:
        return _Referencia(VERSION, ZIP_SHA, EXE_SHA, ARBOL_SHA, ARCHIVOS_PRODUCTO)
    from auxiliares.wb315_lectura import edicion

    return _Referencia(edicion.VERSION, edicion.ZIP_SHA, edicion.EXE_SHA, edicion.ARBOL_SHA, edicion.CANTIDAD)


def _sha(datos: bytes) -> str:
    return hashlib.sha256(datos).hexdigest()


def _verificar(datos: bytes, esperado: str, nombre: str) -> None:
    if _sha(datos) != esperado:
        raise ValueError(f"No coincide la huella de {nombre}")


def _json(valor: object) -> bytes:
    return (json.dumps(valor, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode()


def _local(p: Path) -> Path:
    p = p.absolute()
    if ".." in p.parts or p.drive.startswith("\\") or any(":" in parte for parte in p.parts[1:]):
        raise ValueError("Se necesita una ruta local sin redirecciones")
    for carpeta in (*reversed(p.parents), p):
        meta = carpeta.lstat()
        if stat.S_ISLNK(meta.st_mode) or getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("La ruta contiene un enlace")
    return p


def _leer(p: Path) -> bytes:
    p = _local(p)
    if not p.is_file() or p.stat().st_size > LIMITE:
        raise ValueError(f"Archivo ausente o demasiado grande ({p.name})")
    with p.open("rb") as f:
        datos = f.read(LIMITE + 1)
    if len(datos) > LIMITE:
        raise ValueError(f"Archivo demasiado grande ({p.name})")
    return datos


def _nuevo(p: Path, data: bytes) -> None:
    _local(p.parent)
    with p.open("xb") as f:
        f.write(data)


def receta() -> dict[str, Any]:
    datos = _leer(RAIZ / "procedencia.json").replace(b"\r\n", b"\n")
    _verificar(datos, META_SHA, "procedencia.json")
    valor: dict[str, Any] = json.loads(datos)
    return valor


def descargar(url: str) -> bytes:
    # Las únicas direcciones de entrada son la revisión fija y las ruedas del inventario verificado.
    with urllib.request.urlopen(url, timeout=90) as respuesta:
        if respuesta.status != 200 or respuesta.geturl() != url:
            raise ValueError("Origen de descarga inesperado")
        datos: bytes = respuesta.read(LIMITE + 1)
    if len(datos) > LIMITE:
        raise ValueError("Descarga demasiado grande")
    return datos


def originales(datos: bytes, esperados: dict[str, str]) -> dict[str, bytes]:
    """Lee sólo los nombres declarados. Ningún nombre de una entrada ZIP se usa para extraer a disco."""
    prefijo = f"wrye-bash-{COMMIT}/"
    elegidos = {str(prefijo + n).lower(): n for n in esperados}
    archivos: dict[str, bytes] = {}
    with zipfile.ZipFile(io.BytesIO(datos)) as z:
        for entrada in z.infolist():
            nombre = elegidos.get(entrada.filename.replace("\\", "/").lower())
            if nombre is None:
                continue
            if (
                nombre in archivos
                or entrada.orig_filename != prefijo + nombre
                or entrada.flag_bits & 1
                or stat.S_IFMT(entrada.external_attr >> 16) not in (0, stat.S_IFREG)
                or entrada.file_size > 2 * 1024**2
                or entrada.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            ):
                raise ValueError(f"Entrada ZIP no admitida para {nombre}")
            contenido = z.read(entrada)
            _verificar(contenido, esperados[nombre], nombre)
            archivos[nombre] = contenido
    if archivos.keys() != esperados.keys():
        raise ValueError("Faltan fuentes de Wrye Bash en la revisión indicada")
    return archivos


def adaptar(nombre: str, datos: bytes) -> bytes:
    """Único cambio de código en WB. Se reproduce también el formato de líneas de la edición."""
    if nombre == PARSER:
        cabecera, resto = datos.split(b"\n", 1)
        anterior = b"from .balt import Progress\n"
        uso = b"        with Progress(_('Export Scripts')) as progress:\n"
        if resto.count(anterior) != 1 or resto.count(uso) != 1:
            raise ValueError("No se reconoce parsers.py de v315")
        datos = (
            cabecera
            + b"\n# Modified in the Sky-Claw adaptation by 2026-11-11: import Progress only during\n"
            + b"# script export. Change documented here on 2026-12-26. See CHANGELOG.md.\n"
            + resto.replace(anterior, b"").replace(uso, b"        " + anterior + uso)
        )
    return datos.replace(b"\n", b"\r\n")


def adaptacion(carpeta: Path, esperados: dict[str, str]) -> dict[str, bytes]:
    archivos = {}
    for nombre, huella in esperados.items():
        datos = _leer(carpeta / nombre).replace(b"\r\n", b"\n")
        if nombre.startswith("ll315/") or nombre == "requirements-wb315.lock":
            datos = datos.replace(b"\n", b"\r\n")
        _verificar(datos, huella, nombre)
        archivos[nombre] = datos
    return archivos


def fuentes(datos: bytes, meta: dict[str, Any]) -> dict[str, bytes]:
    origen = originales(datos, meta["oficiales"])
    archivos = {n: adaptar(n, b) for n, b in origen.items()}
    registros = {
        n: {
            "git_blob": hashlib.sha1(b"blob " + str(len(b)).encode() + b"\0" + b).hexdigest(),
            "sha256": _sha(b),
            "included_sha256": _sha(archivos[n]),
        }
        for n, b in origen.items()
    }
    archivos.update(adaptacion(RAIZ / "adaptacion", meta["adaptacion"]))
    archivos["upstream.json"] = _json({**meta["upstream"], "files": registros})
    archivos["source-inventory.json"] = _json(
        {**meta["inventario"], "files": {k: _sha(v) for k, v in archivos.items()}}
    )
    archivos["SHA256SUMS.txt"] = "".join(f"{_sha(v)}  {k}\n" for k, v in sorted(archivos.items())).encode()
    return archivos


def _zip(archivos: dict[str, bytes], esperado: str) -> bytes:
    salida = io.BytesIO()
    with zipfile.ZipFile(salida, "w") as z:
        for nombre, contenido in sorted(archivos.items()):
            miembro = zipfile.ZipInfo(nombre, (2026, 12, 26, 0, 0, 0))
            miembro.create_system = 3
            miembro.external_attr = 0o100644 << 16
            z.writestr(miembro, contenido, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    datos = salida.getvalue()
    _verificar(datos, esperado, "ZIP de fuentes reconstruidas")
    return datos


def empaquetar(archivos: dict[str, bytes]) -> bytes:
    return _zip(archivos, ZIP_SHA)


def ruedas(tabla: dict[str, dict[str, str]], local: Path | None, salida: Path) -> None:
    salida.mkdir()
    for nombre, ficha in tabla.items():
        datos = _leer(local / nombre) if local is not None else descargar(ficha["url"])
        _verificar(datos, ficha["sha256"], nombre)
        _nuevo(salida / nombre, datos)


def verificar_resultado(build: Path, *, lectura: bool = False) -> dict[str, str]:
    """La coincidencia de la ayuda o del EXE aislado no acredita el directorio."""
    ref = _referencia(lectura)
    directorio = _local(build / "dist" / PRODUCTO)
    hashes = {}
    for item in directorio.rglob("*"):
        if _local(item).is_dir():
            continue
        hashes[item.relative_to(directorio).as_posix()] = _sha(_leer(item))
    if len(hashes) != ref.cantidad or hashes.get(PRODUCTO + ".exe") != ref.exe:
        raise ValueError("El ejecutable o el número de archivos difieren de la referencia")
    _verificar(
        json.dumps(hashes, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(),
        ref.arbol,
        "directorio completo",
    )
    informe = json.loads(_leer(build / "verification.json"))
    if (
        informe.get("files") != hashes
        or informe.get("version") != ref.version
        or informe.get("smoke") != "--help"
        or informe.get("inventory_sha256") != ref.arbol
        or informe.get("exe_sha256") != ref.exe
        or any(
            informe.get(k) is not False
            for k in ("installed", "legal_certification", "public_distribution_satisfied", "engine_run")
        )
    ):
        raise ValueError("El informe no coincide con los archivos")
    return hashes


def _entorno(raiz: Path) -> dict[str, str]:
    claves = {
        "COMSPEC",
        "SYSTEMDRIVE",
        "SYSTEMROOT",
        "WINDIR",
        "PATHEXT",
        "PROCESSOR_ARCHITECTURE",
        "NUMBER_OF_PROCESSORS",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() in claves}
    for nombre, sub in {
        "HOME": "home",
        "USERPROFILE": "home",
        "TEMP": "temp",
        "TMP": "temp",
        "TMPDIR": "temp",
        "APPDATA": "roaming",
        "LOCALAPPDATA": "local",
        "PYINSTALLER_CONFIG_DIR": "pyinstaller",
    }.items():
        carpeta = raiz / sub
        carpeta.mkdir(exist_ok=True)
        env[nombre] = str(_local(carpeta))
    win = Path(env["SYSTEMROOT"])
    env.update(
        PATH=os.pathsep.join(map(str, (Path(sys.base_prefix), win / "System32", win))),
        HOMEDRIVE=raiz.drive,
        HOMEPATH=env["HOME"][len(raiz.drive) :],
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONNOUSERSITE="1",
        PYTHONUTF8="1",
        PIP_NO_INDEX="1",
        PIP_NO_INPUT="1",
        PIP_CONFIG_FILE=os.devnull,
    )
    return env


def construir(destino: Path, paquete: Path, *, lectura: bool = False) -> None:
    env = _entorno(destino)
    base = Path(sys.base_prefix) / "python.exe"
    python = destino / "env/Scripts/python.exe"
    src = destino / "src"
    build = destino / "build"

    def ejecutar(programa: Path, *args: str | Path) -> None:
        subprocess.run(
            [programa, "-I", "-B", "-X", "utf8", *args],
            cwd=destino,
            env=env,
            stdin=subprocess.DEVNULL,
            check=True,
            timeout=900,
        )

    ejecutar(
        base,
        destino / "verify_wb315.py",
        paquete,
        "--expected-sha256",
        _referencia(lectura).fuentes,
        "--extract-to",
        src,
    )
    ejecutar(base, "-m", "venv", "--without-pip", destino / "env")
    ejecutar(
        base,
        "-m",
        "pip",
        "--python",
        python,
        "--isolated",
        "--disable-pip-version-check",
        "--no-input",
        "--no-cache-dir",
        "install",
        "--no-index",
        "--find-links",
        destino / "ruedas",
        "--no-deps",
        "--only-binary=:all:",
        "--no-compile",
        "--require-hashes",
        "-r",
        src / "requirements-wb315.lock",
    )
    ejecutar(python, src / "rebuild_wb315.py", "--output", build)
    verificar_resultado(build, lectura=lectura)


def _destino(p: Path) -> Path:
    p = p.absolute()
    _local(p.parent)
    if (
        not p.name
        or p.name in {".", ".."}
        or ":" in p.name
        or p.name.endswith((".", " "))
        or p.is_relative_to(RAIZ)
        or os.path.lexists(p)
    ):
        raise ValueError("Usá una carpeta nueva fuera del código de la receta")
    return p


def main(argv: list[str] | None = None) -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--destino",
        type=Path,
        required=True,
        help="Carpeta nueva fuera de la receta. Su directorio padre debe existir.",
    )
    origen = cli.add_mutually_exclusive_group(required=True)
    origen.add_argument("--upstream", type=Path, help="ZIP local del commit oficial de Wrye Bash")
    origen.add_argument("--descargar", action="store_true", help="Obtener ese ZIP de GitHub")
    modo = cli.add_mutually_exclusive_group(required=True)
    modo.add_argument("--solo-fuentes", action="store_true", help="Entregar las fuentes sin compilar")
    modo.add_argument("--ruedas", type=Path, help="Compilar con las ruedas ya descargadas en esta carpeta")
    modo.add_argument("--pypi", action="store_true", help="Descargar las 21 ruedas de PyPI y compilar")
    cli.add_argument("--lectura", action="store_true", help="Construir la edición experimental para entradas en sitio")
    args = cli.parse_args(argv)
    try:
        destino = _destino(args.destino)
        if args.lectura:
            if destino.is_relative_to(RAIZ.parent / "wb315_lectura"):
                raise ValueError("Usá una carpeta fuera de la edición de lectura")
            if __name__ == "__main__":
                sys.path.insert(0, str(RAIZ.parent.parent))
        ref = _referencia(args.lectura)
        if not args.solo_fuentes and (
            sys.platform != "win32"
            or sys.implementation.name != "cpython"
            or sys.version_info[:3] != (3, 11, 9)
            or struct.calcsize("P") != 8
            or not sys.flags.isolated
            or not sys.dont_write_bytecode
        ):
            raise ValueError("Para compilar usá CPython 3.11.9 x64 en Windows con -I -B")
        meta = receta()
        datos = descargar(URL) if args.descargar else _leer(args.upstream)
        archivos = fuentes(datos, meta)
        zip_bytes = empaquetar(archivos)
        if args.lectura:
            from auxiliares.wb315_lectura import edicion

            archivos = edicion.adaptar(zip_bytes)
            zip_bytes = _zip(archivos, ref.fuentes)
        destino.mkdir()
        paquete = destino / f"{PRODUCTO}-{ref.version}-gpl-sources.zip"
        _nuevo(paquete, zip_bytes)
        verificador = archivos["verify_wb315.py"]
        _nuevo(destino / "verify_wb315.py", verificador)
        _nuevo(
            destino / "SHA256SUMS.txt",
            f"{ref.fuentes}  {paquete.name}\n{_sha(verificador)}  verify_wb315.py\n".encode(),
        )
        sys.stdout.write(f"Fuentes comprobadas de {ref.version} en {paquete}\n")
        if not args.solo_fuentes:
            ruedas(meta["ruedas"], args.ruedas, destino / "ruedas")
            construir(destino, paquete, lectura=args.lectura)
            sys.stdout.write("Compilación local verificada. No se ejecutó ningún parche ni se instaló el auxiliar.\n")
        return 0
    except (OSError, ValueError, ImportError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        sys.stderr.write(f"No se completó la entrega. No uses resultados parciales. {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
