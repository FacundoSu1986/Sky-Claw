"""Vista de MO2 oficial en copias físicas privadas. No arranca ningún proceso."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import portable

PADRE = Path("G:/Tests_Agentes/Codex/rc6/g54/rigs")
PADRE_PERFILES = Path("G:/Tests_Agentes/Codex/rc6/g55/rigs")
PADRE_CALCULO = Path("G:/Tests_Agentes/Codex/rc6/g56/rigs")
DESTINOS_PREPARADOS = (
    Path("G:/Tests_Agentes/Codex/rc6/g57/rigs"),
    Path("G:/Tests_Agentes/Codex/rc6/g57/reconstrucciones"),
)
ORIGINALES = {
    "ModOrganizer.exe": "442b354a8f34754da0048654c44d27f51628feba54ce46c3187cf58d6c43e622",
    "usvfs_x64.dll": "e2b766f418575021b9d350f384195ce6f23173169b37222cdef3d7fe5495f8b5",
    "usvfs_x86.dll": "c89d9587c7f725927f3ce03076e85af2dfd134909d6d769455be3d21e086a478",
    "usvfs_proxy_x64.exe": "186fa5f2b60c8a1f4e7aafd323d3131111866e58bb25bde91429a1c1b4d3def4",
    "usvfs_proxy_x86.exe": "cc41543f444c0441c93b1476cb09a55192651661231a1ae71f2ca115829cbac0",
}


def validar_nombre(valor: object) -> str:
    """Recibe un nombre exacto de perfil. Ningún destino se deriva de una ruta del usuario."""
    if (
        not isinstance(valor, str)
        or not 1 <= len(valor) <= 240
        or valor != valor.strip()
        or valor.endswith(".")
        or re.search(r'[<>:"/\\|?*\x00-\x1f\ud800-\udfff]', valor)
        or re.fullmatch(
            r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])",
            valor.partition(".")[0].rstrip().upper(),
        )
    ):
        raise ValueError("nombre de perfil de MO2 no admitido")
    return valor


def es_de_calculo(raiz: Path) -> bool:
    if raiz.parent not in (PADRE_CALCULO, *DESTINOS_PREPARADOS) or not raiz.name.startswith("wb315-"):
        return False
    try:
        portable.exigir_uuid(raiz.name[6:])
    except ValueError:
        return False
    return True


def es_de_perfiles(raiz: Path) -> bool:
    return es_de_calculo(raiz) or (
        raiz.parent == PADRE_PERFILES and re.fullmatch(r"wb315-g55-[0-9]{2}", raiz.name) is not None
    )


def exigir_raiz(raiz: Path) -> None:
    if not es_de_perfiles(raiz) and (raiz.parent != PADRE or not re.fullmatch(r"wb315-g54-[0-9]{2}", raiz.name)):
        raise ValueError("copia física ajena a la edición stock")
    if not portable.regular(raiz).is_dir() or raiz.resolve() != raiz:
        raise ValueError("la raíz física no corresponde a la copia")


def exigir_instancia(raiz: Path, ident: str) -> None:
    exigir_raiz(raiz)
    portable.exigir_uuid(ident)
    if es_de_calculo(raiz) and raiz.name != "wb315-" + ident:
        raise ValueError("identificador de otra copia de cálculo")


def validar(raiz: Path, mo: Path, juego: Path) -> str:
    ident = mo.parent.name
    exigir_instancia(raiz, ident)
    if mo != raiz / "instances" / ident / "mo2" or juego != raiz / "runs" / ident / "game":
        raise ValueError("instancia y juego de copias diferentes")
    if not portable.regular(mo / "portable.txt").is_file() or any(
        os.path.lexists(juego / n) for n in ("steam_api.dll", "steam_api64.dll")
    ):
        raise ValueError("se exige la copia portable sin Steam")
    for origen, pines in ((mo, ORIGINALES), (juego, portable.JUEGO)):
        for nombre, pin in pines.items():
            ruta = portable.regular(origen / nombre)
            if not ruta.is_file() or hashlib.sha256(ruta.read_bytes()).hexdigest() != pin:
                raise ValueError("archivo fuera del catálogo de MO2 original")
    return ident


def _validar_rutas(rutas: list[str], *, perfiles: bool) -> None:
    limite = 2048 if perfiles else 256
    if not isinstance(rutas, list) or not 1 <= len(rutas) <= limite:
        raise ValueError("consulta fuera de alcance")
    archivos: set[str] = set()
    for ruta in rutas:
        if (
            not isinstance(ruta, str)
            or len(ruta) > 240
            or any(
                not parte or parte.endswith((".", " ")) or re.search(r'[<>:"\\|?*\x00-\x1f]', parte)
                for parte in ruta.split("/")
            )
        ):
            raise ValueError("ruta virtual no admitida")
        clave = ruta.lower()
        if clave in archivos:
            raise ValueError("consulta duplicada")
        archivos.add(clave)


def exigir_consulta(rutas: list[str], *, perfiles: bool) -> None:
    _validar_rutas(rutas, perfiles=perfiles)
    if len(json.dumps(rutas)) > 65536:
        raise ValueError("consulta demasiado grande")


def paginas(rutas: list[str]) -> list[list[str]]:
    """Partición determinista. Se mantienen los topes por lote y por selección."""
    _validar_rutas(rutas, perfiles=True)
    grupos: list[list[str]] = [[]]
    usados = 0
    for ruta in rutas:
        extra = len(json.dumps(ruta)) + 2
        if len(grupos[-1]) == 256 or usados + extra > 65536:
            grupos.append([])
            usados = 0
        grupos[-1].append(ruta)
        usados += extra
    if len(grupos) > 8:
        raise ValueError("consulta superior a ocho páginas")
    return grupos


def _leer_bytes(ruta: Path) -> bytes:
    if not ruta.is_file() or ruta.stat().st_size > 65536:
        raise ValueError("falta una consulta o excede el límite de página")
    with ruta.open("rb") as stream:
        contenido = stream.read(65537)
    if len(contenido) > 65536:
        raise ValueError("consulta demasiado grande")
    return contenido


def _json(valor: object) -> bytes:
    return json.dumps(valor, sort_keys=True, allow_nan=False).encode("ascii")


def capturar(organizador: Any, rutas: list[str]) -> dict[str, Any]:
    """Consulta pública en el hilo de Qt. Sin interpretar el modlist ni elegir el ganador."""
    exigir_consulta(rutas, perfiles=False)
    archivos = {ruta.lower(): str(organizador.resolvePath(ruta)) for ruta in rutas}
    lista = organizador.pluginList()
    nombres = list(lista.pluginNames())
    orden = {n.lower(): lista.loadOrder(n) for n in nombres}
    if len(orden) != len(nombres):
        raise ValueError("plugins ambiguos en MO2")
    return {"perfil": organizador.profileName(), "archivos": archivos, "orden": orden}


def capturar_perfil(organizador: Any, rutas: list[str], perfil: str) -> dict[str, Any]:
    """Una sola consulta, como máximo ocho lotes. La selección debe coincidir en todos."""
    validar_nombre(perfil)
    exigir_consulta(rutas, perfiles=True)
    return _capturar_lotes(organizador, [rutas[i : i + 256] for i in range(0, len(rutas), 256)], perfil)


def _capturar_lotes(organizador: Any, lotes: list[list[str]], perfil: str) -> dict[str, Any]:
    archivos: dict[str, str] = {}
    orden: dict[str, int] | None = None
    for grupo in lotes:
        lote = capturar(organizador, grupo)
        actual = lote["orden"]
        if (
            lote["perfil"] != perfil
            or any(type(indice) is not int for indice in actual.values())
            or (orden is not None and orden != actual)
        ):
            raise ValueError("cambio de perfil u orden durante la consulta")
        orden = actual
        archivos.update(lote["archivos"])
    return {"perfil": perfil, "archivos": archivos, "orden": orden}


@dataclass(frozen=True)
class SalidaStock(portable.Salida):
    """Solicitud de salida normal de una copia stock, independiente de JobList."""

    perfil: str | None = None

    def __post_init__(self) -> None:
        exigir_instancia(self.raiz, self.instancia)
        portable.exigir_uuid(self.lanzamiento)
        if es_de_perfiles(self.raiz):
            validar_nombre(self.perfil)
        elif self.perfil is None:
            object.__setattr__(self, "perfil", "WB315RC")
        elif self.perfil != "WB315RC":
            raise ValueError("perfil ajeno a la edición de G54")

    @property
    def consulta(self) -> Path:
        return portable.regular(self.ruta.with_suffix(".consulta.json"))

    @property
    def vista(self) -> Path:
        return portable.regular(self.ruta.with_suffix(".vista.json"))

    def exigir_juego(self, organizador: Any) -> None:
        """MO2 no publica managedGame durante init. Validarlo en Qt antes de aceptar trabajos."""
        juego = organizador.managedGame()
        if juego is None:
            raise ValueError("MO2 todavía no publicó el juego")
        esperado = self.raiz / "runs" / self.instancia / "game"
        if Path(juego.gameDirectory().absolutePath()) != esperado or organizador.profileName() != self.perfil:
            raise ValueError("juego o perfil de otra instancia de MO2")

    def pagina(self, indice: int) -> Path:
        if not es_de_calculo(self.raiz) or type(indice) is not int or not 0 <= indice < 8:
            raise ValueError("página ajena al lanzamiento")
        return portable.regular(self.ruta.with_suffix(f".rutas-{indice}.json"))

    def _indice(self, lotes: list[bytes]) -> bytes:
        return _json(
            {
                "schema": 1,
                "instance": self.instancia,
                "launch": self.lanzamiento,
                "profile": self.perfil,
                "pages": [hashlib.sha256(d).hexdigest() for d in lotes],
            }
        )

    def escribir_consulta(self, rutas: list[str]) -> None:
        if es_de_calculo(self.raiz):
            lotes = [_json(p) for p in paginas(rutas)]
            if os.path.lexists(self.consulta) or any(os.path.lexists(self.pagina(i)) for i in range(8)):
                raise ValueError("consulta previa de esta sesión")
            for i, pagina in enumerate(lotes):
                with self.pagina(i).open("xb") as f:
                    f.write(pagina)
            cabecera = self._indice(lotes)
        else:
            exigir_consulta(rutas, perfiles=es_de_perfiles(self.raiz))
            cabecera = _json(rutas)
        with self.consulta.open("xb") as f:
            f.write(cabecera)

    def leer_consulta(self) -> list[str]:
        cabecera = _leer_bytes(self.consulta)
        datos = json.loads(cabecera.decode("ascii"))
        if not es_de_calculo(self.raiz):
            exigir_consulta(datos, perfiles=es_de_perfiles(self.raiz))
            return list(datos)
        hashes = datos.get("pages") if isinstance(datos, dict) else None
        if not isinstance(hashes, list) or not 1 <= len(hashes) <= 8:
            raise ValueError("falta el índice de páginas")
        n = len(hashes)
        lotes = [_leer_bytes(self.pagina(i)) for i in range(n)]
        if cabecera != self._indice(lotes) or any(os.path.lexists(self.pagina(i)) for i in range(n, 8)):
            raise ValueError("páginas ajenas, modificadas o de otro perfil")
        rutas: list[str] = []
        for datos_pagina in lotes:
            grupo = json.loads(datos_pagina.decode("ascii"))
            exigir_consulta(grupo, perfiles=False)
            rutas.extend(grupo)
        if lotes != [_json(p) for p in paginas(rutas)]:
            raise ValueError("partición de rutas no canónica")
        return rutas

    def exportar(self, organizador: Any) -> None:
        if not self.solicitada() or not self.consulta.is_file():
            return
        rutas = self.leer_consulta()
        if es_de_calculo(self.raiz):
            perfil = validar_nombre(self.perfil)
            lotes = paginas(rutas)
            resultado = _capturar_lotes(organizador, lotes, perfil)
            if (
                any(not ruta for ruta in resultado["archivos"].values())
                or resultado != _capturar_lotes(organizador, lotes, perfil)
                or self.leer_consulta() != rutas
            ):
                raise ValueError("cambio de ganador o de selección entre consultas")
        elif es_de_perfiles(self.raiz):
            resultado = capturar_perfil(organizador, rutas, validar_nombre(self.perfil))
        else:
            resultado = capturar(organizador, rutas)
        with self.vista.open("x", encoding="utf-8") as stream:
            json.dump({"launch": self.lanzamiento, "instance": self.instancia, "view": resultado}, stream)


def sesion(mo: Path, lanzamiento: object, perfil: object = None) -> SalidaStock:
    if not isinstance(lanzamiento, str):
        raise ValueError("falta la identidad de lanzamiento")
    raiz = mo.parent.parent.parent
    juego = raiz / "runs" / mo.parent.name / "game"
    ident = validar(raiz, mo, juego)
    if es_de_perfiles(raiz):
        return SalidaStock(raiz, ident, lanzamiento, validar_nombre(perfil))
    if perfil is not None:
        raise ValueError("la edición anterior no recibe un perfil")
    return SalidaStock(raiz, ident, lanzamiento)
