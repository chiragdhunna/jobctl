"""Opt-in Gmail adapter. Only the CLI can create an OAuth connection.

The scheduler has no path to delivery. The API checks a saved, reviewed message
before handing it here. Never retry an ambiguous POST to Gmail.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
from email.message import EmailMessage
from email.policy import SMTP

import requests

from backend import config

CLIENT_FILE = config.BASE_DIR / "data" / "gmail-client.json"
SERVICE = f"jobctl-gmail:{config.BASE_DIR}"
SCOPES = (
    "https://www.googleapis.com/auth/gmail.compose",
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
)
BASE_URL = "https://gmail.googleapis.com/gmail/v1/users/me"
EMAIL = re.compile(r"[a-zA-Z0-9_+%-]+(?:\.[a-zA-Z0-9_+%-]+)*@(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,63}")


class GmailError(RuntimeError):
    """Failure before posting or explicit rejection by Gmail."""


class UncertainDelivery(GmailError):
    """Gmail may already have accepted the message."""


def _account() -> dict:
    import keyring

    try:
        return json.loads(keyring.get_password(SERVICE, "oauth") or "{}")
    except Exception:
        raise GmailError("Unlock your OS keyring or reconnect Gmail.") from None


def send_enabled() -> bool:
    return os.getenv("GMAIL_ALLOW_SEND", "").strip().lower() == "true"


def status() -> dict:
    try:
        sender = _account().get("email") if CLIENT_FILE.is_file() else None
    except GmailError as exc:
        return {"connected": False, "error": str(exc)}
    return {"connected": bool(sender), "sender": sender, "allow_send": send_enabled()}


def connect() -> str:
    """Authorize once on the same machine and OS account as the backend."""
    import keyring
    from google_auth_oauthlib.flow import InstalledAppFlow

    if not CLIENT_FILE.is_file():
        raise GmailError("Save your Google Desktop OAuth client to data/gmail-client.json.")
    flow = InstalledAppFlow.from_client_secrets_file(
        str(CLIENT_FILE), scopes=SCOPES, autogenerate_code_verifier=True,
    )
    creds = flow.run_local_server(host="127.0.0.1", port=0, timeout_seconds=180, prompt="consent")
    if not creds.refresh_token or (creds.granted_scopes and SCOPES[0] not in creds.granted_scopes):
        raise GmailError("Grant Gmail compose access and reconnect.")
    response = requests.get(
        "https://openidconnect.googleapis.com/v1/userinfo",
        headers={"Authorization": f"Bearer {creds.token}"}, timeout=12, allow_redirects=False,
    )
    response.raise_for_status()
    info = response.json()
    if not info.get("email_verified") or not info.get("email"):
        raise GmailError("Google did not return a verified account email.")
    # Only the refresh token and its owner need to persist between actions.
    account = dict(email=info["email"], refresh_token=creds.refresh_token, client_id=creds.client_id)
    keyring.set_password(SERVICE, "oauth", json.dumps(account))
    return info["email"]


def access_token(sender: str) -> str:
    """Resolve the reviewed account before reserving the draft in SQLite."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    account = _account()
    if not sender or account.get("email") != sender:
        raise GmailError("Gmail account changed. Refresh and review the message again.")
    try:
        client = json.loads(CLIENT_FILE.read_text(encoding="utf-8"))["installed"]
        if client["client_id"] != account["client_id"]:
            raise ValueError
        creds = Credentials(
            token=None, refresh_token=account["refresh_token"],
            token_uri="https://oauth2.googleapis.com/token", client_id=client["client_id"],
            client_secret=client["client_secret"],
        )
        creds.refresh(Request())
        return creds.token
    except Exception:
        raise GmailError("Could not refresh Gmail authorization. Check your connection or reconnect.") from None


def encode_message(sender: str, recipient: str, subject: str, body: str) -> str:
    """Only plain text and a single mailbox. No recipient lists or injected headers."""
    if not EMAIL.fullmatch(recipient) or not EMAIL.fullmatch(sender):
        raise ValueError("Use one plain email address.")
    if not subject.strip() or re.search(r"[\x00-\x1f\x7f]", subject) or not body.strip():
        raise ValueError("Provide a single-line subject and a non-empty body.")
    message = EmailMessage(policy=SMTP)
    message["From"] = sender
    message["To"] = recipient
    message["Subject"] = subject
    message.set_content(body)
    return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")


def deliver(token: str, raw: str, *, send: bool) -> str:
    if send and not send_enabled():
        raise GmailError("Sending is disabled. Set GMAIL_ALLOW_SEND=true and restart the backend.")
    resource = "messages/send" if send else "drafts"
    payload = {"raw": raw} if send else {"message": {"raw": raw}}
    try:
        response = requests.post(
            f"{BASE_URL}/{resource}", json=payload, headers={"Authorization": f"Bearer {token}"},
            timeout=(5, 20), allow_redirects=False,
        )
        if 400 <= response.status_code < 500:
            raise GmailError(f"Gmail rejected the request (HTTP {response.status_code}). Check access and quota.")
        if response.status_code in (200, 201) and response.json().get("id"):
            return response.json()["id"]
    except (requests.RequestException, ValueError, AttributeError):
        pass
    raise UncertainDelivery("No confirmation from Gmail. Check Sent and Drafts before trying again.")


def main() -> None:
    import keyring

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("connect", "disconnect", "status"))
    action = parser.parse_args().action
    try:
        if action == "connect":
            print(f"Connected {connect()}.")
        elif action == "disconnect":
            if _account():
                keyring.delete_password(SERVICE, "oauth")
            print("Removed local authorization. Revoke access at https://myaccount.google.com/connections")
        else:
            print(json.dumps(status(), indent=2))
    except GmailError as exc:
        parser.exit(1, str(exc) + "\n")
    except Exception:
        parser.exit(1, "Check the desktop OAuth configuration, Google consent and OS keyring.\n")


if __name__ == "__main__":
    main()
