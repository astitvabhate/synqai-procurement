# End-to-end local demo, from an empty database to answers and tests.
#
#   .\scripts\demo.ps1               # run everything
#   .\scripts\demo.ps1 -Pause        # stop after each step (good for a screen share)
#   .\scripts\demo.ps1 -SkipTests    # skip the pytest step
#
# Uses the local Docker Postgres only. It wipes the local "procurement"
# database, never Neon.
param(
    [switch]$Pause,
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$py = ".venv\Scripts\python.exe"
$localUrl = "postgresql://procurement:localdev@localhost:5433/procurement"
$testUrl = "postgresql://procurement:localdev@localhost:5433/procurement_test"
$tokens = ".secrets/local_tokens.json"

function Step([string]$title) {
    Write-Host ""
    Write-Host ("=" * 78) -ForegroundColor DarkGray
    Write-Host "  $title" -ForegroundColor Cyan
    Write-Host ("=" * 78) -ForegroundColor DarkGray
}

function Wait-Next {
    if ($Pause) { Read-Host "press Enter for the next step" | Out-Null }
}

function Check([string]$what) {
    if ($LASTEXITCODE -ne 0) { throw "$what failed (exit $LASTEXITCODE)" }
}

if (-not (Test-Path $py)) {
    Step "0. Creating virtualenv"
    python -m venv .venv; Check "venv"
    & $py -m pip install -q -r requirements-dev.txt; Check "pip install"
}

Step "1. Start local Postgres"
docker compose --progress quiet up -d db; Check "docker compose up db"
$ready = $false
for ($i = 0; $i -lt 30; $i++) {
    docker compose exec -T db pg_isready -U procurement -q
    if ($LASTEXITCODE -eq 0) { $ready = $true; break }
    Start-Sleep -Seconds 1
}
if (-not $ready) { throw "Postgres did not become ready" }
Write-Host "postgres is ready"
Wait-Next

Step "2. Fresh database + versioned migrations"
docker compose exec -T db psql -q -U procurement -d procurement -c "SET client_min_messages = warning; DROP SCHEMA public CASCADE; CREATE SCHEMA public;" | Out-Null
& $py -m app.migrate --database-url $localUrl; Check "migrate"
Write-Host "-- running it again is a no-op:"
& $py -m app.migrate --database-url $localUrl; Check "migrate (second run)"
Wait-Next

Step "3. Companies + demo credentials (tokens go to $tokens, only hashes in the DB)"
$env:DATABASE_URL = $localUrl
& $py -m scripts.create_credentials --rotate --out $tokens; Check "create_credentials"
docker compose exec -T db psql -U procurement -d procurement -c "SELECT identity, company_id, role, left(token_sha256, 12) || '...' AS token_hash FROM api_credentials ORDER BY 1;"
Wait-Next

Step "4. Build and start the API container"
docker compose --progress quiet up -d --build api; Check "docker compose up api"
$up = $false
for ($i = 0; $i -lt 30; $i++) {
    try {
        $r = Invoke-WebRequest -UseBasicParsing http://localhost:8000/readyz -TimeoutSec 2
        if ($r.StatusCode -eq 200) { $up = $true; Write-Host "readyz: $($r.Content)"; break }
    } catch { Start-Sleep -Seconds 1 }
}
if (-not $up) { throw "API did not become ready" }
Wait-Next

Step "5. Replay fixtures/events.jsonl in file order (last Alder event is an intentional 409)"
& $py -m scripts.replay fixtures/events.jsonl --tokens $tokens --results replay_results.jsonl; Check "replay"
Wait-Next

Step "6. Current document state in Postgres"
docker compose exec -T db psql -U procurement -d procurement -c "SELECT company_id, document_id, revision, withdrawn, visibility, supplier FROM documents ORDER BY 1, 2;"
docker compose exec -T db psql -U procurement -d procurement -c "SELECT company_id, event_id, document_id, revision, outcome FROM feed_events ORDER BY received_at;"
Wait-Next

Step "7. Answers for every supplier x reader"
. "$PSScriptRoot\api.ps1" -Tokens $tokens | Out-Null
$readers = "alder_operations", "alder_finance", "birch_operations", "birch_finance"
foreach ($supplier in "Kite Bearings", "Finch Metals", "Cedar Components", "Wren Plastics") {
    foreach ($reader in $readers) {
        $raw = Ask $reader $supplier
        $body = ($raw -split " ", 2)[1] | ConvertFrom-Json
        $cites = ($body.citations | ForEach-Object { "$($_.document_id)@r$($_.revision)=$($_.net_days)" }) -join ", "
        "{0,-17} {1,-17} {2,-22} net_days={3,-4} {4}" -f $supplier, $reader, $body.status, $body.net_days, $cites
    }
}
Wait-Next

Step "8. Access checks"
"reader on /events  -> " + (Send alder_operations @{ event_id = "x"; document_id = "d"; revision = 1; operation = "withdraw" })
"feed on /answers   -> " + (Ask alder_feed "Kite Bearings")
"no token           -> " + (Invoke-ApiPost "/answers" "" @{ supplier = "x"; question = "What are the payment terms?" })
"company in body    -> " + (Send alder_feed @{ event_id = "x"; document_id = "d"; revision = 1; operation = "withdraw"; company = "birch" })
"other question     -> " + (Ask alder_operations "Kite Bearings" "Who is the CEO?")
Wait-Next

Step "9. Replay again: everything accepted becomes 'retry', the conflict stays 409"
& $py -m scripts.replay fixtures/events.jsonl --tokens $tokens; Check "replay (second run)"
Wait-Next

Step "10. Race demo: concurrency fixture x2, 32 threads at once, through HTTP"
& $py -m scripts.race_demo --tokens $tokens; Check "race_demo"
Wait-Next

if (-not $SkipTests) {
    Step "11. Test suite against real Postgres (separate test database)"
    $env:TEST_DATABASE_URL = $testUrl
    & $py -m pytest -q -p no:warnings; Check "pytest"
    Step "11b. Concurrency tests with their printed evidence"
    & $py -m pytest -q -s -p no:warnings tests/test_concurrency.py; Check "pytest concurrency"
}

Step "Done. API still running on http://localhost:8000  (stop: docker compose down)"
