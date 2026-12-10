# Prompts – Future-State Workflow / Architecture Diagrams

Paste the prompt below into an image / diagram generator (ChatGPT, Gemini, Copilot Designer,
Excalidraw AI, draw.io AI, etc.).

---

## 000. Full system design version (v5 – latest, row-aligned and scenario-coloured for readability)

Why v5: in v4 the arrows between the GenieGuard modules, the dialogs, the S3 folders and the AI service
crossed each other and the numbers were scattered. v5 fixes this with three layout rules:
(1) **row alignment** – each GenieGuard module sits on the same horizontal row as the S3 folder it uses and the central service that answers it, so every exchange is a straight left-right arrow;
(2) **scenario colours** – each scenario has its own arrow colour and step letters (A1, B1 …);
(3) **dialogs moved** out of the middle into a "What the user sees" strip at the bottom.

```text
Create a system-design-grade architecture diagram, landscape 16:9, very high resolution, in the style of a
cloud/enterprise reference architecture used in design reviews. READABILITY IS THE TOP PRIORITY.

TITLE: "Genie Bot – Future State Architecture: Agentic AI L1 Production Support"
SUBTITLE: "C#/.NET RPA bots on user desktops • central AI triage service • AWS S3 • internal AI platform • closed-loop resolution"

=====================================================================
LAYOUT RULES (follow strictly)
=====================================================================
- Overall structure, top to bottom:
    (a) Title
    (b) LAUNCH BAR (one horizontal row across the top)
    (c) MAIN GRID: 4 vertical columns × 7 horizontal rows
    (d) "What the user sees" strip (4 dialog mock-ups)
    (e) Incident lifecycle strip
    (f) Bottom row: Legend (left) • Failure category strip (centre) • Non-functional panel (right)
- MAIN GRID columns, left to right, each drawn as a dashed TRUST BOUNDARY with its title at the top:
    Column 1 "TB1 – User Desktop (Windows 11): GenieGuard"        (blue)
    Column 2 "TB3 – AWS S3 bucket (encrypted) – message folders"   (teal)
    Column 3 "TB4 – Central AI Support Service (Windows Server, Python)" (purple)
    Column 4 "TB5 – Internal Organisation Services"               (orange)
- MAIN GRID rows: each row is a thin, very light grey horizontal band with a row label on the far left
  (R1 … R7). Every box in a row is vertically centred on that row.
- ARROWS between columns are STRAIGHT HORIZONTAL lines inside their row. No diagonal arrows. No arrow may
  cross another row or pass behind a box. Vertical arrows are allowed only INSIDE a column.
- Each arrow carries a coloured step badge (e.g. "B2") plus a short label "protocol – payload".
- Leave generous whitespace between columns (at least the width of a badge + label).
- Flat style, white background, rounded rectangles for services, cylinders for data stores, folder icons
  for S3 folders, person icons for actors, generic icons only (no logos). All text large, sharp, correctly spelled.

=====================================================================
SCENARIO COLOURS (arrows and step badges)
=====================================================================
  A  Launch & pre-flight        – BLUE
  B  Detect & diagnose          – PURPLE
  C  Fix & verify               – GREEN
  D  Ticket & follow-up         – RED
  E  Dependency outage          – ORANGE
  F  Learning                   – GREY
Arrow style: solid = synchronous call, dashed = asynchronous / polling / event, dotted = monitoring / reminder.
Data tags on arrows: small grey "RAW" tag on desktop → S3 incident upload; small red "MASKED" tag on every
arrow leaving the central service.

=====================================================================
(b) LAUNCH BAR – top row, left to right, blue arrows, inside a dashed boundary "TB1 – User Desktop" that
continues down into Column 1, with a small grey boundary "TB2 – Existing Genie Platform" on the right end
=====================================================================
 [Business Ops User] --A1--> [Genie batch file] --A1--> [Wrapper.exe (launcher)] --A2--> [Bot task list
 (tasks allocated to the user)] --A2--> [Task package on C:\ : Bot.exe + config + GenieGuard.exe + guard.json + rules.yaml]
 TB2 box at the right end: [Genie Server – task allocation • task package distribution • scoped S3 credentials (passkey)]
 with a dashed blue arrow from Genie Server back to Wrapper.exe and Task package labelled "A1/A2 HTTPS download".
 A short vertical blue arrow "A3 start" goes from the Task package down into Column 1, row R1.

=====================================================================
(c) MAIN GRID – row by row (Column 1 | Column 2 | Column 3 | Column 4)
=====================================================================
R1 "Pre-flight"
  C1: [GG-4 Pre-flight Dependency Check]
  C2: [status/dependencies.json – live dependency status]
  C3: [Dependency Monitor – health probes • outage correlation • outage lifecycle]
  C4: [Bot dependencies – REST APIs, ICON, SSO]
  Arrows: C2 → C1 "A3 S3 GET – outage status" (blue, dashed)
          C3 → C2 "E3 S3 PUT – outage open / recovered" (orange)
          C3 → C4 "E1 HTTPS – health probes" (orange, dotted)

R2 "Run & watch" (local only – no S3)
  C1: [GG-1 Process Supervisor – child process, exit code] → launches → [Bot.exe – WinForms RPA (ICON, Excel, APIs)]
      [Local log file] (cylinder) with dashed arrow to [GG-2 Log Tailer – read-only, line by line]
      [GG-3 Hang & Loop Detector – Not Responding, no log, repeated error]
      Note chip: "GenieGuard is a separate process – stays responsive when the bot freezes; never blocks the bot"
  C2: empty
  C3: [Review & Status Web UI (Prod Support)]
  C4: [Prod Support (L1)] [Genie L2 Team] [Dependency Owner Teams] (person icons)
  Arrows: inside C1 only: "A4 launch & monitor", "B1 error / hang / loop → stop bot (consent if attended)" (purple)

R3 "Report incident"
  C1: [GG-5 Incident Packager & Uploader – log + meta.json, run_id]
  C2: [incidents/incoming/{run_id}]
  C3: TOP of a tall box [AI Triage Pipeline] that spans rows R3 and R4. Inside it, top to bottom:
        "Intake Poller (15–30 s, dedup by run_id)"
        "Log Parser – stack trace, failed step, write-step flag"
        "PII Masking + Egress Leak Gate (fail-closed)" (red shield)
        "Triage chain: 1 Dependency outage → 2 Verified-answer cache → 3 Rule engine → 4 Vector search (FAISS) → 5 LLM only if needed (1 call, JSON)"
        "Token Budget & Metering – per-incident / daily cap • kill switch"
        "Decision Engine & Template Generator – category → action, pre-filled ticket"
  C4: [Internal AI Platform – GPT + text-embedding (OpenAM token)]
  Arrows: C1 → C2 "B2 S3 PUT – incident package" (purple, RAW tag)
          C2 → C3 "B3 S3 GET – poll new incidents" (purple, dashed)
          C3 → C4 "B4 HTTPS – LLM / embedding call, only on miss" (purple, MASKED tag), with a return arrow "JSON result"

R4 "Answer to user"
  C1: [GG-6 Result Poller & Dialog]
  C2: [incidents/status/{run_id}.json – diagnosis & actions]
  C3: BOTTOM of the AI Triage Pipeline box (Decision Engine)
  C4: empty
  Arrows: C3 → C2 "B5 S3 PUT – answer" (purple, MASKED tag)
          C2 → C1 "B6 S3 GET – poll answer → show Result dialog (see screen 1)" (purple, dashed)

R5 "Fix & verify"
  C1: [GG-7 Action Executor – safe auto-rerun / user 'Done – Rerun now' / relaunch later]
      [GG-8 Pending Incident Tracker – links next run of the same task (24 h) to the open incident]
      [GG-9 Run Outcome Reporter – success / failure of the linked rerun]
  C2: [incidents/outcome/{run_id}.json – rerun result]
  C3: [Resolution Verifier – success = RESOLVED • same error = FIX FAILED → offer ticket • no rerun in 24 h → follow-up email]
  C4: [Microsoft 365 – Graph Mail + Teams]
  Arrows: inside C1: "C1 rerun linked to failed run (parent_run_id)" (green)
          C1 → C2 "C2 S3 PUT – outcome" (green)
          C2 → C3 "C3 S3 GET – verify" (green, dashed)
          C3 → C4 "C4 Graph Mail – follow-up if no rerun" (green, MASKED tag)
          From Resolution Verifier a short vertical red arrow down to R6 labelled "FIX FAILED → D1"

R6 "Raise ticket"
  C1: [GG-7 Action Executor – submit reviewed ticket]
  C2: [incidents/submitted/{run_id} – user-reviewed ticket]
  C3: [Notification & Integration Service – Jira create / dedup, attach masked log, email, Teams]
  C4: [Jira (gojira) – Genie L2 queue]  and  [Active Directory (LDAP) – employee no. → email]
  Arrows: C1 → C2 "D1 S3 PUT – submit" (red)
          C2 → C3 "D2 S3 GET" (red, dashed)
          C3 → C4 Jira "D3 Jira REST (PAT) – create or add user to existing ticket" (red, MASKED tag)
          C3 → C4 AD "D4 LDAP – user email" (red)
          C3 → C2-R4 is NOT drawn; instead the acknowledgement is written in R7

R7 "Ticket follow-up"
  C1: [GG-6 Ticket banner at next launch]
  C2: [status/users/{user}/tickets.json – user's ticket status]
  C3: [Ticket Tracker & SLA Watch – Jira status sync, user updates, auto-reopen, SLA reminders]
  C4: (same Jira box, extended down) and (same Microsoft 365 box, extended down) – or small repeated icons
  Arrows: C4 Jira → C3 "D5 webhook / poll – Assigned, Needs info, Resolved" (red, dashed)
          C3 → C2 "D6 S3 PUT – ticket status" (red, MASKED tag)
          C2 → C1 "D7 S3 GET – show 'GEN-456: In progress' (see screen 4)" (red, dashed)
          C3 → C4 M365 "D8 Graph Mail / Teams – ack with ticket key + SLA, status emails" (red, MASKED tag)
          C3 → C4 Teams "D9 SLA-at-risk reminder to Genie L2" (red, dotted)
          From Ticket Tracker a short vertical green arrow up to R5 labelled "D10 resolved → user reruns → verified (C2–C3)"

Data stores row (below R7, inside Column 3 only):
  Cylinder [SQL Server – genie_ai: runs, incidents, outcomes, tickets, signatures, dependency incidents, audit, token usage]
  Cylinder [FAISS index – local disk, masked ticket embeddings]
  Config chips: "rules.yaml • dependencies.yaml • masking.yaml"
  Box [Feedback Loop – verified fixes → cache • fix success rate • resolved tickets → index]
  In Column 2 on the same row: [faiss/v{n} – index snapshots]
  Arrows: Feedback Loop → SQL / FAISS "F1 approved by Prod Support in Review UI" (grey)
          Feedback Loop → faiss/v{n} "F2 S3 PUT – snapshot" (grey, MASKED tag)
  Outage alert: from Dependency Monitor (R1) a short orange vertical arrow inside Column 3 down to
  Notification service is NOT drawn; instead draw an orange arrow in R1 from Dependency Monitor to
  Column 4 people "E2 one alert to Prod Support & owner team (Teams/email)". And a note on R1: "E4 recovered → users notified, safe reruns released".

=====================================================================
(d) "WHAT THE USER SEES" strip – 4 small Windows-style dialog mock-ups in a row, numbered screens,
connected by thin grey arrows, each with the scenario badge that produces it
=====================================================================
 Screen 1 (B6) "Result":
   "Not a bot problem – Pricing API unavailable since 09:10. Owner team informed."
   Buttons: [Done – Rerun now] [Raise Ticket] [Close]
 Screen 2 (C3) "Verified":
   "Rerun completed successfully – issue resolved. Thank you!"   Button: [OK]
 Screen 3 (D3/D8) "Ticket raised":
   "Ticket GEN-456 raised. Genie L2 will respond within <SLA>. You will get email updates."   Button: [OK]
 Screen 4 (D7) "Next launch banner":
   "Your ticket GEN-456 for IM PROD: In progress"

=====================================================================
(e) INCIDENT LIFECYCLE strip (thin, green)
=====================================================================
 Detected → Diagnosed → Fix suggested → Rerun → Verified resolved
 Branch from "Rerun": Fix failed → Ticket raised → L2 in progress → Resolved → dashed arrow back to "Rerun"

=====================================================================
(f) BOTTOM ROW
=====================================================================
LEGEND (left): arrow styles (solid / dashed / dotted), the six scenario colours with names (A–F),
RAW and MASKED tags, dashed trust boundary.

FAILURE CATEGORY strip (centre) titled "Failure category → owner → action", six coloured cards:
  "External dependency → owner team → wait & auto-rerun (no bot ticket)"
  "User machine → user → guided self-fix"
  "Access → user / access team → reset or request"
  "Data / input → user → fix input & rerun"
  "Bot defect → Genie L2 → Jira ticket"
  "Unknown → L2 → investigate"

NON-FUNCTIONAL & GUARDRAILS panel (right):
  "Security: PII masked before any egress • fail-closed leak gate • least-privilege S3 keys • secrets only on server"
  "AI safety: logs = untrusted data • JSON schema output • AI advises, rules act"
  "Reliability: GenieGuard never blocks the bot • email fallback • idempotent run_id • fixes verified by rerun • tickets acknowledged + SLA watch"
  "Cost: 0 tokens for most failures • ~2k tokens per AI diagnosis • daily cap + kill switch"
  "Observability: audit trail • token metering • fix success rate • ticket-avoidance metrics"
  "Latency: answer to user < 60 s"

=====================================================================
SCENARIO GUIDE (small numbered text box at the top-right, under the title)
=====================================================================
 A Launch: A1 run batch → Wrapper • A2 pick task → package to C:\ • A3 pre-flight outage check • A4 launch & monitor bot
 B Diagnose: B1 detect & stop • B2 upload • B3 intake • (mask + triage) • B4 LLM only if needed • B5 answer • B6 dialog
 C Verify: C1 linked rerun • C2 outcome • C3 verified / fix failed • C4 follow-up email
 D Ticket: D1 submit • D2 intake • D3 Jira • D4 AD • D5 Jira status • D6–D7 status to user • D8 emails • D9 SLA reminder • D10 resolved → rerun
 E Outage: E1 probes • E2 one alert • E3 status file • E4 recovered → rerun
 F Learn: F1 approve → cache + index • F2 snapshot

Do not add components that are not listed. Do not draw diagonal arrows between columns.
Do not show real names, employee numbers, ISINs, hostnames or URLs.
```

### If the image is still too dense
Generate it as two images with the same prompt, adding at the end:
- Image 1: "Draw only the LAUNCH BAR, rows R1–R4, screen 1, legend and scenario guide (scenarios A, B, E)."
- Image 2: "Draw only rows R5–R7, the data stores row, screens 2–4, lifecycle strip and failure category strip (scenarios C, D, F)."

---

## 00. Full system design version (v4 – latest, includes fix verification and ticket follow-up)

```text
Create a system-design-grade, landscape 16:9 architecture diagram, in the style of a cloud/enterprise
reference architecture used in design reviews.

TITLE: "Genie Bot – Future State Architecture: Agentic AI L1 Production Support"
SUBTITLE: "C#/.NET RPA bots on user desktops • central AI triage service • AWS S3 • internal AI platform • closed-loop resolution"

VISUAL RULES
- White background, flat style, thin dark-grey outlines, rounded rectangles for services, cylinders for
  data stores, folder icons for S3 prefixes, person icons for actors, generic icons only (no logos).
- Draw TRUST BOUNDARIES as large dashed rectangles with a label in the top-left corner.
- Every arrow is numbered (circled number) AND labelled with protocol + payload. Each number appears only once.
- Solid arrow = synchronous call, dashed arrow = asynchronous / polling / event, dotted grey arrow = monitoring / reminders.
- Colour coding: blue = desktop components, grey = existing Genie platform, teal = storage,
  purple = AI support service, orange = external systems, red = security controls, green = user-facing outcomes.
- A small red "MASKED" tag on every arrow that carries data out of the central service,
  and a small grey "RAW" tag on arrows that carry raw logs inside the boundary.
- Labels short and exact; minimum readable font; no spelling mistakes; no duplicated labels.
- Legend in the bottom-left: arrow types, colours, MASKED/RAW tags, trust boundary.

TRUST BOUNDARY 1 – "User Desktop (Windows 11) – per bot task" (blue, left)
Top section (launch):
  - Actor: "Business Ops User"
  - "Genie batch file" → "Wrapper.exe (launcher)" → "Bot task list (tasks allocated to the user)"
  - "Task package on C:\ : Bot.exe + config + GenieGuard.exe + guard.json + rules.yaml"
  - "GenieGuard.exe (separate process, no AI)" → launches → "Bot.exe – WinForms RPA (ICON, Excel, APIs)"
  - Data store icon: "Local log file" with a dashed arrow to GenieGuard labelled "tail (read-only)"
Bottom section: a tall box "GenieGuard modules" with numbered chips connected top to bottom:
  "GG-1 Process Supervisor – child process, exit code"
  "GG-2 Log Tailer – line by line"
  "GG-3 Hang & Loop Detector – Not Responding, no log, repeated error"
  "GG-4 Pre-flight Dependency Check"
  "GG-5 Incident Packager & Uploader"
  "GG-6 Result Poller & Dialog – buttons: [Done – Rerun now] [Raise Ticket] [Close]"
  "GG-7 Action Executor – safe auto-rerun, user rerun after fix, submit ticket"
  "GG-8 Pending Incident Tracker – links next run of same task (24 h) to the open incident"
  "GG-9 Run Outcome Reporter – success / failure of linked rerun"
Two small dialog mock-ups beside the modules box:
  Dialog A "Result": "Not a bot problem – Pricing API unavailable since 09:10. Owner informed. [Done – Rerun now] [Raise Ticket] [Close]"
  Dialog B "After ticket submit": "Ticket GEN-456 raised • Genie L2 will respond within <SLA> • Email updates on every status change"
Note chip on GenieGuard: "Never blocks the bot • stays responsive if bot freezes"

TRUST BOUNDARY 2 – "Existing Genie Platform" (grey, top centre)
  - "Genie Server": "task allocation • task package distribution • scoped S3 credentials (passkey)"

TRUST BOUNDARY 3 – "AWS (S3 bucket, encrypted)" (teal, centre)
  One bucket with prefixes as folder icons:
  - "logs/ – end-of-run logs (existing)"
  - "incidents/incoming/{run_id} – log + meta.json"
  - "incidents/submitted/{run_id} – user-reviewed ticket"
  - "incidents/status/{run_id}.json – diagnosis & actions"
  - "incidents/outcome/{run_id}.json – rerun result"
  - "status/dependencies.json – live dependency status"
  - "status/users/{user}/tickets.json – user's ticket status"
  - "faiss/v{n} – vector index snapshots"
  Small note: "Desktop key: write incoming / submitted / outcome; read own status only"

TRUST BOUNDARY 4 – "Central AI Support Service (Windows Server, Python, corporate network)" (purple, centre-right)
  Services top to bottom:
  - "Intake Poller (15–30 s, dedup by run_id)"
  - "Log Parser – .NET stack traces, failed step, write-step flag"
  - "PII Masking Engine + Egress Leak Gate (fail-closed)" (red shield)
  - "Triage Orchestrator" with an inner ordered chain of chips:
      "1 Dependency outage" → "2 Verified-answer cache" → "3 Rule engine" → "4 Vector search (FAISS)" → "5 LLM (only if needed, 1 call, JSON)"
    with an attached small box "Token Budget & Metering – per-incident / daily cap • kill switch"
  - "Decision Engine & Template Generator – category → action, pre-filled ticket"
  - "Resolution Verifier – rerun success = RESOLVED • same error = FIX FAILED → ticket • no rerun in 24 h → follow-up"
  - "Notification & Integration Service – Jira, Graph Mail, Teams; ticket dedup"
  - "Ticket Tracker & SLA Watch – Jira status sync, user updates, auto-reopen, SLA reminders"
  - "Dependency Monitor – health probes • outage correlation • outage lifecycle"
  - "Review & Status Web UI (Prod Support)"
  - "Feedback Loop – verified fixes → cache, fix success rate, resolved tickets → index"
  Data stores at the bottom of this boundary:
  - Cylinder "SQL Server – genie_ai (runs, incidents, outcomes, tickets, signatures, dependency incidents, audit, token usage)"
  - Cylinder "FAISS index (local disk, masked ticket embeddings)"
  - Config chips: "rules.yaml • dependencies.yaml • masking.yaml"

TRUST BOUNDARY 5 – "Internal Organisation Services" (orange, right)
  - "Internal AI Platform – GPT (chat) + text-embedding" (OpenAM token)
  - "Jira (gojira) – Genie L2 queue"
  - "Microsoft 365 – Graph Mail + Teams"
  - "Active Directory (LDAP) – employee no. → email"
  - "Bot dependencies – REST APIs, ICON, SSO"
  Actors at the bottom: "Prod Support (L1)", "Genie L2 Team", "Dependency Owner Teams"

NUMBERED FLOWS (label each arrow with number + protocol + payload)
 Launch
  1  User runs batch file → Wrapper.exe downloaded from Genie Server (HTTPS)
  2  User selects a task from the Bot task list → task package downloaded to C:\ (HTTPS)
  3  Wrapper.exe starts GenieGuard → pre-flight read of status/dependencies.json (S3 GET)
  4  GenieGuard launches Bot.exe as child process; tails local log; monitors process state
 Detection & triage
  5  Error / exit code ≠ 0 / Not Responding / repeated error → GenieGuard stops the bot (consent if attended)
  6  Incident package → incidents/incoming/{run_id} (S3 PUT, RAW)
  7  Intake Poller reads new packages (S3 LIST/GET, async)
  8  Parse → mask → leak gate
  9  Triage chain 1→5; LLM only on miss (HTTPS, MASKED, JSON)
 10  Vector search (FAISS) + metadata (SQL, ODBC)
 11  Decision → incidents/status/{run_id}.json (S3 PUT)
 12  GenieGuard polls status (S3 GET) → Result dialog to user
 Resolution & verification
 13  Verified fix + no write step reached → safe auto-rerun (max 1)
 14  User applies the fix → "Done – Rerun now" or relaunches task later → rerun linked to failed run (parent_run_id)
 15  GG-9 → incidents/outcome/{run_id}.json (S3 PUT)
 16  Resolution Verifier: success → RESOLVED (verified) | same error → FIX FAILED → offer ticket | no rerun → follow-up email
 Ticket & follow-up
 17  Raise Ticket → user reviews pre-filled template → incidents/submitted (S3 PUT)
 18  Notification & Integration → Jira REST (PAT): create ticket, user as reporter/watcher; duplicate → add user to existing ticket; attach masked log
 19  Acknowledgement to user: dialog B + email with ticket key and SLA (Graph Mail; email via LDAP)
 20  Jira → Ticket Tracker (webhook / poll): Assigned, Needs info, Resolved → email/Teams to user + status/users/{user}/tickets.json → shown by GenieGuard at next launch
 21  Ticket resolved → user asked to rerun → verified by 15–16 → close, or auto-reopen ticket
 22  Ticket Tracker → Teams reminder to Genie L2 when SLA at risk (dotted)
 Dependency outage
 23  Dependency Monitor probes APIs (HTTPS, dotted) + correlates failures across users → outage OPEN → one alert to Prod Support & owner team → status/dependencies.json (S3 PUT)
 24  Other users' GenieGuards see the outage in pre-flight; on RECOVERED → users notified, safe reruns released
 Learning
 25  Verified resolutions & resolved tickets → Prod Support approval in Review UI → verified-answer cache (SQL) + FAISS re-index → snapshot faiss/v{n} (S3 PUT)

INCIDENT LIFECYCLE STRIP (thin horizontal strip above the outcome strip)
  Detected → Diagnosed → Fix suggested → Rerun → Verified resolved
  Branch from "Rerun": Fix failed → Ticket raised → L2 in progress → Resolved → dashed arrow back to "Rerun"

CROSS-CUTTING PANEL (right edge, narrow, titled "Non-functional & guardrails")
  - "Security: PII masked before any egress • fail-closed leak gate • least-privilege S3 keys • secrets only on server"
  - "AI safety: logs treated as untrusted data • JSON schema output • AI advises, rules act"
  - "Reliability: GenieGuard never blocks the bot • fallback to email support • idempotent run_id • fixes verified by rerun • tickets never lost (ack + SLA watch)"
  - "Cost: 0 tokens for most failures • ~2k tokens per AI diagnosis • daily cap + kill switch"
  - "Observability: audit trail • token metering • fix success rate • ticket-avoidance metrics"
  - "Latency: answer to user < 60 s"

OUTCOME STRIP (bottom, green) titled "Failure category → owner → action":
  "External dependency → owner team → wait & auto-rerun (no bot ticket)" |
  "User machine → user → guided self-fix" |
  "Access → user / access team → reset or request" |
  "Data / input → user → fix input & rerun" |
  "Bot defect → Genie L2 → Jira ticket" |
  "Unknown → L2 → investigate"

Do not add components that are not listed. Do not show real names, employee numbers, ISINs, hostnames or URLs.
```

---

## 0. System design version (v3 – recommended for architecture review)

```text
Create a system-design-grade, landscape 16:9 architecture diagram, in the style of a cloud/enterprise
reference architecture used in design reviews.

TITLE: "Genie Bot – Future State Architecture: Agentic AI L1 Production Support"
SUBTITLE: "C#/.NET RPA bots on user desktops • central AI triage service • AWS S3 • internal AI platform"

VISUAL RULES
- White background, flat style, thin dark-grey outlines, rounded rectangles for services, cylinders for
  data stores, folder icons for S3 prefixes, person icons for actors, generic icons only (no logos).
- Draw TRUST BOUNDARIES as large dashed rectangles with a label in the top-left corner.
- Every arrow is numbered (circled number) AND labelled with protocol + payload, e.g. "HTTPS PUT – incident pkg".
- Solid arrow = synchronous call, dashed arrow = asynchronous / polling / event, dotted grey arrow = monitoring.
- Colour coding: blue = desktop components, grey = existing Genie platform, teal = storage,
  purple = AI support service, orange = external systems, red = security controls, green = user-facing outcomes.
- A small red "MASKED" tag on every arrow that carries data out of the central service,
  and a small grey "RAW" tag on arrows that carry raw logs inside the boundary.
- Labels short and exact; minimum readable font; no spelling mistakes.
- Legend in the bottom-left: arrow types, colours, MASKED/RAW tags, trust boundary.

TRUST BOUNDARY 1 – "User Desktop (Windows 11) – per bot task" (blue, left)
Components top to bottom:
  - Actor: "Business Ops User"
  - "Genie batch file" → "Wrapper.exe (launcher)" → "Bot task list (tasks allocated to the user)"
  - "Task package on C:\ : Bot.exe + config + GenieGuard.exe + guard.json + rules.yaml"
  - "GenieGuard.exe – desktop companion (separate process, no AI)" with sub-modules as small stacked chips:
      "Process supervisor (child process, exit code)"
      "Log tailer (read-only, line by line)"
      "Hang & loop detector (Not Responding, no log, repeated error)"
      "Pre-flight dependency check"
      "Incident packager & uploader"
      "Result dialog: Rerun / Raise ticket"
      "Safe rerun controller (write-step check, max 1)"
  - "Bot.exe – WinForms RPA" (drives target apps: ICON, Excel, APIs)
  - Data store icon: "Local log file"
  - Note chip on GenieGuard: "Never blocks the bot • stays responsive if bot freezes"

TRUST BOUNDARY 2 – "Existing Genie Platform" (grey, top centre)
  - "Genie Server": "task allocation • task package distribution • scoped S3 credentials (passkey)"

TRUST BOUNDARY 3 – "AWS (S3 bucket, encrypted)" (teal, centre)
  One bucket with prefixes as folder icons:
  - "logs/ – end-of-run logs (existing)"
  - "incidents/incoming/{run_id} – log + meta.json"
  - "incidents/submitted/{run_id} – user-reviewed template"
  - "incidents/status/{run_id}.json – answer for GenieGuard"
  - "status/dependencies.json – live dependency status"
  - "faiss/v{n} – vector index snapshots"
  Small note: "Desktop key: write incoming/submitted, read own status only"

TRUST BOUNDARY 4 – "Central AI Support Service (Windows Server, Python, corporate network)" (purple, centre-right)
  Pipeline left to right (services as boxes):
  - "Intake Poller (15–30 s)"
  - "Log Parser (.NET stack traces, runs, failed step, write-step flag)"
  - "PII Masking Engine" + "Egress Leak Gate" (red shield, fail-closed)
  - "Triage Orchestrator" with an inner ordered chain of chips:
      "1 Dependency outage" → "2 Verified-answer cache" → "3 Rule engine" → "4 Vector search (FAISS)" → "5 LLM (only if needed, 1 call, JSON)"
  - "Token Budget & Metering" (small box attached to the LLM chip, label "cap per incident / per day • kill switch")
  - "Decision Engine (category → action: message, rerun, ticket)"
  - "Template Generator"
  - "Notification & Integration Service (Jira, Email, Teams)"
  - "Dependency Monitor (health probes • outage correlation • outage lifecycle)"
  - "Review & Status Web UI (Prod Support)"
  - "Feedback Loop (approved fixes → cache, resolved tickets → index)"
  Data stores at the bottom of this boundary:
  - Cylinder "SQL Server – genie_ai schema (runs, incidents, signatures, dependency incidents, audit, token usage)"
  - Cylinder "FAISS index (local disk, masked ticket embeddings)"
  - Config chips: "rules.yaml • dependencies.yaml • masking.yaml"

TRUST BOUNDARY 5 – "External / Enterprise Services" (orange, right)
  - "Internal AI Platform – GPT (chat) + text-embedding" (auth via OpenAM token)
  - "Jira (gojira) – L2 queue"
  - "Microsoft 365 – Graph Mail + Teams"
  - "Active Directory (LDAP) – employee no. → email"
  - "Bot dependencies – REST APIs, ICON, SSO"
  Actors: "Prod Support (L1)", "Genie L2 Team", "Dependency Owner Teams"

NUMBERED FLOWS (label each arrow with number + protocol + payload)
 Launch
  1  User runs batch file → Wrapper.exe downloaded from Genie Server (HTTPS)
  2  User selects a task from the Bot task list → task package downloaded to C:\ (HTTPS)
  3  Wrapper.exe starts GenieGuard.exe with the task → GenieGuard reads status/dependencies.json (S3 GET, pre-flight)
  4  GenieGuard launches Bot.exe as a child process; tails local log; monitors process state
 Detection
  5  On error / exit code ≠ 0 / Not Responding / repeated error → GenieGuard stops the bot (with consent if attended)
  6  Incident package uploaded → incidents/incoming/{run_id} (S3 PUT, RAW)
 Triage
  7  Intake Poller lists & reads new packages (S3 LIST/GET, async 15–30 s)
  8  Parse → mask → leak gate
  9  Triage chain 1→5; LLM call only on miss (HTTPS, MASKED, JSON response)
 10  Vector search against FAISS; metadata from SQL (ODBC)
 11  Decision Engine writes answer → incidents/status/{run_id}.json (S3 PUT, MASKED except user's own business IDs)
 Resolution
 12  GenieGuard polls status (S3 GET) → shows result dialog to user
 13a Verified fix + no write step reached → safe auto-rerun of Bot.exe (max 1)
 13b Bot defect / unknown → user reviews pre-filled template → incidents/submitted → Jira ticket via REST (PAT) + attachment
 14  Email / Teams notifications via Microsoft Graph; user email resolved via LDAP
 Dependency outage path
 15  Dependency Monitor probes APIs (HTTPS health checks, dotted) + correlates failures across users
 16  Outage OPEN → one Teams/email alert to Prod Support & owner team → status/dependencies.json updated (S3 PUT)
 17  Other users' GenieGuards see the outage in pre-flight before the bot runs; on RECOVERED → users notified, safe reruns released
 Feedback
 18  Ticket resolved (Jira REST sync) → Prod Support approves root cause → verified-answer cache (SQL) + FAISS re-index → snapshot to faiss/v{n} (S3 PUT)

CROSS-CUTTING PANEL (right edge, narrow, titled "Non-functional & guardrails")
  - "Security: PII masked before any egress • fail-closed leak gate • least-privilege S3 keys • secrets only on server"
  - "AI safety: logs treated as untrusted data • JSON schema output • AI advises, rules act"
  - "Reliability: GenieGuard never blocks the bot • fallback to email support • idempotent run_id"
  - "Cost: 0 tokens for most failures • ~2k tokens per AI diagnosis • daily cap + kill switch"
  - "Observability: audit trail • token metering • outage & ticket-avoidance metrics"
  - "Latency: answer to user < 60 s"

OUTCOME STRIP (bottom, green) titled "Failure category → owner → action":
  "External dependency → owner team → wait & auto-rerun (no bot ticket)" |
  "User machine → user → guided self-fix" |
  "Access → user / access team → reset or request" |
  "Data / input → user → fix input & rerun" |
  "Bot defect → Genie L2 → Jira ticket" |
  "Unknown → L2 → investigate"

Do not add components that are not listed. Do not show real names, employee numbers, ISINs, hostnames or URLs.
```

---

## 1. Management version (v2 – recommended for managers and team)

Tip: image generators render short labels best. Keep the labels exactly as written.

```text
Create a clean, professional, landscape 16:9 workflow infographic for a management presentation.

TITLE: "Genie Bot – Future State: AI-Assisted L1 Support"
SUBTITLE: "Every failure explained to the user in under a minute – only real bot defects reach the support team"

STYLE
- Modern flat corporate infographic, white background, generous spacing, large readable text.
- Simple generic icons only (person, laptop, list, download, shield, robot, magnifier, bell, ticket, chat, checkmark). No real logos.
- Numbered circular step badges. Short labels (max 6 words per box). No paragraphs.
- Colours: blue = user journey, green = GenieGuard (desktop companion), purple = AI support service, orange = outage / external systems, red = defects, teal = outcomes.
- Exactly three horizontal bands stacked top to bottom, plus a benefits bar at the bottom.

BAND 1 (blue) – "1. Starting a bot task (user's machine)"
Left-to-right arrow chain of 6 boxes:
  (1) "User runs Genie batch file"
  (2) "Genie launcher downloads & opens"
  (3) "Bot task list – user picks a task"  – show a small list with 3 generic task names
  (4) "Task files downloaded to C:\"
  (5) "GenieGuard starts the bot"
  (6) "Bot runs – GenieGuard watches"

BAND 2 (green → purple) – "2. When something goes wrong"
Left-to-right arrow chain:
  (7) "GenieGuard detects: error, frozen window or repeating error"
  (8) "Stops the stuck bot safely"  – with a small badge: "GenieGuard stays responsive (separate process)"
  (9) "Sends the log to the AI Support Service"
  (10) "AI Support Service" shown as one larger purple box containing 4 small chips in order:
       "Hide personal data" → "Known outage?" → "Known fix?" → "AI only if needed"
  (11) "Clear answer on the user's screen"
Show a mock pop-up next to (11):
  "Not a bot problem: Pricing API is down since 09:10. The owning team is informed.
   [Notify me when back]  [Rerun]  [Raise ticket]"

BAND 3 (teal) – "3. Right owner, right action"
Six coloured outcome cards in a row, each with an icon and two short lines:
  - orange "System / API down" – "Owner team alerted once • users wait, auto-rerun"
  - green "User's PC issue" – "Simple self-fix steps"
  - green "Access issue" – "Password / access link"
  - green "Input data issue" – "Fix the file, rerun"
  - red "Real bot defect" – "Pre-filled ticket to Genie L2"
  - grey "Unknown" – "Ticket for investigation"
Above the six cards, a thin bracket label: "Only the last two reach the Genie support queue"

Right-hand side panel (narrow, light grey) titled "Built-in safeguards":
  - "Personal data never sent to AI"
  - "AI advises – rules decide actions"
  - "Auto-rerun only when safe"
  - "Human review before tickets"
  - "Cost cap: ~$0.003 per AI answer"

BOTTOM BENEFITS BAR (4 large KPI tiles with icons):
  "< 1 min to answer" | "Fewer false bot tickets" | "No more stuck windows" | "One alert per outage, not dozens of tickets"

Do not add any other components, technical terms, names, IDs or URLs.
```

### Optional add-on prompt – Before vs After

```text
Now create a second slide in the same style with two columns.
Left column (light red) "Today": User runs task → Bot fails or window freezes → User fills support template by hand → Emails support mailbox → Support searches logs manually → Ticket created – even when an API was down. Red label: "Slow, manual, many false bot tickets".
Right column (light green) "Future": User runs task → GenieGuard detects problem → AI Support Service finds the cause → User gets clear answer in < 1 min → Auto-rerun or self-fix → Ticket only for real bot defects. Green label: "Fast, guided, right owner".
```

---

## 2. Technical version (for architects / developers)

```text
Create a professional, landscape (16:9) enterprise architecture diagram titled:
"Genie Bot – Future State: Agentic AI L1 Production Support"
Subtitle: "From 'the bot failed' to 'here is whose problem it is and what to do' – in under a minute"

STYLE
- Clean, flat, modern enterprise style on a white background, like a consulting / cloud architecture slide.
- Use 5 vertical swim lanes from left to right, each with a light coloured background and a bold lane title.
- Rounded rectangles for components, simple generic icons (user, laptop, server, database, cloud bucket, robot, shield, envelope, ticket, chat bubble, heartbeat/monitor). No real company logos.
- Number every flow arrow with a small circled number (1, 2, 3 …) matching the numbered list below.
- Solid arrows = main flow, dashed arrows = feedback / status / monitoring.
- Colour coding: blue = user desktop, grey = existing Genie platform, teal = storage, purple = AI support service, orange = external systems, red accent = security controls, green = outcomes.
- All text must be large and readable; no tiny text; no spelling mistakes; use exactly the labels given.
- Include a small legend (arrow types and colours) in the bottom-left corner.

LANE 1 – "Business User Desktop (Windows 11)" (blue)
Show this launch sequence top to bottom as connected boxes:
  a) "Business Ops User" (person icon)
  b) "Run Genie batch file"
  c) "Wrapper.exe downloaded from Genie Server"
  d) "Task menu – drop-down of the user's allocated tasks" – next to each task show a small status dot (green = ready, red = "dependency down"), labelled "Pre-flight status"
  e) "Selected task files downloaded to C:\ (Bot.exe + config + GenieGuard.exe + rules)"
  f) "GenieGuard.exe (desktop companion, no AI)" with bullet text: "launches & watches bot • detects error, 'Not Responding', error loops • stops stuck bot • uploads incident • shows answer • Rerun / Raise ticket"
  g) "Bot.exe – WinForms RPA (ICON, Excel, APIs)"
  h) "Local log (line by line)" with a dashed arrow back to GenieGuard labelled "watches"
  i) A small pop-up window mock-up labelled "Business-friendly result dialog" showing:
     "Not a bot problem – Pricing API unavailable since 09:10. Owner informed. [Notify me when back] [Rerun] [Raise ticket]"

LANE 2 – "Existing Genie Platform" (grey)
  - "Genie Server" with bullets: "task allocation per user • task files & wrapper distribution • issues scoped S3 keys (passkey)"
  - Arrow from Genie Server to Wrapper.exe and to the task files box in Lane 1 labelled "download".

LANE 3 – "AWS S3" (teal), one bucket icon with five folders:
  - "logs/ (end-of-run logs – existing)"
  - "incidents/incoming (incident packages)"
  - "incidents/status (answers per run)"
  - "status/dependencies.json (live outage status)"
  - "faiss/ (knowledge index versions)"

LANE 4 – "Central AI Support Service (Windows Server, Python)" (purple), stacked top to bottom:
  1. "Intake & Log Parser" – "runs, stack traces, failed step, write-step check"
  2. "PII Masking & Leak Gate" (red shield icon) – "employee IDs, names, logins, ISIN/SEDOL, secrets masked before any AI call"
  3. "Dependency Monitor" (heartbeat icon) – "health probes • outage correlation (3 failures / 2 users / 15 min) • one outage record"
  4. "Triage Engine" (robot icon) – show the decision order as a small horizontal chain of chips:
     "Known outage?" → "Verified answer cache" → "Rules" → "Similar past tickets (FAISS)" → "1 LLM call (only if needed)"
     with a small green badge: "Most failures: 0 AI tokens"
  5. "Template Generator" – "pre-filled support template"
  6. "Notifier & Integration Agent" – "email • Teams • Jira"
  7. "Review UI & Status Page" (Prod Support)
  8. Two storage cylinders at the bottom: "SQL Server (incidents, audit, cost)" and "FAISS vector index (masked past tickets)"

LANE 5 – "External Systems & Teams" (orange)
  - "Internal AI Platform (GPT + embeddings)" – arrow from Triage Engine labelled "masked data only"
  - "Jira L2 Queue" – arrow labelled "bot defects & unknown only"
  - "Microsoft 365 (Email + Teams)"
  - "Active Directory (user email lookup)"
  - "Bot dependencies: APIs, ICON, SSO" – dashed arrow from Dependency Monitor labelled "health probes"
  - People icons: "Prod Support (L1)", "Genie L2 Team", "Dependency owner teams"

NUMBERED FLOW (draw these as numbered arrows)
 1  User runs batch file → Wrapper.exe downloaded and task menu opens
 2  Wrapper reads status/dependencies.json → pre-flight status shown per task
 3  User selects task → Bot.exe, config and GenieGuard downloaded to C:\
 4  GenieGuard launches Bot.exe and watches the local log and window
 5  On error / hang / error loop: GenieGuard stops the bot and uploads an incident package to incidents/incoming
 6  Intake & Parser picks it up (every 15–30 s)
 7  PII masking + leak gate
 8  Triage: known outage → cache → rules → similar tickets → LLM only if needed
 9  Answer written to incidents/status
10  GenieGuard shows the business-friendly dialog (whose problem + what to do)
11  If safe (no write step reached, verified fix): automatic rerun
12  If bot defect / unknown: user reviews pre-filled template (human-in-the-loop) → Jira ticket + email + Teams
13  Dependency outage: Prod Support & owner team notified ONCE; other users warned in the task menu before running
14  On recovery / ticket resolution: users notified; verified answer stored for everyone (dashed feedback arrow to the cache)

OUTCOME PANEL (right side or bottom, green) titled "Who owns the problem?" with six coloured chips:
  "External dependency → owner team, no bot ticket"
  "User machine → guided self-fix"
  "Access → reset / request link"
  "Data / input → fix file and rerun"
  "Bot defect → Genie L2 ticket"
  "Unknown → L2 investigates"

KEY BENEFITS strip along the bottom (icons + short text):
  "Answer in < 1 min" • "Fewer false bot tickets" • "Stuck windows handled" • "Safe auto-rerun" •
  "PII never reaches AI" • "~$0.003 per AI diagnosis" • "Human approval for tickets"

Do not add components that are not listed. Do not show real names, employee IDs, ISINs or URLs.
```

---

## Optional follow-up prompts

- **Side-by-side version:** "Now create a two-panel version: left panel 'Existing (As-Is)' – user runs batch file → wrapper menu → bot fails → window stuck → user fills template manually → emails Genie Support Mailbox → Prod Support searches S3 logs → manually creates Jira ticket (red 'manual bottleneck' labels); right panel = the future-state diagram above, simplified to its main boxes."
- **Simplified executive version:** "Create a simplified version for executives with only 6 boxes: User & Task Menu → GenieGuard → AI Support Service (masking, triage) → Answer to user / Auto-rerun → Jira only for real bot defects → Outage alerts to owner teams."

---

## 3. Edit prompt – add fix verification and ticket follow-up to the generated v3 image

Use with the generated v3 image attached (image-editing mode).

```text
Edit the attached architecture diagram. Keep the existing layout, style, colours, titles, trust
boundaries, components, numbering 1–14 and legend EXACTLY as they are. Only make the changes below.
All new arrows use the same style rules (solid = sync, dashed = async/polling) and continue the
numbering from 15. Keep all text sharp, readable and correctly spelled.

FIXES TO EXISTING ELEMENTS
1. Trust Boundary 1: the second label "3 Launch & Monitor" is duplicated – rename the lower one to "Monitor & report".
2. GG-6 "End-User Prompt & Dialog Box": change the buttons to [Done – Rerun now] [Raise Ticket] [Close].
3. GG-7 "Action Executor": change the description to "Safe auto-rerun, user rerun after fix (linked to previous run), or submit ticket".

NEW ELEMENTS
4. Trust Boundary 1 – add two chips below GG-7:
   "GG-8 Pending Incident Tracker – links the next run of the same task (24 h) to the open incident"
   "GG-9 Run Outcome Reporter – sends success / failure of the linked rerun"
   Add a second small dialog mock-up next to GG-6 titled "After ticket submit":
   "Ticket GEN-456 raised • Genie L2 will respond within <SLA> • Email updates on every status change"
5. Trust Boundary 3 (S3) – add two folder icons to the bucket list:
   "incidents/outcome/{run_id}.json – rerun result"
   "status/users/{user}/tickets.json – user's ticket status"
6. Trust Boundary 4 (Central AI Support Service) – add two service boxes between "Notification & Integration Service" and "Dependency Monitor":
   "Resolution Verifier – rerun success = RESOLVED • same error = FIX FAILED → ticket • no rerun in 24 h → follow-up email"
   "Ticket Tracker & SLA Watch – Jira status sync, user updates, reopen, SLA reminders"
7. Bottom of the diagram, above the "Failure category" strip, add a thin horizontal lifecycle strip titled "Incident lifecycle":
   Detected → Diagnosed → Fix suggested → Rerun → Verified resolved
   with a branch from "Rerun": "Fix failed" → "Ticket raised" → "L2 in progress" → "Resolved" → back to "Rerun" (dashed arrow)

NEW NUMBERED FLOWS
15  User applies the fix → clicks "Done – Rerun now" (or relaunches the task later) → GenieGuard reruns Bot.exe linked to the failed run (parent_run_id)
16  GenieGuard GG-9 → incidents/outcome/{run_id}.json (S3 PUT, dashed)
17  Intake Poller → Resolution Verifier: success → RESOLVED (verified) | same error → FIX FAILED → offer ticket | no rerun → follow-up email
18  Raise Ticket → incidents/submitted → Notification & Integration Service → Jira: create ticket, user as reporter/watcher; duplicate → add user to existing ticket
19  Immediate acknowledgement to user: dialog + email with ticket key and SLA (Graph Mail)
20  Jira → Ticket Tracker (webhook / poll, dashed): Assigned, Needs info, Resolved → email/Teams to user + status/users/{user}/tickets.json → shown in GenieGuard at next launch
21  Ticket resolved → user asked to rerun → result verified by flow 16–17 → close, or reopen ticket automatically
22  Ticket Tracker → Teams reminder to Genie L2 when SLA is at risk (dotted)

Add to the "Non-functional & guardrails" panel under Reliability:
"• fixes verified by successful rerun • fix success rate tracked • tickets never lost (ack + SLA watch)"

Do not change or remove anything else. Do not show real names, IDs, ISINs or URLs.
```
