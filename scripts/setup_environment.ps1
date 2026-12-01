param([string]$PythonExecutable = "python")
$ErrorActionPreference = "Stop"
$Stage1ProjectRoot = Split-Path -Parent $PSScriptRoot
$Stage1VenvPath = Join-Path $Stage1ProjectRoot ".venv"
$Stage1VenvPython = Join-Path $Stage1VenvPath "Scripts\python.exe"
if (-not (Test-Path -LiteralPath $Stage1VenvPython)) {
    & $PythonExecutable -m venv $Stage1VenvPath
    if ($LASTEXITCODE -ne 0) { throw "Could not create project virtual environment" }
}
& $Stage1VenvPython -m pip install -r (Join-Path $Stage1ProjectRoot "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Could not install phase-one dependencies" }
Write-Output "Ready: $Stage1VenvPython"
