# Windows PowerShell 5.1. Use the repository venv even when started by Task Scheduler.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
$live = Join-Path $root 'data\live'
$log = Join-Path $live 'update.log'
$utf8 = [System.Text.UTF8Encoding]::new($false)

function Write-UpdateLog {
    param([string]$Message)

    $line = '[{0:u}] {1}' -f [DateTime]::UtcNow, $Message
    $record = $line + [Environment]::NewLine
    # Rotate during long runs too. Keep just the previous file.
    if ([IO.File]::Exists($log) -and
        ([IO.FileInfo]::new($log).Length + $utf8.GetByteCount($record) -gt 1MB)) {
        Move-Item -LiteralPath $log -Destination "$log.1" -Force -ErrorAction Stop
    }
    [IO.File]::AppendAllText($log, $record, $utf8)
    Write-Output $line
}

$oldDir = $env:DATA_DIR
$oldPin = $env:DATA_PIN
$oldEncoding = $env:PYTHONIOENCODING
$oldConsole = [Console]::OutputEncoding
$exitCode = 1
Push-Location -LiteralPath $root
try {
    [void][IO.Directory]::CreateDirectory($live)
    Write-UpdateLog 'Starting ThreatLens live update'
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
        Write-UpdateLog "Missing $python. Create the project virtual environment first."
        exit 1
    }

    $env:DATA_DIR = 'data/live'
    $env:DATA_PIN = 'latest'
    # Leave INDEX_PATH intact so the updater can refuse an unsafe configuration.
    $env:PYTHONIOENCODING = 'utf-8'
    [Console]::OutputEncoding = $utf8

    # In 5.1 redirected native stderr (including tqdm) arrives as ErrorRecord objects.
    # Keep it as log text and use only Python's exit code to determine success.
    $ErrorActionPreference = 'Continue'
    & $python -u -m threatlens.update 2>&1 | ForEach-Object {
        Write-UpdateLog $_.ToString()
    }
    $exitCode = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    Write-UpdateLog "Finished ThreatLens live update (exit $exitCode)"
}
finally {
    $env:DATA_DIR = $oldDir
    $env:DATA_PIN = $oldPin
    $env:PYTHONIOENCODING = $oldEncoding
    [Console]::OutputEncoding = $oldConsole
    Pop-Location
}
exit $exitCode
