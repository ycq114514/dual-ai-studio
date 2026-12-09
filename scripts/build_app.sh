#!/bin/bash
# 打包 Dual AI Studio 为当前 Mac 架构的原生 .app
#
# 用法：bash scripts/build_app.sh
# 产物：dist/Dual AI Studio.app
#
# 说明：
#   * 使用 PyInstaller（onedir + windowed）
#   * 提供本地临时签名，未做公证：首次打开需「右键 → 打开」，或在
#     系统设置 → 隐私与安全性 中允许。本脚本不会关闭 Gatekeeper。
set -e
cd "$(dirname "$0")/.."

PY="${DUAL_AI_BUILD_PYTHON:-.venv/bin/python}"
if [ ! -x "$PY" ]; then
  echo "请先创建虚拟环境：python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"
  exit 1
fi

"$PY" -m pip install --quiet pyinstaller

# 注意：不使用 --clean。该参数会删除 PyInstaller 缓存目录，在开启批量删除保护的
# 环境里会被拦截导致打包失败；它只影响构建速度，不影响产物。
#
# 同理，PyInstaller 的 COLLECT 阶段会先删除已有的 dist/<name>。这里改为把旧构建
# 移动到 build_history/（不删除），使脚本在有批量删除保护的环境里可重复执行。
STAMP="$(date +%Y%m%d_%H%M%S)"
mkdir -p "build_history"
for OLD in "dist/Dual AI Studio.app" "dist/Dual AI Studio"; do
  if [ -e "$OLD" ]; then
    BASE="$(basename "$OLD")"
    mv "$OLD" "build_history/${BASE}_${STAMP}"
    echo "==> 旧构建已移至 build_history/${BASE}_${STAMP}"
  fi
done

VERSION="$("$PY" -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')"
echo "==> 打包 $VERSION"
"$PY" -m PyInstaller \
  --noconfirm \
  --windowed \
  --name "Dual AI Studio" \
  --osx-bundle-identifier "local.dual-ai-studio" \
  --add-data "prompts:prompts" \
  --add-data "config:config" \
  --hidden-import "PySide6.QtWidgets" \
  --hidden-import "yaml" \
  --hidden-import "playwright" \
  main.py

# 写入版本号（PyInstaller 默认 0.0.0）
PLIST="dist/Dual AI Studio.app/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $VERSION" "$PLIST"
if ! /usr/libexec/PlistBuddy -c "Set :CFBundleVersion $VERSION" "$PLIST" 2>/dev/null; then
  /usr/libexec/PlistBuddy -c "Add :CFBundleVersion string $VERSION" "$PLIST"
fi

# 修改 Info.plist 后重新做本地签名。
/usr/bin/codesign --force --sign - "dist/Dual AI Studio.app"

# 自检：提示词与配置必须被打包
for d in prompts config; do
  if [ ! -d "dist/Dual AI Studio.app/Contents/Resources/$d" ]; then
    echo "!! 缺少 $d 目录，请检查 --add-data 参数"
  fi
done

echo "==> 完成：dist/Dual AI Studio.app"
echo "==> 首次运行请右键 → 打开（未公证）"
echo "==> 如需辅助功能权限：系统设置 → 隐私与安全性 → 辅助功能 → 添加该 .app"
