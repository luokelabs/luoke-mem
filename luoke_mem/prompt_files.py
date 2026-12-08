"""The prompts of luoke-mem's tasks, as files in luoke_mem/prompts/ (top-level ADR 0019): <task>.system.txt (what
stays the same), <task>.user.txt (the wording and order of each input), <task>.schema.json (the answer's form), and
<task>.retry.txt and _shared.txt should a task come to have them. The code only fills them in.

In a file, {{name}} is filled in, and {{#name}}...{{/name}} is a section kept only when `name` is not empty. A
placeholder the code does not fill, or a value for one the file does not have, is an error when the task's files
are loaded, never a prompt with a hole in it. The newline a file ends with is not part of the prompt.
`sha256` fingerprints all of a task's files (an evaluation's prompt_sha256). Stdlib only."""
from __future__ import annotations

import hashlib
import json
import os
import re

DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prompts")
KINDS = (".system.txt", ".user.txt", ".retry.txt", ".schema.json")
PLACEHOLDER = re.compile(r"\{\{([a-z_]+)\}\}")
SECTION = re.compile(r"\{\{#([a-z_]+)\}\}(.*?)\{\{/\1\}\}", re.S)


class PromptError(ValueError):
    pass


def read(name: str) -> str:
    with open(os.path.join(DIR, name), encoding="utf-8") as f:
        text = f.read()
    return text[:-1] if text.endswith("\n") else text


def names(template: str, where: str) -> set:
    """The placeholders and sections of a template; anything else in {{ }} is an error."""
    found = {m.group(1) for m in SECTION.finditer(template)} | set(PLACEHOLDER.findall(template))
    if "{{" in PLACEHOLDER.sub("", SECTION.sub(lambda m: m.group(2), template)):
        raise PromptError(f"{where}：有认不出的占位符（只能是 {{{{小写字母和下划线}}}}，段落 {{{{#名字}}}}…{{{{/名字}}}}）")
    return found


def fill(template: str, values: dict, where: str) -> str:
    """The template with its sections kept or dropped and each {{name}} filled; every placeholder filled and every
    value used, or PromptError. What is filled in is never read for placeholders again."""
    wanted = names(template, where)
    if wanted != set(values):
        missing, extra = sorted(wanted - set(values)), sorted(set(values) - wanted)
        raise PromptError(f"{where}：" + "；".join(([f"没填 {missing}"] if missing else []) + ([f"文件里没有 {extra}"] if extra else [])))
    kept = SECTION.sub(lambda m: m.group(2) if values[m.group(1)] else "", template)
    return PLACEHOLDER.sub(lambda m: str(values[m.group(1)]), kept)


def section(template: str, name: str) -> str:
    """What the section {{#name}}...{{/name}} holds ("" without one): what keeping it adds to a request."""
    m = next((m for m in SECTION.finditer(template) if m.group(1) == name), None)
    return m.group(2) if m else ""


def files(task: str) -> list:
    """The task's files, sorted: what its fingerprint covers (exactly these names: an editor's backup is not one)."""
    return sorted(f for f in os.listdir(DIR) if f in {task + k for k in KINDS} or f == "_shared.txt")


def load(task: str, user: tuple) -> dict:
    """What a request for the task needs: {"system", "user" (the template), "schema", "retry" (or None), "sha256",
    "files"}. `user` names the placeholders the code fills in user.txt: the file must have exactly those."""
    system = read(f"{task}.system.txt")
    if names(system, f"{task}.system.txt"):
        raise PromptError(f"{task}.system.txt：没有要填的，不能有占位符")
    template = read(f"{task}.user.txt")
    have = names(template, f"{task}.user.txt")
    if have != set(user):
        raise PromptError(f"{task}.user.txt：占位符是 {sorted(have)}，代码填的是 {sorted(user)}")
    h = hashlib.sha256()
    for f in files(task):
        with open(os.path.join(DIR, f), "rb") as fh:
            h.update(f.encode() + b"\0" + fh.read() + b"\0")
    retry = os.path.join(DIR, f"{task}.retry.txt")
    return {"system": system, "user": template, "schema": json.loads(read(f"{task}.schema.json")),
            "retry": read(f"{task}.retry.txt") if os.path.exists(retry) else None, "sha256": h.hexdigest(), "files": files(task)}
