"""Email building blocks. Outlook-safe: tables + inline styles only, no images, no CSS classes, 600 px wide.

The header is the console's own mark (the "Genie Pulse" wordmark on the top-bar colour of the environment, with the
environment chip and "AI L1 Production Support"), so the email is recognisable without a logo file.
All dynamic text is HTML-escaped here; only masked text is ever passed in.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from html import escape

from genie_ai.config import get_settings

FONT = "Segoe UI,Arial,Helvetica,sans-serif"
INK, MUTED, LINE = "#1f1f24", "#6b6b76", "#e3e3e8"
TOPBAR = {"dev": "#5c2e91", "uat": "#a24d00", "prod": "#0f548c"}  # same as the console top bar
BRAND = "#5c2e91"

# status strip: (label colour, background, symbol)
STATUS = {
    "ok": ("#0e700e", "#dff6dd", "&#10004;"),       # ✔
    "action": ("#8a5300", "#fff4ce", "&#9654;"),    # ▶
    "warn": ("#8a5300", "#fff4ce", "&#9888;"),      # ⚠
    "bad": ("#a4262c", "#fde7e9", "&#10006;"),      # ✖
    "known": ("#0f548c", "#e6f2fb", "&#9679;"),     # ●
    "info": (BRAND, "#f1ebf8", "&#8505;"),          # ℹ
}
TONE_TO_STATUS = {"ok": "ok", "warn": "warn", "bad": "bad", "info": "info"}


def console_url(path: str) -> str:
    base = get_settings().console_base_url.rstrip("/")
    return base + path if base else ""


def jira_url(key: str) -> str:
    s = get_settings()
    base = (s.jira_browse_url or s.jira_base_url).rstrip("/")
    return f"{base}/browse/{key}" if base and key else ""


def _link(path: str, label: str) -> str:
    url = console_url(path)
    return f'<a href="{escape(url)}" style="color:{BRAND}">{escape(label)}</a>' if url else ""


def jira_link(key: str) -> str:
    url = jira_url(key)
    return f'<a href="{escape(url)}" style="color:{BRAND}">{escape(key)}</a>' if url else escape(key)


@dataclass
class Email:
    """One email. Plain text everywhere (escaped on render)."""

    audience: str  # "user" (business user of a bot) | "team" (Genie team / L2)
    status: str  # key of STATUS
    status_label: str  # e.g. "Fixed", "Action needed", "Known issue"
    title: str
    preheader: str = ""  # grey line Outlook shows next to the subject in the inbox
    intro: list[str] = field(default_factory=list)
    steps_title: str = ""
    steps: list[str] = field(default_factory=list)
    callout: tuple[str, str] | None = None  # (status key, text) – e.g. a rerun-safety warning
    tiles: list[tuple[str, str]] = field(default_factory=list)  # big numbers for the team: (label, value)
    facts: dict[str, str] = field(default_factory=dict)
    buttons: list[tuple[str, str]] = field(default_factory=list)  # (label, url); empty urls are dropped
    ref: str = ""  # footer reference, e.g. "Incident #12 · GIAT-77"

    def html(self) -> str:
        return render(self)


def _p(text: str, style: str = "") -> str:
    return f'<p style="margin:0 0 12px 0;{style}">{escape(text)}</p>'


def _header() -> str:
    # Outlook (Word engine) ignores margin, inline-block and border-radius on spans,
    # so every piece of the header is its own table cell with padding.
    env = get_settings().env
    title = f'{"" if env == "prod" else "[TEST] "}Genie Pulse'
    chip = ("" if env == "prod" else
            f'<td valign="middle" style="padding:0 0 0 10px"><table role="presentation" cellpadding="0" cellspacing="0">'
            f'<tr><td style="border:1px solid #ffffff;padding:1px 7px;font-family:{FONT};font-size:11px;font-weight:700;'
            f'color:#ffffff;letter-spacing:.04em">{escape(env.upper())}</td></tr></table></td>')
    return (f'<tr><td bgcolor="{TOPBAR.get(env, BRAND)}" style="background:{TOPBAR.get(env, BRAND)};padding:14px 20px">'
            f'<table role="presentation" cellpadding="0" cellspacing="0"><tr>'
            f'<td valign="middle" style="font-family:{FONT};font-size:18px;font-weight:700;color:#ffffff">{escape(title)}</td>'
            f'{chip}'
            f'<td valign="middle" style="padding:0 0 0 12px;font-family:{FONT};font-size:13px;color:#e6ecf5">'
            f'AI L1 Production Support</td></tr></table></td></tr>')


def _status(e: Email) -> str:
    colour, bg, sym = STATUS.get(e.status, STATUS["info"])
    return (f'<tr><td style="background:{bg};border-left:4px solid {colour};padding:8px 20px;font-family:{FONT};'
            f'font-size:13px;font-weight:700;color:{colour};text-transform:uppercase;letter-spacing:.05em">'
            f'{sym}&nbsp; {escape(e.status_label)}</td></tr>')


def _steps(e: Email) -> str:
    if not e.steps:
        return ""
    # A fixed-size table cell renders the number badge in Outlook too (spans with
    # width/height/border-radius collapse to a tiny box there).
    rows = "".join(
        f'<tr><td valign="top" width="32" style="padding:0 10px 8px 0"><table role="presentation" cellpadding="0" '
        f'cellspacing="0"><tr><td width="22" height="22" align="center" valign="middle" bgcolor="{BRAND}" '
        f'style="width:22px;height:22px;background:{BRAND};color:#ffffff;font-family:{FONT};font-size:12px;'
        f'font-weight:700;line-height:22px;text-align:center;border-radius:11px">{n}</td></tr></table></td>'
        f'<td valign="top" style="padding:2px 0 8px 0;font-family:{FONT};font-size:14px;color:{INK}">'
        f'{escape(s)}</td></tr>' for n, s in enumerate(e.steps, 1))
    head = _p(e.steps_title, "font-weight:700") if e.steps_title else ""
    return head + f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin:0 0 12px 0">{rows}</table>'


def _callout(e: Email) -> str:
    if not e.callout:
        return ""
    colour, bg, sym = STATUS.get(e.callout[0], STATUS["info"])
    return (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 14px 0">'
            f'<tr><td style="background:{bg};border-left:4px solid {colour};padding:10px 12px;font-size:13px;color:{INK}">'
            f'<b style="color:{colour}">{sym}</b>&nbsp; {escape(e.callout[1])}</td></tr></table>')


def _tiles(e: Email) -> str:
    if not e.tiles:
        return ""
    w = int(100 / len(e.tiles[:4]))
    cells = "".join(
        f'<td width="{w}%" style="padding:10px 12px;border:1px solid {LINE};border-top:3px solid {BRAND}">'
        f'<div style="font-size:20px;font-weight:700;color:{INK}">{escape(v)}</div>'
        f'<div style="font-size:11px;color:{MUTED};text-transform:uppercase;letter-spacing:.04em">{escape(k)}</div></td>'
        for k, v in e.tiles[:4])
    return (f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
            f'style="border-collapse:collapse;margin:0 0 14px 0"><tr>{cells}</tr></table>')


def _facts(e: Email) -> str:
    rows = "".join(
        f'<tr><td valign="top" style="padding:5px 14px 5px 0;color:{MUTED};font-size:13px;white-space:nowrap;'
        f'border-top:1px solid {LINE}">{escape(k)}</td><td style="padding:5px 0;font-size:13px;color:{INK};'
        f'border-top:1px solid {LINE}">{escape(v)}</td></tr>' for k, v in e.facts.items() if v)
    return (f'<table role="presentation" cellpadding="0" cellspacing="0" style="border-collapse:collapse;'
            f'margin:0 0 14px 0;width:100%">{rows}</table>') if rows else ""


def _buttons(e: Email) -> str:
    btns = [(label, url) for label, url in e.buttons if url]
    if not btns:
        return ""
    cells = "".join(
        f'<td style="padding:0 8px 0 0"><table role="presentation" cellpadding="0" cellspacing="0"><tr>'
        f'<td bgcolor="{BRAND if n == 0 else "#ffffff"}" style="border:1px solid {BRAND};border-radius:4px">'
        f'<a href="{escape(url)}" style="display:block;padding:9px 16px;border:0;font-family:{FONT};font-size:13px;'
        f'font-weight:600;text-decoration:none;color:{"#ffffff" if n == 0 else BRAND}">{escape(label)}</a>'
        f'</td></tr></table></td>' for n, (label, url) in enumerate(btns))
    return f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin:4px 0 14px 0"><tr>{cells}</tr></table>'


def _footer(e: Email) -> str:
    s = get_settings()
    help_line = ("Need help? Contact Genie support through your usual channel. " if e.audience == "user" else "")
    ref = f"{escape(e.ref)} · " if e.ref else ""
    return (f'<tr><td style="padding:14px 20px;border-top:1px solid {LINE};font-family:{FONT};font-size:11px;'
            f'color:{MUTED}">{ref}{escape(s.env.upper())}<br>{escape(help_line)}Sent automatically by Genie Pulse '
            f'(AI L1 Production Support) – please do not reply to this email.</td></tr>')


def render(e: Email) -> str:
    pre = (f'<div style="display:none;max-height:0;overflow:hidden;mso-hide:all;font-size:1px;color:#ffffff">'
           f'{escape(e.preheader)}</div>') if e.preheader else ""
    body = (f'<h1 style="margin:0 0 12px 0;font-size:20px;line-height:1.3;color:{INK};font-weight:700">'
            f'{escape(e.title)}</h1>' + "".join(_p(x) for x in e.intro if x) + _callout(e) + _tiles(e) + _steps(e)
            + _facts(e) + _buttons(e))
    return (f'<!doctype html><html><body style="margin:0;padding:0;background:#f4f5f8">{pre}'
            f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4f5f8">'
            f'<tr><td align="center" style="padding:16px 8px">'
            f'<table role="presentation" width="600" cellpadding="0" cellspacing="0" style="width:100%;max-width:600px;'
            f'background:#ffffff;border:1px solid {LINE};font-family:{FONT};color:{INK}">'
            + _header() + _status(e)
            + f'<tr><td style="padding:18px 20px 6px 20px;font-family:{FONT};font-size:14px;line-height:1.5;color:{INK}">'
            + body + "</td></tr>" + _footer(e) + "</table></td></tr></table></body></html>")


def page(title: str, tone: str, paragraphs: list[str], steps: list[str] | None = None,
         facts: dict[str, str] | None = None, raw_html: str = "") -> str:
    """Older call style (test email, daily report). raw_html links are turned into buttons where possible."""
    import re
    from html import unescape

    buttons = [(unescape(re.sub(r"<[^>]+>", "", m.group(2))), unescape(m.group(1)))
               for m in re.finditer(r'<a href="([^"]+)"[^>]*>(.*?)</a>', raw_html or "")]
    return render(Email(audience="team", status=TONE_TO_STATUS.get(tone, "info"),
                        status_label={"ok": "Done", "warn": "Attention", "bad": "Problem", "info": "Information"}
                        .get(tone, "Information"), title=title, intro=list(paragraphs), steps=list(steps or []),
                        facts=dict(facts or {}), buttons=buttons))
