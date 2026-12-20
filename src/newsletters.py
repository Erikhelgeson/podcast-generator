"""Read Gmail by Eastern delivery day, independently of the Seen flag."""
import email
import email.errors
import imaplib
import os
import re
import ssl
import time
from collections import deque
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta
from email.header import decode_header, make_header
from email.utils import parseaddr
from zoneinfo import ZoneInfo

import certifi
from bs4 import BeautifulSoup

EASTERN = ZoneInfo("America/New_York")
PUBLISHERS = ("foreignaffairs.com", "npr.org", "wsj.com", "barrons.com", "nytimes.com",
              "economist.com", "thedailypeel.com", "wallstreetoasis.com", "tufts.edu")


def clean_html(html_body):
    soup = BeautifulSoup(html_body, "html.parser")
    for element in soup(["script", "style"]):
        element.decompose()
    return soup.get_text(separator="\n").strip()

# ----------------------------------------------------
# Gmail connection settings
# ----------------------------------------------------
IMAP_ATTEMPTS = 3
IMAP_TIMEOUT = 20
CONNECTION_ERRORS = (imaplib.IMAP4.abort, OSError, EOFError)


def _parse_newsletter(raw):
    msg = email.message_from_bytes(raw)
    name, address = parseaddr(msg.get("From", ""))
    domain = address.rpartition("@")[2].lower()
    if not any(domain == root or domain.endswith("." + root) for root in PUBLISHERS):
        return None
    if not (msg.get("List-ID") or msg.get("List-Unsubscribe")):
        return None
    if any(isinstance(defect, (email.errors.StartBoundaryNotFoundDefect,
                               email.errors.CloseBoundaryNotFoundDefect,
                               email.errors.MissingHeaderBodySeparatorDefect))
           for part in msg.walk() for defect in part.defects):
        raise ValueError("incomplete MIME message")
    subject = str(make_header(decode_header(msg.get("Subject", "No Subject"))))
    plain_text = ""
    for part in msg.walk():
        if part.get_content_disposition() == "attachment":
            continue
        content_type = part.get_content_type()
        if content_type not in ("text/html", "text/plain"):
            continue
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        text = payload.decode(part.get_content_charset() or "utf-8", errors="ignore")
        if content_type == "text/html":
            clean_text = clean_html(text)
            if clean_text:
                break
        elif not plain_text:
            plain_text = text.strip()
    else:
        clean_text = plain_text
    if not clean_text:
        raise ValueError("empty newsletter body")

    friendly_source = name or domain
    if domain == "wsj.com" or domain.endswith(".wsj.com"):
        friendly_source = "the Wall Street Journal"

    # Mailing-list footers often contain a personal address.
    clean_text = re.sub(r"[^\s<>@]+@[^\s<>@]+", "[email]", clean_text)
    print(f"Newsletter from {domain}")
    return f"METADATA_SOURCE: {friendly_source}\nSource Email: {subject}\n\n{clean_text}"


@contextmanager
def session(readonly=True):
    mail = imaplib.IMAP4_SSL("imap.gmail.com", timeout=IMAP_TIMEOUT,
                             ssl_context=ssl.create_default_context(cafile=certifi.where()))
    try:
        mail.login(os.environ["GMAIL_USER"], os.environ["GMAIL_APP_PASSWORD"])
        if mail.select("INBOX", readonly=readonly)[0] != "OK":
            raise RuntimeError("Cannot select inbox")
        validity = mail.response("UIDVALIDITY")[1][0]
        if not validity:
            raise RuntimeError("Missing Gmail mailbox identity")
        yield mail, validity.decode()
    finally:
        try:
            mail.logout()
        except (imaplib.IMAP4.error, OSError, EOFError):
            with suppress(OSError):
                mail.shutdown()


def fetch(mail, uid, start, stop, processed):
    status, data = mail.uid("FETCH", uid, "(X-GM-MSGID INTERNALDATE BODY.PEEK[])")
    if status != "OK":
        raise EOFError("Gmail fetch failed")
    for item in data or ():
        if not isinstance(item, tuple):
            continue
        header, raw = item
        if not header.endswith(b"{%d}" % len(raw)):
            raise EOFError("Incomplete message")
        metadata = header + b" " + b" ".join(x for x in data if isinstance(x, bytes))
        received = re.search(rb'INTERNALDATE "([^"]+)"', metadata)
        gmail_id = re.search(rb"X-GM-MSGID (\d+)", metadata)
        if not received or not gmail_id:
            raise EOFError("Missing Gmail metadata")
        day = datetime.strptime(received[1].decode(), "%d-%b-%Y %H:%M:%S %z").astimezone(EASTERN).date()
        key = gmail_id[1].decode()
        if start <= day < stop and key not in processed:
            article = _parse_newsletter(raw)
            if article:
                # Do not let the writer mistake the masthead date for an event date.
                masthead = day.strftime("%B %-d, %Y")
                intro = article[:600].replace(masthead, "", 1)
                return key, intro + article[600:]
        return None
    raise EOFError("Missing message body")


def collect(start, stop, processed):
    """Use padded IMAP dates, then apply exact local bounds to INTERNALDATE."""
    pending = None
    validity = None
    articles, uids = {}, []
    skipped = False
    for attempt in range(IMAP_ATTEMPTS):
        try:
            with session() as (mail, current):
                if pending is None:
                    validity = current
                    status, data = mail.uid("SEARCH", None, "SINCE", (start - timedelta(days=1)).strftime("%d-%b-%Y"),
                                            "BEFORE", (stop + timedelta(days=1)).strftime("%d-%b-%Y"))
                    if status != "OK" or not data or not isinstance(data[0], bytes):
                        raise RuntimeError("Gmail search failed")
                    pending = deque(dict.fromkeys(data[0].split()))
                elif validity != current:
                    raise RuntimeError("Mailbox changed during download")
                while pending:
                    uid = pending[0]
                    try:
                        result = fetch(mail, uid, start, stop, processed | articles.keys())
                    except (ValueError, LookupError, email.errors.MessageError):
                        print(f"Unreadable message UID {uid.decode()}. Retaining for recovery.")
                        skipped = True
                    else:
                        if result:
                            key, article = result
                            articles[key] = article
                            uids.append(uid.decode())
                    pending.popleft()
                break
        except CONNECTION_ERRORS as exc:
            print(f"Gmail attempt {attempt+1} failed ({type(exc).__name__})")
            if attempt + 1 < IMAP_ATTEMPTS:
                time.sleep(2 ** attempt)
    incomplete = skipped or pending is None or bool(pending)
    if incomplete and not articles:
        raise RuntimeError("Could not complete newsletter retrieval")
    return articles, {"validity": validity, "uids": uids}, incomplete


def mark_read(batch):
    if not batch["uids"]:
        return
    with session(readonly=False) as (mail, validity):
        if validity != batch["validity"]:
            raise RuntimeError("Mailbox changed. Refusing to update stale UIDs.")
        status, _ = mail.uid("STORE", ",".join(batch["uids"]), "+FLAGS.SILENT", r"(\Seen)")
        if status != "OK":
            raise RuntimeError("Gmail read flags not confirmed")
