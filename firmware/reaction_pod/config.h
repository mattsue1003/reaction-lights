// ===== 反應燈設定 =====
// 每一顆燈都燒同一份程式，只有「主機」那一顆把 IS_HUB 改成 1。
// 主機本身也是一顆燈（編號 1），所以 6 塊板子就是 6 顆燈。

#define IS_HUB 0          // 1 = 主機（開 Wi-Fi 熱點＋控制網頁）；0 = 一般的燈

// ---- 接腳（ESP32-C3 SuperMini 的建議接法）----
#define LED_PIN    4      // WS2812 燈環的 DIN
#define LED_COUNT  12     // 燈環上有幾顆 LED
#define TOUCH_PIN  3      // TTP223 觸控模組的 OUT（碰到時輸出 HIGH）；不用填 -1
#define VIB_PIN    -1     // SW-420 震動模組的 DO（給腳踩、球打用）；不用填 -1
#define VIB_ACTIVE HIGH   // 震動模組觸發時的電位，沒反應就改成 LOW
#define BAT_PIN    -1     // 電池電壓分壓（兩顆 100k 電阻對半分）接的腳；不用填 -1

// ---- 無線 ----
#define WIFI_CHANNEL 1            // 所有燈要一樣；現場 Wi-Fi 很擠時可改 6 或 11
#define AP_SSID "ReactionLights"  // 主機開出來的 Wi-Fi 名稱
#define AP_PASS "12345678"        // Wi-Fi 密碼，至少 8 碼，請改成自己的
#define LOW_TX_POWER 0            // 1 = 降低發射功率；部分 SuperMini 天線不良連不上時試試

#define MAX_PODS 12
#define DEFAULT_BRIGHTNESS 120    // 0–255
