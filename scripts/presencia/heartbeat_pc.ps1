# heartbeat_pc.ps1 - Latido de presencia Fase 1 (2026-12-28).
# Reporta idle/mouse/audio/ventana cada 60s a /api/domotica/heartbeat.
# Slim: sin SendKeys (contaminaba idle), sin BD, sin Claude. Lee `comando`
# pero solo lo registra (Fase 2 lo ejecuta). Tarea: TucTuc-Presencia (logon).
param([string]$Token = 'tuctuc-hb-2026', [string]$Base = 'https://admin.tuc-tuc.co')

$HB_CADA = 60
$LOG = Join-Path $env:TEMP 'presencia_hb.log'
$MEDIA = @('chrome','msedge','firefox','spotify','vlc','wmplayer','groove',
           'mpc-hc','mpc-be','itunes','winamp','potplayer','mpv','obs64','obs32')
$lastX = -1; $lastY = -1

Add-Type @"
using System; using System.Runtime.InteropServices; using System.Text;
public class HbIdle {
    [DllImport("user32.dll")] public static extern bool GetLastInputInfo(ref LASTINPUTINFO p);
    [StructLayout(LayoutKind.Sequential)] public struct LASTINPUTINFO { public uint cbSize; public uint dwTime; }
}
public class HbCursor {
    [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X; public int Y; }
    [DllImport("user32.dll")] public static extern bool GetCursorPos(out POINT p);
}
public class HbFocus {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern int GetWindowText(IntPtr h, StringBuilder t, int n);
    public static string Titulo() {
        IntPtr h = GetForegroundWindow();
        if (h == IntPtr.Zero) return "";
        StringBuilder sb = new StringBuilder(128);
        GetWindowText(h, sb, 128);
        return sb.ToString();
    }
}
"@

function Write-Log($m) {
    try {
        $f = Get-Item $LOG -ErrorAction SilentlyContinue
        if ($f -and $f.Length -gt 200KB) { Remove-Item $LOG -Force }
        Add-Content -Path $LOG -Value "[$(Get-Date -Format 'HH:mm:ss')] $m" -Encoding UTF8
    } catch {}
}

function Get-IdleSec {
    $l = New-Object HbIdle+LASTINPUTINFO
    $l.cbSize = [Runtime.InteropServices.Marshal]::SizeOf($l)
    [HbIdle]::GetLastInputInfo([ref]$l) | Out-Null
    $ms = [Environment]::TickCount - [int]$l.dwTime
    if ($ms -lt 0) { $ms = 0 }
    return [int]($ms / 1000)
}

Write-Log 'inicio presencia (60s)'
while ($true) {
    try {
        $idle = Get-IdleSec
        $p = New-Object HbCursor+POINT
        [HbCursor]::GetCursorPos([ref]$p) | Out-Null
        $mouse = if ($script:lastX -eq -1 -or $p.X -ne $script:lastX -or $p.Y -ne $script:lastY) { 1 } else { 0 }
        $script:lastX = $p.X; $script:lastY = $p.Y
        $audio = 0
        $hit = Get-Process -ErrorAction SilentlyContinue | Where-Object { $MEDIA -contains $_.Name.ToLower() -and $_.CPU -gt 0.3 }
        if ($hit) { $audio = 1 }
        $ven = [HbFocus]::Titulo()
        if ($ven.Length -gt 60) { $ven = $ven.Substring(0, 60) }
        $enc = [Uri]::EscapeDataString($ven)
        $uri = "$Base/api/domotica/heartbeat?token=$Token&idle=$idle&mouse=$mouse&audio=$audio&ventana=$enc"
        $r = Invoke-RestMethod -Uri $uri -Method GET -TimeoutSec 15 -ErrorAction Stop
        Write-Log "hb idle=${idle}s mouse=$mouse audio=$audio activo=$($r.activo) trans=$($r.transicion) cmd=$($r.comando)"
    } catch {
        Write-Log "hb error: $_"
    }
    Start-Sleep -Seconds $HB_CADA
}
