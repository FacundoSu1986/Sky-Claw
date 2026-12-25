"""``toggle_mod`` pregunta siempre, y solo por un cambio que de verdad va a hacer.

Propiedad: *el agente LLM no activa ni desactiva un mod sin ``APPROVED``*. El conjunto de tools que preguntan, el
rechazo sin guard y «Modo local» los cubre ``tests/test_aprobacion_corridas_agente.py`` para toda la familia. Acá va
lo propio de esta tool, sobre un ``modlist.txt`` real: qué lee el operador, cuándo no hay nada que preguntar y qué
pasa si el perfil cambia mientras espera.
"""

from __future__ import annotations

import json
import pathlib
from collections.abc import Callable
from typing import Any

import pytest

from sky_claw.app.agent.tools import AsyncToolRegistry
from sky_claw.app.security.hitl import Decision
from sky_claw.app.security.path_validator import PathValidator
from sky_claw.local.mo2.candado_de_mods import SIN_CANDADO
from sky_claw.local.mo2.vfs import MO2Controller
from tests._candado_libre import GestorQueConcede

PERFIL = "Mi perfil"
INICIAL = "+SkyUI\n-Otro Mod\n"


class _Guard:
    """Contesta con una decisión fija y, si se le pide, cambia algo mientras el operador «lee»."""

    def __init__(self, decision: Decision = Decision.APPROVED, *, mientras: Callable[[], Any] = lambda: None) -> None:
        self.decision = decision
        self.mientras = mientras
        self.pedidos: list[dict[str, Any]] = []

    async def request_approval(self, **kwargs: Any) -> Decision:
        self.pedidos.append(kwargs)
        self.mientras()
        return self.decision


@pytest.fixture
def modlist(tmp_path: pathlib.Path) -> pathlib.Path:
    ruta = tmp_path / "mo2" / "profiles" / PERFIL / "modlist.txt"
    ruta.parent.mkdir(parents=True)
    (tmp_path / "mo2" / "mods" / "SkyUI").mkdir(parents=True)
    ruta.write_text(INICIAL, encoding="utf-8")
    return ruta


async def _pedir(
    modlist: pathlib.Path, guard: Any, mod_name: str, enable: bool, *, candados: Any = "concede"
) -> dict[str, Any]:
    raiz = modlist.parents[2]
    registry = AsyncToolRegistry(
        registry=None,  # type: ignore[arg-type]
        mo2=MO2Controller(raiz, path_validator=PathValidator(roots=[raiz])),
        sync_engine=None,  # type: ignore[arg-type]
        hitl=guard,
        lock_manager=GestorQueConcede() if candados == "concede" else candados,
        mo2_profile=PERFIL,
    )
    respuesta: dict[str, Any] = json.loads(
        await registry.execute("toggle_mod", {"mod_name": mod_name, "enable": enable})
    )
    return respuesta


def _estado(modlist: pathlib.Path) -> list[str]:
    return [linea for linea in modlist.read_text(encoding="utf-8-sig").splitlines() if linea[:1] in {"+", "-"}]


@pytest.mark.parametrize(
    ("pedido", "enable", "titulo", "queda"),
    [
        ("skyui", False, "Desactivar el mod 'SkyUI'", ["-SkyUI", "-Otro Mod"]),
        ("OTRO MOD", True, "Activar el mod 'Otro Mod'", ["+SkyUI", "+Otro Mod"]),
    ],
    ids=["desactivar", "activar"],
)
async def test_con_el_ok_cambia_el_mod_y_el_operador_leyo_cual_y_en_que_perfil(
    modlist: pathlib.Path, pedido: str, enable: bool, titulo: str, queda: list[str]
) -> None:
    guard = _Guard()

    respuesta = await _pedir(modlist, guard, pedido, enable)

    assert (respuesta["success"], respuesta["message"]) == (True, "")
    assert respuesta["status"] == ("enabled" if enable else "disabled")
    assert _estado(modlist) == queda
    (aviso,) = guard.pedidos
    # El nombre es el del perfil, no el que escribió el modelo.
    assert aviso["reason"] == titulo
    assert PERFIL in aviso["detail"]


@pytest.mark.parametrize("decision", [Decision.DENIED, Decision.TIMEOUT])
async def test_sin_el_ok_el_perfil_queda_igual(modlist: pathlib.Path, decision: Decision) -> None:
    antes = modlist.read_bytes()

    respuesta = await _pedir(modlist, _Guard(decision), "SkyUI", False)

    assert (respuesta["success"], respuesta["status"]) == (False, "denied")
    assert modlist.read_bytes() == antes


@pytest.mark.parametrize("enable", [True, False])
async def test_un_mod_que_no_esta_en_el_perfil_se_dice_y_no_se_pregunta(modlist: pathlib.Path, enable: bool) -> None:
    """Antes contestaba «enabled» sin haber escrito nada."""
    guard = _Guard()

    respuesta = await _pedir(modlist, guard, "No Existe", enable)

    assert respuesta["success"] is False
    assert "No Existe" in respuesta["message"] and PERFIL in respuesta["message"]
    assert "status" not in respuesta
    assert guard.pedidos == []


@pytest.mark.parametrize(("mod", "enable"), [("SkyUI", True), ("Otro Mod", False)])
async def test_si_el_mod_ya_estaba_asi_no_se_pregunta(modlist: pathlib.Path, mod: str, enable: bool) -> None:
    antes, guard = modlist.read_bytes(), _Guard()

    respuesta = await _pedir(modlist, guard, mod, enable)

    assert respuesta["success"] is True
    assert respuesta["status"] == ("enabled" if enable else "disabled")
    assert respuesta["sin_cambios"] is True
    assert guard.pedidos == []
    assert modlist.read_bytes() == antes


async def test_si_el_mod_desaparece_mientras_espera_no_dice_que_lo_cambio(modlist: pathlib.Path) -> None:
    guard = _Guard(mientras=lambda: modlist.write_text("-Otro Mod\n", encoding="utf-8"))

    respuesta = await _pedir(modlist, guard, "SkyUI", False)

    assert respuesta["success"] is False
    assert "SkyUI" in respuesta["message"]
    assert _estado(modlist) == ["-Otro Mod"]


async def test_si_otro_lo_cambia_igual_mientras_espera_dice_que_no_hizo_nada(modlist: pathlib.Path) -> None:
    guard = _Guard(mientras=lambda: modlist.write_text("-SkyUI\n-Otro Mod\n", encoding="utf-8"))

    respuesta = await _pedir(modlist, guard, "SkyUI", False)

    assert (respuesta["success"], respuesta["status"], respuesta["sin_cambios"]) == (True, "disabled", True)
    assert _estado(modlist) == ["-SkyUI", "-Otro Mod"]


async def test_sin_gestor_de_candados_se_rechaza_sin_preguntar(modlist: pathlib.Path) -> None:
    antes, guard = modlist.read_bytes(), _Guard()

    respuesta = await _pedir(modlist, guard, "SkyUI", False, candados=None)

    assert respuesta["success"] is False
    assert SIN_CANDADO in respuesta["message"]
    assert guard.pedidos == []
    assert modlist.read_bytes() == antes
