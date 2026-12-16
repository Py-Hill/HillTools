# -*- coding: utf-8 -*-
"""验证 JSON 查询引擎（tools/jsonata_lite.py）。

重点在两件事：
  1. 求值语义对不对（尤其是数组的隐式投影、布尔与数字的区分）
  2. **返回的路径与 crawler_core.join_path 完全一致** —— 这是界面上能把
     查询结果高亮到树上那一行的前提，路径错了功能就是废的。

用法（在项目根目录执行）：
    venv\\Scripts\\python.exe tests\\test_jsonata_lite.py
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools import jsonata_lite
from tools.crawler_core import join_path

LINES = []
PASS = []
FAIL = []

# 一份贴近真实接口返回的样本
FLIGHTS = {
    "allPrices": [
        {"arrAirport": "HGH", "price": 1200, "flightNo": "CA1701"},
        {"arrAirport": "PEK", "price": 800, "flightNo": "CA1702"},
        {"arrAirport": "HGH", "price": 1500, "flightNo": "CA1703"},
    ],
    "name": "国航",
}


def check(name, got, want):
    if got == want:
        PASS.append(name)
    else:
        FAIL.append((name, got, want))


def run(text, root, limit=0):
    """执行查询，返回结果列表。"""
    results, _ = jsonata_lite.run_query(text, root, limit)
    return results


def paths(text, root, limit=0):
    """只取路径列表，路径类用例写起来短一些。"""
    return [item["path"] for item in run(text, root, limit)]


def values(text, root, limit=0):
    """只取值的列表。"""
    return [item["value"] for item in run(text, root, limit)]


def error_of(text, root=None):
    """执行查询并取回错误信息；没报错返回空串。"""
    if root is None:
        root = {}
    try:
        jsonata_lite.run_query(text, root)
    except jsonata_lite.QueryError as error:
        return "%s" % error
    return ""


# ============================================================
# 一、字段与路径
# ============================================================

check("根节点取到整棵文档", values("$", {"a": 1}), [{"a": 1}])
check("根节点路径为空串", paths("$", {"a": 1}), [""])
check("单层字段", paths("a", {"a": 1}), ["a"])
check("三层字段", paths("a.b.c", {"a": {"b": {"c": 3}}}), ["a.b.c"])
check("值本身是数组时不展开", values("a.b", {"a": {"b": [1, 2]}}), [[1, 2]])
check("值本身是数组时路径指向数组节点",
      paths("a.b", {"a": {"b": [1, 2]}}), ["a.b"])

check("数组自动投影出多个值", values("a.b", {"a": [{"b": 1}, {"b": 2}]}), [1, 2])
check("投影后的路径带下标",
      paths("a.b", {"a": [{"b": 1}, {"b": 2}]}), ["a[0].b", "a[1].b"])
check("投影后还能继续往下取",
      paths("a.b.c", {"a": [{"b": {"c": 1}}]}), ["a[0].b.c"])

# 非标识符的键，join_path 会写成 [""] 形式，路径必须对得上
check("带空格的键用引号写法",
      paths('a["a b"]', {"a": {"a b": 1}}), [join_path("a", "a b")])
check("带点的键用引号写法",
      paths('a["a.b"]', {"a": {"a.b": 1}}), [join_path("a", "a.b")])
check("中文键的路径与 join_path 一致",
      paths('a["带 空格的键"]', {"a": {"带 空格的键": 5}}),
      [join_path("a", "带 空格的键")])

check("递归查找", paths("**.z", {"x": {"y": {"z": 1}}}), ["x.y.z"])
check("递归查找命中多处",
      paths("**.price", FLIGHTS),
      ["allPrices[0].price", "allPrices[1].price", "allPrices[2].price"])
check("递归在数组里也生效",
      paths("**.b", {"a": [{"b": 1}, {"n": {"b": 2}}]}), ["a[0].b", "a[1].n.b"])


# ============================================================
# 二、下标、范围、通配
# ============================================================

check("正下标", values("a[0]", {"a": [10, 20, 30]}), [10])
check("负下标取倒数第一个", values("a[-1]", {"a": [10, 20, 30]}), [30])
check("负下标取倒数第二个", values("a[-2]", {"a": [10, 20, 30]}), [20])
check("下标越界返回空", values("a[5]", {"a": [10, 20, 30]}), [])
check("下标路径带方括号", paths("a[1]", {"a": [10, 20]}), ["a[1]"])

check("范围取左闭右闭", values("a[0..2]", {"a": [10, 20, 30, 40]}), [10, 20, 30])
check("范围路径逐个正确", paths("a[1..2]", {"a": [10, 20, 30]}), ["a[1]", "a[2]"])

check("投影出的多个数组也能统一按下标取",
      values("a.b[1]", {"a": [{"b": [1, 2]}, {"b": [3, 4]}]}), [2])

check("通配取对象所有值", values("a.*", {"a": {"x": 1, "y": 2}}), [1, 2])
check("通配取数组所有元素", values("a.*", {"a": [1, 2, 3]}), [1, 2, 3])
check("根级通配", values("*", {"a": 1, "b": 2}), [1, 2])
check("通配路径带上键名", paths("a.*", {"a": {"x": 1}}), ["a.x"])


# ============================================================
# 三、谓词与运算符
# ============================================================

check("数字谓词过滤",
      paths("allPrices[price > 1000]", FLIGHTS),
      ["allPrices[0]", "allPrices[2]"])
check("字符串相等过滤",
      paths('allPrices[arrAirport = "PEK"]', FLIGHTS), ["allPrices[1]"])
check("复合条件过滤",
      paths('allPrices[price >= 1000 and arrAirport = "HGH"]', FLIGHTS),
      ["allPrices[0]", "allPrices[2]"])
check("过滤后再取字段（最常用的写法）",
      values('allPrices[arrAirport = "HGH"].price', FLIGHTS), [1200, 1500])

check("真值过滤：0 视为假", values("a[b]", {"a": [{"b": 0}, {"b": 1}]}), [{"b": 1}])
check("真值过滤：空串视为假",
      values("a[b]", {"a": [{"b": ""}, {"b": "x"}]}), [{"b": "x"}])
check("真值过滤：null 视为假",
      values("a[b]", {"a": [{"b": None}, {"b": True}]}), [{"b": True}])
check("not 取反", values("$count(a[not b])", {"a": [{"b": 0}, {"b": 1}]}), [1])

# Python 里 True == 1，JSON 里不是 —— 这条错了会把 flag=1 误判成 true
check("布尔与数字不相等", values('a[flag = true]', {"a": [{"flag": 1}]}), [])
check("布尔与布尔相等",
      values('a[flag = true]', {"a": [{"flag": True}]}), [{"flag": True}])
check("不等号同样区分布尔",
      values('a[flag != true]', {"a": [{"flag": 1}]}), [{"flag": 1}])

check("算术加法优先级", values("1 + 2 * 3", {}), [7])
check("括号改变优先级", values("(1 + 2) * 3", {}), [9])
check("减法", values("10 - 3", {}), [7])
check("除法", values("9 / 3", {}), [3])
check("取余", values("10 % 3", {}), [1])
check("字符串拼接", values('"a" & "b" & 1', {}), ["ab1"])
check("比较运算返回布尔", values("a.price > 10", {"a": {"price": 20}}), [True])
check("三元表达式走真分支", values("a > 1 ? 'yes' : 'no'", {"a": 2}), ["yes"])
check("三元表达式走假分支", values("a > 1 ? 'yes' : 'no'", {"a": 0}), ["no"])
check("in 运算符", values("'x' in a", {"a": ["x", "y"]}), [True])
check("字段不存在时比较为假", values("a.zzz > 1", {"a": {"b": 1}}), [False])
check("and 为真", values("a > 5 and a < 10", {"a": 7}), [True])
check("and 为假", values("a > 5 and a < 10", {"a": 1}), [False])
check("or 为真", values("a > 5 or a < 2", {"a": 1}), [True])


# ============================================================
# 四、函数
# ============================================================

check("$count 数元素", values("$count(a)", {"a": [1, 2, 3]}), [3])
check("$count 不存在的字段为 0", values("$count(zzz)", {"a": 1}), [0])
check("$sum 求和", values("$sum(a)", {"a": [1, 2, 3]}), [6])
check("$sum 对字符串报错",
      "要求全是数字" in error_of("$sum(a)", {"a": ["x"]}), True)
check("$sum 混入布尔也报错",
      "要求全是数字" in error_of("$sum(a)", {"a": [1, True]}), True)
check("$average 求平均", values("$average(a)", {"a": [2, 4, 6]}), [4])
check("$min 求最小", values("$min(a)", {"a": [3, 1, 2]}), [1])

# $max/$min 保留胜出节点的真实路径，结果行才能点击跳转
check("$max 返回胜出值本身", values("$max(allPrices.price)", FLIGHTS), [1500])
check("$max 保留胜出项路径",
      paths("$max(allPrices.price)", FLIGHTS), ["allPrices[2].price"])
check("$min 保留胜出项路径",
      paths("$min(allPrices.price)", FLIGHTS), ["allPrices[1].price"])

check("$keys 取键名", values("$keys($)", {"a": 1, "b": 2}), [["a", "b"]])
check("$values 取所有值", values("$values($)", {"a": 1, "b": 2}), [1, 2])
check("$values 保留子节点路径", paths("$values($)", {"a": 1}), ["a"])
check("$length 数字符串长度", values("$length(a)", {"a": "hello"}), [5])
check("$length 数数组元素", values("$length(a)", {"a": [1, 2]}), [2])
check("$distinct 去重保留顺序", values("$distinct(a)", {"a": [1, 2, 1, 3]}), [1, 2, 3])
check("$distinct 保留首次出现的路径",
      paths("$distinct(a)", {"a": [1, 2, 1]}), ["a[0]", "a[1]"])
check("$first / $last", values("[$first(a), $last(a)]", {"a": [1, 2, 3]}), [[1, 3]])
check("$uppercase", values("$uppercase(a)", {"a": "abc"}), ["ABC"])
check("$trim", values("$trim(a)", {"a": "  x  "}), ["x"])
check("$split", values("$split(a, ',')", {"a": "x,y"}), [["x", "y"]])
check("$join", values("$join(a, '-')", {"a": ["x", "y"]}), ["x-y"])
check("$string 把数字转文本", values("$string(a)", {"a": 1}), ["1"])
check("$number 把文本转数字", values("$number(a)", {"a": "1.5"}), [1.5])
check("$type 判类型", values("$type(a)", {"a": [1]}), ["数组"])
check("$exists 对 null 字段仍为真（字段本身是存在的）",
      values("$exists(a.b)", {"a": {"b": None}}), [True])
check("$exists 对缺失字段为假", values("$exists(a.zzz)", {"a": {}}), [False])
check("$sort 保留路径", paths("$sort(a)", {"a": [3, 1, 2]}), ["a[1]", "a[2]", "a[0]"])
check("$reverse 反转数组", values("$reverse(a)", {"a": [1, 2, 3]}), [[3, 2, 1]])
check("$round", values("$round(a)", {"a": 1.6}), [2])
check("$abs", values("$abs(a)", {"a": -3}), [3])

# 算出来的值在文档里没有对应节点，路径必须是 None，界面据此禁用跳转
check("运算结果路径为 None", paths("$sum(a)", {"a": [1]}), [None])


# ============================================================
# 五、不同形态的根
# ============================================================

check("数组根：按下标取", paths("$[0].name", [{"name": "x"}]), ["[0].name"])
check("数组根：字段投影", values("name", [{"name": "x"}, {"name": "y"}]), ["x", "y"])
check("数组根：$ 取到整个根", values("$", [1, 2]), [[1, 2]])
check("数组根：$count($)", values("$count($)", [1, 2]), [2])
check("标量根：$ 命中", values("$", 42), [42])
check("标量根：取字段返回空", values("a", 42), [])
check("空对象根：$ 命中", values("$", {}), [{}])
check("空对象根：通配返回空", values("*", {}), [])
check("空数组根：通配返回空", values("*", []), [])


# ============================================================
# 六、错误处理
# ============================================================

check("空表达式报错", "请输入查询表达式" in error_of(""), True)
check("纯空白表达式报错", "请输入查询表达式" in error_of("   "), True)
check("点号后没跟字段名", "点号后面要跟" in error_of("a."), True)
check("方括号没闭合", "方括号没有闭合" in error_of("a[0"), True)
check("括号没闭合", "括号没有闭合" in error_of("(1 + 2"), True)
check("多余内容", "多余的内容" in error_of("a b"), True)
check("未知函数", "不支持的函数 $foo" in error_of("$foo(a)"), True)
check("参数个数不对", "需要 1 个参数" in error_of("$count(a, b)"), True)
check("范围两端必须是整数", "必须是整数" in error_of("a[0..b]"), True)
check("字符串缺少结尾引号", "缺少结尾的引号" in error_of("'abc"), True)
check("非法字符", "无法识别的字符" in error_of("a ~ b"), True)
check("链式操作符给出提示", "链式操作符" in error_of("a ~> b"), True)
check("对象构造给出提示", "对象构造" in error_of("{}"), True)
check("除以 0 报错", "除数不能为 0" in error_of("1 / 0"), True)
check("取余的除数为 0 报错", "除数不能为 0" in error_of("1 % 0"), True)
check("错误信息带位置",
      error_of("a ~ b").startswith("位置 3"), True)


# ============================================================
# 七、截断
# ============================================================

BIG = {"a": list(range(100))}
check("截断后条数正确", len(run("a.*", BIG, 10)), 10)
check("截断标记为真", jsonata_lite.run_query("a.*", BIG, 10)[1], True)
check("没超限时不标截断", jsonata_lite.run_query("a.*", BIG, 1000)[1], False)
check("limit 为 0 表示不限条数", len(run("a.*", BIG)), 100)


# ============================================================
# 八、自动补全
# ============================================================


def names(text, root=FLIGHTS):
    """取候选里的补全文本列表。"""
    return [name for name, _ in jsonata_lite.suggest(text, root)[1]]


def prefix_of(text, root=FLIGHTS):
    return jsonata_lite.suggest(text, root)[0]


check("空表达式提示根字段", names(""), ["allPrices", "name"])
check("按前缀过滤交给补全器", prefix_of("all"), "all")
check("点号后提示子键", names("allPrices."), ["arrAirport", "price", "flightNo"])
check("方括号里提示元素字段（作用域跟着走）",
      names("allPrices["), ["arrAirport", "price", "flightNo"])
check("谓词里提示的是候选自己的字段",
      names("allPrices[arrAirport"), ["arrAirport", "price", "flightNo"])
check("过滤后再取字段用新作用域",
      names("allPrices[price > 1000]."), ["arrAirport", "price", "flightNo"])
check("深层作用域", names("a.b.c.", {"a": {"b": {"c": {"deep": 1}}}}), ["deep"])
check("等号后提示出现过的取值",
      names("allPrices[arrAirport = "), ['"HGH"', '"PEK"'])
check("字符串里的取值补上配对引号",
      names('allPrices[arrAirport = "'), ['HGH"', 'PEK"'])
check("$ 提示全部函数",
      len(names("$")) == len(jsonata_lite.FUNCTIONS), True)
check("$前缀提示", "$co" in jsonata_lite.suggest("$co", FLIGHTS)[0], True)
check("有字段候选时不再混关键字",
      "and" in names("allPrices."), False)
check("无字段可取时才给关键字", "true" in names("1 + "), True)
check("文档为空时不崩", names("a.b", None), [])
check("数组根提示元素字段", names("", [{"x": 1}, {"y": 2}]), ["x", "y"])
check("根数组下标后只看该元素",
      names("$[0].", [{"x": 1}, {"y": 2}]), ["x"])
check("取值候选去重",
      names("a[t = ", {"a": [{"t": 1}, {"t": 1}, {"t": 2}]}), ["1", "2"])
check("字段没出现过取值时退回字面量",
      names("a[t = ", {"a": [{"t": []}]}), ["true", "false", "null"])


# ============================================================
# 九、结果 JSON 组装
# ============================================================

# 比对时用 indent=None 压成一行，默认的 indent=4 是给界面展示用的
check("结果拼成值数组",
      jsonata_lite.results_json(run("a.*", {"a": [1, 2, 3]}), indent=None),
      "[1, 2, 3]")
check("多条结果按顺序组成数组",
      jsonata_lite.results_json(run("allPrices.price", FLIGHTS), indent=None),
      "[1200, 800, 1500]")
check("结果 JSON 保留嵌套结构",
      jsonata_lite.results_json(run("a.b", {"a": [{"b": [1]}, {"b": [2]}]}),
                                indent=None),
      "[[1], [2]]")
check("结果 JSON 保留字符串引号与中文",
      jsonata_lite.results_json(run("name", {"name": "国航"}), indent=None),
      '["国航"]')
check("空结果拼成空数组", jsonata_lite.results_json([], indent=None), "[]")
check("结果 JSON 能反解回原值",
      json.loads(jsonata_lite.results_json(run("allPrices.price", FLIGHTS))),
      [1200, 800, 1500])
check("默认缩进是 4 空格（界面展示用）",
      jsonata_lite.results_json(run("name", {"name": "x"})),
      "[\n    \"x\"\n]")

check("标题：基本命中数",
      jsonata_lite.results_summary(run("allPrices.price", FLIGHTS)),
      "查询命中 3 个节点")
check("标题：单条结果",
      jsonata_lite.results_summary(run("name", FLIGHTS)),
      "查询命中 1 个节点")
check("标题：截断说明",
      jsonata_lite.results_summary(run("name", FLIGHTS), True, 0, 2000),
      "查询命中 1 个节点（已截断，只取前 2000 个）")
check("标题：未渲染条数",
      jsonata_lite.results_summary(run("name", FLIGHTS), False, 3),
      "查询命中 1 个节点 · 其中 3 个未在树中渲染")
check("标题：截断与未渲染同时出现",
      jsonata_lite.results_summary(run("a", {"a": [1]}), True, 3, 500),
      "查询命中 1 个节点（已截断，只取前 500 个） · 其中 3 个未在树中渲染")


# ============================================================
# 报告
# ============================================================

LINES.append("=" * 62)
LINES.append("JSON 查询引擎测试")
LINES.append("=" * 62)
LINES.append("通过 %d 项，失败 %d 项" % (len(PASS), len(FAIL)))
if FAIL:
    LINES.append("")
    LINES.append("失败明细：")
    for name, got, want in FAIL:
        LINES.append("  [X] %s" % name)
        LINES.append("      实际: %r" % (got,))
        LINES.append("      期望: %r" % (want,))

report = "\n".join(LINES)
print(report)
with open(os.path.join(ROOT, "jsonata_report.txt"), "w", encoding="utf-8") as handle:
    handle.write(report)

sys.exit(1 if FAIL else 0)
