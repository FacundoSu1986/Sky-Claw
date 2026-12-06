"""Tests TDD de telemetría del masterlist de LOOT (dirty/ITM/UDR/NAV y Bash Tags).

Verifica el enfoque A (precisión con CRC32 real + tags incondicionales):
- Un plugin sólo se marca sucio cuando su CRC32 físico coincide con el masterlist.
- Si el jugador ya lo limpió con SSEEdit (CRC distinto), no hay falsa alarma.
- Se respeta la prioridad de MO2: ``overwrite`` > mods habilitados (orden inverso
  de ``modlist.txt``) > ``game/Data``.
- Los Bash Tags condicionales se contabilizan aparte sin inventar su evaluación.
- Fail-open: YAML ausente, corrupto o plugins no ubicables nunca rompen un sort.
"""

from __future__ import annotations

import json
import pathlib
import zlib
from unittest.mock import patch

import yaml

from sky_claw.local.loot.masterlist_telemetry import (
    analizar_telemetria_masterlist,
    limpiar_cache_masterlist_telemetry,
)


def _crc32_bytes(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def _escribir_masterlist(ruta: pathlib.Path, contenido: str) -> pathlib.Path:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(contenido, encoding="utf-8")
    return ruta


def test_detecta_plugin_sucio_con_crc32_coincidente_y_descarta_limpiado(tmp_path: pathlib.Path) -> None:
    """CRC coincidente -> aparece en ``sucios``; CRC distinto (limpiado) -> cero falsas alarmas."""
    limpiar_cache_masterlist_telemetry()
    data_dir = tmp_path / "game" / "Data"
    data_dir.mkdir(parents=True)

    bytes_update_sucio = b"TES4-update-sucio-v1"
    bytes_dawnguard_limpio = b"TES4-dawnguard-ya-limpiado-por-sseedit"
    crc_update = _crc32_bytes(bytes_update_sucio)
    crc_dawnguard_viejo = _crc32_bytes(b"TES4-dawnguard-sucio-original")

    (data_dir / "Update.esm").write_bytes(bytes_update_sucio)
    (data_dir / "Dawnguard.esm").write_bytes(bytes_dawnguard_limpio)

    ml = _escribir_masterlist(
        tmp_path / "masterlist.yaml",
        f"""
plugins:
  - name: 'Update.esm'
    dirty:
      - crc: {crc_update:#010X}
        util: 'SSEEdit 4.0.4'
        itm: 92
        udr: 3
        nav: 1
  - name: 'Dawnguard.esm'
    dirty:
      - crc: {crc_dawnguard_viejo:#010X}
        util: 'SSEEdit 4.0.4'
        itm: 619
        udr: 82
        nav: 57
""",
    )

    res = analizar_telemetria_masterlist(
        masterlist_yaml=ml,
        plugins_activos=["update.esm", "dawnguard.esm"],
        game_data_dir=data_dir,
    )

    assert res.plugins_analizados == 2
    assert len(res.sucios) == 1
    sucio = res.sucios[0]
    assert sucio.plugin == "Update.esm"
    assert sucio.crc == f"0x{crc_update:08X}"
    assert sucio.itm == 92
    assert sucio.udr == 3
    assert sucio.nav == 1
    assert sucio.util == "SSEEdit 4.0.4"
    assert res.sin_verificar_crc == 0
    assert res.avisos == ()


def test_prioridad_mo2_overwrite_y_modlist_pisan_game_data(tmp_path: pathlib.Path) -> None:
    """En MO2 gana ``overwrite`` > mod de mayor prioridad > mod de menor prioridad > ``Data``."""
    limpiar_cache_masterlist_telemetry()
    data_dir = tmp_path / "game" / "Data"
    mo2_root = tmp_path / "mo2"
    mods_dir = mo2_root / "mods"
    profile_dir = mo2_root / "profiles" / "Default"
    for carpeta in (data_dir, mods_dir / "ModBajo", mods_dir / "ModAlto", mo2_root / "overwrite", profile_dir):
        carpeta.mkdir(parents=True)

    bytes_sucio = b"TES4-mod-sucio"
    bytes_limpio = b"TES4-mod-limpio"
    crc_sucio = _crc32_bytes(bytes_sucio)

    # En game/Data está sucio, pero ModAlto (mayor prioridad en modlist.txt: aparece antes con '+')
    # provee la versión limpia. Nota: en MO2 modlist.txt se lee de arriba (mayor prioridad) a abajo,
    # y read_enabled_mods devuelve prioridad CRECIENTE (último = ganador).
    (data_dir / "MiMod.esp").write_bytes(bytes_sucio)
    (mods_dir / "ModBajo" / "MiMod.esp").write_bytes(bytes_sucio)
    (mods_dir / "ModAlto" / "MiMod.esp").write_bytes(bytes_limpio)
    (profile_dir / "modlist.txt").write_text("+ModAlto\n+ModBajo\n", encoding="utf-8")

    # Otro plugin: sucio solo en overwrite (gana sobre ModAlto limpio).
    (mods_dir / "ModAlto" / "Otro.esp").write_bytes(bytes_limpio)
    (mo2_root / "overwrite" / "Otro.esp").write_bytes(bytes_sucio)

    ml = _escribir_masterlist(
        tmp_path / "masterlist.yaml",
        f"""
plugins:
  - name: 'MiMod.esp'
    dirty:
      - crc: {crc_sucio:#010X}
        util: 'SSEEdit 4.1'
        itm: 4
  - name: 'Otro.esp'
    dirty:
      - crc: {crc_sucio:#010X}
        util: 'SSEEdit 4.1'
        udr: 2
""",
    )

    res = analizar_telemetria_masterlist(
        masterlist_yaml=ml,
        plugins_activos=["mimod.esp", "otro.esp"],
        game_data_dir=data_dir,
        mo2_data_root=mo2_root,
        mods_dir=mods_dir,
        profile="Default",
    )

    assert [s.plugin for s in res.sucios] == ["Otro.esp"]
    assert res.sucios[0].udr == 2
    assert res.sucios[0].itm == 0


def test_plugin_no_ubicable_en_disco_no_da_falso_sucio_y_suma_sin_verificar_crc(tmp_path: pathlib.Path) -> None:
    """Sin archivo físico para hashear, no se afirma sucio y se cuenta en ``sin_verificar_crc``."""
    limpiar_cache_masterlist_telemetry()
    ml = _escribir_masterlist(
        tmp_path / "masterlist.yaml",
        """
plugins:
  - name: 'Fantasma.esp'
    dirty:
      - crc: 0x12345678
        util: 'SSEEdit 4.0'
        itm: 10
""",
    )

    res = analizar_telemetria_masterlist(
        masterlist_yaml=ml,
        plugins_activos=["fantasma.esp"],
        game_data_dir=tmp_path / "vacio",
    )

    assert res.sucios == ()
    assert res.sin_verificar_crc == 1


def test_bash_tags_separa_incondicionales_de_condicionales_e_ignora_regex(tmp_path: pathlib.Path) -> None:
    """Extrae tags directos deduplicados, cuenta condicionales aparte e ignora entradas regex."""
    limpiar_cache_masterlist_telemetry()
    ml = _escribir_masterlist(
        tmp_path / "masterlist.yaml",
        """
plugins:
  - name: 'Uno.esp'
    tag:
      - 'Relev'
      - '-Delev'
      - 'Relev'
      - name: 'C.Light'
      - name: 'Actors.ACBS'
        condition: 'active("Otro.esp")'
      - name: 'Stats'
        condition: 'version("Uno.esp", "2.0", >=)'
  - name: 'RegexMod.*\\.esp'
    tag:
      - 'Delev'
""",
    )

    res = analizar_telemetria_masterlist(
        masterlist_yaml=ml,
        plugins_activos=["uno.esp", "regexmod_test.esp"],
    )

    assert len(res.bash_tags) == 1
    assert res.bash_tags[0].plugin == "Uno.esp"
    assert res.bash_tags[0].tags == ("Relev", "-Delev", "C.Light")
    assert res.tags_condicionales_omitidos == 2


def test_fail_open_cuando_masterlist_falta_o_yaml_corrupto(tmp_path: pathlib.Path) -> None:
    """YAML ausente o corrupto nunca lanza excepción: devuelve estructura vacía con aviso."""
    limpiar_cache_masterlist_telemetry()
    ausente = analizar_telemetria_masterlist(
        masterlist_yaml=tmp_path / "no_existe.yaml",
        plugins_activos=["skyrim.esm"],
    )
    assert ausente.sucios == ()
    assert ausente.bash_tags == ()
    assert len(ausente.avisos) == 1

    corrupto_path = _escribir_masterlist(tmp_path / "roto.yaml", "plugins: [unclosed\n\t: : :")
    corrupto = analizar_telemetria_masterlist(
        masterlist_yaml=corrupto_path,
        plugins_activos=["skyrim.esm"],
    )
    assert corrupto.sucios == ()
    assert corrupto.bash_tags == ()
    assert len(corrupto.avisos) == 1


def test_cache_evita_reparseo_y_se_invalida_al_cambiar_archivo(tmp_path: pathlib.Path) -> None:
    """Dos llamadas con el mismo archivo parsean YAML una sola vez; al modificarlo re-parsea."""
    limpiar_cache_masterlist_telemetry()
    ml = _escribir_masterlist(
        tmp_path / "masterlist.yaml",
        """
plugins:
  - name: 'A.esp'
    tag: ['Relev']
""",
    )

    with patch("sky_claw.local.loot.masterlist_telemetry.yaml.load", wraps=yaml.load) as spy:
        r1 = analizar_telemetria_masterlist(masterlist_yaml=ml, plugins_activos=["a.esp"])
        r2 = analizar_telemetria_masterlist(masterlist_yaml=ml, plugins_activos=["a.esp"])
        assert spy.call_count == 1
        assert r1 == r2

        # Modificamos contenido y tamaño para invalidar clave (path, mtime_ns, size)
        ml.write_text("plugins:\n  - name: 'A.esp'\n    tag: ['Relev', 'Delev']\n", encoding="utf-8")
        r3 = analizar_telemetria_masterlist(masterlist_yaml=ml, plugins_activos=["a.esp"])
        assert spy.call_count == 2
        assert r3.bash_tags[0].tags == ("Relev", "Delev")


def test_capa_superior_ilegible_no_cae_a_data_ni_confirma_sucio_falso(tmp_path: pathlib.Path) -> None:
    """Fail-closed en prioridad: si un mod superior falla al leerse, no confirma sucio de Data."""
    import os as _os

    limpiar_cache_masterlist_telemetry()
    data_dir = tmp_path / "game" / "Data"
    mo2_root = tmp_path / "mo2"
    mods_dir = tmp_path / "custom_mods"
    profile_dir = mo2_root / "profiles" / "Default"
    for carpeta in (data_dir, mods_dir / "ModInaccesible", profile_dir):
        carpeta.mkdir(parents=True)

    bytes_sucio = b"TES4-update-sucio-en-data"
    crc_sucio = _crc32_bytes(bytes_sucio)
    (data_dir / "Update.esm").write_bytes(bytes_sucio)
    (profile_dir / "modlist.txt").write_text("+ModInaccesible\n", encoding="utf-8")

    ml = _escribir_masterlist(
        tmp_path / "masterlist.yaml",
        f"""
plugins:
  - name: 'Update.esm'
    dirty:
      - crc: {crc_sucio:#010X}
        util: 'SSEEdit 4.0'
        itm: 92
""",
    )

    orig_scandir = _os.scandir

    def _scandir_con_error(ruta: object) -> object:
        if pathlib.Path(str(ruta)).name == "ModInaccesible":
            raise PermissionError("acceso denegado al mod")
        return orig_scandir(ruta)  # type: ignore[arg-type]

    with patch("sky_claw.local.loot.masterlist_telemetry.os.scandir", side_effect=_scandir_con_error):
        res = analizar_telemetria_masterlist(
            masterlist_yaml=ml,
            plugins_activos=["update.esm"],
            game_data_dir=data_dir,
            mo2_data_root=mo2_root,
            mods_dir=mods_dir,
            profile="Default",
        )

    assert res.sucios == ()
    assert res.sin_verificar_crc == 1


def test_to_dict_es_serializable_a_json(tmp_path: pathlib.Path) -> None:
    """El dict emitido por ``to_dict()`` es JSON puro y estable para servicio, agente y GUI."""
    limpiar_cache_masterlist_telemetry()
    data_dir = tmp_path / "Data"
    data_dir.mkdir()
    contenido = b"TES4-json-check"
    crc = _crc32_bytes(contenido)
    (data_dir / "Demo.esp").write_bytes(contenido)

    ml = _escribir_masterlist(
        tmp_path / "masterlist.yaml",
        f"""
plugins:
  - name: 'Demo.esp'
    dirty:
      - crc: {crc:#010X}
        util: 'SSEEdit 4.0'
        itm: 5
    tag:
      - 'Relev'
""",
    )

    res = analizar_telemetria_masterlist(
        masterlist_yaml=ml,
        plugins_activos=["demo.esp"],
        game_data_dir=data_dir,
    )
    payload = res.to_dict()
    roundtrip = json.loads(json.dumps(payload))
    assert roundtrip == {
        "plugins_analizados": 1,
        "sucios": [
            {
                "plugin": "Demo.esp",
                "crc": f"0x{crc:08X}",
                "itm": 5,
                "udr": 0,
                "nav": 0,
                "util": "SSEEdit 4.0",
            }
        ],
        "bash_tags": [{"plugin": "Demo.esp", "tags": ["Relev"]}],
        "tags_condicionales_omitidos": 0,
        "sin_verificar_crc": 0,
        "avisos": [],
    }


async def test_servicio_adjunta_masterlist_telemetria_en_sort_exitoso(tmp_path: pathlib.Path) -> None:
    """Integración E2E: ``LootSortingService.sort_load_order`` adjunta ``masterlist_telemetria``."""
    from unittest.mock import AsyncMock, MagicMock

    from sky_claw.app.db.locks import DistributedLockManager
    from sky_claw.app.db.snapshot_manager import FileSnapshotManager
    from sky_claw.local.loot.masterlist_provision import masterlist_path, prelude_path
    from sky_claw.local.loot.parser import LOOTResult
    from sky_claw.local.mo2.load_order import LoadOrderFileResolver
    from sky_claw.local.tools.loot_service import LootSortingService
    from tests._loot_pe import escribir_loot_exe
    from tests._loot_witness import TESTIGO_FRESCO

    limpiar_cache_masterlist_telemetry()
    data_dir = tmp_path / "game" / "Data"
    data_dir.mkdir(parents=True)
    bytes_update = b"TES4-update-sucio-e2e"
    crc_update = _crc32_bytes(bytes_update)
    (data_dir / "Update.esm").write_bytes(bytes_update)

    ml_bytes = (
        f"plugins:\n"
        f"  - name: 'Update.esm'\n"
        f"    dirty:\n"
        f"      - crc: {crc_update:#010X}\n"
        f"        util: 'SSEEdit 4.0.4'\n"
        f"        itm: 92\n"
        f"        udr: 3\n"
        f"    tag:\n"
        f"      - 'Delev'\n"
    ).encode()
    prelude_bytes = b"common:\n  - &x 1\n"

    loot_data = tmp_path / "loot_data"
    loot_data.mkdir()
    masterlist_path(loot_data, "Skyrim Special Edition").parent.mkdir(parents=True, exist_ok=True)
    masterlist_path(loot_data, "Skyrim Special Edition").write_bytes(ml_bytes)
    prelude_path(loot_data).parent.mkdir(parents=True, exist_ok=True)
    prelude_path(loot_data).write_bytes(prelude_bytes)

    lo_dir = tmp_path / "load_order"
    lo_dir.mkdir()
    (lo_dir / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Update.esm\n")

    lock_mgr = DistributedLockManager(tmp_path / "locks.db", default_ttl=5.0, max_retries=2, backoff_base=0.05)
    await lock_mgr.initialize()
    snap_dir = tmp_path / "snapshots"
    snap_dir.mkdir()
    snap_mgr = FileSnapshotManager(snapshot_dir=snap_dir)
    await snap_mgr.initialize()

    try:

        async def _fake_sort(*_args: object, **_kwargs: object) -> LOOTResult:
            ruta_log = str(data_dir.parent).replace("\\", "\\\\")
            (loot_data / "LOOTDebugLog.txt").write_text(
                f'[12:00:00.000000] [info]: Attempting to create a game handle for game type "Skyrim Special Edition" with game path "{ruta_log}"\n',
                encoding="utf-8",
            )
            return LOOTResult(return_code=0, execution_witness=TESTIGO_FRESCO)

        runner = MagicMock()
        runner.sort = AsyncMock(side_effect=_fake_sort)
        runner.loot_data_path = loot_data
        runner.loot_exe = escribir_loot_exe(tmp_path / "LOOT" / "LOOT.exe")
        runner.game = "SkyrimSE"
        runner.game_data_dir = data_dir

        async def _fetch(url: str) -> bytes:
            return ml_bytes if url.endswith("masterlist.yaml") else prelude_bytes

        svc = LootSortingService(
            lock_manager=lock_mgr,
            snapshot_manager=snap_mgr,
            path_resolver=MagicMock(
                get_mo2_instance_data_root=MagicMock(return_value=None),
                get_mo2_mods_path_best_effort=MagicMock(return_value=None),
                get_active_profile=MagicMock(return_value="Default"),
            ),
            loot_runner=runner,
            load_order_resolver=LoadOrderFileResolver(explicit_dir=lo_dir),
            preflight=MagicMock(run=AsyncMock(return_value=MagicMock(blocks_mutations=False)), loot_version=None),
            masterlist_fetcher=_fetch,
        )

        res = await svc.sort_load_order()
        assert res["success"] is True, res
        tel = res["masterlist_telemetria"]
        assert tel["sucios"][0]["plugin"] == "Update.esm"
        assert tel["sucios"][0]["itm"] == 92
        assert tel["sucios"][0]["udr"] == 3
        assert tel["bash_tags"] == [{"plugin": "Update.esm", "tags": ["Delev"]}]
        assert tel["avisos"] == []

        # Fail-open: corrompemos el YAML ya en disco después de provisión y simulamos lectura rota
        with patch(
            "sky_claw.local.loot.masterlist_telemetry._cargar_indice_masterlist",
            side_effect=yaml.YAMLError("yaml corrupto"),
        ):
            res_corrupto = await svc.sort_load_order()
        assert res_corrupto["success"] is True
        assert res_corrupto["outcome"] == "no_change"
        assert res_corrupto["masterlist_telemetria"]["sucios"] == []
        assert len(res_corrupto["masterlist_telemetria"]["avisos"]) == 1

        # Fail-open: un OSError en path_resolver tampoco rompe el sort exitoso
        svc._path_resolver.get_mo2_instance_data_root.side_effect = OSError("permiso denegado")
        res_resolver_error = await svc.sort_load_order()
        assert res_resolver_error["success"] is True
        assert "masterlist_telemetria" not in res_resolver_error

        # Paridad agente (sin path_resolver): usa runner.data_root y runner.mods_dir
        mo2_data = tmp_path / "mo2_agent_data"
        custom_mods = tmp_path / "mo2_agent_custom_mods"
        (mo2_data / "profiles" / "Default").mkdir(parents=True)
        (custom_mods / "ModLimpio").mkdir(parents=True)
        (mo2_data / "profiles" / "Default" / "modlist.txt").write_text("+ModLimpio\n", encoding="utf-8")
        # ModLimpio pisa el Update.esm sucio de Data con una copia limpia
        (custom_mods / "ModLimpio" / "Update.esm").write_bytes(b"TES4-update-limpio-por-mod")
        runner.data_root = mo2_data
        runner.mods_dir = custom_mods
        svc_agente = LootSortingService(
            lock_manager=lock_mgr,
            snapshot_manager=snap_mgr,
            path_resolver=None,
            loot_runner=runner,
            load_order_resolver=LoadOrderFileResolver(explicit_dir=lo_dir),
            preflight=MagicMock(run=AsyncMock(return_value=MagicMock(blocks_mutations=False)), loot_version=None),
            masterlist_fetcher=_fetch,
        )
        res_agente = await svc_agente.sort_load_order()
        assert res_agente["success"] is True
        assert res_agente["masterlist_telemetria"]["sucios"] == []
        assert res_agente["masterlist_telemetria"]["sin_verificar_crc"] == 0
    finally:
        await lock_mgr.close()
