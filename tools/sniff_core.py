# -*- coding: utf-8 -*-
"""编码嗅探数据层。

两件事：
  1. 嗅探一段字节最可能是什么编码，并给出排序后的候选
  2. 把字节按指定编码解出来，顺便报告解码质量（有多少是猜的、多少是坏的）

判定顺序是刻意的，从「有铁证的」往「靠统计猜的」走：
  BOM > 字节特征（UTF-16/32 的全零规律）> HTML/XML 声明 > charset-normalizer
  > 逐编码试解打分

不依赖 chardet：项目里已经装了 charset-normalizer，它对新版语言的识别更准，
而且纯 Python 实现，打包体积小。
"""

import codecs
import os

import app_config

try:
    from charset_normalizer import from_bytes as _cn_from_bytes
except ImportError:
    _cn_from_bytes = None

# 嗅探和试解都用这一份候选表。
#
# 顺序有意义：同分时优先取前面的。这个顺序是给中文场景调的 —— 同一段 GBK
# 字节用 gb18030 和 big5 都能解通（都出汉字），必须靠顺序定胜负。
# 日文/韩文靠下面的假名/谚文占比加成来翻盘，不能只靠顺序。
COMMON_ENCODINGS = [
    "utf-8", "gb18030", "big5",
    "shift_jis", "cp932", "euc-jp",
    "euc-kr", "cp949",
    # 四种 UTF-16/32 字节序都要进候选。日文的 UTF-16 里假名是 U+30xx，
    # 两个字节都不为 0，整份文件可能一个 NUL 都没有 —— 光靠 NUL 分布
    # 认不出它，得靠「试解 + 打分」来选。
    # 通用名 utf-16 / utf-32 不能进候选：不带 BOM 时它们会直接抛错。
    "utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be",
    "cp1252", "latin1", "koi8-r", "cp437", "mac_roman",
]

# 语系归属：解出来的文本里假名/谚文占比高，说明它就是那个语系，
# 此时该语系的编码加分、其它语系的编码扣分。
JAPANESE_ENCODINGS = ("shift_jis", "cp932", "euc-jp", "iso2022_jp")
KOREAN_ENCODINGS = ("euc-kr", "cp949", "johab")

# Unicode 编码：能表示任何文字，不参与语系判定
UNICODE_ENCODINGS = frozenset([
    "utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be",
    "utf-32", "utf-32-le", "utf-32-be", "ascii",
])

# 宽字符编码：UV-16/32 必须带 NUL 布局证据（见 wide_without_evidence）。
# utf-8 不算 —— 它是变长的，本来就不带 NUL。
WIDE_ENCODINGS = frozenset([
    "utf-16", "utf-16-le", "utf-16-be", "utf-32", "utf-32-le", "utf-32-be",
])

# 单字节西欧/俄文编码：这类编码下 0x80-0xFF 是正常的重音字母（é à ü），
# 不是乱码。打分要区别对待，否则「Café naïve」会被判得比乱码还差，
# 反而输给把同样字节解成西里尔字母的 koi8-r。
WESTERN_ENCODINGS = ("latin1", "cp1252", "cp437", "mac_roman", "koi8-r",
                     "iso-8859-2", "iso-8859-5", "iso-8859-15",
                     "windows-1251")

# 编码别名归并。这些是同一套编码的不同实现（Windows 版和标准版），
# 解出来的东西九成一样，留着会在候选里互相抢位次、还会打乱歧义判定：
# 实测「こんにちは世界」的 shift_jis 结果被 cp932 顶掉，
# 韩文被 cp949 顶掉 —— 对用户来说这两个名字说的是同一件事，报哪个都行，
# 但不能两个都占着候选名额。统一按标准名报。
CANONICAL_ENCODINGS = {
    "cp932": "shift_jis",
    "shift_jis_2004": "shift_jis",
    "cp949": "euc-kr",
    "cp950": "big5",
    "cp936": "gbk",
    "euc_jp": "euc-jp",
    "euc_jis_2004": "euc-jp",
}

# 全部的单字节编码：它们对任何字节流都能「解通」，零坏字节不算本事。
# 多字节编码（GB18030、UTF-8、Big5…）有非法的字节序列，零坏字节是真本事。
SINGLE_BYTE_ENCODINGS = frozenset(WESTERN_ENCODINGS + ("cp1250", "cp1251"))

# 单字节西欧编码解出的文本里，ASCII 字母至少要占这么多，才信它是西欧文本。
# 真法语「Café naïve résumé très bien」是 0.74；UTF-8 中文被 latin1
# 解成「ä½ å¥½ï¼ä¸ç  hello」只有 0.24。
LATIN_LETTER_RATIO_MIN = 0.5

# 信息熵超过这个值就认为是加密或压缩数据。正常文本的字节分布远达不到
# 这个量级（中文 UTF-8 大约 4.5，英文 ASCII 大约 4.2）。
ENTROPY_BINARY = 7.5
ENTROPY_MIN_BYTES = 256

# 假名占比超过这个值就认定是日文。实测：真日文 0.71，中文被误读出的
# 零星假名只有 0.17，两者分得很开。
KANA_RATIO_JAPANESE = 0.25
# 谚文占比。实测：真韩文 0.875，中文被误读出的零星谚文 0.27，
# 而 GBK 中文被 euc-kr 解出来的混杂结果是 0.45 —— 夹在中间，要按比例罚。
HANGUL_RATIO_KOREAN = 0.5
# 假名/谚文占比超过这个值但没到上面两条线，算「像字但不是语言」，
# 按比例扣分（见 _script_bonus）。
SCRIPT_PARTIAL_RATIO = 0.15
# 语系加分/扣分的幅度。要够大才能压过可读性分的差距 ——
# 假名和汉字在 readability 里都是 +2，光靠它分不出语系。
SCRIPT_BONUS = 40

# 我们真正「认识」的编码集合。语系加成只给这些编码加 ——
# charset-normalizer 的编码表里有几百个冷门编码（johab、euc_jis_2004…），
# 它们能把任意字节流解成某个语系的文字，语系分一加就喧宾夺主。
CURATED_ENCODINGS = frozenset(COMMON_ENCODINGS + [
    "gbk", "gb2312", "utf-16", "utf-32", "utf-8-sig", "ascii", "cp936",
    "cp950", "iso-8859-2", "iso-8859-5", "iso-8859-15", "windows-1251",
])

# 可选的编码列表（界面上按这个顺序展示）
SELECTABLE_ENCODINGS = [
    "自动识别"] + COMMON_ENCODINGS + [
    "gbk", "gb2312", "utf-8-sig", "ascii", "cp936", "cp950", "cp932",
    "euc-jp", "iso-8859-2", "iso-8859-5", "iso-8859-15", "windows-1251",
]

# BOM 表：顺序要从长到短，否则 UTF-32 的 BOM 会被 UTF-16 抢先匹配。
# 每个 BOM 前 2 字节都是 FF FE 或 FE FF，UTF-16 排在前面必然误判。
#
# 编码名用通用的 utf-16 / utf-32 而不是指明字节序：Python 这两个编解码器
# 会自己读 BOM 决定字节序，而且**会把 BOM 吃掉**。写成 utf-16-le 的话
# BOM 会作为一个 U+FEFF 字符留在正文开头，预览里会多出个看不见的怪东西。
BOM_TABLE = [
    (codecs.BOM_UTF32_LE, "utf-32", "UTF-32 LE"),
    (codecs.BOM_UTF32_BE, "utf-32", "UTF-32 BE"),
    (codecs.BOM_UTF8, "utf-8-sig", "UTF-8（带 BOM）"),
    (codecs.BOM_UTF16_LE, "utf-16", "UTF-16 LE"),
    (codecs.BOM_UTF16_BE, "utf-16", "UTF-16 BE"),
]

# 文件头的编码提示（HTML meta / XML 声明）
SNIFF_PREFIX_BYTES = 4096

# 解码质量阈值：坏字节占比超过多少就判定「这个编码不合适」
BAD_RATIO_OK = 0.0          # 一个坏字节都没有
BAD_RATIO_WARN = 0.02       # 2% 以内算勉强能用

# 解出来的文本里「汉字/假名/谚文/字母数字」至少要占这么多，才算真的解通了。
# 用它挡掉「无坏字节但全是标点」的假阳性。
MEANINGFUL_RATIO_MIN = 0.35

# 解出来不到这个长度，就按「短样本」处理：分数不可靠，改用候选表顺序裁决。
SHORT_SAMPLE_CHARS = 40

# 语系判定所需的最少字符数。低于这个数，「假名占 50%」之类完全可能是
# 巧合（4 字节的 GBK「测试」用 euc-kr 能解成两个谚文），加了分反而是噪声。
# 这个阈值比 SHORT_SAMPLE_CHARS 低：10 个假名已经足够说明是日文了。
SCRIPT_MIN_CHARS = 10

# 「咬得很紧」的分数带宽：差距在这个比例以内就认为是平手
TIGHT_BAND = 0.10

# 统计模型高度确信时给的加分。charset-normalizer 的 chaos 低于 0.1
# 意味着它对这个编码相当有把握，这是独立于「可读性」的另一路证据。
STATS_BONUS = 25


class SniffError(ValueError):
    """编码嗅探相关错误。界面直接展示 message。"""


# ============================================================
# 读文件
# ============================================================


def read_file(path, limit=app_config.SNIFF_MAX_FILE_BYTES):
    """读文件原始字节。返回 (字节, 是否被截断, 文件大小)。

    一律以二进制读，绝不先解码 —— 文件本身可能根本不是文本，
    用文本模式打开会直接抛 UnicodeDecodeError，把「嗅探」变成「报错」。
    """
    try:
        size = os.path.getsize(path)
    except OSError as error:
        raise SniffError("读不到文件信息：%s" % error)
    try:
        with open(path, "rb") as handle:
            data = handle.read(limit)
    except OSError as error:
        raise SniffError("读取失败：%s" % error)
    return data, size > limit, size


def is_probably_text(data):
    """粗略判断是不是文本。

    二进制文件里 NUL 字节几乎必然出现（整数、指针、结构体填充），
    而正经文本编码里 NUL 只在 UTF-16/32 里才常见且成规律分布。
    """
    if not data:
        return False
    sample = data[:4096]

    # 先试一遍宽字符：UTF-16 的中日韩内容会失败在下面那关。
    # 「こんにちは世界」的 UTF-16LE 是 63 30 93 30 6b 30 ... 16 4e 4c 75，
    # 一个 NUL 都没有，但「世」的低字节 0x16 落在控制符区间里，
    # 按控制符比例判会被当成二进制 —— 实测就是这么翻车的。
    if wide_text_decodes(sample):
        return True

    if b"\x00" in sample:
        return looks_like_utf16_or_32(sample)
    control = sum(1 for byte in sample
                  if byte < 0x09 or (0x0e <= byte < 0x20))
    return control / len(sample) < 0.05


def wide_text_decodes(data):
    """四种 UTF-16/32 字节序里，有没有一种能解出像样的文本。

    要求比较严：不许有替换符、正文里不许夹 NUL、解出来的东西里大部分
    得真的是字。随机二进制偶尔能凑出一段没有替换符的 UTF-16，
    但过不了「大部分是字」这关。
    """
    for encoding in ("utf-16-le", "utf-16-be", "utf-32-le", "utf-32-be"):
        try:
            text = data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
        if not text or "�" in text:
            continue
        body = text.strip("\r\n\t \x00")
        if len(body) < 2 or "\x00" in body:
            continue
        if meaningful_ratio(body) >= 0.5 and score_text(body, encoding) >= 60:
            return True
    return False


def looks_like_utf16_or_32(data):
    """按 NUL 分布规律判断是不是 UTF-16 / UTF-32。

    只看规律，真正的结论由 wide_char_hint + 解码合格线来下。这里的作用
    是给 is_probably_text 一个「带 NUL 但有规律」的判断。
    """
    sample = data[:4096]
    if len(sample) < 8:
        return False
    if wide_char_hint(sample) is not None:
        return True
    # 无 BOM、NUL 比例又不高的情况：中文的 UTF-16 里 NUL 只出现在 ASCII
    # 字符那一侧（如「你好世界 hello」= 60 4f 7d 59 ... 20 00 68 00），
    # 所以关键是「NUL 是否全落在同一奇偶位上」。
    positions = [index for index, byte in enumerate(sample) if byte == 0]
    if len(positions) < 2:
        return False
    odds = sum(1 for index in positions if index % 2)
    # 全在奇数位或全在偶数位 —— 这是 UTF-16 的特征。二进制文件里的 NUL
    # 位置是随机的，两个位置都会有。
    return odds == 0 or odds == len(positions)


def wide_char_hint(data):
    """结构证据：这份字节流像不像 UTF-16 / UTF-32 的编码布局。

    要注意这里判的是「布局」而不是「能不能解码」。实测坑：一段 8 字节的
    GBK 中文（C4 E3 BA C3 A3 AC 20 68），随便按哪种 UTF-16 都能解出
    6 个私用区字符加 2 个汉字，看着像解通了 —— 所以绝不能只凭「解通了」
    就认定是 UTF-16。

    真正靠得住的证据只有 NUL 的分布规律：UTF-16 里 ASCII 字符隔一个字节
    一个 NUL，UTF-32 里隔三个。
    """
    sample = data[:4096]
    if len(sample) < 8:
        return None
    pairs = len(sample) // 2
    odd_nulls = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
    even_nulls = sum(1 for i in range(0, len(sample) - 1, 2) if sample[i] == 0)
    if odd_nulls / pairs > 0.70:
        return "utf-16-le", "UTF-16 LE", "奇数位大量 NUL 字节，是 UTF-16 LE 的布局"
    if even_nulls / pairs > 0.70:
        return "utf-16-be", "UTF-16 BE", "偶数位大量 NUL 字节，是 UTF-16 BE 的布局"
    quads = len(sample) // 4
    if quads:
        # 条件是「固定位置上出现 2 个以上的 NUL 字节」，不能要求 3 个：
        # 汉字 U+4F60 的 UTF-32 LE 是 60 4f 00 00，只有 2 个 NUL。
        le_hits = sum(1 for i in range(quads)
                      if sample[i * 4 + 2] == 0 and sample[i * 4 + 3] == 0
                      and sample[i * 4] != 0)
        be_hits = sum(1 for i in range(quads)
                      if sample[i * 4] == 0 and sample[i * 4 + 1] == 0
                      and sample[i * 4 + 3] != 0)
        if le_hits / quads > 0.70:
            return "utf-32-le", "UTF-32 LE", "每 4 字节有 2 个以上固定的 NUL，是 UTF-32 LE 的布局"
        if be_hits / quads > 0.70:
            return "utf-32-be", "UTF-32 BE", "每 4 字节有 2 个以上固定的 NUL，是 UTF-32 BE 的布局"
    return None


# ============================================================
# 嗅探
# ============================================================


def detect_bom(data):
    """查 BOM。返回 (编码, 显示名, BOM 长度) 或 None。"""
    for bom, encoding, label in BOM_TABLE:
        if data.startswith(bom):
            return encoding, label, len(bom)
    return None


def detect_by_signature(data):
    """从 HTML meta / XML 声明里读编码。返回 (编码, 出处) 或 None。

    这条证据比统计猜测硬：文件自己写明了用什么编码，照它来。
    """
    head = data[:SNIFF_PREFIX_BYTES].decode("latin1", errors="replace")
    lowered = head.lower()

    # XML 声明：<?xml version="1.0" encoding="UTF-8"?>
    marker = "encoding="
    if lowered.lstrip().startswith("<?xml"):
        index = lowered.find(marker)
        if index >= 0:
            value = _read_quoted(head, index + len(marker))
            if value:
                return value, "XML 声明"

    # HTML meta：两种写法都要认
    #   <meta charset="utf-8">
    #   <meta http-equiv="Content-Type" content="text/html; charset=utf-8">
    index = lowered.find("charset=")
    while index >= 0:
        value = _read_quoted(head, index + len("charset="))
        if value and value.lower() not in ("", "charset"):
            return value, "HTML meta 声明"
        index = lowered.find("charset=", index + 1)
    return None


def _read_quoted(text, start):
    """从 start 处读一个可能带引号的取值。"""
    rest = text[start:start + 60]
    if rest[:1] in ("'", '"'):
        quote = rest[0]
        end = rest.find(quote, 1)
        return rest[1:end].strip() if end > 0 else ""
    # 无引号：读到空白或分隔符为止
    for index, char in enumerate(rest):
        if char in " \t\r\n\"';>":
            return rest[:index].strip()
    return rest.strip()


def normalize_encoding(name):
    """把各种写法归一成 Python 认识的名字。不认识返回 None。"""
    if not name:
        return None
    cleaned = name.strip().strip("'\"").lower().replace("_", "-")
    aliases = {
        "utf8": "utf-8", "utf-8": "utf-8",
        "utf16": "utf-16", "utf-16": "utf-16",
        "gb2312": "gb2312", "gbk": "gbk", "gb18030": "gb18030",
        "big5": "big5", "shift-jis": "shift_jis", "sjis": "shift_jis",
        "euc-kr": "euc-kr", "latin-1": "latin1", "latin1": "latin1",
        "iso-8859-1": "latin1", "windows-1252": "cp1252", "cp-1252": "cp1252",
        "ascii": "ascii", "us-ascii": "ascii",
    }
    candidate = aliases.get(cleaned, cleaned)
    try:
        codecs.lookup(candidate)
        return candidate
    except LookupError:
        return None


def decode_quality(data, encoding):
    """按 encoding 解码，返回 (文本, 质量信息)。

    用 errors="replace" 而不是 "strict"：嗅探阶段要的是「这个编码解出来
    长什么样」，不是「能不能解」。strict 会让一个坏字节废掉整个候选，
    而我们要看的是坏字节占多少比例。
    """
    try:
        text = data.decode(encoding, errors="replace")
    except (LookupError, UnicodeDecodeError) as error:
        return None, {"ok": False, "bad": 0, "total": len(data),
                      "bad_ratio": 1.0, "reason": str(error)}

    bad = text.count("�")
    total = max(1, len(text))
    ratio = bad / total
    ok = bad == 0
    return text, {
        "ok": ok,
        "bad": bad,
        "total": len(data),
        "bad_ratio": ratio,
        "reason": "" if ok else "有 %d 个字节无法按此编码解释" % bad,
    }


def score_text(text, encoding=""):
    """给解码结果打可读性分，每 100 个字符的得分。

    **不能直接用 crawler_core.readability**，这是踩过的坑：那把尺子把
    「CJK 汉字」和「私用区字符」一视同仁，于是乱码能刷出高分。实测一条
    8 字节的 GBK 中文被当成 UTF-16 解，出来是 6 个私用区字符加 2 个汉字，
    readability 给了 6 分，看着像「解通了」，其实全是乱码。

    所以这把尺子按「这个字符属于哪种文字」来给分，并且总量归一化到
    每 100 字符，长短文本之间才能比。
    """
    if not text:
        return 0
    sample = text[:2000]
    western = encoding in WESTERN_ENCODINGS
    if len(sample) < 24:
        # 太短的样本分数不稳定：十几个字符里几个偶然的假名或汉字就能
        # 把每 100 字符的分数拉到很高。短样本按原分给，不放大。
        total = _raw_score(sample, western)
        return total * 4 if total > 0 else total

    return int(_raw_score(sample, western) * 100 / len(sample))


def _raw_score(sample, western):
    score = 0
    for char in sample:
        code = ord(char)
        if code == 0xFFFD:                      # 替换符：明确解不通
            score -= 12
        elif 0xE000 <= code <= 0xF8FF:          # 私用区：乱码的典型标志
            score -= 8
        elif 0xD800 <= code <= 0xDFFF:          # 孤立代理项：字节流错位
            score -= 10
        elif char == "\x00":
            score -= 12
        elif char in "\x00\x01\x02\x03\x04\x05\x06\x07\x08\x0b\x0c\x0e\x0f" \
                "\x10\x11\x12\x13\x14\x15\x16\x17\x18\x19\x1a\x1b\x1c\x1d" \
                "\x1e\x1f":
            # 真正的文本里不会有这些 C0 控制符。单字节编码解 UTF-16 字节流时
            # 会成片冒出它们（如 'S0ô0k0a0o0\x16NLu'），罚得轻了就压不住。
            score -= 25
        elif code < 0x20 and char not in "\r\n\t":
            score -= 10
        elif 0x4E00 <= code <= 0x9FFF:          # 汉字
            score += 3
        elif 0x3040 <= code <= 0x30FF:          # 假名
            score += 3
        elif 0xAC00 <= code <= 0xD7AF:          # 谚文
            score += 3
        elif 0x0400 <= code <= 0x04FF:          # 西里尔字母
            score += 2
        elif 0x2000 <= code <= 0x2BFF or 0xFE00 <= code <= 0xFE6F:
            # 符号区（制表符 ╓、方块、箭头、货币 ¤¥ 等）。
            # 正文里几乎不会出现这些，而解错编码时它们成片冒出来 ——
            # 实测 Big5 的「繁體中文測試」被 koi8-r 解成「аcеИ╓╓╓Е╢З╦у」，
            # 靠几个制表符就把分数刷到了 96，压过正确答案的 72。
            score -= 5
        elif 0x3000 <= code <= 0x303F or 0xFF00 <= code <= 0xFFEF:
            score += 2                           # 中日韩标点与全角字符
        elif char.isascii() and char.isalnum():
            score += 2
        elif char in " \t\r\n" or char.isascii() and char.isprintable():
            score += 1
        elif 0xA0 <= code <= 0xFF:
            # 西欧重音字母。latin1/cp1252 里这就是正常的字，算加分；
            # 别的编码解出这个区间的字符，多半是把字节接错了，扣分。
            score += 1 if western else -2
    return score


def byte_entropy(data):
    """字节的信息熵，0-8。文本大约 4-5，加密/压缩数据接近 8。"""
    if not data:
        return 0.0
    import math
    sample = data[:65536]
    counts = {}
    for byte in sample:
        counts[byte] = counts.get(byte, 0) + 1
    total = len(sample)
    return -sum((count / total) * math.log2(count / total)
                for count in counts.values())


def accent_ratio(text):
    """文本里西欧重音字母（À-ÿ 区段）的占比。"""
    if not text:
        return 0.0
    sample = text[:2000]
    hits = sum(1 for char in sample if 0xC0 <= ord(char) <= 0xFF
               and char not in "×÷")
    return hits / len(sample)


def cyrillic_ratio(text):
    """文本里西里尔字母的占比。"""
    if not text:
        return 0.0
    sample = text[:2000]
    hits = sum(1 for char in sample if 0x0400 <= ord(char) <= 0x04FF)
    return hits / len(sample)


def meaningful_ratio(text):
    """文本里「真的算是字」的占比。

    覆盖汉字、假名、谚文、西里尔字母、西欧重音字母和 ASCII 字母数字。
    漏掉哪个语系，那个语系的正确解码就会被判成「不像文本」——
    实测漏了西里尔字母，一段好好的俄文直接得到「无法确定」。

    用来挡掉「解出来一堆标点符号」的假阳性：某些编码能把字节流解成
    清一色的逗号句号，坏字节为零但根本不是文本。
    """
    if not text:
        return 0.0
    sample = text[:2000]
    good = 0
    for char in sample:
        code = ord(char)
        if (0x4E00 <= code <= 0x9FFF            # 汉字
                or 0x3040 <= code <= 0x30FF     # 假名
                or 0xAC00 <= code <= 0xD7AF     # 谚文
                or 0x0400 <= code <= 0x04FF     # 西里尔
                or 0xC0 <= code <= 0xFF         # 西欧重音字母
                or (char.isascii() and char.isalnum())):
            good += 1
    return good / len(sample)


def stat_candidates(data):
    """用 charset-normalizer 拿一批候选。返回 [{"encoding","confidence"}]。"""
    if _cn_from_bytes is None:
        return []
    try:
        matches = _cn_from_bytes(data)
    except Exception:
        return []
    rows = []
    for match in matches:
        if not match.encoding:
            continue
        name = normalize_encoding(match.encoding)
        if name is None:
            continue
        # 同一个编码可能出现在多条里，取最高分
        rows.append({
            "encoding": name,
            "confidence": float(getattr(match, "chaos", 0.0) or 0.0),
        })
    rows.sort(key=lambda row: row["confidence"])
    return rows


def sniff(data, max_candidates=app_config.SNIFF_MAX_CANDIDATES):
    """嗅探主体。返回一个结果 dict。

    best        最佳猜测的编码名（没有可靠结果时为空串）
    best_label  给人看的名字
    evidence    凭什么这么判断
    text        用最佳编码解出来的文本
    quality     解码质量
    candidates  排序后的候选 [{encoding,label,score,bad,bad_ratio,evidence}]
    is_text     像不像文本
    """
    if not data:
        raise SniffError("内容为空，没法嗅探")

    result = {
        "best": "", "best_label": "", "evidence": "", "text": "",
        "quality": {}, "candidates": [], "is_text": True,
        "bom_length": 0, "size": len(data), "ambiguous": False,
    }

    # --- 证据一：BOM ---
    # 必须排在「像不像文本」的前面！带 BOM 的 UTF-16 满屏 NUL 字节，
    # 二进制判定会先把它否掉，BOM 这条最硬的证据就永远用不上了。
    bom = detect_bom(data)
    if bom:
        encoding, label, length = bom
        text, quality = decode_quality(data, encoding)
        result.update({
            "best": encoding, "best_label": label, "text": text,
            "quality": quality, "bom_length": length,
            "evidence": "文件开头有 %s 的 BOM，这是最硬的证据。" % label,
        })
        result["candidates"] = _build_candidates(data, [encoding], max_candidates)
        return result

    # --- 证据二：UTF-16 / UTF-32 的字节布局 ---
    # 排在二进制判定之前：带 NUL 的样本会被二进制判定否掉，
    # 而 NUL 恰恰是 UTF-16 的特征。
    wide = wide_char_hint(data)
    if wide:
        encoding, label, why = wide
        text, quality = decode_quality(data, encoding)
        if quality["bad_ratio"] <= BAD_RATIO_WARN:
            result.update({
                "best": encoding, "best_label": label, "text": text,
                "quality": quality,
                "evidence": "字节布局显示：%s。" % why,
            })
            result["candidates"] = _build_candidates(data, [encoding],
                                                     max_candidates)
            return result
        # 布局像但解出来是乱的 —— 落回后面的试解流程，不硬塞结论

    # --- 证据三：像不像文本 ---
    if not is_probably_text(data):
        result["is_text"] = False
        result["best"] = "binary"
        result["best_label"] = "二进制"
        result["evidence"] = ("样本里含有大量控制符或 NUL 字节，不像文本文件。"
                              "如果确实是文本，可能是加密、压缩或自定义格式。")
        return result

    # --- 证据四：信息熵 ---
    # 加密和压缩数据同样没有 NUL、控制符也少，能骗过上面那关。但它们的
    # 字节分布接近均匀，熵逼近 8.0，而任何自然语言的文本都到不了 7.5。
    if len(data) >= ENTROPY_MIN_BYTES:
        entropy = byte_entropy(data)
        if entropy >= ENTROPY_BINARY:
            result["is_text"] = False
            result["best"] = ""
            result["best_label"] = "疑似加密或压缩数据"
            result["evidence"] = (
                "字节信息熵 %.3f（满分 8.0），分布接近完全随机。"
                "文本的熵通常在 4-5 之间，所以这多半是压缩包、加密数据或"
                "图片等二进制内容，不是文本。" % entropy)
            return result

    # --- 证据四：文件自己声明的编码 ---
    declared = detect_by_signature(data)
    if declared:
        name, source = declared
        encoding = normalize_encoding(name)
        if encoding:
            text, quality = decode_quality(data, encoding)
            # 声明说是什么就按什么解，但解出来得基本能用才认。一个写成
            # charset=utf-8 却塞满 GBK 字节的页面，声明本身就是错的。
            if quality["bad_ratio"] <= BAD_RATIO_WARN \
                    and score_text(text, encoding) > 0:
                result.update({
                    "best": encoding, "best_label": "%s（%s）" % (encoding, source),
                    "text": text, "quality": quality,
                    "evidence": "%s 里写明编码是 %s。" % (source, name),
                })
                result["candidates"] = _build_candidates(data, [encoding],
                                                         max_candidates)
                return result

    # --- 证据五：纯 ASCII ---
    # 必须带 NUL 检查：UTF-16 里的 ASCII 内容每个字符都带一个 0x00，
    # 那些 0x00 也满足「小于 0x80」，会被误判成纯 ASCII。
    sample = data[:8192]
    # 除了必须是 7 位 ASCII，还要求都是可打印字符或换行/制表符。
    # UTF-16 编码的中文可能每个字节都 < 0x80（没有 NUL），但其中会混着
    # 控制字节；只看「< 0x80 且无 NUL」会把它误判成 ASCII。
    if all(byte < 0x80 and (byte >= 0x20 or byte in (9, 10, 13))
           for byte in sample):
        text = data.decode("ascii", errors="replace")
        result.update({
            "best": "ascii", "best_label": "ASCII",
            "text": text, "quality": decode_quality(data, "ascii")[1],
            "evidence": "所有字节都在 0x00-0x7F 之间，是纯 ASCII。"
                        "它同时也是 UTF-8 的合法子集。",
        })
        result["candidates"] = _build_candidates(data, ["ascii", "utf-8"],
                                                 max_candidates)
        return result

    # --- 证据六：逐编码试解打分 ---
    candidates = _build_candidates(data, [], max_candidates)
    result["candidates"] = candidates
    # 合格线：坏字节很少，而且解出来的东西里大部分真的是字。
    # 少了后半个条件，一段二进制噪声也能被某个编码「解通」，然后被当成
    # 结论塞给用户 —— 对二进制文件说「它是 GB18030」比说「不知道」更糟。
    usable = [row for row in candidates
              if row["bad_ratio"] <= BAD_RATIO_WARN
              and meaningful_ratio(row["text"]) >= MEANINGFUL_RATIO_MIN]
    if usable:
        top = usable[0]
        text, quality = decode_quality(data, top["encoding"])
        ambiguous, ambiguity_note = detect_ambiguity(usable)
        # 猜的成分大，措辞上要说清楚
        evidence = ("没有 BOM、也没有编码声明，只能靠字节分布与试解打分来猜："
                    "%s。" % top["why"])
        # 太短的样本连语系都判不了。但只有「分数确实拉不开」时才降级成
        # 低置信 —— 7 个字符的 UTF-16 日文，正确答案比第二名高 40%，
        # 这种差距是实打实的，不该因为文本短就被一棍子打成「不确定」。
        if text and len(text) < SCRIPT_MIN_CHARS and not ambiguous:
            runner_up = usable[1]["score"] if len(usable) > 1 else 0.0
            gap = (top["score"] - runner_up) / max(abs(top["score"]), 1)
            if gap <= TIGHT_BAND * 2:
                ambiguous = True
                ambiguity_note = (
                    "内容太短（解出来只有 %d 个字符），不足以判断编码 —— "
                    "这么短的字节序列在多种编码下都能解成合法文字。"
                    "下面是按常见程度排的候选，请对照预览确认。" % len(text))
        if ambiguous:
            evidence = ambiguity_note
        else:
            evidence += "这类判断可能出错，如果解出来不对请手动换编码。"
        result.update({
            "best": top["encoding"],
            "best_label": top["label"],
            "text": text,
            "quality": quality,
            "ambiguous": ambiguous,
            "evidence": evidence,
        })
    else:
        best = candidates[0] if candidates else None
        result["is_text"] = False
        result["best"] = ""
        result["best_label"] = "无法确定"
        result["evidence"] = ("没有一种编码能把它解得像文本 —— 这个文件多半不是"
                              "文本，或者用了很少见的编码。下面是按统计最接近的"
                              "几个候选，仅供对照。")
        if best:
            result["quality"] = best["quality"]
            result["text"] = best["text"]
    return result


def guess_utf16_or_32(data):
    """按 NUL 分布猜 UTF-16/32 的具体字节序。返回 (编码, 显示名) 或 None。"""
    sample = data[:4096]
    if len(sample) < 8:
        return None
    pairs = len(sample) // 2
    odd_nulls = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
    even_nulls = sum(1 for i in range(0, len(sample) - 1, 2) if sample[i] == 0)
    if pairs:
        if odd_nulls / pairs > 0.7:
            return "utf-16-le", "UTF-16 LE"
        if even_nulls / pairs > 0.7:
            return "utf-16-be", "UTF-16 BE"
    quads = len(sample) // 4
    if quads:
        for offset, encoding, label in ((0, "utf-32-le", "UTF-32 LE"),
                                        (3, "utf-32-be", "UTF-32 BE")):
            hits = sum(1 for index in range(quads)
                       if sample[index * 4 + offset] != 0
                       and sample[index * 4 + (3 - offset)] == 0)
            if hits / quads > 0.7:
                return encoding, label
    return None


def _build_candidates(data, forced, max_candidates):
    """打分并排序候选编码。

    forced 非空时不看统计模型，只算这几个（BOM / 声明已经给出答案，
    再列一堆别的候选只会干扰用户）。
    """
    encodings = list(forced)
    stats = {}
    if not forced:
        # 统计模型给的候选要过滤：charset-normalizer 的编码表里有几百个
        # 冷门编码，johab / euc_jis_2004 这类能把任意字节流解成某个语系的
        # 文字，然后靠语系分把正确答案挤下去（实测 Big5 繁中被 johab 抢走）。
        # 只保留我们认识的那批，统计结果仅作为同批候选内的倾向参考。
        for row in stat_candidates(data):
            if row["encoding"] in stats:
                continue
            if row["encoding"] not in CURATED_ENCODINGS:
                continue
            stats[row["encoding"]] = row["confidence"]
            encodings.append(row["encoding"])
        for name in COMMON_ENCODINGS:
            if name not in encodings:
                encodings.append(name)

    rows = []
    seen_canonical = set()
    for name in encodings:
        # 别名归并：cp932 就是 shift_jis、cp949 就是 euc-kr，报两个名
        # 只会占掉候选名额、还让歧义判定看到两个「不同」的候选。
        name = CANONICAL_ENCODINGS.get(name, name)
        if name in seen_canonical:
            continue
        seen_canonical.add(name)
        text, quality = decode_quality(data, name)
        if text is None:
            continue
        read_score = score_text(text, name)
        # 打分规则：
        #   可读性分是主项（每 100 字符的得分）
        #   坏字节按**比例**罚，并且设上限 —— 按个数罚会让短文件吃灭顶级
        #   惩罚：一个 400 字节的压缩包解出 8 个坏字节就要扣 800 分，
        #   比可读性分的量级还大，直接压过所有正常候选。
        #   语系加成是关键的翻盘项：同一段 GBK 字节用 big5 解也能出汉字，
        #   光看可读性分会被编码表的顺序决定胜负。
        penalty = min(quality["bad_ratio"] * 600, 300)
        script_bonus, script_note = _script_bonus(name, text)
        accent_bonus, accent_note = _accent_bonus(name, text)
        latin_penalty = single_byte_penalty(name, text)
        # 统计模型的可信度要真正计进分数，不能只写在提示里。
        # gb18030 和 utf-16-be 都能把一段 GBK 中文解成合法汉字，
        # 可读性分几乎一样；charset-normalizer 对前者给出「很高」、
        # 对后者一无所知，这个差别正是区分的依据。
        stats_bonus = STATS_BONUS if stats.get(name, 1.0) < 0.1 else 0
        wide_penalty = wide_without_evidence(name, data, text)
        score = (read_score - penalty + script_bonus + accent_bonus
                 + latin_penalty + stats_bonus + wide_penalty)
        if wide_penalty:
            note = "但字节里没有 UTF-16/32 该有的 NUL 布局，这个解多半是巧合"
            script_note = (script_note + "，" + note) if script_note else note
        if accent_note:
            script_note = (script_note + "，" + accent_note) if script_note \
                else accent_note
        if latin_penalty:
            latin_note = "解出来几乎全是重音符号，不像真正的西欧文本"
            script_note = (script_note + "，" + latin_note) if script_note \
                else latin_note
        why = "可读性 %d 分" % read_score
        if script_note:
            why += "，" + script_note
        if name in stats:
            why += "，统计模型给出了 %s 的倾向" % _confidence_text(stats[name])
        if quality["bad"]:
            why += "，但有 %d 个字节解不通" % quality["bad"]
        rows.append({
            "encoding": name,
            "label": _encoding_label(name),
            "score": score,
            "bad": quality["bad"],
            "bad_ratio": quality["bad_ratio"],
            "quality": quality,
            "text": text,
            "why": why,
            # 这个候选有没有拿到「真的语言证据」（假名、谚文、重音字母）。
            # 排序裁决时要靠它区分「真解对了」和「凑巧解出合法字符」。
            "evidence": bool(script_bonus > 0 or accent_bonus > 0),
        })

    # 坏字节太多的排后面；同分时保留 COMMON_ENCODINGS 的原始顺序
    order = {name: index for index, name in enumerate(COMMON_ENCODINGS)}
    rows.sort(key=lambda row: (row["bad_ratio"] > BAD_RATIO_WARN,
                               -row["score"],
                               order.get(row["encoding"], 999)))
    rows = _prefer_curated_order(rows, order)
    return rows[:max_candidates]


def _prefer_curated_order(rows, order):
    """分数咬得很紧、而且解出来是**不同语系**时，按候选表的顺序裁决。

    六字节的 Big5 繁中，用 cp949 能解成六个谚文，分数还更高 —— 两边都是
    合法字符、都没有坏字节，没有语言模型分不出来。这时唯一能用的信息是
    「在目标用户的场景里哪种编码更常见」，而 COMMON_ENCODINGS 的顺序
    正是照中文用户的实际遭遇排的。

    「解出来是不同语系」这个条件是关键。同样的分数如果都解成汉字
    （gb18030 vs big5），那本来就该交给别的证据；只有跨语系
    （谚文 vs 汉字、假名 vs 谚文）才说明某个候选纯属巧合。
    """
    if len(rows) < 2:
        return rows
    best = rows[0]
    band = max(abs(best["score"]) * TIGHT_BAND, 1)
    for index, row in enumerate(rows[1:], start=1):
        if row["score"] < best["score"] - band:
            break
        # 已经有语系证据的不能被「只是凑巧解出合法字符」的顶掉。
        # 一份日文假名文本，gb18030 能整段解成汉字（合法、分数还更高），
        # 但 shift_jis 解出的 89% 假名是硬证据 —— 顺序裁决不该推翻它。
        if best["evidence"] and not row["evidence"]:
            continue
        if row["score"] > best["score"]:
            continue
        if order.get(row["encoding"], 999) < order.get(best["encoding"], 999):
            rows = [row] + rows[:index] + rows[index + 1:]
            best = row
    return rows


def _script_bonus(encoding, text):
    """按解出来的文本属于哪个语系，给编码加分或扣分。

    返回 (加减分, 说明)。实测数据（见提交记录里的对照表）：
      真日文用 shift_jis 解 -> 假名占 0.71
      同一段字节用 gb18030 解 -> 假名占 0.00，全是像汉字的怪字
      真韩文用 euc-kr 解 -> 谚文占 0.875
      GBK 中文用 cp949 解 -> 谚文占 0.27
    所以只要占比过了阈值，是哪个语系就没有歧义了。
    """
    if not text:
        return 0, ""
    # 只给「自己列出来的」编码加语系分。charset-normalizer 会从它的编码表里
    # 掏出 johab 这种冷门编码，把一段 Big5 繁中解成满屏谚文，再拿语系分
    # 压过正主 —— 实测「繁體中文測試」就是这么被 johab 抢走的。
    # 这些冷门编码不给分也不扣分，让排序和统计证据自己决定。
    if encoding not in CURATED_ENCODINGS:
        return 0, ""
    # Unicode 编码不参与语系判定 —— 它们什么语言都能装。
    # 否则会闹出「utf-16-le 解出正确的日文，却因为『不是日文编码』
    # 被倒扣 40 分」这种荒唐事（实测，而且正好把日文短句坑了）。
    if encoding in UNICODE_ENCODINGS:
        return 0, ""
    # 样本太短就没有统计意义。4 个字节的 GBK「测试」用 euc-kr 能解成
    # 两个谚文，凑巧过了 50% 的线，语系分一加就压过正确答案 ——
    # 这种长度的所谓「语系」完全是噪声。
    if len(text) < SCRIPT_MIN_CHARS:
        return 0, ""
    sample = text[:1000]
    length = len(sample)
    kana = sum(1 for char in sample if 0x3040 <= ord(char) <= 0x30FF)
    hangul = sum(1 for char in sample if 0xAC00 <= ord(char) <= 0xD7AF)
    kana_ratio = kana / length
    hangul_ratio = hangul / length

    # 假名和谚文的判定都是**梯度**的，不是简单的过线给分。
    # 关键在于真假之间有巨大的量级差：真韩文用 euc-kr 解出 87% 谚文，
    # 而 GBK 中文用 euc-kr 解只能凑出 45% —— 后者是「一半谚文一半汉字」
    # 的混杂状态，真实文本里不存在这种语言。所以中间这段要给惩罚，
    # 而不是当作「没到线、不管」。
    if kana_ratio >= KANA_RATIO_JAPANESE:
        if encoding in JAPANESE_ENCODINGS:
            return SCRIPT_BONUS, "解出来的假名占 %.0f%%，是日文" % (
                kana_ratio * 100)
        return -SCRIPT_BONUS, "解出来的假名占 %.0f%%，但该编码不是日文编码" % (
            kana_ratio * 100)
    if hangul_ratio >= HANGUL_RATIO_KOREAN:
        if encoding in KOREAN_ENCODINGS:
            return SCRIPT_BONUS, "解出来的谚文占 %.0f%%，是韩文" % (
                hangul_ratio * 100)
        return -SCRIPT_BONUS, "解出来的谚文占 %.0f%%，但该编码不是韩文编码" % (
            hangul_ratio * 100)
    # 中间地带：解出了相当比例的假名/谚文，却远达不到真实语言的水平。
    # 这是「碰巧解出一堆像字的符号」，按比例扣分，比例越高扣得越多。
    partial = max(kana_ratio, hangul_ratio)
    if partial >= SCRIPT_PARTIAL_RATIO:
        which = "假名" if kana_ratio >= hangul_ratio else "谚文"
        return -SCRIPT_BONUS * partial / KANA_RATIO_JAPANESE, (
            "解出来的%s只有 %.0f%%，比例对不上真实语言，多半是巧合"
            % (which, partial * 100))
    # 日韩编码解出一堆汉字、却几乎没有假名/谚文 —— 说明它其实不是那个语系
    if encoding in JAPANESE_ENCODINGS or encoding in KOREAN_ENCODINGS:
        return -SCRIPT_BONUS // 2, "解出来没有假名或谚文，与编码的语系不符"
    return 0, ""


def wide_without_evidence(encoding, data, text):
    """声称是 UTF-16/32、但字节里找不到该有的 NUL 布局时扣分。

    UTF-16 是个**结构性**主张，得拿出结构证据。可短字节流上它极易巧合成立：
    10 个字节的 EUC-KR 韩文按 UTF-16 BE 解出 5 个汉字，看着完全合法
    （BMP 里大约 15% 的码位是汉字，随便两个字节凑成汉字的概率不低）。

    真正的 UTF-16 文本必然在 ASCII 字符那一侧带 NUL，或者有规律的隔位 NUL
    （wide_char_hint 查的就是这个）。一个都没有，还硬说是 UTF-16，
    那就只是「刚好解出来像字」而已。
    """
    if encoding not in WIDE_ENCODINGS:
        return 0.0
    if wide_char_hint(data) is not None:
        return 0.0
    return -SCRIPT_BONUS


def single_byte_penalty(encoding, text):
    """单字节编码的结构性惩罚。

    latin1 / cp1252 / cp437 这类编码是「万能解码器」：256 个字节逐一映射到
    256 个字符，**对任何输入都不会产生坏字节**。所以它们「零坏字节」这一点
    毫无证据价值，反而会靠着一堆重音符号把分数刷上去 —— 实测一段 UTF-8
    中文被 latin1 解成「ä½ å¥½ï¼ä¸ç」后拿到 128 分，压过正确答案的 100 分。

    真正的西欧文本里 ASCII 字母占绝对多数（「Café naïve」里 a-z 有 20 个、
    重音字母才 3 个），而乱码解出来的是一堆重音符号加零星字母。
    用这个比例就能把它们分开。
    """
    if encoding not in SINGLE_BYTE_ENCODINGS:
        return 0.0
    sample = text[:2000]
    if not sample:
        return 0.0
    ascii_letters = sum(1 for char in sample
                        if char.isascii() and char.isalpha())
    ratio = ascii_letters / len(sample)
    if ratio < LATIN_LETTER_RATIO_MIN:
        return -SCRIPT_BONUS
    return 0.0


def _accent_bonus(encoding, text):
    """区分「西欧重音字母」和「西里尔字母」—— 这两者是硬冲突的。

    同一批 0xE9 0xE8 字节，latin1 解成 é è（法语），koi8-r 解成 й и（俄语），
    两边的可读性分一样，谁也压不过谁。实际数据不会同时是两种语言，
    要看重音字母的占比够不够高：真法语里重音字母有 10% 上下，
    被俄语编码解出来的「重音字母」只是零星几个。
    """
    if not text or len(text) < SCRIPT_MIN_CHARS:
        return 0, ""
    if encoding not in CURATED_ENCODINGS:
        return 0, ""
    accents = accent_ratio(text)
    cyrillic = cyrillic_ratio(text)
    if accents >= 0.05 and accents > cyrillic:
        if encoding in WESTERN_ENCODINGS:
            return SCRIPT_BONUS, "重音字母占 %.0f%%，是西欧文本" % (accents * 100)
        return -SCRIPT_BONUS, "重音字母占 %.0f%%，但该编码不是西欧编码" % (
            accents * 100)
    if cyrillic >= 0.3:
        if encoding in ("koi8-r", "iso-8859-5", "windows-1251"):
            return SCRIPT_BONUS, "西里尔字母占 %.0f%%，是俄文" % (cyrillic * 100)
        return -SCRIPT_BONUS, "西里尔字母占 %.0f%%，但该编码不是俄文编码" % (
            cyrillic * 100)
    return 0, ""


def detect_ambiguity(candidates):
    """前几名分数咬得很紧、而且解出来是不同语系的文字时，返回歧义说明。

    这是短文本的固有困境，没有语言模型就无解：同样一段 shift_jis 假名，
    euc-kr 也能把它解成满屏谚文，两边都是合法字符、都没有坏字节、
    分数也差不多。这时硬报一个「最佳答案」是误导，
    不如如实说「这几种都有可能，自己看一眼」，同时把候选都摆出来。

    返回 (是否歧义, 说明文本)。
    """
    if len(candidates) < 2:
        return False, ""
    top = candidates[0]
    runner = candidates[1]
    if top["bad_ratio"] > BAD_RATIO_WARN or runner["bad_ratio"] > BAD_RATIO_WARN:
        return False, ""
    if _script_family(top["text"]) == _script_family(runner["text"]):
        return False, ""
    # 第一名手上有硬证据（解出了成片的假名/谚文/重音字母），第二名没有 ——
    # 这不是歧义，是「解对了」和「凑巧解出合法汉字」的区别。
    # 90 个字符的日文假名，shift_jis 解出 89% 假名，gb18030 只是把同一批
    # 字节解成了汉字，分数接近但证据强度差着量级。
    if top.get("evidence") and not runner.get("evidence"):
        return False, ""
    # 分数差距在 10% 以内就算咬得紧
    best = max(abs(top["score"]), 1)
    if abs(top["score"] - runner["score"]) / best > TIGHT_BAND:
        return False, ""
    return True, (
        "候选之间的分数非常接近，无法确定是哪种编码 —— 短文本本身没有"
        "足够信息来区分。下面按可能性排序，请对照预览挑一个正确的。"
        "前两名分别解成了%s和%s。"
        % (_script_name(top["text"]), _script_name(runner["text"])))


def _script_family(text):
    """文本的主导语系，用于判断两个候选是不是解成了不同的东西。"""
    if not text:
        return ""
    sample = text[:500]
    counts = {
        "kana": sum(1 for c in sample if 0x3040 <= ord(c) <= 0x30FF),
        "hangul": sum(1 for c in sample if 0xAC00 <= ord(c) <= 0xD7AF),
        "han": sum(1 for c in sample if 0x4E00 <= ord(c) <= 0x9FFF),
        "cyrillic": sum(1 for c in sample if 0x0400 <= ord(c) <= 0x04FF),
        "latin": sum(1 for c in sample if c.isascii() and c.isalpha()),
    }
    name = max(counts, key=lambda key: counts[key])
    return name if counts[name] else ""


def _script_name(text):
    return {"kana": "日文假名", "hangul": "韩文谚文", "han": "汉字",
            "cyrillic": "西里尔字母", "latin": "拉丁字母"}.get(
                _script_family(text), "别的文字")


def _confidence_text(value):
    """charset-normalizer 的 chaos 值越小越可信，翻成人话。"""
    if value < 0.1:
        return "很高"
    if value < 0.3:
        return "较高"
    if value < 0.6:
        return "中等"
    return "较低"


def _encoding_label(name):
    """编码的中文注解，只给最常见的几个，其余原样。"""
    labels = {
        "utf-8": "UTF-8",
        "gb18030": "GB18030（兼容 GBK / GB2312）",
        "gbk": "GBK",
        "gb2312": "GB2312",
        "big5": "Big5（繁体）",
        "shift_jis": "Shift-JIS（日文）",
        "euc-kr": "EUC-KR（韩文）",
        "utf-16": "UTF-16",
        "utf-16-le": "UTF-16 小端",
        "utf-16-be": "UTF-16 大端",
        "utf-32": "UTF-32",
        "latin1": "Latin-1（西欧）",
        "cp1252": "Windows-1252（西欧）",
        "ascii": "ASCII",
        "utf-8-sig": "UTF-8 带 BOM",
    }
    return labels.get(name, name)


# ============================================================
# 字节预览
# ============================================================


def hex_dump(data, limit=512, width=16):
    """十六进制 + ASCII 的经典 dump。非可见字符用点代替。"""
    lines = []
    for offset in range(0, min(len(data), limit), width):
        chunk = data[offset:offset + width]
        hex_part = " ".join("%02x" % byte for byte in chunk)
        hex_part = hex_part.ljust(width * 3 - 1)
        text_part = "".join(chr(byte) if 0x20 <= byte < 0x7f else "."
                            for byte in chunk)
        lines.append("%08x  %s  %s" % (offset, hex_part, text_part))
    if len(data) > limit:
        lines.append("… 还有 %d 字节未显示" % (len(data) - limit))
    return "\n".join(lines)


def byte_statistics(data):
    """字节层面的统计，用来快速判断文件性质。返回 [(名称, 值)]。"""
    if not data:
        return []
    total = len(data)
    printable = sum(1 for byte in data
                    if 0x20 <= byte < 0x7f or byte in (0x09, 0x0a, 0x0d))
    high = sum(1 for byte in data if byte >= 0x80)
    nulls = data.count(0)
    # 信息熵：接近 8 说明接近随机（加密/压缩），接近 0 说明高度重复
    import math
    counts = {}
    for byte in data:
        counts[byte] = counts.get(byte, 0) + 1
    entropy = -sum((count / total) * math.log2(count / total)
                   for count in counts.values())
    return [
        ("总字节数", "%d" % total),
        ("可打印 ASCII 占比", "%.1f%%" % (printable * 100.0 / total)),
        ("高位字节（>=0x80）占比", "%.1f%%" % (high * 100.0 / total)),
        ("NUL 字节数", "%d" % nulls),
        ("信息熵", "%.3f / 8.000（越接近 8 越像加密或压缩）" % entropy),
        ("去重后的字节种类", "%d / 256" % len(counts)),
    ]


def compare_decodings(data, encodings, sample_chars=300):
    """按多个编码各解一段，供界面对比。返回 [{encoding,label,text,bad}]。"""
    rows = []
    for name in encodings:
        text, quality = decode_quality(data, name)
        if text is None:
            continue
        rows.append({
            "encoding": name,
            "label": _encoding_label(name),
            "text": text[:sample_chars],
            "bad": quality["bad"],
            "bad_ratio": quality["bad_ratio"],
        })
    return rows
