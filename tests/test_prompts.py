"""The prompts of luoke-mem.typing and luoke-mem.topics (top-level ADR 0019): every request the evaluation sets build
is the same, byte for byte, as when the prompts were moved into luoke_mem/prompts/ (tests/prompts_snapshot.json).
A change to a prompt changes the snapshot on purpose: write it again (`python3 tests/test_prompts.py --update`) in
the same commit, and the three tiers are evaluated again."""
import hashlib
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "bench"))

sys.path.insert(0, HERE)
import _isolate  # noqa: E402,F401  -- first: a temporary home; the real memory and hub are refused

from luoke_mem import learn, prompt_files as F, topics  # noqa: E402
from luoke_mem.memory import LABELS  # noqa: E402
import run_topics  # noqa: E402
import run_typing  # noqa: E402

SNAPSHOT = os.path.join(HERE, "prompts_snapshot.json")
# the evaluation's batching as the hub's task gives it (none: the defaults), and a tighter one that splits more
PARAMS = ({}, {"max_chars": 1500, "batch": 8})


class Recorder:
    """A hub that writes down what it is asked and answers nothing found."""

    def __init__(self, answer: str):
        self.answer, self.asked = answer, []

    def chat(self, task, messages, schema, items=None):
        self.asked.append(json.dumps([task, messages, schema, items], ensure_ascii=False))
        return self.answer


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def snapshot() -> dict:
    """Each request as a fingerprint, in order: the evaluation sets through the bench's own run_case, then the
    sections an evaluation leaves empty (known, watching, rejected), filled; and the snippet headings."""
    typing, mail = Recorder('{"terms": [], "interests": []}'), Recorder('{"interests": [], "dislikes": []}')
    for params in PARAMS:
        for case in run_typing.S.CASES:
            run_typing.run_case(typing, case, params, [0.0])
        for case in run_topics.S.CASES:
            run_topics.run_case(mail, case, params, [0.0])
    seg = [{"text": "行云的灰度  明天\n开"}, {"text": ""}]
    for lists in ([["行云"], ["本地推理"], ["某券商"], ["基线"]], [[], ["本地推理"], [], ["基线", "论文"]], [[""], [], [], []]):
        typing.chat(learn.TASK, learn.messages(seg, *lists), learn.SCHEMA)
    src = [{"text": "Homefinch（2 个月里来了 4 封、打开 3 封）"}, {"text": "你发出的邮件；排期"}]
    for lists in ([["美国房产：某个邮编的房价"], ["加密货币"]], [[], ["加密货币", "健康"]], [["x"], []]):
        mail.chat(topics.TASK, topics.messages(src, *lists), topics.SCHEMA)
    return {"typing": [_sha(a) for a in typing.asked], "topics": [_sha(a) for a in mail.asked],
            "labels": _sha(json.dumps(LABELS, ensure_ascii=False))}


class SnapshotTests(unittest.TestCase):
    def test_every_request_is_as_it_was(self):
        with open(SNAPSHOT, encoding="utf-8") as f:
            want = json.load(f)
        have = snapshot()
        for task in ("typing", "topics"):
            self.assertEqual(len(have[task]), len(want[task]), f"{task}：请求的条数变了")
            wrong = [i for i, (a, b) in enumerate(zip(have[task], want[task])) if a != b]
            self.assertEqual(wrong, [], f"{task}：第 {wrong[:5]} 条请求和快照不一样")
        self.assertEqual(have["labels"], want["labels"], "记忆片段的标题变了")

    def test_the_headings_a_tool_without_the_file_uses_are_the_files(self):
        """A tool carrying the three modules alone reads memory._LABELS: the same headings, in the same order."""
        from luoke_mem import memory
        with open(os.path.join(F.DIR, "labels.json"), encoding="utf-8") as f:
            self.assertEqual(list(memory._LABELS.items()), list(json.load(f).items()), "labels.json 改了，memory._LABELS 跟着改")


class LoadingTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="luoke-mem-prompts-")
        patcher = mock.patch.object(F, "DIR", self.dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.write("t.system.txt", "说明\n")
        self.write("t.user.txt", "{{#known}}记下的：\n{{known}}\n\n{{/known}}来源：\n{{items}}\n")
        self.write("t.schema.json", '{"type": "object"}\n')

    def write(self, name, text):
        with open(os.path.join(self.dir, name), "w", encoding="utf-8") as f:
            f.write(text)

    def test_a_section_is_kept_only_when_it_has_something(self):
        p = F.load("t", user=("known", "items"))
        self.assertEqual((p["system"], p["schema"], p["retry"]), ("说明", {"type": "object"}, None))
        self.assertEqual(F.fill(p["user"], {"known": "", "items": "1. a"}, "t"), "来源：\n1. a")
        # what is filled in is never read again: the user's own text may say {{known}}
        self.assertEqual(F.fill(p["user"], {"known": "- {{items}}", "items": "1. {{#known}}"}, "t"),
                         "记下的：\n- {{items}}\n\n来源：\n1. {{#known}}")

    def test_a_placeholder_not_filled_or_not_there_is_refused(self):
        p = F.load("t", user=("known", "items"))
        for values in ({"items": "x"}, {"known": "", "items": "x", "more": "y"}):
            with self.assertRaises(F.PromptError):
                F.fill(p["user"], values, "t")
        with self.assertRaises(F.PromptError):                   # the code fills what the file does not have
            F.load("t", user=("known", "items", "watching"))
        self.write("t.user.txt", "{{items}} {{Known}}")           # nothing it can read
        with self.assertRaises(F.PromptError):
            F.load("t", user=("items",))
        self.write("t.user.txt", "{{items}}")
        self.write("t.system.txt", "说明 {{items}}")             # the system prompt has nothing to fill
        with self.assertRaises(F.PromptError):
            F.load("t", user=("items",))

    def test_the_fingerprint_covers_every_file_of_the_task_and_only_those(self):
        first = F.load("t", user=("known", "items"))
        self.write("t.user.txt~", "an editor's backup")
        self.write("u.system.txt", "another task")
        self.assertEqual(F.load("t", user=("known", "items"))["sha256"], first["sha256"])
        for name, text in (("t.retry.txt", "再说一遍"), ("_shared.txt", "共用"), ("t.schema.json", '{"type": "array"}')):
            before = F.load("t", user=("known", "items"))["sha256"]
            self.write(name, text)
            self.assertNotEqual(F.load("t", user=("known", "items"))["sha256"], before, name)
        self.assertEqual(F.load("t", user=("known", "items"))["files"],
                         ["_shared.txt", "t.retry.txt", "t.schema.json", "t.system.txt", "t.user.txt"])

    def test_the_tasks_say_their_fingerprint(self):
        self.assertEqual(learn.P["files"], ["typing.schema.json", "typing.system.txt", "typing.user.txt"])
        self.assertEqual(topics.P["files"], ["topics.schema.json", "topics.system.txt", "topics.user.txt"])
        self.assertEqual((learn.PROMPT_SHA256, topics.PROMPT_SHA256), (learn.P["sha256"], topics.P["sha256"]))


if __name__ == "__main__":
    if sys.argv[1:] == ["--update"]:
        with open(SNAPSHOT, "w", encoding="utf-8") as f:
            json.dump(snapshot(), f, indent=1)
            f.write("\n")
        print(SNAPSHOT)
    else:
        unittest.main()
