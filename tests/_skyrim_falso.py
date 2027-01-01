"""Un ``skse64_loader.exe`` y un ``SkyrimSE.exe`` de juguete, compilados en el momento, para probar procesos reales.

El loader hace lo mismo que SKSE a los efectos del worker: crea ``SkyrimSE.exe`` y termina, así que el juego queda
sin su padre. Se compilan con el ``csc.exe`` de .NET Framework, que trae todo Windows 10/11 y los runners de CI. Sin
compilador el test que los pide se SALTEA (= no verificado, nunca un PASS).

El comportamiento de cada carpeta sale de archivos junto a los ejecutables:

* ``loader.txt`` (opcional): código con el que sale el loader SIN crear el juego;
* ``juego.txt``: primera línea, milisegundos que vive; segunda, código de salida;
* ``sin_leer.txt`` (opcional): el juego lo borra apenas leyó su ``juego.txt``, que recién ahí se puede reescribir;
* ``precache.txt`` (opcional): carpeta ``Grass`` física. Si existe ``PrecacheGrass.txt``, el juego hace de NGIO: escribe
  un ``.cgid`` por celda de la lista (una por línea desde la segunda), anota el avance en el flag y al final lo borra.
  Como NGIO, se saltea las celdas que el flag ya nombra: así retoma después de una caída;
* ``crash.txt`` (opcional): celdas que alcanza a escribir antes de caerse con 0xC0000005. Se consume: pasa una sola vez.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess
import time

import psutil
import pytest

from sky_claw.app.core.vida_de_proceso import proceso_ya_termino

#: Cuánto puede tardar en irse un juego que Windows ya dio por terminado dentro del Job. Medido: 2 ms, y 125 ms con la
#: máquina cargada. Los tests que cancelan abren un juego de 80 s o más: el margen no puede tapar uno que NADIE cerró.
_MARGEN_DE_CIERRE_S = 2.0

_LOADER = r"""
using System; using System.Diagnostics; using System.IO;
static class Loader {
  static int Main() {
    string dir = AppDomain.CurrentDomain.BaseDirectory;
    string falla = Path.Combine(dir, "loader.txt");
    if (File.Exists(falla)) return int.Parse(File.ReadAllText(falla).Trim());
    ProcessStartInfo info = new ProcessStartInfo(Path.Combine(dir, "SkyrimSE.exe"));
    info.UseShellExecute = false;
    info.WorkingDirectory = dir;
    Process.Start(info);
    return 0;
  }
}
"""

_JUEGO = r"""
using System; using System.Collections.Generic; using System.IO; using System.Threading;
static class Juego {
  static int Main() {
    string dir = AppDomain.CurrentDomain.BaseDirectory;
    string[] plan = File.ReadAllLines(Path.Combine(dir, "juego.txt"));
    File.Delete(Path.Combine(dir, "sin_leer.txt"));
    string flag = Path.Combine(dir, "PrecacheGrass.txt");
    string precache = Path.Combine(dir, "precache.txt");
    string crash = Path.Combine(dir, "crash.txt");
    if (File.Exists(flag) && File.Exists(precache)) {
      string[] celdas = File.ReadAllLines(precache);
      List<string> hechas = new List<string>(File.ReadAllLines(flag));
      int restan = File.Exists(crash) ? int.Parse(File.ReadAllText(crash).Trim()) : int.MaxValue;
      Directory.CreateDirectory(celdas[0]);
      Thread.Sleep(1000);  // el juego real tarda en llegar al menú: antes de eso no hay nada que generar
      for (int i = 1; i < celdas.Length; i++) {
        if (hechas.Contains(celdas[i])) continue;
        if (restan-- == 0) { File.Delete(crash); return unchecked((int)0xC0000005); }
        File.WriteAllBytes(Path.Combine(celdas[0], celdas[i] + ".cgid"), new byte[] { 1, 2, 3, 4 });
        File.AppendAllText(flag, celdas[i] + "\n");
        Thread.Sleep(20);
      }
      File.Delete(flag);
    }
    Thread.Sleep(int.Parse(plan[0]));
    return int.Parse(plan[1]);
  }
}
"""


def _compilador() -> pathlib.Path | None:
    raiz = pathlib.Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "Microsoft.NET"
    for carpeta in ("Framework64", "Framework"):
        csc = raiz / carpeta / "v4.0.30319" / "csc.exe"
        if csc.is_file():
            return csc
    return None


def compilar(destino: pathlib.Path) -> pathlib.Path:
    """Deja ``skse64_loader.exe`` y ``SkyrimSE.exe`` en *destino*; saltea el test si no hay compilador."""
    csc = _compilador()
    if csc is None:
        pytest.skip("sin csc.exe de .NET Framework: el loader y el juego de juguete no se pueden compilar")
    for nombre, fuente in (("skse64_loader", _LOADER), ("SkyrimSE", _JUEGO)):
        archivo = destino / f"{nombre}.cs"
        archivo.write_text(fuente, encoding="utf-8")
        subprocess.run(  # noqa: S603 - compilador del sistema con argumentos fijos
            [str(csc), "/nologo", "/target:exe", "/platform:x64", f"/out:{destino / (nombre + '.exe')}", str(archivo)],
            check=True,
            capture_output=True,
            timeout=60,
        )
    return destino


def instalar(compilados: pathlib.Path, raiz: pathlib.Path, *, vive_ms: int = 600, codigo: int = 0) -> pathlib.Path:
    """Copia los dos ejecutables a *raiz* (la carpeta del juego) y fija cuánto vive el juego y con qué código sale."""
    raiz.mkdir(parents=True, exist_ok=True)
    for nombre in ("skse64_loader.exe", "SkyrimSE.exe"):
        shutil.copy2(compilados / nombre, raiz / nombre)
    instalar_plan(raiz, vive_ms=vive_ms, codigo=codigo)
    return (raiz / "SkyrimSE.exe").resolve()


def instalar_plan(raiz: pathlib.Path, *, vive_ms: int, codigo: int) -> None:
    """Lo que va a hacer el PRÓXIMO juego que se abra en *raiz* (el que ya está abierto leyó el suyo al arrancar)."""
    (raiz / "juego.txt").write_text(f"{vive_ms}\n{codigo}\n", encoding="utf-8")


def vivos(juego: pathlib.Path) -> list[int]:
    """Los procesos en marcha de ESE ejecutable. Mirar por ruta alcanza: la carpeta es exclusiva del test."""
    return [
        proceso.info["pid"]
        for proceso in psutil.process_iter(["pid", "exe"])
        if proceso.info["exe"]
        and pathlib.Path(proceso.info["exe"]) == juego
        and not proceso_ya_termino(proceso.info["pid"])
    ]


def quedaron_abiertos(juego: pathlib.Path) -> list[int]:
    """Los que siguen en marcha después de cerrarlos.

    El Job informa que quedó vacío apenas Windows ordena terminarlos, un momento antes de que cada proceso termine de
    irse (CI de #1377). En ese momento ya no escriben, pero todavía figuran: por eso se les da un margen corto.
    """
    limite = time.monotonic() + _MARGEN_DE_CIERRE_S
    while (abiertos := vivos(juego)) and time.monotonic() < limite:
        time.sleep(0.02)
    return abiertos
