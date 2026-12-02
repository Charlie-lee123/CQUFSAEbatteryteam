# -*- coding: utf-8 -*-
"""刷新 v3.0 Release 的**发布日期**（让它显示 2026-12-02 而不是 2026-11-27）。

背景：用户明确「3.0 版本其实是今天正式发布的」。README 里的日期已经改成
2026-12-02，但 GitHub Release 页面顶上那行「published」还是旧的 11-27，
两处对不上。

⛔ 为什么不用「删了重建」：那样要重新上传 48MB + 49MB 两个资产，本机代理
   本来就间歇性 502，一旦上传失败就留下一个**没有资产的发布页**——比日期不对
   严重得多。
✅ 改用 draft 往返：`PATCH {draft:true}` → `PATCH {draft:false}`。GitHub 在
   草稿转为发布时会把 `published_at` 刷成当前时刻，而**资产、tag、说明全部保留**。
   草稿态只持续几秒，期间页面 404，属可接受。

用法（不传 --yes 只预览）：
    .venv\\Scripts\\python.exe devtools/_refresh_release_date.py --yes
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

if str(ROOT / "devtools") not in sys.path:
    sys.path.insert(0, str(ROOT / "devtools"))

import _github_release as gr  # noqa: E402

TAG = "v3.0"


def main(argv: list[str]) -> int:
    apply_changes = "--yes" in argv
    token = gr.get_token()
    op = gr.opener()

    # ⛔ gr.api() 返回的是 (status, data)，不是 data —— 别按直觉索引
    _st, rel = gr.with_retry(op, token, f"{gr.API}/releases/tags/{TAG}")
    rel_id = rel["id"]
    print(f"Release id={rel_id}  tag={rel['tag_name']}")
    print(f"  当前 published_at = {rel.get('published_at')}")
    print(f"  当前 created_at   = {rel.get('created_at')}")
    assets = [(a["name"], a["size"]) for a in rel.get("assets", [])]
    print(f"  资产 {len(assets)} 个：{assets}")
    if len(assets) != 2:
        print("⛔ 资产不是 2 个，先别动 —— 可能是上传没完成")
        return 2

    if not apply_changes:
        print("\n（预览模式，未做任何修改。加 --yes 执行）")
        return 0

    print("\n[1/3] 转为草稿 …")
    gr.with_retry(op, token, f"{gr.API}/releases/{rel_id}", method="PATCH",
                  data={"draft": True})
    # 草稿态需要短暂稳定，否则紧接着的 publish 可能读到旧状态
    time.sleep(2)

    print("[2/3] 重新发布（published_at 会被刷成此刻）…")
    _st2, back = gr.with_retry(op, token, f"{gr.API}/releases/{rel_id}",
                               method="PATCH", data={"draft": False})
    print(f"      新 published_at = {back.get('published_at')}")

    print("[3/3] 复核资产与 latest …")
    _st3, after = gr.with_retry(op, token, f"{gr.API}/releases/{rel_id}")
    sizes = {a["name"]: a["size"] for a in after.get("assets", [])}
    ok = True
    for name, size in assets:
        same = sizes.get(name) == size
        print(f"      {name}: {sizes.get(name)} B  {'✓' if same else '✗ 变了'}")
        ok = ok and same
    _st4, latest = gr.with_retry(op, token, f"{gr.API}/releases/latest")
    print(f"      latest 指向: {latest['tag_name']}（期望 {TAG}）")
    ok = ok and latest["tag_name"] == TAG

    print("\n" + ("OK  发布日期已刷新，资产完好" if ok else "✗ 有异常"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
