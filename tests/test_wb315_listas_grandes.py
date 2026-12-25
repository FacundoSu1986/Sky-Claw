"""G60 — Selección específica de recursos WB315 para listas grandes (> 2.048 archivos).

Verifica mediante TDD que:
- Los límites del protocolo del bridge (`vista_stock`: 2.048 rutas / 8 páginas / 64 KiB)
  permanecen intactos.
- `wb315_recursos` / `wb315_vista.resolver(..., solo_wb315=True)` seleccionan únicamente
  plugins raíz, tablas `Strings/` sueltas, `<plugin>.ini` raíz y BSAs acreditados.
- Se preservan conflictos, prioridades MO2, `.mohidden`, validaciones fail-closed y
  paridad semántica respecto de G59.
"""

from __future__ import annotations

import hashlib
import os
import struct
from pathlib import Path

import pytest

from sky_claw.local.mo2 import wb315_copia as copia
from sky_claw.local.mo2 import wb315_lectura as lector
from sky_claw.local.mo2 import wb315_lista_ampliada as base
from sky_claw.local.mo2 import wb315_prevision as modelo
from sky_claw.local.mo2 import wb315_vista as vista
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge import vista_stock as puente
from tests.test_wb315_lectura import campos, grupo, plugin, registro

_LOCALIZED_FLAG = 0x80


def construir_bsa(
    carpetas: list[str],
    *,
    version: int = 105,
    archive_flags: int = 0x03,
) -> bytes:
    """Construye un archivo BSA v104/v105 sintético mínimo con nombres de carpeta."""
    file_count = len(carpetas)
    total_folder_name_len = sum(len(c.encode("cp1252")) + 1 for c in carpetas)
    total_file_name_len = 0
    header = struct.pack(
        "<4s8I",
        b"BSA\x00",
        version,
        36,
        archive_flags,
        len(carpetas),
        file_count,
        total_folder_name_len,
        total_file_name_len,
        0,
    )
    rec_fmt = "<QIIQ" if version == 105 else "<QII"
    rec_size = struct.calcsize(rec_fmt)
    records = bytearray()
    blocks = bytearray()
    cursor = 36 + len(carpetas) * rec_size
    for idx, nombre in enumerate(carpetas):
        bz = nombre.encode("cp1252") + b"\x00"
        if version == 105:
            records.extend(struct.pack(rec_fmt, idx + 1, 1, cursor, 0))
        else:
            records.extend(struct.pack(rec_fmt, idx + 1, 1, cursor))
        blocks.append(len(bz))
        blocks.extend(bz)
        blocks.extend(bytes(16))  # 1 file record
        cursor += 1 + len(bz) + 16
    return bytes(header) + bytes(records) + bytes(blocks)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _crear_perfil_base(
    tmp_path: Path,
    *,
    extra_assets: int = 0,
    incluir_bsas_no_strings: bool = False,
) -> tuple[Path, Path, str]:
    perfil = "Lista Grande Ñandú"
    mo = tmp_path / "mo2"
    data = tmp_path / "game/Data"
    pf = mo / "profiles" / perfil
    for d in (pf, mo / "overwrite", data):
        d.mkdir(parents=True, exist_ok=True)

    # Primarios mínimos válidos
    base_lvli = grupo(b"LVLI", registro(b"LVLI", campos(((1, 0x00000801, 1),)), 0x00000800))
    for i, primario in enumerate(base.PRIMARIOS):
        cuerpo = base_lvli if i == 0 else b""
        (data / primario).write_bytes(plugin(cuerpo))

    # Mod de idioma con BSA sellado y tablas Strings sueltas
    mod_base = mo / "mods/RC6 Base - Textos"
    (mod_base / "Strings").mkdir(parents=True)
    (mod_base / "meta.ini").write_text("[General]\nmodid=1\n", encoding="utf-8")
    (mod_base / copia.RECURSOS["archive"]).write_bytes(construir_bsa(["strings", "scripts"]))
    (mod_base / "Strings/Skyrim_ENGLISH.STRINGS").write_bytes(b"strings-base")
    (mod_base / "Strings/Skyrim_ENGLISH.DLSTRINGS").write_bytes(b"dlstrings-base")
    (mod_base / "Strings/Skyrim_ENGLISH.ILSTRINGS").write_bytes(b"ilstrings-base")
    # Subcarpeta dentro de Strings no la lee el motor -> excluida
    (mod_base / "Strings/sub/ignorada.strings").parent.mkdir()
    (mod_base / "Strings/sub/ignorada.strings").write_bytes(b"no")

    # Mod de menor prioridad para conflicto real
    mod_low = mo / "mods/ModConflictoBajo"
    (mod_low / "Strings").mkdir(parents=True)
    (mod_low / "ModA.esp").write_bytes(
        plugin(
            grupo(b"LVLI", registro(b"LVLI", campos(((1, 0x00000801, 1), (2, 0x00000802, 1))), 0x00000800)),
            ("Skyrim.esm",),
            nota=b"{{BASH:Delev}}",
        )
    )
    (mod_low / "Strings/Skyrim_ENGLISH.STRINGS").write_bytes(b"strings-perdedora")
    (mod_low / "ModA.bsa").write_bytes(construir_bsa(["textures/armor"]))

    # Mod de mayor prioridad con plugin localizado + BSA con strings + plugin INI
    mod_high = mo / "mods/ModConflictoAlto"
    mod_high.mkdir(parents=True)
    (mod_high / "ModA.esp").write_bytes(
        plugin(
            grupo(b"LVLI", registro(b"LVLI", campos(((1, 0x00000801, 1), (5, 0x00000803, 2))), 0x00000800)),
            ("Skyrim.esm",),
            nota=b"{{BASH:Relev}}",
            flags=_LOCALIZED_FLAG,
        )
    )
    (mod_high / "ModA.bsa").write_bytes(construir_bsa(["strings", "meshes"]))
    (mod_high / "ModA - Textures.bsa").write_bytes(construir_bsa(["textures/mod"]))
    (mod_high / "ModA.ini").write_text("[Archive]\nsResourceArchiveList=ExtraStrings.bsa\n", encoding="utf-8")
    (mod_high / "ExtraStrings.bsa").write_bytes(construir_bsa(["strings"]))
    (mod_high / "ExtraSoloTex.bsa").write_bytes(construir_bsa(["textures"]))
    (mod_high / "Ajeno.ini").write_text("[General]\nfoo=bar\n", encoding="utf-8")
    (mod_high / "subcarpeta/Oculto.esp").parent.mkdir()
    (mod_high / "subcarpeta/Oculto.esp").write_bytes(plugin())
    (mod_high / "Inactivo.esp").write_bytes(plugin())

    # Mod con plugin NO localizado + override sobre la misma lista 0x800 para exigir fusión real en Bashed Patch
    mod_noloc = mo / "mods/ModNoLocalizado"
    mod_noloc.mkdir(parents=True)
    (mod_noloc / "ModNoLoc.esp").write_bytes(
        plugin(
            grupo(b"LVLI", registro(b"LVLI", campos(((1, 0x00000801, 1), (9, 0x00000804, 1))), 0x00000800)),
            ("Skyrim.esm",),
            flags=0,
        )
    )
    (mod_noloc / "ModNoLoc.bsa").write_bytes(construir_bsa(["strings", "textures"]))

    # Mod con archivos sueltos (.dds, .nif, .wav, .pex, .txt)
    mod_assets = mo / "mods/ModAssetsMasivos"
    (mod_assets / "textures/landscape").mkdir(parents=True)
    (mod_assets / "meshes/clutter").mkdir(parents=True)
    (mod_assets / "sound/fx").mkdir(parents=True)
    (mod_assets / "scripts").mkdir(parents=True)
    (mod_assets / "textos").mkdir(parents=True)
    if incluir_bsas_no_strings:
        (mod_assets / "Paisaje_Texturas.bsa").write_bytes(construir_bsa(["textures/landscape"]))
        (mod_assets / "Sonidos_Ambiente.bsa").write_bytes(construir_bsa(["sound/fx"]))
    exts = (
        ("textures/landscape", ".dds"),
        ("meshes/clutter", ".nif"),
        ("sound/fx", ".wav"),
        ("scripts", ".pex"),
        ("textos", ".txt"),
    )
    for idx in range(extra_assets):
        carpeta, ext = exts[idx % len(exts)]
        (mod_assets / carpeta / f"asset_{idx:05d}{ext}").write_bytes(b"x")

    # Orden de prioridad descendente en modlist.txt: ModAssetsMasivos > ModNoLocalizado > ModConflictoAlto > ModConflictoBajo > RC6 Base
    (pf / "modlist.txt").write_text(
        "+ModAssetsMasivos\n+ModNoLocalizado\n+ModConflictoAlto\n+ModConflictoBajo\n+RC6 Base - Textos\n",
        encoding="utf-8",
    )
    orden = (*base.PRIMARIOS, "ModA.esp", "ModNoLoc.esp", "Inactivo.esp")
    (pf / "loadorder.txt").write_bytes(base.lineas(orden))
    (pf / "plugins.txt").write_bytes(base.lineas((*("*" + n for n in orden[:-1]), orden[-1])))
    return mo, data, perfil


def test_limite_2048_reproducido_y_resuelto_sin_tocar_puente(tmp_path: Path) -> None:
    """Más de 3.000 assets sueltos rompen vista completa, pero solo_wb315 pasa dentro de 1 página."""
    mo, data, perfil = _crear_perfil_base(tmp_path, extra_assets=3_000, incluir_bsas_no_strings=True)

    completa = vista.resolver(mo, data, perfil=perfil)
    assert len(completa) > 3_000
    with pytest.raises(ValueError, match="consulta fuera de alcance"):
        puente.paginas([e.ruta for _, e in sorted(completa.items())])

    filtrada = vista.resolver(mo, data, perfil=perfil, solo_wb315=True)
    assert len(filtrada) < 256
    grupos = puente.paginas([e.ruta for _, e in sorted(filtrada.items())])
    assert len(grupos) == 1

    # El límite real del protocolo del bridge sigue intacto (fail-closed)
    plugins_exceso = [f"plugin_{i:04d}.esp" for i in range(2049)]
    with pytest.raises(ValueError, match="consulta fuera de alcance"):
        puente.paginas(plugins_exceso)


def test_seleccion_especifica_de_recursos_acreditados(tmp_path: Path) -> None:
    """Incluye solo plugins raíz, Strings/ sueltas, <plugin>.ini raíz y BSAs acreditados."""
    from sky_claw.local.mo2 import wb315_recursos as recursos

    mo, data, perfil = _crear_perfil_base(tmp_path, extra_assets=50, incluir_bsas_no_strings=True)
    # BSA listado en Skyrim.ini: uno con strings y uno sin strings
    skyrim_ini = tmp_path / "Skyrim.ini"
    skyrim_ini.write_text(
        "[General]\nsLanguage=ENGLISH\n[Archive]\nsResourceArchiveList=IniConStrings.bsa, IniSinStrings.bsa\n",
        encoding="utf-8",
    )
    mod_ini = mo / "mods/ModConflictoAlto"
    (mod_ini / "IniConStrings.bsa").write_bytes(construir_bsa(["strings"], version=104))
    (mod_ini / "IniSinStrings.bsa").write_bytes(construir_bsa(["meshes"], version=104))

    # BSA corrupto adjunto a plugin localizado -> incluido fail-safe
    (mod_ini / "ModA - Corrupto.bsa").write_bytes(b"NO-ES-BSA")

    activos = vista.habilitados(mo, perfil)
    res = recursos.seleccionar_recursos_wb315(
        data,
        [(nombre, mo / "mods" / nombre) for nombre in activos],
        bsas_ini_paths=(skyrim_ini,),
        incluir_inventario_mods=True,
    )
    claves = set(res.ganadores)

    # Plugins raíz (activos e inactivos)
    for p in base.PRIMARIOS:
        assert p.lower() in claves
    assert "moda.esp" in claves
    assert "modnoloc.esp" in claves
    assert "inactivo.esp" in claves
    assert "subcarpeta/oculto.esp" not in claves

    # Tablas de idioma sueltas
    assert "strings/skyrim_english.strings" in claves
    assert "strings/skyrim_english.dlstrings" in claves
    assert "strings/skyrim_english.ilstrings" in claves
    assert "strings/sub/ignorada.strings" not in claves

    # Plugin INI raíz (meta.ini y Ajeno.ini excluidos)
    assert "moda.ini" in claves
    assert "meta.ini" not in claves
    assert "ajeno.ini" not in claves

    # BSAs: sellado, localizado con strings, en INI con strings
    assert copia.RECURSOS["archive"].lower() in claves
    assert "moda.bsa" in claves
    assert "extrastrings.bsa" in claves
    assert "iniconstrings.bsa" in claves

    # BSAs excluidos: sin strings o de plugin no localizado
    assert "moda - textures.bsa" not in claves
    assert "extrasolotex.bsa" not in claves
    assert "modnoloc.bsa" not in claves
    assert "inisinstrings.bsa" not in claves
    assert "paisaje_texturas.bsa" not in claves
    assert "sonidos_ambiente.bsa" not in claves

    # Nota: attached_bsas de Skyrim SE solo admite `<stem>.bsa` y `<stem> - Textures.bsa`,
    # así que `ModA - Corrupto.bsa` NO es un nombre adjunto válido de Skyrim SE.
    assert "moda - corrupto.bsa" not in claves

    # Ningún asset suelto ni metadata en ganadores
    assert not any(k.endswith((".dds", ".nif", ".wav", ".pex", ".txt")) for k in claves)

    # Ganadores respetan prioridad MO2
    assert res.ganadores["strings/skyrim_english.strings"].archivo == (
        mo / "mods/RC6 Base - Textos/Strings/Skyrim_ENGLISH.STRINGS"
    ) or res.ganadores["strings/skyrim_english.strings"].archivo == (
        mo / "mods/ModConflictoBajo/Strings/Skyrim_ENGLISH.STRINGS"
    )
    # ModConflictoBajo tiene mayor prioridad que RC6 Base - Textos -> gana ModConflictoBajo
    assert res.ganadores["strings/skyrim_english.strings"].archivo == (
        mo / "mods/ModConflictoBajo/Strings/Skyrim_ENGLISH.STRINGS"
    )
    assert res.ganadores["moda.esp"].archivo == mo / "mods/ModConflictoAlto/ModA.esp"

    # En inventario_mods: ambas capas de ModA.esp presentes, carpeta vacía de mod puro de assets presente
    assert "mods/ModConflictoBajo/ModA.esp" in res.inventario_mods
    assert "mods/ModConflictoAlto/ModA.esp" in res.inventario_mods
    assert res.inventario_mods["mods/ModAssetsMasivos/"] == "directory"
    assert not any(k.startswith("mods/ModAssetsMasivos/") and k.endswith(".dds") for k in res.inventario_mods)
    assert res.resumen.archivos_omitidos >= 50
    assert res.resumen.bsas_omitidos >= 5


def test_bsa_corrupto_adjunto_o_en_ini_se_incluye_fail_safe(tmp_path: Path) -> None:
    """Si un BSA adjunto a un plugin localizado o listado en INI no se puede parsear, se incluye."""
    from sky_claw.local.mo2 import wb315_recursos as recursos

    assert recursos.bsa_tiene_carpeta_strings(tmp_path / "no_existe.bsa") is None
    corrupto = tmp_path / "corrupto.bsa"
    corrupto.write_bytes(b"NO-ES-BSA")
    assert recursos.bsa_tiene_carpeta_strings(corrupto) is None

    sin_flag = tmp_path / "sin_flag.bsa"
    sin_flag.write_bytes(construir_bsa(["strings"], archive_flags=0x00))
    assert recursos.bsa_tiene_carpeta_strings(sin_flag) is None

    con_strings = tmp_path / "con_strings.bsa"
    con_strings.write_bytes(construir_bsa(["meshes", "Strings\\"]))
    assert recursos.bsa_tiene_carpeta_strings(con_strings) is True

    sin_strings = tmp_path / "sin_strings.bsa"
    sin_strings.write_bytes(construir_bsa(["textures/actor", "sound/voice"]))
    assert recursos.bsa_tiene_carpeta_strings(sin_strings) is False

    # Verificar que en la selección se incluye el corrupto adjunto a plugin localizado
    mo, data, perfil = _crear_perfil_base(tmp_path / "inst", extra_assets=0)
    (mo / "mods/ModConflictoAlto/ModA.bsa").write_bytes(b"TRUNCO")
    activos = vista.habilitados(mo, perfil)
    res = recursos.seleccionar_recursos_wb315(data, [(n, mo / "mods" / n) for n in activos])
    assert "moda.bsa" in res.ganadores


def test_mohidden_en_capa_superior_deja_ganar_al_inferior(tmp_path: Path) -> None:
    """Un archivo `.mohidden` en mod superior no eclipsa al plugin ni al BSA inferior."""
    mo, data, perfil = _crear_perfil_base(tmp_path, extra_assets=0)
    alto = mo / "mods/ModConflictoAlto"
    (alto / "ModA.esp").rename(alto / "ModA.esp.mohidden")
    (alto / "ModA.bsa").rename(alto / "ModA.bsa.mohidden")

    res = vista.resolver(mo, data, perfil=perfil, solo_wb315=True)
    assert res["moda.esp"].archivo == mo / "mods/ModConflictoBajo/ModA.esp"
    assert "moda.bsa" not in res  # ModConflictoBajo/ModA.esp no es localizado y ModA.bsa solo tiene textures/


@pytest.mark.parametrize("bad_rel", ["malo.exe", "bin.dll", "mod.esp.ghost", "BashTags/a.txt", "Bashed Patch, 0.esp"])
def test_fail_closed_intacto_en_mod_con_miles_de_assets(tmp_path: Path, bad_rel: str) -> None:
    """Incluso al filtrar .dds/.nif, los formatos prohibidos siguen fallando cerrado."""
    from sky_claw.local.mo2 import wb315_preparacion as prep
    from sky_claw.local.mo2 import wb315_recursos as recursos

    mo, data, perfil = _crear_perfil_base(tmp_path, extra_assets=100)
    objetivo = mo / "mods/ModAssetsMasivos" / bad_rel
    objetivo.parent.mkdir(parents=True, exist_ok=True)
    objetivo.write_bytes(b"mal")
    activos = vista.habilitados(mo, perfil)
    with pytest.raises(ValueError):
        recursos.seleccionar_recursos_wb315(
            data,
            [(n, mo / "mods" / n) for n in activos],
            validar_formatos=frozenset(prep._FORMATOS),
            incluir_inventario_mods=True,
        )


def test_hardlink_en_asset_no_wb315_sigue_rechazado(tmp_path: Path) -> None:
    from sky_claw.local.mo2 import wb315_preparacion as prep
    from sky_claw.local.mo2 import wb315_recursos as recursos

    mo, data, perfil = _crear_perfil_base(tmp_path, extra_assets=5)
    externo = tmp_path / "externo.dds"
    externo.write_bytes(b"dds")
    os.link(externo, mo / "mods/ModAssetsMasivos/textures/landscape/enlace.dds")
    activos = vista.habilitados(mo, perfil)
    with pytest.raises(ValueError, match="hardlink"):
        recursos.seleccionar_recursos_wb315(
            data,
            [(n, mo / "mods" / n) for n in activos],
            validar_formatos=frozenset(prep._FORMATOS),
            incluir_inventario_mods=True,
        )


def test_exigir_escrituras_admite_cache_solo_de_bsa_materializado(tmp_path: Path) -> None:
    """Tablas extraídas de otro BSA solo se admiten si ese BSA estaba en game/Data antes."""
    cache_base = f"installers/BSA Cache/{copia.RECURSOS['archive']}/"
    extra_cache = "installers/BSA Cache/ModA.bsa/"
    antes = {
        "game/Data/Skyrim.esm": "1" * 64,
        "game/Data/ModA.bsa": "2" * 64,
        "out/": "directory",
    }
    despues = {
        **antes,
        "installers/BSA Cache/": "directory",
        cache_base: "directory",
        cache_base + "Strings/": "directory",
        **{cache_base + "Strings/" + k: v for k, v in copia.RECURSOS["tables"].items()},
        extra_cache: "directory",
        extra_cache + "Strings/": "directory",
        extra_cache + "Strings/moda_english.strings": "3" * 64,
        "game/Data/" + copia.PATCH_NAME: "f" * 64,
        "out/" + copia.PATCH_NAME: "f" * 64,
    }
    copia.exigir_escrituras(antes, despues, tmp_path)

    # Si el BSA no existía en antes -> rechazo fail-closed
    sin_bsa = {k: v for k, v in antes.items() if k != "game/Data/ModA.bsa"}
    despues_sin_bsa = {k: v for k, v in despues.items() if k != "game/Data/ModA.bsa"}
    with pytest.raises(ValueError):
        copia.exigir_escrituras(sin_bsa, despues_sin_bsa, tmp_path)

    # Archivo no .strings bajo BSA Cache -> rechazo fail-closed
    con_ajeno = {**despues, extra_cache + "textures/algo.dds": "4" * 64}
    with pytest.raises(ValueError):
        copia.exigir_escrituras(antes, con_ajeno, tmp_path)


def test_paridad_semantica_con_y_sin_assets_masivos(tmp_path: Path) -> None:
    """Lectura, fuentes, previsión y huella son idénticos con 0 o 5.000 assets sueltos."""
    mo_a, data_a, perfil_a = _crear_perfil_base(tmp_path / "a", extra_assets=0, incluir_bsas_no_strings=False)
    mo_b, data_b, perfil_b = _crear_perfil_base(tmp_path / "b", extra_assets=5_000, incluir_bsas_no_strings=True)

    activos = (*base.PRIMARIOS, "ModA.esp", "ModNoLoc.esp")
    vista_a = vista.resolver(mo_a, data_a, perfil=perfil_a, solo_wb315=False)
    vista_b = vista.resolver(mo_b, data_b, perfil=perfil_b, solo_wb315=True)

    lectura_a = lector.leer(activos, vista_a)
    lectura_b = lector.leer(activos, vista_b)
    ficha = tmp_path / "declaracion.json"
    ficha.write_text("{}", encoding="utf-8")
    prev_a = modelo.prevision(lectura_a, activos, ficha)
    prev_b = modelo.prevision(lectura_b, activos, ficha)

    assert lectura_b.fuentes == lectura_a.fuentes
    assert modelo.huella(prev_b) == modelo.huella(prev_a)
    assert prev_b.masters == prev_a.masters
    assert len(prev_b.registros) == len(prev_a.registros)
    assert "strings/sub/ignorada.strings" not in vista_b
    for k in vista_a:
        es_plugin_raiz = "/" not in k and k.endswith((".esp", ".esm", ".esl"))
        es_string_raiz = (
            k.startswith("strings/") and k.count("/") == 1 and k.endswith((".strings", ".dlstrings", ".ilstrings"))
        )
        if es_plugin_raiz or es_string_raiz:
            assert vista_b[k].sha256 == vista_a[k].sha256


def test_preparacion_seleccion_pasa_paginas_con_mas_de_3000_assets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """wb315_preparacion._seleccion acepta > 3.000 assets sueltos sin tocar el límite de 2.048."""
    from sky_claw.local.mo2 import wb315_preparacion as prep

    mo, data, perfil = _crear_perfil_base(tmp_path, extra_assets=3_200, incluir_bsas_no_strings=True)
    # Ajustar el BSA sellado de prueba al hash real de nuestra copia de test
    bsa_sha = _sha((mo / "mods/RC6 Base - Textos" / copia.RECURSOS["archive"]).read_bytes())
    monkeypatch.setitem(copia.RECURSOS, "sha256", bsa_sha)

    kit = tmp_path / "kit"
    (kit / "base/game").mkdir(parents=True)
    # Mover game/Data dentro de kit/base/game/Data como espera _seleccion
    import shutil

    shutil.copytree(data, kit / "base/game/Data")
    (kit / "base/Skyrim.ini").write_text("[General]\nsLanguage=ENGLISH\n", encoding="utf-8")
    monkeypatch.setattr(prep, "_exigir_kit", lambda: kit)
    monkeypatch.setattr(prep, "disponible", lambda: True)

    orden, activos, inventario = prep._seleccion(mo, perfil)
    assert orden.activos == (*base.PRIMARIOS, "ModA.esp", "ModNoLoc.esp")
    assert orden.inactivos == ("Inactivo.esp",)
    assert "ModAssetsMasivos" in activos
    assert inventario["mods/ModAssetsMasivos/"] == "directory"
    assert not any(k.endswith((".dds", ".nif", ".wav", ".pex", ".txt")) for k in inventario if k.startswith("mods/"))


def test_mohidden_valida_extension_subyacente_en_seleccion_estricta(tmp_path: Path) -> None:
    """Con `validar_formatos`, `*.esp.mohidden`/`*.bsa.mohidden` se admiten y omiten; prohibidos siguen rechazados."""
    from sky_claw.local.mo2 import wb315_preparacion as prep
    from sky_claw.local.mo2 import wb315_recursos as recursos

    mo, data, perfil = _crear_perfil_base(tmp_path, extra_assets=0)
    alto = mo / "mods/ModConflictoAlto"
    (alto / "ModA.esp").rename(alto / "ModA.esp.mohidden")
    (alto / "ModA.bsa").rename(alto / "ModA.bsa.mohidden")
    activos = vista.habilitados(mo, perfil)

    res = recursos.seleccionar_recursos_wb315(
        data,
        [(n, mo / "mods" / n) for n in activos],
        validar_formatos=frozenset(prep._FORMATOS),
        incluir_inventario_mods=True,
    )
    assert res.ganadores["moda.esp"].archivo == mo / "mods/ModConflictoBajo/ModA.esp"

    for oculto_malo in ("script.exe.mohidden", "Bashed Patch, 0.esp.mohidden"):
        mo_bad, data_bad, perfil_bad = _crear_perfil_base(tmp_path / oculto_malo.replace(" ", "_"), extra_assets=0)
        (mo_bad / "mods/ModConflictoAlto" / oculto_malo).write_bytes(b"mal")
        with pytest.raises(ValueError, match="fuera del alcance"):
            recursos.seleccionar_recursos_wb315(
                data_bad,
                [(n, mo_bad / "mods" / n) for n in vista.habilitados(mo_bad, perfil_bad)],
                validar_formatos=frozenset(prep._FORMATOS),
                incluir_inventario_mods=True,
            )
