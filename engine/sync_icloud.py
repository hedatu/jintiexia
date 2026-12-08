#!/usr/bin/env python3
"""手机→电脑 同步。两条路径都支持：

A. 同一 Wi-Fi：手机快捷指令 POST 到 http://<mac-ip>:8765/ingest
B. 不在同一网络：手机写入 iCloud Drive 的投递箱，Mac 端守护进程轮询搬运

用法：
    python3 sync_icloud.py --once      # 扫一遍投递箱
    python3 sync_icloud.py --watch     # 常驻，每 20s 扫一次
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / "engine" / "jintiexia.py"

# iCloud Drive 投递箱：手机 Shortcuts 把 "文本/链接" 存成 .txt 或 .json 到这里
INBOX_CANDIDATES = [
    Path.home() / "Library/Mobile Documents/com~apple~CloudDocs/剪贴侠-Inbox",
]


def inbox() -> Path | None:
    for p in INBOX_CANDIDATES:
        if p.exists():
            return p
    return None


def moved_dir() -> Path:
    p = Path.home() / "Library/Mobile Documents/com~apple~CloudDocs/剪贴侠-Done"
    p.mkdir(parents=True, exist_ok=True)
    return p


def handle(path: Path) -> dict:
    raw = path.read_text(encoding="utf-8", errors="replace").strip()
    payload = raw
    if raw.startswith("{") and raw.endswith("}"):
        try:
            payload = (json.loads(raw).get("text") or raw).strip()
        except Exception:
            pass
    r = subprocess.run([sys.executable, str(ENGINE), payload, "--json"],
                       capture_output=True, text=True, timeout=1800)
    out = ""
    for line in reversed(r.stdout.strip().splitlines()):
        if line.strip().startswith("{"):
            out = line.strip(); break
    try:
        return json.loads(out)
    except Exception:
        return {"ok": False, "error": (r.stderr.strip().splitlines() or ["无输出"])[-1][:200]}


def sweep() -> None:
    box = inbox()
    if not box:
        print(f"投递箱不存在，请先创建：{INBOX_CANDIDATES[0]}")
        return
    done = moved_dir()
    files = [p for p in box.iterdir() if p.suffix.lower() in (".txt", ".json", ".md") and not p.name.startswith(".")]
    if not files:
        return
    for f in sorted(files, key=lambda p: p.stat().st_mtime):
        print(f"处理 {f.name} …", flush=True)
        res = handle(f)
        if res.get("ok"):
            f.unlink(missing_ok=True)
            (done / f"{f.stem}.done.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
            print("  ✅", res.get("path"))
        else:
            bad = done / f"{f.stem}.failed.json"
            bad.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
            print("  ❌", res.get("error"))
            # 改名避免死循环重试
            f.rename(box / f"{f.stem}.failed{f.suffix}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--watch", action="store_true")
    ap.add_argument("--interval", type=int, default=20)
    a = ap.parse_args()
    if a.watch:
        print("监听投递箱中…")
        while True:
            try:
                sweep()
            except Exception as e:
                print("err", e)
            time.sleep(a.interval)
    else:
        sweep()


if __name__ == "__main__":
    main()
