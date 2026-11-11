"""What the memory tells luoke-agent and what it lets the agent do for the user: the tool protocol (luoke-agent
docs/工具协议.md, version 1). The memory has no window of its own in 螺壳's main window; 螺壳 starts
`python3 -m luoke_mem mcp` for each request (§2a, stdio), and the agent reads:

- `luoke://luoke-mem/outbox` (or `outbox`): what the memory would like to ask, each with its card (§3, §4). Whether
  to ask, how many a day and when again after 以后再说 stay the memory's (top-level ADR 0015, learn.ruminate); the
  agent picks the moment and hands the user's click back (`mem_reply`).
- `summary` and `page/<id>` (§1a): the overview, what the memory would like to ask (and what was archived), the
  guesses to settle, what is kept, the people, what each tool wrote, and one understanding with all its evidence.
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

import os
import sqlite3
import time

from . import __version__, cards
from .cards import Card, button
from .mcp import MAX_ARG, META_CAPABILITIES, ToolError, ToolServer, outbox_uri
from .memory import (CONFIDENCE_NAMES, KEEPER, KIND_NAMES, NOTE_KINDS, TOOL_NAMES, TooNew, WholeMemory, answer_says, fact_head,
                     same_family)
from .sensitive import SENSITIVE_KINDS, never_kept, sensitive_kinds

ACCESSORY = "luoke-mem"
PAGES = (("overview", "概览"), ("asks", "想问的"), ("guesses", "猜测"), ("kept", "记下的"), ("people", "人"),
         ("sources", "各应用写的"), ("item", "一条理解"))        # item: one understanding, reached from a button (0.35)
HIDDEN = {"item"}              # pages only buttons go to (agent.open_page), not drawn as tabs (tool protocol §1a hidden)
REPORTS = ({"kind": "question", "title": "记忆想问的事", "urgency": "normal"},
           {"kind": "suggestion", "title": "记忆的建议", "urgency": "normal"})
ACTIONS = ({"name": "mem_reply", "title": "交回你对记忆的问题、建议的回答", "writes": True},
           {"name": "mem_note", "title": "确认、否定、改写、拆出或忘掉记忆里的一条", "writes": True},
           {"name": "mem_forget_tool", "title": "忘掉某个应用写进记忆的", "writes": True},
           {"name": "mem_forget_all", "title": "清空整份记忆", "writes": True},
           {"name": "mem_person", "title": "给记忆里的人改名、并成一个、拆开，说不是一个人，或者忘掉这个人", "writes": True},
           {"name": "mem_archive", "title": "把记忆想问的事、建议归档，或者放回去", "writes": True})
CLEAR_WORD = "清空"            # as on the memory's own page
ASK_KINDS = {"question": "想问你", "suggestion": "建议"}
DAYS = 14                      # how far back the overview counts what each tool wrote
RECENT_DAYS = 30               # 最近记下的, as on the page (ADR 0011)
SHOWN = 15                     # notes on one page at most: a card holds 200 components; the rest on the memory's page
BIG = 30                       # on a page of a core that draws up to 400 components (bigPages)
CITES_SHOWN, CITE_CHARS = 3, 120
TASTE = "taste"
LISTED = tuple(k for k in NOTE_KINDS if k != TASTE)   # what 记下的 counts as what is known of the user (全部)
KINDS_SHOWN = LISTED + (TASTE,)                        # ... and a button of its own for the digest's taste (0.36)
VIEWS = {"recent": "最近记下的", "past": "以前的事", "rejected": "说过不对的"}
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


def capabilities() -> dict:
    """The manifest's `capabilities` (§1, §1a), in packaging/accessory.json from 0.35 on: 螺壳 starts the memory
    as a tool of its own (§2a, `commands.mcp`). A 螺壳 that cannot start it yet says the memory is not running."""
    return {"protocol": 1, "transport": "stdio", "reports": [dict(r) for r in REPORTS],
            "actions": [dict(a) for a in ACTIONS],
            "service": {"summary": True, "pages": [dict({"id": i, "title": t}, **({"hidden": True} if i in HIDDEN else {}))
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
        self._mem = None
        self.nav = False               # the core reads pages with arguments and draws agent.open_page with them
        self.big = False               # ... and draws pages of up to 400 components
        self.long = frozenset()        # this page's arguments dropped for being longer than MAX_ARG (a search)

    def _forms(self, meta) -> None:
        got = features(meta)
        self.nav = "pageArgs" in got
        self.big = self.nav and "bigPages" in got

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
                self.problem = "这份记忆是更新版本的螺壳记忆写的，请更新螺壳。"
            except RuntimeError:                  # a symbolic link beside it (memory._no_links)
                self.problem = "记忆文件旁边有符号链接，为了安全没有打开。"
            except sqlite3.OperationalError as e:
                self.problem = ("别的应用正在写记忆，过一会儿再试。" if "locked" in str(e) else
                                "记忆文件读不了，可能坏了。")
            except sqlite3.DatabaseError:
                self.problem = "记忆文件读不了，可能坏了。"
        return self._mem

    def close(self) -> None:
        if self._mem is not None:
            self._mem.close()
            self._mem = None

    def _writable(self) -> WholeMemory:
        if self.mem is None:
            raise ToolError("not_ready", self.problem or "还没有记忆。")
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
        """The guesses the user may settle, newest first, and how many others wait for more evidence."""
        if self.mem is None:
            return [], 0
        others = self._others()
        notes = self.mem.notes(status=["proposed", "observed"])
        return [n for n in notes if n["id"] not in others], len(others)

    def _kept(self) -> list:
        return self.mem.notes(kinds=[k for k in NOTE_KINDS if k != "taste"]) if self.mem else []

    def _cited(self) -> dict:
        with self.mem._lock:
            return dict(self.mem.db.execute("SELECT note_id, COUNT(*) FROM cites GROUP BY note_id").fetchall())

    # ---- summary ---------------------------------------------------------------------------------------------
    def summary(self) -> dict:
        if self.mem is None:
            return {"count": 0, "text": self.problem or "还没有记下什么。"}
        guesses, _ = self._guesses()
        kept = len(self._kept())
        if not kept and not guesses:
            return {"count": 0, "text": "还没有记下什么。"}
        text = f"记下了 {kept} 条" + (f"，有 {len(guesses)} 条猜测等你确认" if guesses else "")
        return {"count": len(guesses), "text": text + "。"}

    # ---- pages (§1a) -----------------------------------------------------------------------------------------
    def page(self, pid: str, args: dict | None = None, meta: dict | None = None) -> list:
        """One page. `args` (`page/<id>?…`) count only when the core reads pages with them (pageArgs): an older one
        never sends them, and nothing is drawn that it would not follow."""
        self._forms(meta)
        self.long = frozenset(getattr(args, "too_long", ())) if self.nav else frozenset()
        args = dict(args or {}) if self.nav else {}
        card = Card(pid)
        card.heading(dict(PAGES)[pid])
        if self.mem is None:
            card.text(self.problem or "还没有记下什么。各应用用起来以后，记忆会从你打的字、发的邮件里慢慢记下关于你的事。")
        else:
            getattr(self, "_page_" + pid)(card, args)
        return card.messages()

    # -- going to a page of the memory's own (agent.open_page, §5) and paging -----------------------------------
    def _go(self, label: str, page: str, args: dict | None = None, variant: str | None = "borderless") -> dict:
        ctx: dict = {"page": page}
        args = {k: v for k, v in (args or {}).items() if v not in (None, "")}
        if args:
            ctx["args"] = args
        spec = button(label, "agent.open_page", ctx)
        if variant:
            spec["variant"] = variant
        return spec

    def _look(self, nid) -> dict:
        """看依据: the understanding's own page."""
        return self._go("看依据", "item", {"id": str(nid)})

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

    def _note_lines(self, card: Card, notes: list, actions: tuple, cited: dict, *, source: bool = False) -> None:
        """Each note: its words, what it is, its buttons. With page arguments `notes` is already the page's part and
        each has 看依据; without, at most SHOWN and a line for the rest."""
        for n in notes if self.nav else notes[:SHOWN]:
            card.text(n["text"])
            card.text(" · ".join(x for x in (KIND_NAMES.get(n["kind"], n["kind"]), n.get("source") if source else "",
                                             f"依据 {cited.get(n['id'], 0)} 条", self._dated(n),
                                             f"可能和上下 {n['alike']} 条是同一件" if n.get("alike") else "") if x),
                      caption=True)
            specs = [dict(button(label, "mem_note", dict({"note": n["id"], "op": op},
                                                         **({"sure": {"path": "/checks/sure"}} if op == "forget" else {}))),
                          variant="borderless") for label, op in actions]
            if self.nav:
                specs.append(self._look(n["id"]))
            card.buttons(*specs)
        if not self.nav and len(notes) > SHOWN:
            card.text(f"还有 {len(notes) - SHOWN} 条，在整份记忆里看。", caption=True)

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
        guesses, others = self._guesses()
        kept = self._kept()
        card.text(self.summary()["text"])
        card.text(self._learned(), caption=True)
        by = {}
        for n in kept:
            by[n["kind"]] = by.get(n["kind"], 0) + 1
        if by and self.nav:
            card.buttons(*[self._go(f"{KIND_NAMES.get(k, k)} {by[k]}", "kept", {"kind": k}) for k in NOTE_KINDS if k in by])
        elif by:
            card.text(" · ".join(f"{KIND_NAMES.get(k, k)} {by[k]}" for k in NOTE_KINDS if k in by), caption=True)
        if guesses and self.nav:
            card.buttons(self._go(f"去确认 {len(guesses)} 条猜测", "guesses", variant=None))
        recent = self.mem.recent(since=self._since(RECENT_DAYS), limit=5)
        if recent:
            card.divider()
            card.text("最近记下的（没问你就记下的，不对就在「记下的」里点「不对」）", caption=True)
            for n in recent:
                card.text(n["text"])
                card.text(" · ".join(x for x in (KIND_NAMES.get(n["kind"], n["kind"]), n.get("source"),
                                                 _day(n.get("formed_at"))) if x), caption=True)
            if self.nav:
                card.buttons(self._go("查看全部和依据", "kept", {"view": "recent"}, variant=None))
        wrote = {}
        for row in self.mem.daily(self._first_day()):
            wrote[row["tool"]] = wrote.get(row["tool"], 0) + row["count"]
        card.divider()
        if wrote:
            card.text(f"最近 {DAYS} 天各应用记下的", caption=True)
            for tool in sorted(wrote, key=lambda t: (-wrote[t], t)):
                card.text(f"{_name(tool)}：{wrote[tool]} 条")
                if self.nav:
                    card.buttons(self._go("看每天记了什么", "sources", {"tool": tool}))
        else:
            card.text(f"最近 {DAYS} 天没有应用往记忆里写东西。", caption=True)
        self._others_line(card, others)
        self._open_all(card)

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
            return "还没有归纳过，会在你不用电脑时进行。"
        said = str(kept.get("typing.last_outcome") or "")
        return _cut(f"上次归纳：{_when(time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(at)))}" + (f"，{said}" if said else ""))

    def _others_line(self, card: Card, others: int) -> None:
        """The guesses read off others' letters: a line, and with page arguments a way to their list (0.35)."""
        if not others:
            return
        card.text(f"另有 {others} 条从别人来信里读到的，还在攒证据，不用你管。", caption=True)
        if self.nav:
            card.buttons(self._go(f"看这 {others} 条", "guesses", {"from": "others"}))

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
        if self.nav and args.get("from") == "others":
            return self._from_others(card, args)
        guesses, others = self._guesses()
        card.text("猜测不拿来用；你点「对」，螺壳的工具才会用它。点「不对」，以后不再提。", caption=True)
        if not guesses:
            card.text("没有等你确认的猜测。")
        if self.nav:
            guesses = _side_by_side(guesses)
        shown, at, pages = self._slice(guesses, args) if self.nav else (guesses, 1, 1)
        self._note_lines(card, shown, (("对", "confirm"), ("不对", "reject")), self._cited())
        if self.nav:
            self._pager(card, "guesses", args, at, pages)
        self._others_line(card, others)
        self._open_all(card, "在整份记忆里看依据")

    def _from_others(self, card: Card, args: dict) -> None:
        """The guesses read off others' letters (`from: others`, 0.35), as the memory's own page lists them apart:
        never used, never asked about; the user may still settle one."""
        ids = self._others()
        notes = [n for n in self.mem.notes(status=["proposed", "observed"]) if n["id"] in ids]
        card.text("从别人来信里读到的，还在攒证据：记忆不拿来用，也不会来问你。觉得对或不对，现在点也行。", caption=True)
        if not notes:
            card.text("现在没有。")
        shown, at, pages = self._slice(notes, args)
        self._note_lines(card, shown, (("对", "confirm"), ("不对", "reject")), self._cited())
        self._pager(card, "guesses", args, at, pages)
        card.buttons(self._go("回到猜测", "guesses", variant=None))

    def _page_kept(self, card: Card, args: dict) -> None:
        """What is kept; with page arguments (0.35) by kind (`kind`), 最近记下的 or 以前的事 (`view`), searched (`q`)
        and page by page (`p`)."""
        kept = self._kept()
        if not self.nav:
            card.text("螺壳的工具会用这些。不对的点「不对」，以后不再提；「忘掉」连它的依据一起删掉，删了找不回来。", caption=True)
            if not kept:
                card.text("还没有记下的。")
            else:
                card.checkbox("sure", "我知道删了找不回来")
            self._note_lines(card, kept, (("不对", "reject"), ("忘掉", "forget")), self._cited())
            self._open_all(card)
            return
        view = args.get("view") if args.get("view") in VIEWS else None
        kind = args.get("kind") if args.get("kind") in KINDS_SHOWN and not view else None
        q = " ".join(str(args.get("q") or "").split())
        past = self.mem.notes(kinds=list(KINDS_SHOWN), status=["past"])
        rejected = self.mem.notes(kinds=list(KINDS_SHOWN), status=["rejected"])
        tastes = self.mem.notes(kinds=[TASTE])
        by: dict = {TASTE: len(tastes)}
        for n in kept:
            by[n["kind"]] = by.get(n["kind"], 0) + 1
        card.buttons(*[self._go(f"全部 {len(kept)}", "kept")]
                     + [self._go(f"{KIND_NAMES.get(k, k)} {by[k]}", "kept", {"kind": k}) for k in KINDS_SHOWN if by.get(k)]
                     + [self._go(VIEWS["recent"], "kept", {"view": "recent"})]
                     + ([self._go(f"{VIEWS['past']} {len(past)}", "kept", {"view": "past"})] if past else [])
                     + ([self._go(f"{VIEWS['rejected']} {len(rejected)}", "kept", {"view": "rejected"})] if rejected else []))
        if view == "recent":
            notes, actions = self.mem.recent(since=self._since(RECENT_DAYS), limit=1000), (("不对", "reject"), ("忘掉", "forget"))
            card.text(f"最近 {RECENT_DAYS} 天里没问你就记下的，已经在用。不对的点「不对」，以后不再提。", caption=True)
        elif view == "past":
            notes, actions = past, (("现在还是", "confirm"), ("不对", "reject"))
            card.text("很久没再见到依据，不当成现在的事用。现在还是的点「现在还是」，不对的点「不对」。", caption=True)
        elif view == "rejected":       # kept so the same guess is not raised again; the user may still delete one
            notes, actions = rejected, (("忘掉", "forget"),)
            card.text("你说过不对的：不拿来用，也不再提，留着是为了不再猜一遍。「忘掉」连它的依据一起删掉，删了找不回来，"
                      "以后可能又猜出来。", caption=True)
        elif kind == TASTE:            # the digest's, not what is known of the user: not among 全部 (0.36)
            notes, actions = tastes, (("不对", "reject"), ("忘掉", "forget"))
            card.text("邮件助手挑订阅精选时参考这些；它们只管精选挑什么，不算关于你的了解，所以不在「全部」里。"
                      "不对的点「不对」；「忘掉」连它的依据一起删掉，删了找不回来。", caption=True)
        else:
            notes, actions = [n for n in kept if not kind or n["kind"] == kind], (("不对", "reject"), ("忘掉", "forget"))
            card.text("螺壳的工具会用这些。不对的点「不对」，以后不再提；「忘掉」连它的依据一起删掉，删了找不回来。", caption=True)
        keep = {"view": view} if view else {"kind": kind} if kind else {}
        self._search(card, "kept", keep, q)
        if q:
            notes = [n for n in notes if self._matches(n["text"], q)]
        notes = _side_by_side(notes)
        what = VIEWS.get(view) or (KIND_NAMES.get(kind, kind) if kind else "全部")
        card.text(f"{what}" + (f" · 搜「{q}」" if q else "") + f" · {len(notes)} 条", caption=True)
        if not notes:
            card.text("没有找到。" if q else "这里还没有。")
        elif any(op == "forget" for _, op in actions):
            card.checkbox("sure", "我知道删了找不回来")
        shown, at, pages = self._slice(notes, args)
        self._note_lines(card, shown, actions, self._cited(), source=view == "recent")
        self._pager(card, "kept", args, at, pages)

    def _page_people(self, card: Card, args: dict) -> None:
        people = self.mem.entities(kind="person")
        if self.nav and args.get("id"):
            return self._person(card, people, args)
        if self.nav:
            card.text("你写信给的人，和你在发出的邮件里写到的人：同一个人的几种叫法、邮箱地址和关于这个人的事放在一起。"
                      "人名会给语音输入当热词。点「详细」能改名、把两个并成一个、把某个叫法拆出去。", caption=True)
        else:
            card.text("你写信给的人，和你在发出的邮件里写到的人：同一个人的几种叫法、邮箱地址和关于这个人的事放在一起。人名会给语音输入当热词。改名、两个并成一个、拆开，在整份记忆里做。", caption=True)
        if not people:
            card.text("还没有。各应用用起来以后，记忆会从你发出的邮件里认出你常写信给的人。")
        q = " ".join(str(args.get("q") or "").split())
        if self.nav and people:
            self._search(card, "people", {}, q)
            if q:
                people = [e for e in people if self._matches(e["name"] + " " + _also(e) + " " + _relations(e), q)]
                if not people:
                    card.text("没有找到。")
        if people:
            card.checkbox("sure", "我知道删了找不回来")
        shown, at, pages = self._slice(people, args) if self.nav else (people[:SHOWN], 1, 1)
        for e in shown:
            card.text(e["name"])
            card.text(" · ".join(x for x in (_relations(e), _also(e), "猜测" if e["status"] == "proposed" else "",
                                             _contact(e.get("contact")), f"关于这个人的 {e['notes']} 条") if x), caption=True)
            card.buttons(*([self._go("详细", "people", {"id": str(e["id"])})] if self.nav else []),
                         dict(button("不是一个人", "mem_person", {"person": e["id"], "op": "reject"}), variant="borderless"),
                         dict(button("忘掉", "mem_person", {"person": e["id"], "op": "forget", "sure": {"path": "/checks/sure"}}),
                              variant="borderless"))
        if self.nav:
            self._pager(card, "people", args, at, pages)
        elif len(people) > SHOWN:
            card.text(f"还有 {len(people) - SHOWN} 人，在整份记忆里看。", caption=True)
        self._open_all(card, "在整份记忆里看", page="people")

    def _person(self, card: Card, people: list, args: dict) -> None:
        """One person (0.35): rename, merge with another, part a name or address, the notes about them."""
        e = next((x for x in people if str(x["id"]) == args["id"]), None)
        back = self._go("回到「人」", "people", variant=None)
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
            card.text(f"还有 {len(about) - ABOUT_SHOWN} 条，在「记下的」里搜「{e['name']}」。", caption=True)
        card.divider()
        card.checkbox("sure", "我知道删了找不回来")
        card.buttons(dict(button("不是一个人", "mem_person", {"person": e["id"], "op": "reject"}), variant="borderless"),
                     dict(button("忘掉", "mem_person", {"person": e["id"], "op": "forget", "sure": {"path": "/checks/sure"}}),
                          variant="borderless"),
                     back)

    def _page_sources(self, card: Card, args: dict) -> None:
        if self.nav and args.get("tool"):
            return self._records(card, args)
        sources = [s for s in self.mem.sources() if s["tool"] != KEEPER]
        own = next((s for s in self.mem.sources() if s["tool"] == KEEPER), None)
        if not sources and not own:
            card.text("还没有应用往记忆里写过东西。")
        if sources:
            card.text("忘掉某个应用写的：它的记录、它归纳的、只靠它的记录得出的理解都删掉；你确认过、否定过、改过的留下。"
                      "删了找不回来。", caption=True)
            if not self.nav:           # with page arguments the button goes to a page that first says how much (0.36)
                card.checkbox("sure", "我知道删了找不回来")
        for s in sources:
            card.text(f"{_name(s['tool'])}：记录 {s['records']} 条，理解 {s['notes']} 条")
            if self.nav:
                card.buttons(self._go("看每天记了什么", "sources", {"tool": s["tool"]}),
                             self._go(f"忘掉{_name(s['tool'])}写的…", "sources", {"tool": s["tool"], "forget": "1"}))
            else:
                card.buttons(dict(button(f"忘掉{_name(s['tool'])}写的", "mem_forget_tool",
                                         {"tool": s["tool"], "sure": {"path": "/checks/sure"}}), variant="borderless"))
        if own:
            card.text(f"你说的和记忆归纳的：理解 {own['notes']} 条（在「记下的」里一条条删，或者清空整份记忆）", caption=True)
        card.divider()
        card.text(f"清空整份记忆：所有应用写的和记忆归纳的都删掉，找不回来。要清空，在下面输入「{CLEAR_WORD}」。", caption=True)
        card.text_field("clear", f"输入「{CLEAR_WORD}」")
        card.buttons(button("清空整份记忆", "mem_forget_all", {"confirm": {"path": "/fields/clear"}}))

    def _records(self, card: Card, args: dict) -> None:
        """What one tool wrote, day by day over the last DAYS (0.35, as the overview's table on the memory's own
        page): a button a day it wrote anything, and that day's records, newest first."""
        from .ui import SAID as SAID_BY, _topic
        tool = args["tool"]
        back = self._go("回到全部应用", "sources", variant=None)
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
        card.buttons(*[self._go(f"{_day(d)} {days[d]} 条", "sources", {"tool": tool, "day": d},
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
        self._pager(card, "sources", args, at, pages)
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
        card.checkbox("sure", "我知道删了找不回来")
        card.buttons(dict(button(f"忘掉{name}写的", "mem_forget_tool", {"tool": tool, "sure": {"path": "/checks/sure"}}),
                          variant="borderless"),
                     self._go("看每天记了什么", "sources", {"tool": tool}), back)

    def _page_item(self, card: Card, args: dict) -> None:
        """One understanding (0.35; `id`, the note's number as mem_open's `note`): its words, all its evidence page by
        page (`p`), what was folded into it, and what the memory's own page lets the user do with it."""
        from .ui import SAID as SAID_BY
        back = self._go("回到「记下的」", "kept", variant=None)
        nid = str(args.get("id") or "")
        if not nid and self.nav:
            card.text("在「记下的」「猜测」「人」里点一条的「看依据」，这里就是它的全部依据：能改写，能拆出并进来的说法。", caption=True)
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
            card.checkbox("sure", "我知道删了找不回来")
            card.buttons(dict(button("忘掉", "mem_note", {"note": n["id"], "op": "forget", "sure": {"path": "/checks/sure"}}),
                              variant="borderless"))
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
        answer = a.get("answer") or {"type": "text"}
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
        reply = lambda label, choice, primary=False, **more: button(label, "mem_reply", dict({"ask": aid, "choice": choice},  # noqa: E731
                                                                                             **more), primary=primary)
        look = ([self._go("在螺壳记忆里看", "item", {"id": str(note)}, variant=None) if self.nav else
                 button("在螺壳记忆里看", "mem_open", {"note": note})] if note else [])   # the window's page (0.35)
        look.append(dict(reply("归档", "archive"), variant="borderless"))    # put away, not answered (0.34)
        if not question:
            habit = (a.get("action") or {}).get("capability") == "habit"
            if answer.get("type") == "yes_no" or habit:
                card.buttons(reply("好", "useful", True), reply("不用", "useless"), reply("别再提", "never"), *look)
            else:
                card.buttons(reply("知道了", "useful", True), reply("别再提", "never"), *look)
        elif note:
            card.text_field("revise", "不太对的话，改成")
            card.buttons(reply("对", "yes", True), reply("不对", "no"), reply("以前是，现在不是", "past"),
                         reply("按我改的", "revise", text={"path": "/fields/revise"}), reply("以后再说", "later"), *look)
        elif answer.get("type") == "choice" and answer.get("options"):
            opts = [str(o) for o in answer["options"]]
            card.choice("reply", "选一个", [(o, o) for o in opts], opts[0])
            card.buttons(reply("交回", "answer", True, text={"path": "/choices/reply"}), reply("以后再说", "later"), *look)
        elif answer.get("type") == "yes_no":
            card.buttons(reply("是", "answer", True, text="是"), reply("不是", "answer", text="不是"), reply("以后再说", "later"), *look)
        else:
            card.text_field("reply", "你的回答")
            card.buttons(reply("交回", "answer", True, text={"path": "/fields/reply"}), reply("以后再说", "later"), *look)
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
            raise ToolError("invalid", "不认识这个问题。") from None
        sid = f"ask-{aid}"
        ask = next((a for a in mem.asks(status=["open"], now=self.now) if a["id"] == aid), None)
        if ask is None:
            return {"text": CHANGED, "card": cards.result_card(sid, CHANGED), "done": True}
        choice = str(args.get("choice") or "")
        text = args.get("text")
        text = text[0] if isinstance(text, list) and text else text
        text = " ".join(str(text or "").split()) or None
        allowed = ({"useful", "useless", "never"} if ask["kind"] == "suggestion" else
                   {"yes", "no", "past", "revise", "later"} if ask.get("about_note") else {"answer", "later"}) | {"archive"}
        if choice not in allowed:
            raise ToolError("invalid", "不认识这个回答。")
        if choice in ("revise", "answer") and not text:
            raise ToolError("invalid", "先在上面写好。")
        if text and never_kept(text):                # the card stays: the user changes it and clicks again
            raise ToolError("invalid", NOT_KEPT)
        gone = False                                 # decided, superseded or forgotten meanwhile: reply only closes it
        if ask["kind"] == "question" and ask.get("about_note") and choice in ("yes", "no", "past", "revise", "later", "archive"):
            n = mem.note(ask["about_note"])
            gone = not n or n["status"] not in ("proposed", "observed", "active", "past")
        try:
            mem.reply(aid, choice, text, now=self.now)
        except ValueError:
            gone = True
        if gone:
            return {"text": CHANGED, "card": cards.result_card(sid, CHANGED), "done": True}
        said = revised(text, SAID["revise"]) if choice == "revise" else SAID.get(choice, "记下了。")
        return {"text": said, "card": cards.result_card(sid, said), "done": True}

    def note(self, args: dict, meta: dict) -> dict:
        """A click on a page: the window reads the page again afterwards, so the answer is a sentence. Besides
        confirm, reject and forget (0.35, as on the memory's own page): revise (`text`, the new words), split (`note`
        is one folded into another: it stands on its own again, a guess) and reject_family (「这一类都不要」: `family`
        the notes the page counted; a family that changed since is not touched). One the user said no to can still be
        forgotten."""
        mem = self._writable()
        op = args.get("op")
        if op not in NOTE_DONE:
            raise ToolError("invalid", "不认识这个操作。")
        try:
            n = mem.note(int(args["note"]))
        except (TypeError, ValueError, OverflowError):
            n = None
        if op == "split":
            if not n or n["status"] != "superseded":
                raise ToolError("stale", CHANGED)
            try:
                mem.split(n["id"], now=self.now)
            except ValueError:                       # superseded by a rewrite, not folded in
                raise ToolError("stale", CHANGED) from None
            return {"text": NOTE_DONE[op]}
        if not n or n["status"] not in (FORGETTABLE if op == "forget" else LIVE):
            raise ToolError("stale", CHANGED)
        if op == "forget":
            if args.get("sure") is not True:
                raise ToolError("invalid", "先勾上「我知道删了找不回来」。")
            mem.forget(n["id"])
        elif op == "revise":
            text = args.get("text")
            text = text[0] if isinstance(text, list) and text else text
            text = " ".join(str(text or "").split())[:200]
            if not text:
                raise ToolError("invalid", "先在上面写好。")
            if text == n["text"]:
                raise ToolError("invalid", "和原来的一样，改一下再点。")
            if never_kept(text):                     # the page stays: the user changes it and clicks again
                raise ToolError("invalid", NOT_KEPT)
            try:
                mem.revise(n["id"], text, sensitive=sensitive_kinds(text), now=self.now)
            except ValueError:
                raise ToolError("stale", CHANGED) from None
            return {"text": revised(text, NOTE_DONE["revise"])}
        elif op == "reject_family":
            shown = args.get("family")
            if not isinstance(shown, list) or not 1 < len(shown) <= 5000 \
                    or not all(isinstance(i, int) and not isinstance(i, bool) for i in shown):
                raise ToolError("invalid", "不认识这个操作。")
            family = sorted(same_family(mem, n["id"])) if n["kind"] == "fact" else []
            if len(family) < 2:
                raise ToolError("stale", CHANGED)
            if family != sorted(set(shown)):         # grown or shrunk since the page counted them: none are touched
                raise ToolError("stale", FAMILY_CHANGED)
            done = 0
            for i in family:                         # just the ones the button said (Memory.reject_family would count again)
                try:
                    mem.reject(i, now=self.now)
                except ValueError:                   # settled in the meantime
                    continue
                done += 1
            return {"text": NOTE_DONE[op].format(n=done)}
        elif op == "confirm" and n["status"] == "past":
            mem.confirm(n["id"], now=self.now)
            return {"text": "记下了：现在还是。"}
        else:
            getattr(mem, op)(n["id"], now=self.now)
        return {"text": NOTE_DONE[op]}

    def archive(self, args: dict, meta: dict) -> dict:
        """A click on the 想问的 page (0.34): archive what the memory asks ("archive"), or put it back ("back").
        `asks` are the ones the page showed: 全部归档 takes just those, not what came in after."""
        mem = self._writable()
        op, ids = args.get("op"), args.get("asks")
        if op not in ("archive", "back") or not isinstance(ids, list) or not ids or len(ids) > 500 \
                or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
            raise ToolError("invalid", "不认识这个操作。")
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
            raise ToolError("stale", CHANGED)
        if op == "archive":
            return {"text": ("归档了" + (f" {done} 件" if len(ids) > 1 else "") + "。不算回答，记忆也不会自己再问。")}
        return {"text": ("放回去了" + (f" {done} 件" if len(ids) > 1 else "") + "，会回到「今天」里。")}

    def forget_tool(self, args: dict, meta: dict) -> dict:
        mem = self._writable()
        tool = str(args.get("tool") or "")
        if tool == KEEPER or tool not in {s["tool"] for s in mem.sources()}:
            raise ToolError("stale", "这个应用没有往记忆里写过东西。")
        if args.get("sure") is not True:
            raise ToolError("invalid", "先勾上「我知道删了找不回来」。")
        gone = mem.forget_tool(tool)
        return {"text": f"忘掉了{_name(tool)}写的：记录 {gone.get('records', 0)} 条，理解 {gone.get('notes', 0)} 条。"}

    def person(self, args: dict, meta: dict) -> dict:
        """A click on the 人 page (0.31): not a person (a list, a shop's desk), or forget this person; on one
        person's page (0.35, as on the memory's own page) rename (`name`), merge another into this one (`other`, from
        the page's choice) and part a name or address off (`alias`)."""
        mem = self._writable()
        op = args.get("op")
        if op not in PERSON_OPS:
            raise ToolError("invalid", "不认识这个操作。")
        people = mem.entities(kind="person")
        e = next((x for x in people if x["id"] == args.get("person")), None)
        if e is None:
            raise ToolError("stale", CHANGED)
        if op == "reject":
            mem.reject_person(e["id"], now=self.now)
            return {"text": f"记下了：「{e['name']}」不是一个人，以后不再当成人。"}
        if op == "rename":
            name = args.get("name")
            name = " ".join(str((name[0] if isinstance(name, list) and name else name) or "").split())[:60]
            if not name:
                raise ToolError("invalid", "先在上面写好名字。")
            if never_kept(name):
                raise ToolError("invalid", NOT_KEPT)
            if name == e["name"]:
                raise ToolError("invalid", "和原来的名字一样，改一下再点。")
            try:
                mem.rename_person(e["id"], name, now=self.now)
            except ValueError:
                raise ToolError("invalid", "先在上面写好名字。") from None
            return {"text": f"改好了：以后就叫「{name}」。"}
        if op == "merge":
            other = args.get("other")
            other = str((other[0] if isinstance(other, list) and other else other) or "")
            if not other:
                raise ToolError("invalid", "先选一个人。")
            o = next((x for x in people if str(x["id"]) == other and x["id"] != e["id"]), None)
            if o is None:
                raise ToolError("stale", CHANGED)
            mem.merge_people(e["id"], o["id"], now=self.now)
            return {"text": f"并成一个人了：「{o['name']}」并进了「{e['name']}」。"}
        if op == "split":
            alias = str(args.get("alias") or "")
            a = next((x for x in e["aliases"] if alias and alias in (x.get("address"), x.get("name"))), None)
            if a is None:
                raise ToolError("stale", CHANGED)
            if args.get("sure") is not True:         # one click used to part it: now the box first, as 忘掉 has
                raise ToolError("invalid", f"先勾上「{APART}」。")
            try:
                mem.split_person(e["id"], {"address": a["address"]} if a.get("address") == alias else {"name": a["name"]},
                                 now=self.now)
            except ValueError:                       # the last name it has, or gone meanwhile
                raise ToolError("stale", CHANGED) from None
            return {"text": f"拆开了：「{alias}」成了另一个人。"}
        if args.get("sure") is not True:
            raise ToolError("invalid", "先勾上「我知道删了找不回来」。")
        mem.forget_person(e["id"])
        return {"text": f"从记忆里忘掉了{e['name']}。"}

    def forget_all(self, args: dict, meta: dict) -> dict:
        mem = self._writable()
        said = args.get("confirm")
        said = said[0] if isinstance(said, list) and said else said
        if str(said or "").strip() != CLEAR_WORD:
            raise ToolError("invalid", f"要清空整份记忆，请输入「{CLEAR_WORD}」。")
        mem.forget_all()
        return {"text": "整份记忆清空了。"}

    def open(self, args: dict, meta: dict) -> dict:
        """The whole memory's page, at one note, at 最近记下的 or at 人: it only opens (§5, on the Mac)."""
        from . import ui
        if not os.path.exists(self.path):
            raise ToolError("not_ready", "还没有记忆。")
        note, page = args.get("note"), args.get("page")
        try:
            url = ui.ensure(self.path)
        except TooNew:
            raise ToolError("failed", "这份记忆是更新版本的螺壳记忆写的，请更新螺壳。") from None
        except (OSError, RuntimeError):
            raise ToolError("failed", "整份记忆的页面没能打开。") from None
        ui.webbrowser.open(url + ui._at(int(note) if isinstance(note, int) else None, page if page in ("recent", "people") else None))
        return {"text": "在螺壳记忆里打开了。"}

    def ack(self, args: dict, meta: dict) -> dict:
        """outbox_ack (§3): nothing to keep. An answered one is closed by mem_reply; one the user put down
        (dismissed) stays open in the memory, and the agent keeps it put down."""
        return {"text": "好。"}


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
