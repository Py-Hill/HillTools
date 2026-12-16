# -*- coding: utf-8 -*-
"""curl 命令转多种语言的请求代码。

结构是「一次解析 + 各自生成」：parse_curl 的结果先归一化成一个
请求描述（URL、方法、头、body），再由各语言的生成函数各自渲染。
这样加一门语言只需要写一个 emit 函数，解析逻辑不用跟着改。
"""

from tools import crawler_core as core
from tools.crawler_core import content_type_of, json_body_of, python_literal

# 语言清单：(标识, 显示名, 高亮用标识, 文件名提示)
LANGUAGES = [
    ("python", "Python", "python", "main.py"),
    ("java", "Java", "java", "Request.java"),
    ("go", "Go", "go", "main.go"),
    ("php", "PHP", "php", "request.php"),
    ("cpp", "C++", "cpp", "main.cpp"),
]

LANGUAGE_NAMES = {key: name for key, name, _, _ in LANGUAGES}


def build_request(command):
    """解析 curl 并归一化成请求描述，所有语言生成器共用这一份数据。"""
    info = core.parse_curl(command)
    if not info["url"]:
        raise ValueError("没有解析出 URL，请确认命令里包含目标地址")

    headers = list(info["headers"])
    if info["cookies"]:
        headers.append(("Cookie", info["cookies"]))
        core.merge_cookie_header(headers)

    method = info["method"] or ("POST" if info["data"] else "GET")
    body = core.join_data(info["data"])

    form = None
    if body and core.is_form_payload(body):
        parsed = core.try_parse_payload(body)
        if parsed:
            form = parsed

    json_body = json_body_of(body, content_type_of(headers))

    return {
        "url": info["url"],
        "method": method.upper(),
        "headers": headers,
        "body": body,
        "form": form,
        "json_body": json_body,
        "insecure": info["insecure"],
        "compressed": info["compressed"],
        "user": info["user"],
    }


# ============================================================
# 各语言的字符串转义
# ============================================================


def escape_c_like(text):
    """C 系语言（Java / Go 双引号 / C++）共用的转义规则。"""
    result = []
    for char in text:
        if char == "\\":
            result.append("\\\\")
        elif char == '"':
            result.append('\\"')
        elif char == "\n":
            result.append("\\n")
        elif char == "\r":
            result.append("\\r")
        elif char == "\t":
            result.append("\\t")
        elif ord(char) < 32:
            result.append("\\u%04x" % ord(char))
        else:
            result.append(char)
    return "".join(result)


def quote_double(text):
    """双引号字符串。"""
    return '"%s"' % escape_c_like(text)


def quote_python(text):
    """Python 单引号字符串。优先用原站那种 repr 风格，但保证可读。"""
    has_control = any(ord(char) < 32 for char in text)
    if "'" not in text and "\\" not in text and not has_control:
        return "'%s'" % text
    return '"%s"' % escape_c_like(text)


def quote_php(text):
    """PHP 单引号字符串：只转义 \\ 和 '，$ 在单引号里不解析。"""
    escaped = text.replace("\\", "\\\\").replace("'", "\\'")
    return "'%s'" % escaped


# ============================================================
# Python
# ============================================================


def emit_python(req):
    lines = ["import requests", "", "", "url = %s" % quote_python(req["url"]), ""]

    if req["headers"]:
        lines.append("headers = {")
        for name, value in req["headers"]:
            lines.append("    %s: %s," % (quote_python(name), quote_python(value)))
        lines.append("}")
        lines.append("")

    body = req["body"]
    # 三种 body 三套写法，别混：
    #   json_body -> json=，让 requests 自己序列化并补 Content-Type
    #   form      -> data= 传字典，走表单编码
    #   其余      -> data= 传原始字符串，按字节原样发
    body_keyword = None
    if body:
        if req["json_body"] is not None:
            lines.append("data = %s" % python_literal(req["json_body"]))
            body_keyword = "json"
        elif req["form"]:
            lines.append("data = {")
            for key, value in req["form"]:
                lines.append("    %s: %s," % (quote_python(key), quote_python(value)))
            lines.append("}")
            body_keyword = "data"
        else:
            lines.append("data = %s" % quote_python(body))
            body_keyword = "data"
        lines.append("")

    if body_keyword == "json":
        # 传 dict 时 requests 会自己带上 application/json，但原命令若**没写**
        # 这个头，说明调用方可能就是想保持原样；补一条注释说明行为差异，
        # 免得用户以为生成的代码跟原命令完全等价。
        declared = content_type_of(req["headers"])
        if "json" not in declared:
            lines.append("# 原命令没声明 Content-Type，requests 传 json= 时会自动补 application/json")
            lines.append("")

    if req["insecure"]:
        lines.append("# 原命令用了 -k，已关闭证书校验")
        lines.append("")

    lines.append("response = requests.request(")
    lines.append("    %s," % quote_python(req["method"]))
    lines.append("    url,")
    if req["headers"]:
        lines.append("    headers=headers,")
    if body_keyword:
        lines.append("    %s=data," % body_keyword)
    if req["insecure"]:
        lines.append("    verify=False,")
    lines.append("    timeout=30,")
    lines.append(")")
    lines.append("")
    lines.append("print(response.status_code)")
    lines.append("print(response.text)")
    return "\n".join(lines)


# ============================================================
# Java（JDK 11+ 自带的 HttpClient，不用额外依赖）
# ============================================================

# HttpClient 默认禁止设置这几个头，写了会抛 IllegalArgumentException
JAVA_RESTRICTED_HEADERS = {"connection", "content-length", "expect", "host", "upgrade"}


def emit_java(req):
    headers = [(n, v) for n, v in req["headers"]
               if n.lower() not in JAVA_RESTRICTED_HEADERS]
    skipped = [n for n, _ in req["headers"]
               if n.lower() in JAVA_RESTRICTED_HEADERS]
    body = req["body"]

    lines = [
        "import java.net.URI;",
        "import java.net.http.HttpClient;",
        "import java.net.http.HttpRequest;",
        "import java.net.http.HttpResponse;",
        "import java.time.Duration;",
    ]
    if req["insecure"]:
        lines = lines + [
            "import java.security.cert.X509Certificate;",
            "import javax.net.ssl.SSLContext;",
            "import javax.net.ssl.TrustManager;",
            "import javax.net.ssl.X509TrustManager;",
        ]
    lines = lines + [
        "",
        "public class Request {",
        "",
    ]

    # 原命令带 -k 时要关掉证书校验，否则跑起来会因自签名证书直接失败。
    # HttpClient 没有开关，只能自定义 SSLContext 放行所有证书。
    if req["insecure"]:
        lines = lines + [
            "    /** 原命令用了 -k，这里放行所有证书。生产环境不要这么写。 */",
            "    private static SSLContext trustAllContext() throws Exception {",
            "        TrustManager[] trustAll = new TrustManager[]{new X509TrustManager() {",
            "            public void checkClientTrusted(X509Certificate[] c, String a) {}",
            "            public void checkServerTrusted(X509Certificate[] c, String a) {}",
            "            public X509Certificate[] getAcceptedIssuers() { return new X509Certificate[0]; }",
            "        }};",
            "        SSLContext context = SSLContext.getInstance(\"TLS\");",
            "        context.init(null, trustAll, new java.security.SecureRandom());",
            "        return context;",
            "    }",
            "",
        ]

    lines = lines + [
        "    public static void main(String[] args) throws Exception {",
        "        HttpClient client = HttpClient.newBuilder()",
        "                .connectTimeout(Duration.ofSeconds(30))",
        "                .followRedirects(HttpClient.Redirect.NORMAL)",
    ]
    if req["insecure"]:
        lines.append("                .sslContext(trustAllContext())")
    lines = lines + [
        "                .build();",
        "",
    ]

    if body:
        lines.append("        String body = %s;" % quote_double(body))
        lines.append("")

    lines.append("        HttpRequest request = HttpRequest.newBuilder()")
    lines.append("                .uri(URI.create(%s))" % quote_double(req["url"]))
    lines.append("                .timeout(Duration.ofSeconds(30))")
    for name, value in headers:
        lines.append("                .header(%s, %s)"
                     % (quote_double(name), quote_double(value)))
    lines.append("                .method(%s, %s)"
                 % (quote_double(req["method"]),
                    "HttpRequest.BodyPublishers.ofString(body)" if body
                    else "HttpRequest.BodyPublishers.noBody()"))
    lines.append("                .build();")
    lines.append("")
    lines.append("        HttpResponse<String> response =")
    lines.append("                client.send(request, HttpResponse.BodyHandlers.ofString());")
    lines.append("")
    lines.append("        System.out.println(response.statusCode());")
    lines.append("        System.out.println(response.body());")
    lines.append("    }")
    lines.append("}")

    if skipped:
        note = ["", "// 提示：HttpClient 不允许手动设置 %s，" % "、".join(skipped),
                "// 需要的话启动时加 -Djdk.httpclient.allowRestrictedHeaders=%s"
                % ",".join(skipped)]
        lines = lines + note
    return "\n".join(lines)


# ============================================================
# Go
# ============================================================


def emit_go(req):
    body = req["body"]
    lines = [
        "package main",
        "",
        "import (",
        '    "fmt"',
        # io 读响应体时一定要用，跟有没有 body 无关
        '    "io"',
        '    "net/http"',
    ]
    if body:
        lines.append('    "strings"')
    lines.append(")")
    lines.append("")
    lines.append("func main() {")
    lines.append("    url := %s" % quote_double(req["url"]))
    if body:
        lines.append("    payload := strings.NewReader(%s)" % quote_double(body))
        lines.append("")
        lines.append('    req, err := http.NewRequest(%s, url, payload)'
                     % quote_double(req["method"]))
    else:
        lines.append("")
        lines.append('    req, err := http.NewRequest(%s, url, nil)'
                     % quote_double(req["method"]))
    lines.append("    if err != nil {")
    lines.append("        panic(err)")
    lines.append("    }")
    for name, value in req["headers"]:
        lines.append("    req.Header.Set(%s, %s)"
                     % (quote_double(name), quote_double(value)))
    lines.append("")
    lines.append("    client := &http.Client{}")
    if req["insecure"]:
        lines.append("    // 原命令用了 -k，需要跳过证书校验：")
        lines.append("    // client.Transport = &http.Transport{")
        lines.append("    //     TLSClientConfig: &tls.Config{InsecureSkipVerify: true},")
        lines.append("    // }")
    lines.append("    resp, err := client.Do(req)")
    lines.append("    if err != nil {")
    lines.append("        panic(err)")
    lines.append("    }")
    lines.append("    defer resp.Body.Close()")
    lines.append("")
    lines.append("    data, err := io.ReadAll(resp.Body)")
    lines.append("    if err != nil {")
    lines.append("        panic(err)")
    lines.append("    }")
    lines.append("")
    lines.append("    fmt.Println(resp.StatusCode)")
    lines.append("    fmt.Println(string(data))")
    lines.append("}")
    return "\n".join(lines)


# ============================================================
# PHP（用自带的 curl 扩展）
# ============================================================


def emit_php(req):
    body = req["body"]
    lines = [
        "<?php",
        "",
        "$ch = curl_init();",
        "",
        "curl_setopt($ch, CURLOPT_URL, %s);" % quote_php(req["url"]),
        "curl_setopt($ch, CURLOPT_RETURNTRANSFER, true);",
        "curl_setopt($ch, CURLOPT_TIMEOUT, 30);",
        "curl_setopt($ch, CURLOPT_CUSTOMREQUEST, %s);" % quote_php(req["method"]),
    ]

    if req["headers"]:
        lines.append("")
        lines.append("$headers = [")
        for name, value in req["headers"]:
            lines.append("    %s," % quote_php("%s: %s" % (name, value)))
        lines.append("];")
        lines.append("curl_setopt($ch, CURLOPT_HTTPHEADER, $headers);")

    if body:
        if req["form"]:
            lines.append("")
            lines.append("$postFields = [")
            for key, value in req["form"]:
                lines.append("    %s => %s," % (quote_php(key), quote_php(value)))
            lines.append("];")
            lines.append("curl_setopt($ch, CURLOPT_POSTFIELDS, http_build_query($postFields));")
        else:
            lines.append("")
            lines.append("curl_setopt($ch, CURLOPT_POSTFIELDS, %s);" % quote_php(body))

    if req["insecure"]:
        lines.append("curl_setopt($ch, CURLOPT_SSL_VERIFYPEER, false);")
        lines.append("curl_setopt($ch, CURLOPT_SSL_VERIFYHOST, false);")
    if req["compressed"]:
        lines.append("curl_setopt($ch, CURLOPT_ENCODING, '');")

    lines.append("")
    lines.append("$response = curl_exec($ch);")
    lines.append("if ($response === false) {")
    lines.append("    echo curl_error($ch);")
    lines.append("} else {")
    lines.append("    echo curl_getinfo($ch, CURLINFO_HTTP_CODE) . PHP_EOL;")
    lines.append("    echo $response;")
    lines.append("}")
    lines.append("")
    lines.append("curl_close($ch);")
    return "\n".join(lines)


# ============================================================
# C++（libcurl）
# ============================================================


def emit_cpp(req):
    body = req["body"]
    lines = [
        "#include <curl/curl.h>",
        "",
        "#include <iostream>",
        "#include <string>",
        "",
        "// libcurl 是回调式取数据的，把响应体攒进 string",
        "static size_t write_callback(void* contents, size_t size, size_t nmemb,",
        "                             void* userp) {",
        "    ((std::string*)userp)->append((char*)contents, size * nmemb);",
        "    return size * nmemb;",
        "}",
        "",
        "int main() {",
        "    curl_global_init(CURL_GLOBAL_DEFAULT);",
        "    CURL* curl = curl_easy_init();",
        "    if (!curl) {",
        '        std::cerr << "curl init failed" << std::endl;',
        "        return 1;",
        "    }",
        "",
        "    std::string response;",
        "    struct curl_slist* headers = nullptr;",
    ]
    for name, value in req["headers"]:
        lines.append("    headers = curl_slist_append(headers, %s);"
                     % quote_double("%s: %s" % (name, value)))
    if req["headers"]:
        lines.append("")

    lines.append("    curl_easy_setopt(curl, CURLOPT_URL, %s);" % quote_double(req["url"]))
    lines.append("    curl_easy_setopt(curl, CURLOPT_TIMEOUT, 30L);")
    lines.append("    curl_easy_setopt(curl, CURLOPT_FOLLOWLOCATION, 1L);")
    lines.append("    curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, write_callback);")
    lines.append("    curl_easy_setopt(curl, CURLOPT_WRITEDATA, &response);")
    if req["headers"]:
        lines.append("    curl_easy_setopt(curl, CURLOPT_HTTPHEADER, headers);")
    if req["method"] != "GET":
        lines.append("    curl_easy_setopt(curl, CURLOPT_CUSTOMREQUEST, %s);"
                     % quote_double(req["method"]))
    if body:
        lines.append("    curl_easy_setopt(curl, CURLOPT_POSTFIELDS, %s);"
                     % quote_double(body))
    if req["insecure"]:
        lines.append("    curl_easy_setopt(curl, CURLOPT_SSL_VERIFYPEER, 0L);")
        lines.append("    curl_easy_setopt(curl, CURLOPT_SSL_VERIFYHOST, 0L);")
    if req["compressed"]:
        lines.append('    curl_easy_setopt(curl, CURLOPT_ACCEPT_ENCODING, "");')

    lines.append("")
    lines.append("    CURLcode code = curl_easy_perform(curl);")
    lines.append("    if (code != CURLE_OK) {")
    lines.append("        std::cerr << curl_easy_strerror(code) << std::endl;")
    lines.append("    } else {")
    lines.append("        long status = 0;")
    lines.append("        curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &status);")
    lines.append("        std::cout << status << std::endl;")
    lines.append("        std::cout << response << std::endl;")
    lines.append("    }")
    lines.append("")
    lines.append("    curl_slist_free_all(headers);")
    lines.append("    curl_easy_cleanup(curl);")
    lines.append("    curl_global_cleanup();")
    lines.append("    return 0;")
    lines.append("}")
    return "\n".join(lines)


EMITTERS = {
    "python": emit_python,
    "java": emit_java,
    "go": emit_go,
    "php": emit_php,
    "cpp": emit_cpp,
}

# 每种语言要在注释里提示的依赖，显示在界面上
DEPENDENCY_HINTS = {
    "python": "需要 pip install requests",
    "java": "JDK 11+ 自带 HttpClient，无需额外依赖",
    "go": "标准库 net/http，无需额外依赖",
    "php": "需要启用 curl 扩展（默认已启用）",
    "cpp": "需要 libcurl 开发库（-lcurl）",
}


def generate(command, language):
    """按语言生成代码，返回 (代码, 请求描述)。"""
    if language not in EMITTERS:
        raise ValueError("不支持的语言：%s" % language)
    request = build_request(command)
    return EMITTERS[language](request), request


def summary(request):
    """界面顶部那行「方法 POST · 头 14 个 · 参数 有」。"""
    parts = [
        "方法 %s" % request["method"],
        "头 %d 个" % len(request["headers"]),
        "参数 %s" % ("有" if request["body"] else "无"),
    ]
    if request["form"]:
        parts.append("表单 %d 项" % len(request["form"]))
    if request["insecure"]:
        parts.append("忽略证书校验")
    if request["compressed"]:
        parts.append("已压缩")
    return " · ".join(parts)
