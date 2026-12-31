"""La guía de operación tiene que llegar también a quien solo corre pruebas en el rig."""

from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
TITULO = "## Operar Sky-Claw en un rig"
REGLAS = r"""
1. Esperá a que terminen los trabajos y usá solo el botón «Cerrar Sky-Claw».
   Nunca uses `Stop-Process` ni `taskkill`. Un cierre brusco puede dejar un lock huérfano
   y poner la instancia de MO2 en cuarentena al reiniciar.
2. Antes de liberar la cuarentena, comprobá en el Administrador de tareas que no quedan
   Sky-Claw de la sesión anterior, workers (`--vfs-worker`), MO2, LOOT ni otros procesos
   del trabajo. Revisá el perfil y los archivos afectados. Si hay dudas, no liberes.
   Registrá qué verificaste y cómo, sin copiar los marcadores de ejemplo.
   - En la GUI actual, usá «Liberar cuarentena» en la etapa 9 solo si se ofrece
     para un lock huérfano sin trabajo registrado ni trabajos activos.
   - Por CLI, cerrá también la GUI y verificá que no quede ningún Sky-Claw. Usá la
     raíz de la misma instancia y reemplazá ambos valores entre ángulos:
     `.\SkyClawApp.exe --mode vfs-quarantine --vfs-quarantine-action release --mo2-root "<MO2>" --vfs-evidence "<qué verificaste y cómo>"`
3. Si falta `mo2_root` en la configuración, pasá `--mo2-root "<MO2>"` con la carpeta
   de `ModOrganizer.exe`. En Windows el valor por defecto es `C:\MO2Portable`.
   Si no se encuentra el ejecutable, no arranca el broker y la guarda F8 bloquea LOOT.
4. Con `plugin_python` en la lista negra de MO2 o un puente desactualizado, LOOT
   puede quedar bloqueado. Avisá al usuario antes de modificar MO2, el plugin o el puente.
   Si autoriza reinstalar el puente, cerrá MO2, ejecutá
   `.\SkyClawApp.exe --mode install-vfs-bridge --mo2-root "<MO2>"` y volvé a abrir MO2.
""".strip()


def test_la_guia_del_rig_conserva_las_cuatro_reglas() -> None:
    texto = (RAIZ / "AGENTS.md").read_text(encoding="utf-8")
    assert texto.splitlines().count(TITULO) == 1
    seccion = texto.split(f"\n{TITULO}\n", 1)[1].partition("\n## ")[0]
    assert seccion.strip() == REGLAS


def test_las_dos_guias_enlazan_a_la_regla_del_rig() -> None:
    for ruta, prefijo in (
        ("sky_claw/local/mo2/AGENTS.md", "../../../"),
        ("docs/operations/recovery.md", "../../"),
    ):
        texto = (RAIZ / ruta).read_text(encoding="utf-8")
        assert f"[Operar Sky-Claw en un rig]({prefijo}AGENTS.md#operar-sky-claw-en-un-rig)" in texto
