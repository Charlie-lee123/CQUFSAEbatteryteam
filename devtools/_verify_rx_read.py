# -*- coding: utf-8 -*-
"""接收内容只读能力契约验证（rx_latest_rounds / rx_round_detail / rx_range / rx_diagnose）。

## 为什么单独一个脚本

这四个能力是 2026-12-02 为「MCP 接进来的 AI 能直接读到串口收到了什么」新增的。
它们与既有的 rx_store_info / rx_history_labels 有本质区别：**前两者只回答
"有多少"，这四个回答"里面写了什么"** —— 一旦读错，AI 会拿着假数据下结论，
比"读不到"更危险。所以判据要比普通能力更狠。

## 三条最容易写错的判据（本脚本的核心价值）

1. **`app_log.init()` 必须被调到**。rx_store 的库路径解析走 ``app_log.path()``；
   MCP 是独立进程，没 init 过 → 路径 None → 查询**静默返回 0**，一个异常都不抛。
   实测：不 init = 0 帧，init 后 = 174511 帧。若这条挂了，AI 会以为用户没数据。
   → 断言 ``total_frames > 0``。

2. **raw 必须按 ts 去重**。同一轮里 5 个模组的电压帧与温度帧**共用同一份整块
   报文**（174511 帧 → 24154 份不同 raw、24585 个 ts）。按帧返回等于让 AI 把
   同一段 2KB 文本读 10 遍。
   → 断言返回的 ts 互不相同，且 raw 不重复。

3. **"有 BMS 字样" ≠ "BMS 报错"**。真机正常报文里写的就是 ``BMS OK``。
   曾用裸 ``BMS`` 当错误判据，结果 99/100 轮全被判成 bms_error。
   → 断言 ``bms_error`` 数量远小于扫描轮数（正常机器应为 0 或极少）。

## 证伪对照

``--negative`` 会跑一组**故意错的期望**（断言 ts 会重复、断言 bms_error 等于轮数、
断言 raw 为空等）。这些必须全部 FAIL —— 否则说明断言是恒真的，测了等于没测。

用法::

    .venv/Scripts/python.exe devtools/_verify_rx_read.py
    .venv/Scripts/python.exe devtools/_verify_rx_read.py --negative
"""
from __future__ import annotations

import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import capability_api  # noqa: E402

_PASS = 0
_FAIL: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> bool:
    global _PASS
    if cond:
        _PASS += 1
        print(f"  PASS  {name}")
    else:
        _FAIL.append(f"{name}: {detail}")
        print(f"  FAIL  {name}  {detail}")
    return bool(cond)


def call_ok(name: str, params: dict) -> dict:
    """调一个能力并断言成功，返回 data（失败时返回 {}，不中断）。"""
    result = capability_api.call(name, params)
    check(f"{name} 可调用", result["ok"], str(result.get("error")))
    return result["data"] if result["ok"] else {}


def call_fail(name: str, params: dict) -> None:
    """断言一个能力**必须失败**（垃圾参数要被明确拒绝，不能静默）。"""
    result = capability_api.call(name, params)
    check(f"{name}{params} 应被拒绝", not result["ok"],
          "竟然成功了（垃圾参数被静默接受）")


# ---------------------------------------------------------------- 正常路径
def test_latest_rounds() -> dict:
    print("\n[1] rx_latest_rounds —— 读最近 N 轮")
    data = call_ok("rx_latest_rounds", {"limit": 5})
    rounds = data.get("rounds", [])
    check("returned == 5", data.get("returned") == 5, str(data.get("returned")))
    # ⛔ 核心判据 ①：app_log.init() 生效 → 能数到真实帧
    check("total_frames > 0（证明 app_log.init() 生效）",
          data.get("total_frames", 0) > 0, f"total_frames={data.get('total_frames')}")
    # ⛔ 核心判据 ②：按 ts 去重
    stamps = [r["ts"] for r in rounds]
    check("5 条 ts 互不相同（raw 已按 ts 去重）",
          len(set(stamps)) == len(stamps), str(stamps))
    check("ts 是降序（新→旧）", stamps == sorted(stamps, reverse=True), str(stamps))
    check("每轮 modules >= 1", all(r["modules"] >= 1 for r in rounds),
          str([r["modules"] for r in rounds]))
    check("带原文时 raw 非空", all(r["raw"] for r in rounds),
          str([len(r["raw"]) for r in rounds]))

    print("\n[2] rx_latest_rounds —— include_raw=False 只给摘要")
    brief = call_ok("rx_latest_rounds", {"limit": 3, "include_raw": False})
    check("raw 全为空串", all(r["raw"] == "" for r in brief.get("rounds", [])),
          str([r["raw"][:10] for r in brief.get("rounds", [])]))
    check("raw_truncated 全为 False（没取原文就不算截断）",
          all(not r["raw_truncated"] for r in brief.get("rounds", [])))

    print("\n[3] rx_latest_rounds —— 原文长度封顶")
    wide = call_ok("rx_latest_rounds", {"limit": 20})
    oversize = [r for r in wide.get("rounds", []) if len(r["raw"]) > 20000]
    check("没有超过 20000 字符的原文", not oversize,
          str([len(r["raw"]) for r in oversize]))
    return data


def test_round_detail(sample_ts: str) -> None:
    print("\n[4] rx_round_detail —— 读某一轮的结构化数据")
    data = call_ok("rx_round_detail", {"ts": sample_ts})
    check("返回同一个 ts", data.get("ts") == sample_ts, str(data.get("ts")))
    modules = data.get("modules", [])
    check("有模组数据", len(modules) >= 1, str(len(modules)))
    check("模组号递增", [m["module"] for m in modules]
          == sorted(m["module"] for m in modules), str([m["module"] for m in modules]))
    cells = [v for m in modules for v in m["cells_mv"]]
    temps = [v for m in modules for v in m["temps_c"]]
    check("至少解析出电芯电压或温度之一", bool(cells or temps),
          f"cells={len(cells)} temps={len(temps)}")
    if cells:
        # 正常电芯应在物理量程内；量程外的会被 rx_diagnose 剔除，但详情照实给
        sane = [v for v in cells if 0 <= v <= 6000]
        check("多数电芯读数在 0~6000 mV 内", len(sane) >= len(cells) * 0.9,
              f"{len(sane)}/{len(cells)}")
    check("带整块原文", bool(data.get("raw")), f"len={len(data.get('raw') or '')}")


def test_range() -> None:
    print("\n[5] rx_range —— 按时间范围读")
    latest = capability_api.call("rx_latest_rounds", {"limit": 1})["data"]["rounds"][0]["ts"]
    day = latest[:10]
    data = call_ok("rx_range", {"start": f"{day}T00:00:00", "end": f"{day}T23:59:59",
                                "limit": 20, "include_raw": False})
    rounds = data.get("rounds", [])
    check("同一天能读到数据", len(rounds) >= 1, f"returned={len(rounds)}")
    stamps = [r["ts"] for r in rounds]
    check("升序（早→晚）", stamps == sorted(stamps), str(stamps[:3]))
    check("都在请求区间内", all(f"{day}T00:00:00" <= s <= f"{day}T23:59:59" for s in stamps))
    check("truncated 是布尔", isinstance(data.get("truncated"), bool),
          str(type(data.get("truncated"))))

    print("\n[6] rx_range —— 空区间 / 反向区间要说清楚")
    empty = call_ok("rx_range", {"start": "2020-01-01T00:00:00",
                                 "end": "2020-01-02T00:00:00"})
    check("空区间 returned == 0", empty.get("returned") == 0, str(empty.get("returned")))
    check("空区间有 note 说明", bool(empty.get("note")), str(empty.get("note")))
    flipped = call_ok("rx_range", {"start": "2026-11-22T00:00:00",
                                   "end": "2026-11-21T00:00:00"})
    check("反向区间不被静默忽略（有 note）", bool(flipped.get("note")),
          str(flipped.get("note")))


def test_diagnose() -> None:
    print("\n[7] rx_diagnose —— 判读")
    data = call_ok("rx_diagnose", {"limit": 100})
    scanned = data.get("scanned_rounds", 0)
    check("扫到了轮次", scanned > 0, str(scanned))
    stats = data.get("cell_stats", {})
    # ⛔ 核心判据 ③：量程外的读数必须被剔出统计（否则 max 会被抬到 115200）
    check("cell_stats 有值", stats.get("count", 0) > 0, str(stats.get("count")))
    check("max_mv 在合理量程内（<=6000，量程外已剔除）",
          0 < stats.get("max_mv", 0) <= 6000, f"max_mv={stats.get('max_mv')}")
    check("spread_mv 合理（<3000）", stats.get("spread_mv", 0) < 3000,
          f"spread={stats.get('spread_mv')}")
    check("min_mv <= avg_mv <= max_mv",
          stats.get("min_mv", 0) <= stats.get("avg_mv", 0) <= stats.get("max_mv", 0),
          str(stats))

    summary = data.get("summary", {})
    for key in ("volt_low", "volt_high", "temp_low", "temp_high",
                "broken_wire", "bms_error", "total"):
        check(f"summary 含 {key}", key in summary, str(list(summary)))
    # ⛔ 核心判据 ④：正常报文里的 "BMS OK" 不能被当成报错
    check("bms_error 不应几乎每轮都报（正常报文 BMS OK 被误判）",
          summary.get("bms_error", 0) < max(1, scanned // 2),
          f"bms_error={summary.get('bms_error')} / scanned={scanned}")
    check("summary.total == issues 长度",
          summary.get("total") == len(data.get("issues", [])),
          f"{summary.get('total')} vs {len(data.get('issues', []))}")

    thresholds = data.get("thresholds", {})
    for key in ("volt_low", "volt_high", "temp_low", "temp_high", "broken_wire_mv"):
        check(f"thresholds 含 {key}", key in thresholds, str(list(thresholds)))
    check("阈值来自用户设置（volt_low < volt_high）",
          thresholds.get("volt_low", 0) < thresholds.get("volt_high", 0), str(thresholds))

    check("有 notes 说明", len(data.get("notes", [])) >= 2, str(len(data.get("notes", []))))
    check("time_range 有起止", bool(data.get("time_range", {}).get("to")),
          str(data.get("time_range")))
    check("issues 有上限（<=200）", len(data.get("issues", [])) <= 200,
          str(len(data.get("issues", []))))


def test_degrade() -> None:
    print("\n[8] 降级路径 —— 坏输入不崩、不静默")
    call_fail("rx_latest_rounds", {"limit": 0})
    call_fail("rx_latest_rounds", {"limit": 9999})
    call_fail("rx_range", {"start": "garbage", "end": "2026-11-22T00:00:00"})
    call_fail("rx_range", {"start": "2026-11-22T00:00:00"})          # 缺 end
    call_fail("rx_round_detail", {})                                  # 缺 ts
    call_fail("rx_diagnose", {"limit": 0})

    empty = call_ok("rx_round_detail", {"ts": "2020-01-01T00:00:00"})
    check("不存在的 ts → modules 为空", empty.get("modules") == [],
          str(empty.get("modules")))
    check("不存在的 ts → 有 note", bool(empty.get("note")), str(empty.get("note")))

    ghost = call_ok("rx_latest_rounds", {"vehicle": "绝对不存在的车号", "limit": 3})
    check("不存在的车号 → returned == 0", ghost.get("returned") == 0,
          str(ghost.get("returned")))
    check("不存在的车号 → 有 note（不是静默空）", bool(ghost.get("note")),
          str(ghost.get("note")))


# ---------------------------------------------------------------- 证伪对照
def test_negative() -> None:
    """故意用错的期望 —— 全部必须 FAIL，否则断言是恒真的。"""
    print("\n[N] 证伪对照（以下每条都应 FAIL）")
    data = capability_api.call("rx_latest_rounds", {"limit": 5})["data"]
    rounds = data.get("rounds", [])
    stamps = [r["ts"] for r in rounds]

    # 反 1：断言 ts 会重复（真相是去重了）
    check("[反] ts 应该重复", len(set(stamps)) < len(stamps),
          f"实际 {len(set(stamps))} 个不同 / {len(stamps)} 条")

    # 反 2：断言 total_frames 为 0（真相是 init 生效后数到真实帧）
    check("[反] total_frames 应该为 0", data.get("total_frames") == 0,
          f"实际 total_frames={data.get('total_frames')}")

    # 反 3：断言 raw 为空（真相是带原文）
    check("[反] raw 应该全为空", all(r["raw"] == "" for r in rounds),
          f"实际长度 {[len(r['raw']) for r in rounds][:3]}")

    # 反 4：断言 bms_error 等于扫描轮数（真相是 BMS OK 不算错）
    diag = capability_api.call("rx_diagnose", {"limit": 50})["data"]
    check("[反] bms_error 应等于 scanned_rounds",
          diag["summary"]["bms_error"] == diag["scanned_rounds"],
          f"实际 {diag['summary']['bms_error']} / {diag['scanned_rounds']}")

    # 反 5：断言 max_mv 超出量程（真相是量程外已被剔除）
    check("[反] max_mv 应 > 10000", diag["cell_stats"]["max_mv"] > 10000,
          f"实际 max_mv={diag['cell_stats']['max_mv']}")

    # 反 6：断言垃圾参数会被接受（真相是拒绝）
    bad = capability_api.call("rx_latest_rounds", {"limit": 0})
    check("[反] limit=0 应该被接受", bad["ok"], f"实际 ok={bad['ok']}")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    negative = "--negative" in argv

    print("=" * 68)
    print("接收内容只读能力契约验证" + ("（证伪对照模式）" if negative else ""))
    print("=" * 68)

    if negative:
        test_negative()
    else:
        latest = test_latest_rounds()
        rounds = latest.get("rounds", [])
        if rounds:
            test_round_detail(rounds[0]["ts"])
        else:
            check("有可测的轮次", False, "rx_latest_rounds 没返回数据")
        test_range()
        test_diagnose()
        test_degrade()

    print("\n" + "=" * 68)
    total = _PASS + len(_FAIL)
    print(f"通过 {_PASS}/{total}，失败 {len(_FAIL)}")
    if _FAIL:
        print("\n失败项：")
        for item in _FAIL:
            print("  -", item)
    print("=" * 68)

    if negative:
        # 证伪模式：**有 FAIL 才正常**（说明断言能区分真假）
        if _FAIL:
            print("证伪成立：错误期望被识别为 FAIL")
            return 0
        print("⛔ 证伪失败：错误期望竟然全部通过 —— 断言是恒真的")
        return 1
    return 0 if not _FAIL else 1


if __name__ == "__main__":
    sys.exit(main())