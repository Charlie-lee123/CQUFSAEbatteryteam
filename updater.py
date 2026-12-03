# -*- coding: utf-8 -*-
r"""检查更新与自动更新：多源版本检测、更新提示弹窗、下载校验与静默替换。

设计要点（用户 2026-10-12 点名）：
- 无代理/无法直连 GitHub 的网络也要能检测与下载 —— 版本与下载都走"源链"：
  jsDelivr CDN → ghfast/gh-proxy 镜像 → GitHub 直连（开着代理的用户走最后一
  级照样通），前一级失败自动回退到下一级，整条链再重试一轮。
- 完整性校验：仓库根目录的 version.py 里带 `LATEST_EXE_SHA256`（发布脚本在
  发布时写入），下载完成后先校验哈希再安装；拿不到哈希时退回大小比对。
- 静默更新：下载好的新 exe 以 `--apply-update <目标路径>` 自举——它等旧实例
  退出后用自己覆盖目标 exe 再重启（onefile exe 不能覆盖正在运行的自己，
  借"新进程复制自己"绕开；详见 main._run_apply_update）。
- 配置保留：所有配置都在注册表 QSettings（HKCU\Software\MimoWorks\...），
  日志在 ~/.serialassistant —— 更新只替换 exe 文件，配置天然不丢；语义变更
  走 customization.migrate_defaults() 的兼容迁移。
"""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

from PySide6.QtCore import (
    QObject, QTimer, QUrl, Signal,
)
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import (
    QNetworkAccessManager, QNetworkReply, QNetworkRequest,
)
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QProgressBar, QVBoxLayout, QWidget,
)

import app_log
from ui_controls import InkButton
from ui_theme import GAP, ui_font

SOURCE_TIMEOUT_MS = 4000         # 版本检测**单源**超时（并行测速，不用等满）
CHECK_PASSES = 2                 # 整条源链的重试轮数
# 第一条有效结果回来后再等这么久，把同期到达的答案收集齐，取**版本号最高**的那条。
# 为什么要窗口（2026-10-25）：jsDelivr 的边沿缓存会滞后几分钟到几小时（发布后仍返回
# 上一版的 version.py），而它的响应往往最快 —— "先回者胜"就会拿到陈旧版本号，
# 用户点检查更新看到"已是最新"却拉不到包。窗口只有 300ms，代价远小于收益。
PICK_GRACE_MS = 300
# `@main` 解析的缓存 TTL（实测响应头 s-maxage=43200 = 12h）内，jsDelivr 可能仍返回
# 上一版 version.py。检测时额外并行发一条"GitHub API 查 version.py 最新 commit sha
# → jsDelivr `@sha` 取内容"的精确链：`@<sha>` 的缓存是**按内容寻址、永不过期**的，
# 拿到的必然是 origin 当时的真实内容。这是 2026-11-26 根治 jsDelivr 误报的第二道
# 防线（第一道是发布脚本主动 purge，见 devtools/_github_release.py 第 4 步）。
SHA_SOURCE_TIMEOUT_MS = 4500
# 代理策略层：系统代理 → 本机 Clash → 直连。全并行仍拿不到版本时逐层切，
# 每层只跑 CHECK_PASSES 轮；最坏 ≈ 3 × 4.8s，典型 1s 内。
CLASH_PROXY = ("127.0.0.1", 7897)
STALL_MS = 8000                  # 下载"多久没有任何新字节"就换源
# 同时抢跑的下载源数：2 条（内存峰值 ≈ 2×包体）。再大收益递减、峰值内存翻倍。
RACERS_PER_BATCH = 2



# ------------------------------------------------------------------ 镜像表
#
# GitHub 的 release 资产在国内直连基本拉不动，实际都走"前缀式"加速镜像：
#
#     https://<镜像>/https://github.com/<owner>/<repo>/releases/download/...
#
# 这些镜像**都有随时挂掉/限速的可能**，所以这里不是"选一条最靠谱"，而是：
#   ① 版本检测：**所有源并行发**，谁先回有效内容就用谁（顺手完成测速）；
#   ② 下载：用刚才测出来的最快镜像起跑，**卡住 8 秒没新字节就换下一条**。
# 多列几条的意义在于"总有一条活着"，而不是指望某一条永远在。
#
# ⛔ 定期体检（最近一次 2026-12-03，无代理实测 14 条候选）：
#    活着：gh-proxy.com（最快）、gh-proxy.org、ghfast.top
#    已死：hub.gitmirror.com、gitdl.cn（**域名根本解析不到**）、
#          ghproxy.net（HTTP 500）、gh.llkk.cc / github.moeyy.xyz / ghproxy.cc /
#          gh.xxooo.cf / gh.97ly.top / ghp.ci / gh.api.99988866.xyz（DNS 无记录）
#    死源留在表里的代价不是"多试一次"：每一条都要等满 STALL_MS 才判死，
#    三条一起就是让用户白等 24 秒，还可能撞上停滞死锁（见 UpdateDialog._on_stall）。
#    加源前请先用真实资产地址跑一次 206 校验，别凭印象。
MIRROR_PREFIXES = (
    "https://gh-proxy.com/",
    "https://gh-proxy.org/",
    "https://ghfast.top/",
)

# 本次会话里测出来的最快镜像前缀（UpdateChecker 命中镜像源时更新）。
# 下载从它起跑；没有就按 MIRROR_PREFIXES 的默认顺序。
_BEST_PREFIX: str | None = None


def best_prefix() -> str | None:
    return _BEST_PREFIX


def note_best_prefix(prefix: str | None) -> None:
    """记下本次测速最快的镜像（供下载起跑用；空值忽略）。"""
    global _BEST_PREFIX
    if prefix:
        _BEST_PREFIX = prefix


def _OWNER_REPO() -> str:
    from version import OWNER_REPO
    return OWNER_REPO


def version_sources() -> tuple:
    """版本检测源（名字, url, 解析器, 镜像前缀）—— **并行**发，先回者胜。

    ① jsDelivr 三个边缘节点（国内可直连，仓库根目录的 version.py）
    ② 各镜像加速的 GitHub raw（前缀见 MIRROR_PREFIXES）
    ③ GitHub raw 直连（开着代理的用户）
    ④ GitHub API 标签列表（兜底；只有版本号、没有哈希）
    ⑤ GitHub API 查 version.py 最新 commit → jsDelivr `@sha` 取内容（缓存按
       内容寻址、永不过期，见 SHA_SOURCE_TIMEOUT_MS 的长注释）
    """
    repo = _OWNER_REPO()
    raw = f"https://raw.githubusercontent.com/{repo}/main/version.py"
    out = [
        ("jsDelivr", f"https://cdn.jsdelivr.net/gh/{repo}@main/version.py",
         parse_version_file, None),
        ("jsDelivr-fastly", f"https://fastly.jsdelivr.net/gh/{repo}@main/version.py",
         parse_version_file, None),
        ("jsDelivr-gcore", f"https://gcore.jsdelivr.net/gh/{repo}@main/version.py",
         parse_version_file, None),
    ]
    for prefix in MIRROR_PREFIXES:
        host = prefix.rstrip("/").split("//", 1)[-1]
        out.append((host, f"{prefix}{raw}", parse_version_file, prefix))
    out.append(("GitHub raw", raw, parse_version_file, None))
    out.append(("GitHub API", f"https://api.github.com/repos/{repo}/tags",
                parse_tags_json, None))
    # ⑤ 精确链：先查 version.py 的最新 commit sha，再按 sha 从 jsDelivr 取内容。
    #    两跳，所以单列一条源、由 _launch_pass 特殊处理（见 _on_one 的 sha 分支）。
    out.append(("jsDelivr-sha", f"https://api.github.com/repos/{repo}/commits"
                f"?path=version.py&per_page=1",
                parse_commits_json, None))
    return tuple(out)


def release_download_urls(tag: str, asset: str | None = None) -> tuple:
    """某版本资产的下载源链：**测速最快的镜像在前**，其余镜像随后，直连兜底。"""
    from version import ASSET_NAME
    asset = asset or ASSET_NAME
    repo = _OWNER_REPO()
    direct = f"https://github.com/{repo}/releases/download/{tag}/{asset}"
    prefixes = list(MIRROR_PREFIXES)
    best = best_prefix()
    if best in prefixes:
        prefixes.remove(best)
        prefixes.insert(0, best)
    return tuple([f"{p}{direct}" for p in prefixes] + [direct])


def setup_asset_name(version: str) -> str:
    """某版本安装包在 Release 里的资产名，如 ``SerialAssistant-setup-1.8.exe``。"""
    from version import SETUP_ASSET_PREFIX, SETUP_ASSET_SUFFIX
    return f"{SETUP_ASSET_PREFIX}{version}{SETUP_ASSET_SUFFIX}"


# 「应用和功能」里可能出现的显示名片段：改名前后 + 英文名。
# ⛔ 改名后新装的 DisplayName 是「CQUFSAE串口助手」，只认旧名会让安装版
#    把自己判成免安装版（更新时去静默替换 Program Files 里的 exe，必失败）。
INSTALL_DISPLAY_NAMES = ("串口助手", "串口调试助手", "SerialAssistant")   # 旧名兼容


def is_installed() -> bool:
    """当前是不是"安装版"（第 5 项：安装器接管更新的判据）。

    Inno Setup 会在安装目录写 `unins000.exe`，并在
    ``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\<AppId>_is1``
    下登记 InstallLocation。装了安装版就走"下载 setup → 运行它 → 由安装向导
    接管覆盖"，否则（免安装单文件版）走原来的静默替换 exe。
    """
    import os
    import sys
    exe_dir = os.path.dirname(os.path.abspath(sys.executable))
    for name in ("unins000.exe", "unins001.exe"):
        if os.path.exists(os.path.join(exe_dir, name)):
            return True
    return False


def installed_location() -> str | None:
    """从注册表读安装版的安装目录（读不到返回 None）。"""
    import winreg
    key = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, key)
    except OSError:
        return None
    try:
        index = 0
        while True:
            try:
                sub = winreg.EnumKey(root, index)
            except OSError:
                return None
            index += 1
            try:
                with winreg.OpenKey(root, sub) as item:
                    name = _reg_value(item, "DisplayName") or ""
                    # ⛔ 三个名字都要认：改名后**新装**的 DisplayName 是
                    #    「CQUFSAE串口助手」（不含"调试助手"），只认旧名会让
                    #    安装版把自己判成免安装版 → 更新时去静默替换 Program Files
                    #    里的 exe，必然失败（2026-10-30 独立验收揪出来的）。
                    if any(key in name for key in INSTALL_DISPLAY_NAMES):
                        location = _reg_value(item, "InstallLocation")
                        if location:
                            return location
            except OSError:
                continue
    finally:
        root.Close()


def _reg_value(key, name: str) -> str | None:
    import winreg
    try:
        value, _kind = winreg.QueryValueEx(key, name)
        return str(value) if value else None
    except OSError:
        return None


def update_asset_and_hash(info: dict) -> tuple[str | None, str | None]:
    """按"是否安装版"挑这次要下的资产与对应哈希。

    安装版下安装包（``SerialAssistant-setup-x.y.exe``）、校验 ``LATEST_SETUP_SHA256``；
    免安装版下 ``SerialAssistant.exe``、校验 ``LATEST_EXE_SHA256``。
    返回 ``(asset, sha256)``，任何一项拿不到就回 None（由调用方退回默认）。
    """
    import version
    if is_installed():
        return (setup_asset_name(info.get("version", "")),
                info.get("setup_sha256") or None)
    return (version.ASSET_NAME, info.get("sha256") or None)


# ------------------------------------------------------------------ 解析器

def version_tuple(s: str) -> tuple:
    """版本号字符串 → 可比较的整数元组（"1.10" 排在 "1.9" 后面）。"""
    return tuple(int(p) for p in str(s).split(".") if p.isdigit())


def _hash_assignment(text: str, name: str) -> str | None:
    """从 version.py 里取出某个哈希常量 —— **单行与多行写法都要认**。

    ⛔⛔ 这里踩过一次致命坑（2026-12-03，用户报「更新下载不了」）：
    原来只写了单行正则 ``^NAME\\s*=\\s*"([0-9a-f]{64})"``，而 version.py 里的
    哈希在 5eae117 被改成更易读的多行形式::

        LATEST_EXE_SHA256 = (
            "db5f019e…"
        )

    解析器于是**静默返回 None**（不是报错！），下载侧 `verify_integrity` 拿到
    ``sha256=None``、``size=None`` 就判"服务端没有提供本版的校验值"，于是
    **每一个源都要先下完整个 48MB、再被判不合格丢弃**。用户侧表现就是
    「下载不了」——而且永远下不完。规则：解析失败必须能被发现，别靠格式约定。

    兼容策略（向前+向后）：``NAME = "..."``、``NAME = (\\n "...")``、
    ``NAME = ["..."]`` 三种都吃；引号内外空白、单双引号都容忍。
    """
    import re
    # 先定位赋值号右侧的"整个表达式"（到同深度的右括号/行尾为止），再从中挑哈希。
    # 不直接对整个文件做 DOTALL 匹配：那样越界太容易，一个坏文件能把别的常量吞进来。
    head = re.search(rf'^\s*{name}\s*=\s*', text, re.M)
    if not head:
        return None
    rest = text[head.end():]
    # 截取候选区：单行取到行尾；以括号/方括号开头则找到配对的那个括号
    opener = rest[:1]
    if opener in ("(", "["):
        closer = ")" if opener == "(" else "]"
        depth = 0
        end = len(rest)
        for i, ch in enumerate(rest):
            if ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        expr = rest[:end]
    else:
        expr = rest.split("\n", 1)[0]
    m = re.search(r'["\']([0-9a-fA-F]{64})["\']', expr)
    return m.group(1).lower() if m else None


def parse_version_file(text: str) -> dict | None:
    """仓库里 version.py 的内容 → {"version", "sha256", "setup_sha256"}。"""
    import re
    m = re.search(r'^VERSION\s*=\s*"(\d+(?:\.\d+)*)"', text, re.M)
    if not m:
        return None
    out = {"version": m.group(1)}
    sha = _hash_assignment(text, "LATEST_EXE_SHA256")
    if sha:
        out["sha256"] = sha
    setup_sha = _hash_assignment(text, "LATEST_SETUP_SHA256")
    if setup_sha:
        out["setup_sha256"] = setup_sha
    return out


def parse_tags_json(text: str) -> dict | None:
    """GitHub tags API 的 JSON → {"version": "1.6"}（按数值取最大）。"""
    import json
    tags = json.loads(text)
    best = None
    for tag in tags:
        name = str(tag.get("name", "")).lstrip("v")
        parts = tuple(int(p) for p in name.split(".") if p.isdigit())
        if parts and (best is None or parts > best[0]):
            best = (parts, name)
    return {"version": best[1]} if best else None


def parse_commits_json(text: str) -> dict | None:
    """GitHub commits API（path=version.py）→ {"version_sha": <最新提交 sha>}。

    只取第一条：API 已按时间倒序。返回的 sha 用于拼 jsDelivr 的 ``@<sha>``
    精确解析路径（缓存按内容寻址，永不过期），**本身不是版本号** —— 由
    :meth:`UpdateChecker._on_one` 识别这个键并补第二跳。
    """
    import json
    commits = json.loads(text)
    if not isinstance(commits, list) or not commits:
        return None
    sha = commits[0].get("sha")
    return {"version_sha": sha} if sha else None


# ------------------------------------------------------------------ 完整性

def verify_integrity(data: bytes, sha256: str | None = None,
                     size: int | None = None) -> tuple[bool, str]:
    """下载内容的完整性校验。返回 (通过, 说明)。"""
    if sha256:
        got = hashlib.sha256(data).hexdigest()
        if got != sha256.lower():
            return (False, f"哈希不符（期望 {sha256[:12]}…，实得 {got[:12]}…）")
        return (True, "SHA256 校验通过")
    if size:
        if len(data) != size:
            return (False, f"大小不符（期望 {size:,} B，实得 {len(data):,} B）")
        return (True, "大小校验通过")
    return (False, "服务端没有提供本版的校验值（可能正在发布），请稍后再试")


def _no_checksum(why: str) -> bool:
    """这句失败原因是不是"压根没有校验值"（换源也没用）？

    单独抽出来是为了别靠中文字符串在别处再写一遍：``verify_integrity`` 那句
    提示语改动时，只有这里需要跟着改。
    """
    return "没有提供本版" in why


def _incomplete(data: bytes, size: int | None) -> bool:
    """这是"还没下完"，还是"下完了但内容不对"？

    ⛔ 两者处置完全不同（2026-12-03 加续传时定的规矩）：
      · **没下完** → 存断点、换源接着下（用户等到的进度不白费）；
      · **下完了但哈希不符** → 内容坏了（镜像返回错误页、被中间人改），
        断点必须丢掉，绝不续传 —— 否则会拿着坏前缀一路拼到底。
    判据只看长度：只有知道总长才能判"中间"。不知道总长时一律当"坏内容"，
    宁可从 0 重下，也不装一个拼出来的坏包。
    """
    return bool(size) and len(data) < size


def parse_apply_update_args(argv) -> str | None:
    """main.py 的 --apply-update <目标exe路径>；没有则 None。"""
    if "--apply-update" not in argv:
        return None
    i = argv.index("--apply-update")
    if i + 1 >= len(argv):
        return None
    return argv[i + 1]


def spawn_apply_update(new_exe: str, target_exe: str) -> None:
    """让**新 exe**自举替换：它等旧实例退出后用自己覆盖目标并重启（见 main）。"""
    import subprocess
    subprocess.Popen([new_exe, "--apply-update", target_exe],
                     cwd=str(Path(new_exe).parent), close_fds=True)


# ------------------------------------------------------------------ 检测器

class UpdateChecker(QObject):
    """多源版本检测：**所有源并行发**，第一条回有效内容的胜出。

    为什么改成并行（2026-10-17，用户："自动更新太慢了"）：原来是"逐源串行 +
    每源 8 秒超时"，国内常见的坏情况是**某条镜像连得上但极慢**——用户要干等
    8 秒才轮到下一条，运气差时 20 秒才拿到版本号。并行之后：
      · 总耗时 ≈ **最快那条源**的耗时（通常 0.3~1.5s），慢的那几条不影响结果；
      · 顺手完成了"测速"——赢的那条就是当前网络下最快的镜像，
        ``note_best_prefix()`` 记下来，下载直接从它起跑；
      · 首轮全挂才会进第二轮（CHECK_PASSES），不会再出现"卡在一条源上"。

    结果信号 ``checked(info)``：info 含 ``version`` / ``sha256`` / ``source``；
    全部失败发 ``failed(reason)``。
    """

    checked = Signal(dict)
    failed = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._nam = QNetworkAccessManager(self)
        self._replies: list = []
        self._pass = 0
        self._layer = 0
        self._done = False
        self._candidates: list = []      # [(version_tuple, info, 到达序号)]
        self._seq = 0
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._on_timeout)
        # 胜出后给镜像留的"报到窗口"（见 _on_one）：整体冠军可能来自 jsDelivr
        # 或直连，这时候还不知道哪条镜像最快 —— 但下载恰恰要用镜像。
        self._grace = QTimer(self)
        self._grace.setSingleShot(True)
        self._grace.timeout.connect(self._abort_all)
        # 结果选择窗口：收齐同期答案，取版本号最高的那条（见 PICK_GRACE_MS）
        self._pick = QTimer(self)
        self._pick.setSingleShot(True)
        self._pick.timeout.connect(self._emit_best)

    def start(self) -> None:
        self._pass = 0
        self._candidates = []
        self._layer = self._first_usable_layer()
        self._apply_proxy_layer()
        self._launch_pass()

    @staticmethod
    def _proxy_alive(host: str, port: int, timeout_ms: int = 350) -> bool:
        """TCP 探一下本机代理端口还活着没（最坏阻塞 timeout_ms）。"""
        from PySide6.QtNetwork import QTcpSocket
        if not host or port <= 0:
            return False
        sock = QTcpSocket()
        sock.connectToHost(host, int(port))
        ok = sock.waitForConnected(timeout_ms)
        sock.abort()
        return ok

    def _first_usable_layer(self) -> int:
        """跳过"系统代理指向一个死掉的本机端口"这一层。

        这台机器上极常见：Clash 关了，但系统代理设置还指着 127.0.0.1:7897 ——
        Qt 对每条源都要等满 4s 才超时，整整白等一轮（4.8s）才轮到下一层。
        开跑前花 ≤350ms 探一下端口，死了就直接从下一层开始。
        """
        try:
            from PySide6.QtNetwork import (QNetworkProxyFactory,
                                           QNetworkProxyQuery)
            proxy = QNetworkProxyFactory.systemProxyForQuery(
                QNetworkProxyQuery(QUrl("https://cdn.jsdelivr.net")))[0]
        except Exception:                 # noqa: BLE001 - 取不到就按"系统代理"跑
            return 0
        if (proxy.type() != 0 and proxy.hostName()   # 0 = NoProxy
                and not self._proxy_alive(proxy.hostName(), proxy.port())):
            # 死代理：本机 Clash 若是同一个端口也一并跳过，直接直连
            clash = CLASH_PROXY
            if (proxy.hostName(), int(proxy.port())) == (clash[0], clash[1]):
                return 2
            return 1
        return 0

    # -- 代理分层 --------------------------------------------------------

    @staticmethod
    def proxy_layers() -> tuple:
        """(层名, 是否指定代理)。0=跟随系统，1=本机 Clash，2=直连。"""
        return (("system", None), ("clash", CLASH_PROXY), ("direct", "no"))

    def _apply_proxy_layer(self) -> None:
        from PySide6.QtNetwork import QNetworkProxy
        _, proxy = self.proxy_layers()[min(self._layer,
                                           len(self.proxy_layers()) - 1)]
        if proxy == "no":
            QNetworkProxy.setApplicationProxy(
                QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
        elif proxy is None:
            QNetworkProxy.setApplicationProxy(
                QNetworkProxy(QNetworkProxy.ProxyType.DefaultProxy))
        else:
            QNetworkProxy.setApplicationProxy(QNetworkProxy(
                QNetworkProxy.ProxyType.HttpProxy, *proxy))

    def _restore_proxy(self) -> None:
        """检查结束把全局代理还原成"跟随系统"（QNetworkProxy 是全局状态）。"""
        from PySide6.QtNetwork import QNetworkProxy
        QNetworkProxy.setApplicationProxy(
            QNetworkProxy(QNetworkProxy.ProxyType.DefaultProxy))

    # -- 内部 ------------------------------------------------------------

    def _launch_pass(self) -> None:
        self._done = False
        self._abort_all()
        for name, url, parser, prefix in version_sources():
            request = QNetworkRequest(QUrl(url))
            request.setTransferTimeout(SOURCE_TIMEOUT_MS)
            request.setAttribute(
                QNetworkRequest.RedirectPolicyAttribute,
                QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
            reply = self._nam.get(request)
            reply.finished.connect(
                lambda r=reply, n=name, p=parser, pre=prefix:
                self._on_one(r, n, p, pre))
            self._replies.append(reply)
        # 整轮兜底：并行也要防止"全部挂起不回调"
        self._timer.start(SOURCE_TIMEOUT_MS + 800)

    def _abort_all(self) -> None:
        self._grace.stop()
        for reply in self._replies:
            try:
                reply.finished.disconnect()
                reply.abort()
                reply.deleteLater()
            except (RuntimeError, TypeError):
                pass
        self._replies = []

    def _on_one(self, reply, name: str, parser, prefix: str | None) -> None:
        if self._done:
            # 已经有源赢了：剩下的回应只用来"认一下最快的镜像"，不参与结果
            if prefix and reply.error() == QNetworkReply.NetworkError.NoError:
                note_best_prefix(prefix)
            return
        data = bytes(reply.readAll())
        error = reply.error()
        if error != QNetworkReply.NetworkError.NoError or not data:
            return                      # 这条不行：等别的源，全部失败由 _on_timeout 收尾
        try:
            info = parser(data.decode("utf-8", errors="replace"))
        except Exception:
            info = None
        if not info:
            if prefix:
                note_best_prefix(prefix)   # 活着就算数（即使这一版解析不出）
            return
        if info.get("version_sha") and not info.get("version"):
            # 精确链第一跳（2026-11-26）：拿到 version.py 最新 commit sha，
            # 二跳按 @sha 取内容 —— @<sha> 的缓存按内容寻址、永不过期，
            # @main 被 CDN 钉在旧版（s-maxage=43200）时它是唯一说真话的源。
            self._fetch_sha_version(info["version_sha"])
            return
        if not info.get("version"):
            if prefix:
                note_best_prefix(prefix)
            return
        info.setdefault("sha256", None)
        info.setdefault("setup_sha256", None)
        info["source"] = name
        if prefix:
            note_best_prefix(prefix)
        # 不立刻发射：开一个 PICK_GRACE_MS 的窗口把同期答案收齐，再取版本号最高的
        # 那条（jsDelivr 边沿缓存滞后时，靠这个窗口让镜像的正确答案盖过它）。
        prev_max = max((c[0] for c in self._candidates), default=())
        self._candidates.append((version_tuple(info["version"]), info,
                                 self._seq, prefix))
        self._seq += 1
        self._timer.stop()               # 已有结果，别让"整轮兜底"再来打断
        if version_tuple(info["version"]) > prev_max:
            # 出现了**更高**的版本号：重开一次选择窗口（QTimer.start 对在跑的
            # 计时器就是重启），给慢一步的 @sha 精确链 / 慢镜像留报到时间 ——
            # 别让"先到的旧版"在 300ms 后锁死结果。
            self._pick.start(PICK_GRACE_MS)
        elif not self._pick.isActive():
            self._pick.start(PICK_GRACE_MS)

    def _fetch_sha_version(self, sha: str) -> None:
        """精确链第二跳：按 commit sha 从 jsDelivr 取 version.py。

        ``@<sha>`` 的 CDN 缓存键就是这份内容本身（sha 变 = URL 变），不存在
        "缓存了旧版"的问题；这条失败就失败，其余源照常兜底。
        """
        if self._done:
            return
        repo = _OWNER_REPO()
        url = f"https://cdn.jsdelivr.net/gh/{repo}@{sha}/version.py"
        request = QNetworkRequest(QUrl(url))
        request.setTransferTimeout(SHA_SOURCE_TIMEOUT_MS)
        request.setAttribute(
            QNetworkRequest.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
        reply = self._nam.get(request)
        self._replies.append(reply)      # 挂进统一清单，_abort_all 能正确掐掉它
        reply.finished.connect(
            lambda r=reply: self._on_one(r, "jsDelivr@sha",
                                         parse_version_file, None))

    def _emit_best(self) -> None:
        """窗口到点：取版本号最高者（同版本取先到的），发结果。

        ⛔ 同版本候选间要**补哈希**（2026-11-26）：tags API 只有版本号没有
        sha256 —— 若它恰好与 version.py 源并列同版本且先到，胜出的 info 就缺
        哈希，下载完无法校验（"报了新版却装不上"，误报的孪生缺陷）。补齐规则：
        同版本、有该哈希的候选里，``jsDelivr@sha``（按 commit 寻址、内容最
        权威）优先，其余按到达序取第一个有值的。
        """
        if self._done or not self._candidates:
            return
        self._done = True
        self._pick.stop()
        self._timer.stop()
        winner = max(self._candidates, key=lambda c: (c[0], -c[2]))
        info = winner[1]
        for key in ("sha256", "setup_sha256"):
            if info.get(key):
                continue
            same = [c[1] for c in self._candidates
                    if c[0] == winner[0] and c[1] is not info and c[1].get(key)]
            if not same:
                continue
            best = next((c for c in same if c.get("source") == "jsDelivr@sha"),
                        same[0])
            info[key] = best[key]
        self._candidates = []
        self._restore_proxy()
        self.checked.emit(info)
        # 镜像再留 400ms 的报到窗口：赢家若不是镜像，还得靠它认一条最快的下载源
        if winner[3] is None:
            self._grace.start(400)
        else:
            self._abort_all()

    def _on_timeout(self) -> None:
        if self._done:
            return
        self._pass += 1
        self._abort_all()
        if self._pass >= CHECK_PASSES:
            # 这一层（系统代理）跑完还没结果 → 换下一层：本机 Clash → 直连
            if self._layer + 1 < len(self.proxy_layers()):
                self._layer += 1
                self._pass = 0
                self._apply_proxy_layer()
                self._launch_pass()
                return
            self._done = True
            self._restore_proxy()
            self.failed.emit("所有版本源都不可达（镜像、直连、本机代理都试过）")
            return
        self._launch_pass()


# ------------------------------------------------------------------ 弹窗

class UpdateDialog(QDialog):
    """更新提示弹窗：三个选项 + 下载进度，样式全部复用全局 QSS 与现有控件。

    - 「立即更新」：多源下载（镜像加速在前）→ 哈希/大小校验 → 自举替换重启。
      开着代理的用户走源链里的 GitHub 直连照样通；下载失败自动重试并回退。
    - 「暂不更新」：关闭弹窗；``dismissed_session`` 置 True，本次会话内
      自动检查不再弹（手动"检查更新"不受影响）。
    - 「前往 GitHub 仓库」：系统默认浏览器打开仓库主页。
    """

    dismissed_session = Signal()

    def __init__(self, latest: str, current: str, sha256: str | None = None,
                 size: int | None = None, tag: str | None = None,
                 auto: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("发现新版本")
        self.setModal(True)
        self.setMinimumWidth(460)
        self._latest = latest
        self._size = size
        self._tag = tag or f"v{latest}"
        self._auto = auto
        self._frozen = bool(getattr(sys_frozen(), "frozen", False))
        # 安装版 → 下载安装包、交安装向导接管；免安装版 → 下载 exe 静默替换。
        self._is_setup = self._frozen and is_installed()
        # ⛔ 校验口径 = **远端 version.py 里这一版的哈希**（调用方经
        #    `update_asset_and_hash(info)` 按"安装版/免安装版"挑好传进来）。
        #    这里曾经在安装版分支覆盖成 `version.LATEST_SETUP_SHA256` —— 那是
        #    **当前运行版本**的常量，拿它校验"下一版"的安装包必然不符：整条下载
        #    源链试完一遍后报"所有下载源都失败了"（2026-10-24 静态审查揪出来的
        #    必然触发缺陷）。本地常量只在本版本自己发布时等于正确值，永远不能
        #    用来校验新版本。
        self._sha256 = sha256 or None
        self._nam = QNetworkAccessManager(self)
        # 多源抢跑：urls 是本次源链，racers/recv 每条在跑源各一份缓冲与计数
        self._urls: tuple = ()
        self._next_idx = 0
        self._racers: dict = {}
        self._recv: dict = {}
        # 跨源续传（2026-12-03）：_partial 是"已经确认可用"的前缀，
        # _partial_len 是它的长度；_resume_from 记录每条源是从哪个偏移起下的。
        self._partial = bytearray()
        self._partial_len = 0
        self._resume_from: dict = {}
        # 卡源看门狗：镜像"连上了但不给数据"是最常见的坑（TCP 通、字节不来），
        # 没有它的话下载会一直挂在那条源上，用户只能看着进度条不动。
        self._stall = QTimer(self)
        self._stall.setSingleShot(True)
        self._stall.timeout.connect(self._on_stall)

        root = QVBoxLayout(self)
        root.setContentsMargins(GAP + 6, GAP + 6, GAP + 6, GAP + 6)
        root.setSpacing(GAP)

        title = QLabel(f"发现新版本 v{latest}")
        title.setFont(ui_font(15.0))
        title.setObjectName("dialogTitle")
        root.addWidget(title)

        if self._is_setup:
            note = ("将下载安装包并启动安装向导（可自选安装位置，"
                    "自动创建桌面快捷方式）。你的设置与日志都会保留。")
        else:
            note = "更新只替换程序文件，你的所有设置都会保留。"
        info = QLabel(f"当前版本 v{current}　→　新版本 v{latest}\n" + note)
        info.setFont(ui_font(11.0))
        info.setWordWrap(True)
        root.addWidget(info)

        self._status = QLabel("")
        self._status.setFont(ui_font(10.5))
        self._status.setWordWrap(True)
        root.addWidget(self._status)

        self._progress = QProgressBar()
        self._progress.setTextVisible(False)
        self._progress.setRange(0, 100)
        self._progress.setValue(0)
        self._progress.hide()
        root.addWidget(self._progress)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        self._btn_repo = InkButton("前往 GitHub 仓库", variant="ghost")
        self._btn_repo.clicked.connect(self._open_repo)
        self._btn_later = InkButton("暂不更新", variant="ghost")
        self._btn_later.clicked.connect(self._later)
        self._btn_now = InkButton("立即更新", variant="primary")
        self._btn_now.clicked.connect(self._update_now)
        if not self._frozen:
            # 开发环境（python main.py）没有可替换的 exe —— 不提供自更新
            self._btn_now.setEnabled(False)
            self._btn_now.setToolTip("开发环境不可用（未打包）")
        buttons.addWidget(self._btn_repo)
        buttons.addStretch(1)
        buttons.addWidget(self._btn_later)
        buttons.addWidget(self._btn_now)
        root.addLayout(buttons)

    # -- 三个选项 --------------------------------------------------------

    def _open_repo(self) -> None:
        from version import REPO_URL
        QDesktopServices.openUrl(QUrl(REPO_URL))

    def _later(self) -> None:
        self.dismissed_session.emit()
        self.reject()

    def _update_now(self) -> None:
        if not self._frozen:
            return
        self._urls = release_download_urls(
            self._tag,
            setup_asset_name(self._latest) if self._is_setup else None)
        self._next_idx = 0
        self._racers = {}                # QNetworkReply -> bytearray（各源独立缓冲）
        self._recv = {}                  # QNetworkReply -> 已收字节数（给进度条挑"领先者"）
        self._partial = bytearray()      # 跨源续传：已确认的前缀
        self._partial_len = 0
        self._resume_from = {}
        self._btn_now.setEnabled(False)
        self._btn_later.setEnabled(False)
        self._btn_repo.setEnabled(False)
        self._progress.show()
        self._progress.setValue(0)
        self._progress.setRange(0, 100)
        self._status.setText("正在下载更新包（多源并行抢跑）…")
        self._start_batch()

    # -- 下载：多源并行抢跑 ------------------------------------------------

    def _start_batch(self) -> None:
        """从源链里取下一批（最多 RACERS_PER_BATCH 条）同时开跑。

        ⚠️ 为什么并行（2026-10-25，用户："不开代理也要快"）：镜像之间速度能差
        一个数量级，而"谁快"事先不知道（测速只覆盖版本文件、不代表 30MB 资产的
        吞吐）。串行时一旦第一条慢，用户就得盯着进度条干等（旧逻辑靠 8 秒看门狗
        兜，仍然要浪费 8 秒）。现在同时起两条、谁先下完谁算数，另一条立即中断。
        内存代价：2 × 包体（约 60MB）峰值，下完立刻释放。

        ⛔ 源链只往前走、**不回绕**（2026-12-03）：旧逻辑在链尾把
        ``_next_idx`` 清零重来，等于把刚被判死的源再下一遍 —— 配上停滞看门狗
        就是"永远在下、永远下不完"。现在 ``_next_idx`` 一旦超过链长就彻底
        判失败，让用户看到明确原因。
        """
        if self._next_idx >= len(self._urls):
            self._download_failed("所有下载源都失败了（镜像与直连都试过）")
            return
        # ⛔ 续传时**一次只起一条源**（2026-12-03）：断点只有一个，两条源
        #    并行各自从 offset 起跑会各下一份、白费带宽（而且慢网下这恰恰是
        #    用户最缺的资源）。没断点时仍允许并行抢跑——那是"谁快用谁"。
        width = 1 if self._partial_len > 0 else RACERS_PER_BATCH
        batch = self._urls[self._next_idx:self._next_idx + width]
        self._next_idx += len(batch)
        for url in batch:
            self._launch_racer(url)

    def _launch_racer(self, url: str) -> None:
        """起一条下载源。若手上已有"半截包"，就用 Range 只取剩下的部分。

        ⛔ 为什么要跨源续传（2026-12-03，用户："不开代理也要顺利**快速**下载"）：
        国内镜像的单连接吞吐经常只有 60~200KB/s，48MB 要 4~13 分钟；而它随时
        可能中途停住。没有续传时，停一次就得**从 0 重来**（连同 8 秒看门狗等待），
        用户的体感就是"永远下不完"。有续传后进度是单调递增的：换了镜像也从
        断点接着下。

        续传的前提是**字节必须对齐**：保存的半截包 `_partial` 与它的长度
        `_partial_len` 绑定，所有源都追加到同一个缓冲区，因此任一时刻
        ``_partial[:len]`` 就是文件的前 len 字节。用 Range 取 ``len-`` 即可
        无缝接上。若某条源**忽略 Range、回了 200 整包**，那就整包替换缓冲区
        （而不是把整包追加到半截后面 —— 那会拼出一个哈希永远对不上的怪文件）。
        """
        host = url.split("/")[2]
        request = QNetworkRequest(QUrl(url))
        request.setTransferTimeout(0)            # 大文件不设整体超时，靠看门狗换源
        request.setAttribute(QNetworkRequest.RedirectPolicyAttribute,
                             QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
        resume_from = self._partial_len
        if resume_from > 0:
            request.setRawHeader(b"Range", f"bytes={resume_from}-".encode())
        reply = self._nam.get(request)
        # 每条源各自的"本次新增"缓冲：只有胜出/被采纳时才合并进 _partial，
        # 这样并行两路不会互相污染（两路都在写同一个 bytearray 会拼出错位数据）。
        self._racers[reply] = bytearray()
        self._recv[reply] = 0
        self._resume_from[reply] = resume_from
        reply.downloadProgress.connect(
            lambda got, total, r=reply: self._on_racer_progress(r, got, total))
        reply.finished.connect(lambda r=reply: self._on_racer_finished(r))
        self._stall.start(STALL_MS)
        if resume_from:
            self._status.setText(
                f"正在续传（已下 {resume_from / 1e6:.1f} MB，{len(self._racers)} 路 · {host}）…")
        else:
            self._status.setText(
                f"正在下载更新（{len(self._racers)} 路并行 · {host}）…")

    def _on_racer_progress(self, reply, received: int, total: int) -> None:
        """进度回调。``received`` 是**本条请求**收到的字节；续传时要加上起点。"""
        if reply not in self._racers:
            return
        self._recv[reply] = max(received, self._recv.get(reply, 0))
        self._stall.start(STALL_MS)              # 有字节进来 = 至少一条活着
        lead_reply = max(self._recv, key=lambda r: self._recv[r])
        lead = self._recv[lead_reply]
        offset = self._resume_from.get(lead_reply, 0)
        # 续传时 total 是"剩余部分"的长度，全局总量 = offset + total
        lead_total = total if received >= lead else 0
        grand_total = (offset + lead_total) if lead_total > 0 else 0
        pos = offset + lead
        if grand_total > 0:
            self._progress.setRange(0, 100)
            self._progress.setValue(min(100, int(pos * 100 / grand_total)))
            self._status.setText(f"正在下载更新… {pos / 1e6:.1f} / "
                                 f"{grand_total / 1e6:.1f} MB"
                                 f"（{len(self._racers)} 路并行）")
        else:
            self._progress.setRange(0, 0)
            self._status.setText(f"正在下载更新… {pos / 1e6:.1f} MB")

    def _on_stall(self) -> None:
        """看门狗：整批连续 STALL_MS 没有新字节 → 全部放弃，换下一批。

        ⛔⛔ 这里曾经是个**必然死锁**（2026-12-03，用户报「下载不了」）：
        原来只调 `_abort_racers()` 就完了 —— 而 `_abort_racers` 会
        `disconnect()` 掉 `finished` 并清空 `_racers`，于是**没有任何代码路径
        能再走到 `_start_batch()`**。表现：状态永远停在「正在下载更新…」、
        进度条定格、三个按钮全禁用，用户只能任务管理器强杀。
        R113 复现：内部三家镜像里有域名已失效的，停滞一旦发生就 100% 撞上。
        规则：凡是"放弃当前批次"的出口，必须同时负责"决定下一步去哪"。
        """
        if not self._racers:
            return
        app_log.info("下载停滞，换下一批源")
        self._abort_racers()
        self._progress.setValue(0)
        self._progress.setRange(0, 100)
        self._start_batch()

    def _abort_racers(self, keep_partial: bool = True) -> None:
        """掐掉所有在跑的源。``keep_partial=False`` 用于"已成功/已放弃"的收尾。

        ⛔ 掐之前必须先把已收到的字节**存进断点**（`keep_partial=True`）：
        这是续传能接上的唯一依据。中止时机包括停滞换源、胜出后中断另一路、
        以及窗口关闭。丢掉这段就等于把用户已经等到的进度扔了。
        """
        if keep_partial and self._racers:
            best = max(self._racers, key=lambda r: len(self._racers[r]))
            if len(self._racers[best]) > self._partial_len:
                self._partial = bytearray(self._racers[best])
                self._partial_len = len(self._partial)
        self._stall.stop()
        for reply in list(self._racers):
            try:
                reply.downloadProgress.disconnect()
                reply.finished.disconnect()
                reply.abort()
                reply.deleteLater()
            except (RuntimeError, TypeError):
                pass
        self._racers.clear()
        self._recv.clear()
        self._resume_from.clear()

    def _on_racer_finished(self, reply) -> None:
        if reply not in self._racers:
            return                        # 已被别人胜出后清掉
        buf = self._racers.pop(reply)
        offset = self._resume_from.pop(reply, 0)
        self._recv.pop(reply, None)
        error = reply.error()
        tail = bytes(reply.readAll()) if error == QNetworkReply.NetworkError.NoError else b""
        code = reply.attribute(
            QNetworkRequest.Attribute.HttpStatusCodeAttribute) or 0
        reply.deleteLater()
        if error == QNetworkReply.NetworkError.NoError:
            buf += tail
        host = reply.url().host() if hasattr(reply, "url") else "?"

        # ---- 跨源续传的拼接（2026-12-03）------------------------------------
        # ① 请求了 Range（offset>0）且服务端回 206 → 这截是"文件的 [offset:]"，
        #    接到断点后面即可。
        # ② 请求了 Range 但服务端**忽略 Range 回了 200 整包** → buf 是完整文件，
        #    直接整包替换断点（绝不能追加，否则前面那截会被算两遍）。
        # ③ 根本没请求 Range（offset==0）→ buf 就是从头开始的完整文件。
        if offset > 0 and code == 206:
            candidate = bytes(self._partial[:offset]) + bytes(buf)
        else:
            candidate = bytes(buf)
            if offset > 0 and code == 200:
                app_log.info(f"{host} 忽略了 Range，改用它回的整包")

        is_empty = not candidate
        ok, why = ((False, "空响应") if is_empty
                   else verify_integrity(candidate, self._sha256, self._size))

        # 没下完但已收到一段（连接断了/被看门狗掐了）：把这段存成新断点，
        # 让下一条源从这儿接着下，而不是回 0 重来。
        if not ok and not is_empty and _incomplete(candidate, self._size):
            if len(candidate) > self._partial_len:
                self._partial = bytearray(candidate)
                self._partial_len = len(candidate)
            app_log.info(f"{host} 收到 {len(candidate) / 1e6:.1f}MB 后中断，"
                         f"断点已保存，换源续传")
            if not self._racers:         # 本批都结束了 → 下一批接着续
                self._progress.setRange(0, 100)
                self._start_batch()
            return

        # ⛔ 没有校验值就别下了（2026-12-03）：`verify_integrity` 在没有 sha256、
        #    也没有 size 时永远回"服务端没提供本版的校验值"。这时**每一条源都要
        #    先把整个 48MB 下进内存再被判废**，用户看到的就是"进度条一直走、
        #    走完就重来、永远装不上"。这种失败与源无关，换源毫无意义 ——
        #    当场停下并说清楚原因，别让用户白等。
        if not ok and not is_empty and _no_checksum(why):
            app_log.info(f"放弃下载：{why}")
            self._abort_racers(keep_partial=False)
            self._download_failed(why)
            return
        if ok:
            self._abort_racers(keep_partial=False)
            self._progress.setRange(0, 100)
            self._progress.setValue(100)
            self._status.setText("校验通过，正在准备安装…")
            self._apply(candidate)
            return
        app_log.info(f"更新包这条源不可用（{host}：{why}），继续等/换下一批")
        if not self._racers:             # 本批全部失败 → 下一批
            self._progress.setValue(0)
            self._progress.setRange(0, 100)
            self._start_batch()


    def _download_failed(self, reason: str) -> None:
        self._progress.hide()
        self._status.setText(f"下载失败：{reason}")
        self._btn_now.setEnabled(True)
        self._btn_later.setEnabled(True)
        self._btn_repo.setEnabled(True)

    def _apply(self, data: bytes) -> None:
        """装更新：安装版交给安装向导接管，免安装版静默替换 exe。

        第 5 项（用户选择"安装器接管更新"）：装了安装版的用户下载的是
        **安装包**，运行它由 Inno 向导完成覆盖 —— 能自选目录、自动建桌面
        快捷方式、有卸载程序，且升级时沿用上次的安装位置。免安装单文件版
        没有安装目录可接管，仍旧走原来的"自举替换 exe"。
        """
        import os
        import sys
        if self._is_setup:
            setup = str(Path(tempfile.gettempdir()) /
                        setup_asset_name(self._latest))
            with open(setup, "wb") as f:
                f.write(data)
            self._status.setText("校验通过，正在启动安装向导…")
            _launch_installer(setup, silent=not self._auto)
            self.accept()
            QApplication.instance().quit()
            return
        tmp = str(Path(tempfile.gettempdir()) / "SerialAssistant_update.exe")
        with open(tmp, "wb") as f:
            f.write(data)
        target = os.path.abspath(sys.executable)
        spawn_apply_update(tmp, target)
        self.accept()
        QApplication.instance().quit()


def _launch_installer(setup_path: str, silent: bool = False) -> None:
    """运行下载好的安装包。

    ``silent`` ＝ 后台自动更新场景：用 ``/SILENT`` 走完安装（进度条可见），
    不让用户一步步点 —— 但**保留向导 UI 的静默**（``/VERYSILENT`` 连进度条
    都没有，用户会以为卡住了）。手动点「立即更新」时打开完整向导。
    升级时 AppId 不变，Inno 自动沿用上次的安装目录与快捷方式选择。
    """
    import subprocess
    args = [setup_path]
    if silent:
        args.append("/SILENT")
    # /NORESTART：装完不自动重启机器（我们自己会重启软件）
    args.append("/NORESTART")
    subprocess.Popen(args, cwd=str(Path(setup_path).parent), close_fds=True)


def sys_frozen():
    """sys 模块的间接引用（selftest 里替换方便）。"""
    import sys
    return sys
