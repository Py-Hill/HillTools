# -*- coding: utf-8 -*-
"""逆向安全三个工具的数据层测试：PE、证书、编码嗅探、Frida 脚本检查。

这些都是纯逻辑，不碰界面，可以直接断言。
运行：venv\\Scripts\\python.exe tests\\test_reverse_core.py
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools import cert_core, frida_core, pe_core, sniff_core

PASSED = 0
FAILED = []


def check(name, condition, detail=""):
    global PASSED
    if condition:
        PASSED += 1
    else:
        FAILED.append("%s %s" % (name, detail))
        print("  ✗ %s %s" % (name, detail))


def section(title):
    print("\n=== %s ===" % title)


# ============================================================
# 编码嗅探
# ============================================================

def test_sniff():
    section("编码嗅探")

    # (名称, 字节, 期望编码, 是否允许歧义)  —— None 表示只要求标记为歧义
    cases = [
        ("UTF-8 中文", "你好，世界 hello".encode("utf-8"), "utf-8", False),
        ("GBK 中文", "你好，世界 hello".encode("gbk"), "gb18030", False),
        ("UTF-16LE", "你好世界 hello".encode("utf-16-le"), "utf-16-le", False),
        ("UTF-16 BOM", "你好世界".encode("utf-16"), "utf-16", False),
        ("UTF-8 BOM", "你好世界".encode("utf-8-sig"), "utf-8-sig", False),
        ("纯 ASCII", b"GET / HTTP/1.1\r\nHost: x.com\r\n", "ascii", False),
        ("HTML 声明 gbk",
         b'<html><meta charset="gbk"><body>\xc4\xe3\xba\xc3</body>', "gbk", False),
        ("XML 声明 gb2312",
         '<?xml version="1.0" encoding="gb2312"?><r>中文</r>'.encode("gb2312"),
         "gb2312", False),
        ("二进制随机", bytes(range(256)) * 4, "", False),
        ("UTF-32LE", "你好世界".encode("utf-32-le"), "utf-32-le", False),
        ("Big5 长", ("繁體中文測試內容。" * 20).encode("big5"), "big5", False),
        ("Shift-JIS 长",
         "日本語のテストです。これは長い文章です。".encode("shift_jis"),
         "shift_jis", False),
        ("EUC-KR 长", ("안녕하세요 세계입니다. " * 10).encode("euc-kr"),
         "euc-kr", False),
        ("GBK 长", ("中文测试内容。" * 20).encode("gbk"), "gb18030", False),
        ("西欧重音", b"Caf\xe9 na\xefve r\xe9sum\xe9 tr\xe8s bien",
         "cp1252", False),
        ("俄文 koi8-r",
         ("Привет, мир! Это тестовый текст. " * 8).encode("koi8-r"),
         "koi8-r", False),
        ("UTF-8 多语言", "Hello 世界 こんにちは 안녕 café".encode("utf-8"),
         "utf-8", False),
        # 短样本：只要求如实标记为低置信，不要求猜对
        ("Big5 短（应歧义）", "繁體中文測試".encode("big5"), None, True),
        ("韩文短（应歧义）", "안녕하세요".encode("euc-kr"), None, True),
        ("GBK 短（应歧义）", "测试".encode("gbk"), None, True),
    ]
    for name, data, expect, want_ambiguous in cases:
        result = sniff_core.sniff(data)
        if expect is None:
            check("%s -> 标记低置信" % name, result["ambiguous"],
                  "实际 best=%s ambiguous=%s" % (result["best"],
                                                 result["ambiguous"]))
        else:
            check("%s -> %s" % (name, expect or "无法确定"),
                  result["best"] == expect and result["ambiguous"] == want_ambiguous,
                  "实际 best=%s ambiguous=%s" % (result["best"],
                                                 result["ambiguous"]))

    # BOM 必须是被吃掉的状态 —— 用 utf-16-le 解的话正文会多个 U+FEFF
    result = sniff_core.sniff("你好世界".encode("utf-16"))
    check("BOM 被从正文里去掉", "\ufeff" not in result["text"],
          repr(result["text"][:4]))

    # 二进制文件不能报出一个「最佳编码」
    result = sniff_core.sniff(bytes(range(256)) * 4)
    check("二进制不报最佳编码", result["best"] == "", result["best"])
    check("二进制被标记为非文本", not result["is_text"])

    # 十六进制 dump 的格式
    dump = sniff_core.hex_dump(b"MZ\x90\x00abcd", limit=16)
    check("hex dump 含偏移", dump.startswith("00000000  "), dump[:20])
    check("hex dump 含 ASCII 列", "MZ." in dump, dump)

    # 字节统计要有熵
    rows = dict(sniff_core.byte_statistics(b"hello world" * 100))
    check("字节统计有信息熵", "信息熵" in rows)
    check("重复文本熵偏低", float(rows["信息熵"].split()[0]) < 5,
          rows.get("信息熵"))

    # 别名归并：cp932 和 shift_jis 不能同时出现在候选里
    result = sniff_core.sniff("こんにちは世界".encode("shift_jis"))
    names = [row["encoding"] for row in result["candidates"]]
    check("别名已归并", "cp932" not in names and "cp949" not in names, names)

    # 空输入要报错而不是崩
    try:
        sniff_core.sniff(b"")
        check("空输入报错", False, "没有抛异常")
    except sniff_core.SniffError:
        check("空输入报错", True)


# ============================================================
# PE
# ============================================================

def test_pe():
    section("PE 信息")

    # 用系统里的一个真实 PE 文件
    candidates = [
        os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32",
                     "notepad.exe"),
        os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "explorer.exe"),
    ]
    sample = next((path for path in candidates if os.path.isfile(path)), None)
    if sample is None:
        print("  （跳过：找不到可用的 PE 样本）")
        return

    result = pe_core.analyze(sample)
    check("PE 解析成功", bool(result.get("sections")), str(result)[:100])
    check("有节表", len(result["sections"]) > 0)
    # basic 是 [(名称, 值)] 的键值对列表，供 KeyValueTree 直接吃
    basic_keys = [key for key, _ in result["basic"]]
    check("概览含文件格式", "文件格式" in basic_keys, str(basic_keys))
    check("概览含编译时间", "编译时间" in basic_keys, str(basic_keys))
    # 节表字段齐全
    first = result["sections"][0]
    for field in ("name", "virtual_address", "raw_size", "entropy", "flags"):
        check("节表含 %s" % field, field in first, str(first)[:80])
    check("节表有熵值", 0 <= first["entropy"] <= 8, first.get("entropy"))

    # 熵计算：全 0 数据的熵是 0，随机数据接近 8
    check("熵：全零为 0", pe_core.entropy(b"\x00" * 100) == 0.0)
    check("熵：字节均匀接近 8",
          pe_core.entropy(bytes(range(256)) * 4) > 7.9)

    # 时间戳的可信度检查
    check("时间戳 0 报未写入", pe_core.format_time(0) == "未写入",
          pe_core.format_time(0))
    # 1985 年远早于 PE 格式存在的时间，是确定性构建写死的哈希
    check("1985 年不可信", "不可信" in pe_core.format_time(500000000),
          pe_core.format_time(500000000))
    # 正常时间不该被标不可信
    check("正常时间可信", "不可信" not in pe_core.format_time(1000000000),
          pe_core.format_time(1000000000))

    # human_size
    check("human_size 1KB", pe_core.human_size(1024) == "1.00 KB",
          pe_core.human_size(1024))
    check("human_size 小数值", pe_core.human_size(512) == "512 B",
          pe_core.human_size(512))

    # 不存在的文件要报错
    try:
        pe_core.analyze(r"Z:\nonexistent\file.exe")
        check("不存在的文件报错", False, "没抛异常")
    except Exception:
        check("不存在的文件报错", True)

    # 不是 PE 的文件
    handle, path = tempfile.mkstemp(suffix=".txt")
    os.write(handle, b"this is not a pe file")
    os.close(handle)
    try:
        pe_core.analyze(path)
        check("非 PE 文件报错", False, "没抛异常")
    except Exception:
        check("非 PE 文件报错", True)
    os.remove(path)


# ============================================================
# 证书
# ============================================================

def test_cert():
    section("证书与密钥")

    # 生成密钥对
    key = cert_core.generate_private_key("rsa", 2048, "secp256r1")
    private_pem = cert_core.export_private_pem(key)
    public_pem = cert_core.export_public_pem(key.public_key())
    check("生成 RSA 私钥", "BEGIN PRIVATE KEY" in private_pem)

    kind, label = cert_core.detect_kind(private_pem)
    check("识别私钥", kind == "private_key", "%s / %s" % (kind, label))
    kind, label = cert_core.detect_kind(public_pem)
    check("识别公钥", kind == "public_key", "%s / %s" % (kind, label))

    # 自签证书（三种密钥类型各来一遍，因为签名 API 的签名不同）
    for algorithm, bits, curve in (("rsa", 2048, "secp256r1"),
                                   ("ec", 256, "secp256r1"),
                                   ("ed25519", 0, "")):
        try:
            cert = cert_core.make_certificate(
                "CN=test.example.com,O=Demo,C=CN", 30,
                "test.example.com,127.0.0.1",
                algorithm=algorithm, bits=bits or 2048, curve=curve)
            from cryptography.hazmat.primitives import serialization
            pem = cert.public_bytes(serialization.Encoding.PEM).decode("utf-8")
            check("生成自签证书 %s" % algorithm,
                  "BEGIN CERTIFICATE" in pem)
            info = cert_core.describe(pem)
            check("解析自签证书 %s" % algorithm,
                  info["kind"] == "certificate", info["kind"])
            check("证书主体正确 %s" % algorithm,
                  "test.example.com" in str(info["basic"]))
        except Exception as error:
            check("生成自签证书 %s" % algorithm, False, str(error))

    # CSR
    try:
        csr, _ = cert_core.make_csr("CN=csr.example.com", "csr.example.com",
                                    algorithm="rsa", bits=2048)
        from cryptography.hazmat.primitives import serialization
        pem = csr.public_bytes(serialization.Encoding.PEM).decode("utf-8")
        check("生成 CSR", "BEGIN CERTIFICATE REQUEST" in pem)
        check("识别 CSR", cert_core.detect_kind(pem)[0] == "csr")
    except Exception as error:
        check("生成 CSR", False, str(error))

    # 链校验：自签证书用自己的公钥应该验证通过
    try:
        cert = cert_core.make_certificate("CN=chain.example.com", 30, "",
                                          algorithm="rsa", bits=2048)
        from cryptography.hazmat.primitives import serialization
        pem = cert.public_bytes(serialization.Encoding.PEM).decode("utf-8")
        results = cert_core.verify_chain(pem, [pem])
        check("自签链校验通过", any("✓" in str(item) for item in results),
              str(results))
    except Exception as error:
        check("自签链校验通过", False, str(error))

    # 格式转换
    try:
        cert = cert_core.make_certificate("CN=conv.example.com", 30, "",
                                          algorithm="rsa", bits=2048)
        from cryptography.hazmat.primitives import serialization
        pem = cert.public_bytes(serialization.Encoding.PEM).decode("utf-8")
        der_text = cert_core.pem_to_der_text(pem)
        check("PEM 转 DER", len(der_text) > 100)
        back = cert_core.der_text_to_pem(der_text, "CERTIFICATE")
        check("DER 转回 PEM", "BEGIN CERTIFICATE" in back)
    except Exception as error:
        check("PEM/DER 互转", False, str(error))

    # SSH 公钥
    try:
        key = cert_core.generate_private_key("rsa", 2048, "secp256r1")
        ssh = cert_core.to_ssh_public(key.public_key())
        check("导出 SSH 公钥", ssh.startswith("ssh-rsa "), ssh[:30])
    except Exception as error:
        check("导出 SSH 公钥", False, str(error))

    # 未知格式不该崩
    kind, _ = cert_core.detect_kind("这是一段随便的文本")
    check("未知格式识别为 unknown", kind == "unknown", kind)


# ============================================================
# Frida
# ============================================================

def test_frida():
    section("Frida 脚本层")

    check("模板非空", len(frida_core.TEMPLATES) > 5)
    for template in frida_core.TEMPLATES:
        check("模板 %s 有 key/name/source" % template["key"],
              bool(template.get("key") and template.get("name")
                   and template.get("source")))

    # 模板 key 唯一
    keys = [template["key"] for template in frida_core.TEMPLATES]
    check("模板 key 唯一", len(keys) == len(set(keys)))

    # 每个模板的变量都声明了默认值
    for template in frida_core.TEMPLATES:
        for name, _, default in template.get("variables", []):
            check("模板 %s 变量 %s 有默认值" % (template["key"], name),
                  bool(default))

    # 模板 key 排序列表
    categories = frida_core.template_categories()
    check("分类非空", len(categories) > 0, categories)

    # 占位符
    source = "var X = '{{CLASS_NAME}}'; var Y = '{{METHOD_NAME}}';"
    check("找出未替换占位符",
          frida_core.unfilled_placeholders(source) == ["CLASS_NAME", "METHOD_NAME"],
          frida_core.unfilled_placeholders(source))
    check("没有占位符时返回空",
          frida_core.unfilled_placeholders("var x = 1;") == [])

    template = frida_core.template_by_key("hook_method")
    rendered = frida_core.render_template(
        template, {"CLASS_NAME": "com.a.B", "METHOD_NAME": "foo"})
    check("渲染模板", "com.a.B" in rendered and "{{" not in rendered)
    # 没给值的占位符要原样保留
    partial = frida_core.render_template(template, {"CLASS_NAME": "com.a.B",
                                                    "METHOD_NAME": ""})
    check("空值不替换", "{{METHOD_NAME}}" in partial)

    # 平台检查 —— 这是实测踩过的坑
    java_source = "Java.perform(function(){ Java.use('a.B'); });"
    ok, notes = frida_core.script_check(java_source, "local")
    check("Java 脚本拒绝注入本机", not ok, str(notes))
    check("拒绝原因提到 Java", any("Java" in note for note in notes), str(notes))
    ok, notes = frida_core.script_check(java_source, "android")
    check("Java 脚本允许注入安卓", ok, str(notes))

    native_source = ("var m = Process.getModuleByName('ntdll.dll');\n"
                     "Interceptor.attach(m.getExportByName('X'), {onEnter:"
                     "function(){}});\nInterceptor.flush();")
    ok, notes = frida_core.script_check(native_source, "local")
    check("Native 脚本允许注入本机", ok, str(notes))

    # 缺 flush 要警告（frida 17 的补丁是延迟提交的）
    no_flush = "Interceptor.attach(addr, {onEnter: function(){}});"
    ok, notes = frida_core.script_check(no_flush, "local")
    check("缺 Interceptor.flush 会警告",
          any("flush" in note for note in notes), str(notes))

    # 空脚本
    ok, notes = frida_core.script_check("   ", "local")
    check("空脚本拒绝注入", not ok, str(notes))

    # 未替换的占位符只警告不拦截
    ok, notes = frida_core.script_check("console.log('{{PACKAGE}}');", "local")
    check("占位符未替换只警告",
          ok and any("占位符" in note for note in notes), str(notes))

    # 消息格式化
    check("send 消息格式化",
          "a" in frida_core.describe_message(
              {"type": "send", "payload": {"a": 1}}))
    check("error 消息带标记",
          "脚本错误" in frida_core.describe_message(
              {"type": "error", "description": "boom"}))
    check("log error 带标记",
          "脚本错误" in frida_core.describe_log("error", "x"))
    check("log info 不带标记",
          frida_core.describe_log("info", "x") == "x")

    # 自检脚本必须包含 flush 和几个高频函数
    check("自检脚本用 flush", "Interceptor.flush" in frida_core.SELF_CHECK_SOURCE)
    check("自检脚本挂 ntdll 函数",
          "RtlAllocateHeap" in frida_core.SELF_CHECK_SOURCE)

    # 自检结果解读
    ok, text = frida_core.describe_self_check(
        {"total": 42, "lines": ["  RtlAllocateHeap 触发 42 次"], "failed": []})
    check("自检通过判定", ok and "42" in text, text[:60])
    ok, text = frida_core.describe_self_check(
        {"total": 0, "lines": [], "failed": []})
    check("自检零触发判定为失败", not ok)
    check("自检失败提示安全软件", "安全软件" in text, text[:80])
    ok, text = frida_core.describe_self_check(
        {"total": 0, "lines": [], "failed": ["X: 找不到"]})
    check("自检挂不上钩判定为失败", not ok and "挂不上" in text, text[:60])

    # 脚本库存取
    handle, path = tempfile.mkstemp(suffix=".json")
    os.close(handle)
    os.remove(path)
    original = frida_core.SCRIPTS_FILE
    try:
        frida_core.SCRIPTS_FILE = path
        scripts = [{"id": "s1", "name": "测试脚本", "desc": "d",
                    "source": "console.log(1);", "created": "", "updated": ""}]
        ok, error = frida_core.save_scripts(scripts)
        check("保存脚本库", ok, error)
        loaded = frida_core.load_scripts()
        check("读回脚本库", len(loaded) == 1 and loaded[0]["name"] == "测试脚本",
              str(loaded))
        # 文件损坏时退回默认示例，不能崩
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("{ this is not json")
        loaded = frida_core.load_scripts()
        check("损坏文件退回默认", len(loaded) > 0, str(loaded)[:60])
    finally:
        frida_core.SCRIPTS_FILE = original
        if os.path.exists(path):
            os.remove(path)


def main():
    test_sniff()
    test_pe()
    test_cert()
    test_frida()

    print("\n" + "=" * 56)
    if FAILED:
        print("失败 %d 项，通过 %d 项：" % (len(FAILED), PASSED))
        for item in FAILED:
            print("  ✗ %s" % item)
        return 1
    print("全部通过：%d 项" % PASSED)
    return 0


if __name__ == "__main__":
    sys.exit(main())
