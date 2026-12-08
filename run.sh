#!/bin/zsh
# 命令行手动触发（不开 app）
set -eu
ROOT="$(cd "$(dirname "$0")" && pwd)"
export PATH="/usr/local/bin:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
cd "$ROOT/engine"
exec python3 jintiexia.py "$@"
