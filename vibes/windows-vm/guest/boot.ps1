# This Windows also boots directly on the PC. Access over the network without a password is only allowed
# inside the VM. The settings outlive a shutdown, so the block rule stays on until the next start
# directly on the PC has reverted them.
$ErrorActionPreference = 'Stop'
$vm = (Get-CimInstance Win32_ComputerSystem).Manufacturer -eq 'QEMU'
$control = 'HKLM:\SYSTEM\CurrentControlSet\Control'

if ($vm) {
    try {
        $cd = [IO.DriveInfo]::GetDrives() | Where-Object { $_.IsReady -and $_.VolumeLabel -eq 'WINDOWS-VM' } | Select-Object -First 1
        $changed = foreach ($name in 'idle.ps1', 'boot.ps1') {
            $new = "$($cd.RootDirectory)$name"
            $old = "$PSScriptRoot\$name"
            if ($cd -and (-not (Test-Path $old) -or (Get-FileHash $new).Hash -ne (Get-FileHash $old).Hash)) {
                Copy-Item $new $old -Force
                $name
            }
        }
    } catch { Write-Warning $_ }
    if ($changed -contains 'boot.ps1') {
        & $PSCommandPath
        exit
    }
}

# After a shutdown with fast startup the file system is not closed, and neither Linux nor the VM may touch it.
# Windows turns this back on by itself from time to time.
$policy = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\System'
if (-not (Test-Path $policy)) { New-Item $policy | Out-Null }
foreach ($key in $policy, "$control\Session Manager\Power") {
    Set-ItemProperty $key HiberbootEnabled 0 -Type DWord
}
foreach ($name in 'HibernateEnabled', 'HibernateEnabledDefault') {
    Set-ItemProperty "$control\Power" $name 0 -Type DWord
}
powercfg /hibernate off

# Without this, every program opened as a single window brings Steam, Discord and the like along.
foreach ($name in 'DisableLocalMachineRun', 'DisableCurrentUserRun') {
    Set-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\Explorer' $name ([int]$vm) -Type DWord
}

if ($vm) { Enable-NetFirewallRule -Name windows-vm-block }
Remove-NetFirewallRule -Name windows-vm-allow -ErrorAction SilentlyContinue

Set-ItemProperty "$control\Lsa" LimitBlankPasswordUse ([int](-not $vm)) -Type DWord
Set-ItemProperty "$control\Terminal Server" fDenyTSConnections ([int](-not $vm)) -Type DWord
Set-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System' LocalAccountTokenFilterPolicy ([int]$vm) -Type DWord

if ($vm) {
    # Windows signs in on its own screen at startup, and a program opened as a single window would then
    # ask whether to end that. So this happens before connections are allowed.
    if (((Get-Date) - (Get-CimInstance Win32_OperatingSystem).LastBootUpTime).TotalMinutes -lt 5) {
        for ($i = 0; $i -lt 150 -and -not ($desktop = Get-Process userinit, explorer -ErrorAction SilentlyContinue); $i++) { Start-Sleep -Milliseconds 200 }
        $desktop.SessionId | Select-Object -Unique | ForEach-Object { logoff $_ }
        for ($i = 0; $i -lt 75 -and (Get-Process userinit, explorer -ErrorAction SilentlyContinue); $i++) { Start-Sleep -Milliseconds 200 }
    }
    New-NetFirewallRule -PolicyStore ActiveStore -Name windows-vm-allow -DisplayName 'windows-vm allow' -Direction Inbound `
        -Protocol TCP -LocalPort 445, 3389 -RemoteAddress 192.168.122.1 -Profile Any -Action Allow | Out-Null
    if (-not (Get-SmbShare ssd -ErrorAction SilentlyContinue)) {
        New-SmbShare ssd "$env:SystemDrive\" -Temporary -FullAccess "$env:COMPUTERNAME\Hagen" | Out-Null
    }
    # conhost keeps the console window from flashing up.
    $action = New-ScheduledTaskAction -Execute conhost.exe -Argument "--headless powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$PSScriptRoot\idle.ps1`""
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit 0
    Register-ScheduledTask windows-vm-idle -Action $action -Trigger (New-ScheduledTaskTrigger -AtLogOn -User "$env:COMPUTERNAME\Hagen") `
        -Settings $settings -Force -Principal (New-ScheduledTaskPrincipal -UserId "$env:COMPUTERNAME\Hagen" -LogonType Interactive -RunLevel Highest) | Out-Null
    Register-ScheduledTask windows-vm-idle-system -Action $action -Settings $settings -User SYSTEM -RunLevel Highest -Force | Out-Null
    Start-ScheduledTask windows-vm-idle-system
} else {
    Disable-NetFirewallRule -Name windows-vm-block
}
