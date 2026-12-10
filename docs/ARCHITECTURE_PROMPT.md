# Prompt – Future-State Architecture Diagram

Paste the prompt below into an image / diagram generator (ChatGPT, Gemini, Copilot Designer,
Excalidraw AI, draw.io AI, etc.).

---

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
