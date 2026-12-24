#!/usr/bin/env python3
"""本地 SQLite 去重库。

解决的问题：同一条链接被反复复制 → 反复抓取 → 反复调 DeepSeek → 反复写同名笔记。
现在：URL 归一化后哈希，命中就直接复用上次结果（不重新抓、不重新总结、不新写笔记）。

表结构：
    items(url_key, url, platform, title, note_path, status, chars, cues,
          subtitle_src, model, attempts, created_at, updated_at)
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import threading
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

DB_PATH = Path(__file__).resolve().parent.parent / "jintiexia.db"

# 这些 query 参数只是分享来源标记，不影响内容，归一化时丢掉
TRACKING_PARAMS = {
    "a", "s", "t", "ref", "ref_src", "ref_url", "share", "share_from", "share_source",
    "previous_page", "previous_page_id", "app_code_link", "utm_source", "utm_medium",
    "utm_campaign", "utm_content", "utm_term", "from", "from_aid", "from_ssr",
    "schema_type", "share_version", "ts", "u_code", "did", "iid", "with_sec_did",
    "video_share_track_ver", "titleType", "share_sign", "share_track_info",
    "ug_share_id", "activity_info", "share_extra_params", "region", "mid",
    "xsec_source", "spm", "scene", "channel",
    # B站分享链接常见的一堆追踪参数
    "buvid", "from_spmid", "spmid", "vd_source", "seid", "share_source",
    "share_medium", "share_plat", "share_session_id", "share_tag", "bbid",
    "is_story_h5", "plat_id", "unique_k", "csource", "from_source",
    "spmid_str", "up_id", "share_from", "bili_search", "from_spm_id",
    "timestamp", "ts", "trackid", "track_id",
}

_lock = threading.Lock()


def normalize(url: str) -> str:
    """URL 归一化：去 tracking 参数、去末尾斜杠、小写 host。

    目标：`https://x.com/u/status/123?a=1&s=20` 与 `https://x.com/u/status/123`
    视为同一条。
    """
    if not url or not url.startswith("http"):
        return url or ""
    try:
        p = urlsplit(url.strip())
        raw_q = parse_qsl(p.query, keep_blank_values=False)
        # 小红书必须有 xsec_token 才能打开，所以它要从"保留"名单里排除出来
        keep_always = {"xsec_token"} if "xiaohongshu" in p.netloc else set()
        q = [(k, v) for k, v in raw_q
             if k in keep_always or (k not in TRACKING_PARAMS
                                     and k.lower() not in TRACKING_PARAMS)]
        path = p.path.rstrip("/") or "/"
        return urlunsplit((p.scheme or "https", p.netloc.lower(), path, urlencode(q), ""))
    except Exception:
        return url.strip()


def key_for(url: str) -> str:
    return hashlib.sha256(normalize(url).encode("utf-8")).hexdigest()[:32]


def _conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(DB_PATH), timeout=10)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("""CREATE TABLE IF NOT EXISTS items (
        url_key TEXT PRIMARY KEY,
        url TEXT NOT NULL,
        platform TEXT,
        title TEXT,
        note_path TEXT,
        status TEXT,              -- ok / failed
        chars INTEGER DEFAULT 0,
        cues INTEGER DEFAULT 0,
        subtitle_src TEXT,
        model TEXT,
        attempts INTEGER DEFAULT 1,
        resolved_url TEXT,        -- 短链解析后的真实地址（b23.tv → bilibili.com/video/BV...）
        created_at REAL,
        updated_at REAL
    )""")
    # 老库升级：补列
    try:
        cols = [r[1] for r in c.execute("PRAGMA table_info(items)")]
        if "resolved_url" not in cols:
            c.execute("ALTER TABLE items ADD COLUMN resolved_url TEXT")
    except Exception:
        pass
    c.execute("CREATE INDEX IF NOT EXISTS idx_status ON items(status)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_path ON items(note_path)")
    return c


def lookup(url: str) -> dict | None:
    """查是否处理过。会同时比对「原 URL」和「解析后的真实 URL」。

    这样 b23.tv/xxx（短链）和 bilibili.com/video/BVxxx（完整链接）
    只要指向同一内容，就算同一条 —— 之前它们会各存一份。
    """
    k = key_for(url)
    norm = normalize(url)
    with _lock:
        c = _conn()
        try:
            c.row_factory = sqlite3.Row
            row = c.execute("SELECT * FROM items WHERE url_key=?", (k,)).fetchone()
            if row:
                return dict(row)
            # 别名命中：同一内容的另一种链接形式（短链 ↔ 完整链接）
            row = c.execute(
                "SELECT * FROM items WHERE url=? OR resolved_url=?", (norm, norm)).fetchone()
            return dict(row) if row else None
        finally:
            c.close()


def is_duplicate(url: str, *, allow_failed_retry: bool = True) -> dict | None:
    """命中且状态 ok、且笔记文件还在 → 真重复，不该重跑。

    allow_failed_retry=True 时，之前 failed 的不算重复（允许再试一次）。
    """
    rec = lookup(url)
    if not rec:
        return None
    if rec.get("status") != "ok":
        return None if allow_failed_retry else rec
    path = rec.get("note_path") or ""
    if path and not Path(path).exists():
        return None      # 笔记被删了，允许重做
    return rec


def remember(url: str, *, ok: bool, platform: str = "", title: str = "",
             note_path: str = "", chars: int = 0, cues: int = 0,
             subtitle_src: str = "", model: str = "", resolved_url: str = "") -> None:
    k = key_for(url)
    now = time.time()
    with _lock:
        c = _conn()
        try:
            c.execute("""INSERT INTO items
                (url_key,url,platform,title,note_path,status,chars,cues,subtitle_src,model,
                 resolved_url,attempts,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,1,?,?)
                ON CONFLICT(url_key) DO UPDATE SET
                    url=excluded.url,
                    platform=excluded.platform,
                    title=excluded.title,
                    note_path=excluded.note_path,
                    status=excluded.status,
                    chars=excluded.chars,
                    cues=excluded.cues,
                    subtitle_src=excluded.subtitle_src,
                    model=excluded.model,
                    resolved_url=COALESCE(NULLIF(excluded.resolved_url,''), items.resolved_url),
                    attempts=items.attempts + 1,
                    updated_at=excluded.updated_at""",
                (k, normalize(url), platform, title, note_path,
                 "ok" if ok else "failed", chars, cues, subtitle_src, model,
                 normalize(resolved_url) if resolved_url else "", now, now))
            c.commit()
        finally:
            c.close()


def stats() -> dict:
    with _lock:
        c = _conn()
        try:
            total = c.execute("SELECT COUNT(*) FROM items").fetchone()[0]
            okn = c.execute("SELECT COUNT(*) FROM items WHERE status='ok'").fetchone()[0]
            bad = c.execute("SELECT COUNT(*) FROM items WHERE status='failed'").fetchone()[0]
            return {"total": total, "ok": okn, "failed": bad}
        finally:
            c.close()


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--stats":
        print(stats())
    elif len(sys.argv) > 1:
        u = sys.argv[1]
        print("normalized:", normalize(u))
        print("key:", key_for(u))
        r = lookup(u)
        print("hit:", "是 → " + str(r.get("note_path")) if r else "否")
    else:
        print(stats())
