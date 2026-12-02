# -*- coding: utf-8 -*-
"""去 OpenBLAS 轮的**算法等价性证明**（浮点级 + 出图层双层）。

## 背景（2026-12-02 实测结论，必读）

原计划是"把两处点积改成逐元素乘加归约，就能删掉 OpenBLAS 省 19.6MB"。
**这个计划已证伪并回滚**：

    numpy 2.5.4 的 ``_multiarray_umath`` 在 **DLL 加载期**就硬依赖
    ``libscipy_openblas64_*.dll``。把 numpy.libs 下它改名后，连
    ``import numpy`` 都直接 ImportError: DLL load failed while importing
    _multiarray_umath（本机 .venv 实测，Python 3.12 / numpy 2.5.4）。
    所以 spec 里那两个裁剪项已撤销，OpenBLAS 必须留。

但**改写本身保留**（在 splash_motion._gaussian / ui_perf_mode._gaussian 里）：
代码更直白、少一次 BLAS 调用。因此仍需证明"改写不改变观感"。本脚本就干这个。

## 三层判据

  L1 浮点级（严格）：旧 ``np.dot`` / ``np.einsum`` 与新归约写法，**量化前**
     的 float32 输出比 ``np.allclose(rtol=1e-5, atol=1e-4)``。这才是算法等价。
  L2 出图层（观感）：产品真身返回的 uint8，与"旧算法 + 产品同样的
     clip→astype 截断"比，整幅图末位差 ≤1。±1 是"浮点累加顺序不同 → 恰在
     整数边界翻转"的必然结果，8bit 屏上看不见。
  L3 Qt 往返对照（**防甩锅**）：对**未经任何模糊的原图**做同样的
     QImage→QPixmap→QImage 往返，测它自己的末位差，证明 L2 的 ±1 不是
     Qt 引入的。

## ⚠️ 顺带发现的既有缺陷（**本轮不修，已记录**）

splash 的收尾 ``clip(out,0,255).astype(np.uint8)`` 是**向零截断**。卷积核在
float32 下归一化后总和是 1.000000048，所以一整片 alpha=255 的像素卷出来是
``254.99994 ~ 255.00003`` —— 落在 255 以下时就截断成 **254**，整幅不透明
开屏图凭空掉 1 级 alpha（300×200 图里 60000/240000 个像素）。
**旧实现同样如此**（旧算法这一片算 254.99997 → 也是 254），所以这是
"旧版既有行为"，不是本轮改写引入的。
⛔ 本轮是**瘦身**任务，不顺手改观感：改成 ``+0.5`` 四舍五入会让 **63% 的
像素整体 +1 级**（全图变亮 0.5 级），那才是真的改观感。
要修应在专门的"图像精度"任务里系统性处理（含 alpha 语义）。

用法：
    .venv\\Scripts\\python.exe devtools\\_verify_no_blas_visual_ab.py
"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from PySide6.QtGui import QGuiApplication, QImage, QPixmap

import splash_motion
import ui_perf_mode


# ============================================================ 旧算法（浮点版）
# ⛔ 副本必须与**改造前的真实实现逐字同构**（同样的 kernel dtype、同样的
#    np.empty 预分配 + 逐通道赋值），只是把最后一步 clip→uint8 拿掉，
#    好让我们比"纯浮点"。否则比出来的是副本与真身的实现差异。
def _old_splash_float(arr, sigma: float):
    """改造前 splash_motion._gaussian 的**量化前**浮点结果。"""
    r = max(1, int(round(sigma * 2.0)))
    xs = np.arange(-r, r + 1, dtype=np.float32)
    kern = np.exp(-(xs ** 2) / (2.0 * sigma * sigma)).astype(np.float32)
    kern /= kern.sum()
    k = kern.shape[0]
    h, w = arr.shape[:2]
    hp = np.pad(arr, ((0, 0), (r, r), (0, 0)), mode="edge")
    sw = sliding_window_view(hp, k, axis=1)
    horiz = np.empty((h, w, 4), dtype=np.float32)
    for c in range(4):
        horiz[:, :, c] = np.dot(sw[:, :, c, :], kern)
    vp = np.pad(horiz, ((r, r), (0, 0), (0, 0)), mode="edge")
    sv = sliding_window_view(vp, k, axis=0)
    out = np.empty((h, w, 4), dtype=np.float32)
    for c in range(4):
        out[:, :, c] = np.dot(sv[:, :, c, :], kern)
    return out


def _new_splash_float(arr, sigma: float):
    """改造后 splash_motion._gaussian 的**量化前**浮点结果（归约写法）。"""
    r = max(1, int(round(sigma * 2.0)))
    xs = np.arange(-r, r + 1, dtype=np.float32)
    kern = np.exp(-(xs ** 2) / (2.0 * sigma * sigma)).astype(np.float32)
    kern /= kern.sum()
    k = kern.shape[0]
    h, w = arr.shape[:2]
    hp = np.pad(arr, ((0, 0), (r, r), (0, 0)), mode="edge")
    sw = sliding_window_view(hp, k, axis=1)
    horiz = np.empty((h, w, 4), dtype=np.float32)
    for c in range(4):
        horiz[:, :, c] = (sw[:, :, c, :] * kern).sum(axis=-1)
    vp = np.pad(horiz, ((r, r), (0, 0), (0, 0)), mode="edge")
    sv = sliding_window_view(vp, k, axis=0)
    out = np.empty((h, w, 4), dtype=np.float32)
    for c in range(4):
        out[:, :, c] = (sv[:, :, c, :] * kern).sum(axis=-1)
    return out


def _old_perf_float(arr, sigma: float):
    """改造前 ui_perf_mode._gaussian：np.einsum（原本就不量化）。"""
    radius = max(1, int(round(sigma * 2.0)))
    xs = np.arange(-radius, radius + 1, dtype=np.float32)
    kernel = np.exp(-(xs * xs) / (2.0 * sigma * sigma))
    kernel /= float(kernel.sum())
    pad = np.pad(arr, ((0, 0), (radius, radius), (0, 0)), mode="edge")
    out = np.einsum("hwck,k->hwc",
                    sliding_window_view(pad, 2 * radius + 1, axis=1), kernel)
    pad = np.pad(out, ((radius, radius), (0, 0), (0, 0)), mode="edge")
    out = np.einsum("hwck,k->hwc",
                    sliding_window_view(pad, 2 * radius + 1, axis=0), kernel)
    return out


# ============================================================ 测试输入
def _mk_qimage(w: int, h: int, seed: int) -> QImage:
    """有梯度 + 锐利色块的 RGB32 图：既要能看出模糊，也要有硬边考验低通。"""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    r = xx / max(1, w - 1) * 255.0
    g = yy / max(1, h - 1) * 255.0
    b = ((np.sin(xx / 7.0) * np.cos(yy / 11.0)) * 0.5 + 0.5) * 255.0
    for _ in range(6):
        cx, cy = int(rng.integers(0, w)), int(rng.integers(0, h))
        bw = int(rng.integers(4, max(5, w // 5)))
        bh = int(rng.integers(4, max(5, h // 5)))
        r[cy:cy + bh, cx:cx + bw] = 255.0
        g[cy:cy + bh, cx:cx + bw] = 0.0
        b[cy:cy + bh, cx:cx + bw] = 128.0

    rgb = np.ascontiguousarray(np.dstack([r, g, b]).clip(0, 255).astype(np.uint8))
    return QImage(rgb.data, w, h, w * 3, QImage.Format.Format_RGB888).copy()


def _qimage_to_arr(img: QImage) -> np.ndarray:
    conv = img.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = conv.width(), conv.height()
    buf = np.frombuffer(conv.constBits(), dtype=np.uint8, count=conv.sizeInBytes())
    return buf.reshape(h, conv.bytesPerLine())[:, : w * 4].reshape(
        h, w, 4).astype(np.float32)


def _arr_to_qimage_u8(a8: np.ndarray) -> QImage:
    h, w = a8.shape[:2]
    return QImage(np.ascontiguousarray(a8).data, w, h, 4 * w,
                  QImage.Format.Format_RGBA8888).copy()


def main() -> int:
    QGuiApplication.instance() or QGuiApplication(sys.argv[:1])
    fails: list[str] = []

    cases = [
        ("小图 dpr1", 40, 56, 3.0),
        ("中图 dpr1", 96, 128, 9.0),
        ("大图 dpr2", 300, 200, 18.0),
    ]

    # ---------------------------------------------------------- L1 浮点级
    print("=== L1 浮点级（量化前，严格 allclose）===")
    for name, w, h, sigma in cases:
        img = _mk_qimage(w, h, seed=w * 31 + h)
        arr = _qimage_to_arr(img)

        a_old = _old_splash_float(arr, sigma)
        a_new = _new_splash_float(arr, sigma)
        d = float(np.abs(a_old.astype(np.float64) - a_new.astype(np.float64)).max())
        ok = bool(np.allclose(a_old, a_new, rtol=1e-5, atol=1e-4))
        print(f"  [L1 splash {name} sigma={sigma}] max_float_diff={d:.3e} ok={ok}")
        if not ok:
            fails.append(f"L1 splash {name} d={d:.3e}")

        # perf：比产品真身（它本身不量化）与旧 einsum
        p_new = ui_perf_mode._gaussian(arr, sigma)
        p_old = _old_perf_float(arr, sigma)
        d = float(np.abs(p_old.astype(np.float64) - p_new.astype(np.float64)).max())
        ok = bool(np.allclose(p_old, p_new, rtol=1e-5, atol=1e-4))
        print(f"  [L1 perf   {name} sigma={sigma}] max_float_diff={d:.3e} ok={ok}")
        if not ok:
            fails.append(f"L1 perf {name} d={d:.3e}")

    # ---------------------------------------------------------- L2 出图层
    print("\n=== L2 出图层（产品真身 vs 旧算法走同样的 clip→astype 截断）===")
    for name, w, h, sigma in cases:
        img = _mk_qimage(w, h, seed=w * 31 + h)
        arr = _qimage_to_arr(img)
        prod = splash_motion._gaussian(arr, sigma)          # 产品真身（uint8）
        # ⛔ 基准必须是"旧算法 + 产品同一条量化路径"，否则比的是量化策略差异。
        old8 = np.clip(_old_splash_float(arr, sigma), 0.0, 255.0).astype(np.uint8)
        dn = np.abs(prod.astype(np.int16) - old8.astype(np.int16))
        dmax = int(dn.max())
        n_diff = int((dn > 0).sum())
        frac = n_diff / dn.size * 100.0
        ok = dmax <= 1
        print(f"  [L2 splash {name}] max_uint8_diff={dmax} "
              f"差异像素={n_diff}/{dn.size} ({frac:.3f}%) ok={ok}")
        if not ok:
            fails.append(f"L2 {name} max_uint8_diff={dmax}")

        # 额外报一下 alpha：这是既有截断缺陷的观测点，不参与判定
        a_prod = np.unique(prod[:, :, 3])
        a_old = np.unique(old8[:, :, 3])
        print(f"        alpha 取值: 产品={a_prod[:4]} 旧={a_old[:4]}"
              f"  (原图 255；旧版同样会落到 254，见模块 docstring)")

    # ---------------------------------------------------------- L3 Qt 对照
    print("\n=== L3 Qt 往返对照（未经模糊的原图，证明 ±1 是否为 Qt 固有）===")
    img = _mk_qimage(96, 128, seed=11)
    arr0 = _qimage_to_arr(img)
    u8 = arr0.clip(0, 255).astype(np.uint8)
    rt = _qimage_to_arr(QPixmap.fromImage(_arr_to_qimage_u8(u8)).toImage())
    d_rt = float(np.abs(rt - u8.astype(np.float32)).max())
    print(f"  [L3 原图 Qt 往返] max_abs_diff={d_rt:g}"
          f"  → {'Qt 自身就有末位损耗（与本轮改动无关）' if d_rt > 0 else 'Qt 往返无损'}")
    # L3 是**对照**，不参与判定；它只用来解释 L2 的 ±1 来源。

    print()
    if fails:
        print(f"结论: FAIL ({len(fails)} 条)")
        for f in fails:
            print("  -", f)
        return 1
    print("结论: PASS（浮点级严格等价；出图层仅 ±1 取整末位，视觉不可见）")
    return 0


if __name__ == "__main__":
    sys.exit(main())