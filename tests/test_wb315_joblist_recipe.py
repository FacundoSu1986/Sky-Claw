"""La receta RC5 usa el proveedor admitido y nunca termina imágenes por PID."""

import ast
import pathlib

import pytest

from sky_claw.local.mo2 import wb315_candidate_lab as lab


@pytest.fixture
def native_tree(tmp_path, monkeypatch):
    root = tmp_path / "wb315-rc-test"
    mo2, game = root / "instances/run/mo2", root / "runs/run/game"
    mo2.mkdir(parents=True)
    game.mkdir(parents=True)
    monkeypatch.setattr(lab, "EVIDENCE", tmp_path)
    values = {
        "ModOrganizer.exe": b"MO2 synthetic",
        **{
            name: name.encode()
            for name in ("usvfs_x64.dll", "usvfs_x86.dll", "usvfs_proxy_x64.exe", "usvfs_proxy_x86.exe")
        },
    }
    for name, data in values.items():
        (mo2 / name).write_bytes(data)
    monkeypatch.setattr(lab, "MO2_AUDIT_SHA256", lab.digest(mo2 / "ModOrganizer.exe"))
    monkeypatch.setattr(
        lab, "USVFS_AUDIT_SHA256", {n: lab.digest(mo2 / n) for n in values if n != "ModOrganizer.exe"}, raising=False
    )
    return root, mo2, game


def test_configuracion_nativa_tiene_los_cinco_campos_y_pins_cerrados(native_tree):
    root, mo2, game = native_tree
    assert lab.native_launch_config(root, mo2, game) == {
        "provider_path": str(mo2 / "usvfs_x64.dll"),
        "provider_sha256": lab.USVFS_AUDIT_SHA256["usvfs_x64.dll"],
        "mo2_sha256": lab.MO2_AUDIT_SHA256,
        "sandbox_root": str(root),
        "game_path": str(game),
    }


@pytest.mark.parametrize(
    "name", ["ModOrganizer.exe", "usvfs_x64.dll", "usvfs_x86.dll", "usvfs_proxy_x64.exe", "usvfs_proxy_x86.exe"]
)
def test_drift_de_cada_artefacto_impide_configurar_el_plugin(native_tree, name):
    root, mo2, game = native_tree
    (mo2 / name).write_bytes(b"alterado")
    with pytest.raises(ValueError, match="drift"):
        lab.native_launch_config(root, mo2, game)


def test_la_receta_no_termina_procesos_enumerados_por_pid():
    source = pathlib.Path(lab.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    mutations = [
        ast.unparse(node.func)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"terminate", "kill", "send_signal"}
    ]
    assert mutations == ["process.terminate"]


def test_las_dos_entradas_comparten_la_instalacion_nativa():
    tree = ast.parse(pathlib.Path(lab.__file__).read_text(encoding="utf-8"))
    owned = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "_execute_owned")
    calls = [
        n
        for n in ast.walk(owned)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "install_native_bridge"
    ]
    assert len(calls) == 1


def test_desconexion_corta_tcp_con_mo2_aun_vivo():
    source = pathlib.Path(lab.__file__).read_text(encoding="utf-8")
    assert 'report["disconnect_method"] = "tcp-cut"' in source
    assert "await relay.cut()" in source
