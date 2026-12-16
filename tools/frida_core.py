# -*- coding: utf-8 -*-
"""Frida 脚本管理与注入层。

分两块，都是纯逻辑、不碰界面：
  · 脚本库：内置模板 + 用户脚本的本地存取（JSON 落盘）
  · 注入控制：设备/进程枚举、attach/spawn、脚本输出回流

界面层（page_frida.py）调用这里。注入是异步的，回调由界面用信号转回主线程。

frida 版本差异：本层按 frida 17 的 API 写（Device.create_script(source, name)，
Script.on("message") 收消息，Script.post 发消息）。旧版教程里的
frida.get_usb_device() 在 17 里仍可用，但本地设备统一走 get_local_device。
"""

import json
import os
import re

import app_config

try:
    import frida
except ImportError:      # 没装也能进页面，只是用不了注入功能
    frida = None

SCRIPTS_FILE = os.path.join(app_config.DATA_DIR, "frida_scripts.json")

# 脚本里可以用的占位符，注入前替换。
# 用 {{NAME}} 而不是 $NAME：$ 在 JS 里到处是，容易误替换。
PLACEHOLDER_PATTERN = re.compile(r"\{\{([A-Z_]+)\}\}")


class FridaError(ValueError):
    """Frida 相关错误。界面直接展示 message。"""


# ============================================================
# 内置模板
# ============================================================
# 每个模板：key / 名称 / 说明 / 分类 / 需要的变量 / 源码
# 源码都写成可直接跑的形状，变量用 {{XXX}} 标注。

TEMPLATES = [
    {
        "key": "ssl_bypass",
        "name": "SSL Pinning 绕过（通用）",
        "category": "绕过检测",
        "desc": "Hook 常见证书校验入口（TrustManager、OkHttp、SSLContext），"
                "让抓包工具能看明文。覆盖 Java 层，Native 层需另配。",
        "variables": [],
        "source": """/* SSL Pinning 绕过（Java 层通用版）
   覆盖：TrustManager 全部放行、OkHttp CertificatePinner 置空、
   HostnameVerifier 恒真。不处理 Native 层的校验（如部分加固壳）。*/
Java.perform(function () {
    var X509TrustManager = Java.use('javax.net.ssl.X509TrustManager');
    var SSLContext = Java.use('javax.net.ssl.SSLContext');

    var TrustManager = Java.registerClass({
        name: 'com.hilltools.TrustAll',
        implements: [X509TrustManager],
        methods: {
            checkClientTrusted: function (chain, authType) {},
            checkServerTrusted: function (chain, authType) {},
            getAcceptedIssuers: function () { return []; }
        }
    });

    var TrustManagers = [TrustManager.$new()];
    var SSLContextInit = SSLContext.init.overload(
        '[Ljavax.net.ssl.KeyManager;', '[Ljavax.net.ssl.TrustManager;',
        'java.security.SecureRandom');
    SSLContextInit.implementation = function (km, tm, sr) {
        console.log('[+] SSLContext.init 被调用，替换 TrustManager');
        SSLContextInit.call(this, km, TrustManagers, sr);
    };

    try {
        var Pinner = Java.use('okhttp3.CertificatePinner');
        Pinner.check.overload('java.lang.String', 'java.util.List')
            .implementation = function (host, pins) {
                console.log('[+] 绕过 OkHttp CertificatePinner: ' + host);
            };
    } catch (e) {
        console.log('[-] 没找到 okhttp3.CertificatePinner（未使用 OkHttp）');
    }

    try {
        var HostnameVerifier = Java.use('javax.net.ssl.HostnameVerifier');
        var OkHostnameVerifier = Java.use('okhttp3.internal.tls.OkHostnameVerifier');
        OkHostnameVerifier.verify.implementation = function (host, session) {
            console.log('[+] 绕过 HostnameVerifier: ' + host);
            return true;
        };
    } catch (e) {
        console.log('[-] 没找到 OkHostnameVerifier');
    }

    console.log('[+] SSL Pinning 绕过已安装');
});""",
    },
    {
        "key": "root_bypass",
        "name": "Root / Frida 检测绕过",
        "category": "绕过检测",
        "desc": "Hook 常见的 Root 检测与 Frida 检测点（文件存在性、Runtime.exec、"
                "System.exit、常见检测类），降低被反调试踢出的概率。",
        "variables": [],
        "source": """/* Root / Frida 检测绕过 */
Java.perform(function () {
    // 1) 屏蔽常见的检测命令（su / which su / busybox）
    var Runtime = Java.use('java.lang.Runtime');
    var execStr = Runtime.exec.overload('java.lang.String');
    execStr.implementation = function (cmd) {
        if (cmd && (cmd.indexOf('su') >= 0 || cmd.indexOf('busybox') >= 0 ||
                    cmd.indexOf('which') >= 0)) {
            console.log('[+] 拦截检测命令: ' + cmd);
            throw Java.use('java.io.IOException').$new('not found');
        }
        return execStr.call(this, cmd);
    };

    // 2) 屏蔽 File.exists（针对 /system/bin/su 这类路径探测）
    var File = Java.use('java.io.File');
    var SUSPICIOUS = ['su', 'magisk', 'supersu', 'busybox', 'frida', 'xposed'];
    File.exists.implementation = function () {
        var path = this.getAbsolutePath().toLowerCase();
        for (var i = 0; i < SUSPICIOUS.length; i++) {
            if (path.indexOf(SUSPICIOUS[i]) >= 0) {
                console.log('[+] 隐藏文件: ' + path);
                return false;
            }
        }
        return this.exists();
    };

    // 3) 拦住主动退出（有些 App 检测到 Root 直接 exit）
    try {
        var System = Java.use('java.lang.System');
        System.exit.implementation = function (code) {
            console.log('[+] 拦截 System.exit(' + code + ')，已忽略');
        };
    } catch (e) {}

    console.log('[+] Root / Frida 检测绕过已安装');
});""",
    },
    {
        "key": "hook_method",
        "name": "Hook 指定方法（打印参数与返回值）",
        "category": "通用 Hook",
        "desc": "Hook 某个类的某个方法，打印入参、返回值、耗时；"
                "需要填目标类名与方法名。",
        "variables": [
            ("CLASS_NAME", "目标类名（全限定，如 com.example.Foo）", "com.example.Foo"),
            ("METHOD_NAME", "方法名", "targetMethod"),
        ],
        "source": """/* Hook 指定方法：打印参数与返回值 */
var CLASS_NAME = '{{CLASS_NAME}}';
var METHOD_NAME = '{{METHOD_NAME}}';

Java.perform(function () {
    var Target = Java.use(CLASS_NAME);
    var overloads = Target[METHOD_NAME].overloads;
    console.log('[+] ' + CLASS_NAME + '.' + METHOD_NAME +
                ' 有 ' + overloads.length + ' 个重载');

    overloads.forEach(function (overload) {
        var signature = overload.argumentTypes.map(function (t) {
            return t.className;
        }).join(', ');
        overload.implementation = function () {
            var args = Array.prototype.slice.call(arguments);
            console.log('[>] ' + METHOD_NAME + '(' + signature + ')');
            args.forEach(function (arg, i) {
                console.log('      参数' + i + ': ' + arg);
            });
            var start = Date.now();
            var result = overload.apply(this, arguments);
            var cost = Date.now() - start;
            console.log('[<] 返回: ' + result + '  (' + cost + 'ms)');
            return result;
        };
    });
    console.log('[+] Hook 已安装');
});""",
    },
    {
        "key": "trace_class",
        "name": "追踪类的方法调用",
        "category": "通用 Hook",
        "desc": "一次性 Hook 某个类里所有方法（含构造），只打印调用与返回值，"
                "适合快速摸清一个类的行为。",
        "variables": [
            ("CLASS_NAME", "目标类名", "com.example.Foo"),
        ],
        "source": """/* 追踪一个类里所有方法的调用 */
var CLASS_NAME = '{{CLASS_NAME}}';

Java.perform(function () {
    var Target = Java.use(CLASS_NAME);

    Target.class.getDeclaredMethods().forEach(function (method) {
        var name = method.getName();
        if (!Target[name] || !Target[name].overloads) { return; }
        Target[name].overloads.forEach(function (overload) {
            overload.implementation = function () {
                var args = Array.prototype.slice.call(arguments).map(function (a) {
                    return String(a);
                }).join(', ');
                console.log('[>] ' + name + '(' + args + ')');
                var result = overload.apply(this, arguments);
                console.log('[<] ' + name + ' -> ' + result);
                return result;
            };
        });
    });

    console.log('[+] 已追踪 ' + CLASS_NAME + ' 的全部方法');
});""",
    },
    {
        "key": "dump_memory",
        "name": "内存搜索（字符串）",
        "category": "内存与 Native",
        "desc": "在进程内存里搜索指定字符串，打印命中地址与上下文。"
                "适合找密钥、URL、特征串。",
        "variables": [
            ("NEEDLE", "要搜索的字符串", "password"),
        ],
        "source": """/* 在内存里搜索字符串 */
var NEEDLE = '{{NEEDLE}}';

function scan() {
    var ranges = Process.enumerateRanges('r--');
    console.log('[+] 可读内存段 ' + ranges.length + ' 个，开始扫描…');
    var found = 0;
    ranges.forEach(function (range) {
        try {
            Memory.scanSync(range.base, range.size, NEEDLE).forEach(function (hit) {
                found++;
                console.log('[+] 命中 ' + hit.address + '  保护=' + range.protection);
                try {
                    console.log('    上下文: ' +
                        hexdump(hit.address.sub(16), { length: 64, ansi: false }));
                } catch (e) {}
            });
        } catch (e) {}
    });
    console.log('[+] 共命中 ' + found + ' 处');
}

setTimeout(scan, 0);""",
    },
    {
        "key": "hook_native",
        "name": "Hook Native 函数（导出地址）",
        "category": "内存与 Native",
        "desc": "Hook 某个 so 里导出的函数，打印入参与返回值。"
                "需要填 so 名与函数名。",
        "variables": [
            ("MODULE_NAME", "so 文件名", "libnative-lib.so"),
            ("FUNCTION_NAME", "导出函数名", "Java_com_example_Foo_bar"),
        ],
        "source": """/* Hook Native 导出函数
   注意 API 是 frida 17 的：Module.findExportByName 在这个版本已被移除，
   取导出地址要用「模块实例」的方法，或者 Module.getGlobalExportByName。*/
var MODULE_NAME = '{{MODULE_NAME}}';
var FUNCTION_NAME = '{{FUNCTION_NAME}}';

var module = Process.findModuleByName(MODULE_NAME);
if (!module) {
    console.log('[-] 没找到模块 ' + MODULE_NAME);
    console.log('    已加载的模块：' + Process.enumerateModules().map(function (m) {
        return m.name;
    }).join(', '));
} else {
    var address = module.findExportByName(FUNCTION_NAME);
    if (!address) {
        console.log('[-] 模块里没有导出函数 ' + FUNCTION_NAME);
    } else {
        console.log('[+] Hook ' + FUNCTION_NAME + ' @ ' + address);
        Interceptor.attach(address, {
            onEnter: function (args) {
                console.log('[>] ' + FUNCTION_NAME + ' 被调用');
                console.log('      参数0: ' + args[0]);
                console.log('      参数1: ' + args[1]);
                this.start = Date.now();
            },
            onLeave: function (retval) {
                var cost = Date.now() - this.start;
                console.log('[<] 返回: ' + retval + '  (' + cost + 'ms)');
            }
        });
    }
}""",
    },
    {
        "key": "class_enum",
        "name": "枚举已加载的类",
        "category": "探查",
        "desc": "列出当前进程里已加载、且匹配关键字的类名，用于快速定位目标类。",
        "variables": [
            ("FILTER", "类名关键字（留空则列出全部）", "crypto"),
        ],
        "source": """/* 枚举已加载的类 */
var FILTER = '{{FILTER}}'.toLowerCase();

Java.perform(function () {
    var count = 0;
    Java.enumerateLoadedClassesSync().forEach(function (name) {
        if (!FILTER || name.toLowerCase().indexOf(FILTER) >= 0) {
            count++;
            console.log(name);
        }
    });
    console.log('[+] 共 ' + count + ' 个类匹配 "' + FILTER + '"');
});""",
    },
    {
        "key": "crypto_trace",
        "name": "AES / 加密调用追踪",
        "category": "探查",
        "desc": "Hook Cipher、MessageDigest 等常见加密入口，打印算法、密钥与"
                "输入输出，便于还原参数生成逻辑。",
        "variables": [],
        "source": """/* 追踪常见加密调用 */
Java.perform(function () {
    var Cipher = Java.use('javax.crypto.Cipher');
    var originalInit = Cipher.init.overload('int', 'java.security.Key');
    originalInit.implementation = function (mode, key) {
        console.log('[+] Cipher.init  mode=' + mode +
                    '  算法=' + this.getAlgorithm());
        console.log('    密钥算法=' + key.getAlgorithm());
        console.log('    密钥(hex)=' + bytesToHex(key.getEncoded()));
        return originalInit.call(this, mode, key);
    };

    var originalDoFinal = Cipher.doFinal.overload('[B');
    originalDoFinal.implementation = function (data) {
        console.log('[+] Cipher.doFinal  算法=' + this.getAlgorithm());
        console.log('    输入(hex)=' + bytesToHex(data));
        var out = originalDoFinal.call(this, data);
        console.log('    输出(hex)=' + bytesToHex(out));
        return out;
    };

    var Digest = Java.use('java.security.MessageDigest');
    Digest.digest.overload().implementation = function () {
        var result = this.digest();
        console.log('[+] MessageDigest(' + this.getAlgorithm() +
                    ') = ' + bytesToHex(result));
        return result;
    };

    function bytesToHex(bytes) {
        if (!bytes) { return 'null'; }
        var out = [];
        for (var i = 0; i < bytes.length; i++) {
            var b = (bytes[i] & 0xff).toString(16);
            out.push(b.length === 1 ? '0' + b : b);
        }
        return out.join('');
    }

    console.log('[+] 加密调用追踪已安装');
});""",
    },
    {
        "key": "load_dex",
        "name": "枚举已加载的 DEX / 脱壳提示",
        "category": "探查",
        "desc": "列出进程里已加载的 dex 与 so，并提示可配合的脱壳思路。"
                "真正的内存 dump 需要另写 Native 代码，这里只做枚举。",
        "variables": [],
        "source": """/* 枚举已加载的模块（dex / so） */
Java.perform(function () {
    console.log('=== 已加载的 DEX ===');
    Java.enumerateClassLoaders({
        onMatch: function (loader) {
            try {
                var dexFiles = loader.dexFiles;
                if (dexFiles) {
                    for (var i = 0; i < dexFiles.length; i++) {
                        var dex = dexFiles[i];
                        console.log('  ' + dex.fileName + '  大小=' +
                                    dex.size + '  mCookie=' + dex.mCookie);
                    }
                }
            } catch (e) {}
        },
        onComplete: function () { console.log('=== 枚举结束 ==='); }
    });
});

console.log('=== 已加载的 Native 模块（前 40 个）===');
Process.enumerateModules().slice(0, 40).forEach(function (m) {
    console.log('  ' + m.name + '  ' + m.base + '  ' + m.size);
});""",
    },
    {
        "key": "empty",
        "name": "空白脚本",
        "category": "其他",
        "desc": "从零开始写。",
        "variables": [],
        "source": """Java.perform(function () {
    console.log('[+] 脚本已加载');

    // 在这里写你的 Hook 逻辑
});""",
    },
]


def template_categories():
    """模板分类，按模板里出现的顺序去重。"""
    seen = []
    for template in TEMPLATES:
        if template["category"] not in seen:
            seen.append(template["category"])
    return seen


def template_by_key(key):
    for template in TEMPLATES:
        if template["key"] == key:
            return template
    return None


def render_template(template, values):
    """把模板里的 {{XXX}} 换成实际值。

    没给值的占位符原样保留 —— 让用户一眼看出还有什么没填，
    比悄悄替换成空串好排查。
    """
    source = template["source"]
    for name, _, _ in template.get("variables", []):
        if name in values and values[name] != "":
            source = source.replace("{{%s}}" % name, str(values[name]))
    return source


def unfilled_placeholders(source):
    """找出还没替换的占位符名字。"""
    return sorted(set(PLACEHOLDER_PATTERN.findall(source or "")))


# ============================================================
# 脚本库本地存取
# ============================================================


def default_scripts():
    """首次使用时写入的示例脚本。

    用一份「打印进程信息」当例子：它不依赖任何目标类，注入任何进程都能
    看到输出，方便用户第一次就确认链路是通的。
    """
    return [{
        "id": "sample-hello",
        "name": "示例：打印进程信息",
        "desc": "注入后打印当前进程名与架构，用来确认注入链路正常。",
        "source": """Java.perform(function () {
    console.log('[+] 注入成功');
    console.log('    进程名: ' + Process.enumerateModules()[0].name);
    console.log('    架构: ' + Process.arch);
    console.log('    指针宽度: ' + Process.pointerSize + ' 字节');
});""",
        "created": "",
        "updated": "",
    }]


def load_scripts():
    """读本地脚本库。文件不存在或损坏时返回默认示例。"""
    if not os.path.isfile(SCRIPTS_FILE):
        return default_scripts()
    try:
        with open(SCRIPTS_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        # 文件坏了不能让页面打不开，退回示例并提示由界面去做
        return default_scripts()
    if not isinstance(data, list):
        return default_scripts()
    cleaned = []
    for item in data:
        if isinstance(item, dict) and item.get("name"):
            cleaned.append({
                "id": str(item.get("id") or item["name"]),
                "name": str(item["name"]),
                "desc": str(item.get("desc", "")),
                "source": str(item.get("source", "")),
                "created": str(item.get("created", "")),
                "updated": str(item.get("updated", "")),
            })
    return cleaned or default_scripts()


def save_scripts(scripts):
    """写本地脚本库。返回 (是否成功, 错误信息)。"""
    try:
        os.makedirs(os.path.dirname(SCRIPTS_FILE), exist_ok=True)
        with open(SCRIPTS_FILE, "w", encoding="utf-8") as handle:
            json.dump(scripts, handle, ensure_ascii=False, indent=2)
        return True, ""
    except OSError as error:
        return False, "保存失败：%s" % error


# ============================================================
# 注入控制
# ============================================================


def frida_available():
    """frida 包是否可用。"""
    return frida is not None


def list_devices():
    """枚举设备。frida 不可用时返回空列表。"""
    if frida is None:
        return []
    try:
        devices = []
        for device in frida.enumerate_devices():
            devices.append({
                "id": device.id,
                "type": device.type,
                "name": device.name,
            })
        return devices
    except Exception as error:
        raise FridaError("枚举设备失败：%s" % error)


def get_device(device_id="local"):
    """取设备对象，取不到抛 FridaError。"""
    if frida is None:
        raise FridaError("没有安装 frida 库。执行："
                         "venv\\Scripts\\python.exe -m pip install frida")
    try:
        if device_id in (None, "", "local"):
            return frida.get_local_device()
        return frida.get_device(device_id, timeout=5)
    except Exception as error:
        raise FridaError("连接设备失败：%s" % error)


def list_processes(device_id="local", limit=0):
    """枚举进程，按名称排序。返回 [{"pid","name"}]。"""
    device = get_device(device_id)
    try:
        processes = device.enumerate_processes()
    except Exception as error:
        raise FridaError("枚举进程失败：%s" % error)
    rows = [{"pid": p.pid, "name": p.name} for p in processes]
    rows.sort(key=lambda item: item["name"].lower())
    return rows[:limit] if limit else rows


def start_session(device_id, target, is_spawn, script_source,
                  on_message=None, on_log=None, on_error=None):
    """建立会话并加载脚本。

    返回 (session, script, pid)。失败抛 FridaError。
    spawn 模式下进程是挂起的，需要调用者再 resume —— 这样才能保证
    脚本在目标代码执行前就装好（attach 常常赶不上启动期的检测）。
    """
    if frida is None:
        raise FridaError("没有安装 frida 库")
    device = get_device(device_id)

    pid = None
    try:
        if is_spawn:
            pid = device.spawn([target])
            session = device.attach(pid)
        else:
            session = device.attach(int(target))
            pid = int(target)
    except Exception as error:
        raise FridaError("附加失败：%s" % error)

    try:
        script = session.create_script(script_source, name="HillTools")
    except Exception as error:
        try:
            session.detach()
        except Exception:
            pass
        raise FridaError("脚本编译失败：%s" % error)

    if on_message is not None:
        script.on("message", on_message)
    # console.log 不走 message 通道，frida 默认直接打到宿主进程的 stdout。
    # GUI 程序没有 stdout，于是所有 console.log 都凭空消失 —— 这是实测
    # 踩过的坑，必须用 set_log_handler 接回来（回调签名 fn(level, text)）。
    if on_log is not None and hasattr(script, "set_log_handler"):
        script.set_log_handler(on_log)
    if on_error is not None:
        script.on("destroyed", on_error)

    try:
        script.load()
    except Exception as error:
        try:
            session.detach()
        except Exception:
            pass
        raise FridaError("脚本加载失败：%s" % error)

    return session, script, pid


def resume(device_id, pid):
    """恢复被 spawn 挂起的进程。"""
    device = get_device(device_id)
    try:
        device.resume(pid)
    except Exception as error:
        raise FridaError("恢复进程失败：%s" % error)


def kill(device_id, pid):
    """结束进程。"""
    device = get_device(device_id)
    try:
        device.kill(pid)
    except Exception as error:
        raise FridaError("结束进程失败：%s" % error)


def describe_message(message):
    """把 frida 的 message 转成一行可读文本。

    frida 的消息分两类：脚本里 console.log 出来的走 payload（type=send），
    以及脚本自身抛错走 type=error。两类都要显示，否则脚本出错时界面一片空白。
    """
    if not isinstance(message, dict):
        return str(message)

    kind = message.get("type")
    if kind == "send":
        payload = message.get("payload")
        if isinstance(payload, dict):
            return json.dumps(payload, ensure_ascii=False)
        return str(payload)
    if kind == "error":
        detail = message.get("description") or message.get("stack") or "未知错误"
        return "[脚本错误] %s" % detail
    return "[%s] %s" % (kind, message.get("payload", ""))


# 自检脚本：挂几个目标进程必然高频调用的函数，看计数器动不动。
#
# 为什么要有这个：拦截失败时现象和「脚本没生效」一模一样，光看界面分不清是
# 脚本写错了、还是环境根本不让打补丁。自检能一刀切开这两种情况。
#
# 选 ntdll 的这几个而不是 kernel32!Sleep：kernel32 的导出大多是转发桩
# （首字节 48 ff 25 = jmp），在转发桩上挂钩不一定能拦到转发后的调用。
SELF_CHECK_SOURCE = """
var TARGETS = ['RtlAllocateHeap', 'RtlFreeHeap', 'NtWaitForSingleObject',
               'NtQueryPerformanceCounter'];
var counters = {};
var attachFailed = [];

TARGETS.forEach(function (name) {
    try {
        var module = Process.getModuleByName('ntdll.dll');
        var address = module.getExportByName(name);
        counters[name] = 0;
        Interceptor.attach(address, {
            onEnter: function () { counters[name]++; }
        });
    } catch (e) {
        attachFailed.push(name + ': ' + e.message);
    }
});
if (typeof Interceptor.flush === 'function') {
    Interceptor.flush();
}

setTimeout(function () {
    var total = 0;
    var lines = [];
    Object.keys(counters).forEach(function (name) {
        total += counters[name];
        lines.push('    ' + name + ' 触发 ' + counters[name] + ' 次');
    });
    send({kind: 'selfcheck', total: total, lines: lines,
          failed: attachFailed});
}, 1500);
"""


def describe_self_check(result):
    """把自检结果翻译成人话。返回 (是否正常, 说明文本)。"""
    if not isinstance(result, dict):
        return False, "自检没有返回结果"
    failed = result.get("failed") or []
    if failed:
        return False, "有函数挂不上钩：%s" % "；".join(failed)

    total = int(result.get("total") or 0)
    lines = result.get("lines") or []
    detail = chr(10).join(lines)
    if total > 0:
        return True, ("拦截链路正常，1.5 秒内捕获到 %d 次调用：" % total
                      + chr(10) + detail)
    return False, (
        "挂钩成功但一次都没触发，说明补丁没有真正写进目标进程。" + chr(10)
        + "最常见的原因是安全软件的用户态钩子自保护（火绒 HipsDaemon、"
        "360 安全卫士等）会拦截并回滚其它进程对 ntdll/kernel32 的代码修改。" + chr(10)
        + "已验证：此时用 WriteProcessMemory 直接改目标内存，API 返回成功但"
        "内容会被立刻还原，与 frida 无关。" + chr(10)
        + "处理办法：把安全软件的「自我保护 / HIPS 主动防御」临时关掉，"
        "或改用不依赖跨进程改代码的手段。" + chr(10) + detail)


def describe_log(level, text):
    """把 console.log 的 (level, text) 转成一行可读文本。

    level 是 frida 给的等级字符串，常见 info / warning / error / debug。
    只有 error 值得单独标出来 —— 脚本里 console.error 打印的通常是真问题。
    """
    if level == "error":
        return "[脚本错误] %s" % text
    return str(text)


def uses_java_bridge(source):
    """脚本是否用了 Java 桥。

    Java 桥只在 Android（或带 ART 的环境）里存在。往 Windows 本机进程注入
    带 Java.perform 的脚本会直接报 "ReferenceError: 'Java' is not defined"
    —— 这是实测出来的，所以注入前就拦下来给明确提示，
    别让用户对着这句 JS 报错猜半天。
    """
    text = source or ""
    return ("Java.perform" in text or "Java.use" in text
            or "Java.enumerate" in text or "Java.registerClass" in text)


def script_check(source, target_kind="local"):
    """注入前的静态检查。返回 (是否可以注入, 提示/警告列表)。

    只做最基本的检查，不做语法解析 —— 真正的编译交给 frida，它给的报错更准。
    这里拦的是「明显还没填完」「空脚本」「脚本与目标平台不匹配」这几类。

    target_kind: "local" 本机进程，"android" 安卓设备。
    """
    notes = []
    if not (source or "").strip():
        return False, ["脚本内容为空"]

    missing = unfilled_placeholders(source)
    if missing:
        notes.append("还有未替换的占位符：%s" % "、".join(missing))

    if "Java." not in source and "Interceptor" not in source \
            and "Process." not in source and "console.log" not in source:
        notes.append("脚本里没有任何 hook 或输出语句，注入后不会有反馈")

    # frida 17 起 Interceptor.attach 的补丁是延迟提交的（实测：attach 之后读
    # 目标函数首字节，内容没变，flush 之后才出现 e9 开头的跳转）。
    # 不写 flush 时，脚本 load() 完就返回，补丁可能还没落地。
    if "Interceptor.attach" in source and "Interceptor.flush" not in source:
        notes.append("脚本用了 Interceptor.attach 但没有 Interceptor.flush()。"
                     "frida 17 的补丁是延迟提交的，建议 attach 之后紧跟一句 "
                     "Interceptor.flush() 确保补丁立刻生效。")

    # 平台匹配：这是最容易白折腾半天的坑
    if target_kind != "android" and uses_java_bridge(source):
        return False, [
            "该脚本用了 Java.* 桥，只能注入 Android 进程。当前是本机进程，"
            "注入后会报 ReferenceError: 'Java' is not defined。"
            "本机目标请改用 Process / Interceptor 类脚本。"]

    return True, notes
