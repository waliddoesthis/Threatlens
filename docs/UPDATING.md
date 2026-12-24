# Refresh the live corpus on Windows

Run these commands from the repository root in Windows PowerShell 5.1. Install
ThreatLens and its dependencies in `.venv` first. The scheduled job runs on
this PC under the account that registers it.

## Run once manually

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\update.ps1
$LASTEXITCODE
```

The wrapper locates the repository from its own path, uses
`.venv\Scripts\python.exe` and runs `python -u -m threatlens.update` with
`DATA_DIR=data/live` and `DATA_PIN=latest`. It keeps the updater's safety
checks. Leave `INDEX_PATH` unset in the updater's environment and in `.env`.
If the API or Streamlit selects a live index with `INDEX_PATH`, set it only
in that reader's terminal.

The first run builds a missing live index in full. Subsequent runs check all
four sources and skip the build when there are no document changes or pending
work. The pinned benchmark stays under `data/processed` and `data/index`.

## Register the daily task

Run this block once. It schedules a hidden update at **09:00 local time**.
The [interactive account](https://learn.microsoft.com/en-us/windows/win32/taskschd/principal-logontype)
requires you to be signed in. If the PC was off, [StartWhenAvailable](https://learn.microsoft.com/en-us/windows/win32/taskschd/tasksettings-startwhenavailable)
allows a missed run after sign-in. Windows can delay it by several minutes.

```powershell
$root = (Get-Location).Path
$scriptPath = (Resolve-Path -LiteralPath '.\scripts\update.ps1').Path
$exe = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
$arguments = '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}"' -f $scriptPath
$action = New-ScheduledTaskAction -Execute $exe -Argument $arguments -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Daily -At '09:00'
$principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName 'ThreatLens Update' -Action $action -Trigger $trigger `
    -Principal $principal -Settings $settings
```

The [task settings](https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtasksettingsset)
allow starting and continuing on battery power. Windows ignores overlapping
scheduled starts and limits each scheduled run to one hour. If you move the
checkout, remove the task and register it again from the new root.

## Test the scheduled task

This starts a real live refresh. The command returns before the update finishes.

```powershell
Start-ScheduledTask -TaskName 'ThreatLens Update'
```

## Inspect the result

```powershell
Get-ScheduledTask -TaskName 'ThreatLens Update' | Select-Object TaskName, State
Get-ScheduledTaskInfo -TaskName 'ThreatLens Update' |
    Select-Object LastRunTime, LastTaskResult, NextRunTime, NumberOfMissedRuns
Get-Content -LiteralPath .\data\live\update.log -Encoding UTF8 -Tail 40
```

Wait until the task has finished and check the latest start and finish lines.
A completed Python run returns its exit code through the wrapper. A zero
indicates success. Progress bars on stderr are ordinary log output.
The log includes both streams with UTC timestamps in UTF-8. Before a new
entry would take it over 1 MiB, the wrapper moves it to `update.log.1`,
replacing the previous archive.

## If an update cannot finish

- **API or Streamlit open.** Leave them running. A live reader releases its
  store after the current search when a build is pending. A query during the
  build may need a retry. If the updater waits 30 seconds for `store.lock`,
  it exits with a message and keeps the changes pending. Retry after searches
  finish. If contention persists, close the live API or Streamlit process and
  retry the manual command.
- **Another update or an interrupted run.** The updater protects manual and
  scheduled runs with `data/live/update.lock`. Let the active run finish.
  After an interruption an abandoned lock can be reclaimed after two hours.
  Leave the locks in place. The next update rebuilds an incomplete index.
- **Source failure.** Check the per-source messages and retry when the source
  is available. The live sidebar and `GET /sources` show the last confirmed
  date separately from the latest attempt.

## Remove the schedule

Wait for any active run to finish. This leaves the live data and logs in place.

```powershell
Unregister-ScheduledTask -TaskName 'ThreatLens Update' -Confirm:$false
```
