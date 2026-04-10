param(
  [int]$DurationSeconds = 90,
  [int]$Workers = 5,
  [string]$GraphqlUrl = "http://localhost:4000/graphql",
  [string]$ChaosContainer = "hackaton_x-api-1",
  [string]$EvidenceContainer = "hackaton_x-storefront-1"
)

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

Write-Host "Running chaos traffic against $GraphqlUrl" -ForegroundColor Cyan
Write-Host "Chaos container: $ChaosContainer" -ForegroundColor Cyan
Write-Host "Evidence container: $EvidenceContainer" -ForegroundColor Cyan

python .\chaos_scripting\reaction_chaos.py `
  --duration $DurationSeconds `
  --workers $Workers `
  --graphql-url $GraphqlUrl `
  --chaos-container $ChaosContainer `
  --evidence-container $EvidenceContainer

if ($LASTEXITCODE -ne 0) {
  throw "Chaos script failed with exit code $LASTEXITCODE"
}
