# Evidencia de un caso del rig (punto 7 del preregistro). Solo lee el rig y escribe en <laboratorio>\evidencia.
#   evidencia.ps1 -Caso AC-1 -Momento antes      foto de los archivos
#   evidencia.ps1 -Caso AC-1 -Momento vigilar    procesos cada 200 ms hasta que BodySlide termine (o venza el plazo)
#   evidencia.ps1 -Caso AC-1 -Momento despues    foto de los archivos y comparacion con la de antes
# No copia el config.toml del laboratorio: tiene la clave de prueba.
param(
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9_-]+$')][string]$Caso,
    [Parameter(Mandatory)][ValidatePattern('^(antes|vigilar|despues|[a-z0-9_]+)$')][string]$Momento,
    [int]$Segundos = 300,
    [int]$SegundosDespues = 5
)
$ErrorActionPreference = 'Stop'
$rig = if ($env:BS_RIG) { $env:BS_RIG } else { 'G:\SkyClaw_Rigs\BodySlide_Rig' }
$lab = if ($env:BS_LAB) { $env:BS_LAB } else { 'G:\Tests_Agentes\claude\bodyslide-rig-activacion' }
$mo2 = "$rig\mo2"
$bodySlide = "$mo2\mods\BodySlide and Outfit Studio\CalienteTools\BodySlide"
$estado = "$lab\home\.sky_claw"
$destino = "$lab\evidencia\$Caso"
New-Item -ItemType Directory -Force $destino | Out-Null
$utf8 = New-Object Text.UTF8Encoding $false

function Get-Sha256([string]$Ruta) {
    # Comparte lectura, escritura y borrado: no le puede trabar a Sky-Claw ni a BodySlide el archivo que mide.
    $compartir = [IO.FileShare]'ReadWrite, Delete'
    $flujo = New-Object IO.FileStream($Ruta, [IO.FileMode]::Open, [IO.FileAccess]::Read, $compartir)
    try {
        $sha = [Security.Cryptography.SHA256]::Create()
        try { ([BitConverter]::ToString($sha.ComputeHash($flujo)) -replace '-', '').ToLowerInvariant() } finally { $sha.Dispose() }
    } finally { $flujo.Dispose() }
}

function Write-Lineas([string]$Nombre, $Lineas) {
    [IO.File]::WriteAllLines("$destino\$Nombre", [string[]]@($Lineas), $utf8)
}

function Get-ProcesosDelCaso {
    # Todos los que se llaman asi, tambien los de otra carpeta: la columna del_rig los distingue.
    Get-CimInstance Win32_Process -Filter ("Name='BodySlide.exe' OR Name='OutfitStudio.exe' OR " +
        "Name='ModOrganizer.exe' OR Name='SkyClawApp.exe'")
}

function Test-DelRig($Proceso) {
    $Proceso.ExecutablePath -and $Proceso.ExecutablePath.StartsWith("$rig\", 'OrdinalIgnoreCase')
}

if ($Momento -eq 'vigilar') {
    # Un renglon por muestra y proceso. M2: Config.xml solo se abre cuando cambio su fecha o su tamano.
    $filas = New-Object Collections.Generic.List[string]
    $filas.Add("hora`tdel_rig`tnombre`tpid`tpadre`tcreado`tventana`tlinea_de_comandos")
    $config = New-Object Collections.Generic.List[string]
    $config.Add("hora`tbodyslide_vivo`tsha256_de_Config.xml")
    $huella = ''; $vistos = @{}; $huboBodySlide = $false; $fin = (Get-Date).AddSeconds($Segundos); $muestras = 0
    "Vigilando $Caso hasta $($fin.ToString('T'))..."
    while ((Get-Date) -lt $fin) {
        $inicio = Get-Date; $hora = $inicio.ToString('o'); $muestras++
        $procesos = @(Get-ProcesosDelCaso)
        $vivo = $false
        foreach ($p in $procesos) {
            $ventana = ''; $delRig = [bool](Test-DelRig $p)
            if ($delRig -and $p.Name -eq 'BodySlide.exe') {
                $vivo = $true
                $ventana = (Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue).MainWindowTitle  # M3
            }
            $filas.Add((@($hora, $delRig, $p.Name, $p.ProcessId, $p.ParentProcessId, $p.CreationDate.ToString('o'), $ventana,
                        $p.CommandLine) -join "`t"))
            $clave = "$($p.ProcessId)|$($p.CreationDate.ToString('o'))"
            if (-not $vistos.ContainsKey($clave)) { 
                $vistos[$clave] = "$($p.Name)|$delRig"
                "$hora  $($p.Name)  pid $($p.ProcessId)$(if (-not $delRig) { '  (ajeno al rig)' })"
            }
        }
        $info = New-Object IO.FileInfo "$bodySlide\Config.xml"
        $actual = "$vivo|$($info.LastWriteTimeUtc.Ticks)|$($info.Length)"
        if ($actual -ne $huella) {
            try { $sha = Get-Sha256 "$bodySlide\Config.xml"; $huella = $actual } catch { $sha = "sin leer: $($_.Exception.Message)" }
            $config.Add("$hora`t$vivo`t$sha")
        }
        if ($vivo) { $huboBodySlide = $true; $ultimo = Get-Date }
        elseif ($huboBodySlide -and ((Get-Date) - $ultimo).TotalSeconds -ge $SegundosDespues) { break }
        $falta = 200 - ((Get-Date) - $inicio).TotalMilliseconds
        if ($falta -gt 0) { Start-Sleep -Milliseconds $falta }
    }
    Write-Lineas 'procesos.tsv' $filas
    Write-Lineas 'config_xml.tsv' $config
    $lanzados = @($vistos.Values | Where-Object { $_ -eq 'BodySlide.exe|True' }).Count
    $ajenos = @($vistos.Values | Where-Object { $_ -eq 'BodySlide.exe|False' }).Count
    "Muestras: $muestras. BodySlide.exe distintos: $lanzados del rig, $ajenos ajenos."
    exit 0
}

# Foto de los archivos: todos los mods (con los XML y el ejecutable), overwrite, el perfil y la carpeta de corridas.
# Mods enteros y no solo el de salida: en el sondeo C4-5, BodySlide habia reescrito mallas del mod CBBE.
$perfil = if ($env:BS_PERFIL) { $env:BS_PERFIL } else { '4C' }
$fijos = @("$mo2\ModOrganizer.ini", "$mo2\plugins\skyclaw_bridge\bridge_config.json")
$carpetas = @(Get-ChildItem -LiteralPath "$mo2\mods" -Directory | Sort-Object Name | ForEach-Object { $_.FullName })
$carpetas += "$mo2\overwrite", "$mo2\profiles\$perfil", "$mo2\.skyclaw"
$foto = New-Object Collections.Generic.List[string]
foreach ($ruta in $fijos) {
    $foto.Add($(if (Test-Path -LiteralPath $ruta) { "$(Get-Sha256 $ruta)  $($ruta.Substring($mo2.Length + 1))" }
            else { "AUSENTE  $($ruta.Substring($mo2.Length + 1))" }))
}
foreach ($carpeta in $carpetas) {
    $relativa = $carpeta.Substring($mo2.Length + 1)
    if (-not (Test-Path -LiteralPath $carpeta)) { $foto.Add("AUSENTE  $relativa\"); continue }
    $entradas = @(Get-ChildItem -LiteralPath $carpeta -Recurse -Force | Sort-Object FullName)
    $foto.Add("CARPETA ($($entradas.Count) entradas)  $relativa\")
    foreach ($e in $entradas) {
        $nombre = $e.FullName.Substring($mo2.Length + 1)
        if ($e.PSIsContainer) { $foto.Add("carpeta  $nombre\"); continue }
        try { $foto.Add("$(Get-Sha256 $e.FullName)  $nombre") } catch { $foto.Add("SIN LEER ($($_.Exception.Message))  $nombre") }
    }
}
Write-Lineas "$Momento.sha256.txt" $foto

# Journals y cuarentenas: se copian enteros (en AC-5, antes de recuperar).
$pendientes = New-Object Collections.Generic.List[string]
foreach ($origen in @("$estado\state\bodyslide_journal", "$estado\vfs_bridge")) {
    if (-not (Test-Path -LiteralPath $origen)) { $pendientes.Add("AUSENTE  $origen"); continue }
    foreach ($e in @(Get-ChildItem -LiteralPath $origen -Recurse -Force -File)) { $pendientes.Add("$($e.Length)  $($e.FullName)") }
}
Write-Lineas "$Momento.estado.txt" $pendientes
if (Test-Path -LiteralPath "$estado\state\bodyslide_journal") {
    Copy-Item -LiteralPath "$estado\state\bodyslide_journal" -Destination "$destino\$Momento.journal" -Recurse -Force
}
if (Test-Path -LiteralPath "$estado\logs") {
    Copy-Item -LiteralPath "$estado\logs" -Destination "$destino\$Momento.logs" -Recurse -Force
}
Write-Lineas "$Momento.procesos.txt" @(Get-ProcesosDelCaso | ForEach-Object { 
        "$($_.ProcessId)  del_rig=$([bool](Test-DelRig $_))  $($_.CreationDate.ToString('o'))  $($_.CommandLine)" })

$foto | Where-Object { $_ -cmatch '^CARPETA|^AUSENTE|^SIN LEER' }
$pendientes | Where-Object { $_ -match 'bodyslide_journal|quarantine|cuarentena' }
if ($Momento -ne 'antes' -and (Test-Path -LiteralPath "$destino\antes.sha256.txt")) {
    $antes = [IO.File]::ReadAllLines("$destino\antes.sha256.txt", $utf8)
    $cambios = @(Compare-Object $antes ([string[]]$foto) | ForEach-Object { "$(if ($_.SideIndicator -eq '=>') { '+' } else { '-' }) $($_.InputObject)" })
    Write-Lineas "$Momento.cambios.txt" $cambios
    if ($cambios.Count) { "Cambios desde antes ($($cambios.Count)):"; $cambios } else { 'Sin cambios desde antes.' }
}
