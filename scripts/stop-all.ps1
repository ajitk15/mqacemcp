$ErrorActionPreference = "Stop"
& python (Join-Path $PSScriptRoot "stack.py") stop
exit $LASTEXITCODE
