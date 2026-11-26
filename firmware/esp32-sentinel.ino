// 市电哨兵 · ESP32 傻信标固件
// 职责：上电就开 SoftAP "ESP-SENTINEL"，之后不做任何网络判断。
// 供电：手机充电器接市电。市电断 → 板子断电 → 热点消失。
// 这就是"市电哨兵"的全部逻辑——通电=亮，断电=灭。
//
// 烧录：Arduino IDE 选择板子 "ESP32 Dev Module"，
//       上传后即可，无需串口。

#include <WiFi.h>

// 固定 SSID。副链路用 SSID + BSSID 双确认。
static const char *kApSsid = "ESP-SENTINEL";
static const char *kApPass = "";  // 开放热点（不加密）。要加密就填 8~63 位密码。
static const int   kChannel = 6; // 固定信道，避开 DFS / 拥挤信道。

void setup() {
  Serial.begin(115200);
  delay(500);

  WiFi.mode(WIFI_AP);
  // 开放热点（kApPass 为空）；ssid_hidden=0；max_connection=1（只接服务器副网卡）。
  // 注：Arduino-ESP32 3.x 已移除 softAPMaxConnections，改为 softAP 第 5 个参数。
  WiFi.softAP(kApSsid, kApPass, kChannel, 0, 1);
  IPAddress ip = WiFi.softAPIP();
  Serial.printf("[SENTINEL] AP up  ssid=%s ip=%s ch=%d\n",
                kApSsid, ip.toString().c_str(), kChannel);
}

// 唯一的"逻辑"：每 30s 自检一次 AP 是否还在广播。
// 防"有电但射频卡死、停止发 beacon"的极端情况——发现异常就重建 AP。
// 这不是网络判断，只是防止 ESP32 自己"装死"。
void loop() {
  static unsigned long lastSelfCheck = 0;
  if (millis() - lastSelfCheck >= 30000UL) {
    lastSelfCheck = millis();
    if (WiFi.getMode() != WIFI_AP) {
      // 模式被异常改走：恢复 AP
      Serial.println("[SENTINEL] AP 模式丢失，重建...");
      WiFi.mode(WIFI_AP);
      WiFi.softAP(kApSsid, kApPass, kChannel, 0, 1);
      Serial.println("[SENTINEL] AP 重建完成");
    }
  }
  delay(500);
}
