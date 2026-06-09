#!/usr/bin/env python3
"""
iCloud LLM Email Cleaner (OpenAI) — safe IMAP workflow
======================================================

What it does
------------
- Connects to iCloud Mail over IMAP.
- Samples messages from a mailbox, usually INBOX.
- Asks an OpenAI model to classify each email.
- Defaults to DRY RUN: no email is changed.
- Writes a CSV review log for every decision (in ./logs by default).
- In --apply mode, moves mail into review/organization folders.
- Does NOT permanently delete by default. "delete" decisions go to an
  "AI Review Delete" folder unless you explicitly pass --allow-delete.

Install
-------
  python3 -m pip install --upgrade openai

Credentials
-----------
  export ICLOUD_EMAIL="you@icloud.com"
  export ICLOUD_APP_PASSWORD="xxxx-xxxx-xxxx-xxxx"   # Apple app-specific password
  export OPENAI_API_KEY="sk-..."
  export OPENAI_MODEL="gpt-4.1-mini"                 # optional; change anytime

Run safely first
----------------
  python3 icloud_llm_cleaner_openai.py --limit 25

Apply moves after reviewing the CSV
-----------------------------------
  python3 icloud_llm_cleaner_openai.py --limit 100 --apply

Permanently delete messages classified as delete — only after testing
--------------------------------------------------------------------
  python3 icloud_llm_cleaner_openai.py --limit 100 --apply --allow-delete
"""

from __future__ import annotations

import argparse
import csv
import email
import imaplib
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.header import decode_header
from email.message import Message
from email.utils import parseaddr
from typing import Any

from openai import OpenAI

ICLOUD_IMAP_HOST = "imap.mail.me.com"
ICLOUD_IMAP_PORT = 993

ACTIONS = [
    "delete",
    "newsletters",
    "receipts",
    "work",
    "personal",
    "social",
    "travel",
    "finance",
    "keep",
]

# Plain top-level folders are more portable across IMAP clients than nested paths.
FOLDER_MAP = {
    "delete": "AI Review Delete",
    "newsletters": "AI Newsletters",
    "receipts": "AI Receipts",
    "work": "AI Work",
    "personal": "AI Personal",
    "social": "AI Social",
    "travel": "AI Travel",
    "finance": "AI Finance",
    "keep": None,  # leave in place
}

SYSTEM_PROMPT = """You are a careful email organizer.
Classify each email into exactly one action.

Actions:
- delete: spam, cold sales, old promotions, low-value marketing, routine notifications that are not worth keeping
- newsletters: newsletters, digests, blog/community updates worth keeping outside the inbox
- receipts: receipts, invoices, order confirmations, shipping confirmations
- work: professional, recruiting, business, school, or project-related email
- personal: real personal messages from individuals
- social: social-media or community notifications worth keeping
- travel: flights, hotels, reservations, tickets, itinerary, rideshare
- finance: banking, credit card, tax, insurance, investment, payroll
- keep: important or ambiguous messages that should remain in the current mailbox

Be conservative with anything that might be legally, financially, medically, personally, or professionally important: use keep, finance, work, personal, travel, or receipts rather than delete.
For obvious marketing or cold outreach, use delete.
Return only structured JSON matching the schema."""

JSON_SCHEMA: dict[str, Any] = {
    "name": "email_batch_decisions",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "decisions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "index": {"type": "integer"},
                        "action": {"type": "string", "enum": ACTIONS},
                        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                        "reason": {"type": "string"},
                    },
                    "required": ["index", "action", "confidence", "reason"],
                },
            }
        },
        "required": ["decisions"],
    },
}


@dataclass
class EmailItem:
    uid: bytes
    msg: Message
    subject: str
    sender_name: str
    sender_addr: str
    date: str
    body: str


def decode_mime(value: str | None) -> str:
    if not value:
        return ""
    out: list[str] = []
    for part, charset in decode_header(value):
        if isinstance(part, bytes):
            out.append(part.decode(charset or "utf-8", errors="replace"))
        else:
            out.append(part)
    return " ".join(out).strip()


def normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def extract_text_body(msg: Message, max_chars: int = 2000) -> str:
    chunks: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            disposition = (part.get("Content-Disposition") or "").lower()
            if "attachment" in disposition:
                continue
            if content_type == "text/plain":
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or "utf-8"
                    chunks.append(payload.decode(charset, errors="replace"))
            elif content_type == "text/html" and not chunks:
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or "utf-8"
                    html = payload.decode(charset, errors="replace")
                    text = re.sub(r"<[^>]+>", " ", html)
                    chunks.append(text)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            chunks.append(payload.decode(charset, errors="replace"))

    return normalize_ws("\n".join(chunks))[:max_chars]


def imap_quote(mailbox: str) -> str:
    # Escape backslashes and quotes for quoted IMAP mailbox names.
    return '"' + mailbox.replace("\\", "\\\\").replace('"', '\\"') + '"'


def ensure_folder(imap: imaplib.IMAP4_SSL, folder: str) -> None:
    typ, _ = imap.create(imap_quote(folder))
    # OK = created; NO often means already exists. Do not fail on existing folders.
    if typ not in {"OK", "NO"}:
        raise RuntimeError(f"Could not create folder {folder!r}: {typ}")


def connect_icloud() -> imaplib.IMAP4_SSL:
    icloud_email = os.getenv("ICLOUD_EMAIL")
    icloud_password = os.getenv("ICLOUD_APP_PASSWORD")
    if not icloud_email or not icloud_password:
        raise SystemExit("Missing ICLOUD_EMAIL or ICLOUD_APP_PASSWORD environment variable.")

    imap = imaplib.IMAP4_SSL(ICLOUD_IMAP_HOST, ICLOUD_IMAP_PORT)
    imap.login(icloud_email, icloud_password)
    return imap


def resolve_log_path(cli_log_path: str | None, timestamp: str) -> str:
    if cli_log_path:
        log_path = os.path.abspath(os.path.expanduser(cli_log_path))
    else:
        log_path = os.path.join(os.getcwd(), "logs", f"icloud_cleaner_decisions_{timestamp}.csv")
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    return log_path


def fetch_messages(imap: imaplib.IMAP4_SSL, mailbox: str, limit: int, oldest_first: bool) -> list[EmailItem]:
    typ, _ = imap.select(imap_quote(mailbox))
    if typ != "OK":
        raise RuntimeError(f"Could not select mailbox {mailbox!r}")

    typ, data = imap.uid("search", None, "ALL")
    if typ != "OK" or not data or not data[0]:
        return []

    uids = data[0].split()
    selected = uids[:limit] if oldest_first else uids[-limit:]

    items: list[EmailItem] = []
    for uid in selected:
        # BODY.PEEK avoids marking messages as read.
        typ, msg_data = imap.uid("fetch", uid, "(BODY.PEEK[])")
        if typ != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
            print(f"Warning: failed to fetch UID {uid!r}", file=sys.stderr)
            continue
        msg = email.message_from_bytes(msg_data[0][1])
        sender_name, sender_addr = parseaddr(decode_mime(msg.get("From")))
        items.append(
            EmailItem(
                uid=uid,
                msg=msg,
                subject=decode_mime(msg.get("Subject")) or "(no subject)",
                sender_name=sender_name,
                sender_addr=sender_addr,
                date=msg.get("Date", ""),
                body=extract_text_body(msg),
            )
        )
    return items


def summarize_for_model(batch: list[EmailItem]) -> str:
    parts: list[str] = []
    for i, item in enumerate(batch):
        parts.append(
            f"Email {i}\n"
            f"From: {item.sender_name} <{item.sender_addr}>\n"
            f"Subject: {item.subject}\n"
            f"Date: {item.date}\n"
            f"Body: {item.body[:1200]}"
        )
    return "Classify these emails. Return one decision per email.\n\n" + "\n\n---\n\n".join(parts)


def classify_batch(client: OpenAI, model: str, batch: list[EmailItem]) -> list[dict[str, Any]]:
    response = client.chat.completions.create(
        model=model,
        temperature=0,
        response_format={"type": "json_schema", "json_schema": JSON_SCHEMA},
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": summarize_for_model(batch)},
        ],
    )
    content = response.choices[0].message.content or "{}"
    parsed = json.loads(content)
    decisions = parsed.get("decisions", [])

    # Basic sanity check: one valid decision per batch index.
    by_index = {int(d["index"]): d for d in decisions if "index" in d}
    safe: list[dict[str, Any]] = []
    for i in range(len(batch)):
        d = by_index.get(i)
        if not d or d.get("action") not in ACTIONS:
            d = {"index": i, "action": "keep", "confidence": 0, "reason": "Missing/invalid model decision; kept safely."}
        safe.append(d)
    return safe


def move_uid(imap: imaplib.IMAP4_SSL, uid: bytes, destination: str) -> None:
    typ, _ = imap.uid("copy", uid, imap_quote(destination))
    if typ != "OK":
        raise RuntimeError(f"Copy to {destination!r} failed for UID {uid.decode(errors='replace')}")
    typ, _ = imap.uid("store", uid, "+FLAGS", "(\\Deleted)")
    if typ != "OK":
        raise RuntimeError(f"Mark deleted failed for UID {uid.decode(errors='replace')}")


def delete_uid(imap: imaplib.IMAP4_SSL, uid: bytes) -> None:
    typ, _ = imap.uid("store", uid, "+FLAGS", "(\\Deleted)")
    if typ != "OK":
        raise RuntimeError(f"Mark deleted failed for UID {uid.decode(errors='replace')}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Clean iCloud Mail with an LLM over IMAP.")
    parser.add_argument("--mailbox", default="INBOX", help="Mailbox to process. Default: INBOX")
    parser.add_argument("--limit", type=int, default=25, help="Number of messages to process. Default: 25")
    parser.add_argument("--batch-size", type=int, default=10, help="Messages per model call. Default: 10")
    parser.add_argument("--oldest-first", action="store_true", help="Process oldest messages instead of newest")
    parser.add_argument("--apply", action="store_true", help="Actually move/delete messages. Without this, dry run only.")
    parser.add_argument("--allow-delete", action="store_true", help="Permanently delete delete-classified messages. Dangerous.")
    parser.add_argument(
        "--log",
        default=None,
        help="CSV log path. Default: ./logs/icloud_cleaner_decisions_<timestamp>.csv",
    )
    args = parser.parse_args()

    if args.limit <= 0:
        raise SystemExit("--limit must be positive")
    if args.batch_size <= 0 or args.batch_size > 25:
        raise SystemExit("--batch-size must be between 1 and 25")

    if not os.getenv("OPENAI_API_KEY"):
        raise SystemExit("Missing OPENAI_API_KEY environment variable.")
    model = os.getenv("OPENAI_MODEL", "gpt-4.1-mini")

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    log_path = resolve_log_path(args.log, timestamp)

    print("Mode:", "APPLY" if args.apply else "DRY RUN — no email changes")
    print(f"Model: {model}")
    print(f"Mailbox: {args.mailbox}")
    print(f"Limit: {args.limit}")
    print(f"Log: {log_path}")

    imap = connect_icloud()
    client = OpenAI()

    try:
        if args.apply:
            for action, folder in FOLDER_MAP.items():
                if folder and not (action == "delete" and args.allow_delete):
                    ensure_folder(imap, folder)

        items = fetch_messages(imap, args.mailbox, args.limit, args.oldest_first)
        print(f"Fetched {len(items)} messages.")

        totals = {a: 0 for a in ACTIONS}
        with open(log_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=["uid", "action", "confidence", "subject", "from", "date", "reason", "applied"],
            )
            writer.writeheader()

            for start in range(0, len(items), args.batch_size):
                batch = items[start : start + args.batch_size]
                batch_no = start // args.batch_size + 1
                print(f"\nBatch {batch_no}: classifying {len(batch)} messages...")
                decisions = classify_batch(client, model, batch)

                for d in decisions:
                    idx = int(d["index"])
                    item = batch[idx]
                    action = str(d["action"])
                    confidence = float(d.get("confidence", 0))
                    reason = str(d.get("reason", ""))
                    totals[action] += 1
                    applied = "no"

                    if args.apply:
                        try:
                            if action == "keep":
                                applied = "kept"
                            elif action == "delete" and args.allow_delete:
                                delete_uid(imap, item.uid)
                                applied = "deleted"
                            else:
                                destination = FOLDER_MAP[action]
                                if destination:
                                    move_uid(imap, item.uid, destination)
                                    applied = f"moved to {destination}"
                        except Exception as exc:
                            applied = f"ERROR: {exc}"

                    writer.writerow(
                        {
                            "uid": item.uid.decode(errors="replace"),
                            "action": action,
                            "confidence": confidence,
                            "subject": item.subject,
                            "from": item.sender_addr,
                            "date": item.date,
                            "reason": reason,
                            "applied": applied,
                        }
                    )
                    print(f"  {action.upper():12} {confidence:.2f}  {item.subject[:70]} — {reason}")

                if args.apply:
                    imap.expunge()
                time.sleep(0.5)

        print("\nSummary")
        for action, count in totals.items():
            if count:
                print(f"  {action:12} {count}")
        if not args.apply:
            print("\nDry run complete. Review the CSV, then rerun with --apply when ready.")
        elif args.apply and not args.allow_delete:
            print("\nApplied moves. Delete-classified messages were moved to AI Review Delete, not permanently deleted.")
        else:
            print("\nApplied moves/deletions. Messages marked delete were permanently expunged.")
    finally:
        try:
            imap.logout()
        except Exception:
            pass


if __name__ == "__main__":
    main()
