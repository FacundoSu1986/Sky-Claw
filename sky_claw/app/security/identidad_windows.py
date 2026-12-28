"""Quién es la cuenta con la que corre el proceso, preguntado a la API de Windows.

**La propiedad: ninguna de estas consultas abre un proceso.** Antes el SID y el nombre salían de
``powershell``, que en frío tarda más que cualquier límite razonable, y sin SID
:mod:`sky_claw.app.security.file_permissions` destruye el archivo que iba a proteger. Acá no hay
arranque que pueda vencer ni ejecutable que buscar en ``PATH``.

Las dos funciones leen el MISMO dato, el usuario del token primario del proceso, que es el que heredaba
aquel ``powershell`` hijo: el nombre se deriva del SID y no de variables de entorno, que un arnés puede
redirigir. ``LookupAccountSidW`` da la forma ``DOMINIO\\usuario`` que también muestra ``icacls``.

Si Windows no contesta, lanzan ``OSError`` con la función y el código. Qué hacer con eso (fallar
cerrado) lo decide quien pregunta. Ancla: ``tests/test_file_permissions_identidad.py``.
"""

from __future__ import annotations

import ctypes
import sys

_SOLO_WINDOWS = "La identidad de la cuenta solo se puede consultar en Windows"

_TOKEN_QUERY = 0x0008
_CLASE_TOKEN_USER = 1  # TOKEN_INFORMATION_CLASS::TokenUser

if sys.platform == "win32":
    from ctypes import wintypes

    class _TokenUser(ctypes.Structure):
        """``TOKEN_USER``: ``Sid`` apunta adentro del mismo buffer que lo contiene."""

        _fields_ = (("Sid", wintypes.LPVOID), ("Attributes", wintypes.DWORD))

    # Instancias propias de ``WinDLL``: los prototipos no se comparten con otros módulos. Sin ``argtypes``
    # ctypes trunca handles y punteros de 64 bits a ``c_int``.
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.GetCurrentProcess.argtypes = []
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.LocalFree.argtypes = [wintypes.LPVOID]
    _kernel32.LocalFree.restype = wintypes.LPVOID

    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    _advapi32.OpenProcessToken.restype = wintypes.BOOL
    _advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _advapi32.GetTokenInformation.restype = wintypes.BOOL
    _advapi32.ConvertSidToStringSidW.argtypes = [wintypes.LPVOID, ctypes.POINTER(wintypes.LPWSTR)]
    _advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
    _advapi32.LookupAccountSidW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPVOID,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(ctypes.c_int),
    ]
    _advapi32.LookupAccountSidW.restype = wintypes.BOOL

    def _fallo(funcion: str) -> OSError:
        """Error de la última llamada Win32. Se arma antes de liberar nada, que pisaría el código."""
        codigo = ctypes.get_last_error()
        return OSError(codigo, f"{funcion} falló: {ctypes.FormatError(codigo).strip()} (código Win32 {codigo})")

    def _leer_token_user() -> ctypes.Array[ctypes.c_char]:
        """``TOKEN_USER`` del proceso. El SID vive en este buffer: hay que conservarlo mientras se lo usa."""
        token = wintypes.HANDLE()
        if not _advapi32.OpenProcessToken(_kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)):
            raise _fallo("OpenProcessToken")
        try:
            tamano = wintypes.DWORD(0)
            # La primera llamada falla a propósito (buffer nulo) y solo informa el tamaño.
            _advapi32.GetTokenInformation(token, _CLASE_TOKEN_USER, None, 0, ctypes.byref(tamano))
            if tamano.value == 0:
                raise _fallo("GetTokenInformation(TokenUser, tamaño)")
            buffer = ctypes.create_string_buffer(tamano.value)
            if not _advapi32.GetTokenInformation(token, _CLASE_TOKEN_USER, buffer, tamano, ctypes.byref(tamano)):
                raise _fallo("GetTokenInformation(TokenUser)")
            return buffer
        finally:
            _kernel32.CloseHandle(token)

    def sid_de_la_cuenta() -> str:
        """SID (``S-1-5-21-…``) de la cuenta del proceso.

        Raises:
            OSError: Windows no contestó.
        """
        buffer = _leer_token_user()
        texto = wintypes.LPWSTR()
        if not _advapi32.ConvertSidToStringSidW(_TokenUser.from_buffer(buffer).Sid, ctypes.byref(texto)):
            raise _fallo("ConvertSidToStringSidW")
        try:
            return texto.value or ""
        finally:
            _kernel32.LocalFree(texto)

    def nombre_de_la_cuenta() -> str:
        """Nombre calificado (``DOMINIO\\usuario``) de la cuenta del proceso.

        Raises:
            OSError: Windows no pudo traducir el SID (por ejemplo, código 1332).
        """
        buffer = _leer_token_user()
        sid = _TokenUser.from_buffer(buffer).Sid
        largo_usuario, largo_dominio, tipo = wintypes.DWORD(0), wintypes.DWORD(0), ctypes.c_int(0)
        # Igual que arriba: la primera llamada solo informa los tamaños, con el NUL incluido.
        _advapi32.LookupAccountSidW(
            None, sid, None, ctypes.byref(largo_usuario), None, ctypes.byref(largo_dominio), ctypes.byref(tipo)
        )
        if largo_usuario.value == 0:
            raise _fallo("LookupAccountSidW(tamaño)")
        usuario = ctypes.create_unicode_buffer(largo_usuario.value)
        dominio = ctypes.create_unicode_buffer(max(largo_dominio.value, 1))
        if not _advapi32.LookupAccountSidW(
            None, sid, usuario, ctypes.byref(largo_usuario), dominio, ctypes.byref(largo_dominio), ctypes.byref(tipo)
        ):
            raise _fallo("LookupAccountSidW")
        return f"{dominio.value}\\{usuario.value}" if dominio.value else usuario.value

else:

    def sid_de_la_cuenta() -> str:
        raise OSError(_SOLO_WINDOWS)

    def nombre_de_la_cuenta() -> str:
        raise OSError(_SOLO_WINDOWS)
