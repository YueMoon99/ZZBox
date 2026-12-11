"""向 GitHub 问一句「有没有新版本」。

整个模块只有一件事：拿最新 release 的 tag 和当前版本比大小。设计上的取舍：

- 超时给 3 秒，失败一律返回 None。这功能是附赠的，国内直连 GitHub 时
  经常连不上，绝不能让「检查更新失败」这种东西跑到界面上或者拖慢启动。
- 不重试、不换镜像。第三方加速站的安全性和可用性都不由我们掌握，
  给它留一个入口，等于把「我要装什么」的决定权交出去一半。
- 只用标准库。项目刻意把依赖压到 PySide6 + Pillow + pypdf 这几家，
  为了一个可有可无的版本号再引一个 requests 不值得。
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

OWNER_REPO = "YueMoon99/ZZBox"
API_URL = f"https://api.github.com/repos/{OWNER_REPO}/releases/latest"
RELEASES_URL = f"https://github.com/{OWNER_REPO}/releases/latest"
PROJECT_URL = f"https://github.com/{OWNER_REPO}"

# 3 秒够国内大部分线路完成一次 TLS 握手 + 拿几百字节 JSON；
# 再长就等于让用户在启动时白等
TIMEOUT = 3.0


@dataclass
class Release:
    """一条 release 记录里我们真正会用到的字段。"""

    tag: str                      # v0.9.0
    version: tuple[int, ...]      # (0, 8, 2)
    url: str                      # 浏览器打开的那个页面
    notes: str                    # release 正文，给 tooltip 用
    published: str                # ISO 时间串


def parse_version(text: str) -> tuple[int, ...]:
    """把 v0.8.1 / 0.8.1.0 / ZZBox-v0.8.1 拆成可比较的整数元组。"""
    nums = re.findall(r"\d+", str(text or ""))
    return tuple(int(n) for n in nums[:3])


def is_newer(latest: tuple[int, ...], current: tuple[int, ...]) -> bool:
    """latest 是否比 current 新。长度不齐时补 0，好让 0.8.1 与 0.8.1.0 判等。"""
    if not latest or not current:
        return False
    n = max(len(latest), len(current))
    a = latest + (0,) * (n - len(latest))
    b = current + (0,) * (n - len(current))
    return a > b


def fetch_latest(timeout: float = TIMEOUT) -> Release | None:
    """要一次最新版本。任何异常都吞掉返回 None —— 调用方不需要区分「没网」
    和「仓库还没发过 release」，两种情况都只意味着「没什么要告诉用户的」。
    """
    req = urllib.request.Request(
        API_URL,
        headers={
            # GitHub 强制要求 User-Agent，不带直接 403
            "User-Agent": "ZZBox-UpdateCheck",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except (OSError, ValueError, urllib.error.URLError):
        # URLError/HTTPError 都是 OSError 的子类，JSON 解析失败是 ValueError；
        # 限流的 403 也走这条路，静默处理
        return None
    if not isinstance(data, dict):
        return None
    tag = str(data.get("tag_name") or "").strip()
    version = parse_version(tag)
    if not version:
        return None
    return Release(
        tag=tag,
        version=version,
        url=str(data.get("html_url") or RELEASES_URL),
        notes=str(data.get("body") or ""),
        published=str(data.get("published_at") or ""),
    )


# ------------------------------------------------------------------ 偏好存储
def _settings_path() -> Path:
    """只写用户目录，不碰程序目录：exe 装在 Program Files 时那儿不可写，
    而且写进去会让打包目录里多出个没人认识的文件。
    """
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "ZZBox" / "update.json"


def _read() -> dict:
    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def auto_enabled() -> bool:
    """默认开。用户手动关掉之后别再问。"""
    return bool(_read().get("auto", True))


def set_auto(on: bool) -> None:
    path = _settings_path()
    data = _read()
    data["auto"] = bool(on)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        return


__all__ = [
    "PROJECT_URL",
    "RELEASES_URL",
    "Release",
    "auto_enabled",
    "fetch_latest",
    "is_newer",
    "parse_version",
    "set_auto",
]
