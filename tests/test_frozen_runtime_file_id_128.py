"""Identidad física de la exclusión del INI: FileId de 128 bits y volumen de 64.

El CI de ``main`` (run 46685385251, intento 1, Shard 5/6 py3.12) rechazó el mismo
archivo porque comparaba ``os.stat().st_ino`` —desde Python 3.12, el FileId de
128 bits— con ``nFileIndex`` de ``GetFileInformationByHandle`` (64 bits).

ReFS y Dev Drive no se ejecutaron en esta máquina: los casos de 128 bits con la
mitad alta distinta de cero están simulados sobre el contrato de esas APIs, y
el caso NTFS corre contra el volumen real.
"""

from __future__ import annotations

import ast
import ctypes
import os
import pathlib

import pytest

from sky_claw.local.frozen_runtime import mo2_ini_exclusion as exclusion

SOLO_WINDOWS = pytest.mark.skipif(os.name != "nt", reason="la exclusión de archivos compartidos es de Windows")

# Par del log de CI. No son el mismo entero: el primero es el FileId de 128 bits
# y el segundo el índice legado de 64. Truncar uno al otro los confunde.
ST_INO_128_CI = 271905007646478790819842
INDICE_64_CI = 4611686018427533716
_FILE_ID_INFO_CLASS = 18


def _ini(directorio: pathlib.Path) -> pathlib.Path:
    ruta = directorio / "modorganizer.ini"
    ruta.write_bytes(b"[General]\r\ngamePath=C:\\\\sintetico\r\n")
    return ruta


def _oracle_file_id(ruta: pathlib.Path) -> tuple[int, int]:
    """Lee FileIdInfo con ctypes, sin pasar por el módulo bajo prueba."""

    class _FileIdInfo(ctypes.Structure):
        _fields_ = [("VolumeSerialNumber", ctypes.c_uint64), ("FileId", ctypes.c_ubyte * 16)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.GetFileInformationByHandleEx.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
    ]
    kernel.GetFileInformationByHandleEx.restype = ctypes.c_int
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.CreateFileW(str(ruta), 0x80000000, 0x7, None, 3, 0x80, None)
    if not handle:
        raise OSError(ctypes.get_last_error(), "oracle CreateFileW")
    try:
        info = _FileIdInfo()
        ok = kernel.GetFileInformationByHandleEx(
            ctypes.c_void_p(handle), _FILE_ID_INFO_CLASS, ctypes.byref(info), ctypes.sizeof(info)
        )
        if not ok:
            raise OSError(ctypes.get_last_error(), "oracle FileIdInfo")
        return int(info.VolumeSerialNumber), int.from_bytes(bytes(info.FileId), "little")
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def _fuente() -> ast.Module:
    return ast.parse(pathlib.Path(exclusion.__file__).read_text(encoding="utf-8"))


def _funcion(arbol: ast.Module, nombre: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    for nodo in arbol.body:
        if isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)) and nodo.name == nombre:
            return nodo
    raise AssertionError(nombre)


@SOLO_WINDOWS
def test_t01_st_ino_de_128_bits_no_rechaza_el_mismo_archivo(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El mismo archivo se autoriza aunque ``st_ino`` sea el entero de 128 bits del CI.

    Si la comparación vieja vuelve, este caso cae en ``NOT_ESTABLISHED``: el
    ``st_ino`` inyectado no es el ``nFileIndex`` real del temporal.
    """
    ini = _ini(tmp_path)
    real = os.stat

    def stat_con_id_de_ci(path: os.PathLike[str] | str, *args: object, **kwargs: object) -> os.stat_result:
        estado = real(path, *args, **kwargs)
        if pathlib.Path(path) != ini:
            return estado
        campos = list(estado)
        campos[1] = ST_INO_128_CI
        return os.stat_result(campos)

    monkeypatch.setattr(os, "stat", stat_con_id_de_ci)
    gate = exclusion.adquirir_exclusion_ini(ini, intentos=1)
    try:
        assert gate.estado is exclusion.EstadoExclusion.ESTABLISHED, gate.diagnostico.motivo
        assert gate.autoriza is True
        assert gate.identidad is not None
        assert gate.identidad.indice != ST_INO_128_CI
    finally:
        gate.cerrar()


@SOLO_WINDOWS
def test_t01_ntfs_la_identidad_es_el_file_id_info_real(tmp_path: pathlib.Path) -> None:
    """En el volumen real, lo publicado es el FileIdInfo leído aparte, no el serial de 32 bits."""
    ini = _ini(tmp_path)
    volumen, indice = _oracle_file_id(ini)
    assert volumen != 0 and indice != 0
    gate = exclusion.adquirir_exclusion_ini(ini, intentos=1)
    try:
        assert gate.autoriza is True, gate.diagnostico.motivo
        assert gate.identidad is not None
        assert gate.identidad.volumen == volumen
        assert gate.identidad.indice == indice
        assert gate.identidad.nlinks == 1
    finally:
        gate.cerrar()


@SOLO_WINDOWS
def test_t02_file_id_distinto_se_rechaza(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Dos FileId distintos no autorizan, aunque el índice de 64 bits coincidiera."""
    ini = _ini(tmp_path)
    real = exclusion._clave_fisica_de_ruta

    def otra(ruta: pathlib.Path) -> tuple[int, int]:
        volumen, indice = real(ruta)
        return volumen, indice ^ 0xFF

    monkeypatch.setattr(exclusion, "_clave_fisica_de_ruta", otra)
    gate = exclusion.adquirir_exclusion_ini(ini, intentos=1)
    try:
        assert gate.estado is exclusion.EstadoExclusion.NOT_ESTABLISHED
        assert gate.autoriza is False
        assert "no coincide" in gate.diagnostico.motivo
    finally:
        gate.cerrar()


@SOLO_WINDOWS
def test_t03_mismo_file_id_en_otro_volumen_se_rechaza(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ini = _ini(tmp_path)
    real = exclusion._clave_fisica_de_ruta

    def otro_volumen(ruta: pathlib.Path) -> tuple[int, int]:
        volumen, indice = real(ruta)
        return volumen ^ 0x100, indice

    monkeypatch.setattr(exclusion, "_clave_fisica_de_ruta", otro_volumen)
    gate = exclusion.adquirir_exclusion_ini(ini, intentos=1)
    try:
        assert gate.estado is exclusion.EstadoExclusion.NOT_ESTABLISHED
        assert "volumen" in gate.diagnostico.motivo
    finally:
        gate.cerrar()


@SOLO_WINDOWS
def test_t04_identidad_nula_es_indeterminada(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ini = _ini(tmp_path)
    monkeypatch.setattr(exclusion, "_leer_par_file_id", lambda _handle: (0, 0))
    gate = exclusion.adquirir_exclusion_ini(ini, intentos=1)
    try:
        assert gate.estado is exclusion.EstadoExclusion.INDETERMINATE
        assert gate.autoriza is False
        assert "indeterminada" in gate.diagnostico.motivo
    finally:
        gate.cerrar()


@SOLO_WINDOWS
def test_t05_el_nombre_que_desaparece_no_autoriza_y_libera(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ini = _ini(tmp_path)

    def desaparecio(_ruta: pathlib.Path) -> tuple[int, int]:
        raise exclusion._RutaNoCoincideError("el nombre ya no está")

    monkeypatch.setattr(exclusion, "_clave_fisica_de_ruta", desaparecio)
    gate = exclusion.adquirir_exclusion_ini(ini, intentos=1)
    gate.cerrar()
    assert gate.estado is exclusion.EstadoExclusion.NOT_ESTABLISHED
    monkeypatch.undo()
    siguiente = exclusion.adquirir_exclusion_ini(ini, intentos=1)
    try:
        assert siguiente.autoriza is True, siguiente.diagnostico.motivo
    finally:
        siguiente.cerrar()


@SOLO_WINDOWS
def test_t06_dos_nombres_siguen_rechazados(tmp_path: pathlib.Path) -> None:
    ini = _ini(tmp_path)
    os.link(ini, tmp_path / "alias.ini")
    gate = exclusion.adquirir_exclusion_ini(ini, intentos=1)
    try:
        assert gate.autoriza is False
        assert "hardlink" in gate.diagnostico.motivo
    finally:
        gate.cerrar()


@SOLO_WINDOWS
def test_t08_fallo_de_file_id_info_cierra_el_handle(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ini = _ini(tmp_path)
    real = exclusion._KERNEL32

    class _ExFalla:
        def __getattr__(self, nombre: str) -> object:
            return getattr(real, nombre)

        def GetFileInformationByHandleEx(self, handle: object, clase: int, buf: object, size: int) -> int:  # noqa: N802
            if int(clase) == _FILE_ID_INFO_CLASS:
                ctypes.set_last_error(87)
                return 0
            return int(real.GetFileInformationByHandleEx(handle, clase, buf, size))

    monkeypatch.setattr(exclusion, "_KERNEL32", _ExFalla())
    gate = exclusion.adquirir_exclusion_ini(ini, intentos=1)
    gate.cerrar()
    assert gate.estado is exclusion.EstadoExclusion.INDETERMINATE
    assert gate.autoriza is False
    monkeypatch.setattr(exclusion, "_KERNEL32", real)
    siguiente = exclusion.adquirir_exclusion_ini(ini, intentos=1)
    try:
        assert siguiente.autoriza is True, siguiente.diagnostico.motivo
    finally:
        siguiente.cerrar()


@SOLO_WINDOWS
def test_t09_los_bits_altos_distintos_no_son_el_mismo_archivo(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La mitad baja puede coincidir y la alta no. Truncar a 64 bits los igualaría."""
    ini = _ini(tmp_path)
    real = exclusion._clave_fisica_de_ruta

    def alta_distinta(ruta: pathlib.Path) -> tuple[int, int]:
        volumen, indice = real(ruta)
        return volumen, indice ^ (1 << 64)

    monkeypatch.setattr(exclusion, "_clave_fisica_de_ruta", alta_distinta)
    gate = exclusion.adquirir_exclusion_ini(ini, intentos=1)
    try:
        assert gate.estado is exclusion.EstadoExclusion.NOT_ESTABLISHED
        assert gate.autoriza is False
    finally:
        gate.cerrar()


@SOLO_WINDOWS
def test_t10_un_fallo_posterior_al_handle_no_lo_deja_abierto(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ini = _ini(tmp_path)

    def falla(_ruta: pathlib.Path) -> tuple[int, int]:
        raise exclusion.Mo2IniExclusionError("FileIdExtdDirectoryInfo falló con WinError 5")

    monkeypatch.setattr(exclusion, "_clave_fisica_de_ruta", falla)
    gate = exclusion.adquirir_exclusion_ini(ini, intentos=1)
    gate.cerrar()
    assert gate.estado is exclusion.EstadoExclusion.INDETERMINATE
    monkeypatch.undo()
    siguiente = exclusion.adquirir_exclusion_ini(ini, intentos=1)
    try:
        assert siguiente.autoriza is True, siguiente.diagnostico.motivo
    finally:
        siguiente.cerrar()


def test_t12_adquirir_no_vuelve_a_comparar_st_ino() -> None:
    """Reintroducir ``st_ino`` en la adquisición rompe el ancla, no sólo un caso."""
    arbol = _fuente()
    adquirir = _funcion(arbol, "adquirir_exclusion_ini")
    atributos = [nodo.attr for nodo in ast.walk(adquirir) if isinstance(nodo, ast.Attribute)]
    assert "st_ino" not in atributos
    nombres = {nodo.id for nodo in ast.walk(adquirir) if isinstance(nodo, ast.Name)}
    assert "_clave_fisica_de_ruta" in nombres
    apertura = _funcion(arbol, "_abrir_exclusivo")
    llamadas_apertura = {nodo.id for nodo in ast.walk(apertura) if isinstance(nodo, ast.Name)}
    assert "_identidad_de_handle" in llamadas_apertura
    constructores = [
        nodo
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id == "IdentidadIni"
    ]
    assert len(constructores) == 1


@SOLO_WINDOWS
def test_t12_el_par_del_ci_no_se_trata_como_archivos_distintos(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Mutante: comparar los enteros del log tiene que fallar este caso si vuelve."""
    assert ST_INO_128_CI != INDICE_64_CI
    ini = _ini(tmp_path)
    monkeypatch.setattr(exclusion, "_clave_fisica_de_ruta", lambda _ruta: (0x98BAE339BAE31314, ST_INO_128_CI))
    monkeypatch.setattr(
        exclusion,
        "_identidad_de_handle",
        lambda _handle: exclusion.IdentidadIni(0x98BAE339BAE31314, ST_INO_128_CI, nlinks=1),
    )
    gate = exclusion.adquirir_exclusion_ini(ini, intentos=1)
    try:
        assert gate.estado is exclusion.EstadoExclusion.ESTABLISHED, gate.diagnostico.motivo
        assert gate.identidad is not None
        assert gate.identidad.indice == ST_INO_128_CI
        assert gate.identidad.indice != INDICE_64_CI
    finally:
        gate.cerrar()
