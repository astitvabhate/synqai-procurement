# Helper for manual testing from PowerShell.
#
#   . .\scripts\api.ps1                                  # local, .secrets/local_tokens.json
#   . .\scripts\api.ps1 -BaseUrl https://x.onrender.com -Tokens .secrets/demo_tokens.json
#
# Then:
#   Ask   alder_operations "Kite Bearings"
#   Send  alder_feed @{ event_id="m-1"; document_id="D-1"; revision=1; operation="withdraw" }
#   Send  alder_feed '{"raw": "json string also works"}'
#   Ready
param(
    [string]$BaseUrl = "http://localhost:8000",
    [string]$Tokens = ".secrets/local_tokens.json"
)

$script:ApiBase = $BaseUrl
$script:ApiTokens = Get-Content $Tokens -Raw | ConvertFrom-Json

function Invoke-ApiPost([string]$Path, [string]$Identity, $Body) {
    $json = if ($Body -is [string]) { $Body } else { $Body | ConvertTo-Json -Compress }
    $headers = @{}
    if ($Identity) { $headers.Authorization = "Bearer $($script:ApiTokens.$Identity)" }
    try {
        $r = Invoke-WebRequest -UseBasicParsing -Method Post -Uri "$script:ApiBase$Path" `
            -ContentType "application/json" -Body ([Text.Encoding]::UTF8.GetBytes($json)) -Headers $headers
        "$($r.StatusCode) $($r.Content)"
    } catch {
        $code = [int]$_.Exception.Response.StatusCode
        "$code $($_.ErrorDetails.Message)"
    }
}

function Send([string]$Feed, $Event) { Invoke-ApiPost "/events" $Feed $Event }

function Ask([string]$Reader, [string]$Supplier, [string]$Question = "What are the payment terms?") {
    Invoke-ApiPost "/answers" $Reader @{ supplier = $Supplier; question = $Question }
}

function Ready { (Invoke-WebRequest -UseBasicParsing "$script:ApiBase/readyz").Content }

Write-Host "API helper loaded for $script:ApiBase (identities: $(($script:ApiTokens.PSObject.Properties.Name) -join ', '))"
