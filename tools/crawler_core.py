# -*- coding: utf-8 -*-
"""各工具共用的算法层（JSON / URL / 文本 / 时间 / 图片，纯函数）。

只做数据转换，不碰界面，方便单独测试。界面层（crawler_*.py）调用这里。
"""

import ast
import base64
import binascii
import difflib
import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import (
    parse_qsl,
    quote,
    unquote,
    urlencode,
    urlsplit,
    urlunsplit,
)

# ============================================================
# 格式化：JSON
# ============================================================

def json_unescape(text):
    """去掉转义（对应原站「去除转义」）。"""
    try:
        return json.loads(f'"{text}"')
    except json.JSONDecodeError:
        pass
    # 内容里可能含未转义的双引号，退化成逐段替换
    out = text
    for old, new in (("\\n", "\n"), ("\\r", "\r"), ("\\t", "\t"),
                     ('\\"', '"'), ("\\\\", "\\")):
        out = out.replace(old, new)
    return out


def json_format(text, indent=4, sort_keys=False):
    """格式化 JSON，支持从混杂文本中提取 JSON。"""
    value = load_json_any(text)
    return json.dumps(value, ensure_ascii=False, indent=indent, sort_keys=sort_keys)


def pretty_json(value, indent=4):
    """把 Python 对象直接格式化成 JSON 文本。"""
    return json.dumps(value, ensure_ascii=False, indent=indent)


def json_stats(value):
    """统计 JSON 结构规模，供界面显示「多少个 items」。

    返回的键：
        objects 对象个数、arrays 数组个数、leaves 标量个数
        keys 键总数、items 容器里的条目总数、depth 最大层级
    """
    stats = {"objects": 0, "arrays": 0, "leaves": 0, "keys": 0, "items": 0, "depth": 0}

    def walk(node, depth):
        if depth > stats["depth"]:
            stats["depth"] = depth
        if isinstance(node, dict):
            stats["objects"] += 1
            stats["keys"] += len(node)
            stats["items"] += len(node)
            for child in node.values():
                walk(child, depth + 1)
        elif isinstance(node, list):
            stats["arrays"] += 1
            stats["items"] += len(node)
            for child in node:
                walk(child, depth + 1)
        else:
            stats["leaves"] += 1

    walk(value, 1)
    return stats


def json_stats_text(value):
    """把统计结果拼成一行中文描述。"""
    stats = json_stats(value)
    parts = [
        f"对象 {stats['objects']}",
        f"数组 {stats['arrays']}",
        f"标量 {stats['leaves']}",
        f"键 {stats['keys']}",
        f"层级 {stats['depth']}",
    ]
    return "  ·  ".join(parts)


def json_compact(text):
    value = load_json_any(text)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def load_json_any(text):
    """解析 JSON；也接受 Python 字面量，或从日志噪音中提取片段。

    整段先按 JSON 解析；失败时先尝试完整的 Python 字面量，再提取其中的
    JSON 片段。否则字面量字符串值里内嵌的 JSON 会先被 extract_json 抠出来，
    返回内层对象而不是用户粘贴的整份数据。
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("输入为空")
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        literal = literal_container(text)
        if literal is not None:
            return literal
        extracted = extract_json(text)
        if extracted is not None:
            return extracted
        literal = load_python_literal(text)
        if literal is not None:
            return literal
        raise ValueError(describe_json_error(error, text))


def describe_json_error(error, text):
    lines = text.split("\n")
    line_no = getattr(error, "lineno", 0)
    col_no = getattr(error, "colno", 0)
    snippet = lines[line_no - 1] if 1 <= line_no <= len(lines) else ""
    return (
        f"JSON 解析失败：{error.msg}\n"
        f"位置：第 {line_no} 行 第 {col_no} 列\n"
        f"该行内容：{snippet}\n"
        f"提示：JSON 不支持注释、结尾逗号与未加引号的键。\n"
        f"单引号 dict 会自动按 Python 字面量再解析一次，"
        f"这里仍报错说明确实有语法问题。"
    )


def extract_json(text):
    """从「前有日志后有噪音」的文本里抠出第一个完整 JSON。

    用括号配对 + 引号状态机找出候选片段，优先返回对象，其次数组。
    """
    candidates = []
    for index, end in bracket_map(text):
        snippet = text[index:end + 1]
        try:
            value = json.loads(snippet)
        except json.JSONDecodeError:
            continue
        candidates.append((0 if text[index] == "{" else 1, len(snippet), value))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], -item[1]))
    return candidates[0][2]


def bracket_map(text, quotes='"'):
    """一趟扫完，返回 [(左括号位置, 配对的右括号位置)]，按左括号位置排序。

    这里以前是对每个 `{` 单独往后找配对，括号配不上时每次都要扫到文本结尾，
    整体是 O(n²) —— 实测 20KB 的「全是左括号」输入要 14 秒，而截断的 JSON、
    日志里的 JS 片段恰恰就长这样，粘进来界面直接卡死。改成一趟扫描建映射后
    查找是 O(1)，同样的输入降到毫秒级。

    quotes 是要当字符串定界符的字符集合。JSON 只认双引号，所以默认 `"`；
    Python 字面量两种引号都算，传 `"'`。进到某个字符串里之后只看它自己的
    结束引号，别的引号是普通字符，所以多带一个字符不会让结果变错。

    配不上对的左括号不会出现在结果里 —— 调用方的语义就是「这一段不完整，
    跳过」，跟以前返回 None 一致。

    返回的是按**左括号**位置排好的列表。不能直接返回扫描时建的字典：那是按
    **右括号**位置插入的，嵌套时内层先闭合、排在前面，调用方取第一个就会
    拿到 `{'b': 1}` 而不是外层的 `{'a': {'b': 1}}`。
    """
    pairs = {"{": "}", "[": "]"}
    match = {}
    stack = []
    quote = None
    escaped = False
    for index, char in enumerate(text):
        if quote is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in quotes:
            quote = char
        elif char in pairs:
            stack.append((index, pairs[char]))
        elif char in "}]":
            if stack and stack[-1][1] == char:
                start, _ = stack.pop()
                match[start] = index
            else:
                # 括号对不上（多写了个右括号之类），前面攒的全作废
                stack.clear()
    return sorted(match.items())


def load_python_literal(text):
    """把文本当 Python 字面量解析，成不了返回 None。

    json.loads 认不了单引号 dict、True/None、结尾逗号这些写法，而抓包和日志里
    贴出来的「JSON」八成就是 Python repr 出来的。整段解析不通就在文本里扫候选
    片段，思路跟 extract_json 一样，只是引号定界符多认一个单引号。

    这条路只在 JSON 整条链路都失败之后才走，所以不存在跟 JSON 抢输入：
    真 JSON 在前面已经返回了。
    """
    value = literal_container(text)
    if value is not None:
        return value
    for index, end in bracket_map(text, quotes="'\""):
        value = literal_container(text[index:end + 1])
        if value is not None:
            return value
    return None


def literal_container(text):
    """文本整段是不是 Python 的 dict/list 字面量，是就返回归一化后的值。

    用 ast.literal_eval 而不是 eval：前者只认字面量、不执行任何代码，
    拿它处理粘贴进来的来路不明内容是安全的。

    顶层只收 `{...}` 和 `[...]`，跟 JSON 本身一致。裸标量（"abc" 是个名字）
    和裸元组（"1, 2" 也是元组）在 JSON 场景下没有意义，收进来只会让
    「随便粘点东西」都被当成解析成功。
    """
    try:
        value = ast.literal_eval(text)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return None
    if isinstance(value, (dict, list)):
        return literal_to_json(value)
    return None


def literal_to_json(value):
    """把 Python 字面量收敛成 JSON 认的形状。

    非做不可的一步：`{'a': {1, 2}}` 是合法字面量，但里面是个 set，
    直接喂给 json.dumps 会抛 TypeError —— 而调用方按惯例只兜 ValueError，
    那个异常会一路冒到 Qt 槽函数外面。元组同理（虽然是合法的，但树视图把
    它当标量显示）。认不出的类型退成 repr，宁可显示得难看也不能崩。
    """
    if isinstance(value, dict):
        return {str(key): literal_to_json(child) for key, child in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [literal_to_json(child) for child in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return repr(value)


def walk_json(value, prefix="", result=None):
    """把 JSON 压平成 (路径, 值) 列表，供展示节点路径。"""
    if result is None:
        result = []
    if isinstance(value, dict):
        if not value:
            result.append((prefix or "$", "{}"))
        for key, child in value.items():
            walk_json(child, join_path(prefix, key), result)
    elif isinstance(value, list):
        if not value:
            result.append((prefix or "$", "[]"))
        for index, child in enumerate(value):
            walk_json(child, f"{prefix}[{index}]", result)
    else:
        result.append((prefix or "$", value))
    return result


def join_path(parent, key):
    """拼节点路径。int 键是数组下标，写成 a[0]；其余按标识符规则决定用 . 还是 [""]。"""
    if isinstance(key, int):
        return f"{parent}[{key}]" if parent else f"[{key}]"
    if not parent:
        return str(key)
    if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", str(key)):
        return f"{parent}.{key}"
    return f'{parent}["{key}"]'


# ============================================================
# 格式化：Header / Cookie / Dict
# ============================================================


def parse_header_block(text):
    """解析请求头文本为有序的 (name, value) 列表。

    支持三种常见粘贴格式：
        Name: value
        -H 'Name: value'
        name=value  （少见，但浏览器复制有时是这样）
    """
    pairs = []
    if not text or not text.strip():
        return pairs

    # 处理 curl 里成串的 -H '...'，但这些行本身不能当成 header 再解析一遍，
    # 所以先记下它们的原文，逐行解析时跳过
    curl_lines = set()
    curl_items = re.findall(r"-H\s+(['\"])(.*?)\1", text, flags=re.S)
    for _, item in curl_items:
        pair = split_header_line(item)
        if pair:
            pairs.append(pair)
            curl_lines.add(item)

    # 继续扫普通行：粘贴内容常常是「请求行 + 若干 Name: value + 几条 -H」混在一起，
    # 不能因为有 -H 就把其余的头全丢掉
    for raw_line in text.split("\n"):
        line = raw_line.strip().rstrip("\\").strip()
        if not line:
            continue
        # 已经是 -H 的参数、或是 curl 命令本身，跳过
        if line.startswith("-H") or line.startswith("curl ") or line.startswith("curl.exe"):
            continue
        if any(item in line for item in curl_lines):
            continue
        pair = split_header_line(line)
        if pair:
            pairs.append(pair)
    return pairs


def split_header_line(line):
    if not line:
        return None
    # 去掉可能残留的 -H 前缀
    line = re.sub(r"^-H\s+", "", line).strip()
    if line[:1] in ("'", '"') and line[-1:] == line[:1]:
        line = line[1:-1]
    if ":" in line:
        name, _, value = line.partition(":")
    elif "=" in line:
        name, _, value = line.partition("=")
    else:
        return None
    name = name.strip()
    value = value.strip()
    if not name:
        return None
    return name, value


def header_to_dict_text(text, style="dict"):
    """转成 Python dict 或 JSON 文本。style: dict / json"""
    pairs = parse_header_block(text)
    if not pairs:
        raise ValueError("没有解析到任何请求头，请检查格式是否为 Name: value")
    if style == "json":
        return json.dumps(dict(pairs), ensure_ascii=False, indent=4)
    lines = ["{"]
    for name, value in pairs:
        lines.append(f'    {name!r}: {value!r},')
    lines.append("}")
    return "\n".join(lines)


def header_to_requests(text):
    """生成 requests 的 headers 代码。"""
    pairs = parse_header_block(text)
    if not pairs:
        raise ValueError("没有解析到任何请求头，请检查格式是否为 Name: value")
    lines = ["headers = {"]
    for name, value in pairs:
        lines.append(f'    {name!r}: {value!r},')
    lines.append("}")
    return "\n".join(lines)


def parse_cookie_string(text):
    """解析 Cookie 字符串为有序 (name, value) 列表，自动去空白与重复。"""
    text = (text or "").strip()
    if not text:
        return []
    text = re.sub(r"^\s*cookie\s*:\s*", "", text, flags=re.I)
    pairs = []
    seen = set()
    for chunk in text.split(";"):
        chunk = chunk.strip()
        if not chunk or "=" not in chunk:
            continue
        name, _, value = chunk.partition("=")
        name = name.strip()
        value = value.strip()
        if not name or name in seen:
            continue
        seen.add(name)
        pairs.append((name, value))
    return pairs


def cookie_to_text(text, style="dict"):
    pairs = parse_cookie_string(text)
    if not pairs:
        raise ValueError("没有解析到 Cookie，请检查是否为 name=value; name2=value2 格式")
    if style == "json":
        return json.dumps(dict(pairs), ensure_ascii=False, indent=4)
    lines = ["{"]
    for name, value in pairs:
        lines.append(f'    {name!r}: {value!r},')
    lines.append("}")
    return "\n".join(lines)


def cookie_to_requests(text):
    pairs = parse_cookie_string(text)
    if not pairs:
        raise ValueError("没有解析到 Cookie")
    lines = ["cookies = {"]
    for name, value in pairs:
        lines.append(f'    {name!r}: {value!r},')
    lines.append("}")
    return "\n".join(lines)


# ============================================================
# 格式化：JS / HTML
# ============================================================


def js_format(text, indent_size=4, indent_char=" "):
    """JS 美化，走 jsbeautifier；库不可用时退回朴素缩进。"""
    text = (text or "").strip()
    if not text:
        raise ValueError("输入为空")
    try:
        import jsbeautifier

        options = jsbeautifier.default_options()
        options.indent_size = indent_size
        options.indent_char = indent_char
        options.preserve_newlines = True
        options.max_preserve_newlines = 2
        options.break_chained_methods = False
        return jsbeautifier.beautify(text, options)
    except ImportError:
        return js_indent_fallback(text, indent_size)


def js_indent_fallback(text, indent_size=4):
    """没有 jsbeautifier 时的兜底：按分号/花括号粗略换行缩进。"""
    text = re.sub(r"\s*([{};])\s*", r"\1\n", text)
    lines = []
    depth = 0
    for raw in text.split("\n"):
        line = raw.strip()
        if not line:
            continue
        if line.startswith("}"):
            depth = max(0, depth - 1)
        lines.append(" " * (indent_size * depth) + line)
        if line.endswith("{"):
            depth += 1
    return "\n".join(lines)


def js_minify(text):
    """压缩 JS：去注释、去多余空白。

    去注释不能用正则一把梭 —— `"http://x.com"` 里的 `//` 是字符串内容，
    正则 `//[^\n]*` 会把这一行剩下部分全删掉，直接损坏代码。
    所以先按字符扫一遍，跳过字符串与正则字面量，只删真正的注释。
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("输入为空")
    out = strip_js_comments(text)
    parts = []
    for kind, segment in split_js_literals(out):
        if kind == "literal":
            # 字符串、模板字符串、正则里的空白和符号都是内容，原样保留
            parts.append(segment)
            continue
        segment = re.sub(r"\s+", " ", segment)
        segment = re.sub(r"\s*([{};,:+\-*/=<>()\[\]])\s*", r"\1", segment)
        parts.append(segment)
    return "".join(parts).strip()


def split_js_literals(text):
    """把去掉注释的 JS 拆成代码段和字面量段。

    返回 [("code", 文本) 或 ("literal", 文本)]。正则的判断规则与
    strip_js_comments 一致：斜杠前一个非空白字符不是值的时候才是正则。
    """
    parts = []
    code = []
    index = 0
    length = len(text)
    previous = ""

    def flush_code():
        if code:
            parts.append(("code", "".join(code)))
            code.clear()

    while index < length:
        char = text[index]
        if char in "\"'`":
            flush_code()
            quote = char
            literal = [char]
            index += 1
            while index < length:
                inner = text[index]
                if inner == "\\" and index + 1 < length:
                    literal.append(text[index:index + 2])
                    index += 2
                    continue
                literal.append(inner)
                index += 1
                if inner == quote:
                    break
            parts.append(("literal", "".join(literal)))
            previous = quote
            continue

        if char == "/" and previous not in ")]}" \
                and not previous.isalnum() and previous not in "._":
            flush_code()
            literal = ["/"]
            index += 1
            in_class = False
            while index < length:
                inner = text[index]
                if inner == "\\" and index + 1 < length:
                    literal.append(text[index:index + 2])
                    index += 2
                    continue
                if inner == "[":
                    in_class = True
                elif inner == "]":
                    in_class = False
                elif inner == "/" and not in_class:
                    literal.append(inner)
                    index += 1
                    break
                elif inner == "\n":
                    break
                literal.append(inner)
                index += 1
            parts.append(("literal", "".join(literal)))
            previous = "/"
            continue

        code.append(char)
        if not char.isspace():
            previous = char
        index += 1

    flush_code()
    return parts


def strip_js_comments(text):
    """逐字符扫描，删掉注释但保留字符串/正则字面量里的内容。"""
    result = []
    index = 0
    length = len(text)
    # 上一个有意义字符，用来判断 `/` 是除号还是正则开头
    previous = ""

    while index < length:
        char = text[index]
        nxt = text[index + 1] if index + 1 < length else ""

        # 字符串字面量：整段照抄，注意处理转义
        if char in "\"'`":
            quote = char
            result.append(char)
            index += 1
            while index < length:
                inner = text[index]
                if inner == "\\" and index + 1 < length:
                    result.append(text[index:index + 2])
                    index += 2
                    continue
                result.append(inner)
                index += 1
                if inner == quote:
                    break
            previous = quote
            continue

        # 行注释：跳到行尾
        if char == "/" and nxt == "/":
            while index < length and text[index] != "\n":
                index += 1
            continue

        # 块注释：跳到 */
        if char == "/" and nxt == "*":
            end = text.find("*/", index + 2)
            index = length if end < 0 else end + 2
            continue

        # 正则字面量：只在「前一个字符不是值」的位置才可能开始，
        # 否则 / 是除号（a / b）。正则内部不处理注释。
        if char == "/" and previous not in ")]}" and not previous.isalnum() \
                and previous not in "._":
            result.append(char)
            index += 1
            in_class = False
            while index < length:
                inner = text[index]
                if inner == "\\" and index + 1 < length:
                    result.append(text[index:index + 2])
                    index += 2
                    continue
                if inner == "[":
                    in_class = True
                elif inner == "]":
                    in_class = False
                elif inner == "/" and not in_class:
                    result.append(inner)
                    index += 1
                    break
                elif inner == "\n":
                    # 换行说明不是正则，回退按除号处理
                    break
                result.append(inner)
                index += 1
            previous = "/"
            continue

        result.append(char)
        if not char.isspace():
            previous = char
        index += 1

    return "".join(result).strip()


def html_format(text, indent_size=2, keep_blank=False):
    """HTML 美化，走 bs4；库不可用时退回朴素缩进。

    bs4 的 prettify() 固定按 1 个空格缩进（新版已移除 indent_width 参数），
    这里按层级重新乘以用户指定的宽度，顺便去掉多余空行。
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("输入为空")
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(text, "html.parser")
        lines = []
        for line in soup.prettify().split("\n"):
            stripped = line.strip()
            if not stripped and not keep_blank:
                continue
            depth = len(line) - len(line.lstrip(" "))
            lines.append(" " * (indent_size * depth) + stripped)
        return "\n".join(lines)
    except ImportError:
        return html_indent_fallback(text, indent_size)


def html_indent_fallback(text, indent_size=2):
    text = re.sub(r">\s*<", ">\n<", text)
    lines = []
    depth = 0
    for raw in text.split("\n"):
        line = raw.strip()
        if not line:
            continue
        if re.match(r"^</", line):
            depth = max(0, depth - 1)
        lines.append(" " * (indent_size * depth) + line)
        if re.match(r"^<[^/!?]", line) and not line.endswith("/>") \
                and not re.search(r"</[^>]+>$", line):
            depth += 1
    return "\n".join(lines)


# ============================================================
# 转换工具：curl -> 请求代码
# ============================================================

CURL_FLAG_WITH_VALUE = {
    "-H": "header",
    "--header": "header",
    "-d": "data",
    "--data": "data",
    "--data-raw": "data",
    "--data-binary": "data",
    "--data-urlencode": "data",
    "-X": "method",
    "--request": "method",
    "-b": "cookie",
    "--cookie": "cookie",
    "-A": "useragent",
    "--user-agent": "useragent",
    "-e": "referer",
    "--referer": "referer",
    "-u": "user",
    "--user": "user",
    "--compressed": "compressed",
    "-k": "insecure",
    "--insecure": "insecure",
    "-L": "follow",
    "--location": "follow",
    "-i": "include",
    "--include": "include",
    "-s": "silent",
    "--silent": "silent",
    "-v": "verbose",
    "--verbose": "verbose",
}


def parse_curl(command):
    """把 curl 命令拆成结构化字段。返回 dict。"""
    tokens = tokenize_shell(command)
    if not tokens:
        raise ValueError("命令为空")
    if tokens[0].lower() in ("curl", "curl.exe"):
        tokens = tokens[1:]

    result = {
        "url": "",
        "method": "",
        "headers": [],
        "data": [],
        "cookies": "",
        "user": "",
        "insecure": False,
        "follow": False,
        "compressed": False,
    }

    index = 0
    while index < len(tokens):
        token = tokens[index]
        key = CURL_FLAG_WITH_VALUE.get(token)
        if key is None and token.startswith("--") and "=" in token:
            flag, _, inline = token.partition("=")
            key = CURL_FLAG_WITH_VALUE.get(flag)
            if key:
                apply_curl_value(result, key, inline)
                index += 1
                continue
        if key:
            if key in ("compressed", "insecure", "follow", "include",
                       "silent", "verbose"):
                result[key] = True
                index += 1
                continue
            if index + 1 >= len(tokens):
                index += 1
                continue
            apply_curl_value(result, key, tokens[index + 1])
            index += 2
            continue
        if token.startswith("-"):
            index += 1
            continue
        if not result["url"]:
            result["url"] = token
        index += 1

    return result


def apply_curl_value(result, key, value):
    if key == "header":
        pair = split_header_line(value)
        if pair:
            result["headers"].append(pair)
    elif key == "data":
        result["data"].append(value)
    elif key in ("method",):
        result["method"] = value.upper()
    elif key == "cookie":
        result["cookies"] = value
    elif key == "useragent":
        result["headers"].append(("User-Agent", value))
    elif key == "referer":
        result["headers"].append(("Referer", value))
    elif key == "user":
        result["user"] = value
    elif key in ("compressed", "insecure", "follow", "include", "silent", "verbose"):
        result[key] = True


def tokenize_shell(command):
    """按 shell 规则切词，处理引号与反斜杠续行。"""
    command = (command or "").replace("\\\n", " ").replace("^\n", " ")
    tokens = []
    current = []
    quote = None
    escaped = False
    for char in command:
        if escaped:
            current.append(char)
            escaped = False
            continue
        if char == "\\" and quote != "'":
            escaped = True
            continue
        if quote:
            if char == quote:
                quote = None
            else:
                current.append(char)
            continue
        if char in ("'", '"'):
            quote = char
            continue
        if char in " \t\r\n":
            if current:
                tokens.append("".join(current))
                current = []
            continue
        current.append(char)
    if current:
        tokens.append("".join(current))
    return tokens


def curl_to_requests(command):
    """生成 requests 代码。"""
    info = parse_curl(command)
    if not info["url"]:
        raise ValueError("没有解析出 URL，请确认命令里包含目标地址")

    headers = list(info["headers"])
    if info["cookies"]:
        headers.append(("Cookie", info["cookies"]))
        merge_cookie_header(headers)

    method = info["method"] or ("POST" if info["data"] else "GET")
    data_text = join_data(info["data"])

    lines = ["import requests", "", ""]
    lines.append(f'url = {info["url"]!r}')
    lines.append("")

    if headers:
        lines.append("headers = {")
        for name, value in headers:
            lines.append(f"    {name!r}: {value!r},")
        lines.append("}")
        lines.append("")

    if data_text:
        parsed = try_parse_payload(data_text)
        if parsed is not None and is_form_payload(data_text):
            lines.append("data = {")
            for key, value in parsed:
                lines.append(f"    {key!r}: {value!r},")
            lines.append("}")
        else:
            lines.append(f"data = {data_text!r}")
        lines.append("")

    if info["cookies"] and not any(n.lower() == "cookie" for n, _ in headers):
        lines.append("# 提示：原命令使用了 -b 传入 Cookie")
        lines.append("")

    lines.append('response = requests.request(')
    lines.append(f'    {method!r},')
    lines.append("    url,")
    if headers:
        lines.append("    headers=headers,")
    if data_text:
        lines.append("    data=data,")
    if info["insecure"]:
        lines.append("    verify=False,")
    lines.append("    timeout=30,")
    lines.append(")")
    lines.append("")
    lines.append("print(response.status_code)")
    lines.append("print(response.text)")
    return "\n".join(lines)


def merge_cookie_header(headers):
    """-b 与 -H Cookie 同时存在时合并成一条，避免输出重复的 Cookie 头。"""
    cookie_values = [v for n, v in headers if n.lower() == "cookie"]
    if len(cookie_values) < 2:
        return
    merged = "; ".join(v.strip().rstrip(";") for v in cookie_values if v.strip())
    result = []
    written = False
    for name, value in headers:
        if name.lower() == "cookie":
            if not written:
                result.append((name, merged))
                written = True
            continue
        result.append((name, value))
    headers[:] = result


def join_data(items):
    if not items:
        return ""
    return "&".join(items)


def python_literal(value, indent=4):
    """把 JSON 值渲染成可直接粘进代码的 Python 字面量。

    递归渲染，不靠字符串替换：字符串里出现 ": true" 不能被改掉，
    true/false/null 出现在数组里也要转成 Python 写法。
    """
    return _python_literal_lines(value, indent, 0)


def _python_literal_lines(value, indent, level):
    """python_literal 的递归实现；level 决定当前层级缩进。"""
    pad = " " * (indent * level)
    child_pad = " " * (indent * (level + 1))
    if isinstance(value, dict):
        if not value:
            return "{}"
        lines = ["{"]
        items = list(value.items())
        for index, (key, item) in enumerate(items):
            key_text = json.dumps(str(key), ensure_ascii=False)
            rendered = _python_literal_lines(item, indent, level + 1)
            comma = "," if index < len(items) - 1 else ""
            lines.append("%s%s: %s%s" % (child_pad, key_text, rendered, comma))
        lines.append(pad + "}")
        return "\n".join(lines)
    if isinstance(value, (list, tuple)):
        if not value:
            return "[]"
        lines = ["["]
        for index, item in enumerate(value):
            rendered = _python_literal_lines(item, indent, level + 1)
            comma = "," if index < len(value) - 1 else ""
            lines.append("%s%s%s" % (child_pad, rendered, comma))
        lines.append(pad + "]")
        return "\n".join(lines)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if value is True:
        return "True"
    if value is False:
        return "False"
    if value is None:
        return "None"
    return repr(value)


def json_body_of(text, content_type):
    """判断 body 该不该当 JSON 发；该则返回解析结果，否则 None。

    只按声明来：Content-Type 是 json（或压根没声明）才去试着解析，
    声明成表单/文本之类的就尊重声明当普通字符串 —— 否则 {"a":1} 会被
    硬塞进 json=，而服务器其实在等 form 编码，生成的代码就悄悄改了语义。
    """
    if not text:
        return None
    declared = (content_type or "").lower()
    if "json" not in declared and declared:
        return None
    candidate = text.strip()
    # 只认对象和数组：裸的 123 也是合法 JSON，但那种当普通文本发更合直觉
    if not candidate.startswith(("{", "[")):
        return None
    try:
        value = json.loads(candidate)
    except ValueError:
        # 不是合法 JSON（手抄漏个逗号之类）就原样发，不在这里报错 ——
        # 用户要的是能跑的代码，不是严格的格式校验
        return None
    return value if isinstance(value, (dict, list)) else None


def content_type_of(headers):
    """从请求头里取 Content-Type 的值（小写）；没有则空串。"""
    for name, value in headers:
        if name.lower() == "content-type":
            return value.lower()
    return ""


def is_form_payload(text):
    return "=" in text and "&" in text or re.match(r"^[\w\-%\.\[\]]+=", text or "")


def try_parse_payload(text):
    """把 a=1&b=2 拆成 (key, value) 列表；不是表单就返回 None。"""
    text = (text or "").strip()
    if not text:
        return None
    if text.startswith("{") or text.startswith("["):
        return None
    if "=" not in text:
        return None
    pairs = []
    for chunk in text.split("&"):
        if not chunk:
            continue
        # key 和 value 都要解码：key 里同样可能有 %20 这类转义
        key, _, value = chunk.partition("=")
        pairs.append((unquote(key.replace("+", " ")),
                      unquote(value.replace("+", " "))))
    return pairs or None


# ============================================================
# 转换工具：JSON -> SQL
# ============================================================

# ============================================================
# URL 工具
# ============================================================


def parse_url_detail(url):
    """拆解 URL，返回展示用的字段列表与参数列表。"""
    url = (url or "").strip()
    if not url:
        raise ValueError("请输入 URL")
    if "://" not in url:
        url = "http://" + url
    parts = urlsplit(url)

    fields = [
        ("scheme", parts.scheme),
        ("netloc（域名:端口）", parts.netloc),
        ("hostname（主机）", parts.hostname or ""),
        ("port（端口）", str(parts.port) if parts.port else "默认"),
        ("path（路径）", parts.path),
        ("query（原始查询串）", parts.query),
        ("fragment（锚点）", parts.fragment),
    ]
    params = parse_qsl(parts.query, keep_blank_values=True)
    return fields, params


def url_encode(text, safe_chars="/", encode_ascii=False):
    """URL 编码。encode_ascii=True 时连 ASCII 字符一起百分号编码。

    safe_chars 是「不要编码的字符」，两种模式都生效。
    注意 ASCII 模式下的判定是「或」：属于 safe_chars 就原样保留，
    否则字母数字也保留、其余编码 —— 不能写成 and，
    那样两个条件互斥、分支永远不成立，safe_chars 会被整个忽略。
    """
    if encode_ascii:
        out = []
        for byte in text.encode("utf-8"):
            char = chr(byte)
            if char in safe_chars or (byte < 128 and char.isalnum()):
                out.append(char)
            else:
                out.append(f"%{byte:02X}")
        return "".join(out)
    return quote(text, safe=safe_chars)


def url_decode(text, plus_as_space=False):
    """URL 解码，支持多层编码还原。"""
    text = text or ""
    if plus_as_space:
        text = text.replace("+", " ")
    decoded = unquote(text)
    # 常见场景是编码了两三层，能解就继续解
    for _ in range(4):
        if "%" not in decoded:
            break
        again = unquote(decoded)
        if again == decoded:
            break
        decoded = again
    return decoded


def url_decode_once(text, plus_as_space=False):
    if plus_as_space:
        text = text.replace("+", " ")
    return unquote(text)


def build_query(params, sort=False, encode=True):
    """把 (key, value) 列表拼回查询串。"""
    items = list(params)
    if sort:
        items.sort(key=lambda pair: pair[0])
    if encode:
        return urlencode(items)
    return "&".join(f"{k}={v}" for k, v in items)


def replace_query(url, params):
    """用新的参数列表替换 URL 的查询串。"""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path,
                       build_query(params), parts.fragment))


# ============================================================
# 文本对比
# ============================================================


def json_diff(left_text, right_text):
    """逐节点对比两个 JSON，返回差异列表。"""
    left = json.loads(left_text)
    right = json.loads(right_text)
    diffs = []
    compare_nodes(left, right, "$", diffs)
    return diffs


def compare_nodes(left, right, path, diffs):
    if type(left) is not type(right):
        diffs.append({
            "path": path, "kind": "类型不同",
            "left": short_value(left), "right": short_value(right),
        })
        return
    if isinstance(left, dict):
        for key in left:
            child = f"{path}.{key}" if path != "$" else key
            if key not in right:
                diffs.append({
                    "path": child, "kind": "左侧独有",
                    "left": short_value(left[key]), "right": "（不存在）",
                })
            else:
                compare_nodes(left[key], right[key], child, diffs)
        for key in right:
            if key not in left:
                child = f"{path}.{key}" if path != "$" else key
                diffs.append({
                    "path": child, "kind": "右侧独有",
                    "left": "（不存在）", "right": short_value(right[key]),
                })
        return
    if isinstance(left, list):
        if len(left) != len(right):
            diffs.append({
                "path": f"{path}.length", "kind": "长度不同",
                "left": len(left), "right": len(right),
            })
        for index in range(min(len(left), len(right))):
            compare_nodes(left[index], right[index], f"{path}[{index}]", diffs)
        return
    if left != right:
        diffs.append({
            "path": path, "kind": "值不同",
            "left": short_value(left), "right": short_value(right),
        })


def short_value(value, limit=120):
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = "" if value is None else str(value)
    return text if len(text) <= limit else text[:limit] + "…"


def json_line_map(value, path="$", line=0):
    """返回 JSON 各节点在 indent=4 格式化文本里的行号（0 起）。

    路径写法与 json_diff / compare_nodes 完全一致：根是 ``$``，子键用
    ``path.key``，数组元素用 ``path[index]``。只用于界面定位，不参与差异判定。
    """
    mapping = {}

    def walk(node, node_path, current):
        mapping[node_path] = current
        if isinstance(node, dict):
            if not node:
                return current
            for key, child in node.items():
                child_path = ("%s.%s" % (node_path, key)
                              if node_path != "$" else str(key))
                current += 1
                current = walk(child, child_path, current)
            return current + 1
        if isinstance(node, list):
            if not node:
                return current
            for index, child in enumerate(node):
                current += 1
                current = walk(child, "%s[%d]" % (node_path, index), current)
            return current + 1
        return current

    walk(value, path, line)
    return mapping


def text_diff_aligned(left_text, right_text, ignore_case=False, ignore_space=False):
    """逐行对比，返回左右对齐的差异条目（给并排高亮视图用）。

    每条是 dict：tag / left_no / right_no / left / right。
    tag 取 equal / delete / insert / replace；缺失一侧的行号为 None、文本为
    空串（insert 的左侧、delete 的右侧，以及 replace 块里较短的一侧）。

    ignore_case / ignore_space 只影响「怎么判定两行相同」，
    展示的内容始终用原文 —— 否则界面会显示小写或去空格后的文本，
    跟用户实际文件不一致，照着改就会改错。
    """
    left_lines = left_text.split("\n")
    right_lines = right_text.split("\n")

    def normalize(lines):
        if ignore_space:
            lines = [line.strip() for line in lines]
        if ignore_case:
            lines = [line.lower() for line in lines]
        return lines

    left_keys = normalize(list(left_lines))
    right_keys = normalize(list(right_lines))

    matcher = difflib.SequenceMatcher(None, left_keys, right_keys)
    rows = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                rows.append({
                    "tag": "equal",
                    "left_no": i1 + offset + 1, "right_no": j1 + offset + 1,
                    "left": left_lines[i1 + offset],
                    "right": right_lines[j1 + offset],
                })
        elif tag == "delete":
            for index in range(i1, i2):
                rows.append({
                    "tag": "delete", "left_no": index + 1, "right_no": None,
                    "left": left_lines[index], "right": "",
                })
        elif tag == "insert":
            for index in range(j1, j2):
                rows.append({
                    "tag": "insert", "left_no": None, "right_no": index + 1,
                    "left": "", "right": right_lines[index],
                })
        else:
            for offset in range(max(i2 - i1, j2 - j1)):
                has_left = i1 + offset < i2
                has_right = j1 + offset < j2
                rows.append({
                    "tag": "replace",
                    "left_no": i1 + offset + 1 if has_left else None,
                    "right_no": j1 + offset + 1 if has_right else None,
                    "left": left_lines[i1 + offset] if has_left else "",
                    "right": right_lines[j1 + offset] if has_right else "",
                })
    return rows


def text_diff(left_text, right_text, ignore_case=False, ignore_space=False):
    """逐行对比，返回 [(标记, 左行号, 右行号, 内容)]。

    标记：equal / delete / insert / replace。界面并排高亮用
    text_diff_aligned，这个旧的扁平结构保留给已有调用和脚本。
    """
    rows = []
    for item in text_diff_aligned(left_text, right_text, ignore_case, ignore_space):
        tag = item["tag"]
        left_no = item["left_no"] if item["left_no"] is not None else ""
        right_no = item["right_no"] if item["right_no"] is not None else ""
        if tag == "replace":
            content = "%s  →  %s" % (item["left"], item["right"])
        elif tag == "insert":
            content = item["right"]
        else:
            content = item["left"]
        rows.append((tag, left_no, right_no, content))
    return rows


# ============================================================
# 文本处理：乱码修复 / 正则
# ============================================================


ENCODING_CHAIN = ["utf-8", "gb18030", "gbk", "big5", "latin1", "cp1252"]

# 转义字节的三种写法。反斜杠用 re.escape 拼，别手写 —— 手写 \\x 会被
# re 模块当成「十六进制转义的开头」，直接抛 incomplete escape。
_BS = re.escape(chr(92))
ESCAPED_BYTE_PATTERN = re.compile(
    "(?:" + _BS + _BS + r"[0-7]{3}"        # \\345 八进制（双反斜杠）
    "|" + _BS + r"[0-7]{3}"                # \345  八进制
    "|" + _BS + _BS + r"x[0-9a-fA-F]{2}"   # \\xE5 十六进制
    "|" + _BS + r"x[0-9a-fA-F]{2}"         # \xE5  十六进制
    ")+")

# 一段转义里至少要有这么多个「字节」，才当作编码过的内容去还原。
#
# 判据是字节数而不是转义单元个数：
#   · 单个 \x41 在讲转义规则的文档里很常见（"用 \x41 匹配大写 A"）—— 挡掉
#   · 一个 GBK 汉字是 2 字节，一个 UTF-8 汉字是 3 字节
# 所以阈值取 3 字节。这样「两个转义单元」在 UTF-8 下（2 字节）仍被挡，
# 但 GBK 的「宜春」（4 字节）和 UTF-8 的单个汉字（3 字节）都能解出来。
MIN_ESCAPED_BYTES = 3


def escaped_bytes_to_data(chunk):
    """把一段转义文本拆成原始字节。

    八进制和十六进制都认，前面多一层反斜杠（\\345）也认 ——
    Python repr、PHP 序列化、部分日志会把转义再转义一层。
    """
    raw = bytearray()
    index = 0
    while index < len(chunk):
        if chunk[index] != chr(92):
            index += 1
            continue
        index += 1
        if index < len(chunk) and chunk[index] == chr(92):   # 吃掉多余的一层
            index += 1
        if index >= len(chunk):
            break
        if chunk[index] == "x":
            raw.append(int(chunk[index + 1:index + 3], 16))
            index += 3
        else:
            raw.append(int(chunk[index:index + 3], 8))
            index += 3
    return bytes(raw)


def decode_escaped_bytes(text):
    """把 \\xNN / \\NNN 转义序列还原成真实文本，还原不了返回 None。

    这不是「编码猜错」那类乱码 —— 文本本身没问题，只是字节被写成了转义
    形式。常见于两类数据：

        \\xe5\\x94\\xae\\xe5\\x90\\x8e      十六进制，UTF-8 字节
        \\345\\256\\234\\346\\230\\245      八进制，同上（PHP/Python repr 常见）

    不能走 fix_encoded_text 那套「按某编码重新编码再解码」：任何编码都能
    把 "\\xe5" 这几个字符原样编回去，那条路必然走不通。
    也不能像有些实现那样「删掉所有反斜杠」—— 那样只会得到一串数字。

    做法是直接把转义读成字节，再按 utf-8（退而求其次 gb18030）解码。
    """
    if not text:
        return None
    match = ESCAPED_BYTE_PATTERN.search(text)
    if match is None:
        return None
    # 按字节数判，不按转义单元个数 —— 见 MIN_ESCAPED_BYTES 的说明
    if len(escaped_bytes_to_data(match.group(0))) < MIN_ESCAPED_BYTES:
        return None

    def replace(one):
        raw = escaped_bytes_to_data(one.group(0))
        # 优先 utf-8（这类转义绝大多数来自 UTF-8 字节）；解不通就退回
        # gb18030 —— 有些老系统的日志是按 GBK 记的
        for encoding in ("utf-8", "gb18030"):
            try:
                return raw.decode(encoding)
            except UnicodeDecodeError:
                continue
        # 都解不通就原样留着，别把内容改坏
        return one.group(0)

    return ESCAPED_BYTE_PATTERN.sub(replace, text)


def fix_encoded_text(text, from_encoding="", to_encoding="utf-8"):
    """修复乱码。

    最常见的乱码来源：UTF-8 字节被当成 latin1/gbk 解码。
    做法是把文本按「被误解的编码」重新编回字节，再按正确编码解码。
    不给 from_encoding 时逐个候选尝试，选可读性最好的结果。

    注意：原文本身可读时直接返回原文。否则「重新编码再解码」很容易凭空
    造出一串看着像中文、其实是胡诌的内容（UTF-8 字节被 gb18030 解码就是
    典型），所以要求还原结果必须比原文明显更可读才采纳。
    """
    text = text or ""
    if not text:
        raise ValueError("输入为空")

    # 先试转义字节（\xNN / \NNN）。这类不是「编码猜错」，走下面的重编码
    # 流程必然失败（任何编码都能把 "\xe5" 这几个字符原样编回去），
    # 所以单独一路。用户在下拉里明确指定了原编码时不走这条 ——
    # 那是他对"被误解成什么编码"的判断，不该被覆盖。
    if not from_encoding:
        decoded = decode_escaped_bytes(text)
        if decoded is not None and decoded != text:
            return {
                "text": decoded,
                "from": "转义字节（\\xNN / \\NNN）",
                "to": "utf-8",
                "confidence": "高",
                "note": "文本里的 \\xNN / \\NNN 是字节的转义写法，"
                        "已按字节还原成文本。",
            }

    baseline = readability(text)

    if from_encoding:
        candidates = [from_encoding]
    else:
        candidates = ENCODING_CHAIN

    best = None
    for source in candidates:
        targets = [to_encoding] if to_encoding else ("utf-8", "gb18030")
        for target in targets:
            try:
                raw = text.encode(source)
            except (UnicodeEncodeError, LookupError):
                continue
            try:
                restored = raw.decode(target)
            except (UnicodeDecodeError, LookupError):
                continue
            if restored == text:
                continue
            score = readability(restored)
            if best is None or score > best[0]:
                best = (score, source, target, restored)

    # 原文本身够可读，或者没有明显更优的还原结果，就原样返回
    if baseline >= 6 or best is None or best[0] <= baseline + 2:
        note = "原文看起来已经是正常文本，无需修复。"
        if baseline < 6 and best is None:
            note = "没有找到能把乱码还原成可读文本的编码组合。"
        return {
            "text": text,
            "from": "未识别",
            "to": "",
            "confidence": "低",
            "note": note,
        }

    score, source, target, restored = best
    return {
        "text": restored,
        "from": source,
        "to": target,
        "confidence": "高" if score >= baseline + 10 else "中",
        "note": f"按 {source} 编码回字节，再以 {target} 解码得到。",
    }


def readability(text):
    """给一段文本打可读性分：中文、字母、数字加分，替换符与控制符减分。"""
    score = 0
    for char in text[:2000]:
        code = ord(char)
        if 0x4E00 <= code <= 0x9FFF:
            score += 2
        elif char.isalnum() and code < 128:
            score += 1
        elif char in " \t\n，。！？、；：（）《》\"'":
            score += 1
        elif code == 0xFFFD or code < 0x20 and char not in "\n\t\r":
            score -= 3
        elif 0x80 <= code <= 0xFF:
            score -= 1
    return score


def regex_find(pattern, text, ignore_case=False, multiline=False, dotall=False):
    """执行正则，返回 (匹配列表, 错误信息)。"""
    flags = 0
    if ignore_case:
        flags |= re.IGNORECASE
    if multiline:
        flags |= re.MULTILINE
    if dotall:
        flags |= re.DOTALL
    try:
        compiled = re.compile(pattern, flags)
    except re.error as error:
        return None, f"正则表达式错误：{error}"

    matches = []
    for match in compiled.finditer(text or ""):
        groups = []
        for index, group in enumerate(match.groups(), start=1):
            groups.append((f"分组{index}", group))
        named = [(name, value) for name, value in match.groupdict().items()]
        matches.append({
            "text": match.group(0),
            "start": match.start(),
            "end": match.end(),
            "groups": groups,
            "named": named,
        })
    return matches, None


REGEX_PRESETS = [
    ("匹配中文", r"[一-龥]+"),
    ("匹配 IP", r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
    ("手机号", r"\b1[3-9]\d{9}\b"),
    ("正整数", r"^\d+$"),
    ("邮箱", r"[\w\.\-]+@[\w\-]+(?:\.[\w\-]+)+"),
    ("URL", r"https?://[^\s\"'<>]+"),
    ("日期 YYYY-MM-DD", r"\d{4}-\d{2}-\d{2}"),
    ("时间戳(10位)", r"\b\d{10}\b"),
    ("身份证号", r"\b\d{17}[\dXx]\b"),
    ("MAC 地址", r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b"),
]


def regex_to_code(pattern, ignore_case=False, multiline=False, dotall=False):
    """生成 Python 正则代码。"""
    flags = []
    if ignore_case:
        flags.append("re.IGNORECASE")
    if multiline:
        flags.append("re.MULTILINE")
    if dotall:
        flags.append("re.DOTALL")
    flag_text = ", " + " | ".join(flags) if flags else ""
    return "\n".join([
        "import re",
        "",
        "pattern = re.compile(%s%s)" % (repr(pattern), flag_text),
        "",
        "for match in pattern.finditer(text):",
        "    print(match.group(0))",
        "    # 分组：match.groups()",
        "    # 命名分组：match.groupdict()",
    ])


# ============================================================
# 其他：时间转换
# ============================================================

TIME_FORMATS = [
    "%Y-%m-%d %H:%M:%S",
    "%Y/%m/%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M",
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y年%m月%d日 %H时%M分%S秒",
    "%Y年%m月%d日",
    "%d/%m/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M:%S",
]


# Windows 的 fromtimestamp 只接受 1970-01-01 ~ 3000-01-01 左右的范围
TIMESTAMP_MIN = 0
TIMESTAMP_MAX = 32503651200  # 3000-01-01


def timestamp_to_datetime(value, unit="s", timezone_offset=None):
    """时间戳转日期字符串。unit: s / ms

    如果按指定单位算出来明显越界（比如把毫秒当秒传），自动换单位再试一次，
    实在不行就给出人话提示，而不是抛 Errno 22。
    """
    text = str(value).strip()
    try:
        number = float(text)
    except ValueError:
        raise ValueError(f"不是合法的时间戳：{text}")

    if unit == "ms":
        number /= 1000.0

    if not (TIMESTAMP_MIN <= number <= TIMESTAMP_MAX):
        if unit == "s" and abs(float(text)) > TIMESTAMP_MAX:
            return timestamp_to_datetime(text, "ms", timezone_offset)
        raise ValueError(
            f"时间戳超出可转换范围：{text}\n"
            f"按「{unit}」为单位解析得到 {number:,.0f} 秒，已超过 3000 年。\n"
            f"提示：13 位数字通常是毫秒，请把单位切换成「毫秒」。"
        )

    if timezone_offset is None:
        moment = datetime.fromtimestamp(number)
    else:
        moment = datetime.fromtimestamp(number, tz=timezone(timedelta(hours=timezone_offset)))
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def datetime_to_timestamp(text, unit="s", timezone_offset=None):
    """日期字符串转时间戳，自动尝试多种常见格式。"""
    text = (text or "").strip()
    if not text:
        raise ValueError("时间为空")
    cleaned = normalize_chinese_time(text)
    moment = None
    for fmt in TIME_FORMATS:
        try:
            moment = datetime.strptime(cleaned, fmt)
            break
        except ValueError:
            continue
    if moment is None:
        raise ValueError(f"无法识别的时间格式：{text}")
    try:
        if timezone_offset is None:
            stamp = moment.timestamp()
        else:
            stamp = moment.replace(
                tzinfo=timezone(timedelta(hours=timezone_offset))).timestamp()
    except (OSError, OverflowError, ValueError):
        raise ValueError(f"时间无法转换为时间戳（超出系统支持范围）：{text}")
    return int(stamp * 1000) if unit == "ms" else int(stamp)


def normalize_chinese_time(text):
    """把「2026年05月28日 12时02分53秒」这类写法转成标准格式。"""
    out = text.strip()
    out = re.sub(r"(\d+)\s*年\s*", r"\1-", out)
    out = re.sub(r"(\d+)\s*月\s*", r"\1-", out)
    out = re.sub(r"(\d+)\s*日\s*", r"\1 ", out)
    out = re.sub(r"(\d+)\s*时\s*", r"\1:", out)
    out = re.sub(r"(\d+)\s*分\s*", r"\1:", out)
    out = re.sub(r"(\d+)\s*秒", r"\1", out)
    out = re.sub(r"-(\d)\b", r"-0\1", out)
    out = re.sub(r"\s+", " ", out).strip()
    return out


def batch_timestamp_to_datetime(text, unit="s"):
    """批量：每行一个时间戳。返回 (成功结果列表, 失败列表)。"""
    results = []
    errors = []
    for index, line in enumerate((text or "").split("\n"), start=1):
        raw = line.strip()
        if not raw:
            continue
        try:
            results.append(timestamp_to_datetime(raw, unit))
        except Exception as error:
            errors.append(f"第 {index} 行「{raw}」：{error}")
    return results, errors


def batch_datetime_to_timestamp(text, unit="s"):
    results = []
    errors = []
    for index, line in enumerate((text or "").split("\n"), start=1):
        raw = line.strip()
        if not raw:
            continue
        try:
            results.append(str(datetime_to_timestamp(raw, unit)))
        except Exception as error:
            errors.append(f"第 {index} 行「{raw}」：{error}")
    return results, errors


# ============================================================
# 其他：Base64 图片
# ============================================================

IMAGE_MAGIC = [
    (b"\x89PNG\r\n\x1a\n", "PNG", "image/png"),
    (b"\xff\xd8\xff", "JPEG", "image/jpeg"),
    (b"GIF87a", "GIF", "image/gif"),
    (b"GIF89a", "GIF", "image/gif"),
    (b"BM", "BMP", "image/bmp"),
    (b"II*\x00", "TIFF", "image/tiff"),
    (b"MM\x00*", "TIFF", "image/tiff"),
    (b"RIFF", "WEBP", "image/webp"),
]


def base64_to_image(text):
    """Base64 转图片字节，返回 (bytes, 格式, mime, 提示)。"""
    text = (text or "").strip()
    if not text:
        raise ValueError("请输入 Base64 内容")

    mime = ""
    match = re.match(r"^data:([^;]+);base64,(.*)$", text, flags=re.S | re.I)
    if match:
        mime = match.group(1).strip().lower()
        text = match.group(2)

    text = re.sub(r"\s+", "", text)
    text = text.replace("-", "+").replace("_", "/")
    padding = len(text) % 4
    if padding:
        text += "=" * (4 - padding)

    cleaned = re.sub(r"[^A-Za-z0-9+/=]", "", text)
    try:
        raw = base64.b64decode(cleaned, validate=False)
    except (binascii.Error, ValueError) as error:
        raise ValueError(f"Base64 解码失败：{error}")

    if not raw:
        raise ValueError("Base64 解码后为空")

    image_format, detected_mime = sniff_image(raw)
    if not image_format:
        head = raw[:8].hex(" ")
        raise ValueError(
            "解码成功，但内容不是常见图片格式。\n"
            f"前 8 字节：{head}\n"
            "支持 PNG / JPEG / GIF / BMP / TIFF / WEBP。"
        )
    note = ""
    if mime and detected_mime and mime != detected_mime:
        note = f"data URI 声明为 {mime}，实际内容为 {detected_mime}，以实际内容为准。"
    return raw, image_format, detected_mime, note


def sniff_image(raw):
    for magic, name, mime in IMAGE_MAGIC:
        if raw.startswith(magic):
            if name == "WEBP" and raw[8:12] != b"WEBP":
                continue
            return name, mime
    return "", ""


def guess_image_ext(mime):
    return {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/gif": ".gif",
        "image/bmp": ".bmp",
        "image/tiff": ".tiff",
        "image/webp": ".webp",
    }.get(mime, ".bin")
