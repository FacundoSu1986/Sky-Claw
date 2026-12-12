@echo off
cd /d "G:\Tests_Agentes\Claude\synthesis-hold\paquete\2026-12-08_synthesis_hold"
timeout /t 600 /nobreak > nul
"E:\Skyclaw_Main_Sync\.claude\worktrees\modest-jepsen-8dd873\.venv\Scripts\python.exe" driver\hold_driver.py cierre --label 2 --worktree "E:\Skyclaw_Main_Sync\.claude\worktrees\modest-jepsen-8dd873" --c1 4fd7d48ea44ea24a91072211f68a2077591e7aa1 --exe G:\SkyClaw_R0_Rig_G\synthesis_20261205\exe\SkyClawApp_hold_44aeb434.exe --exe-sha256 44aeb434adba39cd4684c16bfa923bb4b3b0255e1d6260eba8806dc8f10a936c > logs\cierre-2.out 2>&1
echo {"paso":"cierre-2","rc":%ERRORLEVEL%}>> logs\cadena_final.jsonl
echo fin> CIERRE_2_TERMINADO
