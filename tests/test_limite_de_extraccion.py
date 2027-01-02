"""Descomprimir un archivo no llena el disco ni deja una instalación a medias (#1271, punto 1).

Propiedad: *el límite solo protege si TODOS los que descomprimen participan*. El censo por AST congela quién abre
un archivo comprimido y exige que cada extractor pase por ``extraccion_acotada``.
"""

from __future__ import annotations

import ast
import codecs
import errno
import json
import os
import pathlib
import shutil
import stat
import struct
import subprocess
import tempfile
import zipfile
from collections import namedtuple
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import py7zr
import pytest

from sky_claw.app.agent.tools.system_tools import resolve_fomod
from sky_claw.app.core.errors import FomodParserSecurityError
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.local import espacio_extraccion
from sky_claw.local.espacio_extraccion import RESERVA_LIBRE_BYTES, EspacioInsuficienteError, extraccion_acotada
from sky_claw.local.fomod import installer as fomod_installer
from sky_claw.local.fomod.installer import FomodInstaller, _extract_7z, _extract_rar, _extract_zip
from sky_claw.local.fomod.parser import FomodParseError
from sky_claw.local.tools_installer import (
    ToolInstallError,
    ToolsInstaller,
    _extract_7z_safe,
    _extract_7z_via_system,
    _extract_zip_safe,
)

RAIZ = pathlib.Path(__file__).resolve().parents[1]
MB = 1024 * 1024
_Uso = namedtuple("_Uso", "total used free")
CONTENIDO = {"mod/a.txt": b"alfa", "mod/sub/b.esp": b"bravo" * 200}


# --- Censo -------------------------------------------------------------------------------------------------------

_ABRIDORES = {"ZipFile", "SevenZipFile", "RarFile", "TarFile", "unpack_archive", "extractall"}

#: Escriben en disco lo que trae el archivo.
EXTRACTORES = {
    ("sky_claw/local/fomod/installer.py", "_extract_zip"),
    ("sky_claw/local/fomod/installer.py", "_extract_7z"),
    ("sky_claw/local/fomod/installer.py", "_extract_rar"),
    ("sky_claw/local/tools_installer.py", "_extract_zip_safe"),
    ("sky_claw/local/tools_installer.py", "_extract_7z_safe"),
    ("sky_claw/local/tools_installer.py", "_extract_7z_via_system"),
}
#: Leen solo el ``ModuleConfig.xml`` para la vista previa.
LECTORES_DE_XML = {
    ("sky_claw/local/fomod/installer.py", "_read_from_zip"),
    ("sky_claw/local/fomod/installer.py", "_read_fomod_xml_7z"),
    ("sky_claw/local/fomod/installer.py", "_read_fomod_xml_rar"),
}
#: Scripts de investigación, no corren en la app: leen en memoria texturas con nombre fijo del zip que ellos mismos bajan.
FUERA_DE_LA_APP = {
    ("sky_claw/local/native_parallax/research/fetch_exp_m3_primary_corpus.py", "ambientcg_entry"),
    ("sky_claw/local/native_parallax/research/np_d2_corpus.py", "_paquete_de_ambientcg"),
}


def _abre_un_comprimido(nodo: ast.AST) -> bool:
    if isinstance(nodo, ast.Call):
        funcion = nodo.func
        if (funcion.attr if isinstance(funcion, ast.Attribute) else getattr(funcion, "id", "")) in _ABRIDORES:
            return True
        return isinstance(funcion, ast.Attribute) and ast.unparse(funcion) == "tarfile.open"
    return isinstance(nodo, ast.List) and [getattr(e, "value", None) for e in nodo.elts[:2]] == ["7z", "x"]


def _funciones_que_abren_comprimidos() -> dict[tuple[str, str], ast.AST]:
    encontradas: dict[tuple[str, str], ast.AST] = {}
    for archivo in sorted((RAIZ / "sky_claw").rglob("*.py")):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        funciones = [n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
        for nodo in filter(_abre_un_comprimido, ast.walk(arbol)):
            duenas = [f for f in funciones if f.lineno <= nodo.lineno <= (f.end_lineno or 0)]
            duena = max(duenas, key=lambda f: f.lineno, default=None)
            encontradas[(archivo.relative_to(RAIZ).as_posix(), duena.name if duena else "<módulo>")] = duena or arbol
    return encontradas


def _llama_a(funcion: ast.AST, nombre: str) -> bool:
    return any(isinstance(n, ast.Call) and getattr(n.func, "id", "") == nombre for n in ast.walk(funcion))


def test_todo_el_que_descomprime_pasa_por_el_limite() -> None:
    encontradas = _funciones_que_abren_comprimidos()

    assert set(encontradas) == EXTRACTORES | LECTORES_DE_XML | FUERA_DE_LA_APP
    assert {c for c in EXTRACTORES if not _llama_a(encontradas[c], "extraccion_acotada")} == set()
    assert {c for c in LECTORES_DE_XML if not _llama_a(encontradas[c], "_exigir_xml_razonable")} == set()


# --- Un archivo real por extractor -------------------------------------------------------------------------------


def _zip(ruta: pathlib.Path, contenido: dict[str, bytes]) -> pathlib.Path:
    with zipfile.ZipFile(ruta, "w", zipfile.ZIP_DEFLATED) as zf:
        for nombre, datos in contenido.items():
            zf.writestr(nombre, datos)
    return ruta


def _7z(ruta: pathlib.Path, contenido: dict[str, bytes]) -> pathlib.Path:
    with py7zr.SevenZipFile(ruta, "w") as szf:
        for nombre, datos in contenido.items():
            szf.writestr(datos, nombre)
    return ruta


class _RarFalso:
    """No hay forma libre de crear un ``.rar``: se simula la API de ``rarfile`` sobre un zip."""

    def __init__(self, ruta: pathlib.Path, _modo: str = "r") -> None:
        self._zf = zipfile.ZipFile(ruta)

    def __enter__(self) -> _RarFalso:
        return self

    def __exit__(self, *_: object) -> None:
        self._zf.close()

    def infolist(self) -> list[SimpleNamespace]:
        return [
            SimpleNamespace(filename=i.filename, file_size=i.file_size, is_dir=i.is_dir, is_symlink=lambda: False)
            for i in self._zf.infolist()
        ]

    def open(self, info: SimpleNamespace) -> Any:
        return self._zf.open(info.filename)

    def getinfo(self, nombre: str) -> SimpleNamespace:
        """Con nombres repetidos devuelve la última entrada, igual que ``rarfile`` y que ``read``."""
        return SimpleNamespace(file_size=self._zf.getinfo(nombre).file_size)

    def read(self, nombre: str) -> bytes:
        return self._zf.read(nombre)


Extractor = Callable[[pathlib.Path, pathlib.Path], None]
CASOS: dict[str, tuple[Extractor, Callable[[pathlib.Path, dict[str, bytes]], pathlib.Path], str]] = {
    "mods-zip": (_extract_zip, _zip, ".zip"),
    "mods-7z": (_extract_7z, _7z, ".7z"),
    "mods-rar": (_extract_rar, _zip, ".rar"),
    "herramientas-zip": (_extract_zip_safe, _zip, ".zip"),
    "herramientas-7z": (_extract_7z_safe, _7z, ".7z"),
    "herramientas-7z-del-sistema": (_extract_7z_via_system, _7z, ".7z"),
}


def test_hay_un_caso_por_extractor() -> None:
    assert {extractor.__name__ for extractor, _, _ in CASOS.values()} == {nombre for _, nombre in EXTRACTORES}


@pytest.fixture(params=CASOS)
def caso(request: pytest.FixtureRequest, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    extractor, crear, sufijo = CASOS[request.param]
    if extractor is _extract_7z_via_system and shutil.which("7z") is None:
        _simular_7z_del_sistema(monkeypatch)
    monkeypatch.setattr("rarfile.RarFile", _RarFalso)
    destino = tmp_path / "destino"
    destino.mkdir()
    return SimpleNamespace(
        extraer=extractor, archivo=crear(tmp_path / f"Mod{sufijo}", CONTENIDO), destino=destino, nombre=request.param
    )


def _simular_7z_del_sistema(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sin el binario ``7z``, responde lo mismo con ``py7zr``."""

    def correr(cmd: list[str], **_: Any) -> SimpleNamespace:
        with py7zr.SevenZipFile(cmd[-1]) as szf:
            if cmd[1] == "l":
                bloques = "".join(f"Path = {m.filename}\nSize = {m.uncompressed}\n\n" for m in szf.list())
                return SimpleNamespace(stdout=f"7-Zip\n----------\n{bloques}".encode(), stderr=b"")
            szf.extractall(cmd[2].removeprefix("-o"))
        return SimpleNamespace(stdout=b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", correr)


def _disco_con(monkeypatch: pytest.MonkeyPatch, libre: int | Callable[[pathlib.Path], int]) -> None:
    def uso(ruta: Any) -> _Uso:
        return _Uso(0, 0, libre(pathlib.Path(ruta)) if callable(libre) else libre)

    monkeypatch.setattr(espacio_extraccion.shutil, "disk_usage", uso)


def _archivos(raiz: pathlib.Path) -> dict[str, bytes]:
    return {p.relative_to(raiz).as_posix(): p.read_bytes() for p in raiz.rglob("*") if p.is_file()}


# --- Comportamiento de los seis ----------------------------------------------------------------------------------


def test_si_entra_justo_se_extrae_igual_que_siempre(caso: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _disco_con(monkeypatch, RESERVA_LIBRE_BYTES + sum(map(len, CONTENIDO.values())))

    caso.extraer(caso.archivo, caso.destino)

    assert _archivos(caso.destino) == CONTENIDO


def test_si_no_entra_no_escribe_nada_y_dice_cuanto_falta(caso: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _disco_con(monkeypatch, RESERVA_LIBRE_BYTES + sum(map(len, CONTENIDO.values())) - 1)

    with pytest.raises(EspacioInsuficienteError, match=rf"«{caso.archivo.name}».*libres.*Liberá espacio"):
        caso.extraer(caso.archivo, caso.destino)

    assert list(caso.destino.iterdir()) == []


def _llenar_el_disco_a_mitad(monkeypatch: pytest.MonkeyPatch) -> None:
    def copiar(origen: Any, salida: Any, *_: Any) -> None:
        salida.write(origen.read(2))
        raise OSError(errno.ENOSPC, "No space left on device")

    def extraer_todo(_szf: Any, path: Any = None, **_: Any) -> None:
        (pathlib.Path(path) / "mod" / "sub").mkdir(parents=True, exist_ok=True)
        (pathlib.Path(path) / "mod" / "a.txt").write_bytes(b"al")
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(shutil, "copyfileobj", copiar)
    monkeypatch.setattr(py7zr.SevenZipFile, "extractall", extraer_todo)


# El 7z del sistema informa el fallo por código de salida y tiene sus propios casos.
_ESCRITURA_EN_PYTHON = [nombre for nombre, (extraer, _, _) in CASOS.items() if extraer is not _extract_7z_via_system]


@pytest.mark.parametrize("caso", _ESCRITURA_EN_PYTHON, indirect=True)
def test_si_el_disco_se_llena_a_mitad_borra_solo_lo_que_escribio(caso: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Otro programa puede ocupar el disco después de medirlo."""
    # Uno que el archivo no trae y otro que sí trae, pero al que la extracción no llegó.
    antes = {"propio.txt": b"del usuario", "mod/sub/b.esp": b"anterior"}
    for nombre, datos in antes.items():
        (caso.destino / nombre).parent.mkdir(parents=True, exist_ok=True)
        (caso.destino / nombre).write_bytes(datos)
    _llenar_el_disco_a_mitad(monkeypatch)
    del_sistema = MagicMock()
    monkeypatch.setattr("sky_claw.local.tools_installer._extract_7z_via_system", del_sistema)

    with pytest.raises(EspacioInsuficienteError, match="Liberá espacio"):
        caso.extraer(caso.archivo, caso.destino)

    assert _archivos(caso.destino) == antes
    del_sistema.assert_not_called()


@pytest.mark.parametrize("caso", _ESCRITURA_EN_PYTHON, indirect=True)
def test_si_falla_a_mitad_tampoco_quedan_carpetas_nuevas(caso: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Las herramientas se extraen directo en su carpeta: nadie más limpia lo que quede."""
    (caso.destino / "del_usuario").mkdir()
    _llenar_el_disco_a_mitad(monkeypatch)

    with pytest.raises(EspacioInsuficienteError):
        caso.extraer(caso.archivo, caso.destino)

    assert list(caso.destino.rglob("*")) == [caso.destino / "del_usuario"]


def test_si_falla_a_mitad_tambien_borra_lo_de_solo_lectura(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``7z`` repone el atributo al terminar cada archivo, y Windows no deja borrar uno de solo lectura."""

    def borrar_como_windows(ruta: pathlib.Path, missing_ok: bool = False) -> None:
        if not ruta.lstat().st_mode & stat.S_IWRITE:
            raise PermissionError(errno.EACCES, "Access is denied", str(ruta))
        os.unlink(ruta)

    monkeypatch.setattr(pathlib.Path, "unlink", borrar_como_windows)
    terminado = tmp_path / "mod" / "a.dll"

    with (
        pytest.raises(RuntimeError, match="se cortó"),
        extraccion_acotada(tmp_path / "x.7z", tmp_path, ["mod/a.dll", "mod/b.dll"], 0),
    ):
        terminado.parent.mkdir()
        terminado.write_bytes(b"entero")
        terminado.chmod(stat.S_IREAD)
        raise RuntimeError("se cortó")

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("extraer", [_extract_7z, _extract_7z_safe])
def test_los_nombres_repetidos_de_un_7z_tampoco_quedan_a_medias(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, extraer: Extractor
) -> None:
    """``py7zr`` escribe el segundo ``a.bin`` como ``a.bin_0`` y el tercero como ``a.bin_1``."""
    archivo, destino = tmp_path / "repetidos.7z", tmp_path / "destino"
    destino.mkdir()
    (destino / "a.bin_1").write_bytes(b"del usuario")
    with py7zr.SevenZipFile(archivo, "w") as szf:
        for datos in (b"uno", b"dos"):
            szf.writestr(datos, "a.bin")
    extraer_todo, escritos = py7zr.SevenZipFile.extractall, []

    def llenar_al_final(szf: Any, *args: Any, **kwargs: Any) -> None:
        extraer_todo(szf, *args, **kwargs)
        escritos.extend(_archivos(destino))
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(py7zr.SevenZipFile, "extractall", llenar_al_final)

    with pytest.raises(EspacioInsuficienteError):
        extraer(archivo, destino)

    assert sorted(escritos) == ["a.bin", "a.bin_0", "a.bin_1"]
    assert _archivos(destino) == {"a.bin_1": b"del usuario"}


@pytest.mark.parametrize(
    ("libre_al_fallar", "error", "mensaje"),
    [
        (RESERVA_LIBRE_BYTES + 8, EspacioInsuficienteError, "«x.7z».*Liberá espacio"),
        (RESERVA_LIBRE_BYTES + 9, ToolInstallError, "La extracción con 7z falló: Data Error"),
    ],
)
def test_si_falla_el_7z_del_sistema_limpia_y_dice_si_fue_por_espacio(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    libre_al_fallar: int,
    error: type[Exception],
    mensaje: str,
) -> None:
    """El texto de 7z depende del idioma de Windows: si fue el disco, se sabe volviendo a medirlo."""
    destino = tmp_path / "destino"
    destino.mkdir()
    libre = RESERVA_LIBRE_BYTES + 9

    def correr(cmd: list[str], **_: Any) -> SimpleNamespace:
        nonlocal libre
        if cmd[1] == "l":
            return SimpleNamespace(stdout=b"7-Zip\n----------\nPath = nueva/a.txt\nSize = 9\n\n", stderr=b"")
        (destino / "nueva").mkdir()
        (destino / "nueva" / "a.txt").write_bytes(b"al")
        libre = libre_al_fallar
        raise subprocess.CalledProcessError(2, cmd, stderr=b"Data Error")

    monkeypatch.setattr(subprocess, "run", correr)
    _disco_con(monkeypatch, lambda _ruta: libre)

    with pytest.raises(error, match=mensaje):
        _extract_7z_via_system(tmp_path / "x.7z", destino)

    assert list(destino.iterdir()) == []


@pytest.mark.parametrize("tamano", ["", "Size = \n", "Size = muchos\n"])
def test_sin_un_tamano_legible_el_7z_del_sistema_no_extrae(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, tamano: str
) -> None:
    correr = MagicMock(
        return_value=SimpleNamespace(stdout=f"7-Zip\n----------\nPath = a.txt\n{tamano}\n".encode(), stderr=b"")
    )
    monkeypatch.setattr(subprocess, "run", correr)

    with pytest.raises(ToolInstallError, match="cuánto ocupa"):
        _extract_7z_via_system(tmp_path / "x.7z", tmp_path)

    assert correr.call_count == 1


@pytest.mark.parametrize("extraer", [_extract_zip, _extract_zip_safe])
def test_un_zip_que_miente_sobre_su_tamano_no_escribe_mas_de_lo_que_dice(
    tmp_path: pathlib.Path, extraer: Extractor
) -> None:
    real = 5 * MB
    archivo = _zip(tmp_path / "bomba.zip", {"a.bin": bytes(real)})
    archivo.write_bytes(archivo.read_bytes().replace(struct.pack("<L", real), struct.pack("<L", 10)))
    mayor = 0
    abrir = zipfile.ZipFile.open

    def abrir_midiendo(self: zipfile.ZipFile, *args: Any, **kwargs: Any) -> Any:
        flujo = abrir(self, *args, **kwargs)
        leer = flujo.read

        def leer_midiendo(n: int = -1) -> bytes:
            nonlocal mayor
            datos = leer(n)
            mayor += len(datos)
            return datos

        flujo.read = leer_midiendo
        return flujo

    destino = tmp_path / "destino"
    destino.mkdir()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(zipfile.ZipFile, "open", abrir_midiendo)
        with pytest.raises(zipfile.BadZipFile):
            extraer(archivo, destino)

    assert mayor <= 10
    assert _archivos(destino) == {}


# --- Instalador de mods ------------------------------------------------------------------------------------------


@pytest.fixture
def instalacion(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    temporal, mods = tmp_path / "temporal", tmp_path / "mods"
    temporal.mkdir()
    mods.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporal))
    return SimpleNamespace(
        instalador=FomodInstaller(PathValidator(roots=[tmp_path])), temporal=temporal, mods=mods, raiz=tmp_path
    )


async def test_instalar_un_mod_que_no_entra_avisa_y_no_deja_restos(
    instalacion: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    archivo = _zip(instalacion.raiz / "Grande.zip", CONTENIDO)
    _disco_con(monkeypatch, 10)

    resultado = await instalacion.instalador.install(archivo, instalacion.mods)

    assert not resultado.installed
    assert len(resultado.errors) == 1 and resultado.errors[0].startswith("Para «Grande.zip» hacen falta")
    assert list(instalacion.temporal.iterdir()) == list(instalacion.mods.iterdir()) == []


FOMOD = b"""<config><moduleName>mod</moduleName><requiredInstallFiles>
<file source="b.esp" destination="b.esp"/><folder source="textures" destination="textures"/>
</requiredInstallFiles></config>"""


@pytest.mark.parametrize(
    "contenido",
    [
        CONTENIDO,
        {"fomod/ModuleConfig.xml": FOMOD, "b.esp": b"b"},
        {"fomod/ModuleConfig.xml": FOMOD, "textures/c.dds": b"c"},
    ],
    ids=["simple", "fomod-archivo", "fomod-carpeta"],
)
@pytest.mark.parametrize("ya_estaba", [False, True])
async def test_si_no_entra_en_el_disco_de_los_mods_el_que_estaba_queda_igual(
    instalacion: Any, monkeypatch: pytest.MonkeyPatch, contenido: dict[str, bytes], ya_estaba: bool
) -> None:
    """La carpeta temporal y la de mods pueden estar en discos distintos."""
    if ya_estaba:
        (instalacion.mods / "mod").mkdir()
        (instalacion.mods / "mod" / "viejo.txt").write_bytes(b"anterior")
    antes = _archivos(instalacion.mods)
    archivo = _zip(instalacion.raiz / "mod.zip", contenido)
    _disco_con(monkeypatch, lambda ruta: 0 if ruta.is_relative_to(instalacion.mods) else 100 * RESERVA_LIBRE_BYTES)

    resultado = await instalacion.instalador.install(archivo, instalacion.mods)

    assert not resultado.installed
    assert "Liberá espacio" in resultado.errors[0]
    assert _archivos(instalacion.mods) == antes
    assert list(instalacion.temporal.iterdir()) == []


async def test_actualizar_un_mod_cuenta_tambien_lo_que_ya_estaba(
    instalacion: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Al actualizar se copia primero el mod instalado: también ocupa disco."""
    (instalacion.mods / "mod").mkdir()
    (instalacion.mods / "mod" / "viejo.bsa").write_bytes(bytes(1000))
    simple = _zip(instalacion.raiz / "simple.zip", {"mod/a.txt": b"a"})
    fomod = _zip(instalacion.raiz / "fomod.zip", {"fomod/ModuleConfig.xml": FOMOD, "b.esp": b"b"})
    _disco_con(
        monkeypatch,
        lambda ruta: RESERVA_LIBRE_BYTES + (999 if ruta.is_relative_to(instalacion.mods) else 100_000),
    )

    for archivo in (simple, fomod):
        resultado = await instalacion.instalador.install(archivo, instalacion.mods)
        assert not resultado.installed and "«viejo.bsa»" in resultado.errors[0]

    assert _archivos(instalacion.mods) == {"mod/viejo.bsa": bytes(1000)}


@pytest.mark.parametrize("al_actualizar", [False, True])
async def test_si_el_disco_se_llena_mientras_copia_tambien_lo_explica(
    instalacion: Any, monkeypatch: pytest.MonkeyPatch, al_actualizar: bool
) -> None:
    """``copytree`` (la copia del mod que ya estaba) junta los ``OSError`` y los disfraza de ``shutil.Error``."""
    if al_actualizar:
        (instalacion.mods / "mod").mkdir()
        (instalacion.mods / "mod" / "viejo.txt").write_bytes(b"anterior")
    antes = _archivos(instalacion.mods)
    monkeypatch.setattr(
        espacio_extraccion.shutil, "copy2", MagicMock(side_effect=OSError(errno.ENOSPC, "No space left on device"))
    )

    resultado = await instalacion.instalador.install(_zip(instalacion.raiz / "mod.zip", CONTENIDO), instalacion.mods)

    assert not resultado.installed and "se llenó" in resultado.errors[0]
    assert _archivos(instalacion.mods) == antes


# --- Instalador de herramientas ----------------------------------------------------------------------------------


def test_el_instalador_de_herramientas_lo_informa_como_falla_de_instalacion(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Agente y GUI muestran el mensaje de ``ToolInstallError``."""
    _disco_con(monkeypatch, 10)
    archivo = _zip(tmp_path / "LOOT.zip", CONTENIDO)

    with pytest.raises(ToolInstallError, match="Para «LOOT.zip» hacen falta"):
        ToolsInstaller._extract(MagicMock(), archivo, tmp_path / "todavia" / "no" / "existe")


# --- El XML de la vista previa -----------------------------------------------------------------------------------


@pytest.mark.parametrize(("crear", "sufijo"), [(_zip, ".zip"), (_7z, ".7z"), (_zip, ".rar")])
def test_un_xml_de_fomod_enorme_no_se_carga_en_memoria(
    instalacion: Any, monkeypatch: pytest.MonkeyPatch, crear: Any, sufijo: str
) -> None:
    monkeypatch.setattr("rarfile.RarFile", _RarFalso)
    monkeypatch.setattr(fomod_installer, "MAX_FOMOD_XML_BYTES", len(FOMOD))
    normal = crear(instalacion.raiz / f"normal{sufijo}", {"fomod/ModuleConfig.xml": FOMOD})
    enorme = crear(instalacion.raiz / f"enorme{sufijo}", {"fomod/ModuleConfig.xml": FOMOD + b" "})

    assert instalacion.instalador.read_fomod_xml(normal) == FOMOD.decode()
    with pytest.raises(FomodParseError, match="demasiado grande"):
        instalacion.instalador.read_fomod_xml(enorme)


@pytest.mark.filterwarnings("ignore:Duplicate name")
@pytest.mark.parametrize(("extraer", "sufijo"), [(_extract_zip, ".zip"), (_extract_rar, ".rar")])
def test_con_el_xml_repetido_la_vista_previa_mide_y_lee_el_que_se_instala(
    instalacion: Any, monkeypatch: pytest.MonkeyPatch, extraer: Extractor, sufijo: str
) -> None:
    """Al extraer queda la última entrada: medir o mostrar la primera sería hablar de otro archivo."""
    monkeypatch.setattr("rarfile.RarFile", _RarFalso)
    archivo = instalacion.raiz / f"repetido{sufijo}"
    with zipfile.ZipFile(archivo, "w") as zf:
        for datos in (FOMOD, FOMOD + b" "):
            zf.writestr("fomod/ModuleConfig.xml", datos)
    extraer(archivo, instalacion.raiz / "extraido")
    instalado = (instalacion.raiz / "extraido" / "fomod" / "ModuleConfig.xml").read_bytes()

    assert instalacion.instalador.read_fomod_xml(archivo) == instalado.decode()

    monkeypatch.setattr(fomod_installer, "MAX_FOMOD_XML_BYTES", len(instalado) - 1)
    with pytest.raises(FomodParseError, match="demasiado grande"):
        instalacion.instalador.read_fomod_xml(archivo)


async def test_un_xml_de_fomod_enorme_tampoco_se_instala(instalacion: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fomod_installer, "MAX_FOMOD_XML_BYTES", len(FOMOD) - 1)
    archivo = _zip(instalacion.raiz / "mod.zip", {"fomod/ModuleConfig.xml": FOMOD, "b.esp": b"b"})

    resultado = await instalacion.instalador.install(archivo, instalacion.mods)

    assert not resultado.installed and "demasiado grande" in resultado.errors[0]
    assert os.listdir(instalacion.mods) == []


_LECTORES_FOMOD = {sufijo: crear for clave, (_, crear, sufijo) in CASOS.items() if clave.startswith("mods-")}


def test_la_prueba_de_codificacion_cubre_todos_los_formatos_de_mods() -> None:
    assert set(_LECTORES_FOMOD) == set(fomod_installer._EXTRACTORS) == {".zip", ".7z", ".rar"}


@pytest.mark.parametrize("sufijo", sorted(_LECTORES_FOMOD))
@pytest.mark.parametrize(
    ("marca", "codificacion"),
    [
        (b"", "utf-8"),
        (codecs.BOM_UTF8, "utf-8"),
        (codecs.BOM_UTF16_LE, "utf-16-le"),
        (codecs.BOM_UTF16_BE, "utf-16-be"),
        (b"", "utf-16-le"),
        (b"", "utf-16-be"),
        (b"", "iso-8859-1"),
        (b"", "windows-1252"),
        (b"", "gb18030"),  # de varios bytes: el lector de XML solo no la acepta
    ],
)
async def test_preview_agente_e_instalacion_leen_el_mismo_fomod(
    instalacion: Any, monkeypatch: pytest.MonkeyPatch, sufijo: str, marca: bytes, codificacion: str
) -> None:
    """Un XML con BOM y comentario inicial es válido aun sin declaración. Los FOMOD viejos declaran la suya."""
    monkeypatch.setattr("rarfile.RarFile", _RarFalso)
    declaracion = "" if codificacion.startswith("utf-") else f'<?xml version="1.0" encoding="{codificacion}"?>\n'
    xml = declaracion + (
        "<!-- configuración -->\n<config><moduleName>Magia del Ñire</moduleName>"
        '<requiredInstallFiles><file source="luz.esp" destination="luz.esp"/></requiredInstallFiles></config>'
    )
    contenido = {"fomod/ModuleConfig.xml": marca + xml.encode(codificacion), "luz.esp": b"luz"}
    archivo = _LECTORES_FOMOD[sufijo](instalacion.raiz / f"Magia{sufijo}", contenido)
    herramienta = instalacion.instalador
    previa = await herramienta.preview(archivo)
    agente = json.loads(await resolve_fomod(herramienta, str(archivo)))
    resultado = await herramienta.install(archivo, instalacion.mods)
    assert resultado.installed and resultado.mod_name == "Magia del Ñire"
    assert (instalacion.mods / resultado.mod_name / "luz.esp").read_bytes() == b"luz"
    assert previa.has_fomod and previa.mod_name == resultado.mod_name
    assert agente["success"] and agente["files_to_install"] == ["luz.esp"]
    assert herramienta.read_fomod_xml(archivo) == xml


@pytest.mark.parametrize(
    "encabezado",
    [
        pytest.param("<?xml version='1.0' encoding = 'UTF-8' ?>", id="utf-8"),
        pytest.param('<?xml version="1.0" encoding="utf-16"?>', id="utf-16 en un texto de 8 bits"),
        pytest.param('<?xml version="1.0"?><!-- encoding="iso-8859-1" -->', id="encoding fuera del encabezado"),
    ],
)
def test_un_fomod_en_utf8_se_sigue_leyendo_igual(encabezado: str) -> None:
    xml = f"{encabezado}<config><moduleName>Ñire</moduleName></config>"
    assert fomod_installer._decodificar_xml_fomod(xml.encode()) == xml


@pytest.mark.parametrize("codificacion", ["klingon", "rot13", "utf-8-bogus"])
def test_una_codificacion_que_no_existe_es_un_error_de_fomod(codificacion: str) -> None:
    datos = f'<?xml version="1.0" encoding="{codificacion}"?><config/>'.encode()
    with pytest.raises(FomodParseError, match="desconocida"):
        fomod_installer._decodificar_xml_fomod(datos)


@pytest.mark.parametrize("codificacion", ["ascii", "windows-1252", "undefined"])
def test_un_texto_que_contradice_su_encabezado_es_un_error_de_fomod(codificacion: str) -> None:
    datos = f'<?xml version="1.0" encoding="{codificacion}"?><config>'.encode() + b"\x81</config>"
    with pytest.raises(FomodParseError, match="no es válido"):
        fomod_installer._decodificar_xml_fomod(datos)


@pytest.mark.parametrize("sufijo", sorted(_LECTORES_FOMOD))
async def test_un_xml_utf16_truncado_no_se_decodifica_con_reemplazos(
    instalacion: Any, monkeypatch: pytest.MonkeyPatch, sufijo: str
) -> None:
    monkeypatch.setattr("rarfile.RarFile", _RarFalso)
    datos = codecs.BOM_UTF16_LE + "<config/>".encode("utf-16-le")[:-1]
    archivo = _LECTORES_FOMOD[sufijo](instalacion.raiz / f"Truncado{sufijo}", {"fomod/ModuleConfig.xml": datos})
    with pytest.raises(FomodParseError):
        instalacion.instalador.read_fomod_xml(archivo)
    with pytest.raises(FomodParseError):
        await instalacion.instalador.preview(archivo)
    assert not json.loads(await resolve_fomod(instalacion.instalador, str(archivo)))["success"]
    assert not (await instalacion.instalador.install(archivo, instalacion.mods)).installed
    assert not list(instalacion.mods.iterdir())


@pytest.mark.parametrize("sufijo", sorted(_LECTORES_FOMOD))
async def test_el_fomod_utf16_con_dtd_se_rechaza_tambien_en_la_vista_previa(
    instalacion: Any, monkeypatch: pytest.MonkeyPatch, sufijo: str
) -> None:
    monkeypatch.setattr("rarfile.RarFile", _RarFalso)
    datos = "<!DOCTYPE config><config/>".encode("utf-16")
    archivo = _LECTORES_FOMOD[sufijo](instalacion.raiz / f"DTD{sufijo}", {"fomod/ModuleConfig.xml": datos})
    with pytest.raises(FomodParserSecurityError):
        await instalacion.instalador.preview(archivo)
    assert not json.loads(await resolve_fomod(instalacion.instalador, str(archivo)))["success"]
    with pytest.raises(FomodParserSecurityError):
        await instalacion.instalador.install(archivo, instalacion.mods)
    assert not list(instalacion.mods.iterdir())


@pytest.mark.parametrize("sufijo", sorted(_LECTORES_FOMOD))
async def test_destino_fomod_vacio_es_la_raiz_y_omitido_conserva_la_ruta(
    instalacion: Any, monkeypatch: pytest.MonkeyPatch, sufijo: str
) -> None:
    """Como en MO2, el vacío y la ausencia del atributo no son equivalentes."""
    monkeypatch.setattr("rarfile.RarFile", _RarFalso)
    xml = r"""<config><moduleName>Magia</moduleName><requiredInstallFiles>
        <folder source="main" destination=""/>
        <folder source="scripts"/>
        <folder source="opcional" destination="meshes"/>
        <file source="extra\runas.esl" destination=""/>
        <file source="docs\guia.txt"/>
        <file source="extra\aviso.txt" destination="docs\"/>
        <file source="extra\cambio.txt" destination="nuevo.txt"/>
        <file source="extra\fuera.txt" destination="../"/>
        </requiredInstallFiles></config>"""
    contenido = {
        "fomod/ModuleConfig.xml": xml.encode("utf-16"),
        "main/base.esp": b"mod",
        "main/textures/runa.dds": b"color",
        "scripts/luz.pex": b"luz",
        "opcional/runa.nif": b"modelo",
        "extra/runas.esl": b"runas",
        "docs/guia.txt": b"guia",
        "extra/aviso.txt": b"aviso",
        "extra/cambio.txt": b"cambio",
        "extra/fuera.txt": b"fuera",
    }
    archivo = _LECTORES_FOMOD[sufijo](instalacion.raiz / f"Magia{sufijo}", contenido)
    resultado = await instalacion.instalador.install(archivo, instalacion.mods)
    assert resultado.installed
    esperado = {
        "base.esp": b"mod",
        "textures/runa.dds": b"color",
        "scripts/luz.pex": b"luz",
        "meshes/runa.nif": b"modelo",
        "runas.esl": b"runas",
        "docs/guia.txt": b"guia",
        "docs/aviso.txt": b"aviso",
        "nuevo.txt": b"cambio",
    }
    raiz = instalacion.mods / resultado.mod_name
    assert {p.relative_to(raiz).as_posix(): p.read_bytes() for p in raiz.rglob("*") if p.is_file()} == esperado
    assert sorted(resultado.files_copied) == sorted(esperado)
    assert not (instalacion.mods / "fuera.txt").exists()
