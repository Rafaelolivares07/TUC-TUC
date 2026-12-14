param(
    [Parameter(Position=0, Mandatory=$true)]
    [string]$txt,
    [Parameter(Position=1)]
    [string]$voz = 'es-CO-SalomeNeural',
    [Parameter(Position=2)]
    [string]$vol = '+50%'
)
# Voz de Muse corrida: una sola sintesis y un solo play (fluye sin pegues).
# Turno a nivel MENSAJE (mutex aqui; la hija lo salta con MUSE_VOZ_TURNO=1).
# Gap inter-terminal lo aplica reproducir (10s solo si otro hablo hace <10s).
# Interrumpible: crear $env:TEMP\muse_voz_stop.mark corta a mitad (o antes).
$mutexName = 'Local\TucTucVoz'
$stopMark = Join-Path $env:TEMP 'muse_voz_stop.mark'
Remove-Item $stopMark -Force -ErrorAction SilentlyContinue
$raw = [System.IO.File]::ReadAllText($txt, [System.Text.UTF8Encoding]::new($false)).Trim()
if ($raw -eq '') { exit 0 }
$mp3 = Join-Path $env:TEMP ("muse_voz_{0}_{1}.mp3" -f $PID, [DateTime]::Now.Ticks)
$mtxVoz = [System.Threading.Mutex]::new($false, $mutexName)
$adqVoz = $false
try {
    $adqVoz = $mtxVoz.WaitOne(300000)
} catch [System.Threading.AbandonedMutexException] {
    $adqVoz = $true
}
if (-not $adqVoz) {
    Write-Warning 'muse_voz: turno de audio ocupado 5 min, hablo de todos modos'
}
$env:MUSE_VOZ_TURNO = '1'
$tPh0 = Get-Date
function Marca($k) {
    if ($env:MUSE_VOZ_DEBUG -eq '1') {
        Write-Output ("VOZ-T {0} +{1}s" -f $k, [int]((Get-Date) - $tPh0).TotalSeconds)
    }
}
Marca 'ini'
try {
    $py = 'C:\Tools\Python313\python.exe'
    $raiz = Split-Path -Parent ([System.IO.Path]::GetFullPath($PSCommandPath))
    $synth = Join-Path $raiz 'habla_edge.py'
    & $py $synth $txt $mp3 $voz $vol
    if (-not (Test-Path $mp3)) {
        & $py $synth $txt $mp3 $voz $vol
        if (-not (Test-Path $mp3)) { exit 1 }
    }
    Marca 'synth'
    if (Test-Path $stopMark) { Write-Output 'muse_voz: detenido'; exit 0 }
    & (Join-Path $raiz 'reproducir.ps1') $mp3
    Marca 'sono'
} finally {
    Remove-Item $mp3 -Force -ErrorAction SilentlyContinue
    Remove-Item Env:MUSE_VOZ_TURNO -ErrorAction SilentlyContinue
    if ($adqVoz) {
        try { $mtxVoz.ReleaseMutex() } catch { }
    }
    try { $mtxVoz.Dispose() } catch { }
}
