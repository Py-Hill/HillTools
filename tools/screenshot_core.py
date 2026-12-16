# -*- coding: utf-8 -*-
"""快捷键截图的数据层：截全屏、颜色换算、取色板、OCR、保存。

截图覆盖**所有显示器**：逐屏 grabWindow 再拼到一张按逻辑坐标排布的画布上。
高 DPI 缩放下 grabWindow 给的是物理像素，所以绘制时统一缩放到逻辑尺寸 ——
这样鼠标坐标（逻辑）和图像坐标对得上，取色不会取错地方。
"""

import asyncio
import colorsys
import json
import os
import time

from PyQt5.QtCore import QBuffer, QIODevice, QRect, Qt
from PyQt5.QtGui import QColor, QImage, QPainter
from PyQt5.QtWidgets import QApplication

import app_config

SETTINGS_FILE = os.path.join(app_config.DATA_DIR, "screenshot.json")
PALETTE_FILE = os.path.join(app_config.DATA_DIR, "palette.json")
PALETTE_LIMIT = 60

# 保存决策。ask = 每次问，其它三种是直接执行。
ACTIONS = [
    ("ask", "每次询问（保存 / 复制 / 丢弃）"),
    ("copy", "直接复制到剪贴板并关闭"),
    ("save", "直接保存到图片目录并关闭"),
    ("discard", "直接丢弃"),
]


# ---------------- 颜色 ----------------
def rgb_to_hex(rgb):
    return "#%02X%02X%02X" % (rgb[0], rgb[1], rgb[2])


def rgb_to_hsl(rgb):
    """返回 (h, s, l)，h 是 0-360，s/l 是 0-100 的整数。"""
    h, l, s = colorsys.rgb_to_hls(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)
    return round(h * 360), round(s * 100), round(l * 100)


def describe_color(color):
    """把一个 QColor 整理成界面要显示的三行文字。"""
    rgb = (color.red(), color.green(), color.blue())
    h, s, l = rgb_to_hsl(rgb)
    return {
        "hex": rgb_to_hex(rgb),
        "rgb": "rgb(%d, %d, %d)" % rgb,
        "hsl": "hsl(%d, %d%%, %d%%)" % (h, s, l),
        "rgb_tuple": rgb,
    }


# ---------------- 截屏 ----------------
def virtual_geometry():
    """所有显示器组成的矩形（逻辑坐标）。"""
    screen = QApplication.primaryScreen()
    if screen is None:
        return QRect(0, 0, 1920, 1080)
    return screen.virtualGeometry()


def grab_virtual_desktop():
    """把整个虚拟桌面截成一张图，返回 (QImage, QRect)。

    图像尺寸就是虚拟桌面的逻辑尺寸 —— QPainter 会把每块屏幕的物理像素图
    缩放到对应位置，所以高 DPI 下取色坐标依然是对的。
    """
    rect = virtual_geometry()
    canvas = QImage(rect.size(), QImage.Format_ARGB32)
    canvas.fill(Qt.black)

    painter = QPainter(canvas)
    for screen in QApplication.screens():
        geometry = screen.geometry()
        pixmap = screen.grabWindow(0)
        if pixmap.isNull():
            continue
        target = QRect(
            geometry.x() - rect.x(), geometry.y() - rect.y(),
            geometry.width(), geometry.height(),
        )
        painter.drawImage(target, pixmap.toImage())
    painter.end()
    return canvas, rect


# ---------------- OCR ----------------
class OcrError(Exception):
    """OCR 不可用或识别失败，消息直接展示给用户。"""


def _ocr_image_sync(png_bytes):
    from winsdk.windows.graphics.imaging import BitmapDecoder
    from winsdk.windows.media.ocr import OcrEngine
    from winsdk.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    async def run():
        stream = InMemoryRandomAccessStream()
        writer = DataWriter(stream)
        writer.write_bytes(png_bytes)
        await writer.store_async()
        await writer.flush_async()
        stream.seek(0)

        decoder = await BitmapDecoder.create_async(stream)
        bitmap = await decoder.get_software_bitmap_async()
        engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            raise OcrError("系统没有装 OCR 语言包（设置 → 时间和语言 → 语言 → 添加中文识别）")
        result = await engine.recognize_async(bitmap)
        return [line.text for line in result.lines if line.text.strip()]

    return asyncio.run(run())


def ocr_image(image):
    """识别一张 QImage 里的文字，返回逐行字符串。

    Windows 自带的 OCR（Windows.Media.Ocr）是离线的，不用装 tesseract、
    也不用联网。识别语言跟随系统语言包，中文系统就是中英混排。
    """
    try:
        import winsdk  # noqa: F401
    except Exception:
        raise OcrError("缺少 winsdk，无法使用系统 OCR（pip install winsdk）")

    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    png = bytes(buffer.data())
    buffer.close()
    if not png:
        raise OcrError("截图内容为空")
    try:
        return _ocr_image_sync(png)
    except OcrError:
        raise
    except Exception as error:
        raise OcrError("OCR 识别失败：%s" % error)


# ---------------- 取色板 ----------------
class PaletteStore:
    """取色历史。像收藏夹一样存本地 JSON，最多 60 条，重复色不重复记。"""

    def __init__(self, path=None):
        self.path = path or PALETTE_FILE
        self.colors = []
        self.load()

    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            items = data.get("colors") if isinstance(data, dict) else data
            self.colors = [str(item) for item in items or [] if str(item).startswith("#")]
        except (OSError, ValueError):
            self.colors = []

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            temp = self.path + ".tmp"
            with open(temp, "w", encoding="utf-8") as handle:
                json.dump({"colors": self.colors}, handle, ensure_ascii=False, indent=2)
            os.replace(temp, self.path)
        except OSError:
            pass

    def add(self, hex_color, limit=PALETTE_LIMIT):
        """加到最前面；已经有同一个色就把它提到最前。"""
        hex_color = hex_color.upper() if hex_color.startswith("#") else "#" + hex_color.upper()
        if hex_color in self.colors:
            self.colors.remove(hex_color)
        self.colors.insert(0, hex_color)
        del self.colors[limit:]
        self.save()
        return hex_color

    def remove(self, hex_color):
        if hex_color in self.colors:
            self.colors.remove(hex_color)
            self.save()

    def clear(self):
        self.colors.clear()
        self.save()


# ---------------- 设置 ----------------
DEFAULT_SETTINGS = {
    "default_action": "ask",
    "pen_color": "#FF3B30",
    "pen_width": 3,
    "text_color": "#FF3B30",
    "text_size": 18,
}


class CaptureSettings:
    """截图工具的偏好：保存决策、标注颜色、文字大小。"""

    def __init__(self, path=None):
        self.path = path or SETTINGS_FILE
        self.values = dict(DEFAULT_SETTINGS)
        self.load()

    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                for key, default in DEFAULT_SETTINGS.items():
                    value = data.get(key, default)
                    if isinstance(default, int) and not isinstance(value, int):
                        value = default
                    self.values[key] = value
        except (OSError, ValueError):
            pass

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            temp = self.path + ".tmp"
            with open(temp, "w", encoding="utf-8") as handle:
                json.dump(self.values, handle, ensure_ascii=False, indent=2)
            os.replace(temp, self.path)
        except OSError:
            pass

    def get(self, key):
        return self.values.get(key, DEFAULT_SETTINGS.get(key))

    def set(self, key, value):
        self.values[key] = value
        self.save()


# ---------------- 保存 ----------------
def default_save_dir():
    pictures = os.path.join(os.path.expanduser("~"), "Pictures")
    if not os.path.isdir(pictures):
        pictures = os.path.expanduser("~")
    return os.path.join(pictures, "HillTools截图")


def suggest_filename():
    return "截图_%s.png" % time.strftime("%Y%m%d_%H%M%S")


def save_image(image, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    extension = os.path.splitext(path)[1].lower()
    image_format = "JPEG" if extension in (".jpg", ".jpeg") else "PNG"
    if not image.save(path, image_format):
        raise OSError("写入图片失败：%s" % path)
    return path


# ---------------- 文字排版 ----------------
def draw_text_block(painter, text, position, color, size):
    """在标注层上写字。用默认字体，保证中文不出方块。"""
    from PyQt5.QtGui import QFont

    font = QFont()
    font.setPointSize(size)
    painter.setFont(font)
    painter.setPen(QColor(color))
    painter.drawText(position, text)
