"""Pruebas del inicio automático aislado de una copia preparada de WB315."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from sky_claw.local.mo2 import wb315_sesion as sesion
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock


def _crear_copia_minima(base: Path, *, con_marca: bool = True, hash_ok: bool = True) -> tuple[Path, str]:
    ident = str(uuid4())
    raiz = base / f"wb315-{ident}"
    for rel in (
        "candidate/mit",
        "controller/home/.sky_claw",
        "controller/roaming",
        "controller/local",
        "controller/temp",
        f"instances/{ident}/mo2",
        f"runs/{ident}/game",
        "stage6-app/tools",
        "stage6-app/staging",
    ):
        (raiz / rel).mkdir(parents=True, exist_ok=True)
    (raiz / "candidate/mit/SkyClawApp.exe").write_bytes(b"exe")
    manifiesto = raiz / "candidate/manifest.json"
    manifiesto.write_text('{"schema": 1, "files": {}}\n', encoding="utf-8")
    digest = hashlib.sha256(manifiesto.read_bytes()).hexdigest()
    if con_marca:
        (raiz / "portable.json").write_text(
            json.dumps(
                {
                    "edition": vista_stock.EDICION_CALCULO,
                    "run_id": ident,
                    "manifest_sha256": digest if hash_ok else "0" * 64,
                }
            ),
            encoding="utf-8",
        )
    loot = raiz / "controller/loot-private/sid/LOOT.exe"
    loot.parent.mkdir(parents=True, exist_ok=True)
    loot.write_bytes(b"loot")
    (raiz / "controller/home/.sky_claw/config.toml").write_text(
        f'loot_exe = {json.dumps(str(loot))}\nloot_local_only = true\n\n[stage6]\nprofile = "Bosque Ñire"\n',
        encoding="utf-8",
    )
    return raiz, ident


def test_verificar_copia_rechaza_sin_marca_o_manifiesto_alterado(tmp_path: Path) -> None:
    sin_marca, _ = _crear_copia_minima(tmp_path, con_marca=False)
    with pytest.raises(ValueError):
        sesion.verificar_copia_lanzable(sin_marca)

    alterada, _ = _crear_copia_minima(tmp_path, hash_ok=False)
    with pytest.raises(ValueError):
        sesion.verificar_copia_lanzable(alterada)


def test_entorno_aislado_no_filtra_credenciales_y_arma_wait_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raiz, ident = _crear_copia_minima(tmp_path)
    monkeypatch.setattr(vista_stock, "validar", lambda r, m, j: ident)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secreto-que-no-debe-pasar")
    monkeypatch.setenv("SKY_CLAW_GUI_NO_BROWSER", "1")
    monkeypatch.setenv("USERNAME", "OperadorTest")
    monkeypatch.setenv("USERDOMAIN", "DOMINIO")
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")

    datos = sesion.verificar_copia_lanzable(raiz)
    env = sesion.entorno_sesion_aislada(raiz, datos=datos)
    assert "ANTHROPIC_API_KEY" not in env
    assert env["USERNAME"] == "OperadorTest"
    assert env["USERDOMAIN"] == "DOMINIO"
    assert r"System32" in env["PATH"]
    assert r"System32\WindowsPowerShell\v1.0" in env["PATH"]
    assert env["MO2_MODS_PATH"] == str(raiz / f"instances/{ident}/mo2/mods")
    assert env["SKYCLAW_ISOLATED"] == "1"
    assert env["PYTHON_KEYRING_BACKEND"] == "keyring.backends.fail.Keyring"
    assert env["SKY_CLAW_GUI_NO_BROWSER"] == "1"
    assert Path(env["HOME"]) == raiz / "controller/home"
    assert Path(env["TEMP"]) == raiz / "controller/temp"

    cmd = sesion.construir_comando_sesion(datos, wait_pid=12345)
    assert cmd[0] == str(raiz / "candidate/mit/SkyClawApp.exe")
    assert cmd[1:3] == ["--mode", "gui"]
    assert cmd[-2:] == ["--wait-pid", "12345"]
    with pytest.raises(ValueError):
        sesion.construir_comando_sesion(datos, wait_pid=0)


def test_esperar_salida_padre_verifica_puertos_y_rechaza_pid_propio(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError):
        sesion.esperar_salida_padre(os.getpid())
    with pytest.raises(ValueError):
        sesion.esperar_salida_padre(-1)

    estado = {"llamadas": 0}

    def falso_libre(puerto: int) -> bool:
        estado["llamadas"] += 1
        return estado["llamadas"] >= 3

    monkeypatch.setattr(sesion, "_esperar_pid_windows", lambda pid, ms: None)
    monkeypatch.setattr(sesion.ventana, "puerto_libre", falso_libre)
    sesion.esperar_salida_padre(999999, puertos=(8080, 8765), timeout=5.0)
    assert estado["llamadas"] >= 3

    monkeypatch.setattr(sesion.ventana, "puerto_libre", lambda puerto: False)
    with pytest.raises(RuntimeError, match="siguen ocupados"):
        sesion.esperar_salida_padre(999999, puertos=(8080,), timeout=0.2)
