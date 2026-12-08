#!/usr/bin/env python3
"""剪贴侠 任务队列：串行执行 + 进度上报 + 重试。

解决三个问题：
    1. 连点多次会并发起多个 Python 进程抢 CPU（转写是 CPU 密集的）
    2. 长任务（B站 4 分钟）没有任何进度，用户不知道卡在哪
    3. 失败后只能重新复制，没有「重试」

用法：
    python3 queue_runner.py --serve          # 常驻，监听 queue.json
    python3 queue_runner.py --add <url>      # 加一个任务
    python3 queue_runner.py --status         # 查队列状态
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
ENGINE = HERE / "jintiexia.py"
QUEUE_FILE = ROOT / "queue.json"
STATUS_FILE = ROOT / "queue_status.json"
LOCK_FILE = ROOT / ".queue.lock"

_lock = threading.Lock()


# ---------------------------------------------------------------- 队列存储

def _read() -> dict:
    if not QUEUE_FILE.exists():
        return {"pending": [], "running": None, "done": [], "failed": []}
    try:
        return json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"pending": [], "running": None, "done": [], "failed": []}


def _write(data: dict) -> None:
    tmp = QUEUE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(QUEUE_FILE)


def add(url: str, note: str = "") -> dict:
    with _lock:
        d = _read()
        # 已在队列里就不重复加
        for item in d["pending"]:
            if item.get("url") == url:
                return {"ok": True, "already_queued": True}
        if d.get("running") and d["running"].get("url") == url:
            return {"ok": True, "already_running": True}
        d["pending"].append({"url": url, "note": note, "added_at": time.time(), "attempts": 0})
        _write(d)
        return {"ok": True, "queued": True, "pending": len(d["pending"])}


def status() -> dict:
    d = _read()
    return {"pending": len(d["pending"]), "running": d.get("running"),
            "done": len(d["done"]), "failed": len(d["failed"])}


def retry_last() -> dict:
    """把最近一条失败任务放回队首。"""
    with _lock:
        d = _read()
        if not d["failed"]:
            return {"ok": False, "error": "没有失败任务"}
        item = d["failed"].pop()
        item["attempts"] = item.get("attempts", 0) + 1
        d["pending"].insert(0, item)
        _write(d)
        return {"ok": True, "retrying": item.get("url")}


# ---------------------------------------------------------------- 执行器

_current_job: dict = {"id": "", "url": ""}
_FINAL_HOLD = 30.0   # done/failed 状态保留 30 秒，别被 idle 立刻覆盖


def _set_status(phase: str, percent: int, detail: str = "", *, force: bool = False) -> None:
    """写进度供 UI 读取。

    关键：done/failed 要 retain 一段时间，否则队列 drain 完立刻写 idle，
    UI（0.8s 轮询）根本抓不到完成态，会永远卡在最后一个 running 百分比。
    """
    now = time.time()
    old = {}
    try:
        if STATUS_FILE.exists():
            old = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except Exception:
        old = {}
    # 上一个状态是 done/failed 且还在保留期内 → 不要被 idle 覆盖
    if phase == "idle" and not force:
        if old.get("phase") in ("done", "failed") and (now - float(old.get("at", 0))) < _FINAL_HOLD:
            return
    data = {"phase": phase, "percent": percent, "detail": detail,
            "job_id": _current_job.get("id", ""), "url": _current_job.get("url", ""),
            "at": now}
    try:
        STATUS_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


# engine 的 stderr 里这些关键字可以推断阶段
PHASE_HINTS = [
    ("[字幕优先]", 15, "已拿到字幕"),
    ("[字幕]", 15, "已拿到字幕"),
    ("[x] 原生字幕", 15, "已拿到字幕"),
    ("[youtube]", 15, "已拿到字幕"),
    ("[bilibili]", 20, "B站字幕/元数据"),
    ("[asr]", 75, "转写完成"),
    ("[proxy]", 5, "探测代理"),
    ("[fallback]", 40, "改用浏览器渲染"),
    ("[run]", 8, "开始抓取"),
    ("[dedupe]", 100, "命中缓存"),
]


def run_item(item: dict) -> dict:
    url = item["url"]
    _current_job["id"] = str(abs(hash(url + str(item.get("added_at", 0)))))
    _current_job["url"] = url
    _set_status("running", 5, f"准备处理 {url[:60]}")
    env = {**os.environ, "JINTIEXIA_ROOT": str(ROOT),
           "JINTIEXIA_PROGRESS": str(STATUS_FILE),
           "PATH": "/usr/local/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"}
    proc = subprocess.Popen([sys.executable, str(ENGINE), url, "--json"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, env=env)

    # 实时读 stderr 推断阶段
    last_phase = [5, "开始"]

    def pump():
        for line in proc.stderr:
            for key, pct, desc in PHASE_HINTS:
                if key in line:
                    last_phase[0] = pct
                    last_phase[1] = desc
                    _set_status("running", pct, desc)
                    break

    t = threading.Thread(target=pump, daemon=True)
    t.start()
    out, _ = proc.communicate()
    t.join(timeout=2)

    result = {}
    for line in reversed((out or "").strip().splitlines()):
        if line.strip().startswith("{"):
            try:
                result = json.loads(line)
                break
            except Exception:
                continue
    if not result:
        result = {"ok": False, "error": "引擎无输出"}
    return result


def drain() -> None:
    """把队列跑空（串行）。"""
    while True:
        with _lock:
            d = _read()
            if not d["pending"]:
                _write({**d, "running": None})
                _set_status("idle", 0, "")
                return
            item = d["pending"].pop(0)
            d["running"] = item
            _write(d)

        _set_status("running", 5, f"处理中 {item['url'][:60]}")
        t0 = time.time()
        try:
            res = run_item(item)
        except Exception as e:
            res = {"ok": False, "error": str(e)}

        with _lock:
            d = _read()
            d["running"] = None
            entry = {"url": item["url"], "at": time.time(),
                     "elapsed": round(time.time() - t0, 1), **res}
            if res.get("ok"):
                d["done"].append(entry)
                _set_status("done", 100, entry.get("path") or "", force=True)
            else:
                d["failed"].append(entry)
                _set_status("failed", 0, res.get("error") or "", force=True)
            # 只保留最近 100 条
            d["done"] = d["done"][-100:]
            d["failed"] = d["failed"][-100:]
            _write(d)


def watch() -> None:
    """常驻：队列有东西就跑。"""
    while True:
        try:
            drain()
        except Exception as e:
            print(f"queue err: {e}", file=sys.stderr)
        time.sleep(1.0)


def main() -> None:
    args = sys.argv[1:]
    if not args or args[0] == "--status":
        print(json.dumps(status(), ensure_ascii=False, indent=2))
        if STATUS_FILE.exists():
            print("进度:", STATUS_FILE.read_text(encoding="utf-8"))
    elif args[0] == "--add" and len(args) > 1:
        print(json.dumps(add(args[1]), ensure_ascii=False))
    elif args[0] == "--retry":
        print(json.dumps(retry_last(), ensure_ascii=False))
    elif args[0] == "--drain":
        drain()
        print(json.dumps(status(), ensure_ascii=False))
    elif args[0] == "--serve":
        watch()


if __name__ == "__main__":
    main()
