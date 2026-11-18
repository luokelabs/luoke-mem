"""The tool protocol (luoke_mem.agent): what the memory tells luoke-agent, and what the user's clicks do."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import _isolate  # noqa: E402,F401  -- first: a temporary home; the real memory and hub are refused

import a2ui  # noqa: E402  -- luoke-agent's own check of a card (copied, Apache-2.0 OR MIT)
from luoke_mem import Memory, WholeMemory, agent  # noqa: E402

NOW = "2026-11-06 10:00:00"
META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": {"name": "luoke-agent", "version": "test"},
        "io.modelcontextprotocol/clientCapabilities": {}}


def click(surface: str, component: str = "b1") -> dict:
    return dict(META, **{"ai.luoke/user-action": {"surfaceId": surface, "componentId": component,
                                                  "at": "2026-11-06T10:05:00+08:00"}})


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="luoke-mem-agent-")
        self.path = os.path.join(self.dir, "mem.db")
        self.n = 0

    def ask(self, method: str, params: dict | None = None, now: str = NOW) -> dict:
        server, tool = agent.server(self.path, now=now)
        self.n += 1
        try:
            reply = server.handle({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {"_meta": META}})
        finally:
            tool.close()
        self.assertNotIn("error", reply, reply)
        return reply["result"]

    def read(self, uri: str):
        return json.loads(self.ask("resources/read", {"uri": uri, "_meta": META})["contents"][0]["text"])

    def call(self, name: str, args: dict, meta: dict | None = None) -> dict:
        return self.ask("tools/call", {"name": name, "arguments": args, "_meta": meta or click("x")})

    def seed(self) -> dict:
        mail, ime = Memory(self.path, tool="luoke-mail"), Memory(self.path, tool="luoke-ime")
        at = "2026-11-05 09:00:00"
        r1 = mail.record("user", "statement", "下周三把论文初稿发给王老师", topic="sent-mail", happened_at=at, now=at)
        r2 = ime.record("user", "statement", "本地大模型的量化", topic="ime-commit", happened_at=at, now=at)
        guess = mail.propose("interest", "本地大模型", cites=[r2], why="打字里谈到", now=at)
        kept = mail.state("fact", "在读博士", now=at)
        mail.close()
        ime.close()
        with WholeMemory(self.path, regrade=False) as w:
            q = w.ask("question", "你关注本地大模型吗？", "打字里谈到过几次，确认后邮件助手挑精选时会优先它。",
                      about_note=guess, about_kind="interest", answer={"type": "choice", "options": ["对", "不对"]}, now=at)
            own = w.ask("question", "你的论文是哪个方向？", "想知道你在做什么", answer={"type": "choice",
                        "options": ["机器学习", "系统", "别的"]}, now=at)
            hint = w.ask("suggestion", "某商城的促销邮件都归档？", "你这个月亲手归档了 6 封", evidence="亲手归档 6 封",
                         action={"tool": "luoke-mail", "capability": "habit", "params": {}}, now=at)
        return {"r1": r1, "guess": guess, "kept": kept, "q": q, "own": own, "hint": hint}

    # ---- the manifest ---------------------------------------------------------------------------------------
    def test_the_manifest_says_what_the_code_does(self):
        with open(os.path.join(os.path.dirname(HERE), "packaging", "accessory.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        self.assertEqual(manifest["capabilities"], agent.capabilities())    # 螺壳 starts the memory (§2a, 0.35)
        self.assertEqual(manifest["capabilities"]["transport"], "stdio")
        self.assertEqual(manifest["commands"]["mcp"], ["-m", "luoke_mem", "--path", "{memory}", "mcp"])
        with open(os.path.join(os.path.dirname(HERE), "fixtures", "agent", "empty", "manifest.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["capabilities"], agent.capabilities())
        tools = {t["name"]: t for t in self.ask("tools/list")["tools"]}
        writes = {a["name"] for a in agent.capabilities()["actions"]}
        self.assertEqual({n for n, t in tools.items() if not t["annotations"]["readOnlyHint"]}, writes)
        self.assertEqual(tools["mem_open"]["_meta"], {"ai.luoke/where": "mac"})

    # ---- reading -----------------------------------------------------------------------------------------------
    def test_a_card_about_a_note_settled_meanwhile_says_so(self):
        ids = self.seed()
        with WholeMemory(self.path, regrade=False) as w, w.db:
            w.db.execute("UPDATE notes SET status='rejected' WHERE id=?", (ids["guess"],))   # the ask is still open
        res = self.call("mem_reply", {"ask": ids["q"], "choice": "yes"}, click(f"ask-{ids['q']}"))
        self.assertEqual((res["content"][0]["text"], res["structuredContent"]["done"]), (agent.CHANGED, True))
        self.assertNotIn(f"ask/{ids['q']}", [i["id"] for i in self.read("outbox")["items"]])

    def test_a_guess_from_letters_is_on_the_page_once_it_is_asked_about(self):
        mail = Memory(self.path, tool="luoke-mail")
        at = "2026-11-05 09:00:00"
        r = mail.record("third_party", "statement", "您的会员将于下月到期", topic="received-mail", happened_at=at, now=at)
        fact = mail.propose("fact", "某书店的会员", cites=[r], topic="机构:某书店", now=at)
        mail.close()
        page = json.dumps(self.read("page/guesses"), ensure_ascii=False)
        self.assertNotIn("某书店的会员", page)                                 # gathering evidence: not listed (0.37)
        self.assertEqual(self.read("summary")["count"], 0)
        with WholeMemory(self.path, regrade=False) as w:
            aid = w.ask("question", "「某书店的会员」，现在还是这样吗？", "以前常收到它的邮件，最近少了。", about_note=fact,
                        about_kind="fact", answer={"type": "choice", "options": ["对", "不对"]}, now=at)
        page = json.dumps(self.read("page/guesses"), ensure_ascii=False)
        self.assertIn("某书店的会员", page)
        self.assertIn("待确认", page)
        self.assertEqual(self.read("summary")["count"], 1)                    # one to settle on the overview
        res = self.call("mem_archive", {"op": "archive", "asks": [aid]}, click("asks"))
        self.assertEqual(res["content"][0]["text"], "归档了。不算回答，记忆也不会自己再问。")
        page = json.dumps(self.read("page/guesses"), ensure_ascii=False)     # 归档 (0.34): the guess still waits
        self.assertIn("某书店的会员", page)
        self.assertEqual(self.read("summary")["count"], 0)                    # ... but not on the overview

    def test_a_memory_that_cannot_be_read_says_why(self):
        with open(self.path, "wb") as f:
            f.write(b"not a database, not at all" * 100)
        self.assertEqual(self.read("summary"), {"count": 0, "text": "记忆文件读不了，可能坏了。", "state": "not_ready",
                                                "problem": "broken"})
        res = self.call("mem_note", {"note": 1, "op": "confirm"})
        self.assertEqual((res["structuredContent"]["code"], res["content"][0]["text"]), ("not_ready", "记忆文件读不了，可能坏了。"))
        os.remove(self.path)
        Memory(self.path, tool="luoke-mail").close()
        os.symlink(os.path.join(self.dir, "elsewhere"), self.path + "-journal")
        self.assertEqual(self.read("summary")["text"], "记忆文件旁边有符号链接，为了安全没有打开。")

    def test_no_memory_yet_answers_empty_and_creates_none(self):
        self.assertEqual(self.read("summary"), {"count": 0, "text": "还没有记下什么。", "state": "not_ready",
                                                "problem": "empty"})
        self.assertEqual(self.read("luoke://luoke-mem/outbox"), {"items": []})
        for pid, _ in agent.PAGES:
            self.assertEqual(a2ui.validate(self.read(f"page/{pid}")), [], pid)
        res = self.call("mem_note", {"note": 1, "op": "confirm"})
        self.assertEqual((res["isError"], res["structuredContent"]["code"]), (True, "not_ready"))
        self.assertFalse(os.path.exists(self.path))

    def test_the_pages_and_the_outbox_say_what_is_there(self):
        ids = self.seed()
        self.assertEqual(self.read("summary"), {"count": 2, "text": "最近没有新了解到的。", "state": "quiet", "kept": 1,
                                                "pending": 1})   # no totals (§18.1); 对吗
        # about an interest is not counted: it waits on 全部记忆 (§18.3)
        pages = {pid: self.read(f"page/{pid}") for pid, _ in agent.PAGES}
        for pid, messages in pages.items():
            self.assertEqual(a2ui.validate(messages), [], pid)
            self.assertEqual(messages[0]["createSurface"]["surfaceId"], pid)
        words = lambda ms: json.dumps(ms, ensure_ascii=False)  # noqa: E731
        self.assertIn("本地大模型", words(pages["guesses"]))
        self.assertIn("在读博士", words(pages["kept"]))
        self.assertIn("从发出的邮件里学。", words(pages["settings"]))
        self.assertIn("记住的事 1 条", words(pages["settings"]))
        items = {i["id"]: i for i in self.read("outbox")["items"]}
        self.assertEqual(set(items), {f"ask/{ids[k]}" for k in ("q", "own", "hint")})
        for item in items.values():
            self.assertEqual(a2ui.validate(item["card"]), [], item["id"])
            self.assertTrue(item["title"] and item["summary"] and item["created"].startswith("2026-11-05T09:00"))
        q = words(items[f"ask/{ids['q']}"]["card"])
        self.assertIn("螺壳输入法 · 11月5日：本地大模型的量化", q)              # the evidence's own words (ADR 0013)
        for label in ("以前是，现在不是", "按我改的", "在螺壳记忆里看"):
            self.assertIn(label, q)
        self.assertIn("别再提", words(items[f"ask/{ids['hint']}"]["card"]))
        self.assertEqual(items[f"ask/{ids['hint']}"]["kind"], "suggestion")

    # ---- what the user's clicks do --------------------------------------------------------------------------
    def test_a_change_comes_only_from_the_users_click(self):
        ids = self.seed()
        for name, args in (("mem_reply", {"ask": ids["q"], "choice": "yes"}), ("mem_note", {"note": ids["guess"], "op": "confirm"}),
                           ("mem_forget_tool", {"tool": "luoke-mail", "sure": True}), ("mem_forget_all", {"confirm": "清空"})):
            res = self.call(name, args, meta=META)
            self.assertEqual((res["isError"], res["structuredContent"]["code"]), (True, "needs_user_action"), name)
        self.assertEqual(self.read("summary")["count"], 2)

    def test_answering_a_card_settles_it_and_takes_it_off(self):
        ids = self.seed()
        res = self.call("mem_reply", {"ask": ids["q"], "choice": "revise", "text": "验证码 834921"}, click(f"ask-{ids['q']}"))
        self.assertEqual((res["isError"], res["content"][0]["text"]), (True, agent.NOT_KEPT))    # the card stays
        self.assertEqual(res["structuredContent"]["reason"], "secret")                         # 0.44: the reason as a code
        self.assertIn(f"ask/{ids['q']}", [i["id"] for i in self.read("outbox")["items"]])
        res = self.call("mem_reply", {"ask": ids["q"], "choice": "revise", "text": ["本地部署的大模型"]}, click(f"ask-{ids['q']}"))
        self.assertEqual((res["content"][0]["text"], res["structuredContent"]["done"]), ("改好了。", True))
        self.assertEqual({k: res["structuredContent"][k] for k in ("result", "stale", "answer")},  # 0.44: what was done
                         {"result": "revise", "stale": False, "answer": "本地部署的大模型"})
        self.assertEqual(a2ui.validate([{"version": "v0.9", "createSurface": {"surfaceId": f"ask-{ids['q']}",
                                                                              "catalogId": a2ui.AGENT_CATALOG}}]
                                       + res["structuredContent"]["card"]), [])
        res = self.call("mem_reply", {"ask": ids["q"], "choice": "yes"}, click(f"ask-{ids['q']}"))
        self.assertEqual((res["content"][0]["text"], res["structuredContent"]["done"]), (agent.CHANGED, True))
        self.assertEqual((res["structuredContent"]["result"], res["structuredContent"]["stale"]), ("changed", True))
        res = self.call("mem_reply", {"ask": ids["own"], "choice": "answer", "text": ["系统"]}, click(f"ask-{ids['own']}"))
        self.assertEqual(res["content"][0]["text"], "记下了。")
        res = self.call("mem_reply", {"ask": ids["hint"], "choice": "yes"}, click(f"ask-{ids['hint']}"))
        self.assertEqual(res["structuredContent"]["code"], "invalid")                         # not an answer to a suggestion
        res = self.call("mem_reply", {"ask": ids["hint"], "choice": "later"}, click(f"ask-{ids['hint']}"))
        self.assertEqual((res["structuredContent"]["code"], res["structuredContent"]["reason"]), ("invalid", "unknown"))
        res = self.call("mem_reply", {"ask": ids["hint"], "choice": "never"}, click(f"ask-{ids['hint']}"))
        self.assertEqual(res["structuredContent"]["result"], "never")
        self.assertEqual(self.read("outbox"), {"items": []})
        kept = json.dumps(self.read("page/kept"), ensure_ascii=False)
        self.assertIn("本地部署的大模型", kept)

    def test_archiving_from_a_card_or_the_page_and_putting_back(self):
        """归档 (0.34): from a card, one at a time; on 想问的, one or all the page showed; 放回 brings one back to
        the outbox under a new number (the agent took the old one as answered)."""
        ids = self.seed()
        words = lambda ms: json.dumps(ms, ensure_ascii=False)  # noqa: E731
        items = {i["id"]: i for i in self.read("outbox")["items"]}
        for item in items.values():
            self.assertIn("归档", words(item["card"]))                       # on every card, as a borderless button
        res = self.call("mem_reply", {"ask": ids["hint"], "choice": "archive"}, click(f"ask-{ids['hint']}"))
        self.assertEqual((res["content"][0]["text"], res["structuredContent"]["done"]), (agent.SAID["archive"], True))
        self.assertNotIn(f"ask/{ids['hint']}", [i["id"] for i in self.read("outbox")["items"]])
        page = self.read("page/asks")
        self.assertEqual(a2ui.validate(page), [])
        self.assertIn("已归档 1 件", words(page))
        self.assertIn("全部归档（2 件）", words(page))
        self.assertEqual(self.read("summary")["count"], 1)                   # what is still open, not the 对吗
        res = self.call("mem_archive", {"op": "archive", "asks": [ids["q"], ids["own"]]}, META)
        self.assertEqual(res["structuredContent"]["code"], "needs_user_action")
        res = self.call("mem_archive", {"op": "archive", "asks": [ids["q"], ids["own"]]}, click("asks"))
        self.assertEqual(res["content"][0]["text"], "归档了 2 件。不算回答，记忆也不会自己再问。")
        self.assertEqual(self.read("outbox"), {"items": []})
        self.assertIn("现在没有想问你的", words(self.read("page/asks")))
        self.assertIn("本地大模型", words(self.read("page/guesses")))          # the guess itself stays to settle
        res = self.call("mem_archive", {"op": "archive", "asks": [ids["q"]]}, click("asks"))
        self.assertEqual(res["structuredContent"]["code"], "stale")
        res = self.call("mem_archive", {"op": "back", "asks": [ids["own"]]}, click("asks"))
        self.assertEqual(res["content"][0]["text"], "放回去了，会回到「今天」里。")
        back, = self.read("outbox")["items"]
        self.assertNotEqual(back["id"], f"ask/{ids['own']}")
        self.assertIn("你的论文是哪个方向？", words(back["card"]))
        for bad in ({"op": "drop", "asks": [ids["q"]]}, {"op": "back", "asks": []}, {"op": "back", "asks": [True]},
                    {"op": "back", "asks": "1"}):
            self.assertEqual(self.call("mem_archive", bad, click("asks"))["structuredContent"]["code"], "invalid", bad)

    def test_what_is_past_its_time_is_not_archived(self):
        """归档 takes only what a card could still show: one past its time, not yet taken back, would never expire
        archived, and put back it would already be past it -- 这条已经变了, as when it is answered there."""
        ids = self.seed()
        with WholeMemory(self.path, regrade=False) as w, w.db:
            w.db.execute("UPDATE asks SET expires_at='2026-11-06 09:00:00' WHERE id=?", (ids["own"],))   # NOW: 10:00
        res = self.call("mem_archive", {"op": "archive", "asks": [ids["own"]]}, click("asks"))
        self.assertEqual((res["structuredContent"]["code"], res["content"][0]["text"]), ("stale", agent.CHANGED))
        res = self.call("mem_archive", {"op": "archive", "asks": [ids["own"], ids["q"]]}, click("asks"))
        self.assertEqual(res["content"][0]["text"], "归档了 1 件。不算回答，记忆也不会自己再问。")
        with WholeMemory(self.path, regrade=False) as w:
            self.assertEqual([a["id"] for a in w.asks(status=["archived"])], [ids["q"]])
            with self.assertRaises(ValueError):                               # whoever asks the memory itself
                w.archive(ids["own"], now=NOW)

    def test_a_long_list_to_archive_still_fits_one_page(self):
        with WholeMemory(self.path, regrade=False) as w:
            for i in range(40):
                w.ask("question", f"第 {i} 个问题？", "想知道", now=f"2026-11-0{1 + i % 5} 09:00:00")
        page = self.read("page/asks")
        self.assertEqual(a2ui.validate(page), [])
        self.assertIn("全部归档（40 件）", json.dumps(page, ensure_ascii=False))
        self.call("mem_archive", {"op": "archive", "asks": list(range(1, 31))}, click("asks"))
        page = self.read("page/asks")
        self.assertEqual(a2ui.validate(page), [])
        self.assertIn("已归档 30 件", json.dumps(page, ensure_ascii=False))
        self.assertIn("还有 15 件更早归档的", json.dumps(page, ensure_ascii=False))

    def test_a_click_on_a_page_changes_what_it_says(self):
        ids = self.seed()
        res = self.call("mem_note", {"note": ids["guess"], "op": "reject"}, click("guesses"))
        self.assertEqual(res["content"][0]["text"], "记下了：不对，以后不再提。")
        self.assertNotIn("本地大模型", json.dumps(self.read("page/guesses"), ensure_ascii=False))
        res = self.call("mem_note", {"note": ids["guess"], "op": "confirm"}, click("guesses"))
        self.assertEqual(res["structuredContent"]["code"], "stale")
        res = self.call("mem_note", {"note": ids["kept"], "op": "forget"}, click("kept"))
        self.assertEqual(res["structuredContent"]["code"], "invalid")                 # the box on the page not ticked
        self.call("mem_note", {"note": ids["kept"], "op": "forget", "sure": True}, click("kept"))
        self.assertEqual(self.read("summary"), {"count": 2, "text": "还没有记下什么。", "state": "empty", "kept": 0,
                                                "pending": 0})   # two questions still open

    def test_forgetting_a_tool_or_everything_asks_to_be_sure(self):
        self.seed()
        res = self.call("mem_forget_tool", {"tool": "luoke-mail", "sure": False}, click("sources"))
        self.assertEqual(res["structuredContent"]["code"], "invalid")
        res = self.call("mem_forget_tool", {"tool": "luoke-mem", "sure": True}, click("sources"))
        self.assertEqual(res["structuredContent"]["code"], "stale")                    # the user's own words stay
        res = self.call("mem_forget_tool", {"tool": "luoke-ime", "sure": True}, click("sources"))
        self.assertEqual(res["content"][0]["text"], "忘掉了螺壳输入法写的：记录 1 条，理解 1 条。")
        # the guess rested on its records alone, so it went too
        self.assertNotIn("螺壳输入法", json.dumps(self.read("page/sources"), ensure_ascii=False))
        res = self.call("mem_forget_all", {"confirm": ["清 空"]}, click("sources"))
        self.assertEqual(res["structuredContent"]["code"], "invalid")
        res = self.call("mem_forget_all", {"confirm": ["清空"]}, click("sources"))
        self.assertEqual(res["content"][0]["text"], "整份记忆清空了。")
        self.assertEqual(self.read("summary")["count"], 0)

    def test_opening_the_memory_only_opens_its_page(self):
        ids = self.seed()
        with mock.patch("luoke_mem.ui.ensure", return_value="http://127.0.0.1:1/?t=x") as ensure, \
                mock.patch("luoke_mem.ui.webbrowser.open") as opened:
            res = self.call("mem_open", {"note": ids["guess"]}, meta=META)              # read-only: no click needed
        self.assertEqual(res["content"][0]["text"], "在螺壳记忆里打开了。")
        ensure.assert_called_once()
        opened.assert_called_once_with(f"http://127.0.0.1:1/?t=x#note={ids['guess']}")

    def test_the_command_answers_one_line(self):
        self.seed()
        line = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "resources/read", "params": {"uri": "summary", "_meta": META}})
        out = subprocess.run([sys.executable, "-B", "-m", "luoke_mem", "--path", self.path, "mcp", "--clock",
                              "2026-11-06T10:00:00"], input=line.encode(), capture_output=True, check=True,
                             cwd=os.path.dirname(HERE)).stdout
        reply = json.loads(out)
        self.assertEqual((reply["id"], json.loads(reply["result"]["contents"][0]["text"])["count"]), (7, 2))


if __name__ == "__main__":
    unittest.main()
