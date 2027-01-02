# Puts the desktop back on the screen of the VM after the last single window, unless the next connection
# has already started.
$log = 'Microsoft-Windows-TerminalServices-{0}/Operational'
$started = Get-WinEvent ($log -f 'RemoteConnectionManager') -FilterXPath '*[System[EventID=261]]' -MaxEvents 1
$ended = Get-WinEvent ($log -f 'LocalSessionManager') -FilterXPath "*[System[EventID=23]] or (*[System[EventID=24]] and *[UserData[EventXML[Address!='LOCAL']]])" -MaxEvents 1
if ($started.TimeCreated -gt $ended.TimeCreated) { exit }
(Get-Process explorer -ErrorAction SilentlyContinue).SessionId | Select-Object -Unique -First 1 | ForEach-Object { tscon $_ /dest:console }
