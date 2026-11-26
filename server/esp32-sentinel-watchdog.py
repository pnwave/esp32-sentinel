#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
市电哨兵 · 服务器看门狗
========================
两级门禁判定"市电断"，触发优雅关机：

  第 1 级：副网卡 ping ESP32 信标（192.168.4.1），间隔 30s，连续 3 次失败
          （约 90s）→ 判定信标丢失
  第 2 级：ping 外网（223.5.5.5），间隔 10s，连续 3 次失败（约 30s）
          → 两级同时确认 = 市电断 → 执行 poweroff

若信标丢了但外网通 → 判定为"哨兵侧故障"（ESP32 死机/适配器坏），
只发告警，不关机。

低负载设计：稳态时约 2 个小包/分钟（30s 一次 ping 信标），
不跑周期性 iw scan；扫描只在首次失败时做一次性确认（L3），用于区分
"AP 真没了" 和 "本端关联抖动"。

用法：
  esp32-sentinel-watchdog.py            # 正常运行
  esp32-sentinel-watchdog.py --dry-run  # 沙盒：到关机动作只打日志，不真正 poweroff
  esp32-sentinel-watchdog.py --once     # 只跑一轮检测（调试用）

配置文件：/etc/esp32-sentinel/config.json（或 --config 指定）
"""

import json
import logging
import os
import subprocess
import sys
import time
from logging.handlers import RotatingFileHandler

# ---------------------------------------------------------------- 默认配置
DEFAULT_CONFIG = {
    # --- 第 1 级：信标探测 ---
    "beacon_ip": "192.168.4.1",      # ESP32 SoftAP 静态 IP
    "beacon_iface": "wlan1",         # 副网卡名（部署时按实际改）
    "beacon_bssid": "",              # ESP32 BSSID；留空则跳过 L3 扫描确认
    "beacon_interval": 30,           # 信标探测间隔（秒）
    "beacon_fail_threshold": 3,      # 连续失败几次判定信标丢失（90s）
    # --- 第 2 级：外网探测 ---
    "ext_target": "223.5.5.5",       # 外网探测目标（阿里公共 DNS，不依赖 DNS 解析）
    "ext_interval": 10,              # 外网探测间隔（秒）
    "ext_fail_threshold": 3,         # 连续失败几次判定外网不通（30s）
    # 主链路网卡名（用于读 carrier 判断网线是否真的断了）；留空=不检查
    "ext_iface": "eth0",
    # 关机前要求主链路 carrier 必须为 down。
    # 理由：网线还连着说明路由器/交换机和上游设备都有电，不可能是停电；
    # 此时代理商故障 / DNS 故障 / 路由故障都不应关机，只告警。
    # 若你的网线经过有独立供电的交换机，且停电时交换机仍保住载波，请改为 false。
    "require_carrier_down": True,
    # --- 行为 ---
    "dry_run": False,                # true = 沙盒模式，不真正关机
    # 启动宽限期：服务启动后的最初 N 秒内，即使双条件满足也绝不关机。
    # 理由：机器能开机就说明市电是通的。开机时路由器/光猫往往比服务器慢得多，
    # 此时信标(ESP32刚上电)和外网(路由器未拨号)常常双双不通，若不设宽限会被误判为停电。
    "boot_grace_seconds": 300,
    "ping_count": 1,                 # 每次探测 ping 几个包（1 最省）
    "ping_timeout": 2,               # 单包超时（秒）
    "alert_cmd": "logger -t esp32-sentinel '哨兵告警: 信标丢失但外网通，ESP32 需检修'",
}

LOG_FILE = "/var/log/esp32-sentinel.log"
# 维护暂停标记：放在 /run 下，重启自动消失（避免忘了恢复导致哨兵长期失效）
PAUSE_DIR = "/run/esp32-sentinel"
PAUSE_FILE = os.path.join(PAUSE_DIR, "pause.json")


# ---------------------------------------------------------------- 日志
def setup_logging(dry_run: bool) -> logging.Logger:
    logger = logging.getLogger("esp32-sentinel")
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)-8s %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S")
    try:
        h = RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=3)
        h.setFormatter(fmt)
        logger.addHandler(h)
    except OSError:
        pass  # 日志文件打不开（如非 root 调试）时降级为仅 stdout
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    return logger


# ---------------------------------------------------------------- 探测原语
def run_cmd(cmd: list, timeout: int = 10) -> int:
    """跑外部命令，返回退出码；异常按失败处理。"""
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
        return r.returncode
    except (OSError, subprocess.TimeoutExpired):
        return 1


def ping_once(target: str, count: int, timeout_s: int, iface: str = "") -> bool:
    """ping 一次。iface 非空则绑定到指定网卡（-I，确保走副链路/主链路）。"""
    cmd = ["ping", "-c", str(count), "-W", str(timeout_s)]
    if iface:
        cmd += ["-I", iface]
    cmd.append(target)
    return run_cmd(cmd, timeout=timeout_s + 5) == 0


def scan_bssid_present(iface: str, bssid: str) -> bool:
    """L3 事件触发：扫一次副网卡看 BSSID 是否还在（区分真消失 vs 本地抖动）。"""
    out = subprocess.run(["iw", "dev", iface, "scan"],
                         capture_output=True, text=True, timeout=15)
    return bssid.lower() in out.stdout.lower()


def carrier_up(iface: str) -> bool:
    """L1：读 sysfs carrier（内核自己跟踪关联，零开销）。"""
    try:
        with open(f"/sys/class/net/{iface}/carrier") as f:
            return f.read().strip() == "1"
    except OSError:
        return False


def boot_uptime() -> float:
    """系统开机至今的秒数（读 /proc/uptime）。

    宽限期必须按「开机时长」算，而不是「服务启动时长」算，原因有两条：
      1) 改配置重启服务时不该重新获得宽限，否则每次调参都要白等 5 分钟；
      2) 服务崩溃被 systemd 自动拉起时，若按服务时长算，
         宽限会被无限重置，这个保护等于把自己废掉，永远不关机。
    读取失败时返回极大值（视为已过宽限），保持看守能力不被削弱。
    """
    try:
        with open("/proc/uptime") as f:
            return float(f.read().split()[0])
    except (OSError, ValueError, IndexError):
        return 1e9


# ---------------------------------------------------------------- 维护暂停
def read_pause() -> dict:
    """读维护暂停标记。文件不存在/读不到 → 返回空字典（哨兵正常工作）。"""
    try:
        with open(PAUSE_FILE) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def pause_state() -> tuple:
    """返回 (是否暂停中, 剩余秒数, 原因)。过期即视为未暂停。"""
    data = read_pause()
    if not data:
        return (False, 0, "")
    try:
        until = float(data.get("until", 0))
    except (TypeError, ValueError):
        return (False, 0, "")
    # until <= 0 表示"不限时"：一直暂停到手动 --resume 或整机重启（/run 会被清空）
    if until <= 0:
        return (True, 0, str(data.get("reason", "") or ""))
    remain = until - time.time()
    if remain <= 0:
        return (False, 0, "")
    return (True, int(remain), str(data.get("reason", "") or ""))


# ---------------------------------------------------------------- 关机 / 告警
def do_shutdown(logger: logging.Logger, dry_run: bool) -> None:
    if dry_run:
        logger.warning("[DRY-RUN] 双条件满足，本应执行 poweroff（沙盒模式跳过）")
        return
    logger.critical("执行优雅关机：systemctl poweroff")
    subprocess.run(["systemctl", "poweroff"])
    # poweroff 阻塞期间保持进程活着；万一返回了，退出让 systemd 接管重启
    time.sleep(60)
    sys.exit(0)


def do_alert(logger: logging.Logger, alert_cmd: str) -> None:
    """哨兵侧故障告警：信标没了但外网通。"""
    logger.warning("哨兵告警：信标丢失但外网通 → ESP32 侧故障（死机/适配器/射频），需人工检修")
    try:
        subprocess.run(alert_cmd, shell=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass


# ---------------------------------------------------------------- 主状态机
def do_pause(minutes: int, reason: str) -> int:
    """写维护暂停标记。分钟数 <=0 表示不限时（直到重启或 --resume）。"""
    os.makedirs(PAUSE_DIR, exist_ok=True)
    until = 0.0 if minutes <= 0 else time.time() + minutes * 60
    payload = {
        "until": until,
        "minutes": minutes,
        "reason": reason,
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "by": "esp32-sentinel-watchdog --pause",
    }
    tmp = PAUSE_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, PAUSE_FILE)

    if minutes <= 0:
        print("✅ 维护暂停已开启：不限时（重启或执行 --resume 后恢复）")
    else:
        print(f"✅ 维护暂停已开启：{minutes} 分钟后自动恢复")
    if reason:
        print(f"   原因：{reason}")
    print("   暂停期间不会关机、不会告警。恢复：sudo esp32-sentinel resume")
    return 0


def do_resume() -> int:
    try:
        os.unlink(PAUSE_FILE)
        print("✅ 维护暂停已解除：哨兵立即恢复正常看守")
    except FileNotFoundError:
        print("ℹ️  当前没有暂停标记（哨兵本来就在正常看守）")
    return 0


def do_status(config_path: str) -> int:
    paused, remain, reason = pause_state()
    print("=== 市电哨兵状态 ===")
    if paused:
        if remain > 0:
            print(f"  维护暂停：是（剩 {remain // 60} 分 {remain % 60} 秒）")
        else:
            print("  维护暂停：是（不限时，直到重启或 --resume）")
        if reason:
            print(f"  暂停原因：{reason}")
    else:
        print("  维护暂停：否（正常看守中）")

    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(config_path):
        try:
            with open(config_path) as f:
                cfg.update(json.load(f))
        except (OSError, ValueError):
            print("  ⚠️ 配置文件读取失败，使用默认值")
    print(f"  关机模式：{'沙盒 dry_run（不会真关机）' if cfg.get('dry_run') else '真实关机'}")
    print(f"  信标探测：{cfg.get('beacon_ip')}({cfg.get('beacon_iface')}) "
          f"{cfg.get('beacon_interval')}s×{cfg.get('beacon_fail_threshold')}")
    print(f"  外网探测：{cfg.get('ext_target')} "
          f"{cfg.get('ext_interval')}s×{cfg.get('ext_fail_threshold')}")
    print(f"  载波保护：{'开（' + str(cfg.get('ext_iface')) + ' 必须断开才关机）' if cfg.get('require_carrier_down') else '关'}")
    print(f"  启动宽限：{cfg.get('boot_grace_seconds')}s")
    return 0


def main() -> None:
    dry_run = False
    once = False
    pause_min: int = -999
    pause_reason: str = ""
    action: str = ""
    config_path = "/etc/esp32-sentinel/config.json"

    args = sys.argv[1:]
    i = 0
    while i < len(args):
        if args[i] == "--dry-run":
            dry_run = True
        elif args[i] == "--once":
            once = True
        elif args[i] == "--pause":
            # 默认不限时；--pause 30 表示 30 分钟后自动恢复
            pause_min = 0
            if i + 1 < len(args) and args[i + 1].isdigit():
                pause_min = int(args[i + 1])
                i += 1
            action = "pause"
        elif args[i] == "--reason":
            i += 1
            if i < len(args):
                pause_reason = args[i]
        elif args[i] == "--resume":
            action = "resume"
        elif args[i] == "--status":
            action = "status"
        elif args[i] in ("--config",):
            i += 1
            if i < len(args):
                config_path = args[i]
        i += 1

    # 管理动作（不做看守逻辑）
    if action == "pause":
        sys.exit(do_pause(pause_min, pause_reason))
    if action == "resume":
        sys.exit(do_resume())
    if action == "status":
        sys.exit(do_status(config_path))

    # 读配置
    cfg = dict(DEFAULT_CONFIG)
    cfg["dry_run"] = dry_run or cfg.get("dry_run", False)
    if os.path.exists(config_path):
        try:
            with open(config_path) as f:
                user_cfg = json.load(f)
            cfg.update(user_cfg)
            cfg["dry_run"] = dry_run or bool(user_cfg.get("dry_run", False))
            print(f"[init] 加载配置 {config_path}")
        except (json.JSONDecodeError, OSError) as e:
            # 安全失败（fail-safe）：配置存在却读不出来，绝不退回"真关机"默认值。
            # 宁可拒绝启动让人发现，也不能带着错误参数关掉生产机。
            sys.stderr.write(
                f"[FATAL] 配置文件 {config_path} 存在但无法解析：{e}\n"
                "为避免以错误参数执行真实关机，本服务拒绝启动。\n"
                "请修复配置后运行：sudo esp32-sentinel status\n"
            )
            sys.exit(3)

    logger = setup_logging(cfg["dry_run"])

    b_ip = cfg["beacon_ip"]
    b_iface = cfg["beacon_iface"]
    b_bssid = cfg["beacon_bssid"].strip().lower()
    b_interval = int(cfg["beacon_interval"])
    b_threshold = int(cfg["beacon_fail_threshold"])
    e_target = cfg["ext_target"]
    e_interval = int(cfg["ext_interval"])
    e_threshold = int(cfg["ext_fail_threshold"])
    ext_iface = str(cfg.get("ext_iface", "") or "")
    require_carrier_down = bool(cfg.get("require_carrier_down", True))
    ping_n = int(cfg["ping_count"])
    ping_t = int(cfg["ping_timeout"])

    grace = int(cfg.get("boot_grace_seconds", 300))
    start_ts = time.monotonic()   # 仅用于日志/统计，不参与宽限判断

    logger.info("启动 | dry_run=%s | 信标=%s(%s) %ds×%d | 外网=%s %ds×%d | 启动宽限=%ds",
                cfg["dry_run"], b_ip, b_iface, b_interval, b_threshold,
                e_target, e_interval, e_threshold, grace)

    b_fail = 0      # 信标连续失败计数
    e_fail = 0      # 外网连续失败计数
    l3_done = False # 本段失败期是否已做过 L3 扫描确认
    last_ext_probe = 0.0  # 上次外网探测时间（控制 e_interval）
    last_pause_log = 0.0  # 上次打印"暂停中"日志的时间（节流，避免每秒刷屏）

    while True:
        # ---------- 维护暂停检查（最高优先级，高于一切关机判断）----------
        # 暂停期间只记录状态，绝不关机、绝不告警刷屏。
        paused, remain, reason = pause_state()
        if paused:
            # 节流：每 5 分钟最多打一条，避免日志被刷满
            if time.monotonic() - last_pause_log >= 300:
                last_pause_log = time.monotonic()
                if remain > 0:
                    logger.info("维护暂停中（剩 %d 分钟，原因：%s）→ 跳过所有关机判断",
                                remain // 60, reason or "未填写")
                else:
                    logger.info("维护暂停中（不限时，原因：%s）→ 跳过所有关机判断",
                                reason or "未填写")
            b_fail = 0
            e_fail = 0
            l3_done = False
            if once:
                logger.info("--once 模式：一轮结束")
                return
            time.sleep(b_interval)
            continue

        # ---------- 第 1 级：信标探测（每 b_interval 一次）----------
        up = ping_once(b_ip, ping_n, ping_t, iface=b_iface)
        if not up and b_bssid and b_iface:
            # L1 快速预筛：carrier 都没起来时直接跳过 L3（省一次扫描）
            if not carrier_up(b_iface):
                logger.debug("carrier down，跳过扫描确认")
                up_l3 = None
            else:
                # L3：仅首次失败做一次扫描确认（区分"AP 没了" vs "本地抖动"）
                up_l3 = scan_bssid_present(b_iface, b_bssid) if not l3_done else None
                if up_l3:
                    # BSSID 还在但 ping 不通：大概率本地关联问题，不算失败
                    logger.info("L3：BSSID 仍在，疑为本地关联抖动，不计失败")
                    up = True

        if up:
            if b_fail or e_fail:
                logger.info("信标恢复，状态回到 NOMINAL（清计数）")
            b_fail = 0
            e_fail = 0
            l3_done = False
            if once:
                logger.info("--once 模式：一轮结束")
                return
            time.sleep(b_interval)
            continue

        # ---------- 信标本次失败 ----------
        l3_done = True
        if b_fail < b_threshold:
            # 只在未达阈值时计数与打印，避免出现 "4/3" "5/3" 这类虚涨
            b_fail += 1
            logger.warning("信标未通 %d/%d（%ds 间隔）", b_fail, b_threshold, b_interval)
            if b_fail < b_threshold:
                if once:
                    logger.info("--once 模式：一轮结束")
                    return
                time.sleep(b_interval)
                continue
            # 刚跨过阈值：打印一次确认（只在本次确认时出现，不重复）
            logger.warning("信标确认丢失（连续 %d 次失败）→ 进入外网门禁", b_fail)
        # b_fail 已锁定在阈值，不再自增；下面只做外网探测

        # ---------- 信标确认丢失（b_fail >= threshold）→ 第 2 级 ----------
        now = time.monotonic()
        uptime = boot_uptime()          # 系统开机至今秒数
        in_grace = uptime < grace

        if now - last_ext_probe >= e_interval:
            last_ext_probe = now
            if ping_once(e_target, ping_n, ping_t):
                # 外网通 → 市电没断，是哨兵侧故障
                e_fail = 0
                if in_grace:
                    # 开机初期信标常因 WiFi/ESP32 尚未就绪而短暂缺失，降级为 INFO 免刷告警
                    logger.info("宽限期内：信标缺失但外网通（开机未就绪），不计故障")
                else:
                    do_alert(logger, cfg["alert_cmd"])
                b_fail = 0
                l3_done = False
            else:
                e_fail += 1
                logger.warning("外网不通 %d/%d（%ds 间隔）", e_fail, e_threshold, e_interval)
                if e_fail >= e_threshold:
                    if in_grace:
                        # 关键保护：开机宽限期内绝不关机，重置计数继续观察
                        logger.warning("[宽限] 双条件虽满足，但开机仅 %ds（宽限 %ds），抑制关机并重置计数",
                                       int(uptime), grace)
                        b_fail = 0
                        e_fail = 0
                        l3_done = False
                    elif require_carrier_down and ext_iface and carrier_up(ext_iface):
                        # 主链路网线仍连着 → 网络设备有电，不可能是停电，降级为告警
                        logger.warning("外网不通但主链路 %s 载波仍在（网线连着）→ 判为上游/路由故障，不关机",
                                       ext_iface)
                        do_alert(logger, cfg["alert_cmd"])
                        b_fail = 0
                        e_fail = 0
                        l3_done = False
                    else:
                        do_shutdown(logger, cfg["dry_run"])
                        return
            time.sleep(e_interval)
        else:
            time.sleep(1)

    # unreachable


if __name__ == "__main__":
    main()
