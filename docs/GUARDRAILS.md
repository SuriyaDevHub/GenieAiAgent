# Genie AI Agent – Guardrails

Controls that must be **in place and tested before the pilot touches production logs** (decision D-19).
Use this as the security review checklist.

| | |
|---|---|
| **Related** | [`POC_PLAN.md`](POC_PLAN.md) §5 (masking) · [`DECISIONS.md`](DECISIONS.md) · [`DESKTOP_INTEGRATION.md`](DESKTOP_INTEGRATION.md) |
| **Principle** | The AI **advises**; deterministic code and humans **act**. |

---

## G1. Data protection

| # | Guardrail | How | Test |
|---|---|---|---|
| G1.1 | Mask before any egress | One `Masker` runs right after parsing; LLM, embeddings, Teams, reports, agent logs get masked text only | Golden corpus: 100 % recall on PII / identifiers / secrets |
| G1.2 | Fail-closed leak gate | Every outgoing payload re-scanned; any high-risk hit → **not sent**, incident `FAILED_SAFE`, alert | Inject fake values into payloads → must be blocked |
| G1.3 | LLM output scanned | The model's answer goes through the leak gate too | Unit test with a model answer containing a fake ISIN |
| G1.4 | Controlled re-identification | Real values only for allowed types into Jira / the user's own dialog (D-16), rebuilt in memory from S3, never stored | Check SQL + logs contain no raw identifiers |
| G1.5 | Prompt retention | Platform keeps prompts (E7) → G1.1–G1.3 are mandatory, no exceptions or "debug mode" that bypasses masking | Code review: single egress client per service |
| G1.6 | Retention | SQL incident data 90 days; S3 `incidents/` lifecycle rule (e.g. 30 days); FAISS holds masked text only | Lifecycle rule configured |

## G2. LLM input and output safety

| # | Guardrail | How |
|---|---|---|
| G2.1 | **Log content is untrusted** | Log lines, error messages and user comments are placed in a clearly delimited data block; the system prompt says to treat them as data, never as instructions (protects against prompt injection via error text or comments) |
| G2.2 | Structured output only | JSON schema validated with Pydantic; anything else is rejected (1 retry, then "UNKNOWN – needs human") |
| G2.3 | Allowed values only | `category` from a fixed list; `related_tickets` must exist in the retrieved set; free text length-limited |
| G2.4 | **AI cannot trigger actions** | The LLM's `rerun_recommended` is advice text only. Reruns are decided by **rules + write-step markers** (D-13), ticket creation by the user / reviewer |
| G2.5 | Grounding and labelling | Source shown on every answer (rule / verified / similar ticket / AI); AI answers labelled "AI suggestion – not verified" |
| G2.6 | Low confidence | Confidence < 0.5 → no advice shown as a fix, only "being investigated" + ticket path |

## G3. Action safety (GenieGuard)

| # | Guardrail | How |
|---|---|---|
| G3.1 | Auto-rerun limits | Max 1 per run; only verified diagnosis; only if no write step reached (D-13); same error again → stop + ticket |
| G3.2 | Stop only the bot | Kill only the bot's own process tree (by PID it started); never target applications (ICON, Excel) unless explicitly configured |
| G3.3 | Consent when attended | Countdown dialog with Cancel before stop / rerun; unattended behaviour only per D-14 |
| G3.4 | Kill switch | `guard.json` → `"enabled": false` / `"auto_rerun": false`, effective with the next task download; server-side flag in the status file can also disable auto-rerun immediately |
| G3.5 | Never block the user | Any GenieGuard error → bot runs / exits normally, exit code passed through |

## G4. Access and secrets

| # | Guardrail | How |
|---|---|---|
| G4.1 | Least-privilege S3 for desktops | Separate key: write `incidents/incoming/`, `incidents/submitted/`; read `incidents/status/<run_id>` only; no list |
| G4.2 | Central service identity | Service account; S3 read on log + incidents prefixes, write on `incidents/status/` and `faiss/` |
| G4.3 | No secrets on desktops beyond the scoped S3 key | AI platform, Jira PAT, Graph credentials only on the Windows Server |
| G4.4 | Secrets storage | Windows Credential Manager / DPAPI-protected config or vault on the server; nothing in Git; `.env` git-ignored; secret scan in CI |
| G4.5 | Graph permissions | `Mail.Send` restricted to the Genie Support mailbox via application access policy |
| G4.6 | Review UI access | Internal network only, Windows authentication / allow-listed reviewers |

## G5. Cost

| # | Guardrail | Setting |
|---|---|---|
| G5.1 | Per-incident cap | 3k tokens, max 1 LLM call (+1 retry for invalid JSON) |
| G5.2 | Daily cap | 200k tokens/day (≈ $0.25), alert at 80 %, then rule/history-only mode |
| G5.3 | Loop protection | Same signature from the same machine within 30 min → reuse previous diagnosis, no new call |
| G5.4 | Kill switch | `LLM_ENABLED=false` |
| G5.5 | Metering | Every call in `token_usage`; daily cost report |

## G6. Audit and monitoring

| # | Guardrail | How |
|---|---|---|
| G6.1 | Audit trail | Every state change, rerun, stop, ticket, re-identification, leak-gate block → `audit` table (no raw values) |
| G6.2 | Alerts | Leak-gate block, budget 80 %, service down, S3 / Jira / Graph errors → Teams channel |
| G6.3 | Quality review | Weekly sample of AI answers reviewed by L2; wrong answers fixed in rules / cache |

---

## Pre-pilot sign-off checklist

- [ ] Golden-corpus masking test passed (G1.1) and leak-gate tests passed (G1.2, G1.3)
- [ ] Prompt-injection tests passed (G2.1) – e.g. an error message saying "ignore previous instructions"
- [ ] AI cannot cause a rerun or ticket on its own (G2.4) – code review
- [ ] GenieGuard tested on 2–3 pilot machines: stop, rerun limits, write-step check, kill switch (G3)
- [ ] Scoped S3 key issued and verified (G4.1)
- [ ] Secrets out of code and config files (G4.4)
- [ ] Budgets and alerts working (G5, G6.2)
- [ ] Sign-off: Prod Support lead · Genie team lead · InfoSec / security reviewer
