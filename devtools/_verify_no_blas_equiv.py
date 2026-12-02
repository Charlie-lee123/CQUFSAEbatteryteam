"""纯函数数值等价探针：验证两处高斯卷积去掉 np.dot / np.einsum 后结果一致。

不导入任何产品模块、不开窗口、不碰 QSettings。直接内联新旧两种算法，
在随机 (h,w,4) float32 数组上逐元素比对（rtol=1e-5 / atol=1e-5）。

用法：
    .venv\\Scripts\\python.exe devtools\\_verify_no_blas_equiv.py

退出码 0 = 全部通过；非 0 = 有不一致。
"""
from __future__ import annotations

import sys

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

RTOL = 1e-5
ATOL = 1e-5
CASES = [(37, 53, 9.0), (64, 96, 18.0), (17, 23, 3.0)]


# ---------------------------------------------------------------- splash_motion
def splash_old(arr: np.ndarray, sigma: float) -> np.ndarray:
    """改造前 splash_motion._gaussian 的逐通道 np.dot 版本。"""
    h, w = arr.shape[:2]
    r = max(1, int(round(sigma * 2.0)))
    xs = np.arange(-r, r + 1, dtype=np.float32)
    kern = np.exp(-(xs ** 2) / (2.0 * sigma * sigma)).astype(np.float32)
    kern /= kern.sum()
    k = kern.shape[0]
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
    return np.clip(out, 0.0, 255.0).astype(np.uint8)


def splash_new(arr: np.ndarray, sigma: float) -> np.ndarray:
    """改造后：逐元素乘加 + sum(axis=-1)，不触发 BLAS。"""
    h, w = arr.shape[:2]
    r = max(1, int(round(sigma * 2.0)))
    xs = np.arange(-r, r + 1, dtype=np.float32)
    kern = np.exp(-(xs ** 2) / (2.0 * sigma * sigma)).astype(np.float32)
    kern /= kern.sum()
    k = kern.shape[0]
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
    return np.clip(out, 0.0, 255.0).astype(np.uint8)


# ---------------------------------------------------------------- ui_perf_mode
def perf_old(arr: np.ndarray, sigma: float) -> np.ndarray:
    """改造前 ui_perf_mode._gaussian 的 np.einsum 版本。"""
    radius = max(1, int(round(sigma * 2.0)))
    xs = np.arange(-radius, radius + 1, dtype=np.float32)
    kernel = np.exp(-(xs * xs) / (2.0 * sigma * sigma))
    kernel /= kernel.sum()
    pad = np.pad(arr, ((0, 0), (radius, radius), (0, 0)), mode="edge")
    out = np.einsum("hwck,k->hwc",
                    sliding_window_view(pad, 2 * radius + 1, axis=1), kernel)
    pad = np.pad(out, ((radius, radius), (0, 0), (0, 0)), mode="edge")
    return np.einsum("hwck,k->hwc",
                     sliding_window_view(pad, 2 * radius + 1, axis=0), kernel)


def perf_new(arr: np.ndarray, sigma: float) -> np.ndarray:
    """改造后：逐元素乘加 + sum(axis=-1)，不触发 BLAS。"""
    radius = max(1, int(round(sigma * 2.0)))
    xs = np.arange(-radius, radius + 1, dtype=np.float32)
    kernel = np.exp(-(xs * xs) / (2.0 * sigma * sigma))
    kernel /= kernel.sum()
    pad = np.pad(arr, ((0, 0), (radius, radius), (0, 0)), mode="edge")
    out = (sliding_window_view(pad, 2 * radius + 1, axis=1) * kernel).sum(axis=-1)
    pad = np.pad(out, ((radius, radius), (0, 0), (0, 0)), mode="edge")
    return (sliding_window_view(pad, 2 * radius + 1, axis=0) * kernel).sum(axis=-1)


def main() -> int:
    # 先跑一遍**新算法**并看 sys.modules 增量，把"新算法是否引入 BLAS 模块"
    # 与 numpy import 期自带的 linalg 模块区分开（后者与 OpenBLAS DLL 无关）。
    baseline = set(sys.modules)
    warm = np.zeros((8, 8, 4), dtype=np.float32)
    splash_new(warm, 3.0)
    perf_new(warm, 3.0)
    newly_loaded = sorted(set(sys.modules) - baseline)
    print(f"[BLAS] 新算法新载入的 Python 模块: {newly_loaded or '无'}")

    rng = np.random.default_rng(20261202)
    ok = True
    worst_splash = 0.0
    worst_perf = 0.0

    for h, w, sigma in CASES:
        arr = rng.random((h, w, 4), dtype=np.float32) * 255.0
        old = splash_old(arr, sigma)
        new = splash_new(arr, sigma)
        err = float(np.max(np.abs(old.astype(np.float64) - new.astype(np.float64))))
        worst_splash = max(worst_splash, err)
        same = np.allclose(old, new, rtol=RTOL, atol=ATOL)
        print(f"[splash] {h}x{w} sigma={sigma:>4}: allclose={same} max_abs_err={err:.3g}")
        ok &= bool(same)

        old = perf_old(arr, sigma)
        new = perf_new(arr, sigma)
        err = float(np.max(np.abs(old.astype(np.float64) - new.astype(np.float64))))
        worst_perf = max(worst_perf, err)
        same = np.allclose(old, new, rtol=RTOL, atol=ATOL)
        print(f"[perf  ] {h}x{w} sigma={sigma:>4}: allclose={same} max_abs_err={err:.3g}")
        ok &= bool(same)

    blas_mods = sorted(name for name in sys.modules
                       if "blas" in name.lower() or "linalg" in name.lower())
    print(f"\n[BLAS] sys.modules 中 BLAS/linalg 相关模块: {blas_mods or '无'}")
    print(f"[BLAS] numpy 构建后端: {np.show_config(mode='dicts')['Build Dependencies']['blas']['name']}")
    print(f"最大误差: splash={worst_splash:.3g}, perf={worst_perf:.3g}")
    print(f"结论: {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
