"""Plain, business-friendly email bodies. All dynamic text is HTML-escaped; only masked text is used."""

from __future__ import annotations

from html import escape

from genie_ai.config import get_settings

COLOURS = {"info": "#5c2d91", "ok": "#107c10", "warn": "#c75000", "bad": "#a4262c"}


def _link(path: str, label: str) -> str:
    base = get_settings().console_base_url.rstrip("/")
    return f'<a href="{escape(base + path)}">{escape(label)}</a>' if base else ""


def jira_link(key: str) -> str:
    s = get_settings()
    base = (s.jira_browse_url or s.jira_base_url).rstrip("/")
    return f'<a href="{escape(base)}/browse/{escape(key)}">{escape(key)}</a>' if base and key else escape(key)


def page(title: str, tone: str, paragraphs: list[str], steps: list[str] | None = None,
         facts: dict[str, str] | None = None, raw_html: str = "") -> str:
    """paragraphs/steps/facts are plain text (escaped here); raw_html is trusted markup built by this module."""
    parts = ['<div style="font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#222;max-width:640px">',
             f'<div style="background:{COLOURS[tone]};color:#fff;padding:10px 14px;font-size:16px;font-weight:600">'
             f'{escape(title)}</div><div style="padding:12px 14px">']
    parts += [f"<p>{escape(p)}</p>" for p in paragraphs if p]
    if steps:
        parts.append("<ol>" + "".join(f"<li>{escape(x)}</li>" for x in steps) + "</ol>")
    if facts:
        parts.append('<table style="border-collapse:collapse">' + "".join(
            f'<tr><td style="padding:2px 12px 2px 0;color:#666">{escape(k)}</td><td>{escape(v)}</td></tr>'
            for k, v in facts.items() if v) + "</table>")
    if raw_html:
        parts.append(f"<p>{raw_html}</p>")
    parts.append('<p style="color:#888;font-size:12px">Sent automatically by the Genie AI Support Service. '
                 'Please do not reply to this email.</p></div></div>')
    return "".join(parts)
