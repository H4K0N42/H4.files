# This Windows also boots directly on the PC. Access over the network without a password is only allowed
# inside the VM. The settings outlive a shutdown, so the block rule stays on until the next start
# directly on the PC has reverted them.
$ErrorActionPreference = 'Stop'
$vm = (Get-CimInstance Win32_ComputerSystem).Manufacturer -eq 'QEMU'
$control = 'HKLM:\SYSTEM\CurrentControlSet\Control'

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
        for ($i = 0; $i -lt 30 -and -not ($desktop = Get-Process explorer -ErrorAction SilentlyContinue); $i++) { Start-Sleep 1 }
        $desktop.SessionId | Select-Object -Unique | ForEach-Object { logoff $_ }
        for ($i = 0; $i -lt 15 -and (Get-Process explorer -ErrorAction SilentlyContinue); $i++) { Start-Sleep 1 }
    }
    New-NetFirewallRule -PolicyStore ActiveStore -Name windows-vm-allow -DisplayName 'windows-vm allow' -Direction Inbound `
        -Protocol TCP -LocalPort 445, 3389 -RemoteAddress 192.168.122.1 -Profile Any -Action Allow | Out-Null
    if (-not (Get-SmbShare ssd -ErrorAction SilentlyContinue)) {
        New-SmbShare ssd "$env:SystemDrive\" -Temporary -FullAccess "$env:COMPUTERNAME\Hagen" | Out-Null
    }
} else {
    Disable-NetFirewallRule -Name windows-vm-block
}
