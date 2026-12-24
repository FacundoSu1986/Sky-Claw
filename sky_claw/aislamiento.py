"""Perfil aislado: un proceso con ``SKYCLAW_ISOLATED`` no toca el keyring ni descubre la máquina real.

Por qué existe (R0, rig real, 2026-11-16/17): un ``AppContext`` armado con un ``HOME`` aislado igual leyó el token de
Telegram del operador del keyring GLOBAL de Windows y ejecutó long-polling, y el zero-config buscó Skyrim en la máquina
real, lo persistió en el ``config.toml`` aislado y lo admitió como raíz del sandbox. Aislar ``HOME`` no alcanza: el
keyring, el registro de Windows y las bibliotecas de Steam son del USUARIO, no del perfil.

La propiedad: *el aislamiento solo protege si TODOS los accesos participan*. Por eso no hay un parche por llamada:

* **keyring**: todas las llamadas del producto pasan por el backend global de ``keyring``. Este módulo instala UN backend
  que **falla** (``keyring.backends.fail``) y así cubre por construcción cada sitio, incluidos los que se agreguen. Los
  sitios ya tratan ese estado como «no configurado» (es el de un Linux headless sin backend). Se instala en dos
  tiempos: al importar el paquete solo se FIJA ``PYTHON_KEYRING_BACKEND`` (``preparar_aislamiento``, sin importar
  ``keyring``), que ``keyring`` lee en su primer uso, así que cubre cualquier acceso en cualquier orden; al construir
  ``Config``/``AppContext`` se instala explícitamente (``aplicar_aislamiento``), por si ``keyring`` ya había elegido
  backend (el arnés activa el interruptor DESPUÉS de importar).
* **descubrimiento de la máquina real** (``AutoDetector`` y ``EnvironmentScanner``): consultan ``perfil_aislado()`` y
  devuelven «no encontrado». Una ruta que el perfil fijó en su config sigue valiendo: se apaga el descubrimiento, no la
  configuración.
* **identidad de la máquina** (``bodyslide_journal.identidad_de_maquina``): no se lee, pero sin ella ningún journal se
  abre y un rig aislado no podía construir. El rig DECLARA una con ``SKYCLAW_ISOLATED_MACHINE_ID``
  (``maquina_del_perfil_aislado``). Sin el perfil aislado la variable se ignora: en el uso normal la identidad sale
  siempre de la máquina.

Se instala el backend que FALLA y no el nulo (``keyring.backends.null``) a propósito: con el nulo ``set_password``
«funciona» sin guardar nada y ``Config._load_from_keyring`` creería haber migrado el secreto al keyring y lo BORRARÍA del
TOML. Con el que falla el secreto se queda donde estaba (contrato fail-closed de AGENTS.md, «Secretos en
``Config.save()``»).

El aislamiento es irreversible dentro del proceso (el backend no se «des-instala»): un perfil aislado no vuelve a ver el
keyring real por apagar la variable después. Anclas: ``tests/test_aislamiento_perfil.py``.

Este módulo lo importa ``sky_claw/__init__.py`` en CADA arranque, también el del worker VFS, que prueba su Job antes de
importar nada pesado (``vfs_arranque.py``, H-02): ``sky_claw/__main__.py`` importa el paquete ANTES de despachar a
``arrancar_worker``. ``import keyring`` llama a ``platform.system()`` a nivel de módulo (``keyring/util/platform_.py``) y
en Windows esa llamada lanza ``cmd.exe /c ver``: un subproceso creado antes de probar la contención. Por eso el hook del
PAQUETE no importa ``keyring`` (ni nada fuera de la librería estándar): solo fija la variable de entorno. ``keyring`` se
importa dentro de ``aplicar_aislamiento``, que corre al construir ``Config``/``AppContext`` (nunca en el worker). Anclado
por ``test_importar_sky_claw_no_importa_keyring_ni_llama_a_platform_system``.

Verificado leyendo el código de ``keyring`` 24.0.0 (el mínimo declarado) y 25.7.0 (el del lock): los dos eligen el backend
de forma perezosa en el primer uso (``get_keyring`` → ``init_backend`` → ``load_env``) y ninguno lo inicializa al importar;
las versiones intermedias no se revisaron. Con una versión que eligiera el backend al importar, el orden «leer keyring
antes de construir ``Config``/``AppContext``» quedaría sin cubrir (los hooks explícitos de esos dos siguen valiendo).
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

#: Variable de entorno que activa el perfil aislado. La escriben el runbook del rig y los arneses: no se renombra a la
#: ligera (``tests/test_aislamiento_perfil.py`` congela el nombre).
ENV_PERFIL_AISLADO = "SKYCLAW_ISOLATED"

#: Lo que APAGA el interruptor. Cualquier otro valor no vacío lo ENCIENDE: es un interruptor de seguridad y un typo
#: («ture») no puede dejar al proceso tocando la máquina real (fail-closed).
_VALORES_QUE_LO_APAGAN = frozenset({"", "0", "false", "no", "off", "n", "f"})

#: Identidad de máquina que declara el arnés o el rig. Solo se lee con el perfil aislado.
ENV_MAQUINA_AISLADA = "SKYCLAW_ISOLATED_MACHINE_ID"

#: Antepuesto a la identidad declarada: así nunca coincide con la de una máquina real (un ``MachineGuid`` o un
#: ``machine-id`` no llevan ``:``) y ninguno de los dos perfiles restaura un journal del otro.
PREFIJO_DE_MAQUINA_AISLADA = "aislada:"

_LARGO_MAXIMO_DE_MAQUINA = 64
_CARACTERES_DE_MAQUINA = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")


def perfil_aislado() -> bool:
    """¿Este proceso corre con el perfil aislado? Sin la variable (o con un valor «apagado») es ``False``."""
    valor = os.environ.get(ENV_PERFIL_AISLADO)
    if valor is None:
        return False
    return valor.strip().casefold() not in _VALORES_QUE_LO_APAGAN


def maquina_del_perfil_aislado() -> str | None:
    """La identidad de máquina que declaró el rig, con su prefijo; ``None`` si no hay o no es válida (fail-closed).

    Sin el perfil aislado es siempre ``None``: la variable no puede suplantar la identidad de la máquina en el uso normal.
    """
    if not perfil_aislado():
        return None
    valor = os.environ.get(ENV_MAQUINA_AISLADA, "").strip()
    if not valor:
        return None
    if len(valor) > _LARGO_MAXIMO_DE_MAQUINA or not _CARACTERES_DE_MAQUINA.issuperset(valor):
        logger.error(
            "%s no es válida: admite hasta %d letras, números, puntos o guiones. Se trata como si no estuviera.",
            ENV_MAQUINA_AISLADA,
            _LARGO_MAXIMO_DE_MAQUINA,
        )
        return None
    return PREFIJO_DE_MAQUINA_AISLADA + valor


def mensaje_de_claves_con_perfil_aislado(superficie: str, config_path: str | os.PathLike[str] | None) -> str:
    """Lo que ve el operador cuando *superficie* no puede guardar claves porque el perfil es aislado (rig 2026-12-07, P5).

    Una sola copia para todas las superficies que escriben secretos (censo en ``tests/test_aislamiento_perfil.py``). No
    sugiere un backend de keyring de archivo: el aislamiento lo prohíbe a propósito. Lo que SÍ vale bajo aislamiento son
    las claves en texto plano del ``config.toml`` del perfil (``Config`` las lee y, con el keyring fallando, no las
    borra del archivo).
    """
    destino = (
        "el config.toml del perfil" if config_path is None else f"el config.toml del perfil ({os.fspath(config_path)})"
    )
    return (
        f"Perfil aislado ({ENV_PERFIL_AISLADO}=1): el keyring está apagado a propósito y {superficie} no puede guardar "
        f"claves, así que no se guardó nada. Escribí las claves en texto plano en {destino} (por ejemplo "
        '`deepseek_api_key = "..."`; con `first_run = false` el asistente no vuelve a aparecer) y reiniciá Sky-Claw. '
        "Hay una plantilla en docs/operations/r0_recertificacion_en_rig.md (regla 7)."
    )


#: Variable que ``keyring`` consulta en su primer uso para elegir backend (``keyring.core.load_env``).
ENV_BACKEND_KEYRING = "PYTHON_KEYRING_BACKEND"

#: El backend que falla, por el nombre con el que ``keyring`` lo carga desde ``ENV_BACKEND_KEYRING``.
BACKEND_QUE_FALLA = "keyring.backends.fail.Keyring"


def preparar_aislamiento() -> bool:
    """Fija el backend de keyring que falla SIN importar ``keyring``. Devuelve si el perfil es aislado.

    Es lo único que hace el hook del paquete (``sky_claw/__init__.py``): ver el docstring del módulo (el worker VFS no
    puede importar ``keyring`` antes de probar su Job). El perfil aislado gana sobre un backend que el arnés haya fijado
    en la misma variable. La variable la heredan los procesos hijos, que además heredan el interruptor.
    """
    if not perfil_aislado():
        return False
    os.environ[ENV_BACKEND_KEYRING] = BACKEND_QUE_FALLA
    return True


def aplicar_aislamiento() -> bool:
    """Instala el backend de keyring que falla si el perfil es aislado. Devuelve si el aislamiento quedó activo.

    Idempotente y barato: sin el interruptor no importa ``keyring`` ni toca nada. Con el interruptor reinstala el backend
    en cada llamada (a propósito: reemplaza cualquier backend que alguien haya fijado antes).
    """
    if not perfil_aislado():
        return False
    try:
        import keyring
        from keyring.backends import fail
    except ImportError:
        # Sin la librería no hay keyring que aislar (un worker mínimo): nada que hacer.
        return False
    # `keyring` no tipa el constructor de sus backends (stub incompleto): mypy lo ve como llamada sin tipar. Es el único
    # silenciado de este módulo y no afecta lo que se instala (el contrato es `KeyringBackend`).
    keyring.set_keyring(fail.Keyring())  # type: ignore[no-untyped-call]
    logger.info("Perfil aislado (%s): el keyring del usuario queda fuera de este proceso.", ENV_PERFIL_AISLADO)
    return True
