"""Reconocer a Skyrim dentro del Job del launch, por HANDLE: la lógica, con una API Win32 falsa.

SKSE crea ``SkyrimSE.exe`` y se va, así que el worker nunca tiene el proceso del juego como hijo propio. La
propiedad que fijan estos tests: *un PID sólo sirve para pedir un handle; toda la identidad —pertenencia al Job,
ejecutable, hora de creación, salida— se comprueba sobre ESE handle*, y lo que no se pudo comprobar no acredita.

La semántica real del sistema operativo se prueba en ``test_vfs_proceso_del_job_windows.py``.
"""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Callable
from dataclasses import dataclass

import pytest

from sky_claw.local.mo2 import vfs_proceso_del_job as modulo
from sky_claw.local.mo2.vfs_job_identity import JobIdentityError, PruebaDeJob
from sky_claw.local.mo2.vfs_proceso_del_job import AtribucionDeProcesoError, ProcesoVigilado

JOB = 9000
YO = 10
NOMBRE = "Local\\SkyClawVfs-" + "ab" * 16
PRUEBA = PruebaDeJob(nombre=NOMBRE, pid=YO, procesos_totales=1, procesos_activos=1)


@dataclass
class _Miembro:
    """Un proceso que el kernel lista en el Job, con lo que responde su HANDLE."""

    pid: int
    imagen: str
    en_job: bool = True
    murio: bool = False
    ilegible: bool = False
    creado: float = 1000.5


class _Api:
    """API en memoria: registra cada handle abierto y cerrado y admite una falla en cualquier método."""

    def __init__(self, *miembros: _Miembro, falla_en: str | None = None, worker_en_job: bool = True) -> None:
        self.miembros = list(miembros)
        self.falla_en = falla_en
        self.worker_en_job = worker_en_job
        self.abiertos: list[int] = []
        self.cerrados: list[int] = []
        self.vivos: dict[int, bool] = {}
        self.codigos: dict[int, int] = {}
        self.esperas: list[tuple[int, int]] = []

    def _tal_vez_fallar(self, metodo: str) -> None:
        if self.falla_en == metodo:
            raise OSError(f"falla inyectada en {metodo}")

    def _de(self, handle: int) -> _Miembro:
        assert handle in self.abiertos and handle not in self.cerrados, f"se usó un handle ajeno o cerrado: {handle}"
        return next(m for m in self.miembros if m.pid + 100_000 == handle)

    def _abrir(self, handle: int) -> int:
        # Cada foto abre sus propios handles: el valor puede repetirse una vez cerrado el anterior.
        assert handle not in self.retenidos, "se reabrió un handle que seguía retenido"
        if handle in self.cerrados:
            self.cerrados.remove(handle)
        self.abiertos.append(handle)
        return handle

    @property
    def retenidos(self) -> set[int]:
        return set(self.abiertos) - set(self.cerrados)

    def abrir_job(self, nombre: str) -> int:
        self._tal_vez_fallar("abrir_job")
        assert nombre == NOMBRE
        return self._abrir(JOB)

    def proceso_actual_en_job(self, job: int) -> bool:
        self._tal_vez_fallar("proceso_actual_en_job")
        assert job == JOB
        return self.worker_en_job

    def pids_del_job(self, job: int) -> tuple[int, ...]:
        self._tal_vez_fallar("pids_del_job")
        assert job == JOB
        return (YO, *(m.pid for m in self.miembros))

    def abrir_proceso(self, pid: int) -> int | None:
        self._tal_vez_fallar("abrir_proceso")
        assert pid != YO, "el worker no se busca a sí mismo"
        miembro = next(m for m in self.miembros if m.pid == pid)
        if miembro.ilegible:
            raise JobIdentityError("OpenProcess falló (GetLastError=5)")
        if miembro.murio:
            return None
        return self._abrir(pid + 100_000)

    def proceso_en_job(self, proceso: int, job: int) -> bool:
        self._tal_vez_fallar("proceso_en_job")
        assert job == JOB, "la pertenencia se pregunta contra el Job del launch, nunca contra NULL"
        return self._de(proceso).en_job

    def imagen(self, proceso: int) -> str:
        self._tal_vez_fallar("imagen")
        return self._de(proceso).imagen

    def creado_en(self, proceso: int) -> float:
        self._tal_vez_fallar("creado_en")
        return self._de(proceso).creado

    def espera_su_fin(self, proceso: int, milisegundos: int) -> bool:
        self._tal_vez_fallar("espera_su_fin")
        self.esperas.append((proceso, milisegundos))
        return not self.vivos.get(self._de(proceso).pid, True)

    def codigo_de_salida(self, proceso: int) -> int:
        self._tal_vez_fallar("codigo_de_salida")
        return self.codigos[self._de(proceso).pid]

    def cerrar(self, handle: int) -> None:
        assert handle not in self.cerrados, "doble cierre: el valor pudo reciclarse"
        self.cerrados.append(handle)
        self._tal_vez_fallar("cerrar")


@pytest.fixture
def juego(tmp_path: pathlib.Path) -> pathlib.Path:
    ruta = (tmp_path / "juego").resolve()
    ruta.mkdir()
    (ruta / "SkyrimSE.exe").write_bytes(b"MZ")
    (ruta / "skse64_loader.exe").write_bytes(b"MZ")
    return ruta / "SkyrimSE.exe"


def _vigia(api: _Api, juego: pathlib.Path) -> ProcesoVigilado:
    return ProcesoVigilado(PRUEBA, juego, api=api)


# ---------------------------------------------------------------------------
# 1. Lo que acredita
# ---------------------------------------------------------------------------


def test_reconoce_al_unico_skyrim_del_job_y_conserva_solo_su_handle(juego: pathlib.Path) -> None:
    api = _Api(_Miembro(20, str(juego.with_name("skse64_loader.exe"))), _Miembro(30, str(juego), creado=1234.25))
    vigia = _vigia(api, juego)

    foto = vigia.buscar()

    assert (foto.encontrado, foto.completa) == (True, True)
    assert (vigia.pid, vigia.create_time) == (30, 1234.25)
    # El handle del Job NO se retiene: uno abierto impediría que KILL_ON_JOB_CLOSE terminara el árbol.
    assert api.retenidos == {100_030}
    vigia.cerrar()
    assert api.retenidos == set()


def test_el_nombre_del_ejecutable_no_distingue_mayusculas(juego: pathlib.Path) -> None:
    api = _Api(_Miembro(30, str(juego.with_name("SKYRIMSE.EXE"))))
    vigia = _vigia(api, juego)
    if not juego.with_name("SKYRIMSE.EXE").exists():
        pytest.skip("sistema de archivos sensible a mayúsculas: esa ruta no existe")
    assert vigia.buscar().encontrado is True


def test_sin_skyrim_la_foto_completa_lo_dice_y_no_retiene_nada(juego: pathlib.Path) -> None:
    api = _Api(_Miembro(20, str(juego.with_name("skse64_loader.exe"))))
    vigia = _vigia(api, juego)

    foto = vigia.buscar()

    assert (foto.encontrado, foto.completa) == (False, True)
    assert api.retenidos == set()
    with pytest.raises(AtribucionDeProcesoError, match="todavía no"):
        _ = vigia.pid


# ---------------------------------------------------------------------------
# 2. Lo que NO acredita: el PID nunca alcanza
# ---------------------------------------------------------------------------


def test_un_pid_reciclado_fuera_del_job_no_se_atribuye(juego: pathlib.Path) -> None:
    """El PID salió de la lista del Job, pero el handle que devolvió ya es de OTRO proceso: el Skyrim del usuario."""
    api = _Api(_Miembro(30, str(juego), en_job=False))
    vigia = _vigia(api, juego)

    assert vigia.buscar().encontrado is False
    assert api.retenidos == set()


def test_un_miembro_que_murio_entre_la_lista_y_la_apertura_no_es_un_error(juego: pathlib.Path) -> None:
    api = _Api(_Miembro(20, str(juego.with_name("skse64_loader.exe")), murio=True), _Miembro(30, str(juego)))
    vigia = _vigia(api, juego)
    foto = vigia.buscar()
    assert (foto.encontrado, foto.completa) == (True, True)


def test_con_un_miembro_ilegible_la_foto_no_acredita_aunque_haya_un_skyrim_legible(juego: pathlib.Path) -> None:
    """El ilegible podría ser un segundo Skyrim: una foto incompleta no prueba que haya exactamente uno."""
    api = _Api(_Miembro(30, str(juego)), _Miembro(40, "?", ilegible=True))
    vigia = _vigia(api, juego)

    foto = vigia.buscar()

    assert (foto.encontrado, foto.completa) == (False, False)
    assert api.retenidos == set(), "el candidato legible no puede quedar con su handle abierto"


def test_dos_skyrim_en_el_mismo_job_fallan_cerrado_sin_retener_handles(juego: pathlib.Path) -> None:
    api = _Api(_Miembro(30, str(juego)), _Miembro(31, str(juego)))
    with pytest.raises(AtribucionDeProcesoError, match="más de un"):
        _vigia(api, juego).buscar()
    assert api.retenidos == set()


def test_un_skyrim_de_otra_instalacion_dentro_del_job_falla_cerrado(
    juego: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    otra = (tmp_path / "otra").resolve()
    otra.mkdir()
    (otra / "SkyrimSE.exe").write_bytes(b"MZ")
    api = _Api(_Miembro(30, str(otra / "SkyrimSE.exe")))
    with pytest.raises(AtribucionDeProcesoError, match="manifiesto"):
        _vigia(api, juego).buscar()
    assert api.retenidos == set()


def test_si_el_worker_ya_no_esta_en_su_job_no_hay_atribucion_posible(juego: pathlib.Path) -> None:
    api = _Api(_Miembro(30, str(juego)), worker_en_job=False)
    with pytest.raises(AtribucionDeProcesoError, match="worker"):
        _vigia(api, juego).buscar()
    assert api.retenidos == set()


@pytest.mark.parametrize("metodo", ["abrir_job", "proceso_actual_en_job", "pids_del_job"])
def test_si_no_se_puede_mirar_el_job_es_un_error_de_atribucion_y_no_deja_handles(
    juego: pathlib.Path, metodo: str
) -> None:
    api = _Api(_Miembro(30, str(juego)), falla_en=metodo)
    with pytest.raises(AtribucionDeProcesoError, match=metodo):
        _vigia(api, juego).buscar()
    assert api.retenidos == set()


@pytest.mark.parametrize("metodo", ["abrir_proceso", "proceso_en_job", "imagen", "creado_en"])
def test_si_no_se_puede_leer_un_miembro_la_foto_queda_incompleta_y_dice_por_que(
    juego: pathlib.Path, metodo: str
) -> None:
    """Medido en Windows: a un proceso que está terminando, ``QueryFullProcessImageNameW`` le contesta ACCESS_DENIED.

    El loader termina justo cuando se lo mira. No es un error de identidad: se saca otra foto.
    """
    api = _Api(_Miembro(30, str(juego)), falla_en=metodo)
    vigia = _vigia(api, juego)

    foto = vigia.buscar()

    assert (foto.encontrado, foto.completa) == (False, False)
    assert metodo in foto.motivo
    assert api.retenidos == set()
    api.falla_en = None
    assert vigia.buscar().encontrado is True, "la foto siguiente, ya legible, acredita"


def test_un_ejecutable_con_ese_nombre_que_no_se_puede_resolver_no_acredita(
    juego: pathlib.Path, tmp_path: pathlib.Path
) -> None:
    api = _Api(_Miembro(30, str(tmp_path / "no-existe" / "SkyrimSE.exe")))
    foto = _vigia(api, juego).buscar()
    assert (foto.encontrado, foto.completa) == (False, False)
    assert api.retenidos == set()


# ---------------------------------------------------------------------------
# 3. La salida: por el handle, sin confundir «sigue vivo» con un código
# ---------------------------------------------------------------------------


def test_la_salida_se_lee_del_handle_y_queda_fija(juego: pathlib.Path) -> None:
    api = _Api(_Miembro(30, str(juego)))
    vigia = _vigia(api, juego)
    vigia.buscar()

    assert vigia.esperar_salida(0.25) is None
    assert api.esperas == [(100_030, 250)]

    api.vivos[30] = False
    api.codigos[30] = 0xC0000005
    assert vigia.esperar_salida(0.25) == 0xC0000005
    assert vigia.esperar_salida(0.25) == 0xC0000005
    assert len(api.esperas) == 2, "un proceso ya terminado no se vuelve a consultar"


def test_salir_con_259_no_es_seguir_vivo(juego: pathlib.Path) -> None:
    """``GetExitCodeProcess`` devuelve 259 (STILL_ACTIVE) para un proceso vivo: lo que decide es la espera."""
    api = _Api(_Miembro(30, str(juego)))
    vigia = _vigia(api, juego)
    vigia.buscar()
    api.vivos[30] = False
    api.codigos[30] = 259
    assert vigia.esperar_salida(0.0) == 259


def test_sin_proceso_reconocido_no_se_puede_esperar_una_salida(juego: pathlib.Path) -> None:
    with pytest.raises(AtribucionDeProcesoError, match="todavía no"):
        _vigia(_Api(), juego).esperar_salida(0.1)


def test_un_proceso_ya_reconocido_no_se_vuelve_a_buscar(juego: pathlib.Path) -> None:
    api = _Api(_Miembro(30, str(juego)))
    vigia = _vigia(api, juego)
    vigia.buscar()
    with pytest.raises(AtribucionDeProcesoError, match="ya se reconoció"):
        vigia.buscar()
    assert api.retenidos == {100_030}


@pytest.mark.parametrize("metodo", ["espera_su_fin", "codigo_de_salida"])
def test_si_no_se_puede_leer_la_salida_es_un_error_nunca_un_codigo(juego: pathlib.Path, metodo: str) -> None:
    api = _Api(_Miembro(30, str(juego)), falla_en=metodo)
    vigia = _vigia(api, juego)
    vigia.buscar()
    api.vivos[30] = False
    api.codigos[30] = 0
    with pytest.raises(AtribucionDeProcesoError, match=metodo):
        vigia.esperar_salida(0.1)


def test_cerrar_es_idempotente_y_un_cierre_fallido_se_ve_sin_reintentarse(juego: pathlib.Path) -> None:
    api = _Api(_Miembro(30, str(juego)))
    vigia = _vigia(api, juego)
    vigia.cerrar()  # sin proceso reconocido no hay nada que cerrar
    vigia.buscar()
    api.falla_en = "cerrar"
    with pytest.raises(AtribucionDeProcesoError, match="cerrar"):
        vigia.cerrar()
    vigia.cerrar()  # el valor del handle pudo reciclarse: no hay un segundo intento
    assert api.cerrados.count(100_030) == 1


def test_un_fallo_y_su_cierre_fallido_viajan_juntos(juego: pathlib.Path) -> None:
    class _ApiQueFallaDosVeces(_Api):
        def cerrar(self, handle: int) -> None:
            super().cerrar(handle)
            if handle != JOB:
                raise OSError("CloseHandle falló")

    api = _ApiQueFallaDosVeces(_Miembro(30, str(juego)), _Miembro(31, str(juego)))
    with pytest.raises(AtribucionDeProcesoError) as error:
        _vigia(api, juego).buscar()
    assert "más de un" in str(error.value)
    assert "CloseHandle falló" in str(error.value)
    assert api.retenidos == set(), "un cierre fallido no salva a los demás handles"


def test_si_el_unico_fallo_es_un_cierre_no_queda_nadie_reconocido(juego: pathlib.Path) -> None:
    """Un handle del Job que no se cerró impediría terminar el árbol: esa foto no puede valer como éxito."""

    class _ApiQueNoCierraElJob(_Api):
        def cerrar(self, handle: int) -> None:
            super().cerrar(handle)
            if handle == JOB:
                raise OSError("CloseHandle del Job falló")

    api = _ApiQueNoCierraElJob(_Miembro(30, str(juego)))
    vigia = _vigia(api, juego)
    with pytest.raises(AtribucionDeProcesoError, match="CloseHandle del Job"):
        vigia.buscar()
    assert api.retenidos == set()
    with pytest.raises(AtribucionDeProcesoError, match="todavía no"):
        _ = vigia.pid


# ---------------------------------------------------------------------------
# 4. Anclas del módulo
# ---------------------------------------------------------------------------


def _arbol() -> ast.Module:
    return ast.parse(pathlib.Path(modulo.__file__).read_text(encoding="utf-8"))


def test_toda_la_familia_de_la_api_tiene_su_modo_de_falla_probado() -> None:
    """Un método nuevo del protocolo rompe esto hasta que entre en una de las matrices de falla de arriba."""
    protocolo = next(n for n in _arbol().body if isinstance(n, ast.ClassDef) and n.name == "ApiDeProcesosDelJob")
    assert {n.name for n in protocolo.body if isinstance(n, ast.FunctionDef)} == {
        "abrir_job",
        "proceso_actual_en_job",
        "pids_del_job",
        "abrir_proceso",
        "proceso_en_job",
        "imagen",
        "creado_en",
        "espera_su_fin",
        "codigo_de_salida",
        "cerrar",
    }


def test_el_modulo_solo_mira_no_puede_terminar_ni_buscar_por_parentesco() -> None:
    """Terminar el árbol es del Job del bridge. Acá sólo se abre con consulta y espera, y nada recorre PPIDs."""
    arbol = _arbol()
    nombres = {n.attr for n in ast.walk(arbol) if isinstance(n, ast.Attribute)} | {
        n.id for n in ast.walk(arbol) if isinstance(n, ast.Name)
    }
    prohibidos = {
        "TerminateProcess",
        "TerminateJobObject",
        "AssignProcessToJobObject",
        "CreateToolhelp32Snapshot",
        "children",
        "parents",
        "ppid",
        "psutil",
        "kill",
    }
    assert nombres.isdisjoint(prohibidos)
    fuente = pathlib.Path(modulo.__file__).read_text(encoding="utf-8")
    assert "_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000" in fuente
    assert "_SYNCHRONIZE = 0x00100000" in fuente
    aperturas = [
        ast.unparse(n.args[0])
        for n in ast.walk(arbol)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "OpenProcess"
    ]
    assert aperturas == ["_PROCESS_QUERY_LIMITED_INFORMATION | _SYNCHRONIZE"]


@pytest.mark.parametrize("construir", [lambda juego: ProcesoVigilado(PRUEBA, juego)])
def test_fuera_de_windows_la_api_por_defecto_falla_cerrado(
    monkeypatch: pytest.MonkeyPatch, juego: pathlib.Path, construir: Callable[[pathlib.Path], ProcesoVigilado]
) -> None:
    monkeypatch.setattr(modulo.sys, "platform", "linux")
    with pytest.raises(AtribucionDeProcesoError, match="Windows"):
        construir(juego).buscar()
