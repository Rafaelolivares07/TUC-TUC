param(
    [Parameter(Position=0, Mandatory=$true)]
    [string]$txt,
    [Parameter(Position=1)]
    [string]$voz = 'es-CO-SalomeNeural',
    [Parameter(Position=2)]
    [string]$vol = '+50%'
)
# Voz de Muse por partes: parte en frases y suena cada una apenas sale.
# Turno a nivel MENSAJE (mutex aqui; hijas lo saltan con MUSE_VOZ_TURNO=1):
# nadie intercala otro mensaje entre frases. Gap 15s solo tras la ultima.
# Interrumpible: crear $env:TEMP\muse_voz_stop.mark corta entre partes.
$mutexName = 'Local\TucTucVoz'
$stopMark = Join-Path $env:TEMP 'muse_voz_stop.mark'
Remove-Item $stopMark -Force -ErrorAction SilentlyContinue
$raw = [System.IO.File]::ReadAllText($txt, [System.Text.UTF8Encoding]::new($false))
$partes = @($raw -split '(?<=[.!?;])\s+|\r?\n' | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne '' })
if ($partes.Count -eq 0) { exit 0 }
$base = Join-Path $env:TEMP ("muse_voz_{0}_{1}" -f $PID, [DateTime]::Now.Ticks)
$mutex = [System.Threading.Mutex]::new($false, $mutexName)
$adquirido = $false
try {
    $adquirido = $mutex.WaitOne(300000)
} catch [System.Threading.AbandonedMutexException] {
    $adquirido = $true
}
if (-not $adquirido) {
    Write-Warning 'muse_voz: turno de audio ocupado 5 min, hablo de todos modos'
}
$env:MUSE_VOZ_TURNO = '1'
try {
    for ($i = 0; $i -lt $partes.Count; $i++) {
        if (Test-Path $stopMark) { Write-Output 'muse_voz: detenido'; break }
        $ptxt = ('{0}_p{1}.txt' -f $base, $i)
        $mp3 = ('{0}_p{1}.mp3' -f $base, $i)
        try {
            [System.IO.File]::WriteAllText($ptxt, $partes[$i], [System.Text.UTF8Encoding]::new($false))
            & C:\Tools\Python313\python.exe (Join-Path $PSScriptRoot 'habla_edge.py') $ptxt $mp3 $voz $vol
            if (Test-Path $stopMark) { Write-Output 'muse_voz: detenido'; break }
            if (-not (Test-Path $mp3)) { exit 1 }
            if ($i -eq $partes.Count - 1) {
                & (Join-Path $PSScriptRoot 'reproducir.ps1') $mp3
            } else {
                & (Join-Path $PSScriptRoot 'reproducir.ps1') $mp3 -NoGap
            }
        } finally {
            Remove-Item $mp3 -Force -ErrorAction SilentlyContinue
            Remove-Item $ptxt -Force -ErrorAction SilentlyContinue
        }
    }
} finally {
    Remove-Item Env:MUSE_VOZ_TURNO -ErrorAction SilentlyContinue
    if ($adquirido) {
        try { $mutex.ReleaseMutex() } catch { }
    }
    try { $mutex.Dispose() } catch { }
}
