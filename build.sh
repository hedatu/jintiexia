#!/bin/zsh
set -eu
ROOT="$(cd "$(dirname "$0")" && pwd)"
APP="$ROOT/剪贴侠.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

# 1) 先编译 OCR 小工具（macOS Vision，本地识别，不联网）
echo "→ building OCR helper"
swiftc -O -o "$ROOT/bin/ocr" "$ROOT/bin/ocr.swift" \
  -framework Vision -framework AppKit 2>&1 | tail -10 || true

# 2) 编译主程序
echo "→ building 剪贴侠.app"
swiftc -O -o "$APP/Contents/MacOS/剪贴侠" \
  "$ROOT/app/Skin.swift" "$ROOT/app/main.swift" \
  -framework Cocoa -framework SwiftUI -framework Carbon 2>&1 | tail -30

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>剪贴侠</string>
  <key>CFBundleDisplayName</key><string>剪贴侠</string>
  <key>CFBundleIdentifier</key><string>local.jintiexia</string>
  <key>CFBundleVersion</key><string>1.0</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleExecutable</key><string>剪贴侠</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>LSUIElement</key><true/>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
PLIST

# 把项目根路径写进 app 资源，供运行期定位 engine
echo "$ROOT" > "$APP/Contents/Resources/project_root.txt"

codesign --force --deep --sign - "$APP" >/dev/null 2>&1 || true
echo "built: $APP"
