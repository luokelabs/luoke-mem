"""Forming understanding about the user from what the tools wrote (top-level ADR 0005). First line: typing --
what the user typed with luoke-ime becomes their terms (常用说法) and interests (关注的话题).

The model names candidates; this module decides. The rules (DESIGN「归纳理解」):
- it runs once EVERY new typed segments wait, or a day has passed and anything new came (`due`);
- a term takes effect once it is in the user's typing on MIN_DAYS different days, MIN_TIMES times in all -- counted
  here over the typing of the last STALE_DAYS, never taken from the model (so what rumination let go for being old
  does not come straight back, 0.18); one seen ASK_TIMES times already is a guess waiting for the
  user (待确认) until then, and one seen once waits as a candidate, counted again every run;
- an interest takes effect once its evidence spans MIN_DAYS different days; until then it is a guess waiting for
  the user, and its evidence keeps gathering as a candidate (the first days must not be empty);
- what the user rejected, the candidates they dismissed in the input method, secrets and credentials never come in;
- sensitive segments are learnt from too: what rests on them carries their kinds and waits for the user (ADR 0004),
  which `conclude` sees to by itself.
What is sent to the model goes only through the hub and stays in memory there."""
from __future__ import annotations

import json
import re
import time

from . import fit, prompt_files
from .hub import Hub, HubError, Stop
from .memory import (ACTION_NAMES, AUTO_ACTIONS, CATEGORY_NAMES, GRADES, KEEPER, SAME_PERSON, WITHDRAW_ASKS, _alias_key,
                     _day, _int, action_name, KIND_NAMES, WholeMemory, _days, _same, ask_reason, same_person_key, ui_english,
                     written_english)
from .sensitive import never_kept

TASK = "typing"                     # the hub task luoke-mem.typing (luoke-core V1 §8)
SOURCE = "luoke-ime"
COMMIT, FORGET = "ime-commit", "ime-forget"
EVERY = 80                          # new typed segments that make a run due
DAILY = 24 * 3600                   # or a day since the last run, when anything new came
MIN_DAYS, MIN_TIMES = 3, 5          # how often before it takes effect
ASK_TIMES = 2                       # how often before it is asked about, until then
CITES = 5                           # records an understanding cites at most: the latest one of each day
MAX_CHARS, BATCH = 6000, 40         # input characters and segments per request, until the hub's task says
SEGMENT_CHARS = 300                 # of one segment sent at most
# busy for a reason that is not the user coming back (the hub resting between background tasks, another
# background task holding the engine): wait as the hub says, up to WAIT_LIMIT seconds a run. The user coming
# back (interactive) or the background paused: stop now, come back another time (luoke-core, 2026-10-15)
WAIT_FOR = ("power_cooldown", "background_busy", "idle_job")
WAIT_LIMIT = 300
TERM_CHARS, INTEREST_CHARS = (2, 12), 20
INTEREST_CHARS_EN = 60              # in English (LUOKE_LANG=en) an interest is written in letters: the prompt asks for
                                    # 50; terms stay in the user's own words, whatever the language (TERM_CHARS)
# Everyday words a term must not be, whatever the model says (luoke-mem#2): the input method's dictionary has them.
# Coarse first: the commonest words, Chinese and English; what slips through the user can strike.
COMMON_WORDS = frozenset("""
今天 明天 昨天 后天 现在 刚才 一下 一点 一些 一个 这个 那个 这些 那些 这里 那里 这样 那样 怎么 什么 为什么 怎么样
我们 你们 他们 她们 大家 自己 别人 时候 时间 地方 东西 事情 问题 方法 办法 情况 工作 生活 学习 公司 朋友 同事 老师
可以 应该 需要 觉得 知道 看看 试试 好的 没有 不是 还是 但是 因为 所以 如果 虽然 然后 已经 一直 马上 其实 当然 可能
谢谢 辛苦 不好意思 没问题 收到 好吧 行吧 哈哈 哈哈哈 嗯嗯 好的呀 晚安 早上好 你好 再见 加油 抱歉 麻烦 请问
会议 开会 文档 项目 系统 功能 数据 文件 代码 测试 版本 页面 接口 模型 用户 产品 设计 方案 计划 进度 结果 效果
手机 电脑 网络 邮件 消息 微信 电话 图片 视频 照片 链接 网站 软件 应用 设置 账号 密码 登录 下载 上传 更新
论文 实验 基线 报告 总结 分析 研究 数据集 训练 推理 评测 结论 背景 目标 任务 步骤 流程 规则 标准 问题
ok okay yes no hi hello thanks thank please sorry good great nice cool fine sure well just like really
the and for with this that from have will what when where which about there their your yours here
test tests code data file files bug fix fixed issue issues update updates version build run running start
done todo note notes doc docs page app api model user users server client config setting settings
ipad iphone ipod imac mac macbook macmini airpods applewatch watch wifi wi-fi bluetooth usb usb-c type-c hdmi
ios ipados macos android windows linux pdf ppt pptx docx xls xlsx csv png jpg jpeg gif mp3 mp4 apps email emails
""".split())
# what a voice hotword or a name of the user's need not be (0.36.4): a short run of capitals,
# an abbreviation like UI, RMB, PDF (devices and everyday tech words are in COMMON_WORDS)
ABBREVIATION = re.compile(r"[A-Z]{2,4}s?")


def everyday(text: str) -> bool:
    """An everyday word, a device or an abbreviation: never a term of the user's."""
    return "".join(text.lower().split()) in COMMON_WORDS or ABBREVIATION.fullmatch(text.strip()) is not None
MIN_SEGMENTS = 2                    # an interest rests on two segments at least before it is even a guess (luoke-mem#2)
# Names (0.30, voice hotwords): what the speech model gets wrong is people's names and English names of products,
# projects and tools. A name of the user's people comes from their own mail (WholeMemory.link_people); an English
# name from what they type, as a run of capitalised words ("Claude Code", "GitHub", "iPhone", "API").
NAME_CHARS = 30                     # an English name may be longer than a Chinese term
_WORD = r"(?:[A-Z][A-Za-z0-9]*[+#]*|[a-z]+[A-Z][A-Za-z0-9]*)"
PROPER = re.compile(rf"(?<![A-Za-z0-9]){_WORD}(?: {_WORD})*(?![A-Za-z0-9+#])")
# capitalised at the start of a sentence, not names; coarse, like COMMON_WORDS: what slips through, the bar of
# days and times holds back, and the user can strike
SENTENCE_WORDS = frozenset("""
a an i im i'm i'll i've we you he she it they me my our us his her its them be is are was were been do does did
have has had can could would should shall may might must let lets let's but or if so as at by in of on to up out
not all any some one two new more most also then than now today tomorrow yesterday tonight morning evening dear
best regards cheers btw lol wow yeah yep nope maybe still even very much many every each other same such only
how why who whom whose these those both either neither after before since until while because though although
monday tuesday wednesday thursday friday saturday sunday january february march april may june july august
september october november december mon tue wed thu fri sat sun jan feb mar apr jun jul aug sep sept oct nov dec
re fw fwd cc pm am vs etc ps hey hmm oh ah got get see make need want know think look use go going come
the and for with this that from have will what when where which about there their your here ok okay yes no hi hello
thanks thank please sorry good great nice cool fine sure well just like really
""".split())
ENGLISH_COMMON = COMMON_WORDS | SENTENCE_WORDS    # a name is none of these; only SENTENCE_WORDS come off its ends

# the prompt, its user turn and the answer's form: luoke_mem/prompts/typing.* (top-level ADR 0019)
P = prompt_files.load(TASK, user=("known", "watching", "rejected", "dismissed", "segments", "en"))
PROMPT, SCHEMA, PROMPT_SHA256 = P["system"], P["schema"], P["sha256"]
EN_CHARS = len(prompt_files.section(P["user"], "en"))   # what the English note adds to a request


def interest_chars() -> int:
    """How long an interest from typing may be: in the language 螺壳 is in (memory.ui_english), as the prompt asks."""
    return INTEREST_CHARS_EN if ui_english() else INTEREST_CHARS


# ---- what luoke-mem keeps for itself while learning ---------------------------------------------------------
def _get(whole: WholeMemory, name: str, default: str = "") -> str:
    with whole._lock:
        row = whole.db.execute("SELECT value FROM learning WHERE name=?", (name,)).fetchone()
    return row[0] if row else default


def _put(whole: WholeMemory, name: str, value) -> None:
    with whole._lock, whole.db:
        whole.db.execute("INSERT OR REPLACE INTO learning (name, value) VALUES (?, ?)", (name, str(value)))


def _cursor(whole: WholeMemory) -> tuple:
    """Where the last run stopped: when that record came in, and its id. Ids alone do not do -- with no
    AUTOINCREMENT, deleting the newest records gives their ids to what is typed next, which an id cursor would
    skip (review, 2026-10-16). typing.last_id 0 is the start (`again`)."""
    last = int(_get(whole, "typing.last_id", "0"))
    if not last:
        return ("", 0)
    at = _get(whole, "typing.last_at")
    if not at:                                   # a cursor from before 0.15.7: the time of that record, if any
        with whole._lock:
            row = whole.db.execute("SELECT recorded_at FROM records WHERE tool=? AND topic=? AND id<=? ORDER BY id DESC"
                                   " LIMIT 1", (SOURCE, COMMIT, last)).fetchone()
        at = row[0] if row else ""
    return (at, last)


def _typed(whole: WholeMemory, after: tuple = ("", 0), containing: str | None = None) -> list[dict]:
    """What the user typed (ime-commit) after the cursor, in the order it came in; not what the input method
    committed for them when they switched away (`auto`): that was its guess, not their choice."""
    at, last = after
    q, args = ("SELECT id, text, data_json, happened_at, recorded_at, sensitive FROM records WHERE tool=? AND topic=?"
               " AND (recorded_at>? OR (recorded_at=? AND id>?))", [SOURCE, COMMIT, at, at, last])
    if containing:
        q += " AND instr(text, ?) > 0"
        args.append(containing)
    with whole._lock:
        rows = whole.db.execute(q + " ORDER BY recorded_at, id", args).fetchall()
    out = []
    for r in rows:
        data = json.loads(r["data_json"]) if r["data_json"] else {}
        if not (isinstance(data, dict) and data.get("auto")):
            out.append({"id": r["id"], "text": r["text"], "day": r["happened_at"][:10], "at": r["recorded_at"]})
    return out


def _dismissed(whole: WholeMemory) -> list[str]:
    """Candidates the user dismissed in the input method (Shift+⌫): never a term."""
    with whole._lock:
        rows = whole.db.execute("SELECT data_json FROM records WHERE tool=? AND topic=?", (SOURCE, FORGET)).fetchall()
    out = []
    for (data_json,) in rows:
        data = json.loads(data_json) if data_json else {}
        if isinstance(data, dict) and data.get("text"):
            out.append(str(data["text"]))
    return out


def again(whole: WholeMemory) -> None:
    """Go over all the typing again from the start, at the next run (when the rules changed).
    What is already known only gains evidence; what the user rejected stays out."""
    _put(whole, "typing.last_id", 0)
    _put(whole, "typing.last_at", "")


def due(whole: WholeMemory, now: float | None = None) -> tuple[bool, int]:
    """Whether a run is due, and how many typed segments wait."""
    now = time.time() if now is None else now
    waiting = len(_typed(whole, _cursor(whole)))
    last = float(_get(whole, "typing.last_run", "0"))
    return waiting >= EVERY or (waiting > 0 and now - last >= DAILY), waiting


# ---- asking the model ---------------------------------------------------------------------------------------
def _lines(items: list[str]) -> str:
    return "\n".join(f"- {t}" for t in items)


def messages(batch: list[dict], known: list[str], watching: list[str], rejected: list[str], dismissed: list[str]) -> list[dict]:
    """The request for a batch. While 螺壳 is in English (LUOKE_LANG=en) the user turn ends with a note in English
    (the `en` section: interests in English, terms as typed); in Chinese it is what it always was."""
    text = prompt_files.fill(P["user"], {
        "known": _lines(known), "watching": _lines(watching), "rejected": _lines(rejected), "dismissed": _lines(dismissed),
        "segments": "\n".join(f"{i}. {' '.join(s['text'].split())[:SEGMENT_CHARS]}" for i, s in enumerate(batch, 1)),
        "en": "1" if ui_english() else "",
    }, f"{TASK}.user.txt")
    return [{"role": "system", "content": PROMPT}, {"role": "user", "content": text}]


def batches(segments: list[dict], max_chars: int, size: int, overhead: int) -> list[list[dict]]:
    """Segments in order, as many per request as the hub's limits allow."""
    out, cur, used = [], [], overhead
    for s in segments:
        n = min(len(s["text"]), SEGMENT_CHARS) + 8
        if cur and (len(cur) >= size or used + n > max_chars):
            out.append(cur)
            cur, used = [], overhead
        cur.append(s)
        used += n
    return out + ([cur] if cur else [])


def answered(content: str, keys: tuple) -> bool:
    """Whether the model's answer came back whole: a JSON object with every key asked for. A cut-off answer (the
    output ran out) is not one -- the batch it was about must not be passed by as if read."""
    try:
        obj = json.loads(content)
    except ValueError:
        start, end = content.find("{"), content.rfind("}")
        try:
            obj = json.loads(content[start:end + 1]) if 0 <= start < end else None
        except ValueError:
            obj = None
    return isinstance(obj, dict) and all(isinstance(obj.get(k), list) for k in keys)


def size(whole: WholeMemory, line: str, batch: int, max_chars: int) -> tuple:
    """A line whose last answer was cut off asks with half as much until a run goes through (at least 5 items)."""
    if _get(whole, f"{line}.small") == "1":
        return max(5, batch // 2), max(1500, max_chars // 2)
    return batch, max_chars


def parse(content: str, count: int) -> dict:
    """The model's answer, kept to what can be true: known segment numbers, sensible lengths."""
    try:
        obj = json.loads(content)
    except ValueError:
        start, end = content.find("{"), content.rfind("}")
        try:
            obj = json.loads(content[start:end + 1]) if 0 <= start < end else {}
        except ValueError:
            obj = {}
    out: dict = {"terms": [], "interests": []}
    for key in out:
        for item in (obj.get(key) if isinstance(obj, dict) else None) or []:
            if not isinstance(item, dict):
                continue
            text = " ".join(str(item.get("text") or "").split())
            ev = sorted({int(x) for x in item.get("evidence") or [] if isinstance(x, (int, float)) and 1 <= int(x) <= count})
            if text and ev and (key == "terms" or len(ev) >= 2):     # an interest rests on two segments at least
                out[key].append({"text": text, "evidence": ev})
    return out


# ---- deciding ---------------------------------------------------------------------------------------------
def _latest_per_day(found: list[dict]) -> list[int]:
    by_day: dict = {}
    for r in found:
        by_day[r["day"]] = r["id"]                  # oldest first, so the last one of each day wins
    return [by_day[d] for d in sorted(by_day)[-CITES:]]


def _lately(found: list[dict], now: str) -> list[dict]:
    """What was typed in the last STALE_DAYS: what counts towards a term or an interest."""
    since = time.strftime("%Y-%m-%d", time.localtime(time.mktime(time.strptime(now[:10], "%Y-%m-%d")) - STALE_DAYS * 86400))
    return [r for r in found if r["day"] >= since]


def _times(text: str, term: str) -> int:
    """How often the term is in the text: a Latin term as a word of its own ("hub" is not in "github")."""
    head = r"(?<![A-Za-z0-9])" if term[:1].isascii() and term[:1].isalnum() else ""
    tail = r"(?![A-Za-z0-9])" if term[-1:].isascii() and term[-1:].isalnum() else ""
    return len(re.findall(head + re.escape(term) + tail, text))


def _inflated(whole: WholeMemory, term: str) -> bool:
    """Below the bar as a word, though counted inside longer words it was over it (before 0.26.3)."""
    found = _typed(whole, containing=term)
    words = [r for r in found if _times(r["text"], term)]
    times = sum(_times(r["text"], term) for r in words)
    return times < sum(r["text"].count(term) for r in found) and (times < MIN_TIMES or len({r["day"] for r in words}) < MIN_DAYS)


def _candidate(whole: WholeMemory, kind: str, text: str, ids: list[int], now: str) -> dict | None:
    """Keep what was seen but has not come in yet, with the records it rests on (forgetting them forgets it)."""
    with whole._lock, whole.db:
        row = next((dict(r) for r in whole.db.execute("SELECT id, text, record_ids FROM candidates WHERE kind=?", (kind,))
                    if _same(r["text"], text)), None)
        if row:
            ids = sorted(set(ids) | set(json.loads(row["record_ids"])))
            whole.db.execute("UPDATE candidates SET record_ids=?, last_seen=? WHERE id=?", (json.dumps(ids), now, row["id"]))
        elif ids:
            whole.db.execute("INSERT INTO candidates (kind, text, record_ids, first_seen, last_seen) VALUES (?, ?, ?, ?, ?)",
                             (kind, text, json.dumps(sorted(ids)), now, now))
    return dict(row, record_ids=json.dumps(ids)) if row else None


def _drop_candidate(whole: WholeMemory, kind: str, text: str) -> None:
    with whole._lock, whole.db:
        for r in whole.db.execute("SELECT id, text FROM candidates WHERE kind=?", (kind,)).fetchall():
            if _same(r["text"], text):
                whole.db.execute("DELETE FROM candidates WHERE id=?", (r["id"],))


def _term(whole: WholeMemory, text: str, blocked: list[str], now: str, moved: int = 0, *, data: dict | None = None,
          most: int = TERM_CHARS[1]) -> int | str:
    """The term's note (in effect, or waiting for the user), or why not: "blocked" or "not yet". `moved`: how far
    this user's feedback moved the bar (fit). `data` goes with the note ({"sort": "name"} for an English name), and
    `most` is how long it may be."""
    if (not (TERM_CHARS[0] <= len(text) <= most) or never_kept(text) or any(_same(text, b) for b in blocked)
            or everyday(text)):
        _drop_candidate(whole, "term", text)
        return "blocked"
    found = [r for r in _lately(_typed(whole, containing=text), now) if _times(r["text"], text)]
    days, times = {r["day"] for r in found}, sum(_times(r["text"], text) for r in found)
    need_days, need_times = max(1, MIN_DAYS + moved), max(ASK_TIMES, MIN_TIMES + moved)
    if times < ASK_TIMES:
        _candidate(whole, "term", text, [r["id"] for r in found], now)
        return "not yet"                             # counted again next run
    _drop_candidate(whole, "term", text)
    cites = _latest_per_day(found)
    if len(days) < need_days or times < need_times:
        nid = whole.propose("term", text, cites, now=now, data=data,
                            why=f"已在 {len(days)} 天的打字里见到 {times} 次；满 {need_days} 天、{need_times} 次就直接记下")
        return nid or "blocked"
    same = whole._same_note("term", text)
    if same and same["status"] == "active" and len(whole.note(same["id"])["cites"]) >= CITES:
        return same["id"]                            # already well founded
    nid = whole.conclude("term", text, cites, why=f"在 {len(days)} 天的打字里出现 {times} 次", now=now, data=data)
    _waits(whole, nid)
    return nid or "blocked"


def _interest(whole: WholeMemory, text: str, ids: list[int], blocked: list[str], now: str, moved: int = 0) -> int | str:
    """The interest's note (in effect, or waiting for the user while its evidence gathers), or "blocked"."""
    if len(text) > interest_chars() or never_kept(text) or any(_same(text, b) for b in blocked):
        _drop_candidate(whole, "interest", text)
        return "blocked"
    row = _candidate(whole, "interest", text, ids, now)
    ids = sorted(set(ids) | set(json.loads(row["record_ids"]) if row else []))
    with whole._lock:
        found = _lately([{"id": r[0], "day": r[1][:10]} for r in whole.db.execute(
            f"SELECT id, happened_at FROM records WHERE tool=? AND topic=? AND id IN ({','.join('?' * len(ids))})"
            " ORDER BY id", [SOURCE, COMMIT] + ids)], now)
    days = {r["day"] for r in found}
    if not found:
        return "blocked"
    if len(found) < MIN_SEGMENTS:                    # one segment is not yet a topic: it waits as a candidate
        return "not yet"
    cites = _latest_per_day(found) if len(days) > 1 else [r["id"] for r in found][-CITES:]
    need = max(2, MIN_DAYS + moved)
    if len(days) < need:
        nid = whole.propose("interest", text, cites, now=now,
                            why=f"已在 {len(days)} 天的打字里谈到；满 {need} 天就直接记下")
        return nid or "blocked"
    _drop_candidate(whole, "interest", text)
    nid = whole.conclude("interest", text, _latest_per_day(found), why=f"在 {len(days)} 天的打字里谈到", now=now)
    _waits(whole, nid)
    return nid or "blocked"


def _waits(whole: WholeMemory, nid) -> None:
    """conclude can still leave a guess (sensitive evidence, a bar raised by the user's word on these records):
    its reason then says it waits for the user, not as if it had taken effect."""
    n = whole.note(nid) if nid else None
    if n and n["status"] == "proposed" and n.get("why") and not n["why"].endswith("等你确认"):
        whole._rewhy(nid, f"{n['why']}，先等你确认")


WHY = {"not due": "还没到时候", "busy": "螺壳在忙", "paused": "后台暂停中", "interrupted": "被打断",
       "not_ready": "模型还没准备好", "needs_user": "内存不够", "running": "已经在跑",
       "task unsupported": "这台 Mac 不支持从打字里归纳", "unsupported": "这台 Mac 不支持从打字里归纳",
       "task": "归纳任务现在用不了", "task_unavailable": "归纳任务现在用不了", "unreachable": "螺壳没有运行"}


def outcome(result: dict) -> str:
    """A run in one line of counts and reason codes, never content: for the learning table, the hub's stderr
    tail and the page."""
    def why(code: str) -> str:
        head = code if code in WHY else code.split(" ")[0]
        return f"{WHY[head]}（{code}）" if head in WHY else code
    if not result.get("ran"):
        return f"没有跑：{why(str(result.get('why')))}" + (f"，{result['waiting']} 段在等" if result.get("waiting") else "")
    line = f"归纳了 {result['segments']} 段，得出 {len(result['terms'])} 条常用说法、{len(result['interests'])} 个话题"
    if result.get("asking"):
        line += f"（{result['asking']} 条等你确认）"
    held = result.get("held") or {}
    parts = [f"{held[k]} {what}" for k, what in (("not yet", "条说法只出现过一次，接着数"),
                                                 ("blocked", "条挡掉了（用户不要的、太长、像密码）")) if held.get(k)]
    if parts:
        line += "；" + "，".join(parts)
    elif result["segments"] and not (result["terms"] or result["interests"]):
        line += "；模型没有提出候选"
    if result.get("skipped"):
        line += f"；{result['skipped']} 段模型几次都出错，跳过了"
    return line + (f"；停在：{why(result['stopped'])}，下次接着" if result.get("stopped") else "")


def learn(whole: WholeMemory, hub: Hub, *, force: bool = False, now: float | None = None) -> dict:
    """One run over what was typed since the last: what was learnt, or why nothing was. Every attempt leaves
    its outcome (counts and reason codes) in the learning table. Then the memory ruminates (ADR 0012), with or
    without the model: `result["rumination"]`."""
    now = time.time() if now is None else now
    # Thinking over what is known needs no model and takes a moment: first, so a run the hub wraps up early (the
    # user came back) still leaves its questions and suggestions; again at the end, with what was learnt.
    first = ruminate(whole, now)
    try:
        result = _learn(whole, hub, force=force, now=now)
    except HubError as ex:                       # no hub, the engine failed...: said, and the rest goes on
        result = {"ran": False, "why": ex.code, "error": ex.code}
    _put(whole, "typing.last_attempt", now)
    _put(whole, "typing.last_outcome", outcome(result))
    from . import topics                         # the second line: topics from what the user does in luoke-mail
    try:
        result["topics"] = topics.run(whole, hub, force=force, now=now)
    except HubError as ex:
        result["topics"] = {"ran": False, "why": ex.code}
    _put(whole, "topics.last_outcome", topics.outcome(result["topics"]))
    again_ = ruminate(whole, now)
    result["rumination"] = {k: first.get(k, 0) + again_.get(k, 0) for k in again_}
    return result


# ---- rumination (ADR 0012): no model; what the memory thinks over between runs --------------------------------
STALE_DAYS = 90                    # an interest or term of luoke-mem's with nothing newer than this goes back to a guess
ASKS_PER_DAY = 3                   # questions and suggestions together, a day at most (UI spec v2 §18.1, 0.37)
ASK_FOR_DAYS = 14                  # what is on the list expires after this
CLEARS_DAYS, MIN_CLEARS = 30, 2    # a sender the user cleared out themselves this often lately: suggest unsubscribing
SAME_DOING = 600                   # seconds: a suggestion changed and carried out within them is done once
MIN_HABIT = 2                      # the same thing done by hand this often is a habit worth noting (testing period)
ASK_TEXTS = {"interest": "你在关注「{text}」吗？", "term": "「{text}」是你常用的说法吗？",
             "dislike": "你对「{text}」不感兴趣吗？", "preference": "「{text}」是你的处理习惯吗？", "fact": "「{text}」，对吗？"}


def ruminate(whole: WholeMemory, now: float | None = None) -> dict:
    """Think over what is known (ADR 0012), in the idle job, without the model:
    - demote: luoke-mem's interests and terms the user never took a stand on, with no evidence newer than
      STALE_DAYS, go back to a guess (likely -> guess);
    - ask: what only the user can answer (_worth_asking: an institution's fact whose letters have gone quiet or now
      say otherwise), never sensitive ones -- with a real reason; the other guesses wait on 全部记忆 (0.37);
    - habits (ADR 0012 amendment): from what the user did in luoke-mail -- changed its suggestion
      (mail-override), or archived, binned, marked by hand there or elsewhere (mail-acted) -- the same thing for one
      sender and kind of mail (category) MIN_HABIT times: a habit with {account, sender, category, action}, graded
      by the table; undoing what a habit did by itself (mail-undo-auto) sends it back to a guess;
    - same person (0.39): two people the memory keeps apart whose names look alike (one inside the other) or whose
      addresses are the same before the @: 「是同一个人吗？」, after the questions about notes (_same_people);
    - suggest: from what the user does over and over, with its evidence; a habit
      that could run by itself is offered ("以后都这样？") as soon as it is seen, and yes makes it the user's (sure, `auto`).
    Questions first, then suggestions, ASKS_PER_DAY a day at most together (UI spec v2 §18.1, 0.37).
    It only proposes: what a suggestion would do, a tool does with the user's say.
    Returns counts; `rumination.last` keeps them for the page."""
    now = time.time() if now is None else now
    at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
    expires = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now + ASK_FOR_DAYS * 86400))
    done = {"tidied": _tidy(whole, at), "demoted": _demote(whole, at), "habits": _habits(whole, at),
            "undone": _undone(whole, at), "people": _people(whole, at), "names": _names(whole, at),
            "questions": 0, "suggestions": 0}
    made = _made_today(whole, at)
    with whole._lock:
        had = {r[0] for r in whole.db.execute("SELECT id FROM asks").fetchall()}   # ask() returns an open one as it is
    room = ASKS_PER_DAY - made.get("question", 0) - made.get("suggestion", 0)
    worth = _worth_asking(whole, at)
    _withdraw_unworthy(whole, {n["id"] for n in worth}, at)
    for n in worth:
        if room <= 0:
            break
        text = n.get("ask_text") or ASK_TEXTS.get(n["kind"], "「{text}」，对吗？").format(text=n["text"])
        aid = whole.ask("question", text, n.get("ask_why") or ask_reason(n, n.get("sources") or set()),
                        about_note=n["id"], about_kind=n["kind"], rank=n["cites"], key=f"note:{n['id']}",
                        answer={"type": "choice", "options": ["对", "不对", "以前是，现在不是", "以后再说"]}, expires_at=expires, now=at)
        if aid and aid not in had:
            room -= 1
            done["questions"] += 1
    pairs = _same_people(whole)
    _withdraw_pairs(whole, {p["key"] for p in pairs}, at)
    for p in pairs:
        if room <= 0:
            break
        aid = whole.ask("question", p["text"], p["why"], evidence=p["evidence"], key=p["key"], rank=p["rank"],
                        answer={"type": "yes_no"}, expires_at=expires, now=at)
        if aid and aid not in had:
            room -= 1
            done["questions"] += 1
    for s in _suggestions(whole, at):
        if room <= 0:
            break
        aid = whole.ask("suggestion", s["text"], s["why"], evidence=s["evidence"], rank=s["rank"], key=s["key"],
                        sensitive=s["sensitive"], answer={"type": "choice", "options": s.get("options") or ["有用", "没用", "别再提"]},
                        about_note=s.get("about_note"), about_kind=s.get("about_kind"), action=s.get("action"),
                        expires_at=expires, now=at)
        if aid and aid not in had:
            room -= 1
            done["suggestions"] += 1
    _put(whole, "rumination.last", json.dumps({"at": at, **done}))
    return done


def _latin(whole: WholeMemory, ids: list[int]) -> bool:
    """Whether the records a note rests on are in English (memory.latin_side)."""
    from .memory import latin_side, record_texts
    if not ids:
        return False
    with whole._lock:
        rows = whole.db.execute(f"SELECT text, data_json FROM records WHERE id IN ({','.join('?' * len(ids))})",
                                list(ids)).fetchall()
    return latin_side(record_texts((r[0], r[1]) for r in rows))


def _tidy(whole: WholeMemory, at: str) -> int:
    """What is already there, put through what new understanding goes through (in effect as well as
    guesses): an everyday word as a term, a topic from typing on one segment, a name that is only a
    brand, an interest or dislike resting on labels or clear-outs alone -- set aside (superseded, pointing nowhere: kept, not shown; a topic on one segment goes back to the
    candidates and gathers its evidence there); one fact written twice -- folded into the first. Only what the user
    never took a stand on. Returns how many."""
    from .memory import _same_fact
    from .topics import brand
    with whole._lock:
        rows = [dict(r) for r in whole.db.execute(
            "SELECT id, kind, text, topic, tool, status, formed_at, data_json FROM notes WHERE status IN ('proposed', 'observed', 'active')"
            " AND origin='inferred' AND decided_at IS NULL ORDER BY formed_at, id")]   # in effect too
    aside, folded, back, watch = [], [], [], []
    moved = fit.standing(whole)
    for n in rows:
        cited = whole._cites_of(n["id"])
        if n["kind"] == "fact" and n["status"] == "proposed" and moved.get(fit.family("fact", n["topic"], None, False), 0) > 0:
            watch.append(n["id"])               # this user keeps saying no to these: under watch, out of the way
        if n["kind"] == "term" and n["status"] == "active" and _inflated(whole, n["text"]):
            back.append(n["id"])                # in effect by a count of its letters inside longer words: a guess again
        if n["kind"] == "term" and (everyday(n["text"])
                                    or (sum(_times(r["text"], n["text"]) for r in _typed(whole, containing=n["text"])) < ASK_TIMES
                                        and '"person"' not in (n["data_json"] or ""))):   # a name: from the mail
            aside.append(n["id"])               # the second: counted inside longer words before 0.26.3
        elif n["kind"] in ("interest", "taste") and brand(n["text"], latin=written_english(n["data_json"]) or _latin(whole, cited)):
            aside.append(n["id"])
        elif n["kind"] in ("interest", "dislike") and cited and _only_labels(whole, cited):
            aside.append(n["id"])               # a label one made says one keeps things in order (ADR 0015)
        elif n["kind"] == "interest" and n["tool"] == "luoke-mem":
            with whole._lock:
                typed = [r[0] for r in whole.db.execute(
                    f"SELECT id FROM records WHERE topic=? AND id IN ({','.join('?' * len(cited)) or 'NULL'})", [COMMIT] + cited)]
            if typed and len(typed) < MIN_SEGMENTS and len(typed) == len(cited):
                _candidate(whole, "interest", n["text"], typed, at)
                aside.append(n["id"])
    if back:
        with whole._lock, whole.db:
            whole.db.execute(f"UPDATE notes SET status='proposed' WHERE id IN ({','.join('?' * len(back))})", back)
    if watch:
        with whole._lock, whole.db:
            whole.db.execute(f"UPDATE notes SET status='observed' WHERE id IN ({','.join('?' * len(watch))})", watch)
    from .memory import _split_off
    facts = [n for n in rows if n["kind"] == "fact" and n["id"] not in aside and not _split_off(n)]
    with whole._lock:
        kept = [dict(r) for r in whole.db.execute("SELECT id, text, topic, data_json FROM notes WHERE kind='fact' AND status IN"
                                                   " ('active', 'proposed', 'observed', 'past') ORDER BY decided_at IS NULL,"
                                                   " status<>'active', formed_at, id")]
    for n in facts:
        into = next((k for k in kept if k["id"] != n["id"] and k["id"] not in folded and not _split_off(k)
                     and _same_fact(k["topic"], k["text"], n["topic"], n["text"])), None)
        if into and [k["id"] for k in kept].index(into["id"]) < [k["id"] for k in kept].index(n["id"]):
            folded.append(n["id"])
            with whole._lock, whole.db:
                whole.db.execute("INSERT OR IGNORE INTO cites (note_id, record_id) SELECT ?, record_id FROM cites WHERE note_id=?",
                                 (into["id"], n["id"]))
                whole.db.execute("UPDATE notes SET status='superseded', superseded_by=? WHERE id=?", (into["id"], n["id"]))
    if aside or folded:                        # what was asked about them is taken back, a fact folded alone too
        with whole._lock, whole.db:
            if aside:
                whole.db.execute(f"UPDATE notes SET status='superseded', superseded_by=NULL WHERE id IN ({','.join('?' * len(aside))})", aside)
            whole.db.execute(WITHDRAW_ASKS + f" AND about_note IN ({','.join('?' * len(aside + folded))})", [at] + aside + folded)
    return len(aside) + len(folded)


def _blocked(whole: WholeMemory) -> list[str]:
    return [n["text"] for n in whole.notes(kinds=["term"], status=["rejected"])] + _dismissed(whole)


def _named(text: str, blocked: list[str]) -> bool:
    """Whether a name may be a term: long enough, not a credential, not an everyday word, not struck."""
    most = TERM_CHARS[1] if re.search(r"[\u4e00-\u9fff]", text) else NAME_CHARS
    return (TERM_CHARS[0] <= len(text) <= most and not never_kept(text) and "@" not in text
            and "".join(text.casefold().split()) not in ENGLISH_COMMON and not everyday(text)
            and not any(_same(text, b) for b in blocked))


def _people(whole: WholeMemory, at: str) -> int:
    """People (0.30): the facts from the user's own mail about each person and whom the user writes to gathered
    into one (link_people); the names of those in effect become the user's terms -- `data.sort` "person", pointing
    at them -- resting on the mail that names them or the months the user wrote to them, graded by the table like
    any term (GRADES: sent-mail on 2 days a week apart; mail-contact in 2 months). Never
    asked: a wrong one costs next to nothing and can be struck. Not from mail older than STALE_DAYS (the term
    would only be demoted again). Returns how many people there are."""
    count = whole.link_people(now=at)                # first: the profiles say when the user last wrote to whom
    if whole.age(now=at):                            # a relation with no mail to them for long: 以前 (0.31)
        count = whole.link_people(now=at)
    blocked = _blocked(whole)
    for e in whole.entities(kind="person", status=["active"]):
        written = (e.get("contact") or {}).get("records") or []          # whom the user writes to (0.31)
        with whole._lock:
            rows = whole.db.execute(
                "SELECT DISTINCT r.id, r.happened_at FROM notes n JOIN cites c ON c.note_id=n.id JOIN records r"
                " ON r.id=c.record_id WHERE n.entity=? AND n.kind='fact' AND n.status IN ('active', 'past')"
                " AND r.speaker='user'", (e["id"],)).fetchall()
            if written:
                rows += whole.db.execute(f"SELECT id, happened_at FROM records WHERE speaker='user' AND id IN"
                                         f" ({','.join('?' * len(written))})", written).fetchall()
        if not rows or _days(max(r[1] for r in rows)[:19], at) > STALE_DAYS:
            continue
        rel = next((r["relation"] for r in e["relations"] if r["status"] == "active"), "")
        for a in e["aliases"]:
            name = a.get("name")
            if not name or not _named(name, blocked):
                continue
            nid = whole.conclude("term", name, [r[0] for r in rows], data={"sort": "person"}, now=at,
                                 why=(f"你发出的邮件里写到的人" + (f"（{rel}）" if rel else "")) if rel
                                 else f"你常写信给这个人（{(e.get('contact') or {}).get('months', 0)} 个月）")
            if nid:
                with whole._lock, whole.db:
                    whole.db.execute("UPDATE notes SET entity=? WHERE id=? AND origin<>'user'", (e["id"], nid))   # follows the name
    return count


def _names(whole: WholeMemory, at: str) -> int:
    """English names the user types (0.30, voice hotwords): runs of capitalised words in what was typed since the
    last time (`names.last_at`, `names.last_id`), everyday words at either end left off, each through the same
    bar as any term from typing (_term: MIN_DAYS days, MIN_TIMES times; a guess before), `data.sort` "name".
    No model: a regular expression, so it runs whether or not the model is there. Returns how many it counted."""
    after = (_get(whole, "names.last_at"), _int(_get(whole, "names.last_id", "0")))
    new = _typed(whole, after if after[1] else ("", 0))
    seen = set()
    for r in new:
        for m in PROPER.finditer(r["text"]):
            words = m.group(0).split()
            while words and words[0].casefold() in SENTENCE_WORDS:     # "The Claude Code" -> "Claude Code",
                words.pop(0)                                          # but "Claude Code" keeps its "Code"
            while words and words[-1].casefold() in SENTENCE_WORDS:
                words.pop()
            if words:
                seen.add(" ".join(words))
    with whole._lock:                                # guesses waiting for more: counted again
        seen |= {r[0] for r in whole.db.execute("SELECT text FROM notes WHERE kind='term' AND status='proposed'"
                                                " AND data_json LIKE '%\"name\"%'")}
    blocked, moved, n = _blocked(whole), fit.standing(whole).get("term", 0), 0
    for text in sorted(seen):
        if _named(text, blocked):
            _term(whole, text, blocked, at, moved, data={"sort": "name"}, most=NAME_CHARS)
            n += 1
    if new:
        _put(whole, "names.last_id", new[-1]["id"])
        _put(whole, "names.last_at", new[-1]["at"])
    return n


def _only_labels(whole: WholeMemory, cited: list) -> bool:
    """Whether all an interest or dislike rests on is labels the user made or mail they cleared out: that says they
    keep their mail in order, not what they like or not (ADR 0015)."""
    with whole._lock:
        topics = {r[0] for r in whole.db.execute(
            f"SELECT DISTINCT topic FROM records WHERE id IN ({','.join('?' * len(cited))}) AND speaker='user'", cited)}
    return bool(topics) and topics <= {"own-label", "mail-cleared"}


def _demote(whole: WholeMemory, at: str) -> int:
    with whole._lock:
        rows = whole.db.execute(
            "SELECT n.id, MAX(r.happened_at) FROM notes n JOIN cites c ON c.note_id=n.id JOIN records r ON r.id=c.record_id"
            " WHERE n.tool='luoke-mem' AND n.kind IN ('interest', 'term') AND n.status='active' AND n.decided_at IS NULL"
            " AND n.origin='inferred' GROUP BY n.id").fetchall()
    stale = [nid for nid, last in rows if last and _days(last[:19], at) > STALE_DAYS]
    if stale:
        with whole._lock, whole.db:
            whole.db.execute(f"UPDATE notes SET status='proposed' WHERE id IN ({','.join('?' * len(stale))})", stale)
    return len(stale)


def _mail_acts(whole: WholeMemory, topic: str, field: str = "sender") -> list:
    """luoke-mail's records of what the user did by hand: (id, data, happened_at), oldest first. What a rule did
    (by=rule) is never evidence of a habit: it would only prove itself (ADR 0012 amendment 5)."""
    with whole._lock:
        rows = whole.db.execute("SELECT id, data_json, happened_at FROM records WHERE tool='luoke-mail' AND topic=?"
                                " AND speaker='user' ORDER BY happened_at, id", (topic,)).fetchall()
    out = []
    for rid, data_json, happened in rows:
        try:
            data = json.loads(data_json) if data_json else {}
        except ValueError:
            continue
        if isinstance(data, dict) and data.get(field) and data.get("by", "user") == "user":
            out.append((rid, data, happened))
    return out


def _habits(whole: WholeMemory, at: str) -> int:
    """Habits from what the user did by hand in luoke-mail, one for each mailbox, sender and action. Returns how
    many are new or newly in effect."""
    moved = fit.standing(whole)
    groups: dict = {}
    overrides: dict = {}                         # (account, sender, action) -> when the user changed a suggestion so
    for topic, field in (("mail-override", "to"), ("mail-acted", "action")):
        for rid, data, happened in _mail_acts(whole, topic):
            act = MAIL_CODES.get(data.get(field), data.get(field))
            key3 = (data.get("account") or "", data["sender"], act)
            if topic == "mail-override":
                overrides.setdefault(key3, []).append(happened)
            elif (_int(data.get("after_override")) >= max(1, _int(data.get("count")))
                  or any(abs(_days(happened, h)) * 86400 <= SAME_DOING for h in overrides.get(key3, []))):
                continue                         # carrying out the suggestion just changed: one doing
                                                 # (luoke-mail 0.17.1 marks it: after_override)
            action = MAIL_CODES.get(data.get(field), data.get(field))   # what luoke-mail wrote before 0.15.5
            if action not in ACTION_NAMES:
                continue
            cat = str(data.get("category") or "")
            extra = {k: data[k] for k in ("label", "filter") if action == k and data.get(k)}   # which label, which rule
            g = groups.setdefault((data.get("account") or "", data["sender"], cat, action, json.dumps(extra, sort_keys=True,
                                                                                                    ensure_ascii=False)),
                                  {"ids": [], "topics": set(), "name": data.get("name") or data["sender"], "extra": extra})
            g["ids"].append(rid)
            g["topics"].add(topic)
            g["name"] = data.get("name") or g["name"]
    made = 0
    for (account, sender, cat, action, key), g in groups.items():
        if len(g["ids"]) < max(1, MIN_HABIT + moved.get(fit.family("preference", None, {"action": action, "category": cat}, False), 0)):
            continue                                 # the bar this user's answers set for this action and kind of mail
        said, act = CATEGORY_NAMES.get(cat, cat), action_name(action, g["extra"])
        text = f"{g['name']}的{said}邮件都{act}" if cat else f"{g['name']}的邮件都{act}"
        data = {"account": account, "sender": sender, "action": action, "name": g["name"], **g["extra"]}
        if cat:
            data["category"] = cat
        topic = f"habit:{account}:{sender}:{cat}" if cat else f"habit:{account}:{sender}"
        if action in ("label", "filter"):                # a label is added beside what else is done
            topic += f":{action}:{key}"
        before = whole._same_note("preference", text)
        if "mail-override" in g["topics"]:
            why = f"邮件助手的建议 {len(g['ids'])} 次被改为{act}"
            nid = whole.conclude("preference", text, g["ids"], topic=topic, why=why, data=data, now=at)
        else:
            why = f"已手动{act} {len(g['ids'])} 次"
            nid = whole.propose("preference", text, g["ids"], topic=topic, why=why, data=data, now=at)
        after = whole.note(nid) if nid else None
        if after and (not before or before["status"] != after["status"]):
            made += 1
    return made


def _undone(whole: WholeMemory, at: str) -> int:
    """The user undid what a habit did by itself: counter-evidence, the habit goes back to a guess (and is no
    longer carried out by itself). The undoing is cited, so it counts once."""
    n = 0
    for rid, data, happened in _mail_acts(whole, "mail-undo-auto", "note_id"):
        try:
            nid = int(data.get("note_id"))
        except (TypeError, ValueError):
            continue
        with whole._lock:
            row = whole.db.execute("SELECT status FROM notes WHERE id=? AND kind='preference'", (nid,)).fetchone()
            cited = whole.db.execute("SELECT 1 FROM cites WHERE note_id=? AND record_id=?", (nid, rid)).fetchone()
        if not row or cited or row[0] not in ("active", "proposed"):
            continue
        with whole._lock, whole.db:
            whole.db.execute("INSERT OR IGNORE INTO cites (note_id, record_id) VALUES (?,?)", (nid, rid))
            whole.db.execute("UPDATE notes SET status='proposed', decided_at=NULL WHERE id=? AND status='active'", (nid,))
        n += 1
    return n


def _made_today(whole: WholeMemory, at: str) -> dict:
    with whole._lock:
        return dict(whole.db.execute("SELECT kind, COUNT(*) FROM asks WHERE tool='luoke-mem' AND substr(created_at, 1, 10)=?"
                                     " GROUP BY kind", (at[:10],)).fetchall())




RECHECK_DAYS = 90                   # an institution's letters older than this: only the user knows if it still holds


def _worth_asking(whole: WholeMemory, at: str | None = None) -> list:
    """What is worth asking, newest evidence first: only what the user alone can answer (UI spec v2 §18.3, 0.37) --
    a fact about an institution with much evidence whose letters have gone quiet, or a confirmed one the letters now
    word differently: whether it still holds.
    Not (0.37): a guess that is only the user's to confirm (a habit done by hand, an interest): it waits on
    全部记忆 as 待确认; a topic from typing a day short of taking effect: it comes in by itself; a term: the input
    method keeps those. Never: dislikes, the digest's taste, sensitive ones, what was seen only long ago."""
    from .memory import EVIDENCE, _inst
    at = at or time.strftime("%Y-%m-%d %H:%M:%S")
    with whole._lock:
        rows = [dict(r) for r in whole.db.execute(
            "SELECT n.*, COUNT(c.record_id) AS cites FROM notes n LEFT JOIN cites c ON c.note_id=n.id"
            " WHERE n.sensitive IS NULL AND n.status IN ('proposed', 'observed', 'active') AND n.kind='fact'"
            " GROUP BY n.id ORDER BY cites DESC, n.formed_at DESC")]
    out = []
    for n in rows:
        n["fresh"] = whole._fresh(n["id"])
        if not n["fresh"]:
            continue
        if _inst(n.get("topic")):
            d = json.loads(n.get("data_json") or "null") or {}
            if n["decided_at"] and d.get("newer"):             # confirmed, but the letters say otherwise now
                n["order"] = 1
                n["ask_text"] = f"「{n['text']}」，现在还是这样吗？"
                n["ask_why"] = f"最近的邮件里写的是「{d['newer']}」，和你确认过的不一样。"
                out.append(n)
                continue
            if n["decided_at"]:
                continue
            with whole._lock:
                ev = [json.loads(r[0]) for r in whole.db.execute(
                    "SELECT r.data_json FROM cites c JOIN records r ON r.id=c.record_id WHERE c.note_id=? AND"
                    " r.speaker='third_party' AND r.data_json IS NOT NULL", (n["id"],))]
            count = max([int(e.get("count") or 0) for e in ev if isinstance(e, dict)] or [0])
            last = max([str(e.get("last") or "") for e in ev if isinstance(e, dict)] or [""])
            if count >= EVIDENCE["count"] and _day(last) and _days(_day(last), at) > RECHECK_DAYS:
                n["order"] = 1
                n["ask_text"] = f"「{n['text']}」，现在还是这样吗？"
                n["ask_why"] = f"以前常收到它的邮件（{count} 封），最近少了。"
                out.append(n)
    return sorted(out, key=lambda n: (n["order"], n["fresh"][:7], n["cites"]), reverse=True)




def _withdraw_unworthy(whole: WholeMemory, worth: set, at: str) -> None:
    """What the memory asked about a note that is no longer worth asking (rules changed, or it waits for its
    evidence now) is taken back."""
    with whole._lock:
        open_ = [r[0] for r in whole.db.execute("SELECT id FROM asks WHERE tool='luoke-mem' AND kind='question' AND status='open'"
                                               " AND about_note IS NOT NULL AND about_note NOT IN"
                                               f" ({','.join('?' * len(worth)) or 'NULL'})", sorted(worth))]
    for aid in open_:
        whole.withdraw(aid, now=at)


_HAN = re.compile(r"[\u3400-\u9fff]")
LOCAL_MIN = 4                      # the part of an address before the @, at least this long to say two are alike
SAME_MORE = 3                      # a Chinese name inside another, this many characters more at most (王磊 / 王磊老师)


def _alike_names(a: str, b: str) -> bool:
    """Two names that may be one person's: a Chinese name and the same with a little more (王磊, 王磊老师); English
    names where the words of one are among the other's (Frank, Frank Lou; Lou Frank). Equal names are one person
    already (link_people)."""
    x, y = sorted((" ".join(a.casefold().split()), " ".join(b.casefold().split())), key=len)
    if not x or x == y:
        return False
    if _HAN.search(x):
        return len(x) >= 2 and y.startswith(x) and len(y) - len(x) <= SAME_MORE
    words_x, words_y = set(re.findall(r"[a-z]+", x)), set(re.findall(r"[a-z]+", y))
    return bool(words_x) and words_x <= words_y and any(len(w) >= 3 for w in words_x)


def _same_people(whole: WholeMemory) -> list:
    """Two people the memory could not tell are one (0.39): names alike (_alike_names), or the same address before
    the @ at two places (wanglei@ at work and at home). Only the user knows: ask. Each pair once, by the names or
    addresses that look alike (same_person_key); one the user said 不是 to is never asked again (ask: never)."""
    people = whole.entities(kind="person")
    out, seen = [], set()
    for i, a in enumerate(people):
        for b in people[i + 1:]:
            hit = None
            for x in a["aliases"]:
                for y in b["aliases"]:
                    if x.get("name") and y.get("name") and _alike_names(x["name"], y["name"]):
                        hit = (x, y, "两个称呼，一个里带着另一个。")
                    elif x.get("address") and y.get("address"):
                        lx, _, dx = x["address"].partition("@")
                        ly, _, dy = y["address"].partition("@")
                        if lx == ly and dx != dy and len(lx) >= LOCAL_MIN:
                            hit = (x, y, f"两个邮箱地址 @ 前面一样（{lx}）。")
                    if hit:
                        break
                if hit:
                    break
            if not hit:
                continue
            key = same_person_key(_alias_key(hit[0]), _alias_key(hit[1]))
            if key in seen:
                continue
            seen.add(key)

            def says(e: dict) -> str:          # what tells them apart: how the user's mail calls them, where
                rel = list(dict.fromkeys(r["relation"] for r in e.get("relations") or []))
                addrs = [x["address"] for x in e["aliases"] if x.get("address")][:2]
                return f"「{e['name']}」" + (f"：{' · '.join((['、'.join(rel)] if rel else []) + addrs)}" if rel or addrs else "")
            out.append({"text": f"「{a['name']}」和「{b['name']}」是同一个人吗？", "why": hit[2], "key": key,
                        "evidence": f"{says(a)}；{says(b)}", "rank": a["notes"] + b["notes"]})
    return sorted(out, key=lambda p: -p["rank"])


def _withdraw_pairs(whole: WholeMemory, still: set, at: str) -> None:
    """A 「是不是同一个人」 no longer to ask (the user merged them on the page, or one went) is taken back."""
    with whole._lock:
        open_ = whole.db.execute("SELECT id, key FROM asks WHERE tool=? AND kind='question' AND status='open' AND key LIKE ?",
                                 (KEEPER, SAME_PERSON + "%")).fetchall()
    for aid, key in open_:
        if key not in still:
            whole.withdraw(aid, now=at)


def _suggestions(whole: WholeMemory, at: str) -> list:
    """A sender the user cleared out themselves (luoke-mail's mail-cleared, by the user) MIN_CLEARS times within
    CLEARS_DAYS: suggest unsubscribing. The evidence is those clear-outs."""
    with whole._lock:
        rows = whole.db.execute("SELECT ref, data_json, happened_at, sensitive FROM records WHERE tool='luoke-mail'"
                                " AND topic='mail-cleared' AND kind='activity' ORDER BY happened_at").fetchall()
    by: dict = {}
    for ref, data_json, happened, sens in rows:
        data = json.loads(data_json) if data_json else {}
        if not ref or not isinstance(data, dict) or data.get("by") != "user" or _days(happened[:19], at) > CLEARS_DAYS:
            continue
        g = by.setdefault(ref, {"sender": data.get("sender") or "这个发件人", "days": [], "count": 0, "sensitive": set()})
        g["days"].append(happened[5:10])
        g["count"] += int(data.get("count") or 0)
        g["sensitive"] |= set(filter(None, (sens or "").split(",")))
    out = []
    for ref, g in by.items():
        if len(g["days"]) < max(1, MIN_CLEARS + fit.standing(whole).get(fit.UNSUBSCRIBE, 0)):
            continue
        days = "、".join(f"{int(d[:2])} 月 {int(d[3:])} 日" for d in g["days"][-4:])
        out.append({"key": f"unsubscribe:{ref}", "rank": 10 * len(g["days"]), "sensitive": sorted(g["sensitive"]) or None,
                    "action": {"tool": "luoke-mail", "capability": "unsubscribe", "params": {"sender": ref}},
                    "text": f"「{g['sender']}」的邮件你最近自己整批清掉了 {len(g['days'])} 次，要不要在邮件助手里退订它？",
                    "why": "你一直没留它的邮件；退订以后就不用再清了。退订要你在邮件助手里点，螺壳不会自己动手。",
                    "evidence": f"你在 {days} 整批清掉了它的邮件" + (f"，共 {g['count']} 封" if g["count"] else "")})
    out += _habit_offers(whole)
    return sorted(out, key=lambda s: -s["rank"])


def _habit_offers(whole: WholeMemory) -> list:
    """Habits that could run by themselves (AUTO_ACTIONS), the user's say not yet given: "以后都这样？" -- yes
    confirms the habit. Offered as soon as it is seen (MIN_HABIT times), however close together:
    the user's yes is the gate; time apart is for what the memory settles by itself."""
    out = []
    moved = fit.standing(whole)
    for n in whole.notes(kinds=["preference"], confidence=["guess", "likely"]):
        d = n["data"] or {}
        if len(whole._cites_of(n["id"])) < MIN_HABIT + moved.get(fit.family("preference", None, d, False), 0):
            continue                                 # the bar went up since it was noted: not offered yet
        if (d.get("action") not in AUTO_ACTIONS or not d.get("sender") or not d.get("category") or n["sensitive"]
                or n["status"] == "observed"):            # luoke-mail runs only habits of one kind of mail
            continue
        name, act = d.get("name") or d["sender"], action_name(d["action"], d)
        cat = CATEGORY_NAMES.get(d.get("category") or "", d.get("category"))
        whose = f"「{name}」的「{cat}」邮件" if cat else f"「{name}」的邮件"
        out.append({"key": f"habit:{n['id']}", "rank": 20 + len(whole._cites_of(n["id"])), "sensitive": None,
                    "about_note": n["id"], "about_kind": "preference", "options": ["好", "不用", "别再提"],
                    "action": {"tool": "luoke-mail", "capability": "habit", "params": {"note_id": n["id"]}},
                    "text": f"{whose}自动{act}",
                    "why": f"{_formal_why(n['why']) or '多次这样处理'}。同意后邮件助手自动{act}并在「今天」中列出，可随时撤销",
                    "evidence": _formal_why(n["why"])})
    return out


# luoke-mail's triage codes, which mail-override carried before its 0.15.5: read as the memory's actions
MAIL_CODES = {"ignore": "trash", "reply": "keep", "schedule": "keep", "follow_up": "keep"}
KNOWN_MOST = 30                     # topics known or watched, listed in the prompt at most
GIVE_UP = 2                         # a batch the engine failed on this many times is passed over


def failed(whole: WholeMemory, line: str, key: str) -> int:
    """One more failure of the engine on this batch (named by its first record or source): how many so far. Only the
    latest batch is remembered: a different one starts the count again."""
    try:
        last = json.loads(_get(whole, f"{line}.failed", "{}"))
    except ValueError:
        last = {}
    n = (last.get("n", 0) if isinstance(last, dict) and last.get("key") == key else 0) + 1
    _put(whole, f"{line}.failed", json.dumps({"key": key, "n": n}, ensure_ascii=False))
    return n


def _ask(hub: Hub, messages: list, items: int, waited: list) -> str:
    while True:
        try:
            return hub.chat(TASK, messages, SCHEMA, items=items)
        except Stop as ex:
            wait = ex.retry_after or 10
            if ex.code != "busy" or ex.reason not in WAIT_FOR or waited[0] + wait > WAIT_LIMIT:
                raise
            time.sleep(wait)
            waited[0] += wait


def _learn(whole: WholeMemory, hub: Hub, *, force: bool, now: float) -> dict:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
    ok, waiting = due(whole, now)
    if not (ok or (force and waiting)):
        return {"ran": False, "waiting": waiting, "why": "not due"}
    try:
        task = hub.task(TASK)
    except Stop as ex:
        return {"ran": False, "waiting": waiting, "why": ex.code}
    if not task:                                             # not on this Mac's tier: nothing is asked of the hub
        return {"ran": False, "waiting": waiting, "why": "task unsupported"}
    if task.get("status") not in (None, "available"):       # downloading, paused...: not now, and say why
        return {"ran": False, "waiting": waiting, "why": f"task {task.get('status')}"}
    params = task.get("params") or {}
    segments = _typed(whole, _cursor(whole))
    rejected = [n["text"] for n in whole.notes(kinds=["term", "interest"], status=["rejected"])]
    known = [n["text"] for n in whole.notes(kinds=["interest"], status=["active", "proposed"])]
    dismissed = _dismissed(whole)
    moved = fit.standing(whole)                      # how far this user's answers moved the bars
    with whole._lock:
        watching = [r[0] for r in whole.db.execute("SELECT text FROM candidates WHERE kind='interest' ORDER BY last_seen DESC"
                                                    " LIMIT ?", (KNOWN_MOST,))]     # the newest: the prompt keeps its room
    known = known[:KNOWN_MOST]
    overhead = len(PROMPT) + sum(len(t) + 4 for t in known + watching + rejected + dismissed) + 200 + (EN_CHARS if ui_english() else 0)
    result: dict = {"ran": True, "segments": 0, "terms": [], "interests": [], "stopped": None}
    before = _ours(whole)
    held: dict = {}                                  # (kind, text) -> why it did not come in
    came: dict = {}                                  # (kind, text) -> its note

    def take(key: str, text: str, got) -> None:
        if isinstance(got, str):
            held.setdefault((key, text), got)
        else:
            came[(key, text)] = got

    waited = [0.0]
    per, chars = size(whole, "typing", int(params.get("batch") or BATCH), int(params.get("max_chars") or MAX_CHARS))
    for batch in batches(segments, chars, per, overhead):
        text = " ".join(s["text"] for s in batch)     # only what concerns this batch goes along
        try:
            content = _ask(hub, messages(batch, known, watching, [r for r in rejected if r in text] or rejected[:20],
                                         [d for d in dismissed if d in text]), len(batch), waited)
        except Stop as ex:
            result["stopped"] = ex.code + (f" {ex.reason}" if ex.reason else "") + \
                (f" (retry after {ex.retry_after:.0f} s)" if ex.retry_after else "")
            break                                    # what was done stays done; the rest comes next time
        except HubError as ex:                       # the engine failed on this batch: again next time, then past it
            if failed(whole, "typing", str(batch[0]["id"])) < GIVE_UP:
                result["stopped"] = ex.code
                break
            result["skipped"] = result.get("skipped", 0) + len(batch)
            _put(whole, "typing.last_id", batch[-1]["id"])
            _put(whole, "typing.last_at", batch[-1]["at"])
            continue
        if not answered(content, ("terms", "interests")):     # cut off: this batch is not read yet
            _put(whole, "typing.small", "1")                    # ask with less next time
            if failed(whole, "typing", str(batch[0]["id"])) < GIVE_UP:
                result["stopped"] = "cut off"
                break
            result["skipped"] = result.get("skipped", 0) + len(batch)
            _put(whole, "typing.last_id", batch[-1]["id"])
            _put(whole, "typing.last_at", batch[-1]["at"])
            continue
        out = parse(content, len(batch))
        for t in out["terms"]:
            take("terms", t["text"], _term(whole, t["text"], rejected + dismissed, stamp, moved.get("term", 0)))
        for i in out["interests"]:
            take("interests", i["text"], _interest(whole, i["text"], [batch[k - 1]["id"] for k in i["evidence"]], rejected, stamp, moved.get("interest:typing", 0)))
        _put(whole, "typing.last_id", batch[-1]["id"])
        _put(whole, "typing.last_at", batch[-1]["at"])
        result["segments"] += len(batch)
    for text in _waiting_terms(whole):               # what waits is counted again, named this time or not
        if ("terms", text) not in came:
            name = bool(PROPER.fullmatch(text))       # an English name _names saw: it stays one
            got = _term(whole, text, rejected + dismissed, stamp, moved.get("term", 0),
                        data={"sort": "name"} if name else None, most=NAME_CHARS if name else TERM_CHARS[1])
            if not isinstance(got, str):
                came[("terms", text)] = got
    if not result["stopped"]:
        _put(whole, "typing.last_run", now)
        _put(whole, "typing.small", "")
    after = _ours(whole)
    new = [(k, t, n) for (k, t), n in came.items() if after.get(n) and before.get(n) != after[n]]
    for key, text, nid in new:                       # new, or come into effect
        if text not in result[key]:
            result[key].append(text)
    result["asking"] = sum(1 for _, _, n in new if after[n] == "proposed")
    result["held"] = {why: sum(1 for (key, text), w in held.items() if w == why and (key, text) not in came)
                      for why in ("not yet", "blocked")}                # counts only: the line goes to the hub's log
    return result


def _ours(whole: WholeMemory) -> dict:
    """luoke-mem's terms and interests that wait or are in effect: note id -> status."""
    with whole._lock:
        return {r[0]: r[1] for r in whole.db.execute("SELECT id, status FROM notes WHERE tool='luoke-mem' AND kind IN"
                                                     " ('term', 'interest') AND status IN ('proposed', 'active')")}


def _waiting_terms(whole: WholeMemory) -> list[str]:
    """Terms seen but not in effect yet: the candidates, and the guesses still waiting for the user."""
    with whole._lock:
        return [r[0] for r in whole.db.execute("SELECT text FROM candidates WHERE kind='term' UNION SELECT text FROM notes"
                                               " WHERE tool='luoke-mem' AND kind='term' AND status='proposed'")]



_OLD_WHY = ((re.compile(r"^你 (\d+) 次自己把它的邮件(.+)$"), r"已手动\2 \1 次"),
            (re.compile(r"^邮件助手的建议你 (\d+) 次改成了(.+)$"), r"邮件助手的建议 \1 次被改为\2"))


def _formal_why(why):
    """The reason on a habit, in interface wording: notes written before 2026-11-16 keep the spoken form in the
    store (not rewritten there), so it is put right where it is shown"""
    why = why or ""
    for pat, to in _OLD_WHY:
        why = pat.sub(to, why)
    return why
