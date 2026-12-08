"""螺壳 in English (LUOKE_LANG=en, read each time): what the models write for the user to read -- topics from mail,
interests from typing -- comes in English, with English lengths; terms stay in the user's own words; Latin letters
the model was asked for are not taken for a brand, while a source's or sender's name alone still is; English health
words wait for the user's word as the Chinese do. In Chinese (no LUOKE_LANG, zh, anything else) every request is
what it was, byte for byte."""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "bench"))
sys.path.insert(0, HERE)
import _isolate  # noqa: E402,F401  -- first: a temporary home; the real memory and hub are refused

from luoke_mem import Memory, WholeMemory, learn as L, topics as T  # noqa: E402
from luoke_mem.memory import ui_english, written_english  # noqa: E402
from luoke_mem.sensitive import sensitive_kinds  # noqa: E402
import observe  # noqa: E402
import test_prompts  # noqa: E402

NOW = time.mktime((2026, 10, 14, 22, 0, 0, 0, 0, -1))
STAMP = "2026-10-14 10:00:00"
EN = {"LUOKE_LANG": "en"}


def lang(value):
    """LUOKE_LANG set to `value` (None: not set) for the length of a with-block."""
    env = dict(os.environ)
    env.pop("LUOKE_LANG", None)
    if value is not None:
        env["LUOKE_LANG"] = value
    return mock.patch.dict(os.environ, env, clear=True)


class PromptTests(unittest.TestCase):
    def test_chinese_requests_are_byte_for_byte_as_they_were(self):
        with open(test_prompts.SNAPSHOT, encoding="utf-8") as f:
            want = json.load(f)
        for value in (None, "zh", "zh-Hans", "fr", ""):
            with lang(value):
                self.assertFalse(ui_english())
                self.assertEqual(test_prompts.snapshot(), want, f"LUOKE_LANG={value!r}")

    def test_english_ends_the_user_turn_with_a_note_in_english(self):
        src = [{"text": "某链周报（2 个月里来了 4 封、打开 3 封）；《以太坊》Layer2 的手续费这周又降了一半"}]
        seg = [{"text": "推理速度还是不够快"}, {"text": "试试 4-bit 量化"}]
        zh_t, zh_l = T.messages(src, ["美国房产：某个邮编的房价"], []), L.messages(seg, [], [], [], [])
        for value in ("en", "EN", " en "):
            with lang(value):
                self.assertTrue(ui_english())
                en_t, en_l = T.messages(src, ["美国房产：某个邮编的房价"], []), L.messages(seg, [], [], [], [])
            for zh, en in ((zh_t, en_t), (zh_l, en_l)):
                self.assertEqual(en[0], zh[0])                                   # the system prompt is the same
                self.assertTrue(en[1]["content"].startswith(zh[1]["content"] + "\n\nThe user's interface is in English."))
        self.assertIn("at most 80 characters", en_t[1]["content"])
        self.assertIn('"Field: specific object"', en_t[1]["content"])
        self.assertIn("written exactly as it is listed there, even in Chinese", en_t[1]["content"])
        self.assertIn("at most 50 characters", en_l[1]["content"])
        self.assertIn("never translated", en_l[1]["content"])                   # terms: the user's own words
        self.assertEqual(len(en_t[1]["content"]) - len(zh_t[1]["content"]), T.EN_CHARS)
        self.assertEqual(len(en_l[1]["content"]) - len(zh_l[1]["content"]), L.EN_CHARS)

    def test_the_language_is_read_each_time(self):
        with lang("en"):
            first = T.messages([{"text": "x"}], [], [])[1]["content"]
        with lang(None):
            second = T.messages([{"text": "x"}], [], [])[1]["content"]
        self.assertNotEqual(first, second)
        self.assertNotIn("English", second)


class LengthTests(unittest.TestCase):
    def test_english_topics_have_room_for_letters(self):
        mid, long = "Ethereum: Layer 2 fees, rollup volumes and the stablecoin transfers they carry", "x" * (T.INTEREST_CHARS_EN + 1)
        answer = json.dumps({"interests": [{"text": t, "evidence": [1]} for t in (mid, long)], "dislikes": []})
        with lang(None):
            self.assertEqual(T.interest_chars(), 60)
            self.assertEqual(T.parse(answer, 1)["interests"], [])               # 79 characters: too long in Chinese
        with lang("en"):
            self.assertEqual(T.interest_chars(), 160)
            self.assertEqual([i["text"] for i in T.parse(answer, 1)["interests"]], [mid])

    def test_english_interests_from_typing_have_room_for_letters(self):
        d = tempfile.mkdtemp(prefix="lm-lang-")
        path = os.path.join(d, "mem.db")
        ime = Memory(path, tool="luoke-ime")
        whole = WholeMemory(path)
        try:
            ids = [ime.record("user", "statement", t, topic="ime-commit", happened_at=f"2026-10-{day} 10:00:00")
                   for t, day in (("推理速度还是不够快", 12), ("试试 4-bit 量化", 13))]
            text = "Local LLM inference: quantisation"                       # 33 characters
            with lang(None):
                self.assertEqual(L._interest(whole, text, ids, [], STAMP), "blocked")
            with lang("en"):
                nid = L._interest(whole, text, ids, [], STAMP)
                self.assertIsInstance(nid, int)
                self.assertEqual(L._interest(whole, "x" * 61, ids, [], STAMP), "blocked")
            self.assertTrue(written_english(whole.note(nid)["data"]))
        finally:
            whole.close()
            ime.close()


class BrandTests(unittest.TestCase):
    """Latin letters among Chinese mail: a brand in Chinese, the user's topic in English -- both ways."""

    def setUp(self):
        d = tempfile.mkdtemp(prefix="lm-lang-")
        self.path = os.path.join(d, "mem.db")
        self.mail = Memory(self.path, tool="luoke-mail")
        self.whole = WholeMemory(self.path)
        for m in (8, 9):
            self.mail.record("user", "activity", "订阅「Chainweekly」：本月 4 封、打开 3 封", topic="mail-read",
                             ref=f"list:chain@2026-{m:02d}", happened_at=f"2026-{m:02d}-28",
                             data={"sender": "list:chain", "name": "Chainweekly", "count": 4, "opened": 3, "mails": [
                                 {"subject": "以太坊周报", "text": "以太坊 Layer2 的手续费这周又降了一半，Optimism 和 Arbitrum 的交易量对比"}]})

    def tearDown(self):
        self.whole.close()
        self.mail.close()

    def found(self, *texts):
        return {"interests": [{"text": t, "evidence": [1]} for t in texts], "dislikes": []}

    def taken(self, *texts):
        batch = T.sources(T._rows(self.whole, NOW))
        self.assertFalse(batch[0]["latin"])                                     # the mail is Chinese
        out = T.take(self.whole, self.found(*texts), batch, [], STAMP)
        return [self.whole.note(n)["text"] for n in out["tastes"]]

    def test_in_english_a_field_and_a_whole_phrase_ending_in_news_is_a_topic(self):
        text = "Japanese Language: JLPT N2 vocabulary and listening practice via NHK Easy News"
        with mock.patch.dict(os.environ, {"LUOKE_LANG": "en"}):
            self.assertFalse(T.brand(text, ["NHK Easy News"], True))
            self.assertTrue(T.brand("Crypto: Lumenfold news", [], True))
        with mock.patch.dict(os.environ, {"LUOKE_LANG": "zh"}):
            self.assertTrue(T.brand(text, ["NHK Easy News"], True))     # Chinese: as before

    def test_in_chinese_latin_words_alone_are_a_brand_as_before(self):
        with lang(None):
            self.assertEqual(self.taken("Ethereum Layer 2 fees", "以太坊：Layer2 的手续费"), ["以太坊：Layer2 的手续费"])

    def test_in_english_the_topic_asked_for_in_english_is_kept_and_names_alone_are_not(self):
        with lang("en"):
            kept = self.taken("Ethereum Layer 2 fees", "Crypto: Optimism and Arbitrum volumes", "Chainweekly",
                              "Chainweekly updates", "The Chainweekly weekly", "Ethereum news")
        self.assertEqual(kept, ["Ethereum Layer 2 fees", "Crypto: Optimism and Arbitrum volumes"])
        note = self.whole._same_note("taste", "Ethereum Layer 2 fees")
        self.assertTrue(written_english(note["data_json"]))

    def test_what_was_written_in_english_stays_when_螺壳_is_back_in_chinese(self):
        with lang("en"):
            self.taken("Ethereum Layer 2 fees")
        with lang(None):
            self.assertEqual(L._tidy(self.whole, "2026-10-15 10:00:00"), 0)
            self.assertEqual(self.whole.regrade(now="2026-10-15 10:00:00"), [])
            note = self.whole._same_note("taste", "Ethereum Layer 2 fees")
            self.assertEqual(note["status"], "active")
        # one written in Chinese days with nothing to say it is English is still set aside
        with lang(None):
            other = self.whole._note("taste", "Quillchain Talk", "inferred", "active",
                                     [r[0] for r in self.whole.db.execute("SELECT id FROM records")])
            L._tidy(self.whole, "2026-10-15 10:00:00")
            self.assertEqual(self.whole.note(other)["status"], "superseded")

    def test_new_data_replaces_the_old_in_english_as_in_chinese(self):
        """The English mark changes nothing else of what a note keeps: data given replaces the note's (no old field
        stays), none given keeps it -- as in Chinese -- with the mark beside it."""
        ids = [r[0] for r in self.whole.db.execute("SELECT id FROM records")]
        stored = lambda nid: json.loads(self.whole.db.execute("SELECT data_json FROM notes WHERE id=?",  # noqa: E731
                                                              (nid,)).fetchone()[0] or "null")
        for value, mark in ((None, {}), ("en", {"lang": "en"})):
            with lang(value):
                text = f"Ethereum rollups {value}"
                nid = self.mail.conclude("taste", text, ids, data={"old": 1, "kept": "a"})
                self.assertEqual(stored(nid), dict({"old": 1, "kept": "a"}, **mark))
                self.mail.conclude("taste", text, ids, data={"kept": "b"})              # replaced, "old" gone
                self.assertEqual(stored(nid), dict({"kept": "b"}, **mark))
                self.mail.conclude("taste", text, ids)                                  # none given: kept
                self.assertEqual(stored(nid), dict({"kept": "b"}, **mark))
                self.mail.propose("taste", text, ids, data={"other": 2})                # propose: the same
                self.assertEqual(stored(nid), dict({"other": 2}, **mark))

    def test_an_interest_about_the_user_in_english_is_likely_from_chinese_mail(self):
        read = lambda s, m: self.mail.record("user", "activity", f"订阅「{s}」：本月 4 封、打开 3 封", topic="mail-read",  # noqa: E731
                                             happened_at=f"2026-{m:02d}-28", data={"sender": s, "opened": 3, "mails": [
                                                 {"subject": "以太坊周报", "text": "以太坊 Layer2 的手续费这周又降了一半"}]})
        ids = [read("list:a", 6), read("list:b", 8), read("list:a", 9)]
        with lang(None):
            self.assertEqual(self.mail.note(self.mail.conclude("interest", "Ethereum Layer 2 fees", ids))["confidence"], "guess")
        with lang("en"):
            n = self.mail.note(self.mail.conclude("interest", "Ethereum rollup fees", ids))
            self.assertEqual(n["confidence"], "likely")
            self.assertEqual(self.mail.note(self.mail.conclude("interest", "Chainweekly updates", ids))["confidence"], "guess")
            # an English health topic waits for the user's word, as a Chinese one does
            self.assertEqual(self.mail.note(self.mail.conclude("interest", "Knee surgery recovery", ids))["status"], "proposed")
        with lang(None):                                                       # and stays so in Chinese
            self.assertEqual(self.mail.note(n["id"])["status"], "active")


class SensitiveTests(unittest.TestCase):
    def test_english_sensitive_words_count_in_english_only(self):
        with lang(None):
            self.assertEqual(sensitive_kinds("Knee surgery recovery"), [])          # Chinese: as before
            self.assertEqual(sensitive_kinds("复诊改到周三"), ["health"])
        with lang("en"):
            self.assertEqual(sensitive_kinds("Knee surgery recovery"), ["health"])
            self.assertEqual(sensitive_kinds("Mental health and therapy"), ["health"])
            self.assertEqual(sensitive_kinds("Divorce lawyers"), ["legal"])
            self.assertEqual(sensitive_kinds("US politics: the midterms"), ["belief"])
            self.assertEqual(sensitive_kinds("复诊改到周三"), ["health"])           # the Chinese words still count
            self.assertEqual(sensitive_kinds("Rust async runtimes"), [])
            self.assertEqual(sensitive_kinds("Healthy cooking: weeknight recipes"), [])


class ObserveTests(unittest.TestCase):
    def test_the_share_of_chinese_and_what_is_too_long(self):
        self.assertEqual(observe.han_ratio(["以太坊", "abc"]), 0.5)
        self.assertEqual(observe.han_ratio(["Rust: async"]), 0.0)
        self.assertIsNone(observe.han_ratio(["123", ""]))
        answer = 'ok {"interests": [{"text": " a  b ", "evidence": [1]}, {"text": "xxxx"}, "?"]}'
        self.assertEqual(observe.items(answer, "interests"), ["a b", "xxxx"])
        self.assertEqual(observe.too_long(observe.items(answer, "interests"), 3), 1)
        self.assertEqual(observe.items("no json", "interests"), [])


if __name__ == "__main__":
    unittest.main()
