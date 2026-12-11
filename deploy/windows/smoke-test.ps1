# Genie AI UAT smoke test (UNTESTED TEMPLATE). Run ON the UAT server as an account in the console AD group.
#   powershell -ExecutionPolicy Bypass -File smoke-test.ps1 -Site https://<uat-server-dns>
param([string]$Site = "https://localhost", [string]$Local = "http://127.0.0.1:8000")
$ErrorActionPreference = "Stop"
$fail = 0
function Check($name, [scriptblock]$test) {
  try { $r = & $test; Write-Host "PASS  $name  $r" -ForegroundColor Green }
  catch { Write-Host "FAIL  $name  $($_.Exception.Message)" -ForegroundColor Red; $script:fail++ }
}
Check "service running"      { (Get-Service GenieAI-UAT).Status -eq "Running" | Out-Null; "Running" }
Check "live (direct)"        { (Invoke-RestMethod "$Local/api/v1/health/live").status }
Check "ready: database"      { $r = Invoke-RestMethod "$Local/api/v1/health/ready"; if ($r.checks.database -ne "ok") { throw $r.checks.database }; $r.checks.index }
Check "console needs login"  { try { Invoke-WebRequest "$Local/api/v1/meta" -UseBasicParsing | Out-Null; throw "meta answered without sign-in" } catch { if ($_.Exception.Response.StatusCode.value__ -ne 401) { throw } ; "401 as expected" } }
Check "IIS + Windows login"  { $m = Invoke-RestMethod "$Site/api/v1/meta" -UseDefaultCredentials; if ($m.env -ne "uat") { throw "env=$($m.env)" }; "env=uat pilot_mode=$($m.pilot_mode)" }
Check "UI served"            { (Invoke-WebRequest "$Site/" -UseDefaultCredentials -UseBasicParsing).StatusCode }
Check "integrations status"  { $s = Invoke-RestMethod "$Site/api/v1/integrations/status" -UseDefaultCredentials; ($s | ConvertTo-Json -Depth 2 -Compress).Substring(0, 120) }
Check "port 8000 local only" { $l = Get-NetTCPConnection -LocalPort 8000 -State Listen; if ($l.LocalAddress -ne "127.0.0.1") { throw "listening on $($l.LocalAddress)" }; "127.0.0.1" }
if ($fail) { Write-Host "$fail check(s) failed" -ForegroundColor Red; exit 1 } else { Write-Host "All checks passed" -ForegroundColor Green }
