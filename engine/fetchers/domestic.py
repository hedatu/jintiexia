"""剪贴侠 fetcher：domestic 域。"""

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


BV_RE = re.compile(r"(BV[0-9A-Za-z]{10,}|av[0-9]+)")


def _resolve_bilibili_short(url: str, proxy: str | None) -> str:
    """B站短链解析。

    b23.tv / bili2233.cn / bili2233.cn 这类短链本身不含 BV 号，直接丢给 yt-dlp
    会被当成普通网页去抓，撞上 B站反爬的 HTTP 412，最后只拿到 0 字。

    2026-12-11 实测：`bili2233.cn/hNHvCiC` → 302 → `bilibili.com/video/BV18zCdzKEjH`。
    所以先跟随 302 拿真实地址，再走 Web API。
    """
    if BV_RE.search(url):
        return url
    try:
        final = curl(url, proxy, timeout=20, head_only=True, follow=True)
        if final and isinstance(final, str) and BV_RE.search(final):
            log(f"[bilibili] 短链解析 {url} → {final.split('?')[0]}")
            return final
        log(f"[bilibili] 短链解析失败，目标未含 BV 号：{str(final)[:80]}")
    except Exception as e:
        log(f"[bilibili] 短链解析异常：{e}")
    return url


def fetch_bilibili(url: str, cfg: dict) -> dict:
    """有官方/AI 字幕优先；没有就走音轨转写。"""
    proxy = _proxy(cfg, "bilibili")   # 国内直连
    # 短链先解析（b23.tv / bili2233.cn 里没有 BV 号）
    url = _resolve_bilibili_short(url, proxy)
    rec = _empty("bilibili", "video", url, url)
    # 提取 BV 号
    m = BV_RE.search(url)
    bv = m.group(1) if m else None
    # 先用 Web API 拿标题/简介（yt-dlp 容易被 412）
    if bv:
        try:
            info = json.loads(http_text(
                f"https://api.bilibili.com/x/web-interface/view?bvid={bv}", proxy,
                headers={"Referer": "https://www.bilibili.com/",
                         "User-Agent": UA}))
            d = info.get("data") or {}
            rec["_meta"] = {"bvid": bv, "cid": d.get("cid"), "aid": d.get("aid")}
            rec["title"] = d.get("title") or url
            rec["text"] = (d.get("desc") or "").strip()
            rec["duration"] = float(d.get("duration") or 0)
        except Exception as e:
            log(f"[bilibili] view API 失败：{e}")
    meta = yt_dlp_json(url, proxy)
    if meta:
        rec["_meta"].update({"yt_dlp": {k: meta.get(k) for k in ("title", "duration", "cid")}})
        rec["title"] = meta.get("title") or rec["title"]
        rec["duration"] = float(meta.get("duration") or rec["duration"] or 0)
        rec["text"] = rec["text"] or (meta.get("description") or "")
    # 尝试官方字幕 API（需要 bvid + cid）
    if bv:
        try:
            subs = _bilibili_subtitles(bv, meta, proxy)
            if subs:
                rec["cues"] = subs
                rec["_meta"]["subtitle_src"] = "bilibili-native"
                log(f"[bilibili] 原生字幕 {len(subs)} 段")
                return rec
        except Exception as e:
            log(f"[bilibili] 字幕 API 失败：{e}")
    if not rec["title"]:
        rec["title"] = url
    tmp = Path(tempfile.mkdtemp(prefix="jintiexia-bili-"))
    src = yt_dlp_audio(url, proxy, tmp)
    if src:
        rec["_mp3"] = str(_to_mp3(src, tmp))
    return rec

def _bilibili_subtitles(bv: str, meta: dict | None, proxy: str | None) -> list[dict]:
    """B 站官方字幕：/x/player/v2?bvid&cid → subtitle.subtitles[].subtitle_url（json）。"""
    cid = None
    if meta:
        cid = meta.get("cid") or None
        if not cid:
            m = re.search(r'"cid":(\d+)', json.dumps(meta))
            cid = m.group(1) if m else None
    # 直接查 video 信息拿 cid
    api = f"https://api.bilibili.com/x/web-interface/view?bvid={bv}"
    info_raw = http_text(api, proxy, headers={"Referer": "https://www.bilibili.com/",
                                              "User-Agent": UA})
    try:
        info = json.loads(info_raw)
        cid = cid or str(info["data"]["cid"])
        title = info["data"].get("title")
    except Exception:
        raise RuntimeError("bilibili view API 无 cid")
    api2 = f"https://api.bilibili.com/x/player/v2?bvid={bv}&cid={cid}"
    raw = http_text(api2, proxy, headers={"Referer": f"https://www.bilibili.com/video/{bv}",
                                          "User-Agent": UA})
    d = json.loads(raw)
    subs = ((d.get("data") or {}).get("subtitle") or {}).get("subtitles") or []
    if not subs:
        return []
    # 优先中文
    pick = next((s for s in subs if "zh" in (s.get("lan") or "").lower()), subs[0])
    su = pick.get("subtitle_url") or ""
    if su.startswith("//"):
        su = "https:" + su
    raw = http_text(su, proxy, headers={"Referer": "https://www.bilibili.com/",
                                        "User-Agent": UA})
    body = json.loads(raw).get("body") or []
    out = []
    for item in body:
        s, e = float(item.get("from", 0)), float(item.get("to", 0))
        txt = (item.get("content") or "").strip()
        if txt:
            out.append({"start": _ts(s), "end": _ts(e), "text": txt})
    return out

def fetch_douyin(url: str, cfg: dict) -> dict:
    """抖音短视频：分 4 步走。

        1. _dy_resolve   —— 短链跳转 + 页面内嵌 JSON
        2. _dy_fill_meta —— 内嵌数据不全时用本机浏览器补
        3. _dy_fill_text —— 把文案塞进 record
        4. _dy_fill_audio —— 拿音轨（直链优先，yt-dlp 兜底）

    每一步都独立可测，出问题只看对应那步的日志。
    """
    rec = _empty("douyin", "video", url, url)
    proxy = _proxy(cfg, "douyin")

    real, meta = _dy_resolve(url, proxy)
    rec["url"] = real
    rec["_meta"] = meta

    _dy_fill_meta(real, meta)
    _dy_fill_text(rec, meta)
    _dy_fill_audio(rec, real, meta, proxy)
    return rec


def _dy_resolve(url: str, proxy: str | None) -> tuple[str, dict]:
    """步骤 1：短链 → 真实地址；再从页面内嵌 JSON（RENDER_DATA / ROUTER_DATA）取 desc / play_addr。"""
    real, meta = _resolve_douyin(url, proxy)
    log(f"[douyin] 解析: {real[:80]} desc={'有' if meta.get('desc') else '无'} "
        f"直链={'有' if meta.get('mp4_url') else '无'}")
    return real, meta


def _dy_fill_meta(real: str, meta: dict) -> None:
    """步骤 2：抖音是 SPA，直连拿不到 desc/play_addr 时用本机浏览器渲染补齐。

    注意：不 return，就地改 meta（调用方持有同一个 dict）。
    """
    if meta.get("desc") and meta.get("mp4_url"):
        return          # 内嵌数据已经齐了，不用起浏览器（省 8 秒）
    try:
        ren = _douyin_via_ego(real)
        for k, v in ren.items():
            if v and not meta.get(k):
                meta[k] = v
        log(f"[douyin] 浏览器补齐: desc={'有' if meta.get('desc') else '无'} "
            f"直链={'有' if meta.get('mp4_url') else '无'}")
    except Exception as e:
        log(f"[warn] 抖音 Ego 渲染失败: {e}")


def _dy_fill_text(rec: dict, meta: dict) -> None:
    """步骤 3：文案（desc）→ 标题和正文。抖音的 desc 就是全部可读内容。"""
    desc = (meta.get("desc") or "").strip()
    rec["title"] = desc[:80] if desc else "抖音视频"
    rec["text"] = desc
    if meta.get("duration"):
        rec["duration"] = float(meta["duration"])


def _dy_fill_audio(rec: dict, real: str, meta: dict, proxy: str | None) -> None:
    """步骤 4：音轨。优先用拿到的播放直链（带 Referer），失败再退 yt-dlp。"""
    src_url = meta.get("play_url") or meta.get("mp4_url")
    if src_url:
        tmp = Path(tempfile.mkdtemp(prefix="jintiexia-dy-"))
        src = tmp / "src.mp4"
        try:
            _download_media(src_url, src, proxy, referer=real)
            rec["_mp3"] = str(_to_mp3(src, tmp))
            log("[douyin] 音轨来自直链")
            return
        except Exception as e:
            log(f"[warn] 抖音直链下载失败: {e}")

    tdir = Path(tempfile.mkdtemp(prefix="jintiexia-dy-yt-"))
    audio = yt_dlp_audio(real, proxy, tdir)
    if audio:
        rec["_mp3"] = str(_extract_mp3(audio, tdir))
        log("[douyin] 音轨来自 yt-dlp")


def fetch_kuaishou(url: str, cfg: dict) -> dict:
    rec = _empty("kuaishou", "video", url, url)
    proxy = _proxy(cfg, "kuaishou")
    meta = yt_dlp_json(url, proxy)
    if not meta:
        # 快手 yt-dlp 已失效：用 Ego 渲染，标题即文案，<video src> 即直链
        try:
            ren = _douyin_via_ego(url, space="jintiexia-kuaishou")
            meta = {"title": ren.get("desc") or "", "description": ren.get("desc") or "",
                    "mp4_url": ren.get("mp4_url") or "", "duration": ren.get("duration") or 0}
        except Exception as e:
            log(f"[warn] 快手 Ego 渲染失败: {e}")
            meta = {}
    if meta:
        rec["_meta"] = meta
        rec["title"] = meta.get("title") or url
        rec["text"] = meta.get("description") or ""
        rec["duration"] = float(meta.get("duration") or 0)
    tmp = Path(tempfile.mkdtemp(prefix="jintiexia-ks-"))
    src = yt_dlp_audio(url, proxy, tmp)
    if src:
        rec["_mp3"] = str(_to_mp3(src, tmp))
    return rec

def fetch_douyin_note(url: str, cfg: dict) -> dict:
    """抖音图文作品（/share/note/ 或 /note/）：核心是**滚动的长文案**，不是字幕。

    坑位说明（实测 2026-12-05）：
      1. 图文页是 SSR 但只回「请尝试在抖音内观看」，必须用浏览器渲染
      2. 长文默认**折叠**，页面有「展开」按钮，不点开只能拿到前几百字
      3. class 名随机混淆（RMlWQIcN / Bnlq54IJ），不能靠选择器
      4. 正文后面紧跟推荐流（下一个视频的文案+播放数），要按末尾话题标签截断
    做法：Ego 渲染 → 循环点「展开」→ 用首尾锚点取最内层容器 → 剥掉尾部推荐流
    """
    rec = _empty("douyin", "article", url, url)
    proxy = _proxy(cfg, "douyin")

    real = url
    if "v.douyin.com" in url:
        real = curl(url, proxy, timeout=30, follow=True, head_only=True) or url
    rec["url"] = real

    data = _douyin_note_via_ego(real)
    if not data.get("text"):
        raise RuntimeError("抖音图文页渲染失败（可能需要在抖音内打开）")

    title = _douyin_note_title(data.get("doc_title") or "", data["text"])
    body = data["text"]
    imgs = data.get("imgs") or []
    rec["title"] = title or "抖音图文"
    rec["text"] = body
    rec["_meta"]["images"] = imgs[:12]
    rec["_meta"]["image_count"] = len(imgs)

    # 图片笔记：文案短时补 OCR
    if len(body) < 400 and imgs:
        ocr = []
        for u in imgs[:4]:
            try:
                tmp = Path(tempfile.mkdtemp(prefix="jintiexia-dynote-")) / "i.jpg"
                tmp.write_bytes(http_text(u, proxy, timeout=90, binary=True))
                txt = _ocr(tmp, cfg)
                if txt.strip():
                    ocr.append(txt.strip())
            except Exception:
                continue
        if ocr:
            rec["_ocr"] = "\n\n".join(ocr)
    return rec

def fetch_xiaohongshu(url: str, cfg: dict) -> dict:
    """小红书：正文 desc 在 DOM/JSON 里（未登录也能拿到）；图片从 imageList 取，做 OCR 补充。"""
    rec = _empty("xiaohongshu", "article", url, url)
    proxy = _proxy(cfg, "xiaohongshu")
    real = url
    if any(k in url for k in ("xhslink.com", "xhslink.cn", "xhs.link", "xhslink.")):
        real = curl(url, proxy, timeout=30, follow=True, head_only=True) or url
        log(f"[xhs] 短链解析 → {real[:90]}")
    rec["url"] = real

    html = chrome_fetch(real) or ""
    title, body = _parse_xhs(html)
    # 风控是间歇性的：最多试 3 轮 Ego（等页面完全渲染）
    for attempt in range(3):
        if len(body.strip()) >= 150:
            break
        # 无头 Chrome 常被风控（错误码 300012）；改用用户本机已登录的浏览器
        log(f"[fallback] 小红书无头浏览器被拦，改用 Ego Lite（登录态）第 {attempt+1} 次")
        html2 = ego_fetch(real, wait_ms=8000 + attempt * 2000) or ""
        if len(html2) > len(html):
            html = html2
            title, body = _parse_xhs(html)
    rec["title"] = title or "小红书笔记"
    rec["text"] = body

    # 图片：imageList[].infoList[].url，或 urlDefault
    imgs = _xhs_images(html)
    if imgs:
        rec["_meta"]["images"] = imgs[:9]
        if len(body.strip()) < 200:      # 纯图片笔记 → OCR 补充
            ocr = []
            for u in imgs[:4]:
                try:
                    tmp = Path(tempfile.mkdtemp(prefix="jintiexia-xhs-")) / "i.jpg"
                    tmp.write_bytes(http_text(u, proxy, timeout=90, binary=True))
                    txt = _ocr(tmp, cfg)
                    if txt.strip():
                        ocr.append(txt.strip())
                except Exception as e:
                    log(f"[warn] 小红书图片 OCR 失败: {e}")
            if ocr:
                rec["_ocr"] = "\n\n".join(ocr)
    # 视频型
    vid = _xhs_video(html)
    if vid:
        tmp = Path(tempfile.mkdtemp(prefix="jintiexia-xhs-v-"))
        src = tmp / "src.mp4"
        try:
            src.write_bytes(http_text(vid, proxy, timeout=600, binary=True))
            rec["_mp3"] = str(_extract_mp3(src, tmp))
            rec["kind"] = "video"
        except Exception as e:
            log(f"[warn] 小红书视频下载失败：{e}")
    if not html:
        log("[warn] 小红书页面为空（可能触发风控 300012）")
    return rec

def _chrome_dom(url: str, wait: str = "6500") -> str:
    return chrome_fetch(url, dump_only=True) or ""

def _parse_xhs(html: str) -> tuple[str, str]:
    title = ""
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    if m:
        title = html_mod.unescape(re.sub(r"\s+", " ", m.group(1))).strip()
        title = re.sub(r"^\s*-\s*小红书.*$", "", title).strip() or title
    body = ""
    # note 正文常在 <div id="detail-desc"> 或 __INITIAL_STATE__
    for pat in (r'<div[^>]*id="detail-desc"[^>]*>(.*?)</div>', r'"desc":"(.*?)","'):
        m = re.search(pat, html, re.S)
        if m:
            raw = m.group(1)
            if pat.startswith(r'"desc'):
                try:
                    body = json.loads('"' + raw + '"')
                except Exception:
                    body = raw
            else:
                body = re.sub(r"<br\s*/?>", "\n", raw)
                body = re.sub(r"<[^>]+>", "", body)
                body = html_mod.unescape(body)
            break
    if not body:
        _, body = extract_article_dom(html)
    return title, re.sub(r"\n{3,}", "\n\n", body).strip()

def _xhs_images(html: str) -> list[str]:
    """小红书图片：优先 imageList[].infoList[].url / urlDefault，再退回任意 sns-*.xhscdn.com。"""
    text = html.replace("\\u002F", "/").replace("\\/", "/")
    out, seen = [], set()
    for m in re.finditer(r'"urlDefault":"([^"]+)"', text):
        u = m.group(1)
        if u.startswith("http") and u not in seen:
            seen.add(u); out.append(u)
    if not out:
        for m in re.finditer(r'"url":"(http[^"]*xhscdn[^"]*)"', text):
            u = m.group(1)
            if u not in seen:
                seen.add(u); out.append(u)
    for m in re.finditer(r'(https://sns-[^"\\\s]*xhscdn[^"\\\s]*\.(?:jpg|png|webp))', text):
        u = m.group(1)
        if u not in seen:
            seen.add(u); out.append(u)
    return out

def _xhs_video(html: str) -> str | None:
    m = re.search(r'"masterUrl":"(.*?)"', html) or re.search(r'"video".*?"url":"(http[^"]+\.mp4)"', html, re.S)
    if m:
        return m.group(1).replace("\\u002F", "/").replace("\\/", "/")
    return None

def extract_article_dom(html: str) -> tuple[str, str]:
    from common import trafilatura_extract
    return trafilatura_extract(html, "")

def fetch_wechat(url: str, cfg: dict) -> dict:
    """公众号：直连 HTML 里就有 js_content（无需 JS），提取即可；失败才用 Chrome。"""
    rec = _empty("wechat", "article", url, url)
    proxy = _proxy(cfg, "wechat")
    html = http_text(url, proxy, headers={"User-Agent": _DOUYIN_UA})  # 手机 UA 更容易拿到正文
    title, body = _parse_wechat(html)
    if len(body.strip()) < 300:
        log("[fallback] 公众号正文不足，改用 Ego Lite（登录态）")
        dom = ego_fetch(url, wait_ms=6000) or chrome_fetch(url, dump_only=True) or ""
        t2, b2 = _parse_wechat(dom)
        if len(b2.strip()) > len(body.strip()):
            title, body = (t2 or title), b2
        if len(body.strip()) < 300:
            # 再退一层：直接取渲染后可见文本
            plain = ego_fetch(url, wait_ms=6000, want_html=False) or ""
            if len(plain.strip()) > len(body.strip()):
                title = title or "公众号文章"
                body = plain.strip()
                log(f"[wechat] 用可见文本兜底 {len(body)} 字")
    rec["title"] = title or "公众号文章"
    rec["text"] = body

    # 配图 OCR：文字短但图多的文章（图注/数据图），OCR 能补不少内容
    imgs = _wechat_images(html)
    if imgs and len(body.strip()) < 1500:
        rec["_meta"]["images"] = imgs[:9]
        ocr = []
        for u in imgs[:5]:
            try:
                tmp = Path(tempfile.mkdtemp(prefix="copypilot-wx-")) / "i.png"
                tmp.write_bytes(http_text(u, proxy, timeout=90, binary=True))
                txt = _ocr(tmp, cfg)
                if txt.strip() and len(txt.strip()) > 10:
                    ocr.append(txt.strip())
            except Exception as e:
                log(f"[warn] 公众号图片 OCR 失败: {e}")
        if ocr:
            rec["_ocr"] = "\n\n".join(ocr)
            log(f"[wechat] 配图 OCR 补充 {sum(len(x) for x in ocr)} 字")
    return rec

def _parse_wechat(html: str) -> tuple[str, str]:
    title = ""
    for pat in (r'var msg_title\s*=\s*[\'"]([^\'"]+)[\'"]',
                r'<h1[^>]*class="rich_media_title"[^>]*>(.*?)</h1>',
                r'<meta property="og:title" content="(.*?)"'):
        m = re.search(pat, html, re.S)
        if m:
            title = html_mod.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip()
            if title:
                break
    body = ""
    m = re.search(r'<div[^>]*id="js_content"[^>]*>(.*?)</div>\s*<script', html, re.S)
    if not m:
        m = re.search(r'<div[^>]*id="js_content"[^>]*>(.*)', html, re.S)
    if m:
        raw = m.group(1)
        raw = re.sub(r"<br\s*/?>", "\n", raw)
        raw = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", raw, flags=re.S)
        raw = re.sub(r"<[^>]+>", "", raw)
        body = html_mod.unescape(raw)
    return title, re.sub(r"\n{3,}", "\n\n", body).strip()

def fetch_dedao_live(url: str, cfg: dict) -> dict:
    """得到直播回放：SPA，直连拿不到；用 Ego 渲染取标题/简介/主讲人。
    视频是 blob: 地址（MSE 流），音轨取不到，所以只做页面内容总结。"""
    rec = _empty("dedao_live", "video", url, url)
    proxy = _proxy(cfg, "dedao_live")
    title, text = extract_article(url, proxy)
    if len(text.strip()) < 300:
        log("[fallback] 得到直播页直连无正文，改用 Ego Lite 渲染")
        plain = ego_fetch(url, wait_ms=8000, want_html=False) or ""
        if plain:
            title = title or _dedao_title(plain)
            text = _dedao_body(plain)
            log(f"[dedao_live] Ego 渲染 {len(text)} 字")
    rec["title"] = title or "得到直播回放"
    rec["text"] = text
    return rec

def _dedao_title(plain: str) -> str:
    m = re.search(r"直播回放\s*\n(.{6,60})", plain)
    return m.group(1).strip() if m else ""

def _dedao_body(plain: str) -> str:
    """从得到直播页可见文本里剥掉弹幕/导航，留标题+时间+简介+主讲人。"""
    skip = ("得到一下", "得到大脑", "知识城邦", "账户充值", "登录", "注册", "互动",
            "只看主讲", "得到用户", "都下单了", "回看在哪里", "举报", "回顶部",
            "手机端", "联系我们", "客服电话", "邮箱", "发送", "主讲人", "关注")
    lines = []
    for raw in plain.splitlines():
        ln = raw.strip()
        if not ln or ln in skip or len(ln) <= 2:
            continue
        # 弹幕通常是短句，跳过
        if len(ln) <= 12 and not re.search(r"[：:？?！!]", ln):
            continue
        lines.append(ln)
    # 去掉重复
    seen, out = set(), []
    for ln in lines:
        if ln not in seen:
            seen.add(ln); out.append(ln)
    return "\n".join(out)

