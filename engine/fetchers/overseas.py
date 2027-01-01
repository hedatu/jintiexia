"""剪贴侠 fetcher：overseas 域。"""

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


def _has_audio_stream(src: Path) -> bool:
    """ffprobe 判断媒体有没有音轨。没有 ffprobe 时退化为 ffmpeg stderr 解析。"""
    try:
        pr = which("ffprobe")
        if pr:
            r = subprocess.run([pr, "-v", "error", "-select_streams", "a",
                                "-show_entries", "stream=codec_type", "-of", "csv=p=0",
                                str(src)], capture_output=True, text=True)
            return bool((r.stdout or "").strip())
    except Exception:
        pass
    # 没有 ffprobe：用 ffmpeg -i 看 stderr 是否含 Audio:
    try:
        r = subprocess.run([which("ffmpeg"), "-i", str(src)],
                           capture_output=True, text=True)
        return "Audio:" in (r.stderr or "")
    except Exception:
        return True   # 判断不了就当作有音轨，走原路径


def fetch_x(url: str, cfg: dict) -> dict:
    """X 帖：解析 master m3u8 取 X 自动字幕（零成本、逐词时间戳）；无字幕再转写。"""
    rec = _empty("x", "video", url, url)
    proxy = _proxy(cfg, "x")
    # 注：X 的文章跳转是 JS 客户端跳转，curl 探测不到 /i/article/，
    # 只能靠 yt-dlp 报 Unsupported URL 才知道。已把 yt-dlp 重试降到 1 次。
    meta = yt_dlp_json(url, proxy)
    if not meta:
        # 可能是 X 的「文章」(article)：yt-dlp 只认视频，且会跳到登录页。
        # 用本机浏览器（有登录态）抓长文。
        log("[x] yt-dlp 失败，尝试按 X 文章抓取")
        art = _x_article_via_ego(url)
        if art.get("text"):
            rec["title"] = art.get("title") or rec["title"]
            rec["text"] = art["text"]
            rec["kind"] = "article"
            rec["_meta"]["source"] = "x-article-ego"
            return rec
        raise RuntimeError("yt-dlp 抓取 X 元数据失败（可能需要 cookie 或代理）")
    rec["_meta"] = meta
    desc = meta.get("description") or ""
    rec["title"] = (meta.get("title") or desc[:70] or url).strip()
    rec["text"] = desc
    rec["duration"] = float(meta.get("duration") or 0)

    if not meta.get("formats"):
        # 纯文字/图片帖，没有视频
        rec["kind"] = "article"
        return rec

    xnotes = _xnotes_getter()
    master = xnotes.find_master_m3u8(meta)
    if master:
        try:
            info = xnotes.parse_master(xnotes.http_get(master, proxy).decode("utf-8", "replace"))
            subs = info.get("subtitles") or []
            if subs:
                # 中文字幕优先，其次英文，其次任意
                pick = None
                for want in ("zh", "en"):
                    pick = next((s for s in subs if s["lang"].lower().startswith(want)), None)
                    if pick:
                        break
                pick = pick or subs[0]
                pick["proxy"] = proxy
                vtt, _ = xnotes.fetch_vtt(pick)
                rec["cues"] = xnotes.merge_cues(xnotes.vtt_to_cues(vtt))
                rec["_meta"]["subtitle_lang"] = pick["lang"]
                log(f"[x] 原生字幕 {pick['lang']}：{len(rec['cues'])} 段")
                return rec
        except Exception as e:
            log(f"[warn] X 字幕解析失败：{e}")

    # 无字幕 → 音轨转写
    best = next((f for f in meta["formats"] if (f.get("format_id") or "").startswith("http-")), None)
    tmp = Path(tempfile.mkdtemp(prefix="jintiexia-x-"))
    if best and best.get("url"):
        raw = http_text(best["url"], proxy, timeout=600, binary=True)
        src = tmp / "src.mp4"
        src.write_bytes(raw)
    else:
        src = yt_dlp_audio(url, proxy, tmp)

    # GIF / 无声视频：没有音轨，抽音频必然报 "Output file does not contain any stream"。
    # 这种情况不该整条失败 —— 改按文章走（保留标题+描述，不设 _mp3）。
    if not _has_audio_stream(src):
        log("[x] 无音轨（GIF/无声），按文章处理")
        rec["kind"] = "article"
        rec["_meta"]["source"] = "x-no-audio"
        return rec

    rec["_mp3"] = str(_to_mp3(src, tmp))
    return rec

def fetch_youtube(url: str, cfg: dict) -> dict:
    rec = _empty("youtube", "video", url, url)
    proxy = _proxy(cfg, "youtube")
    meta = yt_dlp_json(url, proxy)
    if not meta:
        raise RuntimeError("yt-dlp 抓 YouTube 失败（检查代理）")
    rec["_meta"] = meta
    rec["title"] = meta.get("title") or url
    rec["duration"] = float(meta.get("duration") or 0)
    rec["text"] = (meta.get("description") or "")[:20000]

    # 1) 原生字幕优先
    subs = (meta.get("subtitles") or {})
    autos = (meta.get("automatic_captions") or {})
    for bucket, label in ((subs, "native"), (autos, "auto")):
        for lang in ("zh-Hans", "zh-CN", "zh", "en", "en-US"):
            if lang in bucket:
                try:
                    cues = _download_yt_captions(url, lang, proxy)
                    if cues:
                        rec["cues"] = cues
                        rec["_meta"]["subtitle_src"] = f"youtube-{label}:{lang}"
                        log(f"[youtube] {label} 字幕 {lang}：{len(cues)} 段")
                        return rec
                except Exception as e:
                    log(f"[warn] YouTube {label} 字幕 {lang} 失败：{e}")
    # 2) 无字幕 → 转写
    tmp = Path(tempfile.mkdtemp(prefix="jintiexia-yt-"))
    src = yt_dlp_audio(url, proxy, tmp)
    if src:
        rec["_mp3"] = str(_to_mp3(src, tmp))
    return rec

def _download_yt_captions(url: str, lang: str, proxy: str | None) -> list[dict]:
    xnotes = _xnotes_getter()
    tmp = Path(tempfile.mkdtemp(prefix="jintiexia-subs-"))
    cmd = [which("yt-dlp"), "--skip-download", "--write-subs", "--write-auto-subs",
           "--sub-langs", lang, "--sub-format", "vtt", "-o", str(tmp / "sub.%(ext)s")]
    if proxy:
        cmd += ["--proxy", proxy]
    cmd.append(url)
    subprocess.run(cmd, capture_output=True, timeout=300)
    vtts = list(tmp.glob("*.vtt"))
    if not vtts:
        return []
    raw = vtts[0].read_text(encoding="utf-8", errors="replace")
    return xnotes.merge_cues(xnotes.vtt_to_cues(raw))

def fetch_video_generic(platform: str, url: str, cfg: dict) -> dict:
    """YouTube/TED/Vimeo/播客/微博 等 yt-dlp 能吃的。"""
    rec = _empty(platform, "video", url, url)
    proxy = _proxy(cfg, platform)
    meta = yt_dlp_json(url, proxy)
    if meta:
        rec["_meta"] = meta
        rec["title"] = meta.get("title") or url
        rec["text"] = (meta.get("description") or "")[:20000]
        rec["duration"] = float(meta.get("duration") or 0)
    if platform == "youtube" and meta:
        return fetch_youtube(url, cfg)
    tmp = Path(tempfile.mkdtemp(prefix=f"jintiexia-{platform}-"))
    src = yt_dlp_audio(url, proxy, tmp)
    if src:
        rec["_mp3"] = str(_to_mp3(src, tmp))
    elif not rec["title"]:
        raise RuntimeError(f"{platform} 视频下载失败")
    return rec

