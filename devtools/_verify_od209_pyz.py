# -*- coding: utf-8 -*-
r"""od209 验签：**更新能下载下来 + 下载 exe 即拥有全部 32 个 MCP 只读能力**。

本轮（od209，2026-12-03）主题是「用户报『更新下载不了』」，根因三条：
  ① version.py 的哈希被写成**多行括号**，而解析器只认单行 → 静默返回 None →
     下载侧拿不到校验值 → **每条源都要下完整个 48MB 才被判废**；
  ② `_on_stall` 掐掉源后**没有 `_start_batch`** → 下载永久卡死、三个按钮全禁用，
     用户只能任务管理器强杀；
  ③ `_start_batch` 在源链尾部把 `_next_idx` 清零 → 回绕重下刚判死的源。
本版三项全修，并新增**跨源断点续传**（换镜像从断点接着下，不重来）。

⚠️ 本轮的产物边界（和 od206 正相反，别沿用旧判据）
-----------------------------------------------------
od206 的判据是「``capability_api`` **不**进 exe 是架构事实」。本轮把它推翻了 ——
用户原话：

    没有修改exe的话那下载exe能不能用到这个MCP的全部功能呢。

答案是**不能**，而且有两层缺口，都实测过：

  ① ``capability_api.py`` 根本不在包里（od206 的 PYZ 414 个模块里没有它）；
  ② 就算把源码发给用户也没用 —— ``capability_api`` 的 P1 能力要 import
     ``rx_store``，而 ``rx_store`` → ``customization`` → ``PySide6.QtCore``。
     在没有 PySide6 的 MCP venv 里实测：
         Unavailable: 导入 rx_store 失败 ModuleNotFoundError: No module named 'PySide6'

所以本轮改成 **exe 自己当 MCP 宿主**：``SerialAssistant.exe --mcp-serve``
以 stdio 直接跑 ``mcp_stdio.py``。exe 里 PySide6 + 全部产品模块都齐，
用户把 exe 路径 + ``--mcp-serve`` 填进客户端就能用，**不需要 Python、不需要 pip**。

据此本脚本的主判据是**运行时**的，不是静态字符串：

  R 段（真跑 exe，最重要的一段）
    R1     ``SerialAssistant.exe --mcp-serve`` 能起、能握手（initialize）
    R2     ``tools/list`` 正好 32 个（少一个都说明 hiddenimports 漏了）
    R3     4 个新能力（rx_*）在协议层真的出现
    R4     ``tools/call rx_latest_rounds`` **读到真实数据**（total_frames 是 int）
           ⛔ 这是本轮的核心：AI 能不能真看到用户收到的串口内容
    R5     ``tools/call rx_diagnose`` 返回 cell_stats 与阈值（判读能力可用）
    R6     stdout 是**纯 JSON-RPC**（每行都能 json.loads，且不含 \r）
           ⛔ 这是 windowed exe 最典型的翻车点：任何一个模块级 print 都会毁掉协议
    R7     未知方法回 -32601（错误处理没吞请求）

  E 段（字节层面）
    E0     SHA 不是 od206 的包 / 等于命令行期望值
    E1~E4  numpy 二进制配对没被本轮破坏（od205 的瘦身成果）
    E5     9 工具硬件服务源码仍在归档（mcp_bridge 的交付依赖）
    E6     主程序 8 个关键模块仍在 PYZ
    E7     ``capability_api`` 与 ``mcp_stdio`` **现在在 PYZ 里**（本轮反转）
    E8     ``version.VERSION == "3.0"``（用户定案不另立版本号）

⛔ 证伪对照（必须做，否则断言可能恒真）：
   拿 ``dist_od206/SerialAssistant.exe`` 跑 → R 段应**全部挂掉**
   （它没有 --mcp-serve 分支，会把参数当普通启动、开出一个 GUI 然后超时），
   而 E1~E6 应仍通过。这就证明 R 段真的在测本轮新增的东西。

用法：
    .venv\Scripts\python.exe devtools\_verify_od209_pyz.py [exe] [SHA前16]
    .venv\Scripts\python.exe devtools\_verify_od209_pyz.py --negative
"""
from __future__ import annotations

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

_MODULES = ("main_window", "ui_settings", "ui_monitor", "soc_ekf",
            "soc_display", "splash_motion", "dlc_host", "customization")

# 上一版 SHA 前缀（od206 = 能力缺口版；od207/od208 = 同一轮的中间构建，
# 前者对话框 1367px 切按钮、后者带"多行哈希读不到"的更新缺陷，均已作废）。
# 用作"避免拿陈旧包误验"。
_STALE = {"9ff7a9ed", "d107261c", "db5f019e"}

_NEW_CAPS = ("rx_latest_rounds", "rx_round_detail", "rx_range", "rx_diagnose")


def check(name: str, ok: bool, detail: str = "") -> None:
    global _TOTAL
    _TOTAL += 1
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
    tmp = _ROOT / "_check" / "_od209.pyz"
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
       stdout 才有效。实测 dist_od206 的 --mcp-payload 在管道下能正常输出
       59 字节，说明这条路可行。

    ⛔ ``offscreen`` 只给证伪对照用：拿旧包跑时它不认识 --mcp-serve，会把
       参数当普通启动、开一个真窗口挂在事件循环里。加 QT_QPA_PLATFORM=offscreen
       后那个窗口画在离屏上，用户桌面上**不会闪出任何东西**，跑完 timeout
       杀掉即可 —— 否则验签会在用户机器上弹一个程序窗口，非常讨嫌。
       （新包的 --mcp-serve 在 Qt 初始化之前就 return 了，这个环境变量对它无效。）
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
        #    实测：第一次跑证伪对照时卡了 4 分钟，桌面上留下一个 od206 的进程。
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

    print("\n  -- E5~E8 归档完整性（本轮的反转点） --")
    keys = [k.replace("\\", "/") for k in archive_keys(exe)]
    check("[E5] 9 工具硬件服务源码仍在归档里", 
          any(k.endswith("mcp/serial_assistant_mcp.py") for k in keys),
          f"找不到 mcp/serial_assistant_mcp.py；共 {len(keys)} 条目")

    mods = load_pyz(exe, (*_MODULES, "capability_api", "mcp_stdio",
                         "updater", "version"))
    check("[E6] 主程序 8 个关键模块都在 PYZ",
          all(m in mods for m in _MODULES),
          f"缺 {sorted(set(_MODULES) - set(mods))}")
    # ⛔⛔ 本轮核心反转：od206 判的是「这两个**不在**」，现在必须「在」。
    #    不在 = 下载的 exe 里没有能力服务，R 段会全挂。
    check("[E7a] capability_api 现在在 PYZ 里（od206 时它还不在）",
          "capability_api" in mods, "不在 → 下载者拿不到 32 个能力")
    check("[E7b] mcp_stdio 现在在 PYZ 里（--mcp-serve 的实现）",
          "mcp_stdio" in mods, "不在 → exe 没有 --mcp-serve 分支")

    import version as _v
    check("[E8] version.VERSION == '3.0'（用户定案不另立版本号）",
          _v.VERSION == "3.0", f"实际 {_v.VERSION!r}")

    # ---- U 段：本轮「更新下载不了」的三个修复（2026-12-03）----------------
    # ⛔⛔ 这一段是本轮唯一的交付凭证。三个缺陷都能在**源码层**复现，但用户
    #      碰到的是打包后的 exe，所以判据必须从 PYZ 里取真正跑的那份代码。
    print("\n  -- U1~U5 更新链路三个必死缺陷（od209 修复） --")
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
            ("单行", f'VERSION = "3.0"\nLATEST_EXE_SHA256 = "{_sha}"\n'),
            ("多行", f'VERSION = "3.0"\nLATEST_EXE_SHA256 = (\n    "{_sha}"\n)\n'),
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
    #     存量 od207/od208 客户端的正则是同一行匹配，多行写法它们读不到 →
    #     那批用户就永远升不上来。这是「向后兼容」的硬约束。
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


# --------------------------------------------------------- 证伪：旧包
def negative() -> int:
    """拿 od206 的包跑一遍：R 段应全挂、E 段应仍过（证明两段解耦）。"""
    old = _ROOT / "dist_od206" / "SerialAssistant.exe"
    if not old.exists():
        print(f"⛔ 证伪对照需要 {old}（od206 的产物），它不在了")
        return 2
    print(f"═══ 证伪对照：拿上一版 od206 跑本脚本的 R 段 ═══\n    {old}")
    print("    （用离屏平台跑，旧包开的窗口不会闪到桌面；60s 超时即判失败）")
    verify_runtime(old, timeout=60, offscreen=True)
    r_failed = len(_FAILED)
    print(f"\n  R 段判定：{r_failed} 条挂掉 "
          f"（{'✓ 证伪成立 —— 旧包确实没有 --mcp-serve' if r_failed else '✗ 恒真！断言是假的'}）")
    return 0 if r_failed else 1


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
