# -*- coding: utf-8 -*-
r"""od193 字节码验签：车号弹层「第一帧就是矮条」+ od190 的宽度/模糊区成果不回退。

用户第 14 次报障原话：
    「这是怎么回事，动画逻辑很有问题，怎么会从右下角往左上角移动呢」

真机取证（_check/r38/run.log，QObject 事件过滤器 + GetWindowRect 同拍切两个源）
定了根因：

  ① **`show()` 那一拍，原生窗口被按"满高矩形"映射上屏**
     `QWidget.setGeometry()` 在**隐藏态**只改 widget 侧，没同步到平台窗口；
     `show_sys()` 用的是 QWindow 里存的那份旧矩形。实测同一拍：
         Show   qt=(329,187 125x59)   native=(658,374 250x476)
     250x476 是 dpr=2 的物理像素 = 逻辑 125x238，即**满高、错位 20px 偏右**。
     于是屏幕上先出现一整块满高弹层，3ms 后才被压成 59 高的矮条 —— 底边从
     y=425 跳到 y=246、右缘同时后退 20px，观感就是「从右下角往左上角」缩一下。
     ✅ 解法：**show() 之前** `container.windowHandle().setGeometry(bar)`，
        把矮条矩形直接压到平台层。修后同一拍 native=(658,374 250x118)=矮条。

  ② 用户同一张截图里第一行是「未...」：展开动画头 100ms 容器只有 25% 高
     （不到 3 行），`AsNeeded` 把竖滚动条竖起来、吃掉 10px 视口，
     文字区 45 < 占位「未选择」51 ⇒ 当场 elide；停下后又缩回去，字还横移一下。
     ✅ 展开期间 `ScrollBarAlwaysOff`，收尾（Tween on_finished / 重试用尽 /
        hidePopup 三道）还原 `AsNeeded`。

  ③ od190 的两项成果必须仍在：`_fit_popup_width` 的 × 列补偿 12 / 滚动条 10，
     `_PopupItemDelegate.paint` 的 right_pad=DELETE_W-8，× 命中门限退回 right-20；
     模糊区 `_VEH_SIDE_INSET` 贴满 viewport、圆角 14.0、半径 24.0、1000ms/20 档。

本脚本对着打包后的 exe 验**实际进包的字节码**，不是读源码。
"""

from __future__ import annotations

import dis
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

_MODULES = ("ui_settings", "ui_controls")


def check(name: str, ok: bool, detail: str = "") -> None:
    global _TOTAL
    _TOTAL += 1
    if not ok:
        _FAILED.append(f"{name}  {detail}")
        print(f"FAIL  {name}  {detail}")
    else:
        print(f"PASS  {name}")


def load_pyz(exe: Path) -> dict[str, types.CodeType]:
    # ⛔ car.toc 是 **dict**（键是名字），不是可迭代的 entry 对象列表。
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
    tmp = _ROOT / "_check" / "_od193.pyz"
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


def walk(code):
    yield code
    for c in code.co_consts:
        if isinstance(c, types.CodeType):
            yield from walk(c)


def find_class(mod, cls: str):
    return next((c for c in walk(mod) if c.co_name == cls), None)


def find_method(mod, cls: str, meth: str):
    c = find_class(mod, cls)
    if c is None:
        return None
    for inner in c.co_consts:
        if isinstance(inner, types.CodeType) and inner.co_name == meth:
            return inner
    return None


def names(code) -> set[str]:
    out: set[str] = set()
    for c in walk(code):
        out.update(c.co_names)
        out.update(c.co_varnames)
    return out


def consts(code) -> set:
    out: set = set()
    for c in walk(code):
        for x in c.co_consts:
            if isinstance(x, tuple):
                for y in x:
                    out.add(y)
            else:
                out.add(x)
    return out


def attr_calls(code, attr: str) -> int:
    """数 `LOAD_ATTR attr`（含 LOAD_METHOD）出现次数。"""
    n = 0
    for c in walk(code):
        for ins in dis.get_instructions(c):
            if ins.opname in ("LOAD_ATTR", "LOAD_METHOD") and ins.argval == attr:
                n += 1
    return n


def attr_offsets(code, attrs: tuple[str, ...]) -> list[tuple[int, str]]:
    seq: list[tuple[int, str]] = []
    for ins in dis.get_instructions(code):
        if ins.opname in ("LOAD_ATTR", "LOAD_METHOD") and ins.argval in attrs:
            seq.append((ins.offset, str(ins.argval)))
    seq.sort()
    return seq


def main() -> int:
    exe = (Path(sys.argv[1]) if len(sys.argv) > 1
           else _ROOT / "发布" / "SerialAssistant.exe")
    print(f"[od193] 验签 {exe}")
    mods = load_pyz(exe)
    us = mods.get("ui_settings")
    uc = mods.get("ui_controls")
    check("[A0] ui_settings 进包", us is not None)
    check("[A0] ui_controls 进包", uc is not None)
    if us is None or uc is None:
        print("\n[od193] 模块缺失，验签中止")
        return 1

    usn = names(us)
    usc = consts(us)
    ucn = names(uc)

    # ── A 段：show 之前把矮条矩形压到平台层（本轮核心）──────────
    sp = find_method(uc, "ChevronComboBox", "showPopup")
    check("[A1] 找到 ChevronComboBox.showPopup", sp is not None)
    if sp is not None:
        spn = names(sp)
        check("[A2] showPopup 里调 container.hide()", "hide" in spn, "没有 hide")
        check("[A3] showPopup 里调 container.show()", "show" in spn, "没有 show")
        check("[A4] 只在可编辑时做（isEditable 守卫）",
              "isEditable" in spn, "没找到 isEditable")
        # ⛔ 本轮核心：必须拿到 windowHandle 并把几何压下去
        check("[A5] showPopup 里用了 windowHandle（平台层同步）",
              "windowHandle" in spn, "没有 windowHandle")
        n_set = attr_calls(sp, "setGeometry")
        check("[A6] setGeometry 调用 ≥3 处（预摆/纠正/平台层各一次）",
              n_set >= 3, f"实际 {n_set}")
        # ⛔ 顺序：hide < windowHandle < setGeometry < show
        seq = attr_offsets(sp, ("hide", "windowHandle", "setGeometry", "show"))
        order = [a for _o, a in seq]
        i_hide = order.index("hide") if "hide" in order else -1
        i_handle = order.index("windowHandle") if "windowHandle" in order else -1
        i_show = order.index("show") if "show" in order else -1
        # 平台层的 setGeometry 必须夹在 windowHandle 与 show 之间
        i_plat = -1
        if i_handle >= 0:
            for idx in range(i_handle + 1, len(order)):
                if order[idx] == "setGeometry":
                    i_plat = idx
                    break
        check("[A7] hide → windowHandle → setGeometry → show 顺序正确",
              i_hide >= 0 and i_handle > i_hide
              and i_plat > i_handle and i_show > i_plat,
              f"序列={order[:10]}")
        check("[A8] show 只出现一次（不重复 show）",
              order.count("show") == 1, f"show x{order.count('show')}")
    # 旧的"只靠 winId 预建"路线必须已经不在了
    check("[A9] effectiveWinId 仍在（不强制建 HWND）", "effectiveWinId" in ucn)
    check("[A10] 裸 winId 仍未出现", "winId" not in ucn, "裸 winId 回来了")

    # ── B 段：弹层宽度（od190 成果不许回退）──────────────────────
    fp = find_method(uc, "ChevronComboBox", "_fit_popup_width")
    check("[B1] 找到 _fit_popup_width", fp is not None)
    if fp is not None:
        fpc = consts(fp)
        check("[B2] × 列补偿是 12（不再是 DELETE_W=30）", 12 in fpc,
              "12 不在常量表")
        check("[B3] 滚动条补偿 10 在包里", 10 in fpc, "10 不在常量表")
        check("[B4] 用 _POPUP_MAX_ROWS 判是否出滚动条",
              "_POPUP_MAX_ROWS" in names(fp))
    pd = find_method(uc, "_PopupItemDelegate", "paint")
    check("[B5] 找到 _PopupItemDelegate.paint", pd is not None)
    if pd is not None:
        pdn = names(pd)
        pdc = consts(pd)
        check("[B6] right_pad 用了 DELETE_W", "DELETE_W" in pdn)
        check("[B7] right_pad 减了 8（对齐绘制区宽 22）", 8 in pdc,
              "8 不在常量表")
    ef = find_method(uc, "ChevronComboBox", "eventFilter")
    check("[B8] 找到 eventFilter", ef is not None)
    if ef is not None:
        check("[B9] 命中门限用 DELETE_W", "DELETE_W" in names(ef))
        check("[B10] 命中门限减 8", 8 in consts(ef), "8 不在常量表")
        check("[B11] 命中门限再 +2", 2 in consts(ef), "2 不在常量表")

    # ── D 段：展开期间收起滚动条，收尾必还原 ───────────────────
    psp = find_method(uc, "ChevronComboBox", "_popup_scrollbar")
    check("[D1] 找到 _popup_scrollbar", psp is not None)
    if psp is not None:
        pspn = names(psp)
        check("[D2] _popup_scrollbar 用 ScrollBarAlwaysOff",
              "ScrollBarAlwaysOff" in pspn)
        check("[D3] _popup_scrollbar 用 ScrollBarAsNeeded",
              "ScrollBarAsNeeded" in pspn)
    if sp is not None:
        check("[D4] showPopup 展开前收起滚动条",
              "_popup_scrollbar" in names(sp))
    done = find_method(uc, "ChevronComboBox", "_on_popup_anim_done")
    check("[D5] 找到 _on_popup_anim_done（补间收尾）", done is not None)
    if done is not None:
        check("[D6] 收尾里还原滚动条", "_popup_scrollbar" in names(done))
    sa = find_method(uc, "ChevronComboBox", "_start_popup_anim")
    if sa is not None:
        # ⛔ 关键字参数名在 Py3.12 是 KW_NAMES 的 **tuple 常量**：
        #    'on_finished' in co_consts 必假，必须递归进 tuple。
        check("[D7] Tween 注册了 on_finished 收尾",
              "on_finished" in consts(sa), "没找到 on_finished")
        check("[D8] 重试用尽也还原滚动条", "_popup_scrollbar" in names(sa))
    hp = find_method(uc, "ChevronComboBox", "hidePopup")
    if hp is not None:
        check("[D9] hidePopup 也还原滚动条（动画中途中止兜底）",
              "_popup_scrollbar" in names(hp))

    # ── C 段：模糊区贴满 viewport ───────────────────────────────
    check("[C1] _VEH_SIDE_INSET 仍在包里", "_VEH_SIDE_INSET" in usn)
    reg = find_method(us, "SettingsDialog", "_veh_effect_region")
    check("[C2] 找到 _veh_effect_region", reg is not None)
    if reg is not None:
        regn = names(reg)
        check("[C3] region 左右仍由 _VEH_SIDE_INSET 推导",
              "_VEH_SIDE_INSET" in regn)
        check("[C4] region 用 vp.width() 定右界", "width" in regn)
    check("[C5] 圆角 14.0 仍在", 14.0 in usc)
    check("[C6] 起始半径 24.0 仍在", 24.0 in usc)
    check("[C7] 总时长 1000ms 仍在", 1000 in usc)
    check("[C8] 档位 20 仍在", 20 in usc)
    check("[C9] _VehRegionBlur 仍在（圆角局部模糊）",
          find_class(us, "_VehRegionBlur") is not None)
    check("[C10] 旧 _VehFade 仍未回来", find_class(us, "_VehFade") is None)

    print(f"\n[od193] {_TOTAL - len(_FAILED)}/{_TOTAL} PASS")
    if _FAILED:
        print("失败项：")
        for f in _FAILED:
            print("  -", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
