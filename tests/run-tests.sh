#!/bin/bash
# ==================================================================
# 市电哨兵 · 沙盒测试驱动（T1~T6）
# 全程 dry_run=true，不会真关机。
# 用法：
#   手动测试：先跑 T1 基线，然后按提示操作硬件，观察日志。
#   日志：tail -f /var/log/esp32-sentinel.log
# ==================================================================
LOG=/var/log/esp32-sentinel.log
CFG=/etc/esp32-sentinel/config.json

step() { echo -e "\n========== $* =========="; }

step "确认服务在跑"
systemctl status esp32-sentinel-watchdog --no-pager | head -5

step "T1 正常基线：信标在线"
echo "保持所有设备通电，等待 35s，日志应出现：NOMINAL: 信标在线"
echo "  tail -f $LOG"
sleep 35
tail -n 3 "$LOG"

step "T2 哨兵故障模拟：拔掉 ESP32 电源（路由器保持通电）"
echo "现在请拔掉 ESP32 电源。"
echo "预期（90s 后）：'外网仍通 → 判为哨兵侧故障' + 告警，不关机。"
echo "等待 110s ..."
sleep 110
tail -n 5 "$LOG"

step "T3 核心验收：模拟市电断（同时拔 ESP32 + 路由器电源）"
echo "确认 T2 已恢复 ESP32 电源并回到 NOMINAL 后："
echo "请同时拔掉 ESP32 电源 和 路由器电源。"
echo "预期（90s + 30s 后）：'双条件满足，本应执行 poweroff'（沙盒）。"
echo "等待 140s ..."
sleep 140
tail -n 8 "$LOG"

step "T4 只断外网：恢复 ESP32，只拔路由器 WAN/电源"
echo "预期：ESP32 仍亮 → 全程 NOMINAL，不触发第 2 级。"
echo "恢复路由器电源后，确认日志回到 NOMINAL。"

echo -e "\n========== 测试完成 =========="
echo "若 T2/T3 行为符合预期，可启用真关机："
echo "  1. 编辑 $CFG 把 \"dry_run\" 改为 false"
echo "  2. sudo systemctl restart esp32-sentinel-watchdog"
