"""PR-1 de crash_juego: leer un crash log del juego sin confiar en el archivo.

El log lo escribe otro proceso mientras el juego se está muriendo, en una carpeta donde también escriben los mods.
Por eso cada caso de acá es una forma en que el archivo puede mentir o faltar, y la propiedad es siempre la misma:
*o se lee entero y sin haber cambiado, o se dice por qué no*. Nunca se devuelve una lectura parcial como si fuera
completa.
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import time
from datetime import datetime

import pytest

from sky_claw.local.crash_juego import lectura
from sky_claw.local.crash_juego.lectura import (
    LogNoLeidoError,
    leer_crash_log,
    leer_skse_log,
    leer_texto_de_log,
    listar_crash_logs,
)
from sky_claw.local.crash_juego.modelos import MotivoInconcluso
from tests._symlink_guard import crear_junction, junction_guard, symlink_guard

_FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "crash_juego"
_CRASH = (_FIXTURES / "crash_logger_1_15.txt").read_bytes()
_NOMBRE = "crash-2026-01-10-21-30-05.log"


def _escribir(carpeta: pathlib.Path, nombre: str, contenido: bytes, *, hace: float = 0) -> pathlib.Path:
    """Deja un archivo con fecha de modificación controlada: ``hace`` segundos atrás."""
    ruta = carpeta / nombre
    ruta.write_bytes(contenido)
    momento = 1_767_000_000 - hace
    os.utime(ruta, (momento, momento))
    return ruta


def _motivo(ruta: pathlib.Path) -> MotivoInconcluso:
    with pytest.raises(LogNoLeidoError) as error:
        leer_texto_de_log(ruta)
    assert error.value.detalle, "el usuario tiene que poder leer por qué"
    return error.value.motivo


# --- Leer un archivo -------------------------------------------------------------------------------------------------


def test_lee_las_lineas_tal_como_las_numera_un_editor(tmp_path: pathlib.Path) -> None:
    """La línea que se cita tiene que ser la que el usuario ve en el Bloc de notas: solo cortan ``\\n`` y ``\\r\\n``."""
    ruta = _escribir(tmp_path, _NOMBRE, "uno\r\ndos\x0b\x85\u2028sigue\ntres".encode())

    texto = leer_texto_de_log(ruta)

    assert texto.lineas == ("uno", "dos\x0b\x85\u2028sigue", "tres")


def test_ignora_la_marca_de_utf8_y_no_se_rompe_con_bytes_invalidos(tmp_path: pathlib.Path) -> None:
    ruta = _escribir(tmp_path, _NOMBRE, b"\xef\xbb\xbfSkyrim\nma\xf1ana")

    texto = leer_texto_de_log(ruta)

    assert texto.lineas == ("Skyrim", "ma\ufffdana")


def test_guarda_el_nombre_sin_la_carpeta_y_una_huella_del_contenido(tmp_path: pathlib.Path) -> None:
    """La ruta lleva el usuario de Windows: del lector no sale. La huella identifica el crash aunque lo renombren."""
    ruta = _escribir(tmp_path, _NOMBRE, _CRASH)

    texto = leer_texto_de_log(ruta)

    assert texto.nombre == _NOMBRE
    assert texto.huella == hashlib.sha256(_CRASH).hexdigest()
    assert texto.modificado_ns == ruta.stat().st_mtime_ns


@pytest.mark.parametrize(
    "contenido", [b"", b"\r\n \t\r\n", b"\x00" * 4096], ids=["cero_bytes", "solo_blancos", "nulos_tras_corte_de_luz"]
)
def test_un_log_sin_contenido_es_vacio(tmp_path: pathlib.Path, contenido: bytes) -> None:
    assert _motivo(_escribir(tmp_path, _NOMBRE, contenido)) is MotivoInconcluso.VACIO


def test_un_log_que_no_existe_o_es_una_carpeta_es_ilegible(tmp_path: pathlib.Path) -> None:
    (tmp_path / "carpeta.log").mkdir()

    assert _motivo(tmp_path / "no_esta.log") is MotivoInconcluso.ILEGIBLE
    assert _motivo(tmp_path / "carpeta.log") is MotivoInconcluso.ILEGIBLE


def test_un_error_del_disco_es_ilegible_y_no_filtra_la_ruta(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ruta = _escribir(tmp_path, _NOMBRE, _CRASH)

    def _denegado(*_args: object, **_kwargs: object) -> int:
        raise PermissionError(13, "Permission denied", str(ruta))

    monkeypatch.setattr(lectura.os, "open", _denegado)
    with pytest.raises(LogNoLeidoError) as error:
        leer_texto_de_log(ruta)

    assert error.value.motivo is MotivoInconcluso.ILEGIBLE
    assert str(tmp_path) not in error.value.detalle


@pytest.mark.parametrize("relleno", [b"x", b" ", b"\0"], ids=["texto", "espacios", "nulos"])
def test_un_log_mas_grande_que_el_tope_no_se_lee_a_medias(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, relleno: bytes
) -> None:
    """Tampoco pasa por vacío si empieza en blanco: lo que hay después del tope no se leyó."""
    monkeypatch.setattr(lectura, "TOPE_DE_BYTES", 64)

    assert _motivo(_escribir(tmp_path, _NOMBRE, relleno * 65 + _CRASH)) is MotivoInconcluso.DEMASIADO_GRANDE
    assert leer_texto_de_log(_escribir(tmp_path, "justo.log", relleno * 63 + b"x")).lineas == (
        relleno.decode() * 63 + "x",
    )


@pytest.mark.parametrize("separador", [b"\n", b"\0", b"\0" * 9], ids=["salto", "nulo", "tramo_de_nulos"])
def test_un_log_con_demasiadas_lineas_no_se_lee_a_medias(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, separador: bytes
) -> None:
    """El tope de bytes solo no alcanza: 16 MB de saltos de línea son 16 millones de textos. Los nulos separan igual."""
    monkeypatch.setattr(lectura, "TOPE_DE_LINEAS", 3)

    assert _motivo(_escribir(tmp_path, _NOMBRE, separador.join([b"a", b"b", b"c", b"d"]))) is (
        MotivoInconcluso.DEMASIADO_GRANDE
    )
    assert leer_texto_de_log(_escribir(tmp_path, "justo.log", separador.join([b"a", b"b", b"c"])))


def test_una_linea_gigante_se_recorta(tmp_path: pathlib.Path) -> None:
    ruta = _escribir(tmp_path, _NOMBRE, b"corta\n" + b"y" * 1_000_000 + b"\notra")

    texto = leer_texto_de_log(ruta)

    assert [len(linea) for linea in texto.lineas] == [5, lectura.TOPE_DE_LARGO_DE_LINEA, 4]
    assert texto.recortado
    assert not leer_texto_de_log(_escribir(tmp_path, "justo.log", b"y" * lectura.TOPE_DE_LARGO_DE_LINEA)).recortado


def test_los_nulos_de_un_corte_de_luz_dicen_que_falta_texto(tmp_path: pathlib.Path) -> None:
    """Windows los deja donde no llegó a escribir. Lo que se lee está bien, pero no es todo lo que había."""
    skse = (_FIXTURES / "skse64_1_6_1170.txt").read_bytes()
    hasta_la_mitad = skse[: skse.index(b'loading plugin "Ejemplo HUD')]

    avisan = []
    for nulos in (b"", b"\0" * 512):
        crash = leer_crash_log(_escribir(tmp_path, _NOMBRE, _CRASH + nulos)).crash
        sesion = leer_skse_log(_escribir(tmp_path, "skse64.log", hasta_la_mitad + nulos))
        assert crash is not None
        avisan.append((crash.recortado, sesion.recortado))

    assert avisan == [(False, False), (True, True)]


_ANTERIOR = (_FIXTURES / "skse64_1_5_97.txt").read_bytes()
_ULTIMA = (_FIXTURES / "skse64_1_6_1170.txt").read_bytes()


_RESTOS = {"nada": b"", "corto": b"x" * 50, "larguisimo": b"x" * 5_000}
_SEPARADORES = {"salto": b"\n", "nulo": b"\0", "miles_de_nulos": b"\0" * 5_000}


@pytest.mark.parametrize("separador", _SEPARADORES.values(), ids=_SEPARADORES)
@pytest.mark.parametrize("resto", _RESTOS.values(), ids=_RESTOS)
def test_lo_que_se_rompio_en_otra_corrida_no_ensucia_la_ultima(
    tmp_path: pathlib.Path, resto: bytes, separador: bytes
) -> None:
    """La última está entera: avisar que le falta algo haría dudar de una lista de DLL completa."""
    sesion = leer_skse_log(_escribir(tmp_path, "skse64.log", _ANTERIOR + resto + separador + _ULTIMA))

    assert (sesion.version_del_juego, len(sesion.plugins), sesion.recortado) == ("1.6.1170", 5, False)


@pytest.mark.parametrize("resto", [_RESTOS["corto"], _RESTOS["larguisimo"]], ids=["corto", "larguisimo"])
def test_una_corrida_pegada_a_los_restos_de_otra_no_pasa_por_la_anterior(tmp_path: pathlib.Path, resto: bytes) -> None:
    """Sin nada que las separe la cabecera no es creíble. Contestar con la anterior le sumaría las DLL de la última."""
    with pytest.raises(LogNoLeidoError) as fallo:
        leer_skse_log(_escribir(tmp_path, "skse64.log", _ANTERIOR + resto + _ULTIMA))

    assert fallo.value.motivo is MotivoInconcluso.FORMATO_DESCONOCIDO


@pytest.mark.parametrize(
    "dano", [b"\0" * 30, b"\0" * 5_000, b"x" * 5_000], ids=["nulos", "miles_de_nulos", "larguisimo"]
)
def test_lo_que_se_rompio_en_la_ultima_corrida_se_avisa(tmp_path: pathlib.Path, dano: bytes) -> None:
    """También en el renglón de la cabecera, que se entiende igual: lo que seguía no está."""
    cabecera, resto = _ULTIMA.split(b"\n", 1)

    for contenido in (_ULTIMA + dano, _ULTIMA + dano + b"\n", cabecera + dano + b"\n" + resto):
        sesion = leer_skse_log(_escribir(tmp_path, "skse64.log", _ANTERIOR + contenido))
        assert (sesion.version_del_juego, sesion.recortado) == ("1.6.1170", True)


def test_si_se_recorto_una_linea_el_crash_lo_dice(tmp_path: pathlib.Path) -> None:
    con_linea_gigante = _CRASH.replace(b"MODULES:", b"MODULES:\n\t" + b"z" * 5_000)

    recortados = [
        leido.crash.recortado
        for contenido in (_CRASH, con_linea_gigante)
        if (leido := leer_crash_log(_escribir(tmp_path, _NOMBRE, contenido))).crash is not None
    ]

    assert recortados == [False, True]


def test_un_log_que_cambia_mientras_se_lee_esta_en_escritura(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """El logger puede seguir escribiendo cuando el usuario ya apretó el botón."""
    ruta = _escribir(tmp_path, _NOMBRE, _CRASH)
    fstat_real = os.fstat
    llamadas = 0

    def _fstat_y_el_logger_sigue(descriptor: int) -> os.stat_result:
        nonlocal llamadas
        llamadas += 1
        if llamadas == 2:
            with ruta.open("ab") as logger:
                logger.write(b"una linea mas\n")
        return fstat_real(descriptor)

    monkeypatch.setattr(lectura.os, "fstat", _fstat_y_el_logger_sigue)

    assert _motivo(ruta) is MotivoInconcluso.EN_ESCRITURA


@symlink_guard
@pytest.mark.parametrize("con_o_nofollow", [True, False], ids=["posix", "como_en_windows"])
def test_no_sigue_symlinks_ni_junctions(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, con_o_nofollow: bool
) -> None:
    """En Windows no existe ``O_NOFOLLOW``: el enlace tiene que rechazarse igual."""
    if not con_o_nofollow:
        monkeypatch.delattr(lectura.os, "O_NOFOLLOW", raising=False)
    ajeno = _escribir(tmp_path, "secreto.txt", _CRASH)
    enlace = tmp_path / _NOMBRE
    enlace.symlink_to(ajeno)

    assert _motivo(enlace) is MotivoInconcluso.ILEGIBLE


def test_si_reemplazan_el_archivo_entre_mirarlo_y_abrirlo_no_lee_el_nuevo(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ruta = _escribir(tmp_path, _NOMBRE, _CRASH)
    otro = _escribir(tmp_path, "otro.log", b"contenido ajeno")
    abrir_real = os.open

    def _reemplazar_y_abrir(destino: str | os.PathLike[str], *args: int, **kwargs: int) -> int:
        otro.replace(ruta)
        return abrir_real(destino, *args, **kwargs)

    monkeypatch.setattr(lectura.os, "open", _reemplazar_y_abrir)

    assert _motivo(ruta) is MotivoInconcluso.ILEGIBLE


def test_el_archivo_se_puede_renombrar_despues_de_leerlo(tmp_path: pathlib.Path) -> None:
    """En Windows un archivo abierto no se puede renombrar. En POSIX lo cubre ``ResourceWarning`` tratado como error."""
    ruta = _escribir(tmp_path, _NOMBRE, _CRASH)

    leer_texto_de_log(ruta)
    listar_crash_logs(tmp_path)
    ruta.rename(tmp_path / "renombrado.log")

    assert (tmp_path / "renombrado.log").read_bytes() == _CRASH


def test_una_linea_gigante_no_cuelga_el_parser(tmp_path: pathlib.Path) -> None:
    """Un mod puede ponerle a un objeto un nombre pensado para atascar una expresión regular."""
    trampas = [
        b'"' + b'\\"' * 2_000,
        b"[" * 4_000,
        b"[ 0] 0x1 " + b"a.a+" * 1_000,
        b"[ 0] 0x1 " + b"a.a+a" * 800 + b" ",
        b"[ 0] 0x1 " + b"a." * 2_000,
        b'Unhandled exception "' + b"A" * 4_000,
        b"Unhandled exception at 0x1 " + b"x.x+1y" * 600,
        b"[FE:" + b" " * 4_000,
        b"[ 0] " + b".esp" * 1_000,
        b"RAX" + b"\t" * 4_000,
        b"RSP+1: (" + b"a:*" * 1_300,
        b"[RSP+1] 0x1 (NiNode*)" + b"(" * 4_000,
        b"[1] TESNPC(" + b"File: `" * 580,
        b"[1] " + b"TESNPC(" * 580,
        b"[1] TESNPC(" + b"(" * 4_000,
        b"[1] TESNPC(" + b"a: `" * 1_000,
        b"[1] TESNPC(" + b"FormId: 1" * 440,
        b"PLUGINS" + b" (" * 2_000,
        b"A" * 4_000 + b":",
        b"PHYSICAL MEMORY: " + b"1" * 4_000,
        b"Light: " + b"1 " * 2_000,
        b"." * 4_000 + b".nif",
        b".nif" * 1_000,
        b'a.nif"' * 660,
        b"meshes/" * 580 + b"x.nif",
        b"\t" * 4_000 + b"Name:",
        b".dll" * 1_000,
        b".dll v1." * 500,
        b"a.nif.nif\\" * 400,
    ]
    cabeceras = {
        b"Skyrim SSE v1.6.1170\nCrashLoggerSSE v1-15-0-0\nUnhandled exception at 0x1 a.dll+1\n": (
            b"SYSTEM SPECS:\n",
            b"PROBABLE CALL STACK:\n",
            b"POSSIBLE RELEVANT OBJECTS:\n",
            b"STACK:\n",
            b"SKSE PLUGINS:\n",
            b"PLUGINS:\n",
        ),
        b"Unhandled native exception occurred at 0x1 (a.dll+1)\nFrameworkName: NetScriptFramework\n"
        b"FrameworkVersion: 15\nGameLibrary: SkyrimSE\nApplicationVersion: 1.5.97.0\n": (
            b"Probable callstack\n{\n",
            b"Stack\n{\n",
            b"Game plugins (3)\n{\n",
        ),
    }
    for cabecera, secciones in cabeceras.items():
        for seccion in secciones:
            cuerpo = b"\n".join(b"  " + trampa for trampa in trampas * 50)
            ruta = _escribir(tmp_path, _NOMBRE, cabecera + seccion + cuerpo)
            comienzo = time.perf_counter()

            leido = leer_crash_log(ruta)

            assert time.perf_counter() - comienzo < 5, seccion
            assert leido.crash is not None, "si no reconoce la cabecera, no llega a leer las trampas"
            assert leido.motivo is not None


def test_una_cabecera_llena_de_trampas_no_cuelga_el_reconocimiento(tmp_path: pathlib.Path) -> None:
    """Lo mismo para el olfateo, que se hace sobre todos los ``.log`` de la carpeta."""
    trampas = [
        b"GameLibrary: SkyrimSE\n" * 40,
        b"FrameworkName: NetScriptFramework\n" * 40,
        (b"GameLibrary: SkyrimSE" + b"x" * 1_500 + b"\n") * 40,
        b"CrashLoggerSSE v" * 4_000,
        b"Skyrim SSE v1.1.1.1.1" * 3_000,
        b"Unhandled exception at " * 2_800,
        b"CRASH TIME: " * 5_000,
    ]
    for trampa in trampas:
        ruta = _escribir(tmp_path, "otro.log", trampa)
        comienzo = time.perf_counter()

        assert listar_crash_logs(tmp_path) == ()
        assert leer_crash_log(ruta).motivo is MotivoInconcluso.FORMATO_DESCONOCIDO

        assert time.perf_counter() - comienzo < 2, trampa[:40]


# --- Buscar los crash logs de una carpeta ----------------------------------------------------------------------------


def test_lista_primero_el_mas_nuevo(tmp_path: pathlib.Path) -> None:
    _escribir(tmp_path, "crash-2026-01-08-10-00-00.log", _CRASH, hace=200)
    _escribir(tmp_path, _NOMBRE, _CRASH, hace=10)
    _escribir(tmp_path, "crash-2026-01-09-10-00-00.log", _CRASH, hace=100)

    assert [c.ruta.name for c in listar_crash_logs(tmp_path)] == [
        _NOMBRE,
        "crash-2026-01-09-10-00-00.log",
        "crash-2026-01-08-10-00-00.log",
    ]


def test_no_confunde_los_logs_de_los_mods_con_crash_logs(tmp_path: pathlib.Path) -> None:
    """La carpeta ``SKSE`` tiene un log por cada DLL, y casi todos son más nuevos que el crash."""
    _escribir(tmp_path, "skse64.log", (_FIXTURES / "skse64_1_6_1170.txt").read_bytes())
    _escribir(tmp_path, "po3_Tweaks.log", b"[12:00:00] cargado\n")
    _escribir(tmp_path, "CrashLogger.log", b"[12:00:00] CrashLoggerSSE v1-15-0-0 listo\n")
    _escribir(tmp_path, "crash-2026-01-10-21-30-05.dmp", b"MDMP")
    _escribir(tmp_path, _NOMBRE, _CRASH, hace=500)

    assert [c.ruta.name for c in listar_crash_logs(tmp_path)] == [_NOMBRE]


def test_reconoce_por_la_cabecera_un_crash_log_renombrado(tmp_path: pathlib.Path) -> None:
    _escribir(tmp_path, "el que se colgo en Riften.log", _CRASH)

    assert [c.ruta.name for c in listar_crash_logs(tmp_path)] == ["el que se colgo en Riften.log"]


@pytest.mark.parametrize(
    "nombre", [_NOMBRE, "2026-01-10-21-30-05.log", "Crash_2026_1_10_21-30-5.txt"], ids=["crash_logger", "tw", "nsf"]
)
def test_un_crash_log_vacio_sigue_siendo_el_mas_nuevo(tmp_path: pathlib.Path, nombre: str) -> None:
    """Saltearlo haría pasar por «el último crash» a uno viejo: la tool acusaría a un mod por un crash que no fue."""
    _escribir(tmp_path, "crash-2026-01-08-10-00-00.log", _CRASH, hace=500)
    _escribir(tmp_path, nombre, b"")

    ultimo = listar_crash_logs(tmp_path)[0]

    assert ultimo.ruta.name == nombre
    assert leer_crash_log(ultimo.ruta).motivo is MotivoInconcluso.VACIO


def test_corta_en_los_veinte_mas_nuevos(tmp_path: pathlib.Path) -> None:
    for minuto in range(25):
        _escribir(tmp_path, f"crash-2026-01-10-21-{minuto:02d}-00.log", _CRASH, hace=minuto)

    assert [c.ruta.name for c in listar_crash_logs(tmp_path)] == [
        f"crash-2026-01-10-21-{minuto:02d}-00.log" for minuto in range(20)
    ]


def test_solo_mira_los_archivos_mas_nuevos_de_una_carpeta_enorme(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lectura, "TOPE_DE_ARCHIVOS", 2)
    for hace in range(4):
        _escribir(tmp_path, f"crash-2026-01-10-21-0{hace}-00.log", _CRASH, hace=hace)

    assert [c.ruta.name for c in listar_crash_logs(tmp_path)] == [
        "crash-2026-01-10-21-00-00.log",
        "crash-2026-01-10-21-01-00.log",
    ]


def test_una_carpeta_que_no_existe_no_tiene_crash_logs(tmp_path: pathlib.Path) -> None:
    """Es el caso normal de quien nunca instaló un logger, no un error."""
    assert listar_crash_logs(tmp_path / "SKSE") == ()


@symlink_guard
def test_no_lista_enlaces_ni_entra_en_una_carpeta_enlazada(tmp_path: pathlib.Path) -> None:
    ajena = tmp_path / "ajena"
    ajena.mkdir()
    ajeno = _escribir(ajena, _NOMBRE, _CRASH)
    propia = tmp_path / "SKSE"
    propia.mkdir()
    (propia / _NOMBRE).symlink_to(ajeno)
    enlazada = tmp_path / "enlazada"
    enlazada.symlink_to(ajena, target_is_directory=True)

    assert listar_crash_logs(propia) == ()
    with pytest.raises(LogNoLeidoError) as error:
        listar_crash_logs(enlazada)
    assert error.value.motivo is MotivoInconcluso.ILEGIBLE


@junction_guard
def test_no_entra_en_una_carpeta_que_es_un_junction(tmp_path: pathlib.Path) -> None:
    ajena = tmp_path / "ajena"
    ajena.mkdir()
    _escribir(ajena, _NOMBRE, _CRASH)
    enlace = tmp_path / "SKSE"
    fallo = crear_junction(enlace, ajena)
    assert fallo is None, fallo

    with pytest.raises(LogNoLeidoError) as error:
        listar_crash_logs(enlace)

    assert error.value.motivo is MotivoInconcluso.ILEGIBLE


def test_una_carpeta_que_no_se_puede_listar_lo_dice(tmp_path: pathlib.Path) -> None:
    """Un archivo donde se espera la carpeta: «no hay crash logs» sería mentira."""
    archivo = _escribir(tmp_path, "SKSE", b"")

    with pytest.raises(LogNoLeidoError) as error:
        listar_crash_logs(archivo)

    assert error.value.motivo is MotivoInconcluso.ILEGIBLE


# --- Las dos lecturas completas --------------------------------------------------------------------------------------


def test_leer_crash_log_traduce_el_fallo_de_lectura_a_motivo(tmp_path: pathlib.Path) -> None:
    """Quien diagnostica recibe siempre una lectura; nunca una excepción que se pueda olvidar de atajar."""
    lectura_del_ausente = leer_crash_log(tmp_path / "no_esta.log")

    assert lectura_del_ausente.crash is None
    assert lectura_del_ausente.motivo is MotivoInconcluso.ILEGIBLE
    assert lectura_del_ausente.detalle


def test_leer_crash_log_toma_la_fecha_del_nombre_si_el_log_no_la_trae(tmp_path: pathlib.Path) -> None:
    leido = leer_crash_log(_escribir(tmp_path, _NOMBRE, _CRASH))

    assert leido.crash is not None
    assert leido.crash.fecha == datetime(2026, 1, 10, 21, 30, 5)


def test_leer_skse_log_dice_por_que_no_pudo(tmp_path: pathlib.Path) -> None:
    with pytest.raises(LogNoLeidoError) as ausente:
        leer_skse_log(tmp_path / "skse64.log")
    with pytest.raises(LogNoLeidoError) as otro:
        leer_skse_log(_escribir(tmp_path, "skse64.log", b"cualquier cosa\n"))

    assert ausente.value.motivo is MotivoInconcluso.ILEGIBLE
    assert otro.value.motivo is MotivoInconcluso.FORMATO_DESCONOCIDO


@pytest.mark.parametrize(
    ("renglon", "dlls", "recortado"),
    [
        ("plugin A.dll (00000001 A 01000000) loaded correctly (handle 1)\n", 1, False),
        (f"plugin A.dll (00000001 {'x' * 5_000} 01000000) loaded correctly (handle 1)\n", 0, True),
        (f"plugin A.dll (00000001 A 01000000) {'x' * 5_000}\n", 0, True),
        ("plugin A.dll (00000001 A 0100\n", 0, True),
        ("plugin A.dll (00000001 A 01000000) loaded correctly (handle 1", 0, True),
    ],
    ids=["entero", "nombre_larguisimo", "estado_larguisimo", "ya_venia_cortado", "sin_terminar"],
)
def test_leer_skse_log_avisa_si_recorto_una_linea(
    tmp_path: pathlib.Path, renglon: str, dlls: int, recortado: bool
) -> None:
    """El renglón recortado pierde su final, y con él la DLL: que no figure no prueba que SKSE no la cargó."""
    contenido = f"SKSE64 runtime: initialize (version = 2.2.6 01064920 01DC7B1627B5E000, os = 6.2 (9200))\n{renglon}"

    sesion = leer_skse_log(_escribir(tmp_path, "skse64.log", contenido.encode()))

    assert (len(sesion.plugins), sesion.recortado) == (dlls, recortado)
