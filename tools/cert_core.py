# -*- coding: utf-8 -*-
"""证书与密钥解析层（纯函数，基于 cryptography）。

只做解析、转换与生成，不碰界面，方便单独测试。
界面层（page_cert.py）调用这里。

所有输入都先「自动识别类型」再分派 —— 用户粘贴一段 PEM 时不会告诉你
那是证书还是私钥，识别出来才好办。
"""

import base64
import ipaddress
import re
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import (
    ec,
    ed25519,
    ed448,
    padding,
    rsa,
)
from cryptography.x509.oid import ExtensionOID, NameOID

# 各种 PEM 的 -----BEGIN XXX----- 标记
PEM_MARKERS = {
    "CERTIFICATE": "证书",
    "X509 CERTIFICATE": "证书",
    "TRUSTED CERTIFICATE": "受信证书",
    "CERTIFICATE REQUEST": "证书签名请求 (CSR)",
    "NEW CERTIFICATE REQUEST": "证书签名请求 (CSR)",
    "PRIVATE KEY": "私钥（PKCS#8，未加密或已解密）",
    "ENCRYPTED PRIVATE KEY": "私钥（PKCS#8，带密码）",
    "RSA PRIVATE KEY": "RSA 私钥（PKCS#1）",
    "EC PRIVATE KEY": "EC 私钥（SEC1）",
    "DSA PRIVATE KEY": "DSA 私钥",
    "OPENSSH PRIVATE KEY": "OpenSSH 私钥",
    "PUBLIC KEY": "公钥（SPKI）",
    "RSA PUBLIC KEY": "RSA 公钥（PKCS#1）",
    "SSH2 PUBLIC KEY": "SSH 公钥",
    "PKCS7": "PKCS#7 容器",
    "CMS": "CMS 容器",
}

# 密钥用途扩展的 OID 名称，展示时用可读名
# 键是 cryptography 的 oid._name（驼峰式，不是 Python 类名）
EXTENSION_NAMES = {
    "basicConstraints": "基本约束",
    "keyUsage": "密钥用法",
    "extendedKeyUsage": "扩展密钥用法",
    "subjectAltName": "主体备用名 (SAN)",
    "subjectKeyIdentifier": "主体密钥标识",
    "authorityKeyIdentifier": "颁发者密钥标识",
    "authorityInfoAccess": "颁发机构信息访问",
    "cRLDistributionPoints": "CRL 分发点",
    "certificatePolicies": "证书策略",
    "nameConstraints": "名称约束",
    "oCSPNoCheck": "OCSP 免检",
    "signedCertificateTimestampList": "签名证书时间戳",
    "issuerAltName": "颁发者备用名",
    "cRLNumber": "CRL 编号",
    "tlsFeature": "TLS 特性",
    "subjectDirectoryAttributes": "主体目录属性",
}

KEY_USAGE_NAMES = {
    "digital_signature": "数字签名",
    "content_commitment": "内容不可否认",
    "key_encipherment": "密钥加密",
    "data_encipherment": "数据加密",
    "key_agreement": "密钥协商",
    "key_cert_sign": "证书签名",
    "crl_sign": "CRL 签名",
    "encipher_only": "仅加密",
    "decipher_only": "仅解密",
}

EKU_NAMES = {
    "server_auth": "TLS 服务器认证",
    "client_auth": "TLS 客户端认证",
    "code_signing": "代码签名",
    "email_protection": "邮件保护",
    "time_stamping": "时间戳",
    "ocsp_signing": "OCSP 签名",
    "any_extended_key_usage": "任意用途",
}

DAY = 86400.0


class CertError(ValueError):
    """证书/密钥解析失败。界面直接展示 message。"""


# ============================================================
# 输入识别
# ============================================================


def detect_pem_label(text):
    """从 PEM 头里认出这是什么。认不出返回空串。"""
    match = re.search(r"-----BEGIN ([A-Z0-9 ]+)-----", text or "")
    if not match:
        return ""
    return match.group(1).strip()


def looks_like_pem(text):
    return bool(re.search(r"-----BEGIN [A-Z0-9 ]+-----", text or ""))


def looks_like_der(text):
    """DER 是二进制，但常被复制成 Base64。粗判：整段是合法 Base64 且够长。"""
    compact = re.sub(r"\s+", "", text or "")
    if len(compact) < 64 or not re.fullmatch(r"[A-Za-z0-9+/=]+", compact):
        return False
    try:
        raw = base64.b64decode(compact, validate=True)
    except Exception:
        return False
    # DER 的 SEQUENCE 一定以 0x30 开头
    return bool(raw) and raw[0] == 0x30


def to_der_bytes(text):
    """把 PEM 或 Base64 文本转成 DER 字节。"""
    text = (text or "").strip()
    if not text:
        raise CertError("输入为空")
    if looks_like_pem(text):
        block = re.search(
            r"-----BEGIN [A-Z0-9 ]+-----(.+?)-----END [A-Z0-9 ]+-----",
            text, re.S)
        if not block:
            raise CertError("PEM 块不完整（缺少 END 行）")
        body = re.sub(r"\s+", "", block.group(1))
    else:
        body = re.sub(r"\s+", "", text)
    try:
        return base64.b64decode(body, validate=True)
    except Exception as error:
        raise CertError("无法按 Base64 解码：%s" % error)


def detect_kind(text):
    """判断这段文本是什么，返回 (类型, 中文说明)。

    类型取值：certificate / csr / private_key_encrypted / private_key /
    public_key / ssh_public / unknown
    """
    label = detect_pem_label(text)
    if label:
        if "CERTIFICATE REQUEST" in label:
            return "csr", PEM_MARKERS.get(label, "证书签名请求")
        if "CERTIFICATE" in label:
            return "certificate", PEM_MARKERS.get(label, "证书")
        if "ENCRYPTED PRIVATE KEY" in label:
            return "private_key_encrypted", PEM_MARKERS[label]
        if "PRIVATE KEY" in label:
            return "private_key", PEM_MARKERS.get(label, "私钥")
        if "PUBLIC KEY" in label:
            return "public_key", PEM_MARKERS.get(label, "公钥")
        if label.startswith("SSH2"):
            return "ssh_public", PEM_MARKERS[label]
        return "unknown", "PEM 块（%s）" % label

    if looks_like_der(text):
        # 二进制 DER 没法只看文本区分，试一遍解析
        raw = to_der_bytes(text)
        for kind, loader in (("certificate", x509.load_der_x509_csr),
                             ("certificate", x509.load_der_x509_certificate)):
            try:
                loader(raw)
                return ("csr" if loader is x509.load_der_x509_csr
                        else "certificate",
                        "DER 格式" + ("证书签名请求" if loader is x509.load_der_x509_csr
                                   else "证书"))
            except Exception:
                continue
        try:
            serialization.load_der_private_key(raw, password=None)
            return "private_key", "DER 格式私钥"
        except Exception:
            pass
        try:
            serialization.load_der_public_key(raw)
            return "public_key", "DER 格式公钥"
        except Exception:
            pass
        return "unknown", "看似 DER 数据，但无法识别类型"

    # SSH 公钥单行格式：ssh-rsa AAAA...
    if re.match(r"^(ssh-rsa|ssh-ed25519|ecdsa-sha2-\S+)\s+AAAA", text or ""):
        return "ssh_public", "SSH 公钥"
    return "unknown", "无法识别的格式"


# ============================================================
# 时间与格式工具
# ============================================================


def format_moment(moment):
    """datetime 转本地时间字符串。"""
    if moment is None:
        return "—"
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def days_left(not_valid_after):
    """距过期还有多少天，负数表示已过期。"""
    if not_valid_after is None:
        return None
    if not_valid_after.tzinfo is None:
        not_valid_after = not_valid_after.replace(tzinfo=timezone.utc)
    remain = not_valid_after - datetime.now(timezone.utc)
    return remain.total_seconds() / DAY


def format_days(days):
    """剩余天数转成人话。"""
    if days is None:
        return "—"
    if days < 0:
        return "已过期 %d 天" % abs(int(days))
    if days < 1:
        return "%.1f 小时后过期" % (days * 24)
    if days < 60:
        return "还剩 %d 天" % int(days)
    return "还剩约 %.1f 个月" % (days / 30.44)


def name_text(name):
    """把 X509 Name 转成可读的一行。"""
    if name is None:
        return "—"
    parts = []
    for attribute in name:
        short = ATTRIBUTE_NAMES.get(attribute.oid._name,
                                    attribute.oid._name)
        parts.append("%s=%s" % (short, attribute.value))
    return ", ".join(parts)


# 证书主题/颁发者里常见字段的中文名
ATTRIBUTE_NAMES = {
    "commonName": "CN",
    "countryName": "C",
    "stateOrProvinceName": "ST",
    "localityName": "L",
    "organizationName": "O",
    "organizationalUnitName": "OU",
    "emailAddress": "EMAIL",
    "domainComponent": "DC",
}


def public_key_text(public_key):
    """公钥摘要文本：算法 + 位数。"""
    if isinstance(public_key, rsa.RSAPublicKey):
        return "RSA %d 位" % public_key.key_size
    if isinstance(public_key, ec.EllipticCurvePublicKey):
        return "EC %s（%d 位）" % (public_key.curve.name, public_key.key_size)
    if isinstance(public_key, ed25519.Ed25519PublicKey):
        return "Ed25519"
    if isinstance(public_key, ed448.Ed448PublicKey):
        return "Ed448"
    return type(public_key).__name__


def format_serial(number):
    """序列号：十六进制，冒号分组更好读。"""
    text = "%X" % number
    if len(text) % 2:
        text = "0" + text
    return ":".join(text[i:i + 2] for i in range(0, len(text), 2))


def fingerprint(der_bytes, algorithm="sha256"):
    """算指纹，返回 (冒号分组的大写十六进制, 无分隔小写)。"""
    digest = hashes.Hash(hashes.SHA256() if algorithm == "sha256"
                         else hashes.SHA1())
    digest.update(der_bytes)
    raw = digest.finalize()
    upper = ":".join("%02X" % byte for byte in raw)
    return upper, raw.hex()


# ============================================================
# 证书解析
# ============================================================


def load_certificate(text):
    """按 PEM / DER 自动尝试加载证书。"""
    text = (text or "").strip()
    if not text:
        raise CertError("输入为空")
    if looks_like_pem(text):
        try:
            return x509.load_pem_x509_certificate(text.encode("utf-8"))
        except Exception as error:
            raise CertError("PEM 证书解析失败：%s" % error)
    raw = to_der_bytes(text)
    try:
        return x509.load_der_x509_certificate(raw)
    except Exception as error:
        raise CertError("DER 证书解析失败：%s" % error)


def load_csr(text):
    text = (text or "").strip()
    if looks_like_pem(text):
        try:
            return x509.load_pem_x509_csr(text.encode("utf-8"))
        except Exception as error:
            raise CertError("CSR 解析失败：%s" % error)
    try:
        return x509.load_der_x509_csr(to_der_bytes(text))
    except Exception as error:
        raise CertError("CSR 解析失败：%s" % error)


def load_public_key(text):
    text = (text or "").strip()
    try:
        if looks_like_pem(text):
            return serialization.load_pem_public_key(text.encode("utf-8"))
        return serialization.load_der_public_key(to_der_bytes(text))
    except Exception as error:
        raise CertError("公钥解析失败：%s" % error)


def load_private_key(text, password=None):
    """加载私钥。带密码的会抛 CertError 提示需要密码。"""
    text = (text or "").strip()
    raw_password = password.encode("utf-8") if password else None
    try:
        if looks_like_pem(text):
            return serialization.load_pem_private_key(
                text.encode("utf-8"), password=raw_password)
        return serialization.load_der_private_key(
            to_der_bytes(text), password=raw_password)
    except TypeError:
        raise CertError("该私钥已加密，请填写密码")
    except ValueError as error:
        if "password" in str(error).lower() or "decrypt" in str(error).lower():
            raise CertError("密码不正确，或该私钥已加密")
        raise CertError("私钥解析失败：%s" % error)
    except Exception as error:
        raise CertError("私钥解析失败：%s" % error)


def certificate_info(cert):
    """证书详情，返回 (概览列表, 扩展列表, 原始 PEM)。"""
    der = cert.public_bytes(serialization.Encoding.DER)
    fp256, _ = fingerprint(der, "sha256")
    fp1, _ = fingerprint(der, "sha1")

    days = days_left(cert.not_valid_after_utc
                     if hasattr(cert, "not_valid_after_utc")
                     else cert.not_valid_after)
    not_before = (cert.not_valid_before_utc
                  if hasattr(cert, "not_valid_before_utc")
                  else cert.not_valid_before)
    not_after = (cert.not_valid_after_utc
                 if hasattr(cert, "not_valid_after_utc")
                 else cert.not_valid_after)

    basic = [
        ("主体 (Subject)", name_text(cert.subject)),
        ("颁发者 (Issuer)", name_text(cert.issuer)),
        ("生效时间", format_moment(not_before)),
        ("失效时间", format_moment(not_after)),
        ("有效期状态", format_days(days)),
        ("序列号", format_serial(cert.serial_number)),
        ("签名算法", signature_algorithm_text(cert)),
        ("公钥算法", public_key_text(cert.public_key())),
        ("版本", "v%d" % (cert.version.value + 1)),
        ("SHA-256 指纹", fp256),
        ("SHA-1 指纹", fp1),
        ("是否自签名", "是" if is_self_signed(cert) else "否"),
    ]

    return basic, extension_items(cert), cert.public_bytes(
        serialization.Encoding.PEM).decode("utf-8")


def signature_algorithm_text(cert):
    """签名算法。cryptography 不同版本属性名不一样，逐个试。"""
    for attr in ("signature_algorithm_oid",):
        oid = getattr(cert, attr, None)
        if oid is not None:
            return oid._name
    return "—"


def is_self_signed(cert):
    """主体与颁发者相同即视为自签名（真正的签名验证要另算）。"""
    try:
        return cert.subject == cert.issuer
    except Exception:
        return False


def extension_items(cert):
    """证书扩展列表：[(中文名, 值文本)]。"""
    items = []
    for extension in cert.extensions:
        key = extension.oid._name
        title = EXTENSION_NAMES.get(key, key)
        try:
            value = extension_value_text(extension)
        except Exception as error:
            value = "（解析失败：%s）" % error
        items.append((title, value))
    return items


def extension_value_text(extension):
    """把扩展的值渲染成可读文本。逐类型特殊处理，其余走 repr。"""
    value = extension.value

    if isinstance(value, x509.BasicConstraints):
        text = "是 CA 证书" if value.ca else "不是 CA 证书"
        if value.path_length is not None:
            text += "，路径长度限制 %d" % value.path_length
        return text

    if isinstance(value, x509.KeyUsage):
        used = [KEY_USAGE_NAMES.get(name, name)
                for name in ("digital_signature", "content_commitment",
                             "key_encipherment", "data_encipherment",
                             "key_agreement", "key_cert_sign", "crl_sign")
                if getattr(value, name, False)]
        return "、".join(used) if used else "（未指定）"

    if isinstance(value, x509.ExtendedKeyUsage):
        names = []
        for oid in value:
            names.append(EKU_NAMES.get(oid._name, oid._name))
        return "、".join(names)

    if isinstance(value, x509.SubjectAlternativeName):
        parts = []
        for general in value:
            if isinstance(general, x509.DNSName):
                parts.append("DNS: %s" % general.value)
            elif isinstance(general, x509.IPAddress):
                parts.append("IP: %s" % general.value)
            elif isinstance(general, x509.RFC822Name):
                parts.append("邮箱: %s" % general.value)
            elif isinstance(general, x509.UniformResourceIdentifier):
                parts.append("URI: %s" % general.value)
            else:
                parts.append(str(general.value))
        return "\n".join(parts) if parts else "（空）"

    if isinstance(value, x509.SubjectKeyIdentifier):
        return ":".join("%02X" % b for b in value.digest)

    if isinstance(value, x509.AuthorityKeyIdentifier):
        if value.key_identifier:
            return "keyid=" + ":".join("%02X" % b for b in value.key_identifier)
        return "（无 keyid）"

    if isinstance(value, x509.CRLDistributionPoints):
        return "\n".join(point.full_name[0].value
                         for point in value if point.full_name)

    if isinstance(value, x509.AuthorityInformationAccess):
        parts = []
        for desc in value:
            kind = "OCSP" if desc.access_method == \
                x509.AuthorityInformationAccessOID.OCSP else "CA 证书"
            parts.append("%s: %s" % (kind, desc.access_location.value))
        return "\n".join(parts)

    if isinstance(value, x509.CertificatePolicies):
        return "\n".join(policy.policy_identifier._name or
                         str(policy.policy_identifier.dotted_string)
                         for policy in value)

    return str(value)


# ============================================================
# CSR 解析
# ============================================================


def csr_info(csr):
    """CSR 详情：概览 + 扩展 + PEM 文本 + 待签名信息。"""
    basic = [
        ("主体 (Subject)", name_text(csr.subject)),
        ("签名算法", csr.signature_algorithm_oid._name),
        ("公钥算法", public_key_text(csr.public_key())),
        ("签名有效", "是" if csr.is_signature_valid else "否"),
    ]
    items = []
    for extension in csr.extensions:
        key = extension.oid._name
        title = EXTENSION_NAMES.get(key, key)
        try:
            value = extension_value_text(extension)
        except Exception as error:
            value = "（解析失败：%s）" % error
        items.append((title, value))
    return basic, items, csr.public_bytes(
        serialization.Encoding.PEM).decode("utf-8")


# ============================================================
# 密钥解析
# ============================================================


def private_key_info(key):
    """私钥详情。"""
    basic = [("算法", public_key_text(key.public_key()))]
    if isinstance(key, rsa.RSAPrivateKey):
        basic += [
            ("模数位数", "%d 位" % key.key_size),
            ("公开指数 e", str(key.private_numbers().public_numbers.e)),
        ]
    elif isinstance(key, ec.EllipticCurvePrivateKey):
        basic.append(("曲线", key.curve.name))
    basic.append(("可导出 PEM", "是" if can_export(key) else "否"))
    return basic


def can_export(key):
    """能否转成 PKCS#8 PEM 导出。

    cryptography 支持的几种私钥都能导出，这里保留这个判断是为了
    万一将来出现不支持的类型时有地方兜住，而不是到处写 try。
    """
    return isinstance(key, (rsa.RSAPrivateKey, ec.EllipticCurvePrivateKey,
                            ed25519.Ed25519PrivateKey,
                            ed448.Ed448PrivateKey))


def public_key_info(key):
    """公钥详情。"""
    return [
        ("算法", public_key_text(key)),
        ("可导出 SSH 格式", "是" if isinstance(
            key, (rsa.RSAPublicKey, ec.EllipticCurvePublicKey,
                  ed25519.Ed25519PublicKey)) else "否"),
    ]


def export_public_pem(public_key):
    return public_key.public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo).decode("utf-8")


def export_private_pem(private_key, password=None, encrypted=False):
    """导出私钥 PEM。encrypted=True 时用密码加密（PKCS#8 + AES-256）。"""
    if encrypted:
        if not password:
            raise CertError("加密导出需要填写密码")
        encryption = serialization.BestAvailableEncryption(
            password.encode("utf-8"))
    else:
        encryption = serialization.NoEncryption()
    return private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        encryption).decode("utf-8")


def key_matches_cert(private_key, cert):
    """私钥与证书是否配对：比对公钥的 DER 是否一致。"""
    try:
        cert_key = cert.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo)
        priv_key = private_key.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo)
    except Exception as error:
        raise CertError("比对失败：%s" % error)
    return cert_key == priv_key


# ============================================================
# 格式互转
# ============================================================


def pem_to_der_text(text):
    """PEM 转 DER（用 Base64 文本表示，方便复制）。"""
    raw = to_der_bytes(text)
    body = base64.b64encode(raw).decode("ascii")
    return "\n".join(body[i:i + 64] for i in range(0, len(body), 64))


def der_text_to_pem(text, label="CERTIFICATE"):
    """Base64 的 DER 转回 PEM。"""
    raw = to_der_bytes(text)
    body = base64.b64encode(raw).decode("ascii")
    lines = [body[i:i + 64] for i in range(0, len(body), 64)]
    return "-----BEGIN %s-----\n%s\n-----END %s-----\n" % (
        label, "\n".join(lines), label)


def to_ssh_public(public_key, comment=""):
    """公钥转 OpenSSH 单行格式。"""
    try:
        body = public_key.public_bytes(
            serialization.Encoding.OpenSSH,
            serialization.PublicFormat.OpenSSH).decode("ascii")
    except Exception as error:
        raise CertError("该公钥不支持导出 SSH 格式：%s" % error)
    return (body + " " + comment).strip()


# ============================================================
# 生成
# ============================================================


def generate_private_key(algorithm="rsa", bits=2048, curve="secp256r1"):
    """生成密钥对。"""
    if algorithm == "rsa":
        if bits < 1024:
            raise CertError("RSA 位数不能小于 1024")
        return rsa.generate_private_key(public_exponent=65537, key_size=bits)
    if algorithm == "ec":
        curves = {
            "secp256r1": ec.SECP256R1(), "secp384r1": ec.SECP384R1(),
            "secp521r1": ec.SECP521R1(), "secp256k1": ec.SECP256K1(),
        }
        if curve not in curves:
            raise CertError("不支持的曲线：%s" % curve)
        return ec.generate_private_key(curves[curve])
    if algorithm == "ed25519":
        return ed25519.Ed25519PrivateKey.generate()
    if algorithm == "ed448":
        return ed448.Ed448PrivateKey.generate()
    raise CertError("不支持的算法：%s" % algorithm)


def signing_hash(key):
    """按密钥类型选签名哈希。

    Ed25519 / Ed448 是「纯」签名算法，内部自带哈希，传 hashes.SHA256()
    会直接抛 ValueError（cryptography 的硬性要求），必须传 None。
    """
    if isinstance(key, (ed25519.Ed25519PrivateKey, ed448.Ed448PrivateKey)):
        return None
    return hashes.SHA256()


def parse_subject(text):
    """把 "CN=example.com,O=Acme,C=CN" 解析成 x509.Name。"""
    attributes = []
    order = [NameOID.COMMON_NAME, NameOID.ORGANIZATION_NAME,
             NameOID.ORGANIZATIONAL_UNIT_NAME, NameOID.COUNTRY_NAME,
             NameOID.STATE_OR_PROVINCE_NAME, NameOID.LOCALITY_NAME,
             NameOID.EMAIL_ADDRESS]
    oid_map = {
        "CN": NameOID.COMMON_NAME, "O": NameOID.ORGANIZATION_NAME,
        "OU": NameOID.ORGANIZATIONAL_UNIT_NAME, "C": NameOID.COUNTRY_NAME,
        "ST": NameOID.STATE_OR_PROVINCE_NAME, "L": NameOID.LOCALITY_NAME,
        "EMAIL": NameOID.EMAIL_ADDRESS,
    }
    found = {}
    for chunk in (text or "").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "=" not in chunk:
            raise CertError("主体格式应为 CN=xxx,O=yyy，这段没有等号：%s" % chunk)
        key, _, value = chunk.partition("=")
        key = key.strip().upper()
        if key not in oid_map:
            raise CertError("不认识的字段 %s（可用：%s）"
                            % (key, "、".join(oid_map)))
        found[oid_map[key]] = value.strip()
    if not found:
        raise CertError("请至少填一个字段，例如 CN=example.com")

    for oid in order:
        if oid in found:
            value = found[oid]
            # 国家代码必须两位
            if oid == NameOID.COUNTRY_NAME and len(value) != 2:
                raise CertError("C（国家代码）必须是两位，例如 C=CN")
            attributes.append(x509.NameAttribute(oid, value))
    return x509.Name(attributes)


def split_names(text):
    """域名列表转 SAN：自动区分 IP 与 DNS。"""
    names = []
    for chunk in re.split(r"[,\s;]+", text or ""):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            names.append(x509.IPAddress(ipaddress.ip_address(chunk)))
        except ValueError:
            names.append(x509.DNSName(chunk))
    return names


def make_certificate(subject_text, days=365, san_text="", key=None,
                     algorithm="rsa", bits=2048, curve="secp256r1",
                     is_ca=False, issuer_text="", issuer_key=None):
    """生成证书。

    不给 issuer_key 就是自签名；给了就用它签（做中间 CA 签发）。
    """
    if key is None:
        key = generate_private_key(algorithm, bits, curve)
    subject = parse_subject(subject_text)
    if days < 1:
        raise CertError("有效期至少 1 天")

    issuer = parse_subject(issuer_text) if issuer_text else subject
    signing_key = issuer_key if issuer_key is not None else key

    now = datetime.now(timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=is_ca, path_length=None),
                       critical=True)
    )

    if is_ca:
        builder = builder.add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False,
                key_encipherment=False, data_encipherment=False,
                key_agreement=False, key_cert_sign=True, crl_sign=True,
                encipher_only=False, decipher_only=False),
            critical=True)
    else:
        builder = builder.add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False,
                key_encipherment=isinstance(key, rsa.RSAPrivateKey),
                data_encipherment=False, key_agreement=False,
                key_cert_sign=False, crl_sign=False,
                encipher_only=False, decipher_only=False),
            critical=True)
        builder = builder.add_extension(
            x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.SERVER_AUTH,
                                   x509.ExtendedKeyUsageOID.CLIENT_AUTH]),
            critical=False)

    san = split_names(san_text)
    if san:
        builder = builder.add_extension(
            x509.SubjectAlternativeName(san), critical=False)

    builder = builder.add_extension(
        x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
        critical=False)
    builder = builder.add_extension(
        x509.AuthorityKeyIdentifier.from_issuer_public_key(
            signing_key.public_key()),
        critical=False)

    return builder.sign(signing_key, signing_hash(signing_key))


def make_csr(subject_text, san_text="", key=None, algorithm="rsa",
             bits=2048, curve="secp256r1"):
    """生成证书签名请求。"""
    if key is None:
        key = generate_private_key(algorithm, bits, curve)
    builder = (
        x509.CertificateSigningRequestBuilder()
        .subject_name(parse_subject(subject_text))
    )
    san = split_names(san_text)
    if san:
        builder = builder.add_extension(
            x509.SubjectAlternativeName(san), critical=False)
    return builder.sign(key, signing_hash(key)), key


# ============================================================
# 链校验
# ============================================================


def verify_signature(issuer_cert, subject_cert):
    """校验 subject_cert 的签名是不是 issuer_cert 签的。

    三类密钥的 verify() 参数顺序与类型都不同，必须分开调。
    照着一套写法套用到所有类型上，会得到两种很费解的报错：
      · RSA 顺序写错 -> "Cannot convert PKCS1v15 to a buffer"
        （填充被当成第二参数据了）
      · EC 传裸哈希   -> "Unsupported elliptic curve signature algorithm"
        （它要的是 ECDSA(哈希) 包装对象）
    实际签名（用 inspect.signature 查过）：
      RSA     verify(signature, data, padding, algorithm)
      ECDSA   verify(signature, data, signature_algorithm)
      Ed25519 verify(signature, data)
    """
    public_key = issuer_cert.public_key()
    data = subject_cert.tbs_certificate_bytes
    signature = subject_cert.signature

    if isinstance(public_key, (ed25519.Ed25519PublicKey, ed448.Ed448PublicKey)):
        public_key.verify(signature, data)
        return

    if isinstance(public_key, ec.EllipticCurvePublicKey):
        public_key.verify(signature, data,
                          ec.ECDSA(subject_cert.signature_hash_algorithm))
        return

    if isinstance(public_key, rsa.RSAPublicKey):
        public_key.verify(signature, data, padding.PKCS1v15(),
                          subject_cert.signature_hash_algorithm)
        return

    # DSA 之类走通用写法
    public_key.verify(signature, data, subject_cert.signature_hash_algorithm)


def verify_chain(leaf_text, issuer_texts):
    """用一组颁发者证书去校验叶子证书的签名。

    返回 [(层级, 结果说明)]。只做签名校验，不做完整的链构建与吊销检查 ——
    那需要 AIA 抓取和 CRL/OCSP 查询，超出本地工具的范围。
    """
    leaf = load_certificate(leaf_text)
    issuers = [load_certificate(text) for text in issuer_texts if text.strip()]
    results = []

    if not issuers:
        results.append(("提示", "没有提供颁发者证书，只能读出主体与颁发者名字"))
        results.append(("叶子", "主体：%s" % name_text(leaf.subject)))
        results.append(("叶子", "颁发者：%s" % name_text(leaf.issuer)))
        return results

    current = leaf
    remaining = list(issuers)
    depth = 1
    while True:
        # 先按名字挑出可能的颁发者
        candidates = [cert for cert in remaining
                      if cert.subject == current.issuer]
        if not candidates:
            results.append(("第 %d 层" % depth,
                            "✗ 在提供的证书里找不到颁发者 %s"
                            % name_text(current.issuer)))
            break
        issuer = candidates[0]
        remaining.remove(issuer)
        try:
            verify_signature(issuer, current)
            results.append(("第 %d 层" % depth,
                            "✓ %s 由 %s 签发，签名验证通过"
                            % (name_text(current.subject),
                               name_text(issuer.subject))))
        except Exception as error:
            results.append(("第 %d 层" % depth,
                            "✗ %s 的签名验证失败：%s"
                            % (name_text(current.subject), error)))

        if issuer.subject == issuer.issuer:
            results.append(("根", "✓ 到达自签名根证书：%s"
                            % name_text(issuer.subject)))
            break
        current = issuer
        depth += 1
        if depth > 16:
            results.append(("提示", "链太深，已停止（可能有环）"))
            break

    if remaining:
        results.append(("提示", "还有 %d 张证书没参与校验" % len(remaining)))
    return results


def describe(text):
    """总入口：认出输入是什么并给出对应详情。

    返回 {"kind", "kind_text", "basic", "extra", "pem", "error"}
    """
    text = (text or "").strip()
    if not text:
        raise CertError("输入为空")
    kind, kind_text = detect_kind(text)

    if kind == "certificate":
        cert = load_certificate(text)
        basic, extra, pem = certificate_info(cert)
        return {"kind": kind, "kind_text": kind_text, "basic": basic,
                "extra": extra, "pem": pem, "error": ""}

    if kind == "csr":
        csr = load_csr(text)
        basic, extra, pem = csr_info(csr)
        return {"kind": kind, "kind_text": kind_text, "basic": basic,
                "extra": extra, "pem": pem, "error": ""}

    if kind == "public_key":
        key = load_public_key(text)
        return {"kind": kind, "kind_text": kind_text,
                "basic": public_key_info(key), "extra": [],
                "pem": export_public_pem(key), "error": ""}

    if kind == "private_key":
        key = load_private_key(text)
        return {"kind": kind, "kind_text": kind_text,
                "basic": private_key_info(key), "extra": [],
                "pem": export_private_pem(key), "error": ""}

    if kind == "private_key_encrypted":
        return {"kind": kind, "kind_text": kind_text,
                "basic": [("说明", "该私钥已加密，请填密码后点「解密查看」")],
                "extra": [], "pem": text, "error": ""}

    if kind == "ssh_public":
        return {"kind": kind, "kind_text": kind_text,
                "basic": ssh_public_info(text), "extra": [],
                "pem": "", "error": ""}

    raise CertError("无法识别的格式。支持：X509 证书（PEM/DER）、CSR、"
                    "私钥（PKCS#8/PKCS#1/SEC1）、公钥（SPKI）、SSH 公钥。")


def ssh_public_info(text):
    """SSH 单行公钥的信息。只解出算法与 Base64 长度，不做完整解析。"""
    parts = text.split()
    items = [("类型", parts[0] if parts else "—")]
    if len(parts) > 1:
        try:
            raw = base64.b64decode(parts[1])
            items.append(("密钥数据长度", "%d 字节" % len(raw)))
        except Exception:
            items.append(("密钥数据长度", "无法解码"))
    if len(parts) > 2:
        items.append(("备注", " ".join(parts[2:])))
    return items
