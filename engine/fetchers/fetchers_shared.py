"""fetcher 共用：常量、代理、OCR、音频、浏览器脚本壳。"""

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


OVERSEAS = {"x", "youtube", "vimeo", "ted", "podcast", "medium", "substack",
            "notion", "github", "image", "generic"}

def _subtitles():
    return _SUB

def _title_from_cues(cues: list[dict], url: str) -> str:
    """没元数据时，用字幕首句当标题。"""
    for c in cues[:3]:
        t = (c.get("text") or "").strip()
        if len(t) >= 6:
            return t[:60]
    return url

def _proxy(cfg: dict, platform: str) -> str | None:
    """国内平台（B站/抖音/小红书/微信）直连；海外平台动态探测可用代理。

    v2rayN 重启/换节点后端口会变（7991 → 10808），所以不写死 config 里的值：
    先按 config 试，失效再自动探测。
    """
    if not cfg.get("proxy_overseas", True):
        return None
    if platform not in OVERSEAS:
        return None
    configured = cfg.get("proxy")
    if configured and configured != "auto" and _proxy_alive(configured):
        return configured
    # "auto" 或配置的代理已失效 → 动态探测
    return probe_proxy()

_alive_cache: dict[str, float] = {}

def _proxy_alive(proxy: str, ttl: float = 90.0) -> bool:
    now = time.time()
    if proxy in _alive_cache and (now - _alive_cache[proxy]) < ttl:
        return True
    try:
        r = subprocess.run([which("curl"), "-s", "-m", "8", "--proxy", proxy,
                            "-o", "/dev/null", "-w", "%{http_code}",
                            "https://pbs.twimg.com/profile_images/2120048094066974720/NJqVN3Q6_normal.jpg"],
                           capture_output=True, text=True, timeout=15)
        ok = r.stdout.strip() in ("200", "304")
    except Exception:
        ok = False
    if ok:
        _alive_cache[proxy] = now
    else:
        _alive_cache.pop(proxy, None)
    return ok

def _empty(platform: str, kind: str, title: str, url: str) -> dict:
    return {"platform": platform, "kind": kind, "title": title, "url": url, "text": "",
            "cues": [], "duration": 0.0, "_mp3": None, "_data_url": None, "_ocr": "", "_meta": {}}

BLOCK_MARKERS = (
    "安全限制", "当前网络存在风险", "请切换可靠网络", "访问验证", "环境异常",
    "请完成验证", "Just a moment", "Attention Required", "正在验证您",
    "Verify you are human", "Enable JavaScript and cookies", "访问过于频繁",
    "参数错误", "请在微信客户端打开", "该内容已被发布者删除",
)

def _looks_like_block_page(text: str) -> bool:
    """判断抓到的文本是不是反爬/错误提示页，而不是真文章。"""
    head = (text or "")[:1500]
    hits = sum(1 for m in BLOCK_MARKERS if m in head)
    # 命中 2 个以上，或命中 1 个且文本很短/超长（超长多半是把整页 DOM 塞进来了）
    if hits >= 2:
        return True
    if hits == 1 and (len(text) < 500 or len(text) > 20000):
        return True
    return False

def _is_douyin_note(url: str) -> bool:
    """/share/note/、/note/、图文作品（share note）走长文通道。"""
    return bool(re.search(r"(iesdouyin\.com/share/note|douyin\.com/note/|/share/note/)", url))

def _json_from_dom(dom: str) -> dict:
    for pat in (r'<script id="RENDER_DATA"[^>]*>(.*?)</script>',
                r'window\._ROUTER_DATA\s*=\s*(\{.*?\});?</script>',
                r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>'):
        m = re.search(pat, dom, re.S)
        if m:
            raw = m.group(1)
            try:
                raw = urllib.parse.unquote(raw)
            except Exception:
                pass
            try:
                return json.loads(raw)
            except Exception:
                continue
    return {}

def _walk_douyin(node, depth: int = 0) -> dict:
    """在抖音页面 JSON 里递归找 desc / play_addr。"""
    if depth > 12:
        return {}
    if isinstance(node, dict):
        out = {}
        if "desc" in node and isinstance(node["desc"], str) and node["desc"].strip():
            out["desc"] = node["desc"]
        for k in ("play_addr", "play_addr_h264", "playAddr"):
            if k in node and isinstance(node[k], dict):
                urls = node[k].get("url_list") or []
                if urls:
                    out["mp4_url"] = urls[0]
        for k in ("duration", "videoDuration"):
            if isinstance(node.get(k), (int, float)):
                d = float(node[k])
                out["duration"] = d / 1000 if d > 1000 else d
        for v in node.values():
            sub = _walk_douyin(v, depth + 1)
            if sub:
                out.update({kk: vv for kk, vv in sub.items() if kk not in out})
        return out
    if isinstance(node, list):
        for v in node:
            sub = _walk_douyin(v, depth + 1)
            if sub:
                return sub
    return {}

def _resolve_douyin(url: str, proxy: str | None) -> tuple[str, dict]:
    """短链 v.douyin.com → 真实视频页；再从页面里挖 _ROUTER_DATA / RENDER_DATA。"""
    real = url
    if "v.douyin.com" in url:
        r = curl(url, proxy, timeout=30, follow=False, head_only=True)
        real = r or url
    html = http_text(real, proxy, headers={"User-Agent": _DOUYIN_UA})
    meta: dict = {}
    for pat in (r'<script id="RENDER_DATA"[^>]*>(.*?)</script>',
                r'window\._ROUTER_DATA\s*=\s*(\{.*?\});?</script>'):
        m = re.search(pat, html, re.S)
        if not m:
            continue
        raw = m.group(1)
        try:
            raw = urllib.parse.unquote(raw)
        except Exception:
            pass
        try:
            data = json.loads(raw)
        except Exception:
            continue
        meta = _walk_douyin(data)
        if meta:
            break
    if not meta:
        # 页面里没有内嵌 JSON（新版抖音）→ 用 Ego 拿渲染后的正文与直链
        dom = ego_fetch(real, wait_ms=7000) or chrome_fetch(real)
        if dom:
            d = _walk_douyin(_json_from_dom(dom))
            meta.update(d or {})
            if not meta.get("desc"):
                m = re.search(r'<title[^>]*>(.*?)</title>', dom, re.I | re.S)
                if m:
                    meta["desc"] = html_mod.unescape(re.sub(r"\s+", " ", m.group(1))).strip()
            rec_urls = re.findall(r'(https?://[^"\\\s]+?\.mp4[^"\\\s]*)', dom.replace("\\u002F", "/"))
            if rec_urls and not meta.get("mp4_url"):
                meta["mp4_url"] = rec_urls[0]
    return real, meta

_DOUYIN_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
              "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")

def _douyin_note_title(doc_title: str, body: str) -> str:
    """标题取文案第一句（到句号/问号截断），而不是硬切 90 字。"""
    raw = re.sub(r"\s*-\s*抖音\s*$", "", (doc_title or "").strip())
    if not raw:
        raw = (body or "").strip()
    raw = re.sub(r"^播放中\s*", "", raw).strip()
    # 第一句
    m = re.match(r"(.{6,80}?)[。！？；\n]", raw)
    if m:
        return m.group(1).strip()
    return raw[:60].strip()

def _wechat_images(html: str) -> list[str]:
    """公众号内文配图：data-src 优先（懒加载真实地址），其次 src。"""
    out, seen = [], set()
    for pat in (r'data-src="(https?://mmbiz\.qpic\.cn/[^"]+)"',
                r'<img[^>]+src="(https?://mmbiz\.qpic\.cn/[^"]+)"'):
        for m in re.finditer(pat, html):
            u = html_mod.unescape(m.group(1))
            if u not in seen:
                seen.add(u); out.append(u)
    return out

# 项目根目录（engine/ 的上一级），用于把相对路径解析成绝对路径
_ROOT = Path(__file__).resolve().parents[2]


def _resolve_ocr_bin(cfg: dict) -> Path | None:
    """把 ocr_bin 解析成真实存在的路径。

    配置里可能是相对路径（推荐，换机器不用改），也可能是历史遗留的绝对路径。
    绝对路径在新机器上通常不存在 —— 静默退到 tesseract 会让人以为 OCR 坏了，
    所以这里兜底到项目自带的 bin/ocr。
    """
    raw = (cfg.get("ocr_bin") or "bin/ocr").strip()
    candidates = []
    p = Path(raw)
    candidates.append(p if p.is_absolute() else _ROOT / p)
    candidates.append(_ROOT / "bin" / "ocr")          # 兜底
    for c in candidates:
        try:
            if c.exists() and c.is_file():
                return c
        except Exception:
            continue
    return None


def _ocr(img: Path, cfg: dict) -> str:
    """OCR 三级：本机 Vision 二进制（macOS）→ tesseract（Linux/NAS）→ 空。

    bin/ocr 是 macOS 的 Mach-O，Linux 容器里跑不了；Docker 镜像装了
    tesseract-ocr-chi-sim 作为替代。
    """
    # 1) macOS Vision（快、准、不联网）
    exe = _resolve_ocr_bin(cfg)
    if exe and exe.exists():
        r = subprocess.run([str(exe), str(img)], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    # 2) tesseract（Linux/NAS/容器）
    tess = which("tesseract")
    if tess != "tesseract" or Path("/usr/bin/tesseract").exists():
        try:
            r = subprocess.run([tess or "tesseract", str(img), "stdout",
                                "-l", "chi_sim+eng"], capture_output=True, text=True, timeout=120)
            if r.returncode == 0 and r.stdout.strip():
                log("[ocr] 用 tesseract 识别")
                return r.stdout.strip()
        except Exception as e:
            log(f"[warn] tesseract 失败: {e}")
    log("[warn] 没有可用 OCR（图片笔记会退化为纯视觉）")
    return ""

def _ts(s: float) -> str:
    return f"{int(s // 3600):02d}:{int((s % 3600) // 60):02d}:{int(s % 60):02d}"

def _to_mp3(src: Path, tmp: Path) -> Path:
    """转 16k 单声道 WAV（函数名保留兼容）。mp3 编码器在某些 m4a 上 dts 错乱，whisper 会读出 0 段。"""
    return _extract_mp3(src, tmp)

def _extract_mp3(src: Path, tmp: Path | None = None) -> Path:
    tmp = tmp or Path(tempfile.mkdtemp(prefix="jintiexia-audio-"))
    out = tmp / "a.wav"
    ffmpeg("-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(out))
    if not out.exists() or out.stat().st_size < 1024:
        raise RuntimeError("ffmpeg 抽音轨失败")
    return out

def _download_media(url: str, out: Path, proxy: str | None, referer: str | None = None) -> None:
    """下载媒体直链：必须带 Referer，抖音/小红书否则会截断或 403。"""
    from common import UA as _UA
    cmd = [which("curl"), "-sSL", "-m", "600", "-A", _UA]
    if referer:
        cmd += ["-H", f"Referer: {referer}"]
    if proxy:
        cmd += ["--proxy", proxy]
    cmd += ["--retry", "5", "--retry-all-errors", "--retry-delay", "1",
            "-C", "0", "-o", str(out), url]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not out.exists() or out.stat().st_size < 10240:
        raise RuntimeError(f"下载失败 code={r.returncode} {r.stderr[:120]}")
    # 抖音 CDN 会提前断流：校验时长，必要时重下一遍
    for _ in range(2):
        dur = ffprobe_duration(out)
        if dur >= 3:
            break
        subprocess.run(cmd[:-1] + ["-o", str(out), url], capture_output=True)

def _download_m3u8(url: str, tmp: Path, proxy: str | None) -> Path:
    out = tmp / "src.ts"
    subprocess.run([which("ffmpeg"), "-v", "error", "-y", "-i", url, "-c", "copy", str(out)],
                   capture_output=True)
    return out

def _x_article_via_ego(url: str) -> dict:
    """X「文章」长文：用本机浏览器渲染，剥掉导航栏取正文。"""
    import subprocess as sp
    exe = Path.home() / ".local/bin/ego-browser"
    if not exe.exists():
        return {}
    out = Path(tempfile.mkdtemp(prefix="jintiexia-xart-")) / "r.json"
    script = r"""
const task = await taskSpace("jintiexia-x-article");
const page = (await task.pages())[0] || (await task.newPage());
await page.goto(%URL%, { waitUntil: "domcontentloaded", timeout: 45000 }).catch(() => {});
await page.waitForTimeout(9000);
const r = await page.evaluate(() => {
  // X 文章正文在 article 元素里；普通帖子没有
  const art = document.querySelector('article');
  const body = document.body.innerText || "";
  return {
    title: document.title.replace(/\s*\/\s*X\s*$/, "").trim(),
    text: art ? art.innerText : "",
    body: body,
  };
});
const { writeFile } = await import("node:fs/promises");
await writeFile(%OUT%, JSON.stringify(r), "utf8");
console.log("x-article len=" + (r.text||"").length);
"""
    script = script.replace("%URL%", json.dumps(url)).replace("%OUT%", json.dumps(str(out)))
    try:
        sp.run([str(exe), "nodejs"], input=script, capture_output=True, text=True, timeout=180)
    except Exception as e:
        log(f"[x article] {e}")
        return {}
    if not out.exists():
        return {}
    try:
        d = json.loads(out.read_text(encoding="utf-8"))
    except Exception:
        return {}
    text = (d.get("text") or "").strip()
    if len(text) < 400:
        # 退回 body，剥掉常见导航
        b = d.get("body") or ""
        for junk in ("To view keyboard shortcuts", "View keyboard shortcuts", "Home\nExplore",
                     "See new posts", "Conversation", "Post", "Articles"):
            b = b.replace(junk, "")
        text = b.strip()
    # 去掉开头的导航块（从作者名之后开始）
    text = re.sub(r"^(?:.*?\n){0,20}?Article\n", "", text, count=1)
    return {"title": d.get("title") or "", "text": text}

def _douyin_via_ego(url: str, space: str = "jintiexia-douyin") -> dict:
    """用用户本机浏览器渲染抖音页，取 <title>（=完整文案）和 <video src>（=播放直链）。"""
    import subprocess as sp
    exe = Path.home() / ".local/bin/ego-browser"
    if not exe.exists():
        return {}
    script = r"""
const task = await taskSpace("%SPACE%");
const page = (await task.pages())[0] || (await task.newPage());
await page.goto(%URL%, { waitUntil: "domcontentloaded", timeout: 45000 }).catch(() => {});
await page.waitForTimeout(8000);
const r = await page.evaluate(() => {
  const v = document.querySelector('video');
  const like = document.body.innerText.match(/作品\s*(\d+)|点赞\s*(\d+)/);
  return {
    title: document.title,
    src: v ? (v.currentSrc || v.src || "") : "",
    duration: v && v.duration ? v.duration : 0
  };
});
console.log(JSON.stringify(r));
""".replace("%URL%", json.dumps(url)).replace("%SPACE%", space)
    out = Path(tempfile.mkdtemp(prefix="jintiexia-dyego-")) / "r.json"
    script = script.replace("console.log(JSON.stringify(r));",
                            f"const {{writeFile}} = await import('node:fs/promises');\nawait writeFile({json.dumps(str(out))}, JSON.stringify(r), 'utf8');\nconsole.log(JSON.stringify(r).slice(0,200));")
    try:
        sp.run([str(exe), "nodejs"], input=script, capture_output=True, text=True, timeout=180)
    except Exception as e:
        log(f"[douyin ego] {e}")
        return {}
    if not out.exists():
        return {}
    try:
        d = json.loads(out.read_text(encoding="utf-8"))
    except Exception:
        return {}
    title = (d.get("title") or "").strip()
    # 抖音标题格式：<文案> - 抖音
    desc = re.sub(r"\s*-\s*抖音\s*$", "", title).strip()
    return {"desc": desc, "title": desc, "mp4_url": d.get("src") or "",
            "duration": float(d.get("duration") or 0)}

def _douyin_note_via_ego(url: str) -> dict:
    """用本机浏览器拿抖音图文长文：点开展开 → 首尾锚点取最内层容器 → 剥推荐流。"""
    import subprocess as sp
    exe = Path.home() / ".local/bin/ego-browser"
    if not exe.exists():
        return {}
    out = Path(tempfile.mkdtemp(prefix="jintiexia-dynote-")) / "r.json"
    script = r"""
const task = await taskSpace("jintiexia-douyin-note");
const page = (await task.pages())[0] || (await task.newPage());
await page.goto(%URL%, { waitUntil: "domcontentloaded", timeout: 45000 }).catch(() => {});
await page.waitForTimeout(8000);

// 1) 循环点「展开」把长文撑开
let expanded = 0;
for (let i = 0; i < 6; i++) {
  const n = await page.evaluate(() => {
    const btns = [...document.querySelectorAll('button, span, div, a')].filter(e => {
      const t = (e.innerText || "").trim();
      return (t === "展开" || t === "展开全部" || t === "全文") && e.offsetParent !== null;
    });
    btns.forEach(b => { try { b.click(); } catch (e) {} });
    return btns.length;
  });
  expanded += n;
  if (!n) break;
  await page.waitForTimeout(1200);
}
await page.waitForTimeout(1500);

const r = await page.evaluate(() => {
  const body = document.body.innerText || "";
  // 页面标题就是文案首句，用它做起点锚
  let start = document.title.replace(/\s*-\s*抖音\s*$/, "").trim();
  let anchor = start.slice(0, 16);
  if (anchor.length < 6) anchor = "";

  // 最内层：包含锚点且文本最短的元素
  let best = null, bestLen = Infinity;
  const sel = anchor ? '*' : null;
  if (sel) {
    document.querySelectorAll(sel).forEach(el => {
      const t = el.innerText || "";
      if (t.includes(anchor) && t.length > 200 && t.length < bestLen) {
        bestLen = t.length; best = el;
      }
    });
  }
  let text = best ? best.innerText : body;

  // 剥掉前面导航（从锚点开始）
  if (anchor) {
    const i = text.indexOf(anchor);
    if (i > 0 && i < 300) text = text.slice(i);
  }

  // 剥掉尾部推荐流：文案结尾是话题标签，后面紧跟播放数/下一条作者
  // 找最后一组 #话题 的位置，截到那里
  const tags = [...text.matchAll(/#[^#\n\s]{2,20}/g)];
  if (tags.length) {
    const last = tags[tags.length - 1];
    const cut = last.index + last[0].length;
    if (text.length - cut < 2000) text = text.slice(0, cut);   // 后面残留不多才切
  }

  const imgs = [...document.querySelectorAll('img')]
    .map(i => ({ src: i.src, w: i.naturalWidth, h: i.naturalHeight }))
    .filter(o => {
      if (o.w < 300) return false;
      if (o.src.includes('/media/')) return false;          // 站点 UI 素材
      if (o.src.includes('byteimg.com')) return false;      // UI 图标
      return o.src.includes('douyinpic.com') || o.src.includes('aweme');
    })
    .map(o => o.src).slice(0, 12);

  return { text, doc_title: document.title, imgs, expanded: true };
});

const { writeFile } = await import("node:fs/promises");
await writeFile(%OUT%, JSON.stringify(r), "utf8");
console.log("note ok len=" + r.text.length + " imgs=" + r.imgs.length);
"""
    script = script.replace("%URL%", json.dumps(url))
    script = script.replace("%OUT%", json.dumps(str(out)))
    try:
        sp.run([str(exe), "nodejs"], input=script, capture_output=True, text=True, timeout=240)
    except Exception as e:
        log(f"[douyin note] ego 超时/失败: {e}")
        return {}
    if not out.exists():
        return {}
    try:
        return json.loads(out.read_text(encoding="utf-8"))
    except Exception:
        return {}

__all__ = [
    "_douyin_note_title",
    "_douyin_note_via_ego",
    "_douyin_via_ego",
    "_download_m3u8",
    "_download_media",
    "_empty",
    "_extract_mp3",
    "_is_douyin_note",
    "_json_from_dom",
    "_looks_like_block_page",
    "_ocr",
    "_proxy",
    "_proxy_alive",
    "_resolve_douyin",
    "_subtitles",
    "_title_from_cues",
    "_to_mp3",
    "_ts",
    "_walk_douyin",
    "_wechat_images",
    "_x_article_via_ego",
    "_DOUYIN_UA",
]
