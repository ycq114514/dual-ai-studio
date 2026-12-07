#!/bin/bash
# 以调试端口重启 WorkBuddy（启用其自带的 CDP 远程调试开关）
#
# 用法：bash scripts/launch_workbuddy_debug.sh [端口] [应用路径]
# 默认：端口 9333，应用 /Applications/WorkBuddy.app
#
# 说明：
#   * WorkBuddy 主进程会读取环境变量 WORKBUDDY_REMOTE_DEBUGGING_PORT，
#     自行开启 Chromium DevTools Protocol（应用自带能力，非逆向）。
#   * 必须先退出正在运行的实例（单实例锁），否则新进程会直接退出。
#   * 退出应用需要「自动化」权限；若 osascript 被拒（-10004），请手动 Cmd+Q。
set -e
PORT="${1:-9333}"
APP="${2:-/Applications/WorkBuddy.app}"
NAME="$(basename "$APP" .app)"

echo "==> 退出 $NAME"
osascript -e "tell application \"$NAME\" to quit" 2>/dev/null \
  || echo "   （自动退出被拒，请手动 Cmd+Q 退出 $NAME 后重试）"
sleep 5

if pgrep -f "$APP/Contents/MacOS" >/dev/null 2>&1; then
  echo "   $NAME 仍在运行，请手动退出后再执行本脚本。"
  exit 1
fi

echo "==> 以 CDP 端口 $PORT 启动"
WORKBUDDY_REMOTE_DEBUGGING_PORT="$PORT" open -a "$APP" --args \
  "--remote-debugging-port=$PORT" \
  "--remote-allow-origins=http://127.0.0.1:$PORT"

sleep 8
echo "==> 探测 CDP"
if curl -s -m 5 "http://127.0.0.1:$PORT/json/version" | head -c 200; then
  echo
  echo "==> CDP 已就绪。可运行：.venv/bin/python scripts/probe_workbuddy_cdp.py $PORT"
else
  echo "==> 未检测到 CDP。请确认环境变量生效（可在应用日志中搜索 'CDP remote debugging enabled'）"
fi
