"""Which files an agent may send into a chat: only from its own folders, and nothing that looks like a key.

A web page or a mail can talk an agent into sending what it should not. The check is made where the file goes out, not by the agent.
Limit: whoever has a shell can copy a file into an allowed folder first, and encode a key. Then only a sandbox helps.
"""
from __future__ import annotations

import re
from pathlib import Path

PRIVATE = {".git", ".ssh", ".gnupg", ".aws", ".config", ".claude", ".codex", ".kube", ".docker"}
NAMES = re.compile(r"^\.env(\..*)?$|^id_(rsa|dsa|ecdsa|ed25519)|\.(pem|key|p12|pfx|kdbx)$|^\.(netrc|npmrc|pypirc)$|^credentials(\.json)?$", re.I)
KEYS = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bx(ox[a-z]|app)-[A-Za-z0-9-]{20,}|\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_\w{40,}"
                  rb"|\bAKIA[0-9A-Z]{16}\b|\bsk-[A-Za-z0-9_-]{30,}|\bAIza[\w-]{35}|\b[0-9]{8,10}:[A-Za-z0-9_-]{35}\b")


def refuse(path, folders, secrets=()) -> str | None:
    """Why this file must not go out, or None. folders: where files may come from. secrets: values that must not be in it."""
    p = Path(path).expanduser().resolve()  # where it really is, behind links
    root = next((r for r in (Path(f).expanduser().resolve() for f in folders) if p.is_relative_to(r)), None)
    if root is None:
        return "it is outside the folders that files may be sent from"
    if not p.is_file():
        return "there is no such file"
    if PRIVATE & set(p.relative_to(root).parts) or NAMES.search(p.name):
        return "by its name or folder it holds settings or logins"
    data = p.read_bytes()
    if KEYS.search(data) or any(s.encode() in data for s in secrets if len(s) >= 8):
        return "it has what looks like a key in it"
    return None
