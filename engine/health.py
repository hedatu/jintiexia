#!/usr/bin/env python3
"""自检：NAS/新机器部署后先跑这个，确认依赖齐全、配置正确。

    python3 engine/health.py
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))


def check(name: str, ok: bool, detail: str = "") -> bool:
    print(f"  {'✅' if ok else '❌'} {name}" + (f"  {detail}" if detail else ""))
    return ok


def main() -> int:
    print("剪贴侠 自检\n")
    fails = 0

    # 1. 外部命令
    import common
    for tool in ("ffmpeg", "yt-dlp", "curl", "python3"):
        p = common.which(tool)
        exists = Path(p).exists() or p == "python3"
        fails += 0 if check(f"{tool}", exists, p) else 1

    # 2. Python 依赖
    for mod in ("trafilatura", "html2text"):
        try:
            __import__(mod); ok = True
        except Exception as e:
            ok = False; detail = str(e)[:60]
        fails += 0 if check(f"python: {mod}", ok, detail if not ok else "") else 1
    try:
        import faster_whisper  # noqa
        check("python: faster-whisper", True)
    except Exception:
        print("  ⚠️  faster-whisper 未装（无字幕视频无法转写）")

    # 3. 配置
    import jintiexia
    cfg = jintiexia.load_cfg()
    vault = Path(cfg["vault_dir"])
    ok = vault.exists()
    fails += 0 if check("Obsidian 库路径", ok, str(vault)) else 1
    if ok:
        inbox = vault / cfg["inbox_subdir"]
        inbox.mkdir(parents=True, exist_ok=True)
        check("Inbox 可写", inbox.exists(), str(inbox))

    key = jintiexia.ds_key(cfg)
    fails += 0 if check("DeepSeek key", bool(key), f"{len(key)} 字符") else 1

    # 4. 网络
    import urllib.error, urllib.request
    try:
        urllib.request.urlopen("https://api.deepseek.com", timeout=8)
        reachable = True
    except urllib.error.HTTPError:
        reachable = True   # 4xx/401 说明网络通，只是根路径要鉴权
    except Exception:
        reachable = False
    fails += 0 if check("DeepSeek 网络可达", reachable) else 1

    # 真正调用一次，验证 key 有效
    import subprocess as sp
    body = json.dumps({"model": cfg["deepseek_model"],
                       "messages": [{"role": "user", "content": "回复OK"}],
                       "max_tokens": 5})
    env = {**__import__("os").environ, "ALL_PROXY": "", "all_proxy": "",
           "HTTP_PROXY": "", "HTTPS_PROXY": ""}
    r = sp.run([common.which("curl"), "-sS", "-m", "20",
                "-H", f"Authorization: Bearer {key}", "-H", "Content-Type: application/json",
                "--data-binary", "@-", cfg["deepseek_base"].rstrip("/") + "/chat/completions"],
               input=body, capture_output=True, text=True, env=env)
    ok_key = '"choices"' in (r.stdout or "")
    fails += 0 if check("DeepSeek key 有效", ok_key,
                        "调用成功" if ok_key else (r.stdout or r.stderr)[:80]) else 1

    # 5. OCR
    ocr = Path(cfg.get("ocr_bin") or "")
    has_vision = ocr.exists() and ocr.read_bytes()[:4] == b"\xcf\xfa\xed\xfe"  # Mach-O
    has_tess = common.which("tesseract") not in ("", "tesseract") or Path("/usr/bin/tesseract").exists()
    check("OCR（macOS Vision）", has_vision, str(ocr) if has_vision else "无（Linux 正常）")
    if has_tess:
        check("OCR（tesseract）", True, "可用")
    else:
        print("  ➖ OCR（tesseract） 无（macOS 有 Vision 即可；Linux 镜像里已装）")
    if not has_vision and not has_tess:
        fails += 1
        print("  ⚠️  两种 OCR 都不可用：图片笔记会退化为纯视觉总结")

    print()
    if fails:
        print(f"❌ {fails} 项未通过")
        return 1
    print("✅ 全部通过，可以跑")
    return 0


if __name__ == "__main__":
    sys.exit(main())
