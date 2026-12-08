"""剪贴侠 fetcher：registry 域。"""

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
from overseas import fetch_x, fetch_youtube, fetch_video_generic
from domestic import (fetch_bilibili, fetch_douyin, fetch_douyin_note, fetch_kuaishou,
                      fetch_wechat, fetch_xiaohongshu, fetch_dedao_live)
from generic import fetch_generic, fetch_image, fetch_videofile


REGISTRY = {
    "x": fetch_x,
    "douyin_note": fetch_douyin_note,
    "bilibili": fetch_bilibili,
    "youtube": fetch_youtube,
    "douyin": fetch_douyin,
    "kuaishou": fetch_kuaishou,
    "xiaohongshu": fetch_xiaohongshu,
    "wechat": fetch_wechat,
    "dedao_live": fetch_dedao_live,
    "dedao": fetch_generic,
    "image": fetch_image,
    "videofile": fetch_videofile,
    "localmedia": fetch_videofile,
}

def fetch(url: str, cfg: dict) -> dict:
    platform = P.platform_of(url)

    # ===== 字幕优先：所有视频平台先试字幕，拿到就直接返回，绝不下载视频 =====
    if platform in ("x", "youtube", "bilibili", "vimeo", "ted", "podcast", "weibo") \
            and cfg.get("subtitle_first", True):
        proxy = _proxy(cfg, platform)
        try:
            cues, src = _subtitles().fetch_subtitles(platform, url, proxy)
            if cues:
                rec = _empty(platform, "video", url, url)
                rec["cues"] = cues
                rec["_meta"]["subtitle_src"] = src
                rec["title"] = _title_from_cues(cues, url)
                # 标题尽量拿平台元数据（不下载视频）
                if platform in ("x", "youtube", "bilibili"):
                    meta = yt_dlp_json(url, proxy) or {}
                    rec["title"] = meta.get("title") or rec["title"]
                    rec["duration"] = float(meta.get("duration") or 0)
                    rec["text"] = meta.get("description") or ""
                    rec["_meta"]["yt"] = {k: meta.get(k) for k in ("title", "duration")}
                log(f"[字幕优先] {platform} 命中 {src} · {len(cues)} 段 · 未下载视频")
                return rec
        except Exception as e:
            log(f"[warn] 字幕优先探测失败({platform}): {e}")

    if platform == "douyin":
        # 短链 v.douyin.com 要先跳转才知道是「视频」还是「图文」
        real = url
        if "v.douyin.com" in url:
            real = curl(url, _proxy(cfg, "douyin"), timeout=30, follow=True, head_only=True) or url
        if _is_douyin_note(real) or _is_douyin_note(url):
            return fetch_douyin_note(url, cfg)
    fn = REGISTRY.get(platform)
    if fn:
        return fn(url, cfg)
    if P.is_video_platform(platform):
        return fetch_video_generic(platform, url, cfg)
    return fetch_generic(url, cfg)

