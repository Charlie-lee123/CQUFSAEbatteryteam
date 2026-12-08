# -*- coding: utf-8 -*-
r"""V3.1 验签：**命令行 CLI + 动作层（动作经本地控制通道交给正在运行的 GUI）**。

本轮（V3.1，2026-12-08）的主题是「让 AI / 脚本能真正操作这个软件」，分两块：

  P0 只读 CLI（commit d43bc84）      ``SerialAssistant.exe --cli <命令>``，
      32 个能力与 ``--mcp-serve`` 的 ``tools/list`` 逐字同源；
  P0 修复（commit b091db8）          stdin 缺失不再误判 stdout 不可用（F1）；
  动作层 CLI 侧（commit 8a5aea3）    ``action_api`` + ``cli_link`` + ``act`` 命令树；
  动作层 GUI 侧（commit 5b709b6/9fdf07a）``cli_control`` 本地回路通道 + ``rx_recorder``；
  设置污染修复（commit 2ae782e）     ``_apply_custom_changes`` 只在 ``theme_mode``
      非 None（即设置面板真走了一遭）时才落盘主题/材质/显隐。

⚠️ 与 od209 的产物边界差异
--------------------------
od209 判的是「exe 自己当 MCP 宿主 + 更新下载链路三个缺陷」，本版**原样保留**
那 37 条（版本期望由 3.0 改为 3.1），只是把 E8 的取值来源从**源码树**换成
**PYZ 里那份 version 模块** —— 验签要验的是产物，不是作者的工作区。

本版新增 V 段（V1~V7），全部只针对 V3.1 新增的东西，判据必须可证伪：

  V1  PYZ 里存在 6 个新模块 cli / cli_io / action_api / cli_link / cli_control / rx_recorder
  V2  ``cli_io.prepare_stdio()`` 在 ``sys.stdin is None`` 且 stdout 可用时返回 ``""``
      （F1 那次的修复：转向非空 = 又要把「只重定向输出」的 PowerShell/CI 判成退出码 3）
  V3  ``action_api.list_actions()`` 恰好 8 项、全 ``mutating=True``、``channel=gui``、
      name 集合与约定一致
  V4  ``list_actions()`` 与 ``capability_api.list_tools()`` 名字交集为空，且能力 32 项全
      ``mutating=False``（只读与写动作严格分家）
  V5  ``cli._dispatch(["act","list"], sink)`` 返回 0 且写出合法 envelope（schema/ok/8 项）；
      ``--cli port list`` 返回 0（只读例外不进动作注册表却仍可用）
  V6  ``main_window._apply_custom_changes`` 的字节码里，``setValue("theme_mode")`` 位于
      ``POP_JUMP_IF_NONE`` 守卫**之内**（theme_mode 非 None 才落盘）
  V7  ``cli.EXIT_REFUSED == 5`` / ``cli.EXIT_TIMEOUT == 6``

⛔ 证伪对照：拿 ``dist_od206/SerialAssistant.exe``（v3.0、无 CLI/动作层）跑
   ``--negative`` → V 段应**全部挂掉**（模块根本不在包里、方法根本不存在），
   而原有 E/U 段仍应大部分通过 —— 这就证明 V 段是新增判据而不是恒真。

用法：
    .venv\Scripts\python.exe devtools\_verify_v31_pyz.py [exe] [SHA前16]
    .venv\Scripts\python.exe devtools\_verify_v31_pyz.py --negative
"""
from __future__ import annotations

import dis
import io
import json
import os
import subprocess
import sys
import types
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

_TOTAL = 0
_FAILED: list[str] = []
_PASS: list[str] = []
_RESULTS: list[tuple[str, bool, str]] = []

_MODULES = ("main_window", "ui_settings", "ui_monitor", "soc_ekf",
            "soc_display", "splash_motion", "dlc_host", "customization")

# 上一版 SHA 前缀（避免拿陈旧包误验）：
#   od206    = v3.0 发布包（无 CLI / 无动作层，本轮的证伪对照）
#   od209b   = v3.0 最后一份（更新链路修好、version 3.0）
#   od210    = V3.1 CLI 首包（F1 未修）
#   od211    = V3.1 CLI 修 F1 后（无动作层）
_STALE = {"9ff7a9ed", "2a08c393", "8efbe4a6", "c6563a89"}

_NEW_CAPS = ("rx_latest_rounds", "rx_round_detail", "rx_range", "rx_diagnose")

# V3.1 新增模块（V1 逐个断言）
_NEW_MODULES = ("cli", "cli_io", "action_api", "cli_link",
                "cli_control", "rx_recorder")

# V3 约定的 8 个写动作（名字集合必须严格相等）
_ACTION_NAMES = frozenset({
    "port.open", "port.close", "port.send", "record.start", "record.stop",
    "vehicle.select", "settings.set", "export.csv",
})
_ACT_COUNT = 8
_CAP_COUNT = 32


def check(name: str, ok: bool, detail: str = "") -> None:
    global _TOTAL
    _TOTAL += 1
    _RESULTS.append((name, bool(ok), detail))
    if not ok:
        _FAILED.append(f"{name}  {detail}")
        print(f"FAIL  {name}  {detail}")
    else:
        _PASS.append(name)
        print(f"PASS  {name}")


def sha256_of(p: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_pyz(exe: Path, want: tuple[str, ...]) -> dict[str, types.CodeType]:
    from PyInstaller.archive.readers import CArchiveReader
    from PyInstaller.loader.pyimod01_archive import ZlibArchiveReader

    car = CArchiveReader(str(exe))
    toc_keys = (car.toc.keys() if isinstance(car.toc, dict)
                else [it[0] for it in car.toc])
    pyz_key = next((k for k in toc_keys
                    if str(k) in ("PYZ.pyz", "PYZ")
                    or str(k).endswith("PYZ.pyz")), None)
    if pyz_key is None:
        return {}
    data = car.extract(pyz_key)
    if isinstance(data, tuple):
        data = data[0]
    tmp = _ROOT / "_check" / "_v31.pyz"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_bytes(data)
    try:
        zr = ZlibArchiveReader(str(tmp))
        out: dict[str, types.CodeType] = {}
        for name in want:
            try:
                code = zr.extract(name)
            except (KeyError, ValueError):
                continue
            if code is not None:
                out[name] = code
        return out
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def archive_keys(exe: Path) -> list[str]:
    from PyInstaller.archive.readers import CArchiveReader

    car = CArchiveReader(str(exe))
    return [str(k) for k in (car.toc.keys() if isinstance(car.toc, dict)
                             else [it[0] for it in car.toc])]


def exec_code_module(code: types.CodeType, name: str):
    """把 PYZ 里取出的 code 对象**执行成真模块**，用于调用包内的函数。

    ⛔ 为什么要真执行而不是查字符串：静态查 ``b"Range" in raw`` 会**恒真**
    （库里别的模块也含这些词），证明不了包内那份 updater 的行为。真执行它、
    真调一次解析函数，才算"打包后仍然工作"的证据。
    """
    import importlib.util
    mod = types.ModuleType(name)
    mod.__file__ = f"<pyz>/{name}.py"
    spec = importlib.util.spec_from_loader(name, loader=None)
    if spec:
        mod.__spec__ = spec
    sys.modules.setdefault(name, mod)      # 让它内部的 import 能解析到自己
    exec(code, mod.__dict__)               # noqa: S102 - 代码来自本仓 zip
    return mod


# --------------------------------------------------------- R 段：真跑 exe
def _mcp_session(exe: Path, requests: list[dict],
                 timeout: int = 240, offscreen: bool = False) -> tuple[int, str, str]:
    """用管道德拉 exe 跑一次 MCP 会话，返回 (返回码, stdout, stderr)。

    ⛔ 必须走**管道**：windowed exe（console=False）只有在父进程给了管道时
       stdout 才有效。

    ⛔ ``offscreen`` 只给证伪对照用：拿旧包跑时它不认识 --mcp-serve，会把
       参数当普通启动、开一个真窗口挂在事件循环里。加 QT_QPA_PLATFORM=offscreen
       后那个窗口画在离屏上，用户桌面上**不会闪出任何东西**。
    """
    payload = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in requests)
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if offscreen:
        env["QT_QPA_PLATFORM"] = "offscreen"
    proc = subprocess.Popen([str(exe), "--mcp-serve"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, env=env)
    try:
        out, err = proc.communicate(payload.encode("utf-8"), timeout=timeout)
    except subprocess.TimeoutExpired:
        # ⛔⛔ 单文件 PyInstaller 是**两个进程**：父进程是 bootloader，子进程才是
        #    真正跑的 Python。只 kill 父进程 → 子进程变孤儿继续等事件循环，
        #    而且它继承着管道 → 父进程的 stdout 不会 EOF → 这里会一直挂着。
        #    所以必须**按进程树杀**（Windows: taskkill /T）。
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True)
        else:                                        # pragma: no cover
            proc.kill()
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:            # pragma: no cover
            proc.kill()
        raise
    return (proc.returncode,
            out.decode("utf-8", "replace"),
            err.decode("utf-8", "replace"))


def verify_runtime(exe: Path, timeout: int = 240,
                   offscreen: bool = False) -> None:
    print("\n══════ R 段：真跑 exe（下载者能不能用上全部能力） ══════")
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                    "clientInfo": {"name": "verify", "version": "0"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "rx_latest_rounds", "arguments": {"limit": 2}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "rx_diagnose", "arguments": {"limit": 3}}},
        {"jsonrpc": "2.0", "id": 5, "method": "no/such/method"},
    ]
    try:
        code, out, err = _mcp_session(exe, requests, timeout=timeout,
                                      offscreen=offscreen)
    except subprocess.TimeoutExpired:
        check("[R1] exe --mcp-serve 能起并握手", False,
              f"{timeout}s 超时 —— 它把 --mcp-serve 当普通启动、开了 GUI 在等事件循环")
        return
    except OSError as exc:
        check("[R1] exe --mcp-serve 能起并握手", False, f"{exc}")
        return

    lines = [ln for ln in out.splitlines() if ln.strip()]
    check("[R1] exe --mcp-serve 正常退出（返回码 0）",
          code == 0, f"返回码 {code}；stderr 尾部={err.strip()[-300:]!r}")
    check("[R1b] stdout 有响应（不是空管道）",
          bool(lines), f"stdout 空；stderr 尾部={err.strip()[-300:]!r}")
    if not lines:
        return

    replies: dict = {}
    parsed_all = True
    has_cr = False
    for ln in lines:
        if "\r" in ln:
            has_cr = True
        try:
            msg = json.loads(ln)
        except json.JSONDecodeError:
            parsed_all = False
            continue
        if isinstance(msg, dict) and msg.get("id") is not None:
            replies[msg["id"]] = msg

    check("[R6] stdout 每行都是合法 JSON（协议通道没被污染）", parsed_all,
          f"有不可解析的行；前 3 行={lines[:3]!r}")
    check("[R6b] stdout 里没有 \\r（客户端会因行尾多字符解析失败）", not has_cr,
          "发现 \\r —— newline 没设成 '\\n'")

    init = (replies.get(1) or {}).get("result") or {}
    check("[R1c] initialize 回了 serverInfo=serial-assistant",
          (init.get("serverInfo") or {}).get("name") == "serial-assistant",
          f"实际 {init.get('serverInfo')!r}")
    check("[R1d] initialize 回了 protocolVersion",
          bool(init.get("protocolVersion")), f"{init.get('protocolVersion')!r}")

    tools = ((replies.get(2) or {}).get("result") or {}).get("tools") or []
    check("[R2] tools/list 正好 32 个工具", len(tools) == 32,
          f"实际 {len(tools)} 个 —— 少了说明 spec 的 hiddenimports 漏了能力")
    listed = {t.get("name") for t in tools if isinstance(t, dict)}
    check("[R3] 4 个 rx_* 新能力都在协议层出现",
          all(n in listed for n in _NEW_CAPS),
          f"缺 {sorted(set(_NEW_CAPS) - listed)}")

    call3 = (replies.get(3) or {}).get("result") or {}
    check("[R4a] tools/call rx_latest_rounds 没报错",
          call3.get("isError") is False, f"isError={call3.get('isError')!r}")
    data = {}
    try:
        data = json.loads((call3.get("content") or [{}])[0].get("text") or "{}")
    except (json.JSONDecodeError, IndexError, AttributeError):
        data = {}
    total = data.get("total_frames")
    # ⛔ 0 帧不算失败（这台机器可能没存过数据）；None 才是失败 ——
    #    那说明 app_log.init() 没生效，rx_store 路径解析返回 None，count() 静默 0。
    check("[R4b] rx_latest_rounds 读到真实帧数（total_frames 是 int）",
          isinstance(total, int), f"total_frames={total!r}（None=路径解析失败）")
    check("[R4c] rx_latest_rounds 返回 rounds 数组", isinstance(data.get("rounds"), list),
          f"rounds={type(data.get('rounds')).__name__}")
    if data.get("rounds"):
        r0 = data["rounds"][0]
        check("[R4d] 每轮带 ts/modules/raw 三件套",
              all(k in r0 for k in ("ts", "modules", "raw")),
              f"实际 keys={sorted(r0)}")
    else:
        print("      （本机无数据，[R4d] 跳过）")

    call4 = (replies.get(4) or {}).get("result") or {}
    diag = {}
    try:
        diag = json.loads((call4.get("content") or [{}])[0].get("text") or "{}")
    except (json.JSONDecodeError, IndexError, AttributeError):
        diag = {}
    check("[R5a] rx_diagnose 返回阈值表（判读口径与界面同源）",
          bool(diag.get("thresholds")), f"thresholds={diag.get('thresholds')!r}")
    stats = diag.get("cell_stats") or {}
    check("[R5b] rx_diagnose 返回电芯统计（AI 能自己判读电压分布）",
          isinstance(stats.get("count"), int), f"cell_stats={stats!r}")

    check("[R7] 未知方法返回 -32601",
          ((replies.get(5) or {}).get("error") or {}).get("code") == -32601,
          f"实际 {replies.get(5)!r}")


# ------------------------------------------------------------- V 段辅助
def _exec_pyz(mods: dict[str, types.CodeType], name: str):
    """执行 PYZ 里的模块；失败返回 None（并在本地打印原因，不抛）。"""
    if name not in mods:
        return None
    existing = sys.modules.get(name)
    if existing is not None and str(getattr(existing, "__file__", "")).startswith("<pyz>"):
        return existing            # 前面某条断言已经执行过它，复用同一个实例
    try:
        return exec_code_module(mods[name], name)
    except Exception as exc:                           # noqa: BLE001
        sys.modules.pop(name, None)                    # 别留半初始化的模块给后面 import
        print(f"      ⛔ 执行 PYZ 模块 {name} 失败：{exc!r}")
        return None


def _prepare_stdio_without_stdin(cli_io_mod) -> object:
    """在 ``sys.stdin=None``、stdout 是一条可用管道（BytesIO 包成 TextIOWrapper）
    的环境下真调一次 ``cli_io.prepare_stdio()``，返回它的返回值。

    ⛔ 为什么自己造 stdout：本脚本被 ``> log.txt`` 重定向时 stdout 可能不是
      TextIOWrapper（甚至 None），那时连「stdout 可用」这个前提都不成立。
      固定用 BytesIO + TextIOWrapper 模拟 F1 的真实场景：**只重定向输出、不给 stdin**。
    """
    buf = io.BytesIO()
    wrap = io.TextIOWrapper(buf, encoding="utf-8", newline="")
    old_out, old_in = sys.stdout, sys.stdin
    try:
        sys.stdout = wrap
        sys.stdin = None
        return cli_io_mod.prepare_stdio()
    finally:
        sys.stdout, sys.stdin = old_out, old_in
        try:
            wrap.detach()
        except Exception:                              # noqa: BLE001
            buf.close()                                # 已 detach 时关底层缓冲，不影响判据


def _find_code(root: types.CodeType | None, name: str):
    """在 code 对象树里按 ``co_name`` 找函数/方法代码（类体也在 co_consts 里）。"""
    if root is None:
        return None
    if root.co_name == name:
        return root
    for const in root.co_consts:
        if isinstance(const, types.CodeType):
            hit = _find_code(const, name)
            if hit is not None:
                return hit
    return None


# ------------------------------------------------------------- V 段主体
def verify_v31(mods: dict[str, types.CodeType]) -> None:
    """V3.1 专属判据（V1~V7）。旧包上必然全挂，见各条 detail。"""
    print("\n══════ V 段：V3.1 命令行 CLI + 动作层（本轮新增） ══════")

    # ---- V1：六个新模块在 PYZ 里 -------------------------------------
    print("\n  -- V1 六个新模块是否真的打进包里 --")
    for name in _NEW_MODULES:
        check(f"[V1] PYZ 含模块 {name}", name in mods,
              "不在包里 → V3.1 的 CLI/动作层整块缺失（旧包 v3.0 就是没有）")

    # 真执行（顺序有依赖：cli 会 import action_api→capability_api/cli_io/cli_link）
    objs = {n: _exec_pyz(mods, n) for n in
            ("cli_io", "cli_link", "version", "capability_api", "action_api", "cli")}

    # ---- V2：stdin 缺失不阻断（F1 修复不可回退） ----------------------
    cio = objs.get("cli_io")
    if cio is None:
        check("[V2] stdin 缺失时 prepare_stdio() 返回空串", False,
              "cli_io 没取到/执行失败，判据不成立")
    else:
        try:
            got = _prepare_stdio_without_stdin(cio)
        except Exception as exc:                       # noqa: BLE001
            got = f"<抛异常 {exc!r}>"
        check("[V2] stdin=None、stdout 可用时 prepare_stdio() 返回空串（F1 修复）",
              got == "",
              f"实际返回 {got!r} —— 非空 = 又把「只重定向输出」判成退出码 3")

    # ---- V3：动作表 8 项、全 mutating、channel=gui --------------------
    aapi = objs.get("action_api")
    acts: list | None = None
    if aapi is None:
        check("[V3a] action_api.list_actions() 恰好 8 项", False,
              "action_api 没执行起来 → 动作层缺失")
    else:
        try:
            acts = aapi.list_actions()
        except Exception as exc:                       # noqa: BLE001
            check("[V3a] action_api.list_actions() 恰好 8 项", False,
                  f"调用抛异常 {exc!r}")
    if acts is None:
        acts = []
        for nm in ("[V3b] 8 个动作 mutating 全为 True",
                   "[V3c] 8 个动作 channel 全为 gui",
                   "[V3d] 动作名集合与约定一致"):
            check(nm, False, "list_actions() 不可用")
    else:
        check("[V3a] action_api.list_actions() 恰好 8 项",
              len(acts) == _ACT_COUNT, f"实际 {len(acts)} 项")
        check("[V3b] 8 个动作 mutating 全为 True",
              bool(acts) and all(a.get("mutating") is True for a in acts),
              f"实际 {[a.get('mutating') for a in acts]}")
        check("[V3c] 8 个动作 channel 全为 gui",
              bool(acts) and all(a.get("channel") == "gui" for a in acts),
              f"实际 {sorted({a.get('channel') for a in acts})}")
        got_names = {a.get("name") for a in acts}
        check("[V3d] 动作名集合 == 约定的 8 个",
              got_names == _ACTION_NAMES,
              f"多 {sorted(got_names - _ACTION_NAMES)} 缺 {sorted(_ACTION_NAMES - got_names)}")

    # ---- V4：写动作与只读能力严格互斥 --------------------------------
    capi = objs.get("capability_api")
    tools: list | None = None
    if capi is None:
        check("[V4a] capability_api.list_tools() 恰好 32 项", False,
              "capability_api 没执行起来")
    else:
        try:
            tools = capi.list_tools()
        except Exception as exc:                       # noqa: BLE001
            check("[V4a] capability_api.list_tools() 恰好 32 项", False,
                  f"调用抛异常 {exc!r}")
    if tools is None:
        tools = []
        check("[V4b] 32 项能力 mutating 全为 False", False, "list_tools() 不可用")
        check("[V4c] 动作名与能力名交集为空", False, "list_tools() 不可用")
    else:
        check("[V4a] capability_api.list_tools() 恰好 32 项",
              len(tools) == _CAP_COUNT, f"实际 {len(tools)} 项")
        check("[V4b] 32 项能力 mutating 全为 False",
              bool(tools) and all(t.get("mutating") is False for t in tools),
              f"实际 {sorted({t.get('mutating') for t in tools})}")
        inter = {a.get("name") for a in acts} & {t.get("name") for t in tools}
        check("[V4c] 动作名与能力名交集为空（读写分家）",
              not inter, f"重叠 {sorted(inter)} —— 同一名字既是只读又是写，违反红线")

    # ---- V5：cli._dispatch 真跑两跳（act list / port list） -----------
    clim = objs.get("cli")
    if clim is None:
        for nm in ("[V5a] cli act list 返回 0",
                   "[V5b] act list 写出合法 envelope（schema/ok/8 项）",
                   "[V5c] cli port list 返回 0"):
            check(nm, False, "cli 模块没执行起来 → 命令树缺失")
    else:
        sink = io.StringIO()
        try:
            rc = clim._dispatch(["act", "list"], sink)
        except Exception as exc:                       # noqa: BLE001
            rc, sink = f"<抛异常 {exc!r}>", io.StringIO()
        check("[V5a] cli act list 返回 0", rc == 0, f"实际返回 {rc!r}")
        env = None
        raw = sink.getvalue().strip()
        try:
            env = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            env = None
        ok_env = (isinstance(env, dict)
                  and env.get("schema") == "serialassistant.cli/2"
                  and env.get("ok") is True
                  and isinstance(env.get("data"), list)
                  and len(env["data"]) == _ACT_COUNT)
        check("[V5b] act list 写出合法 envelope（schema/ok/8 项）", ok_env,
              f"raw 前 120 字={raw[:120]!r}")
        sink2 = io.StringIO()
        try:
            rc2 = clim._dispatch(["port", "list"], sink2)
        except Exception as exc:                       # noqa: BLE001
            rc2 = f"<抛异常 {exc!r}>"
        check("[V5c] cli port list 返回 0（只读例外不进 act 注册表）",
              rc2 == 0, f"实际返回 {rc2!r}")

    # ---- V6：_apply_custom_changes 的 theme_mode 守卫 ----------------
    mco = _find_code(mods.get("main_window"), "_apply_custom_changes")
    if mco is None:
        check("[V6] _apply_custom_changes 里 setValue('theme_mode') 在 None 守卫内",
              False, "main_window 里找不到该方法（旧包 v3.0 就没有它）")
    else:
        ins = list(dis.get_instructions(mco))
        loads = [i.offset for i in ins
                 if i.opname == "LOAD_CONST" and i.argval == "theme_mode"]
        guards = []
        for i in ins:
            if "POP_JUMP" in i.opname and "NONE" in i.opname:
                target = i.argval if isinstance(i.argval, int) else None
                if target is not None:
                    guards.append((i.offset, i.opname, target))
        guarded = [(g_off, g_name, tgt) for (g_off, g_name, tgt) in guards
                   if any(g_off < b < tgt for b in loads)]
        check("[V6] _apply_custom_changes 里 setValue('theme_mode') 在 None 守卫内",
              bool(guarded) and bool(loads),
              f"常量偏移 {loads}、None 跳转 {guards} —— 找不到「守卫跳过该常量」"
              "的组合 = CLI 改设置又会污染主题")

    # ---- V7：动作退出码常量 --------------------------------------
    if clim is None:
        check("[V7] cli.EXIT_REFUSED==5 / EXIT_TIMEOUT==6", False,
              "cli 模块没执行起来")
    else:
        r5 = getattr(clim, "EXIT_REFUSED", None)
        r6 = getattr(clim, "EXIT_TIMEOUT", None)
        check("[V7] cli.EXIT_REFUSED==5 且 EXIT_TIMEOUT==6",
              r5 == 5 and r6 == 6, f"实际 {r5!r}/{r6!r}")


# ------------------------------------------------------------- E 段：字节
def verify_exe(exe: Path, want: str) -> None:
    print("\n══════ E 段：exe 字节层面 ══════")
    sha = sha256_of(exe)
    print(f"    size={exe.stat().st_size:,}  sha256={sha}")
    check("[E0a] SHA 不是上一版的包", sha[:8] not in _STALE,
          f"这就是旧包（{sha[:8]}），验错了包")
    if want:
        check("[E0b] SHA 前 16 位 == 命令行期望值", sha[:16] == want,
              f"实际 {sha[:16]} / 期望 {want}")
    else:
        print("      （未传期望 SHA，[E0b] 跳过）")

    raw = exe.read_bytes()
    print("\n  -- E1~E4 numpy 二进制配对（od205 瘦身成果不能被破坏） --")
    check("[E1] OpenBLAS DLL 在包内", b"libscipy_openblas64_" in raw,
          "找不到 libscipy_openblas64_")
    check("[E2] msvcp140 在包内", b"msvcp140-" in raw, "找不到 msvcp140-")
    check("[E3] _multiarray_umath 在包内", b"_multiarray_umath" in raw,
          "找不到 _multiarray_umath")
    check("[E4] _multiarray_tests 仍被剔除", b"_multiarray_tests" not in raw,
          "又混回来了，spec 的 _NUMPY_DROP_BIN_PREFIXES 失效")

    print("\n  -- E5~E8 归档完整性 --")
    keys = [k.replace("\\", "/") for k in archive_keys(exe)]
    check("[E5] 9 工具硬件服务源码仍在归档里",
          any(k.endswith("mcp/serial_assistant_mcp.py") for k in keys),
          f"找不到 mcp/serial_assistant_mcp.py；共 {len(keys)} 条目")

    mods = load_pyz(exe, (*_MODULES, "capability_api", "mcp_stdio",
                         "updater", "version", *_NEW_MODULES))
    check("[E6] 主程序 8 个关键模块都在 PYZ",
          all(m in mods for m in _MODULES),
          f"缺 {sorted(set(_MODULES) - set(mods))}")
    # od206 判的是「这两个**不在**」，od209 起必须「在」；本版沿用。
    check("[E7a] capability_api 在 PYZ 里（CLI/MCP 的能力层）",
          "capability_api" in mods, "不在 → 下载者拿不到 32 个能力")
    check("[E7b] mcp_stdio 在 PYZ 里（--mcp-serve 的实现）",
          "mcp_stdio" in mods, "不在 → exe 没有 --mcp-serve 分支")

    # ⛔ E8 取值来源改成**包内**那份 version（验签验的是产物，不是作者工作区）：
    #    od209 从源码树 import version，源码改了 3.1 时它会「假通过」。
    _vver = None
    if "version" in mods:
        try:
            _vver = exec_code_module(mods["version"], "version").VERSION
        except Exception as exc:                       # noqa: BLE001
            _vver = f"<执行失败 {exc!r}>"
    check("[E8] 包内 version.VERSION == '3.1'（V3.1：命令行 CLI + 动作层）",
          _vver == "3.1", f"实际 {_vver!r}（旧包这里是 3.0）")

    # ---- U 段：od209「更新下载不了」的三个修复（原样保留）-------------
    print("\n  -- U1~U7 更新链路三个必死缺陷（od209 修复，本版沿用） --")
    check("[U1] updater 在 PYZ 里（下面几条都靠它）", "updater" in mods)
    upd = None
    if "updater" in mods:
        try:
            upd = exec_code_module(mods["updater"], "updater")
        except Exception as exc:                       # noqa: BLE001
            check("[U1b] PYZ 里的 updater 能被执行成模块", False, repr(exc))
    if upd is not None:
        import inspect as _insp
        # U2：哈希解析必须兼容多行 —— 这就是用户「下载不了」的根因
        _sha = ("db5f019ea2f6a590a8bc8de91f17ed3a238b9ad8133aa856edd477fa6a1904cf")
        for _label, _txt in (
            ("单行", f'VERSION = "3.1"\nLATEST_EXE_SHA256 = "{_sha}"\n'),
            ("多行", f'VERSION = "3.1"\nLATEST_EXE_SHA256 = (\n    "{_sha}"\n)\n'),
        ):
            _got = (upd.parse_version_file(_txt) or {}).get("sha256")
            check(f"[U2] exe 内的解析器认得「{_label}」哈希写法",
                  _got == _sha,
                  f"解析出 {(_got or 'None')[:16]}… —— 多行写法读不到就会"
                  "每条源白下 48MB 后被丢弃")
        # U3：停滞看门狗必须自己续批（否则永久卡死、按钮全禁用）
        check("[U3] _on_stall 掐源后会 _start_batch（不死锁）",
              "_start_batch" in _insp.getsource(upd.UpdateDialog._on_stall),
              "改回去 = 下载卡死，用户只能任务管理器强杀")
        # U4：源链不许回绕
        check("[U4] _start_batch 不再把 _next_idx 清零（源链不回绕）",
              "_next_idx = 0" not in _insp.getsource(
                  upd.UpdateDialog._start_batch),
              "回绕 = 一直重下刚判死的源")
        # U5：续传三件套都在
        _launch = _insp.getsource(upd.UpdateDialog._launch_racer)
        check("[U5a] 下载请求带 Range 头（断点续传）",
              "Range" in _launch, "没有 Range = 每次断流都从 0 重下")
        check("[U5b] _abort_racers 会保存断点",
              "partial" in _insp.getsource(upd.UpdateDialog._abort_racers),
              "不存断点 = 换源时把已下进度扔了")
        check("[U5c] 无校验值时当场止损（不再白下整个包）",
              "_no_checksum" in _insp.getsource(
                  upd.UpdateDialog._on_racer_finished),
              "缺它 = 每条源下完 48MB 才被判废")
        # U6：镜像表里不许有死域名（判据与 selftest 同口径）
        import socket
        _dead = []
        for _p in upd.MIRROR_PREFIXES:
            _h = _p.split("//", 1)[-1].split("/", 1)[0]
            try:
                socket.getaddrinfo(_h, 443, socket.AF_INET)
            except OSError:
                _dead.append(_h)
        check("[U6] 镜像表里没有死域名",
              not _dead, f"以下域名解析不到：{_dead}")
        check("[U6b] 镜像至少 3 条（保住冗余下限）",
              len(upd.MIRROR_PREFIXES) >= 3,
              f"只有 {len(upd.MIRROR_PREFIXES)} 条")

    # U7：version.py 里的哈希必须是**单行**写法。
    #     ⛔ 判据要直接看源文件文本，不能只看"长度是 64"：
    #     存量 od207/od208 客户端的正则是同一行匹配，多行写法它们读不到。
    _vsrc_path = _ROOT / "version.py"
    _vtext = _vsrc_path.read_text(encoding="utf-8")
    _bar = chr(34)          # 用 chr 拼引号，避免本行被格式检查误判
    _prefix = "LATEST_EXE_SHA256 = " + _bar
    _hit = [ln for ln in _vtext.splitlines()
            if ln.startswith("LATEST_EXE_SHA256")]
    _ok7 = bool(_hit) and _hit[0].startswith(_prefix) and _hit[0].endswith(_bar)
    check("[U7] version.py 的哈希是单行写法（存量客户端才读得到）",
          _ok7,
          f"实际写成了：{_hit[0][:40] if _hit else '（没找到）'}…"
          f" —— 单行形如 LATEST_EXE_SHA256 = {_bar}<64位>{_bar}")

    # ---- V 段：本轮新增（旧包上必然全挂）-----------------------------
    verify_v31(mods)


# --------------------------------------------------------- 证伪：旧包
def _segment_of(name: str) -> str:
    """用例名前缀 → 段名（[V...] / [R...] / 其余归 E·U）。"""
    if name.startswith("[V"):
        return "V"
    if name.startswith("[R"):
        return "R"
    return "EU"


def negative() -> int:
    """拿 od206 的包跑一遍 E+U+V 段：V 段应全挂、E/U 段应大部分仍过。"""
    old = _ROOT / "dist_od206" / "SerialAssistant.exe"
    if not old.exists():
        print(f"⛔ 证伪对照需要 {old}（od206 的产物，v3.0 无 CLI/动作层），它不在了")
        return 2
    print(f"═══ 证伪对照：拿 v3.0 的 dist_od206 跑本脚本的 E+U+V 段 ═══\n    {old}")
    print("    （od206 里没有 cli/action_api/... 六个模块，也没 _apply_custom_changes）")
    before = len(_RESULTS)
    verify_exe(old, "")

    got = _RESULTS[before:]
    v_items = [x for x in got if _segment_of(x[0]) == "V"]
    o_items = [x for x in got if _segment_of(x[0]) != "V"]
    v_fail = [x for x in v_items if not x[1]]
    o_pass = [x for x in o_items if x[1]]
    print("\n" + "═" * 60)
    print(f"  旧包 V 段：{len(v_items) - len(v_fail)}/{len(v_items)} 通过"
          f"（失败 {len(v_fail)} 条）")
    print(f"  旧包原有 E·U 段：{len(o_pass)}/{len(o_items)} 通过")
    for name, _ok, detail in v_fail:
        print(f"    · 挂 {name}  {detail}")
    ok = bool(v_items) and len(v_fail) == len(v_items)
    print("  证伪判定："
          + ("✓ 成立 —— 旧包上 V 段全挂，说明判据针对的是 V3.1 新增内容，不是恒真"
             if ok else
             "✗ 不成立 —— 旧包上竟有 V 段通过，有断言是恒真的"))
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    if "--negative" in argv:
        return negative()
    rest = [a for a in argv[1:] if not a.startswith("--")]
    exe = Path(rest[0]) if rest else (_ROOT / "发布" / "SerialAssistant.exe")
    want = rest[1] if len(rest) > 1 else ""
    print(f"验签目标：{exe}")
    verify_exe(exe, want)
    verify_runtime(exe)

    print("\n" + "═" * 60)
    print(f"{len(_PASS)}/{_TOTAL} 通过")
    if _FAILED:
        print(f"失败 {len(_FAILED)} 条：")
        for item in _FAILED:
            print(f"  · {item}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
