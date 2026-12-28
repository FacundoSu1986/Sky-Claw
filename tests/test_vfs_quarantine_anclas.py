"""H-4: anclas que ENUMERAN (no muestrean) lo que rodea a la superficie de operador de la cuarentena del broker VFS.

* Quién muta la cuarentena persistida: un camino nuevo que escriba o borre el marcador rompe el test hasta revisarlo.
* Quién arma la ruta del estado del broker (``vfs_bridge``): tres sitios hoy, cualquier otro se revisa.
* Todo ``--mode`` del parser está documentado en ``docs/api/cli_ref.md``.
* La consulta de cuarentena llega al gestor de LODs en producción (no solo en los tests que la inyectan).
"""

from __future__ import annotations

import ast
import pathlib
import types

from sky_claw.app_context import AppContext
from sky_claw.local.mo2 import vfs_quarantine

RAIZ = pathlib.Path(__file__).resolve().parent.parent
# Sin el paréntesis a propósito: ``release_quarantine`` borra con ``asyncio.to_thread(self._quarantine_path.unlink, ...)``,
# o sea que pasa ``unlink`` como callable. Un patrón ``.unlink(`` lo dejaría fuera de la enumeración.
_MUTADORES = (".unlink", ".write_text", ".write_bytes", "os.replace")


def _funciones_que_mutan(
    ruta: pathlib.Path, *, referencia: str | None, mutadores: tuple[str, ...] = _MUTADORES
) -> set[str]:
    """Funciones del archivo que escriben o borran algo y, si hay ``referencia``, la mencionan en su cuerpo.

    ``referencia=None`` no filtra por nombre: sirve cuando el mutador recibe la ruta por parámetro (una función que
    borra ``path`` no menciona ``rutas.lock`` aunque lo borre).
    """
    fuente = ruta.read_text(encoding="utf-8")
    encontradas: set[str] = set()
    for nodo in ast.walk(ast.parse(fuente)):
        if not isinstance(nodo, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        segmento = ast.get_source_segment(fuente, nodo) or ""
        # La creación exclusiva de archivos también es una mutación. No
        # limitar la detección al azúcar write_text/write_bytes de pathlib.
        escritura = any(
            isinstance(call, ast.Call)
            and (
                (isinstance(call.func, ast.Attribute) and call.func.attr == "open")
                or (isinstance(call.func, ast.Name) and call.func.id == "open")
            )
            and any(
                isinstance(arg, ast.Constant)
                and isinstance(arg.value, str)
                and set(arg.value) <= set("rwxa+bt")
                and any(ch in arg.value for ch in "wxa+")
                for arg in [*call.args, *(kw.value for kw in call.keywords if kw.arg == "mode")]
            )
            for call in ast.walk(nodo)
        )
        if (referencia is None or referencia in segmento) and (escritura or any(m in segmento for m in mutadores)):
            encontradas.add(nodo.name)
    return encontradas


def test_los_caminos_que_mutan_el_marcador_de_cuarentena_estan_congelados() -> None:
    en_el_broker = _funciones_que_mutan(RAIZ / "sky_claw/local/mo2/vfs_broker.py", referencia="_quarantine_path")
    en_la_superficie_de_operador = _funciones_que_mutan(
        RAIZ / "sky_claw/local/mo2/vfs_quarantine.py", referencia="rutas.marcador"
    )

    assert en_el_broker == {
        "_load_quarantine",  # reclamación de lock huérfano: escribe el marcador
        "_quarantine_instance",  # pone la cuarentena (os.replace atómico)
        "_registrar_prueba_terminal_tardia",  # el worker_exit tardío la libera solo
        "release_quarantine",  # liberación con un broker vivo
    }
    assert en_la_superficie_de_operador == {"liberar_cuarentena"}  # liberación SIN broker vivo


def test_los_caminos_que_mutan_el_lock_de_instancia_estan_congelados() -> None:
    """La cuarentena también vive en el lock (envenenado u huérfano): quien lo escriba o borre es un mutador más.

    Review CodeRabbit del PR #904: el ancla del marcador no miraba el lock, así que un escritor nuevo de lock cambiaba
    el estado de cuarentena sin entrar al conjunto congelado.
    """
    en_el_broker = _funciones_que_mutan(
        RAIZ / "sky_claw/local/mo2/vfs_broker.py",
        referencia="_instance_lock_path",
        mutadores=(*_MUTADORES, "os.open"),
    )
    # Sin filtrar por nombre: ``_borrar_si_no_cambio`` borra el ``path`` que le pasan.
    en_la_superficie_de_operador = _funciones_que_mutan(RAIZ / "sky_claw/local/mo2/vfs_quarantine.py", referencia=None)

    # RC6: la escritura física se concentró en tres funciones que verifican la identidad del dueño; los llamadores de
    # main (_acquire_instance_file_lock, _release_instance_file_lock, _quarantine_instance, release_quarantine,
    # _reconciliar_lock_de_instancia_limpio) ya no tocan el archivo directamente, pasan por ellas.
    assert (
        en_el_broker
        == {
            "_acquire_instance_lock_metadata",  # crea el lock (O_EXCL) y reclama el huérfano (lo llama _acquire_instance_file_lock)
            "_escribir_lock_propio",  # ÚNICO reescritor (envenenar, reconciliar, liberar): exige poseer el lock
            "_load_quarantine",  # reclamación de lock huérfano al arrancar
            "_release_instance_lock_metadata",  # retiene envenenado o borra al cerrar (lo llama _release_instance_file_lock)
        }
    )
    assert en_la_superficie_de_operador == {"_borrar_si_no_cambio", "liberar_cuarentena"}


def test_los_dos_escritores_del_lock_envenenado_guardan_la_identidad_del_dueno() -> None:
    """Un lock envenenado sin ``create_time`` no puede distinguir al dueño de un PID reciclado: todo sitio lo guarda."""
    arbol = ast.parse((RAIZ / "sky_claw/local/mo2/vfs_broker.py").read_text(encoding="utf-8"))
    envenenados = [
        {k.value for k in nodo.keys if isinstance(k, ast.Constant)}
        for nodo in ast.walk(arbol)
        if isinstance(nodo, ast.Dict)
        and any(isinstance(k, ast.Constant) and k.value == "quarantined" for k in nodo.keys)
    ]

    assert len(envenenados) == 2, "los escritores del lock envenenado cambiaron: revisar este ancla y el liberador"
    assert all("create_time" in claves for claves in envenenados)


def test_quien_muestra_como_liberar_la_cuarentena_conoce_la_raiz_de_mo2() -> None:
    """Sin ``--mo2-root`` el comando apunta a otra instancia: nadie fuera de ``vfs_quarantine`` usa la constante sin raíz."""
    usos = {
        ruta.relative_to(RAIZ).as_posix()
        for ruta in sorted((RAIZ / "sky_claw").rglob("*.py"))
        if ruta.name != "vfs_quarantine.py"
        and any(
            (isinstance(n, ast.Name) and n.id == "COMO_LIBERAR")
            or (isinstance(n, ast.alias) and n.name == "COMO_LIBERAR")
            for n in ast.walk(ast.parse(ruta.read_text(encoding="utf-8")))
        )
    }

    assert usos == set()


def _sitios_con_ruta_del_estado() -> dict[str, int]:
    sitios: dict[str, int] = {}
    for ruta in sorted((RAIZ / "sky_claw").rglob("*.py")):
        cantidad = sum(
            1
            for n in ast.walk(ast.parse(ruta.read_text(encoding="utf-8")))
            if isinstance(n, ast.Constant) and n.value == "vfs_bridge"
        )
        if cantidad:
            sitios[ruta.relative_to(RAIZ).as_posix()] = cantidad
    return sitios


def test_los_sitios_que_arman_la_ruta_del_estado_del_broker_estan_congelados() -> None:
    """Quien arme ``<config>/vfs_bridge/<instancia>`` por su cuenta puede apuntar a otro directorio que el broker."""
    assert (
        _sitios_con_ruta_del_estado()
        == {
            "sky_claw/__main__.py": 3,  # install-vfs-bridge, vfs-health y vfs-quarantine
            "sky_claw/app_context.py": 1,  # el broker de producción
            "sky_claw/local/mo2/wb315_externo.py": 1,  # --sesion exige el mismo descriptor que el instalador
            "sky_claw/local/mo2/wb315_preparacion.py": 1,  # instala el bridge en controller/home/.sky_claw de la copia aislada
        }
    )


def test_todo_modo_de_la_cli_esta_documentado_en_cli_ref() -> None:
    fuente = (RAIZ / "sky_claw/__main__.py").read_text(encoding="utf-8")
    modos: set[str] = set()
    for nodo in ast.walk(ast.parse(fuente)):
        es_add_mode = (
            isinstance(nodo, ast.Call)
            and bool(nodo.args)
            and isinstance(nodo.args[0], ast.Constant)
            and nodo.args[0].value == "--mode"
        )
        if not es_add_mode:
            continue
        for kw in nodo.keywords:
            if kw.arg == "choices" and isinstance(kw.value, ast.List):
                modos = {e.value for e in kw.value.elts if isinstance(e, ast.Constant)}
    assert modos, "no se pudieron extraer los choices de --mode"

    documentacion = (RAIZ / "docs/api/cli_ref.md").read_text(encoding="utf-8")

    sin_documentar = sorted(m for m in modos if f"`{m}`" not in documentacion)
    assert not sin_documentar, f"modos sin documentar en docs/api/cli_ref.md: {sin_documentar}"


def test_el_gestor_de_lods_de_produccion_recibe_la_consulta_de_cuarentena() -> None:
    fuente = (RAIZ / "sky_claw/app_context.py").read_text(encoding="utf-8")
    llamadas = [
        n
        for n in ast.walk(ast.parse(fuente))
        if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "GestorDeTrabajosDeLods"
    ]
    assert llamadas, "no se encontró la construcción de GestorDeTrabajosDeLods en app_context.py"
    for llamada in llamadas:
        assert "consultar_cuarentena" in {kw.arg for kw in llamada.keywords}


def _contexto_con(broker: object, mo2_install_dir: pathlib.Path | None = None) -> types.SimpleNamespace:
    return types.SimpleNamespace(vfs_broker=broker, mo2_install_dir=mo2_install_dir)


def test_el_contexto_traduce_la_cuarentena_del_broker_para_el_agente() -> None:
    broker = types.SimpleNamespace(quarantine_reason="terminalidad desconocida")

    estado = AppContext.estado_de_cuarentena_vfs(_contexto_con(broker))  # type: ignore[arg-type]

    assert estado == {
        "activa": True,
        "razon": "terminalidad desconocida",
        "liberable": False,
        "como_liberar": vfs_quarantine.COMO_LIBERAR,
    }


def test_el_contexto_indica_la_raiz_de_mo2_de_la_sesion_en_el_comando_para_liberar() -> None:
    broker = types.SimpleNamespace(quarantine_reason="terminalidad desconocida")
    raiz = pathlib.Path("D:/Juegos/MO2-no-config")

    estado = AppContext.estado_de_cuarentena_vfs(_contexto_con(broker, raiz))  # type: ignore[arg-type]

    assert estado is not None
    assert estado["como_liberar"] == vfs_quarantine.como_liberar(raiz)
    assert f'--mo2-root "{raiz}"' in estado["como_liberar"]
    assert "--mo2-root" not in vfs_quarantine.COMO_LIBERAR


def test_el_contexto_sin_cuarentena_o_sin_broker_no_informa_nada() -> None:
    assert AppContext.estado_de_cuarentena_vfs(_contexto_con(types.SimpleNamespace(quarantine_reason=None))) is None  # type: ignore[arg-type]
    assert AppContext.estado_de_cuarentena_vfs(_contexto_con(None)) is None  # type: ignore[arg-type]


def test_el_censo_incluye_creacion_exclusiva_y_no_lecturas(tmp_path):
    archivo = tmp_path / "muestra.py"
    archivo.write_text(
        "def alta(p): return p.open('xb')\ndef salida(p): return open(p,mode='x')\ndef leer(p): return p.open('rb')\n",
        encoding="utf-8",
    )
    assert _funciones_que_mutan(archivo, referencia=None) == {"alta", "salida"}
