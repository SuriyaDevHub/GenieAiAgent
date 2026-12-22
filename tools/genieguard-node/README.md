# GenieGuard – Node.js reference and live flow page

Shows the Genie team how GenieGuard, the Genie Bot and Genie Pulse work together, using the real file contract.

- `bot.js` – a fake Genie Bot: writes a real-format log line by line, then exits, crashes or hangs.
- `guard.js` – GenieGuard: run ID, pre-flight, watch, upload (log.txt then meta.json), answer, rerun, ticket. Each step names its FR.
- `store.js` – the S3 mailbox: a local folder (Genie Pulse local storage) or S3.
- `server.js` + `public/` – the live flow page (http://localhost:5174, this PC only).
- `build-replay.js` – records every scenario from the same code into `public/replay-data.js` and `../../docs/genieguard-flow.html`.

```powershell
node server.js --root ..\..\backend\data\objectstore                 # local folder
npm install; node server.js --store s3 --bucket <bucket> --prefix uat/  # S3 (AWS profile / SSO on this PC)
npm test                                                             # contract tests
npm run replay                                                       # rebuild the offline page
```

Options: `--user 4529001` (test employee number) · `--hang-seconds 8` · `--step-ms 500` · `--real` (do not mark runs simulated).
Full walk-through and presenter script: `docs/GENIEGUARD_FLOW.md`.
