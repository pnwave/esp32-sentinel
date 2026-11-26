# 快速复刻清单（CHECKLIST）

> 目标：照着这份清单，30 分钟内在另一台机器上完成部署。
> 每一步都有「怎么验证」，不验证不算通过。
> 勾选完最后一节，整套系统就具备真实保命能力。

---

## 使用说明

- 每一项前面有 `[ ]`，做完打 `[x]`
- **验证不通过不许往下走**——跳过一步，后面全是白做
- 遇到报错先翻《部署手册_新机器部署.md》第十一节「排错速查」
- 全程预计：硬件 10 分钟 + 软件 20 分钟 + 验证 20 分钟

---

## 阶段 0：硬件准备（10 分钟）

### [ ] 0.1 准备设备

| 物品 | 要求 | 已备 |
|------|------|------|
| ESP32 开发板 | 带 WiFi 的 ESP32/ESP32-S3 | [ ] |
| USB 数据线 + 手机充电器 | 5V/1A 以上 | [ ] |
| 额外无线网卡 | 台式机需加装，笔记本自带 | [ ] |
| 网线 | 服务器到路由器 | [ ] |

### [ ] 0.2 接线（严格按此，接错会失效）

```
市电插座 ──┬── 手机充电器 ── ESP32        ← 必须插市电！
           └── 路由器 / 光猫              ← 必须不接 UPS！

UPS ──────── 服务器                        ← 只这根接 UPS
```

### [ ] 0.3 三条红线自查

- [ ] ESP32 的充电器**没有**插在 UPS 上
- [ ] 路由器/光猫**没有**接 UPS
- [ ] 服务器网线**直连**路由器（或同一路电的交换机）

> ❌ 任何一条违反，整套方案失效。不是"效果差一点"，是**完全不工作**。

---

## 阶段 1：ESP32 烧录（5 分钟）

### [ ] 1.1 装工具链

```bash
curl -fsSL https://raw.githubusercontent.com/arduino/arduino-cli/master/install.sh | sh
export PATH=$PATH:$HOME/bin
arduino-cli config init
arduino-cli config add board_manager.additional_urls \
  https://espressif.github.io/arduino-esp32/package_esp32_index.json
arduino-cli core update-index
arduino-cli core install esp32:esp32
```

**验证**：`arduino-cli version` 有输出

### [ ] 1.2 确认端口（**极其重要**）

```bash
arduino-cli board list
```

**验证**：能看到你的 ESP32 和对应端口（如 `/dev/ttyUSB0`）

> ⚠️ **一定要确认端口对！** 刷错会覆盖别的设备固件。
> 如果有多个串口设备，拔掉一个再看列表少哪个，就能确定对应关系。
> 有些设备（比如状态灯板 `/dev/ttyACM0`）**绝不能碰**。

### [ ] 1.3 编译

```bash
cd 市电哨兵/firmware
arduino-cli compile --fqbn esp32:esp32:esp32s3 .
```

**验证**：最后显示 `Sketch uses xxx bytes` 且无 error

> 板型按实际改：ESP32 用 `esp32:esp32:esp32`，S3 用 `esp32:esp32:esp32s3`

### [ ] 1.4 烧录

```bash
arduino-cli upload -p /dev/ttyUSB0 --fqbn esp32:esp32:esp32s3 .
```

**验证**：显示 `Hash of data verified.`

### [ ] 1.5 串口验证（**必做**）

```bash
python3 -m serial.tools.miniterm /dev/ttyUSB0 115200
# 按一下板子上的 RST 键
```

**验证**：看到这一行
```
[SENTINEL] AP up  ssid=ESP-SENTINEL ip=192.168.4.1 ch=6
```

Ctrl+] 退出。

### [ ] 1.6 手机验证热点

用手机连 WiFi，能看到开放网络 `ESP-SENTINEL`（无密码）。

**验证**：能连上，且浏览器访问 `http://192.168.4.1` 有响应（或 ping 得通）

---

## 阶段 2：服务器准备（5 分钟）

### [ ] 2.1 确认副网卡存在

```bash
iw dev
```

**验证**：列出你的无线网卡（如 `Interface wlan1`）

**记下来**：`BEACON_IFACE = ________`

### [ ] 2.2 解除 rfkill 软阻断

```bash
rfkill list
```

**如果显示 `Soft blocked: yes`**：
```bash
sudo rfkill unblock wifi
cat /var/lib/systemd/rfkill/*    # 应为 0
```

**验证**：`rfkill list` 显示 `Soft blocked: no`

> 💡 这一步必须做。被软阻断的网卡扫不到任何热点，整个方案都不工作。
> `rfkill unblock` 后 systemd 会自动持久化，重启后保持解禁。

### [ ] 2.3 装依赖

```bash
sudo apt update
sudo apt install -y python3 iproute2 iputils-ping network-manager iw
```

**验证**：
```bash
for c in python3 ping ip iw; do command -v $c >/dev/null && echo "$c ✓"; done
```

### [ ] 2.4 确认主链路

```bash
ip route | grep default
ip -4 -br addr show
```

**验证**：
- 有一条 `default via <网关> dev <主网卡>`
- 主网卡有 IP

**记下来**：`EXT_IFACE = ________`

---

## 阶段 3：副网卡关联信标（10 分钟，最容易出错）

### [ ] 3.1 写 keyfile

```bash
sudo tee /etc/NetworkManager/system-connections/esp32-beacon.nmconnection >/dev/null <<'EOF'
[connection]
id=esp32-beacon
uuid=GENERATE_ME
type=wifi
interface-name=BEACON_IFACE_HERE
autoconnect=true
autoconnect-priority=100
autoconnect-retries=0

[wifi]
mode=infrastructure
ssid=ESP-SENTINEL
powersave=2

[ipv4]
method=manual
address1=192.168.4.2/24
never-default=true
may-fail=false

[ipv6]
method=ignore
EOF

sudo sed -i "s/GENERATE_ME/$(uuidgen)/" /etc/NetworkManager/system-connections/esp32-beacon.nmconnection
sudo sed -i "s/BEACON_IFACE_HERE/你的副网卡名/" /etc/NetworkManager/system-connections/esp32-beacon.nmconnection
sudo chmod 600 /etc/NetworkManager/system-connections/esp32-beacon.nmconnection
```

**验证**：
```bash
grep -E "never-default|interface-name|ssid" /etc/NetworkManager/system-connections/esp32-beacon.nmconnection
ls -l /etc/NetworkManager/system-connections/esp32-beacon.nmconnection   # 必须是 -rw-------
```

### [ ] 3.2 激活

```bash
sudo nmcli connection reload
sudo nmcli connection up esp32-beacon
```

### [ ] 3.3 四项验证（**全过才继续**）

```bash
# ① 关联状态
nmcli device status | grep 你的副网卡名
```
**验证**：显示 `connected`

```bash
# ② 拿到 IP
ip -4 -br addr show 你的副网卡名
```
**验证**：有 `192.168.4.2/24`

```bash
# ③ 信标通
ping -I 你的副网卡名 -c 3 192.168.4.1
```
**验证**：0% packet loss

```bash
# ④ 默认路由没被抢（最关键的命门）
ip route | grep default
```
**验证**：`default` 后面必须是**主网卡**，不是副网卡

> 🚨 **如果第 ④ 项显示副网卡，立刻停下！**
> 说明 `never-default=true` 没生效。
> 后果：外网探测走 ESP32 网关 → 永远不通 → **每次都会误关机**。

### [ ] 3.4 持久化验证（**必做**）

```bash
sudo systemctl restart NetworkManager
sleep 10
ip -4 -br addr show 你的副网卡名
```

**验证**：10 秒内自动恢复 `192.168.4.2/24`

> 这一步模拟"网络层重启"。配置没落盘会在这里暴露。
> **过了这关，才可以相信停电重启后能自动重连。**

---

## 阶段 4：部署服务端（5 分钟）

### [ ] 4.1 拷贝项目

```bash
scp -r 市电哨兵 user@目标机:~/
```

### [ ] 4.2 改配置

```bash
cd ~/市电哨兵/deploy
cp config.json config.local.json
nano config.local.json
```

**必须改的两项**：
```json
"beacon_iface": "wlan1",       ← 你的副网卡
"ext_iface": "eth0",          ← 你的主网卡
```

**确认这两项**：
```json
"require_carrier_down": true,   ← 网线直连路由器才 true
"boot_grace_seconds": 300,      ← 保持 300
"dry_run": true                 ← 先保持 true
```

### [ ] 4.3 执行部署

```bash
sudo bash deploy.sh
```

**验证**：最后看到
```
部署完成。当前模式：dry_run=True
  沙盒模式：到关机点只打日志，不会真关机（安全）
```

### [ ] 4.4 确认服务

```bash
systemctl is-active esp32-sentinel-watchdog     # active
systemctl is-enabled esp32-sentinel-watchdog    # enabled
sudo esp32-sentinel status
```

**验证**：
```
维护暂停：否（正常看守中）
关机模式：沙盒 dry_run
载波保护：开
启动宽限：300s
```

---

## 阶段 5：验证（20 分钟，**不许跳过**）

### [ ] T1 稳态

```bash
ping -I 副网卡 -c 10 192.168.4.1
ping -c 10 223.5.5.5
sudo esp32-sentinel log
```

**验证**：
- 两个 ping 都是 0% loss
- 日志没有告警（或只有启动行）

### [ ] T2 只拔 ESP32（路由器通电）

**操作**：拔 ESP32 电源，**路由器保持通电**。等 100 秒。

**验证**：日志出现
```
信标未通 1/3 → 2/3 → 3/3
信标确认丢失 → 进入外网门禁
哨兵告警：信标丢失但外网通 → ESP32 侧故障
```

**关键**：**不能出现 poweroff**

**恢复**：插回 ESP32，等 100 秒，`ping` 应恢复

### [ ] T3 真停电演练（**最重要**）

**前提**：宽限期已过
```bash
awk '{print "开机 " $1 " 秒"}' /proc/uptime    # 必须 > 300
```

**先开监控**（在另一台机器上）：
```bash
while true; do
  ping -c 1 -W 2 <目标IP> >/dev/null 2>&1 && echo "[$(date +%T)] 可达" || echo "[$(date +%T)] 不可达"
  sleep 5
done
```

**操作**：拔 ESP32 电源 + 拔服务器网线（或拔路由器电源），**保持 5 分钟**

**验证**（`dry_run: true` 时）：
```
信标未通 1/3 → 2/3 → 3/3
信标确认丢失 → 进入外网门禁
外网不通 1/3 → 2/3 → 3/3
[DRY-RUN] 双条件满足，本应执行 poweroff
```

> 如果出现「载波仍在，判为上游故障，不关机」：
> 说明网线经独立供电设备。改直连，或把 `require_carrier_down` 设 `false`。

### [ ] T4 载波保护

**操作**：保持 ESP32 拔掉（信标丢），断外网上游（拔光猫 WAN），**路由器保持通电**。

**验证**：
```
外网不通但主链路 <网卡> 载波仍在（网线连着）→ 判为上游/路由故障，不关机
```
**关键**：不能关机

### [ ] T5 维护暂停

```bash
sudo esp32-sentinel pause 10 -r "测试"
sudo esp32-sentinel status          # 应显示"维护暂停：是"
# 此时随便拔网线都不会关机
sudo esp32-sentinel resume
```

**验证**：`resume` 后显示"维护暂停：否"

---

## 阶段 6：正式启用（5 分钟）

### [ ] 6.1 关机授权预检

```bash
sudo systemd-run --uid=0 \
  --property=CapabilityBoundingSet="CAP_NET_ADMIN CAP_NET_RAW" \
  --property=AmbientCapabilities="CAP_NET_ADMIN CAP_NET_RAW" \
  --property=NoNewPrivileges=no \
  /bin/sh -c 'systemctl poweroff --dry-run; echo "rc=$?"'
```

**验证**：输出 `rc=0`

> 这一项只做 dry-run，不会真关机。它验证的是
> "服务在受限 capability 下能否成功发起关机"。

### [ ] 6.2 打开真关机

```bash
sudo sed -i 's/"dry_run": true/"dry_run": false/' /etc/esp32-sentinel/config.json
sudo systemctl restart esp32-sentinel-watchdog
sudo esp32-sentinel status
```

**验证**：`关机模式：真实关机`

### [ ] 6.3 最终真实演练（会真的关机）

**重复 T3，但这次机器会真的关闭。**

**验证**：日志出现
```
CRITICAL 执行优雅关机：systemctl poweroff
```

**关机后**：手动开机（或靠 BIOS 来电自启）

### [ ] 6.4 恢复后验证

```bash
systemctl is-active esp32-sentinel-watchdog    # active
sudo esp32-sentinel status                     # 维护暂停：否 / 真实关机
ip -4 -br addr show 副网卡                      # 自动拿到 IP
ip route | grep default                        # 仍是主网卡
```

**验证**：全部正常，无需人工干预

---

## 阶段 7：收尾

### [ ] 7.1 BIOS 来电自启

进 BIOS 设置（不同主板路径不同）：

| 品牌 | 路径 |
|------|------|
| AMI/通用 | `Advanced` → `Power Management` → `Restore on AC Power Loss` = **Power On** |
| Dell | `Power Management` → `AC Recovery` = **On** |
| HP | `Advanced` → `Power-On Options` → `After Power Loss` = **On** |
| 华硕 | `Advanced` → `APM Configuration` → `Restore AC Power Loss` = **Power On** |

**验证**：下次停电恢复时机器能自己起来（或查看 BIOS 设置项当前值）

### [ ] 7.2 记录本机信息

把下面填好存档：

```
主机名：____________________
IP：____________________
BEACON_IFACE（副网卡）：____________________
EXT_IFACE（主网卡）：____________________
热点 BSSID：____________________
部署日期：____________________
T3 演练时间：____________________
```

### [ ] 7.3 告知使用者

**必须让所有会碰这台机器的人知道：**

> **动网线、动路由器、重刷 ESP32 之前，先执行：**
> ```bash
> sudo esp32-sentinel pause 30 -r "说明"
> ```
> 否则你正在修的时候，机器可能把自己关掉。

---

## 全部完成检查

- [ ] 三条硬件红线都遵守（ESP32 市电、路由器无 UPS、网线直连）
- [ ] ESP32 烧录成功，串口看到 `AP up`
- [ ] 副网卡四项验证全过（特别是默认路由没被抢）
- [ ] NM 重启后 10 秒内自动重连
- [ ] T1~T5 全部通过
- [ ] `dry_run: false` 已启用
- [ ] 真实演练出现 `执行优雅关机`
- [ ] 关机后自动开机成功
- [ ] 开机后 8 项自动恢复全正常
- [ ] BIOS 来电自启已开
- [ ] 使用者知道 `pause` 命令

**以上全部打勾，这台机器就具备真实保命能力了。** 🎉

---

## 附：常见错误速查

| 错误 | 后果 | 怎么发现 |
|------|------|---------|
| ESP32 插 UPS | **永远不关机** | 停电时热点还在 |
| 路由器接 UPS | **永远不关机** | 停电时网络还在 |
| 漏 `never-default=true` | **频繁误关机** | `ip route` 显示默认路由是副网卡 |
| 漏 `CAP_NET_RAW` | **永远不关机** | 服务内 ping 全失败，日志一直"信标丢失" |
| keyfile 没落盘 | **停电后不恢复** | 重启 NM 后副网卡不自动连 |
| 写了 `[wifi-security]` | **连不上开放热点** | 报"需要密钥" |
| 宽限期按服务时长算 | **连续崩溃时不关机** | 服务反复重启 |
| 配置坏了不报错 | **带错误参数关机** | 这个最危险，必须 fail-safe |
| 刷错串口 | **弄坏别的设备** | 刷之前一定 `board list` 确认 |