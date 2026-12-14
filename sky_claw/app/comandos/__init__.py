"""Definiciones únicas de comandos que se alcanzan desde la GUI y desde el agente LLM.

Paso 2 de la capa de comandos unificada: cada comando declara UNA vez su nombre en cada
superficie, cómo arma sus parámetros (perfil explícito antes que el de la sesión), qué le
muestra al operador al pedir aprobación y qué hay que preparar antes de esa espera. Los dos
adaptadores (estrategia del dispatcher de la GUI y handler del registry LLM) la consumen;
cada uno conserva su formato de respuesta legacy. La protección (lock, journal, snapshots,
preflight) sigue viviendo en el servicio, no acá.
"""
