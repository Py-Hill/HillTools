# -*- coding: utf-8 -*-
"""Frida 脚本管理页面。

三个页签：
  脚本库  —— 内置模板 + 我的脚本，带语法高亮与本地持久化
  注入    —— 选设备/进程、attach 或 spawn、注入脚本、实时看输出
  速查    —— 常用命令与类名速查，复制即用

注入是异步的：frida 的消息回调发生在它自己的线程里，所以用 pyqtSignal
把输出转回主线程再往界面上写。直接跨线程改控件在 Qt 里会崩。
"""

import os
import threading
import time

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

import app_theme
from app_utils import now_text
from tools import frida_core as core
from tools.code_highlight import CodeHighlighter
from tools.panel_base import CodeEdit, make_badge, refresh_badge
from widgets import Card, PageHeader, make_item

# 速查内容：(分组, [(名称, 内容, 说明)])
CHEATSHEET = [
    ("常用命令", [
        ("列出设备", "frida-ls-devices", "看有哪些设备可用"),
        ("列出进程", "frida-ps -U", "USB 设备的进程列表（-U 是 USB）"),
        ("按名称找进程", "frida-ps -Ua", "只看有界面的应用"),
        ("启动并注入", "frida -U -f com.example.app -l script.js",
         "-f 是 spawn，进程会停在入口等你"),
        ("附加到运行中", "frida -U -n 应用名 -l script.js", "-n 按进程名附加"),
        ("附加到 PID", "frida -U -p 1234", "按 PID 附加"),
        ("自动加载脚本目录", "frida -U -f 包名 -l a.js -l b.js", "多个 -l 依次加载"),
        ("脱壳（内存 dump）", "frida-dexdump -U -f 包名",
         "需另装：pip install frida-dexdump"),
        ("查看已加载模块", "frida-trace -U -f 包名 -I libc.so", "追模块的导出调用"),
        ("追踪 Java 方法", "frida-trace -U -f 包名 -j '*!*certificate*'",
         "-j 按 Java 方法名匹配"),
    ]),
    ("变量替换", [
        ("应用包名", "{{PACKAGE}}", "在脚本里会被替换成下面填的包名"),
        ("模板占位符", "{{CLASS_NAME}} / {{METHOD_NAME}}", "模板里标注的变量"),
        ("未替换检查", "注入前会自动检查", "还有 {{XXX}} 没填会提示"),
    ]),
    ("常用 JS 片段", [
        ("Java 可用性", "Java.available", "判断是否可 Hook Java 层"),
        ("等待类加载", "Java.perform(function(){})", "所有 Java Hook 都要包在里面"),
        ("取类", "var C = Java.use('com.a.B');", "拿到类引用"),
        ("Hook 方法", "C.foo.overload('int').implementation = function(x){}",
         "指定重载写参数类型最稳"),
        ("调用原实现", "this.foo(x)", "或用 overload.call(this, ...)"),
        ("遍历重载", "C.foo.overloads.forEach(function(o){})", "不确定重载时用它"),
        ("Hook 构造", "C.$init.overload('int').implementation = function(){}",
         "构造函数是 $init"),
        ("查已加载类", "Java.enumerateLoadedClassesSync()", "返回字符串数组"),
        ("Native 导出地址", "Module.findExportByName('libc.so','open')", "找不到返回 null"),
        ("Native Hook", "Interceptor.attach(addr, {onEnter:function(a){}})", "改参数改 a[n]"),
        ("内存搜索", "Memory.scanSync(base, size, '41 42 43')", "按十六进制模式搜"),
        ("枚举内存段", "Process.enumerateRanges('rw-')", "只要可读写段"),
        ("读内存", "Memory.readUtf8String(ptr)", "ptr 是 NativePointer"),
        ("发消息回 Python", "send({k:'v'})", "Python 侧 on_message 收到"),
        ("主动报错", "throw new Error('x')", "会走 message 的 error 分支"),
    ]),
    ("常见绕过对象", [
        ("证书校验", "javax.net.ssl.X509TrustManager", "Java 层握手指信"),
        ("OkHttp 固定证书", "okhttp3.CertificatePinner", "check 方法"),
        ("主机名校验", "okhttp3.internal.tls.OkHostnameVerifier", "verify 恒真"),
        ("网络库入口", "javax.net.ssl.SSLContext", "init 里替换 TrustManager"),
        ("Root 探测", "java.io.File.exists", "判 /system/bin/su 之类"),
        ("命令执行", "java.lang.Runtime.exec", "检测常从这里跑 su"),
        ("调试检测", "android.os.Debug.isDebuggerConnected", "返回 false"),
        ("签名校验", "android.content.pm.PackageInfo", "signatures 可比对"),
        ("模拟器检测", "android.os.Build", "FINGERPRINT / MODEL / BRAND"),
        ("代理检测", "java.net.Proxy", "有些不走系统代理而是自己读"),
    ]),
]


class FridaPage(QWidget):
    """Frida 脚本管理。"""

    # frida 回调在别的线程，用信号转回主线程
    message_ready = pyqtSignal(str)
    inject_done = pyqtSignal(bool, str)
    selfcheck_done = pyqtSignal(bool, str)
    processes_ready = pyqtSignal(list)
    processes_failed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.alive = True
        self.scripts = core.load_scripts()
        self.current_index = -1
        self.session = None
        self.script = None
        self.target_pid = None
        self.injecting = False
        self.all_processes = []
        self.process_limit = 300       # 进程表最多列这么多，防超大列表拖慢界面

        self.message_ready.connect(self.append_output)
        self.inject_done.connect(self.on_inject_done)
        self.selfcheck_done.connect(self.on_selfcheck_done)
        self.processes_ready.connect(self.render_processes)
        self.processes_failed.connect(self.on_processes_failed)
        self._build_ui()
        self.reload_script_list()

    # ---------------- 界面 ----------------
    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*app_theme.PAGE_MARGIN)
        layout.setSpacing(12)

        header = PageHeader(
            "Frida 脚本管理",
            "内置常用脚本模板，也可管理自己的脚本；选好设备与进程即可注入，"
            "实时查看脚本输出。", self)
        self.header = header
        self.status_badge = make_badge("未连接")
        header.actions.addWidget(self.status_badge)
        self.refresh_button = header.add_button("刷新进程", self.reload_processes)
        layout.addWidget(header)

        self.tabs = QTabWidget()
        self.tabs.setObjectName("ResultTabs")
        self.tabs.addTab(self._build_library_tab(), "脚本库")
        self.tabs.addTab(self._build_inject_tab(), "注入")
        self.tabs.addTab(self._build_cheatsheet_tab(), "速查")
        layout.addWidget(self.tabs, 1)

        self.status_label = QLabel("就绪")
        self.status_label.setObjectName("PageDesc")
        layout.addWidget(self.status_label)

    def _build_library_tab(self):
        """脚本库：左边列表 + 右边编辑器。"""
        page = QWidget()
        box = QHBoxLayout(page)
        box.setContentsMargins(0, 10, 0, 0)
        box.setSpacing(10)

        # 左：脚本列表 + 模板下拉
        left = Card(page, padding=12, spacing=8)
        title = QLabel("脚本")
        title.setObjectName("SectionTitle")
        left.body.addWidget(title)

        self.script_list = QListWidget()
        self.script_list.setObjectName("ScriptList")
        self.script_list.currentRowChanged.connect(self.on_script_selected)
        left.body.addWidget(self.script_list, 1)

        self.new_button = QPushButton("新建脚本")
        self.new_button.clicked.connect(self.new_script)
        left.body.addWidget(self.new_button)

        template_title = QLabel("从模板新建")
        template_title.setObjectName("FieldLabel")
        left.body.addWidget(template_title)
        self.template_combo = QComboBox()
        for category in core.template_categories():
            for template in core.TEMPLATES:
                if template["category"] == category:
                    self.template_combo.addItem(
                        "[%s] %s" % (category, template["name"]), template["key"])
        self.template_combo.currentIndexChanged.connect(self.on_template_changed)
        left.body.addWidget(self.template_combo)
        self.template_hint = QLabel("")
        self.template_hint.setObjectName("Hint")
        self.template_hint.setWordWrap(True)
        left.body.addWidget(self.template_hint)

        self.template_button = QPushButton("用该模板新建")
        self.template_button.setProperty("variant", "primary")
        self.template_button.clicked.connect(self.new_from_template)
        left.body.addWidget(self.template_button)

        box.addWidget(left, 3)

        # 右：编辑器
        right = Card(page, padding=12, spacing=8)
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        name_label = QLabel("名称")
        name_label.setObjectName("FieldLabel")
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("脚本名称")
        name_row.addWidget(name_label)
        name_row.addWidget(self.name_edit, 1)
        right.body.addLayout(name_row)

        desc_row = QHBoxLayout()
        desc_row.setSpacing(8)
        desc_label = QLabel("说明")
        desc_label.setObjectName("FieldLabel")
        self.desc_edit = QLineEdit()
        self.desc_edit.setPlaceholderText("这个脚本做什么")
        desc_row.addWidget(desc_label)
        desc_row.addWidget(self.desc_edit, 1)
        right.body.addLayout(desc_row)

        self.editor = CodeEdit("在这里写 Frida 脚本（JavaScript）…")
        self.highlighter = CodeHighlighter(self.editor.document(), "javascript")
        right.body.addWidget(self.editor, 1)

        self.placeholder_label = QLabel("")
        self.placeholder_label.setObjectName("Hint")
        right.body.addWidget(self.placeholder_label)

        button_row = QHBoxLayout()
        button_row.setSpacing(8)
        self.save_button = QPushButton("保存")
        self.save_button.setProperty("variant", "primary")
        self.save_button.clicked.connect(self.save_current)
        button_row.addWidget(self.save_button)
        self.delete_button = QPushButton("删除")
        self.delete_button.clicked.connect(self.delete_current)
        button_row.addWidget(self.delete_button)
        self.to_inject_button = QPushButton("拿去注入")
        self.to_inject_button.clicked.connect(self.send_to_inject)
        button_row.addWidget(self.to_inject_button)
        button_row.addStretch(1)
        right.body.addLayout(button_row)

        box.addWidget(right, 7)
        return page

    def _build_inject_tab(self):
        """注入页签：上面设备/进程，下面脚本与输出。"""
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 10, 0, 0)
        box.setSpacing(10)

        # 顶部：设备 + 模式 + 搜索
        top = Card(page, padding=12, spacing=8)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self._label("设备"))
        self.device_combo = QComboBox()
        self.device_combo.setMinimumWidth(180)
        row.addWidget(self.device_combo)

        row.addWidget(self._label("方式"))
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["附加到进程 (attach)", "启动应用 (spawn)"])
        self.mode_combo.currentIndexChanged.connect(self.on_mode_changed)
        self.mode_combo.setMinimumWidth(170)
        row.addWidget(self.mode_combo)

        self.spawn_edit = QLineEdit()
        self.spawn_edit.setPlaceholderText("要启动的包名，如 com.example.app")
        self.spawn_edit.setVisible(False)
        row.addWidget(self.spawn_edit, 1)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜索进程名或 PID…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.textChanged.connect(self.filter_processes)
        row.addWidget(self.search_edit, 1)
        top.body.addLayout(row)

        self.process_table = QTableWidget(0, 2)
        self.process_table.setHorizontalHeaderLabels(["PID", "进程名"])
        self.process_table.verticalHeader().setVisible(False)
        self.process_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.process_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.process_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.process_table.setAlternatingRowColors(True)
        self.process_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.Stretch)
        self.process_table.setColumnWidth(0, 90)
        self.process_table.setMaximumHeight(190)
        top.body.addWidget(self.process_table)
        box.addWidget(top)

        # 中部：脚本 + 输出
        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(10)

        script_card = Card(page, padding=12, spacing=8)
        script_title = QLabel("注入的脚本")
        script_title.setObjectName("SectionTitle")
        script_card.body.addWidget(script_title)
        self.inject_edit = CodeEdit("从「脚本库」点「拿去注入」，或直接粘贴脚本…")
        self.inject_highlighter = CodeHighlighter(self.inject_edit.document(),
                                                  "javascript")
        script_card.body.addWidget(self.inject_edit, 1)

        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        self.inject_button = QPushButton("注入")
        self.inject_button.setProperty("variant", "primary")
        self.inject_button.clicked.connect(self.do_inject)
        action_row.addWidget(self.inject_button)
        self.detach_button = QPushButton("断开")
        self.detach_button.clicked.connect(self.do_detach)
        self.detach_button.setEnabled(False)
        action_row.addWidget(self.detach_button)
        self.selfcheck_button = QPushButton("自检拦截链路")
        self.selfcheck_button.setToolTip(
            "挂几个高频函数看计数器动不动。用来区分「脚本写错了」和"
            "「环境不让改目标进程内存」。")
        self.selfcheck_button.clicked.connect(self.do_self_check)
        action_row.addWidget(self.selfcheck_button)
        script_card.body.addLayout(action_row)

        self.kill_check = QCheckBox("断开时结束目标进程")
        script_card.body.addWidget(self.kill_check)

        splitter.addWidget(script_card)

        output_card = Card(page, padding=12, spacing=8)
        output_row = QHBoxLayout()
        output_row.setSpacing(8)
        output_title = QLabel("脚本输出")
        output_title.setObjectName("SectionTitle")
        output_row.addWidget(output_title, 1)
        self.clear_output_button = QPushButton("清空输出")
        self.clear_output_button.clicked.connect(self.clear_output)
        output_row.addWidget(self.clear_output_button)
        output_card.body.addLayout(output_row)

        self.output_edit = QPlainTextEdit()
        self.output_edit.setReadOnly(True)
        self.output_edit.setPlaceholderText("注入后脚本的 console.log 与 send 会显示在这里")
        self.output_edit.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.output_edit.setProperty("readOnly", "true")
        font = self.output_edit.font()
        font.setFamily(app_theme.FONT_MONO)
        font.setPointSize(9)
        self.output_edit.setFont(font)
        output_card.body.addWidget(self.output_edit, 1)

        splitter.addWidget(output_card)
        splitter.setSizes([600, 600])
        box.addWidget(splitter, 1)
        return page

    def _label(self, text):
        label = QLabel(text)
        label.setObjectName("FieldLabel")
        return label

    def _build_cheatsheet_tab(self):
        """速查页签：分组列出命令与片段，点一下复制。"""
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 10, 0, 0)
        box.setSpacing(10)

        hint = QLabel("点任意一行复制内容。命令可直接粘进终端，JS 片段可粘进脚本。")
        hint.setObjectName("Hint")
        box.addWidget(hint)

        self.cheat_table = QTableWidget(0, 4)
        self.cheat_table.setHorizontalHeaderLabels(["分组", "名称", "内容", "说明"])
        self.cheat_table.verticalHeader().setVisible(False)
        self.cheat_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.cheat_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.cheat_table.setAlternatingRowColors(True)
        header = self.cheat_table.horizontalHeader()
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        self.cheat_table.setColumnWidth(0, 110)
        self.cheat_table.setColumnWidth(1, 150)
        self.cheat_table.cellDoubleClicked.connect(self.copy_cheat)
        box.addWidget(self.cheat_table, 1)

        row = QHBoxLayout()
        row.addStretch(1)
        copy_button = QPushButton("复制选中行")
        copy_button.clicked.connect(lambda: self.copy_cheat(
            self.cheat_table.currentRow(), 0))
        row.addWidget(copy_button)
        box.addLayout(row)

        self._fill_cheatsheet()
        return page

    def _fill_cheatsheet(self):
        rows = []
        for category, items in CHEATSHEET:
            for name, content, desc in items:
                rows.append((category, name, content, desc))
        self.cheat_table.setRowCount(len(rows))
        for index, (category, name, content, desc) in enumerate(rows):
            self.cheat_table.setItem(index, 0, make_item(category))
            self.cheat_table.setItem(index, 1, make_item(name))
            self.cheat_table.setItem(index, 2, make_item(content, mono=True,
                                                         color=app_theme.COLOR_ACCENT))
            self.cheat_table.setItem(index, 3, make_item(desc))
        self.cheat_table.resizeColumnsToContents()
        self.cheat_table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.Stretch)
        self.cheat_table.horizontalHeader().setSectionResizeMode(
            3, QHeaderView.Stretch)

    def copy_cheat(self, row, column):
        item = self.cheat_table.item(row, 2)
        if item is None:
            return
        QApplication.clipboard().setText(item.text())
        self.set_status("已复制：%s" % item.text())

    # ---------------- 脚本库 ----------------
    def reload_script_list(self, select=0):
        self.script_list.blockSignals(True)
        self.script_list.clear()
        for script in self.scripts:
            item = QListWidgetItem(script["name"])
            item.setToolTip(script.get("desc") or script["name"])
            self.script_list.addItem(item)
        self.script_list.blockSignals(False)
        if self.scripts:
            row = max(0, min(select, len(self.scripts) - 1))
            self.script_list.setCurrentRow(row)
            self.on_script_selected(row)

    def on_script_selected(self, row):
        if row < 0 or row >= len(self.scripts):
            return
        # 切脚本前先把当前编辑的内容存回内存，免得切一下就丢
        self._stash_editor()
        self.current_index = row
        script = self.scripts[row]
        self.name_edit.setText(script["name"])
        self.desc_edit.setText(script.get("desc", ""))
        self.editor.set_text(script.get("source", ""))
        self.update_placeholder_hint()

    def _stash_editor(self):
        """把编辑器里的内容写回内存中的脚本（不落盘）。"""
        if 0 <= self.current_index < len(self.scripts):
            self.scripts[self.current_index]["source"] = self.editor.text()
            self.scripts[self.current_index]["name"] = \
                self.name_edit.text().strip() or self.scripts[self.current_index]["name"]
            self.scripts[self.current_index]["desc"] = self.desc_edit.text().strip()

    def new_script(self):
        self._stash_editor()
        self.scripts.append({
            "id": "script-%d" % (len(self.scripts) + 1),
            "name": "新脚本 %d" % (len(self.scripts) + 1),
            "desc": "",
            "source": core.template_by_key("empty")["source"],
            "created": now_text(),
            "updated": now_text(),
        })
        self.save_to_disk()
        self.reload_script_list(len(self.scripts) - 1)
        self.set_status("已新建脚本")

    def new_from_template(self):
        key = self.template_combo.currentData()
        template = core.template_by_key(key)
        if template is None:
            self.set_status("模板不存在")
            return
        self._stash_editor()
        self.scripts.append({
            "id": "script-%d" % (len(self.scripts) + 1),
            "name": template["name"],
            "desc": template["desc"],
            "source": template["source"],
            "created": now_text(),
            "updated": now_text(),
        })
        self.save_to_disk()
        self.reload_script_list(len(self.scripts) - 1)
        self.set_status("已从模板新建：%s" % template["name"])

    def on_template_changed(self):
        key = self.template_combo.currentData()
        template = core.template_by_key(key)
        if template is None:
            return
        variables = template.get("variables", [])
        if variables:
            names = "、".join("{{%s}}" % name for name, _, _ in variables)
            self.template_hint.setText(
                "%s\n需要替换的变量：%s" % (template["desc"], names))
        else:
            self.template_hint.setText(template["desc"])

    def update_placeholder_hint(self):
        """提示脚本里还有哪些占位符没填。"""
        missing = core.unfilled_placeholders(self.editor.text())
        if missing:
            self.placeholder_label.setText(
                "⚠ 还有未替换的占位符：%s" %
                "、".join("{{%s}}" % name for name in missing))
        else:
            self.placeholder_label.setText("")

    def save_current(self):
        """保存当前脚本到本地。"""
        if not (0 <= self.current_index < len(self.scripts)):
            self.set_status("没有选中的脚本")
            return
        name = self.name_edit.text().strip()
        if not name:
            self.set_status("✗ 请填写脚本名称")
            return
        self._stash_editor()
        self.scripts[self.current_index]["updated"] = now_text()
        ok, error = core.save_scripts(self.scripts)
        if not ok:
            self.set_status("✗ %s" % error)
            return
        row = self.current_index
        self.reload_script_list(row)
        self.set_status("已保存到 %s" % os.path.basename(core.SCRIPTS_FILE))

    def save_to_disk(self):
        ok, error = core.save_scripts(self.scripts)
        if not ok:
            self.set_status("✗ %s" % error)
        return ok

    def delete_current(self):
        if not (0 <= self.current_index < len(self.scripts)):
            return
        name = self.scripts[self.current_index]["name"]
        answer = QMessageBox.question(
            self, "删除脚本", "确定删除「%s」？此操作不可撤销。" % name,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        del self.scripts[self.current_index]
        self.current_index = -1
        self.save_to_disk()
        self.reload_script_list()
        self.set_status("已删除：%s" % name)

    def send_to_inject(self):
        """把编辑器内容送到注入页，并跳到那个页签。"""
        source = self.editor.text()
        if not source.strip():
            self.set_status("脚本内容为空")
            return
        self.inject_edit.set_text(source)
        self.tabs.setCurrentIndex(1)
        missing = core.unfilled_placeholders(source)
        if missing:
            self.set_status("已送到注入页；注意还有占位符未替换：%s"
                            % "、".join(missing))
        else:
            self.set_status("已送到注入页")

    # ---------------- 设备与进程 ----------------
    def reload_devices(self):
        """刷新设备下拉。尽量保住当前选中项，别每次都跳回第一个。"""
        previous = self.current_device_id() if self.device_combo.count() else "local"
        self.device_combo.blockSignals(True)
        self.device_combo.clear()
        devices = core.list_devices()
        if not devices:
            self.device_combo.addItem("（没有可用设备）", "local")
        else:
            for device in devices:
                label = "%s（%s）" % (device["name"], device["type"])
                self.device_combo.addItem(label, device["id"])
            index = self.device_combo.findData(previous)
            if index >= 0:
                self.device_combo.setCurrentIndex(index)
        self.device_combo.blockSignals(False)

    def current_device_id(self):
        """取当前选中的设备 id。每次都现读下拉框 —— 之前缓存成 self.device_id，
        结果用户换了设备但没点「刷新进程」，注入还是往老设备发。"""
        if self.device_combo.count() == 0:
            return "local"
        return self.device_combo.currentData() or "local"

    def reload_processes(self):
        """后台枚举进程：安卓设备上这一步可能要好几百毫秒。"""
        if not core.frida_available():
            self.set_status("✗ 没有安装 frida 库，无法枚举进程")
            return
        device_id = self.current_device_id()
        self.set_status("正在枚举进程…")
        threading.Thread(target=self._process_worker, args=(device_id,),
                         daemon=True).start()

    def _process_worker(self, device_id):
        try:
            rows = core.list_processes(device_id, self.process_limit)
        except Exception as error:
            if self.alive:
                self.processes_failed.emit(str(error))
            return
        if self.alive:
            self.processes_ready.emit(rows)

    def render_processes(self, rows):
        self.all_processes = rows
        self.filter_processes()
        self.set_status("已列出 %d 个进程" % len(rows))

    def on_processes_failed(self, message):
        self.set_status("✗ %s" % message)

    def filter_processes(self):
        keyword = self.search_edit.text().strip().lower()
        rows = [row for row in self.all_processes
                if not keyword or keyword in row["name"].lower()
                or keyword in str(row["pid"])]
        self.process_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            self.process_table.setItem(index, 0,
                                       make_item(row["pid"], sort_value=row["pid"]))
            self.process_table.setItem(index, 1, make_item(row["name"]))
        self.process_table.resizeColumnToContents(0)

    def on_mode_changed(self):
        spawn = self.mode_combo.currentIndex() == 1
        self.spawn_edit.setVisible(spawn)
        self.search_edit.setVisible(not spawn)

    def selected_target(self):
        """当前选中的注入目标：spawn 返回包名，attach 返回 PID。"""
        if self.mode_combo.currentIndex() == 1:
            package = self.spawn_edit.text().strip()
            if not package:
                return None, "请填写要启动的包名"
            return package, ""
        row = self.process_table.currentRow()
        if row < 0:
            return None, "请先在列表里选一个进程"
        item = self.process_table.item(row, 0)
        if item is None:
            return None, "选中的行没有 PID"
        return str(item.text()), ""

    # ---------------- 注入 ----------------
    def do_inject(self):
        if self.injecting:
            self.set_status("正在注入，请稍候…")
            return
        if not core.frida_available():
            self.set_status("✗ 没有安装 frida 库")
            return
        source = self.inject_edit.text()
        # 先查脚本再查目标：脚本与平台不匹配是最常见的白折腾，
        # 这时候纠结选没选进程没意义。
        device_id = self.current_device_id()
        target_kind = "local" if device_id in ("local", "") else "android"
        ok, notes = core.script_check(source, target_kind)
        if not ok:
            self.set_status("✗ %s" % notes[0])
            self.append_output("[✗] %s" % notes[0])
            return

        target, error = self.selected_target()
        if error:
            self.set_status("✗ %s" % error)
            return

        is_spawn = self.mode_combo.currentIndex() == 1

        self.injecting = True
        self.inject_button.setEnabled(False)
        self.inject_button.setText("注入中…")
        self.append_output("--- %s 开始注入 %s ---" % (now_text(), target))
        for note in notes:
            self.append_output("[提示] %s" % note)

        threading.Thread(target=self._inject_worker,
                         args=(device_id, target, is_spawn, source),
                         daemon=True).start()

    def _inject_worker(self, device_id, target, is_spawn, source):
        try:
            session, script, pid = core.start_session(
                device_id, target, is_spawn, source,
                on_message=self._on_frida_message,
                on_log=self._on_frida_log)
            if is_spawn:
                core.resume(device_id, pid)
            if self.alive:
                # 会话对象先落到属性上再发信号：信号是队列投递，主线程收到时
                # 这里早就写好了，不会有竞态。
                self._pending_session = (session, script, pid)
                self.inject_done.emit(True, str(pid))
        except Exception as error:
            if self.alive:
                self.inject_done.emit(False, str(error))

    def _on_frida_message(self, message, data):
        """frida 回调（非主线程）—— 只发信号，不碰控件。"""
        if self.alive:
            self.message_ready.emit(core.describe_message(message))

    def _on_frida_log(self, level, text):
        """console.log / console.error 走这条，同样在非主线程。"""
        if self.alive:
            self.message_ready.emit(core.describe_log(level, text))

    def on_inject_done(self, success, detail):
        self.injecting = False
        self.inject_button.setEnabled(True)
        self.inject_button.setText("注入")
        if not success:
            self.append_output("[✗] 注入失败：%s" % detail)
            self.set_status("✗ 注入失败：%s" % detail)
            refresh_badge(self.status_badge, "注入失败", "danger")
            return

        pending = getattr(self, "_pending_session", None)
        if pending:
            self.session, self.script, self.target_pid = pending
            self._pending_session = None
        self.detach_button.setEnabled(True)
        self.append_output("[✓] 注入成功，PID=%s。脚本输出会实时显示在下面。"
                           % detail)
        self.set_status("注入成功 (PID=%s)" % detail)
        refresh_badge(self.status_badge, "已连接 PID %s" % detail, "ok")

    def do_self_check(self):
        """在选中的进程上跑自检脚本，判断拦截链路是否真的通。

        单独开一条会话，用完立刻断 —— 不干扰当前正在注入的脚本。
        """
        if self.injecting:
            self.set_status("正在注入，稍后再自检")
            return
        if not core.frida_available():
            self.set_status("✗ 没有安装 frida 库")
            return
        target, error = self.selected_target()
        if error:
            self.set_status("✗ %s" % error)
            return
        if self.mode_combo.currentIndex() == 1:
            self.set_status("✗ 自检只能用在已运行的进程上，请切到「附加到进程」")
            return

        device_id = self.current_device_id()
        self.append_output("--- %s 开始自检（PID=%s）---" % (now_text(), target))
        self.set_status("正在自检…")
        self.selfcheck_button.setEnabled(False)
        threading.Thread(target=self._selfcheck_worker,
                         args=(device_id, target), daemon=True).start()

    def _selfcheck_worker(self, device_id, target):
        result = {}
        session = None
        try:
            session = core.get_device(device_id).attach(int(target))
            script = session.create_script(core.SELF_CHECK_SOURCE,
                                           name="HillTools-SelfCheck")
            script.on("message", lambda message, data: result.update(
                message.get("payload") or {}))
            script.load()
            # 自检脚本 1.5 秒后回消息，多等一会儿别抢跑
            deadline = time.time() + 4.0
            while time.time() < deadline and not result:
                time.sleep(0.1)
        except Exception as error:
            if self.alive:
                self.message_ready.emit("[✗] 自检失败：%s" % error)
                self.selfcheck_done.emit(False, "自检失败：%s" % error)
            return
        finally:
            if session is not None:
                try:
                    session.detach()
                except Exception:
                    pass

        ok, text = core.describe_self_check(result)
        if self.alive:
            for line in text.split(chr(10)):
                self.message_ready.emit(line)
            self.message_ready.emit("--- 自检结束 ---")
            self.selfcheck_done.emit(ok, text.split(chr(10))[0])

    def on_selfcheck_done(self, success, summary):
        self.selfcheck_button.setEnabled(True)
        if success:
            self.set_status("自检通过：拦截链路正常")
            refresh_badge(self.status_badge, "自检通过", "ok")
        else:
            self.set_status("✗ %s" % summary)
            refresh_badge(self.status_badge, "自检未通过", "danger")

    def do_detach(self):
        """断开：卸脚本、断会话，可选结束目标进程。"""
        pid = self.target_pid
        if self.script is not None:
            try:
                self.script.unload()
            except Exception:
                pass
            self.script = None
        if self.session is not None:
            try:
                self.session.detach()
            except Exception:
                pass
            self.session = None

        if self.kill_check.isChecked() and pid is not None:
            try:
                core.kill(self.current_device_id(), pid)
                self.append_output("[+] 已结束进程 %s" % pid)
            except Exception as error:
                self.append_output("[!] 结束进程失败：%s" % error)

        self.target_pid = None
        self.detach_button.setEnabled(False)
        refresh_badge(self.status_badge, "未连接", "normal")
        self.append_output("--- 已断开 ---")
        self.set_status("已断开")

    def append_output(self, text):
        self.output_edit.appendPlainText(text)

    def clear_output(self):
        self.output_edit.clear()
        self.set_status("已清空输出")

    # ---------------- 生命周期 ----------------
    def set_status(self, text):
        self.status_label.setText(text)

    def on_show(self):
        """进页面时刷新设备列表，并默认枚举一次进程 ——
        不然注入页签空着，用户还得先点一下「刷新进程」。
        """
        self.reload_devices()
        self.on_template_changed()
        if not self.all_processes:
            self.reload_processes()

    def stop(self):
        """关窗时断开会话，并阻止后台线程再发信号。"""
        self.alive = False
        if self.script is not None:
            try:
                self.script.unload()
            except Exception:
                pass
            self.script = None
        if self.session is not None:
            try:
                self.session.detach()
            except Exception:
                pass
            self.session = None
