# Admin → Database (managers only)

Browse every table of the service database. It reads the table definitions of the service, so it works the same on
SQLite (DEV) and SQL Server (UAT, pilot, PROD). There is no free SQL box.

| | DEV / UAT | Pilot / PROD |
|---|---|---|
| View tables and rows, search, filter, sort | yes | yes |
| Export CSV (current view, up to 10,000 rows) | yes | yes |
| Add, edit, delete a row | yes – Edit mode on and a reason | no – view only |

Safeguards:

- **Managers only.** Admins and viewers do not see the tab, and the API refuses them.
- **Read-only tables:** audit log, sign-in sessions, embedding cache, index versions, jobs, intake records, AI usage.
- **Columns that cannot be edited:** keys, hashes, binary data, the run id and error signature other records match on,
  and timestamps the service sets.
- **Never shown:** raw (unmasked) ticket comments, session tokens and raw file paths.
- **Checked by type:** numbers, true/false, dates (ISO), JSON, text length, and allowed values (e.g. incident states).
- **Delete:** one row at a time, after a confirmation; refused while other rows point at it (the message lists them).
- **Audit log:** every change with who, when, the reason, and the old and new values (masked).
- Incidents, known issues, Jira tickets and ticket requests show a warning in Edit mode: changing them here skips
  emails, Jira updates and rerun checks, so prefer their own pages.
