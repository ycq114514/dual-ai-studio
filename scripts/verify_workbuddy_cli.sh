#!/bin/bash
# 验证 WorkBuddy CLI 是否已登录并能无头回答（真实调用，消耗极少量额度）。
CLI="${1:-/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/cli/bin/codebuddy}"
NODE="$(ls -d "$HOME"/.workbuddy/binaries/node/versions/*/bin/node 2>/dev/null | tail -1)"
[ -z "$NODE" ] && NODE="node"
echo "==> 真实调用测试（只要求回复 OK）"
"$NODE" "$CLI" -p --output-format json --max-turns 1 "只回复两个字符：OK。不要使用任何工具。"
echo
echo "==> 若上面出现 Authentication required，请先执行 scripts/login_workbuddy_cli.sh"
