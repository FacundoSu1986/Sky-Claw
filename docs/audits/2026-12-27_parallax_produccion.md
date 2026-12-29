# Parallax en Windows · revisión del 27 de diciembre de 2026

**Decisión de uso.** Candidato para el flujo asistido. El operador revisa cada mapa antes de habilitar la salida en MO2.
La aprobación automática queda deshabilitada. El [procedimiento de prueba](../operations/native_parallax_prueba_en_rig.md)
incluye los comandos y los códigos de salida.

## Qué se verificó

| Etapa | Comprobación | Límite |
|---|---|---|
| Perfil | Diagnóstico de solo lectura en un perfil de 84 mods habilitados. Sobre 830 entradas se identificaron 42 tapadas, 81 posibles reemplazos de mapas de otros mods y la salida inactiva. | El diagnóstico describe archivos sueltos. No modifica prioridades ni inspecciona el contenido de BSA. |
| Mallas | En una copia del listado se habilitaron el plugin de relieve y la salida nativa. Se leyeron 6.869 mallas. De 830 rutas, 263 resultaron elegibles, 164 no elegibles y 403 sin verificar. | La comprobación estructural no determina el tipo de objeto de cada referencia, la configuración efectiva del juego ni el resultado visual. |
| Generación | En un directorio privado de prueba, tres normales BC7 se publicaron y tres DXT5 se rechazaron por defecto. Con la hipótesis explícita RGB se completaron las seis. La distribución AG se probó con bloques sintéticos de canales conocidos. | No se deduce la distribución de canales para un mod a partir del nombre o de esta muestra. No se incluyen texturas del usuario en el repositorio, la distribución ni un corpus. |
| Memoria | Una entrada 8K desbordó la prueba limitada a 10 GiB y se informó sin publicar un DDS parcial. Se liberó la confianza tras decodificar, se dejaron de retener las partes imaginarias de la FFT y se acotó a 128 filas el cálculo de ángulos. En una BC7 de 1024² el pico registrado con `tracemalloc` durante las etapas de cálculo pasó de 249 a 146 MiB con idéntica altura y métricas. En 16 casos sintéticos con ambos bordes también coincidieron las derivadas y las métricas. | El dato de 1024² mide asignaciones en una prueba puntual. La RAM del proceso depende de la resolución, la implementación numérica y el borde elegido. Neumann trabaja con cuatro veces más píxeles. |
| Escritura | Una segunda pasada reutilizó seis salidas. Las seis huellas coincidieron entre manifiesto, informe y archivos. Se probaron cambios de entrada, orden, archivos propios y ajenos, colisiones de informe y recuperación con enlaces de directorio en Windows. | Evitar cambios concurrentes del perfil. El candado coordina las instancias participantes. MO2 y el editor externo pueden modificar archivos por fuera de ese protocolo. |
| Verificación independiente | Se alteró el último byte de una copia de un DDS. El auditor devolvió `FAIL` con `huella_divergente`. El conjunto intacto obtuvo `REVIEW`. Un informe antiguo sin huellas también requiere revisión. | Una huella prueba correspondencia con el informe local. No sustituye una firma de origen ni la inspección visual. |

La generación usa un único escritor y una única reserva del informe por destino. El perfil y las entradas se vuelven a leer
antes de abrir la sesión. Para retirar se exige una enumeración sin omisiones, incluso si el proveedor pudo ver todos
los archivos. Si un cálculo falla se cancela el retiro solicitado. El comando `verificar` coteja los bytes de cada
salida declarada, incluidas las anteriores en caché. Una medición descartada lleva la identidad del DDS que el escritor
confirmó como conservado en `salida_anterior`. La GUI y el agente mantienen los diagnósticos de solo lectura.

## Licencias y alcance de la distribución

| Componente | Evidencia y decisión |
|---|---|
| Sky-Claw y Auto Parallax | [Metadatos](../../pyproject.toml) y [avisos](../../THIRD_PARTY_NOTICES.md) distinguen el código propio GPL-3.0-or-later de la [regla transcrita](../../sky_claw/local/assets/auto_parallax_regla.py) GPL-3.0-only. Se cotejaron [COPYING](https://github.com/doodlum/skyrim-auto-parallax/blob/5422f9ec04994c7646c1ac264d700e1a4003aa25/COPYING) y el [archivo fuente](https://github.com/doodlum/skyrim-auto-parallax/blob/5422f9ec04994c7646c1ac264d700e1a4003aa25/src/XSEPlugin.cpp) de ese commit. El SHA-256 de los 8.571 bytes coincide con el del encabezado. El proyecto distribuye el conjunto bajo GPL-3.0-only. Mantener la atribución, los avisos y el código fuente correspondiente al binario, incluida la receta de compilación. Véase [GPLv3, secciones 5 y 6](https://spdx.org/licenses/GPL-3.0-only.html). |
| DirectXTex | [Licencia MIT de may2026](https://github.com/microsoft/DirectXTex/blob/may2026/LICENSE) y [publicación oficial](https://github.com/microsoft/DirectXTex/releases/tag/may2026). `texconv` es externo. La copia instalada coincidió con la versión y la huella fijadas en [export.py](../../sky_claw/local/native_parallax/export.py). El proceso verifica el binario que ejecuta. Conservar el aviso MIT si se decidiera redistribuirlo. |
| NumPy y Pillow | [NumPy 2.4](https://numpy.org/doc/2.4/license.html) y [Pillow](https://pillow.readthedocs.io/en/stable/about.html). Se mantienen los avisos agregados del perfil `native-parallax` para NumPy 2.4.6 y Pillow 13.0.0. La [receta de Windows](../../scripts/compilar_numpy_windows.py) compila NumPy desde su fuente fijada sin BLAS ni LAPACK externos. Verificar siempre el inventario del ejecutable construido. |
| PGPatcher | Su [licencia pública](https://github.com/hakasapl/PGPatcher/blob/main/LICENSE) es GPLv3. Es opcional. El [contrato de materiales](../../sky_claw/local/tools/material_contract.py) declara versiones conocidas y la reconciliación posterior de plugins. El generador nativo no lo ejecuta ni lo requiere. |
| ParallaxR, BENDr y VRAMr | Se conserva `B6_L` según el [registro de permisos B1](2026-10-07_b1_permisos_r_suite.md). No se pudo revalidar en vivo la letra vigente en Nexus. No se acreditó permiso escrito para invocaciones internas ni para redistribuir los programas. Mantener bloqueadas esas rutas y fuera del paquete los programas, sus recursos y su configuración. El servicio heredado de VRAMr no tiene consumidores de producción según `tests/test_commit_de_historial.py`. |
| Texturas y salidas de mods | La licencia de Sky-Claw no autoriza por sí sola a redistribuir las texturas de entrada, derivados o archivos de terceros. Revisar las condiciones del autor de cada mod antes de publicar un paquete de texturas. Se aplica la [política de desarrollo independiente](../../CLEAN_ROOM.md). |

## Condiciones para una entrega

1. Construir en Windows desde un árbol limpio con [build_controlado.py](../../scripts/build_controlado.py).
   Conservar el SHA exacto, el inventario, el SBOM y el dictamen. Exigir los controles técnico y legal del [flujo de publicación](../../.github/workflows/release.yml).
2. Adjuntar al ejecutable las fuentes del mismo commit y las dependencias copyleft verificadas con
   [empaquetar_fuentes_copyleft.py](../../scripts/empaquetar_fuentes_copyleft.py). Confirmar la coincidencia de hashes.
   La operación `--export-licenses` permite consultar los avisos y cumple una función distinta de la entrega de fuentes.
3. Para un despliegue asistido, probar en un perfil separado y confirmar las prioridades en MO2 y el relieve dentro del juego.
   Una salida que tape un mapa del autor requiere una decisión explícita del operador.
4. Para automatizar la aceptación de calidad, validar los umbrales contra un corpus independiente con permisos y evidencia
   de calibración. Ver [ADR 0014](../adr/0014-native-parallax-producto-brief-y-dependencias.md).
   La muestra local solo verifica funcionamiento. El código de retorno de `generar` no aprueba la calidad.

Esta revisión documenta verificaciones técnicas y las condiciones de distribución identificadas. No otorga permisos de terceros
ni sustituye una revisión jurídica del paquete que se publique.
