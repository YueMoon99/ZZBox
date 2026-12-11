"""编码后端的差异集中在这里：NVENC / AMF / QSV / CPU。

原来整套命令是按 NVIDIA 的 NVENC 写的，换到 A 卡或没独显的机器上就一条都
跑不起来。四个后端在参数上是真的不一样，不是改个编码器名字就完事：

  · 质量参数：NVENC 用 -cq，AMF 用 -qp_i/-qp_p（CQP），QSV 用 -global_quality
    （ICQ），x264/x265 用 -crf。数字之间不能直接照搬，见 quality_value()。
  · 预设：NVENC 是 p1..p7，AMF 是 speed/balanced/quality，QSV 是
    veryfast..veryslow，x264/x265 是 medium，SVT-AV1 又是数字 0..13。
  · 码率模式：NVENC 要 -rc cbr，AMF 也是 -rc cbr，QSV 和 CPU 直接 -b:v。

这里只产出「视频编码那一段参数」，缩放、音轨、容器仍在 encoder.py 里拼。
"""

from __future__ import annotations

BACKENDS = ("nvenc", "amf", "qsv", "cpu")

# 编码器名。键是界面上那三个胶囊，值是该后端对应的 ffmpeg 编码器。
ENCODERS: dict[str, dict[str, str]] = {
    "nvenc": {"h264": "h264_nvenc", "hevc": "hevc_nvenc", "av1": "av1_nvenc"},
    "amf": {"h264": "h264_amf", "hevc": "hevc_amf", "av1": "av1_amf"},
    "qsv": {"h264": "h264_qsv", "hevc": "hevc_qsv", "av1": "av1_qsv"},
    "cpu": {"h264": "libx264", "hevc": "libx265", "av1": "libaom-av1"},
}

BACKEND_LABEL = {
    "nvenc": "NVENC",
    "amf": "AMF",
    "qsv": "QSV",
    "cpu": "CPU",
}

# 显卡厂商 → 首选后端。英特尔核显走 QSV，Arc 独显也是 QSV。
VENDOR_BACKEND = {"nvidia": "nvenc", "amd": "amf", "intel": "qsv"}

# CRF → 各后端的质量数字。NVENC 的数值见 encoder.py 顶部的实测记录：
# 同画质下 CQ 要比 CRF 大 3（AV1 大 9）。AMF 的 CQP 与 x264 的 CRF 落在同一
# 尺度上，但同数字画质略差，补 1；QSV 的 ICQ 与 CRF 基本对齐，不偏移。
_OFFSET = {
    "nvenc": {"h264": 3, "hevc": 3, "av1": 9},
    "amf": {"h264": 1, "hevc": 1, "av1": 2},
    "qsv": {"h264": 0, "hevc": 0, "av1": 2},
    "cpu": {"h264": 0, "hevc": 0, "av1": 0},
}

# 每边像素上限。NVENC 的 H.264 是 4096，CPU 没这个限制但也没必要放开到无限。
MAX_DIM = {
    "nvenc": {"h264": 4096, "hevc": 8192, "av1": 8192},
    "amf": {"h264": 4096, "hevc": 8192, "av1": 8192},
    "qsv": {"h264": 4096, "hevc": 8192, "av1": 8192},
    "cpu": {"h264": 8192, "hevc": 8192, "av1": 8192},
}

MIN_W = 144
MIN_H = 48

# 体积估算的修正系数：同一份 CRF/CQ 下，硬编通常比软编略大一点。
ESTIMATE_FACTOR = {"nvenc": 1.0, "amf": 1.06, "qsv": 1.03, "cpu": 1.0}


def normalize(backend: str) -> str:
    """空值按 NVENC 处理 —— 旧的调用方（测试、脚本）没传 backend。"""
    b = (backend or "").lower()
    return b if b in ENCODERS else "nvenc"


def enc_name(backend: str, key: str) -> str:
    table = ENCODERS[normalize(backend)]
    return table.get(key, table["hevc"])


def max_dim(backend: str, key: str) -> int:
    return MAX_DIM[normalize(backend)].get(key, 8192)


def quality_value(backend: str, key: str, crf: int) -> int:
    b = normalize(backend)
    if b == "cpu" and key == "av1":
        # SVT-AV1 的 CRF 是 0..63 的另一把尺子：x265 CRF22 ≈ SVT CRF30
        v = round(crf * 1.3) + 2
        return max(1, min(63, v))
    lo, hi = (1, 51)
    v = int(crf) + _OFFSET[b].get(key, 0)
    return max(lo, min(hi, v))


def preset_args(backend: str, key: str, advanced: bool = True) -> list[str]:
    """预设。advanced=False 时一律给最朴素的一档，保出片优先。"""
    b = normalize(backend)
    if b == "nvenc":
        return ["-preset", "p6", "-tune", "hq"] if advanced else []
    if b == "amf":
        return ["-quality", "quality"] if advanced else []
    if b == "qsv":
        return ["-preset", "slow"] if advanced else []
    # CPU 的 AV1 是 libaom：它不认 -preset，用 -cpu-used（越大越快）
    if key == "av1":
        return ["-cpu-used", "6" if advanced else "8", "-row-mt", "1"]
    return ["-preset", "medium"]


def probe_args(backend: str, key: str) -> list[str]:
    """探测「完整参数集能不能跑」时用的那组参数，必须与正式命令一致。"""
    args = preset_args(backend, key, True)
    b = normalize(backend)
    if b == "nvenc" and key in ("h264", "hevc"):
        args += ["-spatial-aq", "1", "-aq-strength", "8", "-rc-lookahead", "20",
                 "-multipass", "qres"]  # fmt: skip
    return args


def video_args(
    backend: str,
    key: str,
    *,
    mode: str,
    crf: int,
    bitrate_kbps: int,
    advanced: bool = True,
) -> list[str]:
    """视频编码段的完整参数（不含 -vf / -pix_fmt / 色彩标签）。"""
    b = normalize(backend)
    return video_args_q(
        b,
        key,
        mode=mode,
        q=quality_value(b, key, crf),
        bitrate_kbps=bitrate_kbps,
        advanced=advanced,
    )


def video_args_q(
    backend: str,
    key: str,
    *,
    mode: str,
    q: int,
    bitrate_kbps: int,
    advanced: bool = True,
) -> list[str]:
    """同上，但质量数字已经是该后端自己的尺度（实况图直接给固定 CQ）。"""
    b = normalize(backend)
    out = ["-c:v", enc_name(b, key)]
    out += preset_args(b, key, advanced)
    q = max(0, min(63, int(q)))
    kbps = max(100, int(bitrate_kbps))

    if b == "nvenc":
        if mode == "bitrate":
            out += ["-rc", "cbr", "-b:v", f"{kbps}k",
                    "-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k"]  # fmt: skip
        else:
            # -b:v 0 必须显式给出，否则会退回默认 2Mbps 目标码率，-cq 被压制
            out += ["-rc", "vbr", "-cq", str(q), "-b:v", "0"]
        if advanced and key in ("h264", "hevc"):
            out += ["-spatial-aq", "1", "-aq-strength", "8",
                    "-rc-lookahead", "20", "-multipass", "qres"]  # fmt: skip
        return out

    if b == "amf":
        if mode == "bitrate":
            out += ["-rc", "cbr", "-b:v", f"{kbps}k", "-maxrate", f"{kbps}k"]
        else:
            # AMF 没有 CRF，最接近的是 CQP：I/P/B 三帧各给一个量化值。
            # qp_b 只有 h264_amf 有，HEVC / AV1 的 AMF 编码器没这个选项，
            # 多写一个就是「无法识别的选项」，整条命令直接失败。
            out += ["-rc", "cqp", "-qp_i", str(q), "-qp_p", str(q)]
            if key == "h264":
                out += ["-qp_b", str(q)]
        return out

    if b == "qsv":
        if mode == "bitrate":
            out += ["-b:v", f"{kbps}k", "-maxrate", f"{kbps}k"]
        else:
            # 只给 global_quality 就走 ICQ 模式，和 CRF 一样是感知质量
            out += ["-global_quality", str(q)]
        return out

    # CPU
    if mode == "bitrate":
        out += ["-b:v", f"{kbps}k", "-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k"]
    elif key == "av1":
        # libaom 的恒定质量必须显式关掉目标码率，否则 -crf 被忽略
        out += ["-crf", str(q), "-b:v", "0"]
    else:
        out += ["-crf", str(q)]
    if key == "hevc":
        # x265 会往 stderr 刷几十行版权和参数信息，压住它，报错才看得清
        out += ["-x265-params", "log-level=error"]
    return out
