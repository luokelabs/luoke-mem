"""People (0.30): the facts from the user's own mail about one person gathered into one, their names and the English
names the user types becoming terms (voice hotwords). Made-up mail and typing only."""
from __future__ import annotations

import os
import re
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock
from contextlib import closing

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401  -- first: a temporary home; the real memory is refused

from luoke_mem import Memory, WholeMemory, learn as L  # noqa: E402
from luoke_mem.memory import _person  # noqa: E402

NOW = time.mktime((2026, 11, 9, 22, 0, 0, 0, 0, -1))
AT = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(NOW))


class PeopleTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="luoke-mem-people-")
        self.path = os.path.join(self.dir, "mem.db")
        self.mail = Memory(self.path, tool="luoke-mail")
        self.ime = Memory(self.path, tool="luoke-ime")
        self.whole = WholeMemory(self.path)

    def tearDown(self):
        for m in (self.whole, self.mail, self.ime):
            m.close()

    def sent(self, topic, text, days=("2026-10-20", "2026-10-28")):
        """A fact from the user's own mail, as luoke-mail writes one: a statement per message, then conclude."""
        cites = [self.mail.record("user", "statement", text, topic="sent-mail", ref=f"m{i}-{topic}",
                                  data={"subject": topic, "sender": "self", "by": "user"}, happened_at=f"{d} 09:00:00")
                 for i, d in enumerate(days)]
        return self.mail.conclude("fact", text, cites, topic=topic, why="2 封你发出的邮件里提到", now=f"{days[-1]} 10:00:00")

    def typed(self, text, day):
        return self.ime.record("user", "statement", text, topic="ime-commit", data={"app": "com.apple.Notes"},
                               happened_at=f"2026-11-{day:02d} 10:00:00")

    def hotwords(self):
        """What the input method reads for voice: notes(kinds=["term"]) -- in effect."""
        return {n["text"]: n for n in self.ime.notes(kinds=["term"])}

    # ---- who a fact is about -------------------------------------------------------------------------------
    def test_who_a_fact_is_about(self):
        self.assertEqual(_person("同事:王磊", "同事：王磊（WangLei@corp.example）"), ("同事", "王磊", ["wanglei@corp.example"]))
        self.assertEqual(_person("客户：Mira Chen", "客户：Mira Chen"), ("客户", "Mira Chen", []))
        for topic in ("职位", "机构:某银行", "工作:主控", None, "同事:"):
            self.assertIsNone(_person(topic, "x"), topic)

    def test_facts_about_one_person_become_one(self):
        a = self.sent("同事:王磊", "同事：王磊（wanglei@corp.example）")
        b = self.sent("合作方:Wang Lei", "合作方：Wang Lei（WANGLEI@corp.example）")     # the same address: the same man
        c = self.sent("上级:王总", "上级：王总")
        self.assertEqual(L.ruminate(self.whole, NOW)["people"], 2)
        people = {e["name"]: e for e in self.whole.entities(kind="person")}
        self.assertEqual(set(people), {"王磊", "王总"})
        wang = people["王磊"]
        self.assertEqual(wang["status"], "active")
        self.assertEqual({a.get("name") or a.get("address") for a in wang["aliases"]},
                         {"王磊", "Wang Lei", "wanglei@corp.example"})
        self.assertEqual({r["relation"] for r in wang["relations"]}, {"同事", "合作方"})
        about = self.whole.entity(wang["id"])["about"]
        self.assertTrue({a, b} <= {n["id"] for n in about})
        self.assertEqual(self.whole.note(c)["entity"], people["王总"]["id"])
        self.assertIsNone(self.whole.note(self.sent("职位", "职位：产品经理"))["entity"])   # about the user: no one
        again = L.ruminate(self.whole, NOW)                                               # the same people again
        self.assertEqual(again["people"], 2)
        self.assertEqual({e["id"] for e in self.whole.entities()}, {wang["id"], people["王总"]["id"]})

    def test_names_alike_are_asked_whether_one_person(self):
        """0.39: two people the memory keeps apart whose names look alike, or whose addresses are the same before the
        @, are asked about; 是 merges them, 不是 is never asked again."""
        self.assertTrue(L._alike_names("王磊", "王磊老师"))
        self.assertTrue(L._alike_names("Frank", "Frank Lou"))
        self.assertTrue(L._alike_names("Lou Frank", "frank lou"))
        for a, b in (("王磊", "王"), ("王磊", "王总"), ("王磊", "王磊的同事在北京"), ("Al", "Al Chen"), ("Ann", "Anna")):
            self.assertFalse(L._alike_names(a, b), (a, b))
        self.sent("同事:王磊", "同事：王磊（wanglei@corp.example）")
        self.sent("上级:王磊老师", "上级：王磊老师")
        self.sent("客户:Mira", "客户：Mira")
        self.sent("客户:Mira Chen", "客户：Mira Chen")
        self.sent("朋友:小王", "朋友：小王（wanglei@home.example）")
        self.sent("上级:王总", "上级：王总")
        done = L.ruminate(self.whole, NOW)
        self.assertEqual(done["people"], 6)
        asks = {a["text"]: a for a in self.whole.asks(status=["open"]) if a["key"].startswith("same-person:")}
        self.assertEqual(done["questions"], 3)                                        # three a day, all told
        self.assertEqual({frozenset(re.findall(r"「([^」]+)」", t)) for t in asks},
                         {frozenset({"王磊", "王磊老师"}), frozenset({"Mira", "Mira Chen"}), frozenset({"王磊", "小王"})})
        teacher = next(a for t, a in asks.items() if "王磊老师" in t)
        self.assertEqual((teacher["why"], teacher["answer"]), ("两个称呼，一个里带着另一个。", {"type": "yes_no"}))
        with self.assertRaises(ValueError):
            self.whole.reply(teacher["id"], "answer", "可能吧", now=AT)
        self.whole.reply(teacher["id"], "answer", "是", now=AT)
        people = {e["name"]: e for e in self.whole.entities(kind="person")}
        self.assertNotIn("王磊老师", people)
        self.assertIn("王磊老师", {x.get("name") for x in people["王磊"]["aliases"]})
        self.assertEqual({r["relation"] for r in people["王磊"]["relations"]}, {"同事", "上级"})
        mira = next(a for t, a in asks.items() if "Mira" in t)
        self.whole.reply(mira["id"], "answer", "不是", now=AT)
        self.assertEqual(self.whole.asks(status=["never"])[0]["id"], mira["id"])
        later = NOW + 3 * 86400
        L.ruminate(self.whole, later)
        texts = [a["text"] for a in self.whole.asks(status=["open"], now=AT)]
        self.assertFalse(any("Mira" in t or "王磊老师" in t for t in texts), texts)   # merged; said 不是
        self.assertTrue(any("小王" in t for t in texts), texts)                                   # wanglei@ twice
        wang = next(a for a in self.whole.asks(status=["open"], now=AT) if "小王" in a["text"])
        self.assertEqual(wang["why"], "两个邮箱地址 @ 前面一样（wanglei）。")
        people = {e["name"]: e for e in self.whole.entities(kind="person")}
        self.whole.merge_people(people["王磊"]["id"], people["小王"]["id"], now=AT)    # done on the page instead
        L.ruminate(self.whole, later + 3600)
        self.assertNotIn(wang["id"], [a["id"] for a in self.whole.asks(status=["open"], now=AT)])   # taken back

    def test_only_people_the_user_writes_about(self):
        r = self.mail.record("third_party", "statement", "王小明发来 3 封", topic="received-mail", happened_at="2026-10-20 09:00:00")
        self.mail.propose("fact", "同事：王小明", [r], topic="同事:王小明")
        L.ruminate(self.whole, NOW)
        self.assertEqual(self.whole.entities(), [])

    def test_names_of_ones_people_are_hotwords(self):
        self.sent("同事:王磊", "同事：王磊（wanglei@corp.example）")
        self.sent("同事:Mira", "同事：Mira", days=("2026-11-01",))      # one mail: a guess, so not a hotword yet
        L.ruminate(self.whole, NOW)
        words = self.hotwords()
        self.assertIn("王磊", words)
        self.assertNotIn("Mira", words)
        self.assertNotIn("wanglei@corp.example", words)
        self.assertEqual(words["王磊"]["data"], {"sort": "person"})
        self.assertEqual(words["王磊"]["entity"], self.whole.entities()[0]["id"])
        L.ruminate(self.whole, NOW)                                     # tidying does not set a name aside: not typed
        self.assertIn("王磊", self.hotwords())
        self.whole.reject(self.hotwords()["王磊"]["id"])                   # struck: not back
        L.ruminate(self.whole, NOW)
        self.assertNotIn("王磊", self.hotwords())

    def test_old_mail_names_no_hotword(self):
        self.sent("同事:李雷", "同事：李雷", days=("2026-05-01", "2026-05-09"))
        L.ruminate(self.whole, NOW)
        self.assertEqual(len(self.whole.entities()), 1)
        self.assertNotIn("李雷", self.hotwords())

    def test_forgetting_the_fact_forgets_the_person_at_once(self):
        a = self.sent("同事:王磊", "同事：王磊（wanglei@corp.example）")
        L.ruminate(self.whole, NOW)
        term = self.hotwords()["王磊"]["id"]
        self.whole.forget(term)
        self.whole.forget(a)
        self.assertEqual(self.whole.entities(), [])
        with closing(sqlite3.connect(self.path)) as db, db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM entities").fetchone()[0], 0)
        b = self.sent("同事:王磊", "同事：王磊（wanglei@corp.example）")
        c = self.sent("同事:王磊b", "同事：王磊b（wl2@corp.example）")
        L.ruminate(self.whole, NOW)
        self.whole.forget(c)                                            # one of two: its address goes with it
        (wang,) = self.whole.entities()
        self.assertNotIn("wl2@corp.example", [a.get("address") for a in wang["aliases"]])
        self.whole.forget_all()
        self.assertEqual(self.whole.entities(), [])
        self.assertIsNotNone(b)

    def test_english_names_from_typing(self):
        for day in (3, 4, 5):
            self.typed("The Claude Code run passed, pushed to GitHub", day)
            self.typed("Thanks! Claude Code again", day)
        self.typed("Maybe later", 5)
        L.ruminate(self.whole, NOW)
        words = self.hotwords()
        self.assertIn("Claude Code", words)
        self.assertEqual(words["Claude Code"]["data"], {"sort": "name"})
        self.assertNotIn("The Claude Code", words)
        self.assertNotIn("Thanks", words)
        self.assertNotIn("Maybe", words)
        guesses = {n["text"] for n in self.whole.notes(kinds=["term"], status=["proposed"])}
        self.assertIn("GitHub", guesses)                                # 3 days, 3 times: waits for 5
        for day in (6, 7):
            self.typed("GitHub is down", day)
        L.ruminate(self.whole, NOW)
        self.assertIn("GitHub", self.hotwords())
        self.assertTrue(L._get(self.whole, "names.last_id"))          # read once: only what is new next time


    # ---- whom the user writes to (0.31) ----------------------------------------------------------------------
    def wrote(self, addr, name, month, count, to=None, cc=0, day="20", subjects=None):
        """luoke-mail's mail-contact: one record per address and month (a later count: the same ref again)."""
        return self.mail.record("user", "activity", f"写信给 {name} <{addr}>：{month} 共 {count} 封", topic="mail-contact",
                                ref=f"{addr}@{month}", happened_at=f"{month}-{day} 18:00:00",
                                data={"name": name, "month": month, "count": count, "to": count if to is None else to,
                                      "cc": cc, "account": "me@example.org", "sender": addr, "by": "user",
                                      **({"subjects": subjects} if subjects else {})})

    def test_someone_written_to_in_two_months_is_a_person(self):
        self.wrote("lin@corp.example", "林晓", "2026-09", 3)
        self.wrote("lin@corp.example", "林晓", "2026-10", 1)
        self.wrote("lin@corp.example", "林晓", "2026-10", 2, day="28")    # the month counted again: 2, not 3
        self.wrote("once@corp.example", "只写过一次", "2026-10", 1)
        self.wrote("team@corp.example", "Product Team", "2026-09", 5)
        self.wrote("team@corp.example", "Product Team", "2026-10", 5)
        self.wrote("cc@corp.example", "抄送的人", "2026-09", 2, to=0, cc=2)
        self.wrote("cc@corp.example", "抄送的人", "2026-10", 2, to=0, cc=2)
        L.ruminate(self.whole, NOW)
        (lin,) = self.whole.entities()
        self.assertEqual((lin["name"], lin["status"]), ("林晓", "active"))
        c = lin["contact"]
        self.assertEqual((c["first"], c["last"], c["months"], c["count"], c["lapsed"]), ("2026-09", "2026-10", 2, 5, False))
        self.assertIn("林晓", self.hotwords())                          # written to in two months: a hotword
        self.assertEqual(self.hotwords()["林晓"]["entity"], lin["id"])

    def test_writing_and_what_the_mail_says_are_one_person(self):
        self.sent("同事:王磊", "同事：王磊（wanglei@corp.example）")
        self.wrote("wanglei@corp.example", "Lei Wang", "2026-10", 4)
        self.wrote("wanglei@corp.example", "Lei Wang", "2026-11", 1, day="03")
        L.ruminate(self.whole, NOW)
        (wang,) = self.whole.entities()
        self.assertEqual({a.get("name") or a.get("address") for a in wang["aliases"]},
                         {"王磊", "Lei Wang", "wanglei@corp.example"})
        self.assertEqual(wang["contact"]["count"], 5)

    def test_desks_and_robots_are_not_people(self):
        """0.36.4: claims@, unsubscribe@, no-reply@ and the like were on the 人 page; one the user decided on stays."""
        for addr, name in (("claims@insurer.example", "Claims"), ("unsubscribe@shop.example", ""),
                           ("no-reply@bank.example", "Bank"), ("billing+cn@cloud.example", ""),
                           ("lin@corp.example", "林晓")):
            self.wrote(addr, name, "2026-09", 2)
            self.wrote(addr, name, "2026-10", 2)
        L.ruminate(self.whole, NOW)
        self.assertEqual([e["name"] for e in self.whole.entities()], ["林晓"])
        with mock.patch("luoke_mem.memory._listish", return_value=False):   # as before 0.36.4: a person each
            L.ruminate(self.whole, NOW)
        self.assertEqual(len(self.whole.entities()), 5)
        kept = next(e for e in self.whole.entities() if e["name"] == "Claims")
        self.whole.rename_person(kept["id"], "保险理赔")                       # the user decided on this one
        L.ruminate(self.whole, NOW)
        self.assertEqual(sorted(e["name"] for e in self.whole.entities()), sorted(["林晓", "保险理赔"]))

    def test_a_person_long_not_written_to_is_lapsed(self):
        self.wrote("old@corp.example", "老同学", "2025-12", 2)
        self.wrote("old@corp.example", "老同学", "2026-01", 2)
        L.ruminate(self.whole, NOW)
        (old,) = self.whole.entities()
        self.assertTrue(old["contact"]["lapsed"])
        self.assertNotIn("老同学", self.hotwords())                    # nothing within STALE_DAYS

    def test_what_the_user_says_about_a_person_stays(self):
        for addr, name in (("a@corp.example", "Alex"), ("alex.l@home.example", "小亚")):
            self.wrote(addr, name, "2026-09", 2)
            self.wrote(addr, name, "2026-10", 2)
        L.ruminate(self.whole, NOW)
        a, b = sorted(self.whole.entities(), key=lambda e: e["name"])
        self.whole.merge_people(a["id"], b["id"])
        L.ruminate(self.whole, NOW)
        (one,) = self.whole.entities()
        self.assertEqual(one["id"], a["id"])
        self.assertEqual({x.get("address") for x in one["aliases"] if x.get("address")},
                         {"a@corp.example", "alex.l@home.example"})
        self.whole.rename_person(one["id"], "李亚")
        L.ruminate(self.whole, NOW)
        self.assertEqual(self.whole.entities()[0]["name"], "李亚")
        self.assertEqual(self.hotwords()["李亚"]["confidence"], "sure")   # the user's own word
        new = self.whole.split_person(one["id"], {"address": "alex.l@home.example"})
        L.ruminate(self.whole, NOW)
        by = {e["id"]: e for e in self.whole.entities()}
        self.assertEqual(set(by), {one["id"], new})
        self.assertNotIn("alex.l@home.example", [x.get("address") for x in by[one["id"]]["aliases"]])
        self.assertEqual((by[one["id"]]["name"], by[new]["name"]), ("李亚", "小亚"))     # parted: named by its own name
        self.whole.reject_person(new)
        L.ruminate(self.whole, NOW)
        self.assertEqual([e["id"] for e in self.whole.entities()], [one["id"]])   # not back as someone new
        self.assertNotIn("小亚", self.hotwords())

    def test_forgetting_a_person(self):
        self.sent("同事:王磊", "同事：王磊（wanglei@corp.example）")
        self.wrote("wanglei@corp.example", "Lei Wang", "2026-09", 2)
        self.wrote("wanglei@corp.example", "Lei Wang", "2026-10", 2)
        L.ruminate(self.whole, NOW)
        (wang,) = self.whole.entities()
        got = self.whole.forget_person(wang["id"])
        self.assertEqual(got["records"], 2)
        self.assertEqual(self.whole.entities(), [])
        self.assertEqual(self.hotwords(), {})
        self.assertEqual(self.whole.notes(kinds=["fact"], status=["proposed", "observed", "active", "past"]), [])
        self.assertEqual(self.mail.records(topic="mail-contact"), [])
        L.ruminate(self.whole, NOW)
        self.assertEqual(self.whole.entities(), [])

    def test_forgetting_the_mail_assistant_forgets_whom_one_writes_to(self):
        self.wrote("lin@corp.example", "林晓", "2026-09", 3)
        self.wrote("lin@corp.example", "林晓", "2026-10", 3)
        L.ruminate(self.whole, NOW)
        self.assertEqual(len(self.whole.entities()), 1)
        self.whole.forget_tool("luoke-mail")
        self.assertEqual(self.whole.entities(), [])

    def test_what_one_writes_to_someone_about(self):
        self.whole.state("interest", "本地大模型")
        self.whole.state("term", "主控")
        self.whole.state("term", "API")
        self.wrote("lin@corp.example", "林晓", "2026-09", 3, subjects=["主控的内存预算", "本地大模型评测结果", "周会"])
        self.wrote("lin@corp.example", "林晓", "2026-10", 2, subjects=["再看一下主控的启动", "rapid prototyping"])
        L.ruminate(self.whole, NOW)
        c = self.whole.entities()[0]["contact"]
        self.assertEqual([(t["text"], t["mails"]) for t in c["together"]], [("主控", 2), ("本地大模型", 1)])   # not "API"
        self.assertEqual(c["subjects"], ["再看一下主控的启动", "rapid prototyping", "主控的内存预算"])

    def test_a_relation_with_no_mail_for_long_is_past(self):
        old = ("2025-08-01", "2025-08-09")
        a = self.sent("同事:王磊", "同事：王磊（wanglei@corp.example）", days=old)
        b = self.sent("同事:林晓", "同事：林晓（lin@corp.example）", days=old)
        c = self.sent("家人:小明", "家人：小明", days=old)
        self.wrote("lin@corp.example", "林晓", "2026-10", 2)         # still writing to 林晓
        self.whole.age(now="2025-09-01 10:00:00")
        self.assertEqual(self.whole.note(a)["status"], "active")
        L.ruminate(self.whole, NOW)
        self.assertEqual(self.whole.note(a)["status"], "past")          # a year and more: 以前的同事
        self.assertEqual(self.whole.note(b)["status"], "active")
        self.assertEqual(self.whole.note(c)["status"], "active")        # family stays
        wang = next(e for e in self.whole.entities() if e["name"] == "王磊")
        self.assertEqual([r["status"] for r in wang["relations"]], ["past"])
        self.whole.confirm(a, now="2026-11-10 10:00:00")               # 现在还是, twice: relations wait twice as long
        self.assertIn(a, self.whole.age(now="2027-12-01 10:00:00"))
        self.whole.confirm(a, now="2027-12-02 10:00:00")
        self.assertEqual(self.whole._past_days("relation"), 2 * 365)

    def test_hotwords_share_out_the_room(self):
        for i in range(12):                           # many people written to
            for m in ("2026-09", "2026-10"):
                self.wrote(f"p{i}@corp.example", f"联系人{chr(0x4e00 + i)}{chr(0x4e00 + i)}", m, 1 + (i % 3))
        own = [f"说法{chr(0x4e50 + i)}{chr(0x4e50 + i)}" for i in range(10)]
        for t in own:
            self.whole.state("term", t)
        L.ruminate(self.whole, NOW)
        words = self.whole.hotwords(10)
        people = [w for w in words if w.startswith("联系人")]
        self.assertEqual(len(words), 10)
        self.assertEqual(len(people), 4)                               # 40% at most
        self.assertTrue(all(w in own for w in words if w not in people))
        self.assertEqual(len(self.whole.hotwords(40)), 22)             # room left over goes to the others

    def test_the_people_bench_runs(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bench"))
        import people_set
        import run_people
        case = people_set.CASES[0]
        with tempfile.TemporaryDirectory(prefix="luoke-mem-people-bench-") as d:
            run_people.build(case, os.path.join(d, "mem.db"))
            r = run_people.score(case, os.path.join(d, "mem.db"))
        self.assertEqual((r["found"], r["not_leaked"], r["names_junk"]), (r["expected"], 0, []))
        self.assertEqual(r["shared_typed_kept"], r["typed_terms_total"])

    def test_an_older_file_gains_the_tables(self):
        self.whole.close()
        self.mail.close()
        self.ime.close()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TABLE entities")
            db.execute("PRAGMA user_version = 7")
        self.whole = WholeMemory(self.path)
        self.mail, self.ime = Memory(self.path, tool="luoke-mail"), Memory(self.path, tool="luoke-ime")
        self.assertEqual(self.whole.entities(), [])
        self.sent("同事:王磊", "同事：王磊")
        L.ruminate(self.whole, NOW)
        self.assertEqual(len(self.whole.entities()), 1)


if __name__ == "__main__":
    unittest.main()
