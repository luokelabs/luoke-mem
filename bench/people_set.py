"""The evaluation set of people (0.30-0.32): made-up mail and typing, never anyone's real data.

Each case is one made-up user: whom they write to (luoke-mail's mail-contact, one record per address and
month), what their own mail says about people (sent-mail facts), what they type (the input method's
ime-commit, English mode too), and the terms the typing model would have drawn. Every correspondent carries
what the memory should make of them (`expect`):

- "person": one person of their own;
- "not": not a person (a list, a shop's desk, someone written to once, someone only ever copied);
- "one:<key>": the same person as everyone else with this key (one person, two addresses);
- "two:<key>": a different person from everyone else with this key, though their names are the same;
- "lapsed": a person not written to for long (the profile says so);
- "past": a relation that should have gone past (同事 a year ago, no mail since).

Typed text plants English names that should become terms (`names`) among words that must not (`junk`), and the
user's own Chinese terms (`typed_terms`), to see what voice hotwords end up with (50 at most: luoke-ime). Built
from fixed pieces with a fixed seed, so the set stays the same."""
from __future__ import annotations

import random

NOW = "2026-11-09 22:00:00"
MONTHS = ["2025-11", "2025-12", "2026-01", "2026-02", "2026-03", "2026-04", "2026-05", "2026-06", "2026-07",
          "2026-08", "2026-09", "2026-10"]

SURNAMES = "王李张刘陈杨黄赵吴周徐孙马朱胡郭何高林罗郑梁谢宋唐许韩冯邓曹彭曾肖田董袁潘于蒋蔡余杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱江尹薛闫段雷侯龙史陶黎贺顾毛郝龚邵万钱严覃武戴莫孔向汤"
GIVEN = "伟芳娜敏静丽强磊军洋勇艳杰娟涛明超秀霞平刚桂英华玉萍红娥玲飞鹏晨晓宇欣然博文浩轩子涵梓萱思远雨桐"
LATIN = ["Alex Chen", "Mira Patel", "Jonas Berg", "Sofia Rossi", "Tom Becker", "Lena Fischer", "Omar Haddad",
         "Yuki Tanaka", "Nina Kowalski", "Diego Ramos", "Priya Shah", "Ethan Wu", "Clara Moreau", "Ivan Petrov"]
LISTS = [("all-staff@corp.example", "全体员工"), ("team@corp.example", "Product Team"), ("support@shop.example", "客服"),
         ("hr@corp.example", "HR"), ("design-group@corp.example", "设计小组"), ("news@media.example", "Newsletter")]
TOPICS = ["主控", "本地大模型", "评测", "排期", "周报", "论文", "预算", "发版", "招聘", "客户回访"]
NAMES = ["Claude Code", "GitHub", "Figma", "Notion", "MacBook Pro", "PyTorch", "TestFlight", "Xcode"]
JUNK = ["The", "This", "Thanks", "Sorry", "Okay", "Let", "Monday", "Friday", "Maybe", "Also", "Just", "Hi", "So", "And",
        "I'm", "OK"]
SENTENCES = ["{n} 又更新了", "用 {n} 跑一下", "{n} 上看到的", "明天把 {n} 那块弄完", "The {n} build passed",
             "Thanks, {n} works now", "Sorry, {n} crashed again", "Okay so {n} is fine", "Let me check {n} first",
             "Monday we ship the {n} part"]
CHATTER = ["The meeting moved to Friday", "Sorry I'm late", "Thanks a lot", "Okay sounds good", "Maybe later",
           "Also please check", "Just a sec", "Hi there", "So what now", "Monday works"]
TYPED_TERMS = ["行云", "星图看板", "前缀缓存", "热词表", "启明小学", "胶片模拟", "消融实验", "配速表", "接送表", "周会纪要",
               "B 端续费", "导师组会", "扫街", "上马", "奥数班", "小葵", "量化方案", "灰度发布", "埋点规范", "对账单模板",
               "冷启动", "长尾词", "数据看板", "需求池", "回归测试", "压测报告", "复盘会", "里程碑", "交付清单", "验收标准"]


def _name(rng: random.Random, used: set) -> str:
    while True:
        n = rng.choice(SURNAMES) + rng.choice(GIVEN) + (rng.choice(GIVEN) if rng.random() < 0.6 else "")
        if n not in used:
            used.add(n)
            return n


def case(cid: str, seed: int, *, people: int, lists: int, once: int, cc_only: int, same: int, homonyms: int,
         lapsed: int, past: int, typed_terms: int, names: int) -> dict:
    rng = random.Random(seed)
    used: set = set()
    contacts, facts, expect = [], [], {}

    def add(addr, name, months, *, to=True, subjects=True, key=None):
        for m in months:
            count = rng.randint(1, 6)
            contacts.append({"addr": addr, "name": name, "month": m, "count": count, "to": count if to else 0,
                             "cc": 0 if to else count, "day": f"{m}-{rng.randint(10, 28):02d} 18:00:00",
                             "subjects": [f"{rng.choice(TOPICS)}的事" if subjects else "你好" for _ in range(rng.randint(1, 3))]})
        expect[addr] = key

    for i in range(people):
        name = LATIN[i // 3] if i % 3 == 0 and i // 3 < len(LATIN) else _name(rng, used)   # some written in Latin
        addr = f"p{i}@corp.example"
        months = sorted(rng.sample(MONTHS[-8:], rng.randint(2, 6)))
        add(addr, name, months, key=f"person:p{i}")
        if i % 4 == 0:                           # what the user's own mail says about them, with the address
            rel = rng.choice(["同事", "客户", "合作方", "上级"])
            facts.append({"topic": f"{rel}:{name}", "text": f"{rel}：{name}（{addr}）", "days": (f"{months[0]}-12", f"{months[-1]}-20")})
    for i, (addr, name) in enumerate(LISTS[:lists]):
        add(addr, name, MONTHS[-6:], key="not")
    for i in range(once):
        add(f"once{i}@shop.example", _name(rng, used), [rng.choice(MONTHS[-6:])], key="not")
    for i in range(cc_only):
        add(f"cc{i}@corp.example", _name(rng, used), MONTHS[-4:], to=False, key="not")
    for i in range(same):                         # one person, two addresses, the same name
        name = _name(rng, used)
        add(f"s{i}@corp.example", name, MONTHS[-4:], key=f"one:s{i}")
        add(f"s{i}.home@mail.example", name, MONTHS[-3:], key=f"one:s{i}")
    for i in range(homonyms):                     # two people, the same name
        name = _name(rng, used)
        add(f"h{i}a@corp.example", name, MONTHS[-4:], key=f"two:h{i}")
        add(f"h{i}b@other.example", name, MONTHS[-3:], key=f"two:h{i}b")
    for i in range(lapsed):
        add(f"old{i}@corp.example", _name(rng, used), MONTHS[:3], key=f"lapsed:old{i}")
    for i in range(past):                         # 同事 a year and more ago, no mail since
        name = _name(rng, used)
        facts.append({"topic": f"同事:{name}", "text": f"同事：{name}（past{i}@corp.example）",
                      "days": ("2025-07-02", "2025-07-15"), "past": True})
        expect[f"past{i}@corp.example"] = f"past:past{i}"
    typed, planted = [], NAMES[:names]
    for day in range(1, 9):
        for n in planted:
            if rng.random() < 0.8:
                typed.append({"text": rng.choice(SENTENCES).format(n=n), "day": f"2026-11-{day:02d}"})
        for _ in range(4):
            typed.append({"text": rng.choice(CHATTER), "day": f"2026-11-{day:02d}"})
    return {"id": cid, "contacts": contacts, "facts": facts, "expect": expect, "typed": typed,
            "names": planted, "junk": JUNK, "typed_terms": TYPED_TERMS[:typed_terms]}


CASES = [
    case("light", 1, people=8, lists=2, once=4, cc_only=1, same=1, homonyms=1, lapsed=1, past=1, typed_terms=12, names=4),
    case("busy", 2, people=40, lists=6, once=15, cc_only=4, same=3, homonyms=2, lapsed=4, past=2, typed_terms=20, names=6),
    case("heavy", 3, people=90, lists=6, once=30, cc_only=8, same=4, homonyms=3, lapsed=6, past=3, typed_terms=30, names=8),
]
