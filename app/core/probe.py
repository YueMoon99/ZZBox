"""运行环境探测：定位 FFmpeg、读取显卡信息、逐个后端验证编码器真实可用性。

显卡不只是 NVIDIA。这里按厂商挑首选后端（N 卡 NVENC / A 卡 AMF /
英特尔 QSV），某一个编码器在该后端上不可用时自动再用 CPU 兜一次 ——
最后每个编码器都能落到一个真能出码的实现上，或者明确告诉你为什么不行。
"""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from app.core import codec

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def app_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def _run(cmd: list[str], timeout: int = 25) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
        )
    except Exception:
        return None


@dataclass
class Encoder:
    key: str
    name: str
    label: str
    # 实际生效的后端：nvenc / amf / qsv / cpu
    backend: str = "nvenc"
    available: bool = False
    reason: str = ""
    # 硬件能力：只决定命令里能写哪些参数，不影响「可用 / 不可用」的判定
    bit10: bool = True    # 能直接编 10bit 输入（H.264 要 Blackwell）
    bframes: bool = True  # 支持 B 帧参考（NVENC 要 Turing 起，其余后端不用这个开关）
    # 完整参数集（各后端的预设 + 增强项）能不能跑。
    # 老驱动/老卡上偶有单项不支持，整组降级成最小参数也比压不出来强。
    advanced: bool = True


@dataclass
class Gpu:
    name: str
    vendor: str = ""     # nvidia / amd / intel
    driver: str = ""
    vram_mb: int = 0


@dataclass
class EnvInfo:
    ffmpeg: str = ""
    ffprobe: str = ""
    ffmpeg_version: str = ""
    gpu_name: str = ""
    gpu_vendor: str = ""
    gpu_list: list[str] = field(default_factory=list)
    driver: str = ""
    vram_mb: int = 0
    tonemap: bool = True  # ffmpeg 带 zscale，能把 HDR 转 SDR
    encoders: list[Encoder] = field(default_factory=list)
    error: str = ""

    @property
    def ready(self) -> bool:
        return bool(self.ffmpeg) and any(e.available for e in self.encoders)

    def encoder(self, key: str) -> Encoder | None:
        for e in self.encoders:
            if e.key == key:
                return e
        return None

    def backend_of(self, key: str = "hevc") -> str:
        """某个编码器实际走的后端；不可用时按 CPU 算，命令至少是合法参数。"""
        e = self.encoder(key)
        return e.backend if e else "cpu"


def _find_tool(name: str) -> str:
    exe = name + (".exe" if sys.platform == "win32" else "")
    for base in (app_root() / "bin", app_root()):
        p = base / exe
        if p.exists():
            return str(p)
    import shutil

    return shutil.which(name) or ""


def _ffmpeg_version(ffmpeg: str) -> str:
    if not ffmpeg:
        return ""
    r = _run([ffmpeg, "-hide_banner", "-version"], timeout=15)
    if not r or r.returncode != 0:
        return ""
    first = (r.stdout or "").splitlines()[0] if r.stdout else ""
    m = re.search(r"ffmpeg version (\S+)", first)
    return m.group(1) if m else first.strip()[:40]


# ====================================================================== 显卡
def _vendor_of(name: str) -> str:
    n = (name or "").lower()
    if any(k in n for k in ("nvidia", "geforce", "quadro", "tesla", "rtx ", "gtx ")):
        return "nvidia"
    if any(k in n for k in ("amd", "radeon", "ati ", "firepro")):
        return "amd"
    if any(k in n for k in ("intel", "iris", "uhd graphics", "hd graphics", "arc(")):
        return "intel"
    return ""


# 各家优先级：有独显就先用独显。英特尔核显垫底，但仍然是蓝色那一档
_VENDOR_RANK = {"nvidia": 3, "amd": 2, "intel": 1, "": 0}

_PS_GPUS = r"""
$mem = @{}
$reg = 'HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}'
Get-ChildItem $reg -ErrorAction SilentlyContinue | ForEach-Object {
  $p = Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue
  if ($p.DriverDesc -and $p.'HardwareInformation.qwMemorySize') {
    $mem[$p.DriverDesc] = [int64]$p.'HardwareInformation.qwMemorySize'
  }
}
Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue | ForEach-Object {
  $n = $_.Name
  $v = 0
  if ($mem.ContainsKey($n)) { $v = $mem[$n] } elseif ($_.AdapterRAM -gt 0) { $v = [int64]$_.AdapterRAM }
  "$n|$($_.DriverVersion)|$v"
}
"""


def _nvidia_gpus() -> list[Gpu]:
    r = _run(
        [
            "nvidia-smi",
            "--query-gpu=name,driver_version,memory.total",
            "--format=csv,noheader,nounits",
        ],
        timeout=10,
    )
    if not r or r.returncode != 0 or not r.stdout.strip():
        return []
    out: list[Gpu] = []
    for line in r.stdout.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if not parts or not parts[0]:
            continue
        try:
            vram = int(float(parts[2])) if len(parts) > 2 else 0
        except ValueError:
            vram = 0
        out.append(Gpu(parts[0], "nvidia", parts[1] if len(parts) > 1 else "", vram))
    return out


def _wmi_gpus() -> list[Gpu]:
    """非 NVIDIA 的显卡只能从系统里问：先 wmic，失败再用 PowerShell。"""
    if sys.platform != "win32":
        return []
    out: list[Gpu] = []
    r = _run(["wmic", "path", "win32_VideoController", "get",
              "name,driverversion", "/format:list"], timeout=20)  # fmt: skip
    if r and r.returncode == 0 and r.stdout.strip():
        name = driver = ""
        for raw in r.stdout.splitlines():
            line = raw.strip()
            if line.lower().startswith("name="):
                name = line[5:].strip()
            elif line.lower().startswith("driverversion="):
                driver = line[14:].strip()
                if name:
                    out.append(Gpu(name, _vendor_of(name), driver, 0))
                    name = driver = ""
    if out:
        return out

    r = _run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_GPUS],
        timeout=25,
    )
    if not r or r.returncode != 0 or not r.stdout.strip():
        return []
    for line in r.stdout.splitlines():
        parts = line.strip().split("|")
        if len(parts) < 3 or not parts[0].strip():
            continue
        try:
            vram = int(int(parts[2]) / 1048576)
        except ValueError:
            vram = 0
        out.append(Gpu(parts[0].strip(), _vendor_of(parts[0]), parts[1].strip(), vram))
    return out


def _detect_gpus() -> list[Gpu]:
    gpus = _nvidia_gpus()
    seen = {g.name.lower() for g in gpus}
    for g in _wmi_gpus():
        if g.name.lower() not in seen:
            gpus.append(g)
            seen.add(g.name.lower())
    # 只认得出厂商的：远程桌面 / 虚拟显示器（GameViewer、ToDesk、Parsec 之类）
    # 也是「显卡」，但它们既不能编码，也不该抢走顶栏那块显示
    gpus = [g for g in gpus if g.vendor]
    gpus.sort(key=lambda g: _VENDOR_RANK.get(g.vendor, 0), reverse=True)
    return gpus


# ====================================================================== 编码器
def _smoke_test(ffmpeg: str, enc: str) -> tuple[bool, str]:
    """真跑 0.2 秒空帧，确认编码器在当前驱动上确实能出码。"""
    r = _run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=320x240:r=25:d=0.2",
            "-c:v",
            enc,
            "-f",
            "null",
            "-",
        ],
        timeout=25,
    )
    if r is None:
        return False, "启动失败"
    if r.returncode == 0:
        return True, ""
    msg = (r.stderr or "").strip().splitlines()
    return False, msg[-1][:120] if msg else "未知错误"


def _caps_test(ffmpeg: str, enc: str, extra: list[str]) -> bool:
    """在 0.2 秒空帧上验证某一项硬件特性到底能不能用。

    参数刻意保持最小集：这里测的是硬件能力，不是预设。把 -preset p6 之类也塞
    进来，老卡会因为别的原因失败，反而把「不支持 B 帧」误判成「编码器不可用」。
    """
    r = _run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=640x360:r=25:d=0.2",
            "-c:v",
            enc,
            *extra,
            "-f",
            "null",
            "-",
        ],
        timeout=25,
    )
    return bool(r is not None and r.returncode == 0)


def _has_filter(ffmpeg: str, name: str) -> bool:
    r = _run([ffmpeg, "-hide_banner", "-filters"], timeout=15)
    if r is None or r.returncode != 0:
        return False
    return re.search(rf"\b{re.escape(name)}\b", r.stdout or "") is not None


def _backends_for(gpus: list[Gpu]) -> list[str]:
    """按检测到的厂商排后端顺序，CPU 永远垫底兜一次。"""
    order: list[str] = []
    for g in gpus:
        b = codec.VENDOR_BACKEND.get(g.vendor)
        if b and b not in order:
            order.append(b)
    order.append("cpu")
    return order


def _probe_codec(ffmpeg: str, key: str, label: str, backends: list[str]) -> Encoder:
    """某个编码器在候选后端上依次试，第一个能出码的就是它。"""
    first_fail = ""
    for b in backends:
        name = codec.enc_name(b, key)
        # 先试完整参数集：过了就说明可用，且预设/增强项都能吃，省一次冒烟
        if _caps_test(ffmpeg, name, codec.probe_args(b, key)):
            return Encoder(
                key=key, name=name, label=label, backend=b, available=True
            )
        ok, reason = _smoke_test(ffmpeg, name)
        if ok:
            return Encoder(
                key=key, name=name, label=label, backend=b,
                available=True, advanced=False,
            )  # fmt: skip
        if not first_fail:
            first_fail = reason

    return Encoder(
        key=key,
        name=codec.enc_name(backends[0], key),
        label=label,
        backend=backends[0],
        available=False,
        reason=first_fail or "不可用",
    )


def probe_environment() -> EnvInfo:
    info = EnvInfo()
    info.ffmpeg = _find_tool("ffmpeg")
    info.ffprobe = _find_tool("ffprobe")
    if not info.ffmpeg:
        info.error = "未找到 ffmpeg.exe，请确认 bin 目录完整"
        return info

    info.ffmpeg_version = _ffmpeg_version(info.ffmpeg)

    gpus = _detect_gpus()
    info.gpu_list = [g.name for g in gpus]
    if gpus:
        info.gpu_name = gpus[0].name
        info.gpu_vendor = gpus[0].vendor
        info.driver = gpus[0].driver
        info.vram_mb = gpus[0].vram_mb

    backends = _backends_for(gpus)
    for key, label in (("h264", "H.264"), ("hevc", "HEVC"), ("av1", "AV1")):
        item = _probe_codec(info.ffmpeg, key, label, backends)
        if item.available:
            # 10bit：H.264 要 Blackwell 才有 High10；HEVC 要 Pascal 起；
            # AV1 编码器整代都是 10bit。统一探一遍，别按型号猜。
            item.bit10 = _caps_test(info.ffmpeg, item.name, ["-pix_fmt", "p010le"])
            # B 帧参考只有 NVENC 有这个开关，其余后端写了就是「无法识别的选项」
            if item.backend == "nvenc" and key in ("h264", "hevc"):
                item.bframes = _caps_test(info.ffmpeg, item.name, ["-b_ref_mode", "middle"])
            else:
                item.bframes = False
        info.encoders.append(item)

    info.tonemap = _has_filter(info.ffmpeg, "zscale")
    return info
