#!/bin/bash
# 一次性登录 WorkBuddy 官方 CLI（随 WorkBuddy.app 内置）。
# 用法：bash scripts/login_workbuddy_cli.sh [cli_path]
set -e
CLI="${1:-/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/cli/bin/codebuddy}"
NODE="$(ls -d "$HOME"/.workbuddy/binaries/node/versions/*/bin/node 2>/dev/null | tail -1)"
[ -z "$NODE" ] && NODE="node"
echo "==> 使用 CLI: $CLI"
echo "==> 启动后请在交互界面输入  /login  并按提示用浏览器完成授权。"
echo "==> 授权完成后输入  /exit  退出，然后运行 scripts/verify_workbuddy_cli.sh 验证。"
exec "$NODE" "$CLI"
