"""Contrato de la entrega de fuentes. Sin red, binarios del juego ni recetas de laboratorio."""

from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parents[1]
PAQUETE = RAIZ / "auxiliares" / "wb315"
VERSION = "315.0.61.2"
COMMIT = "9b3e1c57a28f60580a6f15a7c0f5650a91781c89"
ZIP_SHA = "e044b7a595f32bf6936c966bac633a1aa803fff57bcb17eb192e2113c343370d"
EXE_SHA = "1f49fc4e29b1d618c88e3c47720b3b7f071d7f74088be4245d3771f979ef3ace"
ARBOL_SHA = "f76520dc517eb89b2437fa7b7a9239680a14614d3b36ab97f6d4800086bf4904"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_publicable_solo_codigo_y_avisos_sin_binarios_ni_datos_de_partida():
    assert (PAQUETE / "compilar.py").is_file(), "Falta una receta ejecutable fuera del laboratorio"
    from auxiliares.wb315 import compilar as c

    receta = c.receta()
    nombres = {
        p.relative_to(PAQUETE).as_posix() for p in PAQUETE.rglob("*") if p.is_file() and "__pycache__" not in p.parts
    }
    assert nombres == {
        "compilar.py",
        "README.md",
        "procedencia.json",
        "LICENSE",
        ".gitattributes",
        *("adaptacion/" + n for n in receta["adaptacion"]),
    }
    assert (PAQUETE / "LICENSE").read_text("utf8") == (RAIZ / "LICENSE").read_text("utf8")
    assert "GPL-3.0-or-later" in (PAQUETE / "README.md").read_text("utf8")
    assert not any(
        p.endswith((".exe", ".dll", ".pyd", ".esl", ".esp", ".esm", ".bsa", ".whl", ".7z", ".zip")) for p in nombres
    )
    assert len(receta["adaptacion"]) == 17
    assert len(receta["oficiales"]) == 171
    assert len(receta["ruedas"]) == 21
    assert c.COMMIT == COMMIT == receta["inventario"]["upstream_commit"]
    assert (c.VERSION, c.ZIP_SHA, c.EXE_SHA, c.ARBOL_SHA) == (VERSION, ZIP_SHA, EXE_SHA, ARBOL_SHA)
    assert receta["inventario"]["license_id"] == "GPL-3.0-or-later"
    assert receta["inventario"]["gitlinks_required"] == []
    assert not any("tests/" in n for n in receta["oficiales"])
    assert {"Mopy/LICENSE-THIRD-PARTY", "Mopy/bash/images/ICON_LICENSES.md", "LICENSE.md"} <= receta["oficiales"].keys()
    assert not any(
        receta["inventario"][k] for k in ("binary_included", "legal_certification", "public_distribution_satisfied")
    )
    partes = c.adaptacion(PAQUETE / "adaptacion", receta["adaptacion"])
    assert {k: _sha(v) for k, v in partes.items()} == receta["adaptacion"]
    assert {v["sha256"] for v in receta["ruedas"].values()} == {
        s.split(" --hash=sha256:")[1] for s in partes["requirements-wb315.lock"].decode().splitlines()
    }
    for nombre, entrada in receta["ruedas"].items():
        assert nombre.endswith(".whl") and entrada["url"].startswith("https://files.pythonhosted.org/packages/")
        assert entrada["url"].endswith("/" + nombre)
    assert "lxml" not in partes["requirements-wb315.lock"].decode().lower()
    for nombre, datos in partes.items():
        if nombre.endswith((".py", ".spec")):
            compile(datos, nombre, "exec")


def _archivo(entradas: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for k, d in entradas.items():
            z.writestr("wrye-bash-" + COMMIT + "/" + k, d)
    return buf.getvalue()


def test_zip_original_solo_incluye_los_archivos_identificados():
    from auxiliares.wb315 import compilar as c

    archivo = _archivo({"LICENSE.md": b"licencia\n", "Mopy/bash/tests/test.py": b"test", "ajeno": b"otro"})
    assert c.originales(archivo, {"LICENSE.md": _sha(b"licencia\n")}) == {"LICENSE.md": b"licencia\n"}


@pytest.mark.parametrize("error", ["modificado", "faltante", "alias", "otro_commit", "cifrado", "enlace"])
def test_un_origen_ambiguo_o_cambiado_se_rechaza(error):
    from auxiliares.wb315 import compilar as c

    valores = {"LICENSE.md": b"OK"}
    if error == "alias":
        valores["license.md"] = b"OK"
    if error == "faltante":
        valores = {}
    if error == "modificado":
        valores["LICENSE.md"] = b"otra licencia"
    contenido = _archivo(valores)
    if error == "otro_commit":
        contenido = contenido.replace(COMMIT.encode(), b"a" * 40)
    if error in {"cifrado", "enlace"}:
        inicio = contenido.index(b"PK\x01\x02")
        pos, nuevo = (
            (inicio + 8, b"\x01\x00") if error == "cifrado" else (inicio + 38, (0o120777 << 16).to_bytes(4, "little"))
        )
        contenido = contenido[:pos] + nuevo + contenido[pos + len(nuevo) :]
    with pytest.raises(ValueError):
        c.originales(contenido, {"LICENSE.md": _sha(b"OK")})


def test_adaptacion_controlada_no_sustituye_el_algoritmo():
    from auxiliares.wb315 import compilar as c

    nombre = "Mopy/bash/patcher/patchers/mergers.py"
    datos = b"# cabecera\nclass Prueba: pass\n"
    assert c.adaptar(nombre, datos) == b"# cabecera\r\nclass Prueba: pass\r\n"
    with pytest.raises(ValueError):
        c.adaptar("Mopy/bash/parsers.py", datos)


def test_no_sobrescribe_destino_ni_acepta_fuentes_reempaquetadas(tmp_path, monkeypatch):
    from auxiliares.wb315 import compilar as c

    destino = tmp_path / "resultado"
    destino.mkdir()
    previo = destino / "original.txt"
    previo.write_bytes(b"sin cambios")
    archivo = tmp_path / "origen.zip"
    archivo.write_bytes(_archivo({"LICENSE.md": b"otro"}))
    monkeypatch.setattr(c.subprocess, "run", lambda *a, **k: pytest.fail("Se ejecutó contenido sin verificar"))
    monkeypatch.setattr(c, "descargar", lambda *a, **k: pytest.fail("El modo local intentó descargar"))
    for ruta in (destino, tmp_path / "nuevo"):
        assert c.main(["--upstream", str(archivo), "--destino", str(ruta), "--solo-fuentes"]) != 0
    assert list(destino.iterdir()) == [previo] and previo.read_bytes() == b"sin cambios"
    assert not (tmp_path / "nuevo").exists()


def test_rechazo_de_adaptacion_modificada_y_rueda_ajena(tmp_path):
    from auxiliares.wb315 import compilar as c

    p = tmp_path / "bootstrap_portable.py"
    p.write_bytes(b"modificado\n")
    with pytest.raises(ValueError, match="huella"):
        c.adaptacion(tmp_path, {p.name: _sha(b"original\n")})
    ubicacion = tmp_path / "local"
    ubicacion.mkdir()
    (ubicacion / "x.whl").write_bytes(b"incorrecto")
    with pytest.raises(ValueError, match="huella"):
        c.ruedas(
            {"x.whl": {"sha256": _sha(b"ok"), "url": "https://files.pythonhosted.org/packages/x.whl"}},
            ubicacion,
            tmp_path / "wheels",
        )
    assert not (tmp_path / "wheels/x.whl").exists()


def test_no_hay_descargas_implicitas(tmp_path):
    from auxiliares.wb315 import compilar as c

    with pytest.raises(SystemExit) as error:
        c.main(["--destino", str(tmp_path / "salida")])
    assert error.value.code == 2
    with pytest.raises(SystemExit) as error:
        c.main(["--descargar", "--destino", str(tmp_path / "salida")])
    assert error.value.code == 2


def test_ejemplos_sin_padres_ambiguos_y_con_ubicacion_externa(tmp_path, monkeypatch):
    """La ruta copiada del README debe pasar las mismas reglas que se documentan."""
    import re

    from auxiliares.wb315 import compilar as c

    padre = tmp_path / "Guía con espacios"
    paquete = padre / "wb315"
    paquete.mkdir(parents=True)
    monkeypatch.chdir(padre)
    monkeypatch.setattr(c, "RAIZ", paquete)
    ejemplos = re.findall(r"^py -3\.11 -I -B -X utf8 (.+)$", (PAQUETE / "README.md").read_text("utf8"), re.M)
    assert len(ejemplos) == 2
    for ejemplo in ejemplos:
        argv = ejemplo.replace("\\", "/").split()
        destino = Path(argv[argv.index("--destino") + 1])
        assert c._destino(destino).parent == padre
        assert Path(argv[0]).absolute() == paquete / "compilar.py"
        assert ".." not in argv[0]
        for opcion in ("--upstream", "--ruedas"):
            if opcion in argv:
                assert ".." not in Path(argv[argv.index(opcion) + 1]).parts


def test_no_agrega_el_auxiliar_a_las_dos_entregas_de_sky_claw():
    from scripts.verificar_entrega import _OBLIGATORIOS, RUTAS_FUENTE, verificar_archivo_fuentes

    assert all(not p.startswith("auxiliares") for p in RUTAS_FUENTE)
    with zipfile.ZipFile(io.BytesIO(), "w") as z:
        z.comment = COMMIT.encode()
        for name in _OBLIGATORIOS:
            z.writestr(name, b"ejemplo")
        verificar_archivo_fuentes(z, COMMIT)
        z.writestr("auxiliares/wb315/compilar.py", b"independiente")
        with pytest.raises(ValueError, match="ajeno"):
            verificar_archivo_fuentes(z, COMMIT)


def test_un_informe_de_exito_no_sustituye_los_archivos_ni_el_contrato(tmp_path, monkeypatch):
    import json

    from auxiliares.wb315 import compilar as c

    carpeta = tmp_path / "dist" / c.PRODUCTO
    carpeta.mkdir(parents=True)
    exe = c.PRODUCTO + ".exe"
    assert c.ARCHIVOS_PRODUCTO == 324
    monkeypatch.setattr(c, "ARCHIVOS_PRODUCTO", 2)
    datos = {exe: b"ejemplo", "1": b"modulo"}
    hashes = {k: _sha(v) for k, v in datos.items()}
    esperado = _sha(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode())
    monkeypatch.setattr(c, "EXE_SHA", hashes[exe])
    monkeypatch.setattr(c, "ARBOL_SHA", esperado)
    for nombre, contenido in datos.items():
        (carpeta / nombre).write_bytes(contenido)
    informe = tmp_path / "verification.json"
    prueba = dict(
        files=hashes,
        version=VERSION,
        inventory_sha256=esperado,
        exe_sha256=hashes[exe],
        installed=False,
        legal_certification=False,
        engine_run=False,
        public_distribution_satisfied=False,
        smoke="--help",
    )
    informe.write_text(json.dumps(prueba), encoding="utf8")
    assert c.verificar_resultado(tmp_path) == hashes
    for k in ("engine_run", "public_distribution_satisfied", "legal_certification", "installed"):
        informe.write_text(json.dumps({**prueba, k: True}), encoding="utf8")
        with pytest.raises(ValueError, match="informe"):
            c.verificar_resultado(tmp_path)
    informe.write_text(json.dumps(prueba), encoding="utf8")
    (carpeta / "1").write_bytes(b"otro archivo")
    with pytest.raises(ValueError, match="directorio"):
        c.verificar_resultado(tmp_path)
    (carpeta / "1").write_bytes(datos["1"])
    (carpeta / "inesperado.dll").write_bytes(b"ajeno")
    with pytest.raises(ValueError, match="archivos"):
        c.verificar_resultado(tmp_path)


def test_resultado_con_nombres_iguales_y_distintos_bytes_no_reemplaza_una_fuente():
    from auxiliares.wb315 import compilar as c

    with pytest.raises(ValueError, match="ZIP"):
        c.empaquetar({"LICENSE.md": b"cambio"})
    with pytest.raises(ValueError, match="huella"):
        c._verificar(b"distinto", ZIP_SHA, "cambio")
