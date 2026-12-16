# -*- coding: utf-8 -*-
"""时间转换 / 加解密 / Base64转图片页面。

时间转换与加解密已移到「开发调试」一级标签下，Base64转图片同理。

时间转换 / 加解密 / Base64转图片
"""

import os
from datetime import datetime

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QPixmap
from PyQt5.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QRadioButton,
)

import app_config
import app_theme
from tools import crawler_core as core
from tools import crawler_crypto as crypto
from tools.panel_base import ToolPanel, refresh_badge


class FormatTimePage(ToolPanel):
    """时间转换：时间戳与日期互转，支持单个与批量。"""

    def __init__(self):
        super().__init__(
            "时间转换",
            "时间戳与日期互转；批量模式每行一条，单位可选秒或毫秒。",
        )

    def build_actions(self, header):
        header.add_button("时间戳 → 日期", self.stamp_to_date, "primary")
        header.add_button("日期 → 时间戳", self.date_to_stamp)
        header.add_button("用当前时间", self.use_now)
        header.add_button("复制结果", self.copy_output)
        header.add_button("清空", self.clear_all)

    def build_options(self, card):
        self.unit_combo = self.make_combo(["秒（10 位）", "毫秒（13 位）"], self.refresh_now)
        self.unit_combo.setFixedWidth(140)

        self.single_radio = QRadioButton("单个转换")
        self.single_radio.setChecked(True)
        self.single_radio.toggled.connect(self._on_mode_changed)
        self.batch_radio = QRadioButton("批量转换")
        self.add_row(card, "单位", self.unit_combo, self.single_radio, self.batch_radio)

        self.now_label = QLabel("—")
        self.now_label.setObjectName("Hint")
        card.body.addWidget(self.now_label)

        self.hint_label = QLabel("")
        self.hint_label.setObjectName("Hint")
        card.body.addWidget(self.hint_label)

        self.refresh_now()
        self._on_mode_changed()

    def _unit(self):
        return "ms" if self.unit_combo.currentIndex() == 1 else "s"

    def _on_mode_changed(self):
        if self.batch_radio.isChecked():
            self.hint_label.setText(
                "批量模式：每行一条。时间戳示例 1779940973；"
                "日期示例 2026-05-28 12:02:53"
            )
        else:
            self.hint_label.setText("单个模式：输入一条后点上方按钮转换")

    def refresh_now(self):
        stamp = int(datetime.now().timestamp())
        self.now_label.setText(
            f"当前时间戳：{stamp}（秒） / {stamp * 1000}（毫秒）　"
            f"当前时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
        )

    def use_now(self):
        self.input_edit.set_text(str(int(datetime.now().timestamp())))
        self.stamp_to_date()

    def stamp_to_date(self):
        text = self.input_edit.text()
        if not text.strip():
            self.set_status("请输入时间戳")
            return
        if self.batch_radio.isChecked():
            results, errors = core.batch_timestamp_to_datetime(text, self._unit())
            output = "\n".join(results)
            if errors:
                output += "\n\n【以下行转换失败】\n" + "\n".join(errors)
            self.done(output, f"批量转换 {len(results)} 条，失败 {len(errors)} 条")
            return
        try:
            result = core.timestamp_to_datetime(text.strip(), self._unit())
        except ValueError as error:
            self.fail(f"转换失败：{error}")
            return
        self.done(result, "已转为日期")

    def date_to_stamp(self):
        text = self.input_edit.text()
        if not text.strip():
            self.set_status("请输入日期时间")
            return
        if self.batch_radio.isChecked():
            results, errors = core.batch_datetime_to_timestamp(text, self._unit())
            output = "\n".join(results)
            if errors:
                output += "\n\n【以下行转换失败】\n" + "\n".join(errors)
            self.done(output, f"批量转换 {len(results)} 条，失败 {len(errors)} 条")
            return
        try:
            result = core.datetime_to_timestamp(text.strip(), self._unit())
        except ValueError as error:
            self.fail(f"转换失败：{error}")
            return
        self.done(str(result), "已转为时间戳")


class CryptoPage(ToolPanel):
    """加解密：对齐原站的算法、模式与填充。"""

    def __init__(self):
        super().__init__(
            "加解密",
            "AES/DES/3DES/RC2/RC4/RC4Drop/Blowfish/ChaCha20/Rabbit/SM4 "
            "与哈希、HMAC，支持 5 种模式、6 种填充。",
        )

    def build_actions(self, header):
        header.add_button("加密", self.do_encrypt, "primary")
        header.add_button("解密", self.do_decrypt)
        header.add_button("跑全部算法", self.do_all)
        header.add_button("复制结果", self.copy_output)
        header.add_button("清空", self.clear_all)

    def build_options(self, card):
        self.algo_combo = self.make_combo(crypto.ALL_ALGOS, self.on_algo_changed)
        self.algo_combo.setFixedWidth(170)
        self.key_edit = QLineEdit(app_config.CRYPTO_DEFAULT_KEY)
        self.key_edit.setPlaceholderText("秘钥")
        self.iv_edit = QLineEdit(app_config.CRYPTO_DEFAULT_IV)
        self.iv_edit.setPlaceholderText("IV / Nonce")
        self.add_row(card, "算法", self.algo_combo,
                     "Key", self.key_edit, "IV", self.iv_edit)

        self.mode_combo = self.make_combo(crypto.MODES, self.on_mode_changed)
        self.mode_combo.setFixedWidth(90)
        self.padding_combo = self.make_combo(crypto.PADDINGS)
        self.padding_combo.setFixedWidth(130)
        self.in_combo = self.make_combo(crypto.ENCODINGS)
        self.in_combo.setCurrentText("Utf8")
        self.in_combo.setFixedWidth(130)
        self.out_combo = self.make_combo(crypto.ENCODINGS)
        self.out_combo.setCurrentText("Base64")
        self.out_combo.setFixedWidth(130)
        self.add_row(card, "模式", self.mode_combo, "填充", self.padding_combo,
                     "输入格式", self.in_combo, "输出格式", self.out_combo)

        self.key_format_combo = self.make_combo(["Utf8", "Hex", "Base64", "Latin1"])
        self.key_format_combo.setFixedWidth(110)
        self.iv_format_combo = self.make_combo(["Utf8", "Hex", "Base64", "Latin1"])
        self.iv_format_combo.setFixedWidth(110)
        self.add_row(card, "Key 格式", self.key_format_combo,
                     "IV 格式", self.iv_format_combo)

        row = QHBoxLayout()
        self.badge = QLabel("—")
        self.badge.setObjectName("Badge")
        row.addWidget(self.badge)
        row.addStretch(1)
        card.body.addLayout(row)

        self.on_algo_changed()

    def on_algo_changed(self):
        """按算法类型开关不适用的选项，并把说法写到状态条。

        哈希与编码类的输入永远是文本，把「输入格式」锁成 Utf8。
        否则用户从 AES 切到 MD5 时，残留的 Base64 输入格式会让哈希
        算出一个空结果，且看不出哪里错了。
        """
        algo = self.algo_combo.currentText()
        is_block = algo in crypto.BLOCK_CIPHERS
        is_hash = crypto.is_hash(algo)
        is_hmac = algo in crypto.HMAC_ALGOS
        is_encoding = crypto.is_encoding(algo)

        self.mode_combo.setEnabled(is_block)
        self.padding_combo.setEnabled(is_block)
        self.key_edit.setEnabled(not (is_encoding or is_hash))
        uses_iv = ((is_block and self.mode_combo.currentText() != "ECB")
                   or algo in ("ChaCha20", "Rabbit"))
        self.iv_edit.setEnabled(uses_iv)
        self.key_format_combo.setEnabled(not is_encoding)
        self.iv_format_combo.setEnabled(uses_iv)
        self.out_combo.setEnabled(not (is_hash or is_hmac))
        if is_hash or is_encoding:
            self.in_combo.setCurrentText("Utf8")
            self.in_combo.setEnabled(False)
        else:
            self.in_combo.setEnabled(True)
        if is_hash or is_hmac:
            self.out_combo.setCurrentText("Utf8")

        if is_hash:
            self.badge.setText("哈希算法：输入内容即可，Key 与输出格式不参与运算")
            kind = "warn"
        elif is_hmac:
            self.badge.setText("HMAC：需要 Key，输入内容参与计算，结果为十六进制")
            kind = "warn"
        elif is_encoding:
            self.badge.setText("编码算法：直接转换，不需要 Key")
            kind = "normal"
        elif algo in crypto.STREAM_CIPHERS:
            need = {"ChaCha20": "Key 16/32 字节，Nonce 8/12 字节",
                    "Rabbit": "Key 16 字节，IV 8 字节",
                    "RC4": "Key 任意长度", "RC4Drop": "Key 任意长度，丢弃前 768 字节"}
            self.badge.setText(f"流密码：{need.get(algo, '')}")
            kind = "normal"
        else:
            key_len = crypto.KEY_LENGTHS.get(algo, [])
            iv_len = crypto.IV_LENGTHS.get(algo, 0)
            self.badge.setText(
                f"分组密码：Key {('/'.join(str(n) for n in key_len))} 字节，"
                f"IV {iv_len} 字节"
            )
            kind = "normal"

        refresh_badge(self.badge, self.badge.text(), kind)

    def on_mode_changed(self):
        algo = self.algo_combo.currentText()
        uses_iv = ((algo in crypto.BLOCK_CIPHERS
                    and self.mode_combo.currentText() != "ECB")
                   or algo in ("ChaCha20", "Rabbit"))
        self.iv_edit.setEnabled(uses_iv)
        self.iv_format_combo.setEnabled(uses_iv)

    def _params(self):
        return {
            "mode": self.mode_combo.currentText(),
            "padding": self.padding_combo.currentText(),
            "key_format": self.key_format_combo.currentText(),
            "iv_format": self.iv_format_combo.currentText(),
        }

    def do_encrypt(self):
        algo = self.algo_combo.currentText()
        text = self.input_edit.text()
        if not text:
            self.set_status("请输入待加密的内容")
            return
        params = self._params()
        try:
            result = crypto.encrypt(
                algo, text,
                self.key_edit.text(), self.iv_edit.text(),
                params["mode"], params["padding"],
                self.in_combo.currentText(), self.out_combo.currentText(),
                params["key_format"], params["iv_format"],
            )
        except crypto.CryptoError as error:
            self.fail(str(error))
            return
        except Exception as error:
            self.fail(f"加密失败：{error}")
            return
        self.done(result, f"{algo} 加密完成")
        # 把输入/输出格式对调，方便紧接着点「解密」验证结果
        if crypto.is_cipher(algo):
            was_input = self.in_combo.currentText()
            was_output = self.out_combo.currentText()
            self.in_combo.setCurrentText(was_output)
            self.out_combo.setCurrentText(was_input)

    def do_decrypt(self):
        algo = self.algo_combo.currentText()
        text = self.input_edit.text()
        if not text:
            self.set_status("请输入待解密的内容")
            return
        params = self._params()
        try:
            result = crypto.decrypt(
                algo, text,
                self.key_edit.text(), self.iv_edit.text(),
                params["mode"], params["padding"],
                self.in_combo.currentText(), self.out_combo.currentText(),
                params["key_format"], params["iv_format"],
            )
        except crypto.CryptoError as error:
            self.fail(str(error))
            return
        except Exception as error:
            self.fail(f"解密失败：{error}")
            return
        self.done(result, f"{algo} 解密完成")

    def do_all(self):
        text = self.input_edit.text()
        if not text:
            self.set_status("请输入内容")
            return
        params = self._params()
        result = crypto.encrypt_all(
            text, self.key_edit.text(), self.iv_edit.text(),
            params["mode"], params["padding"], True,
            params["key_format"], params["iv_format"],
        )
        self.done(result, f"已跑完全部 {len(crypto.ALL_ALGOS)} 种算法")


class Base64ImgPage(ToolPanel):
    """Base64 转图片，带预览与保存。"""

    def __init__(self):
        super().__init__(
            "Base64转图片",
            "粘贴 Base64 或完整 data:image/...;base64, 内容，还原图片并预览。",
        )
        self.image_bytes = b""
        self.image_mime = ""

    def build_actions(self, header):
        header.add_button("转换并预览", self.do_convert, "primary")
        header.add_button("保存图片", self.save_image)
        header.add_button("复制 Base64", self.copy_base64)
        header.add_button("清空", self.clear_all)

    def build_options(self, card):
        row = QHBoxLayout()
        self.badge = QLabel("—")
        self.badge.setObjectName("Badge")
        row.addWidget(self.badge)
        row.addStretch(1)
        card.body.addLayout(row)

        self.preview = QLabel("图片预览会显示在这里")
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumHeight(180)
        self.preview.setStyleSheet(
            f"color: {app_theme.COLOR_TEXT_FAINT};"
            f"background: {app_theme.COLOR_WINDOW};"
            f"border: 1px dashed {app_theme.COLOR_BORDER};"
            "border-radius: 10px; padding: 10px;"
        )
        card.body.addWidget(self.preview)

    def do_convert(self):
        # 每次转换先清掉上一张图的状态，避免失败后「保存/复制」还操作旧图
        self.image_bytes = b""
        self.image_mime = ""
        try:
            raw, image_format, mime, note = core.base64_to_image(self.input_edit.text())
        except ValueError as error:
            self.fail(str(error))
            self.preview.clear()
            self.preview.setText("图片预览会显示在这里")
            return

        self.image_bytes = raw
        self.image_mime = mime

        pixmap = QPixmap()
        if not pixmap.loadFromData(raw):
            self.preview.clear()
            self.preview.setText("无法预览，但仍可保存原图")
            refresh_badge(self.badge, f"{image_format} · 无法预览", "warn")
            self.set_status("✗ 解码成功但 Qt 无法显示该格式，仍可保存")
        else:
            scaled = pixmap.scaled(560, 240, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            self.preview.setPixmap(scaled)
            refresh_badge(
                self.badge,
                f"{image_format} · {pixmap.width()}×{pixmap.height()} · "
                f"{len(raw) / 1024:.1f} KB",
                "ok",
            )
            self.set_status(f"✓ 已还原 {image_format} 图片")

        info = (
            f"格式：{image_format}（{mime}）\n"
            f"字节数：{len(raw)}\n"
            f"尺寸：{pixmap.width() if not pixmap.isNull() else '未知'}"
            f" x {pixmap.height() if not pixmap.isNull() else '未知'}\n"
            f"文件头：{raw[:16].hex(' ')}"
        )
        if note:
            info += f"\n\n注意：{note}"
        self.output_edit.set_text(info)

    def save_image(self):
        if not self.image_bytes:
            self.set_status("请先转换出图片")
            return
        ext = core.guess_image_ext(self.image_mime)
        default = f"image_{datetime.now().strftime('%Y%m%d_%H%M%S')}{ext}"
        path, _ = QFileDialog.getSaveFileName(
            self, "保存图片", default, "图片文件 (*.png *.jpg *.gif *.bmp *.webp)"
        )
        if not path:
            return
        try:
            with open(path, "wb") as file:
                file.write(self.image_bytes)
            self.set_status(f"✓ 已保存：{os.path.basename(path)}")
        except Exception as error:
            QMessageBox.warning(self, "保存失败", str(error))

    def copy_base64(self):
        import base64

        if not self.image_bytes:
            self.set_status("请先转换出图片")
            return
        from PyQt5.QtWidgets import QApplication

        QApplication.clipboard().setText(
            base64.b64encode(self.image_bytes).decode()
        )
        self.set_status("已复制纯 Base64（不含 data URI 前缀）")

    def clear_all(self):
        self.input_edit.clear()
        self.output_edit.clear()
        self.image_bytes = b""
        self.preview.clear()
        self.preview.setText("图片预览会显示在这里")
        self.badge.setText("—")
        self.set_status("已清空")
