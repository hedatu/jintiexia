#!/usr/bin/env python3
"""剪贴侠 采集引擎（命令行 + HTTP 两种入口）。

    python3 jintiexia.py "<url>" [--json]
    python3 jintiexia.py --serve 8765        # 手机快捷指令调用
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "x-video-notes"))

import common  # noqa: E402
import dedupe  # noqa: E402
import fetchers  # noqa: E402
import platforms as P  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HOME = Path(__file__).resolve().parent.parent

HOME_DIR = Path(os.environ.get("JINTIEXIA_HOME") or Path.home())

CFG_DEFAULT = {
    "vault_dir": str(HOME_DIR / "Documents/Obsidian Vault"),
    "inbox_subdir": "00-Inbox",
    "deepseek_key_file": os.environ.get("DEEPSEEK_KEY_FILE") or str(
        HOME_DIR / "Library/Application Support/dsh-desktop/harness/voice-tts-adapter/deepseek.key"),
    "deepseek_model": "deepseek-chat",
    "deepseek_base": "https://api.deepseek.com",
    "fallback_models": [],
    "proxy": "socks5h://127.0.0.1:7991",
    "proxy_overseas": True,
    "asr_url": "",
    "asr_token_file": "~/.config/jintiexia/tmt.token",
    "asr_model": "small",
    "whisper_fallback": True,
    "ocr_bin": str(HOME / "bin" / "ocr"),
    "log_max_bytes": 5 * 1024 * 1024,   # 超过 5MB 轮转
    "log_keep": 3,
    "tag": "剪贴侠",
    "min_article_chars": 250,
    "http_port": 8765,
    "http_token": "",
}

# 走代理才能通的平台
OVERSEAS = {"x", "youtube", "vimeo", "ted", "podcast", "medium", "substack", "notion",
            "github", "image"}


def load_cfg() -> dict:
    cfg = dict(CFG_DEFAULT)
    for name in ("config.json", "config.local.json"):
        p = Path(__file__).resolve().parent / name
        if p.exists():
            try:
                cfg.update(json.loads(p.read_text(encoding="utf-8")))
            except Exception as e:
                common.log(f"[warn] {name} 解析失败: {e}")
    cfg["_root"] = str(HOME)
    common.set_log_path(HERE_LOG)
    return cfg


HERE_LOG = Path(__file__).resolve().parent.parent / "engine.log"


def proxy_for(platform: str, cfg: dict) -> str | None:
    if not cfg.get("proxy_overseas"):
        return None
    return cfg.get("proxy") if platform in OVERSEAS else None


# ---------------------------------------------------------------- 文本化

def to_text(rec: dict) -> str:
    if rec.get("cues"):
        return "\n".join(f"[{c['start'][:8]}] {c['text']}" for c in rec["cues"])
    body = (rec.get("text") or "").strip()
    if not body and rec.get("_ocr"):
        body = rec["_ocr"].strip()
    return body


# 不同平台的内容天然长度不同：抖音文案就几十字，不能按文章标准的 250 字卡
MIN = {"article": 250, "video": 200, "image": 0, "text": 200}
MIN_BY_PLATFORM = {
    "douyin": 40, "kuaishou": 40, "xiaohongshu": 40, "weibo": 60,
    "x": 60, "image": 0,
}


def _has_ocr(rec: dict) -> bool:
    return len((rec.get("_ocr") or "").strip()) >= 120


# 允许重复出现的标签行（代码块语言标记、分隔符等，属正常排版）
_BENIGN_REPEATS = {
    "plaintext", "text", "bash", "shell", "json", "python", "javascript", "js",
    "typescript", "ts", "html", "css", "markdown", "md", "yaml", "yml", "sql",
    "code", "```", "---", "***", "===",
}
# 短于这个长度的行重复出现，一律不当作复读（多为标签/序号）
_BENIGN_MAX_LEN = 12

# 死链 / 空页特征
#
# 分两档，因为「404」和「Not Found」在技术文章正文里太常见了
# （例如介绍某个接口「拉主页会 404」），不能一出现就判死链。
#
# 强特征：几乎只会出现在「页面已失效」提示里 → 命中即判死链
_STRONG_DEAD_MARKERS = (
    "页面不存在", "页面已删除", "该页面无法访问", "链接已失效", "内容已删除",
    "此页面找不到", "无此页面", "页面走丢了", "内容找不到了", "页面已失效",
    "Page not found", "This page could not be found", "404 Not Found",
    "404 Page Not Found", "The page you requested could not be found",
)
# 弱特征：技术内容里常出现，只有页面本身极短（基本只剩错误提示）时才算死链
_SOFT_DEAD_MARKERS = ("404", "Not Found")

_DEAD_PAGE_MAX_LEN = 2500       # 强特征生效的最长正文
_SOFT_DEAD_PAGE_MAX_LEN = 200   # 弱特征生效的最长正文（真实 404 页通常几十字）


def _content_quality(body: str, rec: dict) -> tuple[bool, str]:
    """判断抓到的正文值不值得写笔记。返回 (是否可用, 原因)。

    三类垃圾要拦：
      1. 死链页（404/已删除）
      2. 导航残渣（大量 [](/) 这种空 markdown 链接）
      3. 复读机（同一句反复出现）
    """
    text = (body or "").strip()
    if not text:
        return False, "正文为空"

    # 1) 死链页
    #    强特征：短页命中，或长页但出现在开头（标题区）
    head = text[:2000]
    short = len(text) < _DEAD_PAGE_MAX_LEN
    for m in _STRONG_DEAD_MARKERS:
        if m in head and (short or m in text[:120]):
            return False, f"识别为死链/已删除页（命中『{m}』）"
    #    弱特征：只有极短的页面（基本只剩错误提示）才判死链
    if len(text) < _SOFT_DEAD_PAGE_MAX_LEN:
        if re.search(r"(?<!\d)404(?!\d)", head):
            return False, "识别为死链/已删除页（命中『404』）"
        for m in _SOFT_DEAD_MARKERS:
            if m == "404":
                continue
            if m in head:
                return False, f"识别为死链/已删除页（命中『{m}』）"

    # 2) 导航残渣：markdown 空链接占比过高
    link_junk = len(re.findall(r"\[\s*\]\([^)]*\)", text))
    if link_junk >= 8 and link_junk * 12 > len(text.split()):
        return False, f"正文是导航残渣（{link_junk} 个空链接），不是文章内容"

    # 3) 复读机：整行原样重复超过 6 次
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if lines:
        from collections import Counter
        for line, cnt in Counter(lines).most_common(3):
            if cnt < 6 or len(lines) < 8:
                break
            # 短标签不算复读：代码块语言标记（plaintext / bash / json）、
            # 纯符号分隔线，都是正常排版，不是页面模板
            if line.lower() in _BENIGN_REPEATS or len(line) <= _BENIGN_MAX_LEN:
                continue
            return False, f"正文重复（『{line[:20]}』出现 {cnt} 次），疑似页面模板"

    return True, ""


def ensure_content(rec: dict, url: str) -> str:
    body = to_text(rec)
    need = MIN_BY_PLATFORM.get(rec.get("platform"), MIN.get(rec.get("kind", "article"), 200))
    # 配图 OCR：只要 OCR 拿到实质文字就补充进正文（公众号配图/数据图常见）
    if _has_ocr(rec):
        body = (body + "\n\n【配图文字】\n" + rec["_ocr"]).strip()
    if len(body) < need and not rec.get("cues"):
        raise NoContent(f"只抓到 {len(body)} 字（平台={rec.get('platform')}），疑似登录墙/反爬/已删除。已丢弃，未写入库。")

    # 内容质量门禁：长度够了不代表是文章
    ok, why = _content_quality(body, rec)
    if not ok and not rec.get("cues"):
        raise NoContent(f"内容质量不合格：{why}。已丢弃，未写入库。")
    return body


class NoContent(RuntimeError):
    pass


# ---------------------------------------------------------------- AI

TEMPLATES = {
    "video": """## 一句话结论
## 时间轴要点（每条带 [mm:ss]，3-8 条）
## 可执行清单
## 值得警惕""",
    "article": """## 一句话结论
## 核心论点（3-8 条，带原文细节/数字）
## 可执行清单
## 值得警惕""",
    "image": """## 一句话结论
## 图中要点（按 OCR 顺序整理）
## 可执行清单
## 值得警惕""",
    "paper": """## 一句话结论
## 方法（怎么做）
## 结论与数据
## 局限与值得警惕""",
    "chat": """## 一句话结论
## 各方观点
## 待确认的问题""",
}

SYSTEM_PROMPT_TMPL = """你是剪贴侠的笔记整理员，输出给用户自己的 Obsidian 库。
要求：中文；Markdown；信息密度高，不写废话套话；所有数字/结论必须来自给定材料，材料没有的不要编；
如果材料是视频转写/字幕，保留关键时间戳（如 [03:12]）；结构固定为：
{tpl}
长度 600-1200 字。不要输出「以下是」「希望对你有帮助」这类客套。
第一行必须先输出 `TITLE: 一句话标题`（不超过 28 字，信息量足、不含书名号和冒号），第二行输出
`TAGS: #标签1 #标签2`（2-4 个中文主题标签，用于 Obsidian 分类），第三行空行，然后才是正文。"""

# 兼容旧引用
SYSTEM_PROMPT = SYSTEM_PROMPT_TMPL.format(tpl=TEMPLATES["article"])


def ds_key(cfg: dict) -> str:
    p = Path(cfg["deepseek_key_file"])
    if p.exists():
        return p.read_text(encoding="utf-8").strip()
    return os.environ.get("DEEPSEEK_API_KEY", "")


def build_prompt(rec: dict, body: str) -> str:
    head = (f"平台：{rec.get('platform')}\n来源类型：{rec.get('kind')}\n"
            f"标题：{rec.get('title')}\n链接：{rec.get('url')}\n")
    if rec.get("duration"):
        head += f"时长：{int(rec['duration']) // 60} 分 {int(rec['duration']) % 60} 秒\n"
    if rec.get("_meta", {}).get("subtitle_src"):
        head += f"字幕来源：{rec['_meta']['subtitle_src']}\n"
    if rec.get("kind") == "image":
        head += f"\n图片 OCR 文本（可能不全，作参考）：\n{(rec.get('_ocr') or '')[:4000]}\n"
        return head + "\n请看完这张图片（结合 OCR 文本），整理成笔记。"
    if rec.get("kind") in ("video",) or rec.get("cues"):
        head += f"\n以下是带时间戳的转写/字幕，请据此整理：\n{body[:60000]}"
        return head
    head += f"\n材料正文：\n{body[:60000]}"
    return head


def split_title(md: str) -> tuple[str, str]:
    lines = md.splitlines()
    for i, line in enumerate(lines[:4]):
        m = re.match(r"^\s*(?:TITLE|标题)\s*[:：]\s*(.+?)\s*$", line)
        if m:
            return "\n".join(lines[:i] + lines[i + 1:]).strip(), m.group(1).strip().strip("*# ")
    return md, ""


def split_tags(md: str) -> tuple[str, list[str]]:
    """从正文里剥出 `TAGS: #a #b` 行。"""
    lines = md.splitlines()
    for i, line in enumerate(lines[:4]):
        m = re.match(r"^\s*(?:TAGS|标签)\s*[:：]\s*(.+?)\s*$", line)
        if m:
            tags = re.findall(r"#([^#\s，,]+)", m.group(1))
            return "\n".join(lines[:i] + lines[i + 1:]).strip(), tags
    return md, []


def _default_template(rec: dict) -> str:
    kind = rec.get("kind")
    if kind == "video":
        return "video"
    if kind == "image":
        return "image"
    return "article"


def call_llm(cfg: dict, payload_model: str, msgs: list) -> tuple[str | None, str]:
    key = ds_key(cfg)
    if not key:
        return None, "没有 DeepSeek key"
    payload = {"model": payload_model, "messages": msgs, "max_tokens": 4096, "temperature": 0.3}
    import subprocess
    r = subprocess.run(
        [common.which("curl"), "-sSL", "-m", "300",
         "-H", f"Authorization: Bearer {key}", "-H", "Content-Type: application/json",
         "--data-binary", "@-", cfg["deepseek_base"].rstrip("/") + "/chat/completions"],
        input=json.dumps(payload), capture_output=True, text=True,
        env={**os.environ, "ALL_PROXY": "", "all_proxy": "", "HTTP_PROXY": "", "HTTPS_PROXY": ""})
    if r.returncode != 0:
        return None, f"调用失败: {r.stderr[:160]}"
    try:
        d = json.loads(r.stdout)
        return d["choices"][0]["message"]["content"], ""
    except Exception:
        return None, f"响应异常: {r.stdout[:200]}"


def summarize(rec: dict, body: str, cfg: dict) -> dict:
    prompt = build_prompt(rec, body)
    tpl_name = cfg.get("template") or _default_template(rec)
    tpl = TEMPLATES.get(tpl_name, TEMPLATES["article"])
    sys_prompt = SYSTEM_PROMPT_TMPL.format(tpl=tpl)
    msgs = [{"role": "system", "content": sys_prompt}]
    if rec.get("_data_url"):
        msgs.append({"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": rec["_data_url"]}}]})
    else:
        msgs.append({"role": "user", "content": prompt})

    models = [cfg["deepseek_model"]] + list(cfg.get("fallback_models") or [])
    err = ""
    for m in models:
        out, err = call_llm(cfg, m, msgs)
        if out:
            md, title = split_title(out.strip())
            md, tags = split_tags(md)
            return {"md": md, "title": title or rec.get("title") or "笔记",
                    "tags": tags, "model": m}
    return {"md": body, "title": rec.get("title") or "笔记", "_raw": True, "error": err,
            "model": "none"}


# ---------------------------------------------------------------- 转写

def _report(phase: str, pct: int, detail: str = "") -> None:
    """把进度写给 UI（queue_status.json）。失败不影响主流程。"""
    if not os.environ.get("JINTIEXIA_PROGRESS"):
        return
    try:
        Path(os.environ["JINTIEXIA_PROGRESS"]).write_text(
            json.dumps({"phase": phase, "percent": pct, "detail": detail,
                        "at": time.time()}, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def transcribe(rec: dict, cfg: dict) -> list[dict]:
    if rec.get("cues"):
        return rec["cues"]
    mp3 = rec.get("_mp3")
    if not mp3 or not Path(mp3).exists():
        return []
    dur = common.ffprobe_duration(Path(mp3))
    platform = rec.get("platform")
    # 国内平台优先局域网 SenseVoice；海外/不可达再本地 whisper
    try:
        cues = _asr_remote(Path(mp3), cfg, dur, platform)
        if cues:
            common.log(f"[asr] 远程转写 {len(cues)} 段")
            return cues
    except Exception as e:
        common.log(f"[warn] 远程 ASR 不可用：{e}")
    if cfg.get("whisper_fallback", True):
        xn = common.xnotes()
        _report("running", 40, "音频转写中")
        # 分块转写，逐段推进进度（40% → 80%），让月全食一直动
        def _on_progress(frac: float) -> None:
            pct = int(40 + 40 * frac)
            _report("running", pct, f"转写中 {int(frac*100)}%")
        cues = xn.asr_local(Path(mp3), cfg.get("asr_model", "small"),
                            on_progress=_on_progress, chunk_seconds=120.0)
        _report("running", 82, "转写完成")
        common.log(f"[asr] 本地 faster-whisper {len(cues)} 段")
        return cues
    return []


# 远程 ASR 熔断：不可达后 10 分钟内不再探测，避免每条链接都白等
_ASR_DOWN = {"at": 0.0, "url": "", "reason": ""}
_ASR_COOLDOWN = 600.0


def _lan_opener():
    """绕开 macOS 系统代理的 opener。

    macOS 系统代理开着时 urllib 会把局域网请求也发给 127.0.0.1:10808，
    代理回 503，导致「健康检查失败 HTTP Error 503」的假象。
    远程 ASR 在局域网内，必须直连。
    """
    import urllib.request
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _asr_token(cfg: dict) -> str:
    """读 TMT 网关 token（~/.config/jintiexia/tmt.token，0600）。"""
    import os
    tok = os.environ.get("JINTIEXIA_ASR_TOKEN") or ""
    if tok:
        return tok.strip()
    f = cfg.get("asr_token_file") or os.path.expanduser("~/.config/jintiexia/tmt.token")
    try:
        return Path(os.path.expanduser(f)).read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def _asr_health_url(url: str) -> str:
    """TMT 网关：/api/audio/transcribe → 源站 /health；旧 SenseVoice：同级 /health。"""
    from urllib.parse import urlsplit
    u = urlsplit(url)
    if "/api/audio/" in url:
        return f"{u.scheme}://{u.netloc}/health"
    return url.rsplit("/", 1)[0] + "/health"


def _multipart(fields: dict, files: dict) -> tuple[str, bytes]:
    """构造 multipart/form-data（files: name -> (filename, bytes, content_type)）。"""
    import uuid
    boundary = "----jtx" + uuid.uuid4().hex
    out = bytearray()
    for k, v in fields.items():
        out += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    for k, (fn, data, ct) in files.items():
        out += (f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; '
                f'filename="{fn}"\r\nContent-Type: {ct}\r\n\r\n').encode()
        out += data
        out += b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return boundary, bytes(out)


def _tmt_asr(url: str, mp3: Path, cfg: dict, dur: float) -> list[dict]:
    """TMT 计算服务器（192.168.0.27）的异步转写 API。

    流程：
      1. POST /api/audio/transcribe（Bearer 设备 token，multipart 上传音频）
      2. 轮询 GET /api/audio/{job_id} 直到 succeeded
      3. GET /api/jobs/{job_id}/artifacts/transcript.json 拿带时间戳的分段

    实测 60s 音频：提交 → succeeded 约 3 秒（A770 OpenVINO，qwen3-asr-0.6b）。
    """
    import json as _json
    import time as _time
    from urllib.parse import urlsplit

    opener = _lan_opener()
    tok = _asr_token(cfg)
    if not tok:
        raise RuntimeError("缺少 ASR token（~/.config/jintiexia/tmt.token）")
    u = urlsplit(url)
    origin = f"{u.scheme}://{u.netloc}"
    auth = {"Authorization": f"Bearer {tok}"}

    # 上传（16k 单声道 wav，整段一次传）
    audio_bytes = mp3.read_bytes()
    fields = {"language": "auto", "format": "json", "asr_mode": "quality"}
    boundary, body = _multipart(fields, {"file": ("audio.wav", audio_bytes, "audio/wav")})
    req = __import__("urllib.request").request.Request(
        url, data=body, method="POST",
        headers={**auth, "Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        resp = opener.open(req, timeout=300)
        job = _json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as e:
        raise RuntimeError(f"提交转写任务失败 {e}")
    jid = job.get("id")
    if not jid:
        raise RuntimeError(f"提交转写任务无 job id：{str(job)[:120]}")
    common.log(f"[asr] 远程任务已提交 | id={jid} | 大小={len(audio_bytes)/1e6:.1f}MB | 时长={dur:.0f}s")

    # 轮询
    t0 = _time.time()
    deadline = t0 + 1800
    status = ""
    while _time.time() < deadline:
        try:
            r = opener.open(__import__("urllib.request").request.Request(
                f"{origin}/api/audio/{jid}", headers=auth), timeout=20)
            d = _json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            common.log(f"[asr] 轮询失败（继续）: {e}")
            _time.sleep(2)
            continue
        status = str(d.get("status") or "")
        prog = float(d.get("progress") or 0)
        stage = d.get("stage") or d.get("message") or ""
        _report("running", int(40 + 40 * prog / 100), f"远程转写中 {int(prog)}%")
        if status in ("succeeded", "done", "completed"):
            break
        if status in ("failed", "error", "cancelled", "canceled"):
            raise RuntimeError(f"远程转写失败：{d.get('error') or d.get('message') or status}")
        _time.sleep(2)
    else:
        raise RuntimeError(f"远程转写超时（{int(_time.time()-t0)}s）")

    # 取分段（带时间戳）
    cues: list[dict] = []
    try:
        r = opener.open(__import__("urllib.request").request.Request(
            f"{origin}/api/jobs/{jid}/artifacts/transcript.json", headers=auth), timeout=30)
        art = _json.loads(r.read().decode("utf-8", "replace"))
        for seg in art.get("segments") or []:
            txt = str(seg.get("text") or "").strip()
            if txt:
                cues.append({"start": _ts(float(seg.get("start") or 0)),
                             "end": _ts(float(seg.get("end") or 0)), "text": txt})
    except Exception as e:
        common.log(f"[asr] 取分段失败，退回整段文本：{e}")

    if not cues:
        txt = str((d.get("result") or {}).get("text") or "").strip()
        if txt:
            cues = [{"start": _ts(0), "end": _ts(dur), "text": txt}]

    common.log(f"[asr] 远程完成 | {len(cues)} 段 | 耗时={_time.time()-t0:.1f}s | 模型={(d.get('result') or {}).get('model')}")
    return cues


def _asr_remote(mp3: Path, cfg: dict, dur: float, platform: str | None) -> list[dict]:
    url = cfg.get("asr_url")
    if not url:
        raise RuntimeError("未配置 asr_url")

    # 熔断：同一地址刚失败过就直接跳过，不再等超时
    now = time.time()
    if _ASR_DOWN["url"] == url and (now - _ASR_DOWN["at"]) < _ASR_COOLDOWN:
        left = int(_ASR_COOLDOWN - (now - _ASR_DOWN["at"]))
        raise RuntimeError(f"熔断中（{left}s 后重试）：{_ASR_DOWN['reason']}")

    # 健康检查：走直连（不经系统代理）
    try:
        hurl = _asr_health_url(url)
        _lan_opener().open(hurl, timeout=3).read()
        _ASR_DOWN["url"] = ""      # 恢复
    except Exception as e:
        _ASR_DOWN.update({"at": now, "url": url, "reason": str(e)})
        raise RuntimeError(f"健康检查失败 {e}")

    # TMT 计算服务器的异步 API
    if "/api/audio/transcribe" in url:
        return _tmt_asr(url, mp3, cfg, dur)

    # 旧 SenseVoice 同步 API（局域网 8799 那套）
    import subprocess, tempfile
    cues, t, step, i = [], 0.0, 1200, 0
    tmp = Path(tempfile.mkdtemp(prefix="jintiexia-asr-"))
    while t < max(dur, 1):
        seg = tmp / f"s{i}.mp3"
        common.ffmpeg("-ss", str(t), "-t", str(step), "-i", str(mp3), "-c", "copy", str(seg))
        r = subprocess.run([common.which("curl"), "-sS", "-m", "600", "--noproxy", "*", "-X", "POST", url,
                            "-F", f"file=@{seg};type=audio/mpeg", "-F", "language=auto",
                            "-F", "model=sensevoice"], capture_output=True, text=True)
        txt = (json.loads(r.stdout).get("text") or "").strip() if r.returncode == 0 else ""
        if txt:
            cues.append({"start": _ts(t), "end": _ts(min(t + step, dur)), "text": txt})
        t += step; i += 1
    return cues


def _ts(s: float) -> str:
    return f"{int(s // 3600):02d}:{int((s % 3600) // 60):02d}:{int(s % 60):02d}"


# ---------------------------------------------------------------- 落库

def safe_name(s: str, limit: int = 46) -> str:
    s = re.sub(r"[\\/:*?\"<>|]", "_", s or "").strip()
    s = re.sub(r"\s+", " ", s)
    return s[:limit] or "untitled"


def write_note(rec: dict, result: dict, body: str, cfg: dict, elapsed: float,
               related: list[str] | None = None) -> Path:
    vault = Path(cfg["vault_dir"]) / cfg["inbox_subdir"]
    vault.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now()
    url = rec.get("url") or ""

    # 同一 source_url 已有笔记 → 就地更新，不再生成 "(1)" "(2)"
    existing = _find_note_by_url(vault, url)
    if existing:
        target = existing
        # 保留原始 created（笔记身份不变，文件名和 created 保持一致）
        old_created = _read_created(existing)
        if old_created:
            now = old_created
        common.log(f"[note] 已有同源笔记，就地更新：{target.name}")
    else:
        target = vault / f"{now:%Y-%m-%d} {safe_name(result.get('title') or '笔记')}.md"
        n = 1
        while target.exists():
            target = vault / f"{now:%Y-%m-%d} {safe_name(result.get('title') or '笔记')} ({n}).md"
            n += 1
    head = [
        "---",
        "type: jintiexia",
        f"platform: {rec.get('platform')}",
        f"source_kind: {rec.get('kind')}",
        f"source_url: {json.dumps(url, ensure_ascii=False)}",
        f"duration_sec: {int(rec.get('duration') or 0)}",
        f"subtitle_src: {rec.get('_meta', {}).get('subtitle_src', '')}",
        f"model: {result.get('model', '')}",
        f"created: {now:%Y-%m-%d %H:%M:%S}",
        "tags: [" + ", ".join([cfg.get('tag', '剪贴侠'), str(rec.get('platform'))]
                              + list(result.get("tags") or [])) + "]",
        "---",
        "",
    ]
    if url:
        head.append(f"> 来源：[{url}]({url})")
    head.append(f"> 采集 {elapsed:.0f}s · 平台 {rec.get('platform')} · 引擎 剪贴侠")
    head += ["", f"# {result.get('title') or '笔记'}", ""]
    if result.get("error"):
        head += [f"> [!warning] AI 总结未生成：{result['error']}。下面是原始材料。", ""]

    content = "\n".join(head) + "\n" + result["md"] + "\n"
    if related:
        content += "\n## 相关笔记\n\n" + "\n".join(f"- [[{n}]]" for n in related) + "\n"
    if body.strip():
        content += "\n---\n\n## 原始材料\n\n"
        if rec.get("cues"):
            content += "\n".join(f"[{c['start'][:8]}] {c['text']}" for c in rec["cues"]) + "\n"
        else:
            content += body.strip()[:120000] + "\n"
    target.write_text(content, encoding="utf-8")
    return target


def _read_created(note: Path) -> dt.datetime | None:
    """读笔记 frontmatter 里的 created，用于就地更新时保留原时间。"""
    try:
        head = note.read_text(encoding="utf-8", errors="replace")[:600]
        m = re.search(r"created:\s*([\d-]+) ([\d:]+)", head)
        if m:
            return dt.datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M:%S")
    except Exception:
        pass
    return None


def _find_note_by_url(vault: Path, url: str) -> Path | None:
    """在库里找同源笔记（frontmatter 的 source_url 匹配）。

    找到就返回路径，调用方会就地更新 —— 避免同一链接反复处理产生 (1)(2)(3)。
    """
    if not url or not vault.exists():
        return None
    # 用归一化 URL 比较（去掉 buvid/from_spmid 等追踪参数），
    # 否则同一条视频复制时带不带参数会被当成两条，产生 (1) 重复笔记。
    want = dedupe.normalize(url)
    try:
        for f in vault.glob("*.md"):
            if f.name.startswith("_") or f.name[:10].count("-") != 2:
                continue
            try:
                with f.open("r", encoding="utf-8", errors="replace") as fh:
                    head = fh.read(600)
            except Exception:
                continue
            m = re.search(r'source_url:\s*"([^"]*)"', head)
            if not m:
                continue
            if dedupe.normalize(m.group(1)) == want or m.group(1) == url:
                return f
    except Exception:
        pass
    return None


def find_related(target: Path, rec: dict, result: dict, cfg: dict, limit: int = 5) -> list[str]:
    """在 Obsidian 库里找相关笔记（共享 tag 或标题关键词），生成双链。"""
    vault = Path(cfg["vault_dir"]) / cfg["inbox_subdir"]
    if not vault.exists():
        return []
    tags = [t for t in (result.get("tags") or [])]
    title_words = [w for w in re.findall(r"[\u4e00-\u9fa5A-Za-z]{2,}", result.get("title") or "")
                   if len(w) >= 2][:8]
    if not tags and not title_words:
        return []
    scored: list[tuple[int, str]] = []
    for f in vault.glob("*.md"):
        if f == target or f.name.startswith("_"):
            continue
        try:
            txt = f.read_text(encoding="utf-8", errors="replace")[:4000]
        except Exception:
            continue
        score = 0
        for t in tags:
            if t and (f"#{t}" in txt or t in txt[:600]):
                score += 3
        for w in title_words:
            if w in txt:
                score += 1
        # 同平台加权
        if f"platform: {rec.get('platform')}" in txt:
            score += 1
        if score >= 3:
            scored.append((score, f.stem))
    scored.sort(reverse=True)
    return [name for _, name in scored[:limit]]


def append_daily(target: Path, rec: dict, cfg: dict) -> None:
    """追加到当日 Daily。config 里 daily_append=false 就完全不写（便于测试不污染库）。"""
    if not cfg.get("daily_append", True):
        return
    daily = Path(cfg["vault_dir"]) / cfg["inbox_subdir"] / f"{dt.datetime.now():%Y-%m-%d}.md"
    line = (f"- {dt.datetime.now():%H:%M} [[{target.stem}]] ← "
            f"{rec.get('platform')} {rec.get('url') or ''}".rstrip())
    try:
        if daily.exists():
            txt = daily.read_text(encoding="utf-8")
            if target.stem in txt:
                return
            daily.write_text(txt.rstrip() + "\n" + line + "\n", encoding="utf-8")
        else:
            daily.write_text(f"# {dt.datetime.now():%Y-%m-%d} 剪贴侠 采集\n\n{line}\n", encoding="utf-8")
    except Exception as e:
        common.log(f"[warn] 写 Daily 失败: {e}")


# ---------------------------------------------------------------- 主流程

def run_ingest(url: str, cfg: dict | None = None, *, raw: str = "") -> dict:
    cfg = cfg or load_cfg()
    t0 = time.time()

    # 本机 / 局域网地址直接拒绝（用户反馈：复制 http://192.168.0.53 被当成文章抓了）
    if P.is_private_url(url):
        common.log(f"[skip] 本机/局域网地址，跳过：{url}")
        return {"ok": False, "platform": "private", "url": url,
                "error": "这是本机或局域网地址，不是需要收藏的内容，已跳过。"}

    platform = P.platform_of(url)
    _report("running", 8, "开始抓取")

    # ---- 去重：同一条链接已经成功处理过，直接返回，不重抓不重调 AI ----
    if cfg.get("dedupe", True):
        hit = dedupe.is_duplicate(url)
        if hit:
            common.log(f"[dedupe] 已处理过，跳过：{hit.get('note_path')}")
            return {"ok": True, "deduped": True, "path": hit.get("note_path"),
                    "platform": hit.get("platform") or platform,
                    "kind": hit.get("subtitle_src") and "video" or "article",
                    "title": hit.get("title"), "cues": hit.get("cues") or 0,
                    "chars": hit.get("chars") or 0, "model": hit.get("model"),
                    "subtitle_src": hit.get("subtitle_src") or "",
                    "elapsed": round(time.time() - t0, 1), "error": None}

    common.log(f"[run] 平台={platform} | URL={url} | 模式={'去重开' if cfg.get('dedupe', True) else '去重关'}"
               f" | 字幕优先={cfg.get('subtitle_first', True)} | 模型={cfg.get('deepseek_model')}")

    try:
        rec = fetchers.fetch(url, cfg)
    except Exception as e:
        if cfg.get("dedupe", True):
            dedupe.remember(url, ok=False, platform=platform, title="", model="")
        return {"ok": False, "platform": platform, "url": url, "error": f"抓取失败：{e}"}

    _report("running", 25, "已抓到内容")
    common.log(f"[fetch] 完成 | 标题长度={len(rec.get('title') or '')} | 正文长度={len((rec.get('text') or ''))}"
               f" | 字幕段数={len(rec.get('cues') or [])} | 有音轨={bool(rec.get('_mp3'))}"
               f" | OCR={len(rec.get('_ocr') or '')}字 | 图片数={len(rec.get('_meta', {}).get('images') or [])}")
    rec.setdefault("platform", platform)
    rec.setdefault("kind", "video" if P.is_video_platform(platform) else "article")
    rec["url"] = rec.get("url") or url

    cues = transcribe(rec, cfg) if (rec.get("_mp3") or rec.get("_media")) else rec.get("cues") or []
    rec["cues"] = cues or rec.get("cues") or []

    try:
        body = ensure_content(rec, url)
    except NoContent as e:
        if cfg.get("dedupe", True):
            dedupe.remember(url, ok=False, platform=platform)
        return {"ok": False, "platform": platform, "url": url, "error": str(e)}

    _report("running", 85, "AI 总结中")
    t_ai = time.time()
    result = summarize(rec, body, cfg)
    common.log(f"[ai] 总结完成 | 模型={result.get('model')} | 耗时={time.time()-t_ai:.1f}s"
               f" | 标题={result.get('title')} | 标签={result.get('tags')}"
               f" | 输出长度={len(result.get('md') or '')}")
    # 先算双链（此时 target 还不存在，不会把自己算进去），再正式写
    rel: list[str] = []
    if cfg.get("backlinks", True):
        try:
            vault = Path(cfg["vault_dir"]) / cfg["inbox_subdir"]
            fake = vault / "_probe.md"
            rel = find_related(fake, rec, result, cfg)
        except Exception as e:
            common.log(f"[warn] 双链查找失败: {e}")
    _report("running", 95, "写入 Obsidian")
    target = write_note(rec, result, body, cfg, time.time() - t0, related=rel)
    append_daily(target, rec, cfg)
    _report("done", 100, str(target))
    common.log(f"[note] 写入完成 | 文件={target.name} | 大小={target.stat().st_size}B"
               f" | 相关笔记={len(rel)}条 | 总耗时={time.time()-t0:.1f}s")
    if cfg.get("dedupe", True):
        dedupe.remember(url, ok=True, platform=platform, title=result.get("title") or "",
                        note_path=str(target), chars=len(body), cues=len(rec["cues"]),
                        subtitle_src=rec.get("_meta", {}).get("subtitle_src", "") or "",
                        model=result.get("model") or "",
                        resolved_url=rec.get("url") or "")
    return {"ok": True, "path": str(target), "platform": platform, "kind": rec["kind"],
            "title": result.get("title"), "cues": len(rec["cues"]), "chars": len(body),
            "model": result.get("model"), "subtitle_src": rec.get("_meta", {}).get("subtitle_src", ""),
            "elapsed": round(time.time() - t0, 1), "error": result.get("error")}


def run_text(text: str, cfg: dict | None = None) -> dict:
    cfg = cfg or load_cfg()
    if len(text.strip()) < 200:
        return {"ok": False, "error": "文本太短（<200 字），不生成笔记"}
    rec = {"platform": "text", "kind": "text", "title": text.strip().splitlines()[0][:60],
           "url": "", "text": text, "cues": [], "duration": 0, "_meta": {}}
    result = summarize(rec, text, cfg)
    target = write_note(rec, result, text, cfg, 0.0)
    append_daily(target, rec, cfg)
    return {"ok": True, "path": str(target), "platform": "text", "title": result.get("title")}


# ---------------------------------------------------------------- HTTP（手机入口）

def serve(cfg: dict) -> None:
    import http.server
    import socketserver
    import threading

    token = cfg.get("http_token") or ""

    class H(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *a):
            common.log(f"[http] {self.address_string()} {fmt % a}")

        def _auth_ok(self) -> bool:
            if not token:
                return True
            got = (self.headers.get("X-剪贴侠-Token") or "").strip()
            if got == token:
                return True
            q = urllib.parse.urlsplit(self.path).query
            return urllib.parse.parse_qs(q).get("token", [""])[0] == token

        def _json(self, obj, code=200):
            data = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path.startswith("/health"):
                return self._json({"ok": True, "service": "jintiexia", "platforms": sorted(fetchers.REGISTRY)})
            return self._json({"ok": False, "error": "use POST /ingest"}, 404)

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                data = json.loads(body or b"{}")
            except Exception:
                return self._json({"ok": False, "error": "bad json"}, 400)
            if not self._auth_ok():
                return self._json({"ok": False, "error": "bad token"}, 401)
            text = (data.get("text") or data.get("url") or "").strip()
            if not text:
                return self._json({"ok": False, "error": "empty"}, 400)
            import re as _re
            m = _re.search(r"https?://[\x21-\x7e]+", text, _re.I)
            url = m.group(0).rstrip(".,;:)]}\"'，。；：）】」") if m else None
            if data.get("async"):
                def work(u=url, t=text):
                    try:
                        out2 = run_ingest(u, cfg) if u else run_text(t, cfg)
                        common.log(f"[http async] 完成 {out2.get('path') or out2.get('error')}")
                    except Exception as e:
                        common.log(f"[http async] 异常 {e}")
                threading.Thread(target=work, daemon=True).start()
                return self._json({"ok": True, "queued": True})
            try:
                out = run_ingest(url, cfg) if url else run_text(text, cfg)
            except Exception as e:
                out = {"ok": False, "error": str(e)}
            return self._json(out)

    port = int(cfg.get("http_port") or 8765)
    with socketserver.ThreadingTCPServer(("0.0.0.0", port), H) as srv:
        srv.daemon_threads = True
        common.log(f"HTTP 入口 http://0.0.0.0:{port}  (POST /ingest)")
        srv.serve_forever()


# ---------------------------------------------------------------- 批量 / 稍后读

def run_batch(file: Path, cfg: dict, *, limit: int = 0) -> dict:
    """从文本文件批量导入：一行一个 URL，忽略空行和 # 注释。"""
    if not file.exists():
        return {"ok": False, "error": f"文件不存在：{file}"}
    lines = [l.strip() for l in file.read_text(encoding="utf-8", errors="replace").splitlines()]
    urls = [l for l in lines if l and not l.startswith("#") and "http" in l]
    if limit:
        urls = urls[:limit]
    common.log(f"[batch] 共 {len(urls)} 条待处理")
    results = []
    for i, u in enumerate(urls, 1):
        m = re.search(r"https?://[\x21-\x7e]+", u)
        if not m:
            continue
        url = m.group(0).rstrip(".,;:)]}\"'，。；：）】」")
        common.log(f"[batch] {i}/{len(urls)} {url[:80]}")
        try:
            r = run_ingest(url, cfg)
        except Exception as e:
            r = {"ok": False, "url": url, "error": str(e)}
        results.append(r)
    ok = [r for r in results if r.get("ok")]
    deduped = [r for r in ok if r.get("deduped")]
    return {"ok": True, "total": len(results), "success": len(ok),
            "deduped": len(deduped), "failed": len(results) - len(ok),
            "results": results}


LATER_FILE = "later.json"


def _later_path(cfg: dict) -> Path:
    return Path(cfg.get("_root") or ROOT) / LATER_FILE


def add_later(url: str, cfg: dict) -> dict:
    """稍后读：先存起来，不立即处理。"""
    p = _later_path(cfg)
    items = []
    if p.exists():
        try:
            items = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            items = []
    if any(i.get("url") == url for i in items):
        return {"ok": True, "already": True}
    items.append({"url": url, "added_at": dt.datetime.now().isoformat(timespec="seconds")})
    p.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "added": True, "total": len(items)}


def list_later(cfg: dict) -> list[dict]:
    p = _later_path(cfg)
    if not p.exists():
        return []
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []


def drain_later(cfg: dict) -> dict:
    """把「稍后读」里的全部处理掉。"""
    items = list_later(cfg)
    if not items:
        return {"ok": True, "total": 0}
    results = []
    for it in items:
        try:
            r = run_ingest(it["url"], cfg)
        except Exception as e:
            r = {"ok": False, "url": it["url"], "error": str(e)}
        results.append(r)
    # 成功的移除，失败的留着
    keep = [it for it, r in zip(items, results) if not r.get("ok")]
    _later_path(cfg).write_text(json.dumps(keep, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "total": len(items),
            "success": sum(1 for r in results if r.get("ok")), "left": len(keep)}


# ---------------------------------------------------------------- CLI

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("target", nargs="?", help="URL / 文本 / 本地文件；不传则读 stdin")
    ap.add_argument("--text", action="store_true", help="强制当纯文本")
    ap.add_argument("--image", action="store_true", help="本地图片文件")
    ap.add_argument("--classify", action="store_true", help="只打印平台识别结果")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--serve", nargs="?", const="0", default=None, help="启动 HTTP 入口（可指定端口）")
    ap.add_argument("--batch", default=None, help="批量导入：文本文件，一行一个 URL")
    ap.add_argument("--limit", type=int, default=0, help="批量时最多处理几条")
    ap.add_argument("--later", action="store_true", help="稍后读：只存起来不处理")
    ap.add_argument("--drain-later", action="store_true", help="把稍后读全部处理掉")
    ap.add_argument("--list-later", action="store_true", help="列出稍后读")
    a = ap.parse_args()
    cfg = load_cfg()

    if a.serve is not None:
        if a.serve and a.serve != "0":
            cfg["http_port"] = int(a.serve)
        serve(cfg)
        return

    # 批量 / 稍后读
    if a.batch:
        out = run_batch(Path(a.batch), cfg, limit=a.limit)
        print(json.dumps({k: v for k, v in out.items() if k != "results"}, ensure_ascii=False))
        for r in out.get("results", []):
            print(" ", "✅" if r.get("ok") else "❌", (r.get("url") or "")[:60],
                  (r.get("path") or r.get("error") or "")[:80])
        return
    if a.drain_later:
        print(json.dumps(drain_later(cfg), ensure_ascii=False))
        return
    if a.list_later:
        print(json.dumps(list_later(cfg), ensure_ascii=False, indent=2))
        return

    text = a.target if a.target else sys.stdin.read()
    if a.classify:
        import re
        m = re.search(r"https?://[\x21-\x7e]+", text or "")
        url = m.group(0).rstrip(".,;:)]}\"'，。；：）】」") if m else None
        print(json.dumps({"url": url,
                          "platform": P.platform_of(url) if url else ("text" if (text or '').strip() else "none")},
                         ensure_ascii=False))
        return

    if a.image or (a.target and Path(a.target).exists() and Path(a.target).suffix.lower()
                   in (".png", ".jpg", ".jpeg", ".webp", ".heic")):
        target = Path(a.target).expanduser().resolve().as_uri()
    else:
        target = text

    try:
        import re
        # 抖音/小红书的分享文案是「一堆前缀文字 + 链接 + 一堆后缀」，
        # 只要文本里含 URL 就走采集，不能因为不是以 http 开头就当纯文本。
        m = re.search(r"https?://[\x21-\x7e]+", target or "")
        has_url = bool(m)
        is_local = Path((target or "").strip()).exists() or (target or "").startswith("file://")
        if a.text and not has_url:
            out = run_text(target, cfg)
        elif has_url:
            url = m.group(0).rstrip(".,;:)]}\"'，。；：）】」")
            out = add_later(url, cfg) if a.later else run_ingest(url, cfg)
        elif is_local:
            try:
                out = run_ingest(Path(target.strip()).expanduser().resolve().as_uri(), cfg)
            except (ValueError, OSError) as e:
                out = {"ok": False, "error": f"本地文件路径无法解析：{e}"}
        else:
            out = run_text(target, cfg)
    except Exception as e:
        common.log(f"[error] {e}")
        out = {"ok": False, "error": str(e)}

    if a.json:
        print(json.dumps(out, ensure_ascii=False))
    else:
        print(out.get("path") or out.get("error"))


if __name__ == "__main__":
    main()
