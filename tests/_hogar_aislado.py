"""Hogar de usuario AISLADO de la sesión: mientras corre la suite, ``~`` no es la carpeta real de quien la corre.

Por qué existe (medido el 2026-12-25): la suite escribía en el ``~/.sky_claw`` del desarrollador, que es estado real de
la app. El aislamiento por test de ``conftest`` (``SystemPaths.runtime_state_dir`` y ``LOCALAPPDATA``) no lo evitaba:

* un **proceso hijo** importa ``sky_claw`` de cero y vuelve a preguntar ``Path.home()``: el parche vive en el proceso de
  pytest y no viaja;
* un test que llama a ``monkeypatch.undo()`` deshace también los parches de los fixtures autouse, que usan ese mismo
  ``monkeypatch``: desde ahí el propio proceso de pytest escribe en el hogar real (uno tomaba una reserva en
  ``load_order/locks.db``, la base de candados de la app);
* lo que sale de ``Path.home()`` por otro camino nunca estuvo cubierto: el token de métricas de ``AppContext``, la base
  ``dlq.db`` de los eventos y las rutas que se congelan al importar (``Config.DEFAULT_CONFIG_DIR`` y sus derivadas).

La propiedad es del mecanismo y no de cada test: *ningún entorno, ni el del proceso de pytest ni el que recibe un hijo,
lleva al hogar real*. La sostienen dos piezas:

1. ``conftest`` llama a :meth:`HogarDeSesion.aislar` **antes** de importar ``sky_claw``: las rutas que se congelan al
   importar ya nacen aisladas y todo hijo hereda ese entorno sin que su test haga nada.
2. **Una guarda** mira cada lanzamiento y corta, antes de crearlo, al hijo que igual recibiría el hogar real por un
   ``env=`` propio. El test que lo lanza falla y el mensaje nombra la variable.

Ancla: ``tests/test_hogar_aislado_invariant.py``.
"""

from __future__ import annotations

import atexit
import contextlib
import functools
import os
import pathlib
import sys
import tempfile
from collections.abc import Iterator, Mapping
from typing import Any

import pytest

_REPO = pathlib.Path(__file__).resolve().parents[1]

#: Todo lo que le dice a un proceso dónde está la carpeta del usuario. Lo que ``_perfil`` no fija se QUITA del entorno.
_VARIABLES = (
    "USERPROFILE",
    "HOME",
    "HOMEDRIVE",
    "HOMEPATH",
    "LOCALAPPDATA",
    "APPDATA",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
    "XDG_STATE_HOME",
    "GIT_CONFIG_GLOBAL",  # con ella, git ignora ``HOME`` y usa la configuración real del usuario
)

#: Las que la guarda compara tal cual; ``HOMEDRIVE`` y ``HOMEPATH`` solo dicen algo juntas.
_DIRECTAS = ("USERPROFILE", "HOME", "LOCALAPPDATA", "APPDATA")

#: Windows arma sus Known Folders con ``USERPROFILE`` y no contesta por una carpeta que no existe: con un perfil vacío,
#: ``known_folders`` la da por indeterminada y la admisión del ``external_work_root`` falla cerrada.
_CARPETAS_DEL_PERFIL = ("AppData/Local", "AppData/Roaming", "Desktop", "Documents", "Downloads")

#: Evento de auditoría que crea un proceso -> en qué argumento viaja su entorno (``None``: siempre hereda).
#: ``_winapi.CreateProcess`` es ``multiprocessing``, que no pasa por ``subprocess``.
_LANZAMIENTOS: dict[str, int | None] = {"subprocess.Popen": 3, "os.system": None, "_winapi.CreateProcess": None}

#: Lo lanza la biblioteca estándar en Linux (``ctypes.util.find_library``, por ejemplo al importar ``keyring``) con un
#: entorno sin ``HOME`` que ningún test arma ni puede corregir. Lista las bibliotecas del sistema: no usa ningún hogar.
_LDCONFIG = "/sbin/ldconfig"


def _perfil(raiz: pathlib.Path) -> dict[str, str]:
    """Las variables de un perfil en *raiz*, coherentes entre sí."""
    if sys.platform != "win32":
        return {"HOME": str(raiz)}
    return {
        "USERPROFILE": str(raiz),
        "HOME": str(raiz),
        "HOMEDRIVE": raiz.drive,
        "HOMEPATH": str(raiz)[len(raiz.drive) :],
        "LOCALAPPDATA": str(raiz / "AppData" / "Local"),
        "APPDATA": str(raiz / "AppData" / "Roaming"),
    }


def _leer() -> dict[str, str]:
    return {variable: os.environ[variable] for variable in _VARIABLES if variable in os.environ}


def _fijar(valores: Mapping[str, str]) -> None:
    for variable in _VARIABLES:
        if variable in valores:
            os.environ[variable] = valores[variable]
        else:
            os.environ.pop(variable, None)


def _clave(ruta: str) -> str:
    """Comparable entre grafías: resuelve enlaces y nombres 8.3, y no distingue mayúsculas en Windows."""
    return os.path.normcase(os.path.realpath(ruta))


def _hogares(entorno: Mapping[Any, Any]) -> dict[str, str]:
    """Variable -> carpeta del usuario a la que lleva en *entorno*: el hogar y, en Windows, su ``AppData``."""
    valores = {os.fsdecode(nombre): os.fsdecode(valor) for nombre, valor in entorno.items()}
    if sys.platform == "win32":
        valores = {nombre.upper(): valor for nombre, valor in valores.items()}
    hogares = {nombre: valores[nombre] for nombre in _DIRECTAS if valores.get(nombre)}
    if valores.get("HOMEPATH"):
        hogares["HOMEDRIVE+HOMEPATH"] = valores.get("HOMEDRIVE", "") + valores["HOMEPATH"]
    return hogares


class HogarDeSesion:
    """El hogar aislado y, para los pocos que lo necesitan de verdad, el real (quiénes son lo congela el ancla)."""

    def __init__(self, raiz: pathlib.Path) -> None:
        self.raiz = raiz
        #: ``Path.home()`` de quien corre la suite. Solo para LEER.
        self.real = pathlib.Path(os.path.expanduser("~"))
        #: Módulos de ``sky_claw`` ya importados al aislar: congelaron el hogar real. Tiene que estar vacío.
        self.importados_antes = sorted(m for m in sys.modules if m.partition(".")[0] == "sky_claw")
        self._originales = _leer()
        self._reales = {_clave(r) for e in (_perfil(self.real), self._originales) for r in _hogares(e).values()}
        self._real_autorizado = False

    @classmethod
    def aislar(cls) -> HogarDeSesion:
        """Crea el hogar aislado, mueve a él el entorno del proceso y deja puesta la guarda."""
        # En la raíz del repo, junto a ``.pytest-tmp`` (``.gitignore`` ya cubre ``/.pytest-*/``), y no bajo ``TEMP``: el
        # estado durable no puede vivir en la carpeta descartable, y hay tests que lo comprueban sobre este hogar.
        hogar = cls(pathlib.Path(tempfile.mkdtemp(prefix=".pytest-hogar-", dir=_REPO)))
        for carpeta in _CARPETAS_DEL_PERFIL:
            (hogar.raiz / carpeta).mkdir(parents=True)
        # Git rechaza un checkout de otro dueño («dubious ownership») salvo que la configuración global lo autorice, y la
        # del usuario quedó afuera. Se autoriza este checkout y ninguno más.
        (hogar.raiz / ".gitconfig").write_text(f'[safe]\n\tdirectory = "{_REPO.as_posix()}"\n', encoding="utf-8")
        _fijar(_perfil(hogar.raiz))
        atexit.register(hogar.limpiar)
        hogar._poner_la_guarda()
        return hogar

    def _caminos_al_real(self, entorno: Mapping[Any, Any]) -> list[str]:
        """Con qué variables de *entorno* un proceso llegaría al hogar real (vacío: no llega)."""
        hogares = _hogares(entorno)
        caminos = [nombre for nombre, ruta in hogares.items() if _clave(ruta) in self._reales]
        if sys.platform != "win32" and "HOME" not in hogares:
            caminos.append("HOME (ausente: POSIX usa el hogar de la cuenta)")
        return caminos

    def _poner_la_guarda(self) -> None:
        """Deja :meth:`_vigilar` delante de lo que crea procesos, sin un gancho de auditoría (``sys.addaudithook``).

        Un gancho corre en cada evento del intérprete, y uno es ``sys.settrace``, con el que coverage entra en cada hilo
        que nace. En Python 3.11, si el hilo cede el turno ahí adentro, el que instale su traza en ese momento muere con
        «Cannot install a trace function while another trace function is being installed»: el CI fallaba al azar, en
        tests ajenos.
        """
        auditar = sys.audit

        def audit(evento: str, *argumentos: Any) -> None:
            self._vigilar(evento, argumentos)
            auditar(evento, *argumentos)

        # Por acá avisa ``subprocess``, y también quien crea el proceso por su cuenta y lo declara, como ``wb315_job``.
        sys.audit = audit
        # Estas dos son de C: emiten su evento sin pasar por ``sys.audit``.
        self._rodear(os, "system")
        if sys.platform == "win32":
            import _winapi

            self._rodear(_winapi, "CreateProcess")

    def _rodear(self, modulo: Any, nombre: str) -> None:
        """Pone la guarda delante de ``modulo.nombre``, que se llama igual que su evento de auditoría."""
        original = getattr(modulo, nombre)

        @functools.wraps(original)
        def vigilada(*argumentos: Any, **opciones: Any) -> Any:
            self._vigilar(f"{modulo.__name__}.{nombre}", (*argumentos, *opciones.values()))
            return original(*argumentos, **opciones)

        setattr(modulo, nombre, vigilada)

    def _vigilar(self, evento: str, argumentos: tuple[Any, ...]) -> None:
        if evento not in _LANZAMIENTOS or self._real_autorizado or argumentos[0] == _LDCONFIG:
            return
        indice = _LANZAMIENTOS[evento]
        propio = None if indice is None else argumentos[indice]
        caminos = self._caminos_al_real(os.environ if propio is None else propio)
        if caminos:
            # ``pytest.fail`` y no una excepción común: no hereda de ``Exception``, así que un ``except Exception`` del
            # código probado no se la traga y el test que lanzó falla igual.
            pytest.fail(
                f"Iba a lanzarse un proceso con el hogar REAL del usuario ({', '.join(caminos)}), donde vive el estado "
                "de la app (~/.sky_claw). No se creó. Heredá el entorno de pytest (`{**os.environ, ...}`), que ya está "
                "aislado, o dale al hijo una carpeta bajo tmp_path."
            )

    @contextlib.contextmanager
    def restaurado(self) -> Iterator[None]:
        """Devuelve el entorno REAL mientras dura el bloque, con la guarda apagada.

        Solo para los smokes a pedido contra la máquina real, que nunca corren en CI.
        """
        aislado = _leer()
        _fijar(self._originales)
        self._real_autorizado = True
        try:
            yield
        finally:
            self._real_autorizado = False
            _fijar(aislado)

    def limpiar(self) -> None:
        """Borra el hogar aislado sin atravesar enlaces. Se puede llamar más de una vez."""
        from sky_claw.app.security.links import rmtree_link_aware

        with contextlib.suppress(OSError):
            rmtree_link_aware(self.raiz, limpiar_readonly=True)
        if self.raiz.exists():
            print(f"\n[HOGAR AISLADO] Quedó {self.raiz}: algún proceso todavía lo usa.", file=sys.stderr)
