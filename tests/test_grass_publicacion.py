"""PR-K (Grass Cache): publicación P4 del caché de pasto en un mod por perfil.

Contrato que congela este archivo:

- **Nombre por perfil (D-K5):** ``SkyClaw - Grass Cache [<P>]``, con el nombre del perfil validado
  contra las reglas de Windows (caracteres prohibidos, control, punto o espacio final, nombres
  reservados) y un tope de ``MAX_PATH`` medido sobre la ruta más larga que se va a crear.
- **Journal por perfil (D-K3):** prefijo ``grass-<hash16>-`` derivado de ``casefold()`` del perfil,
  sin tocar ``publicacion_de_mod``. La recuperación arma los perfiles desde ``profiles/`` y deja en
  HOLD, sin tocarlo, todo ``grass-*`` que no corresponda a un perfil.
- **Certificado (D-K1):** ``generate`` deja el manifiesto certificado en
  ``.skyclaw/grass/certificados/``; ``publicar`` exige que ``overwrite/Grass`` sea idéntico.
- **Alcance (D-K4):** se publican solo ``grass/**/*.cgid`` + ``skyclaw_grass_manifest.json``; ni
  INIs ni ``modlist.txt``, y ``overwrite/Grass`` no se aparta.
- **Guardarraíles:** las precondiciones corren DENTRO de los locks ``grass-cache`` → ``load-order``
  y todo el trabajo de disco corre fuera del event loop.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import hashlib
import itertools
import json
import pathlib
import subprocess
import sys
import threading
from collections.abc import Callable, Iterable
from typing import Any

import pytest

from sky_claw.app.db.locks import DistributedLockManager, SnapshotTransactionLock
from sky_claw.app.db.snapshot_manager import FileSnapshotManager
from sky_claw.local.tools import grass_publicacion as gp
from sky_claw.local.tools import publicacion_de_mod as generico
from sky_claw.local.tools.bodyslide_journal import AlmacenDeJournal, IdentidadDeProceso, Veredicto
from sky_claw.local.tools.grass_cache_service import GRASS_CACHE_RESOURCE_ID
from sky_claw.local.tools.grass_ini import DEFAULTS_GRASSCONTROL_2_3_1, renderizar_grasscontrol_ini
from sky_claw.local.tools.grass_manifiesto import (
    NOMBRE_MANIFIESTO_GRASS,
    cargar_manifiesto_grass,
)
from sky_claw.local.tools.rollback_reconciler import reconcile_grass_publicaciones

RAIZ = pathlib.Path(__file__).resolve().parents[1]
MAQUINA = "maquina-de-prueba"
RUN_ID = "0123456789abcdef0123456789abcdef"
PERFIL = "Default"
MOD = "SkyClaw - Grass Cache [Default]"
#: Nombres reales de NGIO con mayúsculas: en el CI de Linux la grafía importa.
ARTEFACTOS = {"Tamrielx000y001.cgid": b"pasto-a", "DLC2SolstheimWorldx-01y002.cgid": b"pasto-bb"}


# --------------------------------------------------------------------------- utilidades


def _sin_endurecer(_ruta: pathlib.Path) -> None:
    return None


def _ningun_proceso() -> tuple[str, ...]:
    return ()


def _grasscontrol(destino: pathlib.Path) -> None:
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(renderizar_grasscontrol_ini(DEFAULTS_GRASSCONTROL_2_3_1))


class Instalacion:
    """Árbol MO2 sintético: perfiles, mods, overwrite con caché y la config del clon."""

    def __init__(self, raiz: pathlib.Path) -> None:
        self.raiz = raiz / "MO2"
        self.mods = self.raiz / "mods"
        self.perfiles = self.raiz / "profiles"
        self.overwrite = self.raiz / "overwrite"
        self.overwrite_grass = self.overwrite / "Grass"
        self.mods.mkdir(parents=True)
        (self.perfiles / PERFIL).mkdir(parents=True)
        (self.perfiles / PERFIL / "plugins.txt").write_bytes(b"*Skyrim.esm\n*Update.esm\n#comentario\nApagado.esp\n")
        self.overwrite_grass.mkdir(parents=True)
        for nombre, datos in ARTEFACTOS.items():
            (self.overwrite_grass / nombre).write_bytes(datos)
        # Residuos de NGIO que NO son caché: nunca se publican.
        (self.overwrite_grass / "Tamrielx000y001.fail").write_bytes(b"1")
        # Clon con el mod de config (el GrassControl.ini con el que se generó).
        (self.perfiles / "SkyClaw-GrassCache").mkdir()
        (self.perfiles / "SkyClaw-GrassCache" / "modlist.txt").write_text(
            "+SkyClaw-GrassCache-Config\n", encoding="utf-8"
        )
        _grasscontrol(self.mods / "SkyClaw-GrassCache-Config" / "SKSE" / "Plugins" / "GrassControl.ini")

    @staticmethod
    def mod_de(raiz: pathlib.Path) -> pathlib.Path:
        """La carpeta del mod publicado para una instalación armada en ``raiz``."""
        return raiz / "MO2" / "mods" / MOD

    @property
    def mod(self) -> pathlib.Path:
        return self.mods / MOD

    def manifiesto(self) -> Any:
        return gp.capturar_manifiesto(
            overwrite_grass_dir=self.overwrite_grass,
            plugins_txt=self.perfiles / PERFIL / "plugins.txt",
            modlist_clon=self.perfiles / "SkyClaw-GrassCache" / "modlist.txt",
            mods_dir=self.mods,
            overwrite_dir=self.overwrite,
            alcance_w=("Tamriel", "DLC2SolstheimWorld"),
        )

    def certificar(self, perfil: str = PERFIL) -> pathlib.Path:
        return gp.escribir_certificado(
            mods_dir=self.mods, perfil=perfil, run_id=RUN_ID, manifiesto=self.manifiesto(), endurecer=_sin_endurecer
        )


@pytest.fixture
def mo2(tmp_path: pathlib.Path) -> Instalacion:
    return Instalacion(tmp_path)


@pytest.fixture
def almacen(tmp_path: pathlib.Path) -> AlmacenDeJournal:
    return AlmacenDeJournal(tmp_path / "estado" / "grass_publicacion", endurecer=_sin_endurecer)


@pytest.fixture
async def lock_manager(tmp_path: pathlib.Path) -> Any:
    # La duración de la lease no es lo que se prueba: con 5 s, un disco cargado la vencía a mitad del test.
    manager = DistributedLockManager(
        tmp_path / "locks.db", default_ttl=120.0, max_retries=1, backoff_base=0.01, backoff_max=0.02
    )
    await manager.initialize()
    yield manager
    await manager.close()


async def _publicar(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    *,
    perfil: str = PERFIL,
    process_lister: Callable[[], Iterable[str]] = _ningun_proceso,
    **extra: Any,
) -> dict[str, Any]:
    opciones: dict[str, Any] = {
        "perfil_mo2": perfil,
        "mods_dir": mo2.mods,
        "profiles_dir": mo2.perfiles,
        "overwrite_grass_dir": mo2.overwrite_grass,
        "lock_manager": lock_manager,
        "snapshot_manager": FileSnapshotManager(tmp_path / "snaps"),
        "maquina": MAQUINA,
        "almacen": almacen,
        "process_lister": process_lister,
        "endurecer": _sin_endurecer,
    }
    opciones.update(extra)
    return await gp.publicar_grass_cache(**opciones)


def _bytes_del_arbol(raiz: pathlib.Path) -> dict[str, bytes]:
    return {p.relative_to(raiz).as_posix(): p.read_bytes() for p in sorted(raiz.rglob("*")) if p.is_file()}


def _nada_publicado(mo2: Instalacion, almacen: AlmacenDeJournal) -> None:
    assert not mo2.mod.exists()
    assert gp.journals_de_grass(almacen) == []
    assert not (gp.raiz_de_grass(mo2.mods) / "staging").exists() or not any(
        (gp.raiz_de_grass(mo2.mods) / "staging").iterdir()
    )


def _duenio_muerto() -> IdentidadDeProceso:
    hijo = subprocess.run(
        [sys.executable, "-c", "import psutil; p = psutil.Process(); print(p.pid, p.create_time())"],
        capture_output=True,
        text=True,
        check=True,
    )
    pid, creado = hijo.stdout.split()
    return IdentidadDeProceso(pid=int(pid), creado=float(creado))


# --------------------------------------------------------------------------- nombre del mod (D-K5)


def test_el_mod_se_llama_por_el_perfil() -> None:
    assert gp.nombre_del_mod("Default") == MOD
    assert gp.nombre_del_mod("Perfil [AE]") == "SkyClaw - Grass Cache [Perfil [AE]]"


@pytest.mark.parametrize(
    "perfil",
    [
        "",
        "a/b",
        "a\\b",
        "a:b",
        'a"b',
        "a<b",
        "a>b",
        "a|b",
        "a?b",
        "a*b",
        "a\x00b",
        "a\x1fb",
        "a\x7fb",
        "perfil.",
        "perfil ",
        "CON",
        "con",
        "Nul.txt",
        "aux ",
        "COM1",
        "lpt9",
        "COM¹",
        "LPT³.ini",
        "x" * 240,
    ],
)
def test_un_nombre_de_perfil_invalido_se_rechaza(perfil: str) -> None:
    with pytest.raises(ValueError, match="perfil"):
        gp.nombre_del_mod(perfil)


@pytest.mark.parametrize("perfil", ["Default", "Mi Perfil", "Perfil [AE]", "Ñandú-2", "CONSOLA", "COM10", ".oculto"])
def test_un_nombre_de_perfil_valido_se_acepta(perfil: str) -> None:
    assert gp.nombre_del_mod(perfil) == f"SkyClaw - Grass Cache [{perfil}]"


def test_un_nombre_que_no_es_str_se_rechaza() -> None:
    with pytest.raises(ValueError, match="perfil"):
        gp.nombre_del_mod(123)  # type: ignore[arg-type]


# --------------------------------------------------------------------------- perfil de publicación (D-K3)


def test_el_perfil_de_publicacion_congelado(tmp_path: pathlib.Path) -> None:
    perfil = gp.perfil_de_publicacion(PERFIL)
    assert isinstance(perfil, generico.PerfilDePublicacion)
    assert perfil.nombre_del_mod == MOD
    assert perfil.etiqueta == "Grass Cache"
    assert perfil.recurso == GRASS_CACHE_RESOURCE_ID == gp.RECURSO
    assert perfil.logger.name == "SkyClaw.GrassPublicacion"
    mods = tmp_path / "MO2" / "mods"
    assert perfil.raiz_de_backups(mods) == tmp_path / "MO2" / ".skyclaw" / "grass" / "backups"
    esperado = hashlib.sha256(PERFIL.casefold().encode("utf-8")).hexdigest()[:16]
    assert perfil.prefijo_de_journal == f"grass-{esperado}-"


def test_el_prefijo_no_distingue_mayusculas_y_separa_perfiles() -> None:
    """Guardarraíl 3: ``Default`` y ``DEFAULT`` son la misma carpeta en NTFS: un solo prefijo."""
    assert (
        gp.perfil_de_publicacion("Default").prefijo_de_journal == gp.perfil_de_publicacion("DEFAULT").prefijo_de_journal
    )
    assert gp.perfil_de_publicacion("ß").prefijo_de_journal == gp.perfil_de_publicacion("SS").prefijo_de_journal
    assert gp.perfil_de_publicacion("Default").prefijo_de_journal != gp.perfil_de_publicacion("Otro").prefijo_de_journal


def test_la_raiz_de_grass_es_hermana_de_mods(tmp_path: pathlib.Path) -> None:
    mods = tmp_path / "MO2" / "mods"
    raiz = tmp_path / "MO2" / ".skyclaw" / "grass"
    assert gp.raiz_de_grass(mods) == raiz
    assert gp.ruta_del_certificado(mods, PERFIL) == raiz / "certificados" / f"{gp.hash_de_perfil(PERFIL)}.json"


def test_el_almacen_productivo_es_propio_de_grass() -> None:
    """La cuarentena de BodySlide vive en su almacén: no puede frenar a grass ni al revés."""
    from sky_claw.config import SystemPaths

    assert gp.almacen_de_grass().directorio == SystemPaths.runtime_state_dir() / "grass_publicacion"
    assert gp.almacen_de_grass().directorio != AlmacenDeJournal().directorio


# --------------------------------------------------------------------------- manifiesto y certificado (D-K1)


def test_la_captura_inventaria_solo_cgid_con_la_huella_de_la_corrida(mo2: Instalacion) -> None:
    manifiesto = mo2.manifiesto()

    assert {a.ruta_relativa for a in manifiesto.artefactos} == {n.lower() for n in ARTEFACTOS}
    assert manifiesto.huella.plugins_y_orden == ("Skyrim.esm", "Update.esm")
    assert manifiesto.huella.alcance_w == ("dlc2solstheimworld", "tamriel")
    assert manifiesto.huella.grasscontrol_resumen["valores"]


def test_la_captura_falla_cerrado_sin_grasscontrol_efectivo(mo2: Instalacion) -> None:
    (mo2.mods / "SkyClaw-GrassCache-Config" / "SKSE" / "Plugins" / "GrassControl.ini").unlink()
    with pytest.raises(gp.CertificadoGrassError, match="GrassControl"):
        mo2.manifiesto()


def test_la_captura_falla_cerrado_con_plugins_ilegible(mo2: Instalacion) -> None:
    plugins = mo2.perfiles / PERFIL / "plugins.txt"
    plugins.unlink()
    plugins.mkdir()  # no es un archivo regular: no hay huella posible
    with pytest.raises(gp.CertificadoGrassError, match="plugins"):
        mo2.manifiesto()


def test_la_captura_lee_plugins_txt_en_la_codificacion_del_sistema(mo2: Instalacion) -> None:
    """Review Codex #1209: MO2 escribe ``plugins.txt`` con encoding ``System`` (cp1252 en un Windows en
    español), así que un plugin acentuado no es UTF-8 válido. La huella lo lee con ``latin-1``, igual
    que ``vfs_attestation``: biyección sobre bytes, sin pérdida y determinista; el certificado lo
    conserva tal cual."""
    acentuado = "EspadaÉlfica.esp"
    (mo2.perfiles / PERFIL / "plugins.txt").write_bytes(
        f"*Skyrim.esm\r\n*{acentuado}\r\nApagadoÑ.esp\r\n".encode("cp1252")
    )

    manifiesto = mo2.manifiesto()

    assert manifiesto.huella.plugins_y_orden == ("Skyrim.esm", acentuado)
    assert tuple(n.encode("latin-1") for n in manifiesto.huella.plugins_y_orden) == (
        b"Skyrim.esm",
        acentuado.encode("cp1252"),
    )
    assert mo2.manifiesto().huella.sha256 == manifiesto.huella.sha256
    mo2.certificar()
    leido = gp.leer_certificado(mods_dir=mo2.mods, perfil=PERFIL)
    assert leido.manifiesto.huella.plugins_y_orden == ("Skyrim.esm", acentuado)


def test_la_huella_conserva_cualquier_byte_del_nombre_de_plugin(mo2: Instalacion) -> None:
    """Otras páginas de código (cp1251: ``Ѓ`` es ``0x81``, indefinido en cp1252) tampoco fallan ni pierden
    información: cada byte del nombre vuelve tal cual."""
    crudo = b"\x81\x8d\x90\xc0\xff.esp"
    (mo2.perfiles / PERFIL / "plugins.txt").write_bytes(b"*Skyrim.esm\r\n*" + crudo + b"\r\n")

    plugins = mo2.manifiesto().huella.plugins_y_orden

    assert [n.encode("latin-1") for n in plugins] == [b"Skyrim.esm", crudo]


def test_el_certificado_se_escribe_y_se_lee(mo2: Instalacion) -> None:
    ruta = mo2.certificar()

    assert ruta == gp.ruta_del_certificado(mo2.mods, PERFIL)
    certificado = gp.leer_certificado(mods_dir=mo2.mods, perfil=PERFIL)
    assert certificado.run_id == RUN_ID
    assert certificado.perfil == PERFIL
    assert certificado.manifiesto == mo2.manifiesto()
    # Escritura atómica: sin temporales al lado.
    assert sorted(p.name for p in ruta.parent.iterdir()) == [ruta.name]


def test_el_certificado_reemplaza_al_anterior_del_mismo_perfil(mo2: Instalacion) -> None:
    mo2.certificar()
    otro = "fedcba9876543210fedcba9876543210"
    gp.escribir_certificado(
        mods_dir=mo2.mods, perfil=PERFIL, run_id=otro, manifiesto=mo2.manifiesto(), endurecer=_sin_endurecer
    )
    assert gp.leer_certificado(mods_dir=mo2.mods, perfil=PERFIL).run_id == otro


@pytest.mark.parametrize(
    "alterar",
    [
        pytest.param(lambda d: d.update(run_id="no-hex"), id="run_id"),
        pytest.param(lambda d: d.update(perfil="Otro"), id="perfil-ajeno"),
        pytest.param(lambda d: d.update(extra=1), id="clave-de-mas"),
        pytest.param(lambda d: d.pop("manifiesto"), id="clave-de-menos"),
        pytest.param(lambda d: d.update(schema_version=2), id="schema"),
        pytest.param(lambda d: d["manifiesto"]["artefactos"][0].update(sha256="0" * 64), id="manifiesto-alterado"),
    ],
)
def test_un_certificado_alterado_falla_cerrado(mo2: Instalacion, alterar: Callable[[dict[str, Any]], Any]) -> None:
    ruta = mo2.certificar()
    datos = json.loads(ruta.read_text(encoding="utf-8"))
    alterar(datos)
    ruta.write_text(json.dumps(datos), encoding="utf-8")

    with pytest.raises(gp.CertificadoGrassError):
        gp.leer_certificado(mods_dir=mo2.mods, perfil=PERFIL)


def test_un_certificado_ausente_o_ilegible_falla_cerrado(mo2: Instalacion) -> None:
    with pytest.raises(gp.CertificadoGrassError, match="no hay"):
        gp.leer_certificado(mods_dir=mo2.mods, perfil=PERFIL)
    ruta = mo2.certificar()
    ruta.write_bytes(b"\xff")
    with pytest.raises(gp.CertificadoGrassError):
        gp.leer_certificado(mods_dir=mo2.mods, perfil=PERFIL)


def test_el_certificado_de_otro_perfil_no_vale(mo2: Instalacion) -> None:
    (mo2.perfiles / "Otro").mkdir()
    mo2.certificar("Otro")
    with pytest.raises(gp.CertificadoGrassError, match="no hay"):
        gp.leer_certificado(mods_dir=mo2.mods, perfil=PERFIL)


def test_un_certificado_integro_de_otro_perfil_copiado_a_mano_no_vale(mo2: Instalacion) -> None:
    """El checksum es válido (el archivo no se alteró): lo que falla es el perfil que declara."""
    (mo2.perfiles / "Otro").mkdir()
    ajeno = mo2.certificar("Otro")
    destino = gp.ruta_del_certificado(mo2.mods, PERFIL)
    destino.write_bytes(ajeno.read_bytes())

    with pytest.raises(gp.CertificadoGrassError, match="otro perfil"):
        gp.leer_certificado(mods_dir=mo2.mods, perfil=PERFIL)


@pytest.mark.skipif(sys.platform == "win32", reason="symlink de directorio sin privilegios en Windows")
def test_el_certificado_no_se_escribe_a_traves_de_un_enlace(mo2: Instalacion, tmp_path: pathlib.Path) -> None:
    ajeno = tmp_path / "ajeno"
    ajeno.mkdir()
    raiz = gp.raiz_de_grass(mo2.mods)
    raiz.mkdir(parents=True)
    (raiz / "certificados").symlink_to(ajeno, target_is_directory=True)

    with pytest.raises(gp.CertificadoGrassError, match="enlace"):
        mo2.certificar()
    assert list(ajeno.iterdir()) == []


# --------------------------------------------------------------------------- publicar: camino feliz


async def test_primera_publicacion_copia_solo_cgid_y_el_manifiesto(
    mo2: Instalacion, almacen: AlmacenDeJournal, lock_manager: Any, tmp_path: pathlib.Path
) -> None:
    mo2.certificar()
    overwrite_antes = _bytes_del_arbol(mo2.overwrite)

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path)

    assert resultado["success"] is True, resultado["message"]
    assert resultado["message"] == ""
    assert resultado["estado"] == "PUBLISHED"
    assert resultado["mod"] == MOD
    assert resultado["artefactos"] == len(ARTEFACTOS)
    publicado = _bytes_del_arbol(mo2.mod)
    assert publicado.pop(NOMBRE_MANIFIESTO_GRASS)
    assert publicado == {f"grass/{n}": d for n, d in ARTEFACTOS.items()}
    assert cargar_manifiesto_grass(mo2.mod / NOMBRE_MANIFIESTO_GRASS) == mo2.manifiesto()
    # D-K4: overwrite/Grass queda intacto, sin INIs ni modlist tocados.
    assert _bytes_del_arbol(mo2.overwrite) == overwrite_antes
    assert not (mo2.perfiles / PERFIL / "modlist.txt").exists()
    # Journal cerrado, backup y staging retirados, locks liberados.
    assert gp.journals_de_grass(almacen) == []
    raiz = gp.raiz_de_grass(mo2.mods)
    assert not any((raiz / "backups").iterdir())
    assert not (raiz / "staging").exists() or not any((raiz / "staging").iterdir())
    assert await lock_manager.get_lock_info(GRASS_CACHE_RESOURCE_ID) is None


async def test_republicar_reemplaza_el_mod_previo_y_descarta_el_backup(
    mo2: Instalacion, almacen: AlmacenDeJournal, lock_manager: Any, tmp_path: pathlib.Path
) -> None:
    mo2.mod.mkdir()
    (mo2.mod / "viejo.cgid").write_bytes(b"viejo")
    mo2.certificar()

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path)

    assert resultado["success"] is True, resultado["message"]
    assert not (mo2.mod / "viejo.cgid").exists()
    assert sorted(p.name for p in (mo2.mod / "grass").iterdir()) == sorted(ARTEFACTOS)
    assert not any((gp.raiz_de_grass(mo2.mods) / "backups").iterdir())


async def test_el_nombre_del_perfil_se_canoniza_con_la_carpeta_real(
    mo2: Instalacion, almacen: AlmacenDeJournal, lock_manager: Any, tmp_path: pathlib.Path
) -> None:
    """Guardarraíl 3: pedir ``default`` publica en el mod de la carpeta real ``Default``."""
    mo2.certificar()

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path, perfil="default")

    assert resultado["success"] is True, resultado["message"]
    assert resultado["perfil"] == PERFIL
    assert mo2.mod.is_dir()


# --------------------------------------------------------------------------- publicar: precondiciones


@pytest.mark.parametrize("proceso", ["ModOrganizer.exe", "SkyrimSE.exe", "skse64_loader.exe", "MODORGANIZER.EXE"])
async def test_con_mo2_o_el_juego_abiertos_no_se_toca_nada(
    mo2: Instalacion, almacen: AlmacenDeJournal, lock_manager: Any, tmp_path: pathlib.Path, proceso: str
) -> None:
    mo2.certificar()

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path, process_lister=lambda: ("explorer.exe", proceso))

    assert resultado["success"] is False
    assert resultado["estado"] == "PROCESSES_RUNNING"
    assert proceso in resultado["message"]
    _nada_publicado(mo2, almacen)


async def test_si_mo2_abre_durante_el_staging_no_se_toca_mods(
    mo2: Instalacion, almacen: AlmacenDeJournal, lock_manager: Any, tmp_path: pathlib.Path
) -> None:
    """Review CodeRabbit #1209 (guardarraíl 1): armar el staging puede tardar minutos. Si MO2 se abre en
    ese lapso, la re-verificación justo antes de tocar ``mods/`` lo detecta y no se publica nada."""
    mo2.certificar()
    llamadas: list[int] = []

    def _lister() -> tuple[str, ...]:
        llamadas.append(1)
        return () if len(llamadas) == 1 else ("ModOrganizer.exe",)

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path, process_lister=_lister)

    assert resultado["success"] is False
    assert resultado["estado"] == "PROCESSES_RUNNING"
    assert len(llamadas) == 2
    _nada_publicado(mo2, almacen)
    assert _reserva_load_order() == []


async def test_un_almacen_de_journals_ilegible_devuelve_el_contrato(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review CodeRabbit #1209: si el almacén de journals no se puede leer, la publicación devuelve
    ``success``/``message`` (``PRECONDITION_FAILED``) en vez de dejar escapar el ``OSError``."""
    mo2.certificar()

    def _ilegible(_almacen: AlmacenDeJournal) -> list[pathlib.Path]:
        raise PermissionError("acceso denegado")

    monkeypatch.setattr(gp, "journals_de_grass", _ilegible)

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path)

    assert resultado["success"] is False
    assert resultado["estado"] == "PRECONDITION_FAILED"
    assert "acceso denegado" in resultado["message"]
    monkeypatch.undo()  # ``_nada_publicado`` vuelve a leer el almacén con la función real
    _nada_publicado(mo2, almacen)


async def test_si_no_se_pueden_listar_los_procesos_falla_cerrado(
    mo2: Instalacion, almacen: AlmacenDeJournal, lock_manager: Any, tmp_path: pathlib.Path
) -> None:
    mo2.certificar()

    def _roto() -> tuple[str, ...]:
        raise RuntimeError("sin permisos")

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path, process_lister=_roto)

    assert resultado["estado"] == "PROCESSES_RUNNING"
    assert "sin permisos" in resultado["message"]
    _nada_publicado(mo2, almacen)


async def test_sin_certificado_no_se_publica(
    mo2: Instalacion, almacen: AlmacenDeJournal, lock_manager: Any, tmp_path: pathlib.Path
) -> None:
    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path)

    assert resultado["success"] is False
    assert resultado["estado"] == "CERTIFICATE_MISSING"
    _nada_publicado(mo2, almacen)


@pytest.mark.parametrize(
    "alterar",
    [
        pytest.param(lambda g: (g / "Tamrielx000y001.cgid").write_bytes(b"pasto-z"), id="alterado"),
        pytest.param(lambda g: (g / "Tamrielx000y001.cgid").unlink(), id="faltante"),
        pytest.param(lambda g: (g / "Nuevox000y000.cgid").write_bytes(b"nuevo"), id="sobrante"),
    ],
)
async def test_si_overwrite_no_coincide_con_el_certificado_no_se_publica(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    alterar: Callable[[pathlib.Path], Any],
) -> None:
    mo2.certificar()
    alterar(mo2.overwrite_grass)

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path)

    assert resultado["success"] is False
    assert resultado["estado"] == "CACHE_MISMATCH"
    _nada_publicado(mo2, almacen)


@pytest.mark.skipif(sys.platform == "win32", reason="symlink sin privilegios en Windows")
async def test_un_enlace_en_overwrite_falla_cerrado(
    mo2: Instalacion, almacen: AlmacenDeJournal, lock_manager: Any, tmp_path: pathlib.Path
) -> None:
    mo2.certificar()
    ajeno = tmp_path / "ajeno.cgid"
    ajeno.write_bytes(b"ajeno")
    (mo2.overwrite_grass / "Enlacex000y000.cgid").symlink_to(ajeno)

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path)

    assert resultado["estado"] == "CACHE_MISMATCH"
    _nada_publicado(mo2, almacen)


async def test_un_perfil_inexistente_o_invalido_no_se_publica(
    mo2: Instalacion, almacen: AlmacenDeJournal, lock_manager: Any, tmp_path: pathlib.Path
) -> None:
    for perfil in ("NoExiste", "a/b", "CON"):
        resultado = await _publicar(mo2, almacen, lock_manager, tmp_path, perfil=perfil)
        assert resultado["estado"] == "PRECONDITION_FAILED", perfil
    _nada_publicado(mo2, almacen)


async def test_sin_identidad_de_maquina_no_se_publica(
    mo2: Instalacion, almacen: AlmacenDeJournal, lock_manager: Any, tmp_path: pathlib.Path
) -> None:
    mo2.certificar()
    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path, maquina=None)
    assert resultado["estado"] == "PRECONDITION_FAILED"
    _nada_publicado(mo2, almacen)


async def test_con_una_publicacion_pendiente_no_se_publica_otra(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mo2.certificar()
    generico.abrir(
        gp.perfil_de_publicacion(PERFIL),
        almacen,
        mods_dir=mo2.mods,
        run_id=RUN_ID,
        maquina=MAQUINA,
        endurecer=_sin_endurecer,
    )

    # El rechazo es una PRECONDICIÓN: llega antes de copiar un solo byte al staging.
    monkeypatch.setattr(gp, "_armar_staging", _no_debe_llamarse)

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path)

    assert resultado["estado"] == "PRECONDITION_FAILED"
    assert "sin recuperar" in resultado["message"]
    assert "Para volver a publicar: cerrá Sky-Claw, MO2 y el juego" in resultado["message"]
    assert not mo2.mod.exists()


def _no_debe_llamarse(*_a: Any, **_k: Any) -> Any:
    raise AssertionError("no debía llegar a armar el staging")


async def test_una_ruta_que_supera_max_path_no_se_publica(
    almacen: AlmacenDeJournal, lock_manager: Any, tmp_path: pathlib.Path
) -> None:
    """D-K5: el tope se mide sobre la ruta MÁS larga que se va a crear (staging, backup o mod)."""
    # Se rellena la raíz para que el mod final quede en ~240 caracteres: entra en MAX_PATH, pero el
    # staging y el backup (``.skyclaw/grass/<staging|backups>/<run_id>/``) no.
    sin_relleno = max(len(str(Instalacion.mod_de(tmp_path) / "grass" / n)) for n in ARTEFACTOS)
    relleno = 240 - sin_relleno - 1
    if relleno < 1:
        pytest.skip("la raíz temporal ya es demasiado larga para armar el caso")
    mo2 = Instalacion(tmp_path / ("r" * relleno))
    mo2.certificar()
    largo = max(len(str(p)) for p in (mo2.mod / "grass" / n for n in ARTEFACTOS))
    assert largo < gp.MAX_PATH  # el mod final entra: el tope lo pone el staging o el backup

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path)

    assert resultado["estado"] == "PRECONDITION_FAILED"
    assert "MAX_PATH" in resultado["message"]
    _nada_publicado(mo2, almacen)


def test_la_ruta_mas_larga_considera_staging_backup_rescate_y_mod(tmp_path: pathlib.Path) -> None:
    mods = tmp_path / "MO2" / "mods"
    rutas = gp.rutas_a_crear(mods_dir=mods, perfil=PERFIL, run_id=RUN_ID, relativas=("a/b.cgid", "c.cgid"))
    raiz = gp.raiz_de_grass(mods)
    assert mods / MOD / "grass" / "a" / "b.cgid" in rutas
    assert raiz / "staging" / RUN_ID / MOD / "grass" / "a" / "b.cgid" in rutas
    assert raiz / "backups" / RUN_ID / MOD / "grass" / "a" / "b.cgid" in rutas
    assert raiz / "staging" / RUN_ID / MOD / NOMBRE_MANIFIESTO_GRASS in rutas
    # El arranque mueve ahí una salida sin confirmar: no puede exigir más que lo que ya entraba en MAX_PATH.
    en_rescate = {r for r in rutas if r.is_relative_to(raiz / "rescate" / RUN_ID / MOD)}
    assert raiz / "rescate" / RUN_ID / MOD / "grass" / "a" / "b.cgid" in en_rescate
    assert max(len(str(r)) for r in en_rescate) <= max(len(str(r)) for r in set(rutas) - en_rescate)


# --------------------------------------------------------------------------- guardarraíles 1 y 2


class _LockObservado(SnapshotTransactionLock):
    """``SnapshotTransactionLock`` real que deja registro de cuándo está tomado."""

    tomados: set[str] = set()

    async def __aenter__(self) -> Any:
        resultado = await super().__aenter__()
        _LockObservado.tomados.add(self._resource_id)
        return resultado

    async def __aexit__(self, *args: Any) -> Any:
        _LockObservado.tomados.discard(self._resource_id)
        return await super().__aexit__(*args)


async def test_las_precondiciones_corren_dentro_de_los_locks(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guardarraíl 1: procesos, journal pendiente y certificado se comprueban bajo ``grass-cache`` y
    con la reserva de ``load-order`` tomada, nunca antes."""
    mo2.certificar()
    observado: dict[str, Any] = {}

    def _lister() -> tuple[str, ...]:
        observado["procesos"] = (set(_LockObservado.tomados), _reserva_load_order())
        return ()

    leer_original = gp.leer_certificado
    listar_original = gp.journals_de_grass

    def _leer(**kw: Any) -> Any:
        observado["certificado"] = (set(_LockObservado.tomados), _reserva_load_order())
        return leer_original(**kw)

    def _listar(alm: AlmacenDeJournal) -> list[pathlib.Path]:
        observado.setdefault("journal", (set(_LockObservado.tomados), _reserva_load_order()))
        return listar_original(alm)

    monkeypatch.setattr(gp, "leer_certificado", _leer)
    monkeypatch.setattr(gp, "journals_de_grass", _listar)

    resultado = await _publicar(
        mo2, almacen, lock_manager, tmp_path, process_lister=_lister, lock_factory=_LockObservado
    )

    assert resultado["success"] is True, resultado["message"]
    for chequeo in ("procesos", "certificado", "journal"):
        tomados, reserva = observado[chequeo]
        assert tomados == {GRASS_CACHE_RESOURCE_ID}, chequeo
        assert reserva == [(gp.AGENT_ID,)], chequeo


async def test_con_el_lock_tomado_no_se_comprueba_ni_se_muta_nada(
    mo2: Instalacion, almacen: AlmacenDeJournal, lock_manager: Any, tmp_path: pathlib.Path
) -> None:
    mo2.certificar()
    assert await lock_manager.acquire_lock(GRASS_CACHE_RESOURCE_ID, "otro-ritual", ttl=30.0)
    llamado: list[bool] = []

    def _lister() -> tuple[str, ...]:
        llamado.append(True)
        return ()

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path, process_lister=_lister)

    assert resultado["estado"] == "LOCK_UNAVAILABLE"
    assert llamado == []
    _nada_publicado(mo2, almacen)


async def test_el_trabajo_de_disco_corre_fuera_del_event_loop(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guardarraíl 2: inventario, verificación, copia y SHA-256 nunca bloquean el auto-renew."""
    mo2.certificar()
    hilo_del_loop = threading.get_ident()
    hilos: dict[str, set[int]] = {}

    def _espiar(nombre: str) -> None:
        original = getattr(gp, nombre)

        def _espia(*args: Any, **kwargs: Any) -> Any:
            hilos.setdefault(nombre, set()).add(threading.get_ident())
            return original(*args, **kwargs)

        monkeypatch.setattr(gp, nombre, _espia)

    for nombre in ("verificar_directorio_contra_manifiesto", "_copiar_artefacto", "leer_certificado", "_armar_staging"):
        _espiar(nombre)

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path)

    assert resultado["success"] is True, resultado["message"]
    assert set(hilos) == {
        "verificar_directorio_contra_manifiesto",
        "_copiar_artefacto",
        "leer_certificado",
        "_armar_staging",
    }
    for nombre, usados in hilos.items():
        assert hilo_del_loop not in usados, nombre


# --------------------------------------------------------------------------- publicar: fallos a mitad


async def test_si_la_copia_no_coincide_se_aborta_antes_de_tocar_mods(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un ``.cgid`` cambiado entre la verificación y la copia: el SHA de la copia manda."""
    mo2.mod.mkdir()
    (mo2.mod / "previo.cgid").write_bytes(b"previo")
    mo2.certificar()
    original = gp._copiar_artefacto

    def _copiar_y_cambiar(origen: pathlib.Path, *args: Any, **kwargs: Any) -> Any:
        origen.write_bytes(b"cambiado-a-mitad")
        return original(origen, *args, **kwargs)

    monkeypatch.setattr(gp, "_copiar_artefacto", _copiar_y_cambiar)

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path)

    assert resultado["success"] is False
    assert resultado["estado"] == "CACHE_MISMATCH"
    assert _bytes_del_arbol(mo2.mod) == {"previo.cgid": b"previo"}
    assert gp.journals_de_grass(almacen) == []
    staging = gp.raiz_de_grass(mo2.mods) / "staging"
    assert not staging.exists() or not any(staging.iterdir())


async def test_si_el_mod_publicado_no_verifica_se_restaura_el_previo(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mo2.mod.mkdir()
    (mo2.mod / "previo.cgid").write_bytes(b"previo")
    mo2.certificar()
    monkeypatch.setattr(gp, "_verificar_mod_publicado", lambda *_a, **_k: (_ for _ in ()).throw(OSError("roto")))

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path)

    assert resultado["success"] is False
    assert resultado["estado"] == "PUBLISH_ROLLED_BACK"
    assert _bytes_del_arbol(mo2.mod) == {"previo.cgid": b"previo"}
    assert gp.journals_de_grass(almacen) == []


async def test_si_la_primera_publicacion_falla_no_queda_mod_a_medias(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mo2.certificar()
    monkeypatch.setattr(gp, "_verificar_mod_publicado", lambda *_a, **_k: (_ for _ in ()).throw(OSError("roto")))

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path)

    assert resultado["estado"] == "PUBLISH_ROLLED_BACK"
    assert not mo2.mod.exists()
    assert gp.journals_de_grass(almacen) == []


def _reserva_load_order() -> list[Any]:
    """Filas de la reserva durable de ``load-order`` (vacía = nadie la retiene)."""
    import sqlite3

    from sky_claw.app.db.load_order_coordination import LoadOrderCoordination

    with contextlib.closing(sqlite3.connect(LoadOrderCoordination().db_path)) as con:
        return list(con.execute("SELECT agent FROM load_order_reservation"))


def _bloquear_en(
    monkeypatch: pytest.MonkeyPatch, nombre: str, *, objeto: Any = gp, vez: int = 1
) -> tuple[threading.Event, threading.Event]:
    """Retiene el hilo de ``<objeto>.<nombre>`` en su llamada ``vez`` hasta ``soltar``; ``entro`` avisa que llegó."""
    entro, soltar = threading.Event(), threading.Event()
    original = getattr(objeto, nombre)
    llamadas = itertools.count(1)

    def _bloqueante(*args: Any, **kwargs: Any) -> Any:
        if next(llamadas) == vez:
            entro.set()
            soltar.wait(30)
        return original(*args, **kwargs)

    monkeypatch.setattr(objeto, nombre, _bloqueante)
    return entro, soltar


async def _cancelar_mientras_corre(tarea: asyncio.Task[Any], entro: threading.Event, soltar: threading.Event) -> None:
    """Cancela con el hilo todavía vivo, lo suelta y exige que la cancelación se propague."""
    assert await asyncio.to_thread(entro.wait, 30)
    tarea.cancel()
    await asyncio.sleep(0.05)
    soltar.set()
    with pytest.raises(asyncio.CancelledError):
        await tarea


async def test_cancelar_durante_el_staging_libera_la_reserva_de_load_order(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review Codex #1209: cancelar mientras se copia el staging no toca ``mods/`` ni abre journal.
    Con la copia terminal y el staging retirado, el cierre se acredita y la reserva de ``load-order``
    se libera: no hace falta un ``reservation-release`` manual y la publicación siguiente corre."""
    mo2.certificar()
    entro, soltar = _bloquear_en(monkeypatch, "_armar_staging")

    tarea = asyncio.ensure_future(_publicar(mo2, almacen, lock_manager, tmp_path))
    await _cancelar_mientras_corre(tarea, entro, soltar)

    _nada_publicado(mo2, almacen)
    assert _reserva_load_order() == []
    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path)
    assert resultado["success"] is True, resultado["message"]


async def test_cancelar_entre_el_staging_y_el_journal_tampoco_deja_nada(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hermano del anterior: con la copia lista y sin journal, ``mods/`` tampoco se tocó todavía."""
    mo2.certificar()
    entro, soltar = _bloquear_en(monkeypatch, "_exigir_procesos_cerrados", vez=2)

    tarea = asyncio.ensure_future(_publicar(mo2, almacen, lock_manager, tmp_path))
    await _cancelar_mientras_corre(tarea, entro, soltar)

    _nada_publicado(mo2, almacen)
    assert _reserva_load_order() == []


@pytest.mark.parametrize("momento", ["abrir", "_verificar_mod_publicado", "marcar_publicada", "cerrar"])
async def test_cancelar_con_el_journal_abierto_termina_de_publicar(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    momento: str,
) -> None:
    """Desde que se journalea, la publicación termina aunque la cancelen (#1219, hermano del ítem 8): cortada en el
    medio, su dueño sigue vivo, así que ni el arranque la recuperaba y ``load-order`` quedaba tomado hasta reiniciar."""
    mo2.certificar()
    objeto = {"abrir": generico, "_verificar_mod_publicado": gp}.get(momento, generico.PublicacionEnCurso)
    entro, soltar = _bloquear_en(monkeypatch, momento, objeto=objeto)

    tarea = asyncio.ensure_future(_publicar(mo2, almacen, lock_manager, tmp_path))
    await _cancelar_mientras_corre(tarea, entro, soltar)

    assert {p.name for p in (mo2.mod / "grass").iterdir()} == set(ARTEFACTOS)
    assert gp.journals_de_grass(almacen) == []
    assert _reserva_load_order() == []


async def test_cancelar_una_publicacion_que_no_se_pudo_revertir_conserva_la_reserva(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """La otra mitad: terminar no es cerrar. Con el journal todavía en disco no se acredita, la cancelen o no."""
    mo2.certificar()
    monkeypatch.setattr(gp, "DirectoryRollback", _RollbackQueNoRestaura)
    monkeypatch.setattr(gp, "_verificar_mod_publicado", lambda *_a, **_k: (_ for _ in ()).throw(OSError("roto")))
    entro, soltar = _bloquear_en(monkeypatch, "_verificar_mod_publicado")

    tarea = asyncio.ensure_future(_publicar(mo2, almacen, lock_manager, tmp_path))
    await _cancelar_mientras_corre(tarea, entro, soltar)

    assert _reserva_load_order() == [(gp.AGENT_ID,)]
    assert len(gp.journals_de_grass(almacen)) == 1


def _robar_la_lease(tmp_path: pathlib.Path, lease: str) -> None:
    """Otro proceso se queda con el recurso: lo sabe la base, el latido de esta corrida todavía no."""
    import sqlite3

    from sky_claw.app.db.load_order_coordination import LoadOrderCoordination

    db = tmp_path / "locks.db" if lease == gp.RECURSO else LoadOrderCoordination().db_path
    with contextlib.closing(sqlite3.connect(db, timeout=30)) as con, con:
        assert con.execute("DELETE FROM resource_locks WHERE resource_id = ?", (lease,)).rowcount == 1


@pytest.mark.parametrize("lease", [gp.RECURSO, "load-order"])
@pytest.mark.parametrize("momento", ["_armar_staging", "abrir", "_verificar_mod_publicado"])
async def test_la_publicacion_pregunta_a_la_base_antes_de_cada_efecto(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    momento: str,
    lease: str,
) -> None:
    """Hermano de la activación (#1219, ítem 13): copiar puede tardar minutos y el latido llega cada varios. Sin una
    de las dos leases no se instala, no se confirma y tampoco se deshace lo hecho: lo resuelve el arranque."""
    mo2.mod.mkdir()
    (mo2.mod / "previo.cgid").write_bytes(b"previo")
    mo2.certificar()
    objeto = generico if momento == "abrir" else gp
    original = getattr(objeto, momento)

    def _y_robar(*a: Any, **k: Any) -> Any:
        hecho = original(*a, **k)
        _robar_la_lease(tmp_path, lease)
        return hecho

    monkeypatch.setattr(objeto, momento, _y_robar)

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path)

    assert resultado["success"] is False
    assert resultado["estado"] == "HOLD_LEASE_LOST", resultado
    if momento == "_verificar_mod_publicado":
        assert len(gp.journals_de_grass(almacen)) == 1
        assert not (mo2.mod / "previo.cgid").exists()  # restaurarlo también era un efecto
    else:
        assert _bytes_del_arbol(mo2.mod) == {"previo.cgid": b"previo"}
        assert gp.journals_de_grass(almacen) == []


# --------------------------------------------------------------------------- recuperación (D-K2/D-K3)


def _interrumpida(mo2: Instalacion, almacen: AlmacenDeJournal, perfil: str = PERFIL) -> generico.PublicacionEnCurso:
    """Crash después del move-aside: backup apartado, mod ausente, dueño muerto."""
    mod = mo2.mods / gp.nombre_del_mod(perfil)
    mod.mkdir()
    (mod / "previo.cgid").write_bytes(b"previo")
    pub = generico.abrir(
        gp.perfil_de_publicacion(perfil),
        almacen,
        mods_dir=mo2.mods,
        run_id=RUN_ID,
        maquina=MAQUINA,
        duenio=_duenio_muerto(),
        endurecer=_sin_endurecer,
    )
    mod.rename(pub.backup)
    return pub


def test_la_recuperacion_restaura_una_publicacion_interrumpida(mo2: Instalacion, almacen: AlmacenDeJournal) -> None:
    _interrumpida(mo2, almacen)

    informes = gp.recuperar_publicaciones_grass(
        almacen=almacen, mods_dir=mo2.mods, profiles_dir=mo2.perfiles, maquina=MAQUINA
    )

    assert [i.veredicto for i in informes] == [Veredicto.RESTAURADO]
    assert (mo2.mod / "previo.cgid").read_bytes() == b"previo"
    assert gp.journals_de_grass(almacen) == []


def test_la_recuperacion_no_distingue_mayusculas_del_perfil(mo2: Instalacion, almacen: AlmacenDeJournal) -> None:
    """Guardarraíl 3: el journal de ``Default`` se encuentra aunque el perfil se pida en otra grafía."""
    _interrumpida(mo2, almacen)
    assert gp.journals_de_grass(almacen) == generico.listar(gp.perfil_de_publicacion("DEFAULT"), almacen)

    informes = gp.recuperar_publicaciones_grass(
        almacen=almacen, mods_dir=mo2.mods, profiles_dir=mo2.perfiles, maquina=MAQUINA
    )
    assert [i.veredicto for i in informes] == [Veredicto.RESTAURADO]


@pytest.mark.parametrize(
    "nombre",
    [
        f"grass-{'0' * 16}-{'a' * 32}.json",  # hash de un perfil que no existe
        "grass-malformado.json",
        f"grass-{'0' * 16}-{'a' * 32}.json.bak",
    ],
)
def test_un_journal_huerfano_queda_en_hold_sin_tocarlo(
    mo2: Instalacion, almacen: AlmacenDeJournal, nombre: str
) -> None:
    almacen.asegurar_directorio()
    huerfano = almacen.directorio / nombre
    huerfano.write_bytes(b"{}")

    informes = gp.recuperar_publicaciones_grass(
        almacen=almacen, mods_dir=mo2.mods, profiles_dir=mo2.perfiles, maquina=MAQUINA
    )

    assert [(i.veredicto, i.journal) for i in informes] == [(Veredicto.HOLD_IDENTIDAD, huerfano)]
    assert huerfano.read_bytes() == b"{}"


def test_el_journal_de_bodyslide_no_es_de_grass(mo2: Instalacion, almacen: AlmacenDeJournal) -> None:
    almacen.asegurar_directorio()
    (almacen.directorio / f"publicacion-{'a' * 32}.json").write_bytes(b"{}")
    (almacen.directorio / f"{'a' * 32}.json").write_bytes(b"{}")

    assert (
        gp.recuperar_publicaciones_grass(almacen=almacen, mods_dir=mo2.mods, profiles_dir=mo2.perfiles, maquina=MAQUINA)
        == ()
    )


def test_un_perfil_borrado_deja_su_journal_en_hold(mo2: Instalacion, almacen: AlmacenDeJournal) -> None:
    (mo2.perfiles / "Otro").mkdir()
    pub = _interrumpida(mo2, almacen, "Otro")
    (mo2.perfiles / "Otro").rmdir()

    informes = gp.recuperar_publicaciones_grass(
        almacen=almacen, mods_dir=mo2.mods, profiles_dir=mo2.perfiles, maquina=MAQUINA
    )

    assert [(i.veredicto, i.journal) for i in informes] == [(Veredicto.HOLD_IDENTIDAD, pub.ruta)]
    assert pub.backup.is_dir()


@pytest.mark.skipif(sys.platform in {"win32", "darwin"}, reason="necesita un FS que distinga mayúsculas")
def test_dos_perfiles_que_solo_difieren_en_mayusculas_quedan_en_hold(
    mo2: Instalacion, almacen: AlmacenDeJournal
) -> None:
    pub = _interrumpida(mo2, almacen)
    (mo2.perfiles / "DEFAULT").mkdir()

    informes = gp.recuperar_publicaciones_grass(
        almacen=almacen, mods_dir=mo2.mods, profiles_dir=mo2.perfiles, maquina=MAQUINA
    )

    assert [i.veredicto for i in informes] == [Veredicto.HOLD_IDENTIDAD]
    assert pub.backup.is_dir()


def test_sin_profiles_legible_todo_journal_queda_en_hold(
    mo2: Instalacion, almacen: AlmacenDeJournal, tmp_path: pathlib.Path
) -> None:
    pub = _interrumpida(mo2, almacen)

    informes = gp.recuperar_publicaciones_grass(
        almacen=almacen, mods_dir=mo2.mods, profiles_dir=tmp_path / "no-existe", maquina=MAQUINA
    )

    assert [(i.veredicto, i.journal) for i in informes] == [(Veredicto.HOLD_IDENTIDAD, pub.ruta)]
    assert pub.backup.is_dir()


async def test_el_reconciliador_se_omite_con_el_recurso_tomado(
    mo2: Instalacion, almacen: AlmacenDeJournal, lock_manager: Any
) -> None:
    pub = _interrumpida(mo2, almacen)
    assert await lock_manager.acquire_lock(GRASS_CACHE_RESOURCE_ID, "grass-cache-service", ttl=30.0)

    resultado = await reconcile_grass_publicaciones(
        almacen=almacen, mods_dir=mo2.mods, profiles_dir=mo2.perfiles, maquina=MAQUINA, lock_manager=lock_manager
    )

    assert resultado.omitido_por_lock is True
    assert resultado.informes == ()
    assert pub.backup.is_dir() and not mo2.mod.exists()


async def test_el_reconciliador_restaura_con_el_recurso_libre(
    mo2: Instalacion, almacen: AlmacenDeJournal, lock_manager: Any
) -> None:
    _interrumpida(mo2, almacen)

    resultado = await reconcile_grass_publicaciones(
        almacen=almacen, mods_dir=mo2.mods, profiles_dir=mo2.perfiles, maquina=MAQUINA, lock_manager=lock_manager
    )

    assert resultado.omitido_por_lock is False
    assert [i.veredicto for i in resultado.informes] == [Veredicto.RESTAURADO]
    assert (mo2.mod / "previo.cgid").read_bytes() == b"previo"
    assert await lock_manager.get_lock_info(GRASS_CACHE_RESOURCE_ID) is None


# --------------------------------------------------------------------------- vocabulario y anclas


def test_el_vocabulario_de_estados_esta_congelado() -> None:
    assert {e.value for e in gp.EstadoPublicacionGrass} == {
        "PUBLISHED",
        "PRECONDITION_FAILED",
        "PROCESSES_RUNNING",
        "CERTIFICATE_MISSING",
        "CACHE_MISMATCH",
        "LOCK_UNAVAILABLE",
        "HOLD_LEASE_LOST",
        "PUBLISH_ROLLED_BACK",
        "PUBLISH_ROLLBACK_PENDING",
        # PR-L (D-L3): un INI de consumo distinto en overwrite taparía al mod.
        "INI_SHADOWED",
    }


def test_los_procesos_que_bloquean_estan_congelados() -> None:
    assert frozenset({"modorganizer.exe", "skyrimse.exe", "skse64_loader.exe"}) == gp.PROCESOS_QUE_BLOQUEAN


def _referencias(nombres: set[str]) -> set[tuple[str, str]]:
    usos = set()
    for archivo in sorted((RAIZ / "sky_claw").rglob("*.py")):
        for nodo in ast.walk(ast.parse(archivo.read_text(encoding="utf-8"))):
            nombre = nodo.id if isinstance(nodo, ast.Name) else nodo.attr if isinstance(nodo, ast.Attribute) else ""
            if nombre in nombres:
                usos.add((nombre, archivo.relative_to(RAIZ).as_posix()))
    return usos


def test_censo_de_call_sites_productivos() -> None:
    """GUI y agente llegan a estado, activación y desactivación sólo por el servicio compartido.
    La publicación directa no tiene llamadores productivos. El helper interno ``_publicar_bajo_locks``
    lo comparte sólo la activación (D-L6, con los locks ya tomados).
    Las recuperaciones corren en el arranque y al empezar la activación o la generación (que chocarían con lo que
    dejó una corrida muerta), y el certificado lo escribe ``generate``. Igualdad literal:
    un usuario nuevo rompe el ancla hasta decidir su receta."""
    assert _referencias(
        {
            "publicar_grass_cache",
            "_publicar_bajo_locks",
            "recuperar_publicaciones_grass",
            "reconcile_grass_publicaciones",
            "escribir_certificado",
            "capturar_manifiesto",
            "activar_grass_cache",
            "desactivar_grass_cache",
            "estado_grass",
            "recuperar_apartados_grass",
            "reconcile_grass_apartados",
        }
    ) == {
        ("_publicar_bajo_locks", "sky_claw/local/tools/grass_publicacion.py"),
        ("_publicar_bajo_locks", "sky_claw/local/tools/grass_activacion.py"),
        ("recuperar_publicaciones_grass", "sky_claw/local/tools/rollback_reconciler.py"),
        ("recuperar_publicaciones_grass", "sky_claw/local/tools/grass_activacion.py"),
        ("reconcile_grass_publicaciones", "sky_claw/app_context.py"),
        ("recuperar_apartados_grass", "sky_claw/local/tools/rollback_reconciler.py"),
        ("recuperar_apartados_grass", "sky_claw/local/tools/grass_activacion.py"),
        ("recuperar_apartados_grass", "sky_claw/local/tools/grass_cache_service.py"),
        ("reconcile_grass_apartados", "sky_claw/app_context.py"),
        ("escribir_certificado", "sky_claw/local/tools/grass_cache_service.py"),
        ("capturar_manifiesto", "sky_claw/local/tools/grass_cache_service.py"),
        ("activar_grass_cache", "sky_claw/local/tools/grass_cache_service.py"),
        ("desactivar_grass_cache", "sky_claw/local/tools/grass_cache_service.py"),
        ("estado_grass", "sky_claw/local/tools/grass_cache_service.py"),
    }


def test_la_publicacion_escribe_inis_solo_en_su_staging_y_nunca_el_modlist() -> None:
    """D-K4 levantado por PR-L (D-L3) sólo para los INIs: la publicación los escribe DENTRO del staging del mod
    (``_armar_staging``) y ahí mismo pasa el gate de sombra compartido. El ``modlist.txt`` sigue prohibido: lo
    escribe únicamente la activación, por ``aplicar_transicion_grass``."""
    fuente = (RAIZ / "sky_claw" / "local" / "tools" / "grass_publicacion.py").read_text(encoding="utf-8")
    arbol = ast.parse(fuente)
    nombres = (
        {n.id for n in ast.walk(arbol) if isinstance(n, ast.Name)}
        | {n.attr for n in ast.walk(arbol) if isinstance(n, ast.Attribute)}
        | {a.name for n in ast.walk(arbol) if isinstance(n, ast.ImportFrom) for a in n.names}
    )
    prohibidos = {
        "escribir_archivo_atomico",
        "escribir_grasscontrol_ini",
        "editar_gch_ini",
        "add_mod_to_modlist",
        "toggle_mod_in_modlist",
        "remove_mod_from_modlist",
        "aplicar_transicion_grass",
        "_write_modlist_atomic",
    }
    assert nombres & prohibidos == set()

    funciones = {n.name: n for n in ast.walk(arbol) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)}
    # Lo nombra un solo lugar, para LEER si el perfil ya usa el mod (#1219, ítem 9).
    nombran = {
        nombre
        for nombre, f in funciones.items()
        if any(isinstance(n, ast.Constant) and n.value == "modlist.txt" for n in ast.walk(f))
    }
    assert nombran == {"_publicar_bajo_locks"}
    lectora = {
        n.func.id if isinstance(n.func, ast.Name) else getattr(n.func, "attr", "")
        for n in ast.walk(funciones["_exigir_mod_inactivo"])
        if isinstance(n, ast.Call)
    }
    assert lectora == {"is_file", "read_enabled_mods", "_coincidencias_de_mod", "bool", "str"} | {
        "RechazoDePublicacionError"
    }
    escriben = {
        nombre
        for nombre, f in funciones.items()
        if any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "_escribir_y_sincronizar"
            for n in ast.walk(f)
        )
    }
    assert escriben == {"_armar_staging"}
    llamadas = {
        n.func.id
        for n in ast.walk(funciones["_armar_staging"])
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
    }
    assert "verificar_sin_sombra_en_overwrite" in llamadas


def _llamadas_del_arranque(nombres: set[str]) -> tuple[ast.Module, dict[str, ast.Call]]:
    arbol = ast.parse((RAIZ / "sky_claw" / "app_context.py").read_text(encoding="utf-8"))
    llamadas = {
        nodo.func.id: nodo
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Name) and nodo.func.id in nombres
    }
    return arbol, llamadas


def test_el_arranque_recupera_las_publicaciones_de_grass_en_su_propio_try() -> None:
    """Hermano de BodySlide: corre DESPUÉS del barrido de move-aside, en un try best-effort PROPIO."""
    nombres = {
        "reconcile_orphan_rollback_backups",
        "reconcile_bodyslide_publicaciones",
        "reconcile_grass_publicaciones",
    }
    arbol, llamadas = _llamadas_del_arranque(nombres)
    assert set(llamadas) == nombres
    grass = llamadas["reconcile_grass_publicaciones"]
    assert grass.lineno > llamadas["reconcile_orphan_rollback_backups"].lineno

    def _try_propio(llamada: ast.Call) -> ast.Try:
        tries = [n for n in ast.walk(arbol) if isinstance(n, ast.Try) and any(m is llamada for m in ast.walk(n))]
        return min(tries, key=lambda t: (t.end_lineno or t.lineno) - t.lineno)

    propio = _try_propio(grass)
    assert any(isinstance(h.type, ast.Name) and h.type.id == "Exception" for h in propio.handlers)
    for hermano in ("reconcile_orphan_rollback_backups", "reconcile_bodyslide_publicaciones"):
        assert not any(n is llamadas[hermano] for n in ast.walk(propio)), hermano
        assert not any(n is grass for n in ast.walk(_try_propio(llamadas[hermano]))), hermano

    argumentos = {k.arg: ast.unparse(k.value) for k in grass.keywords}
    assert argumentos["mods_dir"] == "mo2.mods_dir"
    assert argumentos["profiles_dir"] == "mo2.data_root / 'profiles'"
    assert "identidad_de_maquina" in argumentos["maquina"]
    assert argumentos["lock_manager"] == "lock_manager"
    assert argumentos["almacen"] == "almacen_de_grass()"


def test_el_modulo_nace_estricto_en_mypy() -> None:
    import tomllib

    datos = tomllib.loads((RAIZ / "pyproject.toml").read_text(encoding="utf-8"))
    estrictos = {
        modulo
        for override in datos["tool"]["mypy"]["overrides"]
        if override.get("strict") or override.get("ignore_errors") is False
        for modulo in ([override["module"]] if isinstance(override["module"], str) else override["module"])
    }
    assert "sky_claw.local.tools.grass_publicacion" in estrictos


# --------------------------------------------------------------------------- PR-L D-L5 (opción c): la reserva


class _RollbackQueNoRestaura(gp.DirectoryRollback):
    """La restauración no termina: el mod nuevo y el backup quedan, con el journal abierto."""

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        if exc_type is not None:
            self.rollback_completed = False
            self.finalization_completed = False
            return False
        return bool(await super().__aexit__(exc_type, exc, tb))


async def test_un_rollback_pendiente_con_el_journal_abierto_conserva_la_reserva(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PR-L (pendiente #4 de PR-K): ``ROLLBACK_PENDIENTE`` deja el journal abierto y por eso NO acredita
    el cierre. La reserva durable de ``load-order`` queda retenida, igual que tras una caída del proceso."""
    mo2.mod.mkdir()
    (mo2.mod / "previo.cgid").write_bytes(b"previo")
    mo2.certificar()
    monkeypatch.setattr(gp, "DirectoryRollback", _RollbackQueNoRestaura)
    monkeypatch.setattr(gp, "_verificar_mod_publicado", lambda *_a, **_k: (_ for _ in ()).throw(OSError("roto")))

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path)

    assert resultado["estado"] == "PUBLISH_ROLLBACK_PENDING"
    assert gp.COMANDO_LIBERAR_RESERVA in resultado["message"]
    assert "Para volver a publicar: cerrá Sky-Claw, MO2 y el juego" in resultado["message"]
    rescate = gp.raiz_de_grass(mo2.mods) / "rescate" / resultado["run_id"] / mo2.mod.name
    assert str(rescate).casefold() in resultado["message"].casefold()
    assert len(gp.journals_de_grass(almacen)) == 1
    assert _reserva_load_order() == [(gp.AGENT_ID,)]


async def test_una_lease_perdida_con_el_journal_abierto_conserva_la_reserva(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """La otra mitad de la condición: ``LEASE_PERDIDA`` con backup y journal en disco tampoco acredita."""
    mo2.mod.mkdir()
    (mo2.mod / "previo.cgid").write_bytes(b"previo")
    mo2.certificar()
    tomados: list[SnapshotTransactionLock] = []

    def _fabrica(**kwargs: Any) -> SnapshotTransactionLock:
        tx = SnapshotTransactionLock(**kwargs)
        tomados.append(tx)
        return tx

    def _pierde_la_lease(*_a: Any, **_k: Any) -> None:
        tomados[0]._lease_lost = True

    monkeypatch.setattr(gp, "_verificar_mod_publicado", _pierde_la_lease)

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path, lock_factory=_fabrica)

    assert resultado["estado"] == "HOLD_LEASE_LOST"
    assert "Para volver a publicar: cerrá Sky-Claw, MO2 y el juego" in resultado["message"]
    rescate = gp.raiz_de_grass(mo2.mods) / "rescate" / resultado["run_id"] / mo2.mod.name
    assert str(rescate).casefold() in resultado["message"].casefold()
    assert len(gp.journals_de_grass(almacen)) == 1
    assert _reserva_load_order() == [(gp.AGENT_ID,)]


async def test_una_publicacion_revertida_con_el_journal_cerrado_libera_la_reserva(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mutante del fix: un ``REVERTIDA`` con el journal cerrado sí acredita y libera la reserva."""
    mo2.certificar()
    monkeypatch.setattr(gp, "_verificar_mod_publicado", lambda *_a, **_k: (_ for _ in ()).throw(OSError("roto")))

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path)

    assert resultado["estado"] == "PUBLISH_ROLLED_BACK"
    assert _reserva_load_order() == []


async def test_una_publicacion_revertida_cuyo_journal_no_cierra_retiene_la_reserva(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hermano del ``abrir`` fallido (review CodeRabbit #1212): la reversión terminó pero ``cerrar`` falla, así que
    el journal sigue en disco. El desenlace no puede ser ``REVERTIDA`` (acredita y libera ``load-order``)."""
    mo2.certificar()
    monkeypatch.setattr(gp, "_verificar_mod_publicado", lambda *_a, **_k: (_ for _ in ()).throw(OSError("roto")))

    def _cerrar_que_falla(self: generico.PublicacionEnCurso) -> None:
        raise OSError("antivirus bloqueó el journal")

    monkeypatch.setattr(generico.PublicacionEnCurso, "cerrar", _cerrar_que_falla)

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path)

    assert resultado["success"] is False
    assert resultado["estado"] == "PUBLISH_ROLLBACK_PENDING"
    assert "no se pudo cerrar" in resultado["message"]
    assert len(gp.journals_de_grass(almacen)) == 1
    assert _reserva_load_order() == [(gp.AGENT_ID,)]


@pytest.mark.parametrize("momento", ["antes_del_journal", "despues_del_journal"])
async def test_un_abrir_fallido_retiene_la_reserva_solo_si_el_journal_quedo(
    mo2: Instalacion,
    almacen: AlmacenDeJournal,
    lock_manager: Any,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    momento: str,
) -> None:
    """``abrir`` puede fallar DESPUÉS de escribir el journal (relectura distinta, ``fsync`` del directorio): el
    estado del llamador no puede decir «cerrado» con el journal en disco, o la reserva de ``load-order`` se
    liberaba igual (D-L5, review CodeRabbit #1212). Se enumeran los dos momentos del fallo."""
    mo2.certificar()
    abrir = generico.abrir

    def _abrir_que_falla(*a: Any, **k: Any) -> Any:
        if momento == "antes_del_journal":
            raise OSError("sin permisos en la carpeta de backups")
        abrir(*a, **k)
        raise generico.JournalError("la relectura del journal no coincide")

    monkeypatch.setattr(generico, "abrir", _abrir_que_falla)

    resultado = await _publicar(mo2, almacen, lock_manager, tmp_path)

    assert resultado["success"] is False
    assert resultado["message"]
    if momento == "antes_del_journal":
        assert resultado["estado"] == "PRECONDITION_FAILED"
        assert gp.journals_de_grass(almacen) == []
        assert _reserva_load_order() == []
    else:
        assert resultado["estado"] == "PUBLISH_ROLLBACK_PENDING"
        assert len(gp.journals_de_grass(almacen)) == 1
        assert _reserva_load_order() == [(gp.AGENT_ID,)]
