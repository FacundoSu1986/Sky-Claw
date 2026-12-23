"""Un evento profile return con arg=None también puede indicar una excepción."""

import dis
from types import FrameType


def completed_python_return(frame: FrameType) -> bool:
    # CPython 3.11/3.12 fijados en el laboratorio. El opcode permite distinguir
    # un return completado de un desenrollado, incluso con BaseException.
    offset = frame.f_lasti
    if not 0 <= offset < len(frame.f_code.co_code):
        return False
    return dis.opname[frame.f_code.co_code[offset]] in {"RETURN_VALUE", "RETURN_CONST"}
