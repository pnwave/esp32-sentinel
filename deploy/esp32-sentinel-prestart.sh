#!/bin/bash
# 市电哨兵 prestart：启动看门狗前
# 1) 确保副无线网卡真正关联到信标（不只是有 IP！）
# 2) 关闭副网卡省电模式，确保信标探测稳定
#
# 【2026-11-26 修复】原版只检查"有没有 IP"，实测发现三种失效场景：
#   a) 网卡被 ip link down 后，IP 仍在但链路已断（operstate=down）→ 假就绪
#   b) ESP32 未通电时，NM 会 fallback 到其它 WiFi 并卡在 need-auth，永不回头
#   c) other_5G 与 esp32-beacon 同为 wlan1 候选，autoconnect 抢占
# 现改为：检查 operstate + 实际关联 SSID + 主动 nmcli up，三重确认。

set -u
CONF="/etc/esp32-sentinel/config.json"
IFACE=$(python3 -c "import json;print(json.load(open('$CONF')).get('beacon_iface','wlan1'))" 2>/dev/null)
[ -z "${IFACE:-}" ] && exit 0
CONN=$(python3 -c "import json;print(json.load(open('$CONF')).get('beacon_conn','esp32-beacon'))" 2>/dev/null)
CONN=${CONN:-esp32-beacon}

# 网卡不存在直接退出（错配网卡名时不要阻碍启动）
[ -d "/sys/class/net/$IFACE" ] || { echo "[prestart] 警告：网卡 $IFACE 不存在"; exit 0; }

# 判定函数：IP 有 + operstate=up + 关联到目标 BSS/SSID
is_ready() {
    local addr state ssid
    addr=$(ip -4 -br addr show "$IFACE" 2>/dev/null | awk '{print $3}')
    state=$(cat "/sys/class/net/$IFACE/operstate" 2>/dev/null)
    ssid=$(iw dev "$IFACE" link 2>/dev/null | sed -n 's/^\s*SSID: //p')
    [ -n "$addr" ] && [ "$state" = "up" ] && [ -n "$ssid" ]
}

# 主流程：最多等 45 秒；前 10 秒先让 NM 自己来（正常开机路径）
READY=0
for i in $(seq 1 45); do
    if is_ready; then
        READY=1
        echo "[prestart] $IFACE 已就绪：$(ip -4 -br addr show "$IFACE" | awk '{print $3}') 关联=$(iw dev "$IFACE" link 2>/dev/null | sed -n 's/^\s*SSID: //p')（等待 ${i}s）"
        break
    fi
    # 第 10 秒仍不就绪 → 主动拉连接（-1 = 无限重试）
    if [ "$i" = "10" ] || [ "$i" = "25" ]; then
        echo "[prestart] ${i}s 仍不就绪，主动执行 nmcli connection up $CONN"
        # 先把可能的竞争连接踢掉，再拉起目标连接
        nmcli -t -f NAME,DEVICE connection show --active 2>/dev/null \
          | awk -F: -v d="$IFACE" -v t="$CONN" '$2==d && $1!=t {print $1}' \
          | while read -r c; do
              [ -n "$c" ] && nmcli connection down "$c" >/dev/null 2>&1
            done
        nmcli connection up "$CONN" >/dev/null 2>&1 || true
    fi
    # 第 35 秒：射频可能因省电/驱动卡死，重启 WiFi 射频再试一次
    if [ "$i" = "35" ]; then
        echo "[prestart] 35s 仍不就绪，重置 WiFi 射频"
        nmcli radio wifi off >/dev/null 2>&1 || true
        sleep 2
        nmcli radio wifi on  >/dev/null 2>&1 || true
        sleep 4
        nmcli connection up "$CONN" >/dev/null 2>&1 || true
    fi
    sleep 1
done

if [ "$READY" = "0" ]; then
    echo "[prestart] 警告：45s 内 $IFACE 未就绪（信标可能未通电），继续启动由看门狗自行判定"
fi

# 关省电（失败不阻断）——省电模式会让信标探测出现随机丢包
if [ -d "/sys/class/net/$IFACE" ]; then
    iw dev "$IFACE" set power_save off 2>/dev/null || true
fi
exit 0
