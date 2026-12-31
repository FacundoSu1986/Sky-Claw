"""El auxiliar tiene que salir igual en cualquier Windows. Usa un ejecutable de ejemplo, sin código ni red.

PyInstaller le pide a Windows que agregue los recursos. El orden de las secciones, la página de códigos y el relleno
dependen de cada PC. ``pefile`` lee el resultado por su cuenta para no creerle a la misma función que lo escribe.
"""

from __future__ import annotations

import hashlib
import json
import struct
import subprocess
import sys
from pathlib import Path

import pefile
import pytest
from auxiliares.wb315 import compilar as c
from auxiliares.wb315_lectura import edicion

from sky_claw.local.mo2 import wb315_compilacion as compilacion

ICONO, GRUPO, VERSION, MANIFIESTO = 3, 14, 16, 24
RECURSOS = {
    (ICONO, 1, 0): b"primer icono" * 9,
    (ICONO, 2, 0): b"segundo icono" * 7,
    (GRUPO, 1, 0): b"grupo de iconos!",
    (VERSION, 1, 0): b"version de prueba.",
    (MANIFIESTO, 1, 1033): b"<assembly/>",
}
CODIGO, DATOS, MOVIBLES = b"\x90" * 0x3F0, b"datos" * 300, b"\x00\x10\x00\x00\x0c\x00\x00\x00\x08\xa0\x00\x00"
PAQUETE = b"MEI" + b"programa adjunto" * 41


def _seccion(rva: int, *, pagina: int, alinear: int, relleno: bytes, fecha: int, nombres: bool) -> bytes:
    """Escribe el árbol recursivamente y no por niveles. Es otro acomodo válido de los mismos recursos."""
    arbol: dict[int, dict[int, dict[int, bytes]]] = {}
    for (tipo, ident, idioma), datos in RECURSOS.items():
        arbol.setdefault(tipo, {}).setdefault(ident, {})[idioma] = datos
    salida = bytearray()

    def poner(rama) -> int:
        lugar = len(salida)
        if isinstance(rama, bytes):
            salida.extend(bytes(16))
            salida.extend(relleno * (-len(salida) % alinear))
            struct.pack_into("<IIII", salida, lugar, rva + len(salida), len(rama), pagina, 0)
            salida.extend(rama + relleno * (-len(rama) % 4))
            return lugar
        salida.extend(struct.pack("<IIHHHH", 0, fecha, 0, 0, int(nombres), len(rama) - int(nombres)))
        salida.extend(bytes(8 * len(rama)))
        for i, (clave, hija) in enumerate(rama.items()):
            marca = 0 if isinstance(hija, bytes) else 1 << 31
            struct.pack_into("<II", salida, lugar + 16 + 8 * i, clave, poner(hija) | marca)
        return lugar

    poner(arbol)
    return bytes(salida)


def _programa(
    *,
    recursos_al_final: bool = False,
    pagina: int = 1252,
    alinear: int = 4,
    relleno: bytes = b"\0",
    fecha: int = 0,
    nombres: bool = False,
    seccion: bytes = b".rsrc",
) -> bytes:
    """Un PE de 64 bits con dos secciones fijas, las dos que mueve Windows y un paquete adjunto."""
    paso = 0x1000
    rva_recursos = 0x4000 if recursos_al_final else 0x3000
    crudo = _seccion(rva_recursos, pagina=pagina, alinear=alinear, relleno=relleno, fecha=fecha, nombres=nombres)
    rva_movibles = 0x3000 if recursos_al_final else 0x3000 + (len(crudo) + paso - 1) // paso * paso
    fijas = [(b".text", 0x1000, CODIGO, 0x60000020), (b".data", 0x2000, DATOS, 0xC0000040)]
    moviles = [(seccion, rva_recursos, crudo, 0x40000040), (b".reloc", rva_movibles, MOVIBLES, 0x42000040)]
    tabla, cuerpo = b"", b""
    for nombre, rva, datos, clase in fijas + (moviles[::-1] if recursos_al_final else moviles):
        lleno = datos + bytes(-len(datos) % 0x200)
        tabla += struct.pack(
            "<8sIIIIIIHHI", nombre, len(datos), rva, len(lleno), 0x400 + len(cuerpo), 0, 0, 0, 0, clase
        )
        cuerpo += lleno
    directorios = [(0, 0)] * 16
    directorios[2], directorios[5] = (rva_recursos, len(crudo)), (rva_movibles, len(MOVIBLES))
    opcional = struct.pack("<HBBIIIII", 0x20B, 14, 0, 0x400, 7, 0, 0x1000, 0x1000)
    opcional += struct.pack("<QIIHHHHHHIIIIHH", 0x140000000, paso, 0x200, 6, 0, 0, 0, 6, 0, 0, 7, 0x400, 99, 3, 0x160)
    opcional += struct.pack("<QQQQII", 1 << 20, 1 << 12, 1 << 20, 1 << 12, 0, 16)
    opcional += b"".join(struct.pack("<II", *d) for d in directorios)
    cabecera = b"MZ".ljust(0x3C, b"\0") + struct.pack("<I", 0x80)
    cabecera = cabecera.ljust(0x80, b"\0") + b"PE\0\0"
    cabecera += struct.pack("<HHIIIHH", 0x8664, 4, 1_798_243_200, 0, 0, len(opcional), 0x22) + opcional + tabla
    return cabecera.ljust(0x400, b"\0") + cuerpo + PAQUETE


VARIANTES = {
    "igual": {},
    "recursos al final": {"recursos_al_final": True},
    "otra página de códigos": {"pagina": 65001},
    "sin página de códigos y al final": {"pagina": 0, "recursos_al_final": True},
    "datos alineados a 16": {"alinear": 16},
    "relleno con letras": {"relleno": b"P", "alinear": 8},
    "con fecha": {"fecha": 1_700_000_000},
}


def _recursos(pe: pefile.PE) -> dict[tuple[int, int, int], bytes]:
    return {
        (t.id, n.id, i.id): pe.get_data(i.data.struct.OffsetToData, i.data.struct.Size)
        for t in pe.DIRECTORY_ENTRY_RESOURCE.entries
        for n in t.directory.entries
        for i in n.directory.entries
    }


@pytest.mark.parametrize("caso", VARIANTES)
def test_el_mismo_programa_queda_igual_venga_del_windows_que_venga(caso):
    otra_pc, referencia = _programa(**VARIANTES[caso]), _programa()
    assert (otra_pc == referencia) == (caso == "igual")
    assert _recursos(pefile.PE(data=otra_pc)) == RECURSOS
    assert c.forma_unica(otra_pc) == c.forma_unica(referencia)


def test_la_forma_unica_conserva_el_programa_y_es_un_ejecutable_valido():
    antes, datos = pefile.PE(data=_programa(recursos_al_final=True)), c.forma_unica(_programa(recursos_al_final=True))
    pe = pefile.PE(data=datos)
    assert [s.Name.rstrip(b"\0") for s in pe.sections] == [b".text", b".data", b".rsrc", b".reloc"]
    assert _recursos(pe) == RECURSOS
    paginas = {
        i.data.struct.CodePage
        for t in pe.DIRECTORY_ENTRY_RESOURCE.entries
        for n in t.directory.entries
        for i in n.directory.entries
    }
    assert paginas == {1252}
    for vieja, nueva in zip(antes.sections[:2], pe.sections[:2], strict=True):
        assert vieja.get_data() == nueva.get_data() and vieja.VirtualAddress == nueva.VirtualAddress
    assert pe.sections[3].get_data()[: len(MOVIBLES)] == MOVIBLES
    assert datos[pe.get_overlay_data_start_offset() :] == PAQUETE
    # Las secciones van seguidas, sin pisarse, y la cabecera las describe.
    for s, siguiente in zip(pe.sections, pe.sections[1:], strict=False):
        assert s.PointerToRawData + s.SizeOfRawData == siguiente.PointerToRawData
        assert s.VirtualAddress + s.Misc_VirtualSize <= siguiente.VirtualAddress
    opcional, reloc = pe.OPTIONAL_HEADER, pe.sections[3]
    recursos, movibles = opcional.DATA_DIRECTORY[2], opcional.DATA_DIRECTORY[5]
    assert (recursos.VirtualAddress, recursos.Size) == (pe.sections[2].VirtualAddress, pe.sections[2].Misc_VirtualSize)
    assert (movibles.VirtualAddress, movibles.Size) == (reloc.VirtualAddress, len(MOVIBLES))
    assert opcional.SizeOfImage == reloc.VirtualAddress + 0x1000
    assert opcional.SizeOfInitializedData == sum(s.SizeOfRawData for s in pe.sections[1:])
    assert pe.verify_checksum() and opcional.CheckSum != 0


def test_repetirla_no_cambia_nada():
    una = c.forma_unica(_programa(pagina=0))
    assert c.forma_unica(una) == una


@pytest.mark.parametrize("caso", ["con nombre", "sin recursos", "cortado", "no es un programa", "vacío"])
def test_un_programa_con_otra_estructura_se_rechaza(caso):
    datos = {
        "con nombre": _programa(nombres=True),
        "sin recursos": _programa(seccion=b".otra"),
        "cortado": _programa()[:0x900],
        "no es un programa": b"PK" + _programa()[2:],
        "vacío": b"",
    }[caso]
    with pytest.raises(c.ResultadoAjenoError, match="estructura"):
        c.forma_unica(datos)


def _sha(datos: bytes) -> str:
    return hashlib.sha256(datos).hexdigest()


def _arbol(hashes: dict[str, str]) -> str:
    return _sha(json.dumps(hashes, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())


EXE = c.PRODUCTO + ".exe"


@pytest.fixture
def compilado(tmp_path, monkeypatch):
    """El resultado que deja PyInstaller en otra PC, con las dos identidades de esta edición de ejemplo."""
    biblioteca, original = b"biblioteca", b"programa de la primera PC"
    unico = c.forma_unica(_programa())
    monkeypatch.setattr(c, "ARCHIVOS_PRODUCTO", 2)
    for exe, arbol, datos in (("EXE_SHA", "ARBOL_SHA", original), ("EXE_UNICO_SHA", "ARBOL_UNICO_SHA", unico)):
        monkeypatch.setattr(c, exe, _sha(datos))
        monkeypatch.setattr(c, arbol, _arbol({EXE: _sha(datos), "biblioteca": _sha(biblioteca)}))
    pedidos: list[list[str]] = []

    class Compilado:
        carpeta = tmp_path / "dist" / c.PRODUCTO
        ayuda = b"uso: --run-root"

        def dejar(self, programa: bytes, otra: bytes = biblioteca) -> Path:
            self.carpeta.mkdir(parents=True, exist_ok=True)
            (self.carpeta / EXE).write_bytes(programa)
            (self.carpeta / "biblioteca").write_bytes(otra)
            hashes = {EXE: _sha(programa), "biblioteca": _sha(otra)}
            informe = {
                "files": hashes,
                "version": c.VERSION,
                "inventory_sha256": _arbol(hashes),
                "exe_sha256": hashes[EXE],
                "smoke": "--help",
                **dict.fromkeys(
                    ("installed", "legal_certification", "engine_run", "public_distribution_satisfied"), False
                ),
            }
            (tmp_path / "verification.json").write_text(json.dumps(informe), encoding="utf-8")
            return tmp_path

    resultado = Compilado()

    def correr(orden, **opciones):
        pedidos.append([str(p) for p in orden])
        assert opciones["timeout"] and opciones["env"] == {"SYSTEMROOT": "C:\\Windows"}
        return subprocess.CompletedProcess(orden, 0, resultado.ayuda, b"")

    monkeypatch.setattr(subprocess, "run", correr)
    resultado.pedidos, resultado.unico, resultado.original = pedidos, unico, original
    return resultado


def _igualar(build: Path) -> dict[str, str]:
    c.igualar(build, {"SYSTEMROOT": "C:\\Windows"})
    return c.verificar_resultado(build)


def test_lo_compilado_en_otro_windows_se_admite_con_la_forma_unica(compilado):
    crudo = _programa(recursos_al_final=True, pagina=0)
    build = compilado.dejar(crudo)
    with pytest.raises(c.ResultadoAjenoError):
        c.verificar_resultado(build)
    assert _igualar(build)[EXE] == c.EXE_UNICO_SHA
    exe = compilado.carpeta / EXE
    assert exe.read_bytes() == compilado.unico
    # El programa que queda es el que respondió, y el informe dice cuál se compiló.
    assert compilado.pedidos == [[str(exe), "--help"]]
    informe = json.loads((build / "verification.json").read_bytes())
    assert informe["compiled_exe_sha256"] == _sha(crudo) and informe["exe_sha256"] == _sha(compilado.unico)
    assert sorted(p.name for p in compilado.carpeta.iterdir()) == sorted([EXE, "biblioteca"])


@pytest.mark.parametrize("cual", ["original", "unico"])
def test_un_resultado_que_ya_es_admisible_no_se_toca(compilado, cual):
    build = compilado.dejar(getattr(compilado, cual))
    informe = (build / "verification.json").read_bytes()
    assert _igualar(build)[EXE] == _sha(getattr(compilado, cual))
    assert compilado.pedidos == [] and (build / "verification.json").read_bytes() == informe


@pytest.mark.parametrize("caso", ["otra biblioteca", "otro programa", "otra estructura", "archivo de más"])
def test_un_resultado_ajeno_se_rechaza_sin_reescribir_nada(compilado, caso):
    crudo = _programa(pagina=0)
    if caso == "otro programa":
        crudo = crudo.replace(b"\x90" * 8, b"\xcc" * 8, 1)
    if caso == "otra estructura":
        crudo = b"otro programa"
    build = compilado.dejar(crudo, *([b"de otro Python"] if caso == "otra biblioteca" else []))
    if caso == "archivo de más":
        (compilado.carpeta / "ajeno.dll").write_bytes(b"")
    antes = {p.name: p.read_bytes() for p in compilado.carpeta.iterdir()}
    with pytest.raises(ValueError):
        _igualar(build)
    assert {p.name: p.read_bytes() for p in compilado.carpeta.iterdir()} == antes and compilado.pedidos == []


def test_si_el_programa_reescrito_no_responde_no_se_entrega(compilado):
    compilado.ayuda = b"error"
    with pytest.raises(ValueError, match="no respondió"):
        _igualar(compilado.dejar(_programa(pagina=0)))


def test_la_carpeta_se_usa_como_figura_en_el_disco(tmp_path, monkeypatch):
    """Escrita con otras mayúsculas o con su nombre corto, PyInstaller guarda en el programa la ruta de esa PC."""
    real, escrita = tmp_path / "Carpeta Larga", tmp_path / "CARPETA LARGA"
    real.mkdir()
    esperada = str(real.resolve() / "salida")
    if sys.platform != "win32":
        escrita.mkdir()
        monkeypatch.setattr(c.os.path, "realpath", lambda p, **_: str(real) if Path(p) == escrita else str(p))
    # Se comparan los textos. Para Windows las dos rutas son iguales.
    assert str(c._destino(escrita / "salida")) == esperada


def test_cada_edicion_admite_dos_resultados_exactos():
    """Agregar un tercero o cambiar uno obliga a declarar acá de dónde sale."""
    assert c._referencia(False).admitidos == (
        (
            "1f49fc4e29b1d618c88e3c47720b3b7f071d7f74088be4245d3771f979ef3ace",
            "f76520dc517eb89b2437fa7b7a9239680a14614d3b36ab97f6d4800086bf4904",
        ),
        (
            "e2120e3e808a480dc87275990b7405128185dfee9f92c604301edebb6f685f3c",
            "b96ae7290609d166482b81053c286b90f4f7a7e2ef7e64860128b45e3015b32f",
        ),
    )
    assert c._referencia(True).admitidos == (
        (
            "cd854c15d2ae0a8662aa29f9f863f7ce76a04d31a1be2d9a0a3f40f4b72c729a",
            "70a59563e81a0ddc4dd67a2303d715f942cb2da5f584833718ef31e8fb57dc99",
        ),
        (
            "5042704c130915e55b42d32827cfeab7830461ed789806eb9ea37c1ba955cf86",
            "aed8f0a0134cceda69c88dfc427c3d0ffa7a786d4899be92856d7454d0e06453",
        ),
    )
    assert c._referencia(True).admitidos[1] == (edicion.EXE_UNICO_SHA, edicion.ARBOL_UNICO_SHA)


@pytest.mark.parametrize(
    "error, codigo",
    [
        (c.ResultadoAjenoError("distinto"), compilacion._OTRO_RESULTADO),
        (ValueError("otra falla"), 1),
        (OSError("sin espacio"), 1),
    ],
)
def test_un_resultado_distinto_sale_con_su_propio_codigo(tmp_path, monkeypatch, capsys, error, codigo):
    """El asistente usa ese número para no culpar a Internet cuando la compilación terminó y salió otra."""

    def falla(*_args, **_opciones):
        raise error

    monkeypatch.setattr(c, "receta", falla)
    orden = ["--solo-fuentes", "--descargar", "--destino", str(tmp_path / "salida")]
    assert c.main(orden) == codigo
    aviso = capsys.readouterr().err
    assert str(error) in aviso and "resultados parciales" in aviso and ("python.org" in aviso) is (codigo != 1)
