param(
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"

$Root = $PSScriptRoot
$BackendDir = Join-Path $Root "backend"
$FrontendDir = Join-Path $Root "frontend"
$UvicornExe = Join-Path $BackendDir ".venv\Scripts\uvicorn.exe"

if (-not (Test-Path $UvicornExe)) {
    Write-Error "Backend virtualenv not found at $UvicornExe. Run 'cd backend; uv sync' first."
    exit 1
}
if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
    Write-Error "Frontend node_modules not found. Run 'cd frontend; npm install' first."
    exit 1
}

Write-Host "Starting Agentic Trading Desk (Backend :8000 + Frontend :3000)..." -ForegroundColor Cyan

$BackendProc = $null
$FrontendProc = $null

try {
    $BackendProc = Start-Process -FilePath $UvicornExe `
        -ArgumentList "server:app", "--host", "127.0.0.1", "--port", "8000", "--reload" `
        -WorkingDirectory $BackendDir `
        -NoNewWindow -PassThru

    $FrontendProc = Start-Process -FilePath "cmd.exe" `
        -ArgumentList "/c", "npm", "run", "dev" `
        -WorkingDirectory $FrontendDir `
        -NoNewWindow -PassThru

    # Wait up to 15 seconds for backend /health to respond
    $Ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 500
        try {
            $resp = Invoke-WebRequest -Uri "http://127.0.0.1:8000/health" -UseBasicParsing -TimeoutSec 2
            if ($resp.StatusCode -eq 200) {
                $Ready = $true
                break
            }
        } catch {
            # Still starting
        }
    }

    if ($Ready) {
        Write-Host "Backend is ready at http://127.0.0.1:8000" -ForegroundColor Green
        Write-Host "Dashboard URL: http://localhost:3000" -ForegroundColor Green
        Write-Host "Press Ctrl+C to stop both backend and frontend." -ForegroundColor Yellow
        if (-not $NoBrowser) {
            Start-Process "http://localhost:3000"
        }
    } else {
        Write-Warning "Backend did not respond to /health within 15s; check logs above."
    }

    while (-not $BackendProc.HasExited -and -not $FrontendProc.HasExited) {
        Start-Sleep -Milliseconds 500
    }
} finally {
    Write-Host "`nStopping Agentic Trading Desk..." -ForegroundColor Yellow
    if ($null -ne $FrontendProc -and -not $FrontendProc.HasExited) {
        & taskkill /PID $FrontendProc.Id /T /F 2>$null | Out-Null
    }
    if ($null -ne $BackendProc -and -not $BackendProc.HasExited) {
        & taskkill /PID $BackendProc.Id /T /F 2>$null | Out-Null
    }
    Write-Host "Stopped cleanly." -ForegroundColor Green
}
