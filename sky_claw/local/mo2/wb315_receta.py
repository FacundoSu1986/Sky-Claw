"""Receta GPL del auxiliar de WB315, fijada a un commit público de este repositorio.

Sky-Claw no la incluye. La baja cuando la persona lo pide, la guarda entera con su licencia y la ejecuta como un
programa aparte. Este módulo sólo conoce nombres de archivo y huellas.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

from sky_claw.local.mo2.wb315_taller import PasoError, Taller
from sky_claw.local.mo2.wb315_transaction import inventory

#: Para cambiarla, publicar primero el commit que la modifica y fijarlo en el siguiente junto con la tabla.
#: GitHub conserva ese commit en la referencia del PR aunque después se integre con squash.
COMMIT = "56195d07d0b0c51633d853de2f886856c214b810"
_ORIGEN = f"https://raw.githubusercontent.com/FacundoSu1986/Sky-Claw/{COMMIT}/"
COMPILADOR = "auxiliares/wb315/compilar.py"
ARCHIVOS: dict[str, str] = {
    "auxiliares/wb315/.gitattributes": "a79691a93b46e49ce460c26ef22afcc03d6eca1e63bf2edbc20e96159510f6c9",
    "auxiliares/wb315/LICENSE": "e6037104443f9a7829b2aa7c5370d0789a7bda3ca65a0b904cdc0c2e285d9195",
    "auxiliares/wb315/README.md": "de9c3b42792a6acac98593e7d1ec01d3a04d4bfceee5f0ecdb1539226a692fda",
    "auxiliares/wb315/adaptacion/CHANGELOG.md": "80890a5ed2a27c1875bbfee3e8f1cb58cf5c772acea49af124611e689e7deba4",
    "auxiliares/wb315/adaptacion/REBUILD_WB315_AUX.md": "30339edccc8056b8620f6bbf206a3c0ec46f42dda4ca265b069c6bb66c023cb5",
    "auxiliares/wb315/adaptacion/SkyClawWB315LL.spec": "1431b034676b004763d268e754b0be4ee89a35cf2d4eb00ece875e9ae7ade2db",
    "auxiliares/wb315/adaptacion/bootstrap_portable.py": "ef2881806cb5f57e740843f500fdf62ba23884420e691f6e3f450fe663ada8af",
    "auxiliares/wb315/adaptacion/build-flags.json": "4943bb4c9af61029189da89f4161bc113e92d12dd2e1305584237459c12adbe2",
    "auxiliares/wb315/adaptacion/ll315/__init__.py": "bbcaf9f9100e319543cba4697420de67597272897a708eca718ca44ac8657306",
    "auxiliares/wb315/adaptacion/ll315/config.py": "6fa3f5334bc315cae84feebdf2495aac90d972ccf06e69b22d23bae05fb1ee72",
    "auxiliares/wb315/adaptacion/ll315/gui_oracle.py": "398a33cea67ba2e46ef3e40a8356ea854831d3348ad1195062979c299a468e94",
    "auxiliares/wb315/adaptacion/ll315/safety.py": "637c0b668e60c00fef0bfdfb8926179f0069cff7651c95e5a3dc0fcc43ae95e8",
    "auxiliares/wb315/adaptacion/portable315/__init__.py": "0b4f6fa638924b6984a91898a3b9de1dde8fac9f515ba4930687ab3c4c7b3af1",
    "auxiliares/wb315/adaptacion/portable315/bridge_entry.py": "05cc621ac5927bf029c6259247bad08c44bc2ba4ebe32df8434143e31d3def73",
    "auxiliares/wb315/adaptacion/portable315/build.py": "4b8894be9b5e084fc6674fd15bffa5ded756ad7f735dd7bbbd477e4cbadd1bec",
    "auxiliares/wb315/adaptacion/portable315/layout.py": "c8df05cf5ec5ad1821f359ae3d09920445a3c1ba748e03913ebaa43d1e91fa6d",
    "auxiliares/wb315/adaptacion/rebuild_wb315.py": "ed75a57c19f6bd7ce118092acd32203561070967de9ecf85ea502a8adede22e7",
    "auxiliares/wb315/adaptacion/requirements-wb315.lock": "506685567df1b9f4f785ccce0af97abc30a052527d7eb4a9aa97d6f6fa230ed6",
    "auxiliares/wb315/adaptacion/verify_wb315.py": "235b5aa92a30b6b686b0a747a80e2ddcdee0b3dfc0e154ea831cc1c0b5cefbef",
    "auxiliares/wb315/adaptacion/version.txt": "68110cd4ec160739da8b8f9381f6caf608c2525670ef9aa1b7335a1fd5aa640d",
    "auxiliares/wb315/compilar.py": "5cfdca703f408113c77a351f991b255ea1491db6dd1cae1785fe5b433bc93ad0",
    "auxiliares/wb315/procedencia.json": "3ac1680a345520fa7ee9c50e2a752616e7058db360dccf553c51e2952ffa5862",
    "auxiliares/wb315_lectura/.gitattributes": "a79691a93b46e49ce460c26ef22afcc03d6eca1e63bf2edbc20e96159510f6c9",
    "auxiliares/wb315_lectura/README.md": "fb14e534ba2ce853e0c03e4b4eef33910140e96343552c62c68bb3d459a8e87c",
    "auxiliares/wb315_lectura/edicion.py": "8b099e0e84525c1fa2b7323f54979753ae15993128318906b66ad35ae6e33b25",
    "auxiliares/wb315_lectura/motor.py": "ae3d14976c96784f1b188bf8b6141e674f50b9328f81b4f03e82464c363db68f",
    "auxiliares/wb315_lectura/recursos.py": "1a58ee4a2e31baf6142dd8abd31c0ecc844e71255417f942fa71540e0863482c",
    "auxiliares/wb315_lectura/vista.py": "f29447abe1652c57706eb19cff899bba0f3d86709f0d345b840163ef67491284",
}


def comprobar(raiz: Path) -> Path:
    """Exige el inventario exacto. El compilador importa por nombre y un archivo de más también podría ejecutarse."""
    if {k: v for k, v in inventory(raiz).items() if not k.endswith("/")} != ARCHIVOS:
        raise PasoError("Las fuentes del auxiliar están incompletas o fueron modificadas.")
    return raiz / COMPILADOR


def obtener(taller: Taller, descargar: Callable[[str], bytes], avisar: Callable[[str, int, int], None]) -> Path:
    """Devuelve el compilador. Reutiliza unas fuentes íntegras o baja todas a una carpeta nueva."""
    prefijo = f"fuentes-{COMMIT[:12]}"
    if (compilador := taller.vigente(prefijo, comprobar)) is not None:
        return compilador
    with taller.intento(prefijo) as raiz:
        for n, (nombre, huella) in enumerate(ARCHIVOS.items()):
            avisar("Descargando las fuentes del auxiliar", n, len(ARCHIVOS))
            datos = descargar(_ORIGEN + nombre)
            if hashlib.sha256(datos).hexdigest() != huella:
                raise PasoError(f"La descarga de «{nombre}» no coincide con la versión publicada. Volvé a intentar.")
            archivo = raiz / nombre
            archivo.parent.mkdir(parents=True, exist_ok=True)
            with archivo.open("xb") as f:
                f.write(datos)
        return comprobar(raiz)
