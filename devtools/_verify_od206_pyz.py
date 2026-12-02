r"""od206 字节码验签：**MCP 读接收内容**（第 27 次任务）。

⚠️ 先看清本轮的"产物边界"，否则判据会写成恒真
------------------------------------------------
本轮唯一的产品改动是给 ``capability_api.py`` 加 4 个**只读**能力，让接进来的
AI 能直接读串口收到的原文并判读问题：

    rx_latest_rounds  最近 N 轮原文（新→旧，同轮按 ts 去重）
    rx_round_detail   某一轮的结构化 cells_mv / temps_c + 整块原文
    rx_range          按时间范围读（升序）
    rx_diagnose       电压/温度越界、断线、BMS 错误 + 电芯统计

⛔⛔ **``capability_api.py`` 不进 exe，这是架构事实、不是漏包**：
   它只被 ``mcp/serial_assistant_capabilities.py`` 使用，而那个服务跑在
   独立 MCP venv（需要 ``mcp`` SDK，exe 里没有这个依赖，打进去也跑不起来）。
   od205 的包（SHA 57d566f8...）同样不含它 —— 拿它跑本脚本的 E 段应全过。
   所以**本轮改动对 exe 的功能影响接近于零**（体积只差 350 B），
   exe 这层能验的只有"没被误伤"。

据此本脚本分两段判据：

  E 段（exe 字节层面）—— 证明这版构建没被误伤、且仍是本轮的 HEAD
    E1~E4  numpy 二进制配对（od205 的瘦身成果不能被本轮破坏）
    E5     9 工具硬件服务源码仍在归档里（``mcp_bridge`` 的交付依赖它）
    E6     主程序关键模块仍在 PYZ（抽查 8 个，防 spec 改动漏收）
    E7     ``version.VERSION == "3.0"``（用户定案不另立 3.1）
    E8     od205 删掉的符号**仍然不在**（防本轮把死代码/死依赖又加回去）

  S 段（源码层面，本轮真正的改动）—— 证明能力确实加对了
    S1~S4  4 个能力都注册了（逐个查名字）
    S5     能力总数 32（28 + 4，防"覆盖"而非"新增"）
    S6     ``app_log.init()`` —— 缺了它 rx_store 路径解析返回 None →
           ``count()`` 恒 0，**不抛异常**；AI 会被告知"你没有数据"
    S7     ``total_frames`` + ``_rx_open_all`` —— 0 帧与"筛选没命中"的唯一区分
    S8     BMS 双正则拆分 —— ``BMS OK`` 是正常报文，只有 ``BMS Error`` 才错
    S9     量程门 ``_RX_CELL_SANE_MV`` + ``outlier_cells`` ——
           开机日志 ``115200 8N1`` 会被解析成电芯读数
    S10    旧能力抽查 5 个仍在（是"增"不是"替换"）

⛔ 证伪对照（必须做，否则断言可能是恒真）：
   1) ``git show HEAD~1:capability_api.py`` 临时替换 → **S1~S9 应精确挂掉**，
      E 段应全过（旧源码配新 exe，exe 段本就不该受影响）。
   2) 拿 ``dist_od205/SerialAssistant.exe`` 跑 E 段 → 应全过（证明 E 段不是
      靠"新旧包差异"混过去的），只有 [E0b] 期望 SHA 那条会挂。

用法：
    .venv\Scripts\python.exe devtools\_verify_od206_pyz.py [exe] [SHA前16]
    .venv\Scripts\python.exe devtools\_verify_od206_pyz.py --negative
"""
from __future__ import annotations

import re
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

# exe 的 PYZ 里必须有这些模块（抽查，防 spec 误删 hiddenimports 或入口漂移）。
# ⚠️ capability_api / rx_store / app_log **不在**这里 —— 它们不进 exe（见顶部）。
_MODULES = ("main_window", "ui_settings", "ui_monitor", "soc_ekf",
            "soc_display", "splash_motion", "dlc_host", "customization")

# 上一版（od205）SHA 前缀，用于避免拿陈旧包误验
_STALE = {"57d566f8"}

# 本轮新增的 4 个能力
_NEW_CAPS = ("rx_latest_rounds", "rx_round_detail", "rx_range", "rx_diagnose")

# 旧能力抽查（S10：确认是"增"不是"替换"）。取自真实注册表，别猜名字。
_OLD_CAPS = ("rx_store_info", "rx_history_labels", "rx_export_session",
             "soc_ekf4_step", "version_info")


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


def load_pyz(exe: Path) -> dict[str, types.CodeType]:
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
    tmp = _ROOT / "_check" / "_od206.pyz"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_bytes(data)
    try:
        zr = ZlibArchiveReader(str(tmp))
        out: dict[str, types.CodeType] = {}
        for name in _MODULES:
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


def names(code: types.CodeType) -> set[str]:
    out: set[str] = set()

    def walk(c: types.CodeType) -> None:
        out.update(c.co_names)
        out.update(c.co_varnames)
        out.update(c.co_freevars)
        out.update(c.co_cellvars)
        for const in c.co_consts:
            if isinstance(const, types.CodeType):
                walk(const)

    walk(code)
    return out


def all_text(code: types.CodeType) -> str:
    parts: list[str] = []

    def walk(c: types.CodeType) -> None:
        for const in c.co_consts:
            if isinstance(const, str):
                parts.append(const)
            elif isinstance(const, types.CodeType):
                walk(const)

    walk(code)
    return "\n".join(parts)


def archive_keys(exe: Path) -> list[str]:
    from PyInstaller.archive.readers import CArchiveReader

    car = CArchiveReader(str(exe))
    return [str(k) for k in (car.toc.keys() if isinstance(car.toc, dict)
                             else [it[0] for it in car.toc])]


# --------------------------------------------------------------- E 段：exe
def verify_exe(exe: Path, want: str) -> None:
    print("\n══════ E 段：exe 字节层面（这一版构建没被误伤） ══════")
    sha = sha256_of(exe)
    print(f"    size={exe.stat().st_size:,}  sha256={sha}")
    check("[E0a] SHA 不是上一版 od205 的包",
          sha[:8] not in _STALE, f"这就是 od205（{sha[:8]}），验错了包")
    if want:
        check("[E0b] SHA 前 16 位 == 命令行期望值",
              sha[:16] == want, f"实际 {sha[:16]} / 期望 {want}")
    else:
        print("      （未传期望 SHA，[E0b] 跳过）")

    raw = exe.read_bytes()
    print("\n  -- E1~E4 numpy 二进制配对（od205 瘦身成果） --")
    check("[E1] OpenBLAS DLL 在包内（_multiarray_umath 硬依赖，缺了必崩）",
          b"libscipy_openblas64_" in raw, "找不到 libscipy_openblas64_")
    check("[E2] msvcp140 在包内（随 OpenBLAS 必需）",
          b"msvcp140-" in raw, "找不到 msvcp140-")
    check("[E3] _multiarray_umath 在包内", b"_multiarray_umath" in raw,
          "找不到 _multiarray_umath")
    check("[E4] _multiarray_tests 仍被剔除", b"_multiarray_tests" not in raw,
          "又混回来了，spec 的 _NUMPY_DROP_BIN_PREFIXES 失效")

    print("\n  -- E5~E7 归档完整性 --")
    keys = archive_keys(exe)
    norm = [k.replace("\\", "/") for k in keys]
    check("[E5] 9 工具硬件服务源码在归档里（mcp_bridge 的交付依赖）",
          any(k.endswith("mcp/serial_assistant_mcp.py") for k in norm),
          f"归档里找不到 mcp/serial_assistant_mcp.py；共 {len(keys)} 条目")

    mods = load_pyz(exe)
    check("[E6] 8 个主程序关键模块都在 PYZ",
          len(mods) == len(_MODULES),
          f"缺 {sorted(set(_MODULES) - set(mods))}")

    check("[E7a] version.py 的 VERSION == '3.0'",
          (lambda: __import__("version").VERSION)() == "3.0",
          f"实际 {(lambda: __import__('version').VERSION)()}")
    check("[E7b] LATEST_EXE_SHA256 已写回本版真实哈希（不是空串）",
          len(__import__("version").LATEST_EXE_SHA256) == 64,
          "是空串或长度不对，客户端更新会明确报错")

    print("\n  -- E8 od205 删掉的符号仍然不在（防死代码回潮） --")
    nm = {k: names(v) for k, v in mods.items()}
    tx = {k: all_text(v) for k, v in mods.items()}
    check("[E8a] ui_settings._MODULE_ROW_RIGHT_PAD 仍不在",
          "_MODULE_ROW_RIGHT_PAD" not in nm["ui_settings"]
          and "_MODULE_ROW_RIGHT_PAD" not in tx["ui_settings"], "死符号回来了")
    check("[E8b] ui_monitor.MonitorChart.set_meta 仍不在",
          "set_meta" not in nm["ui_monitor"], "死符号回来了")
    check("[E8c] od204 行数提示 5 处同步没被误伤",
          all(k in nm["ui_settings"] for k in
              ("_sync_vehicle_rows_impl", "_veh_flush_pending", "_veh_start",
               "_sync_row_hint_widgets")),
          "od204/od203 的关键函数不见了")


# ------------------------------------------------------------- S 段：源码
def verify_source() -> None:
    print("\n══════ S 段：源码层面（本轮真正改的东西） ══════")
    src_path = _ROOT / "capability_api.py"
    if not src_path.exists():
        check("[S0] capability_api.py 存在", False, "文件不见了")
        return
    src = src_path.read_text(encoding="utf-8")

    print("\n  -- S1~S5 新能力注册 --")
    for i, cap in enumerate(_NEW_CAPS, start=1):
        # 注册形式：_register("rx_latest_rounds", "说明…", {...}, _t_xxx, "PySide6")
        hit = re.search(rf'_register\(\s*"{cap}"', src) is not None
        check(f"[S{i}] {cap} 已注册", hit, f"找不到 _register(\"{cap}\"")
    total = len(re.findall(r'^_register\(', src, re.M))
    check("[S5] 能力总数 == 32（28 + 4，是新增不是替换）",
          total == 32, f"实际 {total} 个 _register 调用")

    print("\n  -- S6 app_log.init()：缺了它 AI 永远读到 0 帧且不报错 --")
    check("[S6a] _rx_open_all 这个统一开库入口在",
          "def _rx_open_all(" in src, "开库入口不见了")
    open_block = src.split("def _rx_open_all(", 1)[-1].split("\ndef ", 1)[0]
    check("[S6b] _rx_open_all 里调了 app_log.init()",
          "app_log" in open_block and ".init()" in open_block,
          "没调 init() → vehicle_db_path() 返回 None → count() 恒 0")
    check("[S6c] 有 _module(\"app_log\") 的延迟取模块写法",
          '_module("app_log")' in src, "app_log 的取法变了，确认是否还 init")

    print("\n  -- S7 total_frames / 0 帧可识别 --")
    check("[S7a] 返回体带 total_frames 字段",
          '"total_frames"' in src, "少了它，AI 分不清『没数据』和『筛选没命中』")

    print("\n  -- S8 BMS：BMS OK 是正常报文，只有 BMS Error 才错 --")
    check("[S8a] _RX_BMS_MARK_RE 在（判『这是不是 BMS 报文』）",
          "_RX_BMS_MARK_RE" in src, "整轮跳过判据不见了")
    err_line = next((ln for ln in src.splitlines()
                     if "_RX_BMS_ERR_RE" in ln and "re.compile" in ln), "")
    check("[S8b] _RX_BMS_ERR_RE 是独立正则且要求 ERROR/FAULT 后缀",
          bool(err_line) and ("ERROR" in err_line or "FAULT" in err_line),
          f"错误判据行={err_line.strip()[:90] or '没找到'}")
    check("[S8c] 判读时用的是 ERR 而不是 MARK",
          "bms_re.search" in src and "_RX_BMS_ERR_RE.search" in src,
          "混淆了两个正则 → 99/100 轮会被误判成 bms_error")

    print("\n  -- S9 量程门：开机日志 115200 不能当电芯读数 --")
    check("[S9a] _RX_CELL_SANE_MV 量程门在", "_RX_CELL_SANE_MV" in src,
          "量程门被删 → max_mv 会被抬到 115200")
    sane = re.search(r"_RX_CELL_SANE_MV\s*=\s*\(([^)]*)\)", src)
    check("[S9b] 量程上限是 6000",
          bool(sane) and "6000" in sane.group(1),
          f"实际 {sane.group(1) if sane else '没找到'}")
    check("[S9c] 量程外值进 outlier_cells 单列（报出来，不静默丢）",
          "outlier_cells" in src, "少了 outlier_cells")

    print("\n  -- S10 旧能力没丢（增不是替换） --")
    lost = [c for c in _OLD_CAPS if f'"{c}"' not in src]
    check("[S10] 抽查 5 个旧能力仍在", not lost, f"丢了 {lost}")

    print("\n  -- S11 只读保证：4 个新能力不带 mutating=True --")
    mut = re.findall(r'_register\(\s*"(rx_(?:latest_rounds|round_detail|range|diagnose))"'
                     r'[^)]*mutating\s*=\s*True', src, re.S)
    check("[S11] 新能力都是只读（没有 mutating=True）", not mut, f"这些被标成可写：{mut}")


# ---------------------------------------------------------------- negative
def run_negative(exe: Path) -> int:
    """证伪对照：把 capability_api.py 临时换回 HEAD~1，S 段必须挂掉。"""
    print("\n══════ 证伪对照：源码换回 HEAD~1（本轮改动之前） ══════")
    src_path = _ROOT / "capability_api.py"
    backup = src_path.read_bytes()
    try:
        old = subprocess.run(["git", "show", "HEAD~1:capability_api.py"],
                             cwd=str(_ROOT), capture_output=True, check=True).stdout
        src_path.write_bytes(old)
        print("  已换回旧源码（HEAD~1），重跑 S 段：")
        global _TOTAL, _FAILED, _PASS
        _TOTAL, _FAILED, _PASS = 0, [], []
        verify_source()
        n_fail = len(_FAILED)
        print(f"\n  旧源码下 S 段失败 {n_fail} 条")
        if n_fail == 0:
            print("  ✗ 证伪失败：旧源码也能全过 ⇒ S 段断言是恒真的，必须重写")
            return 1
        print(f"  ✓ 证伪成立：旧源码被识别出 {n_fail} 处差异")
        # E 段在旧源码下应当仍全过（exe 不含 capability_api，本就不受影响）
        _TOTAL, _FAILED, _PASS = 0, [], []
        print("\n  顺带确认 E 段与源码无关（旧源码下应仍全过）：")
        verify_exe(exe, "")
        # E0b 跳过，E7b 依赖 version.py 不受影响
        e_fail = [f for f in _FAILED]
        if e_fail:
            print(f"  ! E 段在旧源码下挂了 {len(e_fail)} 条 —— 说明 E 段误绑了源码：")
            for f in e_fail:
                print("    -", f)
            return 1
        print("  ✓ E 段与源码解耦（符合『capability_api 不进 exe』的架构）")
        return 0
    finally:
        src_path.write_bytes(backup)
        print(f"\n  已还原 {src_path.name}（{len(backup):,} B）")


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    negative = "--negative" in sys.argv
    exe = (Path(args[0]) if args
           else _ROOT / "dist_od206" / "SerialAssistant.exe")
    want = args[1][:16] if len(args) > 1 else ""

    if not exe.exists():
        print(f"!! exe 不存在: {exe}")
        return 1

    if negative:
        print(f"[od206] 证伪模式：{exe}")
        return run_negative(exe)

    print(f"[od206] 验签 {exe}")
    verify_exe(exe, want)
    verify_source()

    print()
    if _FAILED:
        print(f"[od206] {_TOTAL - len(_FAILED)}/{_TOTAL} 通过")
        print("失败项：")
        for f in _FAILED:
            print("  -", f)
        return 1
    print(f"[od206] {_TOTAL}/{_TOTAL} 通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())