"""La base identifica cada mod por su carpeta en MO2, no por su ID de Nexus.

Propiedad: *la lista de la base es la de MO2*. Con el ID como clave, un mod que no viene de Nexus no entraba, y un mod y
su parche (dos carpetas, un ID) se pisaban. Una base anterior se convierte al abrirla, sin perder nada.
"""

from __future__ import annotations

import contextlib
import pathlib
import sqlite3
from collections.abc import AsyncIterator
from typing import Any

import aiosqlite
import pytest

from sky_claw.app.agent.context_manager import ContextManager
from sky_claw.app.core.db_lifecycle import DatabaseLifecycleConfig, DatabaseLifecycleManager
from sky_claw.app.db.async_registry import AsyncModRegistry, ModDeMO2, migrar_identidad_por_carpeta
from sky_claw.app.db.registry import ModRegistry

#: Esquema con el que se publicaron las bases anteriores: el ID de Nexus era obligatorio y único.
_ESQUEMA_ANTERIOR = """
CREATE TABLE mods (
    mod_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    nexus_id        INTEGER UNIQUE NOT NULL,
    name            TEXT    NOT NULL,
    version         TEXT    NOT NULL DEFAULT '',
    author          TEXT    NOT NULL DEFAULT '',
    category        TEXT    NOT NULL DEFAULT '',
    download_url    TEXT    NOT NULL DEFAULT '',
    installed       INTEGER NOT NULL DEFAULT 0,
    enabled_in_vfs  INTEGER NOT NULL DEFAULT 0,
    install_path    TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX idx_mods_name ON mods (name);
CREATE TABLE dependencies (
    dep_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    mod_id          INTEGER NOT NULL REFERENCES mods(mod_id) ON DELETE CASCADE,
    depends_on_nexus_id INTEGER NOT NULL,
    dep_name        TEXT    NOT NULL DEFAULT '',
    resolved        INTEGER NOT NULL DEFAULT 0,
    UNIQUE(mod_id, depends_on_nexus_id)
);
CREATE TABLE task_log (
    log_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    mod_id          INTEGER REFERENCES mods(mod_id) ON DELETE SET NULL,
    action          TEXT    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'pending',
    detail          TEXT    NOT NULL DEFAULT '',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
"""

_COLUMNAS = (
    "mod_id, nexus_id, name, version, author, category, download_url, installed, enabled_in_vfs, install_path, "
    "created_at, updated_at"
)

_SKYUI = (
    7,
    12604,
    "SkyUI",
    "5.2",
    "schlangster",
    "42",
    "https://x/1",
    1,
    1,
    "D:/mods/SkyUI",
    "2025-01-01",
    "2025-02-02",
)
_SMIM = (9, 659, "SMIM", "2.08", "Brumbek", "29", "", 1, 0, "", "2025-01-03", "2025-02-04")


def _base_anterior(db_path: pathlib.Path, *mods: tuple[Any, ...]) -> None:
    with contextlib.closing(sqlite3.connect(db_path)) as con:
        con.executescript(_ESQUEMA_ANTERIOR)
        con.executemany(f"INSERT INTO mods ({_COLUMNAS}) VALUES ({', '.join('?' * 12)})", mods)
        for mod in mods:
            con.execute(
                "INSERT INTO dependencies (mod_id, depends_on_nexus_id, dep_name) VALUES (?, 30379, 'SKSE')", mod[:1]
            )
            con.execute("INSERT INTO task_log (mod_id, action) VALUES (?, 'install_mod')", mod[:1])
        con.commit()


def _leer(db_path: pathlib.Path, sql: str) -> list[tuple[Any, ...]]:
    with contextlib.closing(sqlite3.connect(db_path)) as con:
        return con.execute(sql).fetchall()


@contextlib.asynccontextmanager
async def _con_ciclo_de_vida(db_path: pathlib.Path) -> AsyncIterator[AsyncModRegistry]:
    """Como abre la base la app."""
    manager = DatabaseLifecycleManager(config=DatabaseLifecycleConfig(enable_signal_handlers=False))
    registro = AsyncModRegistry(db_path, lifecycle=manager)
    try:
        await registro.open()
        yield registro
    finally:
        await registro.close()
        await manager.shutdown_all()


@contextlib.asynccontextmanager
async def _directo(db_path: pathlib.Path) -> AsyncIterator[AsyncModRegistry]:
    registro = AsyncModRegistry(db_path)
    try:
        await registro.open()
        yield registro
    finally:
        await registro.close()


@contextlib.asynccontextmanager
async def _gemelo(db_path: pathlib.Path) -> AsyncIterator[ModRegistry]:
    registro = ModRegistry(db_path)
    try:
        await registro.open()
        yield registro
    finally:
        await registro.close()


_APERTURAS = pytest.mark.parametrize(
    "abrir", [_con_ciclo_de_vida, _directo, _gemelo], ids=["ciclo-de-vida", "directo", "gemelo"]
)


@pytest.fixture
async def registro(tmp_path: pathlib.Path) -> AsyncIterator[AsyncModRegistry]:
    async with _con_ciclo_de_vida(tmp_path / "mods.db") as abierto:
        yield abierto


async def _mods(registro: AsyncModRegistry) -> dict[str, tuple[int | None, str, bool, bool]]:
    return {
        m["name"]: (m["nexus_id"], m["version"], m["installed"], m["enabled_in_vfs"])
        for m in await registro.search_mods("")
    }


class TestConvertirLaBaseAnterior:
    @_APERTURAS
    async def test_no_se_pierde_nada(self, tmp_path: pathlib.Path, abrir: Any) -> None:
        db_path = tmp_path / "mods.db"
        _base_anterior(db_path, _SKYUI, _SMIM)

        for _ in range(2):  # La segunda apertura ya la encuentra convertida.
            async with abrir(db_path) as registro, registro._conn.execute("PRAGMA foreign_keys") as cur:
                assert (await cur.fetchone())[0] == 1

            assert _leer(db_path, f"SELECT {_COLUMNAS} FROM mods ORDER BY mod_id") == [_SKYUI, _SMIM]
            assert _leer(db_path, "SELECT mod_id FROM dependencies ORDER BY dep_id") == [(7,), (9,)]
            assert _leer(db_path, "SELECT mod_id FROM task_log ORDER BY log_id") == [(7,), (9,)]
            assert _leer(db_path, "PRAGMA foreign_key_check") == []

    @_APERTURAS
    async def test_queda_igual_que_una_base_nueva(self, tmp_path: pathlib.Path, abrir: Any) -> None:
        """También entre el registro y su gemelo: abren el mismo archivo."""
        _base_anterior(tmp_path / "vieja.db", _SKYUI)
        async with abrir(tmp_path / "vieja.db"), _con_ciclo_de_vida(tmp_path / "nueva.db"):
            pass

        def _forma(db_path: pathlib.Path) -> list[Any]:
            return [
                _leer(db_path, f"PRAGMA {pragma}")
                for tabla in ("mods", "dependencies", "task_log")
                for pragma in (f"table_info({tabla})", f"index_list({tabla})", f"foreign_key_list({tabla})")
            ]

        assert _forma(tmp_path / "vieja.db") == _forma(tmp_path / "nueva.db")

    async def test_dos_mods_con_el_mismo_titulo_se_conservan(self, tmp_path: pathlib.Path) -> None:
        """Antes el nombre era el título de Nexus, y dos mods distintos pueden tener el mismo."""
        db_path = tmp_path / "mods.db"
        _base_anterior(db_path, _SKYUI, (9, 3863, "SkyUI", *_SMIM[3:]))

        async with _con_ciclo_de_vida(db_path) as registro:
            mods = await _mods(registro)

        assert mods == {"SkyUI": (12604, "5.2", True, True), "SkyUI (Nexus 3863)": (3863, "2.08", True, False)}

    @_APERTURAS
    async def test_si_la_conversion_falla_la_base_queda_como_estaba(self, tmp_path: pathlib.Path, abrir: Any) -> None:
        db_path = tmp_path / "mods.db"
        filas = [_SKYUI, (8, 3863, "SkyUI", *_SMIM[3:]), (9, 659, "SkyUI (Nexus 3863)", *_SMIM[3:])]
        _base_anterior(db_path, *filas)
        antes = _leer(db_path, "SELECT sql FROM sqlite_master ORDER BY name")

        with pytest.raises(sqlite3.IntegrityError):
            async with abrir(db_path):
                pass

        assert _leer(db_path, f"SELECT {_COLUMNAS} FROM mods ORDER BY mod_id") == filas
        assert _leer(db_path, "SELECT sql FROM sqlite_master ORDER BY name") == antes
        assert _leer(db_path, "SELECT mod_id FROM task_log ORDER BY log_id") == [(7,), (8,), (9,)]

    async def test_si_falla_la_conexion_compartida_sigue_sana(self, tmp_path: pathlib.Path) -> None:
        """La siguen usando otros: ni una transacción abierta ni las claves foráneas apagadas."""
        db_path = tmp_path / "mods.db"
        _base_anterior(db_path, _SKYUI, (8, 3863, "SkyUI", *_SMIM[3:]), (9, 659, "SkyUI (Nexus 3863)", *_SMIM[3:]))

        async with aiosqlite.connect(db_path) as conn:
            await conn.execute("PRAGMA foreign_keys=ON")
            with pytest.raises(sqlite3.IntegrityError):
                await migrar_identidad_por_carpeta(conn)

            assert not conn.in_transaction
            async with conn.execute("PRAGMA foreign_keys") as cur:
                assert await cur.fetchone() == (1,)


class TestLaListaEsLaDeMO2:
    async def test_entran_los_que_no_son_de_nexus_y_dos_carpetas_del_mismo_mod(
        self, registro: AsyncModRegistry
    ) -> None:
        await registro.sincronizar_con_mo2(
            [
                ModDeMO2("SkyUI", 12604, True),
                ModDeMO2("SkyUI - parche", 12604, True),
                ModDeMO2("Mis texturas", None, True),
                ModDeMO2("SMIM", 659, False),
            ]
        )

        assert await _mods(registro) == {
            "SkyUI": (12604, "", True, True),
            "SkyUI - parche": (12604, "", True, True),
            "Mis texturas": (None, "", True, True),
            "SMIM": (659, "", True, False),
        }
        assert await registro.get_all_nexus_ids() == {12604, 659}

    async def test_se_pone_al_dia_sin_perder_los_datos_de_nexus(self, registro: AsyncModRegistry) -> None:
        await registro.upsert_mods_batch(
            [
                (12604, "SkyUI", "5.2", "schlangster", "42", "", True, True),
                (659, "SMIM", "2.08", "Brumbek", "29", "", True, True),
                (100, "Quitado", "1.0", "alguien", "1", "", True, True),
            ]
        )

        await registro.sincronizar_con_mo2(
            [ModDeMO2("SkyUI", 12604, True), ModDeMO2("SMIM", 659, False), ModDeMO2("Nuevo", 200, True)]
        )

        assert await _mods(registro) == {
            "SkyUI": (12604, "5.2", True, True),
            "SMIM": (659, "2.08", True, False),
            "Nuevo": (200, "", True, True),
            "Quitado": (100, "1.0", False, False),
        }
        assert dict(await registro.get_mod(12604))["author"] == "schlangster"

    async def test_un_mod_que_vuelve_conserva_sus_datos_y_su_historial(self, registro: AsyncModRegistry) -> None:
        """Por ejemplo, al restaurarlo de la papelera."""
        mod_id = await registro.upsert_mod(nexus_id=12604, name="SkyUI", version="5.2")
        await registro.log_tasks_batch([(mod_id, "install_mod", "registered", "v5.2")])

        await registro.sincronizar_con_mo2([ModDeMO2("SkyUI", 12604, True)])
        await registro.sincronizar_con_mo2([])
        assert await _mods(registro) == {"SkyUI": (12604, "5.2", False, False)}
        await registro.sincronizar_con_mo2([ModDeMO2("SkyUI", 12604, True)])

        assert await _mods(registro) == {"SkyUI": (12604, "5.2", True, True)}
        assert [fila["mod_name"] for fila in await registro.get_task_log()] == ["SkyUI"]

    @pytest.mark.parametrize("nombre_en_la_base", ["SkyUI SE", "nexus-12604"], ids=["renombrada", "la-anoto-el-agente"])
    async def test_reconoce_por_el_id_a_una_carpeta_con_otro_nombre(
        self, registro: AsyncModRegistry, nombre_en_la_base: str
    ) -> None:
        mod_id = await registro.upsert_mod(nexus_id=12604, name=nombre_en_la_base, version="5.2")

        await registro.sincronizar_con_mo2([ModDeMO2("SkyUI", 12604, True), ModDeMO2("SkyUI - parche", 12604, True)])

        assert await _mods(registro) == {"SkyUI": (12604, "5.2", True, True), "SkyUI - parche": (12604, "", True, True)}
        assert dict(await registro.get_mod(12604))["mod_id"] == mod_id

    async def test_otro_mod_en_la_misma_carpeta_no_hereda_los_datos(self, registro: AsyncModRegistry) -> None:
        await registro.upsert_mods_batch([(100, "Texturas", "9.0", "alguien", "1", "https://x", True, True)])

        await registro.sincronizar_con_mo2([ModDeMO2("Texturas", 200, True)])

        assert await _mods(registro) == {"Texturas": (200, "", True, True)}
        fila = dict(await registro.get_mod(200))
        assert (fila["author"], fila["category"], fila["download_url"]) == ("", "", "")

    async def test_si_no_se_pudo_leer_el_id_no_se_pierde_el_que_habia(self, registro: AsyncModRegistry) -> None:
        await registro.upsert_mods_batch([(12604, "SkyUI", "5.2", "", "", "", True, True)])

        await registro.sincronizar_con_mo2([ModDeMO2("SkyUI", None, False)])

        assert await _mods(registro) == {"SkyUI": (12604, "5.2", True, False)}

    async def test_la_version_es_la_que_dice_mo2_y_si_no_dice_nada_queda_la_que_habia(
        self, registro: AsyncModRegistry
    ) -> None:
        await registro.upsert_mods_batch(
            [(12604, "SkyUI", "9.9", "", "", "", True, True), (659, "SMIM", "2.08", "", "", "", True, True)]
        )

        await registro.sincronizar_con_mo2(
            [
                ModDeMO2("SkyUI", 12604, True, "5.2"),
                ModDeMO2("SMIM", 659, True),
                ModDeMO2("Nuevo", 200, True, "1.4"),
            ]
        )

        assert {nombre: fila[1] for nombre, fila in (await _mods(registro)).items()} == {
            "SkyUI": "5.2",
            "SMIM": "2.08",
            "Nuevo": "1.4",
        }

    async def test_un_nombre_repetido_en_la_lista_no_corta(self, registro: AsyncModRegistry) -> None:
        await registro.sincronizar_con_mo2([ModDeMO2("SkyUI", 12604, True), ModDeMO2("SkyUI", 12604, False)])

        assert await _mods(registro) == {"SkyUI": (12604, "", True, True)}

    async def test_lo_que_no_cambio_no_se_toca(self, registro: AsyncModRegistry) -> None:
        """``updated_at`` le dice al agente cuáles son los últimos mods que cambiaron."""
        lista = [ModDeMO2("SkyUI", 12604, True, "5.2"), ModDeMO2("Mis texturas", None, False)]
        await registro.sincronizar_con_mo2(lista)
        assert registro._conn is not None
        await registro._conn.execute("UPDATE mods SET updated_at = 'antes'")
        await registro._conn.commit()

        await registro.sincronizar_con_mo2([*lista, ModDeMO2("Nuevo", None, True)])

        async with registro._conn.execute("SELECT name FROM mods WHERE updated_at = 'antes' ORDER BY name") as cur:
            assert [fila[0] for fila in await cur.fetchall()] == ["Mis texturas", "SkyUI"]


async def test_faltan_los_datos_de_nexus_de_los_instalados_que_no_los_tienen(registro: AsyncModRegistry) -> None:
    """Que MO2 diga la versión no significa que Nexus ya haya completado el resto."""
    await registro.upsert_mods_batch(
        [(12604, "SkyUI", "5.2", "schlangster", "42", "", True, True), (3, "Quitado", "", "", "", "", True, True)]
    )
    await registro.sincronizar_con_mo2(
        [
            ModDeMO2("SkyUI", 12604, True),
            ModDeMO2("SMIM", 659, True, "2.08"),
            ModDeMO2("Mis texturas", None, True, "1.0"),
        ]
    )

    assert await registro.ids_sin_datos_de_nexus() == {659}


async def test_get_mod_prefiere_la_carpeta_instalada(registro: AsyncModRegistry) -> None:
    """Con dos carpetas del mismo mod, lo que registra el agente va a la que está en MO2."""
    await registro.upsert_mod(nexus_id=12604, name="Vieja")
    await registro.upsert_mods_batch([(12604, "SkyUI", "", "", "", "", True, True)])

    fila = await registro.get_mod(12604)

    assert fila is not None
    assert fila["name"] == "SkyUI"


async def test_un_mod_quitado_no_cubre_una_dependencia(registro: AsyncModRegistry) -> None:
    await registro.sincronizar_con_mo2([ModDeMO2("Parche", 1, True), ModDeMO2("Base", 2, True)])
    parche = dict(await registro.get_mod(1))["mod_id"]
    await registro.insert_deps_batch([(parche, 2, "Base")])
    assert await registro.find_missing_masters_for_mods(["Parche"]) == []

    await registro.sincronizar_con_mo2([ModDeMO2("Parche", 1, True)])

    assert [f["missing_master_nexus_id"] for f in await registro.find_missing_masters_for_mods(["Parche"])] == [2]


async def test_al_agente_se_le_dice_que_el_mod_ya_no_esta(tmp_path: pathlib.Path) -> None:
    """Lee la base por su cuenta: «inactivo» lo mandaría a activar una carpeta que no existe."""
    async with _con_ciclo_de_vida(tmp_path / "mods.db") as registro:
        await registro.sincronizar_con_mo2([ModDeMO2("Quitado", 100, True)])
        await registro.sincronizar_con_mo2([ModDeMO2("Mis texturas", None, True), ModDeMO2("SMIM", 659, False)])

        contexto = await ContextManager(str(tmp_path / "mods.db"), str(tmp_path)).build_prompt_context(
            "", ["Quitado", "Mis texturas", "SMIM"]
        )

    for linea in (
        "- [100] Quitado v | ❌ Not in MO2",
        "- [no Nexus ID] Mis texturas v | ✅ Installed/Active",
        "- [659] SMIM v | ⏳ Inactive",
    ):
        assert linea in contexto
