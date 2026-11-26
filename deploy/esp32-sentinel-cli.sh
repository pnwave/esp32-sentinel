#!/usr/bin/env bash
# =====================================================================
# esp32-sentinel —— 市电哨兵维护工具（人机友好封装）
#
# 用法：
#   sudo esp32-sentinel status          查看当前状态（是否暂停/配置摘要）
#   sudo esp32-sentinel pause           暂停看守（不限时，直到 resume 或重启）
#   sudo esp32-sentinel pause 30        暂停 30 分钟后自动恢复（防忘记）
#   sudo esp32-sentinel pause 30 -r "换网线"   带原因
#   sudo esp32-sentinel resume          立即恢复看守
#   sudo esp32-sentinel log             看最近 50 行日志
#   sudo esp32-sentinel logf            实时跟踪日志（Ctrl+C 退出）
# =====================================================================
set -euo pipefail

WD=/opt/esp32-sentinel/esp32-sentinel-watchdog.py
CFG=/etc/esp32-sentinel/config.json

if [ "$(id -u)" -ne 0 ]; then
  echo "⚠️  请用 sudo 运行：sudo esp32-sentinel $*" >&2
  exit 1
fi

cmd="${1:-status}"
shift || true

case "$cmd" in
  status)
    python3 "$WD" --status --config "$CFG"
    echo
    echo "服务状态: $(systemctl is-active esp32-sentinel-watchdog 2>/dev/null) / 自启: $(systemctl is-enabled esp32-sentinel-watchdog 2>/dev/null)"
    ;;
  pause)
    minutes=0
    reason=""
    while [ $# -gt 0 ]; do
      case "$1" in
        -r|--reason) shift; reason="${1:-}"; shift ;;
        *) if [[ "$1" =~ ^[0-9]+$ ]]; then minutes="$1"; fi; shift ;;
      esac
    done
    if [ -n "$reason" ]; then
      python3 "$WD" --pause "$minutes" --reason "$reason"
    else
      python3 "$WD" --pause "$minutes"
    fi
    ;;
  resume)
    python3 "$WD" --resume
    ;;
  log)
    journalctl -u esp32-sentinel-watchdog -n 50 --no-pager
    echo "--- 业务日志 /var/log/esp32-sentinel.log ---"
    tail -n 20 /var/log/esp32-sentinel.log 2>/dev/null || true
    ;;
  logf)
    journalctl -u esp32-sentinel-watchdog -f
    ;;
  *)
    echo "用法：sudo esp32-sentinel {status|pause [分钟] [-r 原因]|resume|log|logf}" >&2
    exit 2
    ;;
esac