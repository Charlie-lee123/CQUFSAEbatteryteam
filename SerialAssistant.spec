# -*- mode: python ; coding: utf-8 -*-

import os
import sys

# ---------------------------------------------------------------------------
# Windows 版本资源（2026-11-27 补）
#
# 用户报「现在还是 V3.0」，一部分原因是 **exe 里根本没有版本资源**：
# ``EXE()`` 不传 ``version=`` 时 PyInstaller 不写这个块，Windows 属性页
# 「详细信息」的文件版本/产品版本全空白，任务管理器、卸载列表、任何第三方
# 版本检测都读不到 —— 唯一能看版本的地方只剩程序自己的设置面板。
#
# 现在版本号只在 ``version.py`` 里写一次，这里渲染成资源文件交给 EXE。
# ⛔ 不要在 .spec 里硬编码版本字符串。
sys.path.insert(0, os.path.dirname(os.path.abspath(SPEC)))
import version_file                                       # noqa: E402
from version import VERSION                               # noqa: E402

_version_file = os.path.join(os.path.dirname(os.path.abspath(SPEC)),
                             "_check", "_version_info.txt")
os.makedirs(os.path.dirname(_version_file), exist_ok=True)
with open(_version_file, "w", encoding="utf-8") as _fh:
    _fh.write(version_file.render(VERSION))

# ---------------------------------------------------------------------------
# 运行时裁剪（2026-10-17）
#
# PySide6 的官方 hook 是"按依赖全量收"的：只要 import 了 QtGui / QtWidgets，
# 它会把 Qt 的**整套**运行时（QML 引擎、Quick、Pdf、软件 OpenGL 兜底…）一起塞进包。
# 本项目只用 Core / Gui / Widgets / Network / Svg 五个模块，其余是纯负担 ——
# 裁前 56 个二进制、~90MB（exe 52.5MB），其中 41MB 来自下面这几块：
#
#   opengl32sw.dll     20.6MB  软件 OpenGL 兜底（无 OpenGL 绘制 → 永不加载）
#   Qt6Quick + Qml*    13.7MB  QML 引擎（一行 QML 都没有）
#   Qt6Pdf.dll          4.6MB  PDF 渲染
#   Qt6OpenGL.dll       2.0MB  同上
#   qtiff / qwebp       1.6MB  只用到 png / ico / svg / jpeg
#
# ⛔ 删的是**二进制**而不是 Python 模块：这些 DLL 是被插件依赖带进来的，
#    光在 excludes 里点名拦不住 → Analysis 之后对 a.binaries 过一遍过滤。
# ⛔ 平台插件（qwindows / qdirect2d）、TLS 后端（qopenssl / qschannel）、
#    libcrypto / libssl **一个都不能动** —— 窗口和联网更新全靠它们。
#    已核实：引用上述 DLL 的只有 qml/quick 系列插件（本项目根本不收它们）。
_DROP_BINARIES = {
    'opengl32sw.dll',
    'qt6quick.dll', 'qt6quickwidgets.dll', 'qt6qml.dll', 'qt6qmlmodels.dll',
    'qt6qmlmeta.dll', 'qt6qmlworkerscript.dll', 'qt6virtualkeyboard.dll',
    'qt6pdf.dll', 'qt6opengl.dll',
    'qtiff.dll', 'qwebp.dll',
    # ---- 2026-11-02 开屏动画：只留 Windows Media Foundation 后端 ----
    # ffmpeg 后端带 avcodec(约 5.9MB)+avformat+avutil+sw* ≈ +10MB；用户的开屏 mp4
    # 是 H.264，Windows 自带 MF 直接能解（实测 3800ms、正常推进）。main.py 里再
    # 显式 QT_MEDIA_BACKEND=windows 双保险。
    'ffmpegmediaplugin.dll', 'avcodec-63.dll', 'avformat-63.dll',
    'avutil-61.dll', 'swresample-7.dll', 'swscale-10.dll',
    # ---- 2026-10-22（2.3 瘦身）----
    # 平台插件只留 qwindows：direct2d 是**可选**平台（Qt 默认走 windows），
    # minimal/offscreen 只有显式设置 QT_QPA_PLATFORM 才会用到，产品从不设。
    'qdirect2d.dll', 'qminimal.dll', 'qoffscreen.dll',
    # 图片格式只留 png（内置）/ ico / svg / jpeg：gif/icns/tga/wbmp/pdf 全没用过
    'qgif.dll', 'qicns.dll', 'qtga.dll', 'qwbmp.dll', 'qpdf.dll',
    # 输入法/触摸/原生样式：程序启动时 app.setStyle("Fusion")，这三类都不加载
    'qtuiotouchplugin.dll', 'qtvirtualkeyboardplugin.dll',
    'qmodernwindowsstyle.dll',
    # ---- 2026-10-24（2.4 瘦身）----
    # ① Qt 自带的中文/多语翻译库 qt_*.qm：产品界面全是自己画的，**从来没装过
    #    QTranslator**（grep 过），这些 .qm 一个都不会被加载 → 全删。
    # ② Qt 的 **OpenSSL 后端**（qopensslbackend + libcrypto-3-x64 + libssl-3-x64）：
    #    Windows 上 Qt 默认走系统自带的 **Schannel**，qopensslbackend 只有显式
    #    指定 QT_TLS_BACKEND=openssl 才会加载。删掉这三块省 6.8MB。
    #    ⛔ 删完**必须在产物上验联网**：`SerialAssistant.exe --check-net`
    #    （用 QNetworkAccessManager 取一次 HTTPS，结果写 net_check.txt）——
    #    这是唯一有联网风险的裁剪，源码里跑 selftest 验证不了它。
    #    ⚠️ Python 自己的 libcrypto-3.dll / libssl-3.dll（不带 -x64）**不能删**：
    #    那是 CPython 的 ssl 模块用的，两者名字不同、来源不同。
    'qopensslbackend.dll', 'libcrypto-3-x64.dll', 'libssl-3-x64.dll',
    # ③ qjpeg.dll 保留：Qt 静态图/贴图解码要用（开屏 poster.png 走内置 PNG）。
    #    ⛔ 2026-11-04 起逐帧 JPEG 序列（*_frames/）已整体移除，见下方 a.datas
    #    过滤；这里保留 qjpeg 与帧序列无关，别再按旧注释理解。
    # ④ 网络状态查询插件（QNetworkInformation 专用）：全项目没调用过这个 API，
    #    Qt 也不会自动加载它（只在显式 backend 查询时才载入）。
    'qnetworklistmanager.dll',
}

# 数据文件层同样要减：Qt 的翻译目录整块不要（见上"从来没装过 QTranslator"）。
# ⚠️ assets/splash/ **要打进去**：开屏动画的预设就是从这里扫的（splash_anim.py）。
_DROP_DATA_DIRS = {'pyside6/translations'}

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    # mcp/ 目录要跟着走：设置面板「AI 接入」复制的那段接入包靠它自包含
    #（源码在包内，Agent 不需要联网 clone 仓库）。见 mcp_bridge.py。
    # drivers/ 是五家 USB 转串口芯片的签名驱动包（stlink/ch34x/cp210x/ftdi/
    # pl2303），由 drv_assist 释放后调 pnputil 装进驱动库 —— 赛场没网，必须随身带。
    # ⛔ 这个目录**必须存在**（见 drivers/README.md 的收录规则）：缺了就是不声不响
    #    地少一个「插上就能用」的能力，所以这里不做存在性判断，宁可打包时报错。
    datas=[('assets', 'assets'), ('mcp/serial_assistant_mcp.py', 'mcp'),
           ('drivers', 'drivers')],
    # splash_motion 只在 splash_anim._start_motion() 里被**函数内** import，
    # 是 PYZ 收集的唯一引用点；显式列进 hiddenimports 做双保险（零体积成本）。
    # _snap_worker 是 main_window 顶部的普通 import，静态分析能收到；同样列进来
    # 做双保险 —— 它一旦漏包，最大化/还原会退化成现场同步抓（用户报的"卡"回归）。
    hiddenimports=['splash_motion', '_snap_worker',
                   # 可选 DLC 运行时：main_window 顶部普通 import，静态分析能收到；
                   # 显式列一份做双保险（插件本身是外部目录，不进 PYZ）。
                   'dlc_host',
                   # ⛔ 四状态 EKF 是 main_window._init_soc() 里的**函数内** import
                   #   （只有开关打开时才走到），静态分析容易漏。漏包会让开关
                   #   静默回退原算法、界面毫无提示 —— 显式收进来做双保险。
                   'soc_ekf',
                   # 2026-11-12 空载 SOC 显示门控：main_window 顶部普通 import，
                   # 静态分析能收到；显式列一份做双保险。漏包会让底栏 min/max
                   # 冻结失效（回到用户报的「静置读数波动」），且是静默回归。
                   'soc_display',
                   # ⛔⛔ 2026-11-08 修「在线车辆库」全挂：urllib/socket 走主机名要用
                   #    idna 编解码器（encodings.idna），它内部 import unicodedata。
                   #    之前把 unicodedata 排掉 → 冻结环境里 idna 加载失败 →
                   #    "LookupError: unknown encoding: idna"，所有 urllib 请求（索引拉取、
                   #    上传）全废。三者一起显式收进来，不再依赖动态探测。
                   'encodings.idna', 'stringprep', 'unicodedata',
                   # ---- 2026-12-02 MCP 能力服务（--mcp-serve）----
                   # 用户：「下载 exe 能不能用到这个 MCP 的全部功能」。原来不能：
                   # capability_api 只被 mcp/serial_assistant_capabilities.py 用，
                   # 那个服务跑在独立 venv，而用户机器上没有那个 venv。
                   # 现在让 exe 自己当宿主（mcp_stdio.py + main.py 的 --mcp-serve）。
                   # ⛔ 这两个必须显式列：capability_api 只被
                   #    mcp_stdio._module() / 函数内 import 引用，而 importlib
                   #    用的是**字符串**，PyInstaller 静态分析一律看不到。
                   #    实测 od206 的 PYZ（414 个模块）里这两个都不存在，
                   #    而其余 11 个依赖（rx_store/customization/soc_* 等）
                   #    已被主程序顺带收进来 —— 所以只补这两个。
                   # ⛔ 别顺手加 mcp/serial_assistant_mcp.py 的依赖（serial、
                   #    mcp SDK）：那是另一件事，用户仍按接入包自建 venv。
                   'capability_api', 'mcp_stdio',
                   # ---- 2026-12-08 产品级只读 CLI（--cli）----
                   # 同 --mcp-serve：cli 只在 main.py 的早分发块里被 import，
                   # PyInstaller 静态分析看不到；cli_io 是它的函数内依赖。
                   # ⛔ 漏收会让用户拿到 exe 后 --cli 报 "No module named cli"。
                   'cli', 'cli_io',
                   # ---- V3.1 动作层（--cli act / GUI 本地控制通道）----
                   # cli_link / action_api 由 cli 函数内 import；cli_control 由
                   # MainWindow.__init__ 函数内 import；rx_recorder 虽是模块级
                   # import，但显式列出便于 PYZ 验签时一眼核对四个新模块。
                   'action_api', 'cli_link', 'cli_control', 'rx_recorder'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # ---- 没用到的 Qt 模块（Python 侧；顺带阻止 hook 再拉它们的依赖）----
        'PySide6.QtWebEngineCore', 'PySide6.QtWebEngineWidgets',
        # ⛔ 'PySide6.QtMultimedia' 已从排除表移除：开屏动画（splash_anim.py）
        #    要播 assets/splash/ 下的 mp4。QtMultimediaWidgets 本来就没排。
        'PySide6.QtWebEngineQuick', 'PySide6.Qt3DCore',
        'PySide6.QtCharts', 'PySide6.QtDataVisualization',
        'PySide6.QtQml', 'PySide6.QtQuick', 'PySide6.QtQuickWidgets',
        'PySide6.QtQuick3D', 'PySide6.QtPdf', 'PySide6.QtPdfWidgets',
        'PySide6.QtOpenGL', 'PySide6.QtOpenGLWidgets', 'PySide6.QtSql',
        'PySide6.QtXml', 'PySide6.QtTest', 'PySide6.QtDBus',
        'PySide6.QtPrintSupport', 'PySide6.QtUiTools', 'PySide6.QtHelp',
        'PySide6.QtDesigner', 'PySide6.QtBluetooth', 'PySide6.QtPositioning',
        # ---- 标准库里明显用不到的大件 ----
        # ⛔ 'sqlite3' **不能排**：2026-11-01 起「会话数据库」功能要用它
        #    （rx_store.py 顶层 import）。排掉的后果是打包版**启动即崩**
        #    （ModuleNotFoundError: No module named 'sqlite3'，源码环境测不出来）。
        # ---- 2026-11-04：砍掉 cv2（opencv）----
        # 它在包里占 41.5MB（cv2.pyd 29.1 + opencv_videoio_ffmpeg 12.4），是
        # onefile 冷启动要 3~5s 的主因。开屏的高斯模糊已由 splash_motion.py
        # 的 numpy 可分离卷积替代；帧序列路径因 *_frames/ 被过滤在打包版不可达，
        # splash_anim 里剩余 cv2 调用点均已加 `cv2 is None` 防御性降级。
        'cv2',
        # ---- 2026-11-18（v2.9）：numpy 核心必留，只砍产品不用的子包 ----
        # ⛔ numpy **不能整体排除**：ui_settings._veh_blur_pixmap（车号过渡
        #    毛玻璃，:e6c6a9d 后恢复的真高斯）是真调用点，splash_motion 的
        #    高质量开屏模糊也走它。整体排除会让两处观感退化。
        # ⛔ numpy.linalg 也不能排：numpy 顶层 import 就经
        #    numpy.matrixlib.defmatrix → numpy.linalg（实测屏蔽即 ImportError），
        #    _umath_linalg.pyd 与 OpenBLAS 必须留。
        # 以下子包全量搜索无任何产品调用（devtools 里的调用点不进包）；已用
        # meta_path 屏蔽后实跑 splash_motion 高斯 / ui_perf_mode 模糊 /
        # ui_settings._veh_blur_pixmap 全部通过，才加入排除表。
        'numpy.fft', 'numpy.random', 'numpy.testing', 'numpy.ma', 'numpy.f2py',
        'tkinter', 'unittest', 'pydoc', 'doctest', 'xmlrpc',
        'distutils', 'setuptools', 'pip',
        # ---- 2026-10-24（2.4 二次瘦身；每条都查过 import 链）----
        # tarfile 只被 `shutil.unpack_archive` 引用（本项目只用 shutil.copyfile
        # 干"覆盖 exe"那件事，从不解压），连带 _lzma/_bz2 一起省 0.36MB。
        'tarfile', 'lzma', '_lzma', 'bz2', '_bz2',
        # ⛔⛔ 2026-11-08 反转此前「排除 unicodedata」的优化：
        #    原判断"URL 都是 ASCII 常量、urllib.parse 只在解析非 ASCII 主机名时才
        #    import unicodedata → 不会触发"在**冻结后的 exe**里不成立。Python 的
        #    urllib/socket 处理主机名必经 encodings.idna，而它内部 import unicodedata；
        #    缺了它 → "LookupError: unknown encoding: idna"，在线车辆库（urllib 通道）
        #    的索引拉取与上传全部失败。1.1MB 换功能正常，必须保留。
        # 'unicodedata',
        # 注：decimal/_decimal（0.28MB）**不能删** —— random→statistics→fractions→
        #     decimal 是一条真实链，random 是刚需。
    ],
    noarchive=False,
    # 1 = 去掉 assert 与 __debug__ 分支（产品代码没有依赖 assert 的逻辑）
    optimize=0,
)

# 见上面 _DROP_BINARIES：Analysis 之后再滤二进制（hook 会把它们抓满）。
# ⛔ hook-numpy.py 的 collect_dynamic_libs("numpy") 会把 numpy 包里**所有** .pyd
#    无条件收进来，光在 excludes 里点名 Python 子包不会带走这些 C 扩展。
#    产品只用 core/linalg；random 整组 + fft 的 C 扩展从不加载（实测见 excludes
#    注释）。按路径前缀滤，兼容 cp312 等 ABI 后缀变化。
# ⛔⛔ OpenBLAS / msvcp140 **不能滤**：见上面 _NUMPY_DROP_BIN_PREFIXES 里的实测反证
#    （_multiarray_umath 加载期硬依赖，删了 import numpy 就崩）。
_NUMPY_DROP_BIN_PREFIXES = (
    'numpy/fft/_pocketfft_umath',
    'numpy/random/',
    # ⛔⛔⛔ 2026-12-02 实测反证（v3.0 瘦身轮）：
    #    「两处点积已改成逐元素乘加归约」**并不足以**让 OpenBLAS 变成可删项。
    #    numpy 2.5.4 的 ``_multiarray_umath`` 在 DLL 加载期就硬依赖
    #    ``libscipy_openblas64_*.dll`` —— 把 numpy.libs 下这两个 DLL 改名后，
    #    连 ``import numpy`` 都直接 ImportError: DLL load failed while importing
    #    _multiarray_umath（本机 .venv 实测，Python 3.12 / numpy 2.5.4）。
    #    也就是说：只要产品用 numpy（ui_settings 车号毛玻璃 + splash_motion 开屏
    #    高斯 + ui_perf_mode 性能模式，都是真调用点），这两个 DLL 就必须留。
    #    ⛔ 别再往这里加 openblas / msvcp140，那不是省体积，是打包出一个必崩的 exe。
    #    （exe 体积真要再降，只能走"去掉 numpy 依赖、自己写 C 卷积"的路，属另案。）
    'numpy/_core/_multiarray_tests',       # 62KB，numpy 自身与产品均不调用
)


def _drop_numpy_binary(path: str) -> bool:
    """只滤 numpy 未被产品使用的 C 扩展；core / linalg 全部保留。"""
    normalized = str(path).replace('\\', '/').lower()
    return any(normalized.startswith(p) for p in _NUMPY_DROP_BIN_PREFIXES)


a.binaries = [entry for entry in a.binaries
              if os.path.basename(entry[0]).lower() not in _DROP_BINARIES
              and not _drop_numpy_binary(entry[0])]
# datas 里也要滤（translations 是目录形式进来的，按规范化路径前缀匹配）
# ⛔ 2026-11-04：开屏动画改为**原生几何绘制**（splash_motion.py，设计稿只作参考），
#    逐帧 JPEG 序列（972 张 ≈93MB，占 exe 解压量 41%）不再需要 —— 它是启动要
#    多等 1.5~2s 的主因。mp4 设计稿与 poster 保留：planA 的回退路径还要用它们，
#    而且用户换主题时设置面板要靠它们列出预设。
#    ⚠️ 只滤 ``_frames/`` 目录，别误伤 assets 根下的界面素材。
a.datas = [entry for entry in a.datas
           if not any(str(entry[0]).replace("\\", "/").lower().startswith(d)
                      for d in _DROP_DATA_DIRS)
           and "_frames/" not in str(entry[0]).replace("\\", "/").lower()]
# ⛔ 2026-11-03 用户：「不要压画质和帧率」—— **仍在用**的开屏素材（mp4 设计稿、
# poster）照原样打进包，不转码、不降分辨率。逐帧序列已由原生几何动画取代，
# 见上面的 _frames/ 过滤：那不是压画质，是那份素材根本不播了。

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='SerialAssistant',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['assets/app.ico'],
    version=_version_file,
)
