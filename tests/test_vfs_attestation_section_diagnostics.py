"""Tests TDD para diagnóstico por sección en atestación VFS (H-05) y hermano DynDOLOD."""

from __future__ import annotations

import pathlib

import pytest

from sky_claw.local.mo2.brokered_dyndolod import BrokeredDynDOLODSpawnStrategy, digest_arbol
from sky_claw.local.mo2.vfs_attestation import (
    _PLUGINS_STATE_FILE,
    _PROFILE_FINGERPRINT_DOMAIN,
    _RAW_PROFILE_STATE_FILES,
    VfsAttestationChallenge,
    VfsAttestationError,
    _profile_fingerprint,
    build_attestation_challenge,
    describe_fingerprint_drift,
    verify_vfs_attestation,
)
from sky_claw.local.tools.texgen_handoff import HandoffDriftError, TexGenHandoffApproval


def _crear_entorno_mo2(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path, pathlib.Path]:
    """Crea una instancia MO2 mínima + Data físico/virtual para pruebas de atestación."""
    mo2_root = tmp_path / "mo2"
    profile_dir = mo2_root / "profiles" / "Default"
    profile_dir.mkdir(parents=True)
    (profile_dir / "modlist.txt").write_text("+ModPrueba\n", encoding="utf-8")
    (profile_dir / "plugins.txt").write_text("*ModPrueba.esp\n", encoding="utf-8")
    (profile_dir / "loadorder.txt").write_text("Skyrim.esm\nModPrueba.esp\n", encoding="utf-8")
    (profile_dir / "settings.ini").write_text("[General]\nlocal_saves=false\n", encoding="utf-8")
    (profile_dir / "settings.txt").write_text("profile_note=baseline\n", encoding="utf-8")

    mod_dir = mo2_root / "mods" / "ModPrueba"
    (mod_dir / "scripts").mkdir(parents=True)
    canary_bytes = b"canary-payload-pr1"
    (mod_dir / "scripts" / "prueba.pex").write_bytes(canary_bytes)

    physical_data = tmp_path / "game" / "Data"
    physical_data.mkdir(parents=True)

    virtual_data = tmp_path / "virtual" / "Data"
    (virtual_data / "scripts").mkdir(parents=True)
    (virtual_data / "scripts" / "prueba.pex").write_bytes(canary_bytes)

    return mo2_root, profile_dir, physical_data, virtual_data


def _extraer_secciones_reportadas(mensaje: str) -> list[str]:
    prefijo = "fingerprint del perfil cambió después del preview: "
    assert mensaje.startswith(prefijo), f"mensaje inesperado: {mensaje!r}"
    return [parte.strip() for parte in mensaje[len(prefijo) :].split(",")]


@pytest.mark.parametrize("filename", _RAW_PROFILE_STATE_FILES)
def test_mutar_archivo_raw_nombra_exactamente_esa_seccion_sin_filtrar_contenido(
    tmp_path: pathlib.Path,
    filename: str,
) -> None:
    mo2_root, profile_dir, physical_data, virtual_data = _crear_entorno_mo2(tmp_path)
    challenge = build_attestation_challenge(
        mo2_root=mo2_root,
        profile="Default",
        physical_data_dir=physical_data,
    )
    assert dict(challenge.section_digests), "el challenge nuevo debe incluir section_digests"

    secreto = "SECRETO_NO_FILTRAR_998877"
    target = profile_dir / filename
    target.write_text(target.read_text(encoding="utf-8") + f"\n# {secreto}\n", encoding="utf-8")

    with pytest.raises(VfsAttestationError) as exc_info:
        verify_vfs_attestation(
            challenge=challenge,
            mo2_root=mo2_root,
            profile="Default",
            virtual_data_dir=virtual_data,
        )

    mensaje = str(exc_info.value)
    assert _extraer_secciones_reportadas(mensaje) == [filename]
    assert secreto not in mensaje


def test_mutar_plugins_txt_semanticamente_nombra_plugins_txt(tmp_path: pathlib.Path) -> None:
    mo2_root, profile_dir, physical_data, virtual_data = _crear_entorno_mo2(tmp_path)
    challenge = build_attestation_challenge(
        mo2_root=mo2_root,
        profile="Default",
        physical_data_dir=physical_data,
    )

    (profile_dir / _PLUGINS_STATE_FILE).write_text("*ModPrueba.esp\n*OtroPlugin.esp\n", encoding="utf-8")

    with pytest.raises(VfsAttestationError) as exc_info:
        verify_vfs_attestation(
            challenge=challenge,
            mo2_root=mo2_root,
            profile="Default",
            virtual_data_dir=virtual_data,
        )

    assert _extraer_secciones_reportadas(str(exc_info.value)) == [_PLUGINS_STATE_FILE]


def test_mutar_plugins_txt_cosmeticamente_sigue_pasando(tmp_path: pathlib.Path) -> None:
    mo2_root, profile_dir, physical_data, virtual_data = _crear_entorno_mo2(tmp_path)
    challenge = build_attestation_challenge(
        mo2_root=mo2_root,
        profile="Default",
        physical_data_dir=physical_data,
    )

    # BOM UTF-8 + comentario + CRLF: equivalente semántico (#633)
    (profile_dir / _PLUGINS_STATE_FILE).write_bytes(b"\xef\xbb\xbf# Rewritten by MO2\r\n*ModPrueba.esp\r\n")

    proof = verify_vfs_attestation(
        challenge=challenge,
        mo2_root=mo2_root,
        profile="Default",
        virtual_data_dir=virtual_data,
    )
    assert proof.profile_fingerprint == challenge.profile_fingerprint


def test_mutar_multiples_secciones_reporta_orden_determinista(tmp_path: pathlib.Path) -> None:
    mo2_root, profile_dir, physical_data, virtual_data = _crear_entorno_mo2(tmp_path)
    challenge = build_attestation_challenge(
        mo2_root=mo2_root,
        profile="Default",
        physical_data_dir=physical_data,
    )

    (profile_dir / "settings.ini").write_text("[General]\nlocal_saves=true\n", encoding="utf-8")
    (profile_dir / "loadorder.txt").write_text("Skyrim.esm\nModPrueba.esp\nExtra.esp\n", encoding="utf-8")

    with pytest.raises(VfsAttestationError) as exc_info:
        verify_vfs_attestation(
            challenge=challenge,
            mo2_root=mo2_root,
            profile="Default",
            virtual_data_dir=virtual_data,
        )

    assert _extraer_secciones_reportadas(str(exc_info.value)) == ["loadorder.txt", "settings.ini"]


def test_describe_fingerprint_drift_detecta_seccion_canary() -> None:
    base = (
        ("profile", "a" * 64),
        ("plugins.txt", "b" * 64),
        ("loadorder.txt", "c" * 64),
        ("canary", "d" * 64),
    )
    mutado = (
        ("profile", "a" * 64),
        ("plugins.txt", "b" * 64),
        ("loadorder.txt", "c" * 64),
        ("canary", "e" * 64),
    )
    assert describe_fingerprint_drift(base, mutado) == ("canary",)


def test_digest_global_v2_no_cambia_respecto_de_especificacion(tmp_path: pathlib.Path) -> None:
    mo2_root, profile_dir, physical_data, _ = _crear_entorno_mo2(tmp_path)
    challenge = build_attestation_challenge(
        mo2_root=mo2_root,
        profile="Default",
        physical_data_dir=physical_data,
    )
    esperado_wrapper = _profile_fingerprint(
        profile_dir=profile_dir,
        profile=challenge.profile,
        source_mod=challenge.source_mod,
        relative_path=challenge.relative_path,
        canary_sha256=challenge.sha256,
        always_active=frozenset({"skyrim.esm", "update.esm", "dawnguard.esm", "hearthfires.esm", "dragonborn.esm"}),
    )
    assert _PROFILE_FINGERPRINT_DOMAIN == b"skyclaw-vfs-profile-v2"
    assert challenge.profile_fingerprint == esperado_wrapper


def test_challenge_con_section_digests_es_inmutable_hasheable_y_serializa(tmp_path: pathlib.Path) -> None:
    mo2_root, _, physical_data, _ = _crear_entorno_mo2(tmp_path)
    challenge = build_attestation_challenge(
        mo2_root=mo2_root,
        profile="Default",
        physical_data_dir=physical_data,
    )

    assert isinstance(hash(challenge), int)
    payload = challenge.to_dict()
    assert "section_digests" in payload
    reconstruido = VfsAttestationChallenge.from_dict(payload)
    assert reconstruido == challenge


def test_challenge_legado_sin_section_digests_sigue_verificando_y_falla_cerrado(tmp_path: pathlib.Path) -> None:
    mo2_root, profile_dir, physical_data, virtual_data = _crear_entorno_mo2(tmp_path)
    challenge_actual = build_attestation_challenge(
        mo2_root=mo2_root,
        profile="Default",
        physical_data_dir=physical_data,
    )
    payload_legado = dict(challenge_actual.to_dict())
    payload_legado.pop("section_digests", None)

    legado = VfsAttestationChallenge.from_dict(payload_legado)
    assert legado.section_digests == ()
    assert "section_digests" not in legado.to_dict()

    # Sin mutación: verifica idéntico
    proof = verify_vfs_attestation(
        challenge=legado,
        mo2_root=mo2_root,
        profile="Default",
        virtual_data_dir=virtual_data,
    )
    assert proof.profile_fingerprint == legado.profile_fingerprint

    # Con mutación: falla cerrado con mensaje fallback limpio (sin ": ")
    (profile_dir / "loadorder.txt").write_text("Skyrim.esm\n", encoding="utf-8")
    with pytest.raises(VfsAttestationError) as exc_info:
        verify_vfs_attestation(
            challenge=legado,
            mo2_root=mo2_root,
            profile="Default",
            virtual_data_dir=virtual_data,
        )
    assert str(exc_info.value) == "fingerprint del perfil cambió después del preview"


@pytest.mark.parametrize(
    "bad_sections",
    [
        "no-es-un-mapping",
        {"": "a" * 64},
        {"loadorder.txt": "no-es-sha256"},
        {123: "a" * 64},
    ],
)
def test_from_dict_rechaza_section_digests_malformado(tmp_path: pathlib.Path, bad_sections: object) -> None:
    mo2_root, _, physical_data, _ = _crear_entorno_mo2(tmp_path)
    challenge = build_attestation_challenge(
        mo2_root=mo2_root,
        profile="Default",
        physical_data_dir=physical_data,
    )
    payload = dict(challenge.to_dict())
    payload["section_digests"] = bad_sections

    with pytest.raises(VfsAttestationError):
        VfsAttestationChallenge.from_dict(payload)


def test_hermano_dyndolod_handoff_nombra_seccion_cuando_hay_drift(tmp_path: pathlib.Path) -> None:
    """Hermano en brokered_dyndolod.py (_revalidar_aprobacion): nombra la sección que cambió."""
    mo2_root, profile_dir, physical_data, virtual_data = _crear_entorno_mo2(tmp_path)
    artifact_dir = mo2_root / "mods" / "ModPrueba" / "scripts"
    challenge = build_attestation_challenge(
        mo2_root=mo2_root,
        profile="Default",
        physical_data_dir=physical_data,
    )
    approval = TexGenHandoffApproval(
        mod_name="ModPrueba",
        artifact_root=artifact_dir,
        artifact=digest_arbol(artifact_dir),
        data_dir=virtual_data,
        profile="Default",
        profile_fingerprint=challenge.profile_fingerprint,
        profile_section_digests=challenge.section_digests,
        canary_relative_path=challenge.relative_path,
        canary_sha256=challenge.sha256,
    )

    # Mutar settings.ini entre la aprobación del gate y el spawn de DynDOLOD
    (profile_dir / "settings.ini").write_text("[General]\nlocal_saves=true\n", encoding="utf-8")

    strategy = BrokeredDynDOLODSpawnStrategy(
        broker=object(),  # type: ignore[arg-type]
        instance_id="mo2-test",
        profile="Default",
        data_root=mo2_root,
        mods_dir=mo2_root / "mods",
        install_root=mo2_root,
        physical_data_dir=physical_data,
        virtual_data_dir=virtual_data,
        output_roots={"TexGen": tmp_path / "out_texgen", "DynDOLOD": tmp_path / "out_dyndolod"},
    )

    import asyncio

    with pytest.raises(HandoffDriftError) as exc_info:
        asyncio.run(strategy._revalidar_aprobacion(approval))

    assert "settings.ini" in str(exc_info.value)
