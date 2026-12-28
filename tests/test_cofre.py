"""La tarjeta usa la evidencia durable y comparte el único camino de sellado."""

from __future__ import annotations

import ast
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from sky_claw.app import cofre
from sky_claw.app.comms.golden_master_hitl import ObjetivoTransicionGoldenMaster
from sky_claw.local.frozen_runtime.autorizacion_hitl_transicion import EstadoDurable
from sky_claw.local.frozen_runtime.effective_runtime.models import (
    DesiredRuntime,
    Mo2InstanceIdentityObservation,
    Mo2InstanceIdentityState,
    Mo2RegistryState,
)


@pytest.fixture
def tarjeta(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text('skyrim_path = "E:/mi-skyrim"\n', encoding="utf-8")
    objetivo = ObjetivoTransicionGoldenMaster(tmp_path / "cofre", tmp_path, "guardada", config_path=config)
    (tmp_path / "modorganizer.ini").write_text("[General]\ngamePath=E:/mi-skyrim\n", encoding="utf-8")
    telegram = SimpleNamespace(
        cerrado=False,
        cofre_disponible=True,
        tiene_solicitud_abierta=False,
        trabajando=False,
        desenlace_cofre="",
        solicitar_desde_cofre=AsyncMock(),
    )
    diagnostico = SimpleNamespace(estado=EstadoDurable.LIMPIO, transicion_en_curso="pendiente")
    monkeypatch.setattr(cofre, "diagnosticar_estado_durable", lambda _: diagnostico)
    monkeypatch.setattr(cofre, "_version_steam", lambda _: "1.7.104.0")
    monkeypatch.setattr(cofre, "desired_runtime_from_storage", lambda *args, **kwargs: DesiredRuntime())
    return objetivo, telegram, diagnostico, cofre.ControladorCofre(lambda: objetivo, lambda: telegram, lambda: None)


async def test_steam_actualiza_y_el_cofre_sigue_verificado(tarjeta, monkeypatch):
    objetivo, telegram, _, controlador = tarjeta
    monkeypatch.setattr(
        cofre,
        "desired_runtime_from_storage",
        lambda *args, **kwargs: DesiredRuntime(clone_id="guardada", clone_root=Path("E:/mi-skyrim")),
    )
    monkeypatch.setattr(cofre, "_version_copia", lambda *args: "1.6.1170.0")
    evaluar = Mock(return_value=SimpleNamespace(effective_path="E:/mi-skyrim", authorizes_activation=True))
    monkeypatch.setattr(cofre, "assess_effective_runtime", evaluar)

    visual = await controlador.estado()

    assert visual.estado == "Cofre sellado"
    assert visual.version_cofre == "1.6.1170.0"
    assert visual.version_steam == "1.7.104.0"
    assert visual.steam_actualizado is True
    assert visual.ruta_mo2 == "E:/mi-skyrim"
    assert visual.ruta_copia == str(Path("E:/mi-skyrim"))
    assert evaluar.call_args.kwargs["config_skyrim_path"] == "E:/mi-skyrim"
    assert visual.acciones == ("abrir", "verificar")
    telegram.solicitar_desde_cofre.assert_not_awaited()


@pytest.mark.parametrize(
    ("estado", "accion"),
    [
        (EstadoDurable.REANUDABLE, "reanudar"),
        (EstadoDurable.PENDIENTE_RECUPERABLE, "completar"),
        (EstadoDurable.REQUIERE_DUENO, None),
        ("estado-desconocido", None),
    ],
)
async def test_corte_expone_solo_la_recuperacion_del_registro(tarjeta, monkeypatch, estado, accion):
    _, telegram, diagnostico, controlador = tarjeta
    diagnostico.estado = estado
    monkeypatch.setattr(cofre, "_version_copia", lambda *args: "1.6.1170.0")

    visual = await controlador.estado()
    assert visual.acciones == ((accion,) if accion else ())
    await controlador.solicitar("sellar")
    telegram.solicitar_desde_cofre.assert_not_awaited()
    if accion is not None:
        await controlador.solicitar(accion)
        telegram.solicitar_desde_cofre.assert_awaited_once_with(accion)


async def test_sellar_solo_tras_verificar_copia_y_evidencia(tarjeta, monkeypatch):
    objetivo, telegram, _, controlador = tarjeta
    verificar = Mock(return_value=None)
    evidencia = Mock()
    monkeypatch.setattr(cofre, "_version_copia", verificar)
    monkeypatch.setattr(cofre, "derivar_evidencia_transicion", evidencia)

    assert "sellar" not in (await controlador.estado()).acciones
    await controlador.solicitar("sellar")
    evidencia.assert_not_called()
    telegram.solicitar_desde_cofre.assert_not_called()

    verificar.return_value = "1.6.1170.0"
    assert "sellar" in (await controlador.estado()).acciones
    await controlador.solicitar("sellar")
    evidencia.assert_called_once_with(**objetivo.to_sesion_kwargs())
    telegram.solicitar_desde_cofre.assert_awaited_once()
    assert telegram.solicitar_desde_cofre.await_args.args == ("sellar",)
    assert telegram.solicitar_desde_cofre.await_args.kwargs["lecturas"] is not None


def _identidad_mo2(monkeypatch, estado: Mo2InstanceIdentityState) -> None:
    monkeypatch.setattr(
        cofre,
        "probe_mo2_instance_identity",
        lambda ruta, **_: Mo2InstanceIdentityObservation(estado, str(ruta), Mo2RegistryState.OBSERVED),
    )


@pytest.mark.parametrize("origen", ["manual", "steam", "ausente"])
async def test_configurar_cofre_solo_guarda_rutas_admitidas_y_no_provisiona(tarjeta, tmp_path, monkeypatch, origen):
    _, telegram, _, _ = tarjeta
    carpetas = {}
    for campo in ("copia_skyrim", "carpeta_cofre", "carpeta_arranque", "carpeta_steam", "instancia_mo2"):
        carpetas[campo] = tmp_path / campo
        carpetas[campo].mkdir()
    ini = carpetas["instancia_mo2"] / "modorganizer.ini"
    ruta_mo2 = carpetas["carpeta_steam"] if origen == "steam" else tmp_path / "juego-manual"
    if origen == "manual":
        ruta_mo2.mkdir()
        (ruta_mo2 / "SkyrimSE.exe").write_bytes(b"")
    ini.write_text(f"[General]\ngamePath={ruta_mo2.as_posix()}\n", encoding="utf-8")
    monkeypatch.setattr(cofre, "discover_managed_source", lambda **kwargs: SimpleNamespace(source=True))
    _identidad_mo2(monkeypatch, Mo2InstanceIdentityState.ACTIVE_GLOBAL)
    validar = Mock()
    monkeypatch.setattr(
        cofre, "resolver_preparacion_cofre", lambda objetivo: SimpleNamespace(validar_configuracion=validar)
    )
    guardar = AsyncMock()
    controlador = cofre.ControladorCofre(lambda: None, lambda: telegram, configurar=guardar)

    assert (await controlador.estado()).puede_configurar
    mensaje = await controlador.configurar(**{campo: str(ruta) for campo, ruta in carpetas.items()})
    if origen != "manual":
        assert "un MO2 que ya use una carpeta separada de Steam" in mensaje
        guardar.assert_not_awaited()
        validar.assert_not_called()
        assert not tuple(carpetas["carpeta_cofre"].iterdir())
        assert not tuple(carpetas["carpeta_arranque"].iterdir())
        telegram.solicitar_desde_cofre.assert_not_awaited()
        return

    validar.assert_called_once_with()
    guardar.assert_awaited_once()
    datos = guardar.await_args.args[0]
    assert Path(datos["storage_root"]).parent == carpetas["carpeta_cofre"]
    assert Path(datos["clone_parent"]) == carpetas["carpeta_arranque"]
    assert Path(datos["outgoing_manual_runtime_root"]) == ruta_mo2
    assert not tuple(carpetas["carpeta_cofre"].iterdir())
    assert not tuple(carpetas["carpeta_arranque"].iterdir())
    telegram.solicitar_desde_cofre.assert_not_awaited()


@pytest.mark.parametrize(
    "identidad", [e for e in Mo2InstanceIdentityState if e is not Mo2InstanceIdentityState.ACTIVE_GLOBAL]
)
async def test_configurar_rechaza_el_mo2_que_el_sellado_no_admitiria(tmp_path, monkeypatch, identidad):
    """Sellar exige la instancia global activa: enterarse ahí es después de copiar Skyrim dos veces."""
    carpetas = {}
    for campo in ("copia_skyrim", "carpeta_cofre", "carpeta_arranque", "carpeta_steam", "instancia_mo2"):
        carpetas[campo] = tmp_path / campo
        carpetas[campo].mkdir()
    juego = tmp_path / "juego-manual"
    juego.mkdir()
    (juego / "SkyrimSE.exe").write_bytes(b"")
    (carpetas["instancia_mo2"] / "modorganizer.ini").write_text(
        f"[General]\ngamePath={juego.as_posix()}\n", encoding="utf-8"
    )
    monkeypatch.setattr(cofre, "discover_managed_source", lambda **kwargs: SimpleNamespace(source=True))
    monkeypatch.setattr(
        cofre, "resolver_preparacion_cofre", lambda objetivo: SimpleNamespace(validar_configuracion=Mock())
    )
    monkeypatch.setattr(
        cofre,
        "probe_mo2_instance_identity",
        lambda ruta, **_: Mo2InstanceIdentityObservation(identidad, str(ruta), Mo2RegistryState.OBSERVED),
        raising=False,
    )
    guardar = AsyncMock()
    controlador = cofre.ControladorCofre(lambda: None, lambda: None, configurar=guardar)

    mensaje = await controlador.configurar(**{campo: str(ruta) for campo, ruta in carpetas.items()})

    guardar.assert_not_awaited()
    assert "instancia global" in mensaje


@pytest.mark.parametrize("defecto", ["alias", "enlace", "sin-juego", "contiene-arranque"])
async def test_configurar_rechaza_un_skyrim_de_mo2_que_el_sellado_no_admitiria(tmp_path, monkeypatch, defecto):
    """El sellado mira la ruta tal como está escrita en MO2, no la que resulta de resolverla."""
    juego = tmp_path / ("JUEGO~1" if defecto == "alias" else "juego-manual")
    juego.mkdir()
    if defecto != "sin-juego":
        (juego / "SkyrimSE.exe").write_bytes(b"")
    carpetas = {}
    for campo in ("copia_skyrim", "carpeta_cofre", "carpeta_arranque", "carpeta_steam", "instancia_mo2"):
        carpetas[campo] = (
            juego if defecto == "contiene-arranque" and campo == "carpeta_arranque" else tmp_path
        ) / campo
        carpetas[campo].mkdir()
    if defecto == "enlace":
        monkeypatch.setattr(
            cofre, "descripcion_de_enlace", lambda ruta: "junction" if ruta == juego else None, raising=False
        )
    (carpetas["instancia_mo2"] / "modorganizer.ini").write_text(
        f"[General]\ngamePath={juego.as_posix()}\n", encoding="utf-8"
    )
    monkeypatch.setattr(cofre, "discover_managed_source", lambda **kwargs: SimpleNamespace(source=True))
    monkeypatch.setattr(
        cofre, "resolver_preparacion_cofre", lambda objetivo: SimpleNamespace(validar_configuracion=Mock())
    )
    _identidad_mo2(monkeypatch, Mo2InstanceIdentityState.ACTIVE_GLOBAL)
    guardar = AsyncMock()
    controlador = cofre.ControladorCofre(lambda: None, lambda: None, configurar=guardar)

    mensaje = await controlador.configurar(**{campo: str(ruta) for campo, ruta in carpetas.items()})

    guardar.assert_not_awaited()
    assert "Skyrim que usa MO2" in mensaje


@pytest.mark.parametrize(
    ("ini", "config", "se_ofrece"),
    [("viejo", "viejo", False), ("nuevo", "viejo", False), ("viejo", "nuevo", False), ("nuevo", "nuevo", True)],
)
async def test_completar_solo_se_ofrece_si_ya_se_escribieron_las_rutas(tarjeta, tmp_path, ini, config, se_ofrece):
    """El motor no escribe las rutas que faltan: con alguna en el origen, completar siempre falla."""
    objetivo, telegram, diagnostico, _ = tarjeta
    objetivo = replace(objetivo, outgoing_manual_runtime_root=Path("E:/viejo"))
    diagnostico.estado = EstadoDurable.PENDIENTE_RECUPERABLE
    (tmp_path / "modorganizer.ini").write_text(f"[General]\ngamePath=E:/{ini}\n", encoding="utf-8")
    objetivo.config_path.write_text(f'skyrim_path = "E:/{config}"\n', encoding="utf-8")

    visual = await cofre.ControladorCofre(lambda: objetivo, lambda: telegram, lambda: None).estado()

    assert visual.estado == "Sellado interrumpido"
    assert visual.acciones == (("completar",) if se_ofrece else ())
    assert ("12.6" in visual.detalle) is not se_ofrece


async def test_un_registro_cortado_muestra_que_archivo_apartar(tarjeta, tmp_path):
    from sky_claw.local.frozen_runtime.cofre_preparacion import RegistroInterrumpidoError

    objetivo, telegram, _, _ = tarjeta
    registro = tmp_path / "referencia.json"
    preparacion = SimpleNamespace(siguiente_paso=Mock(side_effect=RegistroInterrumpidoError(registro)))
    controlador = cofre.ControladorCofre(lambda: objetivo, lambda: telegram, lambda: preparacion)

    visual = await controlador.estado()

    assert visual.estado == "Registro incompleto"
    assert str(registro) in visual.detalle
    assert visual.acciones == ()


async def test_la_configuracion_guardada_actualiza_el_coordinador_y_sobrevive_al_reinicio(tmp_path, monkeypatch):
    from sky_claw import app_context
    from sky_claw.config import Config

    monkeypatch.setenv("SKYCLAW_ISOLATED", "1")
    config_path = tmp_path / "config.toml"
    config_path.write_text('skyrim_path = "E:/mi-skyrim"\n', encoding="utf-8")
    ctx = SimpleNamespace(
        _full_start_committed=True,
        _stopping=False,
        config_path=config_path,
        _golden_master_objetivo=None,
        sender=object(),
        operator_chat_id=100,
    )
    asegurar = AsyncMock()
    monkeypatch.setattr(app_context, "asegurar_coordinador_golden_master", asegurar)
    opciones = {
        "storage_root": str(tmp_path / "cofre"),
        "mo2_instance_dir": str(tmp_path / "instancia"),
        "managed_source_root": "E:/mi-skyrim",
        "clone_id": "guardada",
        "stock_reference_file": str(tmp_path / "referencia.json"),
        "clone_parent": str(tmp_path / "arranque"),
    }

    with pytest.raises(cofre.ConfiguracionCofreError, match="Skyrim configurado"):
        await app_context.AppContext._configurar_cofre(ctx, {**opciones, "managed_source_root": "E:/otra-copia"})
    assert "golden_master" not in Config(config_path).as_dict
    asegurar.assert_not_awaited()
    await app_context.AppContext._configurar_cofre(ctx, opciones)

    recargada = Config(config_path)
    assert recargada.as_dict["golden_master"] == opciones
    assert recargada.skyrim_path == "E:/mi-skyrim"
    assert ctx._golden_master_objetivo.clone_parent == tmp_path / "arranque"
    asegurar.assert_awaited_once_with(
        ctx, sender=ctx.sender, authorized_user_id=100, local_cfg={"golden_master": opciones}
    )


@pytest.mark.parametrize("existe", [False, True])
async def test_la_preparacion_arranca_sobre_disco_nuevo(tmp_path, monkeypatch, existe):
    objetivo = ObjetivoTransicionGoldenMaster(tmp_path / "cofre-nuevo", tmp_path, "guardada")
    if existe:
        objetivo.storage_root.mkdir()
    monkeypatch.setattr(cofre, "_version_steam", lambda objetivo: None)
    coordinador = SimpleNamespace(
        cofre_disponible=True,
        tiene_solicitud_abierta=False,
        trabajando=False,
        desenlace_cofre="",
        solicitar_desde_cofre=AsyncMock(),
    )
    preparacion = SimpleNamespace(siguiente_paso=lambda: "A3")
    controlador = cofre.ControladorCofre(lambda: objetivo, lambda: coordinador, lambda: preparacion)
    visual = await controlador.estado()
    assert visual.acciones == ("preparar",)
    assert "Comprobar tu copia" in visual.detalle
    coordinador.solicitar_desde_cofre.assert_not_called()


def test_las_superficies_comparten_el_unico_constructor_y_mutador_a5():
    raiz = Path(__file__).resolve().parents[1] / "sky_claw"
    encontrados = {"SesionTransicionGoldenMaster": set(), "ejecutar_transicion_binder": set()}
    for archivo in raiz.rglob("*.py"):
        codigo = archivo.read_text(encoding="utf-8-sig")
        if not any(nombre in codigo for nombre in encontrados):
            continue
        arbol = ast.parse(codigo)
        alias = {
            nombre.asname or nombre.name: nombre.name
            for nodo in ast.walk(arbol)
            if isinstance(nodo, ast.ImportFrom)
            for nombre in nodo.names
            if nombre.name in encontrados
        }
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.Call):
                continue
            funcion = nodo.func
            if isinstance(funcion, ast.Name):
                nombre = alias.get(funcion.id, funcion.id)
            elif isinstance(funcion, ast.Attribute):
                nombre = funcion.attr
            else:
                continue
            if nombre in encontrados:
                encontrados[nombre].add(archivo.relative_to(raiz).as_posix())

    assert encontrados == {
        "SesionTransicionGoldenMaster": {"app/comms/golden_master_hitl.py"},
        "ejecutar_transicion_binder": {"local/frozen_runtime/autorizacion_hitl_transicion.py"},
    }
