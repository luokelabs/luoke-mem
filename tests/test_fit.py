"""Loose first, tightened by each user's own feedback (DESIGN「首要原则」)."""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401  -- first: a temporary home

from luoke_mem import Memory, fit
from luoke_mem import learn as L
from luoke_mem.memory import WholeMemory

NOW = time.mktime((2026, 10, 14, 22, 0, 0, 0, 0, -1))
AT = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(NOW))


class FitTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "mem.db")
        self.mail = Memory(self.path, tool="luoke-mail")
        self.ime = Memory(self.path, tool="luoke-ime")
        self.whole = WholeMemory(self.path)

    def tearDown(self):
        for m in (self.mail, self.ime, self.whole):
            m.close()
        shutil.rmtree(self.dir)

    def acted(self, sender, category="promotion", action="archive", day=10):
        return self.mail.record("user", "activity", f"{sender} {action}", topic="mail-acted", happened_at=f"2026-10-{day:02d} 10:00:00",
                                data={"account": "a", "sender": sender, "action": action, "category": category})

    def habit(self, sender, category="promotion"):
        ids = [self.acted(sender, category, day=d) for d in (10, 11)]
        L.ruminate(self.whole, NOW)
        return next(n for n in self.whole.notes(kinds=["preference"], status=["proposed", "observed", "active"])
                    if (n["data"] or {}).get("sender") == sender), ids

    def fact(self, text, topic):
        rid = self.mail.record("third_party", "statement", f"来信：{text}", topic="received-mail")
        return self.mail.propose("fact", text, [rid], topic=topic)

    def test_the_bar_moves_with_what_was_said(self):
        self.assertEqual([fit.level(*x) for x in ((0, 0), (1, 0), (2, 0), (2, 2), (3, 2), (4, 2), (4, 3), (0, 2), (0, 3), (1, 3))],
                         [0, 0, 1, 0, 1, 2, 1, 0, -1, 0])

    def test_no_to_one_family_tightens_that_family_alone(self):
        first, _ = self.habit("a@x")
        second, _ = self.habit("b@x")
        self.whole.reject(first["id"])
        self.whole.reject(second["id"])
        self.assertEqual(fit.standing(self.whole)["habit:archive:promotion"], 1)
        for d in (12, 13):
            self.acted("c@x", day=d)                                  # the same kind of mail: two is no longer enough
            self.acted("d@x", "finance", day=d)                       # another kind: still two
        L.ruminate(self.whole, NOW)
        senders = {(n["data"] or {}).get("sender") for n in self.whole.notes(kinds=["preference"], status=["proposed", "active"])}
        self.assertNotIn("c@x", senders)
        self.assertIn("d@x", senders)
        self.acted("c@x", day=14)
        L.ruminate(self.whole, NOW + 60)
        self.assertIn("c@x", {(n["data"] or {}).get("sender") for n in self.whole.notes(kinds=["preference"], status=["proposed"])})

    def test_always_yes_loosens(self):
        for s in ("a@x", "b@x", "c@x"):
            n, _ = self.habit(s)
            self.whole.confirm(n["id"])
        self.assertEqual(fit.standing(self.whole)["habit:archive:promotion"], -1)
        self.acted("once@x", day=12)
        L.ruminate(self.whole, NOW)
        self.assertIn("once@x", {(n["data"] or {}).get("sender") for n in self.whole.notes(kinds=["preference"], status=["proposed"])})

    def test_undoing_counts_more_than_a_no(self):
        n, _ = self.habit("a@x")
        self.whole.confirm(n["id"])
        rid = self.mail.record("user", "activity", "撤回", topic="mail-undo-auto", data={"note_id": n["id"], "sender": "a@x"})
        with self.whole._lock, self.whole.db:
            self.whole.db.execute("INSERT INTO cites (note_id, record_id) VALUES (?, ?)", (n["id"], rid))
        self.assertEqual(fit.tally(self.whole)["habit:archive:promotion"], [2.0, 1])
        self.assertEqual(fit.standing(self.whole)["habit:archive:promotion"], 1)

    def test_unanswered_past_its_time_is_a_light_no_and_taken_back_is_none(self):
        n, _ = self.habit("a@x")
        with self.whole._lock, self.whole.db:
            for at, exp in (("2026-10-20 00:00:00", "2026-10-19 00:00:00"), ("2026-10-18 00:00:00", "2026-10-19 00:00:00")):
                self.whole.db.execute("INSERT INTO asks (tool, kind, text, urgency, answer, about_note, status, created_at, expires_at, decided_at)"
                                      " VALUES ('luoke-mem', 'question', ?, 'normal', '{}', ?, 'withdrawn', ?, ?, ?)", (at, n["id"], at, exp, at))
        self.assertEqual(fit.tally(self.whole)["habit:archive:promotion"][0], 0.5)

    def test_facts_the_user_keeps_refusing_go_under_watch_by_their_family(self):
        a, b, c = self.fact("使用 Aservice", "服务:A"), self.fact("使用 Bservice", "服务:B"), self.fact("使用 Cservice", "服务:C")
        other = self.fact("持有 Dbank 账户", "账户:D")
        self.whole.reject(a)
        self.whole.reject(b)
        L.ruminate(self.whole, NOW)
        self.assertEqual(self.whole.note(c)["status"], "observed")
        self.assertEqual(self.whole.note(other)["status"], "proposed")

    def test_reject_a_whole_family(self):
        a, b = self.fact("使用 Aservice", "服务:A"), self.fact("使用 Bservice", "服务:B")
        other = self.fact("持有 Dbank 账户", "账户:D")
        self.assertEqual(self.whole.reject_family(a), 2)
        self.assertEqual((self.whole.note(b)["status"], self.whole.note(other)["status"]), ("rejected", "proposed"))
        self.assertEqual(fit.standing(self.whole)["fact:服务"], 1)

    def test_a_deleted_note_leaves_a_count_and_not_its_words(self):
        a, b = self.fact("使用 Aservice", "服务:A"), self.fact("使用 Bservice", "服务:B")
        self.whole.forget(a)
        self.whole.forget(b)
        self.assertEqual(fit.tally(self.whole)["fact:服务"], [2.0, 0])
        with self.whole._lock:
            kept = self.whole.db.execute("SELECT value FROM learning WHERE name=?", (fit.DELETED_KEY,)).fetchone()[0]
        self.assertEqual(json.loads(kept), {"fact:服务": 2})
        self.whole.forget_all()
        self.assertEqual(fit.tally(self.whole), {})

    def test_a_topic_family_told_no_is_not_asked_early(self):
        def typed(text, day):
            return self.ime.record("user", "statement", text, topic="ime-commit", data={"app": "x"}, happened_at=f"2026-10-{day:02d} 10:00:00")
        for text in ("马拉松配速", "潜水执照"):
            ids = [typed(f"{text} 第 {d} 天", d) for d in (10, 11)]
            self.whole.reject(self.whole.propose("interest", text, ids, now=AT))
        ids = [typed(f"手冲咖啡 第 {d} 天", d) for d in (12, 13)]
        near = self.whole.propose("interest", "手冲咖啡", ids, now=AT)
        L.ruminate(self.whole, NOW)
        self.assertEqual(self.whole.note(near)["status"], "proposed")
        self.assertEqual(Memory(self.path, tool="luoke-agent").asks(now=AT), [])


if __name__ == "__main__":
    unittest.main()
