"""不会读取凭据的环境诊断；只有显式 online 才尝试登录。"""
from __future__ import annotations

import importlib.metadata
import importlib.util
import os
from pathlib import Path
import shutil
import sys


def default_cache_dir() -> Path:
    if os.environ.get("XXSUBMIT_CACHE_DIR"):
        return Path(os.environ["XXSUBMIT_CACHE_DIR"]).expanduser()
    if Path("E:/").exists():
        return Path("E:/codex/downloads")
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".cache"))) / "xuexitong-submit"


def _dependency(module: str, distribution: str) -> tuple[bool, str]:
    # Top-level specs avoid importing packages (especially faster_whisper).
    try:
        found = importlib.util.find_spec(module) is not None
    except (ImportError, ValueError, AttributeError):
        found = False
    if not found:
        return False, f"未安装；请安装 {distribution}"
    try:
        version = importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        version = "版本信息不可用"
    return True, f"可用（{version}）"


def diagnose(online: bool = False, cache_dir=None) -> dict:
    """返回 JSON 可序列化结果。缺少可选语音组件不影响核心 CLI。"""
    checks = []

    def add(name, ok, required, detail):
        checks.append({"name": name, "ok": bool(ok), "required": required, "detail": detail})

    add("python", sys.version_info >= (3, 10), True,
        f"Python {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}；要求 >=3.10")
    for module, distribution, required in (
        ("requests", "requests", True),
        ("xuexitong_mcp", "xuexitong-cli", True),
        ("Crypto", "pycryptodome", True),
        ("faster_whisper", "faster-whisper", False),
    ):
        available, detail = _dependency(module, distribution)
        add(distribution, available, required, detail)
    add("ffmpeg", shutil.which("ffmpeg") is not None, False,
        "已找到 ffmpeg" if shutil.which("ffmpeg") else "未找到 ffmpeg；语音预处理可能不可用")
    cache = Path(cache_dir).expanduser() if cache_dir is not None else default_cache_dir()
    try:
        parent = cache
        while not parent.exists() and parent != parent.parent:
            parent = parent.parent
        writable = parent.is_dir() and os.access(parent, os.W_OK)
        free = shutil.disk_usage(parent).free
        add("audio-cache", writable, False,
            f"{cache}；{'可写' if writable else '不可写'}；可用空间 {free / (1024 ** 3):.2f} GiB")
        models = cache / "whisper-models"
        model_found = models.is_dir() and any(
            p.is_file() and p.stat().st_size > 0 for p in models.rglob("model.bin")
        )
        add("audio-model", model_found, False,
            f"{models}；" + ("发现本地模型文件（未验证完整性）" if model_found else "尚无本地模型；首次转写需要下载"))
    except OSError:
        add("audio-cache", False, False, "无法检查语音缓存目录或磁盘空间")
    if online:
        try:
            from .session import XxtSession
            XxtSession().ensure_login()
        except Exception:
            # Third-party messages can include account details, cookies or URLs.
            add("session", False, True, "在线登录检查失败；请使用登录命令核对会话（已隐藏账户与异常正文）")
        else:
            add("session", True, True, "在线登录检查通过（不显示账户或 Cookie）")
    return {
        "ok": all(item["ok"] for item in checks if item["required"]),
        "online": bool(online),
        "checks": checks,
    }
