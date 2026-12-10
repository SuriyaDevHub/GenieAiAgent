"""Request dependencies. Authentication is a stub until Entra ID SSO is wired in (BUILD_PLAN U1)."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Header


@dataclass
class User:
    id: str
    roles: tuple[str, ...]


def current_user(x_dev_user: str | None = Header(default=None)) -> User:
    # DEV/POC ONLY: replaced by validated Entra ID tokens before PROD.
    return User(id=(x_dev_user or "dev.user")[:100], roles=("admin",))
