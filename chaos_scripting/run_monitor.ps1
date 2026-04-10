param(
  [string]$GraphqlUrl    = "http://localhost:4000/graphql",
  [int]$Workers          = 4,
  [float]$ReportEvery    = 10.0,
  [switch]$FailFast,
  [float]$FailThreshold  = 0.5
)

$repoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $repoRoot

Write-Host "=== PERSISTENT 500 TRIGGER ===" -ForegroundColor Red
Write-Host "  target  : $GraphqlUrl"         -ForegroundColor Cyan
Write-Host "  workers : $Workers"            -ForegroundColor Cyan
Write-Host "  Fires bad requests continuously until Ctrl-C." -ForegroundColor Yellow
Write-Host ""

$extraArgs = @()
if ($FailFast) {
    $extraArgs += "--fail-fast"
    $extraArgs += "--fail-threshold"
    $extraArgs += $FailThreshold
}

python .\chaos_scripting\monitor_500.py `
  --graphql-url   $GraphqlUrl `
  --workers       $Workers `
  --report-every  $ReportEvery `
  @extraArgs

exit $LASTEXITCODE
