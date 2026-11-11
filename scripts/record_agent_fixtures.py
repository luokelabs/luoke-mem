"""Record what the memory answers luoke-agent (the tool protocol, luoke-agent docs/工具协议.md §11) in a few
situations, into fixtures/agent/<scenario>/: one file per request, {"request", "reply"}. Real answers, not
written by hand: a made-up memory in a temporary folder, the clock fixed, the real `python3 -m luoke_mem mcp`
started for each request as 螺壳 starts it. Clicks are made as the agent core makes them: the button on the page
or card just read, its context filled from that surface's data model.

    python3 scripts/record_agent_fixtures.py            # record again into fixtures/agent/
    python3 scripts/record_agent_fixtures.py --check    # record into a temporary folder and compare; exit 1 if not the same
    python3 scripts/record_agent_fixtures.py --only asks --keep   # one scenario; keep its made-up memory to look at

fixtures/agent/README.md is written by this script too."""
from __future__ import annotations

import argparse
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from luoke_mem import Memory, WholeMemory, __version__, agent, learn  # noqa: E402

OUT = os.path.join(ROOT, "fixtures", "agent")
MANIFEST = os.path.join(ROOT, "packaging", "accessory.json")
ACCESSORY = "luoke-mem"
OUTBOX = f"luoke://{ACCESSORY}/outbox"
PROTOCOL = "2026-07-28"
USER_ACTION = "ai.luoke/user-action"
TZ = "Asia/Shanghai"
CLOCK = "2026-11-06T10:00:00"          # local, Asia/Shanghai
META = {"io.modelcontextprotocol/protocolVersion": PROTOCOL,
        "io.modelcontextprotocol/clientInfo": {"name": "luoke-agent", "version": "fixtures"},
        "io.modelcontextprotocol/clientCapabilities": {}}
WINDOW = ["openPage", "pageArgs"]     # what a core that reads pages with arguments lists (§4 「后加的写法」, 2026-11-10)


def page_uri(page: str, args: dict) -> str:
    """The page as the window reads it after agent.open_page: keys in order, values percent-encoded (RFC 3986)."""
    return f"page/{page}" + ("?" + "&".join(f"{k}={urllib.parse.quote(str(args[k]), safe='')}" for k in sorted(args))
                             if args else "")


class Recorder:
    def __init__(self, tmp: str, features: list | None = None):
        self.meta = dict(META)
        if features:
            self.meta["io.modelcontextprotocol/clientCapabilities"] = {"experimental": {"ai.luoke/a2ui": {"features": features}}}
        self.tmp = tmp
        self.path = os.path.join(tmp, "mem.db")
        self.files: dict = {}
        self.steps: list = []
        self.seeded: list = []
        self.surfaces: dict = {}       # what the agent last read, by surface: the card or page clicked on
        self.n = 0

    # -- the made-up memory, written through the library with fixed times ----------------------------------
    def tool(self, name: str) -> Memory:
        return Memory(self.path, tool=name)

    def whole(self) -> WholeMemory:
        return WholeMemory(self.path, regrade=False)

    def seed(self, words: str) -> None:
        self.seeded.append(words)

    # -- requests ---------------------------------------------------------------------------------------------
    def request(self, file: str, do: str, method: str, params: dict | None = None, clock: str = CLOCK,
                action: dict | None = None) -> dict:
        self.n += 1
        meta = dict(self.meta, **({USER_ACTION: action} if action else {}))
        message = {"jsonrpc": "2.0", "id": self.n, "method": method, "params": dict(params or {}, _meta=meta)}
        env = dict(os.environ, TZ=TZ, PYTHONPATH=ROOT, PYTHONDONTWRITEBYTECODE="1", LUOKE_HOME=self.tmp)
        done = subprocess.run([sys.executable, "-B", "-m", "luoke_mem", "--path", self.path, "mcp", "--clock", clock],
                              input=json.dumps(message).encode(), capture_output=True, env=env, cwd=ROOT, timeout=60)
        if done.returncode != 0:
            raise SystemExit(f"{file}: luoke_mem mcp failed: {done.stderr.decode(errors='replace')}")
        reply = json.loads(done.stdout)
        for c in (reply.get("result") or {}).get("contents") or []:
            c["text"] = json.loads(c["text"])          # as JSON values here; JSON text on the wire
        server = (((reply.get("result") or {}).get("_meta") or {}).get("io.modelcontextprotocol/serverInfo") or {})
        if server.get("version") == __version__:
            server["version"] = "$VERSION"              # not recorded again for every new version
        self.files[file] = {"request": message, "reply": reply}
        self.steps.append({"clock": clock, "do": do, "file": file})
        return reply

    def read(self, uri: str, file: str, do: str, clock: str = CLOCK):
        value = self.request(file, do, "resources/read", {"uri": uri}, clock)["result"]["contents"][0]["text"]
        if uri.startswith("page/"):
            self.surfaces[uri[5:].split("?")[0]] = value
        if uri in ("outbox", OUTBOX):
            for item in value["items"]:
                self.surfaces[item["card"][0]["createSurface"]["surfaceId"]] = item["card"]
        return value

    def basics(self, clock: str = CLOCK) -> None:
        self.request("server-discover.json", "server/discover", "server/discover", clock=clock)
        self.request("tools-list.json", "列工具（agent 认 readOnlyHint）", "tools/list", clock=clock)
        self.request("resources-list.json", "列资源", "resources/list", clock=clock)
        self.read(OUTBOX, "read-outbox.json", "读 outbox（每分钟一次）", clock)
        self.read("summary", "read-summary.json", "读概览（侧栏的计数和一句话）", clock)
        for pid, _ in agent.PAGES:
            self.read(f"page/{pid}", f"read-page-{pid}.json", f"打开应用页的「{pid}」", clock)

    def click(self, surface: str, label: str, file: str, do: str, clock: str, *, where: dict | None = None,
              fill: dict | None = None) -> dict:
        """Click the button `label` on the surface last read (the one whose context has `where`), after the user
        typed or ticked `fill` ({path: value}): the event's name and its context, paths filled from the data model.
        agent.open_page is the core's own: the window goes to that page and reads it, with the arguments filled."""
        event, args, action = self._find(surface, label, file, clock, where, fill)
        if event["name"] == "agent.open_page":
            return self.read(page_uri(args["page"], args.get("args") or {}), file, do, clock)
        return self.request(file, do, "tools/call", {"name": event["name"], "arguments": args}, clock, action)

    def _find(self, surface: str, label: str, file: str, clock: str, where: dict | None, fill: dict | None) -> tuple:
        messages = self.surfaces[surface]
        comps, data = {}, {}
        for m in messages:
            for c in (m.get("updateComponents") or {}).get("components", []):
                comps[c["id"]] = c
            if "updateDataModel" in m:
                data = copy.deepcopy(m["updateDataModel"]["value"])
        for path, value in (fill or {}).items():
            node, keys = data, path.strip("/").split("/")
            for k in keys[:-1]:
                node = node.setdefault(k, {})
            node[keys[-1]] = value
        hits = [c for c in comps.values() if c["component"] == "Button" and comps[c["child"]].get("text") == label
                and all(c["action"]["event"]["context"].get(k) == v for k, v in (where or {}).items())]
        if len(hits) != 1:
            raise SystemExit(f"{file}: {len(hits)} buttons 「{label}」 on {surface}")
        button, = hits
        event = button["action"]["event"]
        args = {k: _resolve(v, data) for k, v in event["context"].items()}
        hh, mm = clock[11:13], clock[14:16]
        action = {"surfaceId": surface, "componentId": button["id"], "at": f"{clock[:10]}T{hh}:{mm}:00+08:00"}
        return event, args, action


def _resolve(value, data):
    if isinstance(value, dict) and set(value) == {"path"}:
        node = data
        for k in value["path"].strip("/").split("/"):
            node = node.get(k) if isinstance(node, dict) else None
        return node
    if isinstance(value, dict):                  # agent.open_page's args: a path in them is filled too
        return {k: _resolve(v, data) for k, v in value.items()}
    return value


# ---- the scenarios ---------------------------------------------------------------------------------------------
DAY1, DAY2, DAY3 = "2026-10-28 21:10:00", "2026-11-03 09:30:00", "2026-11-05 20:45:00"


def empty(r: Recorder) -> None:
    r.seed("没有记忆文件：还没有应用往记忆里写过东西（mcp 不替它建一个）")
    r.basics()


def guesses(r: Recorder) -> None:
    ime, mail = r.tool("luoke-ime"), r.tool("luoke-mail")
    t1 = ime.record("user", "statement", "本地大模型的量化到底掉多少点", topic="ime-commit", happened_at=DAY1, now=DAY1)
    t2 = ime.record("user", "statement", "周末去爬香山", topic="ime-commit", happened_at=DAY2, now=DAY2)
    m1 = mail.record("user", "statement", "王老师您好，论文初稿下周三前发您", topic="sent-mail", happened_at=DAY1, now=DAY1)
    m2 = mail.record("user", "statement", "答辩的时间我再和王老师确认", topic="sent-mail", happened_at=DAY3, now=DAY3)
    mail.close(), ime.close()
    with r.whole() as w:                       # what the memory draws is the memory's own (luoke-mem)
        a = w.propose("interest", "本地大模型", cites=[t1], why="打字里谈到", now=DAY1)
        b = w.propose("interest", "爬山", cites=[t2], why="打字里谈到", now=DAY2)
        w.conclude("fact", "在读研究生，导师是王老师", [m1, m2], topic="学业", why="发出的邮件里说到", now=DAY3)
        w.state("term", "螺壳", now=DAY2)
    r.seed("螺壳输入法记了两段打字（10月28日、11月3日），邮件助手记了两封发出的邮件（10月28日、11月5日）")
    r.seed("两条猜测：关注的话题「本地大模型」「爬山」，各凭一段打字（记忆还没把握，等用户定）")
    r.seed("记下的：从两封发出的邮件归纳的「在读研究生，导师是王老师」（没问就记下了），用户自己写的常用说法「螺壳」")
    r.basics()
    r.click("guesses", "对", "call-mem_note-confirm.json", "在「猜测」页上点「本地大模型」的「对」", "2026-11-06T10:05:00",
            where={"note": a})
    r.read("page/guesses", "read-page-guesses-after-confirm.json", "窗口重新读「猜测」", "2026-11-06T10:05:00")
    r.click("guesses", "不对", "call-mem_note-reject.json", "点「爬山」的「不对」", "2026-11-06T10:06:00", where={"note": b})
    r.read("page/guesses", "read-page-guesses-after-reject.json", "窗口重新读「猜测」", "2026-11-06T10:06:00")
    r.read("summary", "read-summary-after-reject.json", "概览：没有等确认的了", "2026-11-06T10:06:00")
    r.read("page/kept", "read-page-kept-after-reject.json", "「记下的」里多了「本地大模型」", "2026-11-06T10:06:00")


def asks(r: Recorder) -> None:
    ime, mail = r.tool("luoke-ime"), r.tool("luoke-mail")
    t1 = ime.record("user", "statement", "本地大模型的量化到底掉多少点", topic="ime-commit", happened_at=DAY1, now=DAY1)
    t2 = ime.record("user", "statement", "下午和导师过一下开题", topic="ime-commit", happened_at=DAY2, now=DAY2)
    t3 = ime.record("user", "statement", "这周末又要去爬香山", topic="ime-commit", happened_at=DAY3, now=DAY3)
    h = mail.record("user", "receipt", "亲手归档：某商城 · 促销", topic="mail-acted", happened_at=DAY3, now=DAY3,
                    data={"sender": "news@shop.example", "category": "promotion", "action": "archive"})
    mail.close(), ime.close()
    expires = "2026-11-20 10:00:00"
    with r.whole() as w:
        a = w.propose("interest", "本地大模型", cites=[t1], why="打字里谈到", now=DAY1)
        b = w.propose("fact", "在读博士", cites=[t2], why="打字里谈到导师、开题", now=DAY2)
        c = w.propose("interest", "爬山", cites=[t3], why="打字里谈到", now=DAY3)
        habit = w.propose("preference", "某商城的促销邮件归档", cites=[h], why="你亲手归档过",
                          data={"account": "me@example.com", "sender": "news@shop.example", "category": "promotion",
                                "action": "archive"}, now=DAY3)
        q = {}
        for nid, why in ((a, "这几天打字常谈到「本地大模型」。确认后，邮件助手挑订阅精选时会优先这个话题。"),
                         (b, "打字里说到导师和开题，记忆不确定是不是在读博士。确认后，邮件助手起草回复时会知道。"),
                         (c, "打字里谈到爬香山，只有一天。确认后，邮件助手挑订阅精选时会优先这个话题。")):
            q[nid] = w.ask("question", f"「{w.note(nid)['text']}」，对吗？", why, about_note=nid,
                           about_kind=w.note(nid)["kind"], key=f"note:{nid}", rank=3, expires_at=expires,
                           answer={"type": "choice", "options": ["对", "不对", "以前是，现在不是", "以后再说"]}, now=DAY3)
        s = w.ask("suggestion", "以后某商城的促销邮件都归档？", "这个月你亲手归档了 6 封某商城的促销。",
                  evidence="亲手归档 6 封", about_note=habit, about_kind="preference", rank=2, expires_at=expires,
                  action={"tool": "luoke-mail", "capability": "habit", "params": {"sender": "news@shop.example"}},
                  answer={"type": "yes_no"}, now=DAY3)
        o = w.ask("question", "你的论文主要是哪个方向？", "邮件里常提到论文，知道方向以后挑精选更准。",
                  answer={"type": "choice", "options": ["机器学习", "系统", "别的"]}, rank=1, expires_at=expires, now=DAY3)
    r.seed("螺壳输入法记了三段打字，邮件助手记了一次亲手归档某商城的促销邮件")
    r.seed("三条猜测各有一个问题：「本地大模型」「在读博士」「爬山」；处理习惯「某商城的促销邮件归档」有一条建议；"
           "另有一个记忆自己的、带选项的问题（论文方向）。都在 11月5日 20:45 提出，11月20日过期")
    r.basics()
    r.click(f"ask-{q[a]}", "对", "call-mem_reply-yes.json", "在「本地大模型」的卡片上点「对」", "2026-11-06T10:05:00")
    r.click(f"ask-{q[b]}", "按我改的", "call-mem_reply-revise-refused.json",
            "「在读博士」的卡片上，改成的内容里带了验证码，点「按我改的」：记忆不收，卡片留着", "2026-11-06T10:06:00",
            fill={"/fields/revise": "在读博士，验证码 834921"})
    r.click(f"ask-{q[b]}", "按我改的", "call-mem_reply-revise.json", "改掉验证码，再点「按我改的」", "2026-11-06T10:07:00",
            fill={"/fields/revise": "在读硕士，明年毕业"})
    r.click(f"ask-{q[c]}", "以后再说", "call-mem_reply-later.json", "「爬山」的卡片上点「以后再说」", "2026-11-06T10:08:00")
    r.click(f"ask-{s}", "好", "call-mem_reply-useful.json", "处理习惯的建议上点「好」", "2026-11-06T10:09:00")
    r.click(f"ask-{o}", "交回", "call-mem_reply-answer.json", "论文方向选「系统」，点「交回」", "2026-11-06T10:10:00",
            fill={"/choices/reply": ["系统"]})
    r.read(OUTBOX, "read-outbox-after.json", "再读 outbox：都答完了", "2026-11-06T10:11:00")
    r.read("summary", "read-summary-after.json", "概览", "2026-11-06T10:11:00")
    r.read("page/kept", "read-page-kept-after.json", "「记下的」：答过的那几条", "2026-11-06T10:11:00")


def archive(r: Recorder) -> None:
    ime, mail = r.tool("luoke-ime"), r.tool("luoke-mail")
    t1 = ime.record("user", "statement", "本地大模型的量化到底掉多少点", topic="ime-commit", happened_at=DAY1, now=DAY1)
    t2 = ime.record("user", "statement", "这周末又要去爬香山", topic="ime-commit", happened_at=DAY2, now=DAY2)
    h = mail.record("user", "receipt", "亲手归档：某商城 · 促销", topic="mail-acted", happened_at=DAY3, now=DAY3,
                    data={"sender": "news@shop.example", "category": "promotion", "action": "archive"})
    mail.close(), ime.close()
    expires = "2026-11-19 20:45:00"
    with r.whole() as w:
        a = w.propose("interest", "本地大模型", cites=[t1], why="打字里谈到", now=DAY1)
        c = w.propose("interest", "爬山", cites=[t2], why="打字里谈到", now=DAY2)
        habit = w.propose("preference", "某商城的促销邮件归档", cites=[h], why="你亲手归档过",
                          data={"account": "me@example.com", "sender": "news@shop.example", "category": "promotion",
                                "action": "archive"}, now=DAY3)
        q = {}
        for nid, why in ((a, "这几天打字常谈到「本地大模型」。确认后，邮件助手挑订阅精选时会优先这个话题。"),
                         (c, "打字里谈到爬香山，只有一天。确认后，邮件助手挑订阅精选时会优先这个话题。")):
            q[nid] = w.ask("question", f"「{w.note(nid)['text']}」，对吗？", why, about_note=nid,
                           about_kind=w.note(nid)["kind"], key=f"note:{nid}", rank=3, expires_at=expires,
                           answer={"type": "choice", "options": ["对", "不对", "以前是，现在不是", "以后再说"]}, now=DAY3)
        s = w.ask("suggestion", "以后某商城的促销邮件都归档？", "这个月你亲手归档了 6 封某商城的促销。",
                  evidence="亲手归档 6 封", about_note=habit, about_kind="preference", rank=2, expires_at=expires,
                  action={"tool": "luoke-mail", "capability": "habit", "params": {"sender": "news@shop.example"}},
                  answer={"type": "yes_no"}, now=DAY3)
    r.seed("螺壳输入法记了两段打字，邮件助手记了一次亲手归档某商城的促销邮件")
    r.seed("两条猜测各有一个问题（「本地大模型」「爬山」），处理习惯「某商城的促销邮件归档」有一条建议；"
           "都在 11月5日 20:45 提出，11月19日 20:45 过期")
    r.basics()
    r.click(f"ask-{q[c]}", "归档", "call-mem_reply-archive.json", "「爬山」的卡片上点「归档」：不答，收起来",
            "2026-11-06T10:05:00")
    r.read("page/asks", "read-page-asks-after-card.json", "打开应用页的「想问的」：两件还在问，一件已归档",
           "2026-11-06T10:05:00")
    r.click("asks", "全部归档（2 件）", "call-mem_archive-all.json", "点「全部归档（2 件）」", "2026-11-06T10:06:00")
    r.read(OUTBOX, "read-outbox-after-archive.json", "再读 outbox：空了", "2026-11-06T10:06:00")
    r.read("page/asks", "read-page-asks-after-all.json", "窗口重新读「想问的」：三件都在「已归档」里", "2026-11-06T10:06:00")
    r.read("summary", "read-summary-after-archive.json", "概览：猜测照旧等你确认", "2026-11-06T10:06:00")
    r.click("asks", "放回", "call-mem_archive-back.json", "过了几天，在「已归档」里把「本地大模型」放回", "2026-11-09T09:00:00",
            where={"asks": [q[a]]})
    r.read(OUTBOX, "read-outbox-after-back.json", "再读 outbox：它回来了，编号是新的，还剩归档时的那些天", "2026-11-09T09:00:00")
    r.read("page/asks", "read-page-asks-after-back.json", "窗口重新读「想问的」", "2026-11-09T09:00:00")


def sources(r: Recorder) -> None:
    mail, ime, scan = r.tool("luoke-mail"), r.tool("luoke-ime"), r.tool("luoke-scan")
    for i, (day, text) in enumerate((("2026-10-31 09:00:00", "王老师您好，论文初稿下周三前发您"),
                                     ("2026-11-03 09:30:00", "答辩的时间我再和王老师确认"),
                                     ("2026-11-05 20:45:00", "开题报告改好了，附件请查收"))):
        mail.record("user", "statement", text, topic="sent-mail", happened_at=day, now=day)
    for day, text in (("2026-11-02 10:00:00", "本地大模型的量化"), ("2026-11-04 15:20:00", "周末去爬香山")):
        ime.record("user", "statement", text, topic="ime-commit", happened_at=day, now=day)
    scan.record("user", "receipt", "清掉了 pip 的缓存（62.9 MB）", topic="scan-cleaned", happened_at="2026-11-05 21:00:00",
                now="2026-11-05 21:00:00")
    mail.close(), ime.close(), scan.close()
    with r.whole() as w:
        w.state("fact", "在读研究生", now="2026-11-01 08:00:00")
    r.seed("邮件助手记了三封发出的邮件，螺壳输入法两段打字，螺壳扫描一次清理；用户自己写了一条「在读研究生」")
    r.basics()
    r.click("sources", "忘掉螺壳扫描写的", "call-mem_forget_tool-unsure.json",
            "没勾「我知道删了找不回来」就点「忘掉螺壳扫描写的」：不删", "2026-11-06T10:05:00")
    r.click("sources", "忘掉螺壳扫描写的", "call-mem_forget_tool.json", "勾上再点", "2026-11-06T10:06:00",
            fill={"/checks/sure": True})
    r.read("page/sources", "read-page-sources-after-forget.json", "窗口重新读「各应用写的」", "2026-11-06T10:06:00")
    r.read("page/overview", "read-page-overview-after-forget.json", "概览页", "2026-11-06T10:06:00")
    r.click("sources", "清空整份记忆", "call-mem_forget_all-wrong-word.json", "输入框里写的不是「清空」就点：不删",
            "2026-11-06T10:07:00", fill={"/fields/clear": "清除"})


def people(r: Recorder) -> None:
    mail = r.tool("luoke-mail")
    def sent(topic, text, days):
        cites = [mail.record("user", "statement", text, topic="sent-mail", ref=f"m{i}#{topic}", happened_at=d, now=d,
                             data={"subject": topic, "sender": "self", "by": "user"}) for i, d in enumerate(days)]
        mail.conclude("fact", text, cites, topic=topic, why=f"{len(days)} 封你发出的邮件里提到", now=days[-1])
    sent("同事:王磊", "同事：王磊（wanglei@corp.example）", (DAY1, DAY3))
    sent("合作方:Wang Lei", "合作方：Wang Lei（wanglei@corp.example）", (DAY1, DAY3))
    sent("上级:Mira", "上级：Mira", (DAY3,))
    subjects = {"2026-09": ["主控的内存预算", "周会纪要"], "2026-10": ["再看一下主控的启动", "论文初稿"]}
    for addr, name, month, count, day in (("wanglei@corp.example", "Lei Wang", "2026-09", 6, "2026-09-29 18:00:00"),
                                          ("wanglei@corp.example", "Lei Wang", "2026-10", 9, "2026-10-30 18:00:00"),
                                          ("linxiao@corp.example", "林晓", "2026-09", 2, "2026-09-18 10:00:00"),
                                          ("linxiao@corp.example", "林晓", "2026-10", 3, "2026-10-21 10:00:00")):
        mail.record("user", "activity", f"写信给 {name} <{addr}>：{month} 共 {count} 封", topic="mail-contact",
                    ref=f"{addr}@{month}", happened_at=day, now=day,
                    data={"name": name, "month": month, "count": count, "to": count, "cc": 0, "account": "me@example.org",
                          "sender": addr, "by": "user", **({"subjects": subjects[month]} if name == "Lei Wang" else {})})
    mail.close()
    with r.whole() as w:                       # what the memory does when it ruminates: gather, then the names
        w.state("term", "主控", now=DAY2)
        learn._people(w, "2026-11-05 21:00:00")
        lin = next(e["id"] for e in w.entities() if e["name"] == "林晓")
    r.seed("邮件助手从用户发出的邮件里记下三条关于别人的事：「同事：王磊（wanglei@corp.example）」「合作方：Wang Lei"
           "（同一个地址）」两条各凭两封信（10月28日、11月5日），「上级：Mira」只凭一封")
    r.seed("记忆反刍时把同一个地址的两条并成一个人「王磊」（比较确定，他的名字成了常用说法，给语音当热词），"
           "Mira 只有一封信，是猜测")
    r.seed("邮件助手还记了用户每月写信给谁（mail-contact）：王磊 9、10 月共 15 封，林晓 9、10 月共 5 封；"
           "林晓只出现在写信记录里，写过两个月，也算一个人；写给王磊的信的标题里两次提到用户的常用说法「主控」")
    r.basics()
    r.click("people", "忘掉", "call-mem_person-forget-unsure.json", "没勾「我知道删了找不回来」就点林晓的「忘掉」：不删",
            "2026-11-06T10:05:00", where={"person": lin})
    r.click("people", "忘掉", "call-mem_person-forget.json", "勾上再点", "2026-11-06T10:06:00", where={"person": lin},
            fill={"/checks/sure": True})
    r.read("page/people", "read-page-people-after-forget.json", "窗口重新读「人」", "2026-11-06T10:06:00")


def window(r: Recorder) -> None:
    ime, mail = r.tool("luoke-ime"), r.tool("luoke-mail")
    days = ["2026-10-27 21:10:00", "2026-10-30 09:30:00", "2026-11-02 20:45:00", "2026-11-04 08:15:00", "2026-11-05 20:45:00"]
    typed = [ime.record("user", "statement", text, topic="ime-commit", happened_at=at, now=at) for at, text in zip(days, (
        "本地大模型的量化到底掉多少点", "看了一篇讲大模型蒸馏的文章", "电商促销和物流的广告太多了", "下午去系里交材料",
        "周末去爬香山"))]
    sent = [mail.record("user", "statement", text, topic="sent-mail", happened_at=at, now=at,
                        data={"subject": subject, "by": "user"}) for at, text, subject in zip(days, (
        "王老师您好，论文初稿下周三前发您", "信用卡账单的问题我再打电话问", "会员卡续费的事下周去书店办",
        "答辩的时间我再和王老师确认", "搬到北京以后还没换驾照地址"), ("论文初稿", "账单", "会员", "答辩", "驾照"))]
    ime.close()
    with r.whole() as w:
        a = w.propose("interest", "本地大模型", cites=typed[:2], why="打字里谈到", now=days[1])
        w.propose("interest", "电商促销与物流广告", cites=[typed[2]], why="打字里谈到", now=days[2])
        w.propose("fact", "学校：某大学", cites=[typed[3]], topic="学校", why="打字里谈到系里", now=days[3])
        bank = w.propose("fact", "某银行的信用卡", cites=[sent[1]], topic="机构:某银行", why="发出的邮件里说到", now=days[1])
        w.propose("fact", "某书店的会员", cites=[sent[2]], topic="机构:某书店", why="发出的邮件里说到", now=days[2])
        for i, topic in enumerate(("机器学习", "系统", "编译器", "数据库", "分布式存储", "操作系统", "网络安全", "计算机视觉",
                                   "语音识别", "推荐系统", "强化学习", "知识图谱", "图形学", "嵌入式", "量子计算", "隐私计算")):
            w.state("interest", topic, now=f"2026-10-{10 + i:02d} 09:00:00")
    hangzhou = mail.conclude("fact", "住在杭州", sent[:1], topic="城市", why="发出的邮件里说到", now="2026-03-01 09:00:00")
    moved = mail.record("user", "statement", "我在北京这边住下了，地址回头发你", topic="sent-mail", happened_at=days[4], now=days[4],
                        data={"subject": "新地址", "by": "user"})
    beijing = mail.conclude("fact", "住在北京", [sent[4], moved], topic="城市", why="发出的邮件里说到", now=days[4])
    mail.conclude("fact", "在读研究生，导师是王老师", [sent[0], sent[3]], topic="学业", why="发出的邮件里说到", now=days[3])
    school = mail.conclude("fact", "学校：某大学计算机系", [sent[0], sent[3]], topic="学校", why="发出的邮件里说到",
                           now=days[4])          # in effect on the same topic: the guess 学校：某大学 is folded into it
    for i, d in enumerate(("2026-10-28 18:00:00", "2026-11-03 18:00:00")):
        for topic, text in (("同事:王磊", "同事：王磊（wanglei@corp.example）"), ("合作方:Wang Lei", "合作方：Wang Lei（wanglei@corp.example）")):
            c = mail.record("user", "statement", text, topic="sent-mail", ref=f"p{i}#{topic}", happened_at=d, now=d,
                            data={"subject": topic, "sender": "self", "by": "user"})
            mail.conclude("fact", text, [c], topic=topic, why="你发出的邮件里提到", now=d)
    for addr, name, month, count, day in (("wanglei@corp.example", "Lei Wang", "2026-09", 6, "2026-09-29 18:00:00"),
                                          ("wanglei@corp.example", "Lei Wang", "2026-10", 9, "2026-10-30 18:00:00"),
                                          ("linxiao@corp.example", "林晓", "2026-09", 2, "2026-09-18 10:00:00"),
                                          ("linxiao@corp.example", "林晓", "2026-10", 3, "2026-10-21 10:00:00")):
        mail.record("user", "activity", f"写信给 {name} <{addr}>：{month} 共 {count} 封", topic="mail-contact",
                    ref=f"{addr}@{month}", happened_at=day, now=day,
                    data={"name": name, "month": month, "count": count, "to": count, "cc": 0, "account": "me@example.org",
                          "sender": addr, "by": "user"})
    mail.close()
    with r.whole() as w:
        w.was(hangzhou, now="2026-11-01 09:00:00")          # the user said: 以前是，现在不是
        w.confirm(beijing, now="2026-11-05 22:00:00")       # ... and that this is so
        w.state("taste", "大模型推理优化", now="2026-11-02 09:00:00")   # what the digest goes by
        learn._people(w, "2026-11-05 21:00:00")
        q = w.ask("question", "「本地大模型」，对吗？", "这几天打字常谈到「本地大模型」。确认后，邮件助手挑订阅精选时会优先这个话题。",
                  about_note=a, about_kind="interest", key=f"note:{a}", rank=3, expires_at="2026-11-20 10:00:00",
                  answer={"type": "choice", "options": ["对", "不对", "以前是，现在不是", "以后再说"]}, now=days[4])
        wang = next(e["id"] for e in w.entities() if e["name"] == "王磊")
        lin = next(e["id"] for e in w.entities() if e["name"] == "林晓")
    r.seed("螺壳输入法记了五段打字、邮件助手记了五封发出的邮件（10月27日到11月5日），还有关于王磊的四封、每月写信给谁的记录")
    r.seed("猜测：关注的话题「本地大模型」「电商促销与物流广告」，关于你的「某银行的信用卡」「某书店的会员」（同属「机构」这一类）")
    r.seed("记下的：用户自己写的 16 个关注的话题；没问就记下的「在读研究生，导师是王老师」「学校：某大学计算机系」"
           "（打字里猜的「学校：某大学」并进了它）、用户确认过的「住在北京」；「住在杭州」用户说过以前是、现在不是；"
           "订阅精选的口味「大模型推理优化」")
    r.seed("人：「王磊」（两种叫法并成的一个人）、「林晓」；记忆想问「本地大模型」对不对")
    r.basics()
    t = iter(f"2026-11-06T10:{m:02d}:00" for m in range(1, 60))
    r.click(f"ask-{q}", "在螺壳记忆里看", "read-page-item-from-card.json", "「今天」里记忆的卡片上点「在螺壳记忆里看」：窗口换到记忆的「一条理解」",
            next(t))
    r.click("kept", "关注的话题 16", "read-page-kept-interest.json", "「记下的」上点「关注的话题 16」", next(t))
    r.click("kept", "下一页", "read-page-kept-interest-2.json", "点「下一页」", next(t))
    r.click("kept", "搜索", "read-page-kept-search.json", "搜索框里写「计算」，点「搜索」", next(t), fill={"/fields/q": "计算"})
    r.read("page/guesses", "read-page-guesses-again.json", "打开「猜测」", next(t))
    r.click("guesses", "看依据", "read-page-item-guess.json", "「本地大模型」的「看依据」", next(t),
            where={"args": {"id": str(a)}})
    at = next(t)
    r.click("item", "按我改的", "call-mem_note-revise-refused.json", "改写成的话里带了验证码，点「按我改的」：记忆不收，页上的字留着", at,
            fill={"/fields/revise": "本地大模型，验证码 834921"})
    at = next(t)
    r.click("item", "按我改的", "call-mem_note-revise.json", "改成「本地部署的大模型」，再点", at,
            fill={"/fields/revise": "本地部署的大模型"})
    r.read(page_uri("item", {"id": str(a)}), "read-page-item-after-revise.json", "窗口重新读这一页：已经改成了新的说法", at)
    r.click("item", "看改好的", "read-page-item-revised.json", "点「看改好的」", next(t))
    r.read(page_uri("kept", {"kind": "fact"}), "read-page-kept-fact.json", "「记下的」上点「关于你」", next(t))
    r.click("kept", "看依据", "read-page-item-merged.json", "「学校：某大学计算机系」的「看依据」：下面有并进来的说法", next(t),
            where={"args": {"id": str(school)}})
    at = next(t)
    r.click("item", "拆出来", "call-mem_note-split.json", "「学校：某大学」不是同一件事，点「拆出来」", at)
    r.read(page_uri("item", {"id": str(school)}), "read-page-item-after-split.json", "窗口重新读这一页", at)
    r.click("guesses", "看依据", "read-page-item-family.json", "「某银行的信用卡」的「看依据」", next(t),
            where={"args": {"id": str(bank)}})
    at = next(t)
    r.click("item", "这一类都不要（2 条）", "call-mem_note-reject_family.json", "点「这一类都不要（2 条）」", at)
    r.read(page_uri("item", {"id": str(bank)}), "read-page-item-after-family.json", "窗口重新读这一页", at)
    r.click("kept", "以前的事 1", "read-page-kept-past.json", "「记下的」上点「以前的事 1」", next(t))
    at = next(t)
    r.click("kept", "现在还是", "call-mem_note-confirm-past.json", "「住在杭州」点「现在还是」", at)
    r.read(page_uri("kept", {"view": "past"}), "read-page-kept-past-after.json", "窗口重新读这一页", at)
    r.read(page_uri("kept", {"kind": "fact"}), "read-page-kept-fact-alike.json",
           "再看「关于你」：「住在杭州」「住在北京」排在一起，各写「可能和上下 1 条是同一件」", next(t))
    r.click("kept", "最近记下的", "read-page-kept-recent.json", "点「最近记下的」", next(t))
    r.click("kept", "精选的口味 1", "read-page-kept-taste.json", "点「精选的口味 1」：不算在「全部」里", next(t))
    r.click("people", "详细", "read-page-people-wang.json", "「人」上王磊那一行的「详细」", next(t),
            where={"args": {"id": str(wang)}})
    at = next(t)
    r.click("people", "改名", "call-mem_person-rename.json", "名字改成「磊哥」，点「改名」", at, fill={"/fields/name": "磊哥"})
    r.read(page_uri("people", {"id": str(wang)}), "read-page-people-after-rename.json", "窗口重新读这一页", at)
    at = next(t)
    r.click("people", "并成一个", "call-mem_person-merge-unchosen.json", "没选人就点「并成一个」：不并", at)
    at = next(t)
    r.click("people", "并成一个", "call-mem_person-merge.json", "选「林晓」再点：林晓并进来", at,
            fill={"/choices/other": [str(lin)]})
    r.read(page_uri("people", {"id": str(wang)}), "read-page-people-after-merge.json", "窗口重新读这一页", at)
    at = next(t)
    r.click("people", "不是这个人", "call-mem_person-split-unsure.json",
            "并错了：林晓的地址不是他，没勾「确定不是同一个人」就点「linxiao@corp.example」的「不是这个人」：不拆",
            at, where={"alias": "linxiao@corp.example"})
    r.click("people", "不是这个人", "call-mem_person-split.json", "勾上「确定不是同一个人」再点", at,
            where={"alias": "linxiao@corp.example"}, fill={"/checks/apart": True})
    r.read(page_uri("people", {"id": str(wang)}), "read-page-people-after-split.json", "窗口重新读这一页", at)
    r.read("page/sources", "read-page-sources-again.json", "打开「各应用写的」", next(t))
    r.click("sources", "看每天记了什么", "read-page-sources-mail.json", "邮件助手那一行的「看每天记了什么」：最近有记录的那天",
            next(t), where={"args": {"tool": "luoke-mail"}})
    r.click("sources", "10月30日 2 条", "read-page-sources-mail-day.json", "点「10月30日 2 条」", next(t))
    r.read("page/sources", "read-page-sources-third.json", "回到「各应用写的」", next(t))
    r.click("sources", "忘掉螺壳输入法写的…", "read-page-sources-forget-ime.json",
            "输入法那一行的「忘掉螺壳输入法写的…」：先说会删多少", next(t))
    at = next(t)
    r.click("sources", "忘掉螺壳输入法写的", "call-mem_forget_tool-ime.json", "勾上「我知道删了找不回来」，点「忘掉螺壳输入法写的」",
            at, fill={"/checks/sure": True})
    r.read(page_uri("sources", {"tool": "luoke-ime", "forget": "1"}), "read-page-sources-forget-ime-after.json",
           "窗口重新读这一页：输入法已经没有写在记忆里的了", at)


SCENARIOS = [
    ("empty", "刚装好，记忆是空的", "刚装好螺壳，还没有应用往记忆里写过东西：记忆文件还不存在。", empty,
     "侧栏「螺壳记忆」不带计数；六页都只有标题和一句「还没有……」；「今天」里没有记忆的卡片。"),
    ("guesses", "有几条等确认的猜测", "用了一个多星期，记忆从打字里猜了两个关注的话题，还没问；从发出的邮件里没问就记下了一条关于用户的事。"
     "用户打开应用页，在「猜测」页上一条点「对」、一条点「不对」。", guesses,
     "侧栏计数 2；「猜测」页两条，各有「对」「不对」；点完以后「猜测」空了，「本地大模型」到了「记下的」，计数没了。"),
    ("asks", "记忆想问的事和建议", "记忆在空闲时想好了要问的（每天最多几个，记忆定）：三条猜测各一个问题、一条处理习惯的建议、"
     "一个自己想知道的带选项的问题。agent 把它们放进「今天」，用户一张张答。", asks,
     "「今天」里五张记忆的卡片：三张「记忆想问你」（输入框、对 / 不对 / 以前是，现在不是 / 按我改的 / 以后再说 / 在螺壳记忆里看）、"
     "一张「记忆有个建议」（好 / 不用 / 别再提 / 在螺壳记忆里看）、一张带选项的问题（选一个、交回 / 以后再说）。"
     "带验证码的改法被拒时卡片留着、上面一句话；其余答完换成一句话的结果。"),
    ("archive", "把记忆想问的归档", "记忆想问的事和建议在「今天」里攒了好几件，用户现在不想答：一张卡片上点「归档」，"
     "再到应用页的「想问的」里点「全部归档」。过了几天，又把其中一件放回去。", archive,
     "每张记忆的卡片最后都有一个不带边框的「归档」；点了换成一句话的结果。「想问的」页上面是还在问的（每件一个「归档」，"
     "两件以上有「全部归档（N 件）」），下面是「已归档 N 件」（每件一个「放回」）。全部归档以后「今天」里没有记忆的卡片了，"
     "侧栏计数照旧是等确认的猜测。放回的那件以新的编号回到「今天」。"),
    ("sources", "几个应用写过记忆", "邮件助手、输入法、扫描都往记忆里写过东西。用户在「各应用写的」页上忘掉扫描写的，"
     "又想清空整份记忆但输错了字。", sources,
     "「各应用写的」：三个应用各一行和「忘掉…写的」按钮，上面一个「我知道删了找不回来」的勾选框；底下清空整份记忆的输入框和按钮。"
     "忘掉扫描以后它那一行没了。"),
    ("people", "记忆认出的人", "用户发出的邮件里写到几个人：同一个地址写过两种叫法，记忆把它们并成一个人；"
     "另一个人只出现在一封信里；还有一个人只在每月的写信记录里。用户打开应用页的「人」，忘掉其中一个。", people,
     "「人」页三个人：「王磊」（同事、合作方 · 也叫 Wang Lei、wanglei@corp.example · 最近一次 2026年10月，2 个月共 15 封 · 常谈 主控）、"
     "「Mira」（上级 · 猜测）、「林晓」（最近一次 2026年10月，2 个月共 5 封）；每人一行「不是一个人」「忘掉」，"
     "上面一个「我知道删了找不回来」的勾选框。改名、并成一个、拆开在整份记忆里做。忘掉林晓以后那一行没了。"),
    ("window", "记忆的事都在窗口里做", "螺壳的核心认页带参数（`pageArgs`）：记忆网页上能做的，都在主窗口记忆的页上做。"
     "用户从「今天」的卡片跳到那一条，在「记下的」里按类看、翻页、搜索，看一条的全部依据、改写、拆出并进来的说法、"
     "说「这一类都不要」，把以前的事说成现在还是，看订阅精选的口味，给人改名、拆开、并成一个，看邮件助手每天记了什么，"
     "先看会删多少再忘掉输入法写的。", window,
     "页上的按钮多了「看依据」「详细」「看每天记了什么」、按类的一排、搜索框和「上一页」「下一页」（都是 `agent.open_page`，"
     "带 `args`），没有「打开整份记忆」，卡片上的「在螺壳记忆里看」跳到「一条理解」。同一话题的事实排在一起，写「可能和上下 N 条是同一件」；"
     "以前的事写「大约 N 年」；「各应用写的」上「忘掉…写的…」先到一页说会删多少，勾上再点。每次点完，窗口带着同样的参数重新读那一页。"),
]


# ---- writing it down --------------------------------------------------------------------------------------------
def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def _texts(messages: list) -> list:
    out = []
    for m in messages:
        comps = {c["id"]: c for c in (m.get("updateComponents") or {}).get("components", [])}
        for c in comps.values():
            if c["component"] == "Text" and not any(b.get("child") == c["id"] for b in comps.values()):
                out.append(("**" + c["text"] + "**") if c.get("variant") == "h4" else c["text"])
            elif c["component"] == "Button":
                out.append(f"按钮「{comps[c['child']]['text']}」→ `{c['action']['event']['name']}`")
            elif c["component"] in ("CheckBox", "TextField", "ChoicePicker"):
                out.append(f"{c['component']}「{c['label']}」")
    return out


def describe(sid: str, title: str, files: dict, scenario: dict) -> str:
    lines = [f"## `{sid}`：{title}", "", scenario["situation"], "",
             "**怎么造的**：" + "；".join(scenario["produced"]["seed"]) + "。", "", "**记忆报的**", ""]
    summary = files["read-summary.json"]["reply"]["result"]["contents"][0]["text"]
    lines.append(f"- 概览（`summary`）：count {summary['count']}，「{summary['text']}」")
    items = files["read-outbox.json"]["reply"]["result"]["contents"][0]["text"]["items"]
    lines.append(f"- outbox：{len(items)} 件")
    for it in items:
        lines.append(f"  - `{it['id']}`：`{it['kind']}`、`{it['urgency']}`，「{it['title']}」")
    for pid in ("overview", "asks", "guesses", "kept", "sources"):
        texts = _texts(files[f"read-page-{pid}.json"]["reply"]["result"]["contents"][0]["text"])
        lines.append(f"- `page/{pid}`：" + "；".join(texts[:12]) + ("……" if len(texts) > 12 else ""))
    calls = [(f, v) for f, v in files.items() if f.startswith("call-")]
    if calls:
        lines += ["", "**点了以后**", ""]
        for f, v in calls:
            res = v["reply"]["result"]
            code = (res.get("structuredContent") or {}).get("code")
            done = (res.get("structuredContent") or {}).get("done")
            lines.append(f"- `{f}`：「{res['content'][0]['text']}」" + (f"（`isError`，`{code}`）" if res.get("isError") else
                                                                      "（`done`）" if done else ""))
    lines += ["", f"**窗口上**：{scenario['window']}", ""]
    return "\n".join(lines)


HEADER = """# 给 agent 的场景样例

螺壳记忆（luoke-mem）对 agent 那一路（工具协议版本 1：outbox、A2UI 卡片、基础页）在几种用户处境下**真实**的答复。
都是 `scripts/record_agent_fixtures.py` 在临时目录里造一份假记忆、跑真的 `python3 -m luoke_mem mcp` 录的，不是手写的：
agent 拿它们当样例数据和测试的输入，就是两边之间的接口说明。代码改了 agent 看到的东西，`--check` 就不过，
要重录、提交，并且在 PR 里说清 agent 那边要不要跟着改。

一个请求起一次 `python3 -m luoke_mem --path <假记忆> mcp --clock <时间>`：标准输入一条 JSON-RPC，标准输出是答复。
螺壳起的是同一个命令（清单 `commands.mcp`：`-m luoke_mem --path {memory} mcp`，不带 `--clock`）。假记忆经 luoke_mem 自己的
接口写进去（`record`、`propose`、`conclude`、`state`、`ask`，时间都写死），不连模型。

**本文件也是录的时候生成的**，不要手改；要改说明，改 `scripts/record_agent_fixtures.py`。

## 重录、核对

```bash
python3 scripts/record_agent_fixtures.py            # 重录，写进 fixtures/agent/
python3 scripts/record_agent_fixtures.py --check    # 重录进临时目录和这里比，不一样就列出差别、退出码 1（tests/test_fixtures.py 也跑它）
python3 scripts/record_agent_fixtures.py --only asks --keep   # 只录一个场景，留下假记忆看看
```

## 每个场景里有什么

| 文件 | 请求 |
|---|---|
| `manifest.json` | 配件清单 `packaging/accessory.json`（0.35 起带 `capabilities`） |
| `scenario.json` | 这个场景：处境、假记忆怎么造的、时钟、时区、每一步、窗口上应该是什么样 |
| `server-discover.json` | `server/discover` |
| `tools-list.json` | `tools/list`（`annotations.readOnlyHint`；`mem_open` 带 `_meta.ai.luoke/where: mac`） |
| `resources-list.json` | `resources/list` |
| `read-outbox*.json` | `resources/read` `luoke://luoke-mem/outbox`（`outbox` 也认） |
| `read-summary*.json` | `resources/read` `summary` |
| `read-page-<页>*.json` | `resources/read` `page/overview`、`page/asks`、`page/guesses`、`page/kept`、`page/people`、`page/sources`、`page/item`；`window` 场景里还有带参数的 `page/<页>?<键>=<值>` |
| `call-<工具>*.json` | `tools/call`：卡片、页上的点按（带 `ai.luoke/user-action`） |

带 `-after…` 的是点完以后再读的。每个文件是 `{"request": …, "reply": …}`：`request` 是 agent 发的那条 JSON-RPC
（`_meta` 里照 agent 带协议版本、`clientInfo`、`clientCapabilities`，点按的再带 `ai.luoke/user-action`），`reply` 是记忆的答复。
JSON 按键排序、缩进两格。

**和线上不一样的地方**（重放时要换回去）：

- `resources/read` 的 `contents[0].text` 在线上是一段 JSON **文字**（`mimeType: application/json`），这里解开成了 JSON 值；
  重放时 `json.dumps` 回去。
- 版本号写成 `$VERSION`：清单的 `version`、`server/discover` 的 `serverInfo.version`，免得每次升版都重录。
- `manifest.json` 就是 `packaging/accessory.json`（0.35 起带 `capabilities`，`transport: "stdio"`）：螺壳本体照清单
  `commands.mcp` 起记忆。本体还不会起记忆的螺壳上，窗口会说记忆没在运行。
- 别的没换：记忆的编号是数据库里的顺序号，同一个场景里前后对得上（outbox 的 `ask/3` 就是点按时发的 `ask: 3`）；答复里没有路径。
- 时钟停在各步的 `clock`（本机时间，时区 Asia/Shanghai）。卡片、页上的「11月5日」按它写；`created`、`expires` 是不带时区的本机时间
  （工具协议 §3：不带时区的按本机时间）。

## 重放时要知道的

- agent 要问的：`tools/list`、`luoke://luoke-mem/outbox`、`summary`；打开应用页时读 `page/<页>`。
- 会改动东西的（`mem_reply`、`mem_note`、`mem_forget_tool`、`mem_forget_all`、`mem_person`、`mem_archive`，清单 `actions` 里的六个）只认带
  `ai.luoke/user-action` 的调用，没带的答 `isError: true`、`structuredContent.code: "needs_user_action"`。
  `mem_open`、`outbox_ack` 是只读的。
- 卡片上的点按（`mem_reply`）答 `content[0].text` 一句话、`structuredContent.card` 是**更新原卡片**的消息（没有 `createSurface`，
  组件编号带 `end-` 前缀）、`done: true`，记忆已经把这件从 outbox 撤下。改成的内容带密码、验证码、证件号码时答 `isError`、
  `code: "invalid"`，不带 `done`：卡片留着让用户改。问题在别处答过了，答「这条已经变了……」，也是 `done`。
  每张卡片最后一个不带边框的「归档」（`choice: "archive"`）：不算回答，这件从 outbox 撤下，记忆不会自己再问，在「想问的」页上能放回。
- 页上的点按（`mem_note`、`mem_forget_tool`、`mem_forget_all`、`mem_person`、`mem_archive`）只答一句话，窗口重新读那一页。
  `mem_archive` 的 `asks` 是页上列出来的那几件（「全部归档」只收它画页时列出的，不收之后新来的）；放回的那件以**新的编号**
  回到 outbox（卡片上归档的那件 agent 已经当成答完了，同一个编号不会再给用户看）。
  `mem_note` 的「忘掉」和 `mem_forget_tool` 要页上的勾选框「我知道删了找不回来」（上下文 `sure: {"path": "/checks/sure"}`），
  `mem_forget_all` 要输入框里写「清空」（`confirm: {"path": "/fields/clear"}`），不然答 `invalid`、不删。
- **页带参数**（工具协议 §4 `pageArgs`，0.35）：`window` 场景的请求在 `clientCapabilities.experimental["ai.luoke/a2ui"].features`
  里带 `openPage`、`pageArgs`，别的场景什么都不带（旧的核心）。带了的，页上的「看依据」「详细」「看每天记了什么」、按类的一排、
  搜索和「上一页」「下一页」都是 `agent.open_page`（`{"page", "args"}`），录的时候照窗口那样换过去、读
  `page/<页>?<键>=<值>`（键按字母顺序，值按 RFC 3986 百分号编码）；点完会改动东西的按钮，窗口带着同样的参数重读那一页。
  卡片上的「在螺壳记忆里看」是 `agent.open_page` 到 `item`（`{"id": "<编号>"}`），页上、卡片上都没有 `mem_open`。
  不带的照旧：每页最多 15 条，「打开整份记忆」。
  - `page/kept`：`kind`（`fact`、`interest`……）或 `view`（`recent` 最近记下的、`past` 以前的事），`q` 搜索，`p` 第几页（从 1 起）。
  - `page/item`：`id` 一条理解的编号，`p` 依据的第几页。`page/people`：`id` 一个人，没有 `id` 时 `q`、`p`。
    `page/sources`：`tool` 一个应用，`day`（`YYYY-MM-DD`）哪一天，`p`。`page/guesses`、`page/asks`（已归档的）：`p`。
  - 参数不对（不认识的类、没有的编号、超出的页）照没带或最近的那一页画，不报错。
  - 新的写入：`mem_note` 的 `revise`（`text`）、`split`、`reject_family`，以前的事上的 `confirm` 是「现在还是」；
    `mem_person` 的 `rename`（`name`）、`merge`（`other`，页上选择框的值）、`split`（`alias`，叫法或邮箱地址）。
- 没录的：`mem_open`（在假记忆上也会真的起页面、开浏览器；答「在螺壳记忆里打开了。」，没有卡片）；`outbox_ack`（只答「好。」，
  记忆不记：答了的由 `mem_reply` 关掉，用户放下的那件在记忆里照旧开着，agent 自己记着放下了）。

## 要对齐的

- 「各应用的授权」页没有做：顶层 ADR 0013 以后本机里不再按应用藏敏感内容，记忆没有授权可改了（记忆自己的页面
  也只留着旧接口）。
- 「一条理解」（`item`）只从按钮进（「看依据」「在螺壳记忆里看」），清单里写 `"hidden": true`（工具协议 §1a），认它的窗口
  不画成标签。不认的旧窗口照样画成标签，没带编号时只有一句说明。
- 核心不认 `pageArgs` 时照旧：「在螺壳记忆里看」打开记忆自己的网页、定位到那一条；每页最多 15 条，多的去整份记忆看。

## 场景

"""


def scenario_json(sid: str, title: str, situation: str, window: str, r: Recorder) -> dict:
    return {"id": sid, "title": title, "situation": situation, "window": window, "steps": r.steps,
            "produced": {"seed": r.seeded, "mcp": "python3 -m luoke_mem --path <假记忆> mcp --clock <那一步的时钟>：一个请求一个进程",
                         "features": r.meta["io.modelcontextprotocol/clientCapabilities"].get("experimental", {})
                         .get("ai.luoke/a2ui", {}).get("features", []),
                         "tz": TZ, "user_action_at": "点按时的 at 是那一步的时钟，按 Asia/Shanghai 写"},
            "normalised": {"resources/read": "contents[0].text 解开成了 JSON 值；线上是 JSON 文字"}}


def record(names: list, keep: bool) -> dict:
    with open(MANIFEST, encoding="utf-8") as f:
        manifest = json.load(f)
    manifest["version"] = "$VERSION"
    assert manifest.get("capabilities") == agent.capabilities(), "packaging/accessory.json: capabilities as the code says"
    out = {}
    for sid, title, situation, build, window in SCENARIOS:
        if sid not in names:
            continue
        tmp = tempfile.mkdtemp(prefix=f"luoke-mem-fixture-{sid}-")
        try:
            r = Recorder(tmp, WINDOW if sid == "window" else None)
            build(r)
            files = {name: _dump(v) for name, v in r.files.items()}
            for name, text in files.items():
                if tmp in text or os.path.expanduser("~") in text:
                    raise SystemExit(f"{sid}/{name}: a path got into the answer")
            sc = scenario_json(sid, title, situation, window, r)
            files["scenario.json"] = _dump(sc)
            files["manifest.json"] = _dump(manifest)
            out[sid] = {"files": files, "about": describe(sid, title, r.files, sc)}
        finally:
            if keep:
                print(f"{sid}: {r.path}", file=sys.stderr)
            else:
                shutil.rmtree(tmp, ignore_errors=True)
    return out


def tree(recorded: dict) -> dict:
    files = {f"{sid}/{name}": text for sid, v in recorded.items() for name, text in v["files"].items()}
    files["README.md"] = HEADER + "\n".join(v["about"] for v in recorded.values())
    return files


def committed() -> dict:
    out = {}
    for base, _, names in os.walk(OUT):
        for name in names:
            p = os.path.join(base, name)
            with open(p, encoding="utf-8") as f:
                out[os.path.relpath(p, OUT)] = f.read()
    return out


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description="录给 agent 的场景样例")
    ap.add_argument("--check", action="store_true", help="重录进临时目录和 fixtures/agent/ 比，不一样就退出码 1")
    ap.add_argument("--only", action="append", help="只录这个场景（可以写几次）")
    ap.add_argument("--keep", action="store_true", help="留下假记忆")
    args = ap.parse_args(argv)
    every = [s[0] for s in SCENARIOS]
    names = args.only or every
    unknown = set(names) - set(every)
    if unknown:
        ap.error(f"没有这个场景：{', '.join(sorted(unknown))}")
    new = tree(record(names, args.keep))
    if args.check:
        old = committed()
        if args.only:
            old = {k: v for k, v in old.items() if k.split("/")[0] in names}
            new.pop("README.md", None)
        wrong = sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))
        for k in wrong:
            print(f"不一样：fixtures/agent/{k}" + ("（新的）" if k not in old else "（没录出来）" if k not in new else ""))
        return 1 if wrong else 0
    if args.only:
        for sid in names:
            shutil.rmtree(os.path.join(OUT, sid), ignore_errors=True)
        new.pop("README.md", None)
    else:
        shutil.rmtree(OUT, ignore_errors=True)
    for rel, text in new.items():
        p = os.path.join(OUT, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
    print(f"写了 {len(new)} 个文件到 fixtures/agent/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
