"""The memory's pages in 螺壳's main window (0.35): a core that reads pages with arguments (pageArgs) gets everything the
memory's own web page does, and no button that opens that page; an older core gets the pages as before."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import _isolate  # noqa: E402,F401  -- first: a temporary home; the real memory and hub are refused

import a2ui  # noqa: E402  -- luoke-agent's own check of a card (copied, Apache-2.0 OR MIT)
from luoke_mem import Memory, WholeMemory, agent, learn  # noqa: E402
from luoke_mem.mcp import page_args  # noqa: E402

NOW = "2026-11-06 10:00:00"
OLD = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
       "io.modelcontextprotocol/clientInfo": {"name": "luoke-agent", "version": "test"},
       "io.modelcontextprotocol/clientCapabilities": {}}


def forms(*names: str) -> dict:
    return dict(OLD, **{"io.modelcontextprotocol/clientCapabilities": {"experimental": {"ai.luoke/a2ui": {"features": list(names)}}}})


NEW = forms("openPage", "pageArgs")
BIG = forms("openPage", "pageArgs", "bigPages")
ASKS = forms("openPage", "pageArgs", "confirm")          # a window that asks before 忘掉 (§4 confirm)
ROWS = forms("openPage", "pageArgs", "confirm", "rowOpen", "fieldSubmit")   # rows that open, fields that submit (§4)


def click(meta: dict = NEW) -> dict:
    return dict(meta, **{"ai.luoke/user-action": {"surfaceId": "item", "componentId": "b1", "at": "2026-11-06T10:05:00+08:00"}})


def components(messages: list) -> dict:
    out = {}
    for m in messages:
        for c in (m.get("updateComponents") or {}).get("components", []):
            out[c["id"]] = c
    return out


def buttons(messages: list) -> list:
    """(label, event name, context) of every button."""
    comps = components(messages)
    return [(label(comps, c), c["action"]["event"]["name"], c["action"]["event"].get("context") or {})
            for c in comps.values() if c["component"] == "Button"]


def label(comps: dict, b: dict) -> str:
    """A button's words: its Text, or the Text beside its Icon (an icon button, §4)."""
    child = comps[b["child"]]
    if child["component"] == "Row":
        child, = [comps[k] for k in child["children"] if comps[k]["component"] == "Text"]
    return child.get("text")


def icons(messages: list) -> dict:
    """The icon on each icon button, by its words."""
    comps = components(messages)
    return {label(comps, c): next(comps[k]["name"] for k in comps[c["child"]]["children"] if comps[k]["component"] == "Icon")
            for c in comps.values() if c["component"] == "Button" and comps[c["child"]]["component"] == "Row"}


def words(messages) -> str:
    return json.dumps(messages, ensure_ascii=False)


def options(messages: list, cid: str) -> list:
    """The values a page's choice offers."""
    return [o["value"] for o in components(messages)[cid]["options"]]


class WindowPagesTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="luoke-mem-pages-")
        self.path = os.path.join(self.dir, "mem.db")
        self.n = 0

    def ask(self, method: str, params: dict) -> dict:
        server, tool = agent.server(self.path, now=NOW)
        self.n += 1
        try:
            reply = server.handle({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params})
        finally:
            tool.close()
        return reply

    def read(self, uri: str, meta: dict = NEW):
        reply = self.ask("resources/read", {"uri": uri, "_meta": meta})
        self.assertNotIn("error", reply, reply)
        return json.loads(reply["result"]["contents"][0]["text"])

    def call(self, name: str, args: dict, meta: dict | None = None) -> dict:
        return self.ask("tools/call", {"name": name, "arguments": args, "_meta": meta or click()})["result"]

    def valid(self, messages: list, limit: int = 200) -> None:
        """luoke-agent's check: a page (§1a) as a page, a card as a card; a page within the limit the core draws
        (bigPages: 400, else 200)."""
        page = messages[0]["createSurface"]["surfaceId"] in dict(agent.PAGES)
        self.assertEqual(a2ui.validate(messages, page=page), [])
        self.assertLessEqual(len(components(messages)), limit)

    def seed(self) -> dict:
        mail, ime = Memory(self.path, tool="luoke-mail"), Memory(self.path, tool="luoke-ime")
        at, later = "2026-11-03 09:00:00", "2026-11-05 09:00:00"
        r1 = mail.record("user", "statement", "下周三把论文初稿发给王老师", topic="sent-mail", happened_at="2026-10-27 09:00:00",
                         now="2026-10-27 09:00:00", data={"subject": "论文初稿", "app": "com.apple.mail"})
        r2 = mail.record("user", "statement", "答辩的时间我再和王老师确认", topic="sent-mail", happened_at="2026-11-04 09:00:00",
                         now="2026-11-04 09:00:00")      # a week apart: what was drawn from them takes effect
        r3 = ime.record("user", "statement", "下午去系里交材料", topic="ime-commit", happened_at=at, now=at)
        r4 = ime.record("user", "statement", "本地大模型的量化", topic="ime-commit", happened_at=at, now=at)
        guess = mail.propose("interest", "本地大模型", cites=[r4], why="打字里谈到", now=at)
        school_guess = mail.propose("fact", "学校：某大学", cites=[r3], topic="学校", now=at)
        school = mail.conclude("fact", "学校：某大学计算机系", [r1, r2], topic="学校", why="发出的邮件里说到", now=later)
        bank = mail.propose("fact", "某银行的信用卡", cites=[r1], topic="机构:某银行", now=at)
        shop = mail.propose("fact", "某书店的会员", cites=[r2], topic="机构:某书店", now=at)
        city = mail.conclude("fact", "住在杭州", [r1, r2], topic="城市", now="2026-03-01 09:00:00")
        mail.close()
        ime.close()
        with WholeMemory(self.path, regrade=False) as w:
            w.was(city, now="2026-11-01 09:00:00")
            q = w.ask("question", "「本地大模型」，对吗？", "打字里谈到", about_note=guess, about_kind="interest",
                      answer={"type": "choice", "options": ["对", "不对"]}, now=later)
        return {"guess": guess, "school": school, "school_guess": school_guess, "bank": bank, "shop": shop, "city": city, "q": q}

    def people(self) -> dict:
        mail = Memory(self.path, tool="luoke-mail")
        for i, d in enumerate(("2026-10-28 18:00:00", "2026-11-03 18:00:00")):
            for topic, text in (("同事:王磊", "同事：王磊（wanglei@corp.example）"), ("合作方:Wang Lei", "合作方：Wang Lei（wanglei@corp.example）")):
                c = mail.record("user", "statement", text, topic="sent-mail", ref=f"p{i}#{topic}", happened_at=d, now=d,
                                data={"subject": topic, "sender": "self", "by": "user"})
                mail.conclude("fact", text, [c], topic=topic, now=d)
        for month, count, day in (("2026-09", 2, "2026-09-18 10:00:00"), ("2026-10", 3, "2026-10-21 10:00:00")):
            mail.record("user", "activity", f"写信给 林晓 <linxiao@corp.example>：{month} 共 {count} 封", topic="mail-contact",
                        ref=f"linxiao@{month}", happened_at=day, now=day,
                        data={"name": "林晓", "month": month, "count": count, "to": count, "cc": 0, "sender": "linxiao@corp.example",
                              "by": "user"})
        mail.close()
        with WholeMemory(self.path, regrade=False) as w:
            learn._people(w, "2026-11-05 21:00:00")
            return {e["name"]: e["id"] for e in w.entities(kind="person")}

    # ---- raw data (ADR 0028, 0.40) -----------------------------------------------------------------------------
    def test_raw_data_for_the_core_to_build_pages_from(self):
        """data/*: JSON, no A2UI, no sentences of the pages'; the same notes the pages would list."""
        self.assertEqual(self.read("data/notes"), {"v": 1, "ready": False, "problem": "empty"})
        ids = self.seed()
        who = self.people()
        for name in agent.DATA_NAMES:
            got = self.read(f"data/{name}")
            self.assertEqual((got["v"], got["ready"]), (1, True), name)
            self.assertNotIn("createSurface", words(got), name)
        recent = self.read("data/recent")["items"]
        self.assertTrue(recent and all(n["kind"] != "term" for n in recent))
        self.assertIn("luoke-mail", recent[0]["sources"])
        asks = self.read("data/asks")["items"]
        self.assertEqual([a["type"] for a in asks], [])                   # 对吗 about a guess: not on the overview
        notes = self.read("data/notes")
        listed = {n["id"] for n in notes["items"]}
        self.assertIn(ids["school"], listed)
        self.assertNotIn(ids["bank"], listed)                             # one letter: waits for more
        self.assertEqual(notes["counts"]["pending"], len(self.read("data/notes?filter=pending")["items"]))
        self.assertEqual(self.read("data/notes?filter=past")["items"][0]["id"], ids["city"])
        found = self.read("data/notes?q=%E8%AE%A1%E7%AE%97%E6%9C%BA")       # 计算机
        self.assertEqual([n["id"] for n in found["items"]], [ids["school"]])
        paged = self.read("data/notes?n=1&p=2")
        self.assertEqual((paged["page"], len(paged["items"]), paged["pages"]), (2, 1, notes["total"]))
        note = self.read(f"data/note?id={ids['school']}")
        self.assertTrue(note["found"])
        self.assertEqual(note["note"]["cites"], len(note["cites"]))
        self.assertEqual({c["topic"] for c in note["cites"]}, {"sent-mail"})
        self.assertFalse(self.read("data/note?id=999")["found"])
        people = self.read("data/people")
        self.assertEqual({p["name"] for p in people["items"]}, set(who))
        wang = self.read(f"data/person?id={who['王磊']}")
        self.assertEqual({r["relation"] for r in wang["relations"]}, {"同事", "合作方"})
        self.assertIn({"address": "wanglei@corp.example"}, wang["aliases"])
        self.assertEqual([p["name"] for p in self.read("data/people?q=linxiao")["items"]], ["林晓"])
        sources = {s["tool"]: s for s in self.read("data/sources")["items"]}
        self.assertEqual(set(sources), {"luoke-mail", "luoke-ime"})
        self.assertTrue(sources["luoke-mail"]["on"])
        self.assertEqual(sources["luoke-ime"]["topics"][0]["topic"], "ime-commit")
        self.call("mem_learn", {"tool": "luoke-ime", "on": False})
        self.assertFalse({s["tool"]: s for s in self.read("data/sources")["items"]}["luoke-ime"]["on"])
        data = self.read("data/data")
        self.assertEqual((data["next"], data["kept"] >= 1, data["terms"]), ("idle", True, 1))   # 王磊, a name for voice
        self.assertEqual(self.read("data/helped"), {"v": 1, "ready": True, "recorded": False, "items": []})

    def test_raw_data_says_what_is_asked_about_two_people(self):
        self.people()
        with WholeMemory(self.path, regrade=False) as w:
            mail = Memory(self.path, tool="luoke-mail")
            c = mail.record("user", "statement", "客户：Wang Lei Chen", topic="sent-mail", ref="x", now=NOW,
                            data={"subject": "x", "sender": "self", "by": "user"})
            mail.conclude("fact", "客户：Wang Lei Chen", [c], topic="客户:Wang Lei Chen", now=NOW)
            mail.close()
            learn._people(w, NOW)
            for p in learn._same_people(w):
                w.ask("question", p["text"], p["why"], evidence=p["evidence"], key=p["key"], rank=p["rank"],
                      answer={"type": "yes_no"}, now=NOW)
        a, = self.read("data/asks")["items"]
        self.assertEqual((a["type"], a["basis"], a["answer"]), ("same_person", "name_inside", {"type": "yes_no"}))
        self.assertEqual({p["name"] for p in a["people"]}, {"王磊", "Wang Lei Chen"})
        self.assertIn("客户", {r for p in a["people"] for r in p["relations"]})
        one = self.read(f"data/ask?id={a['id']}")                      # the card, read by its number (0.42)
        self.assertEqual({k: one[k] for k in ("found", "type", "status", "affects", "write")},
                         {"found": True, "type": "same_person", "status": "open",
                          "affects": [{"tool": "luoke-mem", "use": "merge_people"}], "write": []})
        self.assertEqual(one["replies"], [{"choice": "answer", "text": "是"}, {"choice": "answer", "text": "不是"},
                                          {"choice": "later"}, {"choice": "archive"}])
        self.assertIn("客户：Wang Lei Chen", [c["text"] for c in one["cites"]])     # what each of the two rests on
        self.assertEqual(one["cites_total"], len(one["cites"]))
        self.assertTrue({"tool", "happened_at", "text"} <= set(one["cites"][0]))
        with WholeMemory(self.path, regrade=False) as w:       # 以后再说 (0.41): choice "later", asked again in a week
            w.reply(a["id"], "later", now=NOW)
            self.assertEqual(self.read("data/asks")["items"], [])
            p, = learn._same_people(w)
            again = dict(answer={"type": "yes_no"}, key=p["key"])
            self.assertIsNone(w.ask("question", p["text"], p["why"], now="2026-11-12 10:00:00", **again))
            self.assertIsNotNone(w.ask("question", p["text"], p["why"], now="2026-11-14 10:00:00", **again))

    def test_one_ask_by_its_number_with_what_it_rests_on(self):
        """data/ask?id= (0.42): any ask, the cards in 今天 too, with the facts behind its reason, what answering
        changes, its evidence and how it can be answered -- as the card's buttons send it."""
        self.assertEqual(self.read("data/ask?id=1"), {"v": 1, "ready": False, "problem": "empty"})
        ids = self.seed()
        mail = Memory(self.path, tool="luoke-mail")
        for i, day in enumerate(("2026-10-20 09:00:00", "2026-10-27 09:00:00", "2026-11-03 09:00:00")):
            mail.record("user", "activity", "整批清掉：某商城", topic="mail-cleared", ref="shop@x.example",
                        happened_at=day, now=day, data={"sender": "某商城", "count": 5 + i, "by": "user"})
        mail.close()
        with WholeMemory(self.path, regrade=False) as w:
            q = w.ask("question", "「本地大模型」，对吗？", "为什么", about_note=ids["guess"], about_kind="interest",
                      key=f"note:{ids['guess']}", answer={"type": "choice", "options": ["对", "不对"]}, now=NOW)
            own = w.ask("question", "论文方向？", "为什么", answer={"type": "text"}, now=NOW)
            for s in learn._suggestions(w, NOW):
                if s["key"].startswith("unsubscribe:"):
                    u = w.ask("suggestion", s["text"], s["why"], evidence=s["evidence"], key=s["key"], action=s["action"],
                              answer={"type": "choice", "options": ["有用", "没用", "别再提"]}, now=NOW)
        got = self.read(f"data/ask?id={q}")
        self.assertEqual((got["type"], got["basis"], got["note"]["id"], got["text"], got["why"]),
                         ("note", "guess", ids["guess"], "「本地大模型」，对吗？", "打字里谈到"))   # asked already: the same
        self.assertEqual(got["affects"], [{"tool": "luoke-mail", "use": "digest_prefer"}])
        self.assertEqual(got["write"], ["revise"])
        self.assertEqual([r["choice"] for r in got["replies"]], ["yes", "no", "past", "later", "archive"])
        self.assertEqual(got["cites"][0]["text"], "本地大模型的量化")
        card = json.dumps(self.read("luoke://luoke-mem/outbox"), ensure_ascii=False)
        for r in got["replies"]:                                 # what the card's buttons send, the same
            self.assertIn(f'"choice": "{r["choice"]}"', card)
        got = self.read(f"data/ask?id={own}")
        self.assertEqual((got["type"], got["replies"], got["write"], got["affects"], got["cites"]),
                         ("own", [{"choice": "later"}, {"choice": "archive"}], ["answer"], [], []))
        got = self.read(f"data/ask?id={u}")
        self.assertEqual((got["type"], got["facts"]["times"], got["facts"]["count"], got["facts"]["sender"]),
                         ("unsubscribe", 3, 18, "某商城"))
        self.assertEqual(got["affects"], [{"tool": "luoke-mail", "use": "unsubscribe"}])
        self.assertEqual(len(got["cites"]), 3)
        with WholeMemory(self.path, regrade=False) as w:
            w.reply(q, "later", now=NOW)
        self.assertEqual(self.read(f"data/ask?id={q}")["status"], "later")       # not open: still read by its number
        for bad in ("999", "x", ""):
            self.assertEqual(self.read(f"data/ask?id={bad}")["found"], False)

    def test_a_habit_with_what_luoke_mail_will_do(self):
        """data/ask (0.44.1): a habit suggestion's facts are what luoke-mail carries out on 好 -- the sender's address,
        the kind of mail and the action, and which label when it labels."""
        mail = Memory(self.path, tool="luoke-mail")
        rs = [mail.record("user", "activity", "加了标签：某商城", topic="mail-acted", ref="shop@x.example",
                          happened_at=f"2026-11-0{i} 09:00:00", now=f"2026-11-0{i} 09:00:00") for i in (1, 2, 3)]
        nid = mail.propose("preference", "某商城的促销邮件都加上标签", rs, why="多次这样处理", now=NOW,
                           data={"account": "", "sender": "shop@x.example", "name": "某商城", "category": "promotion",
                                 "action": "label", "label": "购物"})
        mail.close()
        with WholeMemory(self.path, regrade=False) as w:
            aid = w.ask("suggestion", "「某商城」的「促销」邮件自动加上标签", "多次这样处理", about_note=nid,
                        about_kind="preference", key=f"habit:{nid}", now=NOW,
                        action={"tool": "luoke-mail", "capability": "habit", "params": {"note_id": nid}})
        got = self.read(f"data/ask?id={aid}")
        self.assertEqual((got["type"], got["facts"]), ("habit", {"sender": "shop@x.example", "name": "某商城",
                                                                 "category": "promotion", "action": "label", "label": "购物"}))
        self.assertEqual(got["affects"], [{"tool": "luoke-mail", "use": "habit"}])

    def test_a_confirmed_fact_the_letters_now_word_otherwise(self):
        """data/asks and data/ask (0.42): asked because the letters now say otherwise: `reworded`, with what they say."""
        mail = Memory(self.path, tool="luoke-mail")
        r1 = mail.record("third_party", "statement", "某银行信用卡账单", topic="mail-from", happened_at="2026-10-01 09:00:00",
                         now="2026-10-01 09:00:00", data={"count": 8, "last": "2026-10"})
        nid = mail.propose("fact", "某银行的信用卡", cites=[r1], topic="机构:某银行", now="2026-10-01 09:00:00")
        mail.close()
        with WholeMemory(self.path, regrade=False) as w:
            w.confirm(nid, now="2026-10-02 09:00:00")
        mail = Memory(self.path, tool="luoke-mail")
        r2 = mail.record("third_party", "statement", "某银行储蓄卡", topic="mail-from", happened_at="2026-11-01 09:00:00",
                         now="2026-11-01 09:00:00", data={"count": 2, "last": "2026-11"})
        mail.propose("fact", "某银行的储蓄卡", cites=[r2], topic="机构:某银行", now="2026-11-01 09:00:00")
        mail.close()
        with WholeMemory(self.path, regrade=False) as w:
            learn.ruminate(w, time.mktime(time.strptime(NOW, "%Y-%m-%d %H:%M:%S")))
        a, = self.read("data/asks")["items"]
        self.assertEqual((a["type"], a["basis"], a["newer"]), ("note", "reworded", "某银行的储蓄卡"))
        one = self.read(f"data/ask?id={a['id']}")
        self.assertEqual((one["facts"], one["affects"]), ({"newer": "某银行的储蓄卡"}, [{"tool": "*", "use": "fact"}]))
        self.assertEqual({c["text"] for c in one["cites"]} >= {"某银行信用卡账单", "某银行储蓄卡"}, True)

    def test_a_reason_as_a_code_and_its_numbers(self):
        """0.44: the sentences the memory and luoke-mail write as a note's reason, as a code and numbers (the window
        writes its own words); the user's own words and anything else have none."""
        from luoke_mem import topics
        w = agent.why_data
        self.assertEqual(w("已在 3 天的打字里见到 5 次；满 4 天、6 次就直接记下"),
                         {"code": "typing_term_pending", "days": 3, "times": 5, "need_days": 4, "need_times": 6,
                          "waiting": False})
        self.assertEqual(w("在 4 天的打字里出现 9 次"), {"code": "typing_term", "days": 4, "times": 9, "waiting": False})
        self.assertEqual(w("已在 2 天的打字里谈到；满 3 天就直接记下，先等你确认"),
                         {"code": "typing_interest_pending", "days": 2, "need_days": 3, "waiting": True})
        self.assertEqual(w("在 5 天的打字里谈到")["code"], "typing_interest")
        self.assertEqual(w("你发出的邮件里写到的人（同事）"), {"code": "sent_mail_person", "relation": "同事", "waiting": False})
        self.assertEqual(w("你常写信给这个人（7 个月）"), {"code": "frequent_contact", "months": 7, "waiting": False})
        for old, new in (("邮件助手的建议你 2 次改成了归档", "邮件助手的建议 2 次被改为归档"),
                         ("你 3 次自己把它的邮件标为已读", "已手动标为已读 3 次")):
            self.assertEqual(w(old), w(new), old)                          # the forms before 11-16, the same
        self.assertEqual(w("邮件助手的建议 2 次被改为归档"), {"code": "habit_overridden", "times": 2, "action": "归档",
                                                         "waiting": False})
        self.assertEqual(w("12 封你发出的邮件里提到")["count"], 12)
        self.assertEqual(w("发出的邮件里说到"), {"code": "sent_mail", "waiting": False})       # no count given
        self.assertEqual(w("根据你收到的邮件")["code"], "received_mail")
        self.assertEqual(w("多次打开过这类主题的邮件")["code"], "mail_opened")
        self.assertEqual(w(topics.WHY)["code"], "topics_mail")
        self.assertEqual(w(topics.TASTE_WHY)["code"], "taste_mail")
        self.assertEqual(w(topics.DISLIKE_WHY)["code"], "digest_dislike")
        for none in (None, "", "我自己写的", "用户说的"):
            self.assertIsNone(w(none), none)
        self.seed()
        items = self.read("data/notes")["items"]
        self.assertTrue(items and all("why_data" in i for i in items))

    def test_the_manifest_lists_the_raw_data(self):
        """0.41: capabilities.data, beside actions: what the core may build the memory's pages from."""
        caps = agent.capabilities()
        self.assertEqual(caps["data"], list(agent.DATA_NAMES))
        listed = {r["uri"] for r in self.ask("resources/list", {"_meta": NEW})["result"]["resources"]}
        self.assertTrue({f"data/{n}" for n in caps["data"]} <= {u.split("?")[0].rsplit("luoke-mem/", 1)[-1]
                                                                for u in listed}, listed)

    # ---- the arguments -----------------------------------------------------------------------------------------
    def test_page_arguments_are_read_as_the_window_writes_them(self):
        self.assertEqual(page_args("id=12&q=%E8%AE%A1%E7%AE%97%20a+b"), {"id": "12", "q": "计算 a+b"})   # "+" stays "+"
        self.assertEqual(page_args("Id=1&1a=2&a-b=3&ok=4"), {"ok": "4"})                                # keys as §4 says
        self.assertEqual(page_args("a=1&b=2&c=3&d=4&e=5"), {"a": "1", "b": "2", "c": "3", "d": "4"})     # four at most
        self.assertEqual(page_args("q=" + "x" * 201 + "&id=1&id=2"), {"id": "1"})                       # too long; first wins
        self.assertEqual(page_args("q=" + "x" * 201 + "&id=1").too_long, {"q"})                       # ... and the page knows
        self.assertEqual(page_args("q=" + "x" * 201 + "&q=ok"), {})                                      # the first decides
        self.assertEqual(page_args("q=" + "x" * 200).too_long, frozenset())                              # 200 is fine
        long = page_args("q=" + "x" * 201 + "&a=1&b=2&c=3&d=4&e=5")                                     # not one of the four
        self.assertEqual((long, long.too_long), ({"a": "1", "b": "2", "c": "3", "d": "4"}, {"q"}))
        self.assertEqual(page_args("Q=" + "x" * 201).too_long, frozenset())                             # not a key: nothing
        self.assertEqual(page_args("q=%E8%AE"), {"q": "�"})                                          # broken: nothing found
        self.assertEqual(page_args(""), {})
        reply = self.ask("resources/read", {"uri": "summary?x=1", "_meta": NEW})   # a resource that takes none: not there
        self.assertEqual(reply["error"]["code"], -32002)

    def test_an_older_core_gets_the_pages_as_before(self):
        ids = self.seed()
        for pid, _ in agent.PAGES:
            plain = self.read(f"page/{pid}", OLD)
            self.assertEqual(self.read(f"page/{pid}?id={ids['school']}&kind=fact&q=x&p=2", OLD), plain, pid)   # not acted on
            self.valid(plain)
            self.assertFalse([b for b in buttons(plain) if b[1] == "agent.open_page"], pid)
        self.assertIn("mem_open", words(self.read("page/kept", OLD)))
        card = next(i["card"] for i in self.read("outbox", OLD)["items"] if i["id"] == f"ask/{ids['q']}")
        self.assertIn(("在螺壳记忆里看", "mem_open", {"note": ids["guess"]}), buttons(card))

    def test_the_item_page_is_reached_only_by_buttons(self):
        """「一条理解」写 hidden（工具协议 §1a）：窗口不画成标签，只由按钮去；去它的按钮都带上编号。标签只有概览、全部记忆、
        人物（§18.3）；设置从齿轮去，0.37 以前的几页照旧答。"""
        pages = agent.capabilities()["service"]["pages"]
        self.assertEqual([p["title"] for p in pages if not p.get("hidden")], ["概览", "全部记忆", "人物"])
        self.assertEqual([p["id"] for p in pages if p.get("hidden")], ["settings", "item", "asks", "guesses", "kept", "sources"])
        self.assertTrue(all(p.get("hidden", False) in (True, False) and set(p) <= {"id", "title", "hidden", "icon"} for p in pages))
        self.assertEqual({p["id"]: p["icon"] for p in pages if "icon" in p}, {"settings": "settings"})   # the gear (§1a icon)
        self.seed()
        self.people()
        to_item = [(pid, context) for pid, _ in agent.PAGES for _, event, context in buttons(self.read(f"page/{pid}"))
                   if event == "agent.open_page" and context["page"] == "item"]
        to_item += [("outbox", context) for i in self.read("outbox")["items"] for _, event, context in buttons(i["card"])
                    if event == "agent.open_page" and context["page"] == "item"]
        self.assertTrue(to_item)
        for where, context in to_item:
            self.assertTrue(str(context.get("args", {}).get("id", "")).isdigit(), (where, context))

    def test_with_page_arguments_nothing_opens_the_memorys_own_page(self):
        ids = self.seed()
        self.people()
        pages = {pid: self.read(f"page/{pid}") for pid, _ in agent.PAGES}
        pids = {p for p, _ in agent.PAGES}
        for pid, messages in pages.items():
            self.valid(messages)
            for label, event, context in buttons(messages):
                self.assertNotEqual(event, "mem_open", (pid, label))
                if event == "agent.open_page":
                    self.assertIn(context["page"], pids)
                    self.assertLessEqual(set(context), {"page", "args"})
                    for k, v in (context.get("args") or {}).items():
                        self.assertRegex(k, r"^[a-z][a-z0-9_]{0,15}$")
                        self.assertTrue(isinstance(v, str) and len(v) <= 200 or v in ({"path": "/fields/q"}, {"path": "/fields/who"}),
                                        (k, v))
        card = next(i["card"] for i in self.read("outbox")["items"] if i["id"] == f"ask/{ids['q']}")
        self.valid(card)
        self.assertIn(("在螺壳记忆里看", "agent.open_page", {"page": "item", "args": {"id": str(ids["guess"])}}), buttons(card))
        self.assertNotIn("mem_reply", [b[1] for b in buttons(pages["overview"])])   # 对吗 about an interest: on 全部记忆
        for pid in ("overview", "all", "people", "settings"):
            self.assertNotIn('"variant": "h4"', words(pages[pid]), pid)       # the tab says the name (§18.3)
        self.assertEqual(icons(pages["all"]), {"对": "check", "不对": "x", "看依据": "eye", "忘掉": "trash-2"})
        self.assertEqual(icons(pages["settings"]), {"看记了什么": "eye", "忘掉邮件助手写的…": "trash-2", "忘掉螺壳输入法写的…": "trash-2"})
        self.assertEqual(icons(pages["people"]), {"详细": "chevron-right"})
        for pid in ("overview", "all", "people", "settings"):                 # no totals (§18.1)
            self.assertNotRegex(" ".join(str(b[0]) for b in buttons(pages[pid])), r"\d+ 条", pid)

    # ---- 记下的: by kind, 最近记下的, 以前的事, searched, page by page -----------------------------------------------
    def test_kept_by_kind_searched_and_page_by_page(self):
        with WholeMemory(self.path, regrade=False) as w:
            for i in range(40):
                w.state("interest", f"话题{i:02d}" + ("计算" if i % 10 == 0 else ""), now=f"2026-10-{1 + i % 28:02d} 09:00:00")
            w.state("fact", "在读研究生", now="2026-10-01 09:00:00")
        page = self.read("page/all?kind=interest")
        self.valid(page)
        text = words(page)
        self.assertNotIn("40 条", text)                                     # no totals (§18.1)
        self.assertNotIn("在读研究生", text)
        self.assertIn("第 1 / 5 页", text)                                  # 8 a page: icon buttons (NOTES_PER)
        self.assertIn(("下一页", "agent.open_page", {"page": "all", "args": {"kind": "interest", "p": "2"}}), buttons(page))
        self.assertIn(("关注的话题", "agent.open_page", {"page": "all", "args": {"kind": "interest"}}), buttons(page))
        last = self.read("page/all?kind=interest&p=5")
        self.valid(last)
        self.assertIn("第 5 / 5 页", words(last))
        self.assertIn(("上一页", "agent.open_page", {"page": "all", "args": {"kind": "interest", "p": "4"}}), buttons(last))
        self.assertEqual(self.read("page/all?kind=interest&p=99"), last)                                # past the end: the last
        self.assertEqual(words(self.read("page/kept?kind=interest&p=5")).replace('"kept"', '"all"'), words(last))   # before 0.37
        big = self.read("page/all?kind=interest", BIG)
        self.valid(big, 400)
        self.assertIn("第 1 / 3 页", words(big))
        found = self.read("page/all?kind=interest&q=%E8%AE%A1%E7%AE%97")
        self.valid(found)
        self.assertEqual(words(found).count('"text": "话题'), 4)
        self.assertIn(("清除搜索", "agent.open_page", {"page": "all", "args": {"kind": "interest"}}), buttons(found))
        self.assertIn(("搜索", "agent.open_page", {"page": "all", "args": {"kind": "interest", "q": {"path": "/fields/q"}}}),
                      buttons(found))
        self.assertIn("没有找到", words(self.read("page/all?q=%E6%B2%A1%E6%9C%89")))
        self.assertIn("在读研究生", words(self.read("page/all?kind=nonsense&p=5")))                     # not a kind: all (newest first: 39th of 41)

    def test_guesses_wait_on_the_list_with_enough_evidence(self):
        """全部记忆 (§18.3, 0.37): guesses are on the one list, marked 待确认, with 对; one resting on a single
        record is not listed until it has gathered more, unless the memory asks about it."""
        ids = self.seed()
        page = self.read("page/all")
        self.valid(page)
        text = words(page)
        self.assertIn("学校：某大学计算机系", text)
        self.assertIn("本地大模型", text)                                    # one record, but asked about
        self.assertIn("待确认 · 关注的话题", text)
        self.assertNotIn("某银行的信用卡", text)                              # one record: not yet
        self.assertIn(("对", "mem_note", {"note": ids["guess"], "op": "confirm"}), buttons(page))
        self.assertIn(("忘掉", "mem_note", {"note": ids["guess"], "op": "forget", "sure": {"path": "/checks/sure"}}), buttons(page))
        self.assertIn("我知道删了找不回来", words(page))                      # no confirm in this window: the box
        asked = self.read("page/all", ASKS)
        self.valid(asked)
        self.assertIn(("忘掉", "mem_note", {"note": ids["guess"], "op": "forget", "sure": True}), buttons(asked))
        self.assertNotIn("checks", words(asked))                             # the window confirms, no box on the page
        confirm = next(c["confirm"] for c in components(asked).values() if c.get("confirm"))
        self.assertEqual(confirm, {"title": "忘掉这一条？", "text": "连它的依据一起删掉，找不回来。", "label": "忘掉"})
        row = next(c for c in components(asked).values() if c.get("justify") == "spaceBetween")
        self.assertEqual([components(asked)[k]["component"] for k in row["children"]], ["Column", "Row"])   # words, icons
        self.assertNotIn(("对", "mem_note", {"note": ids["school"], "op": "confirm"}), buttons(page))
        pending = self.read("page/all?view=pending")
        self.assertIn("本地大模型", words(pending))
        self.assertNotIn("学校：某大学计算机系", words(pending))
        mail = Memory(self.path, tool="luoke-mail")
        mail.propose("fact", "某银行的信用卡", cites=[mail.record("user", "statement", "信用卡账单", topic="sent-mail")],
                     topic="机构:某银行")
        mail.close()
        self.assertIn("某银行的信用卡", words(self.read("page/all?view=pending")))   # a second record: listed

    def test_past_and_recent(self):
        ids = self.seed()
        past = self.read("page/all?view=past")
        self.valid(past)
        self.assertIn("住在杭州", words(past))
        self.assertIn(("现在还是", "mem_note", {"note": ids["city"], "op": "confirm"}), buttons(past))
        res = self.call("mem_note", {"note": ids["city"], "op": "confirm"})
        self.assertEqual(res["content"][0]["text"], "记下了：现在还是。")
        self.assertNotIn("住在杭州", words(self.read("page/all?view=past")))
        self.assertIn("住在杭州", words(self.read("page/all?kind=fact")))
        overview = self.read("page/overview")                               # 最近了解到的, with 不对 (§18.3)
        self.valid(overview)
        self.assertIn("学校：某大学计算机系", words(overview))
        self.assertIn(("不对", "mem_note", {"note": ids["school"], "op": "reject"}), buttons(overview))
        self.assertIn(("看依据", "agent.open_page", {"page": "item", "args": {"id": str(ids["school"])}}), buttons(overview))

    # ---- 一条理解 -----------------------------------------------------------------------------------------------
    def test_one_understanding_with_all_its_evidence(self):
        ids = self.seed()
        page = self.read(f"page/item?id={ids['school']}")
        self.valid(page)
        text = words(page)
        for want in ("学校：某大学计算机系", "关于你 · 生效", "依据 2 条", "下周三把论文初稿发给王老师", "邮件助手 · 10月27日 09:00",
                     "subject：论文初稿", "并进来的说法", "学校：某大学"):
            self.assertIn(want, text)
        self.assertNotIn("com.apple.mail", text)                       # a bundle id means nothing to the user
        self.assertIn(("拆出来", "mem_note", {"note": ids["school_guess"], "op": "split"}), buttons(page))
        res = self.call("mem_note", {"note": ids["school_guess"], "op": "split"})
        self.assertEqual(res["content"][0]["text"], agent.NOTE_DONE["split"])
        self.assertNotIn("并进来的说法", words(self.read(f"page/item?id={ids['school']}")))
        self.assertIn("学校：某大学", words(self.read(f"page/item?id={ids['school_guess']}")))   # a guess on its own again
        self.assertEqual(self.call("mem_note", {"note": ids["school_guess"], "op": "split"})["structuredContent"]["code"], "stale")
        self.assertIn("已经不在了", words(self.read("page/item?id=999")))
        self.assertIn("已经不在了", words(self.read("page/item?id=12345678901234567890123")))
        self.assertIn("看依据", words(self.read("page/item")))

    def test_rewriting_one_keeps_the_old_words_and_refuses_secrets(self):
        ids = self.seed()
        for text, why in (("", "先在上面写好。"), ("本地大模型", "和原来的一样，改一下再点。"), ("本地大模型 验证码 834921", agent.NOT_KEPT)):
            res = self.call("mem_note", {"note": ids["guess"], "op": "revise", "text": text})
            self.assertEqual((res["isError"], res["content"][0]["text"]), (True, why))
        res = self.call("mem_note", {"note": ids["guess"], "op": "revise", "text": "本地部署的大模型"}, meta=NEW)
        self.assertEqual(res["structuredContent"]["code"], "needs_user_action")
        res = self.call("mem_note", {"note": ids["guess"], "op": "revise", "text": ["本地部署的大模型"]})
        self.assertEqual(res["content"][0]["text"], agent.NOTE_DONE["revise"])
        old = self.read(f"page/item?id={ids['guess']}")
        self.valid(old)
        self.assertIn("已经改成了「本地部署的大模型」", words(old))
        (label, _, context), = [b for b in buttons(old) if b[0] == "看改好的"]
        new = self.read(f"page/item?id={context['args']['id']}")
        self.assertIn("改写前是「本地大模型」", words(new))
        self.assertNotIn("拆出来", words(new))                          # its old words are not a fold to part
        self.assertIn("你写的", words(new))

    def test_no_written_in_the_rewrite_box_is_a_no(self):
        """「不对」 typed in the rewrite box is read as no (Memory.revise, as a free answer to 是这样吗): the note is
        rejected and the answer says so, as the 不对 button does; 「那是以前的事了」 is past. On the page and on the card."""
        ids = self.seed()
        res = self.call("mem_note", {"note": ids["bank"], "op": "revise", "text": ["不对"]})
        self.assertEqual((res["isError"], res["content"][0]["text"]), (False, agent.NOTE_DONE["reject"]))
        self.assertEqual(self.status(ids["bank"]), ["rejected"])
        res = self.call("mem_note", {"note": ids["school"], "op": "revise", "text": ["那是以前的事了"]})
        self.assertEqual(res["content"][0]["text"], agent.SAID["past"])
        self.assertEqual(self.status(ids["school"]), ["past"])
        res = self.call("mem_reply", {"ask": ids["q"], "choice": "revise", "text": ["不对"]})          # on the card
        self.assertEqual(res["content"][0]["text"], agent.SAID["no"])
        self.assertEqual(self.status(ids["guess"]), ["rejected"])
        res = self.call("mem_note", {"note": ids["shop"], "op": "revise", "text": ["某书店的老会员"]})   # new words: rewritten
        self.assertEqual(res["content"][0]["text"], agent.NOTE_DONE["revise"])
        self.assertEqual(self.status(ids["shop"]), ["superseded"])

    def test_a_search_too_long_says_so(self):
        """More than 200 characters is not a page argument (§4): the page says why it shows everything."""
        with WholeMemory(self.path, regrade=False) as w:
            for i in range(3):
                w.state("interest", f"话题{i}", now="2026-10-01 09:00:00")
        who = self.people()
        hint = f"填的字太长了，最多 {agent.MAX_ARG} 个字"
        long = quote("计算" * 101)
        for uri, verb in (("page/all?q=" + long, "搜"), ("page/all?kind=interest&q=" + long, "搜"),
                          (f"page/people?id={who['王磊']}&who=" + long, "找")):
            page = self.read(uri)
            self.valid(page)
            self.assertIn(hint + f"。这次没有按它{verb}，下面是全部。", words(page), uri)
            self.assertNotIn("没有找到", words(page), uri)
            self.assertNotIn("清除搜索", words(page), uri)
        self.assertIn("话题2", words(self.read("page/all?q=" + long)))
        for uri in ("page/all?q=" + quote("计算" * 100), "page/people?q=" + long, f"page/people?id={who['王磊']}"):
            self.assertNotIn(hint, words(self.read(uri)), uri)
        self.assertNotIn(hint, words(self.read("page/all?q=" + long, OLD)))                      # an older core: no search

    def family_button(self, nid: int) -> tuple:
        """「这一类都不要（N 条）」 on one understanding's page: its label and context."""
        (label, _, context), = [b for b in buttons(self.read(f"page/item?id={nid}"))
                                if b[1] == "mem_note" and b[2].get("op") == "reject_family"]
        return label, context

    def status(self, *nids: int) -> list:
        with WholeMemory(self.path, regrade=False) as w:
            return [(w.note(n) or {}).get("status") for n in nids]

    def test_no_to_a_whole_family(self):
        ids = self.seed()
        label, context = self.family_button(ids["bank"])
        family = sorted([ids["bank"], ids["shop"]])
        self.assertEqual((label, context), ("这一类都不要（2 条）", {"note": ids["bank"], "op": "reject_family", "family": family}))
        raw = self.read(f"data/note?id={ids['bank']}")["family"]                          # 0.43: the same, as raw data
        self.assertEqual(raw["notes"], family)
        self.assertTrue(raw["head"])
        self.assertEqual(raw["code"], agent.FACT_HEADS.get(raw["head"], "other"))      # 0.44: the family as a code
        res = self.call("mem_note", {"note": ids["bank"], "op": "reject_family"})          # not what a page draws
        self.assertEqual((res["structuredContent"]["code"], res["structuredContent"]["reason"]), ("invalid", "unknown"))
        res = self.call("mem_note", context)
        self.assertEqual(res["content"][0]["text"], "否定了 2 条，以后这一类少提。")
        self.assertEqual({k: res["structuredContent"][k] for k in ("result", "note", "n", "of")},
                         {"result": "reject_family", "note": ids["bank"], "n": 2, "of": 2})
        self.assertEqual(self.status(ids["bank"], ids["shop"]), ["rejected", "rejected"])
        guesses = words(self.read("page/guesses"))
        self.assertNotIn("某银行的信用卡", guesses)
        self.assertNotIn("某书店的会员", guesses)
        self.assertIn("你说过不对", words(self.read(f"page/item?id={ids['bank']}")))
        self.assertEqual(self.call("mem_note", dict(context, note=ids["shop"]))["structuredContent"]["code"], "stale")

    def test_no_to_a_family_that_changed_since_the_page_touches_none(self):
        """「这一类都不要（N 条）」 says no to the N the page counted: one more of this family since (or one fewer) and
        the click is stale, nothing is rejected; the page drawn again counts them all, and that click takes them all."""
        ids = self.seed()
        _, context = self.family_button(ids["bank"])
        mail = Memory(self.path, tool="luoke-mail")
        at = "2026-11-05 12:00:00"
        r = mail.record("user", "statement", "某电信的套餐我下个月换掉", topic="sent-mail", happened_at=at, now=at)
        extra = mail.propose("fact", "某电信的套餐", cites=[r], topic="机构:某电信", now=at)
        mail.close()
        res = self.call("mem_note", context)
        self.assertEqual((res["isError"], res["structuredContent"]["code"], res["content"][0]["text"]),
                         (True, "stale", agent.FAMILY_CHANGED))
        self.assertEqual(res["structuredContent"]["reason"], "family_changed")
        self.assertEqual(self.status(ids["bank"], ids["shop"], extra), ["proposed"] * 3)
        label, context = self.family_button(ids["bank"])
        self.assertEqual((label, context["family"]), ("这一类都不要（3 条）", sorted([ids["bank"], ids["shop"], extra])))
        self.call("mem_note", {"note": ids["shop"], "op": "reject"})                       # one settled on its own meanwhile
        res = self.call("mem_note", context)
        self.assertEqual(res["structuredContent"]["code"], "stale")
        self.assertEqual(self.status(ids["bank"], extra), ["proposed"] * 2)
        label, context = self.family_button(ids["bank"])
        self.assertEqual(label, "这一类都不要（2 条）")
        self.assertEqual(self.call("mem_note", context)["content"][0]["text"], "否定了 2 条，以后这一类少提。")
        self.assertEqual(self.status(ids["bank"], ids["shop"], extra), ["rejected"] * 3)

    def test_what_was_said_no_to_can_still_be_forgotten(self):
        """As on the memory's own page: one the user said no to is kept so it is not guessed again, and they can still
        delete it with its evidence (记下的 · 说过不对的, and its own page)."""
        ids = self.seed()
        self.call("mem_note", {"note": ids["guess"], "op": "reject"})
        kept = self.read("page/all")
        self.assertIn(("说过不对的", "agent.open_page", {"page": "all", "args": {"view": "rejected"}}), buttons(kept))
        listing = self.read("page/all?view=rejected")
        self.valid(listing)
        self.assertIn("本地大模型", words(listing))
        self.assertIn("留着是为了不再猜一遍", words(listing))
        forget = ("忘掉", "mem_note", {"note": ids["guess"], "op": "forget", "sure": {"path": "/checks/sure"}})
        self.assertIn(forget, buttons(listing))
        self.assertNotIn("对", [b[0] for b in buttons(listing)])
        page = self.read(f"page/item?id={ids['guess']}")
        self.valid(page)
        self.assertIn(forget, buttons(page))
        self.assertFalse([b for b in buttons(page) if b[1] == "mem_note" and b[2]["op"] in ("confirm", "reject", "revise")])
        self.assertEqual(self.call("mem_note", {"note": ids["guess"], "op": "confirm"})["structuredContent"]["code"], "stale")
        self.assertEqual(self.call("mem_note", {"note": ids["guess"], "op": "forget"})["structuredContent"]["code"], "invalid")
        self.assertEqual(self.call("mem_note", {"note": ids["guess"], "op": "forget", "sure": True})["content"][0]["text"],
                         agent.NOTE_DONE["forget"])
        self.assertEqual(self.status(ids["guess"]), [None])
        self.assertIn("已经不在了", words(self.read(f"page/item?id={ids['guess']}")))
        self.assertIn("这里还没有", words(self.read("page/all?view=rejected")))
        self.assertNotIn("说过不对的", words(self.read("page/all")))

    def test_guesses_read_off_others_letters_wait_unlisted(self):
        """The guesses read off others' letters, never used, gather evidence unlisted (§18.3: 依据太少的猜测不列) until
        the memory asks about one."""
        self.seed()
        mail = Memory(self.path, tool="luoke-mail")
        at = "2026-11-05 09:00:00"
        r = mail.record("third_party", "statement", "您的健身房会员将于下月到期", topic="received-mail", happened_at=at, now=at)
        gym = mail.propose("fact", "某健身房的会员", cites=[r], topic="会员:某健身房", now=at)
        mail.close()
        for pid in ("overview", "all", "guesses"):
            self.assertNotIn("某健身房的会员", words(self.read(f"page/{pid}")), pid)
        self.assertNotIn("另有", words(self.read("page/overview")))
        with WholeMemory(self.path, regrade=False) as w:
            aid = w.ask("question", "「某健身房的会员」，现在还是这样吗？", "以前常收到它的邮件，最近少了。", about_note=gym,
                        about_kind="fact", answer={"type": "choice", "options": ["对", "不对"]}, now=at)
        self.assertIn(("对", "mem_reply", {"ask": aid, "choice": "yes"}), buttons(self.read("page/overview")))
        self.assertIn("某健身房的会员", words(self.read("page/all?view=pending")))

    def test_settings_say_when_the_memory_last_tidied_up(self):
        """「上次整理」「下次整理」 are in 设置, not on the overview (§18.3)."""
        self.seed()
        self.assertIn("还没有归纳过打的字，会在你不用电脑时进行。", words(self.read("page/settings")))
        self.assertIn("还没有整理过。下次在你不用电脑时。", words(self.read("page/settings")))
        with WholeMemory(self.path, regrade=False) as w:
            learn._put(w, "typing.last_attempt", time.mktime(time.strptime("2026-11-05 21:30:00", "%Y-%m-%d %H:%M:%S")))
            learn._put(w, "typing.last_outcome", "归纳了 3 段，得出 2 条常用说法、1 个话题")
            learn._put(w, "rumination.last", json.dumps({"at": "2026-11-06 03:10:00"}))
        for meta in (OLD, NEW):
            page = self.read("page/settings", meta)
            self.valid(page)
            self.assertIn("上次归纳打的字：11月5日 21:30，归纳了 3 段，得出 2 条常用说法、1 个话题", words(page))
            self.assertIn("上次整理：11月6日 03:10。下次在你不用电脑时。", words(page))
            self.assertNotIn("上次", words(self.read("page/overview", meta)))

    def test_a_row_opens_and_return_searches_where_the_window_can(self):
        """§4 rowOpen: a person's row opens by its 详细; §4 fieldSubmit: return in the search field is 搜索. The buttons
        stay for a window that cannot."""
        self.seed()
        who = self.people()
        people = self.read("page/people", ROWS)
        self.valid(people)
        comps = components(people)
        for row in [c for c in comps.values() if c.get("open")]:
            self.assertEqual(label(comps, comps[row["open"]]), "详细")
        self.assertEqual(len([c for c in comps.values() if c.get("open")]), len(who))
        self.assertNotIn('"open"', words(self.read("page/people")))         # without rowOpen: the button only
        page = self.read("page/all", ROWS)
        self.valid(page)
        comps = components(page)
        self.assertEqual(label(comps, comps[comps["f-q"]["submit"]]), "搜索")
        self.assertNotIn("submit", components(self.read("page/all"))["f-q"])   # without fieldSubmit: the button only
        merge = self.read(f"page/people?id={who['王磊']}&who=x", ROWS)       # finding someone to merge, too
        self.valid(merge)
        self.assertEqual(label(components(merge), components(merge)[components(merge)["f-who"]["submit"]]), "找")

    def test_clearing_everything_in_a_window_that_asks_first(self):
        """With §4 confirm the word goes with the button and the window asks, saying how much would go."""
        self.seed()
        page = self.read("page/settings", ASKS)
        self.valid(page)
        self.assertIn(("清空整份记忆", "mem_forget_all", {"confirm": "清空"}), buttons(page))
        self.assertNotIn("/fields/clear", words(page))
        confirm = next(c["confirm"] for c in components(page).values() if c.get("confirm"))
        self.assertEqual(confirm["title"], "清空整份记忆？")
        self.assertIn("记住的事 1 条", confirm["text"])
        self.assertEqual(self.call("mem_forget_all", {"confirm": "清空"})["content"][0]["text"], "整份记忆清空了。")

    def test_settings_say_where_each_app_learns_and_how_much_is_kept(self):
        """设置 (§18.3): each app with what it learns from; 数据: what is kept and the input method's terms, apart."""
        self.seed()
        ime = Memory(self.path, tool="luoke-ime")
        ime.state("term", "行云", now="2026-11-02 09:00:00")
        ime.close()
        page = self.read("page/settings")
        self.valid(page)
        text = words(page)
        self.assertIn("从发出的邮件里学。", text)
        self.assertIn("从打的字里学。", text)
        self.assertIn("记住的事 1 条", text)                                 # 学校; 住在杭州 is past, the rest guesses
        self.assertIn("输入法词条 1 条", text)
        self.assertIn(("清空整份记忆", "mem_forget_all", {"confirm": {"path": "/fields/clear"}}), buttons(page))
        self.assertNotIn("记住的事", words(self.read("page/overview")))

    def test_a_switch_stops_the_memory_learning_from_an_app(self):
        """设置 (§18.3, 0.38): a switch per app; off, what it writes is not kept and the row says so; an app stopped
        and forgotten keeps its row, to be switched on again."""
        self.seed()
        page = self.read("page/settings", ROWS)
        self.valid(page)
        comps = components(page)
        switches = {label(comps, c): c for c in comps.values() if c.get("variant") == "switch"}
        self.assertEqual(sorted(switches), ["从螺壳输入法学", "从邮件助手学"])
        mail = switches["从邮件助手学"]
        self.assertIs(mail["on"], True)
        self.assertEqual(mail["action"]["event"], {"name": "mem_learn", "context": {"tool": "luoke-mail", "on": False}})
        self.assertEqual(self.call("mem_learn", {"tool": "luoke-mail", "on": "off"})["structuredContent"]["code"], "invalid")
        self.assertEqual(self.call("mem_learn", {"tool": "luoke-mem", "on": False})["structuredContent"]["code"], "stale")
        self.assertIn("不再从邮件助手学", self.call("mem_learn", {"tool": "luoke-mail", "on": False})["content"][0]["text"])
        self.assertEqual(Memory(self.path, tool="luoke-mail").record("user", "statement", "又一封", topic="sent-mail"), 0)
        page = self.read("page/settings", ROWS)
        comps = components(page)
        mail, = [c for c in comps.values() if c.get("variant") == "switch" and label(comps, c) == "从邮件助手学"]
        self.assertEqual((mail["on"], mail["action"]["event"]["context"]), (False, {"tool": "luoke-mail", "on": True}))
        self.assertIn("不再从它学。已经记下的留着。", words(page))
        self.call("mem_forget_tool", {"tool": "luoke-mail", "sure": True})
        for meta in (ROWS, OLD):                                            # forgotten, still there to switch on
            page = self.read("page/settings", meta)
            self.valid(page)
            self.assertIn(("从邮件助手学", "mem_learn", {"tool": "luoke-mail", "on": True}), buttons(page))
            self.assertNotIn(("看记了什么", "agent.open_page", {"page": "settings", "args": {"tool": "luoke-mail"}}),
                             buttons(page))
        self.assertIn("又从邮件助手学了", self.call("mem_learn", {"tool": "luoke-mail", "on": True})["content"][0]["text"])
        self.assertNotIn("luoke-mail", words(self.read("page/settings")))    # nothing written, not stopped: gone
        self.assertEqual(self.call("mem_learn", {"tool": "luoke-mail", "on": False})["structuredContent"]["code"], "stale")

    def test_forgetting_one_from_its_page(self):
        ids = self.seed()
        self.assertEqual(self.call("mem_note", {"note": ids["school"], "op": "forget"})["structuredContent"]["code"], "invalid")
        self.call("mem_note", {"note": ids["school"], "op": "forget", "sure": True})
        page = self.read(f"page/item?id={ids['school']}")
        self.assertIn("已经不在了", words(page))
        self.assertIn(("回到「全部记忆」", "agent.open_page", {"page": "all"}), buttons(page))

    def test_a_long_evidence_goes_page_by_page(self):
        mail = Memory(self.path, tool="luoke-mail")
        cites = [mail.record("user", "statement", f"第 {i} 封：答辩" + "很长的一段话" * 400, topic="sent-mail",
                             happened_at=f"2026-10-{1 + i % 28:02d} 09:00:00", now="2026-11-01 09:00:00") for i in range(50)]
        nid = mail.conclude("fact", "在读研究生", cites, topic="学业", now="2026-11-01 09:00:00")
        mail.close()
        for meta, limit in ((NEW, 200), (BIG, 400)):
            for p in (1, 2, 4):
                page = self.read(f"page/item?id={nid}&p={p}", meta)
                self.valid(page, limit)
        self.assertIn("第 4 / 4 页", words(self.read(f"page/item?id={nid}&p=4")))

    # ---- 人 ------------------------------------------------------------------------------------------------------
    def test_one_person_rename_part_and_merge(self):
        who = self.people()
        wang, lin = who["王磊"], who["林晓"]
        listing = self.read("page/people")
        self.valid(listing)
        self.assertIn(("详细", "agent.open_page", {"page": "people", "args": {"id": str(wang)}}), buttons(listing))
        page = self.read(f"page/people?id={wang}")
        self.valid(page)
        self.assertIn("Wang Lei", words(page))
        for name, why in (("", "先在上面写好名字。"), ("王磊", "和原来的名字一样，改一下再点。"), ("身份证 110101199001011234", agent.NOT_KEPT)):
            res = self.call("mem_person", {"person": wang, "op": "rename", "name": name})
            self.assertEqual((res["isError"], res["content"][0]["text"]), (True, why), name)
        self.assertEqual(self.call("mem_person", {"person": wang, "op": "rename", "name": "磊哥"})["content"][0]["text"],
                         "改好了：以后就叫「磊哥」。")
        self.assertIn("磊哥", words(self.read(f"page/people?id={wang}")))
        self.assertEqual(self.call("mem_person", {"person": wang, "op": "merge", "other": [""]})["content"][0]["text"], "先选一个人。")
        self.assertEqual(self.call("mem_person", {"person": wang, "op": "merge", "other": [str(wang)]})["structuredContent"]["code"],
                         "stale")
        res = self.call("mem_person", {"person": wang, "op": "merge", "other": [str(lin)]})
        self.assertEqual(res["content"][0]["text"], "并成一个人了：「林晓」并进了「磊哥」。")
        self.assertIn("已经不在了", words(self.read(f"page/people?id={lin}")))
        self.assertIn("linxiao@corp.example", words(self.read(f"page/people?id={wang}")))
        page = self.read(f"page/people?id={wang}")
        self.valid(page)
        self.assertEqual(components(page)["k-apart"]["label"], agent.APART)
        self.assertIn(("不是这个人", "mem_person", {"person": wang, "op": "split", "alias": "linxiao@corp.example",
                                                "sure": {"path": "/checks/apart"}}), buttons(page))
        for sure in (None, False, "true"):                    # not ticked: nothing is parted
            res = self.call("mem_person", {"person": wang, "op": "split", "alias": "linxiao@corp.example",
                                           **({} if sure is None else {"sure": sure})})
            self.assertEqual((res["isError"], res["structuredContent"]["code"], res["content"][0]["text"]),
                             (True, "invalid", f"先勾上「{agent.APART}」。"), sure)
        self.assertIn("linxiao@corp.example", words(self.read(f"page/people?id={wang}")).split("和谁是同一个人")[0])
        res = self.call("mem_person", {"person": wang, "op": "split", "alias": "linxiao@corp.example", "sure": True})
        self.assertEqual(res["content"][0]["text"], "拆开了：「linxiao@corp.example」成了另一个人。")
        self.assertNotIn("linxiao@corp.example", words(self.read(f"page/people?id={wang}")).split("和谁是同一个人")[0])
        self.assertEqual(self.call("mem_person", {"person": wang, "op": "split", "alias": "nobody", "sure": True})
                         ["structuredContent"]["code"], "stale")
        self.assertEqual(self.call("mem_person", {"person": wang, "op": "rename", "name": "x"}, meta=NEW)["structuredContent"]["code"],
                         "needs_user_action")

    def many_people(self, n: int) -> list:
        """`n` people the user writes to (人00 …), as the memory lists them: [(id, name)]."""
        mail = Memory(self.path, tool="luoke-mail")
        for i in range(n):
            for month, day in (("2026-09", "2026-09-18 10:00:00"), ("2026-10", "2026-10-21 10:00:00")):
                mail.record("user", "activity", f"写信给 人{i:02d}：{month} 共 2 封", topic="mail-contact",
                            ref=f"p{i}@{month}", happened_at=day, now=day,
                            data={"name": f"人{i:02d}", "month": month, "count": 2, "to": 2, "cc": 0,
                                  "sender": f"p{i}@corp.example", "by": "user"})
        mail.close()
        with WholeMemory(self.path, regrade=False) as w:
            learn._people(w, "2026-11-05 21:00:00")
            return [(e["id"], e["name"]) for e in w.entities(kind="person")]

    def test_anyone_can_be_merged_however_many_people(self):
        """「并成一个」 picks among everyone: 30 at a time (`wp`), or found by name or address (`who`), so two duplicates
        far apart in the list still meet."""
        people = self.many_people(65)
        (first, first_name), (far, far_name) = people[0], people[50]
        page = self.read(f"page/people?id={first}")
        for meta, limit in ((NEW, 200), (BIG, 400)):
            self.valid(self.read(f"page/people?id={first}", meta), limit)
        self.assertEqual(len(options(page, "c-other")), 1 + agent.OTHERS_SHOWN)
        self.assertNotIn(str(far), options(page, "c-other"))
        self.assertIn("一共 64 个人", words(page))
        self.assertIn(("下一组", "agent.open_page", {"page": "people", "args": {"id": str(first), "wp": "2"}}), buttons(page))
        self.assertIn(("找", "agent.open_page", {"page": "people", "args": {"id": str(first), "who": {"path": "/fields/who"}}}),
                      buttons(page))
        group = self.read(f"page/people?id={first}&wp=2")
        self.valid(group)
        self.assertIn(str(far), options(group, "c-other"))
        self.assertIn("第 2 / 3 组", words(group))
        self.assertIn(("上一组", "agent.open_page", {"page": "people", "args": {"id": str(first)}}), buttons(group))
        found = self.read(f"page/people?id={first}&who={quote(far_name)}")
        self.valid(found)
        self.assertEqual(options(found, "c-other"), ["", str(far)])
        self.assertIn(("清除搜索", "agent.open_page", {"page": "people", "args": {"id": str(first)}}), buttons(found))
        by_address = self.read(f"page/people?id={first}&who=" + quote(f"p{int(far_name[1:])}@corp.example"))
        self.assertEqual(options(by_address, "c-other"), ["", str(far)])
        self.assertIn("没有找到", words(self.read(f"page/people?id={first}&who=nobody")))
        res = self.call("mem_person", {"person": first, "op": "merge", "other": [str(far)]})
        self.assertEqual(res["content"][0]["text"], f"并成一个人了：「{far_name}」并进了「{first_name}」。")
        self.assertIn("已经不在了", words(self.read(f"page/people?id={far}")))

    def test_many_people_fit_and_are_searched(self):
        first = self.many_people(60)[0][0]
        for meta, limit in ((NEW, 200), (BIG, 400)):
            self.valid(self.read("page/people", meta), limit)
            self.valid(self.read(f"page/people?id={first}", meta), limit)
        self.assertIn("第 1 / 4 页", words(self.read("page/people")))
        self.assertNotIn("f-q", words(self.read("page/people")))           # no search on the list (§18.3)

    # ---- 各应用写的: what one tool wrote each day ---------------------------------------------------------------
    def test_what_a_tool_wrote_day_by_day(self):
        ime = Memory(self.path, tool="luoke-ime")
        for day in range(1, 7):
            for i in range(25 if day == 5 else 2):
                at = f"2026-11-0{day} {9 + i // 60:02d}:{i % 60:02d}:00"
                ime.record("user", "statement", f"11月{day}日 第 {i} 段", topic="ime-commit", happened_at=at, now=at)
        ime.close()
        page = self.read("page/settings?tool=luoke-ime")
        self.valid(page)
        text = words(page)
        self.assertIn("11月6日 · 2 条", text)                               # the newest day it wrote
        self.assertIn(("11月5日 25 条", "agent.open_page", {"page": "settings", "args": {"tool": "luoke-ime", "day": "2026-11-05"}}),
                      buttons(page))
        day = self.read("page/settings?day=2026-11-05&tool=luoke-ime")
        self.valid(day)
        self.assertIn("11月5日 第 24 段", words(day))                       # newest first
        self.assertIn(("回到设置", "agent.open_page", {"page": "settings"}), buttons(day))
        self.assertIn("这个应用没有往记忆里写过东西", words(self.read("page/settings?tool=luoke-scan")))
        self.assertEqual(words(self.read("page/sources?tool=luoke-scan")).replace('"sources"', '"settings"'),
                         words(self.read("page/settings?tool=luoke-scan")))
        settings = self.read("page/settings")
        self.assertIn(("看记了什么", "agent.open_page", {"page": "settings", "args": {"tool": "luoke-ime"}}), buttons(settings))

    def test_archived_go_page_by_page(self):
        with WholeMemory(self.path, regrade=False) as w:
            for i in range(40):
                w.ask("question", f"第 {i} 个问题？", "想知道", now=f"2026-11-0{1 + i % 5} 09:00:00")
        self.call("mem_archive", {"op": "archive", "asks": list(range(1, 36))})
        page = self.read("page/asks")
        self.valid(page)
        self.assertIn("第 1 / 3 页", words(page))
        self.valid(self.read("page/asks?p=3"))
        self.assertIn("放回", words(self.read("page/asks?p=3")))

    def test_only_what_can_be_archived_or_put_back_is_offered(self):
        """归档 only for an open one still within its time; 放回 only for one still archived: one taken back with its
        note (WITHDRAW_ASKS) leaves the page, page by page as without (0.34 rules, on the paged page)."""
        from luoke_mem.memory import WITHDRAW_ASKS
        with WholeMemory(self.path, regrade=False) as w:
            late = w.ask("question", "过期了的问题？", "想知道", expires_at="2026-11-05 10:00:00", now="2026-11-01 09:00:00")
            kept = w.ask("question", "还在问的问题？", "想知道", now="2026-11-01 09:00:00")
            gone = w.ask("question", "理解被并掉的问题？", "想知道", now="2026-11-01 09:00:00")
        self.call("mem_archive", {"op": "archive", "asks": [kept, gone]})
        with WholeMemory(self.path, regrade=False) as w, w.db:
            w.db.execute(WITHDRAW_ASKS + " AND id=?", ("2026-11-06 09:00:00", gone))      # its note was folded into another
        page = self.read("page/asks")
        self.valid(page)
        offered = {(label, tuple(context.get("asks") or ())) for label, event, context in buttons(page) if event == "mem_archive"}
        self.assertEqual(offered, {("放回", (kept,))})
        self.assertNotIn("过期了的问题", words(page))
        self.assertNotIn("理解被并掉的问题", words(page))
        self.assertEqual(self.call("mem_archive", {"op": "archive", "asks": [late]})["structuredContent"]["code"], "stale")
        self.assertEqual(self.call("mem_archive", {"op": "back", "asks": [gone]})["structuredContent"]["code"], "stale")

    # ---- what was still only on the memory's own page (0.36) ----------------------------------------------------
    def test_facts_on_one_topic_side_by_side_and_the_past_by_its_year(self):
        self.seed()
        mail = Memory(self.path, tool="luoke-mail")
        mail.state("fact", "账户：Apple ID 是工作邮箱", topic="账户:Apple", now="2026-11-02 09:00:00")
        mail.state("fact", "在读研究生", topic="学业", now="2026-11-03 09:00:00")
        mail.state("fact", "账户：Apple ID 是私人邮箱", topic="账户:Apple", now="2026-11-04 09:00:00")
        mail.close()
        page = self.read("page/all?kind=fact")
        self.valid(page)
        text = words(page)
        self.assertEqual(text.count("可能和上下 1 条是同一件"), 2)
        self.assertLess(text.index("Apple ID 是私人邮箱"), text.index("Apple ID 是工作邮箱"))
        self.assertLess(text.index("Apple ID 是工作邮箱"), text.index("在读研究生"))   # one beside the other
        past = self.read("page/all?view=past")
        self.valid(past)
        self.assertIn("大约 2026 年", words(past))                          # the year of its newest evidence
        self.assertNotIn("3月1日", words(past))
        self.assertNotIn("可能和上下", words(self.read("page/kept", OLD)))  # an older core: as before

    def test_the_digests_taste_has_a_button_of_its_own(self):
        self.seed()
        mail = Memory(self.path, tool="luoke-mail")
        taste = mail.state("taste", "大模型推理优化", now="2026-11-02 09:00:00")
        mail.close()
        kept = self.read("page/all")
        self.assertIn(("精选的口味", "agent.open_page", {"page": "all", "args": {"kind": "taste"}}), buttons(kept))
        self.assertNotIn("大模型推理优化", words(kept))                      # not what is known of the user: not in 全部
        page = self.read("page/all?kind=taste")
        self.valid(page)
        self.assertIn("不算关于你的了解", words(page))
        self.assertIn(("忘掉", "mem_note", {"note": taste, "op": "forget", "sure": {"path": "/checks/sure"}}), buttons(page))
        self.call("mem_note", {"note": taste, "op": "reject"})
        self.assertIn("大模型推理优化", words(self.read("page/all?view=rejected")))
        after = self.read("page/all")                                      # only when there is one in effect
        self.assertFalse([b for b in buttons(after) if b[0].startswith("精选的口味")])
        self.assertNotIn("大模型推理优化", words(self.read("page/all?kind=taste")))

    def test_forgetting_a_tool_says_first_how_much_would_go(self):
        self.seed()
        with WholeMemory(self.path, regrade=False) as w:
            would = w.forget_tool("luoke-ime", dry_run=True)
        sources = self.read("page/settings")
        self.valid(sources)
        self.assertNotIn("mem_forget_tool", [b[1] for b in buttons(sources)])   # only by the page that says how much
        self.assertIn(("忘掉螺壳输入法写的…", "agent.open_page", {"page": "settings", "args": {"tool": "luoke-ime", "forget": "1"}}),
                      buttons(sources))
        first = self.read("page/settings?tool=luoke-ime&forget=1")
        self.valid(first)
        self.assertIn(f"会删掉 {would['records']} 条记录和 {would['notes']} 条理解", words(first))
        self.assertIn(("忘掉螺壳输入法写的", "mem_forget_tool", {"tool": "luoke-ime", "sure": {"path": "/checks/sure"}}),
                      buttons(first))
        asked = self.read("page/settings?tool=luoke-ime&forget=1", ASKS)
        self.valid(asked)
        self.assertIn(("忘掉螺壳输入法写的", "mem_forget_tool", {"tool": "luoke-ime", "sure": True}), buttons(asked))
        self.assertIn(f"会删掉 {would['records']} 条记录和 {would['notes']} 条理解，找不回来。", words(asked))   # in the confirm
        raw = self.read("data/forget?tool=luoke-ime")                     # 0.43: the same numbers, as raw data
        self.assertEqual((raw["found"], raw["known"], raw["records"], raw["notes"]),
                         (True, True, would["records"], would["notes"]))
        self.assertGreaterEqual(raw["kept"], 0)
        self.assertFalse(self.read("data/forget?tool=luoke-nothing")["found"])
        self.assertFalse(self.read("data/forget?tool=luoke-mem")["found"])   # the user's own: not an app's share
        with WholeMemory(self.path, regrade=False) as w:                    # the dry runs left everything there
            self.assertEqual(w.forget_tool("luoke-ime", dry_run=True), would)
        unsure = self.call("mem_forget_tool", {"tool": "luoke-ime", "sure": False})["structuredContent"]
        self.assertEqual((unsure["code"], unsure["reason"]), ("invalid", "unconfirmed"))
        done = self.call("mem_forget_tool", {"tool": "luoke-ime", "sure": True})
        self.assertEqual({k: done["structuredContent"][k] for k in ("result", "tool", "records", "notes")},
                         {"result": "forget_tool", "tool": "luoke-ime", "records": would["records"], "notes": would["notes"]})
        self.assertIn(f"记录 {would['records']} 条", done["content"][0]["text"])
        self.assertIn("这个应用没有往记忆里写过东西", words(self.read("page/sources?tool=luoke-ime&forget=1")))
        old = self.read("page/sources", OLD)                                # an older core: the button with its tick, as before
        self.assertIn("mem_forget_tool", [b[1] for b in buttons(old)])


if __name__ == "__main__":
    unittest.main()
