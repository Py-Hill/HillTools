# -*- coding: utf-8 -*-
"""类 JSONata 的 JSON 查询引擎（常用子集）。

为什么自己写：项目要保持零新增依赖、打包体积不变，而 Python 生态里
没有现成的 JSONata 实现。这里只做「按结构定位节点」够用的那部分。

关键设计：**求值结果携带路径**。内部所有中间结果都是节点序列
[(path, value), ...]，path 由 crawler_core.join_path 生成 —— 与 JSON 树上
JsonLine.path 是同一套规则，所以查询命中的节点能直接在树上高亮。

不支持的语法（命中时给明确中文提示）：~> 链式操作符、:= 变量绑定、
自定义函数、^() 排序、{} 对象构造、正则字面量。
"""

import json
import math
import re

from tools.crawler_core import join_path

# 支持的函数名 -> 参数个数。界面提示与参数校验都用它。
FUNCTIONS = {
    "count": 1, "sum": 1, "max": 1, "min": 1, "average": 1,
    "keys": 1, "values": 1, "length": 1, "distinct": 1, "boolean": 1,
    "string": 1, "number": 1, "exists": 1, "type": 1,
    "uppercase": 1, "lowercase": 1, "trim": 1,
    "abs": 1, "floor": 1, "ceil": 1, "round": 1, "sqrt": 1,
    "sort": 1, "reverse": 1, "first": 1, "last": 1,
    "split": 2, "join": 2, "contains": 2, "substring": 2,
}

# 词法规则，顺序有意义：多字符的必须排在单字符前面。
# 数字不认「.5」这种写法 —— 吃了前导点号，a.b 里的点会被当成小数点。
TOKEN_RULES = [
    ("number", r"\d+\.\d+|\d+"),
    ("string", r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\""),
    ("func", r"\$[A-Za-z_][A-Za-z0-9_]*"),
    ("name", r"[A-Za-z_][A-Za-z0-9_]*"),
    # 通配必须排在 op 之前：op 的字符类里也有 *，排在后面就永远轮不到它。
    # 乘法不受影响 —— 二元运算只看 token 的文本，不看类别。
    ("wildcard", r"\*\*|\*"),
    ("op", r"!=|<=|>=|\.\.|[=<>+\-*/%&?:.,()\[\]{}]"),
    ("root", r"\$"),
    ("space", r"\s+"),
]

# 运算符优先级：数字越大结合越紧。and / or / in 也在这里，
# 它们和字段名共用 name 词法，靠这张表区分。
BINARY_PRECEDENCE = {
    "or": 1,
    "and": 2,
    "=": 3, "!=": 3, "in": 3,
    ">": 4, "<": 4, ">=": 4, "<=": 4,
    "&": 5,
    "+": 6, "-": 6,
    "*": 7, "/": 7, "%": 7,
}

# 明确不做的语法，命中时给比「无法识别」更有用的提示
UNSUPPORTED_HINTS = [
    ("~>", "~> 链式操作符"),
    (":=", ":= 变量绑定"),
    ("^(", "^() 排序"),
]

# ** 递归展开的结果上限。畸形文档上 ** 会爆量，这里兜底避免卡死界面。
MAX_DESCENDANT_NODES = 200000


class QueryError(ValueError):
    """查询表达式的语法或求值错误，界面直接展示 message。"""


# ============================================================
# 词法
# ============================================================


def tokenize(text):
    """把表达式切成 (类型, 值, 位置) 列表。位置用于错误提示定位。"""
    tokens = []
    index = 0
    length = len(text)
    while index < length:
        for kind, pattern in TOKEN_RULES:
            match = re.match(pattern, text[index:])
            if not match:
                continue
            value = match.group(0)
            if kind != "space":
                tokens.append((kind, value, index))
            index += len(value)
            break
        else:
            # 引号开头的字符串如果没闭合，字符串规则根本匹配不上，
            # 会掉到这里，得单独给提示，不然只说「无法识别的字符」没法查。
            if text[index] in "\"'":
                raise QueryError("位置 %d：字符串缺少结尾的引号" % (index + 1))
            raise QueryError(
                "位置 %d：无法识别的字符 %r" % (index + 1, text[index]))
    tokens.append(("end", "", length))
    return tokens


# ============================================================
# 语法（递归下降）
# ============================================================
# AST 用嵌套 tuple 表示，不建节点类 —— 项目风格偏向少抽象。
#   ("lit", 值)                                字面量；值为 ("$root",) 时表示当前上下文
#   ("path", 起始表达式, [(步骤, 参数), ...])    路径导航
#   ("binop", 运算符, 左, 右)                   二元运算
#   ("unary", 运算符, 表达式)                   一元运算
#   ("func", 函数名, [参数])                    函数调用
#   ("ternary", 条件, 真值, 假值)                三元
#   ("array", [元素])                           数组构造
#
# 步骤种类：("field", 名) ("index", n) ("range", 起, 止) ("wildcard", None)
#          ("descendant", 名或 None) ("filter", 条件表达式)


class Parser:
    """递归下降解析器。"""

    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    # ---------------- 基础 ----------------
    def peek(self):
        return self.tokens[self.pos]

    def kind(self):
        return self.tokens[self.pos][0]

    def value(self):
        return self.tokens[self.pos][1]

    def next(self):
        token = self.tokens[self.pos]
        self.pos += 1
        return token

    def accept(self, value):
        """当前 token 是这个值就吃掉并返回 True。"""
        if self.value() == value:
            self.pos += 1
            return True
        return False

    def expect(self, value, hint):
        if not self.accept(value):
            token = self.peek()
            if token[0] == "end":
                raise QueryError("%s（表达式已结束）" % hint)
            raise QueryError("位置 %d：%s，实际是 %r"
                             % (token[2] + 1, hint, token[1]))

    def error(self, message):
        token = self.peek()
        if token[0] == "end":
            raise QueryError("%s（表达式已结束）" % message)
        raise QueryError("位置 %d：%s，实际是 %r" % (token[2] + 1, message, token[1]))

    # ---------------- 表达式 ----------------
    def parse_expression(self):
        return self.parse_ternary()

    def parse_ternary(self):
        condition = self.parse_binary(0)
        if self.accept("?"):
            when_true = self.parse_expression()
            self.expect(":", "三元表达式缺少冒号")
            when_false = self.parse_expression()
            return ("ternary", condition, when_true, when_false)
        return condition

    def parse_binary(self, min_precedence):
        left = self.parse_unary()
        while True:
            op = self.value()
            precedence = BINARY_PRECEDENCE.get(op)
            if precedence is None or precedence < min_precedence:
                break
            self.next()
            right = self.parse_binary(precedence + 1)
            left = ("binop", op, left, right)
        return left

    def parse_unary(self):
        if self.value() == "-":
            self.next()
            return ("unary", "-", self.parse_unary())
        if self.value() == "not":
            self.next()
            return ("unary", "not", self.parse_unary())
        return self.parse_postfix()

    def parse_postfix(self):
        """在主体之后追加 . / [ ] 步骤。

        只有点号和方括号才引入步骤 —— 裸 * 必须留给乘法运算，
        取通配得写成 a.*（JSONata 本身也是这么消歧的）。
        """
        node = self.parse_primary()
        steps = []
        while True:
            value = self.value()
            if value == ".":
                self.next()
                steps.append(self.parse_step())
            elif value == "[":
                self.next()
                steps.append(self.parse_bracket())
            else:
                break
        if not steps:
            return node
        return ("path", node, steps)

    def parse_step(self):
        """解析点号后面的一个步骤：字段名 / 引号键 / 通配 / 递归下降。"""
        kind, value, position = self.peek()

        if kind == "string":
            self.next()
            return ("field", decode_string(value))

        if value == "**":
            self.next()
            if self.accept("."):
                return self.parse_descendant_tail()
            return ("descendant", None)

        if kind == "wildcard":
            self.next()
            return ("wildcard", None)

        if kind == "name":
            self.next()
            return ("field", value)

        if kind == "func":
            raise QueryError(
                "位置 %d：函数不能写在点号后面，请改用 $函数名(...) 的形式"
                % (position + 1))

        self.error("点号后面要跟字段名、* 或 **")

    def parse_descendant_tail(self):
        """**.key 或 **.* —— 已经吃掉 **. 之后解析后面的名字。"""
        kind, _, _ = self.peek()
        if kind == "name":
            return ("descendant", self.next()[1])
        if kind == "string":
            return ("descendant", decode_string(self.next()[1]))
        if kind == "wildcard":
            self.next()
            return ("descendant", None)
        self.error("** 后面要跟字段名或 *")

    def try_bracket_step(self):
        """试解析 [ 之后的下标 / 范围 / 引号键。不是就原样退回并返回 None。

        调用约定：调用方已经把 [ 消费掉了，且这里保证「判定不是下标」时
        游标一动不动。但一旦吃到 .. 就算锁定 —— 那已经是范围语法，
        后面写错要给范围自己的报错，不能再退回去当谓词解析，
        否则 a[0..b] 会报成「方括号没有闭合」，看不出真正的问题。
        """
        mark = self.pos

        if self.kind() == "number" or self.value() == "-":
            try:
                first = self.parse_number()
            except QueryError:
                self.pos = mark
            else:
                if self.accept(".."):
                    end_value = self.parse_bracket_end()
                    self.expect("]", "方括号没有闭合")
                    return ("range", first, end_value)
                if self.accept("]"):
                    return ("index", first)
                self.pos = mark
        elif self.kind() == "string":
            key = decode_string(self.next()[1])
            if self.accept("]"):
                return ("field", key)
            self.pos = mark

        self.pos = mark
        return None

    def parse_bracket(self):
        """解析方括号：下标、范围、引号键或谓词。"""
        # a[0] / a["带 空格的键"] 先用同一套试解析，不是再当谓词
        step = self.try_bracket_step()
        if step is not None:
            return step

        condition = self.parse_expression()
        self.expect("]", "方括号没有闭合")
        return ("filter", condition)

    def parse_number(self):
        """读一个整数（下标用），支持负号。"""
        sign = 1
        if self.value() == "-":
            self.next()
            sign = -1
        if self.kind() != "number":
            raise QueryError("下标必须是整数")
        text = self.next()[1]
        if "." in text:
            raise QueryError("下标必须是整数，不能是小数")
        return sign * int(text)

    def parse_bracket_end(self):
        if self.kind() != "number" and self.value() != "-":
            self.error("范围 [起..止] 的两端必须是整数")
        return self.parse_number()

    def parse_primary(self):
        kind, value, _ = self.peek()

        if value == "(":
            self.next()
            inner = self.parse_expression()
            self.expect(")", "括号没有闭合")
            return inner

        if value == "[":
            # 裸的 [0] / [-1] / [0..2] / ["k"] 当「根的下标」处理，
            # 而不是「含一个元素的数组构造」—— 在查看器里下标用处大得多，
            # 而 [0] 这种单元素数组构造基本没人写。
            self.next()
            step = self.try_bracket_step()
            if step is not None:
                return ("path", ("lit", ("$root",)), [step])

            # 数组构造：[expr, expr]
            items = []
            if self.value() != "]":
                items.append(self.parse_expression())
                while self.accept(","):
                    items.append(self.parse_expression())
            self.expect("]", "方括号没有闭合")
            return ("array", items)

        if value == "{":
            raise QueryError("对象构造 {...} 暂不支持")

        if kind == "root":
            self.next()
            return ("lit", ("$root",))

        if kind == "func":
            return self.parse_function()

        if kind == "string":
            self.next()
            return ("lit", decode_string(value))

        if kind == "number":
            self.next()
            return ("lit", float(value) if "." in value else int(value))

        if kind == "wildcard":
            # 前缀位置的 * / ** 作用在「当前上下文」上，不是字面量。
            # parse_postfix 不认裸 *，所以走到这里的一定是前缀位置。
            self.next()
            if value == "**":
                step = self.parse_descendant_tail() if self.accept(".") \
                    else ("descendant", None)
            else:
                step = ("wildcard", None)
            return ("path", ("lit", ("$root",)), [step])

        if kind == "name":
            if value == "true":
                self.next()
                return ("lit", True)
            if value == "false":
                self.next()
                return ("lit", False)
            if value == "null":
                self.next()
                return ("lit", None)
            # 裸名字表示「当前上下文的字段」—— 谓词 a[price>100] 里的 price
            # 取的是候选自己的值，而不是根节点的。
            self.next()
            return ("path", ("lit", ("$root",)), [("field", value)])

        self.error("这里需要一个字段名或值")

    def parse_function(self):
        _, value, position = self.peek()
        self.next()
        name = value[1:]      # 去掉开头的 $
        if name not in FUNCTIONS:
            raise QueryError(
                "位置 %d：不支持的函数 $%s。可用：%s"
                % (position + 1, name, "、".join(sorted(FUNCTIONS))))

        self.expect("(", "函数名后面要跟左括号")
        args = []
        if self.value() != ")":
            args.append(self.parse_expression())
            while self.accept(","):
                args.append(self.parse_expression())
        self.expect(")", "函数调用的括号没有闭合")

        expected = FUNCTIONS[name]
        if len(args) != expected:
            raise QueryError(
                "$%s 需要 %d 个参数，实际给了 %d 个" % (name, expected, len(args)))
        return ("func", name, args)


def parse(text):
    """解析表达式，返回 AST。语法错误抛 QueryError。"""
    stripped = (text or "").strip()
    if not stripped:
        raise QueryError("请输入查询表达式")

    for token, hint in UNSUPPORTED_HINTS:
        if token in stripped:
            raise QueryError("%s 暂不支持" % hint)

    parser = Parser(tokenize(stripped))
    ast = parser.parse_expression()
    if parser.kind() != "end":
        token = parser.peek()
        raise QueryError("位置 %d：多余的内容 %r" % (token[2] + 1, token[1]))
    return ast


def decode_string(token):
    """把带引号的字面量还原成字符串，支持 \\n \\t \\" 等转义。"""
    body = token[1:-1]
    result = []
    index = 0
    while index < len(body):
        char = body[index]
        if char == "\\" and index + 1 < len(body):
            nxt = body[index + 1]
            mapping = {"n": "\n", "t": "\t", "r": "\r",
                       "\\": "\\", "'": "'", '"': '"'}
            result.append(mapping.get(nxt, nxt))
            index += 2
            continue
        result.append(char)
        index += 1
    return "".join(result)


# ============================================================
# 求值
# ============================================================
# 全程用「节点序列」[(path, value), ...] 流转，每一步都是序列 -> 序列。
# 序列不去重、不合并 —— 两个节点值相同但路径不同，去重会让高亮丢一半。


def evaluate(ast, root):
    """求值，返回 [(path, value), ...]。"""
    return eval_node(ast, [("", root)])


def current_context(value):
    """判断字面量是不是「当前上下文」标记。"""
    return isinstance(value, tuple) and value and value[0] == "$root"


def value_nodes(value):
    """把算出来的值包成节点序列（没有对应文档节点，路径记 None）。"""
    return [(None, value)]


def child_path(path, key):
    """给子节点拼路径；本身就没有文档路径的值操作后仍然保持 None。"""
    if path is None:
        return None
    return join_path(path, key)


def flat_items(nodes):
    """把节点序列里的数组摊平成元素序列。下标与聚合都基于摊平结果。"""
    result = []
    for path, value in nodes:
        if isinstance(value, list):
            for index, item in enumerate(value):
                result.append((child_path(path, index), item))
        else:
            result.append((path, value))
    return result


def eval_node(node, nodes):
    kind = node[0]

    if kind == "lit":
        value = node[1]
        # $ 指向当前上下文 —— 顶层是根文档，谓词里是候选节点本身
        return nodes if current_context(value) else value_nodes(value)

    if kind == "array":
        result = []
        for item in node[1]:
            result.extend(eval_node(item, nodes))
        return value_nodes([value for _, value in result])

    if kind == "path":
        current = eval_node(node[1], nodes)
        for step in node[2]:
            current = apply_step(current, step)
        return current

    if kind == "binop":
        return eval_binop(node, nodes)

    if kind == "unary":
        return eval_unary(node, nodes)

    if kind == "func":
        return FUNCTION_TABLE[node[1]]([eval_node(arg, nodes) for arg in node[2]])

    if kind == "ternary":
        if truthy(eval_node(node[1], nodes)):
            return eval_node(node[2], nodes)
        return eval_node(node[3], nodes)

    raise QueryError("无法求值的表达式：%s" % kind)


# ---------------- 路径步骤 ----------------


def apply_step(nodes, step):
    kind = step[0]
    if kind == "field":
        return step_field(nodes, step[1])
    if kind == "index":
        return step_index(nodes, step[1])
    if kind == "range":
        return step_range(nodes, step[1], step[2])
    if kind == "wildcard":
        return step_wildcard(nodes)
    if kind == "descendant":
        return step_descendant(nodes, step[1])
    if kind == "filter":
        return step_filter(nodes, step[1])
    raise QueryError("不支持的路径步骤：%s" % kind)


def step_field(nodes, name):
    """取字段。值是数组时自动投影到每个元素（JSONata 的隐式映射）。

    a = [{"b":1},{"b":2}] 时 a.b 得到两个值，路径是 a[0].b / a[1].b；
    而 a = {"b":[1,2]} 时 a.b 只有一条，值是整个数组 —— 树上高亮的正是
    那个数组节点本身，这也正是界面上期望看到的效果。
    """
    result = []
    for path, value in nodes:
        if isinstance(value, list):
            for index, item in enumerate(value):
                if isinstance(item, dict) and name in item:
                    base = child_path(path, index)
                    result.append((child_path(base, name), item[name]))
        elif isinstance(value, dict) and name in value:
            result.append((child_path(path, name), value[name]))
    return result


def step_index(nodes, index):
    """按下标取，负数从尾部数。标量不能被下标取。"""
    if not any(isinstance(value, list) for _, value in nodes):
        return []
    items = flat_items(nodes)
    actual = index if index >= 0 else len(items) + index
    return [items[actual]] if 0 <= actual < len(items) else []


def step_range(nodes, start, end):
    """按下标闭区间取，两端都含。"""
    if not any(isinstance(value, list) for _, value in nodes):
        return []
    items = flat_items(nodes)
    size = len(items)
    low = start if start >= 0 else size + start
    high = end if end >= 0 else size + end
    return [items[position] for position in range(max(0, low), min(size, high + 1))]


def step_wildcard(nodes):
    """* 取所有直接子节点：对象取所有值，数组取所有元素。"""
    result = []
    for path, value in nodes:
        if isinstance(value, dict):
            for key, child in value.items():
                result.append((child_path(path, key), child))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                result.append((child_path(path, index), child))
    return result


def step_descendant(nodes, name):
    """**.name 递归收集所有同名后代；name 为 None 时收集全部后代。"""
    result = []
    for path, value in nodes:
        collect_descendants(path, value, name, result)
    return result


def collect_descendants(path, value, name, result):
    """递归收集后代。命中上限就停，避免畸形文档把内存吃光。"""
    if len(result) >= MAX_DESCENDANT_NODES:
        return
    if isinstance(value, dict):
        children = value.items()
    elif isinstance(value, list):
        children = enumerate(value)
    else:
        return
    for key, child in children:
        next_path = child_path(path, key)
        if name is None or key == name:
            result.append((next_path, child))
            if len(result) >= MAX_DESCENDANT_NODES:
                return
        collect_descendants(next_path, child, name, result)


def step_filter(nodes, condition):
    """谓词过滤：a[price>100] / a[active] / a[not ok]。

    统一在摊平后的序列上做，所以 a[0]（a 是数组）和 a.b[0]（a.b 投影出
    多个数组）走的是同一套规则。下标和范围在语法阶段就分派出去了
    （见 parse_bracket），这里一律按真值判断。

    注意这里不照搬 JSONata 的「结果是数字就当索引」规则：那会让
    a[b] 遇到 b=0 时静默变成「取第一项」，而不是「按 b 的真假过滤」——
    在 JSON 查看器里后者才是人的预期。
    """
    items = flat_items(nodes)
    return [(path, value) for path, value in items
            if truthy(eval_node(condition, [(path, value)]))]


def truthy(nodes):
    """真值判断：空序列、false、null、0、空串、空容器都为假。"""
    for _, value in nodes:
        if value is None or value is False:
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if value == 0:
                continue
        if isinstance(value, str) and value == "":
            continue
        if isinstance(value, (list, dict)) and not value:
            continue
        return True
    return False


def single_value(nodes):
    """把节点序列收敛成一个值，用于二元运算。"""
    if not nodes:
        return None
    if len(nodes) == 1:
        return nodes[0][1]
    return [value for _, value in nodes]


# ---------------- 运算符 ----------------


def eval_binop(node, nodes):
    _, op, left_node, right_node = node

    if op == "and":
        return value_nodes(truthy(eval_node(left_node, nodes))
                           and truthy(eval_node(right_node, nodes)))
    if op == "or":
        return value_nodes(truthy(eval_node(left_node, nodes))
                           or truthy(eval_node(right_node, nodes)))

    left = single_value(eval_node(left_node, nodes))
    right = single_value(eval_node(right_node, nodes))
    return value_nodes(apply_operator(op, left, right))


def apply_operator(op, left, right):
    if op == "=":
        return values_equal(left, right)
    if op == "!=":
        return not values_equal(left, right)
    if op == "in":
        if not isinstance(right, (list, tuple, str, dict)):
            return False
        try:
            return left in right
        except TypeError:
            raise QueryError("in 运算右边的类型不支持包含判断")
    if op == "&":
        return to_text(left) + to_text(right)

    if op in (">", "<", ">=", "<="):
        # 字段不存在时求值结果是 None，和任何东西比大小都不成立。
        # 这里返回假而不是报错 —— 谓词里拿不存在的字段做比较是常见写法。
        if left is None or right is None:
            return False
        try:
            if op == ">":
                return left > right
            if op == "<":
                return left < right
            if op == ">=":
                return left >= right
            return left <= right
        except TypeError:
            raise QueryError("无法比较 %s 与 %s（类型不同）"
                             % (type_name(left), type_name(right)))

    try:
        left_number = as_number(left)
        right_number = as_number(right)
    except (TypeError, ValueError):
        raise QueryError("算术运算要求两边都是数字，实际是 %s 与 %s"
                         % (type_name(left), type_name(right)))

    if op == "+":
        return left_number + right_number
    if op == "-":
        return left_number - right_number
    if op == "*":
        return left_number * right_number
    if op == "/":
        if right_number == 0:
            raise QueryError("除数不能为 0")
        return left_number / right_number
    if op == "%":
        if right_number == 0:
            raise QueryError("取余的除数不能为 0")
        return left_number % right_number
    raise QueryError("不支持的运算符 %r" % op)


def values_equal(left, right):
    """布尔和数字不能算相等 —— Python 里 True == 1，JSON 里不是。"""
    if isinstance(left, bool) != isinstance(right, bool):
        return False
    return left == right


def eval_unary(node, nodes):
    _, op, operand = node
    if op == "not":
        return value_nodes(not truthy(eval_node(operand, nodes)))
    value = single_value(eval_node(operand, nodes))
    try:
        return value_nodes(-as_number(value))
    except (TypeError, ValueError):
        raise QueryError("取负要求是数字，实际是 %s" % type_name(value))


# ---------------- 类型与转换 ----------------


def as_number(value):
    if isinstance(value, bool):
        raise TypeError("布尔值不能当数字")
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return float(value)
    raise TypeError("不是数字")


def to_text(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def type_name(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "布尔"
    if isinstance(value, int):
        return "整数"
    if isinstance(value, float):
        return "浮点"
    if isinstance(value, str):
        return "字符串"
    if isinstance(value, list):
        return "数组"
    if isinstance(value, dict):
        return "对象"
    return type(value).__name__


# ============================================================
# 函数实现
# ============================================================
# 统一签名：收 [(path, value), ...] 的列表，返回同样形状的节点序列。
# 这样 $max(a.price) 能保住胜出项的真实路径，结果行点一下就能跳过去。


def numbers_of(nodes, name):
    """把节点序列转成数字，返回 (路径, 原值, 数字) 三元组列表。"""
    pairs = []
    for path, value in flat_items(nodes):
        try:
            pairs.append((path, value, as_number(value)))
        except (TypeError, ValueError):
            raise QueryError("$%s 要求全是数字，实际含 %s"
                             % (name, type_name(value)))
    return pairs


def fn_count(args):
    return value_nodes(len(flat_items(args[0])))


def fn_sum(args):
    return value_nodes(sum(item[2] for item in numbers_of(args[0], "sum")))


def fn_average(args):
    pairs = numbers_of(args[0], "average")
    if not pairs:
        return value_nodes(None)
    return value_nodes(sum(item[2] for item in pairs) / len(pairs))


def fn_max(args):
    pairs = numbers_of(args[0], "max")
    if not pairs:
        return []
    best = max(pairs, key=lambda item: item[2])
    return [(best[0], best[1])]


def fn_min(args):
    pairs = numbers_of(args[0], "min")
    if not pairs:
        return []
    worst = min(pairs, key=lambda item: item[2])
    return [(worst[0], worst[1])]


def fn_keys(args):
    value = single_value(args[0])
    return value_nodes(list(value.keys()) if isinstance(value, dict) else [])


def fn_values(args):
    """取对象的所有值。保住子节点真实路径，方便回树上定位。"""
    if len(args[0]) == 1 and isinstance(args[0][0][1], dict):
        path, value = args[0][0]
        return [(child_path(path, key), child) for key, child in value.items()]
    return flat_items(args[0])


def fn_length(args):
    value = single_value(args[0])
    if isinstance(value, (list, str, dict)):
        return value_nodes(len(value))
    return value_nodes(0 if value is None else 1)


def fn_distinct(args):
    """按值去重，保留首次出现的节点（路径也跟着留住）。"""
    seen = []
    markers = set()
    for path, value in flat_items(args[0]):
        marker = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        if marker in markers:
            continue
        markers.add(marker)
        seen.append((path, value))
    return seen


def fn_string(args):
    return value_nodes(to_text(single_value(args[0])))


def fn_number(args):
    value = single_value(args[0])
    try:
        return value_nodes(as_number(value))
    except (TypeError, ValueError):
        raise QueryError("$number 无法把 %s 转成数字" % type_name(value))


def fn_exists(args):
    """字段存在即为真 —— 值是 null 也算存在，所以不能看返回值是不是 None。"""
    return value_nodes(bool(args[0]))


def fn_type(args):
    return value_nodes(type_name(single_value(args[0])))


def fn_boolean(args):
    return value_nodes(truthy(args[0]))


def fn_uppercase(args):
    return value_nodes(to_text(single_value(args[0])).upper())


def fn_lowercase(args):
    return value_nodes(to_text(single_value(args[0])).lower())


def fn_trim(args):
    return value_nodes(to_text(single_value(args[0])).strip())


def fn_split(args):
    text = to_text(single_value(args[0]))
    separator = to_text(single_value(args[1]))
    return value_nodes(list(text) if separator == "" else text.split(separator))


def fn_join(args):
    separator = to_text(single_value(args[1]))
    return value_nodes(
        separator.join(to_text(value) for _, value in flat_items(args[0])))


def fn_contains(args):
    return value_nodes(
        to_text(single_value(args[1])) in to_text(single_value(args[0])))


def fn_substring(args):
    text = to_text(single_value(args[0]))
    try:
        start = int(as_number(single_value(args[1])))
    except (TypeError, ValueError):
        raise QueryError("$substring 的起始位置必须是数字")
    return value_nodes(text[start:])


def first_number(nodes, name):
    """取节点序列里的第一个数字；没有可用的数字就报清晰的错。"""
    pairs = numbers_of(nodes, name)
    if not pairs:
        raise QueryError("$%s 需要一个数字参数" % name)
    return pairs[0][2]


def fn_abs(args):
    return value_nodes(abs(first_number(args[0], "abs")))


def fn_floor(args):
    return value_nodes(math.floor(first_number(args[0], "floor")))


def fn_ceil(args):
    return value_nodes(math.ceil(first_number(args[0], "ceil")))


def fn_round(args):
    return value_nodes(int(round(first_number(args[0], "round"))))


def fn_sqrt(args):
    value = first_number(args[0], "sqrt")
    if value < 0:
        raise QueryError("$sqrt 不能对负数开方")
    return value_nodes(math.sqrt(value))


def fn_sort(args):
    """排序后仍返回节点序列，路径保留。"""
    items = flat_items(args[0])
    try:
        return sorted(items, key=lambda item: item[1])
    except TypeError:
        return sorted(items, key=lambda item: to_text(item[1]))


def fn_reverse(args):
    value = single_value(args[0])
    if isinstance(value, str):
        return value_nodes(value[::-1])
    if isinstance(value, list):
        return value_nodes(list(reversed(value)))
    return list(reversed(flat_items(args[0])))


def fn_first(args):
    items = flat_items(args[0])
    return [items[0]] if items else []


def fn_last(args):
    items = flat_items(args[0])
    return [items[-1]] if items else []


FUNCTION_TABLE = {
    "count": fn_count, "sum": fn_sum, "max": fn_max, "min": fn_min,
    "average": fn_average, "keys": fn_keys, "values": fn_values,
    "length": fn_length, "distinct": fn_distinct, "boolean": fn_boolean,
    "string": fn_string, "number": fn_number, "exists": fn_exists,
    "type": fn_type, "uppercase": fn_uppercase, "lowercase": fn_lowercase,
    "trim": fn_trim, "split": fn_split, "join": fn_join,
    "contains": fn_contains, "substring": fn_substring,
    "abs": fn_abs, "floor": fn_floor, "ceil": fn_ceil,
    "round": fn_round, "sqrt": fn_sqrt,
    "sort": fn_sort, "reverse": fn_reverse,
    "first": fn_first, "last": fn_last,
}


# ============================================================
# 对外入口
# ============================================================


def run_query(text, root, limit=0):
    """执行查询，返回 (结果列表, 是否被截断)。

    结果每项是 {"path", "value", "text", "type"}；path 为 None 表示这是
    算出来的值（如 $sum(...) 的结果），文档里没有对应节点。
    """
    ast = parse(text)
    nodes = evaluate(ast, root)
    truncated = bool(limit) and len(nodes) > limit
    if truncated:
        nodes = nodes[:limit]

    results = []
    for path, value in nodes:
        results.append({
            "path": path,
            "value": value,
            "text": render_value(value),
            "type": type_name(value),
        })
    return results, truncated


def render_value(value, limit=200):
    """结果面板里显示的值文本。超长截断，避免一行撑爆。"""
    text = to_text(value)
    if len(text) > limit:
        return text[:limit] + "…"
    return text


def results_json(results, indent=4):
    """把查询结果拼成 JSON 文本，供结果面板的 JSON 选项卡展示。

    拼的是「值的数组」而不是「路径 -> 值」的对象：查询结果多数是筛选
    出来的若干个同质节点（比如一批 price），值数组能直接粘到别的工具里
    接着用；带路径的对象在这个场景里更长也更啰嗦。
    """
    values = [item["value"] for item in results]
    return json.dumps(values, ensure_ascii=False, indent=indent)


def results_summary(results, truncated=False, missing=0, limit=0):
    """结果面板标题里那句话。表格页与 JSON 页共用，两处口径必须一致。"""
    text = "查询命中 %d 个节点" % len(results)
    if truncated:
        text += "（已截断，只取前 %d 个）" % limit
    if missing:
        text += " · 其中 %d 个未在树中渲染" % missing
    return text


def describe_syntax():
    """给界面用的语法速查文本，放在查询框的 tooltip 里。"""
    return (
        "路径 a.b.c    下标 a[0] / a[-1]    范围 a[0..2]    通配 a.*    递归 **.price\n"
        "过滤 a[price>1000]    运算 = != > < and or not & + - * /    三元 cond ? a : b\n"
        "函数 $count $sum $max $min $average $keys $values $length $distinct\n"
        "     $first $last $sort $reverse $string $number $type $exists $boolean\n"
        "     $uppercase $lowercase $trim $split $join $contains $substring\n"
        "     $abs $floor $ceil $round $sqrt"
    )


# ============================================================
# 自动补全
# ============================================================
# 思路：把「光标前的文本」回退成最长的可解析前缀，求值拿到当前作用域的
# 节点，再从这些节点收集键名。这样在 a[ 后面提示的自然是 a 元素的键，
# 在 a[i= 后面提示的是该字段出现过的取值。
#
# 候选统一返回 (补全文本, 说明)。说明只用于展示，不会被补进输入框。

FUNCTION_NOTES = {
    "count": "计数", "sum": "求和", "max": "最大值", "min": "最小值",
    "average": "平均值", "keys": "键名列表", "values": "值列表",
    "length": "长度", "distinct": "去重", "boolean": "真值",
    "string": "转文本", "number": "转数字", "exists": "字段是否存在",
    "type": "类型名", "uppercase": "转大写", "lowercase": "转小写",
    "trim": "去首尾空白", "split": "按分隔符切分", "join": "拼接",
    "contains": "是否包含", "substring": "取子串",
    "abs": "绝对值", "floor": "向下取整", "ceil": "向上取整",
    "round": "四舍五入", "sqrt": "平方根",
    "sort": "排序", "reverse": "反转", "first": "取第一个", "last": "取最后一个",
}

KEYWORDS = ["and", "or", "not", "in", "true", "false", "null"]

# 建候选时的上限，超大文档下防止一次收集几万个键
MAX_SUGGEST_KEYS = 200


def current_word(text):
    """光标前正在输入的那个词（不含 $，$ 由调用方判断）。"""
    match = re.search(r"[A-Za-z_][A-Za-z0-9_]*$", text or "")
    return match.group(0) if match else ""


def suggest(text, root):
    """推断光标处该提示什么，返回 (正在输入的词, [(补全文本, 说明), ...])。

    词为空表示不按前缀过滤（刚敲完 . [ 这类分隔符，作用域刚变）。
    """
    text = text or ""

    # 函数名与文档无关，任何时候都能提示
    match = re.search(r"\$[A-Za-z_][A-Za-z0-9_]*$", text)
    if match:
        return match.group(0), function_candidates()
    if text.endswith("$"):
        return "$", function_candidates()

    if root is None:
        return "", []

    # 光标落在未闭合的字符串字面量里 —— 补该字段出现过的文本值
    opening = open_quote(text)
    if opening is not None:
        body, start, mark = opening
        return body, value_candidates(text[:start], root, mark)

    word = current_word(text)
    head = text[:len(text) - len(word)]

    # 等号后面补取值
    if head.rstrip().endswith("="):
        values = value_candidates(head, root, None)
        # 这个字段还没出现过任何取值时，至少给上字面量
        return word, values or literal_candidates()

    candidates = key_candidates(head, root)
    # 有字段候选时不再混入关键字 —— 这里几乎都是在写字段名，混着提示反而碍事。
    # 只有在表达式开头、没有字段可取时才提示关键字。
    if not candidates:
        candidates = keyword_candidates()
    return word, candidates


def open_quote(text):
    """光标是否落在未闭合的字符串里。

    是则返回 (已输入内容, 引号位置, 引号字符)，否则返回 None。
    引号计数按奇偶判断，字符串里再套引号的情况这里不处理。
    """
    for mark in ("'", '"'):
        if text.count(mark) % 2 == 1:
            start = text.rfind(mark)
            return text[start + 1:], start, mark
    return None


def function_candidates():
    return [("$" + name, FUNCTION_NOTES.get(name, "函数"))
            for name in sorted(FUNCTIONS)]


def keyword_candidates():
    return [(name, "关键字") for name in KEYWORDS]


def literal_candidates():
    return [("true", "布尔"), ("false", "布尔"), ("null", "空值")]


def scope_nodes(text, root):
    """把光标前的文本还原成「当前作用域」的节点序列。

    做法是逐字回退找最长的可解析前缀。输入过程中的表达式必然残缺，
    回退到最后一个能解析的位置，它指向的就是用户此刻所在的那一层。
    """
    text = (text or "").strip()
    if not text:
        return [("", root)]

    # 末尾的分隔符本身不是表达式的一部分，先去掉才可能解析成功
    while text and text[-1] in ".,[(":
        text = text[:-1].rstrip()
    if not text:
        return [("", root)]

    for cut in range(len(text), 0, -1):
        try:
            ast = parse(text[:cut])
        except QueryError:
            continue
        try:
            return evaluate(ast, root)
        except QueryError:
            return []
    return []


def key_candidates(head, root):
    """作用域节点的子键。数组会展开到元素，这样 a[ 后面提示的是元素字段。"""
    result = []
    for _, value in scope_nodes(head, root):
        for item in (value if isinstance(value, list) else [value]):
            if not isinstance(item, dict):
                continue
            for key, child in item.items():
                name = str(key)
                if any(name == existing for existing, _ in result):
                    continue
                result.append((name, short_type(child)))
                if len(result) >= MAX_SUGGEST_KEYS:
                    return result
    return result


def trailing_path(text):
    """取出末尾那一段路径，如 a.b[0].c；取不到返回空串。

    从后往前扫，碰到方括号先配对跳过，碰到别的运算符就停。
    """
    text = (text or "").rstrip()
    index = len(text)
    depth = 0
    while index > 0:
        char = text[index - 1]
        if char in "])":
            depth += 1
            index -= 1
        elif char in "[(":
            if depth == 0:
                break
            depth -= 1
            index -= 1
        elif char in "\"'":
            start = text.rfind(char, 0, index - 1)
            if start < 0:
                break
            index = start
        elif char == "." or char.isalnum() or char == "_":
            index -= 1
        else:
            break
    return text[index:].lstrip(".")


def value_candidates(text, root, quote):
    """等号右边提示该字段出现过的取值。quote 非空表示补上配对的引号。"""
    head = (text or "").rstrip()
    if head.endswith("="):
        head = head[:-1].rstrip()
    path = trailing_path(head)
    if not path:
        return []

    scope = scope_nodes(head[:len(head) - len(path)], root)
    nodes = select_relative(scope, path)

    result = []
    for _, value in nodes:
        for item in (value if isinstance(value, list) else [value]):
            if isinstance(item, (dict, list)):
                continue
            text_of_value = to_text(item)
            if not text_of_value:
                continue
            if quote:
                # 用户已经打开了引号，把收尾的那一个一起补上更省事
                if not isinstance(item, str):
                    continue
                name = text_of_value + quote
            else:
                name = '"%s"' % text_of_value if isinstance(item, str) \
                    else text_of_value
            if any(name == existing for existing, _ in result):
                continue
            result.append((name, type_name(item)))
            if len(result) >= MAX_SUGGEST_KEYS:
                return result
    return result


def select_relative(nodes, path):
    """对作用域里的每个节点应用一段相对路径；$ 在求值里就代表当前节点。"""
    try:
        ast = parse("$." + path)
    except QueryError:
        return []
    result = []
    for _, value in nodes:
        try:
            result.extend(evaluate(ast, value))
        except QueryError:
            continue
    return result


def short_type(value):
    """补全候选后面的说明：类型，容器带上条目数。"""
    if isinstance(value, dict):
        return "对象 %d 项" % len(value)
    if isinstance(value, list):
        return "数组 %d 项" % len(value)
    return type_name(value)
