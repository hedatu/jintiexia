#!/usr/bin/env python3
"""字幕优先策略：全平台统一入口。

核心原则：**能拿字幕就拿字幕，绝不为了拿文案去下载视频**。
下载视频只在「真的没有字幕」时才发生，而且要用户明确允许（或配置允许）。

优先级（从零成本到高成本）：
    1. 平台侧已生成的字幕（X 自动字幕 / B站 CC / YouTube 字幕 / 抖音图文长文）
    2. 页面里内嵌的字幕文件（VTT/SRT/ASS，常见于各站 SSR 数据）
    3. 第三方字幕 API（可选，配置了才用）
    4. 音轨转写（下载音频 → whisper）—— 最后手段

每一步都记录来源，写进笔记 frontmatter 的 subtitle_src。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Callable

from common import UA, http_text, log, which


# ---------------------------------------------------------------- VTT / SRT / ASS 解析

def parse_vtt(text: str) -> list[dict]:
    """WebVTT → cues。兼容 X 的 <X-word-ms> 标签。"""
    cues = []
    for block in re.split(r"\n\n+", (text or "").replace("\r\n", "\n")):
        if "-->" not in block:
            continue
        lines = block.strip().split("\n")
        tline = next((l for l in lines if "-->" in l), None)
        if not tline:
            continue
        try:
            start, end = [x.strip().split(" ")[0] for x in tline.split("-->")[:2]]
        except Exception:
            continue
        body = "\n".join(l for l in lines if "-->" not in l and not l.strip().isdigit())
        body = re.sub(r"<[^>]+>", "", body)
        body = re.sub(r"\s+", " ", body).strip()
        if body:
            cues.append({"start": start, "end": end, "text": body})
    return cues


def parse_srt(text: str) -> list[dict]:
    """SubRip → cues。"""
    cues = []
    for block in re.split(r"\n\s*\n", (text or "").replace("\r\n", "\n")):
        lines = [l for l in block.strip().split("\n") if l.strip()]
        if not lines:
            continue
        idx = 0
        if lines[0].strip().isdigit():
            idx = 1
        if idx >= len(lines) or "-->" not in lines[idx]:
            continue
        span = lines[idx].split("-->")
        try:
            start = span[0].strip().replace(",", ".")
            end = span[1].strip().split(" ")[0].replace(",", ".")
        except Exception:
            continue
        body = re.sub(r"<[^>]+>", "", " ".join(lines[idx + 1:])).strip()
        if body:
            cues.append({"start": start, "end": end, "text": body})
    return cues


def parse_ass(text: str) -> list[dict]:
    """ASS/SSA → cues（取 Dialogue 行）。"""
    cues = []
    for line in (text or "").splitlines():
        if not line.startswith("Dialogue:"):
            continue
        parts = line.split(",", 9)
        if len(parts) < 10:
            continue
        try:
            start = _ass_ts(parts[1])
            end = _ass_ts(parts[2])
        except Exception:
            continue
        body = re.sub(r"\{[^}]*\}", "", parts[9]).strip()
        body = body.replace("\\N", " ").replace("\\n", " ")
        if body:
            cues.append({"start": start, "end": end, "text": body})
    return cues


def _ass_ts(raw: str) -> str:
    h, m, s = raw.strip().split(":")
    return f"{int(h):02d}:{int(m):02d}:{int(float(s)):02d}"


def parse_any(text: str, hint: str = "") -> list[dict]:
    """自动识别格式并解析。"""
    head = (text or "")[:200]
    if "WEBVTT" in head or hint.endswith(".vtt"):
        return parse_vtt(text)
    if "[Script Info]" in head or "Dialogue:" in head or hint.endswith(".ass"):
        return parse_ass(text)
    if "-->" in head:
        # 靠逗号做小数点的判为 SRT
        return parse_srt(text) if re.search(r"\d,\d{3}\s*-->", head) else parse_vtt(text)
    return []


def merge(cues: list[dict], gap: float = 0.9, max_len: int = 220) -> list[dict]:
    """把碎句合并成可读段落（字幕通常是逐句甚至逐词的）。"""
    def f(t: str) -> float:
        p = t.split(":")
        try:
            return sum(float(x) * 60 ** (len(p) - 1 - i) for i, x in enumerate(p))
        except Exception:
            return 0.0
    out, cur = [], None
    for c in cues:
        if cur is None:
            cur = dict(c)
        elif f(c["start"]) - f(cur["end"]) <= gap and len(cur["text"]) + len(c["text"]) < max_len:
            cur["text"] += " " + c["text"]
            cur["end"] = c["end"]
        else:
            out.append(cur)
            cur = dict(c)
    if cur:
        out.append(cur)
    return out


# ---------------------------------------------------------------- 页面内嵌字幕探测

SUBTITLE_URL_PATTERNS = [
    r'"subtitle_url"\s*:\s*"([^"]+)"',
    r'"subtitleUrl"\s*:\s*"([^"]+)"',
    r'"vtt"\s*:\s*"([^"]+\.vtt[^"]*)"',
    r'"(https?:[^"]*\.(?:vtt|srt|ass)(?:\?[^"]*)?)"',
    r'"subtitle"\s*:\s*\{[^}]*"url"\s*:\s*"([^"]+)"',
]


def find_subtitle_urls(html: str) -> list[str]:
    """从页面 HTML/JSON 里挖出字幕文件 URL。"""
    found: list[str] = []
    text = (html or "").replace("\\u002F", "/").replace("\\/", "/")
    for pat in SUBTITLE_URL_PATTERNS:
        for m in re.finditer(pat, text):
            u = m.group(1)
            if u.startswith("//"):
                u = "https:" + u
            if u.startswith("http") and u not in found:
                found.append(u)
    return found


def try_page_subtitles(html: str, proxy: str | None, headers: dict | None = None) -> tuple[list[dict], str]:
    """在页面里找字幕并下载解析。返回 (cues, 来源说明)。"""
    for u in find_subtitle_urls(html):
        try:
            raw = http_text(u, proxy, timeout=45, headers=headers)
            cues = parse_any(raw, u)
            if cues:
                log(f"[字幕] 页面内嵌字幕命中：{u[:70]}")
                return merge(cues), f"inline:{Path(u).suffix.lstrip('.')}"
        except Exception as e:
            log(f"[warn] 页面字幕下载失败 {u[:50]}: {e}")
    return [], ""


# ---------------------------------------------------------------- 主流平台字幕探测

def try_youtube(url: str, proxy: str | None) -> tuple[list[dict], str]:
    """YouTube：优先人工字幕，其次自动字幕。不下载视频。"""
    import subprocess
    tmp = Path(__import__("tempfile").mkdtemp(prefix="jt-sub-"))
    lang_order = ["zh-Hans", "zh-CN", "zh", "en", "en-US"]
    for kind, flag in (("native", "--write-subs"), ("auto", "--write-auto-subs")):
        cmd = [which("yt-dlp"), "--skip-download", flag, "--sub-format", "vtt/srt/best",
               "--sub-langs", ",".join(lang_order), "--no-warnings",
               "-o", str(tmp / "s.%(ext)s")]
        if proxy:
            from common import ytdlp_proxy
            p2 = ytdlp_proxy(proxy)
            if p2:
                cmd += ["--proxy", p2]
        cmd.append(url)
        try:
            subprocess.run(cmd, capture_output=True, timeout=180)
        except Exception as e:
            log(f"[warn] yt-dlp 字幕 {kind} 失败: {e}")
        for f in sorted(tmp.glob("*.vtt")) + sorted(tmp.glob("*.srt")):
            try:
                cues = parse_any(f.read_text(encoding="utf-8", errors="replace"), f.name)
                if cues:
                    return merge(cues), f"youtube-{kind}:{f.stem.split('.')[-1]}"
            except Exception:
                continue
    return [], ""


def try_bilibili(url: str, proxy: str | None) -> tuple[list[dict], str]:
    """B站：官方 CC 字幕 API。"""
    m = re.search(r"(BV[0-9A-Za-z]{10,}|av\d+)", url)
    if not m:
        return [], ""
    bv = m.group(1)
    try:
        info = json.loads(http_text(
            f"https://api.bilibili.com/x/web-interface/view?bvid={bv}", proxy,
            headers={"Referer": "https://www.bilibili.com/", "User-Agent": UA}))
        cid = (info.get("data") or {}).get("cid")
        if not cid:
            return [], ""
        d = json.loads(http_text(
            f"https://api.bilibili.com/x/player/v2?bvid={bv}&cid={cid}", proxy,
            headers={"Referer": f"https://www.bilibili.com/video/{bv}", "User-Agent": UA}))
        subs = ((d.get("data") or {}).get("subtitle") or {}).get("subtitles") or []
        if not subs:
            return [], ""
        pick = next((s for s in subs if "zh" in (s.get("lan") or "").lower()), subs[0])
        su = pick.get("subtitle_url") or ""
        if su.startswith("//"):
            su = "https:" + su
        raw = http_text(su, proxy, headers={"Referer": "https://www.bilibili.com/", "User-Agent": UA})
        body = (json.loads(raw).get("body") or [])
        cues = [{"start": _sec(body[i].get("from", 0)), "end": _sec(body[i].get("to", 0)),
                 "text": (body[i].get("content") or "").strip()}
                for i in range(len(body)) if (body[i].get("content") or "").strip()]
        return (merge(cues), f"bilibili-cc:{pick.get('lan', '')}") if cues else ([], "")
    except Exception as e:
        log(f"[bilibili] 字幕探测失败: {e}")
        return [], ""


def try_x(url: str, proxy: str | None) -> tuple[list[dict], str]:
    """X：解析 master m3u8 的 SUBTITLES 轨道。"""
    import xnotes
    meta = __import__("common").yt_dlp_json(url, proxy)
    if not meta:
        return [], ""
    master = xnotes.find_master_m3u8(meta)
    if not master:
        return [], ""
    try:
        info = xnotes.parse_master(xnotes.http_get(master, proxy).decode("utf-8", "replace"))
        subs = info.get("subtitles") or []
        if not subs:
            return [], ""
        pick = next((s for s in subs if s["lang"].lower().startswith("zh")), None) \
            or next((s for s in subs if s["lang"].lower().startswith("en")), None) or subs[0]
        pick["proxy"] = proxy
        vtt, _ = xnotes.fetch_vtt(pick)
        cues = xnotes.merge_cues(xnotes.vtt_to_cues(vtt))
        return (cues, f"x-auto:{pick['lang']}") if cues else ([], "")
    except Exception as e:
        log(f"[x] 字幕探测失败: {e}")
        return [], ""


def _sec(s: float) -> str:
    return f"{int(s // 3600):02d}:{int((s % 3600) // 60):02d}:{int(s % 60):02d}"


# ---------------------------------------------------------------- 统一入口

PROBES: dict[str, Callable] = {
    "youtube": try_youtube,
    "bilibili": try_bilibili,
    "x": try_x,
}


def fetch_subtitles(platform: str, url: str, proxy: str | None,
                    html: str = "") -> tuple[list[dict], str]:
    """按平台探测字幕。返回 (cues, 来源)；拿不到返回 ([], "")。"""
    fn = PROBES.get(platform)
    if fn:
        cues, src = fn(url, proxy)
        if cues:
            return cues, src
    # 页面内嵌字幕（任何平台都可能）
    if html:
        cues, src = try_page_subtitles(html, proxy)
        if cues:
            return cues, src
    return [], ""
