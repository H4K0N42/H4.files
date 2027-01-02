# Shuts the VM down once nobody has used it for a while. Only a process inside a session can see its
# windows, so one runs in every session and touches a file while nothing happens there. The one running
# as SYSTEM decides, and treats a session without such a file as busy.
param([int]$Minutes = 15)

if ((Get-CimInstance Win32_ComputerSystem).Manufacturer -ne 'QEMU') { exit }

$system = [Security.Principal.WindowsIdentity]::GetCurrent().IsSystem
$own = [Diagnostics.Process]::GetCurrentProcess().SessionId
Add-Type -Namespace WindowsVm -Name Session -MemberDefinition @'
[DllImport("wtsapi32.dll")]
static extern bool WTSQuerySessionInformationW(IntPtr server, int session, int info, out IntPtr buffer, out int size);
[DllImport("wtsapi32.dll")]
static extern void WTSFreeMemory(IntPtr buffer);
[DllImport("kernel32.dll")]
static extern int WTSGetActiveConsoleSessionId();
[StructLayout(LayoutKind.Sequential)]
struct LastInput { public int Size; public uint Time; }
[DllImport("user32.dll")]
static extern bool GetLastInputInfo(ref LastInput input);

public static bool Disconnected() {
    IntPtr buffer; int size;
    if (!WTSQuerySessionInformationW(IntPtr.Zero, -1, 8, out buffer, out size)) return false;
    int state = Marshal.ReadInt32(buffer);
    WTSFreeMemory(buffer);
    return state == 4;
}
public static bool OnConsole(int session) { return WTSGetActiveConsoleSessionId() == session; }
public static uint SecondsWithoutInput() {
    var input = new LastInput { Size = 8 };
    return GetLastInputInfo(ref input) ? ((uint)Environment.TickCount - input.Time) / 1000 : 0;
}
'@

function Test-Busy {
    if ($system) {
        # Linux keeps the top folder of the share open all the time.
        if (Get-SmbOpenFile | Where-Object { -not (Test-Path -LiteralPath $_.Path -PathType Container) }) { return $true }
        $sessions = (Get-Process explorer, rdpinit -ErrorAction SilentlyContinue).SessionId | Select-Object -Unique
        return [bool]($sessions | Where-Object {
                $file = Get-Item "$PSScriptRoot\idle-$_" -ErrorAction SilentlyContinue
                -not $file -or $file.LastWriteTime -lt (Get-Date).AddMinutes(-3)
            })
    }
    # The screen of the VM is always connected, even if nobody looks at it.
    if ([WindowsVm.Session]::OnConsole($own)) {
        if ([WindowsVm.Session]::SecondsWithoutInput() -lt 90) { return $true }
    } elseif (-not [WindowsVm.Session]::Disconnected()) { return $true }
    # These two always have an invisible window with a title.
    [bool](Get-Process | Where-Object { $_.SessionId -eq $own -and $_.MainWindowTitle -and $_.Name -notin 'TextInputHost', 'rdpinit' })
}

$idle = 0
while ($true) {
    Start-Sleep 60
    $busy = Test-Busy
    if (-not $system) {
        if (-not $busy) { Set-Content "$PSScriptRoot\idle-$own" '' }
        continue
    }
    if ($busy) { $idle = 0 } else { $idle++ }
    if ($idle -ge $Minutes) {
        # Without /f, Windows ignores this in a disconnected session.
        shutdown /s /f /t 0
        $idle = 0
    }
}
