#!/usr/bin/env python3
"""逐平台实测：给一组真实链接，跑完整流水线并汇总到 tests/report.md。

    python3 tests/platform_test.py            # 跑默认清单
    python3 tests/platform_test.py --links suites.json
"""
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / "engine" / "jintiexia.py"

DEFAULT = {
    "x": "https://x.com/wuyi_ai/status/2128779340557279346",
    "youtube": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    "bilibili": "https://www.bilibili.com/video/BV1GJ411x7h7",
    "wechat": "",
    "xiaohongshu": "",
    "douyin": "",
    "kuaishou": "",
    "dedao": "",
    "generic": "https://sspai.com/post/100352",
}


def run_one(platform: str, url: str, timeout: int = 900) -> dict:
    t0 = time.time()
    if not url:
        return {"platform": platform, "ok": None, "error": "未提供链接", "elapsed": 0}
    r = subprocess.run([sys.executable, str(ENGINE), url, "--json"],
                       capture_output=True, text=True, timeout=timeout)
    out = ""
    for line in reversed(r.stdout.strip().splitlines()):
        if line.strip().startswith("{"):
            out = line.strip()
            break
    try:
        d = json.loads(out)
    except Exception:
        d = {"ok": False, "error": (r.stderr.strip().splitlines() or ["无输出"])[-1][:300]}
    d["platform"] = platform
    d["elapsed"] = round(time.time() - t0, 1)
    return d


def main() -> None:
    suites = DEFAULT
    if "--links" in sys.argv:
        suites = json.loads(Path(sys.argv[sys.argv.index("--links") + 1]).read_text(encoding="utf-8"))
    rows = []
    for plat, url in suites.items():
        print(f"→ {plat} …", flush=True)
        d = run_one(plat, url)
        ok = d.get("ok")
        sym = "✅" if ok else ("⏭️" if ok is None else "❌")
        print(f"  {sym} {plat} {d.get('elapsed', 0)}s {d.get('characters') or d.get('chars') or ''} "
              f"{(d.get('error') or '')[:80]}")
        rows.append(d)

    md = ["# 平台实测报告", "", f"生成时间：{time.strftime('%Y-%m-%d %H:%M')}", "",
          "| 平台 | 结果 | 耗时 | 字幕 | 字数 | 备注 |", "|---|---|---|---|---|---|"]
    for d in rows:
        ok = d.get("ok")
        sym = "✅" if ok else ("⏭️ 未测" if ok is None else "❌")
        md.append(f"| {d['platform']} | {sym} | {d.get('elapsed', 0)}s | "
                  f"{d.get('cues', 0)} | {d.get('chars', 0)} | {(d.get('error') or '')[:70]} |")
    (ROOT / "tests" / "report.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n报告：tests/report.md")


if __name__ == "__main__":
    main()
