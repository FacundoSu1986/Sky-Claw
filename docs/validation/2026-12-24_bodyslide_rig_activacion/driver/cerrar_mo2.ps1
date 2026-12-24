# Caso AC-5. Se corre ANTES de tocar "Guardar y forjar": espera a que aparezca BodySlide y ahi cierra MO2.
param([int]$EsperaMaximaSegundos = 300)
$limite = (Get-Date).AddSeconds($EsperaMaximaSegundos)
'Esperando a que Sky-Claw lance BodySlide...'
while (-not (Get-Process -Name BodySlide -ErrorAction SilentlyContinue)) {
    if ((Get-Date) -gt $limite) { 'BodySlide no aparecio: no se cerro nada.'; exit 1 }
    Start-Sleep -Milliseconds 50
}
$vistoBodySlide = Get-Date
Stop-Process -Name ModOrganizer -Force
$seguia = [bool](Get-Process -Name BodySlide -ErrorAction SilentlyContinue)
"BodySlide aparecio: $($vistoBodySlide.ToString('o'))"
"MO2 cerrado:        $((Get-Date).ToString('o'))"
"BodySlide seguia corriendo al cerrar MO2: $seguia  (si dice False, la corrida es invalida: repetir)"
