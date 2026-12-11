"""检查更新：版本比较、断网容错、界面状态。

不依赖网络：真联网那一步用本地必然失败的地址替掉。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# 偏好写到临时目录，别弄脏真实配置
os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="zzbox_update_test_")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core import update as updater  # noqa: E402
from app.core.update import Release  # noqa: E402

FAILS: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f"   <- {extra}"))
    if not cond:
        FAILS.append(name)


# ------------------------------------------------------------------ 版本比较
print("== 版本比较 ==")
check("v0.8.1 → (0,8,1)", updater.parse_version("v0.8.1") == (0, 8, 1))
check("ZZBox-v0.9.0 也能解析", updater.parse_version("ZZBox-v0.9.0") == (0, 9, 0))
check("空串不炸", updater.parse_version("") == ())
check("0.8.10 比 0.8.1 新（不能被字典序骗）",
      updater.is_newer((0, 8, 10), (0, 8, 1)))
check("同版本不算新", not updater.is_newer((0, 8, 1), (0, 8, 1)))
check("0.9 比 0.8.9 新（长度不齐补零）",
      updater.is_newer((0, 9), (0, 8, 9)))
check("旧版本不算新", not updater.is_newer((0, 7, 9), (0, 8, 1)))
check("空元组不算新", not updater.is_newer((), (0, 8, 1)))

# ------------------------------------------------------------------ 断网容错
print("\n== 断网 / 限流 ==")
orig_url = updater.API_URL
updater.API_URL = "http://127.0.0.1:9/nope"     # 端口 9：必然拒绝连接
try:
    got = updater.fetch_latest(timeout=0.6)
    check("连不上时返回 None 且不抛异常", got is None, repr(got))
finally:
    updater.API_URL = orig_url

updater.API_URL = "https://api.github.com/repos/__no_such_owner__/__nope__/releases/latest"
try:
    got = updater.fetch_latest(timeout=5.0)
    check("404 仓库也只返回 None", got is None, repr(got))
finally:
    updater.API_URL = orig_url

# ------------------------------------------------------------------ 偏好存储
print("\n== 偏好存储 ==")
check("默认开启自动检查", updater.auto_enabled() is True)
updater.set_auto(False)
check("关掉之后读回 False", updater.auto_enabled() is False)
updater.set_auto(True)
check("再打开读回 True", updater.auto_enabled() is True)
check("配置文件落在临时目录",
      str(updater._settings_path()).startswith(os.environ["LOCALAPPDATA"]),
      str(updater._settings_path()))

# ------------------------------------------------------------------ 界面状态
print("\n== 界面 ==")
app = QApplication(sys.argv)
from app.ui.main_window import APP_VERSION, MainWindow  # noqa: E402

win = MainWindow()
for _ in range(6):
    app.processEvents()

check("初始显示当前版本", win.ver.text() == APP_VERSION, win.ver.text())
check("初始不是绿色", win.ver.property("hasUpdate") is False)

newer = Release(tag="v9.9.9", version=(9, 9, 9), url="https://example.invalid/x",
                notes="修了一堆东西\n第二行不用管", published="2026-12-11T00:00:00Z")
win._on_update(newer)
check("有新版本时显示箭头 + 有新版本",
      win.ver.text() == f"{APP_VERSION} → v9.9.9 · 有新版本", win.ver.text())
check("有新版本时变绿", win.ver.property("hasUpdate") is True)
check("tooltip 带 release 首行", "修了一堆东西" in win.ver.toolTip(), win.ver.toolTip())
check("点击跳的是这一版", win._update_url == "https://example.invalid/x")

win._on_update(Release(tag="v0.0.1", version=(0, 0, 1), url="https://example.invalid/old",
                       notes="", published=""))
check("旧版本不动界面", win.ver.text() == f"{APP_VERSION} → v9.9.9 · 有新版本",
      win.ver.text())

win._on_update(None)
check("None 不动界面", win.ver.text() == f"{APP_VERSION} → v9.9.9 · 有新版本",
      win.ver.text())

# 关闭自动检查后，启动路径不该再发请求
updater.set_auto(False)
win._update_url = ""
import app.ui.main_window as mw  # noqa: E402

sent = []
mw.updater = type("Stub", (), {
    "auto_enabled": staticmethod(lambda: False),
    "fetch_latest": staticmethod(lambda *a, **k: sent.append(1)),
    "is_newer": staticmethod(updater.is_newer),
    "parse_version": staticmethod(updater.parse_version),
    "RELEASES_URL": updater.RELEASES_URL,
})
win._check_update()
for _ in range(4):
    app.processEvents()
check("关掉自动检查后不再联网", not sent, sent)

win.close()
print("\n" + ("全部通过" if not FAILS else f"失败 {len(FAILS)} 项：{FAILS}"))
sys.exit(0 if not FAILS else 1)
