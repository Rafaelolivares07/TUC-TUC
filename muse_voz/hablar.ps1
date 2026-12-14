param(
    [Parameter(Position=0, Mandatory=$true)]
    [string]$txt,
    [Parameter(Position=1)]
    [string]$voz = 'es-CO-SalomeNeural',
    [Parameter(Position=2)]
    [string]$vol = '+50%'
)
# Voz de Muse por partes con pipeline: sintetiza TODAS las frases en paralelo
# y suena cada una apenas sale (la N+1 ya va lista mientras suena la N).
# Turno a nivel MENSAJE (mutex aqui; hijas lo saltan con MUSE_VOZ_TURNO=1).
# Gap 10s solo tras la ultima (ver reproducir.ps1: solo si otro hablo hace <10s).
# Interrumpible: crear $env:TEMP\muse_voz_stop.mark corta entre partes.
$mutexName = 'Local\TucTucVoz'
$stopMark = Join-Path $env:TEMP 'muse_voz_stop.mark'
Remove-Item $stopMark -Force -ErrorAction SilentlyContinue
$raw = [System.IO.File]::ReadAllText($txt, [System.Text.UTF8Encoding]::new($false))
$partes = @($raw -split '(?<=[.!?;])\s+|\r?\n' | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne '' })
if ($partes.Count -eq 0) { exit 0 }
$base = Join-Path $env:TEMP ("muse_voz_{0}_{1}" -f $PID, [DateTime]::Now.Ticks)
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
# Un solo player para las intermedias (crear uno por frase = ~7s c/u).
$playerVoz = New-Object -ComObject WMPlayer.OCX
$playerVoz.settings.volume = 100
function Sonar-Parte([string]$f) {
    $playerVoz.URL = [Uri]([System.IO.Path]::GetFullPath($f)).AbsoluteUri
    $t0p = Get-Date
    $sonando = $false
    while (((Get-Date) - $t0p).TotalSeconds -lt 20) {
        try { if ($playerVoz.playState -eq 3) { $sonando = $true; break } } catch { }
        Start-Sleep -Milliseconds 250
    }
    if (-not $sonando) { return }
    $d = 0
    try { $d = [double]$playerVoz.currentMedia.duration } catch { $d = 0 }
    if ($d -gt 0) { Start-Sleep -Seconds ($d + 0.3) }
}
$jobs = @()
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
    $repro = Join-Path $raiz 'reproducir.ps1'
    for ($i = 0; $i -lt $partes.Count; $i++) {
        $ptxt = ('{0}_p{1}.txt' -f $base, $i)
        [System.IO.File]::WriteAllText($ptxt, $partes[$i], [System.Text.UTF8Encoding]::new($false))
        $mp3j = ('{0}_p{1}.mp3' -f $base, $i)
        $jobs += Start-Job -ScriptBlock {
            param($pyJ, $synthJ, $txtJ, $mp3J, $vozJ, $volJ)
            $env:MUSE_VOZ_TURNO = '1'
            & $pyJ $synthJ $txtJ $mp3J $vozJ $volJ
        } -ArgumentList $py, $synth, $ptxt, $mp3j, $voz, $vol
    }
    Marca 'jobs'
    for ($i = 0; $i -lt $partes.Count; $i++) {
        if (Test-Path $stopMark) { Write-Output 'muse_voz: detenido'; break }
        $mp3 = ('{0}_p{1}.mp3' -f $base, $i)
        $ptxt = ('{0}_p{1}.txt' -f $base, $i)
        try {
            Receive-Job -Job $jobs[$i] -Wait -AutoRemoveJob | Out-Null
            if (Test-Path $stopMark) { Write-Output 'muse_voz: detenido'; break }
            if (-not (Test-Path $mp3)) {
                & $py $synth $ptxt $mp3 $voz $vol
                if (-not (Test-Path $mp3)) { exit 1 }
            }
            # Intermedias por player compartido (rapido); ultima por repro
            # (reusa logica de gap/marca ya probada).
            if ($i -eq $partes.Count - 1) {
                . $repro $mp3
            } else {
                Sonar-Parte $mp3
            }
            Marca ("sono-" + $i)
        } finally {
            Remove-Item $mp3 -Force -ErrorAction SilentlyContinue
            Remove-Item $ptxt -Force -ErrorAction SilentlyContinue
        }
    }
} finally {
    foreach ($j in $jobs) {
        try { Stop-Job -Job $j -ErrorAction SilentlyContinue; Remove-Job -Job $j -Force -ErrorAction SilentlyContinue } catch { }
    }
    Remove-Item ($base + '_p*') -Force -ErrorAction SilentlyContinue
    Remove-Item Env:MUSE_VOZ_TURNO -ErrorAction SilentlyContinue
    if ($adqVoz) {
        try { $mtxVoz.ReleaseMutex() } catch { }
    }
    try { $mtxVoz.Dispose() } catch { }
}
