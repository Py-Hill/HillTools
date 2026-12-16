# -*- coding: utf-8 -*-
"""PE 文件解析层（纯函数，基于 pefile）。

只做数据提取与判定，不碰界面，方便单独测试。
界面层（page_pe.py）调用这里。

判定类的结论（可疑特征、加壳迹象）都写在返回值里、带上依据，
不在界面里二次推断 —— 免得同一套规则散落在两处。
"""

import math
import os
from datetime import datetime, timezone

import pefile

# 节区权限位，IMAGE_SCN_MEM_* 。写成可读的标记而不是显示十六进制，
# 「RWX」这种一眼就能看出问题（可写又可执行是加壳/注入的常见特征）。
SECTION_FLAGS = [
    (0x00000020, "C", "含代码"),
    (0x00000040, "I", "已初始化数据"),
    (0x00000080, "U", "未初始化数据"),
    (0x02000000, "D", "可丢弃"),
    (0x20000000, "X", "可执行"),
    (0x40000000, "R", "可读"),
    (0x80000000, "W", "可写"),
]

# 常见节的预期权限。实际权限与这里不符时值得留意
# （比如 .text 变成 RWX，通常是加壳或运行时自修改代码）。
EXPECTED_SECTION_FLAGS = {
    ".text": "RX",
    ".data": "RW",
    ".rdata": "R",
    ".rsrc": "R",
    ".reloc": "R",
}

# 入口点落在这些节里算正常；落在别处（尤其 .data / 新加的节）要留意
CODE_SECTION_NAMES = (".text", "CODE", ".code")

MACHINE_TYPES = {
    0x014C: "x86 (32 位)",
    0x8664: "x64 (64 位)",
    0x01C0: "ARM",
    0x01C4: "ARMv7 (Thumb)",
    0xAA64: "ARM64 (64 位)",
    0x0200: "IA64",
}

SUBSYSTEMS = {
    1: "native",
    2: "Windows GUI",
    3: "Windows 控制台",
    5: "OS/2 控制台",
    7: "POSIX 控制台",
    9: "Windows CE GUI",
    10: "EFI 应用",
    11: "EFI 引导驱动",
    12: "EFI 运行时驱动",
    14: "Xbox",
    16: "Windows 引导应用",
}

# 常见编译器/链接器版本号（MajorLinkerVersion）的粗判，仅作提示
LINKER_HINTS = {
    6: "Visual C++ 6.0",
    7: "Visual C++ .NET 2002",
    8: "Visual C++ 2003",
    9: "Visual C++ 2005+",
    10: "Visual C++ 2008+",
    11: "Visual C++ 2012+",
    12: "Visual C++ 2013+",
    14: "Visual C++ 2015+",
}

# 高熵阈值：接近 8 说明内容几乎是随机的，常见于加壳后的数据或加密资源
HIGH_ENTROPY = 7.2

RESOURCE_TYPE_NAMES = {
    1: "光标", 2: "位图", 3: "图标", 4: "菜单", 5: "对话框", 6: "字符串表",
    7: "字体目录", 8: "字体", 9: "加速键", 10: "非标准资源", 11: "消息表",
    12: "光标组", 14: "图标组", 16: "版本信息", 17: "清单",
    19: "插件", 20: "对话框包含", 21: "VXD", 22: "动画光标",
    23: "动画图标", 24: "HTML", 240: "DLGINCLUDE",
}


class PeError(ValueError):
    """PE 解析失败。界面直接展示 message。"""


def entropy(data):
    """计算字节熵（0~8）。用来判断节区内容是不是被加密/压缩过。"""
    if not data:
        return 0.0
    counts = [0] * 256
    for byte in data:
        counts[byte] += 1
    total = len(data)
    value = 0.0
    for count in counts:
        if count:
            ratio = count / total
            value -= ratio * math.log(ratio, 2)
    return value


# 早于这个年份的编译时间基本可以断定不是真的：PE 格式 1993 年才随
# Windows NT 出现。见到这种值通常是「确定性构建」写死的哈希
# （微软从 VS2015 起为了可复现构建，会把时间戳填成一个源文件哈希），
# 也可能是作者故意改过。判出来是为了别让界面显示一个误导性的日期。
EARLIEST_SANE_YEAR = 1993


def format_time(stamp):
    """把 PE 里的时间戳转成本地时间字符串。0 表示未写入。"""
    if not stamp:
        return "未写入"
    try:
        moment = datetime.fromtimestamp(stamp, tz=timezone.utc).astimezone()
    except (OverflowError, OSError, ValueError):
        return "无效（0x%X）" % stamp
    text = moment.strftime("%Y-%m-%d %H:%M:%S")
    # 过早或未来的时间都不可信：前者是确定性构建写死的哈希，后者通常是
    # 时间戳被改过（或构建机时钟不对）。实测 explorer.exe 就报了 2043 年。
    if moment.year < EARLIEST_SANE_YEAR or moment.year > datetime.now().year + 1:
        return "%s（不可信：确定性构建或已篡改）" % text
    return text


def section_flags_text(characteristics):
    """权限位转成 R/W/X 这种紧凑标记。"""
    return "".join(letter for bit, letter, _ in SECTION_FLAGS
                   if characteristics & bit)


def load(path):
    """加载并解析 PE，失败抛 PeError。"""
    if not path:
        raise PeError("请先选择文件")
    if not os.path.isfile(path):
        raise PeError("文件不存在：%s" % path)
    try:
        return pefile.PE(path, fast_load=True)
    except pefile.PEFormatError as error:
        raise PeError("不是有效的 PE 文件：%s" % error)
    except OSError as error:
        raise PeError("读取失败：%s" % error)


def _has_relocation(pe):
    """有没有重定位表。

    必须看数据目录里的 IMAGE_DIRECTORY_ENTRY_BASERELOC 或者节区名，
    不能拿 DllCharacteristics 的某个位来猜 —— 那个字段里
    DYNAMIC_BASE(0x40) 是「支持 ASLR」，跟重定位表是两回事。
    """
    try:
        index = pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_BASERELOC"]
        if pe.OPTIONAL_HEADER.DATA_DIRECTORY[index].Size:
            return "有"
    except (IndexError, AttributeError, KeyError):
        pass
    for section in pe.sections:
        name = section.Name.rstrip(b"\x00").decode("utf-8", "replace")
        if name == ".reloc":
            return "有"
    return "无"


def basic_sections(path):
    """概览：文件头 + 可选头 + 校验和 + 是否 .NET。"""
    pe = load(path)
    try:
        return _basic_sections(pe, path)
    finally:
        pe.close()


def _basic_sections(pe, path):
    size = os.path.getsize(path)
    header = pe.FILE_HEADER
    optional = pe.OPTIONAL_HEADER

    machine = MACHINE_TYPES.get(header.Machine, "未知 (0x%04X)" % header.Machine)
    subsystem = SUBSYSTEMS.get(optional.Subsystem, "未知 (%d)" % optional.Subsystem)

    # 实际校验和：pefile 能算，但比较贵，只在文件不大时算 —— 大文件算一遍要好几百毫秒，
    # 而这里只是概览，不值得。
    checksum_note = ""
    if size < 64 * 1024 * 1024:
        try:
            actual = pe.generate_checksum()
            if actual == optional.CheckSum:
                checksum_note = "校验和一致"
            elif optional.CheckSum == 0:
                checksum_note = "头部未填校验和"
            else:
                checksum_note = "校验和不一致（文件可能被改过）"
        except Exception:
            checksum_note = ""
    else:
        checksum_note = "文件过大，跳过校验"

    linker = LINKER_HINTS.get(optional.MajorLinkerVersion, "")
    compiled = format_time(header.TimeDateStamp)

    sections = [
        ("文件格式", "PE32+" if optional.Magic == 0x20B else "PE32"),
        ("目标架构", machine),
        ("子系统", subsystem),
        ("文件大小", "%s（%d 字节）" % (human_size(size), size)),
        ("编译时间", compiled),
        ("链接器版本", "%d.%d%s" % (optional.MajorLinkerVersion,
                                optional.MinorLinkerVersion,
                                "（%s）" % linker if linker else "")),
        ("入口点 RVA", "0x%08X" % optional.AddressOfEntryPoint),
        ("镜像基址", "0x%016X" % optional.ImageBase),
        ("节区对齐", "0x%X" % optional.SectionAlignment),
        ("文件对齐", "0x%X" % optional.FileAlignment),
        ("节区数量", str(header.NumberOfSections)),
        ("校验和", "0x%08X%s" % (optional.CheckSum,
                             "（%s）" % checksum_note if checksum_note else "")),
        ("DLL", "是" if header.Characteristics & 0x2000 else "否"),
        ("重定位表", _has_relocation(pe)),
    ]

    # .NET 程序集：CLR 数据目录非零
    try:
        if optional.DATA_DIRECTORY[14].VirtualAddress:
            sections.append(("托管代码", "是（.NET 程序集）"))
    except (IndexError, AttributeError):
        pass

    return sections


def list_sections(path):
    """节表：每节一行，含熵与权限。"""
    pe = load(path)
    try:
        rows = []
        for section in pe.sections:
            name = section.Name.rstrip(b"\x00").decode("utf-8", "replace")
            data = section.get_data() or b""
            raw = len(data)
            virtual = section.Misc_VirtualSize
            flags = section_flags_text(section.Characteristics)
            # 虚拟大小远大于原始大小：可能是「运行时才填数据」的节（常见于加壳）
            blank = "是" if virtual and raw and virtual > raw * 3 else ""
            rows.append({
                "name": name,
                "virtual_address": section.VirtualAddress,
                "virtual_size": virtual,
                "raw_size": raw,
                "entropy": entropy(data),
                "flags": flags or "-",
                "writable": bool(section.Characteristics & 0x80000000),
                "executable": bool(section.Characteristics & 0x20000000),
                "blank": blank,
            })
        return rows
    finally:
        pe.close()


def list_imports(path):
    """导入表：(DLL 名, [函数名...]) 列表。"""
    pe = load(path)
    try:
        pe.parse_data_directories(directories=[
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]])
        result = []
        for entry in getattr(pe, "DIRECTORY_ENTRY_IMPORT", []) or []:
            names = []
            for item in entry.imports:
                if item.name:
                    names.append(item.name.decode("utf-8", "replace"))
                else:
                    names.append("序号 %d" % item.ordinal)
            result.append((entry.dll.decode("utf-8", "replace")
                           if isinstance(entry.dll, bytes) else str(entry.dll),
                           names))
        return result
    finally:
        pe.close()


def list_exports(path):
    """导出表：[(函数名, 序号, RVA)]，没有导出返回空列表。"""
    pe = load(path)
    try:
        pe.parse_data_directories(directories=[
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_EXPORT"]])
        entry = getattr(pe, "DIRECTORY_ENTRY_EXPORT", None)
        if entry is None:
            return []
        rows = []
        for symbol in entry.symbols:
            name = symbol.name.decode("utf-8", "replace") if symbol.name else ""
            rows.append((name or "（无名）", symbol.ordinal, symbol.address))
        return rows
    finally:
        pe.close()


def _resource_label(entry):
    """资源条目可能是数字 ID 也可能是字符串名，统一成文本。"""
    if entry.id is not None:
        return str(entry.id)
    if entry.name:
        return entry.name.decode("utf-8", "replace")
    return "?"


def _sub_entries(entry):
    """取下一层条目；没有目录时返回空列表而不是 None。"""
    directory = getattr(entry, "directory", None)
    return list(getattr(directory, "entries", []) or []) if directory else []


def list_resources(path):
    """资源目录概览：[(类型名, 名称, 语言 ID, 大小)]。"""
    pe = load(path)
    try:
        pe.parse_data_directories(directories=[
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
        entry = getattr(pe, "DIRECTORY_ENTRY_RESOURCE", None)
        if entry is None:
            return []
        rows = []
        # 资源是三层结构：类型 -> 名称/ID -> 语言
        for type_entry in entry.entries:
            if type_entry.id is not None:
                type_name = RESOURCE_TYPE_NAMES.get(
                    type_entry.id, "类型 %s" % type_entry.id)
            else:
                type_name = _resource_label(type_entry)
            for name_entry in _sub_entries(type_entry):
                label = _resource_label(name_entry)
                for lang_entry in _sub_entries(name_entry):
                    data = getattr(lang_entry, "data", None)
                    size = data.struct.Size if data is not None else 0
                    rows.append((type_name, label, lang_entry.id, size))
        return rows
    finally:
        pe.close()


def version_info(path):
    """版本信息资源里的键值对。取不到返回空列表。"""
    pe = load(path)
    try:
        pe.parse_data_directories(directories=[
            pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
        if not hasattr(pe, "FileInfo"):
            return []
        rows = []
        for file_info in pe.FileInfo:
            for entry in file_info:
                if not hasattr(entry, "StringTable"):
                    continue
                for table in entry.StringTable:
                    for key, value in table.entries.items():
                        rows.append((key.decode("utf-8", "replace"),
                                     value.decode("utf-8", "replace")))
        # 去重并保持出现顺序
        seen = set()
        unique = []
        for key, value in rows:
            if key in seen:
                continue
            seen.add(key)
            unique.append((key, value))
        return unique
    finally:
        pe.close()


def security_flags(path):
    """安全相关：数字签名、ASLR/DEP/CFG、是否 .NET。"""
    pe = load(path)
    try:
        flags = getattr(pe.OPTIONAL_HEADER, "DllCharacteristics", 0)
        has_signature = False
        try:
            index = pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_SECURITY"]
            has_signature = bool(pe.OPTIONAL_HEADER.DATA_DIRECTORY[index].Size)
        except (IndexError, AttributeError, KeyError):
            pass
        signed = "否"
        if has_signature:
            signed = "有签名目录（是否有效需另验）"
        return [
            ("数字签名", signed),
            ("ASLR（随机基址）", "启用" if flags & 0x0040 else "未启用"),
            ("DEP / NX（栈不可执行）", "启用" if flags & 0x0100 else "未启用"),
            ("SEH 覆盖保护", "启用" if flags & 0x0400 else "未启用"),
            ("CFG（控制流保护）", "启用" if flags & 0x4000 else "未启用"),
            ("强制完整性", "启用" if flags & 0x0080 else "未启用"),
            ("高熵虚拟地址", "启用" if flags & 0x0020 else "未启用"),
        ]
    finally:
        pe.close()


def suspicious_findings(path, sections=None, imports=None):
    """可疑特征检查。返回 [(级别, 说明)]，级别是"注意"/"可疑"。

    规则都基于结构事实（权限、熵、入口点位置），不做「是不是病毒」的判断 ——
    那需要特征库，不是这个工具该干的事。
    """
    findings = []
    pe = load(path)
    try:
        optional = pe.OPTIONAL_HEADER
        entry = optional.AddressOfEntryPoint

        if sections is None:
            sections = list_sections(path)

        # 入口点落在哪个节
        entry_section = None
        for section in pe.sections:
            start = section.VirtualAddress
            end = start + max(section.Misc_VirtualSize,
                              section.SizeOfRawData)
            if start <= entry < end:
                entry_section = section.Name.rstrip(b"\x00").decode(
                    "utf-8", "replace")
                break

        if entry_section is None:
            findings.append(("可疑", "入口点 0x%08X 不在任何节区内" % entry))
        elif entry_section not in CODE_SECTION_NAMES:
            findings.append(("注意",
                             "入口点在 %s 节（通常应在 .text）" % entry_section))

        # 可写且可执行的节
        for section in sections:
            if "W" in section["flags"] and "X" in section["flags"]:
                findings.append(("可疑", "节区 %s 同时可写可执行（RWX）"
                                 % section["name"]))

        # 高熵节
        for section in sections:
            if section["entropy"] >= HIGH_ENTROPY and section["raw_size"] > 1024:
                findings.append(("注意", "节区 %s 熵值 %.2f，内容可能被加密或压缩"
                                 % (section["name"], section["entropy"])))

        # 节名异常：非标准节名且可执行
        known = {".text", ".data", ".rdata", ".rsrc", ".reloc", ".bss",
                 ".idata", ".edata", ".tls", ".didat", ".pdata", ".xdata",
                 ".textbss", ".00cfg", "CODE", "DATA", ".debug"}
        for section in sections:
            if section["name"] not in known and section["executable"]:
                findings.append(("注意", "非标准节名 %s 且可执行"
                                 % section["name"]))

        # 导入表为空：加壳程序的常见特征（壳自己解析导入）
        if imports is not None and not imports:
            findings.append(("注意", "没有导入表，可能已被加壳"))

        # 节区名含壳特征
        packed_names = (".upx", "UPX", ".aspack", ".adata", ".themida",
                        ".vmp", ".enigma", ".petite", ".nsp", ".mpress")
        for section in sections:
            for marker in packed_names:
                if marker.lower() in section["name"].lower():
                    findings.append(("可疑", "节区名 %s 像已知壳（%s）"
                                     % (section["name"], marker)))
                    break

        if not findings:
            findings.append(("正常", "未发现结构性异常特征"))
        return findings
    finally:
        pe.close()


def analyze(path):
    """一次算全，界面直接拿这个结果渲染。

    分块返回而不是一个大列表：界面用页签展示，各块独立。
    """
    if not path:
        raise PeError("请先选择文件")
    if not os.path.isfile(path):
        raise PeError("文件不存在：%s" % path)

    sections = list_sections(path)
    imports = list_imports(path)
    return {
        "path": path,
        "name": os.path.basename(path),
        "basic": basic_sections(path),
        "sections": sections,
        "imports": imports,
        "exports": list_exports(path),
        "resources": list_resources(path),
        "version": version_info(path),
        "security": security_flags(path),
        "findings": suspicious_findings(path, sections, imports),
    }


def human_size(size):
    """字节数转可读文本。"""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            if unit == "B":
                return "%d B" % int(value)
            return "%.2f %s" % (value, unit)
        value /= 1024
    return "%.2f GB" % value


def section_rows(sections):
    """把节表转成表格行，界面与测试共用，免得两处各拼一份。"""
    rows = []
    for section in sections:
        rows.append((
            section["name"],
            "0x%08X" % section["virtual_address"],
            "%d / %d" % (section["virtual_size"], section["raw_size"]),
            "%.2f" % section["entropy"],
            section["flags"],
            section["blank"],
        ))
    return rows
