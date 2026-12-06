param(
    [int]$Port = 8765
)

$env:NEXUS_PORT = "$Port"
Write-Host "Starting Nexus Agent Search Platform on http://127.0.0.1:$Port ..." -ForegroundColor Cyan
python -m uvicorn nexus.server:app --host 127.0.0.1 --port $Port
