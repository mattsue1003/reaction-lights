// 反應燈（BlazePod／FitLight 風格）韌體
// 板子：ESP32-C3 SuperMini（其他 ESP32 也可以，改 config.h 的接腳）
// 需要的程式庫（Arduino IDE → 程式庫管理員）：
//   1. Adafruit NeoPixel
//   2. WebSockets（作者 Markus Sattler）——只有主機需要
//
// 架構：燈和主機之間用 ESP-NOW（不需路由器、延遲幾毫秒），
//       主機另外開 Wi-Fi 熱點，手機連上後開 http://192.168.4.1 操作。
//       反應時間在燈上計時，不受無線延遲影響。

#include <WiFi.h>
#include <esp_now.h>
#include <esp_wifi.h>
#include <Adafruit_NeoPixel.h>
#include "config.h"

#if IS_HUB
#include <WebServer.h>
#include <WebSocketsServer.h>
#include <Preferences.h>
#include "web_ui.h"
#endif

// ---------- 封包 ----------
enum : uint8_t { P_HELLO = 1, P_WELCOME, P_LIGHT, P_FLASH, P_OFF, P_BRIGHT, P_HIT, P_MISS, P_TAP };
#define MAGIC 0xA7
struct __attribute__((packed)) Packet {
  uint8_t magic;
  uint8_t type;
  uint8_t r, g, b;
  uint8_t val;    // WELCOME：編號；BRIGHT：亮度
  uint16_t seq;   // LIGHT／HIT／MISS 的流水號
  uint32_t ms;    // LIGHT：時限；FLASH：亮多久；HIT：反應時間；HELLO：電池 mV
};
struct RxItem { uint8_t mac[6]; Packet p; };

static const uint8_t BROADCAST[6] = { 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF };
QueueHandle_t rxQueue;

Adafruit_NeoPixel ring(LED_COUNT, LED_PIN, NEO_GRB + NEO_KHZ800);

// ---------- 燈本身的狀態 ----------
bool armed = false;          // 亮著等人拍
uint16_t armSeq = 0;
uint32_t armAt = 0, armTimeout = 0;
uint32_t flashUntil = 0;     // 單純顯示（不等人拍）到什麼時候
bool lastTouch = false, lastVib = false;
uint32_t lastTrigger = 0;

void fillRing(uint8_t r, uint8_t g, uint8_t b) {
  for (int i = 0; i < LED_COUNT; i++) ring.setPixelColor(i, ring.Color(r, g, b));
  ring.show();
}
void ringOff() { ring.clear(); ring.show(); }

uint32_t readBatteryMv() {
#if BAT_PIN >= 0
  return analogReadMilliVolts(BAT_PIN) * 2;
#else
  return 0;
#endif
}

void emitEvent(const Packet &p);   // 燈 → 主機（主機自己那顆直接呼叫）

void podApply(const Packet &p) {
  switch (p.type) {
    case P_LIGHT:
      fillRing(p.r, p.g, p.b);
      armed = true; armSeq = p.seq; armAt = millis(); armTimeout = p.ms; flashUntil = 0;
      break;
    case P_FLASH:
      fillRing(p.r, p.g, p.b);
      armed = false; flashUntil = millis() + p.ms;
      if (flashUntil == 0) flashUntil = 1;
      break;
    case P_OFF:
      armed = false; flashUntil = 0; ringOff();
      break;
    case P_BRIGHT:
      ring.setBrightness(p.val);
      break;
  }
}

bool readTrigger() {
  bool fired = false;
#if TOUCH_PIN >= 0
  bool t = digitalRead(TOUCH_PIN) == HIGH;
  if (t && !lastTouch) fired = true;
  lastTouch = t;
#endif
#if VIB_PIN >= 0
  bool v = digitalRead(VIB_PIN) == VIB_ACTIVE;
  if (v && !lastVib) fired = true;
  lastVib = v;
#endif
  if (fired && millis() - lastTrigger < 150) fired = false;   // 防彈跳
  if (fired) lastTrigger = millis();
  return fired;
}

void podLoop() {
  uint32_t now = millis();
  if (readTrigger()) {
    Packet e = { MAGIC, P_TAP, 0, 0, 0, 0, 0, 0 };
    if (armed) {
      armed = false; ringOff();
      e.type = P_HIT; e.seq = armSeq; e.ms = now - armAt;
    }
    emitEvent(e);
  }
  if (armed && armTimeout > 0 && now - armAt >= armTimeout) {
    armed = false; ringOff();
    Packet e = { MAGIC, P_MISS, 0, 0, 0, 0, armSeq, 0 };
    emitEvent(e);
  }
  if (flashUntil && (int32_t)(now - flashUntil) >= 0) { flashUntil = 0; ringOff(); }
}

// ---------- ESP-NOW ----------
#if ESP_ARDUINO_VERSION_MAJOR >= 3
void onRecv(const esp_now_recv_info_t *info, const uint8_t *data, int len) {
  const uint8_t *mac = info->src_addr;
#else
void onRecv(const uint8_t *mac, const uint8_t *data, int len) {
#endif
  if (len != sizeof(Packet) || data[0] != MAGIC) return;
  RxItem it;
  memcpy(it.mac, mac, 6);
  memcpy(&it.p, data, sizeof(Packet));
  xQueueSend(rxQueue, &it, 0);   // 這裡是 Wi-Fi 工作，只丟進佇列，由 loop() 處理
}

void addPeer(const uint8_t *mac) {
  if (esp_now_is_peer_exist(mac)) return;
  esp_now_peer_info_t peer = {};
  memcpy(peer.peer_addr, mac, 6);
  peer.channel = 0;            // 0 = 跟著目前頻道
  peer.ifidx = WIFI_IF_STA;
  peer.encrypt = false;
  esp_now_add_peer(&peer);
}

void radioBegin() {
  rxQueue = xQueueCreate(16, sizeof(RxItem));
#if IS_HUB
  WiFi.mode(WIFI_AP_STA);
  WiFi.softAP(AP_SSID, AP_PASS, WIFI_CHANNEL);
#else
  WiFi.mode(WIFI_STA);
  WiFi.disconnect();
  esp_wifi_set_channel(WIFI_CHANNEL, WIFI_SECOND_CHAN_NONE);
#endif
  WiFi.setSleep(false);        // 省電模式會漏收 ESP-NOW
#if LOW_TX_POWER
  WiFi.setTxPower(WIFI_POWER_8_5dBm);
#endif
  if (esp_now_init() != ESP_OK) {
    Serial.println("ESP-NOW 啟動失敗，重新開機");
    delay(1000); ESP.restart();
  }
  esp_now_register_recv_cb(onRecv);
  addPeer(BROADCAST);
}

#if IS_HUB
// =====================================================================
//                               主機
// =====================================================================
WebServer http(80);
WebSocketsServer ws(81);
Preferences prefs;

struct PodInfo { uint8_t mac[6]; uint32_t lastSeen; uint16_t bat; bool seen; };
PodInfo podTable[MAX_PODS];   // [0] 是主機自己，編號 = 索引 + 1
int podCount = 1;
uint32_t lastPodsPush = 0;

void savePods() {
  uint8_t buf[MAX_PODS * 6];
  for (int i = 1; i < podCount; i++) memcpy(buf + (i - 1) * 6, podTable[i].mac, 6);
  prefs.putBytes("macs", buf, (podCount - 1) * 6);
  prefs.putUChar("n", podCount - 1);
}
void loadPods() {
  prefs.begin("pods", false);
  int n = prefs.getUChar("n", 0);
  if (n > MAX_PODS - 1) n = 0;
  uint8_t buf[MAX_PODS * 6];
  if (n > 0 && prefs.getBytes("macs", buf, n * 6) == (size_t)(n * 6)) {
    for (int i = 0; i < n; i++) {
      memcpy(podTable[i + 1].mac, buf + i * 6, 6);
      podTable[i + 1].seen = false;
      addPeer(podTable[i + 1].mac);
    }
    podCount = n + 1;
  }
}
int findPod(const uint8_t *mac) {
  for (int i = 1; i < podCount; i++) if (memcmp(podTable[i].mac, mac, 6) == 0) return i;
  return -1;
}
bool podOnline(int i) { return i == 0 || (podTable[i].seen && millis() - podTable[i].lastSeen < 6000); }

void hubSend(int id, const Packet &p) {   // id：1 起算；0 = 全部
  for (int i = 0; i < podCount; i++) {
    if (id != 0 && id != i + 1) continue;
    if (i == 0) podApply(p);
    else esp_now_send(podTable[i].mac, (const uint8_t *)&p, sizeof(p));
  }
}

void hubOnEvent(int idx, const Packet &p) {
  char buf[96];
  if (p.type == P_HIT) snprintf(buf, sizeof(buf), "{\"t\":\"hit\",\"id\":%d,\"seq\":%u,\"rt\":%lu}", idx + 1, p.seq, (unsigned long)p.ms);
  else if (p.type == P_MISS) snprintf(buf, sizeof(buf), "{\"t\":\"miss\",\"id\":%d,\"seq\":%u}", idx + 1, p.seq);
  else if (p.type == P_TAP) snprintf(buf, sizeof(buf), "{\"t\":\"tap\",\"id\":%d}", idx + 1);
  else return;
  ws.broadcastTXT(buf);
}
void emitEvent(const Packet &p) { hubOnEvent(0, p); }

void pushPods() {
  String s = "{\"t\":\"pods\",\"pods\":[";
  for (int i = 0; i < podCount; i++) {
    if (i) s += ',';
    s += "{\"id\":" + String(i + 1) + ",\"on\":" + (podOnline(i) ? "true" : "false") +
         ",\"bat\":" + String(i == 0 ? (int)readBatteryMv() : (int)podTable[i].bat) + "}";
  }
  s += "]}";
  ws.broadcastTXT(s);
}

void hubHandlePacket(const RxItem &it) {
  int idx = findPod(it.mac);
  if (it.p.type == P_HELLO) {
    if (idx < 0) {
      if (podCount >= MAX_PODS) return;
      idx = podCount++;
      memcpy(podTable[idx].mac, it.mac, 6);
      addPeer(it.mac);
      savePods();
    }
    podTable[idx].seen = true;
    podTable[idx].lastSeen = millis();
    podTable[idx].bat = (uint16_t)it.p.ms;
    Packet w = { MAGIC, P_WELCOME, 0, 0, 0, (uint8_t)(idx + 1), 0, 0 };
    esp_now_send(it.mac, (const uint8_t *)&w, sizeof(w));
    return;
  }
  if (idx < 0) return;
  podTable[idx].lastSeen = millis();
  hubOnEvent(idx, it.p);
}

// 手機送來的指令（純文字，逗號分隔）：
//   L,id,r,g,b,時限ms,seq   亮燈並等人拍
//   F,id,r,g,b,ms           亮一下（不等人拍）
//   O,id                    熄燈
//   B,亮度                  0–255
//   R                       清除燈號順序
void hubCommand(char *s) {
  long a[7] = { 0 };
  char cmd = s[0];
  int n = 0;
  char *tok = strtok(s, ",");
  while ((tok = strtok(NULL, ",")) != NULL && n < 7) a[n++] = atol(tok);
  Packet p = { MAGIC, 0, 0, 0, 0, 0, 0, 0 };
  int id = (int)a[0];
  if (id < 0 || id > MAX_PODS) return;
  switch (cmd) {
    case 'L': if (n < 6) return;
      p.type = P_LIGHT; p.r = a[1]; p.g = a[2]; p.b = a[3]; p.ms = a[4]; p.seq = a[5];
      hubSend(id, p); break;
    case 'F': if (n < 5) return;
      p.type = P_FLASH; p.r = a[1]; p.g = a[2]; p.b = a[3]; p.ms = a[4];
      hubSend(id, p); break;
    case 'O': if (n < 1) return;
      p.type = P_OFF; hubSend(id, p); break;
    case 'B': if (n < 1) return;
      p.type = P_BRIGHT; p.val = constrain(a[0], 5, 255); hubSend(0, p); break;
    case 'R':
      for (int i = 1; i < podCount; i++) esp_now_del_peer(podTable[i].mac);
      podCount = 1; savePods(); pushPods(); break;
  }
}

void onWs(uint8_t num, WStype_t type, uint8_t *payload, size_t length) {
  if (type == WStype_CONNECTED) pushPods();
  else if (type == WStype_TEXT && length > 0 && length < 64) {
    char buf[64];
    memcpy(buf, payload, length); buf[length] = 0;
    hubCommand(buf);
  }
}

void hubBegin() {
  memset(podTable, 0, sizeof(podTable));
  loadPods();
  http.on("/", []() {
    http.sendHeader("Content-Encoding", "gzip");
    http.sendHeader("Cache-Control", "no-cache");
    http.send_P(200, "text/html; charset=utf-8", (const char *)INDEX_GZ, INDEX_GZ_LEN);
  });
  http.onNotFound([]() { http.sendHeader("Location", "/"); http.send(302, "text/plain", ""); });
  http.begin();
  ws.begin();
  ws.onEvent(onWs);
  Serial.print("主機已啟動，連上 Wi-Fi「" AP_SSID "」後開 http://");
  Serial.println(WiFi.softAPIP());
}

void hubLoop() {
  http.handleClient();
  ws.loop();
  RxItem it;
  while (xQueueReceive(rxQueue, &it, 0) == pdTRUE) hubHandlePacket(it);
  if (millis() - lastPodsPush > 1000) { lastPodsPush = millis(); pushPods(); }
}

#else
// =====================================================================
//                             一般的燈
// =====================================================================
uint8_t hubMac[6];
bool hubKnown = false;
uint32_t lastHello = 0, lastWelcome = 0;

void emitEvent(const Packet &p) {
  if (hubKnown) esp_now_send(hubMac, (const uint8_t *)&p, sizeof(p));
}

void nodeLoop() {
  uint32_t now = millis();
  RxItem it;
  while (xQueueReceive(rxQueue, &it, 0) == pdTRUE) {
    if (it.p.type == P_WELCOME) {
      bool first = !hubKnown;
      memcpy(hubMac, it.mac, 6);
      addPeer(hubMac);
      hubKnown = true; lastWelcome = now;
      if (first) {   // 第一次連上：亮綠燈 0.4 秒
        Packet f = { MAGIC, P_FLASH, 0, 120, 0, 0, 0, 400 };
        podApply(f);
      }
    } else if (hubKnown && memcmp(it.mac, hubMac, 6) == 0) {
      podApply(it.p);
    }
  }
  if (hubKnown && now - lastWelcome > 8000) hubKnown = false;   // 主機不見了，重新找
  if (now - lastHello > (hubKnown ? 2000u : 700u)) {
    lastHello = now;
    Packet h = { MAGIC, P_HELLO, 0, 0, 0, 0, 0, readBatteryMv() };
    esp_now_send(hubKnown ? hubMac : BROADCAST, (const uint8_t *)&h, sizeof(h));
    if (!hubKnown && !armed && !flashUntil) {   // 還沒連上：一顆 LED 微微閃
      ring.clear();
      if ((now / 700) & 1) ring.setPixelColor(0, ring.Color(20, 20, 20));
      ring.show();
    }
  }
}
#endif

void setup() {
  Serial.begin(115200);
#if TOUCH_PIN >= 0
  pinMode(TOUCH_PIN, INPUT_PULLDOWN);
#endif
#if VIB_PIN >= 0
  pinMode(VIB_PIN, INPUT);
#endif
  ring.begin();
  ring.setBrightness(DEFAULT_BRIGHTNESS);
  fillRing(30, 30, 30); delay(200); ringOff();   // 開機自我測試：閃一下白光
  radioBegin();
#if IS_HUB
  hubBegin();
#endif
}

void loop() {
#if IS_HUB
  hubLoop();
#else
  nodeLoop();
#endif
  podLoop();
  delay(1);
}
