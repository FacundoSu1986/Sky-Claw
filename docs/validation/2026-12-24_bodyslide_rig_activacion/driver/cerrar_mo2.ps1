# Caso AC-5. Se corre ANTES de tocar "Guardar y forjar": espera a que aparezca el BodySlide del rig y ahi cierra
# el MO2 del rig. Los reconoce por la ruta de su ejecutable: otro MO2 u otro BodySlide abierto no se toca.
param([string]$Mo2, [string]$BodySlide, [int]$EsperaMaximaSegundos = 300)
$rig = if ($env:BS_RIG) { $env:BS_RIG } else { 'G:\SkyClaw_Rigs\BodySlide_Rig' }
if (-not $Mo2) { $Mo2 = "$rig\mo2\ModOrganizer.exe" }
if (-not $BodySlide) {
    $BodySlide = "$rig\mo2\mods\BodySlide and Outfit Studio\CalienteTools\BodySlide\BodySlide.exe"
}

function Get-ProcesoDelRig([string]$Exe) {
    $nombre = [IO.Path]::GetFileNameWithoutExtension($Exe)
    Get-Process -Name $nombre -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $Exe }
}

$procesoMo2 = @(Get-ProcesoDelRig $Mo2)
if ($procesoMo2.Count -ne 1) {
    "Se esperaba un solo MO2 abierto desde $Mo2 y hay $($procesoMo2.Count): no se cerro nada."
    exit 1
}
$limite = (Get-Date).AddSeconds($EsperaMaximaSegundos)
'Esperando a que Sky-Claw lance BodySlide...'
while (-not ($procesoBodySlide = @(Get-ProcesoDelRig $BodySlide))) {
    if ((Get-Date) -gt $limite) { "No aparecio $BodySlide`: no se cerro nada."; exit 1 }
    Start-Sleep -Milliseconds 50
}
$vistoBodySlide = Get-Date
Stop-Process -InputObject $procesoMo2[0] -Force -ErrorAction Stop
$seguia = -not $procesoBodySlide[0].HasExited
"BodySlide aparecio: $($vistoBodySlide.ToString('o'))"
"MO2 cerrado:        $((Get-Date).ToString('o'))"
"BodySlide seguia corriendo al cerrar MO2: $seguia  (si dice False, la corrida es invalida: repetir)"
