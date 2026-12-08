# -*- coding: utf-8 -*-
r"""SerialAssistant 产品级**只读** CLI（P0）。

入口是 ``main.py`` 在所有 Qt import 之前的早分发：:

    SerialAssistant.exe --cli version
    SerialAssistant.exe --cli cap call ocv_from_soc --soc 50
    SerialAssistant.exe --cli rx diagnose --limit 3 > out.json

设计铁律
--------
1. **业务零重写**：所有语义命令最终都落到 ``capability_api.call()``，
   与 ``--mcp-serve`` 的 32 个工具逐字同源；本文件不写第二份业务逻辑。
2. **进程零 GUI**：不建 QApplication、不读主题、不播开屏、不初始化 app_log。
   顶层只 import 纯逻辑模块（``capability_api`` / ``cli_io`` /
   ``mcp_bridge`` / ``version``），实测不拉入 ``PySide6.QtWidgets``。
3. **stdout 是数据通道**：恰好一个 JSON envelope、单行、UTF-8、LF 结尾；
   stderr 默认空，只有 bootstrap 失败 / ``--verbose`` / 内部异常才写诊断。
4. **只读与动作严格分家**：``cap list`` 全 ``mutating=False``；
   ``act list`` 全 ``mutating=True``，两组 name 交集为空，由 selftest 钉死。

V3.1 起新增动作命令（``--cli act ... --yes`` / ``--cli port list``）：CLI 进程
**不碰硬件、不写 QSettings**，只经 ``cli_link`` 把请求发给正在运行的 GUI；
``--yes`` 是硬门控（也可用 ``SERIALASSISTANT_CLI_YES=1`` 显式提供），
审计行只在 ``--verbose`` 时写 stderr，默认 stderr 仍为空。

退出码：0 成功 / 1 能力业务失败 / 2 用法参数错误 / 3 stdout 不可用 /
4 依赖初始化失败（由 main.py 早分发块负责） / 5 动作被拒 / 6 控制通道超时 /
99 内部异常。
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
import traceback

import action_api
import capability_api
import cli_io
import cli_link
import mcp_bridge
import soc_est
import version
from cli_io import UsageError

SCHEMA = "serialassistant.cli/2"

EXIT_OK = 0
EXIT_CAP = 1
EXIT_USAGE = 2
EXIT_STDIO = 3
EXIT_BOOT = 4
EXIT_REFUSED = 5
EXIT_TIMEOUT = 6
EXIT_INTERNAL = 99

# ⛔ 与 mcp_stdio._SCHEMA_TYPE 的差异：这里补齐 list/dict（CLI 的 --json-schema
# 要给出准确类型）；P0 不改已发布的 mcp_stdio 本体，两份映射的差异是有意的。
_SCHEMA_TYPE = {
    "str": "string", "int": "integer", "float": "number",
    "bool": "boolean", "list": "array", "dict": "object",
}

# 语义命令 → 能力名。每一项都必须能通过 capability_api.call() 调到。
_CAP_COMMANDS: dict[str, str] = {
    "version": "version_info",
    "vehicles.list": "customization_vehicle_names",
    "vehicles.current": "customization_current_vehicle",
    "vehicles.profile": "customization_active_profile",
    "soc.ocv": "ocv_from_soc",
    "soc.from-ocv": "soc_from_ocv",
    "soc.estimate": "soc_estimator_update",
    "soc.ekf4": "soc_ekf4_step",
    "rx.latest": "rx_latest_rounds",
    "rx.round": "rx_round_detail",
    "rx.range": "rx_range",
    "rx.diagnose": "rx_diagnose",
    "rx.store-info": "rx_store_info",
    "parse": "parse_text",
}

# V3.1 动作命令 → 动作注册表里的名字（port.list 是只读例外，不在此表）。
_ACT_COMMANDS: dict[str, str] = {
    "act.port.open": "port.open",
    "act.port.close": "port.close",
    "act.port.send": "port.send",
    "act.record.start": "record.start",
    "act.record.stop": "record.stop",
    "act.vehicle.select": "vehicle.select",
    "act.settings.set": "settings.set",
    "act.export.csv": "export.csv",
}

# --format text 只对这几种命令生效；其余命令忽略 text 照旧出 envelope。
_TEXT_CMDS = frozenset({"version", "cap.list", "cap.describe",
                        "status", "doctor", "help",
                        "act.list", "act.describe"})

_GLOBAL_FLAGS = frozenset({"--pretty", "--verbose", "--version", "-h", "--help"})


# ---------------------------------------------------------------- 诊断
def _err(message: str) -> None:
    """写一行 ``cli:`` 前缀诊断到 stderr；静默失败（windowed exe 里可能没有）。"""
    try:
        if sys.stderr is not None:
            sys.stderr.write(f"cli: {message}\n")
            sys.stderr.flush()
    except (OSError, ValueError):
        pass


# ---------------------------------------------------------------- parser
class _Parser(argparse.ArgumentParser):
    """把 argparse 的 usage 错误变成 UsageError，避免 SystemExit 劫持退出码。"""

    def error(self, message: str) -> None:
        raise UsageError(message)


def _build_parser() -> argparse.ArgumentParser:
    """构造全部 P0 命令树（``--cli`` 前缀不在这里，由 :func:`_dispatch` 剥掉）。"""
    parser = _Parser(
        prog="--cli", add_help=False,
        description="SerialAssistant 只读 CLI（P0）：一行命令 + 单行 JSON 管道。")
    root = parser.add_subparsers(dest="command")

    root.add_parser("version", add_help=False, help="版本号与仓库地址")

    cap = root.add_parser("cap", add_help=False, help="能力探测与通用调用")
    cap_sub = cap.add_subparsers(dest="action")
    cap_list = cap_sub.add_parser("list", add_help=False, help="列出 32 个只读能力")
    cap_list.add_argument("--requires", choices=("none", "PySide6"), default=None)
    cap_list.add_argument("--json-schema", action="store_true", dest="json_schema")
    cap_desc = cap_sub.add_parser("describe", add_help=False, help="查看一个能力")
    cap_desc.add_argument("name")
    cap_desc.add_argument("--json-schema", action="store_true", dest="json_schema")
    cap_call = cap_sub.add_parser("call", add_help=False, help="直调任一能力（逃生舱）")
    cap_call.add_argument("name")
    # ⛔ 这里刻意**不**声明 ``pairs`` 位置参数：argparse 的 REMAINDER 在子解析器
    # 里会把 ``--soc`` 当未识别选项丢进 extras、只收走 ``50``（实测）。
    # 统一由 ``parse_known_args`` 收集 extras 作为 --key value 片段。

    veh = root.add_parser("vehicles", add_help=False, help="车辆配置（只读）")
    veh_sub = veh.add_subparsers(dest="action")
    for action in ("list", "current", "profile"):
        veh_sub.add_parser(action, add_help=False)

    soc = root.add_parser("soc", add_help=False, help="SOC / OCV / EKF 纯计算")
    soc_sub = soc.add_subparsers(dest="action")
    for action in ("ocv", "from-ocv", "estimate", "ekf4", "cfg"):
        soc_sub.add_parser(action, add_help=False)

    rx = root.add_parser("rx", add_help=False, help="接收内容与判读")
    rx_sub = rx.add_subparsers(dest="action")
    for action in ("latest", "round", "range", "diagnose"):
        rx_sub.add_parser(action, add_help=False)
    rx_sub.add_parser("store-info", add_help=False)

    root.add_parser("parse", add_help=False, help="解析 BMS 报文文本")

    root.add_parser("status", add_help=False, help="一键只读状态快照")
    root.add_parser("doctor", add_help=False, help="体检：核心 / PySide6 / 库 / OCV / 驱动")

    mcp_cfg = root.add_parser("mcp-config", add_help=False, help="生成 MCP 接入配置")
    mcp_cfg_sub = mcp_cfg.add_subparsers(dest="action")
    for action in ("capabilities", "hardware", "both"):
        mcp_cfg_sub.add_parser(action, add_help=False).add_argument("--out", default=None)

    mcp_payload = root.add_parser("mcp-payload", add_help=False, help="导出硬件 MCP 接入包")
    mcp_payload.add_argument("--out", default=None)

    # ---- V3.1 动作层：全部 mutating，必须带 --yes 才能进入 action_api ----
    port = root.add_parser("port", add_help=False, help="串口枚举（只读）")
    port.add_subparsers(dest="action").add_parser(
        "list", add_help=False, help="列出本机串口")

    act = root.add_parser("act", add_help=False, help="动作命令（写操作，需 --yes）")
    act_sub = act.add_subparsers(dest="action")
    act_list = act_sub.add_parser("list", add_help=False, help="列出 8 个动作")
    act_list.add_argument("--requires", choices=("gui", "local"), default=None)
    act_list.add_argument("--json-schema", action="store_true", dest="json_schema")
    act_desc = act_sub.add_parser("describe", add_help=False, help="查看一个动作")
    act_desc.add_argument("name")

    act_port = act_sub.add_parser("port", add_help=False)
    port_actions = act_port.add_subparsers(dest="subaction")
    po = port_actions.add_parser("open", add_help=False)
    po.add_argument("--port", default="")
    port_actions.add_parser("close", add_help=False)
    ps = port_actions.add_parser("send", add_help=False)
    ps.add_argument("--data", default="")
    ps.add_argument("--hex", default="")

    act_record = act_sub.add_parser("record", add_help=False)
    record_actions = act_record.add_subparsers(dest="subaction")
    rs = record_actions.add_parser("start", add_help=False)
    rs.add_argument("--path", default="")
    rs.add_argument("--append", action="store_true")
    record_actions.add_parser("stop", add_help=False)

    act_vehicle = act_sub.add_parser("vehicle", add_help=False)
    act_vehicle.add_subparsers(dest="subaction").add_parser("select", add_help=False)

    act_settings = act_sub.add_parser("settings", add_help=False)
    act_settings.add_subparsers(dest="subaction").add_parser("set", add_help=False)

    act_export = act_sub.add_parser("export", add_help=False)
    act_export.add_subparsers(dest="subaction").add_parser("csv", add_help=False)

    help_cmd = root.add_parser("help", add_help=False, help="查看命令帮助")
    help_cmd.add_argument("group", nargs="?", default=None)
    return parser


def _split_global(argv: list[str]) -> tuple[dict, list[str]]:
    """从 argv 中摘出全局选项（允许出现在命令前后），返回 (选项, 剩余 token)。"""
    opts: dict = {"pretty": False, "format": "json", "verbose": False,
                  "version": False, "help": False, "yes": False}
    rest: list[str] = []
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--pretty":
            opts["pretty"] = True
        elif token == "--verbose":
            opts["verbose"] = True
        elif token == "--version":
            opts["version"] = True
        elif token == "--yes":
            opts["yes"] = True
        elif token in ("-h", "--help"):
            opts["help"] = True
        elif token == "--format" or token.startswith("--format="):
            if token == "--format":
                index += 1
                if index >= len(argv):
                    raise UsageError("--format 缺少值（json|text）")
                opts["format"] = argv[index]
            else:
                opts["format"] = token.split("=", 1)[1]
        else:
            rest.append(token)
        index += 1
    if opts["format"] not in ("json", "text"):
        raise UsageError("--format 只能是 json 或 text")
    if opts["version"] and opts["help"]:
        raise UsageError("--version 与 --help 不可混用")
    return opts, rest


def _parse_pairs(tokens: list[str]) -> dict[str, object]:
    """把 ``--key value`` / ``--flag`` / ``--no-flag`` / ``--key=value`` 拍成 dict。

    裸 flag 用 Python bool 表示；``coerce_params`` 再按能力声明的类型转型。
    """
    pairs: dict[str, object] = {}
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if not token.startswith("--") or token == "--":
            raise UsageError(f"无法解析参数片段：{token!r}")
        body = token[2:]
        if not body:
            raise UsageError("空的 -- 参数名")
        if "=" in body:
            key, value = body.split("=", 1)
            pairs[key] = value
            index += 1
            continue
        if body.startswith("no-") and len(body) > 3:
            pairs[body[3:]] = False
            index += 1
            continue
        if index + 1 < len(tokens) and not tokens[index + 1].startswith("--"):
            pairs[body] = tokens[index + 1]
            index += 2
            continue
        pairs[body] = True                       # 裸布尔 flag
        index += 1
    return pairs


# ---------------------------------------------------------------- 参数
def _spec_for(name: str) -> dict | None:
    """按名字找一个能力的规格；找不到返回 None（不抛，交给 call() 报 UnknownTool）。"""
    for spec in capability_api.list_tools():
        if spec["name"] == name:
            return spec
    return None


def _load_params_json(raw: object) -> dict:
    """``--params-json`` 的两种形态：内联 JSON 串 / ``@file``。"""
    if isinstance(raw, str) and raw.startswith("@"):
        return cli_io.load_at_file(raw[1:])
    if not isinstance(raw, str):
        raise UsageError("--params-json 缺少值")
    try:
        value = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise UsageError(f"--params-json 不是合法 JSON：{exc}") from exc
    if not isinstance(value, dict):
        raise UsageError(f"--params-json 顶层必须是 JSON object（收到 {type(value).__name__}）")
    return value


def _build_params(name: str, pairs: dict[str, object]) -> dict:
    """三选一：``--params-json`` / 简写 ``--key value``；混用即 UsageError。"""
    given = dict(pairs)
    raw = given.pop("params-json", None)
    if raw is not None:
        if given:
            raise UsageError("--params-json 不可与 --key value 简写混用")
        return _load_params_json(raw)
    spec = _spec_for(name)
    if spec is None:
        # ⛔ 不在这里报 UsageError：验收要求 `cap call nope` 走 UnknownTool(1)。
        return {key: (value if isinstance(value, str) else str(value).lower())
                for key, value in given.items()}
    return cli_io.coerce_params(spec["params"], given)


# ---------------------------------------------------------------- envelope
def _envelope(cmd: str, *, data=None, error=None, ok=None, warnings=None,
              degraded=None, started: float | None = None,
              channel: str | None = None, audit_id: str | None = None) -> dict:
    """构造固定键集合的 envelope（键多一个少一个都是契约破坏）。"""
    if ok is None:
        ok = error is None
    elapsed_ms = 0 if started is None else int(round((time.perf_counter() - started) * 1000))
    return {
        "schema": SCHEMA,
        "ok": bool(ok),
        "cmd": cmd,
        "data": data,
        "error": error,
        "warnings": list(warnings or []),
        "meta": {"version": version.VERSION, "elapsed_ms": elapsed_ms,
                 "p1_degraded": list(degraded or []),
                 "channel": channel, "audit_id": audit_id},
    }


_emit_envelope = cli_io.emit_envelope   # 单测按 cli._emit_envelope 取用


def _render_text(cmd: str, env: dict) -> str:
    """``--format text`` 的人类可读呈现（不用于机器解析）。"""
    data = env["data"]
    lines: list[str] = []
    if cmd == "version" and isinstance(data, dict):
        lines.append(f"SerialAssistant {data.get('VERSION', '?')}")
        lines.append(f"仓库：{data.get('REPO_URL', '')}")
    elif cmd in ("cap.list", "cap.describe"):
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            lines.append(f"{item.get('name', '?')} — {item.get('description', '')}")
            params = item.get("params") or item.get("inputSchema", {}).get("properties", {})
            if params:
                names = ", ".join("--" + key for key in sorted(params))
                lines.append(f"  参数：{names}")
    elif cmd == "status" and isinstance(data, dict):
        lines.append("状态：" + ("OK" if env["ok"] else "FAIL"))
        for item in data.get("checks", []):
            lines.append(f"  {item['name']}: {'OK' if item['ok'] else 'FAIL'}")
    elif cmd == "doctor" and isinstance(data, dict):
        summary = data.get("summary", {})
        lines.append(f"体检：pass={summary.get('pass', 0)} "
                     f"degraded={summary.get('degraded', 0)} fail={summary.get('fail', 0)}")
        for item in data.get("checks", []):
            lines.append(f"  {item['status'].upper():<8} {item['name']}")
    elif cmd == "help" and isinstance(data, dict):
        lines.extend(str(line) for line in data.get("text", []))
    if env["error"]:
        lines.append(f"错误：{env['error'].get('type')}: {env['error'].get('message', '')}")
    for warning in env["warnings"]:
        lines.append(f"警告：{warning}")
    return "\n".join(lines) if lines else "(无数据)"


def _write(sink, env: dict, fmt: str, cmd: str, pretty: bool) -> None:
    """按格式写 stdout：默认单行 envelope；text/pretty 只改变呈现。"""
    if fmt == "text" and cmd in _TEXT_CMDS:
        sink.write(_render_text(cmd, env) + "\n")
    elif pretty:
        sink.write(json.dumps(env, ensure_ascii=False, allow_nan=False, indent=2) + "\n")
    else:
        cli_io.emit_envelope(sink, env)
    sink.flush()


def _schema_view(spec: dict) -> dict:
    """``list_tools()`` 的一项 → 带 ``inputSchema`` 的描述（供 AI 侧生成调用）。"""
    props = {key: {"type": _SCHEMA_TYPE.get(py_type, "string")}
             for key, py_type in (spec.get("params") or {}).items()}
    return {
        "name": spec["name"], "description": spec["description"],
        "mutating": spec["mutating"], "requires": spec["requires"],
        "inputSchema": {"type": "object", "properties": props,
                        "required": list(props)},
    }


# ---------------------------------------------------------------- 能力调用
def _call_cap(cmd: str, name: str, tokens: list[str], sink, opts: dict,
              started: float, verbose: bool) -> int:
    """统一调 ``capability_api.call()``，并透传 error.type / exit code。"""
    pairs = _parse_pairs(tokens)
    params = _build_params(name, pairs)
    if verbose:
        preview = json.dumps(params, ensure_ascii=False)[:200]
        _err(f"call {name} params={preview}")
    result = capability_api.call(name, params)
    warnings: list[str] = []
    degraded: list[str] = []
    error = result["error"]
    if error and error.get("type") == "Unavailable":
        degraded.append(name)
        warnings.append(f"{name}：P1 能力不可用，已降级（{error.get('message', '')}）")
    env = _envelope(cmd, data=result["data"], error=error,
                    warnings=warnings, degraded=degraded, started=started)
    _write(sink, env, opts["format"], cmd, opts["pretty"])
    return EXIT_OK if result["ok"] else EXIT_CAP


# ---------------------------------------------------------------- 组合命令
def _append_check(checks: list[dict], name: str, result: dict) -> None:
    """把一次 ``call()`` 结果转成 status/doctor 的 checks[] 一项。"""
    error = result["error"]
    if result["ok"]:
        status = "pass"
    elif error and error.get("type") == "Unavailable":
        status = "degraded"
    else:
        status = "fail"
    checks.append({"name": name, "ok": bool(result["ok"]), "status": status,
                   "data": result["data"], "error": error})


def _status(sink, opts: dict, started: float) -> int:
    """只读快照：版本 + 驱动（核心）+ 当前车 + 库统计（P1，失败只降级）。"""
    checks: list[dict] = []

    def add(label: str, cap_name: str) -> dict:
        result = capability_api.call(cap_name, {})
        _append_check(checks, label, result)
        return result

    core = (add("version", "version_info"), add("driver", "driver_status"))
    p1 = (add("current_vehicle", "customization_current_vehicle"),
          add("rx_store", "rx_store_info"))
    core_ok = all(item["ok"] for item in core)
    warnings: list[str] = []
    degraded: list[str] = []
    for result in p1:
        if not result["ok"] and result["error"] and result["error"].get("type") == "Unavailable":
            degraded.append(result["error"].get("message", "P1 不可用")[:120])
            warnings.append("P1 能力不可用（已降级，不影响 status 结论）")
    error = None
    if not core_ok:
        failed = [item["name"] for item in checks
                  if not item["ok"] and item["status"] == "fail"]
        error = {"type": "CoreCheckFailed", "message": "核心项失败：" + ", ".join(failed)}
    data = {"checks": checks, "core_ok": core_ok, "degraded": len(degraded),
            "tools": len(capability_api.list_tools())}
    env = _envelope("status", data=data, error=error, ok=core_ok,
                    warnings=warnings, degraded=degraded, started=started)
    _write(sink, env, opts["format"], "status", opts["pretty"])
    return EXIT_OK if core_ok else EXIT_CAP


def _doctor(sink, opts: dict, started: float) -> int:
    """体检：核心 / PySide6 / 会话库 / OCV 表 / 驱动，逐项 pass|degraded|fail。"""
    checks: list[dict] = []
    tools = capability_api.list_tools()
    core_ok = len(tools) == 32 and all(not item["mutating"] for item in tools)
    checks.append({
        "name": "core", "ok": core_ok,
        "status": "pass" if core_ok else "fail",
        "data": {"tools": len(tools),
                 "mutating_free": all(not item["mutating"] for item in tools)},
        "error": None if core_ok else {
            "type": "CoreCheckFailed", "message": "能力表不是 32 项只读能力"},
    })
    _append_check(checks, "pyside6",
                  capability_api.call("customization_vehicle_names", {}))
    _append_check(checks, "rx_store", capability_api.call("rx_store_info", {}))
    # table_ok 的 table 是必填参数（capability_api._table(required=True)），
    # 必须显式喂内置 62 点表 —— 空 dict 会 InvalidParams，把 doctor 假判成失败。
    _append_check(checks, "ocv_table",
                  capability_api.call("table_ok", {"table": soc_est.OCV_TABLE}))
    _append_check(checks, "driver", capability_api.call("driver_status", {}))
    summary = {key: sum(1 for item in checks if item["status"] == key)
               for key in ("pass", "degraded", "fail")}
    ok = summary["fail"] == 0
    error = None
    if not ok:
        failed = [item["name"] for item in checks if item["status"] == "fail"]
        error = {"type": "DoctorFailed", "message": "体检失败项：" + ", ".join(failed)}
    env = _envelope("doctor", data={"checks": checks, "summary": summary},
                    error=error, ok=ok, started=started)
    _write(sink, env, opts["format"], "doctor", opts["pretty"])
    return EXIT_OK if ok else EXIT_CAP


# ---------------------------------------------------------------- MCP 配置
def _mcp_config(action: str, out: str | None, sink, opts: dict, started: float) -> int:
    """输出 capabilities / hardware / both 三态配置；``--out`` 才落盘。"""
    merged: dict = {}
    if action in ("capabilities", "both"):
        try:
            merged.update(json.loads(mcp_bridge.capabilities_config_json()))
        except (ValueError, TypeError) as exc:
            raise UsageError(f"能力服务配置解析失败：{exc}") from exc
    if action in ("hardware", "both"):
        fields = mcp_bridge.manual_fields()
        # ⛔ 不伪造本机 python 路径：这里刻意留 <python> 占位符让用户自己替换。
        hardware = {"command": "<python>",
                    "args": list(fields.get("args") or []),
                    "env": dict(fields.get("env") or {})}
        servers = dict(merged.get("mcpServers") or {})
        servers[str(fields.get("name") or "serial-assistant")] = hardware
        merged["mcpServers"] = servers
    text = json.dumps(merged, ensure_ascii=False, indent=2)
    data: dict = {"config": text}
    if out:
        path = cli_io.resolve_out_path(out)
        try:
            with open(path, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text + "\n")
        except OSError as exc:
            raise UsageError(f"写 --out 失败：{path}（{exc}）") from exc
        data["path"] = path
        data["bytes"] = len(text.encode("utf-8")) + 1
    cmd = f"mcp-config.{action}"
    env = _envelope(cmd, data=data, started=started)
    _write(sink, env, opts["format"], cmd, opts["pretty"])
    return EXIT_OK


def _mcp_payload(out: str | None, sink, opts: dict, started: float) -> int:
    """导出 9 工具硬件服务的接入包（显式命令，允许落盘）。"""
    path = mcp_bridge.write_payload(
        cli_io.resolve_out_path(out) if out else None)
    env = _envelope("mcp-payload", data={"path": path}, started=started)
    _write(sink, env, opts["format"], "mcp-payload", opts["pretty"])
    return EXIT_OK


# ---------------------------------------------------------------- help
_HELP_GROUPS: dict[str, tuple[str, ...]] = {
    "cap": (
        "cap list [--requires none|PySide6] [--json-schema]  列出 32 个只读能力",
        "cap describe NAME [--json-schema]                   查看一个能力",
        "cap call NAME [--params-json JSON|@file | --key value]  直调任一能力",
    ),
    "vehicles": (
        "vehicles list      车辆名列表",
        "vehicles current   当前车辆名",
        "vehicles profile   当前车辆逐模组结构",
    ),
    "soc": (
        "soc ocv --soc N [表格]              SOC → OCV",
        "soc from-ocv --ocv-v V [表格]       OCV → SOC",
        "soc estimate --cells-mv @file       一轮 SOC 估算",
        "soc ekf4 --v-cell-v V --i-a A --dt-s S   四状态 EKF 单步",
        "soc cfg [--cfg @file | --data @file]    配置规范化 / 解析",
    ),
    "rx": (
        "rx latest [--limit N] [--vehicle NAME] [--include-raw]",
        "rx round --ts ISO时间",
        "rx range --start ISO --end ISO [--limit N]",
        "rx diagnose [--limit N] [--vehicle NAME]",
        "rx store-info                              会话库帧数与统计",
    ),
    "mcp": (
        "mcp-config capabilities|hardware|both [--out FILE]",
        "mcp-payload [--out FILE]                    导出硬件 MCP 接入包",
    ),
    "act": (
        "act list [--requires gui|local] [--json-schema]  列出 8 个写动作",
        "act describe NAME                                查看一个动作",
        "act port open|close|send --yes                   串口动作（GUI 独占）",
        "act record start|stop --yes                      录制接收原文",
        "act vehicle select --name NAME --yes             切换车号",
        "act settings set --key K --value V --yes         改一个设置项",
        "act export csv --path FILE [--days 7] --yes      导出会话 CSV",
        "⚠ 动作需 GUI 正在运行且设置里已开启命令行控制；--yes 必须显式给",
    ),
    "port": (
        "port list                                        只读枚举本机串口",
    ),
    "other": (
        "parse [--text 报文 | --params-json @file]   解析 BMS 文本",
        "status                                      一键只读状态快照",
        "doctor [--format text]                      体检",
        "version                                     版本号与仓库地址",
    ),
}


def _help_payload(group: str | None) -> dict:
    """帮助页数据；``group`` 为空给全表，未知 group 给 UsageError。"""
    if group is not None and group not in _HELP_GROUPS:
        raise UsageError(f"未知帮助分组：{group}（可用：{', '.join(sorted(_HELP_GROUPS))}）")
    names = (group,) if group is not None else tuple(sorted(_HELP_GROUPS))
    lines = [
        "用法：SerialAssistant.exe --cli <命令> [选项]",
        "全局：--pretty  --format json|text  --verbose  --version  -h/--help",
        "P0 全部只读；请用 > out.json 或管道捕获输出（交互终端手敲不在支持范围）。",
        "",
    ]
    for name in names:
        lines.append(f"[{name}]")
        lines.extend("  " + line for line in _HELP_GROUPS[name])
        lines.append("")
    return {"usage": "SerialAssistant.exe --cli <命令> [选项]",
            "groups": {name: list(_HELP_GROUPS[name]) for name in names},
            "text": lines}


# ---------------------------------------------------------------- 动作执行
def _act_exit_code(error: dict | None) -> int:
    """动作错误 → 退出码（Refused 5 / Timeout 6 / Usage 2 / 其余 1）。"""
    if not error:
        return EXIT_OK
    kind = str(error.get("type") or "")
    if kind == "Refused":
        return EXIT_REFUSED
    if kind == "Timeout":
        return EXIT_TIMEOUT
    if kind == "UsageError":
        return EXIT_USAGE
    return EXIT_CAP


def _refuse_no_confirm(cmd: str, sink, opts: dict, started: float) -> int:
    """第一道 --yes 门控：连参数都不解析就拒绝，避免探测绕过。"""
    env = _envelope(
        cmd, data=None, ok=False,
        error={"type": "Refused", "reason": "NO_CONFIRM",
               "message": "需要 --yes 确认写操作（或设置 SERIALASSISTANT_CLI_YES=1）"},
        started=started, channel="gui", audit_id=None)
    _write(sink, env, opts["format"], cmd, opts["pretty"])
    return EXIT_REFUSED


def _call_act(cmd: str, name: str, params: dict, sink, opts: dict,
              started: float, verbose: bool) -> int:
    """第二道门在 action_api.call()；这里只负责 ctx、审计与退出码映射。"""
    audit_id = secrets.token_hex(6)              # 12 hex，与审计行同值
    ctx = {"yes": True, "audit_id": audit_id, "window": None,
           "client": cli_link.ControlClient()}
    result = action_api.call(name, params, ctx=ctx)
    error = result["error"]
    ok = bool(result["ok"])
    code = _act_exit_code(error)
    if verbose:
        elapsed_ms = int(round((time.perf_counter() - started) * 1000))
        _err(_audit_line(name, audit_id, ok, elapsed_ms))
    env = _envelope(cmd, data=result["data"], error=error, ok=ok,
                    started=started, channel="gui", audit_id=audit_id)
    _write(sink, env, opts["format"], cmd, opts["pretty"])
    return code


def _act_schema_view(spec: dict) -> dict:
    """动作规格 → 带 inputSchema 的描述（与 cap list --json-schema 同形）。"""
    props = {key: {"type": _SCHEMA_TYPE.get(py_type, "string")}
             for key, py_type in (spec.get("params") or {}).items()}
    return {"name": spec["name"], "description": spec["description"],
            "mutating": spec["mutating"], "channel": spec["channel"],
            "requires": spec["requires"],
            "inputSchema": {"type": "object", "properties": props,
                            "required": list(props)}}


# ---------------------------------------------------------------- 调度
def _cmd_label(ns: argparse.Namespace) -> str:
    """argparse 结果 → envelope 的 ``cmd`` 字段（支持 act 的三级命令）。"""
    command = getattr(ns, "command", None)
    if not command:
        raise UsageError("缺少命令（试试 --cli help）")
    action = getattr(ns, "action", None)
    subaction = getattr(ns, "subaction", None)
    if subaction:
        return f"{command}.{action}.{subaction}"
    return f"{command}.{action}" if action else command


def _act_params(ns: argparse.Namespace, extra: list[str]) -> dict:
    """把 argparse 已识别的选项 + extras 合成 action_api 的参数 dict。

    CLI 的 ``--append-crlf`` / ``--recording-id`` 用连字符，注册表用下划线；
    这里统一归一。``--params-json`` 仍可用但与简写互斥。
    """
    raw = _parse_pairs(extra)
    from_json = raw.pop("params-json", None)
    params: dict = {key.replace("-", "_"): value for key, value in raw.items()}
    if from_json is not None:
        if params:
            raise UsageError("--params-json 不可与 --key value 简写混用")
        params.update(_load_params_json(from_json))
    for key in ("port", "data", "hex", "path"):
        value = getattr(ns, key, None)
        if value:
            params[key] = value
    if getattr(ns, "append", False):
        params["append"] = True
    return params


def _audit_line(name: str, audit_id: str, ok: bool, elapsed_ms: int) -> str:
    """审计行格式（只有 --verbose 才写 stderr，默认 stderr 必须为空）。"""
    return (f"action={name} audit_id={audit_id} channel=gui "
            f"ok={'true' if ok else 'false'} elapsed_ms={elapsed_ms}")


def _dispatch(argv: list[str], sink, *, verbose: bool = False,
              started: float | None = None) -> int:
    """解析并执行一条 CLI；写 envelope 到 ``sink``，返回退出码。

    ``argv`` 可以带也可以不带开头的 ``--cli``，方便 selftest 直接调。
    """
    started = time.perf_counter() if started is None else started
    cmd = ""
    try:
        tokens = list(argv)
        if tokens and tokens[0] == "--cli":
            tokens = tokens[1:]
        opts, rest = _split_global(tokens)
        verbose = verbose or bool(opts["verbose"])
        if opts["help"]:
            rest = ["help", rest[0]] if rest else ["help"]
        elif opts["version"]:
            rest = ["version"]
        ns, extra = _build_parser().parse_known_args(rest)
        cmd = _cmd_label(ns)
        # 能力/动作命令的 extras 就是 --key value 片段；其它命令不许有多余 token。
        if extra and cmd not in (set(_CAP_COMMANDS) | {"cap.call", "soc.cfg"}
                                 | set(_ACT_COMMANDS)):
            raise UsageError("unrecognized arguments: " + " ".join(extra))
        yes = bool(opts["yes"]) or os.environ.get("SERIALASSISTANT_CLI_YES") == "1"
        if cmd in _ACT_COMMANDS and not yes:
            return _refuse_no_confirm(cmd, sink, opts, started)

        if cmd in _ACT_COMMANDS:
            return _call_act(cmd, _ACT_COMMANDS[cmd], _act_params(ns, extra),
                             sink, opts, started, verbose)
        if cmd == "port.list":
            # 只读例外：直接枚举，不进 action_api（保住 act 全 mutating）。
            import serial_io
            ports = serial_io.list_serial_ports()
            data = [{"port": name, "description": desc} for name, desc in ports]
            env = _envelope(cmd, data=data, started=started)
            _write(sink, env, opts["format"], cmd, opts["pretty"])
            return EXIT_OK
        if cmd == "act.list":
            actions = action_api.list_actions()
            if ns.requires:
                actions = [item for item in actions
                           if item["channel"] == ns.requires]
            data = ([_act_schema_view(item) for item in actions] if ns.json_schema
                    else actions)
            env = _envelope(cmd, data=data, started=started)
            _write(sink, env, opts["format"], cmd, opts["pretty"])
            return EXIT_OK
        if cmd == "act.describe":
            spec = next((item for item in action_api.list_actions()
                         if item["name"] == ns.name), None)
            if spec is None:
                raise UsageError(f"未知动作：{ns.name}")
            env = _envelope(cmd, data=_act_schema_view(spec), started=started)
            _write(sink, env, opts["format"], cmd, opts["pretty"])
            return EXIT_OK

        if cmd in _CAP_COMMANDS:
            return _call_cap(cmd, _CAP_COMMANDS[cmd], extra, sink,
                             opts, started, verbose)
        if cmd == "cap.call":
            return _call_cap(cmd, ns.name, extra, sink,
                             opts, started, verbose)
        if cmd == "cap.list":
            tools = capability_api.list_tools()
            if ns.requires == "none":
                tools = [item for item in tools if item["requires"] is None]
            elif ns.requires == "PySide6":
                tools = [item for item in tools if item["requires"] == "PySide6"]
            data = ([_schema_view(item) for item in tools] if ns.json_schema
                    else tools)
            env = _envelope(cmd, data=data, started=started)
            _write(sink, env, opts["format"], cmd, opts["pretty"])
            return EXIT_OK
        if cmd == "cap.describe":
            spec = _spec_for(ns.name)
            if spec is None:
                error = {"type": "UnknownTool", "message": f"未知能力：{ns.name}"}
                env = _envelope(cmd, error=error, ok=False, started=started)
                _write(sink, env, opts["format"], cmd, opts["pretty"])
                return EXIT_CAP
            data = _schema_view(spec) if ns.json_schema else spec
            env = _envelope(cmd, data=data, started=started)
            _write(sink, env, opts["format"], cmd, opts["pretty"])
            return EXIT_OK
        if cmd == "soc.cfg":
            chosen = ("soc_cfg_from_dict" if "data" in _parse_pairs(extra)
                      else "soc_cfg_to_dict")
            return _call_cap(cmd, chosen, extra, sink,
                             opts, started, verbose)
        if cmd == "status":
            return _status(sink, opts, started)
        if cmd == "doctor":
            return _doctor(sink, opts, started)
        if cmd.startswith("mcp-config."):
            return _mcp_config(ns.action, ns.out, sink, opts, started)
        if cmd == "mcp-payload":
            return _mcp_payload(ns.out, sink, opts, started)
        if cmd == "help":
            env = _envelope(cmd, data=_help_payload(ns.group), started=started)
            _write(sink, env, opts["format"], cmd, opts["pretty"])
            return EXIT_OK
        raise UsageError(f"未知命令：{cmd}")
    except UsageError as exc:
        if verbose:
            _err(f"UsageError: {exc}")
        env = _envelope(cmd or "usage", data=None, ok=False,
                        error={"type": "UsageError", "message": str(exc)},
                        started=started)
        cli_io.emit_envelope(sink, env)       # 用法错误始终 JSON，保住 error.type
        return EXIT_USAGE


def main(argv: list[str] | None = None) -> int:
    """CLI 进程入口；**不调用 sys.exit**（由 main.py 的早分发块负责）。"""
    tokens = list(sys.argv[1:] if argv is None else argv)
    reason = cli_io.prepare_stdio()
    if reason:
        _err(f"stdout unavailable: {reason}（请用 > out.json 或管道捕获输出）")
        return EXIT_STDIO
    started = time.perf_counter()
    verbose = "--verbose" in tokens
    try:
        return _dispatch(tokens, sys.stdout, verbose=verbose, started=started)
    except Exception as exc:                              # noqa: BLE001 - 兜底必须全抓
        _err(traceback.format_exc().rstrip())
        try:
            env = _envelope("internal", data=None, ok=False,
                            error={"type": type(exc).__name__, "message": str(exc)},
                            started=started)
            cli_io.emit_envelope(sys.stdout, env)
        except Exception:                                 # noqa: BLE001 - stdout 也可能坏
            pass
        return EXIT_INTERNAL
