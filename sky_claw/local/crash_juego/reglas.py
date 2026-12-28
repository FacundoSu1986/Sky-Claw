"""A quién señala un crash log, y con cuánta confianza.

Dónde falló el juego es un dato. Lo demás que nombra el log es una pista: estaba ahí, y pudo estar de paso. De eso salen las dos
propiedades: *una pista nunca pasa de* ``LOW``, y *si las pistas llevan a más de un mod no se elige ninguno*.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Final

from sky_claw.local.crash_juego.correlacion import Ubicacion, VistaDelPerfil, plugins_de_objeto
from sky_claw.local.crash_juego.diagnostico import (
    CausaDeCrash,
    Confianza,
    DiagnosticoDeCrash,
    Evidencia,
    Fuente,
    Lugar,
    Sospechoso,
)
from sky_claw.local.crash_juego.modelos import CrashLog, MotivoInconcluso, ObjetoDelJuego, OrigenDeObjeto
from sky_claw.local.mo2.plugin_sources import OFFICIAL_MASTERS

__all__ = ["FIRMAS_DE_MEMORIA", "QUE_HACER", "falla", "inconcluso", "juzgar"]

#: ``(versión del juego, offset en SkyrimSE.exe)``: donde se cierra al quedarse sin memoria para una textura. Fuentes en el ADR 0021.
FIRMAS_DE_MEMORIA: Final = frozenset({("1.5.97", 0xD6DDDA)})

_EL_JUEGO: Final = "skyrimse.exe"
_OFICIALES: Final = frozenset(nombre.lower() for nombre in OFFICIAL_MASTERS)
#: El personaje base, el que se mueve por el mundo y el mundo. Están en casi todos los crashes, los haya editado un mod o no.
_SIEMPRE_ESTAN: Final = frozenset({0x00000007, 0x00000014, 0x0000003C})
#: Con más no se ayuda a nadie a decidir.
_TOPE_DE_SOSPECHOSOS: Final = 5

_VOLVE_A_JUGAR: Final = (
    "Volvé a jugar. Si Skyrim se cierra otra vez, pedí el diagnóstico antes de abrirlo de nuevo o de cambiar tus mods."
)
_SI_OTRO_LO_NECESITA: Final = (
    "Si Mod Organizer 2 avisa que otro mod lo necesita, desactivá ese también mientras probás."
)
_CUIDA_LA_PARTIDA: Final = "Mientras probás, no guardes encima de tu partida."

#: Lo que un mod puede traer repetido: apagarlo no alcanza si otro también lo tiene.
_LO_MISMO: Final = MappingProxyType({".dll": "la misma DLL", ".pex": "el mismo script"})

QUE_HACER: Final[Mapping[MotivoInconcluso, tuple[str, ...]]] = MappingProxyType(
    {
        MotivoInconcluso.ILEGIBLE: (
            "Fijate que la carpeta de los crash logs sea una carpeta común y que tu usuario de Windows la pueda abrir.",
        ),
        MotivoInconcluso.VACIO: (_VOLVE_A_JUGAR,),
        MotivoInconcluso.DEMASIADO_GRANDE: (_VOLVE_A_JUGAR,),
        MotivoInconcluso.EN_ESCRITURA: ("Esperá unos segundos y pedí el diagnóstico de nuevo.",),
        MotivoInconcluso.FORMATO_DESCONOCIDO: (
            "Uso los logs de Crash Logger SSE AE VR, Trainwreck y .NET Script Framework. Si tenés uno, actualizalo.",
            _VOLVE_A_JUGAR,
        ),
        MotivoInconcluso.TRUNCADO: (_VOLVE_A_JUGAR,),
        MotivoInconcluso.SIN_CRASH_LOG: (
            "Skyrim no anota por qué se cierra: lo hace un mod. Instalá Crash Logger SSE AE VR y volvé a jugar.",
            "Si ya lo tenés, puede guardar en otra carpeta, o el juego se cerró antes de cargarlo.",
        ),
        MotivoInconcluso.FECHA_DUDOSA: (_VOLVE_A_JUGAR,),
        MotivoInconcluso.SESION_ANTERIOR: (_VOLVE_A_JUGAR,),
        MotivoInconcluso.PERFIL_ILEGIBLE: ("Abrí Mod Organizer 2 y comprobá que el perfil cargue bien.",),
        MotivoInconcluso.PERFIL_DISTINTO: (_VOLVE_A_JUGAR,),
        MotivoInconcluso.VARIOS_SOSPECHOSOS: (
            "Probá desactivando de a uno los mods de la lista y volvé a jugar.",
            _SI_OTRO_LO_NECESITA,
            _CUIDA_LA_PARTIDA,
        ),
        MotivoInconcluso.SIN_SOSPECHOSO: (
            "Fijate si se cierra siempre en el mismo lugar o al hacer lo mismo: eso suele señalar al mod.",
            _VOLVE_A_JUGAR,
        ),
    }
)

#: Un sospechoso y el renglón que lo nombra.
_Pista = tuple[Sospechoso, Evidencia]


def inconcluso(
    motivo: MotivoInconcluso,
    resumen: str,
    evidencia: Iterable[Evidencia] = (),
    sospechosos: Iterable[Sospechoso] = (),
) -> DiagnosticoDeCrash:
    return DiagnosticoDeCrash(
        confianza=Confianza.INCONCLUSIVE,
        motivo=motivo,
        resumen=resumen,
        guia=QUE_HACER[motivo],
        evidencia=tuple(evidencia),
        sospechosos=tuple(sospechosos),
    )


def falla(crash: CrashLog) -> Evidencia:
    """Lo único que el log afirma: dónde se cerró."""
    excepcion = crash.excepcion
    donde = excepcion.ubicacion or f"0x{excepcion.direccion:X}, fuera de todo módulo"
    return Evidencia(
        fuente=Fuente.CRASH_LOG, linea=excepcion.linea, texto=f"{excepcion.nombre or 'Se cerró'} en {donde}"
    )


def juzgar(crash: CrashLog, vista: VistaDelPerfil) -> DiagnosticoDeCrash:
    """Supone que el log es de la última partida y que el juego cargaría ahora lo mismo que lista: eso lo comprueba antes quien llama."""
    modulo = crash.excepcion.modulo
    if (apagada := _de_un_mod_apagado(crash, vista)) is not None:
        return apagada
    if modulo is not None and modulo.lower() != _EL_JUEGO:
        return _fallo_una_dll(crash, modulo, vista)
    if (crash.version_del_juego, crash.excepcion.offset) in FIRMAS_DE_MEMORIA:
        return _sin_memoria(crash)
    if (resultado := _por_lo_que_hacia(crash, vista)) is not None:
        return resultado
    if pistas := _en_uso(crash, vista):
        return _por_una_pista(crash, CausaDeCrash.EN_USO, pistas)
    donde = "dentro de su propio código" if modulo else "en un lugar de la memoria que no es de ningún archivo"
    return inconcluso(
        MotivoInconcluso.SIN_SOSPECHOSO, f"Skyrim se cerró {donde}, y el log no señala a ningún mod.", [falla(crash)]
    )


def _de_un_mod_apagado(crash: CrashLog, vista: VistaDelPerfil) -> DiagnosticoDeCrash | None:
    """El log no siempre lista las DLL de SKSE. Si una trabajaba y ahora solo la tiene un mod apagado, el perfil también cambió."""
    for dll in dict.fromkeys((crash.excepcion.modulo, *(marco.modulo for marco in crash.pila))):
        if dll is not None and (apagados := vista.ubicar_modulo(dll).apagados):
            como = "dentro de" if dll == crash.excepcion.modulo else "mientras trabajaba"
            return inconcluso(
                MotivoInconcluso.PERFIL_DISTINTO,
                f"Skyrim se cerró {como} {dll}, del mod «{apagados[0]}», que ahora está desactivado.",
                [falla(crash)],
            )
    return None


def _sin_memoria(crash: CrashLog) -> DiagnosticoDeCrash:
    evidencia = [falla(crash)]
    if crash.sistema.ram_usada_gb is not None and crash.sistema.ram_total_gb is not None:
        texto = f"Memoria en uso: {crash.sistema.ram_usada_gb:g} de {crash.sistema.ram_total_gb:g} GB"
        evidencia.append(Evidencia(fuente=Fuente.CRASH_LOG, texto=texto))
    return DiagnosticoDeCrash(
        confianza=Confianza.MEDIUM,
        causa=CausaDeCrash.MEMORIA,
        resumen="Skyrim se cerró al cargar una textura, en el lugar donde suele cerrarse cuando le falta memoria.",
        guia=(
            "Dejá que Windows administre el archivo de paginación, en un disco con lugar libre.",
            "Si se repite, usá texturas más livianas, por ejemplo de 2K en vez de 4K.",
        ),
        evidencia=tuple(evidencia),
    )


def _fallo_una_dll(crash: CrashLog, dll: str, vista: VistaDelPerfil) -> DiagnosticoDeCrash:
    ubicacion = vista.ubicar_modulo(dll)
    sospechoso = _sospechoso(dll, ubicacion)
    cargada = _la_cargo_skse(crash, dll)
    # Nadie la tiene, pero puede estar en lo que no se pudo mirar.
    perdida = bool(ubicacion.sin_revisar) and not ubicacion.proveedores
    if (ubicacion.proveedores or cargada) and not perdida:
        es_de_uno_solo = len(ubicacion.proveedores) == 1 and not ubicacion.sin_revisar
        return DiagnosticoDeCrash(
            confianza=Confianza.MEDIUM if es_de_uno_solo else Confianza.LOW,
            causa=CausaDeCrash.FUERA_DE_LOS_MODS if sospechoso.mod is None else CausaDeCrash.DLL_DE_UN_MOD,
            resumen=f"Skyrim se cerró dentro de {_presentar(sospechoso)}.",
            guia=_que_probar(crash, sospechoso),
            sospechosos=(sospechoso,),
            evidencia=(falla(crash),),
        )
    # Si no la cargó SKSE es de Windows o de un driver: quien la llamó dice más que ella.
    if not cargada and (resultado := _por_lo_que_hacia(crash, vista)) is not None:
        return resultado
    en_uso = [linea for _, linea in _en_uso(crash, vista)[:_TOPE_DE_SOSPECHOSOS]]
    if perdida:
        return inconcluso(
            MotivoInconcluso.SIN_SOSPECHOSO,
            f"Skyrim se cerró dentro de {dll}. No la encontré, pero no pude revisar todos tus mods: puede ser de uno de ellos.",
            [falla(crash), *en_uso],
        )
    return DiagnosticoDeCrash(
        confianza=Confianza.LOW,
        causa=CausaDeCrash.FUERA_DE_LOS_MODS,
        resumen=f"Skyrim se cerró dentro de {_presentar(sospechoso)}. Suele ser de Windows o del driver de video.",
        guia=(
            "Actualizá el driver de tu placa de video.",
            "Cerrá los programas que dibujan sobre el juego, como grabadores u overlays, y volvé a jugar.",
        ),
        sospechosos=(sospechoso,),
        evidencia=(falla(crash), *en_uso),
    )


def _por_lo_que_hacia(crash: CrashLog, vista: VistaDelPerfil) -> DiagnosticoDeCrash | None:
    """El script que se cargaba y las DLL que trabajaban pesan lo mismo: si son de mods distintos, no se elige.

    Si cargaba un script y no se sabe de qué mod es, tampoco. Lo que además estaba en uso se cuenta, pero no explica que no se haya
    podido cargar.
    """
    pistas: dict[tuple[str | None, str], _Pista] = {}
    sin_duenio = _anotar_scripts(pistas, crash, vista)[:_TOPE_DE_SOSPECHOSOS]
    causa = CausaDeCrash.SCRIPT if pistas else CausaDeCrash.MOD_EN_LA_PILA
    _anotar_dlls(pistas, crash, vista)
    if pistas:
        diagnostico = _por_una_pista(crash, causa, list(pistas.values()))
        return diagnostico.con(evidencia=(*diagnostico.evidencia, *sin_duenio))
    if crash.scripts is None:
        return None
    en_uso = [linea for _, linea in _en_uso(crash, vista)]
    return inconcluso(
        MotivoInconcluso.SIN_SOSPECHOSO,
        "Skyrim se cerró mientras cargaba un script, y no pude saber de qué mod es.",
        [falla(crash), *sin_duenio, *en_uso[:_TOPE_DE_SOSPECHOSOS]],
    )


def _por_una_pista(crash: CrashLog, causa: CausaDeCrash, pistas: list[_Pista]) -> DiagnosticoDeCrash:
    sospechosos = [sospechoso for sospechoso, _ in pistas[:_TOPE_DE_SOSPECHOSOS]]
    renglones = (renglon for _, renglon in pistas[:_TOPE_DE_SOSPECHOSOS])
    evidencia = (falla(crash), *renglones)
    if len(pistas) > 1:
        return inconcluso(
            MotivoInconcluso.VARIOS_SOSPECHOSOS,
            f"Hay {len(pistas)} sospechosos, y el log no alcanza para elegir uno: "
            f"{_enumerar(sospechoso.mod or sospechoso.nombre for sospechoso in sospechosos)}.",
            evidencia,
            sospechosos,
        )
    [sospechoso] = sospechosos
    mientras = {CausaDeCrash.MOD_EN_LA_PILA: "trabajaba", CausaDeCrash.SCRIPT: "cargaba"}.get(causa, "usaba")
    return DiagnosticoDeCrash(
        confianza=Confianza.LOW,
        causa=causa,
        resumen=f"Skyrim se cerró mientras {mientras} {_presentar(sospechoso)}. Es una pista, no una prueba.",
        guia=_que_probar(crash, sospechoso),
        sospechosos=(sospechoso,),
        evidencia=evidencia,
    )


def _que_probar(crash: CrashLog, sospechoso: Sospechoso) -> tuple[str, ...]:
    if sospechoso.lugar is Lugar.JUEGO:
        return (
            "Si lo agregaste vos a la carpeta de Skyrim (ENB, SKSE o un mod instalado a mano), probá sin eso o con la "
            f"versión para tu Skyrim, que es el {crash.version_del_juego}.",
            "Si vino con el juego, dejalo donde está.",
        )
    if sospechoso.mod is None:
        return (f"Probá jugar sin {sospechoso.nombre}. Guardá una copia antes de sacarlo.", _CUIDA_LA_PARTIDA)
    guia = [f"Desactivá «{sospechoso.mod}» en Mod Organizer 2 y volvé a jugar. Si ya no se cierra, era ese mod."]
    extension = sospechoso.nombre.lower()[-4:]
    if extension in _LO_MISMO:
        if sospechoso.tambien_en:
            otros = _enumerar(sospechoso.tambien_en)
            guia.append(f"Si se sigue cerrando, desactivá también los otros que traen {_LO_MISMO[extension]}: {otros}.")
        if extension == ".dll":
            guia.append(f"Fijate si tiene una versión para tu Skyrim, que es el {crash.version_del_juego}.")
        else:
            guia.append("Si era ese, reinstalalo o actualizalo: el script puede estar dañado.")
    return (*guia, _SI_OTRO_LO_NECESITA, _CUIDA_LA_PARTIDA)


def _la_cargo_skse(crash: CrashLog, modulo: str) -> bool:
    return modulo.lower() in {dll.nombre.lower() for dll in crash.dlls_de_skse or ()}


def _anotar_scripts(
    pistas: dict[tuple[str | None, str], _Pista], crash: CrashLog, vista: VistaDelPerfil
) -> list[Evidencia]:
    """Los scripts de mods que Skyrim estaba cargando, uno por mod. Devuelve los que seguro son scripts y no se encontraron."""
    sin_duenio = []
    for script in crash.scripts or ():
        archivo = f"{script.nombre}.pex"
        if (ubicacion := vista.ubicar_script(script.nombre)) is None:
            continue
        if ubicacion.proveedores:
            texto = f"Estaba cargando scripts, y la memoria nombra a {archivo}"
            evidencia = Evidencia(fuente=Fuente.CRASH_LOG, linea=script.linea, texto=texto)
            _anotar(pistas, _sospechoso(archivo, ubicacion), evidencia)
        elif script.es_seguro:
            texto = (
                f"La memoria nombra a {archivo}, que no está suelto en tus mods: puede venir en un .bsa, y ahí no miro"
            )
            sin_duenio.append(Evidencia(fuente=Fuente.CRASH_LOG, linea=script.linea, texto=texto))
    return sin_duenio


def _anotar_dlls(pistas: dict[tuple[str | None, str], _Pista], crash: CrashLog, vista: VistaDelPerfil) -> None:
    """Las DLL de mods que estaban trabajando, una por mod."""
    for marco in crash.pila:
        if marco.modulo is None:
            continue
        sospechoso = _sospechoso(marco.modulo, vista.ubicar_modulo(marco.modulo))
        # Las demás son de Windows o del juego. No todos los logs dicen cuáles cargó SKSE.
        if sospechoso.lugar in (Lugar.MOD, Lugar.OVERWRITE) or _la_cargo_skse(crash, marco.modulo):
            texto = f"{marco.modulo} está en la pila de llamadas"
            _anotar(pistas, sospechoso, Evidencia(fuente=Fuente.CRASH_LOG, linea=marco.linea, texto=texto))


def _en_uso(crash: CrashLog, vista: VistaDelPerfil) -> list[_Pista]:
    """Lo que el juego estaba usando y no es de Skyrim, uno por mod. A la pila se recurre solo si no hay nada más cerca."""
    cerca = [objeto for objeto in crash.objetos if objeto.origen is not OrigenDeObjeto.PILA]
    pistas: dict[tuple[str | None, str], _Pista] = {}
    _anotar_objetos(pistas, crash, cerca, vista)
    for ruta in crash.rutas:
        ubicacion = vista.ubicar_archivo(ruta)
        if ubicacion is not None and ubicacion.proveedores:
            evidencia = Evidencia(fuente=Fuente.CRASH_LOG, linea=ruta.linea, texto=f"Estaba usando {ruta.ruta}")
            _anotar(pistas, _sospechoso(ruta.ruta, ubicacion), evidencia)
    if not pistas:
        _anotar_objetos(pistas, crash, crash.objetos, vista)
    return list(pistas.values())


def _anotar_objetos(
    pistas: dict[tuple[str | None, str], _Pista],
    crash: CrashLog,
    objetos: Iterable[ObjetoDelJuego],
    vista: VistaDelPerfil,
) -> None:
    for objeto in objetos:
        # El último es el que gana: es la versión del objeto que el juego tenía cargada.
        plugins = plugins_de_objeto(crash, objeto)
        if not plugins or plugins[-1].lower() in _OFICIALES or objeto.form_id in _SIEMPRE_ESTAN:
            continue
        sospechoso = _sospechoso(plugins[-1], vista.ubicar_plugin(plugins[-1]))
        # En la carpeta de Skyrim está lo que trae el juego, como el contenido de Creation Club.
        if sospechoso.lugar is not Lugar.JUEGO:
            nombre = f" «{objeto.nombre}»" if objeto.nombre else ""
            texto = f"Estaba usando {objeto.tipo}{nombre}, de {' → '.join(plugins)}"
            _anotar(pistas, sospechoso, Evidencia(fuente=Fuente.CRASH_LOG, linea=objeto.linea, texto=texto))


def _anotar(pistas: dict[tuple[str | None, str], _Pista], sospechoso: Sospechoso, evidencia: Evidencia) -> None:
    pistas.setdefault((sospechoso.mod, "" if sospechoso.mod else sospechoso.nombre.lower()), (sospechoso, evidencia))


def _sospechoso(nombre: str, ubicacion: Ubicacion) -> Sospechoso:
    if not ubicacion.proveedores:
        return Sospechoso(nombre=nombre, mod=None, lugar=Lugar.DESCONOCIDO)
    primero, *tapados = ubicacion.proveedores
    return Sospechoso(
        nombre=nombre,
        mod=primero.mod,
        lugar=Lugar(primero.capa),
        tambien_en=tuple(proveedor.mod for proveedor in tapados if proveedor.mod is not None),
    )


def _presentar(sospechoso: Sospechoso) -> str:
    match sospechoso.lugar:
        case Lugar.MOD:
            return f"{sospechoso.nombre}, del mod «{sospechoso.mod}»"
        case Lugar.OVERWRITE:
            return f"{sospechoso.nombre}, que está en la carpeta Overwrite de Mod Organizer 2 y no en un mod"
        case Lugar.JUEGO:
            return f"{sospechoso.nombre}, que está en la carpeta de Skyrim y no en un mod"
        case Lugar.DESCONOCIDO:
            return f"{sospechoso.nombre}, que no encontré en tus mods activados ni en la carpeta de Skyrim"


def _enumerar(nombres: Iterable[str]) -> str:
    return ", ".join(f"«{nombre}»" for nombre in nombres)
