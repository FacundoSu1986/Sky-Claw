"""Vista de archivos en sitio del auxiliar de listas, sin cargar datos de Skyrim."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest


def _vista(tmp_path: Path):
    from auxiliares.wb315_lectura import vista

    salida = tmp_path / "sesion"
    salida.mkdir()
    base = tmp_path / "juego" / "Data"
    mod = tmp_path / "módulos" / "Norte"
    base.mkdir(parents=True)
    mod.mkdir(parents=True)
    orden = ["Skyrim.esm", "Norte.esp"]
    files = {}
    for nombre, directorio in zip(orden, (base, mod), strict=True):
        archivo = directorio / nombre
        archivo.write_bytes(b"TES4" + nombre.encode())
        files[nombre] = {"path": str(archivo), "sha256": hashlib.sha256(archivo.read_bytes()).hexdigest()}
    doc = {"files": files, "order": orden.copy(), "inactive": [], "active": orden, "profile": "Jugadora Ñ", "schema": 1}
    return vista, salida, doc


def _leer(v, salida, doc):
    datos = json.dumps(doc).encode()
    (salida / "vista.json").write_bytes(datos)
    return v.leer(salida, hashlib.sha256(datos).hexdigest())


def test_lee_solo_los_ganadores_sin_duplicarlos(tmp_path):
    v, salida, doc = _vista(tmp_path)
    resultado = _leer(v, salida, doc)
    assert resultado == doc
    assert list(salida.iterdir()) == [salida / "vista.json"]
    assert {p.name for p in tmp_path.rglob("*.esp")} == {"Norte.esp"}
    assert not list(salida.rglob("*.esp"))


@pytest.mark.parametrize(
    "caso",
    [
        "clave",
        "extra",
        "ruta",
        "sin_hash",
        "duplicado",
        "contenido",
        "inactivo",
        "local",
        "ausente",
        "nombre",
        "parche",
        "perfil",
        "schema",
    ],
)
def test_una_seleccion_ambigua_o_ajena_falla_antes_de_abrir_wb(tmp_path, caso):
    v, salida, doc = _vista(tmp_path)
    key = "Norte.esp"
    d = doc["files"][key]
    p = Path(d["path"])
    if caso == "clave":
        doc["otros"] = []
    if caso == "extra":
        d["ejecutar"] = True
    if caso == "ruta":
        d["path"] = "../Norte.esp"
    if caso == "sin_hash":
        d.pop("sha256")
    if caso == "duplicado":
        doc["files"]["norte.ESP"] = d
    if caso == "contenido":
        p.write_bytes(b"distinto")
    if caso == "inactivo":
        doc["active"].pop()
    if caso == "local":
        (salida / key).write_bytes(p.read_bytes())
        d["path"] = str(salida / key)
    if caso == "ausente":
        doc["active"].append("Falta.esp")
    if caso in {"nombre", "parche"}:
        nuevo = "Bashed Patch, 0.esp" if caso == "parche" else "Sur.esp"
        doc["files"][nuevo] = doc["files"].pop(key)
        doc["active"][-1] = nuevo
        if caso == "parche":
            otro = p.with_name(nuevo)
            otro.write_bytes(p.read_bytes())
            d["path"] = str(otro)
    if caso == "perfil":
        doc["profile"] = "../perfil"
    if caso == "schema":
        doc["schema"] = True
    with pytest.raises(ValueError):
        _leer(v, salida, doc)
    assert not (salida / "result.json").exists()


def test_el_segundo_cotejo_detecta_drift_sin_modificar_el_archivo(tmp_path):
    v, salida, doc = _vista(tmp_path)
    primero = _leer(v, salida, doc)
    p = Path(primero["files"]["Skyrim.esm"]["path"])
    huella = hashlib.sha256((salida / "vista.json").read_bytes()).hexdigest()
    p.write_bytes(b"nuevo")
    with pytest.raises(ValueError, match="cambi"):
        v.leer(salida, huella)
    assert p.read_bytes() == b"nuevo"
    with pytest.raises(ValueError, match="vista"):
        v.leer(salida, "0" * 64)


def _tabla(nombre, contenido=b"Norte\0"):
    import struct

    datos = contenido if nombre.endswith(".strings") else struct.pack("<I", len(contenido)) + contenido
    return struct.pack("<IIII", 1, len(datos), 123, 0) + datos


@pytest.mark.parametrize("ext", ["strings", "ilstrings", "dlstrings"])
def test_tabla_en_memoria_con_la_interfaz_de_wb(ext):
    from auxiliares.wb315_lectura.recursos import Tabla

    nombre = f"Norte_English.{ext}"
    raw = _tabla(nombre)
    with Tabla(nombre, raw) as stream:
        assert stream.cext == "." + ext
        assert stream.stail == nombre
        assert stream.read() == raw
        assert stream.sha256 == hashlib.sha256(raw).hexdigest()
    with Tabla(nombre, b"\0" * 8) as empty:
        assert empty.read() == b"\0" * 8


@pytest.mark.parametrize("caso", ["corto", "largo", "offset", "nulo", "prefijo", "tipo", "truncado", "desborde"])
def test_tabla_incompleta_se_rechaza(caso):
    from auxiliares.wb315_lectura.recursos import Tabla

    nombre = "Norte_English.dlstrings"
    raw = _tabla(nombre)
    if caso == "corto":
        raw = b"x"
    if caso == "largo":
        raw += b"\0"
    if caso == "offset":
        raw = raw[:12] + b"\xff" * 4 + raw[16:]
    if caso == "nulo":
        raw = raw[:-1] + b"x"
    if caso == "prefijo":
        raw = raw[:16] + b"\0" * 4 + raw[20:]
    if caso == "tipo":
        nombre = "settings.ini"
    if caso == "truncado":
        raw = raw[:-1]
    if caso == "desborde":
        raw = b"\xff" * 4 + raw[4:]
    with pytest.raises(ValueError):
        Tabla(nombre, raw)


def test_precedencia_suelta_y_despues_bsa_ganador_sin_cache(tmp_path):
    from types import SimpleNamespace

    from auxiliares.wb315_lectura.recursos import seleccionar

    names = [f"Norte_English.{x}" for x in ("strings", "dlstrings", "ilstrings")]
    hojas = [str(Path("Strings") / n) for n in names]
    suelta = tmp_path / names[0]
    suelta.write_bytes(_tabla(names[0], b"libre\0"))

    def bsa(filename):
        archivo = tmp_path / filename
        datos = [_tabla(n, filename.encode() + b"\0") for n in names]
        archivo.write_bytes(b"".join(datos))
        regs = []
        for i, n in enumerate(names):
            r = SimpleNamespace(
                raw_file_data_offset=sum(map(len, datos[:i])),
                raw_data_size=lambda i=i: len(datos[i]),
                compression_toggle=lambda: False,
            )
            regs.append((n, r))

        class Ejemplo:
            abs_path = archivo
            fn_key = filename
            bsa_folders = {}
            bsa_header = SimpleNamespace(is_compressed=lambda: False, embed_filenames=lambda: False)

            def _load_bsa(self):
                pass

            def _map_files_to_folders(self, paths):
                return paths

            def _map_assets_to_folders(self, paths):
                return {"Strings": [(k, r) for k, r in regs if str(Path("Strings") / k) in paths]}

            def has_assets(self, paths):
                return list(paths)

        return Ejemplo()

    primero, ultimo = bsa("a.bsa"), bsa("b.bsa")
    bsa_lo = {primero: 1, ultimo: 2}
    audit = {}
    rutas = {hojas[0].lower(): suelta}
    tablas = seleccionar(hojas, rutas, [primero, ultimo], bsa_lo, audit)
    assert list(t.stail for t in tablas) == names
    assert [t.getvalue() for t in tablas] == [suelta.read_bytes(), *[_tabla(n, b"b.bsa\0") for n in names[1:]]]
    assert audit[hojas[0].lower().replace("\\", "/")]["source"] == "loose"
    assert {f.name for f in tmp_path.iterdir()} == {"a.bsa", "b.bsa", names[0]}
    with pytest.raises(ValueError, match="Faltan"):
        seleccionar(hojas, rutas, [], {}, {})
    ultimo.abs_path.write_bytes(b"X")
    with pytest.raises(ValueError):
        seleccionar(hojas, rutas, [primero, ultimo], bsa_lo, {})


def test_edicion_de_lectura_se_entrega_separada():
    import tomllib

    raiz = Path(__file__).resolve().parents[1]
    with (raiz / "pyproject.toml").open("rb") as stream:
        config = tomllib.load(stream)
    excluidos = config["tool"]["hatch"]["build"]["targets"]["sdist"]["exclude"]
    assert "/auxiliares/wb315_lectura/" in excluidos
    assert "/tests/test_wb315_lectura_externa.py" in excluidos


def test_no_reutiliza_version_ni_admite_un_zip_base_distinto():
    from auxiliares.wb315 import compilar
    from auxiliares.wb315_lectura import edicion

    assert edicion.VERSION != "315.0.61.2"
    assert compilar.ZIP_SHA == "e044b7a595f32bf6936c966bac633a1aa803fff57bcb17eb192e2113c343370d"
    with pytest.raises(ValueError, match="base"):
        edicion.adaptar(b"zip ajeno")


def test_edicion_externa_no_reemplaza_la_guarda_ni_el_algoritmo():
    from auxiliares.wb315 import compilar
    from auxiliares.wb315_lectura import edicion

    originales = compilar.adaptacion(compilar.RAIZ / "adaptacion", compilar.receta()["adaptacion"])
    archivo = "portable315/bridge_entry.py"
    antes = originales[archivo].decode()
    despues = edicion.adaptar_entrada(antes)
    assert 'VERSION = "wb315-ll-read/1"' in despues
    assert '"view_sha256"' in despues
    assert (
        despues[despues.index("class Guard") : despues.index("def run(")]
        == antes[antes.index("class Guard") : antes.index("def run(")]
    )
    for dato in [
        "sys.addaudithook(guard)",
        "guard = Guard(root, output)",
        "if guard.violations:",
        "if digest(merger) != MERGER_SHA256:",
        "if any(graphical(name) for name in sys.modules):",
    ]:
        assert antes.count(dato) == despues.count(dato) == 1
    assert despues.count("verify_inputs(root, request)") == 3
    assert "9867946a48a96010d2b4cbbe3266cd7194297e9535ecd62f24fb3d96dc511b4a" in despues
    compile(despues, archivo, "exec")


def test_la_lista_oficial_derivada_debe_coincidir_con_los_activos_y_el_orden(tmp_path):
    from auxiliares.wb315_lectura import vista

    from sky_claw.local.mo2 import wb315_lista_ampliada as lista

    juego = tmp_path / "game"
    juego.mkdir()
    cc = juego / "Skyrim.ccc"
    activos = [*lista.PRIMARIOS, "Norte.esp"]
    cc.write_bytes(lista.lineas(lista.CONTENIDO))
    vista.exigir_primarios(tmp_path, activos)
    with pytest.raises(ValueError):
        vista.exigir_primarios(tmp_path, activos[:5] + activos[6:])
    with pytest.raises(ValueError):
        vista.exigir_primarios(tmp_path, [*activos[:5], *reversed(activos[5:])])
    for datos in [b"", lista.lineas(lista.CONTENIDO[:3]), lista.lineas((*lista.CONTENIDO, "otro.esp"))]:
        cc.write_bytes(datos)
        with pytest.raises(ValueError):
            vista.exigir_primarios(tmp_path, activos)


def test_orden_total_con_inactivo_explicito_no_lo_activa(tmp_path):
    v, salida, doc = _vista(tmp_path)
    p = Path(doc["files"]["Norte.esp"]["path"]).with_name("Testigo.esp")
    p.write_bytes(b"TES4Testigo")
    doc["order"].insert(1, p.name)
    doc["inactive"] = [p.name]
    doc["files"][p.name] = {"path": str(p), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
    assert _leer(v, salida, doc)["active"] == ["Skyrim.esm", "Norte.esp"]
    for campo, mal in [
        ("inactive", []),
        ("inactive", [p.name, p.name]),
        ("active", doc["order"]),
        ("order", doc["active"]),
        ("order", [*doc["order"], p.name]),
        ("order", [p.name, "Skyrim.esm", "Norte.esp"]),
    ]:
        with pytest.raises(ValueError):
            _leer(v, salida, {**doc, campo: mal})


def test_la_receta_de_lectura_es_explicita_y_exige_su_propio_inventario(tmp_path, monkeypatch):
    from auxiliares.wb315 import compilar as c
    from auxiliares.wb315_lectura import edicion

    # Ninguna descarga ni ejecución de código externo en esta prueba.
    seen = []
    monkeypatch.setattr(c, "descargar", lambda url: b"zip original")
    monkeypatch.setattr(c, "fuentes", lambda datos, meta: {"verify_wb315.py": b"base"})
    monkeypatch.setattr(c, "empaquetar", lambda files: b"fuentes base")

    def adaptar(base):
        seen.append(base)
        return {"verify_wb315.py": b"segundo verificador"}

    monkeypatch.setattr(edicion, "adaptar", adaptar)
    destino = tmp_path / "fuentes"
    assert c.main(["--lectura", "--solo-fuentes", "--descargar", "--destino", str(destino)]) == 1
    assert seen == [b"fuentes base"] and not destino.exists()
    assert edicion.ZIP_SHA != c.ZIP_SHA and edicion.EXE_SHA != c.EXE_SHA and edicion.ARBOL_SHA != c.ARBOL_SHA


def test_entorno_reutilizado_con_comtypes_generado_no_es_una_base_valida(tmp_path):
    from auxiliares.wb315 import compilar as base
    from auxiliares.wb315_lectura import edicion

    receta = base.adaptacion(base.RAIZ / "adaptacion", base.receta()["adaptacion"])
    salida = edicion.adaptar_reconstruccion(receta["rebuild_wb315.py"].decode())
    compile(salida, "rebuild_wb315.py", "exec")
    assert salida.index("comtypes/gen") < salida.index("installed = list(metadata.distributions())")
    assert '"comtypes.gen" in modules' in salida


def test_receta_y_diagnostico_exigen_el_mismo_binario_y_el_arbol_completo():
    from auxiliares.wb315_lectura import edicion

    from sky_claw.local.mo2 import wb315_externo as x

    assert (x.VERSION, x._IMAGEN, x._ARBOL, x._CANTIDAD) == (
        edicion.VERSION,
        edicion.EXE_SHA,
        edicion.ARBOL_SHA,
        edicion.CANTIDAD,
    )
