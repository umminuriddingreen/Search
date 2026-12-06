param(
    [int]$Port = 8765
)

$env:SEARCH_PORT = "$Port"
Write-Host "Starting centralized search service on http://127.0.0.1:$Port ..." -ForegroundColor Cyan
python -m uvicorn search.api:app --host 127.0.0.1 --port $Port
