# Idioma de la interfaz

En **Ajustes → Apariencia → Idioma de la interfaz**, elegir Español o English guarda
`idioma_gui` (`es` o `en`) en el perfil TOML sin enviar el formulario. Hay que cerrar
y volver a abrir Sky-Claw cuando sea conveniente. Recargar la pestaña no basta.
El selector refleja la preferencia guardada en todas las ventanas. Si falla la
escritura, vuelve a la selección anterior.

La copia temporal WB315 hereda el idioma del perfil y oculta el selector porque
sus ajustes se descartan al cerrar.

Al arrancar, `idioma.iniciar` fija `idioma_activo` y el locale de NiceGUI/Quasar
(`es` o `en-US`) para la misma ejecución. Sin perfil, con un valor desconocido o
un TOML ilegible se usa español. Esta preferencia nunca configura Skyrim, MO2,
LOOT, Windows, proveedores, chat, voz ni CLI.

## Agregar texto

1. En `sky_claw/app/gui/idioma.py`, agregar la misma clave estable a `ES` y
   `EN`. Usar texto plano y parámetros con nombre, por ejemplo
   `texto("bajada.Dashboard", nombre=name)`. Si falta el inglés se usa el
   español. Una clave ausente en ambos muestra «…» y debe fallar en pruebas.
2. Resolver al dibujar la vista, sin traducir al importar módulos. Para HTML
   escapar el resultado con `_e`. Mantener claves de sección, valores de los
   controles y payloads originales. Conservar Dovahkiin, marcas, nombres de
   mods, perfiles, identidades, rutas y documentos legales tal como vienen.
3. Ejecutar `python -m pytest tests/test_gui_idioma.py tests/test_gui_apariencia.py`.
   Para familias dinámicas, enumerar los valores permitidos en el test de claves.
   Comprobar lectura, teclado y borradores en ambos idiomas y los tres temas.

## Cobertura y próximos pasos

Esta etapa cubre navegación, encabezado común y controles de Ajustes, incluidos
apariencia, idioma, formulario, entorno y acceso a licencias. El resto puede
seguir en español. Orden sugerido para las siguientes entregas:

1. Panel de herramientas, bienvenida, indicadores y listas de mods.
2. Diálogos, ayuda, arranque y asistente de configuración.
3. Errores compartidos de validación y servicios, preservando los diagnósticos
   técnicos y los contratos de resultados.

Chat, dictado y voz requieren autorización aparte.
