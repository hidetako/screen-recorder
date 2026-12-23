"""app.ico を作る（赤い録画ボタンと画面枠）"""
import struct
from pathlib import Path

import cv2
import numpy as np

S = 1024
img = np.zeros((S, S, 4), np.uint8)
cv2.rectangle(img, (60, 180), (964, 844), (70, 52, 38, 255), -1)
cv2.rectangle(img, (120, 240), (904, 784), (248, 244, 240, 255), -1)
cv2.circle(img, (512, 512), 170, (52, 52, 220, 255), -1)
images = []
for n in (16, 32, 48, 256):
    images.append((n, cv2.imencode(".png", cv2.resize(img, (n, n), interpolation=cv2.INTER_AREA))[1].tobytes()))
offset = 6 + 16 * len(images)
head, body = struct.pack("<HHH", 0, 1, len(images)), b""
for n, png in images:
    head += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(png), offset + len(body))
    body += png
Path(__file__).with_name("app.ico").write_bytes(head + body)
