# -*- coding: utf-8 -*-
"""证书与密钥页面。

左边粘贴内容（证书 / CSR / 私钥 / 公钥，自动识别类型），右边用页签看详情。
顶部页签分成两大块：解析查看、工具操作（格式转换、链校验、生成）。

解析不重：证书都是几 KB 的文本，主线程直接算，不用开线程。
"""

import base64
import re

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from cryptography.hazmat.primitives import serialization

import app_theme
from tools import cert_core
from tools.panel_base import CodeEdit, make_badge, refresh_badge
from widgets import Card, KeyValueTree, PageHeader, make_item

# 生成密钥时的算法选项：(显示名, 内部标识)
KEY_ALGORITHMS = [("RSA 2048", "rsa"), ("RSA 4096", "rsa4096"),
                  ("EC P-256", "ec256"), ("EC P-384", "ec384"),
                  ("Ed25519", "ed25519"), ("Ed448", "ed448")]

ALGORITHM_PARAMS = {
    "rsa": ("rsa", 2048, "secp256r1"),
    "rsa4096": ("rsa", 4096, "secp256r1"),
    "ec256": ("ec", 256, "secp256r1"),
    "ec384": ("ec", 256, "secp384r1"),
    "ed25519": ("ed25519", 0, ""),
    "ed448": ("ed448", 0, ""),
}


class CertPage(QWidget):
    """证书与密钥工具。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.result = None       # 最近一次解析结果
        self.parsed_key = None   # 已解出密码的私钥
        self._build_ui()

    # ---------------- 界面 ----------------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(12)

        header = PageHeader(
            "证书与密钥",
            "粘贴 X509 证书 / CSR / 私钥 / 公钥（PEM 或 DER），自动识别类型并解析。"
            "也支持格式互转、链校验与自签证书生成。", self)
        self.header = header
        self.parse_button = header.add_button("解析", self.do_parse, "primary")
        self.open_button = header.add_button("打开文件", self.open_file)
        self.copy_button = header.add_button("复制结果", self.copy_result)
        self.clear_button = header.add_button("清空", self.clear_all)
        layout.addWidget(header)

        split = QHBoxLayout()
        split.setSpacing(12)
        split.addWidget(self._build_input(), 4)
        split.addWidget(self._build_output(), 6)
        layout.addLayout(split, 1)

        self.status_label = QLabel("就绪")
        self.status_label.setObjectName("PageDesc")
        layout.addWidget(self.status_label)

    def _build_input(self):
        card = Card(self, padding=12, spacing=8)
        row = QHBoxLayout()
        row.setSpacing(8)
        title = QLabel("输入")
        title.setObjectName("SectionTitle")
        row.addWidget(title)
        row.addStretch(1)
        self.kind_badge = make_badge("等待输入")
        row.addWidget(self.kind_badge)
        card.body.addLayout(row)

        self.input_edit = CodeEdit("在此粘贴证书 / CSR / 私钥 / 公钥…")
        self.input_edit.setAcceptDrops(True)
        card.body.addWidget(self.input_edit, 1)

        # 加密私钥才需要密码
        pass_row = QHBoxLayout()
        pass_row.setSpacing(8)
        pass_label = QLabel("私钥密码")
        pass_label.setObjectName("FieldLabel")
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.password_edit.setPlaceholderText("仅加密私钥需要")
        pass_row.addWidget(pass_label)
        pass_row.addWidget(self.password_edit, 1)
        card.body.addLayout(pass_row)
        return card

    def _build_output(self):
        card = Card(self, padding=0)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("ResultTabs")

        self.basic_tree = KeyValueTree()
        self.extra_tree = KeyValueTree()
        self.raw_edit = CodeEdit("原始 PEM", read_only=True)

        self.tabs.addTab(self.basic_tree, "基本信息")
        self.tabs.addTab(self.extra_tree, "扩展")
        self.tabs.addTab(self.raw_edit, "原始内容")
        self.tabs.addTab(self._build_convert_tab(), "格式转换")
        self.tabs.addTab(self._build_chain_tab(), "链校验")
        self.tabs.addTab(self._build_generate_tab(), "生成")
        card.body.addWidget(self.tabs)
        return card

    def _build_convert_tab(self):
        """格式转换页签。"""
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(12, 12, 12, 12)
        box.setSpacing(10)

        hint = QLabel("把当前输入在 PEM / DER(Base64) / SSH 公钥 之间转换。")
        hint.setObjectName("Hint")
        box.addWidget(hint)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.convert_combo = QComboBox()
        self.convert_combo.addItems([
            "PEM -> DER (Base64 文本)",
            "DER (Base64 文本) -> PEM",
            "公钥 -> SSH 单行格式",
            "证书 -> 仅提取公钥 (PEM)",
            "私钥 -> 公钥 (PEM)",
        ])
        row.addWidget(self.convert_combo, 1)
        self.convert_button = QPushButton("转换")
        self.convert_button.setProperty("variant", "primary")
        self.convert_button.clicked.connect(self.do_convert)
        row.addWidget(self.convert_button)
        box.addLayout(row)

        box.addWidget(self._make_convert_check_row())
        self.convert_edit = CodeEdit("转换结果会显示在这里", read_only=True)
        box.addWidget(self.convert_edit, 1)
        self.convert_copy = QPushButton("复制转换结果")
        self.convert_copy.clicked.connect(self.copy_convert)
        box.addWidget(self.convert_copy, alignment=Qt.AlignRight)
        return page

    def _make_convert_check_row(self):
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.encrypt_check = QCheckBox("导出私钥时加密")
        layout.addWidget(self.encrypt_check)
        self.export_password = QLineEdit()
        self.export_password.setEchoMode(QLineEdit.Password)
        self.export_password.setPlaceholderText("导出密码（勾选加密时使用）")
        layout.addWidget(self.export_password, 1)
        return row

    def _build_chain_tab(self):
        """链校验页签。"""
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(12, 12, 12, 12)
        box.setSpacing(10)

        hint = QLabel("在「基本信息」里放叶子证书，这里一行一个颁发者证书（含中间证书与根），"
                      "点下方按钮校验签名链。")
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        box.addWidget(hint)

        self.chain_edit = CodeEdit("每行一个 PEM 证书，或用 -----BEGIN----- 分隔的多段 PEM…")
        box.addWidget(self.chain_edit, 1)

        row = QHBoxLayout()
        row.setSpacing(8)
        button = QPushButton("校验签名链")
        button.setProperty("variant", "primary")
        button.clicked.connect(self.do_verify_chain)
        row.addWidget(button)
        row.addStretch(1)
        box.addLayout(row)

        self.chain_table = QTableWidget(0, 2)
        self.chain_table.setHorizontalHeaderLabels(["层级", "结果"])
        self.chain_table.verticalHeader().setVisible(False)
        self.chain_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.chain_table.setAlternatingRowColors(True)
        self.chain_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.Stretch)
        self.chain_table.setColumnWidth(0, 90)
        box.addWidget(self.chain_table, 1)
        return page

    def _build_generate_tab(self):
        """生成页签：密钥对 / 自签证书 / CSR。"""
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(12, 12, 12, 12)
        box.setSpacing(10)

        form = Card(page, padding=12, spacing=8)
        self.subject_edit = QLineEdit("CN=example.com,O=Demo,C=CN")
        self.subject_edit.setPlaceholderText("CN=example.com,O=Demo,C=CN")
        self.san_edit = QLineEdit("example.com,www.example.com")
        self.san_edit.setPlaceholderText("SAN，逗号分隔；IP 会自动识别")
        self.algorithm_combo = QComboBox()
        self.algorithm_combo.addItems([name for name, _ in KEY_ALGORITHMS])
        self.days_spin = QSpinBox()
        self.days_spin.setRange(1, 36500)
        self.days_spin.setValue(365)
        self.days_spin.setSuffix(" 天")
        self.ca_check = QCheckBox("作为 CA 证书")

        form.body.addLayout(self._row("主体", self.subject_edit))
        form.body.addLayout(self._row("SAN（域名/IP）", self.san_edit))
        form.body.addLayout(self._row("密钥算法", self.algorithm_combo,
                                      "有效期", self.days_spin,
                                      self.ca_check))
        box.addWidget(form)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        for text, callback, variant in (
                ("只生成密钥对", self.do_generate_key, None),
                ("生成自签证书", self.do_generate_cert, "primary"),
                ("生成 CSR", self.do_generate_csr, None)):
            button = QPushButton(text)
            if variant:
                button.setProperty("variant", variant)
            button.clicked.connect(callback)
            buttons.addWidget(button)
        buttons.addStretch(1)
        box.addLayout(buttons)

        self.generate_edit = CodeEdit("生成结果会显示在这里", read_only=True)
        box.addWidget(self.generate_edit, 1)

        copy_row = QHBoxLayout()
        copy_row.addStretch(1)
        self.generate_copy = QPushButton("复制生成结果")
        self.generate_copy.clicked.connect(self.copy_generate)
        copy_row.addWidget(self.generate_copy)
        box.addLayout(copy_row)
        return page

    def _row(self, *widgets):
        """一行表单：字符串是标签。"""
        layout = QHBoxLayout()
        layout.setSpacing(8)
        for widget in widgets:
            if isinstance(widget, str):
                label = QLabel(widget)
                label.setObjectName("FieldLabel")
                layout.addWidget(label)
            else:
                layout.addWidget(widget)
        layout.addStretch(1)
        return layout

    # ---------------- 解析 ----------------
    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择证书或密钥文件", "",
            "证书与密钥 (*.pem *.crt *.cer *.der *.key *.csr *.pub);;所有文件 (*)")
        if not path:
            return
        try:
            with open(path, "rb") as handle:
                raw = handle.read()
        except OSError as error:
            self.fail("读取失败：%s" % error)
            return
        # DER 是二进制，按文本读会被替换字符破坏；转成 Base64 文本，
        # 后面的解析链路本来就支持「PEM 或 Base64 文本」两种输入。
        textual = raw.lstrip().startswith(b"-----") or (
            b"\x00" not in raw
            and path.lower().endswith((".pem", ".crt", ".key", ".csr", ".pub", ".txt")))
        if textual:
            text = raw.decode("utf-8", errors="replace")
        else:
            text = base64.b64encode(raw).decode("ascii")
        self.input_edit.set_text(text)
        self.do_parse()

    def do_parse(self):
        text = self.input_edit.text()
        if not text.strip():
            self.fail("请先粘贴或打开证书内容")
            return
        password = self.password_edit.text()
        try:
            kind, kind_text = cert_core.detect_kind(text)
            refresh_badge(self.kind_badge, kind_text, "ok" if kind != "unknown"
                          else "warn")
            if kind == "unknown":
                self.fail("无法识别格式。支持 X509 证书、CSR、私钥、公钥（PEM/DER）。")
                return
            result = cert_core.describe(text)
            # 加密私钥带密码时，先解密再解析一次
            if result["kind"] == "private_key_encrypted" and password:
                key = cert_core.load_private_key(text, password)
                self.parsed_key = key
                result["basic"] = cert_core.private_key_info(key)
                result["pem"] = cert_core.export_private_pem(key)
                refresh_badge(self.kind_badge, "私钥（已解密）", "ok")
            elif result["kind"] == "private_key":
                self.parsed_key = cert_core.load_private_key(text)
            else:
                self.parsed_key = None
        except cert_core.CertError as error:
            self.fail(str(error))
            return

        self.result = result
        self.render(result)
        self.set_status("解析成功：%s" % result["kind_text"])

    def render(self, result):
        self.basic_tree.set_sections([("基本信息", result["basic"])])
        if result["extra"]:
            self.extra_tree.set_sections([("扩展", result["extra"])])
        else:
            self.extra_tree.set_sections([("扩展", [("说明", "该对象没有扩展项")])])
        self.raw_edit.set_text(result["pem"] or "（无原始内容）")

    # ---------------- 格式转换 ----------------
    def do_convert(self):
        if self.result is None:
            self.fail("请先解析一次")
            return
        choice = self.convert_combo.currentText()
        text = self.input_edit.text()
        try:
            if choice.startswith("PEM -> DER"):
                output = cert_core.pem_to_der_text(text)
            elif choice.startswith("DER"):
                label = "CERTIFICATE"
                if self.result["kind"] == "csr":
                    label = "CERTIFICATE REQUEST"
                elif self.result["kind"] == "public_key":
                    label = "PUBLIC KEY"
                elif self.result["kind"] == "private_key":
                    label = "PRIVATE KEY"
                elif self.result["kind"] == "private_key_encrypted":
                    label = "ENCRYPTED PRIVATE KEY"
                output = cert_core.der_text_to_pem(text, label)
            elif choice.startswith("公钥 -> SSH"):
                key = cert_core.load_public_key(text)
                output = cert_core.to_ssh_public(key)
            elif choice.startswith("证书 -> 仅提取公钥"):
                cert = cert_core.load_certificate(text)
                output = cert_core.export_public_pem(cert.public_key())
            elif choice.startswith("私钥 -> 公钥"):
                key = cert_core.load_private_key(text, self.password_edit.text())
                output = cert_core.export_public_pem(key.public_key())
            else:
                self.fail("未知的转换类型")
                return
        except cert_core.CertError as error:
            self.fail(str(error))
            return
        self.convert_edit.set_text(output)
        self.set_status("已转换：%s" % choice)

    def copy_convert(self):
        text = self.convert_edit.text()
        if not text.strip():
            self.set_status("没有可复制的转换结果")
            return
        QApplication.clipboard().setText(text)
        self.set_status("已复制转换结果")

    # ---------------- 链校验 ----------------
    def do_verify_chain(self):
        leaf = self.input_edit.text()
        if not leaf.strip():
            self.fail("请先在左侧放入叶子证书")
            return
        # 每个 PEM 块切成一段，允许整段粘贴
        blocks = re.findall(
            r"-----BEGIN [A-Z0-9 ]+-----.*?-----END [A-Z0-9 ]+-----",
            self.chain_edit.text(), re.S)
        if not blocks:
            blocks = [line for line in self.chain_edit.text().split("\n")
                      if line.strip()]
        try:
            results = cert_core.verify_chain(leaf, blocks)
        except cert_core.CertError as error:
            self.fail(str(error))
            return
        except Exception as error:
            self.fail("校验失败：%s" % error)
            return

        self.chain_table.setRowCount(len(results))
        for index, (level, text) in enumerate(results):
            color = None
            if text.startswith("✓"):
                color = app_theme.COLOR_SUCCESS
            elif text.startswith("✗"):
                color = app_theme.COLOR_DANGER
            self.chain_table.setItem(index, 0, make_item(level))
            self.chain_table.setItem(index, 1, make_item(text, color=color))
        self.chain_table.resizeColumnsToContents()
        self.set_status("链校验完成，共 %d 项" % len(results))

    # ---------------- 生成 ----------------
    def _algorithm_params(self):
        key = KEY_ALGORITHMS[self.algorithm_combo.currentIndex()][1]
        return ALGORITHM_PARAMS[key][0], ALGORITHM_PARAMS[key][1], \
            ALGORITHM_PARAMS[key][2]

    def do_generate_key(self):
        algorithm, bits, curve = self._algorithm_params()
        try:
            key = cert_core.generate_private_key(algorithm, bits or 2048, curve)
            text = cert_core.export_private_pem(key) + \
                cert_core.export_public_pem(key.public_key())
        except cert_core.CertError as error:
            self.fail(str(error))
            return
        self.generate_edit.set_text(text)
        self.set_status("已生成密钥对（%s）" % self.algorithm_combo.currentText())

    def do_generate_cert(self):
        algorithm, bits, curve = self._algorithm_params()
        try:
            cert = cert_core.make_certificate(
                self.subject_edit.text(), self.days_spin.value(),
                self.san_edit.text(), algorithm=algorithm, bits=bits or 2048,
                curve=curve, is_ca=self.ca_check.isChecked())
            text = cert.public_bytes(serialization.Encoding.PEM).decode("utf-8")
        except cert_core.CertError as error:
            self.fail(str(error))
            return
        except Exception as error:
            self.fail("生成失败：%s" % error)
            return
        self.generate_edit.set_text(text)
        self.set_status("已生成自签证书，有效期 %d 天" % self.days_spin.value())

    def do_generate_csr(self):
        algorithm, bits, curve = self._algorithm_params()
        try:
            key = cert_core.generate_private_key(algorithm, bits or 2048, curve)
            csr, _ = cert_core.make_csr(
                self.subject_edit.text(), self.san_edit.text(),
                key=key, algorithm=algorithm, bits=bits or 2048, curve=curve)
            # 生成的私钥必须一起给出来，否则用户拿到的 CSR 没有配套密钥，
            # 等证书签回来也没法部署。
            text = (cert_core.export_private_pem(key)
                    + csr.public_bytes(serialization.Encoding.PEM).decode("utf-8"))
        except cert_core.CertError as error:
            self.fail(str(error))
            return
        except Exception as error:
            self.fail("生成失败：%s" % error)
            return
        self.generate_edit.set_text(text)
        self.set_status("已生成 CSR 与配套私钥")

    def copy_generate(self):
        text = self.generate_edit.text()
        if not text.strip():
            self.set_status("没有可复制的内容")
            return
        QApplication.clipboard().setText(text)
        self.set_status("已复制生成结果")

    # ---------------- 通用 ----------------
    def copy_result(self):
        """把基本信息 + 扩展拼成文本复制。"""
        if self.result is None:
            self.set_status("还没有可复制的结果")
            return
        lines = ["【%s】" % self.result["kind_text"], ""]
        for title, items in (("基本信息", self.result["basic"]),
                             ("扩展", self.result["extra"])):
            if not items:
                continue
            lines.append("【%s】" % title)
            for key, value in items:
                lines.append("  %s：%s" % (key, value))
            lines.append("")
        lines.append("【原始内容】")
        lines.append(self.result["pem"])
        QApplication.clipboard().setText("\n".join(lines))
        self.set_status("已复制解析结果")

    def clear_all(self):
        self.input_edit.clear()
        self.password_edit.clear()
        self.chain_edit.clear()
        self.convert_edit.clear()
        self.generate_edit.clear()
        self.chain_table.setRowCount(0)
        self.result = None
        self.parsed_key = None
        for tree in (self.basic_tree, self.extra_tree):
            tree.clear()
        self.raw_edit.clear()
        refresh_badge(self.kind_badge, "等待输入", "normal")
        self.set_status("已清空")

    def fail(self, message):
        self.set_status("✗ %s" % message)
        refresh_badge(self.kind_badge, "解析失败", "danger")

    def set_status(self, text):
        self.status_label.setText(text)
