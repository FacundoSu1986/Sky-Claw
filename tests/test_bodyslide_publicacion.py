"""Journal de publicación de BodySlide (brief §13.2 C2, §13.7 2d-2): el backup del mod de salida.

Propiedad: *el backup del mod de salida sólo se mueve, se restaura o se descarta cuando el journal
prueba dónde está y que nadie más lo está tocando*. El journal registra la ruta del backup ANTES
del rename (``PUBLISHING_ASIDE``); la recuperación lo encuentra por el journal, nunca escaneando
``mods/``, y todo lo que no puede probar es HOLD y se preserva.
"""

from __future__ import annotations

import ast
import json
import ntpath
import os
import pathlib
import subprocess
import sys
import textwrap
from typing import Any

import pytest

from sky_claw.app.db.locks import DistributedLockManager
from sky_claw.local.frozen_runtime.root_lock import OwnerLiveness
from sky_claw.local.tools import bodyslide_publicacion as pub
from sky_claw.local.tools import publicacion_de_mod as generico
from sky_claw.local.tools._dir_rollback import DirectoryRollback
from sky_claw.local.tools.bodyslide_journal import AlmacenDeJournal, IdentidadDeProceso, Veredicto
from sky_claw.local.tools.output_targets import BODYSLIDE_MESHES_RESOURCE_ID
from sky_claw.local.tools.rollback_reconciler import (
    PRODUCTORES_CABLEADOS,
    construir_productores_de_move_aside,
    reconcile_bodyslide_publicaciones,
)

RAIZ = pathlib.Path(__file__).resolve().parents[1]
RUN_ID = "a" * 32
MAQUINA = "maquina-de-prueba"


def _muerto(_pid: int, _creado: float) -> OwnerLiveness:
    return OwnerLiveness.DEAD


@pytest.fixture
def almacen(tmp_path: pathlib.Path) -> AlmacenDeJournal:
    return AlmacenDeJournal(tmp_path / "estado" / "bodyslide_journal", endurecer=lambda _p: None)


@pytest.fixture
def mods(tmp_path: pathlib.Path) -> pathlib.Path:
    carpeta = tmp_path / "MO2" / "mods"
    (carpeta / pub.NOMBRE_DEL_MOD_DE_SALIDA).mkdir(parents=True)
    (carpeta / pub.NOMBRE_DEL_MOD_DE_SALIDA / "meta.ini").write_text("previo", encoding="utf-8")
    return carpeta


def _abrir(almacen: AlmacenDeJournal, mods: pathlib.Path, run_id: str = RUN_ID) -> pub.PublicacionEnCurso:
    return pub.abrir_publicacion(almacen, mods_dir=mods, run_id=run_id, maquina=MAQUINA, endurecer=lambda _p: None)


def _recuperar(
    almacen: AlmacenDeJournal, mods: pathlib.Path, **kwargs: object
) -> tuple[pub.InformeDeRecuperacion, ...]:
    opciones: dict[str, object] = {"maquina": MAQUINA, "vivacidad": _muerto}
    opciones.update(kwargs)
    return pub.recuperar_publicaciones(almacen=almacen, mods_dir=mods, **opciones)  # type: ignore[arg-type]


def _target(mods: pathlib.Path) -> pathlib.Path:
    return mods / pub.NOMBRE_DEL_MOD_DE_SALIDA


def _sin_rollback_en_mods(mods: pathlib.Path) -> None:
    assert [p.name for p in mods.iterdir() if ".rollback-" in p.name] == []


# ------------------------------------------------------------------ contrato congelado


def test_estados_transiciones_y_schema_congelados() -> None:
    assert {e.value for e in pub.EstadoDePublicacion} == {"PUBLISHING_ASIDE", "PUBLISHED"}
    assert dict(pub.TRANSICIONES) == {
        pub.EstadoDePublicacion.APARTANDO: frozenset({pub.EstadoDePublicacion.PUBLICADA}),
        pub.EstadoDePublicacion.PUBLICADA: frozenset(),
    }
    assert (
        frozenset(
            {
                "schema_version",
                "run_id",
                "estado",
                "maquina",
                "instancia",
                "mods_dir",
                "mods_dir_volumen",
                "mods_dir_indice",
                "mod",
                "habia_previo",
                "backup",
                "duenio_pid",
                "duenio_creado",
                "integridad",
            }
        )
        == pub.CLAVES_DE_PUBLICACION
    )
    assert pub.NOMBRE_DEL_MOD_DE_SALIDA == "Sky-Claw BodySlide Output"


# ------------------------------------------------------------------ escritura


def test_el_journal_registra_el_backup_antes_de_mover_nada(almacen: AlmacenDeJournal, mods: pathlib.Path) -> None:
    tx = _abrir(almacen, mods)

    datos = json.loads(tx.ruta.read_text(encoding="utf-8"))
    assert datos["estado"] == "PUBLISHING_ASIDE"
    assert datos["habia_previo"] is True
    assert tx.backup_dir == mods.parent / ".skyclaw" / "bodyslide" / "backups" / RUN_ID
    assert pathlib.Path(datos["backup"]) == tx.backup == tx.backup_dir / pub.NOMBRE_DEL_MOD_DE_SALIDA
    assert tx.backup_dir.is_dir() and list(tx.backup_dir.iterdir()) == []
    assert (_target(mods) / "meta.ini").read_text(encoding="utf-8") == "previo"
    assert tx.ruta.parent == almacen.directorio
    assert almacen.listar() == []  # el almacén de la config no lo confunde con uno suyo


def test_una_segunda_publicacion_sin_recuperar_la_primera_falla_cerrado(
    almacen: AlmacenDeJournal, mods: pathlib.Path
) -> None:
    _abrir(almacen, mods)

    with pytest.raises(pub.JournalOcupadoError):
        _abrir(almacen, mods, run_id="b" * 32)

    assert not (mods.parent / ".skyclaw" / "bodyslide" / "backups" / ("b" * 32)).exists()


@pytest.mark.parametrize("run_id", ["corto", "A" * 32, "../" + "a" * 29])
def test_run_id_invalido_no_escribe_nada(almacen: AlmacenDeJournal, mods: pathlib.Path, run_id: str) -> None:
    with pytest.raises(pub.PrecondicionDelJournalError):
        _abrir(almacen, mods, run_id=run_id)

    assert not almacen.directorio.exists() or list(almacen.directorio.iterdir()) == []


def test_otro_volumen_falla_antes_de_journalear(
    almacen: AlmacenDeJournal, mods: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # PR-J: la mecánica vive en ``publicacion_de_mod``; parchear la fachada no tocaría nada.
    real = generico._dispositivo
    monkeypatch.setattr(generico, "_dispositivo", lambda ruta: real(ruta) + (1 if ruta.name == "backups" else 0))

    with pytest.raises(pub.PrecondicionDelJournalError, match="volumen"):
        _abrir(almacen, mods)

    assert pub.listar_publicaciones(almacen) == []


async def test_publicacion_exitosa_con_directory_rollback(almacen: AlmacenDeJournal, mods: pathlib.Path) -> None:
    tx = _abrir(almacen, mods)

    async with DirectoryRollback(_target(mods), backup_dir=tx.backup_dir) as rollback:
        assert rollback.backup == tx.backup
        _sin_rollback_en_mods(mods)
        _target(mods).mkdir()
        (_target(mods) / "meta.ini").write_text("nuevo", encoding="utf-8")
        tx.marcar_publicada()
    tx.cerrar()

    assert (_target(mods) / "meta.ini").read_text(encoding="utf-8") == "nuevo"
    assert pub.listar_publicaciones(almacen) == []
    assert not tx.backup_dir.exists()
    _sin_rollback_en_mods(mods)


def test_marcar_publicada_dos_veces_no_esta_autorizado(almacen: AlmacenDeJournal, mods: pathlib.Path) -> None:
    tx = _abrir(almacen, mods)
    tx.marcar_publicada()

    with pytest.raises(pub.TransicionNoAutorizadaError):
        tx.marcar_publicada()


# ------------------------------------------------------------------ recuperación: matriz enumerada


def _montar(caso: str, tx: pub.PublicacionEnCurso, mods: pathlib.Path) -> None:
    target = _target(mods)
    if caso in {"apartado_sin_salida", "apartado_salida_vacia", "apartado_salida_nueva", "publicada_con_backup"}:
        target.rename(tx.backup)
    if caso == "apartado_salida_vacia":
        target.mkdir()
    if caso in {"apartado_salida_nueva", "publicada_con_backup", "publicada_sin_backup"}:
        target.mkdir(exist_ok=True)
        (target / "meta.ini").write_text("nuevo", encoding="utf-8")
    if caso == "apartado_ambos_ausentes":
        target.rename(tx.backup)
        import shutil

        shutil.rmtree(tx.backup)
    if caso in {"publicada_con_backup", "publicada_sin_backup"}:
        tx.marcar_publicada()


#: (caso, veredicto, contenido final del target o None si ausente, backup presente, journal presente)
MATRIZ = {
    "apartado_sin_mover": (Veredicto.SIN_CAMBIOS, "previo", False, False),
    "apartado_sin_salida": (Veredicto.RESTAURADO, "previo", False, False),
    "apartado_salida_vacia": (Veredicto.RESTAURADO, "previo", False, False),
    # La salida sin confirmar no se pierde: va a ``rescate/`` (``tests/test_publicacion_rescate.py``).
    "apartado_salida_nueva": (Veredicto.RESTAURADO, "previo", False, False),
    "apartado_ambos_ausentes": (Veredicto.RESTORE_FAILED, None, False, True),
    "publicada_con_backup": (Veredicto.SIN_CAMBIOS, "nuevo", False, False),
    "publicada_sin_backup": (Veredicto.SIN_CAMBIOS, "nuevo", False, False),
}


@pytest.mark.parametrize("caso", sorted(MATRIZ))
def test_matriz_de_recuperacion(almacen: AlmacenDeJournal, mods: pathlib.Path, caso: str) -> None:
    tx = _abrir(almacen, mods)
    _montar(caso, tx, mods)
    veredicto, contenido, backup_presente, journal_presente = MATRIZ[caso]

    (informe,) = _recuperar(almacen, mods)

    assert informe.veredicto is veredicto, informe.detalle
    if contenido is None:
        assert not _target(mods).exists()
    else:
        assert (_target(mods) / "meta.ini").read_text(encoding="utf-8") == contenido
    assert tx.backup.exists() is backup_presente
    assert tx.ruta.exists() is journal_presente
    if not journal_presente:
        assert not tx.backup_dir.exists()
    _sin_rollback_en_mods(mods)


def test_primera_publicacion_interrumpida_sin_previo(almacen: AlmacenDeJournal, mods: pathlib.Path) -> None:
    """Sin mod previo no hay backup: el journal lo dice (``habia_previo``) y no se confunde con uno perdido."""
    import shutil

    shutil.rmtree(_target(mods))
    tx = _abrir(almacen, mods)

    (informe,) = _recuperar(almacen, mods)

    assert informe.veredicto is Veredicto.SIN_CAMBIOS
    assert not tx.ruta.exists()


def test_primera_publicacion_con_salida_parcial_se_rescata(almacen: AlmacenDeJournal, mods: pathlib.Path) -> None:
    import shutil

    shutil.rmtree(_target(mods))
    tx = _abrir(almacen, mods)
    _target(mods).mkdir()
    (_target(mods) / "parcial.nif").write_bytes(b"x")

    (informe,) = _recuperar(almacen, mods)

    assert informe.veredicto is Veredicto.RESTAURADO
    assert not _target(mods).exists()
    rescate = tx.backup_dir.parent.parent / "rescate" / RUN_ID / pub.NOMBRE_DEL_MOD_DE_SALIDA
    assert (rescate / "parcial.nif").read_bytes() == b"x"
    assert not tx.ruta.exists()


# ------------------------------------------------------------------ recuperación: HOLD enumerados


def _forzar_hold(
    caso: str, tx: pub.PublicacionEnCurso, almacen: AlmacenDeJournal, mods: pathlib.Path
) -> dict[str, object]:
    _target(mods).rename(tx.backup)
    if caso == "corrupto":
        tx.ruta.write_text("{", encoding="utf-8")
    elif caso == "campo_de_mas":
        datos = json.loads(tx.ruta.read_text(encoding="utf-8"))
        datos["extra"] = 1
        tx.ruta.write_text(json.dumps(datos), encoding="utf-8")
    elif caso == "backup_ajeno":
        datos = json.loads(tx.ruta.read_text(encoding="utf-8"))
        datos["backup"] = str(mods / "Otro Mod")
        sin = {k: v for k, v in datos.items() if k != "integridad"}
        datos["integridad"] = generico._integridad(sin)
        tx.ruta.write_text(json.dumps(datos), encoding="utf-8")
    elif caso in ("duenio_creado_infinito", "duenio_creado_enorme"):
        # Review CodeRabbit #1060: ``Infinity`` es JSON válido para Python y no es NaN, y ``10**400`` cabe
        # en pocos bytes pero no en un float (``OverflowError`` escapaba de la recuperación).
        datos = json.loads(tx.ruta.read_text(encoding="utf-8"))
        datos["duenio_creado"] = float("inf") if caso == "duenio_creado_infinito" else 10**400
        sin = {k: v for k, v in datos.items() if k != "integridad"}
        datos["integridad"] = generico._integridad(sin)
        tx.ruta.write_text(json.dumps(datos), encoding="utf-8")
    elif caso == "backup_enlazado":
        real = tx.backup_dir.parent / "real"
        tx.backup.rename(real)
        tx.backup.symlink_to(real, target_is_directory=True)
    elif caso == "cuarentena":
        almacen.marcador_de_cuarentena.write_text("{}", encoding="utf-8")
    elif caso == "otra_carpeta_fisica":
        import shutil

        # Misma ruta, otra carpeta física: la copia nace mientras la original existe (otro índice).
        copia = mods.parent / "copia"
        shutil.copytree(mods, copia, symlinks=True)
        shutil.rmtree(mods)
        copia.rename(mods)
    opciones: dict[str, object] = {}
    if caso == "otra_maquina":
        opciones["maquina"] = "otra"
    elif caso == "maquina_desconocida":
        opciones["maquina"] = None
    elif caso == "duenio_vivo":
        opciones["vivacidad"] = lambda _p, _c: OwnerLiveness.ALIVE
    elif caso == "duenio_indeterminado":
        opciones["vivacidad"] = lambda _p, _c: OwnerLiveness.INDETERMINATE
    return opciones


HOLDS = {
    "corrupto": Veredicto.HOLD_JOURNAL_CORRUPTO,
    "campo_de_mas": Veredicto.HOLD_JOURNAL_CORRUPTO,
    "duenio_creado_infinito": Veredicto.HOLD_JOURNAL_CORRUPTO,
    "duenio_creado_enorme": Veredicto.HOLD_JOURNAL_CORRUPTO,
    "backup_ajeno": Veredicto.HOLD_RUTA_NO_CONFIABLE,
    "backup_enlazado": Veredicto.HOLD_RUTA_NO_CONFIABLE,
    "cuarentena": Veredicto.HOLD_CUARENTENA,
    "otra_carpeta_fisica": Veredicto.HOLD_IDENTIDAD,
    "otra_maquina": Veredicto.HOLD_IDENTIDAD,
    "maquina_desconocida": Veredicto.HOLD_IDENTIDAD,
    "duenio_vivo": Veredicto.HOLD_MUTACION_EN_VUELO,
    "duenio_indeterminado": Veredicto.HOLD_TERMINALITY_UNKNOWN,
}


@pytest.mark.parametrize("caso", sorted(HOLDS))
def test_todo_lo_que_no_se_prueba_es_hold_y_no_toca_nada(
    almacen: AlmacenDeJournal, mods: pathlib.Path, caso: str
) -> None:
    if caso == "backup_enlazado" and sys.platform == "win32":
        pytest.skip("crear symlinks en Windows exige privilegios")
    tx = _abrir(almacen, mods)
    opciones = _forzar_hold(caso, tx, almacen, mods)

    (informe,) = _recuperar(almacen, mods, **opciones)

    assert informe.veredicto is HOLDS[caso], informe.detalle
    assert not _target(mods).exists()
    assert os.path.lexists(tx.backup)
    assert tx.ruta.exists()


# ------------------------------------------------------------------ dos procesos reales


_HIJO = textwrap.dedent(
    """
    import asyncio, os, pathlib, sys
    from sky_claw.local.tools import bodyslide_publicacion as pub
    from sky_claw.local.tools._dir_rollback import DirectoryRollback
    from sky_claw.local.tools.bodyslide_journal import AlmacenDeJournal

    estado, mods, momento = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3]
    almacen = AlmacenDeJournal(estado, endurecer=lambda _p: None)
    tx = pub.abrir_publicacion(
        almacen, mods_dir=mods, run_id="c" * 32, maquina="maquina-de-prueba", endurecer=lambda _p: None
    )
    target = mods / pub.NOMBRE_DEL_MOD_DE_SALIDA

    async def correr():
        async with DirectoryRollback(target, backup_dir=tx.backup_dir):
            if momento == "tras_apartar":
                os._exit(9)
            target.mkdir()
            (target / "meta.ini").write_text("nuevo", encoding="utf-8")
            tx.marcar_publicada()
            os._exit(9)

    asyncio.run(correr())
    """
)


@pytest.mark.parametrize(("momento", "esperado"), [("tras_apartar", "previo"), ("tras_publicar", "nuevo")])
def test_dos_procesos_reales_muerte_dura_y_recuperacion(
    almacen: AlmacenDeJournal, mods: pathlib.Path, momento: str, esperado: str
) -> None:
    """El hijo muere con ``os._exit`` dentro del move-aside; este proceso recupera leyendo el journal."""
    hijo = subprocess.run(
        [sys.executable, "-c", _HIJO, str(almacen.directorio), str(mods), momento],
        cwd=RAIZ,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert hijo.returncode == 9, hijo.stderr
    (ruta,) = pub.listar_publicaciones(almacen)
    backup = mods.parent / ".skyclaw" / "bodyslide" / "backups" / ("c" * 32) / pub.NOMBRE_DEL_MOD_DE_SALIDA
    assert backup.is_dir()  # el backup quedó fuera de mods/, donde el journal dice
    _sin_rollback_en_mods(mods)

    informes = pub.recuperar_publicaciones(almacen=almacen, mods_dir=mods, maquina=MAQUINA)  # vivacidad real

    assert [i.veredicto for i in informes] != [Veredicto.HOLD_MUTACION_EN_VUELO]
    assert (_target(mods) / "meta.ini").read_text(encoding="utf-8") == esperado
    assert not backup.parent.exists()
    assert not ruta.exists()


# ------------------------------------------------------------------ consumidor del reconciliador


@pytest.fixture
async def lock_manager(tmp_path: pathlib.Path) -> Any:
    manager = DistributedLockManager(
        tmp_path / "locks.db", default_ttl=5.0, max_retries=1, backoff_base=0.01, backoff_max=0.02
    )
    await manager.initialize()
    yield manager
    await manager.close()


def _duenio_muerto() -> IdentidadDeProceso:
    hijo = subprocess.run(
        [sys.executable, "-c", "import os, psutil; p = psutil.Process(); print(p.pid, p.create_time())"],
        capture_output=True,
        text=True,
        check=True,
    )
    pid, creado = hijo.stdout.split()
    return IdentidadDeProceso(pid=int(pid), creado=float(creado))


async def test_el_consumidor_se_omite_con_el_recurso_tomado(
    almacen: AlmacenDeJournal, mods: pathlib.Path, lock_manager: Any
) -> None:
    tx = pub.abrir_publicacion(
        almacen, mods_dir=mods, run_id=RUN_ID, maquina=MAQUINA, duenio=_duenio_muerto(), endurecer=lambda _p: None
    )
    _target(mods).rename(tx.backup)
    assert await lock_manager.acquire_lock(BODYSLIDE_MESHES_RESOURCE_ID, "bodyslide-tool", ttl=30.0)

    resultado = await reconcile_bodyslide_publicaciones(
        almacen=almacen, mods_dir=mods, maquina=MAQUINA, lock_manager=lock_manager
    )

    assert resultado.omitido_por_lock is True
    assert resultado.informes == ()
    assert tx.backup.is_dir() and not _target(mods).exists()


async def test_el_consumidor_restaura_con_el_recurso_libre(
    almacen: AlmacenDeJournal, mods: pathlib.Path, lock_manager: Any
) -> None:
    tx = pub.abrir_publicacion(
        almacen, mods_dir=mods, run_id=RUN_ID, maquina=MAQUINA, duenio=_duenio_muerto(), endurecer=lambda _p: None
    )
    _target(mods).rename(tx.backup)

    resultado = await reconcile_bodyslide_publicaciones(
        almacen=almacen, mods_dir=mods, maquina=MAQUINA, lock_manager=lock_manager
    )

    assert resultado.omitido_por_lock is False
    assert [i.veredicto for i in resultado.informes] == [Veredicto.RESTAURADO]
    assert (_target(mods) / "meta.ini").read_text(encoding="utf-8") == "previo"
    assert await lock_manager.get_lock_info(BODYSLIDE_MESHES_RESOURCE_ID) is None


def test_la_publicacion_no_es_un_productor_de_move_aside(tmp_path: pathlib.Path) -> None:
    """Su backup se encuentra por el journal: ningún productor escanea ``mods/`` buscándolo."""
    assert "bodyslide-publicacion" not in PRODUCTORES_CABLEADOS
    nombres = {p.nombre for p in construir_productores_de_move_aside(mo2_root=tmp_path, game=tmp_path)}
    assert "bodyslide-publicacion" not in nombres


def test_censo_de_call_sites_productivos_de_la_publicacion() -> None:
    """El consumidor del reconciliador corre en el arranque (2d-2c-1) y la corrida del servicio
    abre la publicación (2d-2c-2b, detrás de la barrera productiva).

    Cuenta toda REFERENCIA, no solo las llamadas directas: el servicio pasa ``abrir_publicacion``
    a un hilo con ``functools.partial``, y un censo de ``ast.Call`` no lo veía. Igualdad literal:
    un usuario nuevo rompe el ancla hasta decidir su receta.
    """
    usos = set()
    for archivo in sorted((RAIZ / "sky_claw").rglob("*.py")):
        for nodo in ast.walk(ast.parse(archivo.read_text(encoding="utf-8"))):
            nombre = nodo.id if isinstance(nodo, ast.Name) else nodo.attr if isinstance(nodo, ast.Attribute) else ""
            if nombre in {"reconcile_bodyslide_publicaciones", "abrir_publicacion"}:
                usos.add((nombre, archivo.relative_to(RAIZ).as_posix()))
    assert usos == {
        ("reconcile_bodyslide_publicaciones", "sky_claw/app_context.py"),
        ("abrir_publicacion", "sky_claw/local/tools/bodyslide_service.py"),
    }


def _llamadas_del_arranque(nombres: set[str]) -> tuple[ast.Module, dict[str, ast.Call]]:
    arbol = ast.parse((RAIZ / "sky_claw" / "app_context.py").read_text(encoding="utf-8"))
    llamadas = {
        nodo.func.id: nodo
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id in nombres
    }
    return arbol, llamadas


def test_el_arranque_corre_la_recuperacion_de_publicaciones_despues_del_barrido_y_sin_bloquear() -> None:
    """La recuperación corre DESPUÉS del barrido de move-aside, en un try best-effort PROPIO.

    Hermanos enumerados: el try propio no contiene al barrido ni al consumidor de la config, y el
    del consumidor de la config no la contiene a ella. Un fallo de uno no saltea al otro.
    """
    nombres = {
        "reconcile_orphan_rollback_backups",
        "reconcile_bodyslide_config_journals",
        "reconcile_bodyslide_publicaciones",
    }
    arbol, llamadas = _llamadas_del_arranque(nombres)
    assert set(llamadas) == nombres
    publicacion = llamadas["reconcile_bodyslide_publicaciones"]
    assert publicacion.lineno > llamadas["reconcile_orphan_rollback_backups"].lineno

    def _try_propio(llamada: ast.Call) -> ast.Try:
        tries = [n for n in ast.walk(arbol) if isinstance(n, ast.Try) and any(m is llamada for m in ast.walk(n))]
        return min(tries, key=lambda t: (t.end_lineno or t.lineno) - t.lineno)

    propio = _try_propio(publicacion)
    assert any(isinstance(h.type, ast.Name) and h.type.id == "Exception" for h in propio.handlers)
    for hermano in ("reconcile_orphan_rollback_backups", "reconcile_bodyslide_config_journals"):
        assert not any(n is llamadas[hermano] for n in ast.walk(propio)), hermano
        assert not any(n is publicacion for n in ast.walk(_try_propio(llamadas[hermano]))), hermano


def test_el_arranque_pasa_el_mods_dir_de_mo2_y_la_identidad_de_maquina() -> None:
    """Los argumentos salen de la instancia de MO2 y de ``identidad_de_maquina``, no de literales."""
    _arbol, llamadas = _llamadas_del_arranque({"reconcile_bodyslide_publicaciones"})
    argumentos = {k.arg: ast.unparse(k.value) for k in llamadas["reconcile_bodyslide_publicaciones"].keywords}
    assert argumentos["mods_dir"] == "mo2.mods_dir"
    assert "identidad_de_maquina" in argumentos["maquina"]
    assert argumentos["lock_manager"] == "lock_manager"
    assert argumentos["almacen"] == "AlmacenDeJournal()"


# ------------------------------------------------------------------ anclas


def _modulos_bodyslide() -> list[pathlib.Path]:
    """Los módulos de BodySlide más la mecánica genérica de publicación que les dio origen (PR-J)."""
    modulos = sorted(
        p for p in (RAIZ / "sky_claw").rglob("*.py") if "bodyslide" in p.name or p.name == "publicacion_de_mod.py"
    )
    # Sin esto, mover la mecánica fuera de un nombre con «bodyslide» la sacaría de las anclas en silencio.
    assert RAIZ / "sky_claw" / "local" / "tools" / "publicacion_de_mod.py" in modulos
    return modulos


def test_ningun_modulo_de_bodyslide_construye_rutas_rollback() -> None:
    """C2: el backup del mod de salida nunca es un ``.rollback-`` hermano dentro de ``mods/``."""
    culpables = []
    for ruta in _modulos_bodyslide():
        arbol = ast.parse(ruta.read_text(encoding="utf-8"))
        # Los docstrings pueden NOMBRAR la forma prohibida; lo que no puede haber es código que la arme
        # (literal suelto o pedazo de f-string).
        docstrings = {
            id(n.value) for n in ast.walk(arbol) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)
        }
        for nodo in ast.walk(arbol):
            if (
                isinstance(nodo, ast.Constant)
                and isinstance(nodo.value, str)
                and ".rollback-" in nodo.value
                and id(nodo) not in docstrings
            ):
                culpables.append(ruta.relative_to(RAIZ).as_posix())
    assert culpables == []


def test_todo_move_aside_de_bodyslide_lleva_su_backup_dir() -> None:
    """Sin ``backup_dir`` el respaldo quedaría hermano del mod, y MO2 lo agregaría al modlist como otro mod."""
    sin_backup_dir = []
    con_backup_dir = []
    for ruta in _modulos_bodyslide():
        for nodo in ast.walk(ast.parse(ruta.read_text(encoding="utf-8"))):
            if (
                isinstance(nodo, ast.Call)
                and getattr(nodo.func, "id", getattr(nodo.func, "attr", None)) == "DirectoryRollback"
            ):
                lleva = any(k.arg == "backup_dir" for k in nodo.keywords)
                (con_backup_dir if lleva else sin_backup_dir).append(ruta.relative_to(RAIZ).as_posix())
    assert con_backup_dir == ["sky_claw/local/tools/bodyslide_service.py"], "el censo no puede ser vacuo"
    assert sin_backup_dir == []


def test_los_importadores_productivos_de_la_publicacion_estan_congelados() -> None:
    usuarios: dict[str, set[str]] = {}
    for ruta in sorted((RAIZ / "sky_claw").rglob("*.py")):
        if ruta.name == "bodyslide_publicacion.py":
            continue
        for nodo in ast.walk(ast.parse(ruta.read_text(encoding="utf-8"))):
            if isinstance(nodo, ast.ImportFrom) and nodo.module and nodo.module.endswith("bodyslide_publicacion"):
                usuarios.setdefault(ruta.relative_to(RAIZ).as_posix(), set()).update(a.name for a in nodo.names)
    assert usuarios == {
        # El arranque recupera; nadie más lo hace.
        "sky_claw/local/tools/rollback_reconciler.py": {"recuperar_publicaciones"},
        # 2d-2c-2b: el servicio abre la publicación.
        "sky_claw/local/tools/bodyslide_service.py": {
            "abrir_publicacion",
            "diagnosticar_publicacion",
            "listar_publicaciones",
        },
        # ``bodyslide-recovery status``: la muestra, sin recuperarla.
        "sky_claw/local/tools/bodyslide_operador.py": {
            "diagnosticar_publicacion",
            "leer_publicacion",
            "listar_publicaciones",
        },
    }


def test_el_duenio_se_registra_con_pid_y_hora_de_creacion(almacen: AlmacenDeJournal, mods: pathlib.Path) -> None:
    tx = _abrir(almacen, mods)
    datos = json.loads(tx.ruta.read_text(encoding="utf-8"))

    yo = IdentidadDeProceso.actual()
    assert (datos["duenio_pid"], datos["duenio_creado"]) == (yo.pid, yo.creado)


# ------------------------------------------------------------------ review Codex #1060


def _publicada_con_backup(almacen: AlmacenDeJournal, mods: pathlib.Path) -> pub.PublicacionEnCurso:
    """Publicación confirmada con el backup todavía presente (muerte entre confirmar y cerrar)."""
    tx = _abrir(almacen, mods)
    _target(mods).rename(tx.backup)
    _target(mods).mkdir()
    (_target(mods) / "meta.ini").write_text("nuevo", encoding="utf-8")
    tx.marcar_publicada()
    return tx


@pytest.mark.skipif(sys.platform == "win32", reason="crear symlinks en Windows exige privilegios")
@pytest.mark.parametrize("ancestro", [".skyclaw", "bodyslide", "backups"])
def test_un_ancestro_del_backup_enlazado_es_hold_y_preserva_todo(
    almacen: AlmacenDeJournal, mods: pathlib.Path, ancestro: str
) -> None:
    """Review Codex #1060: un ancestro redirigido haría borrar un árbol ajeno a través del enlace."""
    tx = _publicada_con_backup(almacen, mods)
    cadena = {
        ".skyclaw": tx.backup_dir.parents[2],
        "bodyslide": tx.backup_dir.parents[1],
        "backups": tx.backup_dir.parent,
    }
    real = cadena[ancestro]
    desviado = real.with_name(real.name + "_real")
    real.rename(desviado)
    real.symlink_to(desviado, target_is_directory=True)

    (informe,) = _recuperar(almacen, mods)

    assert informe.veredicto is Veredicto.HOLD_RUTA_NO_CONFIABLE
    assert tx.ruta.exists()
    assert (tx.backup / "meta.ini").read_text(encoding="utf-8") == "previo"


def test_el_backup_se_compara_sin_distinguir_la_grafia_del_sistema(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review Codex #1060: en Windows ``mods_dir`` se canoniza con ``normcase`` y el backup registrado no.

    ``C:\\MO2\\...`` y ``c:\\mo2\\...`` son la misma carpeta: compararlos como strings dejaba la
    publicación en HOLD para siempre.
    """
    # ``ntpath.normcase`` es el de Windows en cualquier plataforma: también unifica los separadores,
    # así que el caso vale igual en el runner de Windows y en el de Linux (review CodeRabbit #1060).
    monkeypatch.setattr(generico.os.path, "normcase", ntpath.normcase)

    assert generico._mismo_backup("C:/MO2/backups/x", pathlib.Path("c:/mo2/backups/x"))
    assert not generico._mismo_backup("C:/MO2/backups/x", pathlib.Path("c:/mo2/backups/y"))
