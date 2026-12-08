#!/usr/bin/env python3
"""X（Twitter）视频 → 字幕优先 → 转写文本 → 可选总结。无需 API key（字幕优先路径）。"""
from __future__ import annotations
import argparse, json, os, re, shutil, subprocess, sys, tempfile, urllib.request
from pathlib import Path

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/126 Safari/537.36"

def http_get(url: str, proxy: str | None, timeout: int = 60) -> bytes:
    cmd = ["curl", "-sSL", "-m", str(timeout), "-A", UA]
    if proxy:
        cmd += ["--proxy", proxy]
    cmd.append(url)
    out = subprocess.run(cmd, capture_output=True)
    if out.returncode != 0 or not out.stdout:
        raise RuntimeError(f"GET failed ({out.returncode}): {url} :: {out.stderr.decode()[:200]}")
    return out.stdout

def ytdlp_meta(url: str, proxy: str | None) -> dict:
    cmd = ["yt-dlp", "-j", "--no-warnings"]
    if proxy:
        cmd += ["--proxy", proxy]
    cmd.append(url)
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if out.returncode != 0:
        raise RuntimeError(f"yt-dlp failed: {out.stderr[-500:]}")
    return json.loads(out.stdout.strip().splitlines()[-1])

def find_master_m3u8(meta: dict) -> str | None:
    for f in meta.get("formats") or []:
        if f.get("protocol") in ("m3u8_native", "m3u8") and f.get("manifest_url"):
            return f["manifest_url"]
    for f in meta.get("formats") or []:
        if f.get("protocol") in ("m3u8_native", "m3u8") and f.get("url"):
            return f["url"]
    return None

def parse_master(master_text: str, base: str = "https://video.twimg.com") -> dict:
    info = {"subtitles": [], "audio": [], "variants": []}
    for line in master_text.splitlines():
        if line.startswith("#EXT-X-MEDIA:"):
            attrs = dict(re.findall(r'([A-Z-]+)=(".*?"|[^,]*)', line))
            kind = attrs.get("TYPE")
            uri = attrs.get("URI", "").strip('"')
            if uri and kind == "SUBTITLES":
                info["subtitles"].append({"lang": attrs.get("LANGUAGE", "").strip('"'),
                                          "uri": uri, "default": attrs.get("DEFAULT", "NO")})
            elif uri and kind == "AUDIO":
                info["audio"].append({"group": attrs.get("GROUP-ID", "").strip('"'), "uri": uri})
    # variants: URI on line after STREAM-INF
    lines = master_text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("#EXT-X-STREAM-INF:") and i + 1 < len(lines):
            info["variants"].append(lines[i + 1].strip())
    return info

def fetch_vtt(sub_info: dict) -> tuple[str, str]:
    pl_url = sub_info["uri"]
    if pl_url.startswith("/"):
        pl_url = "https://video.twimg.com" + pl_url
    pl = http_get(pl_url, sub_info.get("proxy")).decode("utf-8", "replace")
    uris = [l.strip() for l in pl.splitlines() if l.strip() and not l.startswith("#")]
    if not uris:
        raise RuntimeError("subtitle playlist empty")
    vtt_url = "https://video.twimg.com" + uris[0] if uris[0].startswith("/") else uris[0]
    return http_get(vtt_url, sub_info.get("proxy")).decode("utf-8", "replace"), vtt_url

def vtt_to_cues(vtt: str) -> list[dict]:
    cues = []
    for block in re.split(r"\n\n+", vtt.replace("\r\n", "\n")):
        if "-->" not in block:
            continue
        lines = block.strip().split("\n")
        tline = next((l for l in lines if "-->" in l), None)
        if not tline:
            continue
        start, end = [x.strip().split(" ")[0] for x in tline.split("-->")[:2]]
        body = "\n".join(l for l in lines if "-->" not in l and not l.strip().isdigit())
        body = re.sub(r"<[^>]+>", "", body)
        body = re.sub(r"\s+", " ", body).strip()
        if body:
            cues.append({"start": start, "end": end, "text": body})
    return cues

def sec_to_ts(s: str) -> str:
    h, m, rest = s.split(":")
    return f"{int(h):02d}:{int(m):02d}:{int(float(rest)):02d}"

def merge_cues(cues: list[dict], gap: float = 0.9, max_len: int = 220) -> list[dict]:
    def f(t):
        h, m, rest = t.split(":"); return int(h)*3600 + int(m)*60 + float(rest)
    out, cur = [], None
    for c in cues:
        if cur is None:
            cur = dict(c)
        elif f(c["start"]) - f(cur["end"]) <= gap and len(cur["text"]) + len(c["text"]) < max_len:
            cur["text"] += " " + c["text"]; cur["end"] = c["end"]
        else:
            out.append(cur); cur = dict(c)
    if cur:
        out.append(cur)
    return out

def ffmpeg(*args):
    exe = shutil.which("ffmpeg") or "ffmpeg"
    r = subprocess.run([exe, "-v", "error", "-y", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg: " + r.stderr[-400:])

def download_audio(meta: dict, outdir: Path, proxy: str | None) -> Path:
    """只用 yt-dlp 抓音轨（HLS m3u8），再压成 16k 单声道 mp3 供 ASR 使用。"""
    tmp = outdir / "audio_src.m4a"
    cmd = ["yt-dlp", "-f", "bestaudio/best", "--no-warnings", "-o", str(tmp), meta["webpage_url"]]
    if proxy:
        cmd[1:1] = ["--proxy", proxy]
    subprocess.run(cmd, check=True, capture_output=True, timeout=1800)
    mp3 = outdir / "audio.mp3"
    ffmpeg("-i", str(tmp), "-ac", "1", "-ar", "16000", "-b:a", "48k", str(mp3))
    tmp.unlink(missing_ok=True)
    return mp3

def asr_remote(mp3: Path, api: str) -> str:
    r = subprocess.run(["curl", "-sS", "-m", "600", "-X", "POST", api,
                        "-F", f"file=@{mp3};type=audio/mpeg", "-F", "language=auto", "-F", "model=sensevoice"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("ASR HTTP: " + r.stderr[:300])
    try:
        return json.loads(r.stdout).get("text", "")
    except Exception:
        raise RuntimeError("ASR bad JSON: " + r.stdout[:300])

def asr_local(mp3: Path, model_size: str = "small",
              on_progress=None, chunk_seconds: float = 300.0) -> list[dict]:
    """本地 faster-whisper 兜底（无字幕时用），CPU int8。

    **分段转写**：按 chunk_seconds 切段，每段转完回调 on_progress(0..1)。
    这样长时间转写时进度条/月全食能一直往前走，而不是卡在一个数字上。

    on_progress: 可选回调，签名 (fraction: float) -> None
    """
    from faster_whisper import WhisperModel
    import subprocess as sp
    import tempfile as tf

    model = WhisperModel(model_size, device="cpu", compute_type="int8")
    total = _probe_duration(mp3)
    if total <= 0 or total <= chunk_seconds:
        # 短片：一次转完
        segs, info = model.transcribe(str(mp3), vad_filter=True, beam_size=1, language=None)
        cues = []
        for s in segs:
            txt = (s.text or "").strip()
            if txt:
                cues.append({"start": sec_to_ts_str(s.start), "end": sec_to_ts_str(s.end), "text": txt})
        if on_progress:
            on_progress(1.0)
        return cues

    # 长片：切片转写，逐段上报进度
    tmp = Path(tf.mkdtemp(prefix="jt-asr-chunks-"))
    n_chunks = int(total // chunk_seconds) + 1
    cues = []
    for i in range(n_chunks):
        off = i * chunk_seconds
        seg_file = tmp / f"c{i}.wav"
        sp.run(["ffmpeg", "-v", "error", "-y", "-ss", str(off), "-t", str(chunk_seconds),
                "-i", str(mp3), "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(seg_file)],
               capture_output=True)
        if not seg_file.exists() or seg_file.stat().st_size < 1024:
            continue
        segs, _ = model.transcribe(str(seg_file), vad_filter=True, beam_size=1, language=None)
        for s in segs:
            txt = (s.text or "").strip()
            if txt:
                # 时间轴加上本段的偏移
                cues.append({"start": sec_to_ts_str(s.start + off),
                             "end": sec_to_ts_str(s.end + off), "text": txt})
        seg_file.unlink(missing_ok=True)
        if on_progress:
            on_progress(min(1.0, (i + 1) / n_chunks))
    return cues


def _probe_duration(path: Path) -> float:
    """用 ffmpeg 读时长（本机常常没有 ffprobe）。"""
    import subprocess as sp
    import re as _re
    try:
        r = sp.run(["ffmpeg", "-i", str(path)], capture_output=True, text=True)
        m = _re.search(r"Duration: (\d{2}):(\d{2}):(\d{2})\.(\d{2})", r.stderr or "")
        if m:
            h, mi, se, cs = m.groups()
            return int(h)*3600 + int(mi)*60 + int(se) + int(cs)/100.0
    except Exception:
        pass
    return 0.0

def chunk_and_asr(mp3: Path, outdir: Path, api: str) -> list[dict]:
    cues, idx = [], 0
    # 20 分钟切片，避免单请求过长
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                "-of", "csv=p=0", str(mp3)], capture_output=True, text=True).stdout or 0)
    step = 1200
    t = 0.0
    while t < max(dur, 1):
        seg = outdir / f"seg_{idx:02d}.mp3"
        ffmpeg("-ss", str(t), "-t", str(step), "-i", str(mp3), "-c", "copy", str(seg))
        text = asr_remote(seg, api).strip()
        if text:
            cues.append({"start": sec_to_ts_str(t), "end": sec_to_ts_str(min(t + step, dur)), "text": text})
        seg.unlink(missing_ok=True)
        t += step; idx += 1
    return cues

def sec_to_ts_str(s: float) -> str:
    return f"{int(s//3600):02d}:{int((s%3600)//60):02d}:{int(s%60):02d}"

def write_outputs(outdir: Path, cues: list[dict], source: str, meta: dict, vtt_url: str | None):
    plain = " ".join(c["text"] for c in cues)
    (outdir / "transcript.txt").write_text(plain + "\n", encoding="utf-8")
    timed = "\n\n".join(f"[{c['start']} → {c['end']}] {c['text']}" for c in cues)
    (outdir / "transcript_timed.md").write_text(timed + "\n", encoding="utf-8")
    payload = {"tweet": meta.get("webpage_url"), "title": meta.get("title") or meta.get("description"),
               "duration_s": meta.get("duration"), "source": source, "subtitle_url": vtt_url,
               "words": len(plain.split()), "cues": cues}
    (outdir / "meta.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url", nargs="+")
    ap.add_argument("--proxy", default=os.environ.get("NOTES_PROXY") or None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--asr-url", default=os.environ.get("ASR_URL") or None)
    ap.add_argument("--no-asr", action="store_true")
    ap.add_argument("--asr-model", default=os.environ.get("ASR_MODEL") or "small",
                    help="本地 faster-whisper 模型档位（tiny/base/small/medium/large-v3）")
    a = ap.parse_args()

    for url in a.url:
        run_one(url, a)

def run_one(url: str, a) -> None:
    meta = ytdlp_meta(url, a.proxy)
    outdir = Path(a.out) if (a.out and len(a.url) == 1) else Path("out") / re.sub(r"[^\w.-]+", "_", f"{meta.get('uploader_id') or 'x'}_{meta.get('id')}")
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "source.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2)[:200000], encoding="utf-8")

    master_url = find_master_m3u8(meta)
    source, vtt_url, cues = None, None, []
    if master_url:
        try:
            master = parse_master(http_get(master_url, a.proxy).decode("utf-8", "replace"))
            if master["subtitles"]:
                lang = next((s for s in master["subtitles"] if s["lang"].startswith("zh")), master["subtitles"][0])
                lang["proxy"] = a.proxy
                vtt, vtt_url = fetch_vtt(lang)
                (outdir / "captions.vtt").write_text(vtt, encoding="utf-8")
                cues = merge_cues(vtt_to_cues(vtt))
                source = f"captions:{lang['lang']}"
        except Exception as e:
            print(f"[warn] caption path failed: {e}", file=sys.stderr)

    if not cues:
        if a.no_asr:
            raise SystemExit("no captions and --no-asr set")
        mp3 = download_audio(meta, outdir, a.proxy)
        if a.asr_url:
            cues = chunk_and_asr(mp3, outdir, a.asr_url)
            source = "asr:remote " + a.asr_url
        else:
            cues = asr_local(mp3, a.asr_model)
            source = f"asr:local faster-whisper {a.asr_model}"
        mp3.unlink(missing_ok=True)

    write_outputs(outdir, cues, source, meta, vtt_url)
    print(json.dumps({"out": str(outdir), "source": source, "cues": len(cues),
                      "words": len(" ".join(c['text'] for c in cues).split())}, ensure_ascii=False))

if __name__ == "__main__":
    main()
