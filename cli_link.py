# -*- coding: utf-8 -*-
r"""动作 CLI → GUI 控制通道客户端（**只用标准库**）。

为什么是 stdlib socket 而不是 QLocalServer
-----------------------------------------
Windows 上 QLocalServer 底层是 Named Pipe，Python 标准库 ``socket`` 连不上；
用回路 TCP（127.0.0.1 + 高熵 token）两端都简单可靠，不引入 pywin32 / 不增体积。
服务端在 GUI 进程里的 ``cli_control.py``（另一名工程师负责），本文件只做客户端。

协议（与 `_check/ACTIONS_DESIGN.md` §3.4 逐字一致）
---------------------------------------------------
请求 / 响应都是单行 JSON + ``\n``，UTF-8，``ensure_ascii=False``，
``allow_nan=False``，单行 ≤ 1 MiB。

⛔ 本模块**不猜端口**（从 token 文件读，不做端口扫描）、**不写 token 文件**、
**不 import 任何 Qt / 产品模块**；token 缺失即 CONTROL_DISABLED，连接被拒即
NO_GUI，连接上但无回包即 TIMEOUT（→ CLI 退出码 6）。
"""
from __future__ import annotations

import json
import os
import re
import socket
import time
import uuid

MAX_LINE = 1024 * 1024
CONNECT_TIMEOUT = 0.8
DEFAULT_TIMEOUT = 3.0
ACTION_TIMEOUTS = {"port.open": 20.0, "export.csv": 10.0}

_TOKEN_RE = re.compile(r"^[0-9a-f]{48}$")
_HOST = "127.0.0.1"


class LinkError(RuntimeError):
    """控制通道错误；``reason`` 是机器可判的稳定码。"""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.message = message


class LinkTimeout(LinkError):
    """连接建立后超时无回包 → CLI 退出码 6。"""

    def __init__(self, message: str = "等待 GUI 控制通道响应超时") -> None:
        super().__init__("TIMEOUT", message)


def token_path() -> str:
    """token 文件绝对路径：``%LOCALAPPDATA%\\MimoWorks\\SerialAssistant\\ctl.json``。"""
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        base = os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(base, "MimoWorks", "SerialAssistant", "ctl.json")


def read_token(path: str | None = None) -> dict | None:
    """读并校验 token 文件；缺失 / 坏 JSON / 字段不合法一律返回 None。"""
    target = path or token_path()
    try:
        with open(target, encoding="utf-8") as handle:
            data = json.loads(handle.read())
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get("v") != 1:
        return None
    port = data.get("port")
    token = data.get("token")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        return None
    if not isinstance(token, str) or not _TOKEN_RE.fullmatch(token):
        return None
    if not isinstance(data.get("name"), str) or not data["name"]:
        return None
    return data


def timeout_for(action: str, override: float | None = None) -> float:
    """动作专属超时；``port.open`` 20s（BLE 建链慢）、``export.csv`` 10s。"""
    if override is not None:
        return float(override)
    return ACTION_TIMEOUTS.get(action, DEFAULT_TIMEOUT)


def _recv_line(sock: socket.socket, deadline: float) -> str:
    """读到一行（含 LF），带 deadline 与 1 MiB 单行上限。"""
    buffer = bytearray()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise LinkTimeout()
        sock.settimeout(min(remaining, 1.0))
        try:
            chunk = sock.recv(65536)
        except socket.timeout:
            continue
        except OSError as exc:
            raise LinkError("NO_GUI", f"读取 GUI 响应失败：{exc}") from exc
        if not chunk:
            raise LinkError("NO_GUI", "GUI 控制通道在回包前关闭了连接")
        newline = chunk.find(b"\n")
        if newline >= 0:
            buffer.extend(chunk[:newline])
        else:
            buffer.extend(chunk)
        if len(buffer) > MAX_LINE:
            raise LinkError("OVERSIZE", f"GUI 响应超过 {MAX_LINE} 字节")
        if newline >= 0:
            try:
                return bytes(buffer).decode("utf-8")
            except UnicodeDecodeError as exc:
                raise LinkError("BAD_REPLY", f"GUI 响应不是 UTF-8：{exc}") from exc


class ControlClient:
    """一次性控制客户端；``send()`` 返回与 ``action_api.call()`` 同构的 dict。"""

    def __init__(self, token: dict | None = None, *, path: str | None = None) -> None:
        self.path = path or token_path()
        self.token = token if token is not None else read_token(self.path)

    def send(self, action: str, params: dict, *, audit_id: str = "",
             yes: bool = False, timeout: float | None = None) -> dict:
        """发一个动作请求；超时抛 LinkTimeout，通道问题抛 LinkError。"""
        if self.token is None:
            raise LinkError("CONTROL_DISABLED",
                            "GUI 控制通道未开启：请到设置里手动打开「允许命令行控制」")
        request_id = uuid.uuid4().hex
        payload = {
            "v": 1, "id": request_id, "token": self.token["token"],
            "action": action, "params": dict(params),
            "audit_id": audit_id, "yes": bool(yes),
        }
        wire = (json.dumps(payload, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        if len(wire) > MAX_LINE:
            raise LinkError("OVERSIZE", f"请求超过 {MAX_LINE} 字节")
        try:
            sock = socket.create_connection(
                (_HOST, int(self.token["port"])), timeout=CONNECT_TIMEOUT)
        except socket.timeout as exc:
            raise LinkTimeout("连接 GUI 控制通道超时") from exc
        except OSError as exc:
            raise LinkError("NO_GUI", f"连不上 GUI 控制通道：{exc}") from exc
        try:
            sock.settimeout(timeout_for(action, timeout))
            deadline = time.monotonic() + timeout_for(action, timeout)
            sock.sendall(wire)
            raw = _recv_line(sock, deadline)
        finally:
            try:
                sock.close()
            except OSError:
                pass
        try:
            reply = json.loads(raw)
        except (ValueError, TypeError) as exc:
            raise LinkError("BAD_REPLY", f"GUI 响应不是合法 JSON：{exc}") from exc
        if not isinstance(reply, dict) or reply.get("v") != 1:
            raise LinkError("BAD_REPLY", "GUI 响应协议版本不对")
        if reply.get("id") != request_id:
            raise LinkError("BAD_REPLY", "GUI 响应 id 与请求不匹配")
        error = reply.get("error")
        return {
            "ok": bool(reply.get("ok")) and error is None,
            "data": reply.get("data"),
            "error": dict(error) if isinstance(error, dict) else None,
        }
