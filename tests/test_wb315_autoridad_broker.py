"""La sesión compartida vive hasta el cierre del propietario. Sin lanzar ningún ejecutable."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from sky_claw.local.mo2.vfs_broker import VfsBrokerError, VfsExecutionBroker


def _crear(ruta, hardener=lambda p: None):
    return VfsExecutionBroker(instance_id="wb", state_dir=ruta, descriptor_hardener=hardener)


@pytest.mark.parametrize("salida", ["normal", "rechazo", "cancelada"])
async def test_ownership_prestado_no_cierra_el_broker_de_la_aplicacion(tmp_path, salida):
    from contextlib import nullcontext

    b = _crear(tmp_path)
    await b.start()
    descriptor = b.descriptor_path.read_bytes()
    try:
        with {"rechazo": pytest.raises(ValueError), "cancelada": pytest.raises(asyncio.CancelledError)}.get(
            salida, nullcontext()
        ):
            async with b.hold_instance_ownership():
                b.assert_instance_owned()
                if salida == "rechazo":
                    raise ValueError("recibo incompleto")
                if salida == "cancelada":
                    raise asyncio.CancelledError()
        assert b.descriptor_path.read_bytes() == descriptor
        b.assert_instance_owned()
        assert b._precondiciones(*_loot()) is not None
    finally:
        await b.close()
    assert not b.descriptor_path.exists() and not b._instance_lock_path.exists()


def _loot():
    return (
        SimpleNamespace(instance_id="wb", profile="LAB", expected_fingerprint="0" * 64, tool_id="loot_sort"),
        SimpleNamespace(profile="LAB", profile_fingerprint="0" * 64),
    )


@pytest.mark.parametrize("etapa", ["marcador", "reemplazo", "corte", "cuarentena-previa"])
async def test_reclamo_interrumpido_no_pierde_el_veto_de_la_instancia(tmp_path, monkeypatch, etapa):
    old = tmp_path / ".wb.lock"
    marker = tmp_path / ".wb.quarantine"
    old.write_text(json.dumps({"pid": 99999999, "session_id": "anterior", "create_time": 0}))
    previa = b'{"reason":"cuarentena anterior","job_id":"anterior"}'
    if etapa == "cuarentena-previa":
        marker.write_bytes(previa)

    def permisos(p):
        if (p == old and etapa in {"reemplazo", "cuarentena-previa"}) or (
            etapa == "marcador" and "quarantine" in p.name
        ):
            raise OSError("ACL inyectada")

    primero = _crear(tmp_path, permisos)
    monkeypatch.setattr(primero, "_instance_lock_owner_alive", lambda: False)
    unlink = type(old).unlink

    def corte(path, *a, **kw):
        unlink(path, *a, **kw)
        if path == old:
            raise OSError("corte tras retirar el huérfano")

    try:
        with monkeypatch.context() as local:
            if etapa == "corte":
                local.setattr(type(old), "unlink", corte)
            with pytest.raises(OSError):
                await primero.start()
    finally:
        await primero.close()
    assert old.exists() or marker.exists()
    if etapa == "cuarentena-previa":
        assert marker.read_bytes() == previa
    segundo = _crear(tmp_path)
    try:
        await segundo.start()
        assert segundo.quarantine_reason
        with pytest.raises(VfsBrokerError):
            segundo._precondiciones(*_loot())
    finally:
        await segundo.close()


@pytest.mark.parametrize("cierre", ["normal", "error", "aplicacion", "concurrente"])
async def test_prestamo_para_construir_restituye_solo_la_sesion_del_propietario(tmp_path, cierre):
    from contextlib import nullcontext

    b = _crear(tmp_path)
    await b.start()
    continuar = asyncio.Event()

    async def apagar():
        await continuar.wait()
        if cierre == "aplicacion":
            await b.close()

    externo = asyncio.create_task(apagar())
    try:
        with pytest.raises(ValueError, match="informe") if cierre == "error" else nullcontext():
            async with b.prestamo_etapa6(construir=True):
                async with b.hold_instance_ownership():
                    assert b._precondiciones(*_loot())
                    if cierre == "concurrente":

                        async def intruso():
                            with pytest.raises(VfsBrokerError):
                                b._precondiciones(*_loot())

                        await asyncio.create_task(intruso())
                    await b.close()
                    b.assert_instance_owned()
                    assert not b.descriptor_path.exists()
                assert not b._instance_lock_path.exists()
                if cierre == "error":
                    raise ValueError("informe no persistido")
                continuar.set()
                await externo
        if cierre == "aplicacion":
            assert not b.descriptor_path.exists() and not b._instance_lock_path.exists()
        else:
            assert b._precondiciones(*_loot())
            b.assert_instance_owned()
            assert b.descriptor_path.is_file()
    finally:
        continuar.set()
        await externo
        await b.close()


@pytest.mark.parametrize("construir", [True, False])
async def test_no_se_presta_el_broker_con_un_trabajo_ajeno_en_vuelo(tmp_path, construir):
    b = _crear(tmp_path)
    await b.start()
    try:
        async with b._instance_lock:
            with pytest.raises(VfsBrokerError):
                async with b.prestamo_etapa6(construir=construir):
                    pytest.fail("Una sesión activa prohíbe el préstamo")
        assert b._precondiciones(*_loot())
        assert b.descriptor_path.is_file()
    finally:
        await b.close()
