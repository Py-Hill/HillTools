# -*- coding: utf-8 -*-
"""二维码生成与识别。

生成用 segno，识别用 zxing-cpp。两个都选中是有原因的：

- segno 默认对短内容生成 Micro QR（体积小、手机都能扫），
  但 opencv 的 QRCodeDetector 和 zbar 都**不认识 Micro QR**，
  只有 zxing-cpp 能正确解出，所以识别必须用它。
- zxing-cpp 自带预编译 wheel，不依赖外部 DLL，体积也小（约 1.3MB），
  而 pyzbar 需要 VC++2013 运行库、opencv 要拖进 160MB 的 numpy。
"""

import io
import os

import segno
import zxingcpp
from PIL import Image

import app_config

# 容错级别中文名 -> segno 的标识
EC_LEVELS = app_config.QRCODE_EC_LEVELS
EC_KEYS = app_config.QRCODE_EC_KEYS


def make_qrcode(text, ec_index=1, scale=None, border=None,
                dark=None, light=None):
    """生成二维码，返回 PIL Image。

    ec_index 对应 EC_LEVELS 的下标。micro 参数留默认：让 segno 自己
    决定用 Micro QR 还是标准 QR，短内容用小码更清爽。
    """
    scale = scale or app_config.QRCODE_SCALE
    border = app_config.QRCODE_BORDER if border is None else border
    dark = dark or app_config.QRCODE_COLOR
    light = light or app_config.QRCODE_BG
    level = EC_KEYS[max(0, min(len(EC_KEYS) - 1, ec_index))]

    # 整段用 try：内容过长、容错级别过高都可能抛异常，交给调用方提示
    code = segno.make(text, error=level)
    buffer = io.BytesIO()
    code.save(buffer, kind="png", scale=scale, border=border,
              dark=dark, light=light)
    buffer.seek(0)
    return Image.open(buffer).convert("RGB")


def qrcode_info(text, ec_index=1):
    """返回 (版本, 是否 Micro, 模块数)，给界面显示。"""
    level = EC_KEYS[max(0, min(len(EC_KEYS) - 1, ec_index))]
    code = segno.make(text, error=level)
    version = str(code.version)
    return version, version.startswith("M"), code.symbol_size(scale=1, border=0)[0]


def decode_image(pil_image):
    """识别单张图片，返回 (结果列表, 错误信息)。

    结果列表的每项是 {"text", "format"}。zxing-cpp 只吃 1 或 3 通道，
    RGBA / 调色板图要先转 RGB。
    """
    if pil_image is None:
        return [], "没有图片"
    try:
        image = normalize_image(pil_image)
    except Exception as error:
        return [], f"图片格式不支持：{error}"

    try:
        results = zxingcpp.read_barcodes(image)
    except Exception as error:
        return [], f"识别失败：{error}"

    found = []
    for item in results:
        text = item.text or ""
        if not text:
            continue
        found.append({
            "text": text,
            "format": str(item.format).replace("BarcodeFormat.", ""),
        })
    if not found:
        return [], "没有识别到二维码"
    return found, ""


def normalize_image(pil_image):
    """转成 zxing-cpp 能吃的 RGB 图。"""
    if pil_image.mode in ("RGBA", "LA", "P"):
        return pil_image.convert("RGB")
    if pil_image.mode == "L":
        return pil_image
    return pil_image.convert("RGB")


def decode_file(path):
    """识别图片文件。"""
    if not os.path.exists(path):
        return [], "文件不存在"
    try:
        with Image.open(path) as image:
            return decode_image(image.copy())
    except Exception as error:
        return [], f"无法打开图片：{error}"


def decode_bytes(data):
    """识别字节流（粘贴图片、剪贴板图片用）。"""
    try:
        with Image.open(io.BytesIO(data)) as image:
            return decode_image(image.copy())
    except Exception as error:
        return [], f"无法解析图片：{error}"


def image_to_bytes(pil_image):
    """PIL Image -> PNG 字节，用于写入剪贴板或存盘。"""
    buffer = io.BytesIO()
    pil_image.save(buffer, "PNG")
    return buffer.getvalue()


def guess_content_type(text):
    """猜内容类型，界面上给个提示，并决定要不要显示「打开链接」。"""
    stripped = text.strip()
    if stripped.startswith(("http://", "https://")):
        return "url"
    if stripped.startswith("WIFI:"):
        return "wifi"
    if stripped.startswith(("BEGIN:VCARD", "BEGIN:VEVENT")):
        return "card"
    if stripped.startswith("mailto:"):
        return "mail"
    if stripped.isdigit() and len(stripped) >= 10:
        return "number"
    if stripped.startswith("```") or stripped.count("\n") > 6:
        return "text"
    return "text"


TYPE_NAMES = {
    "url": "网址",
    "wifi": "WiFi 配置",
    "card": "名片/日程",
    "mail": "邮件地址",
    "number": "数字",
    "text": "文本",
}
