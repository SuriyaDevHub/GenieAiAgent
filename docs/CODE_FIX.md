# Code fix suggestions for code findings

Genie Pulse can suggest a change to the Genie Bot's C# code for a **code finding** (a `[WARN]` that repeats in
production runs). It is advice for the Genie developers only: Genie Pulse never changes, commits or pushes code.

## Phase 1 (POC, before Jan 30): paste the code

**Off until InfoSec agrees.** Sending company source code to the AI platform needs InfoSec approval, separate from the
approval for masked logs. Until a manager switches it on, nothing can be sent.

- **Switch on / off:** on any code finding page (*Teach Genie → Findings → Code findings → CF-n*), card *Suggest a
  code fix*. Managers only; switching on needs a note such as the InfoSec approval reference. Recorded in the audit log
  (`code_to_ai.changed`).
- **Who can use it:** L2 (admin) and managers.

**How it works**

1. L2 pastes the C# method involved (optionally the file name, e.g. `Export.cs`, and the line of the problem).
2. **Check (free, no AI):**
   - config files (`<configuration>`, `<connectionStrings>`, `appsettings` JSON) and non-`.cs` file names are refused;
   - anything that looks like a password, key, token, connection string with a login, private key or login inside a
     web address **blocks** the request – the check names the line, never the value;
   - e-mail addresses, web addresses, server names inside strings, file shares (`\\server\share`) and IP addresses are
     replaced by placeholders; personal data (employee numbers, ISINs, …) is masked as everywhere else;
   - at most **300 lines** are sent – for a longer file give the line number and the 300 lines around it are used;
   - the estimated tokens and cost are shown. Nothing has been sent yet.
3. **Suggest a code fix** (one click, cost shown on the button): the AI gets the masked warning, sample lines, task
   names, the Genie exception glossary and the masked code excerpt with its line numbers. It answers with the likely
   cause in the code, the proposed change, a **unified diff**, the risk and tests to run before release.
4. The answer is labelled *AI suggestion – not verified*. **Copy diff** for the developers, or **Use as draft in L2
   notes**. The developers make the change through their normal review.

**What is kept**

- The finding keeps the AI answer and a fingerprint of the code (sha256, file name, line range) – **not the pasted
  code**.
- The AI call record (managers, 90 days) keeps the prompt with the code replaced by
  `<code omitted from this record: N lines a–b, sha256 …>`.
- The audit log records who asked, the fingerprint, the line count and the tokens.
- Jira is unchanged: no code or diff goes to Jira.

**Guards on every call:** the existing leak gate (personal data), the prompt-injection screen (the code is treated as
untrusted data) and the L2 share of the daily AI token cap. The answer is masked and dropped if it contains personal
data or anything that looks like a secret.

## Phase 2 (after the POC): read the file from the internal GitHub

L2 pastes a link to the file instead of the code. A new **read-only GitHub connector** (replaceable with your own, like
the others) reads only that file at a fixed version through the GitHub API – no clone, nothing run. Only the internal
GitHub host and approved Genie bot repos are accepted (no other hosts, no `../`, size limit, no redirects). It signs in
with a read-only service account or GitHub App whose token comes from a Genie Auth passkey – never a user's own Git
login. The same check, masking, cost step and storage rules as Phase 1 apply.

Needs: the GitHub host name, network access from the Windows server, a read-only service account and the repo list.

## Phase 3 (after the POC): find the code automatically

When the bot logs include the file and line (`in Export.cs:line 123`) and the bot version matches a Git tag, Genie
Pulse proposes the file and line itself and reads the code of the version that actually ran.
