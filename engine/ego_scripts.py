#!/usr/bin/env python3
"""Ego 浏览器脚本加载器。

把内嵌在 Python 字符串里的 JS 抽到 scripts/*.js，好处：
    · 脚本可以单独用 `ego-browser nodejs < scripts/xxx.js` 调试
    · Python 代码只关心「传什么参数、拿什么结果」，不关心 JS 怎么写
    · 改脚本不用动 Python，也不影响别的平台

用法：
    from ego_scripts import run_script
    result = run_script("douyin_video", {"URL": url}, out_json=tmpfile)
"""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
EGO_CANDIDATES = [
    Path.home() / ".local/bin/ego-browser",
    "/usr/local/bin/ego-browser",
    "/opt/homebrew/bin/ego-browser",
]


def ego_bin() -> str | None:
    for p in EGO_CANDIDATES:
        if p.exists():
            return str(p)
    import shutil
    return shutil.which("ego-browser")


def load_script(name: str) -> str:
    """读 scripts/<name>.js，找不到抛错。"""
    p = SCRIPTS_DIR / f"{name}.js"
    if not p.exists():
        raise FileNotFoundError(f"找不到脚本 scripts/{name}.js")
    return p.read_text(encoding="utf-8")


def render_script(name: str, vars: dict) -> str:
    """把 %KEY% 占位符替换掉。

    vars 的值会被 JSON 编码（字符串会自动加引号），所以 JS 里写 %URL% 不用自己加引号。
    """
    text = load_script(name)
    for k, v in vars.items():
        text = text.replace(f"%{k}%", json.dumps(v) if isinstance(v, str) else str(v))
    return text


def run_script(name: str, vars: dict, *, timeout: int = 180,
               want_json: bool = True) -> dict | str:
    """用 Ego 跑一个脚本，返回它写出来的 JSON（或 stdout 文本）。

    脚本约定：
        · 通过 %OUT% 拿到输出路径（自动注入）
        · 把结果 JSON 写到那个路径
    """
    exe = ego_bin()
    if not exe:
        return {} if want_json else ""

    out = Path(tempfile.mkdtemp(prefix=f"jintiexia-{name}-")) / "r.json"
    script = render_script(name, {**vars, "OUT": str(out)})

    try:
        r = subprocess.run([exe, "nodejs"], input=script, capture_output=True,
                           text=True, timeout=timeout)
    except Exception:
        return {} if want_json else ""

    if want_json:
        if not out.exists():
            return {}
        try:
            return json.loads(out.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return r.stdout or ""


if __name__ == "__main__":
    import sys
    # 调试用：python3 engine/ego_scripts.py <name> [k=v ...]
    if len(sys.argv) < 2:
        print("用法: python3 ego_scripts.py <script> [KEY=value ...]")
        sys.exit(1)
    name = sys.argv[1]
    vars = dict(a.split("=", 1) for a in sys.argv[2:] if "=" in a)
    print(json.dumps(run_script(name, vars), ensure_ascii=False)[:2000])
