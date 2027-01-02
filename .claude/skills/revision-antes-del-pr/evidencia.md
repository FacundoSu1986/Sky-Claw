# De dónde sale la skill `revision-antes-del-pr`

**Ventana clasificada:** hallazgos de CodeRabbit en línea del 2026-12-02 al 2027-01-01: 726 en 159 PRs
(203 graves, «Major»). Además se leyó una muestra de 1 cada 6 de los 1.141 anteriores (desde el
2026-08-25): aparecen las mismas familias.

**Método:** se leyó el título de los 726 y se asignó a mano una sola familia, la principal. Son órdenes
de magnitud, no mediciones exactas: muchos hallazgos tocan dos familias. «Con corrección» es una cota
aproximada: cuenta los que CodeRabbit marcó como resueltos o cuya respuesta dice que se corrigieron.

| # | Familia | Hallazgos | Graves | PRs | Con corrección | Ejemplos |
|---|---|---|---|---|---|---|
| 1 | Afirmar más de lo que se comprobó | 132 | 26 | 56 | 95 | #1215, #1231, #1090 |
| 2 | Cancelación y limpieza a medias | 92 | 43 | 39 | 58 | #1118, #1231, #1212 |
| 3 | Tomar lo desconocido por bueno | 75 | 31 | 38 | 51 | #1276, #1091, #1087 |
| 4 | Decidir con un dato que ya cambió | 59 | 24 | 39 | 34 | #1240, #1066, #1279 |
| 5 | Mirar otra fuente que la herramienta real | 56 | 24 | 25 | 34 | #1144, #1158, #1298 |
| 6 | Mensajes que no le sirven al usuario | 54 | 6 | 34 | 40 | #1247, #1296, #1229 |
| 7 | Texto y formatos leídos a medias | 53 | 3 | 23 | 31 | #1380, #1254, #1317 |
| 8 | Tests que pasan por el motivo equivocado | 64 | 3 | 44 | 38 | #1198, #1291, #1087 |
| 9 | Rutas, enlaces y nombres en Windows | 29 | 5 | 22 | 21 | #1109, #1060, #1380 |
| 10 | Plazos y topes | 26 | 9 | 20 | 15 | #1187, #1313, #1131 |
| 11 | Registros de fallo sin etapa | 24 | 0 | 17 | 11 | #1144, #1352 |
| 12 | Secretos y datos de la cuenta | 14 | 7 | 9 | 13 | #1223, #1304, #1174 |

Los 48 restantes (22 graves) son defectos propios de una función, sin patrón común. La familia 8 suma 14
pedidos de nombre de test, que el equipo casi siempre descartó porque llegan tarde: por eso la skill
pide el nombre correcto solo al crear el test.

## Casos que explican la regla

- **1 · #1231:** la doc decía «cero TOCTOU», pero el último chequeo de `modlist.txt` era anterior al lanzamiento.
- **2 · #1118:** cancelar un guardado soltaba el lock con el hilo todavía escribiendo; el guardado siguiente
  podía borrar la elección de otro grupo.
- **3 · #1276:** con un mod ilegible, el diagnóstico de crash recomendaba actualizar el driver de video.
- **4 · #1240:** el usuario aprobaba desinstalar un mod y, si la carpeta se reemplazaba durante la espera, se
  apartaba otra.
- **5 · #1144:** se leía `LocalSettings` de un archivo que MO2 no usa para esa decisión.
- **6 · #1296:** el comando de recuperación omitía `--bodyslide-exe` y actuaba sobre otra instalación.
- **7 · #1380:** un solo byte dañado convertía `España.esp` en `EspaÃ±a.esp`.
- **8 · #1198:** un PID inventado (4242) llegaba a la función real que cierra procesos en Windows.
- **9 · #1109:** `./SKSE/Plugins/…` no se reconocía como la misma DLL que `SKSE/Plugins/…`.
- **10 · #1187:** aprobación más LOOT podían pasar el presupuesto del router y cortar el orden a mitad.
- **11 · #1352:** un mismo rechazo quedaba registrado dos veces con la misma etapa.
- **12 · #1304:** el filtro de logs no reconocía `telegram_bot_token` como credencial.

## Cómo actualizarla

Los comentarios se bajan con `gh api "repos/<dueño>/<repo>/pulls/comments?sort=created&direction=desc&per_page=100&page=N"`,
quedándose con los de `coderabbitai[bot]` sin `in_reply_to_id`. El título es la primera línea en negrita
después de la cabecera; las respuestas traen el desenlace. Si una familia deja de aparecer, se saca; si
aparece otra con cinco casos o más en PRs distintos, se agrega acá, en la skill y en `_FAMILIAS` de
`tests/test_claude_skill_revision_antes_del_pr.py`.
