"""PR-J (Grass Cache): ``bodyslide_publicacion`` pasa a ser un ``publicacion_de_mod`` genérico SIN cambiar la conducta.

Caracterización golden: congela, a través de la API pública de ``bodyslide_publicacion`` (que el
refactor conserva como fachada), todo lo que un consumidor o un journal ya escrito en disco puede
observar:

- los bytes del journal v1 (formato, claves, valores, checksum y nombre de archivo);
- que un journal con el formato v1 escrito ANTES del refactor se sigue leyendo (no queda corrupto);
- las 7 filas de la matriz de recuperación, más las primeras publicaciones y los HOLD de identidad,
  con su ``InformeDeRecuperacion`` exacto y el estado del disco;
- tipos y mensajes de las excepciones de ``abrir_publicacion``;
- el nombre del logger y los mensajes de BodySlide.

Se escribió y se vio en verde sobre ``main`` (``e0ce665``) ANTES de mover código: si el refactor
cambia algo de esto, rompe acá.

Al final, las anclas del refactor: ``PERFIL_BODYSLIDE`` congelado, el único importador productivo del
módulo genérico (la fachada) y su opt-in estricto de mypy.
"""

from __future__ import annotations

import ast
import hashlib
import json
import logging
import os
import pathlib
import re
import tomllib
from typing import Any

import pytest

from sky_claw.local.frozen_runtime.root_lock import OwnerLiveness
from sky_claw.local.tools import bodyslide_publicacion as pub
from sky_claw.local.tools import publicacion_de_mod as generico
from sky_claw.local.tools.bodyslide_journal import AlmacenDeJournal, IdentidadDeProceso, Veredicto

RUN_ID = "c" * 32
MAQUINA = "maquina-golden"
DUENIO = IdentidadDeProceso(pid=4321, creado=1700000000.5)
MOD = "Sky-Claw BodySlide Output"
LOGGER = "SkyClaw.BodySlidePublicacion"
RAIZ = pathlib.Path(__file__).resolve().parents[1]


def _muerto(_pid: int, _creado: float) -> OwnerLiveness:
    return OwnerLiveness.DEAD


@pytest.fixture
def almacen(tmp_path: pathlib.Path) -> AlmacenDeJournal:
    return AlmacenDeJournal(tmp_path / "estado" / "bodyslide_journal", endurecer=lambda _p: None)


def _mods(tmp_path: pathlib.Path, *, previo: bool = True) -> pathlib.Path:
    carpeta = tmp_path / "MO2" / "mods"
    carpeta.mkdir(parents=True)
    if previo:
        (carpeta / MOD).mkdir()
        (carpeta / MOD / "meta.ini").write_bytes(b"previo\n")
    return carpeta


def _abrir(almacen: AlmacenDeJournal, mods: pathlib.Path) -> pub.PublicacionEnCurso:
    return pub.abrir_publicacion(
        almacen, mods_dir=mods, run_id=RUN_ID, maquina=MAQUINA, duenio=DUENIO, endurecer=lambda _p: None
    )


def _recuperar(almacen: AlmacenDeJournal, mods: pathlib.Path, **kwargs: object) -> pub.InformeDeRecuperacion:
    opciones: dict[str, object] = {"maquina": MAQUINA, "vivacidad": _muerto}
    opciones.update(kwargs)
    informes = pub.recuperar_publicaciones(almacen=almacen, mods_dir=mods, **opciones)  # type: ignore[arg-type]
    assert len(informes) == 1
    return informes[0]


def _canonico(datos: dict[str, object]) -> bytes:
    return json.dumps(datos, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _serializado(datos: dict[str, object]) -> bytes:
    return json.dumps(datos, sort_keys=True, indent=2, ensure_ascii=True).encode("ascii") + b"\n"


# ------------------------------------------------------------------ bytes del journal v1


def test_golden_bytes_del_journal_v1(almacen: AlmacenDeJournal, tmp_path: pathlib.Path) -> None:
    mods = _mods(tmp_path)
    tx = _abrir(almacen, mods)

    crudo = tx.ruta.read_bytes()
    datos = json.loads(crudo.decode("ascii"))
    absoluto = os.path.normcase(os.path.abspath(mods))
    estado = os.lstat(absoluto)
    instancia = hashlib.sha256(f"{absoluto}\0{estado.st_dev}\0{estado.st_ino}".encode()).hexdigest()[:32]
    backup = str(mods.parent / ".skyclaw" / "bodyslide" / "backups" / RUN_ID / MOD)
    sin_integridad: dict[str, object] = {
        "schema_version": 1,
        "run_id": RUN_ID,
        "estado": "PUBLISHING_ASIDE",
        "maquina": MAQUINA,
        "instancia": instancia,
        "mods_dir": absoluto,
        "mods_dir_volumen": estado.st_dev,
        "mods_dir_indice": estado.st_ino,
        "mod": MOD,
        "habia_previo": True,
        "backup": backup,
        "duenio_pid": 4321,
        "duenio_creado": 1700000000.5,
    }
    esperado = {**sin_integridad, "integridad": hashlib.sha256(_canonico(sin_integridad)).hexdigest()}

    assert tx.ruta == almacen.directorio / f"publicacion-{instancia}.json"
    assert datos == esperado
    assert crudo == _serializado(esperado)  # formato byte a byte: indent 2, claves ordenadas, ASCII, \n final
    assert tx.backup_dir == pathlib.Path(backup).parent
    assert tx.backup == pathlib.Path(backup)


def test_golden_bytes_tras_marcar_publicada(almacen: AlmacenDeJournal, tmp_path: pathlib.Path) -> None:
    mods = _mods(tmp_path)
    tx = _abrir(almacen, mods)
    antes = json.loads(tx.ruta.read_bytes())

    tx.marcar_publicada()

    crudo = tx.ruta.read_bytes()
    sin_integridad = {k: v for k, v in antes.items() if k != "integridad"} | {"estado": "PUBLISHED"}
    esperado = {**sin_integridad, "integridad": hashlib.sha256(_canonico(sin_integridad)).hexdigest()}
    assert crudo == _serializado(esperado)
    assert tx.documento.estado is pub.EstadoDePublicacion.PUBLICADA
    with pytest.raises(pub.TransicionNoAutorizadaError, match=r"^PUBLISHED -> PUBLISHED$"):
        tx.marcar_publicada()


def test_un_journal_v1_escrito_antes_del_refactor_se_sigue_leyendo(
    almacen: AlmacenDeJournal, tmp_path: pathlib.Path
) -> None:
    """Un journal en disco con el formato v1, sin pasar por el código: la recuperación lo parsea.

    Otra máquina ⇒ ``HOLD_IDENTIDAD`` (lo que se decide DESPUÉS de leerlo bien); si el refactor
    cambiara el schema o el nombre de archivo, el veredicto sería ``HOLD_JOURNAL_CORRUPTO`` o la
    recuperación ni lo listaría.
    """
    mods = _mods(tmp_path)
    instancia = "d" * 32
    sin_integridad: dict[str, object] = {
        "schema_version": 1,
        "run_id": RUN_ID,
        "estado": "PUBLISHING_ASIDE",
        "maquina": "otra-maquina",
        "instancia": instancia,
        "mods_dir": os.path.normcase(os.path.abspath(mods)),
        "mods_dir_volumen": 1,
        "mods_dir_indice": 2,
        "mod": MOD,
        "habia_previo": True,
        "backup": str(mods.parent / ".skyclaw" / "bodyslide" / "backups" / RUN_ID / MOD),
        "duenio_pid": 99,
        "duenio_creado": 1.0,
    }
    datos = {**sin_integridad, "integridad": hashlib.sha256(_canonico(sin_integridad)).hexdigest()}
    almacen.directorio.mkdir(parents=True)
    ruta = almacen.directorio / f"publicacion-{instancia}.json"
    ruta.write_bytes(_serializado(datos))

    assert pub.listar_publicaciones(almacen) == [ruta]
    informe = _recuperar(almacen, mods)
    assert informe == pub.InformeDeRecuperacion(Veredicto.HOLD_IDENTIDAD, ruta, "máquina distinta o desconocida")
    assert ruta.read_bytes() == _serializado(datos)  # HOLD: no se toca


def test_otros_nombres_del_almacen_no_son_publicaciones(almacen: AlmacenDeJournal) -> None:
    almacen.directorio.mkdir(parents=True)
    for nombre in (f"{'e' * 32}.json", f"publicacion-{'E' * 32}.json", f"publicacion-{'e' * 31}.json", "x.json"):
        (almacen.directorio / nombre).write_bytes(b"{}\n")
    assert pub.listar_publicaciones(almacen) == []


# ------------------------------------------------------------------ matriz de recuperación

_RESTAURADO = ("backup restaurado", (MOD,))


def _rescate_canonico(mods: pathlib.Path) -> pathlib.Path:
    """Dónde queda la salida sin confirmar, con la grafía canónica de ``mods_dir`` (como el backup, #1202)."""
    raiz = pathlib.Path(os.path.normcase(os.path.abspath(mods))).parent
    return raiz.joinpath(".skyclaw", "bodyslide", "rescate", RUN_ID, MOD)


def _apartar(tx: pub.PublicacionEnCurso, mods: pathlib.Path) -> None:
    """El move-aside del servicio: el mod de salida pasa al backup que registró el journal."""
    (mods / MOD).rename(tx.backup)


@pytest.mark.parametrize(
    ("fila", "esperado", "mod_final", "backup_final"),
    [
        # PUBLISHING_ASIDE · backup ausente · mod presente → el rename no ocurrió: se cierra.
        (
            "aside_sin_backup_con_mod",
            (Veredicto.SIN_CAMBIOS, "el move-aside no llegó a ocurrir", ()),
            b"previo\n",
            False,
        ),
        # PUBLISHING_ASIDE · backup presente · mod ausente → se restaura el backup.
        ("aside_con_backup_sin_mod", (Veredicto.RESTAURADO, *_RESTAURADO), b"previo\n", False),
        # PUBLISHING_ASIDE · backup presente · mod vacío → se descarta el vacío y se restaura.
        ("aside_con_backup_mod_vacio", (Veredicto.RESTAURADO, *_RESTAURADO), b"previo\n", False),
        # PUBLISHING_ASIDE · backup presente · mod con datos → la salida va a ``rescate/`` y se restaura el backup.
        (
            "aside_con_backup_mod_con_datos",
            (Veredicto.RESTAURADO, "backup restaurado; la salida sin confirmar quedó en '{rescate}'", (MOD,)),
            b"previo\n",
            False,
        ),
        # PUBLISHING_ASIDE · ambos ausentes con previo → HOLD (backup perdido).
        (
            "aside_sin_backup_sin_mod",
            (Veredicto.RESTORE_FAILED, "ni el backup ni el mod de salida están: no hay qué restaurar", ()),
            None,
            False,
        ),
        # PUBLISHED · backup presente · mod presente → vale la salida nueva: se descarta el backup.
        ("publicada_con_backup", (Veredicto.SIN_CAMBIOS, "publicación confirmada", ()), b"nuevo\n", False),
        # PUBLISHED · backup ausente · mod presente → se cierra el journal.
        ("publicada_sin_backup", (Veredicto.SIN_CAMBIOS, "publicación confirmada", ()), b"nuevo\n", False),
    ],
)
def test_golden_matriz_de_recuperacion(
    almacen: AlmacenDeJournal,
    tmp_path: pathlib.Path,
    fila: str,
    esperado: tuple[Veredicto, str, tuple[str, ...]],
    mod_final: bytes | None,
    backup_final: bool,
) -> None:
    mods = _mods(tmp_path)
    tx = _abrir(almacen, mods)
    mod = mods / MOD
    if fila != "aside_sin_backup_con_mod":
        _apartar(tx, mods)
    if fila == "aside_con_backup_mod_vacio":
        mod.mkdir()
    if fila in {"aside_con_backup_mod_con_datos", "publicada_con_backup", "publicada_sin_backup"}:
        mod.mkdir()
        (mod / "meta.ini").write_bytes(b"nuevo\n")
    if fila == "aside_sin_backup_sin_mod":
        (tx.backup / "meta.ini").unlink()
        tx.backup.rmdir()
    if fila.startswith("publicada"):
        tx.marcar_publicada()
    if fila == "publicada_sin_backup":
        (tx.backup / "meta.ini").unlink()
        tx.backup.rmdir()

    informe = _recuperar(almacen, mods)

    veredicto, detalle, restaurados = esperado
    detalle = detalle.format(rescate=_rescate_canonico(mods))
    assert (informe.veredicto, informe.detalle, informe.restaurados) == (veredicto, detalle, restaurados)
    assert informe.journal == tx.ruta
    if mod_final is None:
        assert not mod.exists()
    else:
        assert (mod / "meta.ini").read_bytes() == mod_final
    assert tx.backup.exists() is backup_final
    cerrado = esperado[0] in {Veredicto.SIN_CAMBIOS, Veredicto.RESTAURADO}
    assert tx.ruta.exists() is not cerrado
    assert tx.backup_dir.exists() is not cerrado  # se retira la carpeta del backup ya vacía


@pytest.mark.parametrize(
    ("fila", "esperado", "mod_final"),
    [
        ("primera_sin_salida", (Veredicto.SIN_CAMBIOS, "primera publicación interrumpida sin salida"), None),
        ("primera_con_vacio", (Veredicto.SIN_CAMBIOS, "primera publicación interrumpida sin salida"), None),
        (
            "primera_con_datos",
            (Veredicto.RESTAURADO, "primera publicación sin confirmar: la salida quedó en '{rescate}'"),
            None,
        ),
    ],
)
def test_golden_primera_publicacion(
    almacen: AlmacenDeJournal,
    tmp_path: pathlib.Path,
    fila: str,
    esperado: tuple[Veredicto, str],
    mod_final: bytes | None,
) -> None:
    mods = _mods(tmp_path, previo=False)
    tx = _abrir(almacen, mods)
    assert json.loads(tx.ruta.read_bytes())["habia_previo"] is False
    mod = mods / MOD
    if fila != "primera_sin_salida":
        mod.mkdir()
    if fila == "primera_con_datos":
        (mod / "meta.ini").write_bytes(b"parcial\n")

    informe = _recuperar(almacen, mods)

    veredicto, detalle = esperado
    detalle = detalle.format(rescate=_rescate_canonico(mods))
    assert (informe.veredicto, informe.detalle, informe.restaurados) == (veredicto, detalle, ())
    if mod_final is None:
        assert not mod.exists()
    else:
        assert (mod / "meta.ini").read_bytes() == mod_final


@pytest.mark.parametrize(
    ("caso", "esperado"),
    [
        ("otra_maquina", (Veredicto.HOLD_IDENTIDAD, "máquina distinta o desconocida")),
        ("sin_maquina", (Veredicto.HOLD_IDENTIDAD, "máquina distinta o desconocida")),
        ("duenio_vivo", (Veredicto.HOLD_MUTACION_EN_VUELO, "el dueño (pid 4321) sigue vivo")),
        ("duenio_incierto", (Veredicto.HOLD_TERMINALITY_UNKNOWN, "no se pudo determinar si el dueño terminó")),
        ("cuarentena", (Veredicto.HOLD_CUARENTENA, "el recurso bodyslide-meshes está en cuarentena")),
    ],
)
def test_golden_holds_previos_a_tocar_el_disco(
    almacen: AlmacenDeJournal, tmp_path: pathlib.Path, caso: str, esperado: tuple[Veredicto, str]
) -> None:
    mods = _mods(tmp_path)
    tx = _abrir(almacen, mods)
    _apartar(tx, mods)
    kwargs: dict[str, object] = {}
    if caso == "otra_maquina":
        kwargs["maquina"] = "otra"
    if caso == "sin_maquina":
        kwargs["maquina"] = None
    if caso == "duenio_vivo":
        kwargs["vivacidad"] = lambda _p, _c: OwnerLiveness.ALIVE
    if caso == "duenio_incierto":
        kwargs["vivacidad"] = lambda _p, _c: OwnerLiveness.INDETERMINATE
    if caso == "cuarentena":
        almacen.marcador_de_cuarentena.write_bytes(b"{}\n")

    informe = _recuperar(almacen, mods, **kwargs)

    assert (informe.veredicto, informe.detalle, informe.restaurados) == (*esperado, ())
    assert tx.ruta.exists() and tx.backup.is_dir() and not (mods / MOD).exists()


def test_golden_journal_corrupto(almacen: AlmacenDeJournal, tmp_path: pathlib.Path) -> None:
    mods = _mods(tmp_path)
    tx = _abrir(almacen, mods)
    tx.ruta.write_bytes(b"no es json\n")

    informe = _recuperar(almacen, mods)

    assert informe.veredicto is Veredicto.HOLD_JOURNAL_CORRUPTO
    assert informe.detalle.startswith(f"journal de publicación '{tx.ruta.name}' corrupto: no es JSON legible (")


# ------------------------------------------------------------------ excepciones de abrir_publicacion


def test_golden_excepciones_de_abrir(almacen: AlmacenDeJournal, tmp_path: pathlib.Path) -> None:
    mods = _mods(tmp_path)

    def abrir(**cambios: object) -> pub.PublicacionEnCurso:
        argumentos: dict[str, object] = {
            "mods_dir": mods,
            "run_id": RUN_ID,
            "maquina": MAQUINA,
            "duenio": DUENIO,
            "endurecer": lambda _p: None,
        }
        argumentos.update(cambios)
        return pub.abrir_publicacion(almacen, **argumentos)  # type: ignore[arg-type]

    with pytest.raises(
        pub.PrecondicionDelJournalError,
        match=r"^el run_id de la publicación tiene que ser hexadecimal de 32 caracteres$",
    ):
        abrir(run_id="A" * 32)
    with pytest.raises(
        pub.PrecondicionDelJournalError, match=r"^sin identidad de máquina no se journalea la publicación$"
    ):
        abrir(maquina="")
    with pytest.raises(pub.PrecondicionDelJournalError, match=r"^mods_dir no puede contener '\.\.'"):
        abrir(mods_dir=mods / ".." / "mods")

    (mods / MOD / "meta.ini").unlink()
    (mods / MOD).rmdir()
    (mods / MOD).write_bytes(b"no soy carpeta\n")
    with pytest.raises(pub.PrecondicionDelJournalError, match=r"^el mod de salida '.*' no es una carpeta$"):
        abrir()
    (mods / MOD).unlink()

    tx = abrir()
    with pytest.raises(
        pub.JournalOcupadoError, match=r"^hay una publicación de BodySlide sin recuperar: '.*publicacion-"
    ):
        abrir(run_id="f" * 32)
    tx.cerrar()

    tx.backup_dir.mkdir()
    with pytest.raises(pub.PrecondicionDelJournalError, match=r"^la carpeta de backup de la corrida ya existe: '"):
        abrir()


# ------------------------------------------------------------------ logger y mensajes


def test_golden_logger_y_mensajes(
    almacen: AlmacenDeJournal, tmp_path: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    mods = _mods(tmp_path)
    tx = _abrir(almacen, mods)
    _apartar(tx, mods)
    caplog.set_level(logging.DEBUG, logger=LOGGER)

    _recuperar(almacen, mods, maquina="otra")
    _recuperar(almacen, mods)
    tx2 = _abrir(almacen, mods)
    _apartar(tx2, mods)
    (mods / MOD).mkdir()
    (mods / MOD / "meta.ini").write_bytes(b"nuevo\n")
    tx2.marcar_publicada()
    _recuperar(almacen, mods)

    propios = [(r.name, r.levelno, r.getMessage()) for r in caplog.records if r.name == LOGGER]
    # La recuperación deriva el backup de la ruta CANÓNICA de mods_dir (``normcase``, como el journal), no de
    # la grafía con que se abrió: en Windows sale en minúsculas (CI de #1202, Shard 3/6). Así era en ``e0ce665``.
    backup_canonico = pathlib.Path(os.path.normcase(os.path.abspath(mods))).parent.joinpath(
        ".skyclaw", "bodyslide", "backups", RUN_ID, MOD
    )
    assert propios == [
        (
            LOGGER,
            logging.WARNING,
            f"BodySlide: publicación '{tx.ruta.name}' en {Veredicto.HOLD_IDENTIDAD.value}: "
            "máquina distinta o desconocida",
        ),
        (LOGGER, logging.INFO, f"BodySlide: mod de salida restaurado desde '{backup_canonico}'."),
        (LOGGER, logging.INFO, f"BodySlide: publicación '{tx2.ruta.name}' confirmada; backup redundante descartado."),
    ]
    assert all(re.fullmatch(r"publicacion-[0-9a-f]{32}\.json", t.ruta.name) for t in (tx, tx2))


# ------------------------------------------------------------------ anclas del refactor (PR-J)


def test_perfil_bodyslide_congelado(tmp_path: pathlib.Path) -> None:
    """Todo lo específico de BodySlide vive en su perfil: cambiar un campo cambia journals y mensajes."""
    perfil = pub.PERFIL_BODYSLIDE
    assert isinstance(perfil, generico.PerfilDePublicacion)
    assert (perfil.nombre_del_mod, perfil.prefijo_de_journal, perfil.etiqueta, perfil.recurso, perfil.logger.name) == (
        MOD,
        "publicacion-",
        "BodySlide",
        "bodyslide-meshes",
        LOGGER,
    )
    assert perfil.logger is pub.logger
    mods = tmp_path / "MO2" / "mods"
    assert perfil.raiz_de_backups(mods) == tmp_path / "MO2" / ".skyclaw" / "bodyslide" / "backups"
    # La cadena que se crea al abrir y se verifica sin enlaces al recuperar: las tres carpetas de siempre.
    assert generico._cadena_de_backups(perfil, mods) == (
        tmp_path / "MO2" / ".skyclaw",
        tmp_path / "MO2" / ".skyclaw" / "bodyslide",
        tmp_path / "MO2" / ".skyclaw" / "bodyslide" / "backups",
    )
    with pytest.raises(AttributeError):
        perfil.etiqueta = "otra"  # type: ignore[misc]


def test_la_fachada_conserva_su_api_publica() -> None:
    assert sorted(pub.__all__) == sorted(
        [
            "CLAVES_DE_PUBLICACION",
            "NOMBRE_DEL_MOD_DE_SALIDA",
            "TRANSICIONES",
            "EstadoDePublicacion",
            "InformeDeRecuperacion",
            "JournalOcupadoError",
            "PrecondicionDelJournalError",
            "PublicacionEnCurso",
            "TransicionNoAutorizadaError",
            "abrir_publicacion",
            "diagnosticar_publicacion",
            "leer_publicacion",
            "listar_publicaciones",
            "recuperar_publicacion",
            "recuperar_publicaciones",
        ]
    )
    # Misma clase, no una copia: los parches de los tests del servicio sobre la fachada siguen valiendo.
    assert pub.PublicacionEnCurso is generico.PublicacionEnCurso
    assert pub.EstadoDePublicacion is generico.EstadoDePublicacion


GENERICO = "sky_claw.local.tools.publicacion_de_mod"
STAGING = "sky_claw.local.tools.bodyslide_staging"


def _paquete_de(relativa: str) -> list[str]:
    """Paquete Python de un archivo del repo (``sky_claw/local/tools/x.py`` → ``sky_claw.local.tools``)."""
    partes = pathlib.PurePosixPath(relativa).with_suffix("").parts
    return list(partes[:-1])


def _modulos_importados(fuente: str, relativa: str) -> set[str]:
    """Todo lo que un archivo importa, en nombre absoluto: ``import``, ``from … import`` y relativos resueltos.

    Para ``from X import n`` se cuentan ``X`` y ``X.n`` (``n`` puede ser un submódulo o un atributo: contarlo de
    más es fallar cerrado).
    """
    importados: set[str] = set()
    for nodo in ast.walk(ast.parse(fuente)):
        if isinstance(nodo, ast.Import):
            importados.update(alias.name for alias in nodo.names)
        elif isinstance(nodo, ast.ImportFrom):
            if nodo.level:
                paquete = _paquete_de(relativa)
                base = paquete[: len(paquete) - (nodo.level - 1)] if nodo.level > 1 else paquete
                origen = ".".join([*base, *([nodo.module] if nodo.module else [])])
            else:
                origen = nodo.module or ""
            importados.add(origen)
            importados.update(f"{origen}.{alias.name}" for alias in nodo.names)
    return importados


def _importa(fuente: str, relativa: str, objetivo: str) -> bool:
    return any(m == objetivo or m.startswith(objetivo + ".") for m in _modulos_importados(fuente, relativa))


@pytest.mark.parametrize(
    ("fuente", "esperado"),
    [
        ("from . import publicacion_de_mod", True),
        ("from . import publicacion_de_mod as pub", True),
        ("from .publicacion_de_mod import abrir", True),
        ("from ..tools import publicacion_de_mod", True),
        ("from ..tools.publicacion_de_mod import recuperar", True),
        ("import sky_claw.local.tools.publicacion_de_mod as g", True),
        ("from sky_claw.local.tools import publicacion_de_mod", True),
        ("from sky_claw.local.tools.publicacion_de_mod import listar", True),
        ("from . import publicacion_de_mod_otro", False),
        ("from .. import publicacion_de_mod", False),  # sería ``sky_claw.local.publicacion_de_mod``
        ("import publicacion_de_mod", False),
    ],
)
def test_el_detector_de_imports_resuelve_todas_las_formas(fuente: str, esperado: bool) -> None:
    """El detector de las anclas no puede pasar por no ver (review CodeRabbit #1202): relativos y ``import`` directo."""
    assert _importa(fuente, "sky_claw/local/tools/vecino.py", GENERICO) is esperado


def test_los_importadores_del_modulo_generico_estan_congelados() -> None:
    """Hoy solo la fachada de BodySlide lo usa. Un consumidor nuevo (PR-K) rompe el ancla hasta decidir su receta.

    Por ruta relativa al repo, no por nombre de archivo: otro ``bodyslide_publicacion.py`` no se confunde con la fachada.
    """
    usuarios = set()
    for ruta in sorted((RAIZ / "sky_claw").rglob("*.py")):
        relativa = ruta.relative_to(RAIZ).as_posix()
        if relativa != "sky_claw/local/tools/publicacion_de_mod.py" and _importa(
            ruta.read_text(encoding="utf-8"), relativa, GENERICO
        ):
            usuarios.add(relativa)
    assert usuarios == {
        "sky_claw/local/tools/bodyslide_publicacion.py",
        # PR-K: la publicación P4 del caché de pasto, un perfil de publicación por perfil de MO2.
        "sky_claw/local/tools/grass_publicacion.py",
    }


def test_el_modulo_generico_no_conoce_el_staging_de_bodyslide() -> None:
    """La raíz de backups llega en el perfil: el módulo genérico no importa nada de ``bodyslide_staging``."""
    relativa = "sky_claw/local/tools/publicacion_de_mod.py"
    fuente = (RAIZ / relativa).read_text(encoding="utf-8")
    assert not _importa(fuente, relativa, STAGING)
    # Las formas que el ancla tiene que ver si aparecieran:
    for prohibida in (
        "import sky_claw.local.tools.bodyslide_staging as staging",
        "from . import bodyslide_staging",
        "from .bodyslide_staging import raiz_de_staging",
    ):
        assert _importa(prohibida, relativa, STAGING), prohibida


def _perfil(nombre: str = "Grass Cache Output", raiz: Any = None) -> generico.PerfilDePublicacion:
    return generico.PerfilDePublicacion(
        nombre_del_mod=nombre,
        raiz_de_backups=raiz if raiz is not None else (lambda m: m.parent / ".skyclaw" / "grass" / "backups"),
        prefijo_de_journal="grass-",
        etiqueta="Grass",
        recurso="grass-cache",
        logger=logging.getLogger("SkyClaw.PruebaDePerfil"),
    )


@pytest.mark.parametrize("nombre", ["", ".", "..", "a/b", "a\\b", "../x", "x/..", "C:", "C:x", "/abs"])
def test_el_perfil_rechaza_un_nombre_de_mod_que_no_es_un_componente(nombre: str) -> None:
    """Review CodeRabbit #1202: ``..`` haría del padre de ``mods/`` el «mod de salida»."""
    with pytest.raises(ValueError, match="nombre de mod inválido"):
        _perfil(nombre)


@pytest.mark.parametrize("nombre", [MOD, "Grass Cache Output", "mod.con.puntos", "...x"])
def test_el_perfil_acepta_un_nombre_de_mod_valido(nombre: str) -> None:
    assert _perfil(nombre).nombre_del_mod == nombre


@pytest.mark.parametrize(
    "raiz",
    [
        pytest.param(lambda m: m.parent / "state" / ".." / m.name / "backups", id="punto_punto_hacia_mods"),
        pytest.param(lambda m: m.parent / "state" / ".." / "otra", id="punto_punto_fuera_de_mods"),
        pytest.param(lambda m: m / "backups", id="dentro_de_mods"),
        pytest.param(lambda m: m, id="mods_mismo"),
        pytest.param(lambda m: m.parent, id="el_padre"),
        pytest.param(lambda m: m.parent.parent / "afuera", id="fuera_del_padre"),
    ],
)
def test_el_perfil_rechaza_una_raiz_de_backups_fuera_de_su_lugar(tmp_path: pathlib.Path, raiz: Any) -> None:
    """Review CodeRabbit #1202: la raíz de backups queda debajo del padre de ``mods/`` y fuera de ``mods/``, sin ``..``.

    Se rechaza al abrir sin crear nada, y la recuperación de un journal con esa raíz queda en HOLD.
    """
    mods = _mods(tmp_path)
    (tmp_path / "MO2" / "state").mkdir()
    perfil = _perfil(MOD, raiz)
    almacen = AlmacenDeJournal(tmp_path / "estado" / "grass_journal", endurecer=lambda _p: None)
    antes = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))

    with pytest.raises(pub.PrecondicionDelJournalError):
        generico._cadena_de_backups(perfil, mods)
    with pytest.raises(pub.PrecondicionDelJournalError):
        generico.abrir(perfil, almacen, mods_dir=mods, run_id=RUN_ID, maquina=MAQUINA, endurecer=lambda _p: None)

    assert sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*")) == antes


def test_la_recuperacion_con_una_raiz_de_backups_invalida_queda_en_hold(
    almacen: AlmacenDeJournal, tmp_path: pathlib.Path
) -> None:
    """La misma validación protege la recuperación: un journal escrito con una raíz válida no se recupera con otra."""
    mods = _mods(tmp_path)
    tx = _abrir(almacen, mods)
    _apartar(tx, mods)
    rara = generico.PerfilDePublicacion(
        nombre_del_mod=MOD,
        raiz_de_backups=lambda m: m.parent / "x" / ".." / ".skyclaw" / "bodyslide" / "backups",
        prefijo_de_journal=pub.PERFIL_BODYSLIDE.prefijo_de_journal,
        etiqueta="BodySlide",
        recurso="bodyslide-meshes",
        logger=pub.logger,
    )

    informe = generico.recuperar(rara, tx.ruta, almacen=almacen, mods_dir=mods, maquina=MAQUINA, vivacidad=_muerto)

    assert informe.veredicto is Veredicto.HOLD_RUTA_NO_CONFIABLE
    assert tx.ruta.exists() and tx.backup.is_dir() and not (mods / MOD).exists()


@pytest.mark.parametrize(
    "modulo", ["sky_claw.local.tools.publicacion_de_mod", "sky_claw.local.tools.bodyslide_publicacion"]
)
def test_el_refactor_conserva_el_opt_in_estricto_de_mypy(modulo: str) -> None:
    """``sky_claw.local.tools.*`` estuvo en ``ignore_errors = true``: sin su línea, el módulo salía sin type-check."""
    datos = tomllib.loads((RAIZ / "pyproject.toml").read_text(encoding="utf-8"))
    veredictos = []
    for override in datos["tool"]["mypy"]["overrides"]:
        modulos = override.get("module", [])
        lista = [modulos] if isinstance(modulos, str) else list(modulos)
        if modulo in lista:
            veredictos.append(override.get("ignore_errors"))
    assert veredictos, f"{modulo} no tiene opt-in en pyproject.toml: mypy sería ciego"
    assert all(v is False for v in veredictos), f"{modulo} no puede caer en ignore_errors: {veredictos}"
