# Genie AI UAT smoke test (UNTESTED TEMPLATE). Run ON the UAT server.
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
Check "IIS + login mode"     { $i = Invoke-RestMethod "$Site/api/v1/auth/info"; if ($i.env -ne "uat" -or $i.auth_mode -ne "login") { throw "env=$($i.env) auth=$($i.auth_mode)" }; "env=uat auth=login" }
Check "IIS needs sign-in"    { try { Invoke-WebRequest "$Site/api/v1/meta" -UseBasicParsing | Out-Null; throw "meta answered without sign-in" } catch { if ($_.Exception.Response.StatusCode.value__ -ne 401) { throw } ; "401 as expected" } }
Check "UI served"            { (Invoke-WebRequest "$Site/" -UseBasicParsing).StatusCode }
Check "port 8000 local only" { $l = Get-NetTCPConnection -LocalPort 8000 -State Listen; if ($l.LocalAddress -ne "127.0.0.1") { throw "listening on $($l.LocalAddress)" }; "127.0.0.1" }
if ($fail) { Write-Host "$fail check(s) failed" -ForegroundColor Red; exit 1 } else { Write-Host "All checks passed" -ForegroundColor Green }
