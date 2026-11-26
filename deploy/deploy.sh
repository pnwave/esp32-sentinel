#!/bin/bash
# ==================================================================
# 市电哨兵 · 服务器侧一键部署脚本（幂等，可重复执行）
#
# 用法：
#   cd 市电哨兵/deploy
#   sudo bash deploy.sh
#
# 前置：先按《部署手册_新机器部署.md》完成
#   1) ESP32 已烧录并在广播 ESP-SENTINEL
#   2) 副网卡已手工建好 esp32-beacon 连接并验证四要素
# 本脚本负责：装文件 → 装服务 → 装维护工具 → 启用自启（保持 dry_run 沙盒）
# ==================================================================
set -euo pipefail
cd "$(dirname "$0")"
DEPLOY_DIR=$(pwd)
PROJ_DIR=$(dirname "$DEPLOY_DIR")

CONF_DIR=/etc/esp32-sentinel
CONF=$CONF_DIR/config.json
BIN_DIR=/opt/esp32-sentinel
SCRIPT=$BIN_DIR/esp32-sentinel-watchdog.py
PRESTART=$BIN_DIR/esp32-sentinel-prestart.sh
SVC_NAME=esp32-sentinel-watchdog.service
SVC=/etc/systemd/system/$SVC_NAME
CLI=/usr/local/bin/esp32-sentinel
LOG=/var/log/esp32-sentinel.log

# 源码位置（注意：主程序在 ../server/，不在 deploy/）
SRC_WD=$PROJ_DIR/server/esp32-sentinel-watchdog.py
SRC_PRESTART=$DEPLOY_DIR/esp32-sentinel-prestart.sh
SRC_SVC=$DEPLOY_DIR/esp32-sentinel-watchdog.service
SRC_CLI=$DEPLOY_DIR/esp32-sentinel-cli.sh
SRC_CONF=$DEPLOY_DIR/config.json

say()  { echo -e "\n==> $*"; }
warn() { echo "⚠️  $*"; }
die()  { echo "❌ $*" >&2; exit 1; }

# ---------- 0. 权限 ----------
say "检查权限"
[ "$(id -u)" = "0" ] || die "请用 sudo 运行：sudo bash deploy.sh"

# ---------- 1. 依赖 ----------
say "检查依赖"
MISSING=""
for c in python3 ping ip iw; do
  command -v "$c" >/dev/null 2>&1 || MISSING="$MISSING $c"
done
if [ -n "$MISSING" ]; then
  die "缺少依赖：$MISSING
  Ubuntu/Debian: sudo apt install -y python3 iproute2 iputils-ping iw network-manager"
fi
echo "依赖齐全：python3 / ping / ip / iw"

# ---------- 2. 源文件存在性 ----------
say "检查源文件"
for f in "$SRC_WD" "$SRC_PRESTART" "$SRC_SVC" "$SRC_CLI" "$SRC_CONF"; do
  [ -f "$f" ] || die "源文件缺失：$f"
done
echo "源文件齐全"

# ---------- 3. 选配置（支持 config.local.json 覆盖）----------
say "确定配置来源"
if [ -f "$DEPLOY_DIR/config.local.json" ]; then
  SRC_CONF=$DEPLOY_DIR/config.local.json
  echo "使用本机定制配置：config.local.json"
else
  echo "使用默认模板 config.json（记得改 beacon_iface / ext_iface）"
fi

# ---------- 4. 校验配置必填项 ----------
say "校验配置"
python3 - "$SRC_CONF" <<'PYCHK' || die "配置校验失败"
import json, sys, os
p = sys.argv[1]
try:
    c = json.load(open(p))
except Exception as e:
    print(f"配置文件无法解析：{e}")
    sys.exit(1)

errs = []
bi = c.get("beacon_iface", "")
ei = c.get("ext_iface", "")
if not bi:
    errs.append("beacon_iface 未填（副无线网卡名，如 wlan1）")
elif not os.path.isdir(f"/sys/class/net/{bi}"):
    errs.append(f"beacon_iface={bi} 在本机不存在（ip link 查实际网卡名）")
if not ei:
    errs.append("ext_iface 未填（主网卡名，如 eth0；载波保护需要）")
elif not os.path.isdir(f"/sys/class/net/{ei}"):
    errs.append(f"ext_iface={ei} 在本机不存在")

if c.get("dry_run") is False:
    print("ℹ️  当前 dry_run=false（真关机模式）")

if errs:
    for e in errs:
        print("  ✗ " + e)
    sys.exit(1)
print(f"  ✓ beacon_iface={bi}  ext_iface={ei}  "
      f"dry_run={c.get('dry_run')}  grace={c.get('boot_grace_seconds')}s")
PYCHK

# ---------- 5. 副网卡关联状态提示 ----------
say "检查副网卡关联状态"
BEACON_IFACE=$(python3 -c "import json;print(json.load(open('$SRC_CONF')).get('beacon_iface',''))")
ADDR=$(ip -4 -br addr show "$BEACON_IFACE" 2>/dev/null | awk '{print $3}')
if [ -n "$ADDR" ]; then
  echo "副网卡 $BEACON_IFACE 已就绪：$ADDR"
else
  warn "副网卡 $BEACON_IFACE 还没有 IP。若尚未建连接，请先执行："
  echo "     sudo nmcli connection up esp32-beacon"
fi

# ---------- 6. 安装文件 ----------
say "安装文件"
mkdir -p "$CONF_DIR" "$BIN_DIR" /var/log /run/esp32-sentinel

install -m 755 "$SRC_WD"       "$SCRIPT"
install -m 755 "$SRC_PRESTART" "$PRESTART"
install -m 755 "$SRC_CLI"      "$CLI"
install -m 644 "$SRC_SVC"      "$SVC"
echo "已安装：$SCRIPT / $PRESTART / $CLI / $SVC"

if [ ! -f "$CONF" ]; then
  install -m 644 "$SRC_CONF" "$CONF"
  echo "配置已写入 $CONF"
else
  echo "配置已存在，保留现有 $CONF"
  echo "  （如需更新：sudo diff $CONF $SRC_CONF，确认后手工替换）"
fi

# ---------- 7. 外网连通性 ----------
say "检查外网连通性"
EXT_TARGET=$(python3 -c "import json;print(json.load(open('$CONF')).get('ext_target','223.5.5.5'))")
if ping -c 2 -W 2 "$EXT_TARGET" >/dev/null 2>&1; then
  echo "外网 OK（$EXT_TARGET 可达）"
else
  warn "外网暂不通（$EXT_TARGET 不可达），部署继续；请确认主链路正常后再启用服务"
fi

# ---------- 8. 沙盒自检 ----------
say "沙盒自检（--once --dry-run，只跑一轮不关机）"
if timeout 90 python3 "$SCRIPT" --once --dry-run --config "$CONF"; then
  echo "自检通过"
else
  warn "自检未通过或超时（副网卡未关联时属正常）；服务仍会安装，请稍后复查"
fi

# ---------- 9. 网络等待服务 ----------
say "确保开机等网络先就绪"
systemctl enable --now NetworkManager-wait-online.service 2>/dev/null \
  && echo "NetworkManager-wait-online: enabled" \
  || warn "启用 NetworkManager-wait-online 失败（Debian 系可能需 systemd-networkd-wait-online）"

# ---------- 10. 启用服务 ----------
say "安装并启动 systemd 服务"
systemctl daemon-reload
systemctl enable "$SVC_NAME" >/dev/null 2>&1
systemctl restart "$SVC_NAME"
sleep 5

ACTIVE=$(systemctl is-active "$SVC_NAME" 2>/dev/null || true)
ENABLED=$(systemctl is-enabled "$SVC_NAME" 2>/dev/null || true)
echo "服务状态：active=$ACTIVE  enabled=$ENABLED"

if [ "$ACTIVE" != "active" ]; then
  warn "服务未正常启动，最近日志："
  journalctl -u "$SVC_NAME" -n 20 --no-pager 2>/dev/null || true
fi

# ---------- 11. 汇总 ----------
DRY=$(python3 -c "import json;print(json.load(open('$CONF')).get('dry_run'))")
cat <<EOF

====================================================
部署完成。当前模式：dry_run=$DRY
$( [ "$DRY" = "True" ] && echo "  沙盒模式：到关机点只打日志，不会真关机（安全）" || echo "  ⚠️  真实关机模式：条件满足会真的关机！" )

日常命令：
  sudo esp32-sentinel status      查看状态
  sudo esp32-sentinel pause 30    维护前暂停 30 分钟
  sudo esp32-sentinel resume      恢复看守
  sudo esp32-sentinel log         看日志

验证顺序（详见 docs/部署手册_新机器部署.md 第六节）：
  T1 稳态    —— 双链路 ping 0% 丢包
  T2 拔ESP32 —— 只告警不关机
  T3 双断3分钟 —— 打出 [DRY-RUN] poweroff
  T4 载波保护 —— 网线连着时不关机
  T5 维护暂停 —— pause 后不关机

T1~T4 全过后才可启用真关机：
  sudo sed -i 's/"dry_run": true/"dry_run": false/' $CONF
  sudo systemctl restart $SVC_NAME
====================================================
EOF