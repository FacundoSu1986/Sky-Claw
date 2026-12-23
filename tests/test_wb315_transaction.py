"""Snapshots RC5: estado completo y recuperación conservadora por recurso."""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
from unittest.mock import Mock

import pytest

from sky_claw.local.mo2 import wb315_transaction as tx


@pytest.mark.parametrize("name", ["foreign.txt", "nested/", "Bashed Patch, 0.esp.bak", "Bashed Patch, 0.esp"])
def test_solo_el_esp_acordado_es_una_escritura_atribuible_en_overwrite(name):
    assert tx.expected_overwrite({name: "sha"}) is (name == "Bashed Patch, 0.esp")


async def test_sweep_no_inventa_rollback_para_corrida_wb_sin_terminalidad(tmp_path):
    from sky_claw.app.db.journal import OperationJournal

    journal = OperationJournal(db_path=tmp_path / "journal.db")
    await journal.open()
    try:
        own = await journal.begin_transaction("wb315-native-stage6")
        sibling = await journal.begin_transaction("wb315-native-activation")
        legacy = await journal.begin_transaction("otra herramienta")
        live = await journal.begin_transaction("dueño vivo")
        db = await journal._ensure_connected()
        await db.execute("UPDATE transactions SET created_at = datetime('now', '-48 hours')")
        # Sólo las tres TX elegidas se presentan como legadas sin dueño.
        await db.execute(
            "UPDATE transactions SET owner_pid = NULL, owner_create_time = NULL WHERE transaction_id <> ?",
            (live,),
        )
        await db.commit()
        assert await journal.sweep_stale_pending() == 1
        assert (await journal.get_transaction(own)).status.value == "pending"
        assert (await journal.get_transaction(sibling)).status.value == "pending"
        assert (await journal.get_transaction(legacy)).status.value == "rolled_back"
        assert (await journal.get_transaction(live)).status.value == "pending"
    finally:
        await journal.close()


@pytest.fixture
def resources(tmp_path):
    run = tmp_path / "runs/job"
    mo2 = tmp_path / "instances/job/mo2"
    profile = mo2 / "profiles/LAB"
    for directory in (run, mo2 / "overwrite", mo2 / "mods", profile):
        directory.mkdir(parents=True)
        (directory / "original.txt").write_bytes(b"original")
    (mo2 / "ModOrganizer.ini").write_bytes(b"[General]\nselected_profile=LAB\n")
    other = mo2 / "profiles/OTHER"
    other.mkdir()
    (other / "plugins.txt").write_bytes(b"otro perfil")
    return run, mo2, tmp_path / "proof", other


def test_snapshot_cubre_perfil_ini_y_proveedores_sin_incluir_perfiles_hermanos(resources):
    run, mo2, proof, other = resources
    owner = Mock()
    snapshot = tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=owner)
    assert set(snapshot.before) == {
        run,
        mo2 / "overwrite",
        mo2 / "mods",
        mo2 / "profiles/LAB",
        mo2 / "ModOrganizer.ini",
    }
    assert snapshot.before[mo2 / "ModOrganizer.ini"]
    assert other not in snapshot.before
    assert owner.call_count >= 2


@pytest.mark.parametrize(
    "relative",
    [
        "game/Data/Skyrim.esm",
        "Mopy/bash/patcher/patchers/mergers.py",
        "adapter/ll315/config.py",
        "manifest.json",
        "foreign-user-note.txt",
    ],
)
def test_recuperacion_no_pisa_inputs_del_run_cambiados_por_otro(resources, relative):
    run, mo2, proof, _ = resources
    path = run / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if relative != "foreign-user-note.txt":
        path.write_bytes(b"input original")
    snapshot = tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    path.write_bytes(b"cambio concurrente")
    after = tx.observe(snapshot)
    with pytest.raises(ValueError, match="input.*run"):
        tx.restore(snapshot, expected_post=after, assert_owned=Mock(), allow_restore=lambda: True)
    assert path.read_bytes() == b"cambio concurrente"


@pytest.mark.parametrize("terminal", [False, True])
def test_rollback_exige_terminacion_y_conserva_recursos_ajenos(resources, terminal):
    run, mo2, proof, other = resources
    owner = Mock()
    snapshot = tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=owner)
    (run / "audit.json").write_bytes(b"nuevo")
    (mo2 / "overwrite/Bashed Patch, 0.esp").write_bytes(b"artefacto fallido")
    post = tx.observe(snapshot)
    if terminal:
        tx.restore(snapshot, expected_post=post, assert_owned=owner, allow_restore=lambda: True, tool_started=True)
        assert tx.observe(snapshot) == snapshot.before
    else:
        with pytest.raises(ValueError, match="terminaci"):
            tx.restore(snapshot, expected_post=post, assert_owned=owner, allow_restore=lambda: False)
        assert (run / "audit.json").read_bytes() == b"nuevo"
    assert (other / "plugins.txt").read_bytes() == b"otro perfil"


@pytest.mark.parametrize("resource", ["mods", "profiles/LAB", "ModOrganizer.ini"])
def test_cambio_no_atribuible_a_inputs_nunca_se_sobrescribe(resources, resource):
    run, mo2, proof, _ = resources
    owner = Mock()
    snapshot = tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=owner)
    target = mo2 / resource
    target = target / "original.txt" if target.is_dir() else target
    target.write_bytes(b"cambio concurrente")
    post = tx.observe(snapshot)
    with pytest.raises(ValueError, match="input|perfil|inmutable"):
        tx.restore(snapshot, expected_post=post, assert_owned=owner, allow_restore=lambda: True)
    assert target.read_bytes() == b"cambio concurrente"


def test_postimagen_obsoleta_no_autoriza_restaurar(resources):
    run, mo2, proof, _ = resources
    snapshot = tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    post = tx.observe(snapshot)
    (mo2 / "overwrite/otro.esp").write_bytes(b"tercero")
    with pytest.raises(ValueError, match="postimagen"):
        tx.restore(snapshot, expected_post=post, assert_owned=Mock(), allow_restore=lambda: True)
    assert (mo2 / "overwrite/otro.esp").read_bytes() == b"tercero"


def test_snapshot_corrupto_no_llega_a_renombrar_destinos(resources):
    run, mo2, proof, _ = resources
    snapshot = tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    (snapshot.copies[run] / "original.txt").write_bytes(b"corrupcion")
    with pytest.raises(ValueError, match="snapshot"):
        tx.restore(snapshot, expected_post=tx.observe(snapshot), assert_owned=Mock(), allow_restore=lambda: True)
    assert (run / "original.txt").read_bytes() == b"original"


def test_fallo_durante_backup_no_devuelve_snapshot_apto(resources, monkeypatch):
    run, mo2, proof, _ = resources
    monkeypatch.setattr(tx.shutil, "copy2", Mock(side_effect=OSError("backup interrumpido")))
    with pytest.raises(OSError, match="backup interrumpido"):
        tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    assert (mo2 / "ModOrganizer.ini").exists()


def test_owner_perdido_no_restaura_ni_libera_archivos(resources):
    run, mo2, proof, _ = resources
    snapshot = tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    (run / "original.txt").write_bytes(b"nuevo owner")
    owner = Mock(side_effect=RuntimeError("lock ajeno"))
    with pytest.raises(RuntimeError, match="lock ajeno"):
        tx.restore(snapshot, expected_post=tx.observe(snapshot), assert_owned=owner, allow_restore=lambda: True)
    assert (run / "original.txt").read_bytes() == b"nuevo owner"


def test_cambio_del_perfil_durante_snapshot_invalida_copia(resources, monkeypatch):
    run, mo2, proof, _ = resources
    original = tx._copy

    def change(source, destination):
        original(source, destination)
        if source == run:
            (mo2 / "profiles/LAB/original.txt").write_bytes(b"tercero")

    monkeypatch.setattr(tx, "_copy", change)
    with pytest.raises(ValueError, match="snapshot"):
        tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    assert (mo2 / "profiles/LAB/original.txt").read_bytes() == b"tercero"


def test_rollback_parcial_preserva_postimagen_y_snapshot(resources, monkeypatch):
    run, mo2, proof, _ = resources
    snapshot = tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    (run / "audit.json").write_bytes(b"fallo de build")
    original = pathlib.Path.rename

    def fail_stage(self, target):
        if self.parent.name == "restore-stage":
            raise OSError("publicación interrumpida")
        return original(self, target)

    monkeypatch.setattr(pathlib.Path, "rename", fail_stage)
    with pytest.raises(OSError, match="publicación interrumpida"):
        tx.restore(
            snapshot,
            expected_post=tx.observe(snapshot),
            assert_owned=Mock(),
            allow_restore=lambda: True,
            tool_started=True,
        )
    assert (proof / "failed-targets/0/audit.json").read_bytes() == b"fallo de build"
    assert (snapshot.copies[run] / "original.txt").read_bytes() == b"original"
    assert (proof / "restore-progress.json").exists()


@pytest.mark.parametrize("profile", ["../OTHER", "..\\OTHER", "LAB:ads", "", "\\\\?\\C:\\outside"])
def test_perfil_ambiguo_no_crea_backup(resources, profile):
    run, mo2, proof, _ = resources
    with pytest.raises(ValueError, match="perfil"):
        tx.capture(run=run, data=mo2, profile=profile, proof=proof, assert_owned=Mock())
    assert not proof.exists()


def test_hardlink_en_input_no_se_admite(resources):
    run, mo2, proof, other = resources
    os.link(other / "plugins.txt", run / "alias.txt")
    with pytest.raises(ValueError, match="hardlink"):
        tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    assert (other / "plugins.txt").read_bytes() == b"otro perfil"


@pytest.mark.skipif(sys.platform != "win32", reason="Junction NTFS nativa")
def test_junction_real_en_arbol_no_se_sigue(resources):
    run, mo2, proof, other = resources
    subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(run / "alias"), str(other)], check=True, capture_output=True)
    with pytest.raises(ValueError, match="reparse"):
        tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    assert (other / "plugins.txt").read_bytes() == b"otro perfil"


@pytest.mark.parametrize("resource", ["mods", "profiles/LAB"])
def test_crear_directorio_vacio_en_input_invalida_invariancia(resources, resource):
    run, mo2, proof, _ = resources
    snapshot = tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    extra = mo2 / resource / "EmptyThirdParty"
    extra.mkdir()
    with pytest.raises(ValueError, match="input|perfil|inmutable"):
        tx.restore(snapshot, expected_post=tx.observe(snapshot), assert_owned=Mock(), allow_restore=lambda: True)
    assert extra.is_dir()


def test_perder_directorio_vacio_del_snapshot_lo_invalida(resources):
    run, mo2, proof, _ = resources
    (run / "Empty").mkdir()
    snapshot = tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    (snapshot.copies[run] / "Empty").rmdir()
    with pytest.raises(ValueError, match="snapshot"):
        tx.restore(snapshot, expected_post=tx.observe(snapshot), assert_owned=Mock(), allow_restore=lambda: True)
    assert (run / "Empty").is_dir()


def test_recibo_de_snapshot_no_se_escribe_por_un_hardlink(resources, tmp_path):
    run, mo2, proof, _ = resources
    proof.mkdir()
    outside = tmp_path / "foreign.json"
    outside.write_bytes(b"sentinel")
    os.link(outside, proof / "snapshot.json")
    with pytest.raises(ValueError, match="hardlink"):
        tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    assert outside.read_bytes() == b"sentinel"


@pytest.mark.parametrize("cambio", ["perfil", "overwrite", "staging"])
def test_mutacion_durante_preparacion_de_restore_veta_el_primer_apartado(resources, monkeypatch, cambio):
    """No esperar a la comparación final para descubrir que se perdió la postimagen."""
    run, mo2, proof, _ = resources
    snapshot = tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    (run / "audit.json").write_bytes(b"postimagen")
    post = tx.observe(snapshot)
    copiar = tx._copy
    ajeno = {
        "perfil": mo2 / "profiles/LAB/plugins.txt",
        "overwrite": mo2 / "overwrite/externo.txt",
        "staging": proof / "restore-stage/0/alterado.txt",
    }[cambio]

    def intercalar(origen, destino):
        copiar(origen, destino)
        if destino == proof / "restore-stage/1":
            ajeno.write_bytes(b"no tocar")

    monkeypatch.setattr(tx, "_copy", intercalar)
    with pytest.raises(ValueError):
        tx.restore(snapshot, expected_post=post, assert_owned=Mock(), allow_restore=lambda: True, tool_started=True)
    assert ajeno.read_bytes() == b"no tocar"
    assert (run / "audit.json").read_bytes() == b"postimagen"
    assert not (proof / "failed-targets/0").exists()
    assert not (proof / "restore-progress.json").exists()


def test_sin_autoridad_tras_apartar_no_publica_el_sustituto(resources, monkeypatch):
    run, mo2, proof, _ = resources
    snapshot = tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    (run / "audit.json").write_bytes(b"corte")
    post = tx.observe(snapshot)
    escribir = tx.write_receipt

    def intercalar(path, data):
        escribir(path, data)
        if path == proof / "restore-progress.json" and not data[0]["restored"]:
            (mo2 / "profiles/LAB/plugins.txt").write_bytes(b"ajeno")

    monkeypatch.setattr(tx, "write_receipt", intercalar)
    with pytest.raises(ValueError):
        tx.restore(snapshot, expected_post=post, assert_owned=Mock(), allow_restore=lambda: True, tool_started=True)
    assert (proof / "failed-targets/0/audit.json").read_bytes() == b"corte"
    assert not run.exists()
    assert (mo2 / "profiles/LAB/plugins.txt").read_bytes() == b"ajeno"
    assert (proof / "restore-stage/0/original.txt").read_bytes() == b"original"


@pytest.mark.parametrize("cambio", ["movido", "publicado", "siguiente"])
def test_corte_al_terminar_primera_publicacion_no_pisa_una_mutacion_ajena(resources, monkeypatch, cambio):
    run, mo2, proof, _ = resources
    snapshot = tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    (run / "audit.json").write_bytes(b"corte")
    post = tx.observe(snapshot)
    escribir = tx.write_receipt
    ajeno = {
        "movido": proof / "failed-targets/0/audit.json",
        "publicado": run / "original.txt",
        "siguiente": proof / "restore-stage/1/externo.txt",
    }[cambio]

    def intercalar(path, data):
        escribir(path, data)
        if path == proof / "restore-progress.json" and len(data) == 1 and data[0]["restored"]:
            ajeno.write_bytes(b"ajeno")

    monkeypatch.setattr(tx, "write_receipt", intercalar)
    with pytest.raises(ValueError):
        tx.restore(snapshot, expected_post=post, assert_owned=Mock(), allow_restore=lambda: True, tool_started=True)
    assert ajeno.read_bytes() == b"ajeno"
    assert not (proof / "failed-targets/1").exists()
    assert tx.inventory(mo2 / "overwrite") == post[mo2 / "overwrite"]


@pytest.mark.parametrize("cambio", ["sustituido", "ausente", "agregado", "esp-sin-apertura", "nombre-no-admitido"])
def test_recuperacion_rechaza_los_cambios_ajenos_anteriores_a_observar_la_postimagen(resources, cambio):
    run, mo2, proof, _ = resources
    note = run / "foreign-user-note.txt"
    if cambio in {"sustituido", "ausente"}:
        note.write_bytes(b"original")
    snapshot = tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    if cambio == "ausente":
        note.rename(proof / "nota-del-otro-editor.txt")
    elif cambio == "esp-sin-apertura":
        (mo2 / "overwrite/Bashed Patch, 0.esp").write_bytes(b"otro escritor")
    elif cambio == "nombre-no-admitido":
        (mo2 / "overwrite/extra.esp").write_bytes(b"otro escritor")
    else:
        note.write_bytes(b"otro editor")
    post = tx.observe(snapshot)
    with pytest.raises(ValueError, match="input|overwrite"):
        tx.restore(snapshot, expected_post=post, assert_owned=Mock(), allow_restore=lambda: True)
    assert tx.observe(snapshot) == post
    assert not (proof / "restore-stage").exists()
    assert not (proof / "failed-targets").exists()


@pytest.mark.parametrize(
    "path",
    [
        "temp/nota.txt",
        "home/.sky_claw/nota.txt",
        "bash-data/Backups/otro.esp",
        "game/Data/__pycache__/intruso.pyc",
        "local/Skyrim Special Edition/loadorder.txt",
        "patch-log.txt",
    ],
)
@pytest.mark.parametrize("previo", [True, False])
def test_una_carpeta_de_trabajo_no_autoriza_retirar_archivos_ajenos(path, previo):
    if not previo and path == "patch-log.txt":
        assert tx.run_inputs_unchanged({}, {path: "salida"})
        return
    before = {path: "antes"} if previo else {}
    assert not tx.run_inputs_unchanged(before, {path: "otro escritor"})


@pytest.mark.parametrize(
    "cambio",
    [
        "inactivo",
        "activo",
        "sin-bak",
        "otra-copia",
        "otros-plugins",
        "falta-original",
        "orden-distinto",
        "antes-del-motor",
    ],
)
def test_plugins_local_solo_admite_el_cambio_exactamente_atribuible_al_motor(resources, cambio):
    run, mo2, proof, _ = resources
    folder = run / "local/Skyrim Special Edition"
    folder.mkdir(parents=True)
    plugins = folder / "plugins.txt"
    pre = b"*Skyrim.esm\r\n*SkyClawListBase.esp\r\n*SkyClawFixtureA.esp\r\n*SkyClawFixtureB.esp\r\n"
    post = b"*SkyClawListBase.esp\r\n*SkyClawFixtureA.esp\r\n*SkyClawFixtureB.esp\r\nBashed Patch, 0.esp\r\n"
    plugins.write_bytes(pre)
    (folder / "loadorder.txt").write_bytes(pre.replace(b"*", b"") if cambio != "orden-distinto" else b"otro.esp\r\n")
    snap = tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    if cambio != "sin-bak":
        (folder / "plugins.txt.bak").write_bytes(pre if cambio != "otra-copia" else b"otro")
    if cambio == "falta-original":
        plugins.rename(proof / "conservar.txt")
    else:
        plugins.write_bytes(
            post.replace(b"Bashed", b"*Bashed")
            if cambio == "activo"
            else post + b"otro"
            if cambio == "otros-plugins"
            else post
        )
    after = tx.observe(snap)

    def restaurar():
        tx.restore(
            snap,
            expected_post=after,
            assert_owned=Mock(),
            allow_restore=lambda: True,
            tool_started=cambio != "antes-del-motor",
        )

    if cambio == "inactivo":
        restaurar()
        assert tx.observe(snap) == snap.before
    else:
        with pytest.raises(ValueError, match="input"):
            restaurar()
        assert tx.observe(snap) == after
        assert not (proof / "restore-stage").exists()


@pytest.mark.parametrize("ajeno", ["intruso", "sustitucion", "borrado", "cambio-sin-apertura"])
def test_overwrite_tambien_exige_la_identidad_de_la_postimagen(resources, ajeno):
    run, mo2, proof, _ = resources
    output = mo2 / "overwrite"
    old = output / "original.txt"
    snap = tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    (output / "Bashed Patch, 0.esp").write_bytes(b"fallo de build")
    if ajeno == "intruso":
        (output / "otro.esp").write_bytes(b"usuario")
    if ajeno == "sustitucion":
        old.write_bytes(b"modificado")
    if ajeno == "borrado":
        old.rename(proof / "ajeno")
    after = tx.observe(snap)
    with pytest.raises(ValueError, match="overwrite"):
        tx.restore(
            snap,
            expected_post=after,
            assert_owned=Mock(),
            allow_restore=lambda: True,
            tool_started=ajeno != "cambio-sin-apertura",
        )
    assert tx.observe(snap) == after
    assert not (proof / "restore-stage").exists()


@pytest.mark.parametrize("cambio", ["propio", "sin-terminalidad", "ajeno", "nota", "reemplazo", "audit", "marca"])
def test_antes_de_abrir_la_herramienta_solo_admite_el_log_nuevo_del_worker_confirmado(resources, cambio):
    """Drift y timeout de apertura pueden tener worker_exit sin tool_started."""
    run, mo2, proof, _ = resources
    worker = run / "home/.sky_claw/logs/workers"
    worker.mkdir(parents=True)
    log = worker / f"vfs-worker-{run.name}.log"
    if cambio == "reemplazo":
        log.write_bytes(b"version anterior")
    snap = tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    if cambio == "ajeno":
        log = worker / "vfs-worker-otro.log"
    log.write_bytes(b"diagnostico")
    if cambio == "nota":
        (worker / "nota.txt").write_bytes(b"conservar")
    if cambio == "audit":
        (run / "audit.json").write_bytes(b"{}")
    if cambio == "marca":
        (run / "temp").mkdir()
        (run / "temp/engine-phase.log").write_bytes(b"sin apertura")
    post = tx.observe(snap)

    def restore():
        tx.restore(
            snap,
            expected_post=post,
            assert_owned=Mock(),
            allow_restore=lambda: cambio != "sin-terminalidad",
            tool_started=False,
        )

    if cambio == "propio":
        restore()
        assert tx.observe(snap) == snap.before
        assert (proof / "failed-targets/0" / log.relative_to(run)).read_bytes() == b"diagnostico"
    else:
        with pytest.raises(ValueError, match="input|terminación"):
            restore()
        assert tx.observe(snap) == post
        assert not (proof / "restore-stage").exists()


@pytest.mark.parametrize(
    "cambio",
    (
        "implicitos",
        "explicitos",
        "parcial",
        "ajeno",
        "ajeno-omitidos",
        "orden-inicial",
        "permutados",
        "repetido",
        "sin-copia",
        "activo",
        "orden-esp",
        "antes-de-abrir",
        "perfil",
        "despues-de-observar",
    ),
)
def test_primarios_del_merge_solo_se_omiten_en_la_copia_privada(resources, cambio):
    """La lista de MO2 permanece intacta, aun si WB omite los cinco ESM en su archivo local."""
    run, mo2, proof, _ = resources
    local = run / "local/Skyrim Special Edition"
    local.mkdir(parents=True)
    perfil = mo2 / "profiles/LAB/plugins.txt"
    oficiales = ["Update.esm", "Dawnguard.esm", "HearthFires.esm", "Dragonborn.esm"]
    fuentes = ["SkyClawListBase.esp", "SkyClawFixtureA.esp", "SkyClawFixtureB.esp"]
    if cambio == "permutados":
        oficiales[2], oficiales[3] = oficiales[3], oficiales[2]
    if cambio == "repetido":
        oficiales.append("Update.esm")
    if cambio == "orden-inicial":
        fuentes.reverse()
    if cambio in {"ajeno", "ajeno-omitidos"}:
        fuentes[-1] = "Externo.esp"
    nombres = ["Skyrim.esm", *oficiales, *fuentes]

    def lineas(entradas, marca="*"):
        return "".join(f"{marca}{n}\r\n" for n in entradas).encode("ascii")

    plugins = local / "plugins.txt"
    pre = lineas(nombres)
    plugins.write_bytes(pre)
    (local / "loadorder.txt").write_bytes(lineas(nombres, ""))
    perfil.write_bytes(lineas(fuentes))
    snap = tx.capture(run=run, data=mo2, profile="LAB", proof=proof, assert_owned=Mock())
    if cambio != "sin-copia":
        (local / "plugins.txt.bak").write_bytes(pre)
    salida = fuentes
    if cambio in {"explicitos", "permutados", "repetido", "ajeno"}:
        salida = nombres[1:]
    if cambio == "parcial":
        salida = nombres[2:]
    if cambio == "orden-esp":
        salida = list(reversed(fuentes))
    patch = b"Bashed Patch, 0.esp\r\n"
    plugins.write_bytes(lineas(salida) + (b"*" if cambio == "activo" else b"") + patch)
    if cambio == "perfil":
        perfil.write_bytes(plugins.read_bytes())
    post = tx.observe(snap)
    if cambio == "despues-de-observar":
        plugins.write_bytes(plugins.read_bytes() + b"otro.esp\r\n")

    def recuperar():
        tx.restore(
            snap,
            expected_post=post,
            assert_owned=Mock(),
            allow_restore=lambda: True,
            tool_started=cambio != "antes-de-abrir",
        )

    puesta = tx.observe(snap)
    if cambio == "implicitos":
        recuperar()
        assert tx.observe(snap) == snap.before
        assert plugins.read_bytes() == pre
        assert not (local / "plugins.txt.bak").exists()
        assert perfil.read_bytes() == lineas(fuentes)
    else:
        with pytest.raises(ValueError):
            recuperar()
        assert tx.observe(snap) == puesta
        assert not (proof / "restore-progress.json").exists()
