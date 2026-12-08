#!/bin/bash
# 一键推送到 GitHub（需要先把 ~/.ssh/id_ed25519 的公钥加到 GitHub 账号）
set -e
cd "$(dirname "$0")"
USER_NAME="${1:-}"
REPO="${2:-jintiexia}"
if [ -z "$USER_NAME" ]; then
  echo "用法: ./push.sh <github用户名> [仓库名]"
  exit 1
fi
git remote remove origin 2>/dev/null || true
git remote add origin "git@github.com:$USER_NAME/$REPO.git"
echo "→ 测试 SSH 认证"
if ! ssh -o ConnectTimeout=12 -T git@github.com 2>&1 | grep -q "successfully authenticated"; then
  echo "❌ SSH 认证失败。先把公钥加到 https://github.com/settings/keys"
  cat ~/.ssh/id_ed25519.pub 2>/dev/null || ssh-keygen -y -f ~/.ssh/id_ed25519
  exit 1
fi
echo "✅ SSH 认证通过"
echo "→ 创建仓库（若不存在）"
git push -u origin main 2>&1 | tail -6
