"""BlazePod 橋接程式：讓 Mac 同時連多顆 BlazePod，並讓控制網頁直接操控。

用法（請在 macOS「終端機」App 執行，第一次要允許藍牙權限）：
    .venv/bin/python blazepod/bridge.py           # 連實體 BlazePod
    .venv/bin/python blazepod/bridge.py --fake 6  # 不用藍牙，用 6 顆假燈測試流程

啟動後開 http://localhost:8182/?bridge

對網頁講的話和 ESP32 主機完全一樣（見 README「指令格式」），所以網頁不用分兩套。
藍牙連線方式來自社群公開筆記 github.com/sasodoma/blazepod-hacking，非官方、原廠不支援。
"""
import argparse
import asyncio
import http.server
import json
import os
import random
import signal
import socket
import sys
import threading
import time
from pathlib import Path

import websockets

HERE = Path(__file__).resolve().parent
ORDER_FILE = HERE / "pods.json"
WS_PORT, HTTP_PORT = 8181, 8182

COMPANY_ID = 0x09D7
UART_RX = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
COLOR = "50c912a2-4cb8-4c84-b745-0e58a0280cd6"
TAP = "50c9727e-4cb8-4c84-b745-0e58a0280cd6"
M = 0xFFFFFFFF


def auth_bytes(mfr: bytes) -> bytes:
    """由廣播的廠商資料最後 5 個位元組算出連線後要送的 7 個位元組。"""
    offset, data = mfr[-5], mfr[-4:]
    poly = (0xEDB88321 + offset % 50) & M
    crc = M
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ poly if crc & 1 else crc >> 1
    crc ^= M
    crc = (crc + (crc << 3)) & M
    crc ^= crc >> 11
    crc = (crc + (crc << 15)) & M
    return b"\x73\x65\x61" + crc.to_bytes(4, "little")


# --------------------------------------------------------------------------
# 燈：實體 BlazePod 與測試用假燈，介面相同
# --------------------------------------------------------------------------
class BlePod:
    def __init__(self, device, mfr: bytes, on_tap, on_drop):
        from bleak import BleakClient
        self.key = device.address
        self.on_tap = on_tap
        self.client = BleakClient(device, disconnected_callback=lambda _c: on_drop(self))

    @property
    def online(self) -> bool:
        return self.client.is_connected

    async def connect(self, mfr: bytes) -> None:
        await self.client.connect()
        await self.client.write_gatt_char(UART_RX, auth_bytes(mfr))
        await self.client.start_notify(TAP, self._notify)

    def _notify(self, _char, v: bytearray) -> None:
        # 第 1 個位元組：0x00＝拍到熄著的燈；其餘＝拍到亮著的燈。接著 4 個位元組是亮燈到被拍的毫秒數。
        lit = len(v) >= 5 and v[0] != 0
        self.on_tap(self, int.from_bytes(v[1:5], "little") if lit else None)

    async def set_color(self, r: int, g: int, b: int, off_on_tap: bool) -> None:
        data = bytes([g, b, r, 1]) if off_on_tap else bytes([g, b, r])
        await self.client.write_gatt_char(COLOR, data)

    async def close(self) -> None:
        try:
            await self.client.disconnect()
        except Exception:
            pass


class FakePod:
    """沒有藍牙時用來測試整個流程；亮燈後 0.25–0.7 秒自己「被拍」。"""
    online = True

    def __init__(self, n: int, on_tap):
        self.key, self.on_tap, self.lit_at, self.job = f"fake-{n}", on_tap, None, None

    async def set_color(self, r, g, b, off_on_tap) -> None:
        if self.job:
            self.job.cancel()
        self.job, self.lit_at = None, None
        if (r or g or b) and off_on_tap:
            self.lit_at = time.monotonic()
            self.job = asyncio.get_running_loop().call_later(random.uniform(.25, .7), self._tap)

    def _tap(self) -> None:
        ms, self.lit_at, self.job = round((time.monotonic() - self.lit_at) * 1000), None, None
        self.on_tap(self, ms)

    async def close(self) -> None:
        pass


# --------------------------------------------------------------------------
# 主機：燈號管理＋翻譯網頁指令
# --------------------------------------------------------------------------
class Hub:
    def __init__(self, fake: int, host: str = "127.0.0.1"):
        self.fake = fake
        self.host = host
        self.order: list[str] = []          # 燈號順序（位置 0 ＝ 1 號燈）
        self.pods: dict[str, object] = {}   # key -> pod
        self.state: dict[str, dict] = {}    # key -> {seq, at, timer}
        self.clients: set = set()
        self.bright = 255
        self.connecting: set[str] = set()
        self.disabled: set[str] = set()      # 網頁上停用的燈：不連線
        if not fake and ORDER_FILE.exists():
            try:
                self.order = json.loads(ORDER_FILE.read_text())
            except ValueError:
                pass

    # ---- 對網頁 ----
    def emit(self, msg: dict) -> None:
        websockets.broadcast(self.clients, json.dumps(msg))

    def push_pods(self) -> None:
        self.emit({"t": "pods", "pods": [
            {"id": i + 1, "on": bool(self.pods.get(k) and self.pods[k].online), "bat": 0}
            for i, k in enumerate(self.order)]})

    def pod_id(self, pod) -> int:
        return self.order.index(pod.key) + 1

    def targets(self, pid: int) -> list:
        keys = self.order if pid == 0 else self.order[pid - 1:pid]
        return [self.pods[k] for k in keys if k in self.pods and self.pods[k].online]

    # ---- 燈的事件 ----
    def on_tap(self, pod, pod_ms) -> None:
        st = self.clear(pod.key)
        if st is None:
            self.emit({"t": "tap", "id": self.pod_id(pod)})
            return
        rt = pod_ms if pod_ms is not None else round((time.monotonic() - st["at"]) * 1000)
        self.emit({"t": "hit", "id": self.pod_id(pod), "seq": st["seq"], "rt": rt})

    def on_drop(self, pod) -> None:
        self.clear(pod.key)
        if self.pods.pop(pod.key, None):
            print(f"{self.pod_id(pod)} 號燈已停用，中斷連線" if pod.key in self.disabled
                  else f"{self.pod_id(pod)} 號燈斷線，會自動重連")

    def clear(self, key: str):
        st = self.state.pop(key, None)
        if st and st["timer"]:
            st["timer"].cancel()
        return st

    async def write(self, pod, rgb, off_on_tap: bool) -> None:
        r, g, b = (max(0, min(255, c)) * self.bright // 255 for c in rgb)
        try:
            await pod.set_color(r, g, b, off_on_tap)
        except Exception as e:
            print(f"{self.pod_id(pod)} 號燈寫入失敗：{e}")

    async def expire(self, pod, seq: int, ms: int, miss: bool) -> None:
        await asyncio.sleep(ms / 1000)
        st = self.state.get(pod.key)
        if st and st["seq"] == seq:
            self.state.pop(pod.key)
            await self.write(pod, (0, 0, 0), False)
            if miss:
                self.emit({"t": "miss", "id": self.pod_id(pod), "seq": seq})

    # ---- 網頁指令：L,id,r,g,b,時限ms,seq / F,id,r,g,b,ms / O,id / B,亮度 / R ----
    async def command(self, text: str) -> None:
        cmd, *rest = text.strip().split(",")
        try:
            a = [int(x) for x in rest]
        except ValueError:
            return
        if cmd == "L" and len(a) >= 6:
            for pod in self.targets(a[0]):
                self.clear(pod.key)
                st = self.state[pod.key] = {"seq": a[5], "at": time.monotonic(), "timer": None}
                await self.write(pod, a[1:4], True)
                st["at"] = time.monotonic()
                if a[4] > 0:
                    st["timer"] = asyncio.create_task(self.expire(pod, a[5], a[4], True))
        elif cmd == "F" and len(a) >= 5:
            for pod in self.targets(a[0]):
                self.clear(pod.key)
                # 閃燈不算目標：到時間自己熄，期間被拍只回報 tap
                await self.write(pod, a[1:4], False)
                asyncio.create_task(self.flash_off(pod, a[4]))
        elif cmd == "O" and a:
            for pod in self.targets(a[0]):
                self.clear(pod.key)
                await self.write(pod, (0, 0, 0), False)
        elif cmd == "B" and a:
            self.bright = max(5, min(255, a[0]))
        elif cmd == "E" and len(a) >= 2 and 1 <= a[0] <= len(self.order):
            # 啟用／停用一顆燈：停用就中斷藍牙連線，重新啟用後掃描到會再連上
            key = self.order[a[0] - 1]
            pod = self.pods.get(key)
            if a[1]:
                self.disabled.discard(key)
                if self.fake and pod:
                    pod.online = True
            elif key not in self.disabled:
                self.disabled.add(key)
                self.clear(key)
                if self.fake and pod:
                    await pod.set_color(0, 0, 0, False)
                    pod.online = False
                elif pod:
                    await self.write(pod, (0, 0, 0), False)
                    await pod.close()
            self.push_pods()
        elif cmd == "R":
            self.disabled.clear()
            for pod in list(self.pods.values()):
                await pod.close()
            self.pods.clear()
            self.state.clear()
            self.order = []
            self.save_order()
            if self.fake:
                self.add_fakes()
            self.push_pods()

    async def flash_off(self, pod, ms: int) -> None:
        await asyncio.sleep(ms / 1000)
        if pod.key not in self.state:
            await self.write(pod, (0, 0, 0), False)

    # ---- 找燈與連線 ----
    def save_order(self) -> None:
        if not self.fake:
            ORDER_FILE.write_text(json.dumps(self.order, indent=1))

    def add_fakes(self) -> None:
        for n in range(1, self.fake + 1):
            pod = FakePod(n, self.on_tap)
            self.pods[pod.key] = pod
            self.order.append(pod.key)

    async def connect_one(self, device, mfr: bytes) -> None:
        pod = BlePod(device, mfr, self.on_tap, self.on_drop)
        try:
            await asyncio.wait_for(pod.connect(mfr), 15)
        except Exception as e:
            print(f"連不上 {device.address}：{e or type(e).__name__}")
            await pod.close()
            return
        finally:
            self.connecting.discard(device.address)
        if pod.key in self.disabled:
            await pod.close()
            return
        if pod.key not in self.order:
            self.order.append(pod.key)
            self.save_order()
        self.pods[pod.key] = pod
        print(f"{self.pod_id(pod)} 號燈已連線（{device.name or device.address}）")
        # 連上時閃一下綠燈，方便認出是哪一顆
        await pod.set_color(0, 60, 0, False)
        await asyncio.sleep(.4)
        await pod.set_color(0, 0, 0, False)

    async def scan_loop(self) -> None:
        from bleak import BleakScanner

        def seen(device, adv) -> None:
            mfr = adv.manufacturer_data.get(COMPANY_ID)
            if mfr is None or len(mfr) < 5:
                return
            if device.address in self.pods or device.address in self.connecting or device.address in self.disabled:
                return
            self.connecting.add(device.address)
            asyncio.create_task(self.connect_one(device, mfr))

        print("掃描 BlazePod 中…請把燈拿離充電座、拍一下喚醒，並關掉手機上的 BlazePod App")
        async with BleakScanner(seen):
            await asyncio.Event().wait()

    # ---- 伺服器 ----
    async def ws_handler(self, ws) -> None:
        self.clients.add(ws)
        self.push_pods()
        try:
            async for msg in ws:
                if isinstance(msg, str) and len(msg) < 64:
                    await self.command(msg)
        except websockets.ConnectionClosed:
            pass
        finally:
            self.clients.discard(ws)

    async def run(self) -> None:
        if self.fake:
            self.add_fakes()
            print(f"假燈模式：{self.fake} 顆假燈，不使用藍牙")
        else:
            asyncio.create_task(self.scan_loop())
        async with websockets.serve(self.ws_handler, self.host, WS_PORT):
            print(f"控制網頁： http://localhost:{HTTP_PORT}/?bridge   （按 Ctrl+C 結束）")
            if self.host != "127.0.0.1":
                print(f"平板／手機（要和這台 Mac 連同一個 Wi-Fi）： http://{lan_ip()}:{HTTP_PORT}/?bridge")
            while True:
                await asyncio.sleep(1)
                self.push_pods()


def lan_ip() -> str:
    """這台 Mac 在區域網路上的 IP（只查路由，不會送出封包）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
        try:
            sk.connect(("192.0.2.1", 9))
            return sk.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def serve_page(host: str) -> None:
    page = HERE.parent / "index.html"

    class Page(http.server.BaseHTTPRequestHandler):
        # 只提供控制網頁這一個檔案，資料夾裡其他東西不對外
        def do_GET(self):
            if self.path.split("?")[0] not in ("/", "/index.html"):
                self.send_error(404)
                return
            body = page.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            pass

    httpd = http.server.ThreadingHTTPServer((host, HTTP_PORT), Page)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="BlazePod 橋接程式")
    ap.add_argument("--fake", type=int, default=0, metavar="N", help="不用藍牙，改用 N 顆假燈")
    ap.add_argument("--lan", action="store_true", help="讓同一個 Wi-Fi 上的平板／手機也能開控制網頁")
    args = ap.parse_args()
    host = "0.0.0.0" if args.lan else "127.0.0.1"
    # Ctrl+C 直接結束：等藍牙慢慢收尾有時會卡住，佔著連接埠讓下次啟動失敗
    signal.signal(signal.SIGINT, lambda *_: (print("\n已結束"), os._exit(0)))
    try:
        serve_page(host)
    except OSError:
        sys.exit(f"連接埠 {HTTP_PORT} 已被佔用：橋接程式可能已經在另一個視窗執行。\n"
                 f"要強制關掉舊的，執行： lsof -ti tcp:{HTTP_PORT} | xargs kill")
    asyncio.run(Hub(args.fake, host).run())
