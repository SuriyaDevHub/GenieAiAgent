# Genie AI Support Service (POC)

L1 production-support agent for Genie Bot. Design documents are in [`docs/`](docs/); the POC plan to 30 Jan 2027 is in
[`docs/POC_TIMELINE.md`](docs/POC_TIMELINE.md).

| Folder | What |
|---|---|
| `backend/` | Python 3.11+ FastAPI service: masking, log parsing, Jira knowledge base, embeddings, FAISS index |
| `frontend/` | Vite + React + TypeScript + Fluent UI web console |
| `docs/` | Plans, decisions, guardrails, workflow |
| `deploy/` | Release build script and Windows Server templates (WinSW service, IIS `web.config`, UAT `.env`, smoke test) |

## Run locally

```bash
# backend
cd backend
python -m venv .venv && .venv/Scripts/activate        # Windows  (Linux/macOS: source .venv/bin/activate)
pip install -e ".[dev]"
copy .env.example .env                                   # adjust; never commit .env
pytest
uvicorn genie_ai.api.main:app --reload --port 8000       # API docs: http://localhost:8000/api/docs

# frontend (second terminal)
cd frontend
npm install
npm run dev                                              # http://localhost:5173 (proxies /api to :8000)
npm run build                                            # outputs to backend/static, served by the API at :8000
```

For offline development set `GENIE_EMBEDDING_PROVIDER=local_hash` and `GENIE_AI_AUTH_MODE=none` in `.env`.
The AI platform uses `openam` auth (OpenAM service-account login → AI gateway → OpenAI-compatible call); the OpenAM password comes from Genie Auth by passkey. See `.env.example`.
`local_hash` embeddings are for development only; the service refuses to start in PROD with them.

## Deploy to UAT (Windows Server)

`deploy/build-release.sh <version>` builds an offline zip (tests, built UI, code, Windows wheels). Installing it on the
server – SQL Server, Windows service, IIS with Windows sign-in, secrets, smoke test, rollback – is described step by
step in `docs/DEPLOY_UAT_WINDOWS.md`. Outside dev the console requires `GENIE_AUTH_MODE=trusted_header`.

## Connectors (site-specific connectivity)

All code that talks to S3, the AI platform, Jira and Microsoft Graph is in `backend/src/genie_ai/connectors/`.
Sites can keep their own version of that folder and copy everything else from a new release; see
`docs/CONNECTORS.md`. Check a copy with `python -m genie_ai.contract_check` (run from `backend/src`).
