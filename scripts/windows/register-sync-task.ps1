<#
.SYNOPSIS
  Schedule `healthopotamus sync` with Windows Task Scheduler.

.DESCRIPTION
  Creates (or replaces) a per-user task that runs the sync silently with pythonw at the
  given times, and as soon as possible after a missed run (e.g. the PC was off).
  Output goes to <data dir>\sync.log. Runs only while you are logged on, so no password
  is stored.

.EXAMPLE
  .\scripts\windows\register-sync-task.ps1
  .\scripts\windows\register-sync-task.ps1 -Times 07:30,12:00,20:00
  .\scripts\windows\register-sync-task.ps1 -Unregister
#>
param(
    [string[]] $Times = @("09:00", "13:00", "21:00"),
    [string] $TaskName = "Healthopotamus sync",
    [switch] $Unregister
)
$ErrorActionPreference = "Stop"

if ($Unregister) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Output "Removed task '$TaskName'."
    return
}

$repo = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$pythonw = Join-Path $repo ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $pythonw)) { throw "No virtualenv at $repo\.venv. Create it and run: pip install -e ." }

$dataDir = if ($env:HEALTHOPOTAMUS_DATA_DIR) { $env:HEALTHOPOTAMUS_DATA_DIR } else { Join-Path $env:LOCALAPPDATA "healthopotamus" }
$log = Join-Path $dataDir "sync.log"

$action = New-ScheduledTaskAction -Execute $pythonw `
    -Argument "-m healthopotamus sync --log `"$log`"" -WorkingDirectory $repo
$triggers = $Times | ForEach-Object { New-ScheduledTaskTrigger -Daily -At $_ }
$taskSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $triggers -Settings $taskSettings `
    -Principal $principal -Description "Pull new Oura and Jefit data into the local Healthopotamus database." -Force | Out-Null

Write-Output "Scheduled '$TaskName' daily at $($Times -join ', ')."
Write-Output "Log: $log"
