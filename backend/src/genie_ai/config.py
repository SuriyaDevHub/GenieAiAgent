"""Application settings, loaded from environment variables (prefix GENIE_) and an optional .env file.

The same build runs in dev, UAT and PROD; only these settings differ.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GENIE_", env_file=".env", extra="ignore")

    # Comma-free origins for the dev UI; the built UI is served by the API itself in UAT/PROD.
    cors_origins: list[str] = ["http://localhost:5173"]

    # ── Environment ────────────────────────────────────────────────────────────
    env: Literal["dev", "uat", "prod"] = "dev"
    app_version: str = "0.1.0"

    # ── Console sign-in ────────────────────────────────────────────────────────
    # dev            : X-Dev-User header, defaults to dev.user (developer laptops only)
    # trusted_header : the user comes from a header set by IIS Windows Authentication; requests without it
    #                  get 401. Uvicorn must listen on 127.0.0.1 only so the header cannot be forged.
    auth_mode: Literal["dev", "trusted_header", "login"] = "dev"
    auth_header: str = "X-Genie-User"
    auth_allowed_users: list[str] = []  # optional extra allow-list (lower-case logins); IIS AD group is the main gate

    # login          : users sign in on the console's login page. The SSO connector (connectors/sso.py) exchanges
    #                  username + password for a JWT at GENIE_SSO_TOKEN_URL; its "authorities" (AD groups) give the
    #                  role. Sessions: HttpOnly cookie, stored in SQL. Passwords and JWTs are never stored or logged.
    sso_token_url: str = ""
    sso_timeout_s: float = 20.0
    sso_authorities_claim: str = "authorities"
    sso_user_claims: list[str] = ["user_name", "preferred_username", "username", "sub"]  # first present wins
    sso_name_claims: list[str] = ["name", "display_name", "given_name"]
    sso_email_claims: list[str] = ["mail", "email"]  # first present wins; kept as the user's e-mail address
    # OAuth client of the console (e.g. genie-client); usually from Genie Auth: GENIE_PASSKEYS={"sso_client_id": …,
    # "sso_client_secret": …}. Sent with the username + password of the person signing in. Empty = not sent.
    sso_client_id: str = ""
    sso_client_secret: SecretStr | None = None
    sso_client_auth: Literal["body", "basic"] = "body"  # client id/secret in the form, or as HTTP Basic
    # role -> AD groups (exact strings from "authorities"); highest role wins: manager > admin > viewer
    role_groups: dict[str, list[str]] = {"manager": [], "admin": [], "viewer": []}
    session_hours: float = 8.0
    session_idle_minutes: int = 30
    login_max_failures: int = 5  # per username within login_lock_minutes, then locked for login_lock_minutes
    login_lock_minutes: int = 15
    database_url: str = "sqlite:///./data/genie_ai.db"
    data_dir: Path = Path("./data")
    keep_raw_uploads: bool = False  # raw Jira CSVs contain PII – deleted after processing by default

    # ── TLS for outbound calls (internal CA bundle path, or verify on/off) ─────
    verify_tls: bool = True
    ca_bundle: str | None = None

    # ── AI platform authentication (see genie_ai/connectors/ai_auth.py) ──────────────────────
    # none | static | openam   (openam = OpenAM service-account login → token on every model call)
    ai_auth_mode: Literal["none", "static", "openam"] = "none"
    ai_api_key: SecretStr | None = None
    ai_token_header: str = "Authorization"
    ai_token_prefix: str = "Bearer "
    # Extra headers on every model call; values may use {use_case_id} (= GENIE_AI_USER) and {model}. JSON.
    ai_extra_headers: dict[str, str] = {}
    # The AI platform's use-case / service user (e.g. UC…). Not the person signed in to the console, and not the
    # Genie Auth PSID.
    ai_user: str = ""

    # OpenAM service-account login
    openam_auth_url: str = ""
    openam_username: str = ""
    openam_password: SecretStr | None = None  # from Genie Auth: GENIE_OPENAM_PASSKEY=<passkey name>
    openam_token_field: str = "tokenId"
    openam_token_ttl_s: int = 3000

    # JWT translator (AI gateway) – used by the gateway connector
    gateway_fqdn: str = ""
    gateway_jwt_version: str = "v2"

    # ── Embeddings ─────────────────────────────────────────────────────────────
    # local_hash   – deterministic offline embedding for development and tests ONLY
    # openai       – OpenAI-compatible REST:  {base_url}/embeddings
    # azure_openai – Azure style: {base_url}/openai/deployments/{model}/embeddings?api-version=…
    embedding_provider: Literal["local_hash", "openai", "azure_openai"] = "local_hash"
    embedding_base_url: str = ""
    embedding_model: str = "text-embedding-3-small"
    embedding_dimensions: int = 1536
    embedding_api_version: str = "2024-02-01"
    embedding_batch_size: int = 64
    embedding_timeout_s: float = 30.0
    embedding_max_retries: int = 4
    embedding_price_per_1m_tokens: float = 0.02  # set to the platform's real price

    # ── Knowledge base preprocessing ───────────────────────────────────────────
    kb_doc_max_chars: int = 1200  # ≈ 300 tokens per ticket document
    kb_include_statuses: list[str] = ["Resolved", "Closed", "Done"]
    kb_require_resolution_text: bool = True
    # Knowledge base from Jira epics (Knowledge base → Import → From Jira). Volume: ~50 tickets per quarter.
    kb_jira_project_key: str = ""  # project of the prod-issue epics, e.g. GIAT – may differ from GENIE_JIRA_PROJECT_KEY
    kb_jira_epic_names: list[str] = []  # Epic Name values ("GIAT 2026 Q1 - Prod Issues") or epic keys ("GIAT-123")
    kb_jira_summary_text: str = ""  # keep tickets whose summary contains this word, e.g. "IM"; comma = any of; empty = all
    kb_jira_extra_jql: str = ""  # optional JQL ANDed to the epic query, e.g. status in (Resolved, Closed)
    kb_jira_max_comments: int = 0  # 0 = all comments; N = the last N comments of each ticket
    kb_jira_page_size: int = 50  # tickets per Jira search request (batch)
    kb_jira_max_issues: int = 2000  # safety cap per import
    kb_jira_epic_name_field: str = "Epic Name"  # JQL name of the epic name field
    kb_jira_epic_link_jql: str = "Epic Link"  # JQL used to find an epic's tickets: "Epic Link" (Server/DC) or "parent" (Cloud)
    kb_jira_root_cause_field: str = ""  # optional, e.g. customfield_12345 – a root-cause field if the project has one
    kb_jira_resolution_field: str = ""  # optional, e.g. customfield_12346 – a "Resolution details" field
    kb_fix_min_score: float = 3.0  # a comment needs at least this evidence score to be used as the fix (Tier B)
    kb_ai_extract_max_docs: int = 100  # AI fix extraction: tickets per click
    kb_ai_extract_daily_token_cap: int = 300_000  # AI fix extraction: tokens per 24 h (separate from diagnosis)

    # ── Retrieval ──────────────────────────────────────────────────────────────
    retrieval_top_k: int = 5
    similarity_threshold: float = 0.75
    high_confidence_threshold: float = 0.85
    task_match_boost: float = 0.05  # past tickets naming the same task rank up to this much higher

    # ── Object storage (S3 mailbox) ───────────────────────────────────────────
    # local = folder under data_dir/objectstore (dev/tests) · s3 = AWS S3 (UAT/PROD, IAM role / profile credentials)
    storage_backend: Literal["local", "s3"] = "local"
    index_snapshot_enabled: bool = True  # copy every FAISS index version to faiss/v{n}/ in the store
    s3_bucket: str = ""
    s3_prefix: str = ""  # e.g. "uat/" when UAT and PROD share a bucket
    s3_region: str | None = None
    s3_endpoint_url: str | None = None
    # Optional explicit keys (both buckets use the same ones). Empty = boto3's normal chain (IAM role / profile).
    # Usually filled from Genie Auth passkeys (GENIE_PASSKEYS), never typed into .env.
    s3_access_key_id: SecretStr | None = None
    s3_secret_access_key: SecretStr | None = None
    # Bucket holding the Genie bot logs (read only). Empty = the logs are in GENIE_S3_BUCKET.
    # DEV and UAT both read the UAT log bucket.
    s3_log_bucket: str = ""

    # ── Intake ────────────────────────────────────────────────────────────────
    intake_enabled: bool = False  # start the background pollers with the API
    intake_poll_interval_s: int = 20
    intake_max_log_bytes: int = 10 * 1024 * 1024  # larger logs: only the last part is analysed
    intake_max_attempts: int = 3
    intake_log_fallback_enabled: bool = False  # also triage end-of-run logs in the log bucket (no GenieGuard)
    intake_log_prefix: str = "BOT_LOG/"
    # Layout of a log key below the prefix. Placeholders: {bot} {task} {year} {month} (September) {month_num} (09)
    # {mon} (Sep) {user_id} {started:<strftime format>} {any}. Bots and tasks are discovered from the folders.
    log_key_pattern: str = "{bot}/{task}/{year}/{month}/{user_id}_Log_{started:%d%b%Y %I.%M.%S_%p}.txt"
    intake_folder_cache_s: int = 600  # how long discovered bot / task folders are remembered
    intake_log_lookback_h: int = 24
    # Fetch logs (console): "range" = pick any date range (DEV/UAT test logs), "recent" = last N days (pilot/PROD).
    # Empty = range in dev/uat, recent in prod.
    intake_scan_mode: Literal["", "range", "recent"] = ""
    intake_scan_from: str = ""  # YYYY-MM-DD, default start of the range in the console
    intake_scan_days: int = 2  # recent mode
    # Process bot-folder logs on the poller's timer. Empty = off in dev/uat (click "Process"), on in prod.
    intake_auto_process: bool | None = None
    intake_process_limit: int = 50
    # File names must match GENIE_LOG_KEY_PATTERN exactly (run time included). Empty = strict in prod only;
    # dev/uat accept any .txt/.log under <year>/<month>/ (Genie test logs).
    intake_strict_file_names: bool | None = None  # most logs one "Process" click handles
    llm_est_tokens_per_call: int = 2500  # for the cost estimate shown before processing

    # ── Triage ────────────────────────────────────────────────────────────────
    config_dir: Path = Path(__file__).resolve().parents[2] / "config"  # rules.yaml, dependencies.yaml
    static_dir: Path = Path(__file__).resolve().parents[2] / "static"  # built web UI (npm run build)
    correlation_window_min: int = 15
    correlation_min_failures: int = 3
    correlation_min_users: int = 2
    auto_rerun_enabled: bool = True  # kill switch

    # ── LLM (diagnosis) ───────────────────────────────────────────────────────
    llm_provider: Literal["none", "openai"] = "none"
    llm_base_url: str = ""  # blank = embedding_base_url
    llm_model: str = "gpt-4o-mini"
    llm_temperature: float = 0.1
    llm_max_input_tokens: int = 3000
    llm_max_output_tokens: int = 450
    llm_json_mode: bool = True  # send response_format=json_object
    llm_timeout_s: float = 60.0
    llm_min_confidence: float = 0.5
    llm_price_in_per_1m: float = 1.0
    llm_price_out_per_1m: float = 1.2
    llm_daily_token_cap: int = 200_000

    # ── Rerun safety: log messages that mean the bot started writing to ICON (per task) ─
    write_step_markers: list[str] = ["Creating ICON record", "Saving to ICON", "Submitting"]

    # ── Jira (gojira, Server / Data Center REST v2) ─────────────────────────────────
    jira_enabled: bool = False
    jira_base_url: str = ""  # e.g. https://gojira.<company>/  (UAT: the test project)
    jira_browse_url: str = ""  # blank = jira_base_url
    jira_auth: Literal["pat", "basic"] = "pat"
    jira_pat: SecretStr | None = None  # service account personal access token – service env / credential store only
    jira_username: str = ""
    jira_password: SecretStr | None = None
    jira_project_key: str = ""
    jira_issue_type: str = "Bug"
    jira_labels: list[str] = ["GENIE-AI-Support"]
    jira_components: list[str] = []
    # Extra fields your project requires on create, as Jira REST JSON, e.g. {"priority":{"name":"Medium"},
    # "customfield_12345":{"value":"Prod Support"}}. Merged into every new ticket (never overrides our own fields).
    jira_extra_fields: dict = {}
    # Create every ticket under this epic, e.g. GENAI-123 (must be in jira_project_key). Blank = no epic.
    jira_epic_key: str = ""
    # Jira Server / Data Center: the "Epic Link" custom field id, e.g. customfield_10008 (see /rest/api/2/field).
    # Blank = Jira Cloud style: the epic is set as "parent".
    jira_epic_link_field: str = ""
    jira_priority_urgent: str = ""  # Jira priority name for "urgent" requests, e.g. High; blank = project default
    # auto    = a submitted ticket request is created in Jira straight away (the user already reviewed it)
    # approve = Genie L2 clicks "Create in Jira" in the console first
    jira_create_mode: Literal["auto", "approve"] = "auto"
    jira_link_duplicates: bool = True  # same bot + error signature with an open ticket → comment, no new ticket
    jira_duplicate_days: int = 30
    jira_add_watcher: bool = False  # add the user as watcher (needs Jira accounts for business users – G8)
    # D-16: business identifiers of the failed items appear REAL in Jira; everything else stays masked.
    jira_unmask_types: list[str] = ["ISIN", "SEDOL", "CUSIP", "TRADE_ID", "ACCOUNT"]
    jira_attach_raw_log: bool = False  # attach the unmasked log from S3 (InfoSec decision; never stored by us)
    jira_sync_interval_s: int = 300
    # Known issues (Incidents → Known issues): one record and ONE Jira ticket per root cause, across users and tasks
    known_issues_enabled: bool = True
    known_issue_defect_min_runs: int = 2  # bot defect / unknown: proposed to L2 at this many runs (or a ticket request)
    known_issue_user_side_min_users: int = 3  # user's PC / access / data: proposed at this many users …
    known_issue_user_side_min_runs: int = 5  # … or this many runs, within the window
    known_issue_window_days: int = 7
    known_issue_similarity: float = 0.92  # AI-diagnosed errors: same issue at this similarity of the masked error
    known_issue_regression_days: int = 30  # a resolved issue seen again within this period is flagged as a regression
    known_issue_digest_hours: int = 24  # new occurrences go to the Jira ticket as one summary comment per period
    jira_max_attempts: int = 5
    jira_timeout_s: float = 20.0

    # ── Notifications (Microsoft 365 / Graph) ─────────────────────────────────────
    # none = nothing queued · log = queued and shown in the console, never sent · graph = sent via Microsoft Graph
    # ews = sent from the shared Outlook mailbox over Exchange Web Services (as the Genie bots do)
    notify_provider: Literal["none", "log", "graph", "ews"] = "log"
    # ── Exchange Web Services (notify_provider=ews) – username/password normally from Genie Auth passkeys ──
    ews_endpoint: str = ""  # "Email endpoint", e.g. https://mail.<company>/EWS/Exchange.asmx (blank = autodiscover)
    ews_mailbox: str = ""  # "Email mail id" – the shared mailbox the mail is sent from
    ews_domain: str = ""  # "Email domain" – Windows domain of the mailbox account (DOMAIN\username)
    ews_username: str = ""
    ews_password: SecretStr | None = None  # never in .env: GENIE_PASSKEYS={"ews_password": "<passkey>"}
    ews_timeout_s: int = 30
    graph_tenant_id: str = ""
    graph_client_id: str = ""
    graph_client_secret: SecretStr | None = None  # Entra app secret – service env / credential store only
    graph_sender: str = ""  # shared mailbox the service sends from, e.g. genie-support@<company>
    graph_authority: str = "https://login.microsoftonline.com"
    graph_base_url: str = "https://graph.microsoft.com/v1.0"
    graph_timeout_s: float = 20.0
    # Who gets mail: DEV – only the Genie team mailbox (user mails are previews); UAT – the team mailbox + the UAT test
    # users below (everyone else: preview); PROD (and the pilot) – the team mailbox + the real users.
    uat_test_users: list[str] = []  # UAT only: employee numbers and/or e-mail addresses of the testers
    notify_allowlist: list[str] = []  # deprecated: old name of uat_test_users (still read, with a warning)
    notify_redirect_to: str = ""  # deprecated: no longer used – no mail is ever re-addressed
    prod_support_email: str = ""  # "Email to recipient" – Genie team / L2 mails; several separated by ; or ,
    prod_support_cc: list[str] = []  # "Email cc recipient" – copied on Genie team / L2 mails
    notify_l2_on_ticket: bool = True  # also mail Prod Support when a ticket is raised
    notify_max_attempts: int = 5
    ticket_sla_text: str = "Genie L2 support will pick it up within 1 business day."
    console_base_url: str = ""  # links in emails, e.g. https://genie-ai-uat.<company>

    # ── User directory: employee number (AD login) → email ────────────────────────
    # ews = look the employee number up in the company directory through the shared-mailbox account (no Graph app)
    directory_provider: Literal["none", "static", "graph", "ews"] = "none"
    directory_static_file: Path | None = None  # YAML {user_id: {email, name}} – kept outside Git
    directory_graph_filter: str = "onPremisesSamAccountName eq '{user_id}'"
    directory_cache_hours: int = 24

    # ── Pilot (W6) ─────────────────────────────────────────────────────────────────
    # Starting values for the runtime controls (Pilot control page; stored in SQL once changed).
    # shadow = runs are reported and diagnosed, but users see today's process only (no answers, reruns,
    # outage warnings, Jira tickets or user emails) – Prod Support compares the drafts with what L2 did.
    pilot_mode_default: Literal["shadow", "live"] = "shadow"
    pilot_bots: list[str] = ["IM PROD"]
    pilot_users: list[str] = []  # employee numbers of the pilot users (directory check, reports)
    pilot_report_hour_utc: int | None = 6  # daily pilot report to Prod Support; None = off

    # ── Masking ────────────────────────────────────────────────────────────────
    masking_internal_domains: list[str] = ["corp", "internal", "intra", "local", "lan"]
    # Exact values that are never masked, e.g. ["MF Task", "MFtaks"] (task / application / window names).
    # Ignored for high-risk types (email, secrets, employee/login ids, ISIN, trade, account).
    masking_keep_terms: list[str] = []

    # ── Parsing ────────────────────────────────────────────────────────────────
    library_namespaces: list[str] = [
        "System.", "Microsoft.", "TestStack.White.", "Newtonsoft.", "OpenQA.", "Castle.", "NLog.", "log4net.",
    ]

    # ── Genie Auth (credentials by passkey) ─────────────────────────────────────
    # Secrets are fetched from Genie Auth by passkey NAME and filled into the settings below when the settings load;
    # every connector keeps reading the same settings as before. Passkey names are not secrets; the values never
    # appear in .env, logs, the API or the UI.
    genie_auth_url: str = ""  # e.g. https://<genie-auth-host>/api  → /UserAuthData/GetToken, /UserAuthData/PassValue
    # login_user : PSID = the user signed in to the console (DEV/UAT). Until someone signs in, secrets are not loaded.
    # service    : PSID = GENIE_GENIE_AUTH_PSID, a service account (PROD).
    genie_auth_psid_mode: Literal["service", "login_user"] = "service"
    genie_auth_psid: str = ""  # service PSID; in login_user mode also the fallback for developer laptops (auth_mode=dev)
    genie_auth_timeout_s: float = 10.0
    genie_auth_token_ttl_s: int = 1200
    genie_auth_passvalue_ttl_s: int = 43200
    genie_auth_token_params: dict[str, str] = {}  # extra query parameters for GetToken, if your Genie Auth needs them
    openam_passkey: str = ""  # shorthand for GENIE_PASSKEYS={"openam_password": "<passkey>"}
    # setting name → passkey, e.g. {"openam_password":"OPENAM_PWD","s3_secret_access_key":"S3_SECRET"}
    passkeys: dict[str, str] = {}

    @field_validator("intake_log_prefix")
    @classmethod
    def _folder_prefix(cls, v: str) -> str:
        """'BOT_LOG/IM' and 'BOT_LOG/IM/' mean the same folder; S3 listings need the trailing slash."""
        v = v.strip().strip("/")
        return v + "/" if v else ""

    @property
    def scan_mode(self) -> str:
        return self.intake_scan_mode or ("recent" if self.env == "prod" else "range")

    @property
    def strict_file_names(self) -> bool:
        return self.intake_strict_file_names if self.intake_strict_file_names is not None else self.env == "prod"

    @property
    def auto_process_logs(self) -> bool:
        if self.intake_auto_process is not None:
            return self.intake_auto_process and self.intake_log_fallback_enabled
        return self.env == "prod" and self.intake_log_fallback_enabled

    def passkey_map(self) -> dict[str, str]:
        m = dict(self.passkeys)
        if self.openam_passkey:
            m.setdefault("openam_password", self.openam_passkey)
        return {k: v for k, v in m.items() if v}

    @property
    def index_dir(self) -> Path:
        return self.data_dir / "index"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def test_users(self) -> list[str]:
        """UAT testers (employee numbers / e-mails), lower-case; the old GENIE_NOTIFY_ALLOWLIST still counts."""
        return [x.strip().lower() for x in (self.uat_test_users or self.notify_allowlist) if x and x.strip()]

    def safety_check(self) -> None:
        """Refuse obviously wrong combinations before the service starts."""
        db = self.database_url.lower()
        if self.env == "uat" and "prod" in db:
            raise RuntimeError("UAT instance is configured with a PROD database")
        if self.env == "prod" and "uat" in db:
            raise RuntimeError("PROD instance is configured with a UAT database")
        import logging

        if self.notify_allowlist and not self.uat_test_users:
            logging.getLogger(__name__).warning("GENIE_NOTIFY_ALLOWLIST is deprecated – rename it to GENIE_UAT_TEST_USERS")
        if self.notify_redirect_to:
            logging.getLogger(__name__).warning("GENIE_NOTIFY_REDIRECT_TO is no longer used – remove it")
        # UAT emails real people only from its tester list; DEV never emails users, PROD emails everyone
        if self.env == "uat" and self.notify_provider in ("graph", "ews") and not self.test_users:
            raise RuntimeError("UAT with real email needs GENIE_UAT_TEST_USERS (employee numbers or e-mails of the testers)")
        if self.env != "dev" and self.auth_mode == "dev":
            raise RuntimeError("UAT/PROD need GENIE_AUTH_MODE=login or trusted_header (the dev sign-in stub trusts anyone)")
        if self.auth_mode == "login":
            if not self.sso_token_url:
                raise RuntimeError("GENIE_AUTH_MODE=login needs GENIE_SSO_TOKEN_URL")
            if not any(self.role_groups.get(r) for r in ("manager", "admin", "viewer")):
                raise RuntimeError("GENIE_AUTH_MODE=login needs GENIE_ROLE_GROUPS (AD group per role) – nobody could sign in")
            unknown = set(self.role_groups) - {"manager", "admin", "viewer"}
            if unknown:
                raise RuntimeError(f"GENIE_ROLE_GROUPS has unknown roles: {sorted(unknown)}")
        if self.jira_epic_key and self.jira_project_key and not self.jira_epic_key.upper().startswith(
                self.jira_project_key.upper() + "-"):
            raise RuntimeError(f"GENIE_JIRA_EPIC_KEY {self.jira_epic_key} is not in project {self.jira_project_key}")
        if self.passkey_map():
            if not self.genie_auth_url:
                raise RuntimeError("GENIE_PASSKEYS / GENIE_OPENAM_PASSKEY need GENIE_GENIE_AUTH_URL")
            bad = sorted(k for k in self.passkey_map() if k not in PASSKEY_FIELDS)
            if bad:
                raise RuntimeError(f"GENIE_PASSKEYS names unknown settings: {bad} (allowed: {sorted(PASSKEY_FIELDS)})")
            if self.env == "prod" and (self.genie_auth_psid_mode != "service" or not self.genie_auth_psid):
                raise RuntimeError("PROD needs GENIE_GENIE_AUTH_PSID_MODE=service and GENIE_GENIE_AUTH_PSID (service account)")
        if self.env == "prod" and self.embedding_provider == "local_hash":
            raise RuntimeError("local_hash embeddings are for development only – configure the AI platform")


# Settings that may be filled from Genie Auth passkeys (all SecretStr).
SECRET_FIELDS = {name for name, f in Settings.model_fields.items() if "SecretStr" in str(f.annotation)}
# Plain settings that may also be kept in the password repository (their values are hidden in the console too).
PLAIN_PASSKEY_FIELDS = {"sso_client_id", "s3_bucket", "s3_log_bucket", "s3_region", "s3_endpoint_url", "openam_username", "ai_user", "gateway_fqdn",
                        "jira_username", "ews_username", "ews_mailbox", "ews_domain", "ews_endpoint",
                        "prod_support_email"}
PASSKEY_FIELDS = SECRET_FIELDS | PLAIN_PASSKEY_FIELDS


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    if s.passkey_map():
        from genie_ai import secrets  # late import: secrets → connectors → config

        secrets.apply(s)
    return s
