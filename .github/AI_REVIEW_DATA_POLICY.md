# Política de Datos y Gobernanza de Revisores IA (AI Review Data Policy)

Este documento establece la política de gobernanza y privacidad de datos aplicable a los flujos automatizados de revisión de código basados en modelos de lenguaje (LLMs), específicamente **Qodo Merge / PR-Agent**, integrados en los workflows de GitHub Actions de Sky-Claw.

---

## 1. Alcance y Contexto del Repositorio

* **Naturaleza pública:** Sky-Claw es actualmente un repositorio de código abierto y público.
* **Transmisión de contenido:** Las herramientas de revisión automatizada (Qodo / PR-Agent) envían a proveedores externos de LLM el contenido necesario para analizar los Pull Requests, incluyendo diffs de código, títulos, descripciones y fragmentos contextuales del repositorio.
* **Autorización acotada:** Se autoriza el procesamiento por terceros exclusivamente sobre el código, documentación y metadatos que **ya son públicos** en este repositorio y que pertenecen a **PRs internos**.

---

## 2. Proveedores Externos y Endpoints

* **Enrutamiento vía OpenRouter:** Los workflows consultan modelos externos vía OpenRouter. La cadena y su alcance se registran en §6.
* **Políticas de retención y registro (Logging):**
  * Los endpoints gratuitos actuales no cuentan con garantía demostrada de Zero Data Retention (ZDR); pueden registrar prompts y respuestas para fines de seguridad, moderación y mejora de producto según sus respectivos términos de servicio.
  * Cada proveedor upstream en OpenRouter mantiene políticas de retención y privacidad diferenciadas.
* **Revisión obligatoria por cambio de modelo:** Cualquier cambio o adición en `CONFIG__MODEL`, `CONFIG__MODEL_REASONING`, `CONFIG__MODEL_WEAK` o `CONFIG__FALLBACK_MODELS` exige revisar previamente los términos de gobernanza y retención de datos del proveedor correspondiente y actualizar la lista de modelos aprobados.

---

## 3. Restricciones y Prohibiciones Estrictas

Queda terminantemente prohibido procesar o exponer a través de estos workflows:
1. **Secretos y credenciales:** API keys, tokens de acceso, claves privadas, certificados, contraseñas o variables de entorno sensibles.
2. **Información confidencial o privada:** Cualquier dato o código propietario no destinado al dominio público.
3. **Datos personales (PII):** Información de identificación personal o sensible de colaboradores o terceros.
4. **Artefactos binarios o volcados privados:** Logs con información interna no censurada o artefactos cerrados no destinados a publicación.

---

## 4. Aislamiento de Forks y Prevención de Egress No Autorizado

* **Restricción de ejecución:** Se mantiene activa la política estricta que **bloquea la ejecución automática de los revisores Qodo sobre Pull Requests originados desde forks**.
* **Motivo:** Prevenir vectores de *prompt injection* y evitar la exposición o consumo inadvertido de recursos/cuotas sobre código controlado por terceros fuera del repositorio base.

---

## 5. Inaplicabilidad en Repositorios Privados, Bloqueo Automático y Transición ZDR

* **Desautorización automática:** Si Sky-Claw pasa a ser un repositorio privado o el workflow pudiera procesar información no pública, esta configuración de modelos gratuitos queda automáticamente **NO AUTORIZADA**.
* **Bloqueo técnico (Fail-Closed):** Los workflows implementan la condición `github.event.repository.private == false` a nivel de job para bloquear de forma inmediata y automática cualquier ejecución si el repositorio es privado.
* **Requisitos acumulativos para uso sobre datos privados:** Para volver a habilitar revisores externos sobre datos privados deben cumplirse **SIMULTÁNEAMENTE** todas las siguientes condiciones:
  1. **Cero Retención de Datos verificable (Zero Data Retention / ZDR):** Configuración `zdr=true` o guardrail / account setting equivalente comprobable en el proveedor.
  2. **Política de no recopilación:** `data_collection=deny` explícito en el enrutamiento. **Nota de seguridad:** `data_collection=deny` restringe el enrutamiento pero **NO sustituye ZDR**; ambas condiciones son obligatorias e indispensables.
  3. **Proveedores y endpoints aprobados:** Contratos empresariales o endpoints dedicados que garanticen la confidencialidad.
  4. **Reevaluación explícita de gobernanza:** Aprobación formal documentada en esta política antes de cualquier despliegue.

---

## 6. Inventario de Modelos Aprobados (Governance Allowlist)

La siguiente sección auditable delimita los modelos exactos aprobados exclusivamente para datos públicos de Sky-Claw:

Los modelos de esta lista se autorizan exclusivamente para `PUBLIC_DATA_ONLY`. La
retención y el uso de los datos dependen del proveedor que atienda cada solicitud.
La autorización se limita al alcance de §1 y §3, sin garantía demostrada de ZDR.
[Política de privacidad de OpenRouter](https://openrouter.ai/privacy) · [Políticas de los proveedores](https://openrouter.ai/docs/guides/privacy/provider-logging)

<!-- approved-models:start -->
* `openrouter/~z-ai/glm-latest:free` — Z.ai GLM Latest, principal para revisión y razonamiento. [Ficha del modelo](https://openrouter.ai/~z-ai/glm-latest:free)
* `openrouter/google/gemma-4-31b-it:free` — Google Gemma 4 31B Instruct, primer fallback. [Ficha del modelo](https://openrouter.ai/google/gemma-4-31b-it:free)
* `openrouter/google/gemma-4-26b-a4b-it:free` — Google Gemma 4 26B A4B, segundo fallback y modelo para descripción y consultas. [Ficha del modelo](https://openrouter.ai/google/gemma-4-26b-a4b-it:free)
* `openrouter/~recursive/flint-latest:free` — Recursive Flint Latest, tercer fallback. [Ficha del modelo](https://openrouter.ai/~recursive/flint-latest:free)
* `openrouter/openrouter/free` — último fallback. OpenRouter elige el modelo y proveedor disponibles para la solicitud. La autorización de este router se limita a datos públicos. [Free Models Router](https://openrouter.ai/openrouter/free)
<!-- approved-models:end -->

<!-- 2026-10-29: RETIRADO del allowlist el slug openrouter/nvidia/nemotron-3-super-120b-a12b:free. Dejó de existir en OpenRouter (404 "This model is unavailable for free"), por lo que causaba fallo permanente en el modelo primario antes de activar fallback. Tras el cambio ningún workflow lo referencia. Este comentario vive FUERA del bloque approved-models a propósito: el ancla test_modelos_configurados_coinciden_con_allowlist_de_politica parsea ese bloque con una regex, y citar el slug retirado adentro lo volvería a contar como aprobado. -->

<!-- 2026-10-04: RETIRADO del allowlist el slug openrouter/minimax/minimax-m3:free. Dejo de existir en OpenRouter (404 "This model is unavailable for free"), por lo que quedaba como modelo muerto y como fallback invalido. Tras el cambio ningun workflow lo referencia. Este comentario vive FUERA del bloque approved-models a proposito: el ancla test_modelos_configurados_coinciden_con_allowlist_de_politica parsea ese bloque con una regex, y citar el slug retirado adentro lo volveria a contar como aprobado. -->

> **Limitacion operativa conocida (2026-10-04, ver issue #678).** Los endpoints `:free`
> comparten un limite diario **por cuenta** de 50 requests (`X-RateLimit-Limit: 50`,
> `X-RateLimit-Remaining: 0` al agotarse). Con dos revisiones por push
> (`handle_push_trigger` + `/review` en dos workflows distintos), ese techo es
> estructuralmente insuficiente en dias de alta actividad y ambos workflows fallan en
> cascada con HTTP 429. **No es un problema de configuracion de modelos** — resolverlo exige
> creditos en OpenRouter (10 creditos habilitan 1000 req/dia) o consolidar la revision en un
> unico workflow. Retirar el slug muerto corrige el 404, pero no el 429: hasta que la cuota
> se resetee o se carguen creditos, estos checks seguiran en rojo.
