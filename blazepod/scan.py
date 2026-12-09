"""掃描附近的藍牙裝置，列出看起來像 BlazePod 的燈。

用法：.venv/bin/python blazepod/scan.py [秒數]
掃描前請先把燈從充電座拿起來、拍一下喚醒。
"""
import asyncio
import sys

from bleak import BleakScanner

COMPANY_ID = 0x09D7  # 廣播資料開頭 D7-09


async def main(seconds: float) -> None:
    found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    pods, others = [], 0
    for _addr, (dev, adv) in found.items():
        name = adv.local_name or dev.name or ""
        mfr = adv.manufacturer_data.get(COMPANY_ID)
        if mfr is not None or "blaze" in name.lower() or "pod" in name.lower():
            pods.append((adv.rssi, name, dev.address, mfr, adv.service_uuids))
        else:
            others += 1
    print(f"共掃到 {len(found)} 個藍牙裝置，其中疑似 BlazePod {len(pods)} 個")
    for rssi, name, addr, mfr, uuids in sorted(pods, key=lambda p: -p[0]):
        print(f"  {name or '(無名稱)'}  訊號 {rssi} dBm  {addr}")
        print(f"    廠商資料: {mfr.hex('-') if mfr else '無'}")
        if uuids:
            print(f"    服務: {', '.join(uuids)}")


if __name__ == "__main__":
    asyncio.run(main(float(sys.argv[1]) if len(sys.argv) > 1 else 8))
