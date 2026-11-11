"""Loose first, tightened by each user's own feedback (DESIGN「首要原则」).

Every rule starts broad; what this user does with what is put to them moves the bar for that family of proposals,
and for no other. There is no list here of what should not be proposed: only what the user's answers say. Hard lines
(credentials, what needs the user's word, nothing leaves the machine) are not bars and are not touched from here."""
from __future__ import annotations

import json

from .memory import DELETED, DELETED_KEY, DISMISSED, EXPIRED, NEVER, UNDONE, UNSUBSCRIBE, _families, deleted, family, level, same_family  # noqa: F401


def tally(whole) -> dict:
    """family -> [no, yes] from everything this user has done with what was put to them."""
    notes, out = _families(whole), {}
    def add(fam, no=0.0, yes=0):
        t = out.setdefault(fam, [0.0, 0])
        t[0] += no
        t[1] += yes
    for fam, status, decided in notes.values():
        if decided:
            add(fam, *((1,) if status == "rejected" else (0, 1)))
    with whole._lock:
        undone = [r[0] for r in whole.db.execute("SELECT DISTINCT c.note_id FROM cites c JOIN records r ON r.id=c.record_id"
                                                 " WHERE r.topic='mail-undo-auto'")]
        asks = whole.db.execute("SELECT about_note, key, status, decided_at, expires_at FROM asks"
                                " WHERE status IN ('dismissed', 'never', 'withdrawn', 'answered')").fetchall()
        row = whole.db.execute("SELECT value FROM learning WHERE name=?", (DELETED_KEY,)).fetchone()
    for nid in undone:
        if nid in notes:
            add(notes[nid][0], UNDONE)
    for about, key, status, decided, expires in asks:
        fam = notes[about][0] if about in notes else UNSUBSCRIBE if (key or "").startswith(f"{UNSUBSCRIBE}:") else None
        if not fam:
            continue
        if status == "answered" and fam == UNSUBSCRIBE:
            add(fam, yes=1)
        elif status == "dismissed":
            add(fam, DISMISSED)
        elif status == "never":
            add(fam, NEVER)
        elif status == "withdrawn" and expires and decided and decided >= expires:   # left unanswered past its time
            add(fam, EXPIRED)
    for fam, n in (json.loads(row[0]) if row else {}).items():
        add(fam, n * DELETED)
    return out


def standing(whole) -> dict:
    """family -> how far its bar has moved for this user (0 for any family not in it)."""
    return {fam: level(no, yes) for fam, (no, yes) in tally(whole).items()}
