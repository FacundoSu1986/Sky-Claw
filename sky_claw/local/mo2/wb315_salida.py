"""Proyección de la única salida que el Panel WB315 puede publicar.

El lector del *cálculo* sigue rechazando cualquier Bashed Patch. Aquí se parte de
un recibo de activación y se prueba la transformación inversa, sin alterar las
listas ni el informe de LOOT. La posición del ESP se valida antes de filtrarlo.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sky_claw.local.mo2 import wb315_candidate_lab as lab
from sky_claw.local.mo2 import wb315_externo as externo
from sky_claw.local.mo2 import wb315_posteriores as posteriores
from sky_claw.local.mo2 import wb315_primarios as primarios
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.activar_wb315 import MOD as MOD
from sky_claw.local.mo2.plugin_bundle.skyclaw_bridge.activar_wb315 import carpeta_salida
from sky_claw.local.mo2.vfs_attestation import parsear_modlist_bytes
from sky_claw.local.mo2.wb315_perfil import Orden, carpeta
from sky_claw.local.mo2.wb315_posteriores import Foto as Foto
from sky_claw.local.mo2.wb315_posteriores import filas
from sky_claw.local.mo2.wb315_recursos import seleccionar_recursos_wb315
from sky_claw.local.mo2.wb315_vista import Entrada
from sky_claw.local.mo2.wrye_bash_contract import _path
from sky_claw.local.tools import etapa6_testigos as testigos
from sky_claw.local.tools import stage_readiness as dag
from sky_claw.local.tools.grass_salida_dag import capturas_sin_cache_propia
from sky_claw.local.tools.output_targets import bashed_patch_en_overlay
from sky_claw.local.tools.wrye_bash_runner import BASHED_PATCH_NAME as ESP
from sky_claw.local.validators.plugin_header import PluginHeaderError, read_plugin_header
from sky_claw.local.validators.plugin_limits import FULL_PLUGIN_LIMIT, LIGHT_PLUGIN_LIMIT


def destino(mo: Path) -> Path:
    return _path(carpeta_salida(mo) / ESP)


def clave_de(perfil: Path, juego: Path) -> testigos.ClaveDeTestigo:
    return testigos.clave_de_testigo(
        plugins_txt=_path(perfil / "plugins.txt"), destino_data=_path(juego / "Data" / ESP)
    )


def es_almacen_copia(mo: Path, almacen: object) -> bool:
    """La coincidencia de un nombre de mod fuera de la sesión no otorga ni quita frescura."""
    return (
        isinstance(almacen, testigos.AlmacenJSON)
        and mo.name == "MO2"
        and almacen.ruta == mo.parent / "WB315/control/home/.sky_claw/state" / testigos.NOMBRE_DEL_ARCHIVO
    )


def almacen_copia(mo: Path) -> testigos.AlmacenJSON:
    """También se usa al abrir desde el lanzador, antes de configurar HOME."""
    estado = _path(mo.parent / "WB315/control/home/.sky_claw/state")
    return testigos.AlmacenJSON(_path(estado / testigos.NOMBRE_DEL_ARCHIVO))


def _exigir_unico(raiz: Path, nombre: str, *, presente: bool) -> None:
    coincidencias = [p.name for p in _path(raiz).iterdir() if p.name.rstrip(". ").casefold() == nombre.casefold()]
    if coincidencias != ([nombre] if presente else []):
        raise ValueError("Hay otro proveedor del parche o el destino de WB315 es ambiguo.")


def exigir_destino(mo: Path, juego: Path, *, publicado: str | None = None) -> Path:
    """También se inspeccionan mods apagados. Nunca se pisan ni se adoptan."""
    if mo.name != "MO2" or juego != mo.parent / "Skyrim SE" or _path(mo) != mo or _path(juego) != juego:
        raise ValueError("Se requiere una copia portable de WB315.")
    p = destino(mo)
    mods = p.parent.parent
    _exigir_unico(mods, MOD, presente=publicado is not None)
    _exigir_unico(juego / "Data", ESP, presente=False)
    # La capa dominante no figura en modlist.txt. La copia se admitió vacía
    # y ni siquiera un archivo de bytes idénticos conserva su proveedor.
    if any(_path(mo / "overwrite").iterdir()):
        raise externo.DiagnosticoIncompletoError(
            "La copia de WB315 requiere Overwrite vacío. Si una etapa dejó archivos ahí, pasalos a su mod de salida."
        )
    for hijo in mods.iterdir():
        if _path(hijo).is_dir() and hijo != p.parent:
            _exigir_unico(hijo, ESP, presente=False)
    if publicado is None:
        if p.parent.exists():
            raise ValueError("La carpeta de salida de WB315 ya está ocupada.")
    else:
        nombres = {_path(f).name for f in p.parent.iterdir()}
        if nombres not in ({ESP}, {ESP, "meta.ini"}) or lab.digest(p) != publicado:
            raise ValueError("La carpeta administrada no contiene únicamente el ESP aprobado y metadatos de MO2.")
        if "meta.ini" in nombres and not _path(p.parent / "meta.ini").is_file():
            raise ValueError("Metadatos de salida inválidos.")
    return p


def huella_entradas(entradas: dict[str, Entrada], perfil: Path, juego: Path) -> str:
    """Incluye recurso, proveedor, prioridad efectiva e INI, sin los datos volátiles de la ventana."""
    return lab._pin_canonico(
        {
            "archivos": {k: (str(e.archivo), e.ruta, e.sha256) for k, e in entradas.items()},
            "ini": {p.name: lab.digest(p) for p in externo._inis(perfil)},
            "ccc": primarios.capturar(perfil, juego).huellas()["skyrim.ccc"],
        }
    )


def configuracion_grupos(mo: Path, perfil: str) -> tuple[str | None, tuple[str, ...]]:
    """El Panel portable arranca en control. No buscar settings del usuario ni requerir un motor."""
    from sky_claw.local.validators.etapas_previas_lods import descubrir_grupos_de_synthesis

    ruta = _path(mo.parent / "WB315/control/PipelineSettings.json")
    if not ruta.exists():
        return None, ()
    antes = lab.digest(ruta)
    grupos = descubrir_grupos_de_synthesis(settings_path=ruta, profile_identifier=perfil, usar_cwd=False)
    if not grupos or lab.digest(_path(ruta)) != antes:
        raise ValueError("No se pudo verificar la configuración de las salidas posteriores.")
    return antes, grupos


def comprobar_plugins(
    orden: Orden, entradas: dict[str, Entrada], privado: Path, *, grupos: tuple[str, ...] = ()
) -> None:
    """La primera activación va tras todas las entradas y antes de las etapas posteriores."""
    lista: Foto = {"loadorder.txt": "\n".join((*orden.orden, ESP)).encode()}
    if dag._nombres_de_salida_dinamicos((lista,), grupos) or (
        {p.casefold() for p in orden.orden} & {p.casefold() for p in dag.OUTPUTS_PLUGINS_POSTERIORES}
    ):
        raise ValueError("Usá un perfil sin salidas de etapas posteriores para la primera activación.")
    _exigir_dependencias((*orden.activos, ESP), {k: e.archivo for k, e in entradas.items()} | {ESP.lower(): privado})


def _exigir_dependencias(activos: tuple[str, ...], archivos: Mapping[str, Path]) -> None:
    """También mide el orden que ya incluye las salidas posteriores. El tope de plugins es el mismo."""
    previos: set[str] = set()
    ligeros = 0
    for nombre in activos:
        try:
            cabecera = read_plugin_header(_path(archivos[nombre.lower()]))
        except PluginHeaderError as exc:
            raise externo.DiagnosticoIncompletoError(f"No se pudo leer el encabezado de «{nombre}».") from exc
        maestros = [n.casefold() for n in cabecera.masters]
        if not set(maestros) <= previos or len(set(maestros)) != len(maestros) or nombre.casefold() in previos:
            raise externo.DiagnosticoIncompletoError(
                f"«{nombre}» está repetido o le falta un maestro activo que cargue antes."
            )
        previos.add(nombre.casefold())
        if cabecera.is_light or nombre.lower().endswith(".esl"):
            ligeros += 1
    if ligeros > LIGHT_PLUGIN_LIMIT or len(previos) - ligeros > FULL_PLUGIN_LIMIT:
        raise externo.DiagnosticoIncompletoError("El perfil superaría la capacidad de plugins del juego.")


def _nombre(fila: str) -> str:
    return fila.strip().lstrip("*+-").strip().lower()


def contiene_mod(foto: Foto) -> bool:
    datos = foto.get("modlist.txt")
    return bool(
        datos
        and MOD.lower().encode() in datos.lower()
        and any(_nombre(fila) == MOD.lower() for fila in filas(foto, "modlist.txt"))
    )


def proyectar(foto: Foto) -> Foto:
    """Quita exactamente las tres filas acreditadas de la captura post, nunca del disco."""
    base: Foto = {}
    for archivo, objetivo in (("modlist.txt", "+" + MOD), ("plugins.txt", "*" + ESP), ("loadorder.txt", ESP)):
        entradas = filas(foto, archivo)
        if (
            not entradas
            or entradas[0 if archivo == "modlist.txt" else -1] != objetivo
            or sum(_nombre(f) == _nombre(objetivo) for f in entradas) != 1
        ):
            raise ValueError("Activación, nombre o posición del Bashed Patch inválidos.")
        datos = foto[archivo]
        assert datos is not None
        base[archivo] = b"".join(
            f
            for f in datos.removeprefix(b"\xef\xbb\xbf").splitlines(keepends=True)
            if f.rstrip(b"\r\n") != objetivo.encode()
        )
    return base


def revalidar_origen(mo: Path, juego: Path, perfil: Path, reserva: testigos.ReservaWB315) -> None:
    """El mod ya fue copiado, pero no debe intervenir en la selección anterior a MO2."""
    seleccion = externo.inventario_perfil(mo, juego, perfil.name)
    if huella_entradas(seleccion.entradas, perfil, juego) != reserva.entradas:
        raise ValueError("Las fuentes cambiaron durante la copia del parche.")
    seleccion.comprobar_seleccion(juego)
    exigir_privado(mo, perfil.name, reserva)


def exigir_privado(mo: Path, perfil: str, reserva: testigos.ReservaWB315) -> Path:
    """No se lee ninguna ruta del informe ni de una respuesta del navegador."""
    ident = reserva.corrida
    raiz = mo.parent / "WB315/salida" / ("wb315-" + ident)
    privado = _path(raiz / "runs" / ident / "snapshot/out" / ESP)
    informes = raiz / "reports" / ident
    informe = _path(informes / "report.json")
    if lab.digest(privado) != reserva.sha256_salida or lab.digest(informe) != reserva.informe:
        raise ValueError("El original privado o su informe cambiaron.")
    r = lab.read(informe)
    if (
        r.get("job_sha256") != lab.digest(_path(informes / "job.json"))
        or r.get("profile") != perfil
        or r.get("run_id") != ident
        or r.get("journal_transaction_id") != reserva.tx_calculo
        or r.get("tx_loot") != reserva.tx_loot
        or r.get("terminal_state") != "confirmed"
        or r.get("success") is not True
        or r.get("patch_not_activated") is not True
        or not isinstance(r.get("result"), dict)
        or r["result"].get("sha256") != reserva.sha256_salida
    ):
        raise ValueError("La operación de origen no corresponde al recibo de activación.")
    return privado


@dataclass(frozen=True, slots=True)
class VistaPublicada:
    """Lo que MO2 debería mostrar ahora, con el parche y las salidas acreditadas."""

    mods_dir: Path
    rutas: tuple[str, ...]
    respuesta: dict[str, Any]
    salidas: posteriores.Posteriores
    #: Nombres en minúsculas de los BSA que hay en la raíz de Data y de los mods activos.
    bsa: frozenset[str]


def inspeccionar(
    mo: Path,
    juego: Path,
    perfil: Path,
    reserva: testigos.ReservaWB315,
    post: Foto,
    *,
    actual: Foto | None = None,
    plugins: tuple[str, ...] = (),
) -> VistaPublicada:
    """Acredita la proyección sin permitir que se convierta en receta para otro cálculo.

    ``post`` es la foto del recibo y ``actual``, la del perfil vivo. Sin ``actual`` no se admite ninguna salida
    posterior. ``plugins`` son los nombres que declara quien consulta y sólo sirven para rechazar una colisión.
    """
    if carpeta(mo, perfil.name) != perfil:
        raise ValueError("Perfil de salida equivocado.")
    for nombre in post:
        _path(perfil / nombre)
    actual = post if actual is None else actual
    base = proyectar(post)
    if dag.huella_de_captura(base, outputs_plugins=()) != reserva.contexto_loot:
        raise ValueError("La salida no permite recuperar las entradas del orden aprobado.")
    previos = {_nombre(f) for a in ("plugins.txt", "loadorder.txt") for f in filas(post, a)}
    if previos & {p.lower() for p in plugins}:
        raise ValueError("Una salida posterior coincide con un plugin previo o con el Bashed Patch.")
    mods_dir = externo.validar_instancia(mo, juego, perfil.name)
    # El inventario y el ganador siguen usando la lista íntegra, incluida la caché.
    viva, previa = capturas_sin_cache_propia(perfil, actual, post, mods_dir=mods_dir, wb315=True)
    libres, activas = posteriores.comparar_mods(previa, viva)
    esp = exigir_destino(mo, juego, publicado=reserva.sha256_salida)
    privado = exigir_privado(mo, perfil.name, reserva)
    activos = parsear_modlist_bytes(actual["modlist.txt"] or b"")
    ganador = bashed_patch_en_overlay(game=juego, mo2=mo, mods_dir=mods_dir, mods_habilitados=activos)
    if ganador is None or not ganador.cobertura_completa or ganador.ruta != esp:
        raise ValueError("El mod administrado no es el ganador efectivo del perfil.")
    anterior = primarios.SeleccionExterna(
        base["loadorder.txt"] or b"", base["plugins.txt"] or b"", primarios.capturar(perfil, juego).contenido
    )
    orden = anterior.orden()
    _, grupos = configuracion_grupos(mo, perfil.name)
    # Una sola selección, con las salidas posteriores incluidas. Si alguna tapara una
    # fuente o sumara un recurso que WB leería, la huella no volvería a coincidir.
    seleccion = seleccionar_recursos_wb315(
        juego / "Data", [(n, mods_dir / n) for n in activos if n != MOD], bsas_ini_paths=externo._inis(perfil)
    )
    recursos = seleccion.ganadores
    entradas, propias = posteriores.separar(recursos, mods_dir, activas, grupos)
    if huella_entradas(entradas, perfil, juego) != reserva.entradas:
        raise externo.DiagnosticoIncompletoError(
            "Cambió un archivo, su prioridad o la configuración de los mods que usó el parche."
        )
    externo.ini_del_perfil(mo, perfil.name, entradas)
    externo.tablas_verificables(orden.orden, entradas)
    comprobar_plugins(orden, entradas, privado, grupos=grupos)
    vigente = posteriores.ordenar(post, actual, anterior.contenido, entradas, propias, grupos)
    # MO2 todavía no puede confirmar un archivo que no figura en sus listas.
    vista = {k: e for k, e in recursos.items() if e.ruta not in vigente.pendientes}
    vista[ESP.lower()] = Entrada(esp, ESP, reserva.sha256_salida)
    _exigir_dependencias(vigente.activos, {k: e.archivo for k, e in vista.items()})
    if dag.capturar_perfil(perfil) != actual:
        raise ValueError("El perfil cambió al acreditar la salida.")
    return VistaPublicada(
        mods_dir,
        tuple(e.ruta for _, e in sorted(vista.items())),
        {
            "perfil": perfil.name,
            "orden": {
                **{n.lower(): i for i, n in enumerate(vigente.activos)},
                **{n.lower(): -1 for n in vigente.inactivos},
            },
            "archivos": {k: str(e.archivo) for k, e in vista.items()},
        },
        posteriores.Posteriores(libres, vigente.plugins, activas, vigente.pendientes),
        seleccion.bsa_a_la_vista,
    )


def comprobar_salida_de_loot(
    perfil: Path, actual: Foto, tx_loot: int | None, huella_base: str, plugins: tuple[str, ...]
) -> Foto:
    from sky_claw.local.tools.etapa6_testigos import almacen_por_defecto

    mo = perfil.parent.parent
    juego = mo.parent / "Skyrim SE"
    a = almacen_por_defecto()
    if not es_almacen_copia(mo, a):
        return actual
    clave = clave_de(perfil, juego)
    if not contiene_mod(actual) and not carpeta_salida(mo).exists() and a.disponible_wb315(clave):
        return actual
    r = a.leer_recibo(clave)
    if (
        r is None
        or r.wb315 is None
        or r.captura is None
        or type(tx_loot) is not int
        or tx_loot != r.wb315.tx_loot
        or huella_base != r.wb315.contexto_loot
    ):
        raise ValueError("La salida de WB315 requiere el mismo sort y un recibo confirmado.")
    salidas = inspeccionar(mo, juego, perfil, r.wb315, r.captura, actual=actual, plugins=plugins).salidas
    if a.leer_recibo(clave) != r:
        raise ValueError("Cambió el recibo de activación.")
    # Restar sólo las filas demostradas. Conservar todas las demás diferencias
    # para la comparación simétrica con la evidencia histórica de LOOT, que ya
    # aparta los mods del contrato y no conoce los grupos de esta copia.
    return posteriores.restar(actual, mods=(MOD,), plugins=salidas.plugins)
