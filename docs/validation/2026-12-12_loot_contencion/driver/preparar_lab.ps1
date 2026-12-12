<#
Prepara el lab del rig de contención de LOOT (copia NUEVA; no toca r0_loot_2b ni el rig canónico).

Copia el MO2 portable ya normalizado de r0_loot_2b (sin el plugin del bridge, sin logs), crea el esqueleto de perfil
Windows que LOOT necesita (H-12) y escribe un config.toml SIN secretos. Si la superficie del agente pide clave del
LLM, la pega el operador a mano en el config.toml del lab; este script no copia claves.
#>
param([string]$Lab = 'G:\Tests_Agentes\Claude\loot_contencion',
      [string]$Origen = 'G:\Tests_Agentes\lead\loot_r0_2b')
$ErrorActionPreference = 'Stop'
if (Test-Path -LiteralPath "$Lab\mo2") { throw "El lab ya existe en $Lab; no se pisa." }
New-Item -ItemType Directory -Force "$Lab\logs" | Out-Null
& robocopy "$Origen\mo2" "$Lab\mo2" /E /COPY:DAT /DCOPY:DAT /R:1 /W:1 /MT:8 /NFL /NDL /NP `
    /XD logs crashDumps webcache "plugins\skyclaw_bridge" | Out-File "$Lab\logs\robocopy_mo2.log"
if ($LASTEXITCODE -ge 8) { throw "robocopy rc=$LASTEXITCODE" }
foreach ($d in 'home\.sky_claw', 'home\AppData\Local\Temp', 'home\AppData\Roaming', 'home\AppData\LocalLow',
               'home\Documents', 'home\Desktop', 'home\Downloads', 'appdata', 'localappdata', 'tmp', 'ext_root') {
    New-Item -ItemType Directory -Force "$Lab\$d" | Out-Null
}
$esc = { param($p) $p.Replace('\', '\\') }
$toml = @"
mo2_root = "$(& $esc "$Lab\mo2")"
skyrim_path = "G:\\SkyClaw_R0_Rig_G\\skyrim"
external_work_root = "$(& $esc "$Lab\ext_root")"
dyndolod_backend = "standalone"
loot_exe = "G:\\Tools\\LOOT\\LOOT.exe"
first_run = false
llm_provider = "deepseek"
"@
# UTF-8 sin BOM (Windows PowerShell 5.1 no tiene utf8NoBOM).
[IO.File]::WriteAllText("$Lab\home\.sky_claw\config.toml", $toml, (New-Object Text.UTF8Encoding $false))
"Lab listo en $Lab"
