#!/usr/bin/env python3
"""用 plistlib 生成 LaunchAgent，避免 shell heredoc 的 <true/> 转义问题。"""
import plistlib, os, pathlib, sys

ROOT = pathlib.Path(__file__).resolve().parent
APP = ROOT / "剪贴侠.app" / "Contents" / "MacOS" / "剪贴侠"

def _launch_path() -> str:
    """给 LaunchAgent 用的 PATH。

    不能写死用户名：Intel Mac 的 brew 在 /usr/local/bin，
    Apple Silicon 在 /opt/homebrew/bin，两个都得带上。
    """
    import glob
    parts = [
        os.path.expanduser("~/.local/bin"),
        "/opt/homebrew/bin", "/opt/homebrew/sbin",
        "/usr/local/bin", "/usr/local/sbin",
        "/usr/bin", "/bin", "/usr/sbin", "/sbin",
    ]
    # 有些用户的 python3 在 pyenv / asdf 下
    for extra in glob.glob(os.path.expanduser("~/.pyenv/shims")) + \
                 glob.glob(os.path.expanduser("~/.asdf/shims")):
        parts.insert(0, extra)
    return ":".join(parts)


def main():
    la = pathlib.Path.home() / "Library/LaunchAgents"
    la.mkdir(parents=True, exist_ok=True)

    app_plist = {
        "Label": "local.jintiexia.app",
        "ProgramArguments": [str(APP)],
        "EnvironmentVariables": {
            "JINTIEXIA_ROOT": str(ROOT),
            "PATH": "/usr/local/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        },
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(ROOT / "launchd.out.log"),
        "StandardErrorPath": str(ROOT / "launchd.err.log"),
        "ProcessType": "Interactive",
    }
    sync_plist = {
        "Label": "local.jintiexia.sync",
        "ProgramArguments": ["/usr/bin/python3", str(ROOT / "engine" / "sync_icloud.py"), "--watch"],
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(ROOT / "sync.out.log"),
        "StandardErrorPath": str(ROOT / "sync.err.log"),
    }
    queue_plist = {
        "Label": "local.jintiexia.queue",
        "ProgramArguments": ["/usr/bin/python3", str(ROOT / "engine" / "queue_runner.py"), "--serve"],
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(ROOT / "queue.out.log"),
        "StandardErrorPath": str(ROOT / "queue.err.log"),
    }
    # 每天 03:30 清理旧账（queue/日志/临时目录/去重库），跑完自己退出
    hk_plist = {
        "Label": "local.jintiexia.housekeeping",
        "ProgramArguments": ["/usr/bin/python3", str(ROOT / "engine" / "housekeeping.py")],
        "StartCalendarInterval": {"Hour": 3, "Minute": 30},
        "StandardOutPath": str(ROOT / "housekeeping.out.log"),
        "StandardErrorPath": str(ROOT / "housekeeping.err.log"),
    }
    for name, data in [("local.jintiexia.app.plist", app_plist),
                       ("local.jintiexia.sync.plist", sync_plist),
                       ("local.jintiexia.queue.plist", queue_plist),
                       ("local.jintiexia.housekeeping.plist", hk_plist)]:
        p = la / name
        with open(p, "wb") as f:
            plistlib.dump(data, f)
        print("wrote", p)

if __name__ == "__main__":
    main()
