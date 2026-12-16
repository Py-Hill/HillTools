# -*- coding: utf-8 -*-
"""快速翻译：有道移动端翻译接口 + 有道词典接口。

两条接口都不需要签名：
- 翻译 `https://m.youdao.com/translate`，POST `inputtext` + `type`，返回 HTML，
  译文在 `ul#translateResult` 里。
- 词典 `https://dict.youdao.com/jsonapi?q=`，直接返回 JSON。

新版 fanyi.youdao.com 的 `webtranslate` 要 md5 签名 + AES 解密，实测同一分钟内
就会时好时坏（有时返回的不是密文），不适合做成工具依赖。老接口稳定且快
（实测 0.17s），代价是语言对只支持「中文 ↔ 英/日/韩/法/俄/西」这 12 个方向。
"""

import html as html_module
import json
import re
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36"
)
TRANSLATE_URL = "https://m.youdao.com/translate"
DICT_URL = "https://dict.youdao.com/jsonapi"
VOICE_URL = "https://dict.youdao.com/dictvoice"

# 有道 m 端只认这 12 个方向（页面上的 select 选项，抓下来照抄）。
# 西班牙语的代码是 SP，不是通常的 ES。
LANGUAGES = [
    ("auto", "自动检测"),
    ("zh-CHS", "中文"),
    ("en", "英语"),
    ("ja", "日语"),
    ("ko", "韩语"),
    ("fr", "法语"),
    ("ru", "俄语"),
    ("es", "西班牙语"),
]
LANGUAGE_NAMES = dict(LANGUAGES)
LANGUAGE_CODES = {
    "zh-CHS": "ZH_CN",
    "en": "EN",
    "ja": "JA",
    "ko": "KR",
    "fr": "FR",
    "ru": "RU",
    "es": "SP",
}
# 供界面下拉直接用的目标语言（不含 auto）
TARGET_LANGUAGES = [(code, name) for code, name in LANGUAGES if code != "auto"]

_RESULT_RE = re.compile(r'<ul[^>]*id="translateResult"[^>]*>(.*?)</ul>', re.S)
_ITEM_RE = re.compile(r"<li[^>]*>(.*?)</li>", re.S)
_TAG_RE = re.compile(r"<[^>]+>")


class TranslateError(Exception):
    """网络或接口错误。str() 直接给用户看，所以消息要说人话。"""


def detect_language(text):
    """粗判源语言，只够用来决定「翻成英文还是翻成中文」。

    拉丁字母分不清英语/法语/西语（都是同一套字母），一律算英语；
    用户真要法译中，得自己把源语言选成法语。
    """
    text = (text or "").strip()
    if re.search(r"[\u3040-\u30ff]", text):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", text):
        return "ko"
    if re.search(r"[\u4e00-\u9fff]", text):
        return "zh-CHS"
    if re.search(r"[\u0400-\u04ff]", text):
        return "ru"
    return "en"


def plan_languages(src, dst, text):
    """补全语言对，返回 (源语言, 目标语言, 有道 type)。

    自动检测时：中文输入默认翻成英语，其它语言默认翻成中文。
    不支持的方向（比如英译日）只能退回 AUTO，由有道自己判断。
    """
    src = src or "auto"
    dst = dst or ""

    if src == "auto":
        src = detect_language(text)
    if not dst or dst == "auto":
        dst = "en" if src == "zh-CHS" else "zh-CHS"
    if src == dst:
        dst = "en" if src == "zh-CHS" else "zh-CHS"

    if src == "zh-CHS" and dst in LANGUAGE_CODES:
        return src, dst, "ZH_CN2" + LANGUAGE_CODES[dst]
    if dst == "zh-CHS" and src in LANGUAGE_CODES:
        return src, dst, LANGUAGE_CODES[src] + "2ZH_CN"
    return src, dst, "AUTO"


def _post(url, data, referer, timeout=12):
    body = urllib.parse.urlencode(data).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={
            "User-Agent": USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": referer,
            "Origin": "https://m.youdao.com",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", "replace")


def _get_json(url):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode("utf-8", "replace"))


def parse_translation(page):
    """从返回的 HTML 里抠译文。抠不到返回空列表，由调用方报错。"""
    block = _RESULT_RE.search(page or "")
    if not block:
        return []
    items = []
    for raw in _ITEM_RE.findall(block.group(1)):
        text = html_module.unescape(_TAG_RE.sub("", raw)).strip()
        if text:
            items.append(text)
    return items


def translate(text, src="auto", dst="", timeout=12):
    """翻译一段文本，返回 dict：text / src / dst / type / lines。"""
    text = (text or "").strip()
    if not text:
        raise TranslateError("没有可翻译的内容")
    if len(text) > 5000:
        raise TranslateError("单次最多 5000 字，请分段翻译")

    src_code, dst_code, type_code = plan_languages(src, dst, text)
    try:
        page = _post(
            TRANSLATE_URL,
            {"inputtext": text, "type": type_code},
            "https://m.youdao.com/translate",
            timeout=timeout,
        )
    except urllib.error.HTTPError as error:
        raise TranslateError("有道返回 HTTP %s" % error.code)
    except urllib.error.URLError as error:
        raise TranslateError("网络不可用：%s" % error.reason)
    except Exception as error:                      # 超时等
        raise TranslateError("请求失败：%s" % error)

    lines = parse_translation(page)
    if not lines:
        raise TranslateError("有道没有返回译文，接口可能变了")
    return {
        "text": "\n".join(lines),
        "src": src_code,
        "dst": dst_code,
        "type": type_code,
        "lines": lines,
    }


def _flatten_items(value):
    """词典的释义字段结构不统一：可能是字符串、字符串列表、带 #text 的字典。

    英文词是 `["n. 家，家庭；…"]`，中文词是 `["", {"#text": "family"}]`，
    所以挨个拆开拼起来，缺字段就当空串跳过。
    """
    parts = []
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        for item in value:
            parts.append(_flatten_items(item))
    elif isinstance(value, dict):
        parts.append(value.get("#text") or value.get("#tran") or "")
    return "".join(parts)


def _entry_lines(word_section):
    lines = []
    for item in word_section.get("trs") or []:
        for trans in item.get("tr") or []:
            line = trans.get("l") or {}
            if not isinstance(line, dict):
                continue
            pos = (line.get("pos") or "").strip()
            meaning = (line.get("#tran") or "").strip()
            if not meaning:
                meaning = _flatten_items(line.get("i")).strip()
            if not meaning:
                continue
            if pos and not meaning.startswith(pos):
                meaning = pos + " " + meaning
            lines.append(meaning)
    return lines


def _word_forms(word_section):
    forms = []
    for item in word_section.get("wfs") or []:
        form = item.get("wf") or {}
        name = (form.get("name") or "").strip()
        value = (form.get("value") or "").strip()
        if name and value:
            forms.append("%s %s" % (name, value))
    return forms


def parse_dictionary(data, query):
    """把 jsonapi 的响应整理成界面要的形状；没有词条时返回 None。"""
    if not isinstance(data, dict):
        return None

    # 英文查词走 ec，中文查词走 ce，两者字段名不同但结构相似
    section = None
    for key in ("ec", "ce"):
        candidate = data.get(key)
        if isinstance(candidate, dict) and candidate.get("word"):
            section = candidate
            break
    if section is None:
        return None

    words = section.get("word")
    if isinstance(words, dict):
        words = [words]
    if not isinstance(words, list) or not words:
        return None
    first = words[0] if isinstance(words[0], dict) else {}

    entries = _entry_lines(first)
    if not entries:
        return None

    phones = []
    for field in ("ukphone", "usphone", "phone"):
        value = (first.get(field) or "").strip()
        # 英音美音常常是同一个音标，去重后只显示一遍，免得像写错了
        if value and value not in phones:
            phones.append(value)

    head = first.get("return-phrase")
    if isinstance(head, dict):
        head = head.get("l")
        if isinstance(head, dict):
            head = head.get("i")
    if not isinstance(head, str) or not head.strip():
        head = query

    return {
        "word": head.strip(),
        "phones": phones,
        "entries": entries,
        "forms": _word_forms(first),
        "source": (section.get("source") or {}).get("name") or "有道词典",
    }


def lookup(word, timeout=10):
    """查词典。查不到（长句、生僻词）返回 None，不抛异常 —— 词典只是附赠。"""
    word = (word or "").strip()
    if not word or len(word) > 60 or "\n" in word:
        return None
    url = DICT_URL + "?q=" + urllib.parse.quote(word)
    try:
        return parse_dictionary(_get_json(url), word)
    except Exception:
        return None


def voice_url(word, american=True):
    """有道发音地址。type=1 英音、type=2 美音。"""
    return "%s?audio=%s&type=%d" % (
        VOICE_URL,
        urllib.parse.quote(word or ""),
        2 if american else 1,
    )
