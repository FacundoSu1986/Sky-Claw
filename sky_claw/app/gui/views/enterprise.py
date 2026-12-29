"""Dibujos propios de la apariencia Enterprise. Sólo decoran, sin datos ni controles."""

from __future__ import annotations

# Crestas y plumas de la marca. El nombre sigue siendo texto seleccionable.
MARCA = (
    '<svg aria-hidden="true" viewBox="0 0 40 40" width="38" height="38">'
    '<path fill="#83d8ff" d="M1 6l16 7 3 6-11-5zm4 11 12 5 3 6-10-5z"/>'
    '<path fill="#4595ff" d="M39 3 25 10 14 35l9-5 5-12 5-3z"/>'
    '<path fill="#bceaff" d="M36 18l-6 3-3 7 6-4z"/></svg>'
)

# Todos los trazos comparten la misma caja y heredan su color de la superficie.
_TRAZOS = {
    "sol": "M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0Z",
    "luna": "M20.5 14.7A9 9 0 0 1 9.3 3.5a9 9 0 1 0 11.2 11.2ZM17 3v5m-2.5-2.5h5M20 9v2m-1-1h2",
    "mods": "M12 2 22 7v10l-10 5-10-5V7z M2 7l10 5 10-5M12 12v10M7 4.5l10 5",
    "pending": "M3 11a9 9 0 0 1 16-4l2 3m0-6v6h-6M21 13a9 9 0 0 1-16 4l-2-3m0 6v-6h6",
    "conflicts": "M10.5 4q1.5-2.6 3 0l8.4 14.4q1 2-1.5 2H3.6q-2.5 0-1.5-2ZM12 9v5m0 3v.1",
    "space": "M2 14l3-9h14l3 9v5H2zM2 14h20M6 16.5h.4m3 0h.4",
    "loot": "M3 5h11M3 11h8M3 17h5M17 7v13m-4-4 4 4 4-4",
    "xedit": "M12 19H7L2 14 13 3l7 7zM8 8l7 7M12 19h10",
    "wrye_bash": "M4 3h6v6H4zM14 15h6v6h-6zM7 9v6q0 3 3 3h4M13 6h8m-4-4v8",
    "pandora": "M6 6l6-3 6 3-6 3zM6 6v12l6 3 6-3V6M12 9v12M2 10v4m20-4v4",
    "dyndolod": "M1 19 9 5l5 8 3-5 6 11zM6 10l3 1.5 2-2M12 16l2-3",
    "bodyslide": "M4 5h5m4 0h7M4 12h10m4 0h2M4 19h2m4 0h10M9 3h4v4H9zM14 10h4v4h-4zM6 17h4v4H6z",
    "skse": "M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3M19 9h3m-3 6h3",
    "community_shaders": "M3 3h18v18H3zM3 21 21 3M11 21l10-10M18 21l3-3M7 8h3M8.5 6.5v3",
    "perfil": "M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5",
    "salir": "M11 3H4v18h7m-2-9h13m-5-5 5 5-5 5",
    "ir": "M3 12h17m-7-7 7 7-7 7",
    "asistente": "M12 2q.8 8.8 9 10-8.2 1.2-9 10-.8-8.8-9-10 8.2-1.2 9-10zM3 2v5M.5 4.5h5M20 17v5m-2.5-2.5h5",
}


def icono(clave: str) -> str:
    """Pictograma decorativo. La clave es del catálogo, nunca del contenido recibido."""
    return (
        '<svg class="sc-picto" aria-hidden="true" viewBox="0 0 24 24" fill="none" width="20" height="20" '
        'stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round">'
        f'<path d="{_TRAZOS[clave]}"/></svg>'
    )


# El panorama se dibuja una sola vez. Sin fuentes, imágenes externas, identificadores
# ni animación. El fondo se adapta al ancho y el texto se mantiene fuera del dibujo.
PAISAJE = """
<svg aria-hidden="true" viewBox="0 0 760 180" preserveAspectRatio="xMaxYMax slice">
  <g class="sc-cielo-diurno" fill="#fff" opacity=".75">
    <circle cx="566" cy="74" r="49"/>
    <path d="M162 77q11-7 43-7 24-12 57-2l65 2 33 4zM519 46l55-3 22-5 32 4 87 3zM289 35l27-3 19-3 27 3 48 3z"/>
  </g>
  <g class="sc-cielo-nocturno" fill="#dbeaff">
    <circle cx="434" cy="35" r="32" opacity=".035"/>
    <circle cx="434" cy="35" r="23" opacity=".065"/>
    <circle cx="434" cy="35" r="15"/>
    <path d="m592 21 1.3 3.7L597 26l-3.7 1.3L592 31l-1.3-3.7L587 26l3.7-1.3zM307 26l1 3 3 1-3 1-1 3-1-3-3-1 3-1z"/>
    <path stroke="#b9dbff" stroke-width="1.9" stroke-linecap="round"
       d="M260 44h.1M343 54h.1M401 11h.1M479 33h.1M526 7h.1M545 14h.1M608 54h.1M667 19h.1M720 28h.1"/>
    <path stroke="#94b9f6" stroke-width="1.4" stroke-linecap="round"
       d="M175 39h.1M218 82h.1M250 28h.1M296 51h.1M321 21h.1M352 35h.1M375 9h.1M449 12h.1M506 19h.1
       M562 27h.1M557 15h.1M577 44h.1M628 9h.1M650 59h.1M692 23h.1M732 12h.1M747 29h.1"/>
  </g>
  <path fill="var(--cumbre-lejana, #c9e1f9)" d="m0 142 112-36 30 5 64-33 12 4 26-12 13 4 16 17 24-2 42-29 29 11 61-13
    72 24 26-4 32-16 11 4 13-8 29 10 32 15 42-28 27 12 47-30v143H0z"/>
  <path fill="var(--cumbre-media, #a7cbf0)" d="m0 157 95-22 103-40 48 20 36-18 19 5 73-42 17 4 38-10 18-21 30 19 20 5 40 27
    12 1 17 10 40-12 20 9 74-44 20 15 40-9v126H0z"/>
  <path fill="var(--cumbre-oeste, #83b1e3)" d="m136 153 91-45 23-5 53-30 12 5 19-13 17 4 32-22 21 10 16 14 24 4 37 32
    86 6 63-34 17 8 66-39 47 27v105H136z"/>
  <path fill="var(--nieve-oeste, #e7f3ff)" d="m262 97 41-24 12 5 19-13 17 4 32-22 21 10 16 14 16 3-30 3 6-5-19-9 5 14-14-7
    -20 18 12-22-27 18 5-8-19-6-10 13-19-2-20 15 7-11z"/>
  <path fill="var(--cumbre, #6598d4)" d="m287 150 76-45 21-5 49-28 35-13 57-43 15 9 10 15 16 4 15 19 27 14 34 26
    60 11 58-44v110H287z"/>
  <path fill="var(--nieve, #f8fbff)" d="m358 113 75-41 35-13 57-43 15 9 10 15 16 4 15 19 19 10-22-5-22-17-9 2-7-9
    -6-15-1 19-9-5-9 12-3-9-13 26-19 7 9-16-22 14-15 3 14-10-28 7-17 16-15-2z"/>
  <path fill="var(--cumbre-sombra, #427bc2)" d="m445 125 59-40 8-24 13-45 2 18 13 12 9 27 29 17 20-1 37 21 13-2 112-36v108H348z"/>
  <path fill="var(--nieve-sombra, #b0cff2)" d="m484 98 41-82-4 32-11 33 2-14-8 17-7 7 2-7zM529 50l15 18-2-8 23 22-10-2-8-6 3 10z
    M379 143l79-54-4 10 17-9-12 14-29 8zM484 111l14-8 18-8-9 12-21 4-22 15zM605 102l36-22 7 6 62-49 12 10 38-24v32l-53 31-34-1z"/>
  <path fill="var(--cumbre-este, #729fd8)" d="m548 142 73-42 30-12 26-24 10 4 26-31 10 13 37 18v112H548z"/>
  <path fill="var(--nieve-este, #ecf6ff)" d="m645 94 32-30 10 4 26-31 10 13 34 16-25-5-15-9-9 12-13 9 10-18-18 22-11-3z"/>
  <path fill="var(--sierra, #4f86c9)" d="m90 168 91-28 41-7 50-20 43 7 36-10 46-1 54 15 47-14 33-2 35 5 23-4 54-2 42-17 75-7v97H90z"/>
  <path fill="var(--ladera, #2d65ab)" d="m204 180 58-36 83-10 18-7 44 2 38 8 34 1 76-19 46-1 38-8 29-19 37-12 55-10v111z"/>
  <path fill="var(--bosque, #1c4b8d)" d="m377 180 43-17 72-6 33-12 27 2 32-9 42 1 33-9 55-29 46-9v88z"/>
  <path fill="var(--bosque, #1c4b8d)" d="M523 147l3-8-1 1 2-7 2 7-1-1 3 9m9 1 3-9 2 8m37-7 4-11-2 1 3-10 3 10-2-1 4 12
    m1-2 2-7 2 7m16 1 4-10-2 1 3-11 3 11-2-1 4 10m2-1 2-7 2 6m3 0 4-13 3 12m3-2 4-13-2 1 4-12 3 12-2-1 5 11
    m5-3 3-11 3 9m1-1 4-16-2 2 4-14 4 14-2-2 5 12m0 0 3-10 3 9m5-2 3-10-1 1 3-11 2 11-1-1 3 7
    m0-2 5-17-2 1 4-12 3 12-2-1 5 13m2-2 3-11 3 8m10-4 3-10 3 9"/>
  <path fill="var(--pinos, #11366b)" d="m575 180 42-14 61-9 28-17 54-13v53zM640 167l4-10-2 1 3-10 3 10-2-1 4 10
    M658 162l4-9-2 1 3-10 3 10-2-1 4 9m0-2 3-9 3 9M676 161l7-17-3 1 4-12-2 1 3-11 4 11-2-1 4 12-3-1 6 16
    M696 150l3-13 5 13M705 147l5-16-2 1 4-14 4 14-2-1 5 13M720 144l4-14-2 2 4-12 4 12-2-2 4 12
    M727 141l8-19-4 2 6-18-3 2 5-15 5 15-3-2 6 18-4-2 8 17M749 139l5-17-2 2 5-16 5 16-2-2 4 13"/>
</svg>"""
