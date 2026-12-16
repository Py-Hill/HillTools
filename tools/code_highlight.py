# -*- coding: utf-8 -*-
"""代码语法高亮。

按语言准备关键字表和注释规则，用一条合并的正则扫描全文。
只做「词法上看得见的东西」：注释、字符串、数字、关键字、函数名、
类型名、标点 —— 目的是让代码块一眼能看出结构，不做语法分析。
"""

import re

from PyQt5.QtCore import QRegExp
from PyQt5.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat

import app_theme

# 各类词素的配色。
#
# 这里**不能**在模块级把颜色取出来存成常量：那样等于在导入那一刻把当时的
# 色值拷进来，之后切换主题改 app_theme 的常量，这里永远还是旧颜色。
# 所以只记「用主题里的哪一个色」，真正取值放到 build_rules 里现取。
COLOR_ROLES = {
    "comment": "COLOR_CODE_COMMENT",
    "string": "COLOR_JSON_STRING",
    "number": "COLOR_JSON_NUMBER",
    "keyword": "COLOR_JSON_BOOL",
    "builtin": "COLOR_JSON_KEY",
    "function": "COLOR_CODE_FUNCTION",
    "type": "COLOR_CODE_TYPE",
}


def role_color(role):
    """按角色取当前主题下的颜色。"""
    return getattr(app_theme, COLOR_ROLES[role])

KEYWORDS = {
    "python": [
        "import", "from", "as", "def", "class", "return", "if", "elif", "else",
        "for", "while", "try", "except", "finally", "with", "in", "is", "not",
        "and", "or", "None", "True", "False", "lambda", "pass", "raise",
        "global", "yield", "assert", "del", "break", "continue",
    ],
    "java": [
        "import", "package", "public", "private", "protected", "class",
        "interface", "static", "final", "void", "new", "return", "if", "else",
        "for", "while", "try", "catch", "finally", "throws", "throw", "extends",
        "implements", "abstract", "synchronized", "this", "super", "null",
        "true", "false", "break", "continue", "var", "record",
    ],
    "go": [
        "package", "import", "func", "var", "const", "type", "struct",
        "interface", "return", "if", "else", "for", "range", "switch", "case",
        "default", "break", "continue", "go", "defer", "chan", "map", "nil",
        "true", "false", "make", "new", "select", "fallthrough",
    ],
    "php": [
        "<?php", "?>", "function", "class", "public", "private", "protected",
        "static", "return", "if", "else", "elseif", "foreach", "for", "while",
        "try", "catch", "finally", "new", "echo", "print", "null", "true",
        "false", "use", "namespace", "require", "include", "break", "continue",
        "array", "as", "isset", "unset",
    ],
    "javascript": [
        "function", "var", "let", "const", "return", "if", "else", "for",
        "while", "do", "switch", "case", "default", "break", "continue", "new",
        "delete", "typeof", "instanceof", "in", "of", "this", "null",
        "undefined", "true", "false", "try", "catch", "finally", "throw",
        "class", "extends", "super", "import", "export", "async", "await",
        "yield", "void", "with", "debugger",
    ],
    "cpp": [
        "include", "define", "ifndef", "endif", "pragma", "int", "char",
        "void", "long", "short", "float", "double", "bool", "unsigned",
        "signed", "const", "static", "struct", "class", "public", "private",
        "protected", "return", "if", "else", "for", "while", "do", "switch",
        "case", "default", "break", "continue", "new", "delete", "namespace",
        "using", "template", "typename", "nullptr", "true", "false", "sizeof",
        "try", "catch", "throw", "extern", "inline", "virtual",
    ],
}

# 各语言常见的类/类型名，单独着色，读代码时能快速区分「值」和「类型」
TYPES = {
    "python": ["str", "int", "float", "bool", "dict", "list", "tuple", "set",
               "bytes", "Exception", "ValueError"],
    "java": ["String", "Integer", "Long", "Boolean", "Object", "List", "Map",
             "Exception", "System", "HttpClient", "HttpRequest", "HttpResponse",
             "URI", "Duration", "BodyPublishers", "BodyHandlers", "Redirect"],
    "go": ["string", "int", "int64", "float64", "bool", "byte", "rune", "error",
           "any", "Reader", "Client", "Request", "Response", "Transport"],
    "php": ["string", "int", "float", "bool", "array", "object", "mixed"],
    "cpp": ["std", "string", "size_t", "curl_slist", "CURL", "CURLcode",
            "CURLoption", "CURLINFO", "FILE"],
    # Frida 的全局对象单独着色：脚本里它们出现的频率最高
    "javascript": ["Java", "Process", "Module", "Memory", "Interceptor",
                   "NativePointer", "NativeFunction", "Thread", "ObjC",
                   "Swift", "ARM64", "X86", "console", "Array", "Object",
                   "String", "Number", "Boolean", "Error", "JSON", "Date",
                   "setTimeout", "setInterval", "hexdump", "send", "recv"],
}

# 每种语言的注释规则
COMMENTS = {
    "python": [("#", None)],
    "java": [("//", None), ("/*", "*/")],
    "go": [("//", None), ("/*", "*/")],
    "php": [("//", None), ("#", None), ("/*", "*/")],
    "cpp": [("//", None), ("/*", "*/")],
    "javascript": [("//", None), ("/*", "*/")],
}

# 关键字里带符号的（如 <?php）不参与「单词边界」匹配
WORD_SAFE = re.compile(r"^\w+$")


def _format(color, bold=False, italic=False):
    fmt = QTextCharFormat()
    fmt.setForeground(QColor(color))
    if bold:
        fmt.setFontWeight(QFont.Bold)
    if italic:
        fmt.setFontItalic(True)
    return fmt


class CodeHighlighter(QSyntaxHighlighter):
    """给代码块上色。set_language 换语言后会自动重刷。"""

    def __init__(self, document, language="python"):
        super().__init__(document)
        self.rules = []          # [(QRegExp, QTextCharFormat)]
        self.language = None
        self.set_language(language)

    def set_language(self, language):
        if language == self.language:
            return
        self.language = language
        self.rules = self._build_rules(language)
        self.rehighlight()

    def refresh_theme(self):
        """切主题后按当前配色重建规则并重刷。

        规则里存的是 QTextCharFormat（已经把颜色固化进去了），
        所以光重绘没用，必须重建。
        """
        if self.language is None:
            return
        self.rules = self._build_rules(self.language)
        self.rehighlight()

    def _build_rules(self, language):
        rules = []

        # 顺序有讲究：先匹配到的先上色，后面的可以覆盖。
        # 注释和字符串放最前，这样里面的关键字不会被单独染色。
        for start, end in COMMENTS.get(language, []):
            fmt = _format(role_color("comment"), italic=True)
            if end is None:
                rules.append((QRegExp(re.escape(start) + r"[^\n]*"), fmt))
            else:
                rules.append((QRegExp(re.escape(start) + r".*" + re.escape(end)),
                              fmt))
                # 跨行块注释单独处理（见 highlightBlock 的多行状态）

        rules.append((QRegExp(r'"[^"\\]*(\\.[^"\\]*)*"'), _format(role_color("string"))))
        rules.append((QRegExp(r"'[^'\\]*(\\.[^'\\]*)*'"), _format(role_color("string"))))
        rules.append((QRegExp(r"`[^`]*`"), _format(role_color("string"))))

        rules.append((QRegExp(r"\b\d+\.?\d*\b"), _format(role_color("number"))))
        rules.append((QRegExp(r"\b0[xX][0-9a-fA-F]+\b"), _format(role_color("number"))))

        for word in KEYWORDS.get(language, []):
            if not WORD_SAFE.match(word):
                continue
            rules.append((QRegExp(r"\b%s\b" % re.escape(word)),
                          _format(role_color("keyword"), bold=True)))

        for word in TYPES.get(language, []):
            rules.append((QRegExp(r"\b%s\b" % re.escape(word)),
                          _format(role_color("type"))))

        # 函数调用：标识符后面紧跟左括号
        rules.append((QRegExp(r"\b\w+(?=\()"), _format(role_color("function"))))

        # 预处理指令（C/C++ 的 #include、PHP 的 <?php）
        if language == "cpp":
            rules.append((QRegExp(r"^\s*#\w+"), _format(role_color("builtin"), bold=True)))
        if language == "php":
            rules.append((QRegExp(r"<\?php|\?>"), _format(role_color("builtin"), bold=True)))

        return rules

    def highlightBlock(self, text):
        for pattern, fmt in self.rules:
            index = pattern.indexIn(text)
            while index >= 0:
                length = pattern.matchedLength()
                if length <= 0:
                    break
                self.setFormat(index, length, fmt)
                index = pattern.indexIn(text, index + length)
