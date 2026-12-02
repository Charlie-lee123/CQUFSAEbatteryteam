r"""od205 字节码验签：**v3.0 瘦身轮**（第 26 次任务）。

本轮做的事：
  1. 垃圾清理（磁盘层面，不进字节码）
  2. 删 6 项冗余符号 + 3 处低风险优化
  3. 两处高斯把 ``np.dot`` / ``np.einsum`` 改成 ``(x*k).sum(axis=-1)``
     （⛔ OpenBLAS **没有**删掉：numpy 2.5.4 的 _multiarray_umath 加载期硬依赖
      它，删了连 import numpy 都失败。详见 SerialAssistant.spec 注释）

所以本脚本的判据：
  N1~N6  被删符号**确实不在**包里（防"以为删了其实没删"）
  N7~N9  改写的归约写法**确实在**包里（防"以为改了其实没改"）
  N10    旧的点积调用**确实不在**产品模块里（只允许出现在 devtools，不进包）
  N11    numpy 裁剪正确：_multiarray_tests 已剔除，但 OpenBLAS/msvcp140/
         _multiarray_umath/_umath_linalg **必须都在**（否则 exe 必崩）
  N12    ui_settings 的 od204 修复没被本轮误伤（行数提示 5 处同步）

⛔ 证伪对照：拿 ``dist_od204/SerialAssistant.exe``（SHA 90d7ccec...）跑本脚本，
   N1~N3（删掉的符号）与 N7~N9（新写法）应**精确挂掉**，其余应过。
   若旧包上 N1~N9 全过 ⇒ 断言写成了恒真，必须重写。

用法：
    .venv\\Scripts\\python.exe devtools/_verify_od205_pyz.py [exe] [SHA前16]
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from PyInstaller.archive.readers import CArchiveReader
from PyInstaller.loader.pyimod01_archive import ZlibArchiveReader

_TOTAL = 0
_FAILED: list[str] = []

_MODULES = ("ui_settings", "ui_monitor", "splash_motion", "ui_perf_mode",
            "soc_ekf", "main_window", "ui_controls", "ui_theme")

# 上一版（od204）已知 SHA 前缀，用于避免拿陈旧包误验
_STALE = {"90d7ccec", "685ed741", "bfe7a0c3"}


def check(name: str, ok: bool, detail: str = "") -> None:
    global _TOTAL
    _TOTAL += 1
    if not ok:
        _FAILED.append(f"{name}  {detail}")
        print(f"FAIL  {name}  {detail}")
    else:
        print(f"PASS  {name}")


def sha256_of(p: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_pyz(exe: Path) -> dict[str, types.CodeType]:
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
    tmp = _ROOT / "_check" / "_od205.pyz"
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
    """递归收集字节码里出现的所有标识符名（co_names + co_varnames + co_consts 里的 code）。"""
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
    """把字节码里所有常量字符串拼起来（用于查 docstring / 注释性文本）。"""
    parts: list[str] = []

    def walk(c: types.CodeType) -> None:
        for const in c.co_consts:
            if isinstance(const, str):
                parts.append(const)
            elif isinstance(const, types.CodeType):
                walk(const)

    walk(code)
    return "\n".join(parts)


def main() -> int:
    exe = (Path(sys.argv[1]) if len(sys.argv) > 1
           else _ROOT / "dist_od205" / "SerialAssistant.exe")
    want = sys.argv[2][:16] if len(sys.argv) > 2 else ""
    print(f"[od205] 验签 {exe}")
    if not exe.exists():
        print("!! exe 不存在")
        return 1
    sha = sha256_of(exe)
    print(f"    size={exe.stat().st_size:,}  sha256={sha}")
    check("[0a] SHA 不是已知陈旧包",
          sha[:8] not in _STALE, f"命中陈旧前缀 {sha[:8]}")
    if want:
        check("[0b] SHA 前 16 位 == 命令行期望值",
              sha[:16] == want, f"实际 {sha[:16]} / 期望 {want}")
    else:
        print("      （未传期望 SHA，[0b] 跳过）")

    # ---------- N11 先做：numpy 二进制配对（exe 字节层面） ----------
    print("\n== N11 段：numpy 二进制裁剪 ==")
    raw = exe.read_bytes()
    check("[N11a] OpenBLAS DLL 在包内（_multiarray_umath 硬依赖，缺了必崩）",
          b"libscipy_openblas64_" in raw,
          "找不到 libscipy_openblas64_！exe 一启动就会 ImportError")
    check("[N11b] msvcp140 在包内（随 OpenBLAS 必需）",
          b"msvcp140-" in raw, "找不到 msvcp140-")
    check("[N11c] _multiarray_umath 在包内", b"_multiarray_umath" in raw,
          "找不到 _multiarray_umath")
    check("[N11d] _umath_linalg 在包内", b"_umath_linalg" in raw,
          "找不到 _umath_linalg")
    check("[N11e] _multiarray_tests 已剔除（本轮保留的唯一下调项）",
          b"_multiarray_tests" not in raw,
          "还在包里，说明 spec 的 _NUMPY_DROP_BIN_PREFIXES 没生效")

    mods = load_pyz(exe)
    check("[0c] 8 个目标模块都进包", len(mods) == len(_MODULES),
          f"实际 {sorted(mods)}")
    if not mods:
        print("\n模块缺失，验签中止")
        return 1

    nm = {k: names(v) for k, v in mods.items()}
    tx = {k: all_text(v) for k, v in mods.items()}

    # ---------- N1~N6 被删符号不应在包里 ----------
    print("\n== N1~N6 段：本轮删除的冗余符号（应全部不在） ==")
    check("[N1] ui_settings._MODULE_ROW_RIGHT_PAD 已删",
          "_MODULE_ROW_RIGHT_PAD" not in nm["ui_settings"]
          and "_MODULE_ROW_RIGHT_PAD" not in tx["ui_settings"],
          "符号仍在")
    check("[N2] ui_settings._rest_rendered 已删",
          "_rest_rendered" not in nm["ui_settings"]
          and "_rest_rendered" not in tx["ui_settings"],
          "符号仍在")
    check("[N3] ui_settings._merge_seen 已删",
          "_merge_seen" not in nm["ui_settings"]
          and "_merge_seen" not in tx["ui_settings"],
          "符号仍在")
    check("[N4] ui_monitor.MonitorChart.set_meta 已删",
          "set_meta" not in nm["ui_monitor"],
          "set_meta 仍在 ui_monitor")
    check("[N5] soc_ekf.__all__ 已删",
          "__all__" not in nm["soc_ekf"],
          "__all__ 仍在 soc_ekf")
    check("[N6] splash_motion 的 20 个死兼容别名已删"
           "（抽查 LOCKUP_ASPECT 之外的两个）",
          "T_LAND" not in nm["splash_motion"]
          and "T_FADE" not in nm["splash_motion"],
          "死别名仍在 splash_motion")

    # ---------- N7~N9 归约写法确实在 ----------
    print("\n== N7~N9 段：改写后的归约写法（应在包内） ==")
    # ⛔ 别在 co_consts 里找 "sum(axis=-1)" —— 那是**源码文本**，字节码里没有。
    #    正确特征：co_names 里出现 "sum"（属性访问），且**同时**出现 "sliding_window_view"
    #    （归约版的必备搭配）；反证是 names 里**不出现** "dot"/"einsum"（见 N10）。
    def _has_reduce(m: str) -> bool:
        return ("sum" in nm[m]) and ("sliding_window_view" in nm[m])

    check("[N7] splash_motion 用 sliding_window_view + sum 归约（不再是 dot）",
          _has_reduce("splash_motion"), "缺 sum 或 sliding_window_view")
    check("[N8] ui_perf_mode 用 sliding_window_view + sum 归约（不再是 einsum）",
          _has_reduce("ui_perf_mode"), "缺 sum 或 sliding_window_view")
    check("[N9] splash_motion 保留 5 个有消费者的常量"
           "（LOCKUP_ASPECT / INK_LEFT / INK_TOP / INK_H_FRAC / T_TOTAL）",
          all(k in nm["splash_motion"] for k in
              ("LOCKUP_ASPECT", "_INK_LEFT", "_INK_TOP", "_INK_H_FRAC",
               "T_TOTAL")),
          "有消费者常量被误删")

    # ---------- N10 产品模块不许再调点积 ----------
    print("\n== N10 段：产品模块不再调用 np.dot / np.einsum ==")
    prod = ("splash_motion", "ui_perf_mode", "ui_settings", "ui_monitor",
            "main_window")
    bad: list[str] = []
    for m in prod:
        if m not in mods:
            continue
        # co_names 里出现 "dot"/"einsum" 即视为仍可能调用
        for attr in ("dot", "einsum"):
            if attr in nm[m]:
                bad.append(f"{m}.{attr}")
    check("[N10] 5 个产品模块里没有 dot/einsum 属性访问",
          not bad, f"仍有 {bad}")

    # ---------- N12 od204 修复没被误伤 ----------
    print("\n== N12 段：od204 行数提示修复未被误伤 ==")
    usn = nm["ui_settings"]
    check("[N12a] _sync_vehicle_rows_impl 仍在", "_sync_vehicle_rows_impl" in usn,
          "函数不见了")
    check("[N12b] _veh_flush_pending 仍在", "_veh_flush_pending" in usn,
          "函数不见了")
    check("[N12c] _veh_start 仍在", "_veh_start" in usn, "函数不见了")
    check("[N12d] _sync_row_hint_widgets 仍在", "_sync_row_hint_widgets" in usn,
          "函数不见了")

    # ---------- 汇总 ----------
    print()
    if _FAILED:
        print(f"[od205] {_TOTAL - len(_FAILED)}/{_TOTAL} 通过")
        print("失败项：")
        for f in _FAILED:
            print("  -", f)
        return 1
    print(f"[od205] {_TOTAL}/{_TOTAL} 通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())