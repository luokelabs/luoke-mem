"""What the memory tells luoke-agent and what it lets the agent do for the user: the tool protocol (luoke-agent
docs/工具协议.md, version 1). The memory has no window of its own in 螺壳's main window; 螺壳 starts
`python3 -m luoke_mem mcp` for each request (§2a, stdio), and the agent reads:

- `luoke://luoke-mem/outbox` (or `outbox`): what the memory would like to ask, each with its card (§3, §4). Whether
  to ask, how many a day and when again after 以后再说 stay the memory's (top-level ADR 0015, learn.ruminate); the
  agent picks the moment and hands the user's click back (`mem_reply`).
- `summary` and `page/<id>` (§1a), as the UI spec v2 §18.3 has them (0.37; luoke-agent draws them, the memory
  gives the content): 概览 (what was learned lately, what to settle), 全部记忆 (one list, guesses marked 待确认),
  人物, 设置 (from the window's gear: each app, when it tidied up, how much is kept, clearing everything), one
  understanding with all its evidence, and what was archived. No totals on the pages (§18.1).
  A core that lists `pageArgs` (§4 「后加的写法」) reads them with arguments (`page/kept?kind=interest&q=…&p=2`,
  `page/item?id=12`) and draws `agent.open_page` buttons with them: everything the memory's own web page does is
  there, so then no button opens that page (0.35). An older core gets the pages as before.
- what changes the memory comes only from the user's click (`ai.luoke/user-action`, §5): settle, rewrite, split
  off or forget a note, say no to a whole family, name, merge or part people, forget what a tool wrote, clear
  everything, archive what the memory asks or put it back. Opening the whole memory's page (`mem_open`) only opens
  it, for an older core.

Nothing here writes a memory that is not there yet: a Mac where no tool has written anything answers empty.
The evidence's own words go on the cards (top-level ADR 0013); credentials never reach the memory at all.

    from luoke_mem import agent
    server = agent.server(path, now="2026-11-06 10:00:00")   # a ToolServer; server.handle(<JSON-RPC message>)
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time

from . import __version__, cards
from .cards import Card, button
from .mcp import MAX_ARG, META_CAPABILITIES, ToolError, ToolServer, outbox_uri
from .memory import (ASK_STATUSES, CONFIDENCE_NAMES, KEEPER, KIND_NAMES, NOTE_KINDS, SAME_PERSON, SAME_YES, TOOL_NAMES,
                     LATER_DAYS, TooNew, WholeMemory, _inst, answer_says,
                     fact_head, same_family)
from .sensitive import SENSITIVE_KINDS, never_kept, sensitive_kinds

ACCESSORY = "luoke-mem"
# The tabs as the UI spec v2 §18.3 has them (0.37): 概览, 全部记忆, 人物; 设置 opens from the window's gear.
# item: one understanding, reached from a button (0.35). asks: what was archived, from 设置. guesses, kept and
# sources are the tabs before 0.37, still answered for a core that remembers them (全部记忆 and 设置).
PAGES = (("overview", "概览"), ("all", "全部记忆"), ("people", "人物"), ("settings", "设置"), ("item", "一条理解"),
         ("asks", "归档的问题"), ("guesses", "待确认"), ("kept", "全部记忆"), ("sources", "设置"))
HIDDEN = {"settings", "item", "asks", "guesses", "kept", "sources"}   # not drawn as tabs (tool protocol §1a hidden)
PAGE_ICONS = {"settings": "settings"}  # drawn at the window's top right (tool protocol §1a icon): 设置 is the gear
# The row actions as icons (tool protocol §4 图标按钮): beside other buttons the window draws the icon, the words a tooltip
ICONS = {"对": "check", "现在还是": "check", "不对": "x", "看依据": "eye", "看记了什么": "eye", "忘掉": "trash-2",
         "详细": "chevron-right"}
REPORTS = ({"kind": "question", "title": "记忆想问的事", "urgency": "normal"},
           {"kind": "suggestion", "title": "记忆的建议", "urgency": "normal"})
ACTIONS = ({"name": "mem_reply", "title": "交回你对记忆的问题、建议的回答", "writes": True},
           {"name": "mem_note", "title": "确认、否定、改写、拆出或忘掉记忆里的一条", "writes": True},
           {"name": "mem_forget_tool", "title": "忘掉某个应用写进记忆的", "writes": True},
           {"name": "mem_learn", "title": "让记忆不再从某个应用学，或者再从它学", "writes": True},
           {"name": "mem_forget_all", "title": "清空整份记忆", "writes": True},
           {"name": "mem_person", "title": "给记忆里的人改名、并成一个、拆开，说不是一个人，或者忘掉这个人", "writes": True},
           {"name": "mem_archive", "title": "把记忆想问的事、建议归档，或者放回去", "writes": True})
CLEAR_WORD = "清空"            # as on the memory's own page
ASK_KINDS = {"question": "想问你", "suggestion": "建议"}
DAYS = 14                      # how far back the overview counts what each tool wrote
RECENT_DAYS = 30               # 最近记下的, as on the page (ADR 0011)
SHOWN = 15                     # notes on one page at most: a card holds 200 components; the rest on the memory's page
BIG = 30                       # on a page of a core that draws up to 400 components (bigPages)
NOTES_PER = (8, 17)            # notes on a page of 全部记忆, with page arguments: a row and each of its icon buttons
                               # take several components, so fewer fit in 200 (400 with bigPages)
CITES_SHOWN, CITE_CHARS = 3, 120
TASTE = "taste"
TERM = "term"                  # 常用说法: the input method keeps them by itself (§18.3); a filter of their own, not in 全部
LISTED = tuple(k for k in NOTE_KINDS if k != TASTE)   # what 记下的 counts as what is known of the user (全部)
KINDS_SHOWN = LISTED + (TASTE,)                        # ... and a button of its own for the digest's taste (0.36)
VIEWS = {"pending": "待确认", "past": "以前的事", "rejected": "说过不对的"}   # 全部记忆's filters besides the kinds
MIN_CITES = 2                  # a guess resting on less is not listed yet: it shows up once it has gathered more (§18.3)
RECENT_SHOWN = 5               # 最近了解到的 on the overview
DATA_VERSION = 1               # the shape of data/* (ADR 0028): a change that is not only added raises it
DATA_NAMES = ("recent", "helped", "asks", "ask", "notes", "people", "person", "note", "sources", "data", "forget")
# What settling a note of each kind changes, and where (data/ask, 0.42): codes for KIND_PURPOSES' sentences. "*" is
# every tool of 螺壳 (a fact about the user: luoke-mail sorts and drafts by it, for one).
KIND_EFFECTS = {"fact": [{"tool": "*", "use": "fact"}],
                "interest": [{"tool": "luoke-mail", "use": "digest_prefer"}],
                "dislike": [{"tool": "luoke-mail", "use": "digest_avoid"}],
                "preference": [{"tool": "luoke-mail", "use": "habit"}],
                "term": [{"tool": "luoke-ime", "use": "candidates_first"}],
                "taste": [{"tool": "luoke-mail", "use": "digest_taste"}]}
CITE_KEYS = ("id", "tool", "speaker", "kind", "topic", "text", "happened_at", "recorded_at", "sensitive")
DATA_RECENT = 20               # data/recent at most
DATA_PER, DATA_MAX, DATA_CITES = 20, 100, 50   # data/notes, data/people per page by default and at most; cites
ASKS_SHOWN = 3                 # what to settle on the overview: at most three (§18.1, as learn makes at most three a day)
STATUS = {"proposed": "猜测", "observed": "猜测", "active": "生效", "rejected": "不对", "superseded": "已被取代",
          "past": "以前的事"}
LIVE = ("proposed", "observed", "active", "past")          # what the user can still settle, rewrite or forget
FORGETTABLE = LIVE + ("rejected",)                         # ... and forget: what they said no to, too, as on the web page
TEXT_MAX = 1990                # a Text holds 2000 characters (§4)
OTHERS_SHOWN, ALIASES_SHOWN, ABOUT_SHOWN = 30, 12, 15      # on one person's page; 并成一个 picks among OTHERS_SHOWN at a time
CHANGED = "这条已经变了（可能已经生效，或者在别处答过了）。"
FAMILY_CHANGED = "这一类的条数变了，一条都没有否定。看一眼新的条数再点。"
NOT_KEPT = "记忆不保存密码、验证码和证件号码，改一下再点。"
APART = "确定不是同一个人"              # the box to tick before 不是这个人 parts a name or address off (0.35)
SAID = {"yes": "记下了：对。", "no": "记下了：不对，以后不再提。", "past": "记下了：以前是，现在不是。", "revise": "改好了。",
        "later": "好，过几天再问。", "answer": "记下了。", "useful": "好。", "useless": "好，这阵子不再提。",
        "never": "好，不再提这个。", "archive": "归档了：不算回答，也不会自己再问。想答了，在记忆的「想问的」里放回。"}
NOTE_DONE = {"confirm": "记下了：对。", "reject": "记下了：不对，以后不再提。", "forget": "忘掉了这一条。",
             "revise": "改好了：旧的说法留着，标为已被取代。", "split": "拆出来了，成了一条单独的猜测。",
             "reject_family": "否定了 {n} 条，以后这一类少提。"}
PERSON_OPS = ("reject", "forget", "rename", "merge", "split")
# A fact family's head (the topic up to the colon, as luoke-mail's prompts and the memory write it) as a code the
# window can name in its own words (0.44); one not listed is "other", the head itself is still given.
FACT_HEADS = {"姓名": "name", "名字": "name", "署名": "signature", "职位": "title", "单位": "employer", "工作": "work",
              "城市": "city", "语言": "language", "上级": "manager", "同事": "colleague", "下属": "report",
              "客户": "client", "合作方": "partner", "家人": "family", "朋友": "friend", "账户": "account",
              "服务": "service", "会员": "membership", "学校": "school", "毕业": "school", "住房": "housing",
              "出行": "travel", "机构": "institution", "生日": "birthday", "籍贯": "hometown", "孩子": "family",
              "配偶": "family", "父母": "family"}
# The reasons the memory and luoke-mail write on a note (notes.why), as a code and its numbers (0.44): the store keeps
# the sentence, the window writes its own. First match wins; one that matches none has no code (the user's own words,
# or a tool's that is not listed).
WHY_FORMS = (
    (re.compile(r"^已在 (?P<days>\d+) 天的打字里见到 (?P<times>\d+) 次；满 (?P<need_days>\d+) 天、(?P<need_times>\d+) 次就直接记下"),
     "typing_term_pending"),
    (re.compile(r"^在 (?P<days>\d+) 天的打字里出现 (?P<times>\d+) 次"), "typing_term"),
    (re.compile(r"^已在 (?P<days>\d+) 天的打字里谈到；满 (?P<need_days>\d+) 天就直接记下"), "typing_interest_pending"),
    (re.compile(r"^在 (?P<days>\d+) 天的打字里谈到"), "typing_interest"),
    (re.compile(r"^你发出的邮件里写到的人（(?P<relation>[^）]+)）"), "sent_mail_person"),
    (re.compile(r"^你发出的邮件里写到的人"), "sent_mail_person"),
    (re.compile(r"^你常写信给这个人（(?P<months>\d+) 个月）"), "frequent_contact"),
    (re.compile(r"^邮件助手的建议(?:你)? (?P<times>\d+) 次(?:被改为|改成了)(?P<action>.+?)(?:，先等你确认)?$"), "habit_overridden"),
    (re.compile(r"^已手动(?P<action>.+) (?P<times>\d+) 次"), "habit_manual"),
    (re.compile(r"^你 (?P<times>\d+) 次自己把它的邮件(?P<action>.+?)(?:，先等你确认)?$"), "habit_manual"),
    (re.compile(r"^(?P<count>\d+) 封你发出的邮件里提到"), "sent_mail"),
    (re.compile(r"^发出的邮件里说到"), "sent_mail"),
    (re.compile(r"^根据你收到的邮件"), "received_mail"),
    (re.compile(r"^多次打开过这类主题的邮件"), "mail_opened"),
    (re.compile(r"^从你在邮件里写的、读的和精选反馈看出来的"), "topics_mail"),
    (re.compile(r"^从你在邮件助手里的标签、打开和反馈看出来的"), "taste_mail"),
    (re.compile(r"^你在精选里说过没兴趣"), "digest_dislike"),
)


def capabilities() -> dict:
    """The manifest's `capabilities` (§1, §1a), in packaging/accessory.json from 0.35 on: 螺壳 starts the memory
    as a tool of its own (§2a, `commands.mcp`). A 螺壳 that cannot start it yet says the memory is not running."""
    return {"protocol": 1, "transport": "stdio", "reports": [dict(r) for r in REPORTS],
            "actions": [dict(a) for a in ACTIONS], "data": list(DATA_NAMES),
            "service": {"summary": True, "pages": [dict({"id": i, "title": t}, **({"hidden": True} if i in HIDDEN else {}),
                                                        **({"icon": PAGE_ICONS[i]} if i in PAGE_ICONS else {}))
                                                   for i, t in PAGES], "ui": {"open": "mem_open"}}}


def _day(at) -> str:
    """'2026-11-06 10:00:00' as 11月6日."""
    try:
        t = time.strptime(str(at)[:10], "%Y-%m-%d")
    except ValueError:
        return ""
    return f"{t.tm_mon}月{t.tm_mday}日"


def _iso(at):
    """A memory time (local, "YYYY-MM-DD HH:MM:SS") as ISO 8601 without a zone, which the agent reads as local (§3)."""
    return str(at).replace(" ", "T") if at else None


def _name(tool: str) -> str:
    return TOOL_NAMES.get(tool, tool)


def revised(text: str, rewritten: str) -> str:
    """What a rewrite answers: what the memory really did with the words. Memory.revise reads a short 「不对」 as no and
    「那是以前的事了」 as past, as it does for a free answer to 是这样吗 (answer_says, 10-19); then the answer is the one
    the 不对 / 以前是 button gives, not 改好了."""
    said = answer_says(text)
    return SAID["no"] if said == "no" else SAID["past"] if said == "past" else rewritten


def _when(at) -> str:
    """'2026-11-05 09:30:00' as 11月5日 09:30."""
    return (_day(at) + " " + str(at)[11:16]).strip() if at else ""


def _cut(text) -> str:
    text = str(text or "")
    return text if len(text) <= TEXT_MAX else text[:TEXT_MAX] + "…"


def _sens(row: dict) -> str:
    """The kinds of sensitive context in a note or record, by name (ADR 0004)."""
    return "、".join(SENSITIVE_KINDS.get(k, k) for k in (row.get("sensitive") or "").split(",") if k)


def _data_line(d) -> str:
    """What a tool kept with a record, in a line (as the memory's own page shows it, ADR 0013): the mails it read,
    the text, the rest as 名：值; an app's bundle id means nothing to the user and is left out."""
    if not isinstance(d, dict):
        return ""
    parts = [f"《{m.get('subject') or ''}》{str(m.get('text') or '')[:80]}" for m in (d.get("mails") or [])[:3]
             if isinstance(m, dict)] if isinstance(d.get("mails"), list) else []
    if isinstance(d.get("text"), str):
        parts.append(d["text"][:160])
    if isinstance(d.get("summary"), str):
        parts.append("讲的是：" + d["summary"])
    for k, v in d.items():
        if k in ("mails", "text", "summary", "via", "auto", "app") or v is None or isinstance(v, (dict, list)):
            continue
        parts.append(f"{k}：{v}")
    return _cut(" · ".join(parts))


def features(meta) -> set:
    """The forms the agent core that sent this request draws (§4 「后加的写法」): empty for an older core."""
    caps = meta.get(META_CAPABILITIES) if isinstance(meta, dict) else None
    try:
        names = caps["experimental"]["ai.luoke/a2ui"]["features"]
    except (TypeError, KeyError):
        return set()
    return {n for n in names if isinstance(n, str)} if isinstance(names, list) else set()


class Tool:
    """One request's view of the memory at `path`, at the clock `now` (local "YYYY-MM-DD HH:MM:SS")."""

    def __init__(self, path: str, now: str | None = None):
        self.path = os.path.abspath(path)
        self.now = now or time.strftime("%Y-%m-%d %H:%M:%S")
        self.problem = None            # what the user is told when the memory cannot be read
        self.problem_code = None       # ... as a code for data/* (too_new, links, locked, broken)
        self._mem = None
        self.nav = False               # the core reads pages with arguments and draws agent.open_page with them
        self.big = False               # ... and draws pages of up to 400 components
        self.confirm = False           # ... and asks before a button that says `confirm` does anything (§4 confirm)
        self.row_open = self.submit = False
        self.long = frozenset()        # this page's arguments dropped for being longer than MAX_ARG (a search)

    def _forms(self, meta) -> None:
        got = features(meta)
        self.nav = "pageArgs" in got
        self.big = self.nav and "bigPages" in got
        self.confirm = "confirm" in got
        self.row_open = "rowOpen" in got           # a row opens by a click anywhere on it (§4 rowOpen)
        self.submit = "fieldSubmit" in got         # return in a field clicks its button (§4 fieldSubmit)

    @property
    def per(self) -> int:
        return BIG if self.big else SHOWN

    @property
    def mem(self) -> WholeMemory | None:
        """The whole memory, not graded again (every request is a process of its own; grading is the memory's
        own opening, learn and the page); None when there is none yet, or it is too new for this library."""
        if self._mem is None and self.problem is None and os.path.exists(self.path):
            try:
                self._mem = WholeMemory(self.path, regrade=False)
            except TooNew:
                self.problem, self.problem_code = "这份记忆是更新版本的螺壳记忆写的，请更新螺壳。", "too_new"
            except RuntimeError:                  # a symbolic link beside it (memory._no_links)
                self.problem, self.problem_code = "记忆文件旁边有符号链接，为了安全没有打开。", "links"
            except sqlite3.OperationalError as e:
                locked = "locked" in str(e)
                self.problem = "别的应用正在写记忆，过一会儿再试。" if locked else "记忆文件读不了，可能坏了。"
                self.problem_code = "locked" if locked else "broken"
            except sqlite3.DatabaseError:
                self.problem, self.problem_code = "记忆文件读不了，可能坏了。", "broken"
        return self._mem

    def close(self) -> None:
        if self._mem is not None:
            self._mem.close()
            self._mem = None

    def _writable(self) -> WholeMemory:
        if self.mem is None:
            raise ToolError("not_ready", self.problem or "还没有记忆。", reason=self.problem_code or "empty")
        return self.mem

    # ---- what the memory holds, as the pages say it ----------------------------------------------------------
    def _others(self) -> set:
        """Guesses read off others' letters, not seen enough: left to gather evidence, never used (as the page keeps
        them apart). One the memory asks about (an institution whose letters have gone quiet: learn._worth_asking)
        is a guess like any other, on the page and in the count, as its card is in the outbox -- and stays one when its
        question is archived (0.34): the guess is still the user's to settle."""
        with self.mem._lock:
            return {r[0] for r in self.mem.db.execute(
                "SELECT n.id FROM notes n WHERE n.kind='fact' AND n.status IN ('proposed', 'observed') AND EXISTS"
                " (SELECT 1 FROM cites c JOIN records r ON r.id=c.record_id WHERE c.note_id=n.id AND r.speaker='third_party')"
                " AND NOT EXISTS (SELECT 1 FROM asks a WHERE a.about_note=n.id AND a.status IN ('open', 'archived'))")}

    def _guesses(self) -> tuple:
        """The guesses the user may settle, newest first, and how many others wait for more evidence: read off
        others' letters, or resting on fewer than MIN_CITES records (0.37), unless the memory asks about it."""
        if self.mem is None:
            return [], 0
        others = self._others()
        cited = self._cited()
        with self.mem._lock:
            asked = {r[0] for r in self.mem.db.execute(
                "SELECT about_note FROM asks WHERE status IN ('open', 'archived') AND about_note IS NOT NULL")}
        notes = [n for n in self.mem.notes(status=["proposed", "observed"]) if n["id"] not in others]
        listed = [n for n in notes if n["id"] in asked or cited.get(n["id"], 0) >= MIN_CITES]
        return listed, len(others) + len(notes) - len(listed)

    def _kept(self) -> list:
        return self.mem.notes(kinds=[k for k in NOTE_KINDS if k != "taste"]) if self.mem else []

    def _cited(self) -> dict:
        with self.mem._lock:
            return dict(self.mem.db.execute("SELECT note_id, COUNT(*) FROM cites GROUP BY note_id").fetchall())

    def _recent(self) -> list:
        """最近了解到的 (0.37): what was taken down without asking lately, not the typed terms (the input method keeps
        those by itself, §18.3)."""
        return [n for n in self.mem.recent(since=self._since(RECENT_DAYS), limit=50) if n["kind"] != "term"]

    def _to_settle(self) -> list:
        """What the overview asks (0.37): the open questions and suggestions, most worth it first, at most ASKS_SHOWN.
        learn makes only what the user alone can answer, three a day at most. A question about a note is here only when
        it is about an institution (learn._worth_asking: its letters went quiet, or now say otherwise); one made before
        0.37 about a guess that is only the user's to confirm (对吗) waits on 全部记忆 (learn takes it back)."""
        asks = self.mem.asks(status=["open"], now=self.now)
        about = [a["about_note"] for a in asks if a["kind"] == "question" and a.get("about_note")]
        with self.mem._lock:
            topics = dict(self.mem.db.execute(f"SELECT id, topic FROM notes WHERE kind='fact' AND id IN ({','.join('?' * len(about))})",
                                              about).fetchall()) if about else {}
        return [a for a in asks if not (a["kind"] == "question" and a.get("about_note")) or _inst(topics.get(a["about_note"]))
                ][:ASKS_SHOWN]

    # ---- raw data (top-level ADR 0028, 0.40): what luoke-agent builds the memory's pages from --------------------
    # JSON, no A2UI and no sentences: ids, the memory's own codes (kinds, statuses, topics, tools) and times; the
    # words are luoke-agent's. Which notes count as 最近、待确认、可以列 is the memory's rule, the same as the pages.
    def data(self, name: str, args: dict) -> dict:
        if self.mem is None:
            return {"v": DATA_VERSION, "ready": False, "problem": self.problem_code or "empty"}
        out = getattr(self, "_data_" + name)(args)
        return dict({"v": DATA_VERSION, "ready": True}, **out)

    def _sources_of(self, ids: list) -> dict:
        """note id -> the apps whose records it rests on (luoke-mem: what the user said)."""
        if not ids:
            return {}
        with self.mem._lock:
            rows = self.mem.db.execute(
                f"SELECT DISTINCT c.note_id, r.tool FROM cites c JOIN records r ON r.id=c.record_id WHERE c.note_id IN"
                f" ({','.join('?' * len(ids))}) ORDER BY r.tool", ids).fetchall()
        out: dict = {}
        for nid, tool in rows:
            out.setdefault(nid, []).append(tool)
        return out

    def _note_data(self, notes: list) -> list:
        cited, src = self._cited(), self._sources_of([n["id"] for n in notes])
        return [{"id": n["id"], "text": n["text"], "kind": n["kind"], "status": n["status"],
                 "pending": n["status"] in ("proposed", "observed"), "confidence": n.get("confidence"),
                 "origin": n.get("origin"), "topic": n.get("topic"), "entity": n.get("entity"),
                 "formed_at": n.get("formed_at"), "decided_at": n.get("decided_at"), "fresh": n.get("fresh"),
                 "cites": cited.get(n["id"], 0), "sources": src.get(n["id"], []), "why_data": why_data(n.get("why")),
                 **({"alike": n["alike"]} if n.get("alike") else {})} for n in notes]

    def _data_recent(self, args: dict) -> dict:
        """What was taken down without asking in the last RECENT_DAYS, newest first; not the typed terms."""
        return {"since": self._since(RECENT_DAYS), "items": self._note_data(self._recent()[:DATA_RECENT])}

    def _data_helped(self, args: dict) -> dict:
        """What the memory helped with. The memory does not record who read what, so it has no counts to give."""
        return {"recorded": False, "items": []}

    def _data_asks(self, args: dict) -> dict:
        """What the overview asks: the open questions and suggestions, at most ASKS_SHOWN, most worth it first."""
        return {"items": [self._ask_item(a) for a in self._to_settle()]}

    def _ask_item(self, a: dict) -> dict:
        key = str(a.get("key") or "")
        item = {"id": a["id"], "kind": a["kind"], "rank": a.get("rank", 0), "created_at": a.get("created_at"),
                "expires_at": a.get("expires_at"), "answer": a.get("answer")}
        if key.startswith(SAME_PERSON):
            keys = [tuple(k) for k in json.loads(key[len(SAME_PERSON):])]
            item.update(type="same_person", basis="same_local" if keys[0][0] == "address" else "name_inside",
                        people=[self._side(k) for k in keys])
        elif a["kind"] == "question" and a.get("about_note"):
            n = self.mem.note(a["about_note"])
            newer = ((n.get("data") or {}).get("newer") if n else None) if n and n.get("decided_at") else None
            item.update(type="note", basis="reworded" if newer else "quiet" if n and n["kind"] == "fact" and _inst(n.get("topic"))
                        else "guess",
                        note=self._note_data([n])[0] if n else None, **({"newer": newer} if newer else {}))
        elif a["kind"] == "question":
            item.update(type="own", text=a["text"])
        else:
            habit = (a.get("action") or {}).get("capability") == "habit"
            item.update(type="habit" if habit else key.split(":")[0] if ":" in key else "suggestion",
                        about_note=a.get("about_note"),
                        action=a.get("action"), evidence=a.get("evidence"), text=a["text"])
        return item

    def _data_ask(self, args: dict) -> dict:
        """One question or suggestion (`id`), whichever list it is on -- the cards in 今天 too: as in data/asks, with
        `status`, the memory's own `text` and `why`, the facts the reason rests on (`facts`), what settling it changes
        and where (`affects`), the records it rests on (`cites`, newest first, at most DATA_CITES of `cites_total`),
        and how it can be answered (`replies`: mem_reply's arguments as they are; `write`: the choices that carry what
        the user writes, as `text`)."""
        aid = str(args.get("id") or "")
        a = next((x for x in self.mem.asks(status=list(ASK_STATUSES), now=self.now) if str(x["id"]) == aid), None) if aid.isdigit() else None
        if a is None:
            return {"found": False}
        item = self._ask_item(a)
        n = self.mem.note(a["about_note"]) if a.get("about_note") else None
        facts, affects, cites = {}, [], list((n or {}).get("cites") or [])
        if item["type"] == "same_person":
            if item["basis"] == "same_local":
                facts["local"] = next(iter(item["people"][0]["by"].values())).split("@")[0]
            seen: set = set()
            for side in item["people"]:
                e = self.mem.entity(side["entity"]) if side["entity"] else None
                for about in (e or {}).get("about", []):
                    for r in (self.mem.note(about["id"]) or {}).get("cites", []):
                        if r["id"] not in seen:
                            seen.add(r["id"])
                            cites.append(r)
            affects = [{"tool": KEEPER, "use": "merge_people"}]
        elif item["type"] == "unsubscribe":
            sender = ((a.get("action") or {}).get("params") or {}).get("sender")
            cites = [r for r in self.mem.records(tool="luoke-mail", topic="mail-cleared", ref=sender)
                     if (r.get("data") or {}).get("by") == "user"] if sender else []
            facts = {"sender": next(((r.get("data") or {}).get("sender") for r in cites if (r.get("data") or {}).get("sender")), None),
                     "times": len(cites), "count": sum(int((r.get("data") or {}).get("count") or 0) for r in cites),
                     "days": sorted(str(r.get("happened_at"))[:10] for r in cites)}
        elif n:
            d = n.get("data") or {}
            if item["type"] == "habit":
                facts = {k: d.get(k) for k in ("account", "sender", "name", "category", "action", "label", "filter") if d.get(k)}
            elif item.get("basis") == "quiet":
                ev = [r.get("data") for r in cites if r.get("speaker") == "third_party" and isinstance(r.get("data"), dict)]
                facts = {"letters": max([int(e.get("count") or 0) for e in ev] or [0]),
                         "last": max([str(e.get("last") or "") for e in ev] or [""]) or None}
            elif item.get("basis") == "reworded":
                facts = {"newer": item["newer"]}
        if item["kind"] == "suggestion" and a.get("action"):
            affects = [{"tool": a["action"].get("tool"), "use": a["action"].get("capability")}]
        elif n and not affects:
            affects = [dict(x) for x in KIND_EFFECTS.get(n["kind"], [])]
        replies, write = self._replies(a)
        cites.sort(key=lambda r: (str(r.get("happened_at") or ""), r["id"]), reverse=True)
        return dict({"found": True}, **dict(item, status=a["status"], text=a["text"], why=a.get("why"), facts=facts,
                                             affects=affects, cites=[{k: r.get(k) for k in CITE_KEYS} for r in cites[:DATA_CITES]],
                                             cites_total=len(cites), replies=replies, write=write))

    @staticmethod
    def _replies(a: dict) -> tuple:
        """How an ask can be answered: mem_reply's arguments past `ask`, as the card's buttons send them (_answers),
        and the choices that carry what the user writes (`text`). Archiving (归档) is there for every one."""
        answer, note = a.get("answer") or {"type": "text"}, a.get("about_note")
        if a["kind"] != "question":
            habit = (a.get("action") or {}).get("capability") == "habit"
            said = ["useful", "useless", "never"] if answer.get("type") == "yes_no" or habit else ["useful", "never"]
            return [{"choice": c} for c in said] + [{"choice": "archive"}], []
        if note:
            return [{"choice": c} for c in ("yes", "no", "past", "later", "archive")], ["revise"]
        if answer.get("type") == "choice" and answer.get("options"):
            opts = [str(o) for o in answer["options"]]
        elif answer.get("type") == "yes_no":
            opts = [SAME_YES, "不是"]
        else:
            return [{"choice": "later"}, {"choice": "archive"}], ["answer"]
        return [{"choice": "answer", "text": o} for o in opts] + [{"choice": "later"}, {"choice": "archive"}], []

    def _side(self, key: tuple) -> dict:
        """One of two people asked about: the name or address that looked alike, and who goes by it now."""
        e = self.mem._person_with(key)
        return {"by": {key[0]: key[1]}, "entity": e["id"] if e else None, "name": e["name"] if e else None,
                "relations": list(dict.fromkeys(r["relation"] for r in e["relations"])) if e else [],
                "addresses": [x["address"] for x in e["aliases"] if x.get("address")] if e else []}

    def _data_notes(self, args: dict) -> dict:
        """全部记忆: `filter` all (default: kept and listed guesses, no terms or taste) / pending / past / rejected / a
        kind; `q` words all in the text; `p` the page (from 1), `n` per page (DATA_PER, at most DATA_MAX). Facts on one
        topic next to each other (`alike`: how many others). `counts` per filter, whole."""
        guesses, waiting = self._guesses()
        kept = self._kept()
        every = kept + guesses
        lists = {"pending": guesses,
                 "past": self.mem.notes(kinds=list(KINDS_SHOWN), status=["past"]),
                 "rejected": self.mem.notes(kinds=list(KINDS_SHOWN), status=["rejected"]),
                 TASTE: self.mem.notes(kinds=[TASTE]),
                 "all": [n for n in every if n["kind"] != TERM]}
        for k in KINDS_SHOWN:
            if k != TASTE:
                lists[k] = [n for n in every if n["kind"] == k]
        which = args.get("filter") if args.get("filter") in lists else "all"
        notes = sorted(lists[which], key=lambda n: (n.get("formed_at") or "", n["id"]), reverse=True)
        q = " ".join(str(args.get("q") or "").split())
        if q:
            notes = [n for n in notes if self._matches(n["text"], q)]
        try:
            per = min(max(int(args.get("n") or DATA_PER), 1), DATA_MAX)
        except ValueError:
            per = DATA_PER
        shown, at, pages = self._slice(_side_by_side(notes), args, per)
        return {"filter": which, "q": q, "page": at, "pages": pages, "total": len(notes), "waiting": waiting,
                "counts": {k: len(v) for k, v in lists.items()}, "items": self._note_data(shown)}

    def _person_data(self, e: dict, cited: dict) -> dict:
        said = {r.get("note") for r in e["relations"]}
        about = [n for n in (self.mem.entity(e["id"]) or {}).get("about", [])
                 if n["status"] in LIVE and n["id"] not in said and n["kind"] != TERM]
        top = max(about, key=lambda n: (n["status"] == "active", cited.get(n["id"], 0), n.get("formed_at") or ""),
                  default=None)
        c = e.get("contact") or None
        return {"id": e["id"], "name": e["name"], "status": e["status"], "notes": e["notes"],
                "relations": [{"relation": r["relation"], "status": r["status"], "note": r.get("note")} for r in e["relations"]],
                "top": {"id": top["id"], "text": top["text"], "kind": top["kind"]} if top else None,
                "contact": {k: c.get(k) for k in ("first", "last", "months", "count", "lapsed")} | {
                    "together": [t.get("text") for t in c.get("together") or []]} if c else None}

    def _data_people(self, args: dict) -> dict:
        """人物: real people with something to say about them, the most written about first; `q` in a name or address;
        `p`, `n` as data/notes. Each: relations, the best-founded other note (`top`), how the user writes to them."""
        people = [e for e in self.mem.entities(kind="person") if e["notes"] or e.get("contact")]
        q = " ".join(str(args.get("q") or "").split())
        if q:
            people = [e for e in people if any(self._matches(a.get("name") or a.get("address") or "", q) for a in e["aliases"])]
        try:
            per = min(max(int(args.get("n") or DATA_PER), 1), DATA_MAX)
        except ValueError:
            per = DATA_PER
        shown, at, pages = self._slice(people, args, per)
        cited = self._cited()
        return {"q": q, "page": at, "pages": pages, "total": len(people), "items": [self._person_data(e, cited) for e in shown]}

    def _data_person(self, args: dict) -> dict:
        """One person (`id`): as in data/people, with every name and address, the full profile and every note about
        them (any status, newest first)."""
        e = next((x for x in self.mem.entities(kind="person") if str(x["id"]) == str(args.get("id") or "")), None)
        if e is None:
            return {"found": False}
        whole = self.mem.entity(e["id"]) or {}
        return {"found": True, **self._person_data(e, self._cited()),
                "aliases": [{k: a[k] for k in ("name", "address") if a.get(k)} for a in e["aliases"]],
                "profile": e.get("contact"), "about": self._note_data(whole.get("about", []))}

    def _data_note(self, args: dict) -> dict:
        """One note (`id`) with all its evidence, newest first (`p`, `n` as data/notes), what was folded into it and
        what replaced it."""
        nid = str(args.get("id") or "")
        n = self.mem.note(int(nid)) if nid.isdigit() and len(nid) < 19 else None
        if not n:
            return {"found": False}
        try:
            per = min(max(int(args.get("n") or DATA_CITES), 1), DATA_MAX)
        except ValueError:
            per = DATA_CITES
        cites, at, pages = self._slice(n["cites"], args, per)
        return {"found": True, "note": dict(self._note_data([n])[0], why=n.get("why"), superseded_by=n.get("superseded_by"),
                                            valid_from=n.get("valid_from"), valid_to=n.get("valid_to")),
                "page": at, "pages": pages, "total": len(n["cites"]),
                "cites": [{k: r.get(k) for k in ("id", "tool", "speaker", "kind", "topic", "text", "happened_at",
                                                 "recorded_at", "sensitive")} for r in cites],
                "merged": [{"id": m["id"], "text": m["text"]} for m in self.mem.merged(n["id"])],
                # the notes of its family the user has not taken a stand on (reject_family wants them back, as counted)
                "family": self._family(n)}

    def _family(self, n: dict) -> dict | None:
        ids = sorted(same_family(self.mem, n["id"])) if n["kind"] == "fact" else []
        head = fact_head(n.get("topic")) or None
        return {"head": head, "code": FACT_HEADS.get(head or "", "other"), "notes": ids} if len(ids) > 1 else None

    def _data_forget(self, args: dict) -> dict:
        """Before a tool's share is forgotten (`tool`): how many records and notes would go, tried and rolled back
        (Memory.forget_tool with dry_run), and how many of its notes stay because the user took a stand on them or
        another source bears them out."""
        tool = str(args.get("tool") or "")
        wrote = next((s for s in self.mem.sources() if s["tool"] == tool and tool != KEEPER), None)
        if wrote is None:
            return {"found": False}
        try:
            n = self.mem.forget_tool(tool, dry_run=True)
        except (ValueError, sqlite3.OperationalError):
            return {"found": True, "tool": tool, "known": False}
        gone = int(n.get("notes", 0))
        return {"found": True, "tool": tool, "known": True, "records": int(n.get("records", 0)), "notes": gone,
                "kept": max(int(wrote.get("notes", 0)) - gone, 0)}

    def _data_sources(self, args: dict) -> dict:
        """Each app that wrote into the memory or was stopped: `on` (learning from it), the topics it wrote, most
        first, how many records and notes, its last record."""
        wrote = {s["tool"]: s for s in self.mem.sources() if s["tool"] != KEEPER}
        stopped = {s["tool"]: s["at"] for s in self.mem.stopped()}
        with self.mem._lock:
            rows = self.mem.db.execute("SELECT tool, topic, COUNT(*), MAX(recorded_at) FROM records GROUP BY tool, topic"
                                       " ORDER BY tool, COUNT(*) DESC").fetchall()
        topics: dict = {}
        last: dict = {}
        for tool, topic, n, at in rows:
            topics.setdefault(tool, []).append({"topic": topic, "records": n})
            last[tool] = max(last.get(tool) or "", at or "")
        return {"items": [{"tool": t, "on": t not in stopped, "stopped_at": stopped.get(t),
                           "records": wrote.get(t, {}).get("records", 0), "notes": wrote.get(t, {}).get("notes", 0),
                           "topics": topics.get(t, []), "last": last.get(t)} for t in sorted(set(wrote) | set(stopped))]}

    def _data_data(self, args: dict) -> dict:
        """设置's 整理 and 数据: when the memory last tidied up (what it did, in counts) and that the next is when the
        user is away (it sets no time); the typing summary's last try; how much is kept, the terms apart; archived asks."""
        with self.mem._lock:
            kv = dict(self.mem.db.execute("SELECT name, value FROM learning WHERE name IN ('rumination.last',"
                                          " 'typing.last_attempt', 'typing.last_outcome')").fetchall())
        try:
            last = json.loads(kv.get("rumination.last") or "null") or {}
        except ValueError:
            last = {}
        try:
            typed = float(kv.get("typing.last_attempt") or 0)
        except ValueError:
            typed = 0
        kept = self._kept()
        terms = sum(1 for n in kept if n["kind"] == TERM)
        return {"tidied": {"at": last.get("at"), "counts": {k: v for k, v in last.items() if k != "at"}}, "next": "idle",
                "typing": {"at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(typed)) if typed else None,
                           "outcome": kv.get("typing.last_outcome")},
                "kept": len(kept) - terms, "terms": terms, "archived_asks": len(self.mem.asks(status=["archived"]))}

    # ---- summary ---------------------------------------------------------------------------------------------
    def summary(self) -> dict:
        """No numbers (§14, §18.1): the newest thing learned, and how many things to settle as `count`."""
        if self.mem is None:
            return {"count": 0, "text": self.problem or "还没有记下什么。", "state": "not_ready",
                    "problem": self.problem_code or "empty"}
        recent = self._recent()
        settle = len(self._to_settle())
        kept, (guesses, _) = self._kept(), self._guesses()
        # the same as data, for a window that writes the line itself (0.44): state recent / quiet / empty
        data = {"count": settle, "kept": len(kept), "pending": len(guesses)}
        if recent:
            r = recent[0]
            return dict(data, text=_cut("最近了解到：" + r["text"]), state="recent",
                        recent={"id": r["id"], "kind": r["kind"], "text": r["text"], "formed_at": r.get("formed_at")})
        if kept or guesses:
            return dict(data, text="最近没有新了解到的。", state="quiet")
        return dict(data, text="还没有记下什么。", state="empty")

    # ---- pages (§1a) -----------------------------------------------------------------------------------------
    def page(self, pid: str, args: dict | None = None, meta: dict | None = None) -> list:
        """One page. `args` (`page/<id>?…`) count only when the core reads pages with them (pageArgs): an older one
        never sends them, and nothing is drawn that it would not follow."""
        self._forms(meta)
        self.long = frozenset(getattr(args, "too_long", ())) if self.nav else frozenset()
        args = dict(args or {}) if self.nav else {}
        card = Card(pid)               # no heading: the tab says it (§18.3)
        if self.mem is None:
            card.text(self.problem or "还没有记下什么。各应用用起来以后，记忆会从你打的字、发的邮件里慢慢记下关于你的事。")
        else:
            getattr(self, "_page_" + pid)(card, args)
        return card.messages()

    # -- going to a page of the memory's own (agent.open_page, §5) and paging -----------------------------------
    def _go(self, label: str, page: str, args: dict | None = None, variant: str | None = "borderless",
            icon: bool = False) -> dict:
        ctx: dict = {"page": page}
        args = {k: v for k, v in (args or {}).items() if v not in (None, "")}
        if args:
            ctx["args"] = args
        spec = button(label, "agent.open_page", ctx)
        if variant:
            spec["variant"] = variant
        if icon and label in ICONS:
            spec["icon"] = ICONS[label]
        return spec

    def _look(self, nid) -> dict:
        """看依据: the understanding's own page."""
        return self._go("看依据", "item", {"id": str(nid)}, icon=True)

    def _slice(self, items: list, args: dict, per: int | None = None) -> tuple:
        """The part of `items` on page `p` (from 1), that page and how many there are."""
        per = per or self.per
        pages = max(1, -(-len(items) // per))
        try:
            at = int(args.get("p") or 1)
        except ValueError:
            at = 1
        at = min(max(at, 1), pages)
        return items[(at - 1) * per:at * per], at, pages

    def _pager(self, card: Card, pid: str, args: dict, at: int, pages: int, key: str = "p", unit: str = "页") -> None:
        """上一页 / 下一页 by the argument `key` (another list on the same page pages by its own key: 并成一个's
        people go by `wp`, a group of OTHERS_SHOWN at a time)."""
        if pages <= 1:
            return
        keep = {k: v for k, v in args.items() if k != key}
        specs = []
        if at > 1:
            specs.append(self._go(f"上一{unit}", pid, dict(keep, **{key: str(at - 1)}) if at > 2 else keep, variant=None))
        if at < pages:
            specs.append(self._go(f"下一{unit}", pid, dict(keep, **{key: str(at + 1)}), variant=None))
        card.text(f"第 {at} / {pages} {unit}", caption=True)
        card.buttons(*specs)

    def _search(self, card: Card, pid: str, keep: dict, q: str, key: str = "q", label: str = "搜索") -> None:
        """A search box: 搜索 goes to this page with what is typed (the window fills the path when clicked)."""
        card.text_field(key, label, q)
        verb = "搜" if key == "q" else "找"
        if key in self.long:           # typed more than a page argument holds: say so, rather than show all unexplained
            card.text(f"填的字太长了，最多 {MAX_ARG} 个字。这次没有按它{verb}，下面是全部。", caption=True)
        specs = [self._go("搜索" if key == "q" else "找", pid, dict(keep, **{key: {"path": f"/fields/{key}"}}), variant=None)]
        if q:
            specs.append(self._go("清除搜索", pid, keep))
        card.buttons(*specs)
        if self.submit:                # return in the field searches; the window does not draw the button (§4 fieldSubmit)
            card.mark(f"f-{key}", submit=card.last_buttons[0])

    def _dated(self, n: dict) -> str:
        """When a note on a list is from: 以前的事 by the year its newest evidence is of (大约 N 年, as the memory's own
        page), anything else by the day it was formed."""
        if n.get("status") == "past":
            fresh = n.get("fresh") or (self.mem._fresh(n["id"]) if self.mem is not None else "")
            if fresh:
                return f"大约 {str(fresh)[:4]} 年"
        return _day(n.get("formed_at"))

    @staticmethod
    def _matches(text: str, q: str) -> bool:
        return all(w in str(text).casefold() for w in q.casefold().split())

    def _sure(self) -> dict | bool:
        """What 忘掉 carries as `sure`: a window that asks first (§4 confirm) draws the button's `confirm`, so true and
        no box on the page (§18.3); any other draws the box 「我知道删了找不回来」 (`_sure_box`) and passes it."""
        return True if self.confirm else {"path": "/checks/sure"}

    def _sure_box(self, card: Card) -> None:
        if not self.confirm:
            card.checkbox("sure", "我知道删了找不回来")

    def _forget(self, label: str, action: str, args: dict, title: str = "忘掉这一条？",
                text: str = "连它的依据一起删掉，找不回来。") -> dict:
        spec = dict(button(label, action, dict(args, sure=self._sure())), variant="borderless", icon="trash-2")
        if self.confirm:
            spec["confirm"] = {"title": title, "text": text, "label": "忘掉"}
        return spec

    def _note_lines(self, card: Card, notes: list, actions, cited: dict, *, source: bool = False) -> None:
        """Each note: its words, what it is (待确认 when it is a guess), its buttons: `actions` the (label, op) pairs, or
        a function giving them for a note. With page arguments `notes` is already the page's part and each has 看依据
        before 忘掉; without, at most SHOWN and a line for the rest."""
        for n in notes if self.nav else notes[:SHOWN]:
            caption = " · ".join(x for x in ("待确认" if n["status"] in ("proposed", "observed") else "",
                                             KIND_NAMES.get(n["kind"], n["kind"]), n.get("source") if source else "",
                                             self._dated(n),                    # how many records: on 看依据 (§18.1)
                                             f"可能和上下 {n['alike']} 条是同一件" if n.get("alike") else "") if x)
            pairs = actions(n) if callable(actions) else actions
            specs = [dict(button(label, "mem_note", {"note": n["id"], "op": op}), variant="borderless", icon=ICONS.get(label))
                     for label, op in pairs if op != "forget"]
            if self.nav:
                specs.append(self._look(n["id"]))
            specs += [self._forget(label, "mem_note", {"note": n["id"], "op": op}) for label, op in pairs if op == "forget"]
            self._row(card, n["text"], caption, specs)
        if not self.nav and len(notes) > SHOWN:
            card.text(f"还有 {len(notes) - SHOWN} 条，在整份记忆里看。", caption=True)

    def _row(self, card: Card, title: str, caption: str, specs: list, open_: int | None = None) -> None:
        """One item: with page arguments a row (the words left, its buttons right, drawn as icons, §4 justify); its
        button `open_` is a click on the row where the window can (§4 rowOpen). For an older core the words, then the
        buttons below."""
        if self.nav:
            card.item(title, caption, *specs, open_=open_ if self.row_open else None)
            return
        card.text(title)
        if caption:
            card.text(caption, caption=True)
        if specs:
            card.buttons(*specs)

    def _open_all(self, card: Card, label: str = "打开整份记忆", **context) -> None:
        """The memory's own web page, for a core that cannot show everything in the window (no pageArgs)."""
        if not self.nav:
            card.buttons(button(label, "mem_open", context))

    def _since(self, days: int) -> str:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.mktime(time.strptime(self.now, "%Y-%m-%d %H:%M:%S"))
                                                                 - 86400 * days))

    def _first_day(self) -> str:
        return time.strftime("%Y-%m-%d", time.localtime(time.mktime(time.strptime(self.now[:10], "%Y-%m-%d"))
                                                        - 86400 * (DAYS - 1)))

    # -- the pages ---------------------------------------------------------------------------------------------
    def _page_overview(self, card: Card, args: dict) -> None:
        """§18.3 (0.37): what was learned lately, each with 不对; then what only the user can settle, at most
        ASKS_SHOWN. No totals; when the memory last tidied up is in 设置."""
        recent = self._recent()[:RECENT_SHOWN]
        card.text("最近了解到的", caption=True)
        if not recent:
            card.text("最近没有新了解到的。")
        for n in recent:
            self._row(card, n["text"], " · ".join(x for x in (KIND_NAMES.get(n["kind"], n["kind"]), _day(n.get("formed_at"))) if x),
                      [dict(button("不对", "mem_note", {"note": n["id"], "op": "reject"}), variant="borderless", icon="x")]
                      + ([self._look(n["id"])] if self.nav else []))
        settle = self._to_settle()
        if settle:
            card.divider()
            card.text("想跟你确认", caption=True)
            for a in settle:
                card.text(a["text"])
                if a.get("why"):
                    card.text(a["why"], caption=True)
                card.buttons(*self._answers(card, a, field=f"reply{a['id']}"))
        self._open_all(card)

    def _answers(self, card: Card, a: dict, field: str = "reply") -> list:
        """The buttons that answer one question or suggestion (and the field or choice some of them read, named
        `field`), the one most likely first and primary (§6). Used on its card in the outbox and on the overview."""
        aid, note = a["id"], a.get("about_note")
        answer = a.get("answer") or {"type": "text"}
        reply = lambda label, choice, primary=False, **more: button(label, "mem_reply", dict({"ask": aid, "choice": choice},  # noqa: E731
                                                                                             **more), primary=primary)
        if a["kind"] != "question":
            habit = (a.get("action") or {}).get("capability") == "habit"
            if answer.get("type") == "yes_no" or habit:
                return [reply("好", "useful", True), reply("不用", "useless"), reply("别再提", "never")]
            return [reply("知道了", "useful", True), reply("别再提", "never")]
        if note:
            return [reply("对", "yes", True), reply("不对", "no"), reply("以前是，现在不是", "past"), reply("以后再说", "later")]
        if answer.get("type") == "choice" and answer.get("options"):
            opts = [str(o) for o in answer["options"]]
            card.choice(field, "选一个", [(o, o) for o in opts], opts[0])
            return [reply("交回", "answer", True, text={"path": f"/choices/{field}"}), reply("以后再说", "later")]
        if answer.get("type") == "yes_no":
            return [reply("是", "answer", True, text="是"), reply("不是", "answer", text="不是"), reply("以后再说", "later")]
        card.text_field(field, "你的回答")
        return [reply("交回", "answer", True, text={"path": f"/fields/{field}"}), reply("以后再说", "later")]

    def _learned(self) -> str:
        """上次归纳: when learn last ran over what was typed and how it went (counts and reasons, never content), as
        on the memory's own page."""
        with self.mem._lock:
            kept = dict(self.mem.db.execute("SELECT name, value FROM learning WHERE name IN"
                                            " ('typing.last_attempt', 'typing.last_outcome')").fetchall())
        try:
            at = float(kept.get("typing.last_attempt") or 0)
        except (TypeError, ValueError):
            at = 0
        if not at:
            return "还没有归纳过打的字，会在你不用电脑时进行。"
        said = str(kept.get("typing.last_outcome") or "")
        return _cut(f"上次归纳打的字：{_when(time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(at)))}" + (f"，{said}" if said else ""))

    def _tidied(self) -> str:
        """上次整理 (learn.ruminate's `rumination.last`) and 下次: the memory sets no time, it tidies up when the
        user is away from the computer (§18.3)."""
        with self.mem._lock:
            row = self.mem.db.execute("SELECT value FROM learning WHERE name='rumination.last'").fetchone()
        try:
            at = json.loads(row[0]).get("at") if row else None
        except (ValueError, AttributeError):
            at = None
        return (f"上次整理：{_when(at)}。" if at else "还没有整理过。") + "下次在你不用电脑时。"

    def _page_asks(self, card: Card, args: dict) -> None:
        """What the memory would like to ask, and what the user archived (0.34): 归档 puts one away without an
        answer (Memory.archive: it is not asked again by itself); 放回 brings it back to 「今天」. With page arguments
        the archived ones go page by page (0.35)."""
        open_ = self.mem.asks(status=["open"], now=self.now)
        put = sorted(self.mem.asks(status=["archived"]), key=lambda a: (a.get("decided_at") or "", a["id"]), reverse=True)
        card.text("记忆想问你的事和给你的建议，会在「今天」里一件件问你。不想现在答的点「归档」：不算回答，记忆也不会自己再问；"
                  "想答了，在下面「已归档」里点「放回」，它回到「今天」。", caption=True)
        if not open_:
            card.text("现在没有想问你的。")
        for a in open_[:SHOWN]:
            card.text(a["text"])
            card.text(" · ".join(x for x in (ASK_KINDS.get(a["kind"], ""), _day(a.get("created_at")) + "提出") if x), caption=True)
            card.buttons(dict(button("归档", "mem_archive", {"op": "archive", "asks": [a["id"]]}), variant="borderless"))
        if len(open_) > SHOWN:
            card.text(f"还有 {len(open_) - SHOWN} 件，「全部归档」也算它们。", caption=True)
        if len(open_) > 1:
            card.buttons(button(f"全部归档（{len(open_)} 件）", "mem_archive", {"op": "archive", "asks": [a["id"] for a in open_]}))
        card.divider()
        if not put:
            card.text("还没有归档的。", caption=True)
            return
        card.text(f"已归档 {len(put)} 件", caption=True)
        shown, at, pages = self._slice(put, args, SHOWN) if self.nav else (put[:SHOWN], 1, 1)
        for a in shown:
            card.text(a["text"])
            card.text(" · ".join(x for x in (ASK_KINDS.get(a["kind"], ""), _day(a.get("decided_at")) + "归档") if x), caption=True)
            card.buttons(dict(button("放回", "mem_archive", {"op": "back", "asks": [a["id"]]}), variant="borderless"))
        if self.nav:
            self._pager(card, "asks", args, at, pages)
        elif len(put) > SHOWN:
            card.text(f"还有 {len(put) - SHOWN} 件更早归档的。", caption=True)


    def _page_guesses(self, card: Card, args: dict) -> None:
        """The tab before 0.37: 全部记忆's 待确认."""
        self._page_all(card, dict(args, view="pending") if self.nav else args)

    def _page_kept(self, card: Card, args: dict) -> None:
        """The tab before 0.37: 全部记忆."""
        self._page_all(card, args)

    def _page_all(self, card: Card, args: dict) -> None:
        """全部记忆 (§18.3, 0.37): what was asked about, the guesses and what is kept, in one list, newest first; a
        guess says 待确认, and one resting on fewer than MIN_CITES records is not listed until it has gathered more.
        The typed terms and the digest's taste have filters of their own, they are not in 全部.
        With page arguments a row of filters (`view`: 待确认, 以前的事, 说过不对的; `kind`), a search (`q`) and pages
        (`p`); each row 对 (a guess), 不对, 看依据, 忘掉 (the window confirms first). No counts (§18.1)."""
        guesses, _ = self._guesses()
        kept = self._kept()
        if not self.nav:
            notes = sorted([n for n in kept + guesses if n["kind"] != TERM],
                           key=lambda n: (n.get("formed_at") or "", n["id"]), reverse=True)
            if not notes:
                card.text("还没有记下的。")
            else:
                self._sure_box(card)
            self._note_lines(card, notes, self._settle, self._cited())
            self._open_all(card)
            return
        view = args.get("view") if args.get("view") in VIEWS else None
        kind = args.get("kind") if args.get("kind") in KINDS_SHOWN and not view else None
        q = " ".join(str(args.get("q") or "").split())
        past = self.mem.notes(kinds=list(KINDS_SHOWN), status=["past"])
        rejected = self.mem.notes(kinds=list(KINDS_SHOWN), status=["rejected"])
        tastes = self.mem.notes(kinds=[TASTE])
        every = kept + guesses
        has = {n["kind"] for n in every} | ({TASTE} if tastes else set())
        filters = [("全部", {})] + ([(VIEWS["pending"], {"view": "pending"})] if guesses else []) \
            + [(KIND_NAMES.get(k, k), {"kind": k}) for k in KINDS_SHOWN if k in has] \
            + ([(VIEWS["past"], {"view": "past"})] if past else []) \
            + ([(VIEWS["rejected"], {"view": "rejected"})] if rejected else [])
        on = {"view": view} if view else {"kind": kind} if kind else {}
        card.buttons(*[self._go(label, "all", f, variant=None if f == on else "borderless") for label, f in filters])
        if view == "pending":
            notes = guesses
        elif view == "past":
            notes = past
        elif view == "rejected":       # kept so the same guess is not raised again; the user may still delete one
            notes = rejected
            card.text("你说过不对的：不拿来用，也不再提，留着是为了不再猜一遍。", caption=True)
        elif kind == TASTE:            # the digest's, not what is known of the user: not among 全部 (0.36)
            notes = tastes
            card.text("邮件助手挑订阅精选时参考这些，不算关于你的了解。", caption=True)
        else:
            notes = sorted([n for n in every if n["kind"] == kind or not kind and n["kind"] != TERM],
                           key=lambda n: (n.get("formed_at") or "", n["id"]), reverse=True)
        self._search(card, "all", on, q)
        if q:
            notes = [n for n in notes if self._matches(n["text"], q)]
        notes = _side_by_side(notes)
        if not notes:
            card.text("没有找到。" if q else "这里还没有。")
        else:
            self._sure_box(card)
        shown, at, pages = self._slice(notes, args, NOTES_PER[self.big])
        self._note_lines(card, shown, self._settle, self._cited())
        self._pager(card, "all", args, at, pages)

    @staticmethod
    def _settle(n: dict) -> tuple:
        """What a row of 全部记忆 offers, by where the note stands."""
        return {"proposed": (("对", "confirm"), ("不对", "reject"), ("忘掉", "forget")),
                "observed": (("对", "confirm"), ("不对", "reject"), ("忘掉", "forget")),
                "past": (("现在还是", "confirm"), ("不对", "reject"), ("忘掉", "forget")),
                "rejected": (("忘掉", "forget"),)}.get(n["status"], (("不对", "reject"), ("忘掉", "forget")))

    def _page_people(self, card: Card, args: dict) -> None:
        """人物 (§18.3, 0.37): only real people with something to say about them -- a note, or how the user writes to
        them (desks and robots are not people, memory.LISTISH) -- each with a sentence; a row opens the person (`id`).
        No buttons on the list."""
        every = self.mem.entities(kind="person")
        if self.nav and args.get("id"):
            return self._person(card, every, args)
        people = [e for e in every if e["notes"] or e.get("contact")]
        if not people:
            card.text("还没有。各应用用起来以后，记忆会从你发出的邮件里认出你常写信给的人。")
        shown, at, pages = self._slice(people, args) if self.nav else (people[:SHOWN], 1, 1)
        cited = self._cited() if shown else {}
        for e in shown:
            self._row(card, e["name"], self._about(e, cited),
                      [self._go("详细", "people", {"id": str(e["id"])}, icon=True)] if self.nav else [], open_=0)
        if self.nav:
            self._pager(card, "people", args, at, pages)
        elif len(people) > SHOWN:
            card.text(f"还有 {len(people) - SHOWN} 人，在整份记忆里看。", caption=True)
        self._open_all(card, "在整份记忆里看", page="people")

    def _about(self, e: dict, cited: dict) -> str:
        """A sentence about a person (0.37): what they are to the user, and the best-founded thing known about them
        besides; how the user writes to them when nothing else is known."""
        rel = _relations(e)
        said = {r.get("note") for r in e["relations"]}
        about = [n for n in (self.mem.entity(e["id"]) or {}).get("about", [])
                 if n["status"] in LIVE and n["id"] not in said and n["kind"] != TERM]      # not their name as a term
        top = max(about, key=lambda n: (n["status"] == "active", cited.get(n["id"], 0), n.get("formed_at") or ""),
                  default=None)
        text = "；".join(x for x in (rel, top["text"] if top else "") if x) or _wrote_to(e.get("contact")) or "记忆认出的人"
        return text if len(text) <= 80 else text[:80] + "…"

    def _person(self, card: Card, people: list, args: dict) -> None:
        """One person (0.35): rename, merge with another, part a name or address, the notes about them."""
        e = next((x for x in people if str(x["id"]) == args["id"]), None)
        back = self._go("回到「人物」", "people", variant=None)
        if e is None:
            card.text("这个人已经不在了：可能已经忘掉，或者并进了别人。")
            card.buttons(back)
            return
        card.text(e["name"])
        card.text(" · ".join(x for x in (_relations(e), _also(e), "猜测" if e["status"] == "proposed" else "",
                                         _contact(e.get("contact"))) if x) or "记忆认出的人", caption=True)
        subjects = [str(x) for x in ((e.get("contact") or {}).get("subjects") or [])][:5]
        if subjects:
            card.text(_cut("最近写的：" + "；".join(subjects)), caption=True)
        card.text_field("name", "改名（以后就用这个名字，也给语音输入当热词）", e["name"])
        card.buttons(dict(button("改名", "mem_person", {"person": e["id"], "op": "rename", "name": {"path": "/fields/name"}}),
                          variant="borderless"))
        aliases = [a.get("name") or a.get("address") for a in e["aliases"]]
        aliases = [a for a in dict.fromkeys(aliases) if a]
        if len(aliases) > 1:
            card.divider()
            card.text("叫法和邮箱地址：不是这个人的，先勾上「" + APART + "」，再点它后面的「不是这个人」拆出去，成为另一个人；"
                      "和它一起来的那几条也跟过去。", caption=True)
            card.checkbox("apart", APART)
            for a in aliases[:ALIASES_SHOWN]:
                card.text(a)
                card.buttons(dict(button("不是这个人", "mem_person", {"person": e["id"], "op": "split", "alias": a,
                                                                 "sure": {"path": "/checks/apart"}}),
                                  variant="borderless"))
            if len(aliases) > ALIASES_SHOWN:
                card.text(f"还有 {len(aliases) - ALIASES_SHOWN} 个叫法。", caption=True)
        # 并成一个: anyone else can be picked. More than OTHERS_SHOWN go a group at a time (`wp`), and a search
        # (`who`, name, other names, address or relation) narrows them, so two far apart in the list still meet
        pool = [x for x in people if x["id"] != e["id"]]
        if pool:
            card.divider()
            who = " ".join(str(args.get("who") or "").split())
            if len(pool) > OTHERS_SHOWN or who or "who" in self.long:
                card.text(f"和谁是同一个人：一共 {len(pool)} 个人，先找名字或邮箱，或者一组组翻。", caption=True)
                self._search(card, "people", {"id": args["id"]}, who, key="who", label="找人（名字或邮箱）")
                if who:
                    pool = [x for x in pool if self._matches(x["name"] + " " + _also(x) + " " + _relations(x)
                                                             + " " + " ".join(a.get("address") or "" for a in x["aliases"]), who)]
            others, at, groups = self._slice(pool, {"p": args.get("wp")}, OTHERS_SHOWN)
            if others:
                card.choice("other", f"和谁是同一个人（并进来以后，那个人的叫法、地址和关于他的都归到「{e['name']}」）",
                            [("", "选一个人")] + [(str(x["id"]), x["name"] + (f"（{_also(x)}）" if _also(x) else "")) for x in others],
                            "")
                card.buttons(dict(button("并成一个", "mem_person", {"person": e["id"], "op": "merge", "other": {"path": "/choices/other"}}),
                                  variant="borderless"))
                self._pager(card, "people", {k: v for k, v in args.items() if k in ("id", "who", "wp")}, at, groups,
                            key="wp", unit="组")
            else:
                card.text("没有找到。")
        about = [n for n in (self.mem.entity(e["id"]) or {}).get("about", []) if n["status"] in LIVE]
        card.divider()
        card.text(f"关于这个人的 {len(about)} 条" if about else "还没有关于这个人的理解。", caption=True)
        for n in about[:ABOUT_SHOWN]:
            card.text(n["text"])
            card.text(" · ".join(x for x in (KIND_NAMES.get(n["kind"], n["kind"]), STATUS.get(n["status"], "")) if x), caption=True)
            card.buttons(self._look(n["id"]))
        if len(about) > ABOUT_SHOWN:
            card.text(f"还有 {len(about) - ABOUT_SHOWN} 条，在「全部记忆」里搜「{e['name']}」。", caption=True)
        card.divider()
        self._sure_box(card)
        card.buttons(dict(button("不是一个人", "mem_person", {"person": e["id"], "op": "reject"}), variant="borderless"),
                     self._forget("忘掉", "mem_person", {"person": e["id"], "op": "forget"}, f"忘掉{e['name']}？",
                                  "关于这个人的叫法、地址和理解都删掉，找不回来。"), back)

    def _page_sources(self, card: Card, args: dict) -> None:
        """The tab before 0.37: 设置."""
        self._page_settings(card, args)

    def _page_settings(self, card: Card, args: dict) -> None:
        """设置 (§18.3, 0.37), from the window's gear: each app and what it learns from (`tool`: what it wrote day by
        day, and forgetting it); when the memory tidied up; 数据: how much is kept, in two numbers, and clearing
        everything at the bottom."""
        if self.nav and args.get("tool"):
            return self._records(card, args)
        wrote = {s["tool"] for s in self.mem.sources() if s["tool"] != KEEPER}
        stopped = {s["tool"] for s in self.mem.stopped()}
        card.text("各应用", caption=True)
        if not wrote | stopped:
            card.text("还没有应用往记忆里写过东西。")
        elif not self.nav and wrote:
            self._sure_box(card)
        learns = self._learns_from()
        for tool in sorted(wrote | stopped):
            name = _name(tool)
            if tool in stopped:
                caption = "不再从它学。" + ("已经记下的留着。" if tool in wrote else "")
            else:
                caption = learns.get(tool) or "往记忆里写过东西。"
            specs = []
            if tool in wrote:
                specs = ([self._go("看记了什么", "settings", {"tool": tool}, icon=True),
                          dict(self._go(f"忘掉{name}写的…", "settings", {"tool": tool, "forget": "1"}), icon="trash-2")]
                         if self.nav else
                         [self._forget(f"忘掉{name}写的", "mem_forget_tool", {"tool": tool}, f"忘掉{name}写的？",
                                       f"{name}写的记录和只靠它得出的理解都删掉，找不回来。")])
            # the switch (§4 `variant: switch`): on is learning; a click asks for the other way round
            specs.append(dict(button(f"从{name}学", "mem_learn", {"tool": tool, "on": tool in stopped}),
                              variant="switch", on=tool not in stopped))
            self._row(card, name, caption, specs)
        card.divider()
        card.text("整理", caption=True)
        card.text(self._tidied())
        card.text(self._learned(), caption=True)
        if self.nav and self.mem.asks(status=["archived"]):
            card.buttons(self._go("归档的问题", "asks"))
        card.divider()
        card.text("数据", caption=True)
        kept = self._kept()
        terms = sum(1 for n in kept if n["kind"] == "term")
        card.text(f"记住的事 {len(kept) - terms} 条")
        card.text(f"输入法词条 {terms} 条")
        if self.confirm:               # the window asks first (§4 confirm): the word goes with the button
            card.text("清空整份记忆：所有应用写的和记忆归纳的都删掉，找不回来。", caption=True)
            spec = button("清空整份记忆", "mem_forget_all", {"confirm": CLEAR_WORD})
            spec["confirm"] = {"title": "清空整份记忆？",
                               "text": f"记住的事 {len(kept) - terms} 条、输入法词条 {terms} 条和各应用写的记录都删掉，找不回来。",
                               "label": "清空"}
            card.buttons(spec)
            return
        card.text(f"清空整份记忆：所有应用写的和记忆归纳的都删掉，找不回来。要清空，在下面输入「{CLEAR_WORD}」。", caption=True)
        card.text_field("clear", f"输入「{CLEAR_WORD}」")
        card.buttons(button("清空整份记忆", "mem_forget_all", {"confirm": {"path": "/fields/clear"}}))

    def _learns_from(self) -> dict:
        """从哪里学, per app (0.37): the kinds of records it wrote, most first, in words (ui.TOPICS)."""
        from .ui import _topic
        with self.mem._lock:
            rows = self.mem.db.execute("SELECT tool, topic, COUNT(*) AS n FROM records GROUP BY tool, topic"
                                       " ORDER BY tool, n DESC").fetchall()
        out: dict = {}
        for tool, topic, _ in rows:
            words = _topic(topic)
            if words and words not in out.setdefault(tool, []) and len(out[tool]) < 4:
                out[tool].append(words)
        return {t: "从" + "、".join(w) + "里学。" for t, w in out.items() if w}

    def _records(self, card: Card, args: dict) -> None:
        """What one tool wrote, day by day over the last DAYS (0.35, as the overview's table on the memory's own
        page): a button a day it wrote anything, and that day's records, newest first."""
        from .ui import SAID as SAID_BY, _topic
        tool = args["tool"]
        back = self._go("回到设置", "settings", variant=None)
        src = next((s for s in self.mem.sources() if s["tool"] == tool), None)
        if src is None:
            card.text("这个应用没有往记忆里写过东西。")
            card.buttons(back)
            return
        if args.get("forget") and tool != KEEPER:
            return self._forget_first(card, tool, back)
        card.text(f"{_name(tool)}：记录 {src['records']} 条，理解 {src['notes']} 条")
        days = {row["day"]: row["count"] for row in self.mem.daily(self._first_day()) if row["tool"] == tool}
        if not days:
            card.text(f"最近 {DAYS} 天没有记下东西。", caption=True)
            card.buttons(back)
            return
        day = args.get("day") if args.get("day") in days else max(days)
        card.text(f"最近 {DAYS} 天里记下东西的日子", caption=True)
        card.buttons(*[self._go(f"{_day(d)} {days[d]} 条", "settings", {"tool": tool, "day": d},
                                variant=None if d == day else "borderless") for d in sorted(days, reverse=True)])
        card.divider()
        card.text(f"{_day(day)} · {days[day]} 条", caption=True)
        per = 2 * self.per
        _, at, pages = self._slice([None] * days[day], args, per)
        start = time.mktime(time.strptime(day, "%Y-%m-%d"))
        until = time.strftime("%Y-%m-%d", time.localtime(start + 86400 + 3600))   # the next day, DST or not
        for r in self.mem.records(tool=tool, since=day, until=until, limit=per, offset=(at - 1) * per):
            card.text(_cut(r["text"]))
            card.text(" · ".join(x for x in (_topic(r["topic"]), SAID_BY.get((r["speaker"], r["kind"]), r["speaker"]),
                                             str(r.get("recorded_at") or "")[11:16], _sens(r)) if x), caption=True)
        self._pager(card, "settings", args, at, pages)
        card.buttons(back)

    def _forget_first(self, card: Card, tool: str, back: dict) -> None:
        """Before a tool's share is forgotten (`forget`, 0.36), how much would go, as the memory's own page says it:
        Memory.forget_tool tried and rolled back."""
        name = _name(tool)
        try:
            n = self.mem.forget_tool(tool, dry_run=True)
        except sqlite3.OperationalError as e:
            card.text("别的应用正在写记忆，过一会儿再试。" if "locked" in str(e) else "记忆文件读不了，可能坏了。")
            card.buttons(back)
            return
        card.text(f"从记忆里忘掉{name}写的？")
        card.text(f"会删掉 {n.get('records', 0)} 条记录和 {n.get('notes', 0)} 条理解，删了找不回来。你确认过、否定过、改过的和"
                  f"亲口说的留着；{name}本身不受影响，以后照常往记忆里写。", caption=True)
        self._sure_box(card)
        card.buttons(self._forget(f"忘掉{name}写的", "mem_forget_tool", {"tool": tool}, f"忘掉{name}写的？",
                                  f"会删掉 {n.get('records', 0)} 条记录和 {n.get('notes', 0)} 条理解，找不回来。"),
                     self._go("看记了什么", "settings", {"tool": tool}), back)

    def _page_item(self, card: Card, args: dict) -> None:
        """One understanding (0.35; `id`, the note's number as mem_open's `note`): its words, all its evidence page by
        page (`p`), what was folded into it, and what the memory's own page lets the user do with it."""
        from .ui import SAID as SAID_BY
        back = self._go("回到「全部记忆」", "all", variant=None)
        nid = str(args.get("id") or "")
        if not nid and self.nav:
            card.text("在「全部记忆」「人物」里点一条的「看依据」，这里就是它的全部依据：能改写，能拆出并进来的说法。", caption=True)
            card.buttons(back)
            return
        if not nid:
            card.text("一条理解的全部依据、改写它、拆出并进来的说法，在整份记忆里做。", caption=True)
            self._open_all(card)
            return
        n = self.mem.note(int(nid)) if nid.isdigit() and len(nid) < 19 else None
        if not n:
            card.text("这条理解已经不在了（可能已经忘掉了）。")
            card.buttons(back)
            return
        cites = n.get("cites") or []
        status = n["status"]
        card.text(_cut(n["text"]))
        card.text(" · ".join(x for x in (
            KIND_NAMES.get(n["kind"], n["kind"]), STATUS.get(status, status),
            CONFIDENCE_NAMES.get(n.get("confidence")) if status == "active" else "",
            "你写的" if n.get("origin") == "user" else "", self._dated(n), f"依据 {len(cites)} 条", _sens(n)) if x),
            caption=True)
        if n.get("why"):
            card.text(_cut("理由：" + str(n["why"])), caption=True)
        newer = self.mem.note(n["superseded_by"]) if status == "superseded" and n.get("superseded_by") else None
        if newer:
            card.text(_cut(f"已经改成了「{newer['text']}」"), caption=True)
            card.buttons(self._go("看改好的", "item", {"id": str(newer["id"])}, variant=None))
        elif status == "rejected":
            card.text("你说过不对，以后不再提。留着是为了不再猜一遍；忘掉以后可能又猜出来。", caption=True)
        settle = {"proposed": (("对", "confirm"), ("不对", "reject")), "observed": (("对", "confirm"), ("不对", "reject")),
                  "past": (("现在还是", "confirm"), ("不对", "reject")), "active": (("不对", "reject"),)}.get(status, ())
        if settle:
            card.buttons(*[dict(button(label, "mem_note", {"note": n["id"], "op": op}), variant="borderless")
                           for label, op in settle])
        if status in LIVE:
            card.text_field("revise", "改写成（旧的说法留着，标为已被取代）", n["text"])
            card.buttons(dict(button("按我改的", "mem_note", {"note": n["id"], "op": "revise", "text": {"path": "/fields/revise"}}),
                              variant="borderless"))
            # the button carries the notes it counted: a family grown or shrunk since is not rejected (note())
            family = sorted(same_family(self.mem, n["id"])) if n["kind"] == "fact" else []
            if len(family) > 1:
                head = fact_head(n.get("topic")) or "其他"
                card.text(f"「{head}」这一类有 {len(family)} 条你还没表态：都不要的话，都标为不对，以后这一类少提。", caption=True)
                card.buttons(dict(button(f"这一类都不要（{len(family)} 条）", "mem_note",
                                         {"note": n["id"], "op": "reject_family", "family": family}), variant="borderless"))
        if status in FORGETTABLE:
            self._sure_box(card)
            card.buttons(self._forget("忘掉", "mem_note", {"note": n["id"], "op": "forget"}))
        # what was folded into it; its own earlier words (the user rewrote them: a note-decision record citing that
        # one) are not a fold to part, they are what it was before
        before = {str(c.get("ref")) for c in cites if c.get("topic") == "note-decision" and c.get("tool") == KEEPER}
        merged = [x for x in self.mem.merged(n["id"]) if str(x["id"]) not in before]
        older = [x for x in self.mem.merged(n["id"]) if str(x["id"]) in before]
        for x in older[:1]:
            card.text(_cut(f"改写前是「{x['text']}」"), caption=True)
        if merged:
            card.divider()
            card.text("并进来的说法：同一件事换了个说法记下的，并在这一条里。不是同一件事的，点「拆出来」。", caption=True)
            for x in merged[:SHOWN]:
                card.text(_cut(x["text"]))
                card.buttons(dict(button("拆出来", "mem_note", {"note": x["id"], "op": "split"}), variant="borderless"))
        card.divider()
        card.text(f"依据 {len(cites)} 条" if cites else "没有依据", caption=True)
        shown, at, pages = self._slice(cites, args)
        for c in shown:
            card.text(_cut(" ".join(str(c.get("text") or "").split())))
            via = (c.get("data") or {}).get("via") if c.get("tool") == KEEPER and isinstance(c.get("data"), dict) else None
            card.text(" · ".join(x for x in (SAID_BY.get((c.get("speaker"), c.get("kind")), c.get("speaker")),
                                             _name(c.get("tool", "")) + (f" · 经{_name(via)}" if via else ""),
                                             _when(c.get("happened_at")), _sens(c)) if x), caption=True)
            line = _data_line(c.get("data"))
            if line:
                card.text(line, caption=True)
        self._pager(card, "item", args, at, pages)
        card.buttons(back)

    # ---- outbox (§3) and its cards (§4) ----------------------------------------------------------------------
    def outbox(self, meta: dict | None = None) -> dict:
        self._forms(meta)
        if self.mem is None:
            return {"items": []}
        return {"items": [self._item(a) for a in self.mem.asks(status=["open"], now=self.now)]}

    def _cites(self, nid) -> list:
        n = self.mem.note(int(nid)) if nid else None
        out = []
        for c in ((n or {}).get("cites") or [])[:CITES_SHOWN]:
            text = " ".join(str(c.get("text") or "").split())
            if len(text) > CITE_CHARS:
                text = text[:CITE_CHARS] + "…"
            if text:
                out.append(f"{_name(c.get('tool', ''))} · {_day(c.get('happened_at'))}：{text}")
        return out

    def _item(self, a: dict) -> dict:
        aid, question, note = a["id"], a["kind"] == "question", a.get("about_note")
        card = Card(f"ask-{aid}")
        card.heading("记忆想问你" if question else "记忆有个建议")
        card.text(a["text"])
        if a.get("why"):
            card.text(a["why"])
        cites = self._cites(note)
        if cites:
            card.text("依据", caption=True)
            for c in cites:
                card.text(c, caption=True)
        elif a.get("evidence"):
            card.text(f"依据：{a['evidence']}", caption=True)
        look = ([self._go("在螺壳记忆里看", "item", {"id": str(note)}, variant=None) if self.nav else
                 button("在螺壳记忆里看", "mem_open", {"note": note})] if note else [])   # the window's page (0.35)
        look.append(dict(button("归档", "mem_reply", {"ask": aid, "choice": "archive"}), variant="borderless"))  # 0.34
        specs = self._answers(card, a)
        if question and note:          # on its card, the words can be put right too
            card.text_field("revise", "不太对的话，改成")
            specs.insert(3, button("按我改的", "mem_reply", {"ask": aid, "choice": "revise", "text": {"path": "/fields/revise"}}))
        card.buttons(*specs, *look)
        urgency = a.get("urgency") if a.get("urgency") in ("urgent", "normal", "low") else "low"
        return {"id": f"ask/{aid}", "kind": a["kind"], "urgency": urgency, "deadline": None,
                "expires": _iso(a.get("expires_at")), "created": _iso(a.get("created_at")),
                "why_now": a.get("why") or "不急，有空看看",
                "title": ("记忆想问：" if question else "记忆建议：") + a["text"][:100],
                "summary": a.get("why") or a["text"][:200], "card": card.messages()}

    # ---- what the user's clicks do (§5) ----------------------------------------------------------------------
    def reply(self, args: dict, meta: dict) -> dict:
        mem = self._writable()
        try:
            aid = int(args["ask"])
        except (TypeError, ValueError):
            raise ToolError("invalid", "不认识这个问题。", reason="unknown") from None
        sid = f"ask-{aid}"
        ask = next((a for a in mem.asks(status=["open"], now=self.now) if a["id"] == aid), None)
        if ask is None:
            return {"text": CHANGED, "card": cards.result_card(sid, CHANGED), "done": True, "result": "changed",
                    "stale": True}
        choice = str(args.get("choice") or "")
        text = args.get("text")
        text = text[0] if isinstance(text, list) and text else text
        text = " ".join(str(text or "").split()) or None
        allowed = ({"useful", "useless", "never"} if ask["kind"] == "suggestion" else
                   {"yes", "no", "past", "revise", "later"} if ask.get("about_note") else {"answer", "later"}) | {"archive"}
        if choice not in allowed:
            raise ToolError("invalid", "不认识这个回答。", reason="unknown")
        if choice in ("revise", "answer") and not text:
            raise ToolError("invalid", "先在上面写好。", reason="empty_text")
        if text and never_kept(text):                # the card stays: the user changes it and clicks again
            raise ToolError("invalid", NOT_KEPT, reason="secret")
        gone = False                                 # decided, superseded or forgotten meanwhile: reply only closes it
        if ask["kind"] == "question" and ask.get("about_note") and choice in ("yes", "no", "past", "revise", "later", "archive"):
            n = mem.note(ask["about_note"])
            gone = not n or n["status"] not in ("proposed", "observed", "active", "past")
        try:
            mem.reply(aid, choice, text, now=self.now)
        except ValueError:
            gone = True
        if gone:
            return {"text": CHANGED, "card": cards.result_card(sid, CHANGED), "done": True, "result": "changed",
                    "stale": True}
        said = revised(text, SAID["revise"]) if choice == "revise" else SAID.get(choice, "记下了。")
        out = {"result": choice, "stale": False}       # what was done, for the window's own words (0.44)
        if choice in ("revise", "answer"):
            out["answer"] = text           # the user's words ("text" is the sentence)
        if choice == "later":
            out["days"] = LATER_DAYS
        if choice == "answer" and str(ask.get("key") or "").startswith(SAME_PERSON):   # 是不是同一个人 (0.39)
            said = "记下了：是同一个人，已经并成一个。" if text == SAME_YES else "记下了：不是同一个人，以后不再问。"
            out["same"] = text == SAME_YES
        return dict(out, text=said, card=cards.result_card(sid, said), done=True)

    def note(self, args: dict, meta: dict) -> dict:
        """A click on a page: the window reads the page again afterwards, so the answer is a sentence. Besides
        confirm, reject and forget (0.35, as on the memory's own page): revise (`text`, the new words), split (`note`
        is one folded into another: it stands on its own again, a guess) and reject_family (「这一类都不要」: `family`
        the notes the page counted; a family that changed since is not touched). One the user said no to can still be
        forgotten."""
        mem = self._writable()
        op = args.get("op")
        if op not in NOTE_DONE:
            raise ToolError("invalid", "不认识这个操作。", reason="unknown")
        try:
            n = mem.note(int(args["note"]))
        except (TypeError, ValueError, OverflowError):
            n = None
        if op == "split":
            if not n or n["status"] != "superseded":
                raise ToolError("stale", CHANGED, reason="changed")
            try:
                mem.split(n["id"], now=self.now)
            except ValueError:                       # superseded by a rewrite, not folded in
                raise ToolError("stale", CHANGED, reason="changed") from None
            return {"text": NOTE_DONE[op], "result": op, "note": n["id"]}
        if not n or n["status"] not in (FORGETTABLE if op == "forget" else LIVE):
            raise ToolError("stale", CHANGED, reason="changed")
        if op == "forget":
            if args.get("sure") is not True:
                raise ToolError("invalid", "先勾上「我知道删了找不回来」。", reason="unconfirmed")
            mem.forget(n["id"])
        elif op == "revise":
            text = args.get("text")
            text = text[0] if isinstance(text, list) and text else text
            text = " ".join(str(text or "").split())[:200]
            if not text:
                raise ToolError("invalid", "先在上面写好。", reason="empty_text")
            if text == n["text"]:
                raise ToolError("invalid", "和原来的一样，改一下再点。", reason="same_text")
            if never_kept(text):                     # the page stays: the user changes it and clicks again
                raise ToolError("invalid", NOT_KEPT, reason="secret")
            try:
                mem.revise(n["id"], text, sensitive=sensitive_kinds(text), now=self.now)
            except ValueError:
                raise ToolError("stale", CHANGED, reason="changed") from None
            return {"text": revised(text, NOTE_DONE["revise"]), "result": op, "note": n["id"], "new_text": text}
        elif op == "reject_family":
            shown = args.get("family")
            if not isinstance(shown, list) or not 1 < len(shown) <= 5000 \
                    or not all(isinstance(i, int) and not isinstance(i, bool) for i in shown):
                raise ToolError("invalid", "不认识这个操作。", reason="unknown")
            family = sorted(same_family(mem, n["id"])) if n["kind"] == "fact" else []
            if len(family) < 2:
                raise ToolError("stale", CHANGED, reason="changed")
            if family != sorted(set(shown)):         # grown or shrunk since the page counted them: none are touched
                raise ToolError("stale", FAMILY_CHANGED, reason="family_changed")
            done = 0
            for i in family:                         # just the ones the button said (Memory.reject_family would count again)
                try:
                    mem.reject(i, now=self.now)
                except ValueError:                   # settled in the meantime
                    continue
                done += 1
            return {"text": NOTE_DONE[op].format(n=done), "result": op, "note": n["id"], "n": done, "of": len(family)}
        elif op == "confirm" and n["status"] == "past":
            mem.confirm(n["id"], now=self.now)
            return {"text": "记下了：现在还是。", "result": op, "note": n["id"], "was": "past"}
        else:
            getattr(mem, op)(n["id"], now=self.now)
        return {"text": NOTE_DONE[op], "result": op, "note": n["id"]}

    def archive(self, args: dict, meta: dict) -> dict:
        """A click on the 想问的 page (0.34): archive what the memory asks ("archive"), or put it back ("back").
        `asks` are the ones the page showed: 全部归档 takes just those, not what came in after."""
        mem = self._writable()
        op, ids = args.get("op"), args.get("asks")
        if op not in ("archive", "back") or not isinstance(ids, list) or not ids or len(ids) > 500 \
                or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
            raise ToolError("invalid", "不认识这个操作。", reason="unknown")
        done = 0
        open_ = {a["id"] for a in mem.asks(status=["open"], now=self.now)} if op == "archive" else set()
        for aid in dict.fromkeys(ids):
            try:
                if op == "archive":
                    if aid not in open_:                        # answered meanwhile, or past its time: as on a card
                        continue
                    mem.reply(aid, "archive", now=self.now)    # one about a note settled meanwhile is just closed
                else:
                    mem.unarchive(aid, now=self.now)
            except ValueError:                                  # answered, archived or put back meanwhile
                continue
            done += 1
        if not done:
            raise ToolError("stale", CHANGED, reason="changed")
        out = {"result": op, "n": done, "of": len(dict.fromkeys(ids))}
        if op == "archive":
            return dict(out, text=("归档了" + (f" {done} 件" if len(ids) > 1 else "") + "。不算回答，记忆也不会自己再问。"))
        return dict(out, text=("放回去了" + (f" {done} 件" if len(ids) > 1 else "") + "，会回到「今天」里。"))

    def forget_tool(self, args: dict, meta: dict) -> dict:
        mem = self._writable()
        tool = str(args.get("tool") or "")
        if tool == KEEPER or tool not in {s["tool"] for s in mem.sources()}:
            raise ToolError("stale", "这个应用没有往记忆里写过东西。", reason="no_share")
        if args.get("sure") is not True:
            raise ToolError("invalid", "先勾上「我知道删了找不回来」。", reason="unconfirmed")
        gone = mem.forget_tool(tool)
        return {"text": f"忘掉了{_name(tool)}写的：记录 {gone.get('records', 0)} 条，理解 {gone.get('notes', 0)} 条。",
                "result": "forget_tool", "tool": tool, "records": int(gone.get("records", 0)), "notes": int(gone.get("notes", 0))}

    def learn(self, args: dict, meta: dict) -> dict:
        """设置's switch (0.38): stop the memory learning from a tool (`on` false), or let it learn again (true)."""
        mem = self._writable()
        tool = str(args.get("tool") or "")
        on = args.get("on")
        if not isinstance(on, bool):
            raise ToolError("invalid", "不认识这个操作。", reason="unknown")
        stopped = {s["tool"] for s in mem.stopped()}
        if tool == KEEPER or tool not in stopped | {s["tool"] for s in mem.sources()}:
            raise ToolError("stale", "这个应用没有往记忆里写过东西。", reason="no_share")
        name = _name(tool)
        if on:
            mem.resume_learning(tool)
            return {"text": f"记忆又从{name}学了。", "result": "learn", "tool": tool, "on": True}
        mem.stop_learning(tool, now=self.now)
        return {"text": f"记忆以后不再从{name}学。已经记下的留着；要删，点「忘掉{name}写的」。", "result": "learn",
                "tool": tool, "on": False}

    def person(self, args: dict, meta: dict) -> dict:
        """A click on the 人 page (0.31): not a person (a list, a shop's desk), or forget this person; on one
        person's page (0.35, as on the memory's own page) rename (`name`), merge another into this one (`other`, from
        the page's choice) and part a name or address off (`alias`)."""
        mem = self._writable()
        op = args.get("op")
        if op not in PERSON_OPS:
            raise ToolError("invalid", "不认识这个操作。", reason="unknown")
        people = mem.entities(kind="person")
        e = next((x for x in people if x["id"] == args.get("person")), None)
        if e is None:
            raise ToolError("stale", CHANGED, reason="changed")
        if op == "reject":
            mem.reject_person(e["id"], now=self.now)
            return {"text": f"记下了：「{e['name']}」不是一个人，以后不再当成人。", "result": op, "person": e["id"],
                    "name": e["name"]}
        if op == "rename":
            name = args.get("name")
            name = " ".join(str((name[0] if isinstance(name, list) and name else name) or "").split())[:60]
            if not name:
                raise ToolError("invalid", "先在上面写好名字。", reason="empty_text")
            if never_kept(name):
                raise ToolError("invalid", NOT_KEPT, reason="secret")
            if name == e["name"]:
                raise ToolError("invalid", "和原来的名字一样，改一下再点。", reason="same_text")
            try:
                mem.rename_person(e["id"], name, now=self.now)
            except ValueError:
                raise ToolError("invalid", "先在上面写好名字。", reason="empty_text") from None
            return {"text": f"改好了：以后就叫「{name}」。", "result": op, "person": e["id"], "name": name,
                    "was": e["name"]}
        if op == "merge":
            other = args.get("other")
            other = str((other[0] if isinstance(other, list) and other else other) or "")
            if not other:
                raise ToolError("invalid", "先选一个人。", reason="no_choice")
            o = next((x for x in people if str(x["id"]) == other and x["id"] != e["id"]), None)
            if o is None:
                raise ToolError("stale", CHANGED, reason="changed")
            mem.merge_people(e["id"], o["id"], now=self.now)
            return {"text": f"并成一个人了：「{o['name']}」并进了「{e['name']}」。", "result": op, "person": e["id"],
                    "name": e["name"], "other": o["id"], "other_name": o["name"]}
        if op == "split":
            alias = str(args.get("alias") or "")
            a = next((x for x in e["aliases"] if alias and alias in (x.get("address"), x.get("name"))), None)
            if a is None:
                raise ToolError("stale", CHANGED, reason="changed")
            if args.get("sure") is not True:         # one click used to part it: now the box first, as 忘掉 has
                raise ToolError("invalid", f"先勾上「{APART}」。", reason="unconfirmed")
            try:
                mem.split_person(e["id"], {"address": a["address"]} if a.get("address") == alias else {"name": a["name"]},
                                 now=self.now)
            except ValueError:                       # the last name it has, or gone meanwhile
                raise ToolError("stale", CHANGED, reason="changed") from None
            return {"text": f"拆开了：「{alias}」成了另一个人。", "result": op, "person": e["id"], "name": e["name"],
                    "alias": alias}
        if args.get("sure") is not True:
            raise ToolError("invalid", "先勾上「我知道删了找不回来」。", reason="unconfirmed")
        mem.forget_person(e["id"])
        return {"text": f"从记忆里忘掉了{e['name']}。", "result": op, "person": e["id"], "name": e["name"]}

    def forget_all(self, args: dict, meta: dict) -> dict:
        mem = self._writable()
        said = args.get("confirm")
        said = said[0] if isinstance(said, list) and said else said
        if str(said or "").strip() != CLEAR_WORD:
            raise ToolError("invalid", f"要清空整份记忆，请输入「{CLEAR_WORD}」。", reason="wrong_word")
        mem.forget_all()
        return {"text": "整份记忆清空了。", "result": "forget_all"}

    def open(self, args: dict, meta: dict) -> dict:
        """The whole memory's page, at one note, at 最近记下的 or at 人: it only opens (§5, on the Mac)."""
        from . import ui
        if not os.path.exists(self.path):
            raise ToolError("not_ready", "还没有记忆。", reason="empty")
        note, page = args.get("note"), args.get("page")
        try:
            url = ui.ensure(self.path)
        except TooNew:
            raise ToolError("failed", "这份记忆是更新版本的螺壳记忆写的，请更新螺壳。", reason="too_new") from None
        except (OSError, RuntimeError):
            raise ToolError("failed", "整份记忆的页面没能打开。", reason="open_failed") from None
        ui.webbrowser.open(url + ui._at(int(note) if isinstance(note, int) else None, page if page in ("recent", "people") else None))
        return {"text": "在螺壳记忆里打开了。", "result": "opened"}

    def ack(self, args: dict, meta: dict) -> dict:
        """outbox_ack (§3): nothing to keep. An answered one is closed by mem_reply; one the user put down
        (dismissed) stays open in the memory, and the agent keeps it put down."""
        return {"text": "好。"}


def why_data(why) -> dict | None:
    """A note's reason as a code and its numbers (WHY_FORMS, 0.44); `waiting` when the memory waits for the user's
    yes (「，先等你确认」). None when it is none of the forms the memory and luoke-mail write."""
    why = str(why or "")
    for pat, code in WHY_FORMS:
        m = pat.search(why)
        if m:
            out = {"code": code}
            for k, v in m.groupdict().items():
                if v is not None:
                    out[k] = int(v) if v.isdigit() else v
            out["waiting"] = why.endswith("先等你确认")
            return out
    return None


def _side_by_side(notes: list) -> list:
    """Facts on one topic next to each other, each saying how many others there are (`alike`), as the memory's own
    page lists them (ui._together): they may be one thing said several times; the user keeps what is right (0.36)."""
    from .ui import _together
    return _together([dict(n) for n in notes])


def _relations(e: dict) -> str:
    """同事、合作方（以前）: what the user's mail says this person is to them."""
    return "、".join(dict.fromkeys(r["relation"] + ("（以前）" if r["status"] == "past" else "") for r in e["relations"]))


def _contact(c: dict | None) -> str:
    """最近一次 2026年10月，9 个月共 34 封: what writing to someone says (0.31)."""
    if not c:
        return ""
    y, m = c["last"].split("-")
    talk = "、".join(t["text"] for t in c.get("together") or [])
    return (("很久没联系 · " if c.get("lapsed") else "") + f"最近一次 {y}年{int(m)}月，{c['months']} 个月共 {c['count']} 封"
            + (f" · 常谈 {talk}" if talk else ""))


def _wrote_to(c: dict | None) -> str:
    """你写信给的人，最近一次在 2026年10月，常谈 主控: a person's sentence when nothing else is known (0.37)."""
    if not c:
        return ""
    y, m = c["last"].split("-")
    talk = "、".join(t["text"] for t in c.get("together") or [])
    return (("很久没联系了，" if c.get("lapsed") else "") + f"你写信给的人，最近一次在 {y}年{int(m)}月"
            + (f"，常谈 {talk}" if talk else ""))


def _also(e: dict) -> str:
    other = [a.get("name") or a.get("address") for a in e["aliases"]]
    other = [x for x in dict.fromkeys(other) if x and x != e["name"]]
    return ("也叫 " + "、".join(other[:4])) if other else ""


def server(path: str, now: str | None = None) -> tuple:
    """The ToolServer for one request, and the Tool behind it (close it when done)."""
    t = Tool(path, now)
    s = ToolServer(ACCESSORY, __version__)
    s.resource(outbox_uri(ACCESSORY), lambda args, meta: t.outbox(meta), name="记忆想问的事和建议", request=True)
    s.resource("outbox", lambda args, meta: t.outbox(meta), name="记忆想问的事和建议", request=True)
    s.resource("summary", t.summary, name="概览")
    for name in DATA_NAMES:       # raw data for luoke-agent to build the pages from (ADR 0028, 0.40)
        s.resource(f"data/{name}", lambda args, meta, name=name: t.data(name, args), name=f"数据：{name}", request=True)
    for pid, title in PAGES:      # with arguments, for a core that reads pages so (pageArgs, 0.35)
        s.resource(f"page/{pid}", lambda args, meta, pid=pid: t.page(pid, args, meta), name=title, request=True)
    s.tool("mem_reply", t.reply, title="交回回答", read_only=False,
           description="把用户在卡片上的回答交回记忆：choice 是 yes / no / past / revise / later / answer / useful / useless / never / archive（归档）",
           input_schema={"type": "object", "required": ["ask", "choice"], "properties": {
               "ask": {"type": "integer"}, "choice": {"type": "string"}, "text": {"type": "string"}}})
    s.tool("mem_note", t.note, title="确认、否定、改写、拆出或忘掉一条", read_only=False, destructive=True,
           description="op：confirm（对；以前的事是「现在还是」）、reject（不对）、forget（忘掉，要 sure；说过不对的也能忘掉）、"
                       "revise（改写成 text）、split（把并进别的那条里的 note 拆出来）、"
                       "reject_family（这一类都不要；family 是页上数的那几条，这一类变了就一条都不动）",
           input_schema={"type": "object", "required": ["note", "op"], "properties": {
               "note": {"type": "integer"}, "op": {"type": "string", "enum": list(NOTE_DONE)}, "sure": {"type": "boolean"},
               "text": {"type": "string"}, "family": {"type": "array", "items": {"type": "integer"}}}})
    s.tool("mem_forget_tool", t.forget_tool, title="忘掉某个应用写的", read_only=False, destructive=True,
           input_schema={"type": "object", "required": ["tool", "sure"], "properties": {
               "tool": {"type": "string"}, "sure": {"type": "boolean"}}})
    s.tool("mem_learn", t.learn, title="不再从某个应用学，或者再从它学", read_only=False,
           description="on 为 false：记忆以后不收这个应用写来的（已经记下的留着）；true：再从它学",
           input_schema={"type": "object", "required": ["tool", "on"], "properties": {
               "tool": {"type": "string"}, "on": {"type": "boolean"}}})
    s.tool("mem_forget_all", t.forget_all, title="清空整份记忆", read_only=False, destructive=True,
           input_schema={"type": "object", "required": ["confirm"], "properties": {"confirm": {"type": "string"}}})
    s.tool("mem_person", t.person, title="改名、并成一个、拆开、不是一个人，或者忘掉这个人", read_only=False, destructive=True,
           description="op：rename（改成 name）、merge（other 那个人并进来）、split（叫法或地址 alias 拆成另一个人）、"
                       "reject（不是一个人）、forget（忘掉，要 sure）",
           input_schema={"type": "object", "required": ["person", "op"], "properties": {
               "person": {"type": "integer"}, "op": {"type": "string", "enum": list(PERSON_OPS)},
               "sure": {"type": "boolean"}, "name": {"type": "string"},
               "other": {"type": "array", "items": {"type": "string"}}, "alias": {"type": "string"}}})
    s.tool("mem_archive", t.archive, title="归档或放回", read_only=False,
           description="把记忆想问的事、建议归档（op: archive，不算回答、不会自己再问），或者放回去（op: back）；asks 是编号",
           input_schema={"type": "object", "required": ["op", "asks"], "properties": {
               "op": {"type": "string", "enum": ["archive", "back"]},
               "asks": {"type": "array", "items": {"type": "integer"}, "minItems": 1}}})
    s.tool("mem_open", t.open, title="打开整份记忆",
           description="在 Mac 上打开螺壳记忆的页面；note 是某一条，page 是 recent 时打开最近记下的，people 时打开「人」",
           input_schema={"type": "object", "properties": {"note": {"type": "integer"}, "page": {"type": "string"}}},
           meta={"ai.luoke/where": "mac"})
    s.tool("outbox_ack", t.ack, title="记下说过了", input_schema={"type": "object", "required": ["id", "state"], "properties": {
        "id": {"type": "string"}, "state": {"type": "string"}}})
    return s, t
