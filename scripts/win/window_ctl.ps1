[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('query', 'resize')]
    [string]$Action,

    [Parameter(Mandatory = $false)]
    [string]$ProcessName = '',

    [Parameter(Mandatory = $false)]
    [int]$Width = 1366,

    [Parameter(Mandatory = $false)]
    [int]$Height = 768
)

$ErrorActionPreference = 'Stop'

Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Text;

public static class IgpuForgeWin32 {
    [StructLayout(LayoutKind.Sequential)]
    public struct RECT {
        public int Left;
        public int Top;
        public int Right;
        public int Bottom;
    }

    [DllImport("user32.dll")]
    public static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    public static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);

    [DllImport("user32.dll")]
    public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    public static extern bool GetClientRect(IntPtr hWnd, out RECT lpRect);

    [DllImport("user32.dll")]
    public static extern int GetWindowLong(IntPtr hWnd, int nIndex);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    public static extern bool AdjustWindowRectEx(ref RECT lpRect, uint dwStyle, bool bMenu, uint dwExStyle);

    [DllImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);
}
"@

function Get-WindowMetadata {
    param([IntPtr]$Hwnd)
    $sb = New-Object System.Text.StringBuilder 512
    [void][IgpuForgeWin32]::GetWindowText($Hwnd, $sb, $sb.Capacity)
    $pidOut = [uint32]0
    [void][IgpuForgeWin32]::GetWindowThreadProcessId($Hwnd, [ref]$pidOut)

    $procName = ''
    try {
        $p = Get-Process -Id $pidOut -ErrorAction SilentlyContinue
        if ($null -ne $p) { $procName = $p.ProcessName }
    } catch {}

    $wRect = New-Object IgpuForgeWin32+RECT
    $cRect = New-Object IgpuForgeWin32+RECT
    [void][IgpuForgeWin32]::GetWindowRect($Hwnd, [ref]$wRect)
    [void][IgpuForgeWin32]::GetClientRect($Hwnd, [ref]$cRect)

    return [ordered]@{
        hwnd          = $Hwnd.ToInt64()
        pid           = [int]$pidOut
        process_name  = $procName
        title         = $sb.ToString()
        window_width  = ($wRect.Right - $wRect.Left)
        window_height = ($wRect.Bottom - $wRect.Top)
        client_width  = ($cRect.Right - $cRect.Left)
        client_height = ($cRect.Bottom - $cRect.Top)
        left          = $wRect.Left
        top           = $wRect.Top
    }
}

function Find-TargetHwnd {
    param([string]$ProcFilter)
    if ([string]::IsNullOrWhiteSpace($ProcFilter)) {
        return [IgpuForgeWin32]::GetForegroundWindow()
    }
    $clean = $ProcFilter -replace '\.exe$', ''
    $procs = @(Get-Process -Name $clean -ErrorAction SilentlyContinue)
    foreach ($p in $procs) {
        if ($p.MainWindowHandle -ne [IntPtr]::Zero) {
            return $p.MainWindowHandle
        }
    }
    return [IntPtr]::Zero
}

try {
    $hwnd = Find-TargetHwnd -ProcFilter $ProcessName
    if ($hwnd -eq [IntPtr]::Zero) {
        $notFound = [ordered]@{
            ok     = $false
            action = $Action
            error  = 'No se encontro ventana objetivo visible.'
        }
        $notFound | ConvertTo-Json -Depth 4
        exit 0
    }

    if ($Action -eq 'query') {
        $meta = Get-WindowMetadata -Hwnd $hwnd
        $out = [ordered]@{
            ok     = $true
            action = 'query'
            window = $meta
        }
        $out | ConvertTo-Json -Depth 5
        exit 0
    }

    if ($Action -eq 'resize') {
        $before = Get-WindowMetadata -Hwnd $hwnd
        $GWL_STYLE = -16
        $GWL_EXSTYLE = -20
        $SWP_NOMOVE = [uint32]0x0002
        $SWP_NOZORDER = [uint32]0x0004
        $SWP_NOACTIVATE = [uint32]0x0010

        $style = [uint32]([IgpuForgeWin32]::GetWindowLong($hwnd, $GWL_STYLE))
        $exStyle = [uint32]([IgpuForgeWin32]::GetWindowLong($hwnd, $GWL_EXSTYLE))

        $rect = New-Object IgpuForgeWin32+RECT
        $rect.Left = 0
        $rect.Top = 0
        $rect.Right = $Width
        $rect.Bottom = $Height
        [void][IgpuForgeWin32]::AdjustWindowRectEx([ref]$rect, $style, $false, $exStyle)

        $newW = $rect.Right - $rect.Left
        $newH = $rect.Bottom - $rect.Top
        $okPos = [IgpuForgeWin32]::SetWindowPos($hwnd, [IntPtr]::Zero, 0, 0, $newW, $newH, ($SWP_NOMOVE -bor $SWP_NOZORDER -bor $SWP_NOACTIVATE))
        $after = Get-WindowMetadata -Hwnd $hwnd

        $out = [ordered]@{
            ok     = [bool]$okPos
            action = 'resize'
            before = $before
            after  = $after
        }
        $out | ConvertTo-Json -Depth 5
        exit 0
    }
} catch {
    $errObj = [ordered]@{
        ok     = $false
        action = $Action
        error  = $_.Exception.Message
    }
    $errObj | ConvertTo-Json -Depth 4
    exit 1
}
