"""Read-only audio downloads and lazy, disk-backed local transcription.

No playback events or learning-progress requests are issued by this module.
Heavy transcription dependencies are optional and imported only for pending audio.
"""
from __future__ import annotations

import gc
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urljoin, urlparse


PROFILES = {
    "low-memory": {"model": "base.en", "threads": 4},
    "accurate": {"model": "small.en", "threads": 4},
}


def default_cache_dir() -> Path:
    if os.environ.get("XXSUBMIT_CACHE_DIR"):
        return Path(os.environ["XXSUBMIT_CACHE_DIR"]).expanduser()
    if Path("E:/").exists():
        return Path("E:/codex/downloads")
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".cache"))) / "xuexitong-submit"


def _official_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        return (parsed.scheme in ("https", "http") and not parsed.username
                and not parsed.password and parsed.port in (None, 80, 443)
                and any(host == domain or host.endswith("." + domain)
                        for domain in ("chaoxing.com", "chaoxingcdn.com")))
    except ValueError:
        return False


def _get_official(sess, url, **kwargs):
    """Validate each redirect before it receives a request or Referer."""
    for _ in range(6):
        if not _official_url(url):
            raise ValueError("Audio redirect must use an official Chaoxing host")
        response = sess.get(url, allow_redirects=False, **kwargs)
        status = getattr(response, "status_code", 200)
        if not 300 <= status < 400:
            return response
        location = response.headers.get("Location") or response.headers.get("location")
        response.close()
        if not location:
            raise ValueError("Audio redirect has no Location")
        url = urljoin(url, location)
    raise ValueError("Too many audio redirects")


def _safe_filename(filename: str, objectid: str) -> str:
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", name).strip(" .")
    if not name:
        name = objectid + ".mp3"
    if not name.lower().endswith(".mp3"):
        name += ".mp3"
    return name[:180]


def _media(page):
    seen = set()

    def visit(question):
        for item in question.audio:
            objectid = item.get("objectid", "").lower()
            if not re.fullmatch(r"[0-9a-f]{32}", objectid):
                raise ValueError("Invalid audio objectid")
            if objectid not in seen:
                seen.add(objectid)
                yield item
        for child in question.children:
            yield from visit(child)

    for question in page.questions:
        yield from visit(question)


def download_audio(sess, page, output_dir) -> list[dict]:
    """Download official metadata/media with GET only; atomically install files."""
    if not _official_url(page.url):
        raise ValueError("Audio page must use an official Chaoxing host")
    destination = Path(output_dir).resolve()
    destination.mkdir(parents=True, exist_ok=True)
    results = []
    for number, media in enumerate(_media(page), 1):
        objectid = media["objectid"].lower()
        filename = _safe_filename(media.get("filename", ""), objectid)
        metadata_response = _get_official(
            sess,
            urljoin(page.url, "/ananas/status/" + objectid),
            headers={"Referer": page.url})
        try:
            metadata_response.raise_for_status()
            metadata = metadata_response.json()
        finally:
            close = getattr(metadata_response, "close", None)
            if close:
                close()
        media_url = metadata.get("http") if isinstance(metadata, dict) else None
        if not isinstance(media_url, str) or not _official_url(media_url):
            raise ValueError(f"Audio {number}: missing or non-official metadata http URL")
        response = _get_official(sess, media_url, headers={"Referer": page.url},
                                 timeout=90, stream=True)
        temporary = None
        try:
            response.raise_for_status()
            if getattr(response, "url", None) and not _official_url(response.url):
                raise ValueError(f"Audio {number}: non-official media redirect")
            ctype = response.headers.get("Content-Type", response.headers.get("content-type", "")).lower()
            if ctype.startswith("text/") or any(t in ctype for t in ("json", "xml", "html")):
                raise ValueError(f"Audio {number}: server did not return audio")
            path = destination / f"{number:02d}-{filename}"
            size = 0
            prefix = bytearray()
            with tempfile.NamedTemporaryFile(dir=destination, prefix=".audio-", suffix=".part",
                                             delete=False) as handle:
                temporary = Path(handle.name)
                iterator = getattr(response, "iter_content", None)
                chunks = (iterator(chunk_size=256 * 1024) if iterator
                          else (getattr(response, "content", b""),))
                for chunk in chunks:
                    if not chunk:
                        continue
                    if len(prefix) < 512:
                        prefix.extend(chunk[:512 - len(prefix)])
                    handle.write(chunk)
                    size += len(chunk)
            if not size or bytes(prefix).lstrip().lower().startswith(
                    (b"<!doctype", b"<html", b"<script", b"{", b"[")):
                raise ValueError(f"Audio {number}: empty or invalid media response")
            expected = response.headers.get("Content-Length", response.headers.get("content-length"))
            if expected and not response.headers.get("Content-Encoding") and size != int(expected):
                raise ValueError(f"Audio {number}: incomplete download")
            os.replace(temporary, path)
            temporary = None
            results.append({"number": number, "objectid": objectid, "filename": filename,
                            "path": str(path), "bytes": size})
        finally:
            close = getattr(response, "close", None)
            if close:
                close()
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return results


def _settings(profile, model, threads, beam_size):
    if profile not in PROFILES:
        raise ValueError("Unknown transcription profile: " + str(profile))
    threads = PROFILES[profile]["threads"] if threads is None else threads
    if (not isinstance(threads, int) or isinstance(threads, bool) or threads < 1
            or not isinstance(beam_size, int) or isinstance(beam_size, bool) or beam_size < 1):
        raise ValueError("threads and beam_size must be positive integers")
    return {
        "model": str(model or PROFILES[profile]["model"]), "device": "cpu",
        "computeType": "int8", "cpuThreads": threads, "numWorkers": 1,
        "beamSize": beam_size, "language": "en", "vadFilter": True,
        "conditionOnPreviousText": False, "sampleRate": 16000,
    }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _valid_cached(result, digest, settings) -> bool:
    if (not isinstance(result, dict) or result.get("schemaVersion") != 1
            or result.get("contentSha256") != digest or result.get("settings") != settings
            or not isinstance(result.get("segments"), list)
            or not isinstance(result.get("text"), str)):
        return False
    # Empty, successfully transcribed silence is also a completed result.
    duration = result.get("duration")
    if not isinstance(duration, (float, int)) or not math.isfinite(duration) or duration < 0:
        return False
    rows = result["segments"]
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("text"), str):
            return False
        start, end = row.get("start"), row.get("end")
        if (not isinstance(start, (int, float)) or not isinstance(end, (int, float))
                or not math.isfinite(start) or not math.isfinite(end) or not 0 <= start <= end):
            return False
    return result["text"] == "\n".join(row["text"] for row in rows)


def _atomic_json(destination: Path, data: dict):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=destination.parent,
                                         prefix=".transcript-", suffix=".part", delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(data, handle, ensure_ascii=False, indent=2, allow_nan=False)
        os.replace(temporary, destination)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _transcribe_one(model, audio, settings, cache_root: Path):
    import numpy as np

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        candidate = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/WinGet/Links/ffmpeg.exe"
        if candidate.is_file():
            ffmpeg = str(candidate)
    if not ffmpeg:
        raise RuntimeError("FFmpeg was not found; add ffmpeg to PATH")
    temporary_root = cache_root / "xuexitong-listening" / "tmp"
    temporary_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="decode-", dir=temporary_root) as temporary:
        pcm = Path(temporary) / "audio.f32"
        subprocess.run(
            [ffmpeg, "-nostdin", "-v", "error", "-threads", "1", "-i", audio["path"],
             "-f", "f32le", "-ac", "1", "-ar", str(settings["sampleRate"]), str(pcm)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True,
            timeout=300)
        if not pcm.stat().st_size or pcm.stat().st_size % 4:
            raise ValueError("FFmpeg produced empty or incomplete float32 PCM")
        samples = np.memmap(pcm, dtype=np.float32, mode="r")
        segments = None
        try:
            segments, info = model.transcribe(
                samples, language=settings["language"], beam_size=settings["beamSize"],
                vad_filter=settings["vadFilter"],
                condition_on_previous_text=settings["conditionOnPreviousText"])
            rows = [{"start": round(float(s.start), 2), "end": round(float(s.end), 2),
                     "text": s.text.strip()} for s in segments]
            return {"duration": float(info.duration), "segments": rows,
                    "text": "\n".join(row["text"] for row in rows)}
        finally:
            # Closing the generator releases model/feature references before the map.
            try:
                close = getattr(segments, "close", None)
                if close is not None:
                    close()
            finally:
                samples._mmap.close()


def _work_slug(manifest: dict) -> str:
    """缓存文件名前缀：用 workId 隔离不同作业的同序号音频，缺 workId 时留空。"""
    work = manifest.get("work")
    work_id = str((work if isinstance(work, dict) else {}).get("workId") or "")
    slug = re.sub(r"[^0-9A-Za-z_-]", "", work_id)[:32]
    return f"{slug}-" if slug else ""


def transcribe_manifest(manifest_path, output_dir=None, profile="low-memory",
                        model=None, threads=None, beam_size=5, only=None, force=False,
                        cache_dir=None) -> dict:
    """Transcribe a manifest's audio, validating cache by content and settings.

    Models must already be cached (or supplied as a local model directory).
    The function returns JSON-safe results and never imports Whisper/NumPy on a
    complete cache hit or empty selection.
    """
    manifest_path = Path(manifest_path).resolve()
    destination = Path(output_dir).resolve() if output_dir else manifest_path.parent
    settings = _settings(profile, model, threads, beam_size)
    # cpuThreads 只影响本机速度、不影响转写内容，不进缓存身份（换机器不该失效）
    identity = {key: value for key, value in settings.items() if key != "cpuThreads"}
    root = Path(cache_dir).expanduser() if cache_dir is not None else default_cache_dir()
    manifest = json.loads(manifest_path.read_text("utf-8"))
    if not isinstance(manifest, dict) or not isinstance(manifest.get("audio"), list):
        raise ValueError("Manifest must contain an audio list")
    selected = set(only) if only is not None else None
    pending = []
    results = []
    seen = set()
    for item in manifest["audio"]:
        if not isinstance(item, dict):
            raise ValueError("Manifest audio entries must be objects")
        number = item.get("number")
        if not isinstance(number, int) or isinstance(number, bool) or number < 1 or number in seen:
            raise ValueError("Manifest audio numbers must be unique positive integers")
        seen.add(number)
        if selected is not None and number not in selected:
            continue
        audio = dict(item)
        source = Path(audio["path"])
        if not source.is_absolute():
            source = manifest_path.parent / source
        source = source.resolve()
        if not source.is_file():
            raise FileNotFoundError(source)
        audio["path"] = str(source)
        digest = _sha256(source)
        path = destination / f"listening-transcript-{_work_slug(manifest)}{number:02d}.json"
        cached = None
        if not force and path.is_file():
            try:
                candidate = json.loads(path.read_text("utf-8"))
                if _valid_cached(candidate, digest, identity):
                    cached = candidate
            except (OSError, ValueError, TypeError):
                pass
        if cached is not None:
            # Paths/numbers are presentation metadata, not a cache identity.
            results.append({**cached, "audio": audio, "path": str(path), "cached": True})
        else:
            pending.append((audio, digest, path))
    if selected is not None and selected - seen:
        raise ValueError(f"Unknown audio numbers: {sorted(selected - seen)}")
    if pending:
        destination.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault("HF_HOME", str(root / "huggingface"))
        os.environ.setdefault("HF_HUB_CACHE", str(root / "huggingface" / "hub"))
        os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        os.environ["OMP_NUM_THREADS"] = str(settings["cpuThreads"])
        os.environ["OPENBLAS_NUM_THREADS"] = str(settings["cpuThreads"])
        from faster_whisper import WhisperModel

        whisper = WhisperModel(
            settings["model"], device="cpu", compute_type="int8",
            cpu_threads=settings["cpuThreads"], num_workers=1,
            download_root=str(root / "whisper-models"), local_files_only=True)
        try:
            for audio, digest, path in pending:
                try:
                    result = {
                        "schemaVersion": 1, "audio": audio, "settings": dict(identity),
                        "contentSha256": digest,
                        **_transcribe_one(whisper, audio, settings, root),
                    }
                    if not _valid_cached(result, digest, identity):
                        raise ValueError("Transcription returned incomplete or invalid data")
                    _atomic_json(path, result)
                    results.append({**result, "path": str(path), "cached": False})
                finally:
                    gc.collect()
        finally:
            del whisper
            gc.collect()
    results.sort(key=lambda row: row["audio"]["number"])
    return {
        "manifest": str(manifest_path), "outputDir": str(destination),
        "profile": profile, "settings": settings, "processed": len(pending),
        "cached": len(results) - len(pending), "results": results,
    }
