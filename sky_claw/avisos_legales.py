"""Avisos legales que ve el usuario (GPLv3 §0 y §5(d)): fuente única para la GUI, la consola y ``--help``.

También resuelve de dónde sale cada documento legal, para que la pantalla y ``--export-licenses`` lean el mismo archivo.
"""

from __future__ import annotations

import logging
import pathlib
import sys

logger = logging.getLogger(__name__)

URL_CODIGO = "https://github.com/FacundoSu1986/Sky-Claw"
COPYRIGHT = "Copyright (C) 2026 FacundoSu1986"

#: Una línea por idea: derechos, permisos y ausencia de garantía.
AVISO_LEGAL: tuple[str, ...] = (
    f"{COPYRIGHT} y colaboradores de Sky-Claw.",
    "Sky-Claw es software libre: podés usarlo, estudiarlo, compartirlo y modificarlo según la GNU GPL versión 3.",
    "Se entrega SIN NINGUNA GARANTÍA, hasta donde lo permite la ley.",
)

#: ``--help`` está en inglés: mismo contenido que ``AVISO_LEGAL``.
AVISO_LEGAL_INGLES = (
    f"{COPYRIGHT} and Sky-Claw contributors. Sky-Claw is free software: you may use, study, share and modify it under "
    "the GNU GPL version 3. It comes with ABSOLUTELY NO WARRANTY, to the extent permitted by law."
)

#: Documentos que la app abre en pantalla, con su título. Los textos de cada componente salen con ``--export-licenses``.
DOCUMENTOS_VISIBLES: dict[str, str] = {
    "LICENSE": "Licencia GPL versión 3",
    "THIRD_PARTY_NOTICES.md": "Componentes de terceros",
}


def raiz_de_documentos() -> pathlib.Path:
    """``sys._MEIPASS`` en el ejecutable; si no, la carpeta que contiene al paquete."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return pathlib.Path(str(meipass)).resolve()
    return pathlib.Path(__file__).resolve().parent.parent


def resolver_documento(raiz_origen: pathlib.Path, rel_str: str) -> pathlib.Path:
    """Resuelve un documento legal: primero bajo ``sky_claw/legal`` (bundle), después en el árbol fuente.

    En el bundle congelado y en un wheel instalado la raíz es ``sys._MEIPASS`` o ``site-packages``,
    donde otro paquete puede dejar su propio ``LICENSE``: la carga legal propia gana siempre. En el
    árbol fuente no existe ``sky_claw/legal`` y cada documento se resuelve por su ruta directa.
    """
    en_bundle = raiz_origen / "sky_claw" / "legal" / pathlib.Path(rel_str)
    if en_bundle.is_file():
        return en_bundle
    return raiz_origen / pathlib.Path(rel_str)


def leer_documento(documento: str) -> str | None:
    """Texto de uno de los ``DOCUMENTOS_VISIBLES``; ``None`` si falta o no se puede leer.

    Fuera del árbol fuente la raíz es compartida: si falta el documento propio, uno suelto ahí es de otro paquete y no
    se muestra. ``--export-licenses`` no lo necesita, porque compara cada documento con el hash del manifiesto.
    """
    if documento not in DOCUMENTOS_VISIBLES:
        raise ValueError(f"documento legal desconocido: {documento!r}")
    raiz = raiz_de_documentos()
    ruta = resolver_documento(raiz, documento)
    # ``sky_claw.spec`` solo está en el árbol fuente: no viaja ni en el ejecutable ni en el wheel.
    if ruta.parent == raiz and not (raiz / "sky_claw.spec").is_file():
        logger.error("Falta el documento legal %s en esta instalación", documento)
        return None
    try:
        return ruta.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        logger.exception("No se pudo leer el documento legal %s", documento)
        return None
