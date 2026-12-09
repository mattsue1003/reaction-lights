"""用假的 navigator.bluetooth 測控制網頁的「藍牙直連」模式（?ble），不需要實體燈。

用法（在 程式應用/ 底下）：python3 reaction-lights/blazepod/test_webble.py
"""
import functools
import http.server
import socket
import sys
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent

MOCK = r"""
(() => {
  const CID = 0x09D7, EXPECT = '73-65-61-03-48-60-b6';
  const hex = v => [...new Uint8Array(v.buffer || v)].map(x => x.toString(16).padStart(2, '0')).join('-');
  window.__ble = {devs: [], next: 0};
  function makeDev(n) {
    const dev = new EventTarget();
    const tap = new EventTarget();
    Object.assign(dev, {id: 'dev' + n, name: 'BlazePod', authed: false, lit: 0, writes: [], connects: 0});
    tap.startNotifications = async () => tap;
    const chars = {
      '6e400002': {writeValue: async v => { dev.authed = hex(v) === EXPECT; }},
      '50c912a2': {writeValue: async v => {
        if (!dev.gatt.connected || !dev.authed) throw new Error('not ready');
        const b = new Uint8Array(v.buffer || v); dev.writes.push([...b]);
        clearTimeout(dev.auto); dev.lit = 0;
        if ((b[0] || b[1] || b[2]) && b[3] === 1) {
          dev.lit = performance.now();
          if (window.__ble.autoTap) dev.auto = setTimeout(() => dev.tapNow(), 300);
        }
      }},
      '50c9727e': tap,
    };
    dev.tapNow = () => {
      const ms = dev.lit ? Math.round(performance.now() - dev.lit) : 0;
      const dv = new DataView(new ArrayBuffer(8));
      dv.setUint8(0, dev.lit ? 0x25 : 0); dv.setUint32(1, ms, true); dev.lit = 0;
      Object.defineProperty(tap, 'value', {value: dv, configurable: true});
      tap.dispatchEvent(new Event('characteristicvaluechanged'));
    };
    dev.gatt = {
      connected: false,
      connect: async () => { if (dev.failFirst-- > 0) throw new Error('GATT error 133'); dev.gatt.connected = true; dev.authed = false; dev.connects++; return dev.gatt; },
      disconnect: () => { if (dev.gatt.connected) { dev.gatt.connected = false; dev.dispatchEvent(new Event('gattserverdisconnected')); } },
      getPrimaryService: async () => ({getCharacteristic: async u => chars[u.slice(0, 8)]}),
    };
    dev.watchAdvertisements = async () => {
      if (dev.mute) return;      // 模擬某些電腦收不到單一裝置的廣播
      setTimeout(() => {
        const e = new Event('advertisementreceived');
        e.manufacturerData = new Map(!dev.allowMfr ? [] : [[CID, new DataView(new Uint8Array([0x5a, 1, 0xde, 0xad, 0xbe, 0xef]).buffer)]]);
        dev.dispatchEvent(e);
      }, 50);
    };
    return dev;
  }
  const bt = new EventTarget();
  bt.requestLEScan = async () => {
    setTimeout(() => window.__ble.devs.forEach(d => {
      const e = new Event('advertisementreceived'); e.device = d;
      e.manufacturerData = new Map([[CID, new DataView(new Uint8Array([0x5a, 1, 0xde, 0xad, 0xbe, 0xef]).buffer)]]);
      bt.dispatchEvent(e);
    }), 200);
    return {stop() {}};
  };
  Object.defineProperty(navigator, 'bluetooth', {configurable: true, value: Object.assign(bt, {
    // 和真的 Chrome 一樣：沒宣告 optionalManufacturerData 就拿不到廠商資料
    requestDevice: async o => { const d = makeDev(++window.__ble.next); d.allowMfr = (o.optionalManufacturerData || []).includes(CID); d.failFirst = window.__ble.failNext || 0; window.__ble.failNext = 0; d.mute = !!window.__ble.muteNext; window.__ble.muteNext = false; window.__ble.devs.push(d); return d; },
  })});
})();
"""


def main() -> int:
    sock = socket.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()

    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *_a):
            pass
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", port), functools.partial(Quiet, directory=str(ROOT)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    fails = []

    def check(ok, msg):
        print(("  ✓ " if ok else "  ✗ ") + msg)
        if not ok:
            fails.append(msg)

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.add_init_script(MOCK)
        page.on("dialog", lambda d: (fails.append("跳出訊息：" + d.message), d.dismiss()))
        page.goto(f"http://127.0.0.1:{port}/index.html?ble")
        check("尚未連接" in page.inner_text("#status"), "進入藍牙直連模式，尚未連接")
        check(page.locator("#simBar").is_hidden(), "不顯示模擬工具列")
        for n in (1, 2, 3):
            page.get_by_role("button", name="連接一顆 BlazePod").click()
            page.wait_for_function(f"document.querySelectorAll('.pod:not(.offline)').length==={n}", timeout=5000)
        check("3／3" in page.inner_text("#status"), "連上 3 顆，狀態顯示 3／3")
        page.evaluate("__ble.failNext = 2")
        page.get_by_role("button", name="連接一顆 BlazePod").click()
        page.wait_for_function("document.querySelectorAll('.pod:not(.offline)').length===4", timeout=15000)
        check("沒連上，2 秒後重試" in page.inner_text("#bleLog") and "4 號燈已連線" in page.inner_text("#bleLog"), "前兩次連線失敗的燈會自動重試並連上")
        check(page.evaluate("__ble.devs.every(d=>d.authed)"), "每顆都送出正確的解鎖碼")
        check(page.evaluate("__ble.devs[0].writes[0].join()") == "56,0,0", "連上時閃綠燈（依亮度 120 縮放、綠藍紅順序）")

        page.evaluate("__ble.muteNext = true")
        fails_before = len(fails)
        page.get_by_role("button", name="連接一顆 BlazePod").click()
        page.wait_for_selector("#bleScan:not([hidden])", timeout=20000)
        del fails[fails_before:]          # 這裡跳出提示訊息是預期的
        page.get_by_role("button", name="改用掃描方式").click()
        page.wait_for_function("document.querySelectorAll('.pod:not(.offline)').length===5", timeout=15000)
        check("5 號燈已連線" in page.inner_text("#bleLog") and page.locator("#bleScan").is_hidden(), "收不到單顆廣播時，可改用掃描方式連上")
        page.evaluate("__ble.autoTap = true")
        page.fill("#dur", "10"); page.fill("#gapMin", "0.1"); page.fill("#gapMax", "0.2")
        page.get_by_role("button", name="開始").click()
        page.wait_for_selector("#result:not([hidden])", timeout=25000)
        hits = int(page.locator("#resStats .stat b").first.inner_text())
        avg = page.locator("#resStats .stat b").nth(3).inner_text()
        check(hits >= 8, f"隨機反應 10 秒命中 {hits} 次")
        check(avg.endswith("ms") and 250 <= int(avg.split()[0]) <= 450, f"反應時間取自燈回報的毫秒數（平均 {avg}）")
        check(page.evaluate("__ble.devs.some(d=>d.writes.some(w=>w.length===4&&w[3]===1))"), "亮燈指令帶「拍到就熄」旗標")

        page.evaluate("__ble.autoTap = false")
        page.fill("#timeout", "0.6"); page.fill("#dur", "10")
        page.get_by_role("button", name="再一次").click()
        page.wait_for_selector("#result:not([hidden])", timeout=25000)
        check(int(page.locator("#resStats .stat b").nth(1).inner_text()) >= 3, "不拍時會逾時算漏拍")

        page.get_by_role("button", name="選擇要用的燈").click()
        page.locator("#pod2").dispatch_event("pointerdown")
        page.get_by_role("button", name="完成選擇").click()
        page.wait_for_function("!__ble.devs[1].gatt.connected", timeout=5000)
        check("4 顆在線（停用 1 顆）" in page.inner_text("#podCount"), "停用 2 號燈後中斷它的藍牙連線")
        page.get_by_role("button", name="選擇要用的燈").click()
        page.locator("#pod2").dispatch_event("pointerdown")
        page.get_by_role("button", name="完成選擇").click()
        page.wait_for_function("__ble.devs[1].gatt.connected && __ble.devs[1].authed", timeout=8000)
        check(True, "重新啟用後自動連回並重新解鎖")

        page.evaluate("__ble.devs[0].gatt.disconnect()")
        page.wait_for_function("__ble.devs[0].connects===2 && __ble.devs[0].authed", timeout=8000)
        page.wait_for_function("document.querySelector('#status').textContent.includes('5／5')", timeout=5000)
        check(True, "意外斷線後自動重連")
        page.evaluate("localStorage.clear()")
        browser.close()
    httpd.shutdown()
    print("失敗：" + "；".join(fails) if fails else "全部通過")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
