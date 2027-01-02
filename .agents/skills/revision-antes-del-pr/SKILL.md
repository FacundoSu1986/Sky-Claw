---
name: revision-antes-del-pr
description: Revisa un cambio de Sky-Claw contra las doce familias de defectos que CodeRabbit repitió más en este repo (afirmaciones sin comprobar, cancelación que deja journals o locks a medias, lo ilegible tomado por bueno, datos que cambiaron durante una espera, fuente distinta a la de la herramienta real, tests que pasan por el motivo equivocado, etc.) y corrige lo que encuentre. Usala al escribir código que toque journals, locks, leases, hilos, aprobaciones, rutas, parsers, mensajes al usuario o documentación de resultados, y siempre antes de abrir o actualizar un PR. También sirve para clasificar hallazgos de CodeRabbit ya recibidos.
---

# Revisión antes del PR

Esta es la entrada para Codex y Antigravity. La skill completa vive en un solo lugar:

1. Leé entero `.claude/skills/revision-antes-del-pr/SKILL.md` (la ruta es desde la raíz del repo) y
   seguilo paso a paso, incluida la tabla de salida.
2. Donde pide el subagente `auditor-de-hermanos`, que es de Claude Code, hacé vos mismo el
   procedimiento de `.claude/agents/auditor-de-hermanos.md`, sin editar nada en ese paso.

Si no podés abrir el primer archivo, decilo y pará: no des por hecha la revisión.
