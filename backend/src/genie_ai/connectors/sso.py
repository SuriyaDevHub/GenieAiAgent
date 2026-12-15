"""Console sign-in: exchange username + password for a JWT at the OAuth token URL and read the user's AD groups.

Contract (docs/CONNECTORS.md): authenticate(username, password) -> SsoUser, raising AuthFailed for wrong
credentials and IntegrationError when the identity service cannot be used. The password is used for this one
request only – never stored, logged or put in an error message. The JWT is not returned to the browser.
The console's OAuth client id / secret (GENIE_SSO_CLIENT_ID / _SECRET, normally Genie Auth passkeys) are sent with
it, in the form or as HTTP Basic (GENIE_SSO_CLIENT_AUTH). The "mail" claim becomes SsoUser.email.

The JWT payload is read without checking its signature. That is safe ONLY because this service receives the
token directly from the token URL over a verified TLS connection (make_client uses the CA bundle; never disable
verification here).
"""

from __future__ import annotations

import base64
import binascii
import json

import httpx

from genie_ai.config import get_settings
from genie_ai.connectors.http import make_client, safe_error
from genie_ai.contracts import AuthFailed, IntegrationError, SsoUser


def _claims(jwt: str) -> dict:
    parts = jwt.split(".")
    if len(parts) < 2:
        raise IntegrationError("Sign-in service returned a token that is not a JWT")
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise IntegrationError("Sign-in service returned a token that could not be read") from None
    if not isinstance(data, dict):
        raise IntegrationError("Sign-in service returned an unexpected token")
    return data


def authenticate(username: str, password: str) -> SsoUser:
    s = get_settings()
    if not s.sso_token_url:
        raise IntegrationError("Sign-in is not configured (GENIE_SSO_TOKEN_URL)")
    form = {"grant_type": "password", "response_type": "token", "username": username, "password": password}
    headers = {"Accept": "application/json"}
    from genie_ai.secrets import sso_client_credentials

    client_id, client_secret = sso_client_credentials(username)  # e.g. genie-client, from Genie Auth passkeys
    if client_id and s.sso_client_auth == "basic":
        pair = f"{client_id}:{client_secret}".encode()
        headers["Authorization"] = "Basic " + base64.b64encode(pair).decode("ascii")
    elif client_id:
        form["client_id"] = client_id
        if client_secret:
            form["client_secret"] = client_secret
    try:
        with make_client(s.sso_timeout_s) as c:
            r = c.post(s.sso_token_url, data=form, headers=headers)
    except httpx.HTTPError as e:
        raise IntegrationError(f"Sign-in service unreachable ({type(e).__name__})") from None
    if r.status_code in (400, 401, 403):
        raise AuthFailed("Wrong username or password")
    if r.status_code != 200:
        raise safe_error("Sign-in service", r)
    try:
        token = r.json()["access_token"]
    except (ValueError, KeyError, TypeError):
        raise IntegrationError("Sign-in service response had no access_token") from None

    claims = _claims(token)
    auth = claims.get(s.sso_authorities_claim) or []
    if isinstance(auth, str):
        auth = [auth]
    user_id = next((str(claims[c]) for c in s.sso_user_claims if claims.get(c)), username)
    name = next((str(claims[c]) for c in s.sso_name_claims if claims.get(c)), user_id)
    mail = next((claims[c] for c in s.sso_email_claims if claims.get(c)), "")
    if isinstance(mail, list):  # some token services send a list
        mail = next((m for m in mail if m), "")
    mail = str(mail).strip()
    return SsoUser(user_id=user_id[:100], display_name=name[:200], authorities=[str(a) for a in auth if a],
                   email=mail[:255] if "@" in mail else "")
