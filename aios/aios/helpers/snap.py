"""拍一张照片存成 JPEG。用系统 Python 运行，依赖镜像自带的 cv2 / hobot_vio。"""
import os
import sys
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) + "/../..")
from aios.lang import tr  # noqa: E402  只借这一个模块，用完把路径去掉，别让系统 Python 混进 aios 环境里的包
sys.path.pop(0)


def usb(dev, w, h):
    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    if not cap.isOpened():
        sys.exit(tr("打不开 {}", dev))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, w)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, h)
    img = None
    for _ in range(10):                    # 前几帧曝光还没稳定
        ok, frame = cap.read()
        img = frame if ok else img
    cap.release()
    return img


def mipi(w, h):
    from hobot_vio import libsrcampy
    cam = libsrcampy.Camera()
    if cam.open_cam(0, -1, 30, w, h) != 0:
        sys.exit(tr("打不开 MIPI 摄像头：检查排线，或是否已被别的程序占用"))
    try:
        time.sleep(0.8)
        raw = cam.get_img(2, w, h)
    finally:
        cam.close_cam()
    if raw is None:
        return None
    return cv2.cvtColor(np.frombuffer(raw, np.uint8).reshape(h * 3 // 2, w), cv2.COLOR_YUV2BGR_NV12)


src, width, height, out = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
image = mipi(width, height) if src == "mipi" else usb(src, width, height)
if image is None or not cv2.imwrite(out, image, [cv2.IMWRITE_JPEG_QUALITY, 88]):
    sys.exit(tr("没有取到画面"))
