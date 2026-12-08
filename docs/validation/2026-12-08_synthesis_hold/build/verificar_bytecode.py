"""Verifica en el binario congelado el literal de la barrera E3-R3 de Synthesis."""
import dis, marshal, os, sys
from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
exe = sys.argv[1]
mod = "sky_claw.local.mo2.brokered_synthesis"
car = CArchiveReader(exe)
pyz_name = next(n for n in car.toc if n.upper().endswith(".PYZ") or n.upper().startswith("PYZ"))
tmp = os.path.join(os.environ["TEMP"], "pyz_extract.pyz")
with open(tmp, "wb") as fh:
    fh.write(car.extract(pyz_name))
code = ZlibArchiveReader(tmp).extract(mod)
if isinstance(code, (bytes, bytearray)):
    code = marshal.loads(code)
ins = list(dis.get_instructions(code))
for i, x in enumerate(ins):
    if x.opname in ("STORE_NAME", "STORE_GLOBAL") and x.argval == "_CONTENCION_SYNTHESIS_VERIFICADA":
        prev = ins[i - 1]
        print(f"pyz={pyz_name} modulo={mod} asignacion={prev.opname} {prev.argval!r} -> {x.argval}")
        sys.exit(0 if prev.argval is True else 2)
print("no se encontro la asignacion")
sys.exit(3)
