"""La preparación de WB315 de punta a punta. La red y los dos ejecutables son dobles; lo demás es el código real.

El compilador de prueba corre en otro proceso. Compilar de verdad e instalar el puente sólo se acredita en Windows.
"""

from __future__ import annotations

import ast
import hashlib
import json
import shutil
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from sky_claw.config import SystemPaths
from sky_claw.local.loot import masterlist_provision as listas
from sky_claw.local.mo2 import wb315_apertura as apertura
from sky_claw.local.mo2 import wb315_asistente as asistente
from sky_claw.local.mo2 import wb315_compilacion as compilacion
from sky_claw.local.mo2 import wb315_inicio as inicio
from sky_claw.local.mo2 import wb315_receta as receta
from sky_claw.local.mo2 import wb315_taller
from sky_claw.local.mo2.wb315_taller import Avance, CanceladoError, PasoError, Taller
from tests.test_wb315_compilacion import _COMPILADOR
from tests.test_wb315_externo import _inventario
from tests.test_wb315_inicio import _JUEGO, _VERSION, _instalar
from tests.test_wb315_inicio import ingreso as ingreso

_COMPILADOR_DEL_TALLER = _COMPILADOR.replace('(aqui / "modo.txt").read_text()', 'pathlib.Path("modo.txt").read_text()')
_LISTAS = {
    listas.prelude_url(_VERSION): b"common: []",
    listas.masterlist_url(_JUEGO, _VERSION): b"plugins: []",
}


@pytest.fixture
def entorno(ingreso, tmp_path, monkeypatch):
    """Una copia válida, un equipo que cumple todo y una red que entrega una receta chica pero completa."""
    _, _, raiz, carpeta, _, _, _ = ingreso
    trabajo = tmp_path / "Trabajo"
    programa = tmp_path / "dist/SkyClawApp.exe"
    producto = tmp_path / "auxiliar"
    fuentes = {receta.COMPILADOR: _COMPILADOR_DEL_TALLER.encode()}
    for p in producto.rglob("*"):
        if p.is_file():
            fuentes["auxiliares/wb315/producto/" + p.relative_to(producto).as_posix()] = p.read_bytes()
    monkeypatch.setattr(receta, "ARCHIVOS", {n: hashlib.sha256(b).hexdigest() for n, b in fuentes.items()})
    monkeypatch.setattr(compilacion, "_PULSO", 0.02)
    monkeypatch.setattr(asistente, "_PULSO", 0.02)
    monkeypatch.setattr(wb315_taller, "_LARGO_MAXIMO", 400)  # las carpetas de pytest son largas
    monkeypatch.setattr(sys, "executable", str(programa))
    equipo = SimpleNamespace(python=Path(sys._base_executable), vc=True)
    monkeypatch.setattr(
        compilacion,
        "python_para_compilar",
        lambda: (equipo.python, compilacion.Requisito("Python", equipo.python is not None, "Falta Python.")),
    )
    monkeypatch.setattr(compilacion, "visual_c", lambda: compilacion.Requisito("Visual C++", equipo.vc, "Falta."))
    red = SimpleNamespace(pedidos=[], antes=lambda _url: None)

    def descargador():
        async def descargar(url):
            red.pedidos.append(url)
            red.antes(url)
            return _LISTAS[url] if url in _LISTAS else fuentes[url.split(receta.COMMIT + "/", 1)[1]]

        return descargar

    monkeypatch.setattr(asistente, "_descargador", descargador)
    correr = Taller.correr
    puente = SimpleNamespace(codigo=0, antes=lambda: None, lanzamientos=[])

    def correr_o_instalar(taller, comando, **opciones):
        if "install-vfs-bridge" not in comando:
            return correr(taller, comando, **opciones)
        puente.lanzamientos.append(comando)
        puente.antes()
        opciones["latido"]()
        if puente.codigo == 0:
            lanzamiento = SimpleNamespace(comando=tuple(comando), entorno=opciones["entorno"])
            _instalar(lanzamiento, raiz / "MO2", Path(comando[0]))
        return puente.codigo

    monkeypatch.setattr(Taller, "correr", correr_o_instalar)
    trabajo.mkdir()
    (trabajo / "modo.txt").write_text("bien")

    def preparar(avance=None, revision=None):
        return asistente.preparar(revision or inicio.revisar(str(raiz)), str(trabajo), avance or Avance())

    return SimpleNamespace(
        raiz=raiz,
        perfil=carpeta.name,
        trabajo=trabajo,
        programa=programa,
        equipo=equipo,
        red=red,
        puente=puente,
        preparar=preparar,
    )


def _carpetas(trabajo: Path, prefijo: str) -> list[Path]:
    return sorted(trabajo.glob(prefijo + "-*"))


# ── Preparar ──────────────────────────────────────────────────────────────────


def test_prepara_la_copia_con_un_solo_pedido(entorno):
    e = entorno
    ajenos = [_inventario(p) for p in (e.raiz / "Skyrim SE", e.raiz / "MO2/profiles", e.raiz / "MO2/mods")]
    resultado = e.preparar()
    assert resultado == asistente.Preparacion(apartado=None, avisos=())
    (fuentes,), (auxiliar,), (programa,) = (_carpetas(e.trabajo, p) for p in ("fuentes", "auxiliar", "programa"))
    p = inicio.preparada(str(e.raiz))
    assert (p.perfil, p.programa) == (e.perfil, programa / "SkyClawApp.exe")
    assert Path(p.auxiliar) == auxiliar / "build/dist/SkyClawWB315LL"
    # Lo que quedó escrito pasa la misma comprobación que hace el Panel antes de abrir.
    solicitud = inicio.Solicitud(str(e.raiz), p.perfil, str(p.programa), p.auxiliar)
    assert inicio.abrir(solicitud, "panel").directorio == e.raiz / "WB315/control"
    assert ajenos == [_inventario(p) for p in (e.raiz / "Skyrim SE", e.raiz / "MO2/profiles", e.raiz / "MO2/mods")]
    assert {x.name for x in fuentes.rglob("*") if x.is_file()} >= {"compilar.py"}
    # Primero las fuentes y recién después las listas de LOOT, siempre de los mismos servidores.
    assert e.red.pedidos[-2:] == list(_LISTAS) and len(e.red.pedidos) == len(receta.ARCHIVOS) + 2
    assert all(u.startswith("https://raw.githubusercontent.com/") for u in e.red.pedidos)


def test_actualizar_o_borrar_el_programa_descargado_no_invalida_la_copia(entorno):
    e = entorno
    e.preparar()
    e.programa.write_bytes(b"una version posterior")
    p = inicio.preparada(str(e.raiz))
    assert inicio.abrir(inicio.Solicitud(str(e.raiz), p.perfil, str(p.programa), p.auxiliar), "panel")


def test_una_segunda_copia_reutiliza_lo_que_ya_esta_y_no_pide_python(entorno, tmp_path):
    e = entorno
    e.preparar()
    antes = {p: _carpetas(e.trabajo, p) for p in ("fuentes", "auxiliar", "programa")}
    # Los dobles sólo reconocen una copia. Alcanza con volver a dejarla como nueva.
    shutil.rmtree(e.raiz / "WB315")
    shutil.rmtree(e.raiz / "MO2/plugins/skyclaw_bridge")
    e.red.pedidos.clear()
    e.equipo.python = None
    e.preparar()
    assert {p: _carpetas(e.trabajo, p) for p in antes} == antes
    assert e.red.pedidos == list(_LISTAS)


def test_un_auxiliar_o_un_programa_alterados_se_reemplazan_sin_tocarlos(entorno):
    e = entorno
    e.preparar()
    (auxiliar,), (programa,) = _carpetas(e.trabajo, "auxiliar"), _carpetas(e.trabajo, "programa")
    (auxiliar / "build/dist/SkyClawWB315LL/_internal/biblioteca").write_bytes(b"otra")
    (programa / "SkyClawApp.exe").write_bytes(b"otro")
    shutil.rmtree(e.raiz / "WB315")
    shutil.rmtree(e.raiz / "MO2/plugins/skyclaw_bridge")
    e.preparar()
    assert len(_carpetas(e.trabajo, "auxiliar")) == len(_carpetas(e.trabajo, "programa")) == 2
    assert (programa / "SkyClawApp.exe").read_bytes() == b"otro"


@pytest.mark.parametrize("falta", ["python", "vc"])
def test_sin_un_requisito_dice_cual_y_no_descarga_ni_toca_la_copia(entorno, falta):
    e = entorno
    setattr(e.equipo, falta, None if falta == "python" else False)
    antes = _inventario(e.raiz)
    with pytest.raises(PasoError, match="Python" if falta == "python" else "Visual C"):
        e.preparar()
    assert _inventario(e.raiz) == antes and not e.red.pedidos


def test_lo_que_se_prepara_es_lo_que_se_reviso(entorno):
    e = entorno
    revision = inicio.revisar(str(e.raiz))
    (e.raiz / "MO2/overwrite/nuevo.txt").write_bytes(b"")
    with pytest.raises(ValueError):
        e.preparar(revision=revision)
    (e.raiz / "MO2/overwrite/nuevo.txt").unlink()
    with pytest.raises(PasoError, match="cambió"):
        e.preparar(revision=inicio.Revision(e.raiz, "Otro perfil", "nueva", 2, 12))
    assert not (e.raiz / "WB315").exists() and not e.red.pedidos


def test_la_carpeta_de_trabajo_no_puede_estar_en_la_copia(entorno):
    e = entorno
    adentro = str(e.raiz / "trabajo")
    revisado = asistente.revisar(str(e.raiz), adentro, [])
    [requisito] = revisado.requisitos
    assert requisito.nombre == "Carpeta de trabajo" and "fuera de la copia" in requisito.detalle
    assert revisado.copia is not None and not revisado.lista
    with pytest.raises(PasoError, match="fuera de la copia"):
        asistente.preparar(inicio.revisar(str(e.raiz)), adentro, Avance())
    assert not Path(adentro).exists()


def test_lo_revisado_incluye_la_carpeta_de_trabajo(entorno, tmp_path):
    """Con otra carpeta es otra autorización, aunque la copia y el equipo se vean iguales."""
    e = entorno
    otra = tmp_path / "Otra"
    otra.mkdir()
    una = asistente.revisar(str(e.raiz), str(e.trabajo), [])
    assert una.lista and una == asistente.revisar(str(e.raiz), str(e.trabajo), [])
    assert una != asistente.revisar(str(e.raiz), str(otra), [])
    e.preparar()
    assert asistente.revisar(str(e.raiz), str(e.trabajo), []) != asistente.revisar(str(e.raiz), str(otra), [])


def _modo(e, modo):
    (e.trabajo / "modo.txt").write_text(modo)


def _romper(e, monkeypatch, paso):
    """Hace fallar un paso y devuelve cómo repararlo."""
    if paso in ("sin red", "listas"):
        url = next(iter(_LISTAS)) if paso == "listas" else receta.COMPILADOR

        def falla(pedido):
            if pedido.endswith(url):
                raise OSError("sin conexión")

        e.red.antes = falla
        return lambda: setattr(e.red, "antes", lambda _url: None)
    if paso in ("compilador", "resultado"):
        _modo(e, "sin_red" if paso == "compilador" else "adulterado")
        return lambda: _modo(e, "bien")
    if paso == "puente":
        e.puente.codigo = 1
        return lambda: setattr(e.puente, "codigo", 0)
    nombre = {"programa": "_fijar_programa"}.get(paso)
    contexto = monkeypatch.context()
    m = contexto.__enter__()

    def se_corta(*_a, **_k):
        raise OSError(28, "No space left on device")

    m.setattr(asistente if nombre else inicio, nombre or "_nuevo", se_corta)
    return lambda: contexto.__exit__(None, None, None)


_PASOS = ("sin red", "compilador", "resultado", "programa", "listas", "privado", "puente")


@pytest.mark.parametrize("paso", _PASOS)
def test_si_falla_un_paso_se_puede_repetir_hasta_terminar(entorno, monkeypatch, paso):
    e = entorno
    reparar = _romper(e, monkeypatch, paso)
    for _ in range(2):
        with pytest.raises(Exception) as falla:
            e.preparar()
        assert asistente.explicar(falla.value)
        assert inicio.preparada(str(e.raiz)) is None
    reparar()
    resultado = e.preparar()
    assert inicio.preparada(str(e.raiz)) is not None
    # Los intentos que llegaron a escribir en la copia quedan al lado, no se borran.
    assert (resultado.apartado is not None) is (paso in ("listas", "privado", "puente"))
    # Los que sólo escribieron en la carpeta de trabajo no dejan restos.
    assert all(len(_carpetas(e.trabajo, p)) == 1 for p in ("fuentes", "auxiliar", "programa"))


@pytest.mark.parametrize("escrito", [0, 40])
def test_un_corte_al_escribir_el_comprobante_no_deja_la_copia_inservible(entorno, monkeypatch, escrito):
    """Disco lleno o un apagón justo al final. Antes quedaba un comprobante roto y la copia no se podía retomar."""
    e = entorno
    real = inicio._nuevo

    def se_corta(ruta, datos):
        if not ruta.name.startswith("sesion.json"):
            return real(ruta, datos)
        ruta.write_bytes(datos[:escrito])
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(inicio, "_nuevo", se_corta)
        with pytest.raises(OSError):
            e.preparar()
    assert inicio.preparada(str(e.raiz)) is None
    assert inicio.revisar(str(e.raiz)).situacion == "incompleta"
    assert e.preparar().apartado is not None
    assert inicio.preparada(str(e.raiz)) is not None
    assert [p.name for p in (e.raiz / "WB315").glob("sesion.json*")] == ["sesion.json"]


@pytest.mark.parametrize("paso", ["fuentes", "compilacion", "listas", "puente"])
def test_cancelar_detiene_el_paso_en_curso_y_se_puede_repetir(entorno, paso):
    e = entorno
    avance = Avance()

    def cancelar(pedido=None):
        if pedido is None or (pedido in _LISTAS) is (paso == "listas"):
            avance.cancelar()

    if paso == "compilacion":
        _modo(e, "build")
        threading.Thread(target=lambda: _al_ver(avance, "Compilando", avance.cancelar), daemon=True).start()
    elif paso == "puente":
        e.puente.antes = cancelar
    else:
        e.red.antes = cancelar
    with pytest.raises(CanceladoError):
        e.preparar(avance)
    assert inicio.preparada(str(e.raiz)) is None
    _modo(e, "bien")
    e.puente.antes = e.red.antes = lambda *_: None
    e.preparar()
    assert inicio.preparada(str(e.raiz)) is not None


def _al_ver(avance, texto, hacer, tope=20.0):
    """Para cancelar desde otro hilo, como la pantalla, recién cuando se llegó a esa etapa."""
    limite = time.monotonic() + tope
    while texto not in avance.texto and time.monotonic() < limite:
        time.sleep(0.01)
    hacer()


def test_el_avance_nombra_cada_etapa_en_orden(entorno):
    etapas = []

    class Testigo(Avance):
        def __call__(self, texto, hecho=0, total=0):
            super().__call__(texto, hecho, total)
            if not etapas or etapas[-1] != texto:
                etapas.append(texto)

    entorno.preparar(Testigo())
    claves = ("Revisando la copia", "equipo", "fuentes", "resultado", "programa", "listas de LOOT", "puente")
    posiciones = [next(i for i, t in enumerate(etapas) if c in t) for c in claves]
    assert posiciones == sorted(posiciones)


def test_los_avisos_de_las_listas_llegan_al_resultado(entorno, monkeypatch):
    original = listas.provision_masterlist

    async def con_aviso(*a, **k):
        informe = await original(*a, **k)
        return listas.MasterlistProvisionReport(acciones=informe.acciones, avisos=("Se usa la copia anterior.",))

    monkeypatch.setattr(listas, "provision_masterlist", con_aviso)
    assert entorno.preparar().avisos == ("Se usa la copia anterior.",)


# ── Lo que recuerda ───────────────────────────────────────────────────────────


def test_recuerda_la_ultima_copia_aunque_la_preparacion_se_corte(entorno):
    e = entorno
    assert asistente.recordado() == ("", "")
    e.puente.codigo = 1
    with pytest.raises(ValueError):
        e.preparar()
    assert asistente.recordado() == (str(e.raiz), str(e.trabajo))


@pytest.mark.parametrize("contenido", [b"", b"[]", b'{"copia": 1, "trabajo": "x"}', b"\xff", b'{"copia": "x"}'])
def test_un_recuerdo_danado_no_impide_usar_el_asistente(contenido):
    carpeta = SystemPaths.runtime_state_dir()
    carpeta.mkdir(parents=True, exist_ok=True)
    (carpeta / "wb315_asistente.json").write_bytes(contenido)
    assert asistente.recordado() == ("", "")


def test_sugiere_una_carpeta_corta_en_la_unidad_de_la_copia(tmp_path):
    assert asistente.sugerir_trabajo("") == ""
    assert Path(asistente.sugerir_trabajo(f' "{tmp_path}" ')) == Path(tmp_path.anchor) / "SkyClaw-WB315"


# ── Lo que muestra antes de empezar ───────────────────────────────────────────


def _requisitos(e):
    revisado = asistente.revisar(f' "{e.raiz}" ', str(e.trabajo), [])
    assert revisado.lista is all(r.cumple for r in revisado.requisitos) and not revisado.problema
    return revisado.copia, {r.nombre: r.cumple for r in revisado.requisitos}


def test_junta_en_una_sola_revision_lo_que_falta_en_la_copia_y_en_el_equipo(entorno):
    """Compilar pide instalar programas. Conviene saberlo antes de corregir la copia, no después."""
    e = entorno
    e.equipo.python, e.equipo.vc = None, False
    (e.raiz / "MO2/overwrite/suelto.txt").write_bytes(b"")
    antes = _inventario(e.raiz), _inventario(e.trabajo)
    revisado = asistente.revisar(str(e.raiz), str(e.trabajo), [])
    assert revisado.copia is None and "overwrite" in revisado.problema and not revisado.lista
    assert [r.cumple for r in revisado.requisitos] == [False, False, True]
    assert (_inventario(e.raiz), _inventario(e.trabajo)) == antes


@pytest.mark.parametrize("copia", ["", "copia", "\\\\servidor\\copia"])
def test_sin_una_carpeta_valida_no_revisa_nada_mas(entorno, monkeypatch, copia):
    monkeypatch.setattr(asistente, "comprobar_equipo", lambda _taller: pytest.fail("no hace falta"))
    revisado = asistente.revisar(copia, str(entorno.trabajo), [])
    assert "ruta completa" in revisado.problema and not revisado.requisitos and not revisado.lista


def test_un_error_imprevisto_de_la_copia_tambien_se_informa(entorno, monkeypatch):
    def romper(_copia):
        raise RuntimeError("detalle interno")

    monkeypatch.setattr(inicio, "revisar", romper)
    revisado = asistente.revisar(str(entorno.raiz), str(entorno.trabajo), [])
    assert "Falló un paso" in revisado.problema and "detalle interno" not in revisado.problema
    assert len(revisado.requisitos) == 3


def test_la_revision_reune_la_copia_y_el_equipo_sin_escribir(entorno):
    e = entorno
    antes = _inventario(e.raiz), _inventario(e.trabajo)
    copia, requisitos = _requisitos(e)
    assert (copia.situacion, copia.perfil, copia.mods, copia.activos) == ("nueva", e.perfil, 2, 12)
    assert list(requisitos) == ["Python", "Visual C++", f"Espacio libre en {e.trabajo.anchor}"]
    e.equipo.python = None
    assert _requisitos(e)[1]["Python"] is False
    assert (_inventario(e.raiz), _inventario(e.trabajo)) == antes and not e.red.pedidos


def test_con_el_auxiliar_compilado_ya_no_pide_python(entorno):
    e = entorno
    e.puente.codigo = 1
    with pytest.raises(PasoError, match="puente"):
        e.preparar()
    e.equipo.python = None
    copia, requisitos = _requisitos(e)
    assert copia.situacion == "incompleta" and requisitos == {"Auxiliar de WB315": True, "Visual C++": True}


def test_a_una_copia_preparada_solo_le_falta_abrirse(entorno):
    e = entorno
    e.preparar()
    e.equipo.python, e.equipo.vc = None, False
    copia, requisitos = _requisitos(e)
    assert copia.situacion == "preparada" and copia.perfil == e.perfil and not requisitos
    with pytest.raises(PasoError, match="ya está preparada"):
        e.preparar()


def test_no_acepta_como_copia_la_instalacion_que_ya_usa_sky_claw(entorno, tmp_path):
    raiz = entorno.raiz
    asistente.exigir_independiente(raiz, [None, tmp_path / "MO2 de siempre", Path("")])
    for instalada in (raiz / "MO2", raiz / "LOOT/LOOT.exe", raiz, raiz.parent):
        revisado = asistente.revisar(str(raiz), str(entorno.trabajo), [None, instalada])
        assert "que ya usás" in revisado.problema and revisado.copia is None


# ── Límites ───────────────────────────────────────────────────────────────────


def test_el_programa_se_publica_como_un_solo_archivo():
    """Guardar una copia alcanza porque no necesita otra carpeta al lado."""
    receta_exe = (Path(__file__).resolve().parents[1] / "sky_claw.spec").read_text(encoding="utf8")
    llamadas = {n.func.id for n in ast.walk(ast.parse(receta_exe)) if isinstance(n, ast.Call) and hasattr(n.func, "id")}
    assert "EXE" in llamadas and "COLLECT" not in llamadas
    assert f'name="{Path(asistente.PROGRAMA).stem}"' in receta_exe


def test_preparar_y_abrir_no_construyen_ni_activan_un_parche():
    """Cada una conserva su propia aprobación en el Panel de la copia."""
    for modulo in (asistente, apertura, inicio, receta, compilacion):
        arbol = ast.parse(Path(modulo.__file__).read_text(encoding="utf8"))
        importados = {
            nombre
            for nodo in ast.walk(arbol)
            if isinstance(nodo, ast.Import | ast.ImportFrom)
            for nombre in [getattr(nodo, "module", "") or "", *(a.name for a in nodo.names)]
        }
        assert not {n for n in importados if "activacion" in n or "calculo" in n or "wrye_bash_service" in n}


@pytest.mark.parametrize(
    ("exc", "texto"),
    [
        (PasoError("Hacé esto."), "Hacé esto."),
        (listas.LootMasterlistError("Sin lista."), "Sin lista."),
        (OSError(28, "No space left on device"), "No hay espacio suficiente"),
        (PermissionError(13, "denegado", "D:\\WB\\x"), "D:\\WB\\x"),
        (FileNotFoundError(2, "detalle interno", "D:\\WB\\x.ini"), "No se encontró «D:\\WB\\x.ini»"),
        (RuntimeError("detalle interno"), "Falló un paso"),
        (UnicodeDecodeError("utf-8", b"x", 0, 1, "detalle interno"), "Falló un paso"),
        (json.JSONDecodeError("detalle interno", "", 0), "Falló un paso"),
        (ValueError(""), "Falló un paso"),
    ],
)
def test_todo_error_se_puede_leer(exc, texto):
    explicado = asistente.explicar(exc)
    assert texto in explicado and "detalle interno" not in explicado
