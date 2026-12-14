param(
    [Parameter(Position=0, Mandatory=$true)]
    [string]$mp3,
    [switch]$deleteAfter,
    [switch]$NoGap
)

if (-not (Test-Path $mp3)) { exit 0 }

$gapSec = 10
$mutexName = 'Local\TucTucVoz'
$stopMark = Join-Path $env:TEMP 'muse_voz_stop.mark'
# Higiene: candado de directorio de la versión vieja (tenía carrera, ya no se usa)
Remove-Item -Path (Join-Path $env:TEMP "tuctuc_voz_playing.lock") -Force -Recurse -ErrorAction SilentlyContinue

# Turno de audio entre terminales: mutex de sesión (atómico; se libera solo si muere el dueño)
$turnoMadre = ($env:MUSE_VOZ_TURNO -eq '1')
$mutex = [System.Threading.Mutex]::new($false, $mutexName)
$adquirido = $false
if ($turnoMadre) {
    $adquirido = $true
} else {
    try {
        $adquirido = $mutex.WaitOne(300000)
    } catch [System.Threading.AbandonedMutexException] {
        $adquirido = $true
    }
}
if (-not $adquirido) {
    Write-Warning "muse_voz: turno de audio ocupado 5 min, reproduzco de todos modos"
}

try {
    $played = $false
    try {
        $wmp = New-Object -ComObject WMPlayer.OCX
        $wmp.settings.volume = 100
        $wmp.URL = $mp3
        $wmp.controls.play()
        Start-Sleep -Milliseconds 300
        $timeout = 0
        while ($wmp.playState -ne 3 -and $timeout -lt 25) {
            Start-Sleep -Milliseconds 100
            $timeout++
        }
        $played = ($wmp.playState -eq 3)
        while ($wmp.playState -eq 3) {
            if (Test-Path $stopMark) {
                try { $wmp.controls.stop() } catch { }
                Remove-Item $stopMark -Force -ErrorAction SilentlyContinue
                Write-Output 'muse_voz: detenido'
                break
            }
            Start-Sleep -Milliseconds 150
        }
        $wmp.close()
        [System.Runtime.InteropServices.Marshal]::ReleaseComObject($wmp) | Out-Null
    } catch {
        $played = $false
    }

    if (-not $played) {
        Add-Type -AssemblyName presentationCore
        $m = New-Object System.Windows.Media.MediaPlayer
        $m.Volume = 1
        $m.Open($mp3)
        $m.Play()
        Start-Sleep -Milliseconds 500
        $n = 0
        while (-not $m.NaturalDuration.HasTimeSpan -and $n -lt 25) {
            Start-Sleep -Milliseconds 150
            $n++
        }
        if ($m.NaturalDuration.HasTimeSpan) {
            $finVoz = (Get-Date).AddSeconds($m.NaturalDuration.TimeSpan.TotalSeconds + 0.3)
            while ((Get-Date) -lt $finVoz) {
                if (Test-Path $stopMark) {
                    try { $m.Stop() } catch { }
                    Remove-Item $stopMark -Force -ErrorAction SilentlyContinue
                    Write-Output 'muse_voz: detenido'
                    break
                }
                Start-Sleep -Milliseconds 150
            }
        }
        $m.Close()
    }
    # Gap 10s SOLO si otra terminal hablo hace <10s (turnos entre terminales;
    # misma terminal, o solo en tablero, = sin pausa). La marca la escribe
    # cada mensaje final al terminar su audio (ticks UTC + dueno MUSE_TAG).
    if (-not $NoGap) {
        $ultimoMark = Join-Path $env:TEMP 'muse_voz_ultimo.mark'
        $miTag = if ($env:MUSE_TAG) { $env:MUSE_TAG } else { 'desconocido' }
        $otroReciente = $false
        try {
            $m = (Get-Content $ultimoMark -ErrorAction Stop).Split("`n")
            $t0 = [long]($m[0].Trim())
            $dueno = if ($m.Count -gt 1) { $m[1].Trim() } else { '' }
            $hace = ([DateTime]::UtcNow.Ticks - $t0) / 10000000
            $otroReciente = ($hace -ge 0 -and $hace -lt $gapSec -and $dueno -ne '' -and $dueno -ne $miTag)
        } catch { $otroReciente = $false }
        if ($otroReciente) { Start-Sleep -Seconds $gapSec }
        Set-Content -Path $ultimoMark -Value ([string][DateTime]::UtcNow.Ticks + "`n" + $miTag) -Encoding Ascii -ErrorAction SilentlyContinue
    }
} finally {
    if ($adquirido -and -not $turnoMadre) {
        try { $mutex.ReleaseMutex() } catch { }
    }
    try { $mutex.Dispose() } catch { }
    if ($deleteAfter -and (Test-Path $mp3)) {
        Remove-Item $mp3 -Force -ErrorAction SilentlyContinue
    }
}
