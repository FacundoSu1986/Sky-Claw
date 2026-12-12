<#
Trazador de procesos de SOLO LECTURA para el rig de contención de LOOT brokered (2026-12).

Escribe un JSONL con cada arranque (Win32_ProcessStartTrace) y cada fin (Win32_ProcessStopTrace) de proceso del
equipo: pid, ppid, imagen, hora del evento (FILETIME y segundos Unix UTC) y, en los fines, ExitStatus. Ve procesos
de vida corta que un muestreo por intervalos no alcanza (la falla H2 del 07/12). No mata, no modifica ni abre
procesos. Necesita correr elevado (las clases *Trace lo exigen): lo abre el operador y acepta la UAC él mismo.

Se detiene cuando aparece el archivo -Detener. Escribe un latido cada 2 s para que el análisis pueda probar que el
trazador estuvo vivo durante cada corrida.
#>
param(
    [Parameter(Mandatory = $true)][string]$Salida,
    [Parameter(Mandatory = $true)][string]$Detener
)
$ErrorActionPreference = 'Stop'
$epoch = New-Object DateTime 1970, 1, 1, 0, 0, 0, ([DateTimeKind]::Utc)
$enc = New-Object System.Text.UTF8Encoding $false
$w = New-Object System.IO.StreamWriter($Salida, $true, $enc)
$w.AutoFlush = $true
function Escribir($o) { $w.WriteLine(($o | ConvertTo-Json -Compress -Depth 3)) }
function Ahora { ([DateTime]::UtcNow - $epoch).TotalSeconds }
function Unix([uint64]$ft) { ([DateTime]::FromFileTimeUtc([int64]$ft) - $epoch).TotalSeconds }

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
$admin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    Escribir ([ordered]@{ tipo = 'error'; ts = (Ahora); mensaje = 'el trazador no corre elevado: las clases *Trace no entregan eventos' })
    $w.Close()
    exit 2
}
$seq = 0
$errores = 0
try {
    Register-CimIndicationEvent -ClassName Win32_ProcessStartTrace -SourceIdentifier hold_start | Out-Null
    Register-CimIndicationEvent -ClassName Win32_ProcessStopTrace -SourceIdentifier hold_stop | Out-Null
    Escribir ([ordered]@{ tipo = 'inicio'; ts = (Ahora); pid = $PID; admin = $admin; powershell = $PSVersionTable.PSVersion.ToString() })
    $ultimoLatido = Ahora
    while (-not (Test-Path -LiteralPath $Detener)) {
        $null = Wait-Event -Timeout 1
        foreach ($e in @(Get-Event)) {
            try {
                $n = $e.SourceEventArgs.NewEvent
                $tipo = 'otro'
                if ($e.SourceIdentifier -eq 'hold_start') { $tipo = 'start' }
                elseif ($e.SourceIdentifier -eq 'hold_stop') { $tipo = 'stop' }
                $seq++
                $o = [ordered]@{
                    seq = $seq; tipo = $tipo; pid = [int64]$n.ProcessID; ppid = [int64]$n.ParentProcessID
                    imagen = [string]$n.ProcessName; ts = (Unix $n.TIME_CREATED); ft = [string]$n.TIME_CREATED
                    sesion = [int64]$n.SessionID; ts_escrito = (Ahora)
                }
                if ($tipo -eq 'stop') { $o.exit_status = [int64]$n.ExitStatus }
                Escribir $o
            } catch {
                $errores++
                Escribir ([ordered]@{ tipo = 'error'; ts = (Ahora); mensaje = [string]$_ })
            } finally {
                Remove-Event -EventIdentifier $e.EventIdentifier -ErrorAction SilentlyContinue
            }
        }
        if (((Ahora) - $ultimoLatido) -ge 2) {
            Escribir ([ordered]@{ tipo = 'latido'; ts = (Ahora); eventos = $seq; errores = $errores })
            $ultimoLatido = Ahora
        }
    }
} catch {
    $errores++
    Escribir ([ordered]@{ tipo = 'error'; ts = (Ahora); mensaje = [string]$_ })
} finally {
    Unregister-Event -SourceIdentifier hold_start -ErrorAction SilentlyContinue
    Unregister-Event -SourceIdentifier hold_stop -ErrorAction SilentlyContinue
    Escribir ([ordered]@{ tipo = 'fin'; ts = (Ahora); eventos = $seq; errores = $errores })
    $w.Close()
}
