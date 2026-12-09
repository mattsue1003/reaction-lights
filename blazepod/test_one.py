"""連上訊號最強的一顆 BlazePod：亮綠燈，拍一下會熄並印出反應時間。

用法：.venv/bin/python blazepod/test_one.py
連線方式來自社群公開的筆記 github.com/sasodoma/blazepod-hacking（非官方，未經原廠支援）。
"""
import asyncio

from bleak import BleakClient, BleakScanner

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


def color(r: int, g: int, b: int, off_on_tap: bool = True) -> bytes:
    return bytes([g, b, r] + ([1] if off_on_tap else []))


async def main() -> None:
    print("掃描中（8 秒）…")
    found = await BleakScanner.discover(timeout=8, return_adv=True)
    pods = [(adv.rssi, dev, adv.manufacturer_data[COMPANY_ID])
            for dev, adv in found.values() if COMPANY_ID in adv.manufacturer_data]
    if not pods:
        print("沒掃到 BlazePod。請把燈拿離充電座、拍一下喚醒，並關掉手機上的 BlazePod App 再試。")
        return
    rssi, dev, mfr = max(pods, key=lambda p: p[0])
    print(f"掃到 {len(pods)} 顆，連線到 {dev.name or dev.address}（{rssi} dBm），廠商資料 {mfr.hex('-')}")

    tapped = asyncio.Event()

    def on_tap(_c, v: bytearray) -> None:
        ms = int.from_bytes(v[1:5], "little")
        print(f"拍到了！模式 0x{v[0]:02x}，反應時間 {ms} ms，原始資料 {v.hex('-')}")
        tapped.set()

    async with BleakClient(dev) as client:
        await client.write_gatt_char(UART_RX, auth_bytes(mfr))
        await client.start_notify(TAP, on_tap)
        await client.write_gatt_char(COLOR, color(0, 255, 0))
        print("應該亮綠燈了，請拍一下（30 秒內）")
        try:
            await asyncio.wait_for(tapped.wait(), 30)
        except asyncio.TimeoutError:
            print("30 秒內沒收到拍擊訊號")
        await client.write_gatt_char(COLOR, color(0, 0, 0, False))


if __name__ == "__main__":
    asyncio.run(main())
