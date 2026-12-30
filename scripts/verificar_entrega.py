"""Cotejo de los adjuntos de Sky-Claw antes de subirlos y antes de publicar el borrador.

El verificador no firma ni publica. Trabaja con archivos locales y la respuesta de
GitHub que recibe el workflow. Mantiene separado el auxiliar externo de Wrye Bash.
"""

from __future__ import annotations

import argparse
import io
import re
import stat
import sys
import zipfile
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.recombinar_lgpl import (
    cargar_json_estricto,
    sha256_archivo,
    verificar_paquete_cumplimiento,
    verificar_sin_reparse_en_cadena,
)

PERFILES = {"base": "SkyClawApp.exe", "native-parallax": "SkyClawApp-native-parallax.exe"}
# git archive recibe sólo material de construcción y avisos del commit comprobado.
# No se reenvían fixtures, evidencias de validación ni archivos del laboratorio.
_ARCHIVOS = (
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "README.md",
    "CHANGELOG.md",
    ".python-version",
    "pyproject.toml",
    "sky_claw.spec",
    "build.bat",
    "SkyClawApp.bat",
    "requirements-build.lock",
    "requirements.lock",
    "requirements-native-parallax.lock",
    "uv.lock",
    ".github/workflows/ci.yml",
    ".github/workflows/release.yml",
)
_DIRECTORIOS = ("sky_claw/", "scripts/", "licenses/", "docs/compliance/")
RUTAS_FUENTE = (*_ARCHIVOS, *_DIRECTORIOS)
_EXTENSIONES = frozenset(
    {
        ".py",
        ".cs",
        ".csproj",
        ".pas",
        ".js",
        ".css",
        ".json",
        ".yaml",
        ".md",
        ".txt",
        ".ico",
        ".jpg",
        ".webp",
        ".woff2",
    }
)
# Ambos perfiles incluyen el tema «Hielo y fuego» (THIRD_PARTY_NOTICES.md).
# Sus fuentes son obligatorias. Admitir la extensión en general también dejaría
# pasar SVG ajenos entre los scripts o los avisos.
_SVG_DEL_TEMA = frozenset(
    {
        "sky_claw/app/gui/assets/dragon_hielo.svg",
        "sky_claw/app/gui/assets/esquina.svg",
        "sky_claw/app/gui/assets/medallas.svg",
    }
)
# Los dos perfiles sirven estos archivos. Sólo se permite este script de PowerShell por su ruta exacta.
_PREPARADOR_DE_VOZ = "sky_claw/app/gui/assets/PrepararVoz.ps1"
_OBLIGATORIOS = frozenset(
    {
        *_SVG_DEL_TEMA,
        _PREPARADOR_DE_VOZ,
        "sky_claw/app/gui/assets/voz.js",
        "LICENSE",
        "sky_claw/__main__.py",
        "scripts/sqlite_fijado.py",
        "scripts/runtime_windows.py",
        "scripts/compilar_numpy_windows.py",
        "scripts/numpy_build_windows.txt",
        "scripts/smoke_frozen_executable.py",
        "uv.lock",
        "scripts/build_controlado.py",
        "scripts/empaquetar_fuentes_copyleft.py",
        "scripts/verificar_entrega.py",
        ".github/workflows/release.yml",
    }
)


def verificar_archivo_fuentes(archivo: zipfile.ZipFile, commit: str) -> None:
    nombres = {p.filename for p in archivo.infolist() if not p.is_dir()}
    if archivo.comment != commit.encode("ascii") or not nombres.issuperset(_OBLIGATORIOS):
        raise ValueError("Identidad o recetas de construcción ausentes en las fuentes")
    for nombre in nombres:
        if nombre in _ARCHIVOS or nombre in _SVG_DEL_TEMA or nombre == _PREPARADOR_DE_VOZ:
            continue
        ruta = PurePosixPath(nombre)
        if not nombre.startswith(_DIRECTORIOS) or ruta.suffix.lower() not in _EXTENSIONES:
            raise ValueError(f"Archivo ajeno a la entrega de fuentes: {nombre}")


def verificar_perfil(carpeta: Path, perfil: str, version: str, commit: str) -> dict[str, str]:
    """Valida un directorio plano y su ZIP asociado. Un adjunto adicional también invalida el lote."""
    if (
        perfil not in PERFILES
        or not re.fullmatch(r"[0-9][a-zA-Z0-9.+_-]{0,95}", version)
        or not re.fullmatch(r"[0-9a-f]{40}", commit)
    ):
        raise ValueError("Versión, perfil o commit inválidos")
    exe = PERFILES[perfil]
    sbom = f"sky-claw-{version}-{perfil}-sbom.spdx.json"
    fuentes = f"SkyClawApp-{version}-{perfil}-compliance-sources.zip"
    esperados = {exe, sbom, fuentes, exe + ".bundle.json", fuentes + ".bundle.json"}
    verificar_sin_reparse_en_cadena(carpeta, etiqueta="lote")
    if {p.name for p in carpeta.iterdir()} != esperados:
        raise ValueError(f"Lote de {perfil} incompleto o con archivos ajenos")
    huellas: dict[str, str] = {}
    for nombre in sorted(esperados):
        p = carpeta / nombre
        verificar_sin_reparse_en_cadena(p, etiqueta=nombre)
        info = p.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size == 0 or info.st_nlink != 1:
            raise ValueError(f"Adjunto inválido o vacío: {nombre}")
        huellas[nombre] = sha256_archivo(p)[0]

    # La firma la crea Cosign en el job de build. Aquí se coteja la entrega exacta.
    paquete = carpeta / fuentes
    veredicto = verificar_paquete_cumplimiento(
        paquete,
        expected_commit=commit,
        expected_profile=perfil,
        expected_exe_sha256=huellas[exe],
    )
    if veredicto.get("technical_bundle_valid") is not True or veredicto.get("zip_sha256") != huellas[fuentes]:
        raise ValueError(f"No coinciden el EXE y sus fuentes: {veredicto.get('errors')}")
    with zipfile.ZipFile(paquete) as z:
        m = cargar_json_estricto(z.read("compliance_manifest.json"))
        evidencias = m.get("evidence_03b_sha256")
        if (
            m.get("app_version") != version
            or m.get("exe_bytes") != (carpeta / exe).stat().st_size
            or m.get("retained_legal_blockers") != []
            or m.get("legal_certification") is not False
            or m.get("public_distribution_satisfied") is not False
            or not isinstance(evidencias, dict)
            or evidencias.get("sbom_spdx_json") != huellas[sbom]
        ):
            raise ValueError("La versión, el inventario o los bloqueos del paquete no coinciden")
        with zipfile.ZipFile(io.BytesIO(z.read(m["app_source_archive"]))) as app:
            verificar_archivo_fuentes(app, commit)
    return huellas


def verificar_lote(raiz: Path, version: str, commit: str) -> dict[Path, str]:
    if {p.name for p in raiz.iterdir()} != set(PERFILES):
        raise ValueError("Se requieren los dos perfiles sin carpetas adicionales")
    return {
        raiz / perfil / nombre: digest
        for perfil in PERFILES
        for nombre, digest in verificar_perfil(raiz / perfil, perfil, version, commit).items()
    }


def comprobar_borrador(respuesta: Mapping[str, Any], numero: int, version: str, lote: Mapping[Path, str]) -> None:
    """Cruza nombre, estado, tamaño y digest de cada adjunto servido por la API de Releases."""
    if (
        respuesta.get("draft") is not True
        or respuesta.get("tag_name") != "v" + version
        or numero <= 0
        or respuesta.get("id") != numero
    ):
        raise ValueError("El destino no es el borrador de esta versión")
    pendientes = {p.name: (p.stat().st_size, "sha256:" + h) for p, h in lote.items()}
    adjuntos = respuesta.get("assets")
    if (
        len(pendientes) != len(lote)
        or not pendientes
        or not isinstance(adjuntos, list)
        or len(adjuntos) != len(pendientes)
    ):
        raise ValueError("Inventario remoto incompleto")
    for adjunto in adjuntos:
        if not isinstance(adjunto, dict) or adjunto.get("state") != "uploaded":
            raise ValueError("Carga incompleta")
        nombre = adjunto.get("name")
        if not isinstance(nombre, str) or pendientes.pop(nombre, None) != (adjunto.get("size"), adjunto.get("digest")):
            raise ValueError("El adjunto remoto no coincide con el lote")
    if pendientes:
        raise ValueError("Faltan adjuntos")


def notas(lote: Mapping[Path, str]) -> str:
    return (
        "## Instalación y fuentes correspondientes\n\n"
        "Elegí un perfil de Windows x64. Cada ejecutable tiene en esta misma entrega su ZIP de fuentes "
        "y avisos, las instrucciones para recombinar las bibliotecas LGPL, el inventario SPDX y "
        "los comprobantes de firma del EXE y del ZIP. Usá el ZIP que contiene el nombre del perfil.\n\n"
        "- SkyClawApp.exe corresponde a base. SkyClawApp-native-parallax.exe corresponde a native-parallax.\n"
        "- La aplicación combinada se distribuye bajo GPL-3.0-only. El código propio de Sky-Claw "
        "es GPL-3.0-or-later. Se conservan las licencias de terceros. Sin garantía.\n"
        "- [Microsoft Visual C++ x64](https://learn.microsoft.com/es-es/cpp/windows/latest-supported-vc-redist?view=msvc-170), "
        "[Mod Organizer 2](https://github.com/ModOrganizer2/modorganizer/releases) y "
        "[LOOT](https://github.com/loot/loot/releases) se obtienen de sus distribuidores oficiales.\n"
        "- No se incluyen Skyrim, mods, perfiles ni el auxiliar SkyClawWB315LL. Esta descarga por sí sola "
        "no habilita la creación desatendida del parche. La prueba de laboratorio abarca listas niveladas "
        "con un máximo de 2.048 rutas filtradas y deja el parche inactivo. "
        "La ruta asistida requiere [Wrye Bash](https://github.com/wrye-bash/wrye-bash/releases).\n\n"
        "### SHA-256\n\n~~~text\n" + "".join(f"{h}  {p.name}\n" for p, h in sorted(lote.items())) + "~~~\n"
    )


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("modo", choices=("perfil", "lote", "borrador"))
    p.add_argument("--raiz", type=Path, required=True)
    p.add_argument("--version", required=True)
    p.add_argument("--commit", required=True)
    p.add_argument("--perfil", choices=sorted(PERFILES))
    p.add_argument("--id", type=int)
    p.add_argument("--respuesta", type=Path)
    p.add_argument("--notas", type=Path)
    args = p.parse_args()
    if args.modo == "perfil":
        if not args.perfil:
            p.error("Falta el perfil")
        huellas = verificar_perfil(args.raiz, args.perfil, args.version, args.commit)
        print(f"{args.perfil}: {len(huellas)} adjuntos verificados")
        return
    lote = verificar_lote(args.raiz, args.version, args.commit)
    if args.modo == "borrador":
        if not args.id or not args.respuesta:
            p.error("Falta el identificador o la respuesta de GitHub")
        comprobar_borrador(cargar_json_estricto(args.respuesta.read_bytes()), args.id, args.version, lote)
        return
    if not args.notas:
        p.error("Falta el archivo de notas")
    with args.notas.open("x", encoding="utf-8", newline="\n") as salida:
        salida.write(notas(lote))
    for archivo in sorted(lote):
        print(archivo.as_posix())


if __name__ == "__main__":
    main()
