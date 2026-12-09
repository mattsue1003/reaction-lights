#!/usr/bin/env python3
"""把 index.html 壓縮後轉成 firmware/reaction_pod/web_ui.h，讓主機可以直接送出控制網頁。
改過 index.html 之後要重跑一次，再重新燒錄主機。"""
import gzip
from pathlib import Path

root = Path(__file__).parent
src = (root / "index.html").read_bytes()
gz = gzip.compress(src, 9, mtime=0)
lines = [", ".join(f"0x{b:02x}" for b in gz[i:i + 16]) for i in range(0, len(gz), 16)]
out = (
    "// 由 build.py 從 index.html 產生，請不要手動修改\n"
    "#include <Arduino.h>\n"
    f"const size_t INDEX_GZ_LEN = {len(gz)};\n"
    "const uint8_t INDEX_GZ[] PROGMEM = {\n  " + ",\n  ".join(lines) + "\n};\n"
)
(root / "firmware" / "reaction_pod" / "web_ui.h").write_text(out)
print(f"index.html {len(src)} bytes → gzip {len(gz)} bytes → web_ui.h")
