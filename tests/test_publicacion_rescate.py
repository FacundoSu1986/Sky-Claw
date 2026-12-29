"""Una publicación cortada entre el rename y la confirmación se destraba sola en el arranque.

Sin confirmar, el disco no dice cuál mod vale. Antes el arranque preservaba los dos y repetía
``CONCURRENT_MODIFICATION`` para siempre: la herramienta no volvía a publicar. Decisión del propietario
(2026-12-26): la salida sin confirmar se mueve a ``rescate/``, fuera de ``mods/``, y vuelve lo que había.

La propiedad: *el arranque deja* ``mods/`` *como estaba antes de publicar, y ningún byte se pierde*. Vale para
los dos usuarios del módulo compartido (BodySlide y el caché de pasto).
"""

from __future__ import annotations

import dataclasses
import itertools
import pathlib
import stat
import subprocess
import sys
import textwrap
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from sky_claw.app.db.locks import DistributedLockManager
from sky_claw.app.security.sanitize import sanitize_for_prompt
from sky_claw.local.frozen_runtime.root_lock import OwnerLiveness
from sky_claw.local.tools import grass_publicacion as gp
from sky_claw.local.tools import publicacion_de_mod as generico
from sky_claw.local.tools.bodyslide_journal import (
    AlmacenDeJournal,
    IdentidadDeProceso,
    SalidaDelPendiente,
    Veredicto,
    liberar_cuarentena,
    poner_en_cuarentena,
)
from sky_claw.local.tools.bodyslide_publicacion import PERFIL_BODYSLIDE
from sky_claw.local.tools.rollback_reconciler import reconcile_bodyslide_publicaciones, reconcile_grass_publicaciones

RAIZ = pathlib.Path(__file__).resolve().parents[1]
RUN_ID = "d" * 32
MAQUINA = "maquina-de-prueba"
DUENIO = IdentidadDeProceso(pid=4321, creado=1700000000.5)
PREVIO = {"meta.ini": b"previo", "meshes/viejo.nif": b"malla vieja"}
#: Como la deja una corrida, más un archivo que el usuario agregó a mano después del corte.
NUEVO = {"meta.ini": b"nuevo", "meshes/nuevo.nif": b"malla nueva", "a mano.txt": b"del usuario"}


def _sin_endurecer(_ruta: pathlib.Path) -> None:
    return None


def _muerto(_pid: int, _creado: float) -> OwnerLiveness:
    return OwnerLiveness.DEAD


def _escribir(raiz: pathlib.Path, archivos: dict[str, bytes]) -> None:
    raiz.mkdir()
    for nombre, datos in archivos.items():
        (raiz / nombre).parent.mkdir(parents=True, exist_ok=True)
        (raiz / nombre).write_bytes(datos)


def _arbol(raiz: pathlib.Path) -> dict[str, bytes]:
    return {p.relative_to(raiz).as_posix(): p.read_bytes() for p in sorted(raiz.rglob("*")) if p.is_file()}


@dataclasses.dataclass(frozen=True)
class Escenario:
    """Una herramienta sobre un MO2 sintético: su perfil de publicación, su almacén y sus carpetas."""

    perfil: generico.PerfilDePublicacion
    almacen: AlmacenDeJournal
    mo2: pathlib.Path

    @property
    def mods(self) -> pathlib.Path:
        return self.mo2 / "mods"

    @property
    def mod(self) -> pathlib.Path:
        return self.mods / self.perfil.nombre_del_mod

    @property
    def rescates(self) -> pathlib.Path:
        return self.perfil.raiz_de_backups(self.mods).parent / "rescate"

    def rescatados(self) -> dict[str, dict[str, bytes]]:
        """``{carpeta de la corrida: contenido}``; exige que cada una tenga sólo el mod."""
        if not self.rescates.exists():
            return {}
        vistos = {}
        for carpeta in sorted(self.rescates.iterdir()):
            assert [p.name for p in carpeta.iterdir()] == [self.perfil.nombre_del_mod]
            vistos[carpeta.name] = _arbol(carpeta / self.perfil.nombre_del_mod)
        return vistos

    def abrir(self, run_id: str = RUN_ID) -> generico.PublicacionEnCurso:
        return generico.abrir(
            self.perfil,
            self.almacen,
            mods_dir=self.mods,
            run_id=run_id,
            maquina=MAQUINA,
            duenio=DUENIO,
            endurecer=_sin_endurecer,
        )

    def cortar(self, *, previo: bool) -> generico.PublicacionEnCurso:
        """El corte: la salida nueva ya está en ``mods/`` y el journal sigue sin confirmar."""
        if previo:
            _escribir(self.mod, PREVIO)
        pub = self.abrir()
        if previo:
            self.mod.rename(pub.backup)
        _escribir(self.mod, NUEVO)
        return pub

    def recuperar(self, **opciones: Any) -> generico.InformeDeRecuperacion:
        (ruta,) = generico.listar(self.perfil, self.almacen)
        argumentos: dict[str, Any] = {"maquina": MAQUINA, "vivacidad": _muerto, **opciones}
        return generico.recuperar(self.perfil, ruta, almacen=self.almacen, mods_dir=self.mods, **argumentos)

    def diagnosticar(self, **opciones: Any) -> generico.DiagnosticoDelPendiente:
        (ruta,) = generico.listar(self.perfil, self.almacen)
        argumentos: dict[str, Any] = {"maquina": MAQUINA, "mods_dir": self.mods, **opciones}
        return generico.diagnosticar(self.perfil, ruta, almacen=self.almacen, **argumentos)

    def exigir_como_antes(self, *, previo: bool) -> None:
        """``mods/`` tiene exactamente lo de antes, no queda journal ni backup y se puede volver a publicar."""
        assert sorted(p.name for p in self.mods.iterdir()) == ([self.perfil.nombre_del_mod] if previo else [])
        if previo:
            assert _arbol(self.mod) == PREVIO
        assert generico.listar(self.perfil, self.almacen) == []
        assert list(self.perfil.raiz_de_backups(self.mods).iterdir()) == []
        self.abrir("e" * 32).cerrar()


PERFILES: dict[str, Callable[[], generico.PerfilDePublicacion]] = {
    "bodyslide": lambda: PERFIL_BODYSLIDE,
    "pasto": lambda: gp.perfil_de_publicacion("Default"),
}


@pytest.fixture(params=sorted(PERFILES))
def escenario(request: pytest.FixtureRequest, tmp_path: pathlib.Path) -> Escenario:
    mo2 = tmp_path / "MO2"
    (mo2 / "mods").mkdir(parents=True)
    (mo2 / "profiles" / "Default").mkdir(parents=True)
    almacen = AlmacenDeJournal(tmp_path / "estado" / request.param, endurecer=_sin_endurecer)
    return Escenario(PERFILES[request.param](), almacen, mo2)


@pytest.fixture
async def lock_manager(tmp_path: pathlib.Path) -> Any:
    manager = DistributedLockManager(
        tmp_path / "locks.db", default_ttl=5.0, max_retries=1, backoff_base=0.01, backoff_max=0.02
    )
    await manager.initialize()
    yield manager
    await manager.close()


con_y_sin_previo = pytest.mark.parametrize("previo", [True, False], ids=["con_previo", "primera"])


# --------------------------------------------------------------------------- de punta a punta


_HIJO = textwrap.dedent(
    """
    import os, pathlib, sys
    from sky_claw.local.tools import grass_publicacion as gp, publicacion_de_mod as generico
    from sky_claw.local.tools.bodyslide_journal import AlmacenDeJournal
    from sky_claw.local.tools.bodyslide_publicacion import PERFIL_BODYSLIDE

    cual, estado, mods, nuevo = sys.argv[1], *map(pathlib.Path, sys.argv[2:])
    perfil = PERFIL_BODYSLIDE if cual == "BodySlide" else gp.perfil_de_publicacion("Default")
    nada = lambda _p: None
    pub = generico.abrir(
        perfil,
        AlmacenDeJournal(estado, endurecer=nada),
        mods_dir=mods,
        run_id="d" * 32,
        maquina="maquina-de-prueba",
        endurecer=nada,
    )
    mod = mods / perfil.nombre_del_mod
    if mod.exists():
        mod.rename(pub.backup)
    os.rename(nuevo, mod)
    os._exit(9)
    """
)


@con_y_sin_previo
async def test_un_proceso_que_muere_antes_de_confirmar_se_destraba_en_el_arranque(
    escenario: Escenario, tmp_path: pathlib.Path, lock_manager: Any, previo: bool
) -> None:
    """Muerte dura real, dueño real y los consumidores que corre el arranque, bajo su lock."""
    if previo:
        _escribir(escenario.mod, PREVIO)
    _escribir(tmp_path / "nuevo", NUEVO)
    hijo = subprocess.run(
        [
            sys.executable,
            "-c",
            _HIJO,
            escenario.perfil.etiqueta,
            str(escenario.almacen.directorio),
            str(escenario.mods),
            str(tmp_path / "nuevo"),
        ],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert hijo.returncode == 9, hijo.stderr
    assert _arbol(escenario.mod) == NUEVO

    comunes = {"almacen": escenario.almacen, "mods_dir": escenario.mods, "maquina": MAQUINA}
    if escenario.perfil is PERFIL_BODYSLIDE:
        resultado = await reconcile_bodyslide_publicaciones(**comunes, lock_manager=lock_manager)
    else:
        resultado = await reconcile_grass_publicaciones(
            **comunes, profiles_dir=escenario.mo2 / "profiles", lock_manager=lock_manager
        )

    assert [i.veredicto for i in resultado.informes] == [Veredicto.RESTAURADO]
    assert escenario.rescatados() == {RUN_ID: NUEVO}
    escenario.exigir_como_antes(previo=previo)


@con_y_sin_previo
def test_el_informe_y_el_log_dicen_donde_quedo_la_salida(
    escenario: Escenario, previo: bool, caplog: pytest.LogCaptureFixture
) -> None:
    escenario.cortar(previo=previo)

    informe = escenario.recuperar()

    assert informe.restaurados == ((escenario.perfil.nombre_del_mod,) if previo else ())
    destino = informe.detalle.split("'")[1]
    assert _arbol(pathlib.Path(destino)) == NUEVO
    assert pathlib.Path(destino).samefile(escenario.rescates / RUN_ID / escenario.perfil.nombre_del_mod)
    avisos = [r.getMessage() for r in caplog.records if r.name == escenario.perfil.logger.name]
    assert any(
        destino in aviso and "no se borró nada" in aviso and "a mano" in aviso and "ya no están activos" in aviso
        for aviso in avisos
    ), avisos


# --------------------------------------------------------------------------- la clase entera, enumerada


#: Los únicos estados sin confirmar que el arranque no cierra: había un mod y no está en ningún lado.
SIN_SALIDA = {(True, False, "ausente")}


@pytest.mark.parametrize(
    ("previo", "backup", "salida"),
    list(itertools.product([True, False], [True, False], ["ausente", "vacia", "con_datos"])),
)
def test_todo_corte_sin_confirmar_se_cierra_sin_perder_un_byte(
    escenario: Escenario, previo: bool, backup: bool, salida: str
) -> None:
    """Producto completo de lo que puede haber en disco. Una fila nueva trabada tiene que entrar en ``SIN_SALIDA``."""
    if previo:
        _escribir(escenario.mod, PREVIO)
    pub = escenario.abrir()
    if previo:
        escenario.mod.rename(escenario.mo2 / "fuera")
    if backup:
        _escribir(pub.backup, PREVIO)
    if salida != "ausente":
        _escribir(escenario.mod, NUEVO if salida == "con_datos" else {})
    antes = sorted(p.read_bytes() for p in escenario.mo2.rglob("*") if p.is_file())

    informe = escenario.recuperar()

    trabado = (previo, backup, salida) in SIN_SALIDA
    assert pub.ruta.exists() is trabado, informe
    assert (informe.veredicto in {Veredicto.RESTAURADO, Veredicto.SIN_CAMBIOS}) is not trabado
    assert sorted(p.read_bytes() for p in escenario.mo2.rglob("*") if p.is_file()) == antes
    if backup:
        assert _arbol(escenario.mod) == PREVIO


def _maquina_ajena(_e: Escenario) -> dict[str, Any]:
    return {"maquina": "otra"}


def _maquina_desconocida(_e: Escenario) -> dict[str, Any]:
    return {"maquina": None}


def _duenio_vivo(_e: Escenario) -> dict[str, Any]:
    return {"vivacidad": lambda _p, _c: OwnerLiveness.ALIVE}


def _duenio_indeterminado(_e: Escenario) -> dict[str, Any]:
    return {"vivacidad": lambda _p, _c: OwnerLiveness.INDETERMINATE}


def _cuarentena(e: Escenario) -> dict[str, Any]:
    e.almacen.marcador_de_cuarentena.write_text("{}", encoding="utf-8")
    return {}


def _otra_carpeta_fisica(e: Escenario) -> dict[str, Any]:
    original = e.mo2 / "mods_original"
    e.mods.rename(original)
    e.mods.mkdir()  # misma ruta, otro índice
    _escribir(e.mod, NUEVO)
    return {}


@con_y_sin_previo
@pytest.mark.parametrize(
    ("falta", "esperado"),
    [
        (_maquina_ajena, Veredicto.HOLD_IDENTIDAD),
        (_maquina_desconocida, Veredicto.HOLD_IDENTIDAD),
        (_otra_carpeta_fisica, Veredicto.HOLD_IDENTIDAD),
        (_cuarentena, Veredicto.HOLD_CUARENTENA),
        (_duenio_vivo, Veredicto.HOLD_MUTACION_EN_VUELO),
        (_duenio_indeterminado, Veredicto.HOLD_TERMINALITY_UNKNOWN),
    ],
)
def test_si_falta_una_prueba_no_se_mueve_nada(
    escenario: Escenario, previo: bool, falta: Callable[[Escenario], dict[str, Any]], esperado: Veredicto
) -> None:
    pub = escenario.cortar(previo=previo)
    opciones = falta(escenario)

    informe = escenario.recuperar(**opciones)

    assert informe.veredicto is esperado
    assert _arbol(escenario.mod) == NUEVO
    assert not previo or _arbol(pub.backup) == PREVIO
    assert not escenario.rescates.exists()
    assert pub.ruta.exists()


# --------------------------------------------------------------------------- cortes durante la recuperación


@pytest.fixture
def renames(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[int], None]]:
    """``renames(n)`` hace fallar el n-ésimo ``Path.rename`` que venga; los demás corren de verdad."""
    original = pathlib.Path.rename
    pendiente: list[int] = []

    def _rename(self: pathlib.Path, destino: pathlib.Path) -> pathlib.Path:
        if pendiente:
            pendiente[0] -= 1
            if pendiente[0] == 0:
                pendiente.clear()
                raise PermissionError(13, "un archivo está abierto", str(self))
        return original(self, destino)

    monkeypatch.setattr(pathlib.Path, "rename", _rename)
    yield pendiente.append


@con_y_sin_previo
def test_con_el_mod_en_uso_no_se_mueve_nada_y_el_arranque_siguiente_termina(
    escenario: Escenario, previo: bool, renames: Callable[[int], None]
) -> None:
    """MO2 o el juego con un archivo abierto: Windows rechaza el rename de la carpeta."""
    pub = escenario.cortar(previo=previo)
    renames(1)

    informe = escenario.recuperar()

    assert informe.veredicto is Veredicto.RESTORE_FAILED
    assert _arbol(escenario.mod) == NUEVO
    assert not previo or _arbol(pub.backup) == PREVIO

    assert escenario.recuperar().veredicto is Veredicto.RESTAURADO
    assert escenario.rescatados() == {RUN_ID: NUEVO}  # reusa la carpeta que quedó vacía: no deja otra
    escenario.exigir_como_antes(previo=previo)


def test_un_corte_entre_el_rescate_y_la_restauracion_lo_termina_el_arranque_siguiente(
    escenario: Escenario, renames: Callable[[int], None]
) -> None:
    pub = escenario.cortar(previo=True)
    renames(2)

    assert escenario.recuperar().veredicto is Veredicto.RESTORE_FAILED
    assert not escenario.mod.exists() and _arbol(pub.backup) == PREVIO

    assert escenario.recuperar().veredicto is Veredicto.RESTAURADO
    assert escenario.rescatados() == {RUN_ID: NUEVO}
    escenario.exigir_como_antes(previo=True)


def test_un_rescate_nunca_pisa_a_otro(escenario: Escenario, renames: Callable[[int], None]) -> None:
    """Rescatada la primera, algo vuelve a escribir en el mod antes del arranque siguiente."""
    escenario.cortar(previo=True)
    renames(2)
    escenario.recuperar()
    _escribir(escenario.mod, {"otra.txt": b"otra cosa"})

    assert escenario.recuperar().veredicto is Veredicto.RESTAURADO

    assert escenario.rescatados() == {RUN_ID: NUEVO, f"{RUN_ID}-2": {"otra.txt": b"otra cosa"}}
    escenario.exigir_como_antes(previo=True)


def test_un_archivo_de_solo_lectura_se_rescata_igual(escenario: Escenario) -> None:
    escenario.cortar(previo=True)
    (escenario.mod / "meta.ini").chmod(stat.S_IREAD)

    try:
        assert escenario.recuperar().veredicto is Veredicto.RESTAURADO
        assert escenario.rescatados() == {RUN_ID: NUEVO}
    finally:
        for archivo in escenario.mo2.rglob("meta.ini"):
            archivo.chmod(stat.S_IREAD | stat.S_IWRITE)


# --------------------------------------------------------------------------- la carpeta de rescate


def _enlazar(enlace: pathlib.Path, destino: pathlib.Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(destino), str(enlace))
    else:
        enlace.symlink_to(destino, target_is_directory=True)


@con_y_sin_previo
@pytest.mark.parametrize("forma", ["enlace", "archivo"])
def test_una_carpeta_de_rescate_que_no_es_propia_no_recibe_nada(
    escenario: Escenario, tmp_path: pathlib.Path, previo: bool, forma: str
) -> None:
    """Un enlace mandaría la salida a un árbol ajeno: se frena antes de mover."""
    pub = escenario.cortar(previo=previo)
    ajena = tmp_path / "ajena"
    ajena.mkdir()
    if forma == "enlace":
        _enlazar(escenario.rescates, ajena)
    else:
        escenario.rescates.write_bytes(b"no es una carpeta")

    informe = escenario.recuperar()

    assert informe.veredicto is Veredicto.HOLD_RUTA_NO_CONFIABLE
    assert list(ajena.iterdir()) == []
    assert _arbol(escenario.mod) == NUEVO
    assert not previo or _arbol(pub.backup) == PREVIO
    assert pub.ruta.exists()


def test_publicar_y_confirmar_no_crea_la_carpeta_de_rescate(escenario: Escenario) -> None:
    pub = escenario.cortar(previo=True)
    pub.marcar_publicada()

    assert escenario.recuperar().veredicto is Veredicto.SIN_CAMBIOS

    assert _arbol(escenario.mod) == NUEVO
    assert not escenario.rescates.exists()


# --------------------------------------------------------------------------- lo que se le dice al usuario


def _seguir(escenario: Escenario, salida: SalidaDelPendiente) -> None:
    """Hace lo que el texto de *salida* le pide al usuario."""
    if salida is SalidaDelPendiente.REABRIR_PUBLICACION:
        escenario.recuperar()
        assert generico.listar(escenario.perfil, escenario.almacen) == [], "dijo que alcanzaba con reabrir y no"
    elif salida is SalidaDelPendiente.LIBERAR_CUARENTENA:
        assert liberar_cuarentena(escenario.almacen, evidencia="todo cerrado") is True
    elif salida is SalidaDelPendiente.DEVOLVER_EL_MOD:
        _escribir(escenario.mod, NUEVO)
    else:
        raise AssertionError(f"salida inesperada: {salida}")


# Solo BodySlide escribe su propia cuarentena. La de otro origen se prueba por separado.
@pytest.mark.parametrize(
    ("escenario", "cuarentena"),
    [
        pytest.param(perfil, cuarentena, id=f"{perfil}-{'cuarentena' if cuarentena else 'libre'}")
        for perfil in sorted(PERFILES)
        for cuarentena in (False, True)
        if not cuarentena or perfil == "bodyslide"
    ],
    indirect=["escenario"],
)
@pytest.mark.parametrize("confirmada", [False, True], ids=["sin_confirmar", "confirmada"])
@pytest.mark.parametrize(
    ("previo", "backup", "salida"),
    list(itertools.product([True, False], [True, False], ["ausente", "vacia", "con_datos"])),
)
def test_seguir_lo_que_dice_el_diagnostico_cierra_la_publicacion(
    escenario: Escenario, previo: bool, backup: bool, salida: str, confirmada: bool, cuarentena: bool
) -> None:
    """Producto completo. Y si algo se va a mover, el texto ya decía la carpeta exacta donde quedó."""
    pub = escenario.abrir()
    if previo:
        documento = dataclasses.replace(pub.documento, habia_previo=True)
        generico._escribir(escenario.perfil, escenario.almacen, pub.ruta, documento)
        pub.documento = documento
    if backup:
        _escribir(pub.backup, PREVIO)
    if salida != "ausente":
        _escribir(escenario.mod, NUEVO if salida == "con_datos" else {})
    if confirmada:
        pub.marcar_publicada()
    if cuarentena:
        poner_en_cuarentena(escenario.almacen, run_id=RUN_ID, motivo="siembra colgada")

    textos: list[str] = []
    while generico.listar(escenario.perfil, escenario.almacen):
        assert len(textos) < 4, f"el diagnóstico no converge: {textos}"
        diagnostico = escenario.diagnosticar()
        textos.append(diagnostico.que_hacer)
        _seguir(escenario, diagnostico.salida)

    destino = escenario.rescates / RUN_ID / escenario.perfil.nombre_del_mod
    if escenario.rescatados():
        assert _arbol(destino) == NUEVO
        assert str(destino).casefold() in textos[-1].casefold()
        assert "hayas cambiado a mano" in textos[-1] and "deja de estar activo" in textos[-1]
    else:
        assert "deja de estar activo" not in textos[-1]


def test_el_texto_adelanta_tambien_un_segundo_rescate(escenario: Escenario, renames: Callable[[int], None]) -> None:
    """La carpeta de la corrida ya guarda otro rescate: el texto nombra la que se va a usar de verdad."""
    escenario.cortar(previo=True)
    renames(2)
    escenario.recuperar()
    _escribir(escenario.mod, {"otra.txt": b"otra cosa"})
    texto = escenario.diagnosticar().que_hacer

    escenario.recuperar()

    destino = escenario.rescates / f"{RUN_ID}-2" / escenario.perfil.nombre_del_mod
    assert _arbol(destino) == {"otra.txt": b"otra cosa"}
    assert str(destino).casefold() in texto.casefold()


@con_y_sin_previo
def test_el_diagnostico_no_escribe(escenario: Escenario, tmp_path: pathlib.Path, previo: bool) -> None:
    escenario.cortar(previo=previo)
    antes = sorted(tmp_path.rglob("*")), _arbol(tmp_path)
    escenario.diagnosticar()
    assert (sorted(tmp_path.rglob("*")), _arbol(tmp_path)) == antes


def test_una_cuarentena_ajena_a_bodyslide_no_ofrece_su_comando(escenario: Escenario) -> None:
    """``release-quarantine`` actúa sobre el almacén de BodySlide: para el pasto no libera nada."""
    escenario.cortar(previo=True)
    _cuarentena(escenario)
    diagnostico = escenario.diagnosticar()
    if escenario.perfil is PERFIL_BODYSLIDE:
        assert diagnostico.salida is SalidaDelPendiente.LIBERAR_CUARENTENA
    else:
        assert diagnostico.salida is SalidaDelPendiente.PEDIR_AYUDA
        assert "--mode" not in diagnostico.que_hacer


def _otra_maquina(_e: Escenario) -> dict[str, Any]:
    return {"maquina": "otra"}


def _corrupta(e: Escenario) -> dict[str, Any]:
    (ruta,) = generico.listar(e.perfil, e.almacen)
    ruta.write_bytes(b"basura")
    return {}


def _carpeta_cambiada(e: Escenario) -> dict[str, Any]:
    _otra_carpeta_fisica(e)
    return {}


def _backup_ajeno(e: Escenario) -> dict[str, Any]:
    (ruta,) = generico.listar(e.perfil, e.almacen)
    documento = generico._leer(e.perfil, e.almacen, ruta)
    ajeno = dataclasses.replace(documento, backup=str(e.mo2 / "otro" / e.perfil.nombre_del_mod))
    generico._escribir(e.perfil, e.almacen, ruta, ajeno)
    return {}


@pytest.mark.parametrize("dano", [_otra_maquina, _corrupta, _carpeta_cambiada, _backup_ajeno])
def test_lo_que_ningun_paso_cierra_no_promete_un_paso(
    escenario: Escenario, dano: Callable[[Escenario], dict[str, Any]]
) -> None:
    escenario.cortar(previo=True)
    diagnostico = escenario.diagnosticar(**dano(escenario))
    assert diagnostico.salida is SalidaDelPendiente.PEDIR_AYUDA
    assert diagnostico.detalle and diagnostico.detalle in diagnostico.que_hacer


def test_una_publicacion_de_otro_mo2_dice_cual_abrir(escenario: Escenario, tmp_path: pathlib.Path) -> None:
    """El arranque con este MO2 la deja en HOLD: reabrir no alcanza, hay que abrir el otro."""
    escenario.cortar(previo=True)
    otra = tmp_path / "otro MO2" / "mods"
    otra.mkdir(parents=True)

    diagnostico = escenario.diagnosticar(mods_dir=otra)

    assert diagnostico.salida is SalidaDelPendiente.ABRIR_OTRO_MO2
    assert str(escenario.mods).casefold() in diagnostico.que_hacer.casefold()
    # Sin saber cuál está abierto (la CLI), se mira la carpeta de la propia publicación.
    assert escenario.diagnosticar(mods_dir=None).salida is SalidaDelPendiente.REABRIR_PUBLICACION


@pytest.mark.parametrize("cual", ["mod", "rescate"])
def test_un_enlace_se_nombra_y_reemplazarlo_destraba(escenario: Escenario, tmp_path: pathlib.Path, cual: str) -> None:
    escenario.cortar(previo=True)
    ajena = tmp_path / "ajena"
    enlace = escenario.rescates
    if cual == "mod":
        enlace = escenario.mod
        enlace.rename(ajena)
    else:
        ajena.mkdir()
    _enlazar(enlace, ajena)

    diagnostico = escenario.diagnosticar()
    assert diagnostico.salida is SalidaDelPendiente.QUITAR_ENLACE_DEL_MOD
    assert str(enlace).casefold() in diagnostico.que_hacer.casefold()

    enlace.rmdir() if sys.platform == "win32" else enlace.unlink()
    enlace.mkdir()
    assert escenario.diagnosticar().salida is SalidaDelPendiente.REABRIR_PUBLICACION
    assert escenario.recuperar().veredicto is Veredicto.RESTAURADO


def test_el_texto_del_rescate_llega_entero_al_usuario(escenario: Escenario) -> None:
    """El servicio sanea el mensaje: una ruta cortada o alterada no sirve para encontrar la carpeta."""
    escenario.cortar(previo=True)
    texto = escenario.diagnosticar().que_hacer
    assert sanitize_for_prompt(texto) == texto
