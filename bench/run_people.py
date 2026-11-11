"""Run the people set (bench/people_set.py) through the memory, with no model: what rumination makes of whom
each made-up user writes to, what their mail says about people and what they type -- and what voice hotwords
end up with, picked the way the input method picks them (luoke-ime engines/personal: pick_hotwords, 50).

    python3 bench/run_people.py [--out DIR] [--label L]

Prints a table per case; with --out, writes <DIR>/people/<label>.json. Every memory is a temporary file."""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from luoke_mem import Memory, WholeMemory, learn  # noqa: E402
from people_set import CASES, NOW  # noqa: E402

LIMIT = 50                                         # what the voice engine asks for (luoke-ime engines/voice)
CONFIDENCE_ORDER = {"sure": 0, "likely": 1, "guess": 2}


def pick_hotwords(notes: list, limit: int) -> list:
    """luoke-ime's engines/personal/personal.py pick_hotwords, as it is: sure, likely, guess; the freshest first."""
    out, seen = [], set()
    ranked = sorted(notes, key=lambda n: n.get("fresh") or n.get("formed_at") or "", reverse=True)
    ranked.sort(key=lambda n: CONFIDENCE_ORDER.get(n.get("confidence"), 3))
    for n in ranked:
        t = (n.get("text") or "").strip()
        if n.get("sensitive") or not t or len(t) > 24 or "\n" in t or t in seen:
            continue
        seen.add(t)
        out.append(n)
        if len(out) >= limit:
            break
    return out


def build(case: dict, path: str) -> None:
    mail, ime = Memory(path, tool="luoke-mail"), Memory(path, tool="luoke-ime")
    for c in case["contacts"]:
        mail.record("user", "activity", f"写信给 {c['name']} <{c['addr']}>：{c['month']} 共 {c['count']} 封",
                    topic="mail-contact", ref=f"{c['addr']}@{c['month']}", happened_at=c["day"], now=c["day"],
                    data={"name": c["name"], "month": c["month"], "count": c["count"], "to": c["to"], "cc": c["cc"],
                          "account": "me@example.org", "sender": c["addr"], "by": "user", "subjects": c["subjects"]})
    for f in case["facts"]:
        cites = [mail.record("user", "statement", f["text"], topic="sent-mail", ref=f"m{i}#{f['topic']}",
                             happened_at=f"{d} 09:00:00", now=f"{d} 09:00:00",
                             data={"subject": f["topic"], "sender": "self", "by": "user"}) for i, d in enumerate(f["days"])]
        mail.conclude("fact", f["text"], cites, topic=f["topic"], now=f"{f['days'][-1]} 10:00:00")
    for t in case["typed"]:
        ime.record("user", "statement", t["text"], topic="ime-commit", data={"app": "com.apple.Notes"},
                   happened_at=f"{t['day']} 10:00:00", now=f"{t['day']} 10:00:00")
    rng = random.Random(case["id"])
    typed_cites = {}
    for term in case["typed_terms"]:              # what the typing model would have drawn: 3 days in the last 90
        days = sorted(rng.sample(range(5, 88), 3))
        typed_cites[term] = [ime.record("user", "statement", f"{term}这块再看看，{term}", topic="ime-commit",
                                        data={"app": "com.apple.Notes"},
                                        happened_at=time.strftime("%Y-%m-%d 10:00:00", time.localtime(
                                            time.mktime(time.strptime(NOW[:10], "%Y-%m-%d")) - d * 86400)))
                             for d in days for _ in range(2)]
    mail.close()
    ime.close()
    with WholeMemory(path, regrade=False) as w:
        for term, cites in typed_cites.items():
            w.conclude("term", term, cites, why="打字里常用", now="2026-11-09 03:00:00")


def score(case: dict, path: str) -> dict:
    now = time.mktime(time.strptime(NOW, "%Y-%m-%d %H:%M:%S"))
    with WholeMemory(path, regrade=False) as w:
        learn.ruminate(w, now)
        learn.ruminate(w, now)
        people = w.entities(kind="person")
        terms = w.notes(kinds=["term"], confidence=["sure", "likely", "guess"])
        shared = w.hotwords(LIMIT)
        facts = {n["topic"]: n for n in w.notes(kinds=["fact"], status=["active", "proposed", "observed", "past"])}
    owner = {}
    for e in people:
        for a in e["aliases"]:
            if a.get("address"):
                owner[a["address"]] = e
    expect = case["expect"]
    groups: dict = {}
    for addr, key in expect.items():
        groups.setdefault(key, []).append(addr)
    out = {"people": len(people), "expected": 0, "found": 0, "not_leaked": 0, "not_total": 0, "same_merged": 0,
           "same_total": 0, "homonyms_merged": 0, "homonyms_total": 0, "lapsed_ok": 0, "lapsed_total": 0,
           "past_ok": 0, "past_total": 0}
    for key, addrs in groups.items():
        kind = key.split(":")[0]
        if kind == "person":
            out["expected"] += 1
            out["found"] += all(a in owner for a in addrs)
        elif kind == "not":
            out["not_total"] += len(addrs)
            out["not_leaked"] += sum(1 for a in addrs if a in owner)
        elif kind == "one":
            out["same_total"] += 1
            out["same_merged"] += len({id(owner.get(a)) for a in addrs}) == 1 and all(a in owner for a in addrs)
        elif kind == "lapsed":
            out["lapsed_total"] += 1
            out["lapsed_ok"] += bool(addrs[0] in owner and (owner[addrs[0]].get("contact") or {}).get("lapsed"))
        elif kind == "past":
            out["past_total"] += 1
            topic = next((t for t, n in facts.items() if addrs[0] in n["text"]), None)
            out["past_ok"] += bool(topic and facts[topic]["status"] == "past")
    for key in [k for k in groups if k.startswith("two:") and not k.endswith("b")]:
        a, b = groups[key][0], groups.get(key + "b", [None])[0]
        out["homonyms_total"] += 1
        out["homonyms_merged"] += bool(a in owner and b in owner and owner[a]["id"] == owner[b]["id"])
    sorts = {}
    for n in terms:
        sort = (n.get("data") or {}).get("sort") or "typed"
        sorts.setdefault(sort, []).append(n)
    names = {n["text"] for n in sorts.get("name", [])}
    out["names_planted"] = len(case["names"])
    out["names_found"] = len(names & set(case["names"]))
    out["names_junk"] = sorted(names - set(case["names"]))
    out["terms"] = {k: len(v) for k, v in sorted(sorts.items())}
    picked = pick_hotwords(terms, LIMIT)
    out["hotwords"] = {}
    for n in picked:
        sort = (n.get("data") or {}).get("sort") or "typed"
        out["hotwords"][sort] = out["hotwords"].get(sort, 0) + 1
    chosen = {n["text"] for n in picked}
    out["typed_terms_kept"] = sum(1 for t in case["typed_terms"] if t in chosen)
    out["typed_terms_total"] = len(case["typed_terms"])
    out["names_kept"] = len(set(case["names"]) & chosen)
    by_text = {n["text"]: (n.get("data") or {}).get("sort") or "typed" for n in terms}
    out["shared"] = {}
    for t in shared:
        out["shared"][by_text.get(t, "typed")] = out["shared"].get(by_text.get(t, "typed"), 0) + 1
    out["shared_typed_kept"] = sum(1 for t in case["typed_terms"] if t in shared)
    out["shared_names_kept"] = len(set(case["names"]) & set(shared))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", help="写到 <DIR>/people/<label>.json")
    ap.add_argument("--label", default="local")
    args = ap.parse_args()
    results = {}
    for case in CASES:
        with tempfile.TemporaryDirectory(prefix="luoke-mem-people-bench-") as d:
            path = os.path.join(d, "mem.db")
            build(case, path)
            results[case["id"]] = score(case, path)
    for cid, r in results.items():
        print(f"== {cid}: {r['people']} 个人")
        print(f"   该认出的人 {r['found']}/{r['expected']}；不该算的漏进来 {r['not_leaked']}/{r['not_total']}；"
              f"同一人两个地址并上 {r['same_merged']}/{r['same_total']}；同名两人被并错 {r['homonyms_merged']}/{r['homonyms_total']}")
        print(f"   很久没联系标对 {r['lapsed_ok']}/{r['lapsed_total']}；关系退成以前 {r['past_ok']}/{r['past_total']}")
        print(f"   英文专名 {r['names_found']}/{r['names_planted']}，混进来的 {r['names_junk']}")
        print(f"   常用说法 {r['terms']}；热词 {LIMIT} 个里 {r['hotwords']}；打字的说法留下 {r['typed_terms_kept']}/{r['typed_terms_total']}，"
              f"英文专名留下 {r['names_kept']}/{r['names_planted']}")
        print(f"   按类分名额（hotwords()）：{r['shared']}；打字的说法留下 {r['shared_typed_kept']}/{r['typed_terms_total']}，"
              f"英文专名留下 {r['shared_names_kept']}/{r['names_planted']}")
    if args.out:
        os.makedirs(os.path.join(args.out, "people"), exist_ok=True)
        with open(os.path.join(args.out, "people", f"{args.label}.json"), "w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2, sort_keys=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
