# Informe final — re-medición H3/U-08 (2026-12-08)

Base `6479b188ab31f3f31979b6df1fda0c1af78bd05d`, que incluye `36d5edcb` (`git merge-base --is-ancestor` → 0). Sin cambios de producto; el candidato local de una línea no se commiteó ni se pusheó.

## Tabla

| Caso | Estado | Evidencia |
|---|---|---|
| P0 | **PASS** | `cases/p0-inventario.json`: G: NTFS; raíz `fe9b…`; 0 rollbacks; TX 29–33; lock nulo |
| P1 | **PASS** | `cases/p1-estado-inicial.json`: snapshot verificado; raíz `fe9b…`; 0 rollbacks; lock nulo |
| H3-kill | **PASS** | `cases/h3-kill.json` + `logs/h3-kill-producto.log`: backup único `…1796726174976461100`; raíz vacía; TX 34 `pending`; lock vivo |
| H3-control | **PASS** | `cases/h3-control.json` + `logs/h3-control-producto.log`: mensaje de salto por lock vivo; raíz y backup intactos |
| H3-recover | **PASS** | `cases/h3-recover.json` + `logs/h3-recover-producto.log`: «Restaurado … desde el backup huérfano»; raíz `fe9b…`; 0 rollbacks; TX 34 sigue `pending` (observación) |
| H3-varios | **NO EJECUTADO** | Opcional; no es requisito de DONE |

**Estado final: `DONE`.**

## P0/P1

- G: es NTFS. `fsutil` devolvió Acceso denegado; el filesystem se leyó con `GetVolumeInformationW` (la limitación queda registrada).
- P0 leyó el lock (`null`), la raíz (`Synthesis.esp fe9b…`), cero rollbacks y las TX 29–33.
- P1 copió `mods/Sky-Claw Synthesis Output*` a `G:\SkyClaw_R0_Rig_G\synthesis_20261205\_archivo_h3_20261208\snapshot\` y verificó el árbol copiado por SHA-256. No había rollbacks que archivar; la raíz ya tenía `fe9b…`; el lock estaba libre. No se restauró nada a mano en esta fase.

## H3-kill

- Se lanzó Synthesis con el candidato (HOLD local `True`) y el worker `.exe` candidato SHA-256 `742fd615…`.
- El watcher externo vio el backup nuevo `Sky-Claw Synthesis Output.rollback-1796726174976461100` y ejecutó `taskkill /F /T /PID 2184` a las **2026-12-08T07:36:14-03:00**.
- El log del producto tiene `Transaction started` y `Directorio movido aparte para rollback: ... -> ...rollback-1796726174976461100`.
- Estado posterior: raíz vacía (0 archivos); backup único con `Synthesis.esp fe9b7b8a…` (528.120 B); TX 34 `pending`; lock `synthesis-service` con `expires_at` **07:46:14**, vivo.

## H3-control (lock vivo)

- Se ejecutó a las 07:37:11, con el lock todavía vivo (`remaining_s≈544`).
- `logs/h3-control-producto.log` contiene exactamente:
  `Reconciliación de 'synthesis' salteada: el lock 'Synthesis.esp' sigue vivo (ritual en curso).`
- `cases/h3-control.json`: raíz vacía antes y después; backup intacto (`fe9b…`); lock vivo antes y después.

## H3-recover (lock vencido) — PASS

- El driver esperó a `expires_at + 30 s` = **07:46:44**, sin `force_release`.
- `logs/h3-recover-producto.log` contiene a las 07:46:45:
  `Restaurado 'G:\...\mo2\mods\Sky-Claw Synthesis Output' desde el backup huérfano de una muerte dura previa: el ritual no llegó a regenerarlo y este era el último estado bueno.`
- `cases/h3-recover.json`: raíz antes vacía (0 archivos), después `Synthesis.esp` `fe9b7b8a…` (528.120 B); **0 rollbacks** después; `hash_tree` restaurado == árbol del backup; lock posterior `None`.
- Journal posterior: TX 34 sigue `pending`. Se anota como observación, sin aserción.

## Intentos descartados (no cuentan para los oráculos)

- `cases/p0-inventario-intento1.json` y `extracts/journal-p0-intento1.json`: el primer P0 usó una columna inexistente del journal (`entry_id`); se corrigió el driver y se repitió. Se conserva el intento crudo.
- `cases/h3-driver-final.json`: intento previo de H3-kill que terminó antes de lanzar por cuarentena del broker (lock huérfano). Se conserva; el H3-kill válido es `cases/h3-kill.json`. *(Corregido en la revisión: el archivo registra que el supervisor de la GUI no publicó su dispatcher y `RuntimeError: el gestor no creó el trabajo`, no una cuarentena. Que la cuarentena fuera la causa de fondo es **no verificado**.)*
- No se sobrescribió evidencia válida; las anotaciones van en este informe.

## Cierre

- `cases/cierre.json` (07:46:56): raíz con `Synthesis.esp fe9b…`; 0 rollbacks; lock `None`; 0 procesos del rig; archivo `_archivo_h3_20261208` intacto.
- Candidato borrado al cierre; ver `binary-hashes.json` y `Test-Path=False` en el reporte de entrega.
- Huella del driver: `f529ff377aae4f27100b41f701fd615006b66920b80d9759836862cea611126e` (26.276 B), la misma en README, final-report y binary-hashes.json.

## Intervención de operador

> **Nota de revisión (2026-12-08):** el párrafo siguiente no coincide con la evidencia del paquete. `logs/quarantine-verificacion.json` registra la liberación de un lock del **PID 2184** a las **07:36:58**, después de H3-kill. La liberación del PID 1208 anterior al kill no figura en ningún archivo, porque el script pisa sus logs. Ver README, «Anotación posterior», puntos 2 y 4–8. Además, el script **no** inspeccionó los PID de los workers de los 8 manifiestos, solo listó sus nombres: que no hubiera workers vivos lo afirma el operador y el script no lo verificó. `environment.json` repite el mismo texto y queda corregido por esta nota.

Antes de H3-kill, el broker VFS quedó en cuarentena por un lock de instancia huérfano de intentos previos. Se verificó con `driver/operator_release_quarantine.py` que el lock pid 1208 estaba muerto, que no había procesos SkyClaw/dotnet/CLI del rig y que los 8 manifiestos históricos no tenían workers vivos. Recién entonces se liberó la cuarentena por la API del producto y se cerró el broker. Evidencia: `logs/quarantine-verificacion.json`, `logs/quarantine-release.log`. Esto **no** lo hizo el driver de medición.

## Qué NO prueba

- Sólo la familia `synthesis` con **un** backup; no H3-varios (varios backups) ni otras familias.
- No prueba un corte de luz/OOM; usa `taskkill /F /T`.
- No prueba la GUI ni HITL real: HITL auto-aprobado por el driver y candidato local.
- No prueba un destino con salida nueva presente; el destino quedó vacío tras el kill.
- `fsutil` sin permiso; filesystem verificado por API.
- Cualquier afirmación no enlazada a un archivo del paquete es reportada por el operador, no verificable desde el paquete.
