# SPDX-License-Identifier: Apache-2.0 OR MIT
# Copyright 2026 螺壳实验室 Luoke Labs
"""工具协议（luoke-agent `docs/工具协议.md`）的服务端，拷自 luoke-agent `luoke_agent/mcp.py`（961070f），只留分派：
记忆由螺壳本体当子进程起（§2a，`transport: "stdio"`），一个请求一个进程，从标准输入读一行 JSON-RPC，往标准输出写一行
答复（`serve_stdio`），不开 socket。只用标准库，Python 3.9 起。
"""
from __future__ import annotations

import json
import os
import re
import sys
import traceback
import urllib.parse
from typing import Any, Callable, Dict, Optional

PROTOCOL_VERSION = "2026-07-28"
AGENT_PROTOCOL = 1  # 本协议的版本，清单 capabilities.protocol

META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT = "io.modelcontextprotocol/clientInfo"
META_CAPABILITIES = "io.modelcontextprotocol/clientCapabilities"
META_SERVER = "io.modelcontextprotocol/serverInfo"
USER_ACTION = "ai.luoke/user-action"  # 会改动东西的调用必带：用户在哪张卡片上点的（§5）

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
RESOURCE_NOT_FOUND = -32002

MAX_BODY = 1 << 20  # 一条消息最多 1 MB
# 页带的参数（§1a `page/<id>?<键>=<值>`，2026-11-10 加，§4 `pageArgs`）：最多 4 个，键是小写字母开头，值最多 200 字。
# 不合规矩的参数不认，照没带画（本仓库加的）
ARG_KEY = re.compile(r"^[a-z][a-z0-9_]{0,15}$")
MAX_ARGS, MAX_ARG = 4, 200


def outbox_uri(accessory: str) -> str:
    return f"luoke://{accessory}/outbox"



class ToolError(Exception):
    """工具执行不了：给用户看的一句话 + 原因码（not_ready、needs_setup、stale、failed……），可以带一张替换的卡片。"""

    def __init__(self, code: str, message: str, card: Optional[list] = None, reason: Optional[str] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.card = card
        self.reason = reason       # finer than code, for a window that writes its own words (luoke-mem 0.44)


ToolFn = Callable[[Dict[str, Any], Dict[str, Any]], Dict[str, Any]]


class ToolServer:
    """几个资源和工具，一条 JSON-RPC 消息进、一条答复出（handle）。

    工具函数 `fn(arguments, meta) -> dict`：返回的 dict 必须有 `text`（给用户看的一句话），
    其余键（`card`、`done`……）原样放进 `structuredContent`。执行不了就抛 `ToolError`。
    资源函数 `fn() -> 可以 JSON 序列化的值`。
    """

    def __init__(self, name: str, version: str):
        self.name = name
        self.version = version
        self._tools: Dict[str, dict] = {}
        self._resources: Dict[str, dict] = {}

    # 注册

    def tool(self, name: str, fn: ToolFn, *, title: str, description: str = "",
             input_schema: Optional[dict] = None, read_only: bool = True, destructive: bool = False,
             meta: Optional[dict] = None) -> None:
        """`meta`（本仓库加的）：放进 tools/list 里这个工具的 `_meta`，例如 {"ai.luoke/where": "mac"}（§5）。"""
        if name.startswith("agent."):
            raise ValueError("agent. 开头的动作名留给 agent 自己")
        schema = input_schema or {"type": "object", "properties": {}}
        self._tools[name] = {
            "fn": fn,
            "read_only": read_only,
            "spec": {
                "name": name,
                "title": title,
                "description": description,
                "inputSchema": schema,
                "annotations": {"readOnlyHint": read_only, "destructiveHint": destructive},
            },
        }
        if meta:
            self._tools[name]["spec"]["_meta"] = dict(meta)

    def resource(self, uri: str, fn: Callable[..., Any], *, name: str, mime_type: str = "application/json",
                 request: bool = False) -> None:
        """`request`（本仓库加的）：`fn(args, meta)`，`args` 是地址 `?` 后面的参数（只有这样登记的资源认参数），
        `meta` 是请求的 `_meta`（看 agent 认哪些写法，§4「后加的写法」）。不然 `fn()`。"""
        self._resources[uri] = {"fn": fn, "request": request, "spec": {"uri": uri, "name": name, "mimeType": mime_type}}

    # 处理一条 JSON-RPC 消息

    def handle(self, message: Any) -> Optional[dict]:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            return _error(message.get("id") if isinstance(message, dict) else None, INVALID_REQUEST, "不是 JSON-RPC 2.0 请求")
        rid = message.get("id")
        if "id" not in message:
            return None  # 通知：这个子集里没有要处理的
        params = message.get("params") or {}
        if not isinstance(params, dict):
            return _error(rid, INVALID_PARAMS, "params 要是对象")
        meta = params.get("_meta") or {}
        if not isinstance(meta, dict):
            return _error(rid, INVALID_PARAMS, "_meta 要是对象")
        version = meta.get(META_VERSION)
        if version is not None and version != PROTOCOL_VERSION:
            return _error(rid, INVALID_PARAMS, "不支持这个协议版本", {"supportedVersions": [PROTOCOL_VERSION]})
        method = message["method"]
        try:
            if method == "server/discover":
                return _result(rid, self._discover())
            if method == "resources/list":
                return _result(rid, {"resources": [r["spec"] for r in self._resources.values()]})
            if method == "resources/read":
                return self._read(rid, params, meta)
            if method == "tools/list":
                return _result(rid, {"tools": [t["spec"] for t in self._tools.values()]})
            if method == "tools/call":
                return self._call(rid, params, meta)
        except Exception as e:  # 工具自己的毛病：细节不交给 agent，记进工具自己的 stderr（它的日志），不然就悄悄没了
            print(f"{self.name}: {self._which(method, params)} 出错 {type(e).__name__}（{_where(e)}）", file=sys.stderr)
            return _error(rid, INTERNAL_ERROR, "工具内部出错")
        return _error(rid, METHOD_NOT_FOUND, f"没有这个方法：{method}")

    def _which(self, method: str, params: dict) -> str:
        """出错的是哪个：方法，加上工具名或资源。只写这里登记过的名字，不写 agent 送来的任意字符串"""
        key = params.get("name") if method == "tools/call" else params.get("uri") if method == "resources/read" else None
        if method == "resources/read" and isinstance(key, str):
            key = key.split("?", 1)[0]
        known = self._tools if method == "tools/call" else self._resources
        return f"{method} {key}" if isinstance(key, str) and key in known else method

    def _discover(self) -> dict:
        caps: Dict[str, Any] = {}
        if self._tools:
            caps["tools"] = {}
        if self._resources:
            caps["resources"] = {}
        return {
            "supportedVersions": [PROTOCOL_VERSION],
            "capabilities": caps,
            "_meta": {META_SERVER: {"name": self.name, "version": self.version}},
        }

    def _read(self, rid: Any, params: dict, meta: dict) -> dict:
        uri = params.get("uri")
        base, _, query = uri.partition("?") if isinstance(uri, str) else ("", "", "")
        res = self._resources.get(base)
        if res is None or (query and not res["request"]):
            return _error(rid, RESOURCE_NOT_FOUND, "没有这个资源", {"uri": uri})
        value = res["fn"](page_args(query), meta) if res["request"] else res["fn"]()
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        return _result(rid, {"contents": [{"uri": uri, "mimeType": res["spec"]["mimeType"], "text": text}]})

    def _call(self, rid: Any, params: dict, meta: dict) -> dict:
        name = params.get("name")
        tool = self._tools.get(name) if isinstance(name, str) else None
        if tool is None:
            return _error(rid, INVALID_PARAMS, f"没有这个工具：{name}")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return _error(rid, INVALID_PARAMS, "arguments 要是对象")
        if not tool["read_only"] and not _valid_user_action(meta.get(USER_ACTION)):
            return _result(rid, _tool_error("needs_user_action", "这个操作要你在卡片上点过才能执行。"))
        missing = [k for k in tool["spec"]["inputSchema"].get("required", []) if k not in args]
        if missing:
            return _result(rid, _tool_error("invalid", "缺少参数：" + "、".join(missing)))
        try:
            out = tool["fn"](args, meta)
        except ToolError as e:
            return _result(rid, _tool_error(e.code, e.message, e.card, e.reason))
        if not isinstance(out, dict) or not isinstance(out.get("text"), str) or not out["text"]:
            raise TypeError("工具函数要返回带 text 的 dict")
        structured = {k: v for k, v in out.items() if k != "text"}
        result = {"content": [{"type": "text", "text": out["text"]}], "isError": False}
        if structured:
            result["structuredContent"] = structured
        return _result(rid, result)



class PageArgs(dict):
    """页的参数。`too_long`：键合规矩、值超过 MAX_ARG 字被丢掉的那几个键（照没带画，页上可以说一句为什么没按它搜）。
    它不是参数，不占 MAX_ARGS 个的名额，也不会被页画进按钮。"""
    too_long: frozenset = frozenset()


def page_args(query: str) -> PageArgs:
    """`page/<id>?<键>=<值>&…` 的参数（RFC 3986 的百分号编码）：合规矩的键值，最多 MAX_ARGS 个；同一个键写了几次的取第一个。
    值太长的照旧不认，只把它的键记进 `too_long`。"""
    out = PageArgs()
    long: set = set()
    for part in query.split("&") if query else ():
        k, _, v = part.partition("=")
        k, v = urllib.parse.unquote(k, errors="replace"), urllib.parse.unquote(v, errors="replace")   # "+" stays "+"
        if not ARG_KEY.match(k) or k in out or k in long:
            continue
        if len(v) > MAX_ARG:
            long.add(k)
        elif len(out) < MAX_ARGS:
            out[k] = v
    out.too_long = frozenset(long)
    return out


def _valid_user_action(v: Any) -> bool:
    return isinstance(v, dict) and all(isinstance(v.get(k), str) and v[k] for k in ("surfaceId", "componentId", "at"))


def _tool_error(code: str, message: str, card: Optional[list] = None, reason: Optional[str] = None) -> dict:
    structured: Dict[str, Any] = {"code": code}
    if reason:
        structured["reason"] = reason
    if card is not None:
        structured["card"] = card
    return {"content": [{"type": "text", "text": message}], "structuredContent": structured, "isError": True}


def _result(rid: Any, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "result": {"resultType": "complete", **result}}


def _error(rid: Any, code: int, message: str, data: Any = None) -> dict:
    err: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": rid, "error": err}




def _where(e: BaseException, frames: int = 3) -> str:
    """出错的地方，最里面的在前：文件名:行 函数。和 handle_error 一样只记位置和类型，不记错误信息：信息里可能带着邮件、文件的内容"""
    tb = traceback.extract_tb(e.__traceback__)[-frames:]
    return " ← ".join(f"{os.path.basename(f.filename)}:{f.lineno} {f.name}" for f in reversed(tb)) or "位置不明"


def serve_stdio(server: ToolServer, stdin=None, stdout=None) -> int:
    """一个请求（§2a）：读到结尾，答第一条请求，写一行答复。读不懂的照 JSON-RPC 答 parse error。"""
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    raw = stdin.read(MAX_BODY + 1)
    if len(raw) > MAX_BODY:
        reply: Optional[dict] = _error(None, INVALID_REQUEST, "消息太长")
    else:
        line = next((x for x in raw.splitlines() if x.strip()), b"")
        try:
            message = json.loads(line)
        except ValueError:
            reply = _error(None, PARSE_ERROR, "读不懂这条消息")
        else:
            reply = server.handle(message)
    if reply is not None:
        stdout.write(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
        stdout.flush()
    return 0
