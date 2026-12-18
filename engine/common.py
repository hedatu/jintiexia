"""共用工具：HTTP / yt-dlp / 正文抽取 / 无头 Chrome / 日志。"""
from __future__ import annotations

import html as html_mod
import json
import os
import re
import subprocess
import sys
import time
import datetime as dt
from pathlib import Path

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

_LOG_PATH: Path | None = None


def set_log_path(p: Path) -> None:
    global _LOG_PATH
    _LOG_PATH = p


_LOG_MAX = 5 * 1024 * 1024
_LOG_KEEP = 3


def _rotate_if_needed(path: Path) -> None:
    """日志超过 5MB 就轮转：x.log → x.log.1 → x.log.2 …，只保留 N 份。"""
    try:
        if not path.exists() or path.stat().st_size < _LOG_MAX:
            return
        for i in range(_LOG_KEEP - 1, 0, -1):
            old = path.with_suffix(path.suffix + f".{i}")
            new = path.with_suffix(path.suffix + f".{i + 1}")
            if old.exists():
                old.replace(new)
        path.replace(path.with_suffix(path.suffix + ".1"))
    except Exception:
        pass


def log(msg: str) -> None:
    line = f"{dt.datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line, file=sys.stderr, flush=True)
    if _LOG_PATH:
        try:
            _rotate_if_needed(_LOG_PATH)
            with _LOG_PATH.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass


_PATH_EXTRA = [str(Path.home() / ".local/bin"), "/usr/local/bin", "/opt/homebrew/bin"]

# 候选本地代理端口：v2rayN 的 xray 重启后端口会变，别写死一个
PROXY_CANDIDATES = [
    "socks5h://127.0.0.1:10808",
    "socks5h://127.0.0.1:7991",
    "socks5h://127.0.0.1:10809",
    "socks5h://127.0.0.1:7890",
    "http://127.0.0.1:10809",
    "http://127.0.0.1:7890",
]


def ytdlp_proxy(proxy: str | None) -> str | None:
    """yt-dlp 对 socks5h 的 DNS 处理不稳（会报 nodename not known），换 socks5 让本机解析。"""
    if not proxy:
        return None
    if proxy.startswith("socks5h://"):
        return "socks5://" + proxy[len("socks5h://"):]
    return proxy

_proxy_cache: dict[str, object] = {"checked_at": 0.0, "url": None}


def probe_proxy(force: bool = False, ttl: float = 120.0) -> str | None:
    """探测哪个本地代理真的能出墙（缓存 2 分钟）。

    v2rayN 换节点/重启后端口会变，所以不能把 7991 写死。
    """
    now = time.time()
    if not force and (now - float(_proxy_cache["checked_at"])) < ttl:
        return _proxy_cache["url"]  # type: ignore[return-value]
    probe_url = "https://pbs.twimg.com/profile_images/2120048094066974720/NJqVN3Q6_normal.jpg"
    chosen = None
    for cand in PROXY_CANDIDATES:
        try:
            r = subprocess.run([which("curl"), "-s", "-m", "6", "--proxy", cand,
                                "-o", "/dev/null", "-w", "%{http_code}", probe_url],
                               capture_output=True, text=True, timeout=12)
            if r.stdout.strip() in ("200", "304"):
                chosen = cand
                break
        except Exception:
            continue
    _proxy_cache["checked_at"] = now
    _proxy_cache["url"] = chosen
    if chosen:
        log(f"[proxy] 使用 {chosen}")
    else:
        log("[proxy] 没有可用代理（海外平台会失败）")
    return chosen


def which(name: str) -> str:
    import shutil
    for d in _PATH_EXTRA:
        p = Path(d) / name
        if p.exists() and os.access(p, os.X_OK):
            return str(p)
    return shutil.which(name) or name


def curl(url: str, proxy: str | None, *, timeout: int = 60, out: Path | None = None,
         headers: dict | None = None, data: str | None = None,
         follow: bool = True, head_only: bool = False) -> str | bytes | None:
    cmd = [which("curl"), "-sS", "-m", str(timeout), "-A", UA]
    if head_only:
        # 只取最终 URL：-I + -L，输出丢弃，只打印 url_effective
        cmd += ["-I", "-o", "/dev/null", "-w", "%{url_effective}"]
        if follow:
            cmd += ["-L"]
    elif not follow:
        cmd += ["--no-location"]
    if proxy:
        cmd += ["--proxy", proxy]
    for k, v in (headers or {}).items():
        cmd += ["-H", f"{k}: {v}"]
    if data is not None:
        cmd += ["--data-binary", data, "-H", "Content-Type: application/json"]
    if out is not None:
        cmd += ["-o", str(out)]
    cmd.append(url)
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        return None
    if head_only:
        return (r.stdout or "").strip() or None
    if out is not None:
        return str(out) if out.exists() else None
    return r.stdout


def http_text(url: str, proxy: str | None, *, timeout: int = 60, headers: dict | None = None,
              binary: bool = False):
    cmd = [which("curl"), "-sSL", "-m", str(timeout), "-A", UA]
    if proxy:
        cmd += ["--proxy", proxy]
    for k, v in (headers or {}).items():
        cmd += ["-H", f"{k}: {v}"]
    cmd.append(url)
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(f"curl {r.returncode}: {r.stderr.decode()[:150]}")
    return r.stdout if binary else r.stdout.decode("utf-8", "replace")


# 同一进程内同一条 URL 的 yt-dlp 结果缓存（含失败）。
# 一条 X 文章会先后被 fetch_x 和 subtitles.try_x 各调一次 yt-dlp，
# 每次失败要等 ~2.5 秒；缓存后第二次直接返回，省一半等待。
_YTDLP_CACHE: dict[tuple[str, str | None], dict | None] = {}


def yt_dlp_json(url: str, proxy: str | None) -> dict | None:
    key = (url, proxy)
    if key in _YTDLP_CACHE:
        return _YTDLP_CACHE[key]

    cmd = [which("yt-dlp"), "-j", "--no-warnings", "--user-agent", UA]
    p2 = ytdlp_proxy(proxy)
    if p2:
        cmd += ["--proxy", p2]
    cmd.append(url)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
        if r.returncode != 0:
            log(f"[yt-dlp] {url[:60]} 失败: {r.stderr.strip()[-150:]}")
            _YTDLP_CACHE[key] = None
            return None
        data = json.loads(r.stdout.strip().splitlines()[-1])
        _YTDLP_CACHE[key] = data
        return data
    except Exception as e:
        log(f"[yt-dlp] 异常: {e}")
        _YTDLP_CACHE[key] = None
        return None


def yt_dlp_audio(url: str, proxy: str | None, tmp: Path) -> Path | None:
    cmd = [which("yt-dlp"), "-f", "bestaudio/best", "--no-warnings", "--user-agent", UA,
           "-o", str(tmp / "src.%(ext)s")]
    p2 = ytdlp_proxy(proxy)
    if p2:
        cmd += ["--proxy", p2]
    cmd.append(url)
    try:
        subprocess.run(cmd, capture_output=True, timeout=1800)
    except Exception as e:
        log(f"[yt-dlp audio] 异常: {e}")
    return next(iter(tmp.glob("src.*")), None)


def trafilatura_extract(html: str, url: str = "") -> tuple[str, str]:
    title = ""
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    if m:
        title = html_mod.unescape(re.sub(r"\s+", " ", m.group(1))).strip()
    text = ""
    try:
        import trafilatura
        text = trafilatura.extract(html, include_comments=False, include_tables=True,
                                   favor_recall=True, url=url) or ""
    except Exception:
        pass
    if len(text.strip()) < 300:
        try:
            import html2text
            h = html2text.HTML2Text(); h.ignore_images = True; h.body_width = 0
            body = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", "", html, flags=re.I | re.S)
            text = h.handle(body)
        except Exception:
            pass
    return title, (text or "").strip()


def extract_article(url: str, proxy: str | None) -> tuple[str, str]:
    try:
        html = http_text(url, proxy, timeout=60)
    except Exception as e:
        log(f"[warn] 抓取失败 {e}")
        html = ""
    return trafilatura_extract(html, url)


def chrome_fetch(url: str, *, dump_only: bool = False, wait_budget: str = "9000") -> str:
    """无头 Chrome 渲染后 dump DOM（SPA / 反爬站点）。"""
    import tempfile
    profile = tempfile.mkdtemp(prefix="jintiexia-chrome-")
    cmd = [_CHROME, "--headless=new", "--disable-gpu", "--no-first-run",
           "--no-default-browser-check", "--disable-dev-shm-usage",
           f"--virtual-time-budget={wait_budget}",
           f"--user-data-dir={profile}", "--dump-dom", url]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=150)
        return r.stdout or ""
    except Exception as e:
        log(f"[chrome] 失败: {e}")
        return ""


EGO_BIN_CANDIDATES = [str(Path.home() / ".local/bin/ego-browser"), "/usr/local/bin/ego-browser"]


def ego_browser() -> str | None:
    for p in EGO_BIN_CANDIDATES:
        if Path(p).exists():
            return p
    import shutil
    return shutil.which("ego-browser")


def ego_fetch(url: str, *, wait_ms: int = 6000, want_html: bool = True,
              space: str = "jintiexia") -> str:
    """用用户本机 Ego Lite（带真实登录态）打开页面，返回渲染后的 HTML 或正文。

    无头 Chrome 会被小红书/抖音/公众号的风控拦掉，Ego 有 cookie 就能过。
    """
    import subprocess, tempfile
    exe = ego_browser()
    if not exe:
        log("[ego] 未找到 ego-browser")
        return ""
    script = r"""
const task = await taskSpace(%SPACE%);
const page = (await task.pages())[0] || (await task.newPage());
await page.goto(%URL%, { waitUntil: "domcontentloaded", timeout: 45000 }).catch(() => {});
await page.waitForTimeout(%WAIT%);
const out = await page.evaluate(() => %EXPR%);
const { writeFile } = await import("node:fs/promises");
await writeFile(%OUT%, out, "utf8");
console.log("ok", out.length);
"""
    script = script.replace("%SPACE%", json.dumps(space))
    script = script.replace("%URL%", json.dumps(url))
    script = script.replace("%WAIT%", str(wait_ms))
    expr = "document.documentElement.outerHTML" if want_html else "document.body.innerText"
    script = script.replace("%EXPR%", expr)
    outfile = Path(tempfile.mkdtemp(prefix="jintiexia-ego-")) / "out.txt"
    script = script.replace("%OUT%", json.dumps(str(outfile)))
    r = subprocess.run([exe, "nodejs"], input=script, capture_output=True, text=True, timeout=180)
    if r.returncode != 0 or not outfile.exists():
        log(f"[ego] 失败: {r.stderr.strip()[:200]}")
        return ""
    return outfile.read_text(encoding="utf-8", errors="replace")


def ffmpeg(*args) -> None:
    r = subprocess.run([which("ffmpeg"), "-v", "error", "-y", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg: " + r.stderr[-300:])


def ffprobe_duration(path: Path) -> float:
    """本机常常只有 ffmpeg 没有 ffprobe：先试 ffprobe，失败则解析 ffmpeg -i 的输出。"""
    import shutil as _sh
    exe = _sh.which("ffprobe")
    if exe:
        try:
            r = subprocess.run([exe, "-v", "error", "-show_entries", "format=duration",
                                "-of", "csv=p=0", str(path)], capture_output=True, text=True)
            if r.stdout.strip():
                return float(r.stdout.strip())
        except Exception:
            pass
    try:
        r = subprocess.run([which("ffmpeg"), "-i", str(path)], capture_output=True, text=True)
        m = re.search(r"Duration: (\d{2}):(\d{2}):(\d{2})\.(\d{2})", r.stderr or "")
        if m:
            h, mi, se, cs = m.groups()
            return int(h) * 3600 + int(mi) * 60 + int(se) + int(cs) / 100.0
    except Exception:
        pass
    return 0.0


def xnotes():
    """延迟导入 x-video-notes 的转写/字幕工具（已内置到 engine/xnotes.py）。"""
    import importlib
    return importlib.import_module("xnotes")
