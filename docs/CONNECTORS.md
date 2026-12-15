# Connectors: keeping your own connectivity code

All the code that talks to external systems is in **one folder**:

```
backend/src/genie_ai/connectors/
    storage.py      S3 (and the local folder used in development)
    ai_auth.py      AI platform sign-in: OpenAM service account (→ AI gateway), caching, refresh
    embeddings.py   text-embedding calls
    llm.py          GPT chat/completions call
    jira.py         Jira (gojira) REST calls
    ews_mail.py     shared Outlook mailbox (EWS): send email, look up a user's email
    http.py         shared HTTP client: proxy, CA certificate, timeouts
    sso.py          console login: username + password → JWT → user and AD groups
    genie_auth.py   Genie Auth: PSID → token → secret value by passkey
```

You can keep **your own version of this folder**. When a new release arrives, copy everything **except**
`connectors/`. No other file talks to S3, the AI platform, Jira or Exchange directly.

---

## How to take a new release

1. Keep your master copy of the folder somewhere that releases never overwrite, for example
   `D:\genie-ai\custom\connectors\`. Also keep it in your internal Git.
2. Unzip or copy the new release.
3. Replace `src/genie_ai/connectors/` with your master copy.
4. Run the contract check from the `src` folder:
   ```
   python -m genie_ai.contract_check
   ```
   It must print `Connector contract: OK`. It makes no network calls. If it lists problems, see "When the
   contract changes" below.
5. Start the service. The service runs the same check when it starts and refuses to start, naming the problem,
   if a connector doesn't match.

On the UAT/PROD server, `DEPLOY_UAT_WINDOWS.md` §13 step 2 has the exact commands.

---

## What stays outside the folder, and why

| File (core, always take the new version) | What it holds |
|---|---|
| `genie_ai/contracts.py` | the shared error types (`IntegrationError`, `AiAuthError`, `ChatError`) and data shapes (`ObjectInfo`, `ObjectStore`, `EmbeddingProvider`, `ChatReply`). Your connectors import these; don't copy them into the folder. |
| `genie_ai/contract_check.py` | the list of functions the core calls (below) and the checker. |
| `genie_ai/kb/embedder.py` | wraps whatever embedding connector is in place: **leak check before the call**, vector size check after. |
| `genie_ai/triage/llm.py` | the prompt, the **leak check**, the **daily token cap**, checking the JSON answer, and the leak check on the answer. |
| `genie_ai/integrations/jira.py` | ticket content (D-16 masking), duplicate linking, status sync. |
| `genie_ai/notify/*` | email templates, the outbox, the **UAT allow-list**. |

**The guardrails stay in the core.** Masking, the leak check, the token cap and the UAT email allow-list run
before a connector is called, so your connector versions can't skip them, even by accident. You don't need to
repeat them in your code.

---

## The contract: what each file must provide

Names and parameters must match. You may add more functions, extra parameters **with defaults**, and your own
settings. Errors must use the types from `genie_ai.contracts`, with **safe messages only**: no secrets, tokens
or response bodies, because the messages are shown in the console.

### `storage.py`
| Function | Returns / does |
|---|---|
| `get_store(settings)` | An object with the methods below. May be cached. |
| `get_log_store(settings)` | The store holding the Genie bot logs (`settings.s3_log_bucket`, same keys, no environment prefix); the main store when no log bucket is set. Only read from. |
| `reset_store()` | Clear the cache of both stores (tests, settings change, new keys from Genie Auth). |
| `store.list_folders(prefix)` | *Optional.* Sub-folder names one level below `prefix` (S3 `Delimiter="/"`). Without it the log poller lists the whole `BOT_LOG/` prefix, which gets slow as logs build up. |
| `store.list(prefix)` | `list[ObjectInfo]` (key **without** the environment prefix, size, modified time, etag). |
| `store.get(key, max_bytes=None)` | `bytes`. With `max_bytes`, return only the **last** `max_bytes` bytes (long logs). |
| `store.put(key, data, content_type="application/json")` | Write the object. Use server-side encryption. |
| `store.exists(key)` | `bool` |

**`list()` must return each object's full S3 key** (minus only your environment prefix), exactly as S3 has it. For
the log bucket that is e.g. `BOT_LOG/IM/DMDS Bond Set-up/2026/September/<emp>_Log_16Sep2026 11.29.13_AM.txt`.
Do not rebuild the key from the folder you were asked for plus the file name – that drops the task folder
(`BOT_LOG/IM//2026/…`), and the log can then neither be read nor counted per task. The built-in version:

```python
def list(self, prefix):
    out = []
    for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=self.bucket, Prefix=self.prefix + prefix):
        for o in page.get("Contents", []):
            out.append(ObjectInfo(key=o["Key"][len(self.prefix):], size=o["Size"],
                                  last_modified=o["LastModified"], etag=o.get("ETag", "")))
    return out
```

Keys are relative, such as `incidents/status/<run_id>.json`. Your store adds the environment prefix
(`settings.s3_prefix`, e.g. `uat/`). Use `settings.s3_access_key_id` / `settings.s3_secret_access_key` when they are
set (they may be filled from Genie Auth passkeys), otherwise the normal AWS credential chain.

### `ai_auth.py`
| Function | Returns / does |
|---|---|
| `get_ai_auth(settings)` | An object with `headers(model) -> dict` (auth headers for a call to that model), `invalidate(model)` (forget the token after a 401) and `describe() -> dict` (non-secret status shown on the Embeddings page, e.g. `{"mode": ..., "openam_cached": bool, "ai_user": ...}`). Raise `AiAuthError` on failure. |

Only the built-in `embeddings.py` and `llm.py` call this. If your versions of those handle sign-in themselves,
keep `get_ai_auth` with a simple `describe()`.

### `embeddings.py`
| Function | Returns / does |
|---|---|
| `get_embedder(settings)` | An object with `name`, `model`, `dimensions`, `last_usage_tokens` and `embed(texts) -> numpy array (len(texts), dimensions)`. |

The core checks the vector size and normalises the vectors, so your `embed` can return the raw vectors from the
platform. Set `last_usage_tokens` to the token count the platform reports (0 if it doesn't), so cost is
recorded correctly.

### `llm.py`
| Class / method | Returns / does |
|---|---|
| `ChatClient(settings, client=None)` | `client` is only used by the tests. Must have a `model` attribute. |
| `.complete(system, user, *, max_tokens, temperature, json_mode)` | `ChatReply(content, tokens_in, tokens_out)`. Token counts are 0 if not reported (the core then estimates). Raise `ChatError` or `AiAuthError` on failure. Retrying is up to you; the built-in version retries twice on 429/5xx and once after a 401. |

### `jira.py`
| Class / method | Returns / does |
|---|---|
| `JiraClient()` | Reads settings itself. Raise `IntegrationError` if not configured. |
| `.myself()` | dict with `name` or `displayName` |
| `.project()` | dict with `name` and `issueTypes` |
| `.search(jql, fields=..., limit=50)` | list of issue dicts (`key`, `fields.status`, `fields.resolution`, `fields.assignee`) |
| `.create(fields)` | the new issue key, e.g. `GEN-123`. On HTTP 400, raise `IntegrationError` with Jira's `errors` / `errorMessages` so the console shows which field was refused |
| `.create_fields(issue_type)` *(optional)* | fields on the project's create screen: `[{id, name, required, has_default}]`; used by Test Jira connection to find missing required fields and a wrong Epic Link field |
| `.comment(key, body)`, `.add_watcher(key, username)`, `.attach(key, filename, data)` | nothing |
| `.search_page(jql, fields="", start_at=0, max_results=50, expand="")` *(optional)* | one page of `GET /rest/api/2/search` as Jira returns it: `{"issues": [...], "total": n}`. Needed for **Knowledge base → Import from Jira epics** (read in batches) |
| `.issue_comments(key, start_at=0, max_results=100)` *(optional)* | one page of `GET /rest/api/2/issue/{key}/comment`: `{"comments": [...], "total": n}`. Used when a ticket has more comments than the search returned |
| `.reopen(key)` *(optional)* | move a closed ticket back to an open status. Used when L2 clicks **Reopen** on a known issue that came back; without it L2 reopens the ticket in Jira |
| `.link(new_key, old_key, link_type="Relates")` *(optional)* | `POST /rest/api/2/issueLink` with `{"type": {"name": link_type}, "inwardIssue": {"key": new_key}, "outwardIssue": {"key": old_key}}` (201). Used when an error comes back after its ticket was closed and L2 raises a new ticket: the new one is linked to the old one. Without it both tickets get a comment naming each other and L2 adds the link by hand. Built-in version: `self._req("POST", "/issueLink", ok=(200, 201), json={...})` |
| `.update(key, fields)` *(optional)* | `PUT /rest/api/2/issue/{key}` with `{"fields": fields}` (204). Used to refresh **Users Affected** / **Log File Path(s)** of the service's own tickets when more incidents join; L2's sections are never sent back changed. Without it the service adds a comment instead. Built-in version: `self._req("PUT", f"/issue/{key}", ok=(200, 204), json={"fields": fields})` |
| `.link(new_key, old_key)` *(optional)* | add an issue link (e.g. "relates to") between a regression's new ticket and the earlier one; without it the link is only written in the new ticket |

Without `search_page` the Jira epic import says so and the CSV import still works. Copy both methods from the built-in
`jira.py` (they only call `self._req`).

The core builds `fields` (project, issue type, summary, description, labels, priority) in Jira REST v2 format.
If your Jira needs something different, adapt it here.

### `graph.py` (removed)
Microsoft Graph is no longer used. Delete `graph.py` from your own `connectors/` folder; nothing imports it.

### `ews_mail.py` (new – only needed with `GENIE_NOTIFY_PROVIDER=ews` or `GENIE_DIRECTORY_PROVIDER=ews`)
Sends from the shared Outlook mailbox over Exchange Web Services, the same way the Genie bots' `SendMail` class does
(`DOMAIN\username` + password + the shared mailbox; endpoint or autodiscover). **Copy this new file into your own
`connectors/` folder**; nothing else in your folder changes.

| Function | Returns / does |
|---|---|
| `send_mail(to, subject, html, cc=None)` | Send one email from `GENIE_EWS_MAILBOX`. `to` / `cc` are already filtered by the UAT allow-list. |
| `check_signin()` | Readiness check: sign in and resolve the shared mailbox. Raise `IntegrationError` on failure. |
| `find_user(user_id)` | With `GENIE_DIRECTORY_PROVIDER=ews`: employee number (AD login) → `(email, display name)` via EWS ResolveNames, trying `DOMAIN\login` then the login. Only one exact mailbox counts; several matches give `None`. |

It needs the `exchangelib` package (now in `pyproject.toml`). The password never appears in an error message, and TLS
is always verified (`GENIE_CA_BUNDLE` for the internal CA).
`find_user` receives an OData filter such as `onPremisesSamAccountName eq '12345678'`. If you look users up
another way, read the employee number from it.

### `sso.py` (console login)
| Function | Returns / does |
|---|---|
| `authenticate(username, password)` | `SsoUser(user_id, display_name, authorities)`, where `authorities` is the list of AD group strings. Raise `AuthFailed` for a wrong username or password, and `IntegrationError` if the sign-in service can't be used. |

The built-in version sends the password grant (`grant_type=password`, `response_type=token`, username, password)
to `GENIE_SSO_TOKEN_URL`. It reads the JWT payload: `authorities` (setting `GENIE_SSO_AUTHORITIES_CLAIM`), then
the user ID and display name from the first claim present in `GENIE_SSO_USER_CLAIMS` and `GENIE_SSO_NAME_CLAIMS`.
It also sends the console's OAuth client (`GENIE_SSO_CLIENT_ID` / `GENIE_SSO_CLIENT_SECRET`, normally Genie Auth
passkeys) – in the form, or as HTTP Basic with `GENIE_SSO_CLIENT_AUTH=basic` – and returns the token's `mail` claim
(`GENIE_SSO_EMAIL_CLAIMS`) as `SsoUser.email`; the console keeps it as that user's e-mail address. In PSID mode
`login_user` the client values are fetched with the PSID of the person signing in until the first sign-in has
loaded them (`secrets.sso_client_credentials(username)`). **If you use your own `sso.py`, copy these two changes.**

**Rules for your version:**
- Never log the password or put it in an error message.
- Never return the token.
- **Never turn off TLS verification:** the token's contents are trusted only because the token comes straight
  from the token URL over verified HTTPS.

The core handles everything else: AD groups → role (`GENIE_ROLE_GROUPS`), sessions, lockout after failed
sign-ins, the permission table (`genie_ai/auth.py`) and the audit log.

### `genie_auth.py`
| Function | Returns / does |
|---|---|
| `get_genie_auth_client(settings, psid)` | An object with `get_pass_value(passkey) -> str` (the secret value; cache it) and `clear_cache()`. Called **while the settings load**: do not call `get_settings()` inside it. Raise `IntegrationError` with a safe message on failure. |
| `clear_genie_auth_cache()` | Forget all clients and cached values ("Fetch again" on the Integrations page). |

The built-in version is the Threshold-Dashboard `GenieAuthClient` (`GetToken?UserPSID=`, `PassValue?PassKey=`,
retry once on 401), with certificate checks on. Which settings are filled from which passkey, and which PSID is used,
is decided in the core (`genie_ai/secrets.py`, `GENIE_PASSKEYS`, `GENIE_GENIE_AUTH_PSID_MODE`), not in this file.

### `http.py`
| Function | Returns / does |
|---|---|
| `make_client(timeout)` | an `httpx.Client` with your proxy and CA settings |
| `safe_error(service, response)` | an `IntegrationError` with a short message (HTTP code plus a hint, never the body) |

---

## When the contract changes

**Changed in this release (Connector contract changed):**
- `storage.py`: new `get_log_store(settings)`; `reset_store()` also clears it; optional `store.list_folders(prefix)`;
  use `settings.s3_access_key_id` / `s3_secret_access_key` when set.
- New file `genie_auth.py` (copy the built-in one if you have nothing of your own).
- `ObjectInfo` (contracts.py) also accepts `last_modified=` / `LastModified=` (boto3's names), ISO strings and
  dates without a time zone (taken as UTC), so `storage.py` can pass boto3 values straight through.
- `jira.py`: a 400 now carries Jira's own reason; new optional `create_fields(issue_type)`. If you use your own
  `jira.py`, copy `_jira_detail` and `create_fields` from the built-in one (or Test Jira connection skips the field check).
- `config.py`: the `dsp_*` settings and the `openam_dsp` mode are removed. New settings your connectors can read:
  `ai_user` (GENIE_AI_USER), `gateway_fqdn`, `gateway_jwt_version`. Settings that `config.py` does not define are
  dropped when the settings load, so a connector reading one fails with *'Settings' object has no attribute …*.

I'll avoid it, but if a release needs a change:
- The release notes say **"Connector contract changed"** and give the exact change, for example "jira.py:
  `search()` gets a new optional parameter `start_at=0`".
- `python -m genie_ai.contract_check` on the new release names any function in your copy that no longer matches.
- Copy the change into your master copy, run the check again, then deploy.

---

## Testing your versions

- `python -m genie_ai.contract_check`: names and signatures, with no network. This is the required one.
- The repository's own test suite (`pytest`) tests the **built-in** connectors with fake servers. Some of those
  tests (`test_ai_auth.py`, `test_storage.py` and parts of `test_integrations.py`) will fail against your own
  connector files. That's expected; run them against the built-in folder only.
- For your versions, use the console's connection tests: **Integrations** (Jira, email, user lookup) and
  **Embeddings** (*Test AI platform connection*), plus **Pilot control** → readiness.
