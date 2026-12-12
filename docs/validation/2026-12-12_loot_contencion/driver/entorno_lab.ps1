# Entorno aislado del lab de contención de LOOT. Uso:  . .\entorno_lab.ps1
$script:LAB = if ($env:LOOT_RIG_LAB) { $env:LOOT_RIG_LAB } else { 'G:\Tests_Agentes\Claude\loot_contencion' }
$env:LOOT_RIG_LAB = $LAB
$env:LOOT_RIG_PERFIL = 'R0_Descartable'
$env:SKYCLAW_ISOLATED = '1'
$env:HOME = "$LAB\home"; $env:USERPROFILE = "$LAB\home"
$env:APPDATA = "$LAB\appdata"; $env:LOCALAPPDATA = "$LAB\localappdata"
$env:TEMP = "$LAB\tmp"; $env:TMP = "$LAB\tmp"
Remove-Item Env:PYTHONUTF8 -ErrorAction SilentlyContinue      # H-07
Remove-Item Env:PYTHONIOENCODING -ErrorAction SilentlyContinue
$env:LOOT_EXE = 'G:\Tools\LOOT\LOOT.exe'
$env:SKYRIM_PATH = 'G:\SkyClaw_R0_Rig_G\skyrim'
$env:MO2_PATH = "$LAB\mo2"; $env:MO2_MODS_PATH = "$LAB\mo2\mods"; $env:MO2_PROFILE = 'R0_Descartable'
$env:OTEL_EXPORTER_OTLP_ENDPOINT = ''
"Entorno del lab cargado: $LAB"
