#!/usr/bin/python3 -B
"""Verify a replacement Google app password without opening the mailbox."""
import getpass
import imaplib
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def main():
    if not sys.stdin.isatty():
        raise SystemExit("Run this from a private Terminal window.")
    user = next(line.split("=", 1)[1].strip().strip('"') for line in
                (ROOT / "run.sh").read_text().splitlines() if line.startswith("export GMAIL_USER="))
    print(f"Daily podcast for {user}. Use only a NEW Google app password.")
    password = "".join(getpass.getpass("Paste the 16-character app password (hidden) and press Return: ").split())
    if len(password) != 16 or not password.isascii() or not password.isalnum():
        raise SystemExit("Expected a 16-character app password. Nothing saved.")
    try:
        with imaplib.IMAP4_SSL("imap.gmail.com", timeout=20) as mail:
            mail.login(user, password)
    except (imaplib.IMAP4.error, OSError):
        raise SystemExit("Google sign-in failed. Nothing saved. Verify the account and try again.")
    directory = ROOT / ".secrets"
    directory.mkdir(mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as output:
        output.write(password)
    os.replace(output.name, directory / "gmail")
    print("Google sign-in verified. New app password saved for the daily podcast.")


if __name__ == "__main__":
    main()
