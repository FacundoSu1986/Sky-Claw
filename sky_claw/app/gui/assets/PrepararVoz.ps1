# Preparación opcional de Whisper para Sky-Claw, Windows x64. Ejecutar como usuario normal.
# -DesdeCarpeta permite instalar los dos archivos oficiales sin conectarse a Internet.
[CmdletBinding()]
param([string]$DesdeCarpeta)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$raiz = Join-Path $HOME '.sky_claw/voz'
$motor = Join-Path $raiz 'b5907'
$modelo = Join-Path $raiz 'ggml-base.bin'
$nuevo = $null
$hashModelo = '60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe'
$hashZip = 'ecca07b277d943e9b9f4712856a144b857271a6b333104e511e1988e80db582b'
$hashMotor = '598e9d8e616c2e2a603f4a9521ada7df41ee09490faecfbcc4ebef73be92b61d'

function Obtener-ArchivoDeVoz([string]$Url, [string]$Huella) {
    $nombre = $Url.Split('/')[-1]
    $ruta = Join-Path $temporal $nombre
    if ($DesdeCarpeta) {
        Copy-Item -LiteralPath (Join-Path $DesdeCarpeta $nombre) -Destination $ruta
    } else {
        Write-Host "Descargando $nombre..."
        Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $ruta -TimeoutSec 900
    }
    if ((Get-FileHash -LiteralPath $ruta -Algorithm SHA256).Hash -ne $Huella) {
        throw "La verificación de $nombre falló. Volvé a obtener el archivo oficial."
    }
    return $ruta
}

# La misma huella que exige el controlador antes de lanzar el proceso, incluidos los módulos de CPU.
function Confirmar-MotorDeVoz([string]$Carpeta) {
    [string[]]$nombres = Get-ChildItem -LiteralPath $Carpeta -Force -Name
    [Array]::Sort($nombres, [StringComparer]::Ordinal)
    $listado = foreach ($nombre in $nombres) {
        $huella = (Get-FileHash -LiteralPath (Join-Path $Carpeta $nombre) -Algorithm SHA256).Hash.ToLowerInvariant()
        "$nombre $huella"
    }
    $bytes = [Text.Encoding]::UTF8.GetBytes(($listado -join [char]10) + [char]10)
    $flujo = [IO.MemoryStream]::new($bytes)
    try {
        if ((Get-FileHash -InputStream $flujo -Algorithm SHA256).Hash -ne $hashMotor) {
            throw "El motor no coincide con la versión oficial. Revisá $Carpeta."
        }
    } finally {
        $flujo.Dispose()
    }
}

New-Item -Path $raiz -ItemType Directory -Force | Out-Null
$temporal = Join-Path $raiz ([Guid]::NewGuid().ToString('N'))
New-Item -Path $temporal -ItemType Directory | Out-Null
try {
    if (Test-Path -LiteralPath $modelo) {
        if ((Get-FileHash -LiteralPath $modelo -Algorithm SHA256).Hash -ne $hashModelo) {
            throw "El modelo existente es distinto. Mové $modelo fuera de esta carpeta antes de reintentar."
        }
    } else {
        $nuevo = Obtener-ArchivoDeVoz 'https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-base.bin' $hashModelo
    }
    if (Test-Path -LiteralPath $motor) {
        Confirmar-MotorDeVoz $motor
    } else {
        $zip = Obtener-ArchivoDeVoz 'https://github.com/ggml-org/whisper.cpp/releases/download/b5907/whisper-bin-x64.zip' $hashZip
        Expand-Archive -LiteralPath $zip -DestinationPath $temporal
        $binarios = Join-Path $temporal 'b5907'
        New-Item -Path $binarios -ItemType Directory | Out-Null
        Get-ChildItem -LiteralPath (Join-Path $temporal 'Release') -File |
            Where-Object { $_.Name -in 'whisper-cli.exe','whisper.dll' -or $_.Name -like 'ggml*.dll' } |
            Move-Item -Destination $binarios
        Confirmar-MotorDeVoz $binarios
        [IO.Directory]::Move($binarios, $motor)
    }
    if ($nuevo) { [IO.File]::Move($nuevo, $modelo) }
    Write-Host 'Whisper está listo. Abrí el Panel de Sky-Claw y tocá Dictar.'
} finally {
    Remove-Item -LiteralPath $temporal -Recurse -Force
}
