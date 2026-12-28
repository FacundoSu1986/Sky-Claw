"""Lectura de perfil frente al puente. Los plugins y el organizador son sintéticos."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from sky_claw.local.mo2 import wb315_externo as externo
from sky_claw.local.mo2 import wb315_perfil, wb315_vista
from sky_claw.local.mo2.vfs_broker import VfsBrokerError
from tests.test_wb315_externo import _ensayo, _inventario, _perfil
from tests.test_wb315_vista_activa import consultar_en_qt, simular
from tests.test_wb315_vista_broker import instancia


def componentes(tmp_path, monkeypatch):
    _, aux = _ensayo(tmp_path, monkeypatch)
    mo, juego, perfil = _perfil(tmp_path, monkeypatch)
    plugins = wb315_perfil.leer_orden(mo / "profiles" / perfil)
    orden = {n.lower(): i for i, n in enumerate(plugins.activos)}
    orden.update({n.lower(): -1 for n in plugins.inactivos})
    archivos = {
        n: str(e.archivo) for n, e in wb315_vista.resolver(mo, juego / "Data", perfil=perfil, solo_wb315=True).items()
    }
    return aux, mo, juego, perfil, archivos, orden


async def test_dos_lecturas_de_qt_y_disco_solo_acreditan_una_coincidencia(tmp_path, monkeypatch):
    aux, mo, juego, perfil, archivos, orden = componentes(tmp_path, monkeypatch)
    antes = [_inventario(p) for p in (mo, juego, aux)]
    org = simular(mo, juego, perfil, archivos, orden)
    async with instancia(tmp_path, mo) as (broker, (leer, enviar, _)):

        async def responder():
            lotes = []
            for _ in range(2):
                pregunta = await leer()
                assert broker.trabajo_en_curso and pregunta["type"] == "health"
                vista = pregunta["wb315"]
                assert vista["perfil"] == perfil and [r.lower() for r in vista["rutas"]] == sorted(archivos)
                lotes.append(vista["id"])
                await enviar(consultar_en_qt(mo, org, pregunta))
            assert len(set(lotes)) == 2

        peer = asyncio.create_task(responder())
        lectura = await externo.contrastar_sesion(broker, aux, mo, juego, perfil)
        await peer
        assert lectura.diagnostico == externo.inspeccionar(mo, juego, perfil)
        assert lectura.cotejos == 2 and lectura.puede_construir is False
        assert lectura.diagnostico.sesion_acreditada is False
        assert not broker.trabajo_en_curso and not broker._pending
    assert [_inventario(p) for p in (mo, juego, aux)] == antes


@pytest.mark.parametrize(
    "caso",
    [
        "orden",
        "inactivo",
        "ganador",
        "modlist",
        "plugins",
        "declaracion",
        "ini",
        "perfil",
        "auxiliar",
        "version",
        "conexion",
        "disco",
        "mod_ajeno",
        "inicial",
        "rechazo",
    ],
)
async def test_rechaza_cambio_entre_pasadas_o_desacuerdo_del_organizador(tmp_path, monkeypatch, caso):
    aux, mo, juego, perfil, archivos, orden = componentes(tmp_path, monkeypatch)
    org = simular(mo, juego, perfil, archivos, orden)
    llamadas = []
    async with instancia(tmp_path, mo) as (broker, (leer, enviar, _)):

        async def atender():
            while True:
                pregunta = await leer()
                llamadas.append(pregunta["wb315"]["id"])
                assert len(llamadas) <= 2
                if caso == "inicial":
                    archivos["norte.esp"] = str(mo / "mods/Menor/Norte.esp")
                if len(llamadas) == 2:
                    if caso == "ganador":
                        archivos["norte.esp"] = str(mo / "mods/Menor/Norte.esp")
                    if caso == "orden":
                        orden["norte.esp"], orden["sur.esp"] = orden["sur.esp"], orden["norte.esp"]
                    if caso == "inactivo":
                        orden["testigo.esp"] = 12
                    if caso == "perfil":
                        org.profileName = lambda: "otro"
                    if caso == "modlist":
                        with (mo / "profiles" / perfil / "modlist.txt").open("ab") as f:
                            f.write(b"# modlist distinta\n")
                    if caso == "plugins":
                        with (mo / "profiles" / perfil / "plugins.txt").open("ab") as f:
                            f.write(b"# otro\n")
                    if caso == "declaracion":
                        with (juego / "Skyrim.ccc").open("ab") as f:
                            f.write(b"\r\n")
                    if caso == "ini":
                        (mo / "profiles" / perfil / "Skyrim.ini").write_bytes(b"[General]\nsLanguage=ENGLISH\n")
                    if caso == "auxiliar":
                        (aux / "_internal/biblioteca").write_bytes(b"cambio")
                    if caso == "version":
                        (mo / "ModOrganizer.exe").write_bytes(b"cambio")
                    if caso == "conexion":
                        broker._bridge_connect_count += 1
                    if caso == "disco":
                        (mo / "mods/Mayor/Testigo.esp").write_bytes(b"entrada distinta")
                    if caso == "mod_ajeno":
                        (mo / "overwrite/archivo").write_bytes(b"ajeno")
                    if caso == "rechazo":
                        org.managedGame = lambda: None
                await enviar(consultar_en_qt(mo, org, pregunta))
                if caso == "inicial" or len(llamadas) == 2:
                    return

        peer = asyncio.create_task(atender())
        with pytest.raises((ValueError, VfsBrokerError)):
            await externo.contrastar_sesion(broker, aux, mo, juego, perfil)
        await peer
        assert len(llamadas) == (1 if caso == "inicial" else 2)
        assert not broker.trabajo_en_curso and broker.quarantine_reason is None


def test_cli_sesion_debe_ser_explicita_y_con_datos_completos(tmp_path, monkeypatch, capsys):
    aux, mo, juego, perfil, _, _ = componentes(tmp_path, monkeypatch)
    llamada = AsyncMock(side_effect=VfsBrokerError("mensaje no exportable"))
    monkeypatch.setattr(externo, "_consulta_independiente", llamada)
    base = ["--auxiliar", str(aux)]
    with pytest.raises(SystemExit) as error:
        externo.main([*base, "--sesion"])
    assert error.value.code == 2
    args = [*base, "--mo2", str(mo), "--juego", str(juego), "--perfil", perfil]
    assert externo.main(args) == 0
    llamada.assert_not_awaited()
    capsys.readouterr()
    assert externo.main([*args, "--sesion"]) == 1
    respuesta = capsys.readouterr()
    llamada.assert_awaited_once_with(aux, mo, juego, perfil)
    assert (
        "puente" in respuesta.err
        and str(tmp_path) not in respuesta.err
        and "mensaje no exportable" not in respuesta.err
    )
    assert "Vista contrastada" not in respuesta.out


def test_cli_anuncia_solo_vista_y_mantiene_pendiente_loot(tmp_path, monkeypatch, capsys):
    aux, mo, juego, perfil, _, _ = componentes(tmp_path, monkeypatch)
    llamada = AsyncMock(return_value=Mock(diagnostico=externo.inspeccionar(mo, juego, perfil)))
    monkeypatch.setattr(externo, "_consulta_independiente", llamada)
    assert (
        externo.main(["--auxiliar", str(aux), "--mo2", str(mo), "--juego", str(juego), "--perfil", perfil, "--sesion"])
        == 0
    )
    texto = capsys.readouterr().out
    assert "Vista contrastada" in texto and "LOOT" in texto and "autorización" in texto
    assert str(tmp_path) not in texto


@pytest.mark.parametrize("sesion", [False, True])
def test_cli_error_en_nombre_del_mod_no_revela_el_perfil(tmp_path, monkeypatch, capsys, sesion):
    aux, mo, juego, perfil, _, _ = componentes(tmp_path, monkeypatch)
    (mo / "profiles" / perfil / "modlist.txt").write_bytes(b"+Privado/Nombre\n")
    args = ["--auxiliar", str(aux), "--mo2", str(mo), "--juego", str(juego), "--perfil", perfil]
    assert externo.main([*args, *(["--sesion"] if sesion else [])]) == 1
    salida = capsys.readouterr()
    assert "Diagnóstico incompleto" in salida.err and "Privado" not in salida.err and str(mo) not in salida.err


@pytest.mark.parametrize("variante", ["ausente", "laboratorio", "otra_instancia", "descriptor", "bundle", "solapado"])
async def test_la_consulta_independiente_no_crea_un_broker_para_un_puente_incompatible(tmp_path, monkeypatch, variante):
    import json

    from sky_claw.config import Config
    from sky_claw.local.mo2.bridge_bundle import digest_del_bundle_del_producto
    from sky_claw.local.mo2.vfs_broker import vfs_instance_id

    aux, mo, juego, perfil, _, _ = componentes(tmp_path, monkeypatch)
    estado = tmp_path / "privado" if variante != "solapado" else juego
    monkeypatch.setattr(Config, "DEFAULT_CONFIG_DIR", estado)
    ident = vfs_instance_id(mo)
    cfg = {
        "protocol_version": 1,
        "worker_executable": str(tmp_path / "App.exe"),
        "worker_prefix": ["--vfs-worker"],
        "instance_id": ident,
        "bundle_digest": digest_del_bundle_del_producto(),
        "descriptor_path": str(estado / "vfs_bridge" / ident / (ident + ".json")),
    }
    if variante == "laboratorio":
        cfg["stock_launch"] = "sesion"
    if variante == "otra_instancia":
        cfg["instance_id"] = "otra"
    if variante == "descriptor":
        cfg["descriptor_path"] = str(tmp_path / "otro")
    if variante == "bundle":
        cfg["bundle_digest"] = "0" * 64
    if variante != "ausente":
        ficha = mo / "plugins/skyclaw_bridge/bridge_config.json"
        ficha.parent.mkdir(parents=True)
        ficha.write_text(json.dumps(cfg), encoding="utf8")
    previo = _inventario(tmp_path)
    with pytest.raises(externo.DiagnosticoIncompletoError):
        await externo._consulta_independiente(aux, mo, juego, perfil)
    assert _inventario(tmp_path) == previo


@pytest.mark.parametrize("caso", ["normal", "cancelacion", "fallo", "ocupado"])
async def test_la_consulta_independiente_solo_adquiere_y_devuelve_su_propio_broker(tmp_path, monkeypatch, caso):
    from sky_claw.config import Config
    from sky_claw.local.mo2 import vfs_broker
    from sky_claw.local.mo2.bridge_installer import MO2BridgeInstaller
    from sky_claw.local.mo2.vfs_broker import vfs_instance_id
    from tests.test_wb315_vista_broker import conexion

    aux, mo, juego, perfil, archivos, orden = componentes(tmp_path, monkeypatch)
    estado = tmp_path / "estado"
    monkeypatch.setattr(Config, "DEFAULT_CONFIG_DIR", estado)
    ident = vfs_instance_id(mo)
    directorio = estado / "vfs_bridge" / ident
    descriptor = directorio / (ident + ".json")
    app = tmp_path / "AppDePrueba.exe"
    app.write_bytes(b"no se ejecuta")
    MO2BridgeInstaller(hardener=Mock()).install(
        mo2_root=mo,
        worker_executable=app,
        worker_prefix=["--vfs-worker"],
        descriptor_path=descriptor,
        instance_id=ident,
    )
    antes = [_inventario(p) for p in (mo, juego, aux)]
    org = simular(mo, juego, perfil, archivos, orden)
    activo = asyncio.Event()
    ultimo = []
    cierres = []

    class DePrueba(vfs_broker.VfsExecutionBroker):
        def __init__(self, **opciones):
            # La instancia debe ser la misma que usa el instalador. Nunca una carpeta alternativa.
            assert opciones == {"instance_id": ident, "mo2_root": mo, "state_dir": directorio}
            super().__init__(descriptor_hardener=Mock(), **opciones)

        async def start(self):
            await super().start()
            ultimo.append(self)
            activo.set()

        async def close(self):
            cierres.append(self)
            await super().close()

    monkeypatch.setattr(vfs_broker, "VfsExecutionBroker", DePrueba)
    if caso == "ocupado":
        otro = DePrueba(instance_id=ident, state_dir=directorio, mo2_root=mo)
        await otro.start()
        try:
            with pytest.raises(VfsBrokerError):
                await externo._consulta_independiente(aux, mo, juego, perfil)
            assert descriptor.is_file() and not cierres and ultimo == [otro]
        finally:
            await otro.close()
        return

    tarea = asyncio.create_task(externo._consulta_independiente(aux, mo, juego, perfil))
    try:
        await asyncio.wait_for(activo.wait(), timeout=5)
        assert descriptor.is_file()
        async with conexion(ultimo[0]) as (leer, enviar, _):
            primera = await leer()
            if caso == "cancelacion":
                tarea.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await tarea
            elif caso == "fallo":
                await enviar(consultar_en_qt(mo, org, primera, estado="otro"))
                with pytest.raises(VfsBrokerError):
                    await tarea
            else:
                await enviar(consultar_en_qt(mo, org, primera))
                await enviar(consultar_en_qt(mo, org, await leer()))
                assert (await tarea).puede_construir is False
    finally:
        if not tarea.done():
            tarea.cancel()
            await asyncio.gather(tarea, return_exceptions=True)
    assert len(cierres) == 1 and cierres == ultimo and not descriptor.exists()
    assert not ultimo[0].trabajo_en_curso and not list(directorio.glob("*.lock"))
    assert [_inventario(p) for p in (mo, juego, aux)] == antes
