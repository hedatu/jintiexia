#!/usr/bin/env python3
"""剪贴侠 · 定期清理旧账。

清理四类会自动变大的东西，每条都有时间上限：

  1. queue.json       — done 保留 30 天，failed 保留 30 天（最多各 200 条）
  2. app.log          — 保留 30 天（按行时间戳裁掉更早的）
  3. engine.log       — 保留 30 天
  4. launchd.*.log    — 保留 7 天（这是 launchd 自己写的，只增不减）
  5. auto_last.txt    — 超过 24 小时没动就清空（避免重启后把很旧的链接当「已处理」）
  6. SQLite 去重库    — 保留 90 天（最近一次处理时间），max(2000 行)

另外删除超过 30 天的临时目录（jintiexia-xart-* / jintiexia-chrome-* 等）。

怎么跑：
  python3 engine/housekeeping.py            # 平时默认：只清理，带 --quiet 不打印细节
  python3 engine/housekeeping.py --dry-run  # 只报告，不真删
  python3 engine/housekeeping.py --json     # 给调度器/排查看的输出

平时由 launchd 每天跑一次（install.sh 注册 local.jintiexia.housekeeping，每天 03:30）。
也可以手动跑：python3 engine/housekeeping.py
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
QUEUE = ROOT / "queue.json"
APP_LOG = ROOT / "app.log"
ENGINE_LOG = ROOT / "engine.log"
LAUNCHD_LOGS = ["launchd.out.log", "launchd.err.log", "queue.out.log", "queue.err.log",
                "sync.out.log", "sync.err.log"]
AUTO_LAST = ROOT / "auto_last.txt"
DB = ROOT / "jintiexia.db"
TMP_PREFIXES = ("jintiexia-",)

# ---- 保留期（用户可改）----
QUEUE_KEEP_DAYS = 30          # queue.json 的 done/failed 记录保留天数
QUEUE_MAX_ITEMS = 200         # 每种状态最多留多少条
LOG_KEEP_DAYS = 30            # app.log / engine.log 按行时间戳
LAUNCHD_KEEP_DAYS = 7         # launchd.*.log 是纯追加，留 7 天
AUTO_LAST_MAX_AGE_HOURS = 24  # auto_last.txt 超过 24 小时没更新就清
DEDUPE_KEEP_DAYS = 90         # SQLite 去重库保留 90 天
TMP_KEEP_DAYS = 30            # 临时目录


def _now() -> float:
    return time.time()


def _days_ago(days: float) -> float:
    return _now() - days * 86400


def _fmt(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")


def _human(n: int) -> str:
    if n < 1024:
        return f"{n}B"
    if n < 1024 * 1024:
        return f"{n / 1024:.0f}K"
    return f"{n / 1024 / 1024:.1f}M"


# ---------------------------------------------------------------- 各项清理

def clean_queue(dry: bool) -> dict:
    """queue.json 的 done/failed 按时间裁。"""
    out = {"name": "queue.json", "removed": 0, "before": 0, "after": 0}
    if not QUEUE.exists():
        return out
    try:
        d = json.loads(QUEUE.read_text(encoding="utf-8"))
    except Exception:
        return out
    cut = _days_ago(QUEUE_KEEP_DAYS)
    before = sum(len(d.get(k, [])) for k in ("done", "failed"))
    for k in ("done", "failed"):
        items = d.get(k, [])
        kept = [it for it in items if (it.get("at") or 0) >= cut]
        kept = kept[-QUEUE_MAX_ITEMS:]
        d[k] = kept
    # running 若卡住超过 1 小时也清掉（进程早死了）
    r = d.get("running")
    if isinstance(r, dict) and (r.get("added_at") or 0) < _now() - 3600:
        d["running"] = None
    after = sum(len(d.get(k, [])) for k in ("done", "failed"))
    out.update(before=before, after=after, removed=before - after)
    if not dry and out["removed"]:
        try:
            tmp = QUEUE.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(QUEUE)
        except Exception as e:
            out["error"] = str(e)
    return out


# 行首时间戳：新旧两种格式都认
_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})")
_TS_OLD_RE = re.compile(r"^\[(\d{2}:\d{2}:\d{2})\]")


def _line_ts(line: str) -> float | None:
    m = _TS_RE.match(line)
    if m:
        try:
            return dt.datetime.strptime(m.group(1) + " " + m.group(2),
                                        "%Y-%m-%d %H:%M:%S").timestamp()
        except Exception:
            return None
    m = _TS_OLD_RE.match(line)
    if m:
        # 旧格式只有时分秒 → 当作「今天」的那个时间点（保守：不清理，交给时间）
        try:
            today = dt.datetime.now().replace(hour=int(m.group(1)[:2]),
                                              minute=int(m.group(1)[3:5]),
                                              second=int(m.group(1)[6:8]))
            return today.timestamp()
        except Exception:
            return None
    return None


def clean_log_by_time(path: Path, days: float, dry: bool) -> dict:
    """按行时间戳裁日志。保留没有时间戳的行（多行堆栈/续行）。"""
    out = {"name": path.name, "removed_lines": 0, "before": 0, "after": 0, "error": None}
    if not path.exists():
        return out
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    except Exception as e:
        out["error"] = str(e)
        return out
    cut = _days_ago(days)
    kept = []
    removed = 0
    for ln in lines:
        ts = _line_ts(ln)
        if ts is not None and ts < cut:
            removed += 1
            continue
        kept.append(ln)
    out.update(before=len(lines), after=len(kept), removed_lines=removed)
    if not dry and removed:
        try:
            path.write_text("".join(kept), encoding="utf-8")
        except Exception as e:
            out["error"] = str(e)
    return out


def clean_launchd_logs(dry: bool) -> list[dict]:
    """launchd 的 stdout/stderr 只增不减：按行时间戳裁掉 7 天前的。

    这些文件里每行通常带日期（剪贴侠 NSLog 的行首）；没有时间戳的行（旧格式/非 NSLog）
    保守保留，不误删。
    """
    results = []
    for name in LAUNCHD_LOGS:
        p = ROOT / name
        r = {"name": name, "cleared": False, "size": 0, "removed_lines": 0}
        if not p.exists():
            results.append(r)
            continue
        r["size"] = p.stat().st_size
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        except Exception:
            results.append(r)
            continue
        cut = _days_ago(LAUNCHD_KEEP_DAYS)
        kept, removed = [], 0
        for ln in lines:
            ts = _line_ts(ln)
            if ts is not None and ts < cut:
                removed += 1
                continue
            kept.append(ln)
        r["removed_lines"] = removed
        if removed:
            r["cleared"] = True
            if not dry:
                try:
                    p.write_text("".join(kept), encoding="utf-8")
                except Exception as e:
                    r["error"] = str(e)
        results.append(r)
    return results


def clean_auto_last(dry: bool) -> dict:
    """auto_last.txt 超过 24 小时没更新就清空：避免把很旧的链接当成「已处理」。"""
    out = {"name": "auto_last.txt", "cleared": False, "age_hours": None}
    if not AUTO_LAST.exists():
        return out
    age = (_now() - AUTO_LAST.stat().st_mtime) / 3600
    out["age_hours"] = round(age, 1)
    if age > AUTO_LAST_MAX_AGE_HOURS:
        out["cleared"] = True
        if not dry:
            try:
                AUTO_LAST.write_text("", encoding="utf-8")
            except Exception as e:
                out["error"] = str(e)
    return out


def clean_dedupe(dry: bool) -> dict:
    """SQLite 去重库保留 90 天（按 updated_at），最多 2000 行。"""
    out = {"name": "jintiexia.db", "removed": 0, "before": 0, "after": 0, "error": None}
    if not DB.exists():
        return out
    try:
        import sqlite3
        with sqlite3.connect(str(DB)) as c:
            before = c.execute("SELECT COUNT(*) FROM items").fetchone()[0]
            cut = _days_ago(DEDUPE_KEEP_DAYS)
            if not dry:
                c.execute("DELETE FROM items WHERE updated_at < ?", (cut,))
                c.execute(
                    "DELETE FROM items WHERE rowid NOT IN "
                    "(SELECT rowid FROM items ORDER BY updated_at DESC LIMIT ?)",
                    (2000,))
                c.commit()
            after = c.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        out.update(before=before, after=after, removed=before - after)
    except Exception as e:
        out["error"] = str(e)
    return out


def clean_tmp(dry: bool) -> dict:
    """删掉超过 30 天的 jintiexia-* 临时目录（ASR 切片、浏览器配置、文章缓存）。"""
    out = {"name": "tmp", "removed": 0, "error": None}
    import tempfile
    base = Path(tempfile.gettempdir())
    cut = _days_ago(TMP_KEEP_DAYS)
    try:
        for d in base.iterdir():
            if not d.is_dir():
                continue
            if not d.name.startswith(TMP_PREFIXES):
                continue
            try:
                if d.stat().st_mtime < cut:
                    if not dry:
                        shutil.rmtree(d, ignore_errors=True)
                    out["removed"] += 1
            except Exception:
                continue
    except Exception as e:
        out["error"] = str(e)
    return out


# ---------------------------------------------------------------- 汇总入口

def main() -> int:
    ap = argparse.ArgumentParser(description="剪贴侠定期清理旧账")
    ap.add_argument("--dry-run", action="store_true", help="只报告，不删")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()
    dry = args.dry_run

    results = {
        "queue": clean_queue(dry),
        "app_log": clean_log_by_time(APP_LOG, LOG_KEEP_DAYS, dry),
        "engine_log": clean_log_by_time(ENGINE_LOG, LOG_KEEP_DAYS, dry),
        "launchd": clean_launchd_logs(dry),
        "auto_last": clean_auto_last(dry),
        "dedupe": clean_dedupe(dry),
        "tmp": clean_tmp(dry),
        "at": _now(),
    }

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=1))
        return 0

    # 记一行到 housekeeping.out.log，方便回溯哪天清了多少
    try:
        hklog = ROOT / "housekeeping.out.log"
        summary = (f"{dt.datetime.now():%Y-%m-%d %H:%M} | queue {results['queue']['before']}→{results['queue']['after']}"
                   f" | app.log -{results['app_log']['removed_lines']}行"
                   f" | engine.log -{results['engine_log']['removed_lines']}行"
                   f" | launchd -{sum(r['removed_lines'] for r in results['launchd'])}行"
                   f" | db {results['dedupe']['before']}→{results['dedupe']['after']}"
                   f" | tmp -{results['tmp']['removed']}\n")
        with hklog.open("a", encoding="utf-8") as fh:
            fh.write(summary)
    except Exception:
        pass

    if args.quiet:
        return 0

    tag = "（演练，未改动）" if dry else ""
    print(f"剪贴侠 · 旧账清理{tag}  {dt.datetime.now():%Y-%m-%d %H:%M}")
    q = results["queue"]
    print(f"  queue.json     {q['before']} → {q['after']} 条（删 {q['removed']}，保留 {QUEUE_KEEP_DAYS} 天）")
    for lk in ("app_log", "engine_log"):
        r = results[lk]
        if r["before"]:
            print(f"  {r['name']:<13} {r['before']} → {r['after']} 行（删 {r['removed_lines']}，保留 {LOG_KEEP_DAYS} 天）")
    la = [r for r in results["launchd"] if r["cleared"]]
    if la:
        print(f"  launchd 日志裁剪 {len(la)} 个（保留 {LAUNCHD_KEEP_DAYS} 天）："
              + ", ".join(f"{r['name']}(-{r['removed_lines']}行)" for r in la))
    al = results["auto_last"]
    if al.get("age_hours") is not None:
        print(f"  auto_last.txt  龄 {al['age_hours']}h → " + ("已清空" if al["cleared"] else "保留"))
    dd = results["dedupe"]
    if dd["before"]:
        print(f"  jintiexia.db   {dd['before']} → {dd['after']} 行（删 {dd['removed']}，保留 {DEDUPE_KEEP_DAYS} 天）")
    tmp = results["tmp"]
    if tmp["removed"]:
        print(f"  tmp           删除 {tmp['removed']} 个过期目录（>{TMP_KEEP_DAYS} 天）")
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
