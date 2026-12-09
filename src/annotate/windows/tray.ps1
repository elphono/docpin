<#
    annotate tray icon: Windows PowerShell 5.1, WinForms NotifyIcon.

    Derived from remarkable-sync's rmpapier/windows/plateau.ps1, reduced to
    what this tool needs: one icon whose colour and tooltip say what the
    daemon holds (a count, from /api/docs), a left click that opens the index
    page, and a context menu of ONE entry, "Restart daemon", which runs
    `systemctl --user restart <unit>` through wsl.exe (a restart also starts a
    stopped unit: it is the start gesture too).

    The menu lists no document (decision of 2026-12-09: the list grew too
    long, too fast). Every per-document control, the folders and the rescan
    live on the index page, a left click away. A test of the repository checks
    that the menu offers nothing else.

    IT TALKS TO THE DAEMON OVER HTTP ONLY (WSL2 relays the loopback). The single
    exception is the daemon control, which has to reach systemd inside WSL.

    NO PATH, NO DISTRIBUTION, NO PORT IS WRITTEN HERE: they arrive as
    parameters computed by `annotate tray` from the environment. A test of
    the repository checks it.

    ASCII ONLY. A .ps1 without BOM is read by PowerShell 5.1 in the ANSI code
    page of the machine: one em dash in a comment was enough to break the
    parsing of plateau.ps1 (measured 2026-09-17). A test checks it.

    -Once prints the daemon address, the icon state and the menu entry, then
    exits (1 when the daemon is unreachable): the one thing a session without
    a screen can prove of this script.
#>
param(
    [Parameter(Mandatory = $true)][int]$Port,
    [string]$Distro = '',
    [string]$LinuxHome = '',
    [string]$Unit = '',
    [switch]$Once
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
# Windows PowerShell writes stdout in the OEM code page; a refusal of the
# daemon may carry any character. Measured in remarkable-sync: without this,
# -Once was undecodable.
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
# Only the loopback is ever called: no system proxy may intercept it.
[System.Net.WebRequest]::DefaultWebProxy = New-Object System.Net.WebProxy

# 127.0.0.1, NEVER localhost: with WSL networkingMode=mirrored, Windows
# tries localhost as ::1 first, which never reaches a socket bound to
# 127.0.0.1 in WSL (measured 2026-10-05: 22 ms against a 6 s timeout).
$BaseUrl = "http://127.0.0.1:$Port"
$ApiHeaders = @{ 'X-Annotate' = 'tray' }
$RefreshMs = 10000
# The one entry of the menu, printed as is by -Once.
$RestartLabel = 'Restart daemon'

function Invoke-Api {
    <# Calls the daemon. Returns @{ Ok; Data; Error } and never throws:
       a refusal has a text, and the text is what the user needs. #>
    param([string]$Method, [string]$Path)
    try {
        $data = Invoke-RestMethod -Uri ($BaseUrl + $Path) -Method $Method `
            -Headers $ApiHeaders -TimeoutSec 15 -UseBasicParsing
        return @{ Ok = $true; Data = $data; Error = '' }
    }
    catch {
        $text = $_.Exception.Message
        if ($_.ErrorDetails -and $_.ErrorDetails.Message) {
            try { $text = ($_.ErrorDetails.Message | ConvertFrom-Json).error }
            catch { $text = $_.ErrorDetails.Message }
        }
        return @{ Ok = $false; Data = $null; Error = [string]$text }
    }
}

function Get-Docs {
    <# Always returns @{ Ok; Docs (array, maybe empty); Error }. #>
    $r = Invoke-Api -Method 'GET' -Path '/api/docs'
    if (-not $r.Ok) { return @{ Ok = $false; Docs = @(); Error = $r.Error } }
    $docs = @()
    if ($r.Data.PSObject.Properties.Name -contains 'docs' -and $r.Data.docs) {
        $docs = @($r.Data.docs)
    }
    return @{ Ok = $true; Docs = $docs; Error = '' }
}

function Get-Summary {
    <# One state for the icon: down, running (notes handed to a session that
       has not rewritten the document yet), pending, idle. #>
    param($State)
    if (-not $State.Ok) { return @{ Kind = 'down'; Text = 'annotate: daemon unreachable' } }
    $running = @($State.Docs | Where-Object { $_.status -eq 'delivered' }).Count
    $pending = 0
    foreach ($d in $State.Docs) { $pending += [int]$d.pending }
    $count = @($State.Docs).Count
    if ($running -gt 0) { return @{ Kind = 'running'; Text = "annotate: $running document(s) with a session on them" } }
    if ($pending -gt 0) { return @{ Kind = 'pending'; Text = "annotate: $pending note(s) to send" } }
    return @{ Kind = 'idle'; Text = "annotate: $count document(s)" }
}

if ($Once) {
    $state = Get-Docs
    if (-not $state.Ok) {
        Write-Output "daemon unreachable at $BaseUrl : $($state.Error)"
        exit 1
    }
    $summary = Get-Summary $state
    Write-Output "daemon at $BaseUrl"
    Write-Output ('icon: ' + $summary.Kind + ' (' + $summary.Text + ')')
    Write-Output ('menu: ' + $RestartLabel)
    exit 0
}

Add-Type -MemberDefinition @'
[DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
[DllImport("user32.dll")] public static extern bool DestroyIcon(System.IntPtr handle);
'@ -Name Native -Namespace AnnotateTray
# Before any window, or the text is drawn at 96 dpi and stretched (blurry).
[void][AnnotateTray.Native]::SetProcessDPIAware()
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$Colours = @{
    down    = [System.Drawing.Color]::FromArgb(148, 163, 184)
    idle    = [System.Drawing.Color]::FromArgb(22, 163, 74)
    pending = [System.Drawing.Color]::FromArgb(234, 88, 12)
    running = [System.Drawing.Color]::FromArgb(37, 99, 235)
}
# One icon per kind, built once. Icon::FromHandle does not own the HICON
# GetHicon() allocates: rebuilding it at every tick leaks GDI handles until
# the process dies (measured in plateau.ps1: about a day and a half).
$IconCache = @{}

function Get-KindIcon {
    param([string]$Kind)
    if ($IconCache.ContainsKey($Kind)) { return $IconCache[$Kind] }
    $side = [System.Windows.Forms.SystemInformation]::SmallIconSize.Width
    if ($side -lt 16) { $side = 16 }
    $bmp = New-Object System.Drawing.Bitmap $side, $side
    $g = [System.Drawing.Graphics]::FromImage($bmp)
    $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
    $g.Clear([System.Drawing.Color]::Transparent)
    $brush = New-Object System.Drawing.SolidBrush $Colours[$Kind]
    $g.FillEllipse($brush, 1, 1, $side - 3, $side - 3)
    $pen = New-Object System.Drawing.Pen ([System.Drawing.Color]::White), ([Math]::Max(1, $side / 8))
    # A pin: a short white stroke, so the icon reads as "annotation".
    $g.DrawLine($pen, $side * 0.35, $side * 0.65, $side * 0.65, $side * 0.35)
    $pen.Dispose(); $brush.Dispose(); $g.Dispose()
    $icon = [System.Drawing.Icon]::FromHandle($bmp.GetHicon())
    $bmp.Dispose()
    $IconCache[$Kind] = $icon
    return $icon
}

$notify = New-Object System.Windows.Forms.NotifyIcon
$notify.Visible = $true
$menu = New-Object System.Windows.Forms.ContextMenuStrip
$notify.ContextMenuStrip = $menu

function Show-Failure {
    param([string]$Title, [string]$Text)
    # A failure goes to a dialog, never to a balloon: a balloon passes and
    # is missed, and a missed failure is a silent failure.
    [void][System.Windows.Forms.MessageBox]::Show($Text, $Title, 'OK', 'Warning')
}

function Show-Done {
    param([string]$Text)
    $notify.ShowBalloonTip(4000, 'annotate', $Text, 'Info')
}

function Update-Icon {
    $state = Get-Docs
    $summary = Get-Summary $state
    $notify.Icon = Get-KindIcon $summary.Kind
    $tip = $summary.Text
    if ($tip.Length -gt 63) { $tip = $tip.Substring(0, 63) }
    $notify.Text = $tip
}

function Invoke-Daemon {
    <# systemctl --user <verb> <unit>, inside WSL. Blocks at most 30 s: the
       daemon stops in under a second, the bound covers a cold wsl.exe. #>
    param([string]$Verb)
    if (-not $Distro -or -not $Unit -or -not $LinuxHome) {
        Show-Failure 'annotate' ('This icon was started without -Distro, -LinuxHome or -Unit: ' +
            'it cannot reach systemd. Run `annotate tray` again in WSL.')
        return
    }
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = 'wsl.exe'
    # The distribution is NOT quoted: wsl.exe does not strip quotes from -d
    # (measured in plateau.ps1: WSL_E_DISTRO_NOT_FOUND).
    $psi.Arguments = "-d $Distro --cd `"$LinuxHome`" -- /usr/bin/bash -lc `"systemctl --user $Verb $Unit`""
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true
    try { $proc = [System.Diagnostics.Process]::Start($psi) }
    catch { Show-Failure 'annotate' "wsl.exe could not start: $($_.Exception.Message)"; return }
    if (-not $proc.WaitForExit(30000)) {
        Show-Failure 'annotate' "systemctl --user $Verb did not answer within 30 s."
        return
    }
    # wsl.exe writes its OWN diagnostics in UTF-16LE: drop the NULs.
    $said = ($proc.StandardOutput.ReadToEnd() + "`n" + $proc.StandardError.ReadToEnd()).Replace([string][char]0, '').Trim()
    if ($proc.ExitCode -eq 0) { Show-Done "daemon: $Verb accepted by systemd." }
    else { Show-Failure 'annotate' "systemctl --user $Verb $Unit exited $($proc.ExitCode):`n$said" }
    Start-Sleep -Milliseconds 800
    Update-Icon
}

# Built once: the menu holds the same entry whatever the daemon holds, and
# the timer recolours the icon.
$restart = New-Object System.Windows.Forms.ToolStripMenuItem $RestartLabel
$restart.add_Click({ Invoke-Daemon -Verb 'restart' })
[void]$menu.Items.Add($restart)
$notify.add_MouseClick({ param($sender, $e)
        if ($e.Button -eq [System.Windows.Forms.MouseButtons]::Left) {
            Start-Process ($BaseUrl + '/')
        } })

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = $RefreshMs
$timer.add_Tick({ Update-Icon })
Update-Icon
$timer.Start()
[System.Windows.Forms.Application]::Run()