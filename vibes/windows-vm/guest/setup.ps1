$ErrorActionPreference = 'Stop'

if ((Get-CimInstance Win32_ComputerSystem).Manufacturer -ne 'QEMU') { throw 'Nur in der VM ausfuehren.' }

function Run {
    & $args[0] $args[1..($args.Count - 1)]
    if ($LASTEXITCODE -notin 0, 259, 3010) { throw "$($args -join ' '): Fehler $LASTEXITCODE" }
}

Run bcdedit /set testsigning on
Run powercfg /hibernate off

foreach ($store in 'Root', 'TrustedPublisher') {
    Import-Certificate "$PSScriptRoot\driver.cer" -CertStoreLocation "Cert:\LocalMachine\$store" | Out-Null
}
Run pnputil /add-driver "$PSScriptRoot\driver\viogpu3d.inf" /install
foreach ($driver in 'netkvm', 'viostor', 'vioinput') {
    Run pnputil /add-driver "$PSScriptRoot\$driver\$driver.inf" /install
}

$policy = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services'
New-Item $policy -Force | Out-Null
Set-ItemProperty $policy fAllowUnlistedRemotePrograms 1 -Type DWord
Set-ItemProperty $policy bEnumerateHWBeforeSW 1 -Type DWord

Set-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server\WinStations' DWMFRAMEINTERVAL 15 -Type DWord

Remove-NetFirewallRule -Name windows-vm-* -ErrorAction SilentlyContinue
New-NetFirewallRule -Name windows-vm-block -DisplayName 'windows-vm block' -Direction Inbound -Protocol TCP `
    -LocalPort 135, 139, 445, 3389, 5985, 5986 -Profile Any -Action Block -Enabled False `
    -RemoteAddress '0.0.0.0-192.168.122.0', '192.168.122.2-255.255.255.255', '::/1', '8000::/1' | Out-Null

$folder = "$env:ProgramFiles\windows-vm"
New-Item $folder -ItemType Directory -Force | Out-Null
Get-Process agent -ErrorAction SilentlyContinue | Where-Object Path -eq "$folder\agent.exe" | Stop-Process -Force -PassThru | Wait-Process
Copy-Item "$PSScriptRoot\agent.exe", "$PSScriptRoot\boot.ps1", "$PSScriptRoot\idle.ps1", "$PSScriptRoot\mouse.ps1", "$PSScriptRoot\return.ps1" $folder -Force
$action = New-ScheduledTaskAction -Execute powershell.exe -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$folder\boot.ps1`""
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask windows-vm -Action $action -Trigger (New-ScheduledTaskTrigger -AtStartup) -Settings $settings `
    -User SYSTEM -RunLevel Highest -Force | Out-Null
& "$folder\boot.ps1"

Write-Host 'Fertig. Bitte Windows neu starten.' -ForegroundColor Green
