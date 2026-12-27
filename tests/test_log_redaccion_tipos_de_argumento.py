"""El filtro del registro tacha el TEXTO FINAL, no el tipo de lo que le pasan.

La propiedad: *después de ``SecurityRedactionFilter.filter()`` no queda ningún objeto por convertir a texto*. Mientras
quede uno, quien lo convierta más tarde (el formateador de consola o el de JSON) escribe lo que el filtro nunca miró.
Así salía el token del bot en ``sky_claw.log`` y ``crash.log``: el polling registra ``"...: %s", exc`` y la excepción de
aiohttp lleva la URL adentro (QA de los PRs #1238 a #1299, 2026-12-26).

El ancla cruza TODOS los tipos con TODAS las vías por las que un valor llega al registro, y la lista de tipos sale de lo
que el formateador JSON sabe convertir: si una versión nueva convierte un tipo más, el censo se rompe hasta que se le
escriba su receta.
"""

from __future__ import annotations

import base64
import collections
import contextlib
import copy
import dataclasses
import datetime
import decimal
import enum
import json
import logging
import pathlib
import threading
import types
import uuid
from collections.abc import Callable, Hashable, Iterator, Mapping
from typing import Any, NamedTuple

import aiohttp
import pytest
from multidict import CIMultiDict, CIMultiDictProxy
from pythonjsonlogger import defaults as conversiones_del_formateador
from yarl import URL

from sky_claw import logging_config
from sky_claw.app.comms.telegram_polling import TelegramPolling
from sky_claw.logging_config import SecurityRedactionFilter, _json_formatter, setup_logging, shutdown_logging

#: Partida para que el escáner de secretos de CI no marque este archivo. Es inventada.
_CLAVE = "AAH-" + "x" * 31
_URL_DEL_BOT = "https://api.telegram.org/bot123456789" + ":" + _CLAVE + "/getUpdates"
_CHAT_ID = 987654321


# --------------------------------------------------------------------------------------------------------------------
# Portadores: un valor de cada tipo, con la URL del bot adentro
# --------------------------------------------------------------------------------------------------------------------


@dataclasses.dataclass
class _Pedido:
    url: str


@dataclasses.dataclass
class _PedidoQueOculta:
    """``repr`` calla el campo, pero el formateador JSON vuelca TODOS los campos."""

    url: str = dataclasses.field(repr=False)


@dataclasses.dataclass
class _PedidoQueNoSeCopia:
    """El formateador JSON copia el dataclass para volcarlo, y un candado no se puede copiar: ahí lanza ``TypeError``."""

    url: str
    candado: Any = dataclasses.field(default_factory=threading.Lock)


class _ConStr:
    def __init__(self, texto: str) -> None:
        self._texto = texto

    def __str__(self) -> str:
        return self._texto


class _ConRepr:
    def __init__(self, texto: str) -> None:
        self._texto = texto

    def __repr__(self) -> str:
        return f"<conexión {self._texto}>"


def _error_de_aiohttp(tipo: type[aiohttp.ClientResponseError], texto: str) -> aiohttp.ClientResponseError:
    url = URL(texto)
    pedido = aiohttp.RequestInfo(url, "GET", CIMultiDictProxy(CIMultiDict()), url)
    return tipo(pedido, (), status=200, message="unexpected mimetype: text/html")


def _traceback_de(texto: str) -> types.TracebackType:
    try:
        exec(compile("raise ValueError", texto, "exec"))  # el nombre de archivo sale en el traceback
    except ValueError as exc:
        assert exc.__traceback__ is not None
        return exc.__traceback__
    raise AssertionError("inalcanzable")


_PORTADORES: dict[str, Callable[[str], Any]] = {
    "str": lambda t: t,
    "bytes": lambda t: t.encode(),
    "bytearray": lambda t: bytearray(t.encode()),
    "excepcion": lambda t: ValueError(t),
    "excepcion_encadenada_en_args": lambda t: RuntimeError("falló", ValueError(t)),
    "grupo_de_excepciones": lambda t: ExceptionGroup("varias", [ValueError(t)]),
    "aiohttp.ContentTypeError": lambda t: _error_de_aiohttp(aiohttp.ContentTypeError, t),
    "aiohttp.ClientResponseError": lambda t: _error_de_aiohttp(aiohttp.ClientResponseError, t),
    "yarl.URL": lambda t: URL(t),
    "traceback": _traceback_de,
    "objeto_con_str": _ConStr,
    "objeto_con_repr": _ConRepr,
    "ruta": lambda t: pathlib.PurePosixPath(t),
    "enum": lambda t: enum.Enum("Destino", {"BOT": t}).BOT,  # type: ignore[attr-defined]
    "clase_enum": lambda t: enum.Enum("Destino", {"BOT": t}),
    "clase": lambda t: type(t, (), {}),
    "dataclass": _Pedido,
    "dataclass_con_repr_false": _PedidoQueOculta,
    "dataclass_que_no_se_copia": _PedidoQueNoSeCopia,
    "lista": lambda t: [URL(t)],
    "tupla": lambda t: (ValueError(t),),
    "conjunto": lambda t: {URL(t)},
    "conjunto_congelado": lambda t: frozenset({t}),
    "cola": lambda t: collections.deque([URL(t)]),
    "dict_en_el_valor": lambda t: {"url": URL(t)},
    "dict_en_la_clave": lambda t: {URL(t): 1},
    "mapeo_que_no_es_dict": lambda t: CIMultiDictProxy(CIMultiDict({"url": t})),
    "anidado": lambda t: {"a": [({"b": ValueError(t)}, URL(t))]},
}

#: Cada tipo al que el formateador JSON le da una conversión propia, con el portador que la recorre. ``None``: el tipo no
#: puede llevar un secreto de texto; igual pasa por ``test_lo_inocuo_sale_igual_que_sin_filtro``.
_CENSO_DE_CONVERSIONES: dict[str, str | None] = {
    "use_bytes_default": "bytes",
    "use_dataclass_default": "dataclass",
    "use_date_default": None,
    "use_datetime_any": None,
    "use_datetime_default": None,
    "use_enum_default": "enum",
    "use_exception_default": "excepcion",
    "use_time_default": None,
    "use_traceback_default": "traceback",
    "use_type_default": "clase",
    "use_uuid_default": None,
}


# --------------------------------------------------------------------------------------------------------------------
# Vías: los caminos por los que un valor llega al registro
# --------------------------------------------------------------------------------------------------------------------


def _record(msg: Any, args: tuple[Any, ...] = (), **extra: Any) -> logging.LogRecord:
    return logging.getLogger("prueba").makeRecord(
        "prueba", logging.ERROR, __file__, 1, msg, args, None, extra=extra or None
    )


_VIAS: dict[str, Callable[[Any], logging.LogRecord]] = {
    "arg_%s": lambda v: _record("dato %s", (v,)),
    "arg_%r": lambda v: _record("dato %r", (v,)),
    "arg_por_nombre": lambda v: _record("dato %(v)r", ({"v": v},)),
    "arg_anidado": lambda v: _record("dato %s", ([{"a": v}],)),
    "msg": lambda v: _record(v),
    "extra": lambda v: _record("dato", dato=v),
    "extra_anidado": lambda v: _record("dato", dato={"a": [v]}),
    "extra_en_la_clave": lambda v: _record("dato", dato={v: 1} if isinstance(v, Hashable) else {repr(v): 1}),
}


def _filtrar(record: logging.LogRecord, *, chat_id: str = "") -> logging.LogRecord:
    assert SecurityRedactionFilter(telegram_chat_id=chat_id).filter(record) is True
    return record


def _escrito(record: logging.LogRecord) -> str:
    """Lo que terminaría en los archivos (JSON) y en la consola, con los formateadores de producción."""
    record.correlation_id = record.trace_id = record.process_role = record.task_name = ""
    en_json = _json_formatter().format(copy.copy(record))
    json.loads(en_json)
    return en_json + "\n" + logging.Formatter("%(name)s: %(message)s").format(copy.copy(record))


def _lleva_el_secreto(escrito: str) -> bool:
    en_base64 = base64.urlsafe_b64encode(_URL_DEL_BOT.encode()).decode()
    return _CLAVE in escrito or en_base64 in escrito


# --------------------------------------------------------------------------------------------------------------------
# Ancla: tipos x vías
# --------------------------------------------------------------------------------------------------------------------


def test_el_censo_cubre_todo_lo_que_el_formateador_sabe_convertir() -> None:
    conversiones = {nombre for nombre in vars(conversiones_del_formateador) if nombre.startswith("use_")}

    assert conversiones == set(_CENSO_DE_CONVERSIONES)
    assert {p for p in _CENSO_DE_CONVERSIONES.values() if p is not None} <= set(_PORTADORES)


@pytest.mark.parametrize("portador", _PORTADORES)
def test_control_sin_filtro_cada_portador_filtra_el_secreto(portador: str) -> None:
    """Sin este control, un portador mal armado daría verde sin probar nada."""
    escritos = []
    for via in _VIAS.values():
        with contextlib.suppress(TypeError):  # json no acepta cualquier clave
            escritos.append(_escrito(via(_PORTADORES[portador](_URL_DEL_BOT))))

    assert any(_lleva_el_secreto(escrito) for escrito in escritos)


@pytest.mark.parametrize("via", _VIAS)
@pytest.mark.parametrize("portador", _PORTADORES)
def test_ningun_tipo_lleva_el_secreto_al_registro(portador: str, via: str) -> None:
    record = _filtrar(_VIAS[via](_PORTADORES[portador](_URL_DEL_BOT)))

    assert not _lleva_el_secreto(_escrito(record))


def _es_nativo(valor: object) -> bool:
    if isinstance(valor, dict):
        return all(isinstance(k, str | int | float | None) and _es_nativo(v) for k, v in valor.items())
    if isinstance(valor, list | tuple):
        return all(_es_nativo(v) for v in valor)
    return isinstance(valor, str | int | float | None)


@pytest.mark.parametrize("via", _VIAS)
@pytest.mark.parametrize("portador", _PORTADORES)
def test_despues_del_filtro_no_queda_nada_por_convertir_a_texto(portador: str, via: str) -> None:
    """La propiedad que hace innecesario enumerar tipos en el filtro: vale también para los que nadie listó."""
    record = _filtrar(_VIAS[via](_PORTADORES[portador](_URL_DEL_BOT)))

    assert not record.args
    assert isinstance(record.msg, str | dict)
    assert _es_nativo(record.msg)
    assert _es_nativo(getattr(record, "dato", None))


# --------------------------------------------------------------------------------------------------------------------
# Secretos sin forma: ningún patrón los reconoce, solo los delata el NOMBRE de su campo
# --------------------------------------------------------------------------------------------------------------------

_SIN_FORMA = "a1b2c3d4e5f6g7h8"


@dataclasses.dataclass
class _Credencial:
    client_secret: str
    paso: int = 3


@dataclasses.dataclass
class _CredencialQueNoSeCopia:
    client_secret: str
    paso: int = 3
    candado: Any = dataclasses.field(default_factory=threading.Lock)


@dataclasses.dataclass
class _CredencialCiclica:
    client_secret: str
    paso: int = 3
    izquierda: Any = None
    derecha: Any = None


class _TuplaConNombres(NamedTuple):
    client_secret: str
    paso: int = 3


def _ciclica(valor: str) -> _CredencialCiclica:
    credencial = _CredencialCiclica(valor)
    credencial.izquierda = credencial.derecha = credencial
    return credencial


#: Cada forma en que un valor viaja pegado al nombre de su campo. La clave de un mapeo puede no ser texto.
_CAMPOS_CON_NOMBRE: dict[str, Callable[[str], Any]] = {
    "clave_str": lambda t: {"client_secret": t},
    "clave_bytes": lambda t: {b"client_secret": t},
    "clave_ruta": lambda t: {pathlib.PurePosixPath("client_secret"): t},
    "clave_enum_por_nombre": lambda t: {enum.Enum("Campo", {"client_secret": 1}).client_secret: t},  # type: ignore[attr-defined]
    "clave_enum_por_valor": lambda t: {enum.Enum("Campo", {"CLAVE": "client_secret"}).CLAVE: t},  # type: ignore[attr-defined]
    "clave_objeto_con_str": lambda t: {_ConStr("client_secret"): t},
    "clave_tupla": lambda t: {("nexus", "client_secret"): t},
    "dataclass": _Credencial,
    "dataclass_con_bytes": lambda t: _Credencial(t.encode()),  # type: ignore[arg-type]
    "dataclass_que_no_se_copia": _CredencialQueNoSeCopia,
    "dataclass_ciclico": _ciclica,
    "dataclass_dentro_de_otro_que_no_se_copia": lambda t: _PedidoQueNoSeCopia(url=_Credencial(t)),  # type: ignore[arg-type]
    "dataclass_en_una_cola": lambda t: collections.deque([_CredencialQueNoSeCopia(t)]),
    "tupla_con_nombres": _TuplaConNombres,
    "espacio_de_nombres": lambda t: types.SimpleNamespace(client_secret=t),
    "objeto_con_repr": lambda t: _ConRepr(f"client_secret={t!r}"),
    "excepcion_con_el_repr": lambda t: ValueError(f"no sirve {_Credencial(t)!r}"),
}


@pytest.mark.parametrize("portador", _CAMPOS_CON_NOMBRE)
def test_control_sin_filtro_cada_campo_con_nombre_filtra_el_valor(portador: str) -> None:
    record = _VIAS["arg_%s"](_CAMPOS_CON_NOMBRE[portador](_SIN_FORMA))

    assert _SIN_FORMA in record.getMessage()


#: Un mapeo no puede ser clave de otro: ``extra_en_la_clave`` lo pasaría a texto antes de registrarlo, y no es del filtro.
_CAMPOS_POR_VIA = [
    (portador, via)
    for portador, armar in _CAMPOS_CON_NOMBRE.items()
    for via in _VIAS
    if via != "extra_en_la_clave" or not isinstance(armar(_SIN_FORMA), Mapping)
]


@pytest.mark.parametrize(("portador", "via"), _CAMPOS_POR_VIA)
@pytest.mark.parametrize(
    "valor",
    [_SIN_FORMA, f"con espacios, 'comillas' y {_SIN_FORMA}", f"""con 'unas' y "otras" {_SIN_FORMA}"""],
    ids=["simple", "con_comillas", "con_comillas_escapadas"],
)
def test_un_secreto_sin_forma_se_tacha_por_el_nombre_de_su_campo(valor: str, portador: str, via: str) -> None:
    record = _filtrar(_VIAS[via](_CAMPOS_CON_NOMBRE[portador](valor)))
    escrito = _escrito(record)

    assert _SIN_FORMA not in escrito
    assert "[REDACTED" in escrito
    assert _es_nativo(record.msg)
    assert _es_nativo(getattr(record, "dato", None))


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        (f"{{'client_secret': '{_SIN_FORMA}', 'paso': 3}}", "{'client_secret': '[REDACTED]', 'paso': 3}"),
        (f'{{"client_secret":"{_SIN_FORMA}","paso":3}}', '{"client_secret":"[REDACTED]","paso":3}'),
        (f'{{\\"client_secret\\": \\"{_SIN_FORMA}\\", 3}}', '{\\"client_secret\\": \\"[REDACTED]\\", 3}'),
        (f"cortado: Cfg(client_secret='{_SIN_FORMA}", "cortado: Cfg(client_secret='[REDACTED]'"),
        (f"cortado: client_secret='{_SIN_FORMA}\nsigue", "cortado: client_secret='[REDACTED]'\nsigue"),
    ],
    ids=["repr", "json", "json_dentro_de_json", "cortado", "cortado_en_un_renglon"],
)
def test_el_nombre_del_campo_tambien_cuenta_en_un_texto_ya_armado(texto: str, esperado: str) -> None:
    assert _filtrar(_record("%s", (texto,))).getMessage() == esperado


@pytest.mark.parametrize("prefijo", ["", "nexus_", "telegram-", "X-", "cfg."])
@pytest.mark.parametrize(
    "nombre",
    [
        "client_secret",
        "bot_token",
        "access_token",
        "refresh-token",
        "aws_secret_access_key",
        "api_key",
        "apikey",
        "password",
    ],
)
@pytest.mark.parametrize("via", ["arg_%s", "arg_anidado", "msg", "extra", "extra_anidado"])
def test_el_nombre_de_una_credencial_cuenta_aunque_lleve_prefijo(via: str, nombre: str, prefijo: str) -> None:
    escrito = _escrito(_filtrar(_VIAS[via]({prefijo + nombre: "a1b2"})))  # corto: no llega a los patrones de texto

    assert "a1b2" not in escrito
    assert "[REDACTED]" in escrito


def test_una_credencial_con_prefijo_como_campo_directo_del_extra() -> None:
    campos = json.loads(
        _escrito(_filtrar(_record("dato", nexus_api_key=_SIN_FORMA, db_password="a1b2"))).splitlines()[0]
    )

    assert (campos["nexus_api_key"], campos["db_password"]) == ("[REDACTED]", "[REDACTED]")


@pytest.mark.parametrize(
    "nombre",
    [
        "bot_token_count",
        "max_access_tokens",
        "token_count",
        "api_key_configurada",
        "password_largo",
        "robot_token",
        "token",
        "secretos_pendientes",
    ],
)
def test_un_nombre_que_solo_se_parece_conserva_su_valor(nombre: str) -> None:
    campos = json.loads(_escrito(_filtrar(_record("dato", dato={nombre: "medición"}))).splitlines()[0])

    assert campos["dato"] == {nombre: "medición"}


@pytest.mark.parametrize("final", ["", "\\", "\\\\", "'", '"', "'\"", "'\"\\", "\\'\""], ids=repr)
@pytest.mark.parametrize("vueltas", [0, 1, 2])
def test_lo_que_cierra_un_valor_no_deja_a_la_vista_el_siguiente(final: str, vueltas: int) -> None:
    """Un valor puede terminar en barra o en comilla, y cada ``repr`` de un texto que lo contiene agrega escapes."""
    texto = f"{_Credencial(_SIN_FORMA + final)!r} y {_Credencial(_SIN_FORMA)!r}, paso 'siguiente'"
    for _ in range(vueltas):
        texto = repr(texto)

    mensaje = _filtrar(_record("%s", (texto,))).getMessage()

    assert _SIN_FORMA not in mensaje
    assert mensaje.count("[REDACTED]") == 2
    assert "siguiente" in mensaje


@pytest.mark.parametrize("clase", [_Credencial, _CredencialQueNoSeCopia, _CredencialCiclica])
def test_tachar_un_campo_de_un_dataclass_conserva_los_demas(clase: Callable[[str], Any]) -> None:
    campos = json.loads(_escrito(_filtrar(_record("dato", dato=clase(_SIN_FORMA)))).splitlines()[0])

    assert campos["dato"]["client_secret"] == "[REDACTED]"
    assert campos["dato"]["paso"] == 3


@pytest.mark.parametrize(
    "texto",
    [
        "bot_token: falta configurarlo",
        "client_secret sin definir",
        "{'token_count': 1500, 'max_tokens': '4096'}",
        "refresh_token=None",
    ],
)
def test_nombrar_un_campo_sin_su_valor_no_tacha_nada(texto: str) -> None:
    assert _filtrar(_record("%s", (texto,))).getMessage() == texto


# --------------------------------------------------------------------------------------------------------------------
# Chat id: configurado como texto, registrado como número
# --------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "record",
    [
        _record("chat %s", (_CHAT_ID,)),
        _record("chat %d", (_CHAT_ID,)),
        _record("chat %r", ([_CHAT_ID],)),
        _record(_CHAT_ID),
        _record("chat", dato=_CHAT_ID),
        _record("chat", dato={"chats": [_CHAT_ID]}),
        _record("chat", dato={_CHAT_ID: "operador"}),
        _record("chat", dato=float(_CHAT_ID)),
    ],
    ids=["%s", "%d", "%r-lista", "msg", "extra", "extra-anidado", "extra-clave", "extra-float"],
)
def test_tacha_el_chat_id_aunque_llegue_como_numero(record: logging.LogRecord) -> None:
    escrito = _escrito(_filtrar(copy.copy(record), chat_id=str(_CHAT_ID)))

    assert str(_CHAT_ID) not in escrito
    assert "[REDACTED]" in escrito


# --------------------------------------------------------------------------------------------------------------------
# Lo que no se puede romper
# --------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("msg", "args", "esperado"),
    [
        ("%d de %d (%.1f%%)", (3, 7, 42.857), "3 de 7 (42.9%)"),
        ("0x%04x %5s|", (255, "a"), "0x00ff     a|"),
        ("%(hechos)d de %(total)d", ({"hechos": 3, "total": 7},), "3 de 7"),
        ("%d", (decimal.Decimal("12"),), "12"),
        ("100% listo", (), "100% listo"),
        ("%s", ("100% %s listo",), "100% %s listo"),
        ("falló: %s", (ValueError("sin permiso"),), "falló: sin permiso"),
        ("falló: %r", (ValueError("sin permiso"),), "falló: ValueError('sin permiso')"),
        (ValueError("suelta"), (), "suelta"),
        (["una", "lista"], (), "['una', 'lista']"),
        # La plantilla no se tacha antes de rellenarla: se comía ``%(quedan_libres)d`` y el dato se perdía.
        ("token %(quedan_libres)d", ({"quedan_libres": 15},), "token 15"),
    ],
)
def test_el_mensaje_inocuo_sale_intacto(msg: Any, args: tuple[Any, ...], esperado: str) -> None:
    assert _filtrar(_record(msg, args), chat_id=str(_CHAT_ID)).getMessage() == esperado


class _Etapa(enum.Enum):
    LOOT = "loot"


class _Prioridad(enum.IntEnum):
    ALTA = 1


@pytest.mark.parametrize(
    "valor",
    [
        200,
        1.5,
        True,
        None,
        "texto",
        b"\x00\xff",
        datetime.datetime(2026, 12, 26, tzinfo=datetime.UTC),
        datetime.date(2026, 12, 26),
        datetime.time(1, 2),
        uuid.UUID(int=1),
        decimal.Decimal("1.50"),
        pathlib.PurePosixPath("/mods/SkyUI"),
        _Etapa.LOOT,
        _Etapa,
        _Prioridad.ALTA,
        _Pedido("https://example.com/"),
        ValueError("sin permiso"),
        ValueError,
        URL("https://example.com/a"),
        {"n": 1, "t": (1, 2.5, None)},
        [1, "a", {"b": False}],
        {"uno"},
        {1: "a", None: "b"},
    ],
    ids=repr,
)
def test_lo_inocuo_sale_igual_que_sin_filtro(valor: object) -> None:
    """El JSON de un ``extra`` sin secretos no cambia: ni el tipo de los números ni el formato de las fechas."""
    sin_filtro = _escrito(_record("dato", dato=valor, anidado={"a": [valor]}))
    con_filtro = _escrito(_filtrar(_record("dato", dato=valor, anidado={"a": [valor]}), chat_id=str(_CHAT_ID)))

    def _campos(escrito: str) -> Mapping[str, object]:
        campos = json.loads(escrito.splitlines()[0])
        return {k: campos[k] for k in ("message", "dato", "anidado")}

    assert _campos(con_filtro) == _campos(sin_filtro)


def test_un_msg_dict_sigue_saliendo_como_campos_del_json() -> None:
    campos = json.loads(_escrito(_filtrar(_record({"paso": 3, "url": URL(_URL_DEL_BOT)}))).splitlines()[0])

    assert campos["paso"] == 3
    assert campos["url"] == "https://api.telegram.org/bot[REDACTED]/getUpdates"


def test_un_secreto_sin_forma_se_tacha_por_su_clave_dentro_de_un_argumento() -> None:
    """Armar el texto final no puede perder el tachado por nombre de clave: el texto ya no sabe qué era clave."""
    mensaje = _filtrar(_record("cfg %s", ([{"client_secret": "a1b2c3d4e5f6g7h8"}],))).getMessage()

    assert mensaje == "cfg [{'client_secret': '[REDACTED]'}]"


def test_el_usuario_de_windows_se_tacha_en_la_ruta_de_un_oserror(monkeypatch: pytest.MonkeyPatch) -> None:
    """``str(OSError)`` lleva la ruta con ``repr``: las barras salen dobles."""
    monkeypatch.setattr(logging_config, "_CURRENT_USER", "operadora")
    error = PermissionError(13, "Permission denied", r"C:\Users\operadora\AppData\x.log")

    mensaje = _filtrar(_record("no se pudo abrir: %s", (error,))).getMessage()

    assert "operadora" not in mensaje
    assert "AppData" in mensaje


# --------------------------------------------------------------------------------------------------------------------
# Lo que no se puede formatear
# --------------------------------------------------------------------------------------------------------------------


def test_un_formato_mal_armado_queda_tachado_y_sigue_siendo_un_error_de_formato() -> None:
    """El listener lo cuenta en ``suppressed_records``; el filtro no lo disfraza ni le deja el objeto crudo."""
    record = _filtrar(_record("%s %s", (URL(_URL_DEL_BOT),)))

    assert _CLAVE not in repr((record.msg, record.args))
    with pytest.raises(TypeError):
        record.getMessage()


class _SinTexto:
    def __str__(self) -> str:
        raise RuntimeError("no me puedo mostrar")

    __repr__ = __str__


class _SinTextoError(Exception):
    def __str__(self) -> str:
        raise RuntimeError("no me puedo mostrar")


class _RevelaAlSegundoIntento:
    def __init__(self) -> None:
        self._intentos = 0

    def __str__(self) -> str:
        self._intentos += 1
        if self._intentos == 1:
            raise RuntimeError("todavía no")
        return _URL_DEL_BOT


@pytest.mark.parametrize("via", ["arg_%s", "msg", "extra", "extra_anidado", "extra_en_la_clave"])
@pytest.mark.parametrize("clase", [_SinTexto, _SinTextoError, _RevelaAlSegundoIntento])
def test_un_objeto_que_no_se_deja_mostrar_no_pierde_el_registro_ni_filtra(clase: type, via: str) -> None:
    escrito = _escrito(_filtrar(_VIAS[via](clase())))

    assert not _lleva_el_secreto(escrito)


# --------------------------------------------------------------------------------------------------------------------
# El caso real, hasta los archivos
# --------------------------------------------------------------------------------------------------------------------


class _RespuestaDePortalCautivo:
    status = 200

    def __init__(self, url: str) -> None:
        self._url = url

    async def __aenter__(self) -> _RespuestaDePortalCautivo:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None

    async def json(self) -> object:
        raise _error_de_aiohttp(aiohttp.ContentTypeError, self._url)


class _GatewayDetrasDeUnPortal:
    def __init__(self) -> None:
        self.polling: TelegramPolling | None = None

    async def request(self, _metodo: str, url: str, _session: object, **_kw: object) -> _RespuestaDePortalCautivo:
        assert self.polling is not None
        self.polling._running = False  # un solo ciclo
        return _RespuestaDePortalCautivo(url)


@pytest.fixture
def _registro_en(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[pathlib.Path]:
    monkeypatch.setattr(logging_config, "_resolve_telegram_chat_id", lambda: "")
    setup_logging(log_dir=tmp_path, process_role="test", console_stream=None)
    yield tmp_path
    shutdown_logging(timeout_s=0.5)


async def test_el_polling_detras_de_un_portal_cautivo_no_deja_el_token_en_los_archivos(
    _registro_en: pathlib.Path,
) -> None:
    class _Handler:
        async def process_update(self, data: dict[str, Any]) -> None:
            raise AssertionError("no hay updates que procesar")

    gateway = _GatewayDetrasDeUnPortal()
    polling = TelegramPolling(
        "123456789" + ":" + _CLAVE,
        _Handler(),
        gateway,
        session=object(),  # type: ignore[arg-type]
        interval=0,
    )
    gateway.polling = polling

    polling._running = True
    await polling._run_loop()
    assert shutdown_logging() is True

    for archivo in ("sky_claw.log", "crash.log"):
        contenido = (_registro_en / archivo).read_text(encoding="utf-8")
        assert "Error in Telegram polling loop: 200, message='unexpected mimetype" in contenido
        assert _CLAVE not in contenido
        assert "123456789" not in contenido
