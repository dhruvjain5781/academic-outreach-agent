"""
Sends emails via Gmail API with approval_id gate and sent_log dedup.
"""

import base64
import json
import os
import re
import secrets
import time
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
SENT_LOG_FILE = os.path.join(DATA_DIR, "sent_log.json")
PENDING_FILE = os.path.join(DATA_DIR, "pending_approvals.json")
CREDENTIALS_FILE = os.path.join(DATA_DIR, "gmail_credentials.json")
TOKEN_FILE = os.path.join(DATA_DIR, "gmail_token.json")

SCOPES = ["https://www.googleapis.com/auth/gmail.send"]


def _load_pending() -> dict:
    if os.path.exists(PENDING_FILE):
        with open(PENDING_FILE) as f:
            return json.load(f)
    return {}


def _save_pending(pending: dict) -> None:
    with open(PENDING_FILE, "w") as f:
        json.dump(pending, f, indent=2)


def _get_gmail_service():
    """Authenticate and return a Gmail API service object."""
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import Request
    from googleapiclient.discovery import build

    creds = None
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not os.path.exists(CREDENTIALS_FILE):
                raise FileNotFoundError(
                    f"Gmail credentials not found at {CREDENTIALS_FILE}.\n"
                    "Follow the setup instructions in README.md to create OAuth2 credentials."
                )
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "w") as f:
            f.write(creds.to_json())

    return build("gmail", "v1", credentials=creds)


def _load_sent_log() -> list[dict]:
    if os.path.exists(SENT_LOG_FILE):
        with open(SENT_LOG_FILE) as f:
            return json.load(f)
    return []


def _append_sent_log(entry: dict) -> None:
    log = _load_sent_log()
    log.append(entry)
    with open(SENT_LOG_FILE, "w") as f:
        json.dump(log, f, indent=2)


def _already_sent(professor: str, university: str) -> bool:
    log = _load_sent_log()
    for entry in log:
        if (
            entry.get("professor", "").lower() == professor.lower() and
            entry.get("university", "").lower() == university.lower()
        ):
            return True
    return False


def generate_approval_id(
    professor: str,
    university: str,
    email: str,
    subject: str,
    draft_text: str,
    email_status: str,
) -> dict:
    """
    Create a pending approval record and return an approval_id.
    This must be called before send_email.

    Returns:
        {"approval_id": str, "expires_in": "single-use"}
    """
    approval_id = "appr_" + secrets.token_hex(8)
    pending = _load_pending()
    pending[approval_id] = {
        "professor": professor,
        "university": university,
        "email": email,
        "subject": subject,
        "draft_text": draft_text,
        "email_status": email_status,
        "created_at": datetime.now(tz=timezone.utc).isoformat(),
    }
    _save_pending(pending)
    return {"approval_id": approval_id, "expires_in": "single-use"}


def send_email(approval_id: str) -> dict:
    """
    Send the email associated with approval_id via Gmail API.
    Consumes the approval_id (single-use).
    Checks sent_log.json for duplicates before sending.

    Args:
        approval_id: Token from generate_approval_id.

    Returns:
        {"sent": bool, "message_id": str | null, "error": str | null}
    """
    pending = _load_pending()
    if approval_id not in pending:
        return {
            "sent": False,
            "message_id": None,
            "error": f"Invalid or already-used approval_id: {approval_id}",
        }

    draft = pending.pop(approval_id)
    _save_pending(pending)  # write back with token removed (single-use enforced)

    # Duplicate check
    if _already_sent(draft["professor"], draft["university"]):
        return {
            "sent": False,
            "message_id": None,
            "error": (
                f"Duplicate send blocked: {draft['professor']} at {draft['university']} "
                "already appears in sent_log.json. Confirm before overriding."
            ),
        }

    # Build MIME message with optional resume attachment
    msg = MIMEMultipart("mixed")
    msg["To"] = draft["email"]
    msg["Subject"] = draft["subject"]
    msg.attach(MIMEText(draft["draft_text"], "plain"))

    # Attach resume PDF if path is saved in profile_context_rules.json
    resume_path = None
    if os.path.exists(os.path.join(DATA_DIR, "profile_context_rules.json")):
        with open(os.path.join(DATA_DIR, "profile_context_rules.json")) as f:
            resume_path = json.load(f).get("resume_path")
    if resume_path and os.path.exists(resume_path):
        from email.mime.application import MIMEApplication
        with open(resume_path, "rb") as f:
            pdf = MIMEApplication(f.read(), _subtype="pdf")
            pdf.add_header(
                "Content-Disposition", "attachment",
                filename=os.path.basename(resume_path)
            )
            msg.attach(pdf)

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()

    try:
        service = _get_gmail_service()
        result = service.users().messages().send(
            userId="me",
            body={"raw": raw},
        ).execute()
        message_id = result.get("id")
    except Exception as e:
        return {"sent": False, "message_id": None, "error": str(e)}

    # Log the send
    log_entry = {
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
        "professor": draft["professor"],
        "university": draft["university"],
        "email": draft["email"],
        "email_status": draft["email_status"],
        "subject": draft["subject"],
        "approval_id": approval_id,
        "message_id": message_id,
        "draft_text": draft["draft_text"],
    }
    _append_sent_log(log_entry)

    return {"sent": True, "message_id": message_id, "error": None}


def get_sent_log() -> list[dict]:
    """Return the full sent log."""
    return _load_sent_log()


def override_duplicate_send(approval_id: str) -> dict:
    """
    Force-send even if a duplicate is detected in sent_log.
    Requires the human to call this explicitly after being warned.
    """
    pending = _load_pending()
    if approval_id not in pending:
        return {
            "sent": False,
            "message_id": None,
            "error": f"Invalid or already-used approval_id: {approval_id}",
        }

    draft = pending[approval_id]

    msg = MIMEMultipart("mixed")
    msg["To"] = draft["email"]
    msg["Subject"] = draft["subject"]
    msg.attach(MIMEText(draft["draft_text"], "plain"))
    resume_path = None
    if os.path.exists(os.path.join(DATA_DIR, "profile_context_rules.json")):
        with open(os.path.join(DATA_DIR, "profile_context_rules.json")) as f:
            resume_path = json.load(f).get("resume_path")
    if resume_path and os.path.exists(resume_path):
        from email.mime.application import MIMEApplication
        with open(resume_path, "rb") as f:
            pdf = MIMEApplication(f.read(), _subtype="pdf")
            pdf.add_header("Content-Disposition", "attachment", filename=os.path.basename(resume_path))
            msg.attach(pdf)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()

    try:
        service = _get_gmail_service()
        result = service.users().messages().send(
            userId="me",
            body={"raw": raw},
        ).execute()
        message_id = result.get("id")
    except Exception as e:
        return {"sent": False, "message_id": None, "error": str(e)}

    pending.pop(approval_id, None)
    _save_pending(pending)

    log_entry = {
        "timestamp": datetime.now(tz=timezone.utc).isoformat(),
        "professor": draft["professor"],
        "university": draft["university"],
        "email": draft["email"],
        "email_status": draft["email_status"],
        "subject": draft["subject"],
        "approval_id": approval_id + "_override",
        "message_id": message_id,
        "draft_text": draft["draft_text"],
    }
    _append_sent_log(log_entry)

    return {"sent": True, "message_id": message_id, "error": None}