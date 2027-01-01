#!/bin/zsh
set -eu
ROOT="$(cd "$(dirname "$0")" && pwd)"
[ -x "$ROOT/剪贴侠.app/Contents/MacOS/剪贴侠" ] || { echo "先跑 ./build.sh"; exit 1; }

# 新机器第一次安装：没有 config.json 就从示例复制一份
if [ ! -f "$ROOT/engine/config.json" ]; then
  cp "$ROOT/engine/config.example.json" "$ROOT/engine/config.json"
  echo "⚠️  已从 config.example.json 生成 engine/config.json"
  echo "    请先改里面的 vault_dir 和 deepseek_key_file，再重新跑 ./install.sh"
  exit 1
fi

for L in local.jintiexia.app local.jintiexia.sync local.jintiexia.queue local.jintiexia.housekeeping; do
  launchctl unload "$HOME/Library/LaunchAgents/$L.plist" 2>/dev/null || true
done
pkill -f "剪贴侠.app/Contents/MacOS" 2>/dev/null || true
pkill -f "sync_icloud.py" 2>/dev/null || true
pkill -f "queue_runner.py --serve" 2>/dev/null || true
sleep 1

python3 "$ROOT/tools_write_plist.py"
mkdir -p "$HOME/Library/Mobile Documents/com~apple~CloudDocs/剪贴侠-Inbox"
mkdir -p "$HOME/Library/Mobile Documents/com~apple~CloudDocs/剪贴侠-Done"

launchctl load -w "$HOME/Library/LaunchAgents/local.jintiexia.app.plist"
launchctl load -w "$HOME/Library/LaunchAgents/local.jintiexia.sync.plist"
launchctl load -w "$HOME/Library/LaunchAgents/local.jintiexia.queue.plist"
launchctl load -w "$HOME/Library/LaunchAgents/local.jintiexia.housekeeping.plist"
sleep 2

if pgrep -f "剪贴侠.app/Contents/MacOS/剪贴侠" >/dev/null; then
  echo "✅ 剪贴侠 已启动（平时完全隐藏，检测到内容才闪）"
  pgrep -f "sync_icloud.py" >/dev/null && echo "✅ iCloud 投递箱守护"
  pgrep -f "queue_runner.py --serve" >/dev/null && echo "✅ 任务队列守护"
  echo "   日志: $ROOT/app.log"
else
  echo "❌ 启动失败，看 $ROOT/launchd.err.log"; exit 1
fi
