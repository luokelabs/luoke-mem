"""Topics from what the user reads and writes in luoke-mail, read from the mails themselves (top-level ADR 0015).

luoke-mail writes down what happened, with the original: the mails a subscription sent that the user opened
(`data.mails`), the paragraph of a digest item and what the user said of it, what the user wrote in a mail they
sent (`data.text`), the labels they made. It draws nothing from them. Here the memory reads them the way a
thoughtful personal assistant would: it gathers what each source -- a subscription, a digest source, the user's own
mails -- is about, from what it actually says, and names the user's lasting topics as a field and its object
("美国房产：关注某个邮编的房价", never "Homefinch"). The model names them, through the hub task luoke-mem.topics;
the memory decides, by its table (memory.GRADES):
- each topic is the digest's taste (kind taste: what luoke-mail picks by, not what is known of the user, never
  asked about), in effect at once;
- and an interest about the user, only where its records bear it out, at most MAX_ABOUT of them;
- a dislike only from the user saying 没兴趣 in the digest.
Only the last year (READ_DAYS) speaks of the user now; business mail (bills, banks, security, trips, notices) is not
reading; what a rule did is not the user's. Evidence gathers across runs. What the user rejected never comes back.
The model is reached only through the hub; nothing leaves the machine (ADR 0013)."""
from __future__ import annotations

import json
import re
import time

from . import prompt_files
from .hub import Hub, HubError, Stop
from .memory import (LATIN_ONLY, MAX_ABOUT, SENDERISH, WITHDRAW_ASKS, WholeMemory, _day, _evidence, _same, _senderish,
                     latin_side, said_no, ui_english)
from .sensitive import never_kept

TASK = "topics"                     # the hub task luoke-mem.topics
SOURCE = "luoke-mail"
READS = ("own-site", "sent-mail", "digest-feedback", "digest-open", "mail-read", "own-label", "mail-cleared")
DISLIKE_FROM = ("digest-feedback",)  # only the user saying so; a label, a clear-out or never opening is not
EVERY = 20                          # new records that make a run due
DAILY = 24 * 3600
MAX_CHARS, BATCH = 6000, 40         # input characters and sources per request, until the hub's task says
READ_DAYS = 365                     # only what happened in the last year speaks of the user now
ORIGINALS = 3                       # of each source, the newest this many originals
TEXT_CHARS = 280                    # of each original
SOURCE_CHARS = 1200                 # of a source in all
INTEREST_CHARS = 60                 # a field and its object take room: 128 GB named them longer (10-20 eval), and
                                    # more by name on oMLX 0.7.2 (43 characters, 10-26): the prompt still asks for 30
INTEREST_CHARS_EN = 160             # in English (LUOKE_LANG=en) a topic is written in letters: the prompt asks for
                                    # 80 characters, with the same room again as the Chinese
MAX_INTERESTS, MAX_DISLIKES = 5, 3  # a request names at most so many
WHY = "从你在邮件里写的、读的和精选反馈看出来的"
TASTE_WHY = "从你在邮件助手里的标签、打开和反馈看出来的"
DISLIKE_WHY = "你在精选里说过没兴趣"
# The prompt's version: when it changes, everything is gone over again from the start, and what the old prompt drew
# that the user never took a stand on gives way. 5 = 0.23: sources read whole, from their mails (ADR 0015);
# 6 = 0.26.2: the examples name made-up brands
VERSION = "6"

# the prompt, its user turn and the answer's form: luoke_mem/prompts/topics.* (top-level ADR 0019); a change to
# what they ask is a new VERSION above
P = prompt_files.load(TASK, user=("known", "rejected", "sources", "en"))
PROMPT, SCHEMA, PROMPT_SHA256 = P["system"], P["schema"], P["sha256"]
EN_CHARS = len(prompt_files.section(P["user"], "en"))   # what the English note adds to a request


def interest_chars() -> int:
    """How long a topic or dislike may be: in the language 螺壳 is in (memory.ui_english), as the prompt asks."""
    return INTEREST_CHARS_EN if ui_english() else INTEREST_CHARS


# ---- what is kept between runs ---------------------------------------------------------------------------------
def _get(whole: WholeMemory, name: str, default: str = "") -> str:
    with whole._lock:
        row = whole.db.execute("SELECT value FROM learning WHERE name=?", (name,)).fetchone()
    return row[0] if row else default


def _put(whole: WholeMemory, name: str, value) -> None:
    with whole._lock, whole.db:
        whole.db.execute("INSERT OR REPLACE INTO learning (name, value) VALUES (?, ?)", (name, str(value)))


# ---- reading: records into sources ------------------------------------------------------------------------------
NAMED = re.compile(r"「([^」]{1,40})」")


def usable(topic: str, text: str, data: dict) -> bool:
    """A record that says something of what the user reads or writes (memory._evidence: the user's own doing, not
    business)."""
    return _evidence(topic, text, data)


def _key(topic: str, text: str, data: dict) -> tuple:
    """Which source a record belongs to, and its name for the model."""
    named = NAMED.findall(text or "")
    if topic == "sent-mail":
        return "sent", "你发出的邮件"
    if topic == "own-site":
        return "site", "你的网站"
    if topic == "own-label":
        name = named[0] if named else text[:20]
        return f"label:{name}", f"你建的标签「{name}」"
    sender = str(data.get("sender") or "")
    name = str(data.get("name") or data.get("source") or (named[0] if named else "") or sender or text[:20])
    return f"from:{sender or name}", name


def sources(rows: list[dict]) -> list[dict]:
    """Records grouped by where they come from, newest first within each: what the model reads. A row is
    {id, topic, text, data, happened_at}. A subscription's month written again with its mails replaces the bare one."""
    newest: dict = {}
    for r in rows:
        if r["topic"] == "mail-read" and r.get("ref") and (r["data"] or {}).get("mails"):
            newest[r["ref"]] = r["id"]
    said = {}                                     # what luoke-mail once said a sender is about (0.21)
    for r in rows:
        d = r["data"] or {}
        if d.get("sender") and isinstance(d.get("summary"), str) and d["summary"].strip():
            said[str(d["sender"])] = d["summary"].strip()
    by: dict = {}
    for r in sorted(rows, key=lambda r: (_day(r["happened_at"]), r["id"]), reverse=True):
        d = r["data"] or {}
        if r["topic"] == "mail-read" and r.get("ref") in newest and newest[r["ref"]] != r["id"]:
            continue
        key, name = _key(r["topic"], r["text"], d)
        s = by.setdefault(key, {"key": key, "name": name, "ids": [], "topics": set(), "count": 0, "opened": 0,
                                "months": set(), "useful": 0, "not": 0, "read": 0, "originals": [], "summary": None, "lines": []})
        s["ids"].append(r["id"])
        s["topics"].add(r["topic"])
        s["months"] |= {_day(r["happened_at"])[:7]} - {""}
        s["summary"] = s["summary"] or said.get(str(d.get("sender") or ""))
        try:
            s["count"] += int(d.get("count") or 0)
            s["opened"] += int(d.get("opened") or 0)
        except (TypeError, ValueError):
            pass
        if r["topic"] == "digest-feedback":
            s["useful" if "有用" in r["text"] else "not"] += 1
        if r["topic"] == "digest-open":
            s["read"] += 1
        for m in (d.get("mails") or [])[:ORIGINALS] if isinstance(d.get("mails"), list) else []:
            if isinstance(m, dict) and len(s["originals"]) < ORIGINALS:
                s["originals"].append((str(m.get("subject") or ""), str(m.get("text") or "")))
        if isinstance(d.get("text"), str) and d["text"].strip() and len(s["originals"]) < ORIGINALS:
            s["originals"].append(("", d["text"]))
        if not d.get("mails") and not d.get("text") and len(s["lines"]) < ORIGINALS:
            s["lines"].append(" ".join((r["text"] or "").split()))
    out = []
    for s in by.values():
        doing = []
        if s["count"] or s["opened"]:
            doing.append(f"{len(s['months'])} 个月里来了 {s['count']} 封、打开 {s['opened']} 封")
        if s["read"]:
            doing.append(f"精选里点开读过 {s['read']} 条")
        if s["useful"] or s["not"]:
            doing.append("精选里说过" + "、".join(p for p in (f"有用 {s['useful']} 次" if s["useful"] else "",
                                                          f"没兴趣 {s['not']} 次" if s["not"] else "") if p))
        text = s["name"] + (f"（{'；'.join(doing)}）" if doing else "")
        if s["summary"]:
            text += f"；讲的是：{s['summary'][:80]}"
        for subject, body in s["originals"]:
            head = " ".join(subject.split())[:40]
            text += (f"；《{head}》" if head else "；") + " ".join(body.split())[:TEXT_CHARS]
        for line in s["lines"]:
            text += f"；{line[:120]}"
        out.append({"key": s["key"], "name": s["name"], "ids": sorted(s["ids"]), "topics": s["topics"],
                    "text": text[:SOURCE_CHARS], "latin": latin_side(p for o in s["originals"] for p in o)})
    return out


def _rows(whole: WholeMemory, now: float, ids: set | None = None) -> list[dict]:
    """luoke-mail's usable records of the last READ_DAYS (all of them, or those of the sources touching `ids`)."""
    since = time.strftime("%Y-%m-%d", time.localtime(now - READ_DAYS * 86400))
    with whole._lock:
        rows = whole.db.execute(f"SELECT id, topic, text, data_json, happened_at, ref, recorded_at FROM records WHERE"
                                f" tool=? AND speaker='user' AND topic IN ({','.join('?' * len(READS))})",
                                [SOURCE, *READS]).fetchall()
    out = []
    for r in rows:
        try:
            data = json.loads(r["data_json"]) if r["data_json"] else {}
        except ValueError:
            data = {}
        data = data if isinstance(data, dict) else {}
        if _day(r["happened_at"]) >= since and usable(r["topic"], r["text"], data):
            out.append({"id": r["id"], "topic": r["topic"], "text": r["text"], "data": data, "happened_at": r["happened_at"],
                        "ref": r["ref"], "at": r["recorded_at"]})
    return out


def _data(text: str | None) -> dict:
    try:
        data = json.loads(text) if text else {}
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


def _new(whole: WholeMemory, rows: list[dict]) -> list[dict]:
    at, last = _get(whole, "topics.last_at"), int(_get(whole, "topics.last_id", "0"))
    return [r for r in rows if r["at"] > at or (r["at"] == at and r["id"] > last)]


def _pending(whole: WholeMemory) -> list:
    try:
        keys = json.loads(_get(whole, "topics.pending", "[]"))
    except ValueError:
        keys = []
    return keys if isinstance(keys, list) else []


def due(whole: WholeMemory, now: float) -> tuple[bool, int]:
    """Sources left from a run stopped half way are due at once; else enough new records, or a day."""
    if _pending(whole):
        return True, len(_pending(whole))
    n = len(_new(whole, _rows(whole, now)))
    last = float(_get(whole, "topics.last_run", "0"))
    return n >= EVERY or (n > 0 and now - last >= DAILY), n


def again(whole: WholeMemory, now: str | None = None) -> int:
    """From the start, at the next run: the cursor goes back, the evidence gathered under the old prompt is let go,
    and the topics, tastes and dislikes it drew that the user never took a stand on give way (superseded, pointing
    nowhere: kept, not used; a new run draws them again in its own words). What the user confirmed, rejected or
    wrote stays, and stays out. Returns how many gave way."""
    at = now or time.strftime("%Y-%m-%d %H:%M:%S")
    with whole._lock, whole.db:
        n = whole.db.execute("UPDATE notes SET status='superseded', superseded_by=NULL WHERE origin='inferred'"
                             " AND decided_at IS NULL AND status IN ('active', 'proposed', 'past')"
                             " AND kind IN ('interest', 'taste', 'dislike') AND why IN (?, ?, ?)",
                             (WHY, TASTE_WHY, DISLIKE_WHY)).rowcount
        whole.db.execute("DELETE FROM candidates WHERE kind IN ('mail-interest', 'mail-dislike')")
        whole.db.execute(WITHDRAW_ASKS + " AND about_note IN (SELECT id FROM notes WHERE status='superseded' AND"
                         " superseded_by IS NULL)", (at,))
    _put(whole, "topics.last_id", 0)
    _put(whole, "topics.last_at", "")
    _put(whole, "topics.pending", "[]")
    _put(whole, "topics.version", VERSION)
    return n


def again_later(whole: WholeMemory) -> None:
    """From the start, but only where the topics task runs: the run that gets it lets the old give way (as for a
    new prompt), so a Mac without the task keeps the topics it has."""
    _put(whole, "topics.version", "")


# ---- asking the model -------------------------------------------------------------------------------------------
def _lines(items: list[str]) -> str:
    return "\n".join(f"- {t}" for t in items)


def messages(batch: list[dict], known: list[str], rejected: list[str]) -> list[dict]:
    """The request for a batch. While 螺壳 is in English (LUOKE_LANG=en) the user turn ends with a note in English
    (the `en` section: topics in English, names as written, English lengths); in Chinese it is what it always was."""
    text = prompt_files.fill(P["user"], {
        "known": _lines(known), "rejected": _lines(rejected),
        "sources": "\n".join(f"{i}. {s['text']}" for i, s in enumerate(batch, 1)), "en": "1" if ui_english() else "",
    }, f"{TASK}.user.txt")
    return [{"role": "system", "content": PROMPT}, {"role": "user", "content": text}]


def batches(items: list[dict], max_chars: int, size: int, overhead: int) -> list[list[dict]]:
    out, cur, used = [], [], overhead
    for s in items:
        n = len(s["text"]) + 8
        if cur and (len(cur) >= size or used + n > max_chars):
            out.append(cur)
            cur, used = [], overhead
        cur.append(s)
        used += n
    return out + ([cur] if cur else [])


def parse(content: str, count: int) -> dict:
    """The model's answer, kept to what can be true: known source numbers, sensible lengths, no credentials."""
    try:
        obj = json.loads(content)
    except ValueError:
        start, end = content.find("{"), content.rfind("}")
        try:
            obj = json.loads(content[start:end + 1]) if 0 <= start < end else {}
        except ValueError:
            obj = {}
    out: dict = {"interests": [], "dislikes": []}
    longest = interest_chars()
    for key, most in (("interests", MAX_INTERESTS), ("dislikes", MAX_DISLIKES)):
        for item in (obj.get(key) if isinstance(obj, dict) else None) or []:
            if not isinstance(item, dict):
                continue
            text = " ".join(str(item.get("text") or "").split())
            ev = sorted({int(x) for x in item.get("evidence") or [] if isinstance(x, (int, float)) and 1 <= int(x) <= count})
            if text and len(text) <= longest and ev and not never_kept(text):
                out[key].append({"text": text, "evidence": ev})
        out[key] = out[key][:most]
    return out


def brand(text: str, names: list[str] = (), latin: bool = False) -> bool:
    """A name that is only a brand, a product or a source (Homefinch, Quillchain Talk, X 相关动态): not a topic
    ("不能称之为话题，从标题直接截取"). Latin words alone; a source it rests on; or, behind a field ("加密货币：Lumenfold
    相关动态"), a source's name, or Latin words named as a sender's news. "以太坊：Layer2" is a field and
    its object, and stays. Where the user reads and writes English (`latin`, memory.latin_side), Latin words alone are
    a topic ("Rust async runtimes"); a source's name with nothing else ("Homefinch weekly") still is not. So too where
    螺壳 is in English (the caller says so: take, learn._tidy): the model was asked for English."""
    sources = {n.strip().lower() for n in names if n and n.strip()}
    whole = SENDERISH.sub("", text).strip()
    if not whole or _senderish(text, latin) or whole.lower() in sources:
        return True
    if latin and sources:
        rest = whole.lower()
        for n in sorted(sources, key=len, reverse=True):
            rest = rest.replace(n, " ")
        if not re.sub(r"(?i)\b(weekly|daily|monthly|the|from|by|of)\b|[\W_]", "", rest):
            return True
    tail = text.split("：")[-1].split(":")[-1] if ("：" in text or ":" in text) else ""
    if not tail:
        return False
    bare = SENDERISH.sub("", tail).strip()
    named_news = bool(SENDERISH.search(tail)) and bool(LATIN_ONLY.match(bare))
    if named_news and ui_english():     # in English every object is Latin: a sender's news is a name ("Lumenfold
        named_news = len(bare.split()) <= 3   # news"), not a whole phrase ("JLPT N2 listening practice via NHK Easy News")
    return not bare or bare.lower() in sources or named_news


def latin_of(sources: list[dict]) -> bool:
    """Whether these sources (what the model read) are in English: most of them, by their originals."""
    return bool(sources) and sum(bool(s.get("latin")) for s in sources) * 2 > len(sources)


# ---- deciding -------------------------------------------------------------------------------------------------
def _gather(whole: WholeMemory, kind: str, text: str, ids: list[int], now: str) -> list[int]:
    """Evidence for a candidate across runs (the candidates table, as for typing): all of it so far."""
    with whole._lock, whole.db:
        row = next((dict(r) for r in whole.db.execute("SELECT id, text, record_ids FROM candidates WHERE kind=?", (kind,))
                    if _same(r["text"], text)), None)
        if row:
            ids = sorted(set(ids) | set(json.loads(row["record_ids"])))
            whole.db.execute("UPDATE candidates SET record_ids=?, last_seen=? WHERE id=?", (json.dumps(ids), now, row["id"]))
        else:
            ids = sorted(set(ids))
            whole.db.execute("INSERT INTO candidates (kind, text, record_ids, first_seen, last_seen) VALUES (?, ?, ?, ?, ?)",
                             (kind, text, json.dumps(ids), now, now))
    with whole._lock:                        # what is still there, and luoke-mail's: ids come back once deleted
        return [r[0] for r in whole.db.execute(
            f"SELECT id FROM records WHERE tool=? AND id IN ({','.join('?' * len(ids))}) ORDER BY id", [SOURCE] + ids)]


def _about(whole: WholeMemory) -> int:
    with whole._lock:
        return whole.db.execute("SELECT COUNT(*) FROM notes WHERE kind='interest' AND status='active' AND why=?",
                                (WHY,)).fetchone()[0]


def take(whole: WholeMemory, found: dict, batch: list[dict], blocked: list[str], now: str) -> dict:
    """What the model named becomes understanding, by the table. Returns {interests, tastes, dislikes}: note ids."""
    out: dict = {"interests": [], "tastes": [], "dislikes": []}
    for key, kind in (("interests", "interest"), ("dislikes", "dislike")):
        for c in found[key]:
            cited = [batch[n - 1] for n in c["evidence"]]
            if any(_same(c["text"], b) for b in blocked) or brand(c["text"], [s["name"] for s in cited],
                                                                  latin_of(cited) or ui_english()):
                continue                         # a brand or a sender's news alone ("以太坊相关动态"): neither taste nor
                                                 # interest; named in words next time
            ids = _gather(whole, f"mail-{kind}", c["text"], [i for s in cited for i in s["ids"]], now)
            if len(ids) < 2:
                continue
            if kind == "dislike":
                with whole._lock:                # the user saying 没兴趣, twice or more: not opens, not 收藏 (prompt)
                    rows = whole.db.execute(f"SELECT id, topic, text, data_json FROM records WHERE id IN"
                                            f" ({','.join('?' * len(ids))})", ids).fetchall()
                ids = [r["id"] for r in rows if r["topic"] in DISLIKE_FROM and said_no(_data(r["data_json"]), r["text"])]
                if len(ids) < 2:
                    continue                     # not what the user said: nothing
                nid = whole.conclude("dislike", c["text"], ids, why=DISLIKE_WHY, now=now)
                if nid:
                    out["dislikes"].append(nid)
                continue
            taste = whole.conclude("taste", c["text"], ids, why=TASTE_WHY, now=now)
            if taste:
                out["tastes"].append(taste)
            same = whole._same_note("interest", c["text"])   # about the user: few and right, borne out by the table
            if same or (whole._likely("interest", ids, c["text"], ui_english()) and _about(whole) < MAX_ABOUT):
                nid = whole.conclude("interest", c["text"], ids, why=WHY, now=now)
                if nid:
                    out["interests"].append(nid)
    return out


def run(whole: WholeMemory, hub: Hub, *, force: bool = False, now: float | None = None) -> dict:
    """One run: the sources that heard something new since the last, read whole. Counts and reason codes only."""
    now = time.time() if now is None else now
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
    renew = _get(whole, "topics.version") != VERSION  # a new prompt: everything again, in its words
    ok, n = due(whole, now)
    if not (ok or renew or (force and n)):
        return {"ran": False, "waiting": n, "why": "not due"}
    try:
        task = hub.task(TASK)
    except Stop as ex:
        return {"ran": False, "waiting": n, "why": ex.code}
    if not task:
        return {"ran": False, "waiting": n, "why": "task unsupported"}   # not on this Mac's tier (yet)
    if task.get("status") not in (None, "available"):
        return {"ran": False, "waiting": n, "why": f"task {task.get('status')}"}
    if renew:                                        # only where the task runs: the old stays until the new comes
        again(whole, stamp)
    params = task.get("params") or {}
    rows = _rows(whole, now)
    every = sources(rows)
    # The sources to read are claimed at once and kept (topics.pending), each crossed off when its batch is done:
    # a run the hub stops half way (wrapped up, busy) goes on where it was next time, never back to the start.
    pending = set(_pending(whole))
    new = _new(whole, rows)
    if new:
        touched = {r["id"] for r in new}
        pending |= {s["key"] for s in every if set(s["ids"]) & touched}
        last = max(new, key=lambda r: (r["at"], r["id"]))
        with whole._lock, whole.db:
            for name, value in (("topics.pending", json.dumps(sorted(pending), ensure_ascii=False)),
                                ("topics.last_id", last["id"]), ("topics.last_at", last["at"])):
                whole.db.execute("INSERT OR REPLACE INTO learning (name, value) VALUES (?, ?)", (name, str(value)))
    todo = [s for s in every if s["key"] in pending]
    known = list(dict.fromkeys(x["text"] for x in whole.notes(kinds=["interest", "taste"], status=["active"])))[:30]
    blocked = [x["text"] for x in whole.notes(kinds=["interest", "taste", "dislike"], status=["rejected"])]
    overhead = len(PROMPT) + sum(len(t) + 4 for t in known + blocked) + 200 + (EN_CHARS if ui_english() else 0)
    result: dict = {"ran": True, "records": len(new), "sources": 0, "interests": 0, "tastes": 0, "dislikes": 0, "stopped": None}
    from .learn import GIVE_UP, answered, failed, size
    per, chars = size(whole, "topics", int(params.get("batch") or BATCH), int(params.get("max_chars") or MAX_CHARS))
    room = max(300, (chars - overhead) // 2)         # each source fits a request with room for another (16 GB: 3000)
    todo = [dict(s, text=s["text"][:room]) for s in todo]
    for batch in batches(todo, chars, per, overhead):
        try:
            content = hub.chat(TASK, messages(batch, known, blocked[:20]), SCHEMA, items=len(batch))
        except Stop as ex:
            result["stopped"] = ex.code + (f" {ex.reason}" if ex.reason else "")
            break                                    # what was done stays done; the rest comes next time
        except HubError as ex:                       # the engine failed on this batch: again next time, then past it
            if failed(whole, "topics", batch[0]["key"]) < GIVE_UP:
                result["stopped"] = ex.code
                break
            pending -= {s["key"] for s in batch}
            _put(whole, "topics.pending", json.dumps(sorted(pending), ensure_ascii=False))
            result["skipped"] = result.get("skipped", 0) + len(batch)
            continue
        if not answered(content, ("interests", "dislikes")):   # cut off: these sources are not read yet
            _put(whole, "topics.small", "1")
            if failed(whole, "topics", batch[0]["key"]) < GIVE_UP:
                result["stopped"] = "cut off"
                break
            pending -= {s["key"] for s in batch}
            _put(whole, "topics.pending", json.dumps(sorted(pending), ensure_ascii=False))
            result["skipped"] = result.get("skipped", 0) + len(batch)
            continue
        got = take(whole, parse(content, len(batch)), batch, blocked, stamp)
        for k in ("interests", "tastes", "dislikes"):
            result[k] += len(got[k])
        result["sources"] += len(batch)
        pending -= {s["key"] for s in batch}
        _put(whole, "topics.pending", json.dumps(sorted(pending), ensure_ascii=False))
    if not result["stopped"]:
        _put(whole, "topics.pending", "[]")              # what no longer has records is let go too
        _put(whole, "topics.small", "")
        _put(whole, "topics.last_run", now)
    return result


def outcome(result: dict) -> str:
    if not result.get("ran"):
        return f"没有跑（{result.get('why')}）" + (f"，{result['waiting']} 条在等" if result.get("waiting") else "")
    line = (f"读了 {result['records']} 条新记录、{result.get('sources', 0)} 个来源，得出 {result['tastes']} 个精选口味、"
            f"{result['interests']} 个话题、{result['dislikes']} 个不感兴趣")
    return line + (f"；停在：{result['stopped']}，下次接着" if result.get("stopped") else "")
