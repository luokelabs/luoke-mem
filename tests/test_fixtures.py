"""The scenario fixtures for luoke-agent (fixtures/agent/, the tool protocol §11) are what the code answers now:
recorded again into a temporary folder and compared. A change the agent sees means recording them again
(`python3 scripts/record_agent_fixtures.py`), committing them, and saying in the PR what the agent should do."""
import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import _isolate  # noqa: E402,F401  -- first: a temporary home; the real memory and hub are refused

import a2ui  # noqa: E402


class FixtureTests(unittest.TestCase):
    def test_the_fixtures_are_what_the_code_answers(self):
        done = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "scripts", "record_agent_fixtures.py"), "--check"],
                              capture_output=True, text=True, timeout=300, cwd=ROOT)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_every_card_and_page_in_them_is_one_the_agent_draws(self):
        base = os.path.join(ROOT, "fixtures", "agent")
        seen = 0
        for scenario in sorted(os.listdir(base)):
            folder = os.path.join(base, scenario)
            if not os.path.isdir(folder):
                continue
            for name in sorted(os.listdir(folder)):
                if not name.startswith("read-") or name.startswith("read-data-"):   # data/*: JSON, no cards
                    continue
                with open(os.path.join(folder, name), encoding="utf-8") as f:
                    value = json.load(f)["reply"]["result"]["contents"][0]["text"]
                surfaces = [value] if name.startswith("read-page-") else [i["card"] for i in value.get("items", [])]
                for messages in surfaces:
                    self.assertEqual(a2ui.validate(messages), [], f"{scenario}/{name}")
                    seen += 1
        self.assertGreater(seen, 20)


if __name__ == "__main__":
    unittest.main()
