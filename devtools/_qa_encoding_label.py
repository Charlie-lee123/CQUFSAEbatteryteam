"""一次性验证：接收区「编码」标签的 QSS 定点规则 token 已正确替换。

只 import ui_theme 调 stylesheet()，不开主窗口、不碰 QSettings。
运行：QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe devtools/_qa_encoding_label.py
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

# 必须先设平台插件，ui_theme 在 import 时就会拉起 PySide6 的 QColor。
os.environ["QT_QPA_PLATFORM"] = "offscreen"

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import ui_theme  # noqa: E402

LOG = ROOT / "_check" / "qa_encoding_label.log"
lines: list[str] = []


def record(msg: str) -> None:
    print(msg, flush=True)
    lines.append(msg)


def main() -> int:
    qss = ui_theme.stylesheet()
    ok = True

    # 1) 全文不得残留任何未替换的 @token@，否则其后所有样式静默失效。
    leftovers = sorted(set(re.findall(r"@[A-Za-z0-9_]+@", qss)))
    if leftovers:
        ok = False
        record(f"FAIL 未替换 token: {leftovers}")
    else:
        record("PASS 全文无未替换 @token@")

    # 2) QLabel#rxOptLabel 段必须存在，且是替换后的字面值（400 / 十六进制色）。
    m = re.search(r"QLabel#rxOptLabel\s*\{([^}]*)\}", qss)
    if not m:
        ok = False
        record("FAIL 找不到 QLabel#rxOptLabel 规则")
    else:
        block = m.group(1)
        record(f"规则体: {' '.join(block.split())}")
        if not re.search(r"font-weight\s*:\s*400\s*;", block):
            ok = False
            record("FAIL font-weight 不是 400")
        else:
            record("PASS font-weight: 400")
        cm = re.search(r"color\s*:\s*(#[0-9A-Fa-f]{3,8})\s*;", block)
        if not cm:
            ok = False
            record("FAIL color 不是替换后的十六进制值（疑似残留 token）")
        else:
            record(f"PASS color 已替换为 {cm.group(1)}")

    record("RESULT: " + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    code = main()
    LOG.parent.mkdir(parents=True, exist_ok=True)
    LOG.write_text("\n".join(lines) + "\n", encoding="utf-8")
    raise SystemExit(code)
