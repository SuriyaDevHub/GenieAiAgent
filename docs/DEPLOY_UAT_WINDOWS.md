# Genie AI Support Service – UAT deployment on Windows Server

**Audience:** the Genie AI team plus the server, DBA, network and security teams who need to do a step.
**Target date:** first UAT install in **W2 (Mon 21 – Thu 24 Dec)** as planned in `POC_TIMELINE.md`. The latest
safe date is **Fri 8 Jan 2027**, which leaves W4–W5 for end-to-end testing and the pre-pilot checklist due Fri 22 Jan
(`PILOT_RUNBOOK.md`).
**Status:** the release package and app settings have been tested on Linux using the same folder layout. **None of the
Windows commands, the WinSW service, IIS or SQL Server have been run yet.** The first UAT install is also the test of
this guide, so note every difference you find and fix this document.

---

## 1. What gets deployed

```
 Business users' PCs                      UAT Windows Server                                  Other systems
 ───────────────────                      ─────────────────────────────────────────           ──────────────
 GenieGuard ──S3 (uat/ prefix)──────────► Genie AI service (one Python process)   ──────────► SQL Server (GenieAI_UAT)
                                           ├─ API + web console  127.0.0.1:8000    ──────────► S3 bucket, uat/ prefix
 Reviewers' browsers ─HTTPS 443─► IIS ────►├─ S3 intake poller (every 20 s)        ──────────► AI platform (OpenAM → gateway → GPT / embeddings)
          (login page,                     ├─ integrations worker (every 15 s)     ──────────► gojira TEST project
           AD group → role)               └─ FAISS index  D:\genie-ai\data\index  ──────────► Microsoft Graph (email, user lookup)
```

| Piece | Runs as | Notes |
|---|---|---|
| **Genie AI service** | Windows service `GenieAI-UAT`, wrapped by WinSW, running as a gMSA | **Must be exactly one process** (`--workers 1`). The S3 poller and the integrations worker run inside it; two copies would process each incident twice. |
| **IIS site** | IIS, HTTPS 443 | Provides HTTPS and forwards requests to `127.0.0.1:8000`. Users sign in on the console's own **login page**: the service checks the password with the SSO token URL and gives the role (viewer, admin, manager) from the user's AD groups. |
| **SQL Server database** | `GenieAI_UAT` | Holds incidents, the review queue, tickets, notifications, the audit trail and pilot settings. Tables are created when the service first starts. |
| **Data folder** | `D:\genie-ai\data` | Holds the FAISS index versions and temporary uploads. It contains no raw logs. |

### Folder layout

```
D:\genie-ai\
  releases\0.1.0\        one folder per release (unzipped package + its own venv)
  current\               junction → releases\<active version>   (rollback = repoint + restart)
  config\                environment settings – survives upgrades
     .env                non-secret settings (§7.1)
     rules.yaml          known-error rules   (copied from the release the first time, then maintained here)
     dependencies.yaml   systems/APIs list for outage detection
     corp-ca.pem         internal CA bundle
     aws\config          S3 credential profile
  data\                  FAISS index versions, temporary uploads
  logs\                  service logs (WinSW, rolled daily, kept 30 days)
  service\               GenieAI-UAT.exe (WinSW) + GenieAI-UAT.xml (holds secrets → locked-down ACL)
```

---

## 2. Before you start: requests to raise now

Several of these take more than a week to come back, and the Christmas break is close. **Raise them all this week.**

| # | Request | Owner | Needed for |
|---|---|---|---|
| R1 | **UAT Windows Server** VM: Windows Server 2022 (2019 also fine), 4 vCPU, 16 GB RAM, 100 GB `D:` drive, joined to the domain | Server team | everything |
| R2 | **gMSA** `svc-genie-uat$`, allowed to sign in on the UAT server ("Log on as a service") | AD team | service, SQL login |
| R3 | **SQL Server database** `GenieAI_UAT` (the name must contain `uat`, which the service checks) with a login for the gMSA (§5) | DBA | data |
| R4 | **DNS name + TLS certificate** for the console, e.g. `genie-ai-uat.<domain>`, from the internal CA | Server / PKI team | IIS |
| R5 | **Three AD groups** for the console roles: *viewer* (dashboard, incidents), *admin* (L2 production support and the Genie bot team), *manager* (knowledge base, embeddings, pilot control). Also the **SSO token URL** for UAT | AD / identity team | sign-in |
| R6 | **Firewall rules** listed in §10 | Network team | integrations |
| R7 | **S3 access** for the service: read/write on `s3://<bucket>/uat/*`, ideally through IAM Roles Anywhere | Cloud team | intake |
| R8 | **AI platform** OpenAM service account (password as a Genie Auth passkey), AI user / use-case ID, gateway host | AI platform team | triage, embeddings |
| R9 | **gojira** service account + personal access token (PAT) for the TEST project | Jira admins | tickets |
| R10 | **Entra app registration** with `Mail.Send` (limited to the UAT shared mailbox) and `User.Read.All`, plus a client secret | M365 / Entra team | email, user lookup |
| R11 | **Approval to install software:** Python 3.13, ODBC Driver 18, IIS URL Rewrite + ARR, and WinSW (an open-source service wrapper) | Security / server team | install |
| R12 | **Vault entry** (or agreed place) for the 4 secrets in §7.2 | Security | secrets |

> If WinSW isn't approved, NSSM or a Scheduled Task set to "run at startup, restart on failure" works the same way.
> Keep the same rule: one process, listening on 127.0.0.1 only.

---

## 3. Prepare the server (server admin, about 1 hour)

Run these in an elevated PowerShell on the UAT server. *(Untested; adjust installer file names to the versions your
software catalogue provides.)*

```powershell
# 3.1 Folders
'releases','config','config\aws','data','logs','service' | % { New-Item -ItemType Directory -Force "D:\genie-ai\$_" }

# 3.2 Python 3.13 x64 for all users, without adding it to PATH for everyone
.\python-3.13.x-amd64.exe /quiet InstallAllUsers=1 PrependPath=0 Include_launcher=0 TargetDir="C:\Python313"
C:\Python313\python.exe --version

# 3.3 Microsoft ODBC Driver 18 for SQL Server
msiexec /i msodbcsql.msi /quiet IACCEPTMSODBCSQLLICENSETERMS=YES

# 3.4 IIS, then URL Rewrite 2.1 and ARR 3.0 (MSIs from Microsoft)
Install-WindowsFeature Web-Server, Web-Http-Logging, Web-Filtering -IncludeManagementTools
msiexec /i rewrite_amd64_en-US.msi /quiet
msiexec /i requestRouter_amd64.msi /quiet

# 3.5 Folder permissions: the service account may write to data and logs only
icacls D:\genie-ai /inheritance:r /grant "Administrators:(OI)(CI)F" "SYSTEM:(OI)(CI)F" "CORP\svc-genie-uat$:(OI)(CI)RX"
icacls D:\genie-ai\data /grant "CORP\svc-genie-uat$:(OI)(CI)M"
icacls D:\genie-ai\logs /grant "CORP\svc-genie-uat$:(OI)(CI)M"
```

---

## 4. Build the release package (build machine, about 10 minutes)

The server needs no internet access and no PyPI access. Everything comes in one zip. Build it on any machine with
the repository, Node 22, Python 3 and internet or mirror access (it has been tested on Linux):

```bash
deploy/build-release.sh 0.1.0        # → dist/genie-ai-0.1.0.zip  (~53 MB)
```

The script:
1. Runs the backend tests and stops if any fail.
2. Builds the web UI.
3. Copies `src/`, the default `config/` and the built `static/` folder.
4. Downloads all **36 Windows wheels** (win_amd64, Python 3.13) listed in `backend/requirements-windows.lock`.
5. Writes `VERSION` (release number plus Git commit) and `SHA256SUMS`.

The zip contains **no `.env`, no secrets and no data**.

Copy the zip to the server through the approved file transfer route, then check it:

```powershell
Expand-Archive genie-ai-0.1.0.zip D:\genie-ai\releases\    # → D:\genie-ai\releases\genie-ai-0.1.0
Rename-Item D:\genie-ai\releases\genie-ai-0.1.0 0.1.0
cd D:\genie-ai\releases\0.1.0
# Every line must say OK (Get-FileHash version of sha256sum -c):
Get-Content SHA256SUMS | % { $h,$f = $_ -split '\s+\*?',2; $f=$f.TrimStart('.','/'); if ((Get-FileHash $f -Algorithm SHA256).Hash -ieq $h) {"OK  $f"} else {"BAD $f"} } | Select-String BAD
```

> **Pinned versions:** `backend/requirements-windows.txt` lists the direct packages at the versions the test suite
> passed with, and `requirements-windows.lock` pins every package for Windows. Change versions only through these
> files, then rerun the tests.

---

## 5. SQL Server (DBA, about 30 minutes)

```sql
CREATE DATABASE GenieAI_UAT;           -- name MUST contain "uat" (startup check)
GO
USE GenieAI_UAT;
CREATE LOGIN [CORP\svc-genie-uat$] FROM WINDOWS;
CREATE USER  [CORP\svc-genie-uat$] FOR LOGIN [CORP\svc-genie-uat$] WITH DEFAULT_SCHEMA = genie_ai;
GO
CREATE SCHEMA genie_ai AUTHORIZATION [CORP\svc-genie-uat$];
GO
GRANT CREATE TABLE TO [CORP\svc-genie-uat$];   -- needed for the first start; can be revoked afterwards (see note)
ALTER ROLE db_datareader ADD MEMBER [CORP\svc-genie-uat$];
ALTER ROLE db_datawriter ADD MEMBER [CORP\svc-genie-uat$];
```

Connection string (in `.env`; Windows authentication means no password is stored):

```
GENIE_DATABASE_URL=mssql+pyodbc://@<sql-host>/GenieAI_UAT?driver=ODBC+Driver+18+for+SQL+Server&trusted_connection=yes&Encrypt=yes
```

If the SQL Server certificate isn't trusted by the UAT server, ask the DBA to fix the certificate.
**Don't use `TrustServerCertificate=yes`** except as a short, documented workaround.

> ⚠️ **Two known limits, so plan for them:**
> 1. **SQL Server hasn't been tested yet.** All development used SQLite. The table definitions were checked against
>    the SQL Server dialect (all 18 tables compile, and no indexed column is `VARCHAR(MAX)`). The first start in UAT
>    is the real test (§11, step 1).
> 2. **There are no database migrations yet.** On start, the service creates any **missing** tables but never changes
>    existing ones. If a future release adds a column, the DBA applies the change by hand before the upgrade. The
>    release notes will include the SQL. Keep `CREATE TABLE` granted during the POC for this reason. Adding Alembic
>    migrations is on the backlog (BUILD_PLAN) before PROD.

---

## 6. Install the release (server admin, about 20 minutes)

```powershell
$rel = "D:\genie-ai\releases\0.1.0"
C:\Python313\python.exe -m venv "$rel\venv"
& "$rel\venv\Scripts\python.exe" -m pip install --no-index --find-links "$rel\wheelhouse" -r "$rel\requirements-windows.lock"
& "$rel\venv\Scripts\python.exe" -c "import faiss, pyodbc, numpy, fastapi; print('imports ok', pyodbc.drivers())"
#   → the list must include 'ODBC Driver 18 for SQL Server'

# Point "current" at this release
cmd /c mklink /J D:\genie-ai\current $rel

# First install only: copy the default config files, then maintain them in D:\genie-ai\config
Copy-Item "$rel\config\*.yaml" D:\genie-ai\config\
Copy-Item "$rel\deploy\windows\uat.env.example" D:\genie-ai\config\.env
```

The service runs the code straight from `current\src` (`--app-dir`), without installing it as a package. This keeps
the UI folder, config folder and code together in one release folder, which makes rollback a junction switch.

---

## 7. Configuration and secrets

### 7.1 Non-secret settings: `D:\genie-ai\config\.env`

Start from `deploy/windows/uat.env.example` and replace every `<placeholder>`. The settings that matter most:

| Setting | UAT value | Why |
|---|---|---|
| `GENIE_ENV` | `uat` | Turns on the UAT safety checks and the `[UAT]` prefix on email subjects. |
| `GENIE_AUTH_MODE` | `login` | **Required.** Users sign in on the login page. The service refuses to start in UAT with the dev sign-in. |
| `GENIE_SSO_TOKEN_URL` / `GENIE_ROLE_GROUPS` | the UAT token URL; the three AD groups | Without both, the service refuses to start (nobody could sign in). |
| `GENIE_DATABASE_URL` | contains `GenieAI_UAT` | The service refuses to start if UAT points at a database whose name contains `prod`. |
| `GENIE_S3_PREFIX` | `uat/` | UAT and PROD never read each other's incidents. |
| `GENIE_UAT_TEST_USERS` | `["<employee no.>","<tester>@<company>"]` | **Only these users get e-mails in UAT** (plus the Genie team mailbox). Everyone else's e-mail is kept as a preview. Real email without testers stops the service at startup. |
| `GENIE_JIRA_PROJECT_KEY` | the gojira TEST project | Tickets created in UAT go to TEST only. |
| `GENIE_JIRA_CREATE_MODE` | `approve` | Ticket requests wait for a reviewer before anything is created in Jira. |
| `GENIE_PILOT_MODE_DEFAULT` | `shadow` | On the first start users see nothing new until you switch to live on the Pilot control page. |
| `GENIE_INTAKE_ENABLED` | `true` | Starts the S3 poller and the integrations worker. |
| `GENIE_STATIC_DIR` / `GENIE_CONFIG_DIR` / `GENIE_DATA_DIR` | `D:\genie-ai\…` | Fixed folders that stay the same across releases. |

### 7.2 Secrets: Genie Auth passkeys (preferred) or the service definition

**Genie Auth (the same approach as the Threshold Dashboard).** `.env` holds only passkey *names*; the service fetches
the values from Genie Auth when it starts (`GET /UserAuthData/GetToken?UserPSID=…`, then
`GET /UserAuthData/PassValue?PassKey=…`) and fills in the secret settings. The connectors read the settings as before.

```ini
GENIE_GENIE_AUTH_URL=https://<genie-auth-host>/<base-path>
GENIE_GENIE_AUTH_PSID_MODE=login_user      # DEV/UAT: PSID = the user signed in to the console
GENIE_OPENAM_PASSKEY=<passkey name>        # → GENIE_OPENAM_PASSWORD
GENIE_PASSKEYS={"s3_access_key_id":"<passkey>","s3_secret_access_key":"<passkey>"}
```

- **UAT (`login_user`):** nothing is fetched until someone signs in to the console; the poller and AI calls wait until
  then. After a restart the newest active console session is reused, so a restart during the day does not need a new
  sign-in. The latest user to sign in is the PSID used.
- **PROD (`service`):** set `GENIE_GENIE_AUTH_PSID=<service account PSID>`; the service refuses to start in PROD
  without it.
- Non-secret values kept in the password repository can be fetched the same way: `s3_bucket`, `s3_log_bucket`,
  `s3_region`, `openam_username`, `ai_user`, `gateway_fqdn`, `jira_username`. The console then shows
  "(from Genie Auth passkey)" instead of the value.
- Values are cached for 12 h (`GENIE_GENIE_AUTH_PASSVALUE_TTL_S`) and fetched again after that. **Integrations →
  Credentials** shows each passkey's state (never the value) and has **Fetch again** for a changed password.
- Certificates are verified (`GENIE_CA_BUNDLE`); Genie Auth must be reachable from the server on 443 (§10).

**Without a passkey**, a secret goes in the service definition:

| Secret | Setting name | Source |
|---|---|---|
| Jira service account PAT | `GENIE_JIRA_PAT` | Jira admins (R9) |
| Entra app client secret | `GENIE_GRAPH_CLIENT_SECRET` | Entra team (R10) |
| OpenAM service account password | `GENIE_OPENAM_PASSWORD` | AI platform team (R8) |

- Put them in `D:\genie-ai\service\GenieAI-UAT.xml` (§8). **Never put them in `.env`, Git, email or chat.**
- Lock the folder down so only Administrators and the service account can read it:
  ```powershell
  icacls D:\genie-ai\service /inheritance:r /grant "Administrators:(OI)(CI)F" "SYSTEM:(OI)(CI)F" "CORP\svc-genie-uat$:(OI)(CI)R"
  ```
- The console never shows secret values: the Integrations page only shows whether each one is set.
- If the security team requires a vault, write a small start script that reads the vault and sets these variables
  before starting Python. The app reads them the same way either way.

### 7.3 Certificates, proxy and S3 credentials

- **Internal CA:** save the corporate root and intermediate certificates as one PEM file at
  `D:\genie-ai\config\corp-ca.pem`. `GENIE_CA_BUNDLE` (used for the AI platform, Jira and Graph) and `AWS_CA_BUNDLE`
  (used for S3) both point at it.
- **Proxy:** set `HTTPS_PROXY` / `NO_PROXY` in the service definition. `NO_PROXY` must include the SQL host and
  internal hosts that are reached without the proxy.
- **S3:** `D:\genie-ai\config\aws\config` with profile `genie-uat`, using the method the cloud team approves.
  Preferred is IAM Roles Anywhere, which issues short-lived credentials from a machine certificate:
  ```ini
  [profile genie-uat]
  region = <region>
  credential_process = "C:\Program Files\AWS\aws_signing_helper.exe" credential-process --certificate D:\genie-ai\config\aws\uat.pem --private-key D:\genie-ai\config\aws\uat.key --trust-anchor-arn <arn> --profile-arn <arn> --role-arn <arn>
  ```
  If the cloud team issues static keys instead, fetch them by passkey (`s3_access_key_id`, `s3_secret_access_key` in
  `GENIE_PASSKEYS`, §7.2) and rotate them every 90 days.
- **Two buckets, same keys:** `GENIE_S3_BUCKET` is the service's own bucket (`incidents/`, `status/`, `faiss/` under
  `uat/`); `GENIE_S3_LOG_BUCKET` holds the Genie bot logs and is only read. DEV and UAT both read the **UAT** log
  bucket. The keys need read/write on `s3://<bucket>/uat/*` and read + list on `s3://<log-bucket>/BOT_LOG/*`.
- **Log layout:** `BOT_LOG/<bot>/<task>/<year>/<month>/<user>_Log_<ddMonyyyy hh.mm.ss_AM>.txt`
  (`GENIE_LOG_KEY_PATTERN`). Bots and tasks are found from the folders – nothing to configure per task. Only the
  current month's folders are listed (and the previous month on the 1st and 2nd). New tasks appear on **Bots & tasks**,
  where a manager can switch one off or give it its own write-step messages.

---

## 8. Windows service (server admin, about 15 minutes)

1. Copy `WinSW-x64.exe` (approved version) to `D:\genie-ai\service\GenieAI-UAT.exe`.
2. Copy `deploy\windows\GenieAI-UAT.xml` next to it, then fill in the secrets and proxy values.
3. Install the service, set the gMSA and start it:

```powershell
cd D:\genie-ai\service
.\GenieAI-UAT.exe install
sc.exe config GenieAI-UAT obj= "CORP\svc-genie-uat$" password= ""
.\GenieAI-UAT.exe start
Get-Content D:\genie-ai\logs\GenieAI-UAT.out.log -Tail 20 -Wait     # expect "Application startup complete"
```

Key points of the service definition:
- `python -m uvicorn genie_ai.api.main:app --app-dir D:\genie-ai\current\src --host 127.0.0.1 --port 8000 --workers 1`
- The working folder is `D:\genie-ai\config`, so that `.env` is read from there.
- Restarts after 10 s, then 30 s, then 2 min if the process crashes. Logs roll daily and are kept for 30 days.
- **127.0.0.1 only.** This is a security requirement, not a default: users must reach the service through IIS and HTTPS,
  so only IIS on the same machine may be able to reach it.

If the service stops straight away, look in `GenieAI-UAT.err.log`. The startup safety check prints one clear line,
for example `GENIE_AUTH_MODE=login needs GENIE_SSO_TOKEN_URL`.

---

## 9. IIS site (server admin, about 30 minutes)

```powershell
Import-Module WebAdministration
# 9.1 Turn on the ARR proxy (server level)
Set-WebConfigurationProperty -pspath 'MACHINE/WEBROOT/APPHOST' -filter 'system.webServer/proxy' -name enabled -value True
Set-WebConfigurationProperty -pspath 'MACHINE/WEBROOT/APPHOST' -filter 'system.webServer/proxy' -name timeout -value '00:05:00'
# 9.2 Allow the rewrite rule to set the two headers
Add-WebConfiguration -pspath 'MACHINE/WEBROOT/APPHOST' -filter 'system.webServer/rewrite/allowedServerVariables' -value @{name='HTTP_X_GENIE_USER'}
Add-WebConfiguration -pspath 'MACHINE/WEBROOT/APPHOST' -filter 'system.webServer/rewrite/allowedServerVariables' -value @{name='HTTP_X_DEV_USER'}
# 9.3 Site with HTTPS only (certificate from R4 already in LocalMachine\My)
New-Item D:\genie-ai\iis -ItemType Directory -Force
Copy-Item D:\genie-ai\current\deploy\windows\web.config D:\genie-ai\iis\
New-Website -Name GenieAI-UAT -PhysicalPath D:\genie-ai\iis -Port 443 -Ssl -HostHeader genie-ai-uat.<domain> -SslFlags 1
New-Item "IIS:\SslBindings\!443!genie-ai-uat.<domain>" -Thumbprint <thumbprint> -SSLFlags 1   # or IIS Manager → Bindings → https
Remove-WebBinding -Name "Default Web Site" -Port 80 -ErrorAction SilentlyContinue   # if the default site isn't needed
```

What `web.config` does:
- **No Windows sign-in at IIS.** Anonymous access is on, because users sign in on the console's login page.
- Clears the `X-Genie-User` and `X-Dev-User` headers, so a browser can never send them through.
- Forwards everything to `http://127.0.0.1:8000`, allows uploads up to 100 MB (for the Jira CSV), and adds standard
  security headers.

**Sign-in and roles.** On the login page the user enters their company username and password. The service sends
them to `GENIE_SSO_TOKEN_URL` (password grant) and reads the `authorities` list (AD groups) from the token. The
highest matching role is used:

| Role | AD group setting | Can use |
|---|---|---|
| viewer | `GENIE_ROLE_GROUPS.viewer` | Dashboard, Incidents (read only), Systems & outages |
| admin | `GENIE_ROLE_GROUPS.admin` | L2 production support and the Genie bot team: everything a viewer can, plus Review queue, **Knowledge base → Review fixes** (approve or reject the fix of past tickets), tickets, outages, notifications, Log Lab, Search test, Integrations, Audit log |
| manager | `GENIE_ROLE_GROUPS.manager` | Everything, including Jira imports (CSV or epics), the optional AI read of ticket comments, Embeddings & index, rules, Pilot control, the report export and the **Users** page (who is signed in now, recent sign-ins and refusals, and a button to sign a user out) |

- Passwords and tokens are never stored or logged.
- The session is a secure, HttpOnly cookie. It lasts 8 hours and ends after 30 minutes without activity.
- After 5 failed sign-ins in 15 minutes, that username is locked for 15 minutes.
- Sign-ins, refusals and sign-outs are recorded in the audit log.
- The login page shows **UAT** in orange, so nobody mistakes it for PROD.

---

## 10. Network and firewall (network team)

| From | To | Port | Purpose |
|---|---|---|---|
| Reviewers' PCs | UAT server | 443 | web console |
| UAT server | SQL Server | 1433 | database |
| UAT server (via proxy) | `s3.<region>.amazonaws.com` (or the S3 VPC endpoint) | 443 | incident mailbox |
| UAT server | OpenAM, AI gateway (JWT translator), AI platform API | 443 | AI calls (masked text only) |
| UAT server | gojira | 443 | tickets |
| UAT server | Genie Auth | 443 | secrets by passkey |
| UAT server (via proxy) | `login.microsoftonline.com`, `graph.microsoft.com` | 443 | email, user lookup |
| UAT server | Exchange server (`GENIE_EWS_ENDPOINT` host) | 443 | email from the shared Outlook mailbox (`GENIE_NOTIFY_PROVIDER=ews`) |
| UAT server | IAM Roles Anywhere endpoint `rolesanywhere.<region>.amazonaws.com` | 443 | S3 credentials (if used) |

No inbound traffic is needed besides 443. Port 8000 must **not** be opened in the Windows firewall.

---

## 11. First start and acceptance (Genie AI team, about half a day)

> **Console layout.** Five sections: Home · Incidents (all / known issues / needs review / outages / notifications) · Log intake
> (Fetch logs / Try a log / Bots & tasks / Known-error rules) · Knowledge base (import → review fixes → index → search) ·
> Admin (integrations / pilot / usage & cost / users / audit). Old addresses such as `/pilot` redirect.
>
> **Test logs in UAT:** Log intake → Fetch logs → pick the dates the Genie team ran the error scenarios → **Scan**
> (file names only: logs found / new / processed per task, and the most the AI could cost) → **Process** (all new logs
> or one task, up to `GENIE_INTAKE_PROCESS_LIMIT` per click) → **Review →** opens that task's incidents.
>
> **Known issues:** after processing, Incidents → Known issues → **Group existing incidents** groups runs with the same
> root cause. L2 confirms each proposed issue (raise one Jira ticket, or link a key) – see `docs/KNOWN_ISSUES.md`.

Work through the steps in order, and only move on when a step passes.

| # | Step | Pass when |
|---|---|---|
| 1 | Service starts (§8) | The log shows `Application startup complete`, and SQL Server now contains the 18 tables in schema `genie_ai`. |
| 2 | `deploy\windows\smoke-test.ps1 -Site https://genie-ai-uat.<domain>` | All 8 checks pass: service running, health, database, **401 without sign-in**, sign-in through IIS shows `env=uat`, UI loads, integrations status, port 8000 local only. |
| 3 | Sign in as a user in **none** of the three AD groups, then as one user per role | No group: "You don't have access to Genie AI". Viewer sees only Incidents, Systems & outages and Dashboard; admin also the L2 pages; manager everything. Each sign-in is in the Audit log. |
| 4 | **Integrations** page → test Jira, email and the user lookup | Jira: the service account and TEST project are found. Email: a test message reaches the **UAT test mailbox only**. Lookup: one pilot user's employee number resolves to an email address. |
| 5 | **Embeddings** page → *Test AI platform connection* | One masked sentence is embedded, and the token count and cost are shown (this proves Genie Auth → OpenAM → gateway → model works). |
| 6 | **Jira imports** → upload the reference export → process → **Embeddings** → build the index → **Search test** | The index has a version number and searching for a known error finds the right past tickets. Activate the new index version. |
| 7 | **Log Lab** with a pilot task log | Masking is correct, the write-step check works, and the leak gate passes. |
| 8 | Replay: copy 3 sample incidents (fake identifiers) to `s3://<bucket>/uat/incidents/incoming/…` → Integrations → *Poll now* | Each one appears as an incident with a diagnosis, and its `status/<run_id>.json` is written back to S3. |
| 9 | **Pilot control** → readiness | All automatic checks are green. The sign-offs are recorded as each team signs (the pilot stays in shadow mode until then). |
| 10 | Install GenieGuard on one test PC with the UAT config (§12) and run test cases 1–9 from `GENIEGUARD.md` | All cases behave as described, including case 9 (shadow mode). |
| 11 | Restart test: `Restart-Service GenieAI-UAT` while an incident is being processed | The service comes back without help, with no duplicate incidents or emails. |
| 12 | Rollback test (§13) | The previous release serves the console again within 5 minutes. This is the `rollback_tested` sign-off. |

Record each result, with date and who ran it, in the UAT test log. The go-live check on Tue 26 Jan relies on it.

---

## 12. GenieGuard UAT configuration

On the test PCs (and later the pilot PCs), `GenieGuard.json` sits in the task folder next to the bot:

- `Mailbox.Prefix`: `"uat/"`, the same prefix as `GENIE_S3_PREFIX` on the server. **This is how a PC is tied to
  UAT or PROD.**
- `Mailbox.Bucket` / `Region`: the same bucket as the server.
- `Mailbox.Credentials`: the Genie server S3-key endpoint. The keys it returns must be limited to
  `uat/incidents/*` and `uat/status/*` (prerequisite M5).
- `SupportEmail`: the UAT test mailbox, so a test fallback email never reaches the real support mailbox.
- `WriteStepMarkers`: the same messages as `GENIE_WRITE_STEP_MARKERS` on the server, confirmed by the Genie team.

---

## 13. Upgrade and rollback

**Upgrade** (about 15 minutes, done outside pilot hours):
1. Build and check the new zip (§4), then unzip it to `releases\<new>` and create its venv (§6).
2. **Put your own connector files back** (see `CONNECTORS.md`). The zip contains the built-in connectors; replace
   that one folder with your master copy, then run the contract check:
   ```powershell
   $new = "D:\genie-ai\releases\<new>\src\genie_ai\connectors"
   robocopy D:\genie-ai\custom\connectors $new /MIR /XD __pycache__
   cd "D:\genie-ai\releases\<new>\src"; & ..\venv\Scripts\python.exe -m genie_ai.contract_check   # must say OK
   ```
   If the release notes say a connector contract changed, update your master copy first. (The service also runs
   this check when it starts and refuses to start, naming the problem, if a connector does not match.)
3. Read the release notes. If they include SQL, the DBA runs it first (§5, note 2). If they mention `rules.yaml`
   or `dependencies.yaml`, compare the release's copy with `D:\genie-ai\config\` and merge.
4. `Stop-Service GenieAI-UAT` → `cmd /c rmdir D:\genie-ai\current` → `cmd /c mklink /J D:\genie-ai\current <new>` → `Start-Service GenieAI-UAT`
5. Run the smoke test (§11 step 2).

**Rollback:** the same three commands in step 4, pointing at the previous release folder. Keep the last 3 releases.
If the new release changed the database, check with the DBA first: an added column is harmless to the old code,
but a renamed or removed one is not.

**Emergency stop without a rollback:** go to **Pilot control** and use the switches: AI off, auto-rerun off,
user emails off, or back to shadow mode. They take effect within seconds and GenieGuard shows only the "email
support" fallback. Stopping the service has the same effect for users, since GenieGuard falls back on its own.

---

## 14. Backup and restore

| What | How | Restore |
|---|---|---|
| SQL database | the DBA's standard daily full backup plus log backups | standard restore |
| `D:\genie-ai\config` (except secrets) | daily file backup | copy back |
| `D:\genie-ai\data\index` | Every index version is copied to `s3://<bucket>/uat/faiss/v{n}/` when it is built (Embeddings page → *S3 snapshot* column) | Automatic: on start or *Activate*, a missing or damaged local copy is downloaded and checked against the checksum in SQL. No re-embedding. |
| Secrets | kept in the vault (R12), never in backups | re-enter in the service definition |

Raw logs stay in S3 under the bucket's own retention policy. The service doesn't keep copies of them.

---

## 15. Day-to-day operation

- **Health:** monitoring can poll `http://127.0.0.1:8000/api/v1/health/ready` on the server, which needs no sign-in.
  `status` = `ok` or `degraded`.
- **Logs:** `D:\genie-ai\logs\GenieAI-UAT.out.log` / `.err.log`. They hold request lines and errors, never secrets or
  log contents.
- **Daily pilot report:** emailed at 06:00 UTC to the Prod Support address. In UAT that is the test mailbox.
- **Things to watch:**
  - The leak count on the dashboard must stay at 0.
  - AI token use must stay under the daily cap (`GENIE_LLM_DAILY_TOKEN_CAP`).
  - Failed notifications or Jira requests appear on the Notifications page and Review queue, with a retry button.

---

## 16. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Service stops straight away and `err.log` shows `RuntimeError: …` | A startup safety check failed | Read the message. The usual ones are `AUTH_MODE`, a `prod` database in UAT, or real email without `GENIE_UAT_TEST_USERS`. |
| `IM002 Data source name not found` | ODBC Driver 18 missing or misspelled in the connection string | Install the driver and check `pyodbc.drivers()`. |
| `Login failed for user 'CORP\<server>$'` | The service runs as LocalSystem, not the gMSA | Repeat `sc.exe config … obj=` (§8). |
| SSL certificate errors on S3, Jira or the AI platform | Internal CA missing from `corp-ca.pem`, or proxy TLS inspection | Add the root and intermediate certificates and check `GENIE_CA_BUNDLE` and `AWS_CA_BUNDLE`. |
| Browser shows 502.3 | Service not running, or ARR proxy not enabled | `Get-Service GenieAI-UAT`; repeat §9.1. |
| Login page says *Sign-in service unavailable* | `GENIE_SSO_TOKEN_URL` wrong, firewall, or the internal CA missing from `corp-ca.pem` | Check the URL and §10, and test the token URL from the server. |
| Login works but the user gets *You don't have access* | None of their `authorities` matches `GENIE_ROLE_GROUPS` | Compare the group names exactly (case doesn't matter). The audit log shows `auth.denied`. |
| Signed out after every click | The browser refuses the Secure cookie because the site isn't on HTTPS | Always use `https://`; UAT and PROD set the Secure flag. |
| 403 *Your role (…) cannot do this* | The page or action needs a higher role | Expected; add the user to the right AD group, then sign in again. |
| Incidents aren't picked up | `GENIE_INTAKE_ENABLED` is false, the S3 prefix differs from GenieGuard's, or S3 access is denied | Integrations → status; check that the prefix is `uat/` on both sides. |
| A user received a UAT email | Should only happen for UAT test users | **Stop the service, tell security**, check `GENIE_UAT_TEST_USERS`, and see the Notifications page for what was sent. |

---

## 17. Known gaps and risks for UAT

| # | Gap | Effect | Plan |
|---|---|---|---|
| U-1 | **The Windows steps are untested.** This guide, the WinSW file, `web.config` and the smoke-test script were written but never run on Windows. | The first install will find small errors. | Allow a full day for the first install. Fix this guide as you go. |
| U-2 | **SQL Server is untested** (only SQLite so far) | Possible type or SQL differences on first start | §11 step 1; developer available on install day. |
| U-3 | **No database migrations** | Schema changes need SQL applied by hand | Release notes carry the SQL. Add Alembic before PROD. |
| U-4 | **The token's signature isn't checked.** Safe only because the service gets it directly from the token URL over verified TLS | Never set `GENIE_VERIFY_TLS=false` | Keep the CA bundle correct. |
| U-5 | **The failed-login count is kept in memory** | A restart resets the lockout counters | Acceptable for one service process. |
| U-6 | **One process, one server** | No high availability. A restart pauses intake for about 30 s, and GenieGuard falls back to "email support". | Acceptable for the POC. |
| U-7 | **WinSW approval** may take time | Blocks §8 | Ask now (R11). NSSM or a Scheduled Task are fallbacks. |
