"""剪贴侠 fetcher：generic 域。"""

from __future__ import annotations

import html as html_mod
import json
import re
import subprocess
import tempfile
import urllib.parse
from pathlib import Path

from common import (UA, chrome_fetch, curl, extract_article, ffmpeg, ffprobe_duration,
                    http_text, log, which, yt_dlp_json, yt_dlp_audio, ego_fetch,
                    trafilatura_extract, probe_proxy, ytdlp_proxy,
                    xnotes as _xnotes_getter)
import ego_scripts
import platforms as P
import subtitles as _SUB
import time
from fetchers_shared import *   # noqa: F401,F403


def fetch_generic(url: str, cfg: dict) -> dict:
    rec = _empty("generic", "article", url, url)
    proxy = _proxy(cfg, "generic")
    title, text = extract_article(url, proxy)
    if len(text.strip()) < 400:
        log("[fallback] 静态正文不足，改用无头 Chrome 渲染")
        dom = chrome_fetch(url)
        t2, x2 = trafilatura_extract(dom, url)
        if len(x2.strip()) > len(text.strip()):
            title, text = (t2 or title), x2
        if len(x2.strip()) < 400:
            # 再退：Ego（真实登录态）
            plain = ego_fetch(url, wait_ms=5000) or ""
            if plain:
                body = re.sub(r"<script[^>]*>.*?</script>", " ", plain, flags=re.S)
                body = re.sub(r"<style[^>]*>.*?</style>", " ", body, flags=re.S)
                body = re.sub(r"<[^>]+>", " ", body)
                candidate = re.sub(r"\s+", " ", html_mod.unescape(body)).strip()
                # ⚠️ 关键：反爬页/安全限制页不能当正文
                if _looks_like_block_page(candidate):
                    log("[generic] Ego 拿到的是反爬/安全限制页，丢弃")
                    raise RuntimeError("页面被反爬拦截（安全限制/验证页），不是文章内容")
                if len(candidate) > len(text.strip()):
                    text = candidate
                    log(f"[generic] Ego 兜底 {len(text)} 字")
    rec["title"] = title or url
    rec["text"] = text
    return rec

def fetch_videofile(url: str, cfg: dict) -> dict:
    if url.startswith("file://"):
        p = Path(urllib.parse.unquote(url[7:]))
    else:
        p = Path(url).expanduser()
        if not p.is_absolute():
            p = p.resolve()
    if not p.exists():
        raise RuntimeError(f"文件不存在：{p}")
    rec = _empty("localmedia", "video", p.stem, url)
    rec["duration"] = ffprobe_duration(p)
    if p.suffix.lower() in (".mp3", ".m4a", ".wav", ".flac"):
        rec["_mp3"] = str(p)
    else:
        rec["_mp3"] = str(_extract_mp3(p))
    return rec

def fetch_image(url: str, cfg: dict) -> dict:
    rec = _empty("image", "image", "图片笔记", url)
    tmp = Path(tempfile.mkdtemp(prefix="jintiexia-img-")) / "in.img"
    if url.startswith("data:"):
        import base64
        tmp.write_bytes(base64.b64decode(url.split(",", 1)[1]))
    elif url.startswith("file://"):
        tmp = Path(urllib.parse.unquote(url[7:]))
    else:
        tmp.write_bytes(http_text(url, _proxy(cfg, "image"), timeout=90, binary=True))
    if tmp.stat().st_size > 3_500_000:
        small = tmp.with_suffix(".jpg")
        ffmpeg("-i", str(tmp), "-vf", "scale='min(1600,iw)':-1", "-q:v", "4", str(small))
        if small.exists():
            tmp = small
    mime = "image/jpeg" if tmp.suffix.lower() in (".jpg", ".jpeg") else "image/png"
    import base64 as b64
    rec["_data_url"] = f"data:{mime};base64," + b64.b64encode(tmp.read_bytes()).decode()
    rec["_ocr"] = _ocr(tmp, cfg)
    return rec

