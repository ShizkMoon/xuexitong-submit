# -*- coding: utf-8 -*-
"""附件上传：upload-ans 的 ueditorupload 接口。

页面的编辑器配置里 fileUrl 指向 /upload-ans/ueditorupload/attachment，
图片和普通文件都走这一个接口——它同时返回 objectid 与 objectIdEnc，
图片用 objectid 拼 star4 直链（页面里的 imageUrl 走的是另一个接口，
但 star4 对同一 objectid 同样可读，实测 200 image/png）。
"""

from __future__ import annotations

import json
import mimetypes
import time
from pathlib import Path

from .models import LOG, UploadContext, UploadResult
from .session import pause, request_with_retry

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}
STAR4_BASE = "https://p.ananas.chaoxing.com/star4"
READ_PATH = "/mooc-ans/ueditorupload/read?objectId={objectid}"
MAX_SIZE = 200 * 1024 * 1024


class UploadFailed(RuntimeError):
    """上传接口拒绝了文件（state != SUCCESS）。"""


def is_image(path: str | Path) -> bool:
    return Path(path).suffix.lower() in IMAGE_EXTS


def _guess_mime(path: Path) -> str:
    mime, _ = mimetypes.guess_type(path.name)
    return mime or "application/octet-stream"


def _last_modified(path: Path) -> str:
    """浏览器上传时带的 lastModifiedDate 格式（固定东八区串）。"""
    return time.strftime("%a %b %d %Y %H:%M:%S GMT+0800 (China Standard Time)",
                         time.localtime(path.stat().st_mtime))


def _objectid(payload: dict) -> str:
    oid = payload.get("objectid") or ""
    if oid:
        return str(oid)
    m = str(payload.get("url") or "")
    # /star4/<objectid>/origin.png 或 /ueditorupload/read?objectId=<objectid>
    for sep in ("/star4/", "objectId="):
        if sep in m:
            return m.split(sep, 1)[1].split("/")[0].split("&")[0]
    return ""


def embed_html(objectid: str, name: str, image: bool) -> str:
    """拼进答案 HTML 的片段（与页面编辑器插入的写法一致）。"""
    if image:
        return f'<img class="ans-ued-img" src="{STAR4_BASE}/{objectid}/origin.png"/>'
    return f'<a href="{READ_PATH.format(objectid=objectid)}">{name}</a>'


def upload_file(sess, ctx: UploadContext, path: str | Path) -> UploadResult:
    """上传单个文件到当前作业的 upload-ans，返回 objectid 与嵌入片段。"""
    p = Path(path).expanduser()
    if not p.is_file():
        raise FileNotFoundError(f"文件不存在：{p}")
    size = p.stat().st_size
    if size > MAX_SIZE:
        raise UploadFailed(f"文件过大（{size} 字节），超过 {MAX_SIZE} 上限")
    mime = _guess_mime(p)
    LOG.debug(f"上传 {p.name}（{size} 字节，{mime}）→ {ctx.endpoint}")
    with open(p, "rb") as fh:
        files = {"upfile": (p.name, fh.read(), mime)}
    data = {"name": p.name, "type": mime, "lastModifiedDate": _last_modified(p)}
    resp = request_with_retry(
        sess.client, "POST", ctx.endpoint,
        params=ctx.query(), files=files, data=data,
        headers={"Referer": ctx.referer, "Origin": "https://mooc1.chaoxing.com"},
        timeout=120.0)
    try:
        payload = json.loads(resp.text)
    except ValueError:
        raise UploadFailed(f"上传接口返回非 JSON（{resp.status_code}）：{resp.text[:200]}")
    if str(payload.get("state", "")).upper() != "SUCCESS":
        raise UploadFailed(f"上传被拒绝：{payload.get('state') or payload}")
    objectid = _objectid(payload)
    if not objectid:
        raise UploadFailed(f"响应里没有 objectid：{payload}")
    image = is_image(p)
    return UploadResult(
        original=payload.get("original") or p.name,
        objectid=objectid,
        object_id_enc=str(payload.get("objectIdEnc") or ""),
        url=str(payload.get("url") or ""),
        size=int(payload.get("size") or size),
        file_type=str(payload.get("fileType") or p.suffix),
        embed_html=embed_html(objectid, p.name, image),
        is_image=image,
    )


def upload_files(sess, ctx: UploadContext, paths) -> list[UploadResult]:
    """批量上传，逐个间隔，别把 upload-ans 打急。"""
    results: list[UploadResult] = []
    for i, path in enumerate(paths):
        if i:
            pause()
        results.append(upload_file(sess, ctx, path))
        LOG.step(f"已上传 {results[-1].original} → {results[-1].objectid}")
    return results
