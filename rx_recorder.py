# -*- coding: utf-8 -*-
r"""V3.1 动作层：接收原文录制状态机（单例 ``recorder``）。

只录 ``_feed_export()`` 拿到的**原始分帧文本**（对齐 / 补零 / 清洗之前），
UTF-8 原文逐帧追加，不做任何转码或排版。四个约束：

* 同时最多一路录制；重复 ``start`` 直接拒绝。
* 路径复用 ``cli_io.resolve_out_path``（拒 NUL / ``..``）；不允许覆盖已存在的
  文件，除非显式 ``append=True``。
* 默认 256 MiB 上限，到顶自动停并在日志里告警（长录制不会吃满磁盘）。
* ``feed`` 来自 UI 接收热路径，任何异常都只记日志、绝不影响接收。

``thread-safe``：``feed`` 由 GUI 线程的接收链调用，``start/stop`` 可能来自
控制通道；同一把 ``RLock`` 护住状态与文件句柄。
"""
from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import app_log
import cli_io

MAX_BYTES = 256 * 1024 * 1024


class RxRecorder:
    """单路录制状态机（不负责串口，只负责把喂进来的文本写盘）。"""

    def __init__(self, max_bytes: int = MAX_BYTES) -> None:
        self._lock = threading.RLock()
        self._max_bytes = max(1, int(max_bytes))
        self._state: dict[str, Any] = {}

    @property
    def active(self) -> bool:
        """当前是否正在录制（兼容桥据此选择录制器）。"""
        return bool(self._state.get("active"))

    def start(self, path: str, *, append: bool = False,
              vehicle: str | None = None) -> dict:
        """开一路录制；返回 ``{recording_id, path, started_at, append, ...}``。"""
        checked = cli_io.resolve_out_path(str(path))
        target = Path(checked)
        with self._lock:
            if self._state.get("active"):
                raise RuntimeError("已有录制在进行中，请先 record stop")
            if target.exists() and not append:
                raise FileExistsError(f"录制文件已存在：{checked}")
            parent = target.parent
            if str(parent) and not parent.exists():
                try:
                    parent.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    raise OSError(f"无法创建录制目录：{parent}（{exc}）") from exc
            try:
                handle = open(target, "a" if append else "x",
                              encoding="utf-8", newline="")
            except OSError as exc:
                raise OSError(f"无法创建录制文件：{checked}（{exc}）") from exc
            now = datetime.now().isoformat(timespec="milliseconds")
            self._state = {
                "active": True,
                "id": uuid.uuid4().hex,
                "path": checked,
                "handle": handle,
                "frames": 0,
                "bytes": 0,
                "started": time.monotonic(),
                "started_at": now,
                "vehicle": vehicle or "",
                "append": bool(append),
                "limit_reached": False,
            }
            app_log.info(f"录制开始 id={self._state['id']} path={checked} "
                         f"append={bool(append)}")
            return self._summary(self._state)

    def feed(self, text: str, stamp: str | None = None) -> bool:
        """写入一帧原文；未录制 / 空帧返回 False，绝不当场抛异常。"""
        if not text:
            return False
        with self._lock:
            state = self._state
            if not state.get("active"):
                return False
            try:
                payload = text.encode("utf-8")
            except (UnicodeError, TypeError) as exc:
                app_log.warning(f"录制跳过一帧（编码失败）：{exc}")
                return False
            if int(state["bytes"]) + len(payload) > self._max_bytes:
                app_log.warning(f"录制达到 {self._max_bytes} 字节上限，自动停止")
                self._close_locked(state, limit_reached=True)
                return False
            try:
                # 不逐帧 flush：接收是热路径，落盘由 stop()/退出统一收口。
                state["handle"].write(text)
            except (OSError, ValueError) as exc:
                app_log.error(f"录制写入失败，自动停止：{exc}")
                self._close_locked(state, limit_reached=False)
                return False
            state["frames"] = int(state["frames"]) + 1
            state["bytes"] = int(state["bytes"]) + len(payload)
            if stamp:
                state["last_stamp"] = stamp
            return True

    def stop(self, recording_id: str | None = None) -> dict:
        """停掉当前录制并汇总；无录制时幂等返回 ``stopped=False``。"""
        with self._lock:
            state = self._state
            if not state.get("active"):
                if recording_id:
                    raise ValueError("当前没有正在进行的录制")
                return {"recording_id": "", "path": "", "frames": 0, "bytes": 0,
                        "duration_ms": 0, "stopped": False, "append": False,
                        "started_at": "", "vehicle": "", "limit_reached": False}
            if recording_id and str(recording_id) != str(state["id"]):
                raise ValueError("recording_id 不匹配")
            return self._close_locked(state,
                                      limit_reached=bool(state["limit_reached"]))

    @staticmethod
    def _summary(state: dict) -> dict:
        return {"recording_id": str(state["id"]), "path": str(state["path"]),
                "started_at": str(state["started_at"]),
                "append": bool(state["append"]),
                "vehicle": str(state.get("vehicle", "")),
                "frames": 0, "bytes": 0, "duration_ms": 0,
                "stopped": False, "limit_reached": False}

    def _close_locked(self, state: dict, *, limit_reached: bool) -> dict:
        handle = state.get("handle")
        if handle is not None:
            try:
                handle.flush()
            except (OSError, ValueError) as exc:
                app_log.warning(f"录制收尾 flush 失败：{exc}")
            try:
                handle.close()
            except (OSError, ValueError):
                pass
        duration = max(0, int((time.monotonic() - float(state["started"])) * 1000))
        summary = {
            "recording_id": str(state["id"]),
            "path": str(state["path"]),
            "frames": int(state["frames"]),
            "bytes": int(state["bytes"]),
            "duration_ms": duration,
            "stopped": True,
            "append": bool(state["append"]),
            "started_at": str(state["started_at"]),
            "vehicle": str(state.get("vehicle", "")),
            "limit_reached": bool(limit_reached),
        }
        self._state = {}
        app_log.info(f"录制结束 id={summary['recording_id']} "
                     f"frames={summary['frames']} bytes={summary['bytes']} "
                     f"{duration}ms" + ("（达到上限）" if limit_reached else ""))
        return summary


recorder = RxRecorder()


# ---------------------------------------------------------------- 模块级门面
# main_window 的接收热路径只认 rx_recorder.feed()，不认识任何具体实现。
# CLI 侧 action_api 的生产适配器也落到同一个 ``recorder`` 单例 —— 全进程只有
# 一份录制状态，不可能出现"录了但没帧"。


def start(path: str, *, append: bool = False, vehicle: str | None = None) -> dict:
    """开一路录制（模块级门面，等价于 ``recorder.start``）。"""
    return recorder.start(path, append=append, vehicle=vehicle)


def feed(text: str, stamp: str | None = None) -> bool:
    """喂一帧接收原文（未录制时零成本返回 False）。"""
    return recorder.feed(text, stamp)


def stop(recording_id: str | None = None) -> dict:
    """停录制（幂等，供 GUI 关窗收口）。"""
    return recorder.stop(recording_id)
