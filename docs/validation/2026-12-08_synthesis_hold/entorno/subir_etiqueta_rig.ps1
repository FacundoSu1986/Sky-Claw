<#
Cambio de ENTORNO autorizado por el operador (08/12): la etiqueta de integridad Low del rig de Synthesis pasa a Medium.
Solo dentro de G:\SkyClaw_R0_Rig_G\synthesis_20261205. Carpetas, no archivos; NO entra en puntos de reparse.
Pone Medium explícito en la raíz del rig y en cada carpeta que tenga una etiqueta Low EXPLÍCITA (no heredada).
Deja el antes/después en entorno\etiquetas.log del paquete.
#>
$ErrorActionPreference = 'Continue'
$rig = 'G:\SkyClaw_R0_Rig_G\synthesis_20261205'
$log = Join-Path $PSScriptRoot 'etiquetas.log'
function L($t) { Add-Content -Encoding utf8 -LiteralPath $log -Value $t }
L "== inicio $(Get-Date -Format o) elevado=$(([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator))"
function Etiqueta($p) { ((icacls $p 2>$null | Select-String -Pattern 'Mandatory Label') -join ' ').Trim() }
$objetivos = New-Object System.Collections.Generic.List[string]
$objetivos.Add($rig)
$pila = New-Object System.Collections.Generic.Stack[string]
$pila.Push($rig)
while ($pila.Count -gt 0) {
    $d = $pila.Pop()
    foreach ($h in (Get-ChildItem -LiteralPath $d -Directory -Force -ErrorAction SilentlyContinue)) {
        if ($h.Attributes -band [IO.FileAttributes]::ReparsePoint) { L "SALTEADO (reparse): $($h.FullName)"; continue }
        $e = Etiqueta $h.FullName
        if ($e -match 'Low Mandatory Level' -and $e -notmatch '\(I\)') { $objetivos.Add($h.FullName) }
        $pila.Push($h.FullName)
    }
}
L "carpetas a cambiar: $($objetivos.Count)"
foreach ($p in $objetivos) {
    $antes = Etiqueta $p
    $out = icacls $p /setintegritylevel '(OI)(CI)M' 2>&1
    L "$p | antes: $antes | rc=$LASTEXITCODE | despues: $(Etiqueta $p)"
}
L "== fin $(Get-Date -Format o)"
