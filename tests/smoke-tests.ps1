# Quick check of a running stack, using the credentials in .env.
# For full coverage run: pytest tests/integration
$ErrorActionPreference = "Stop"
$base = "http://localhost:8000"

$settings = @{}
foreach ($line in Get-Content (Join-Path $PSScriptRoot "..\.env")) {
  if ($line -match '^([A-Z_]+)=(.*)$') { $settings[$Matches[1]] = $Matches[2] }
}
if ($settings.ENFORCE_HTTPS -eq "true") {
  throw "These checks use plain HTTP, which ENFORCE_HTTPS=true turns off. Use tests/integration instead."
}

function Assert-Status($Expected, $Uri, $Headers = @{}) {
  try {
    $status = (Invoke-WebRequest $Uri -Headers $Headers -UseBasicParsing).StatusCode
  } catch {
    if (-not $_.Exception.Response) { throw }
    $status = [int]$_.Exception.Response.StatusCode
  }
  if ($status -ne $Expected) { throw "FAIL: $Uri returned $status, expected $Expected" }
  Write-Host "PASS: $Uri -> $status"
}

Assert-Status 200 "$base/health"
Assert-Status 401 "$base/api/v1/users/me"
Assert-Status 401 "$base/partner/v1/catalog"

$credentials = @{ username = $settings.DEMO_USERNAME; password = $settings.DEMO_PASSWORD }
$login = Invoke-RestMethod -Method Post -Uri "$base/api/v1/auth/login" `
  -ContentType "application/json" -Body ($credentials | ConvertTo-Json)
$bearer = @{ Authorization = "Bearer $($login.access_token)" }
Assert-Status 200 "$base/api/v1/users/me" $bearer
Assert-Status 200 "$base/api/v1/products" $bearer
Assert-Status 200 "$base/partner/v1/catalog" @{ apikey = $settings.PARTNER_API_KEY }

Write-Host "Smoke tests passed"
