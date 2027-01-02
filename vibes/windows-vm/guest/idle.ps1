# Shuts the VM down once nobody has used it for a while. Only a process inside a session can see its
# windows, so this runs there, and as SYSTEM for the time when nobody is signed in.
param([int]$Minutes = 15)

if ((Get-CimInstance Win32_ComputerSystem).Manufacturer -ne 'QEMU') { exit }

$system = [Security.Principal.WindowsIdentity]::GetCurrent().IsSystem
Add-Type -Namespace WindowsVm -Name Session -MemberDefinition @'
[DllImport("wtsapi32.dll")]
public static extern bool WTSQuerySessionInformationW(IntPtr server, int session, int info, out IntPtr buffer, out int size);
[DllImport("wtsapi32.dll")]
public static extern void WTSFreeMemory(IntPtr buffer);
'@

function Test-Connected {
    $buffer = [IntPtr]::Zero
    $size = 0
    if (-not [WindowsVm.Session]::WTSQuerySessionInformationW([IntPtr]::Zero, -1, 8, [ref]$buffer, [ref]$size)) { return $true }
    $state = [Runtime.InteropServices.Marshal]::ReadInt32($buffer)
    [WindowsVm.Session]::WTSFreeMemory($buffer)
    $state -ne 4
}

function Test-Busy {
    # Linux keeps the top folder of the share open all the time.
    if (Get-SmbOpenFile | Where-Object { -not (Test-Path -LiteralPath $_.Path -PathType Container) }) { return $true }
    if ($system) { return [bool](quser 2>$null) }
    if (Test-Connected) { return $true }
    # These two always have an invisible window with a title.
    [bool](Get-Process | Where-Object { $_.MainWindowTitle -and $_.Name -notin 'TextInputHost', 'rdpinit' })
}

$idle = 0
while ($true) {
    Start-Sleep 60
    if (Test-Busy) { $idle = 0 } else { $idle++ }
    if ($idle -ge $Minutes) {
        # Without /f, Windows ignores this in a disconnected session.
        shutdown /s /f /t 0
        $idle = 0
    }
}
