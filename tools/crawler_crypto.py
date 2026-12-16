# -*- coding: utf-8 -*-
"""加解密算法层，对齐 spidertools 的「加解密」工具。

覆盖：
  分组密码 AES / DES / TripleDES / Blowfish / RC2 / SM4
  流密码   RC4 / RC4Drop / ChaCha20 / Rabbit
  编码     Base64 / Base64 URL Safe / URL Encode / Hex / Latin1 / Utf8 / Utf16
  哈希     MD5 / SHA1 / SHA224 / SHA256 / SHA384 / SHA512 / SHA3 / SM3 / HMAC
  模式     CBC / ECB / CFB / OFB / CTR
  填充     Pkcs7 / Iso97971 / AnsiX923 / Iso10126 / ZeroPadding / NoPadding
"""

import base64
import hashlib
import hmac as hmac_lib
import struct
from urllib.parse import quote, unquote

# ---------------- 算法分类 ----------------
BLOCK_CIPHERS = ["AES", "DES", "TripleDES", "Blowfish", "RC2", "SM4"]
STREAM_CIPHERS = ["RC4", "RC4Drop", "ChaCha20", "Rabbit"]
HASH_ALGOS = ["MD5", "SHA1", "SHA224", "SHA256", "SHA384", "SHA512",
              "SHA3-256", "SHA3-512", "SM3"]
HMAC_ALGOS = ["HmacMD5", "HmacSHA1", "HmacSHA256", "HmacSHA512"]
ENCODINGS = ["Base64", "Base64 URL Safe", "URL Encode", "Hex",
             "Latin1", "Utf8", "Utf16", "Utf16LE"]
MODES = ["CBC", "ECB", "CFB", "OFB", "CTR"]
PADDINGS = ["Pkcs7", "Iso97971", "AnsiX923", "Iso10126", "ZeroPadding", "NoPadding"]

ALL_ALGOS = BLOCK_CIPHERS + STREAM_CIPHERS + HASH_ALGOS + HMAC_ALGOS + ENCODINGS

# 各算法的密钥/IV 长度（字节）
KEY_LENGTHS = {
    "AES": [16, 24, 32],
    "DES": [8],
    "TripleDES": [16, 24],
    "Blowfish": list(range(4, 57)),
    "RC2": list(range(1, 129)),
    "SM4": [16],
}
IV_LENGTHS = {
    "AES": 16, "DES": 8, "TripleDES": 8, "Blowfish": 8, "RC2": 8, "SM4": 16,
    "Rabbit": 8,       # RFC 4503 规定 IV 为 64 位
    "ChaCha20": 12,    # 8 或 12 都接受，默认 12
}
DEFAULT_KEY_LENGTH = {"AES": 16, "SM4": 16, "DES": 8, "TripleDES": 24,
                      "Blowfish": 16, "RC2": 16}


class CryptoError(Exception):
    """加密/解密过程中的可预期错误，界面直接展示 message。"""


# ============================================================
# 编解码
# ============================================================


def encode_value(text, encoding):
    """明文 -> 字节。"""
    if encoding == "Utf8":
        return text.encode("utf-8")
    if encoding == "Latin1":
        return text.encode("latin-1", errors="replace")
    if encoding == "Hex":
        cleaned = "".join((text or "").split())
        if any(ch not in "0123456789abcdefABCDEF" for ch in cleaned):
            raise CryptoError("Hex 只能包含 0-9 和 a-f，且长度为偶数")
        if len(cleaned) % 2:
            raise CryptoError("Hex 长度必须是偶数")
        try:
            return bytes.fromhex(cleaned)
        except ValueError:
            raise CryptoError("Hex 只能包含 0-9 和 a-f，且长度为偶数")
    if encoding == "Base64":
        return base64.b64decode(pad_base64(text))
    if encoding == "Base64 URL Safe":
        return base64.urlsafe_b64decode(pad_base64(text))
    if encoding == "URL Encode":
        return unquote(text).encode("utf-8")
    if encoding == "Utf16":
        return text.encode("utf-16-be")
    if encoding == "Utf16LE":
        return text.encode("utf-16-le")
    raise CryptoError(f"不支持的输入格式：{encoding}")


def decode_value(raw, encoding):
    """字节 -> 展示文本。"""
    if encoding == "Utf8":
        return raw.decode("utf-8", errors="replace")
    if encoding == "Latin1":
        return raw.decode("latin-1", errors="replace")
    if encoding == "Hex":
        return raw.hex()
    if encoding == "Base64":
        return base64.b64encode(raw).decode()
    if encoding == "Base64 URL Safe":
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")
    if encoding == "URL Encode":
        return quote(raw, safe="")
    if encoding == "Utf16":
        return raw.decode("utf-16-be", errors="replace")
    if encoding == "Utf16LE":
        return raw.decode("utf-16-le", errors="replace")
    raise CryptoError(f"不支持的输出格式：{encoding}")


def pad_base64(text):
    text = "".join((text or "").split())
    padding = len(text) % 4
    return text + "=" * (4 - padding) if padding else text


def parse_key(text, algo, key_format="Utf8"):
    """把用户输入的 key 转成字节，必要时按算法补齐/校验长度。"""
    raw = encode_value(text or "", key_format)
    if algo in ("RC4", "RC4Drop", "ChaCha20", "Rabbit"):
        if not raw:
            raise CryptoError("请输入秘钥")
        return raw
    if algo not in KEY_LENGTHS:
        return raw
    allowed = KEY_LENGTHS[algo]
    if len(raw) not in allowed:
        if algo == "RC4":
            return raw
        # AES / SM4 / DES 这类长度敏感的直接报错，避免静默出错
        if algo in ("AES", "SM4", "DES", "TripleDES"):
            expect = " 或 ".join(str(n) for n in allowed)
            raise CryptoError(
                f"{algo} 的 Key 长度必须是 {expect} 字节，当前为 {len(raw)} 字节。"
                f"提示：{DEFAULT_KEY_LENGTH.get(algo, allowed[0])} 字节对应常见写法。"
            )
        return raw[:allowed[-1]].ljust(allowed[0], b"\x00")
    return raw


def parse_iv(text, algo, iv_format="Utf8", mode="CBC"):
    """IV 只在使用非 ECB 模式时需要。留空且非 ECB 时用全 0。

    流密码里 RC4/RC4Drop 不使用 IV，ChaCha20 长度可为 8 或 12，
    Rabbit 固定 8 字节，其余分组密码各有一档固定长度。

    注意 ECB 判断必须放在流密码之后：ECB 只对分组密码有意义，
    而界面上从 AES 切到 ChaCha20/Rabbit 时模式下拉框是禁用的、
    文本仍停在 "ECB"。若先判 ECB 就直接返回 None，
    ChaCha20 会报「Nonce 长度不对」这种误导性错误，
    Rabbit 更糟 —— IV 被静默丢弃，产出的是错误密文。
    """
    if algo in ("RC4", "RC4Drop"):
        return None
    if mode == "ECB" and algo in BLOCK_CIPHERS:
        return None
    default_len = IV_LENGTHS.get(algo, 16)
    if not (text or "").strip():
        return b"\x00" * default_len
    raw = encode_value(text, iv_format)
    if algo == "ChaCha20":
        if len(raw) not in (8, 12):
            raise CryptoError(
                f"ChaCha20 的 Nonce 必须是 8 或 12 字节，当前 {len(raw)} 字节"
            )
        return raw
    if len(raw) != default_len:
        raise CryptoError(
            f"{algo} 的 IV 必须是 {default_len} 字节，当前为 {len(raw)} 字节"
        )
    return raw


# ============================================================
# 填充
# ============================================================


def pad_data(data, block_size, padding, mode="CBC"):
    """填充。

    CFB / OFB / CTR 本质是流式模式，允许任意长度输入，
    这时不做块对齐校验，也不补任何字节。
    """
    if mode in ("CFB", "OFB", "CTR"):
        return data
    if padding == "NoPadding":
        if len(data) % block_size:
            raise CryptoError(
                f"NoPadding 要求输入长度为 {block_size} 字节的整数倍，"
                f"当前为 {len(data)} 字节"
            )
        return data
    if padding == "ZeroPadding":
        if len(data) % block_size == 0:
            return data
        return data + b"\x00" * (block_size - len(data) % block_size)
    if padding == "Pkcs7":
        value = block_size - len(data) % block_size
        return data + bytes([value]) * value
    if padding == "AnsiX923":
        value = block_size - len(data) % block_size
        return data + b"\x00" * (value - 1) + bytes([value])
    if padding == "Iso97971":
        data = data + b"\x80"
        if len(data) % block_size == 0:
            return data
        return data + b"\x00" * (block_size - len(data) % block_size)
    if padding == "Iso10126":
        value = block_size - len(data) % block_size
        # CryptoJS 的 Iso10126 用随机字节填充，这里用固定序列保证结果可复现
        filler = bytes((index * 7 + 13) % 256 for index in range(value - 1))
        return data + filler + bytes([value])
    raise CryptoError(f"不支持的填充方式：{padding}")


def unpad_data(data, block_size, padding, mode="CBC"):
    if mode in ("CFB", "OFB", "CTR"):
        return data
    if padding == "NoPadding" or not data:
        return data
    if padding == "ZeroPadding":
        return data.rstrip(b"\x00")
    if padding == "Pkcs7":
        value = data[-1]
        if value == 0 or value > block_size or value > len(data):
            raise CryptoError("Pkcs7 去填充失败：数据可能损坏或密钥不正确")
        return data[:-value]
    if padding == "AnsiX923":
        value = data[-1]
        if value == 0 or value > block_size or value > len(data):
            raise CryptoError("AnsiX923 去填充失败")
        return data[:-value]
    if padding == "Iso97971":
        stripped = data.rstrip(b"\x00")
        if stripped.endswith(b"\x80"):
            return stripped[:-1]
        raise CryptoError("Iso97971 去填充失败")
    if padding == "Iso10126":
        value = data[-1]
        if value == 0 or value > block_size or value > len(data):
            raise CryptoError("Iso10126 去填充失败")
        return data[:-value]
    raise CryptoError(f"不支持的填充方式：{padding}")


# ============================================================
# 分组密码
# ============================================================


def get_pycryptodome_cipher(algo, mode):
    from Crypto.Cipher import AES, ARC2, ARC4, Blowfish, ChaCha20, DES, DES3

    if algo == "AES":
        return AES
    if algo == "DES":
        return DES
    if algo == "TripleDES":
        return DES3
    if algo == "Blowfish":
        return Blowfish
    if algo == "RC2":
        return ARC2
    if algo == "RC4":
        return ARC4
    if algo == "ChaCha20":
        return ChaCha20
    return None


def explain_cipher_error(algo, error):
    """把底层报错翻成人话。"""
    return str(error)


def des3_degenerate_fallback(algo, key, kwargs, data, encrypt):
    """TripleDES 相邻两段密钥相同时，pycryptodome 会以安全理由拒绝。

    CryptoJS 允许这种写法，所以这里按 EDE 结构手工化简：
        C = E_K3( D_K2( E_K1(P) ) )
      K1 == K2  → C = E_K3(P)   退化为用 K3 的单重 DES
      K2 == K3  → C = E_K1(P)   退化为用 K1 的单重 DES
    其它情况返回 None，交回上层报错。
    """
    if algo != "TripleDES":
        return None
    if len(key) == 24:
        first, middle, third = key[0:8], key[8:16], key[16:24]
    elif len(key) == 16:
        first, middle, third = key[0:8], key[8:16], key[0:8]
    else:
        return None

    from Crypto.Cipher import DES

    single = None
    if first == middle and middle == third:
        single = first
    elif first == middle:
        single = third
    elif middle == third:
        single = first
    if single is None:
        return None

    try:
        cipher = DES.new(single, **kwargs)
        return cipher.encrypt(data) if encrypt else cipher.decrypt(data)
    except Exception:
        return None


def block_cipher_encrypt(algo, key, iv, mode, padding, plain):
    block_size = block_cipher_block_size(algo)
    data = pad_data(plain, block_size, padding, mode)
    if algo == "SM4":
        return sm4_process(key, iv, mode, data, True)

    cipher_mod = get_pycryptodome_cipher(algo, mode)
    if cipher_mod is None:
        raise CryptoError(f"加密类型不支持：{algo}")
    kwargs = build_mode_kwargs(mode, iv)
    try:
        cipher = cipher_mod.new(key, **kwargs)
        return cipher.encrypt(data)
    except ValueError as error:
        fallback = des3_degenerate_fallback(algo, key, kwargs, data, True)
        if fallback is not None:
            return fallback
        raise CryptoError(f"{algo} 加密失败：{explain_cipher_error(algo, error)}")


def block_cipher_decrypt(algo, key, iv, mode, padding, cipher_text):
    block_size = block_cipher_block_size(algo)
    if padding == "NoPadding" and mode in ("CBC", "ECB") and len(cipher_text) % block_size:
        raise CryptoError(
            f"NoPadding 要求密文长度为 {block_size} 字节的整数倍，"
            f"当前为 {len(cipher_text)} 字节"
        )
    if algo == "SM4":
        raw = sm4_process(key, iv, mode, cipher_text, False)
        return unpad_data(raw, block_size, padding, mode)
    cipher_mod = get_pycryptodome_cipher(algo, mode)
    if cipher_mod is None:
        raise CryptoError(f"类型不支持解密：{algo}")
    kwargs = build_mode_kwargs(mode, iv)
    try:
        cipher = cipher_mod.new(key, **kwargs)
        raw = cipher.decrypt(cipher_text)
    except ValueError as error:
        fallback = des3_degenerate_fallback(algo, key, kwargs, cipher_text, False)
        if fallback is None:
            raise CryptoError(f"{algo} 解密失败：{error}")
        raw = fallback
    return unpad_data(raw, block_size, padding, mode)


def build_mode_kwargs(mode, iv):
    """把界面上的模式名翻译成 pycryptodome 的关键字参数。"""
    from Crypto.Util import Counter

    modes = sm4_mode_constants()
    if mode == "ECB":
        return {"mode": modes["ECB"]}
    if mode not in modes:
        raise CryptoError(f"不支持的模式：{mode}")
    # ECB 以外的模式都要 IV；长度不足时补零，避免底层报参数错误
    iv_bytes = iv or b"\x00" * 16
    if mode == "CTR":
        counter = Counter.new(128, initial_value=int.from_bytes(iv_bytes[:16], "big"))
        return {"mode": modes["CTR"], "counter": counter}
    return {"mode": modes[mode], "iv": iv_bytes}


def sm4_mode_constants():
    """pycryptodome 的 mode 常量按算法模块暴露，这里统一取一份。"""
    from Crypto.Cipher import AES

    return {
        "ECB": AES.MODE_ECB,
        "CBC": AES.MODE_CBC,
        "CFB": AES.MODE_CFB,
        "OFB": AES.MODE_OFB,
        "CTR": AES.MODE_CTR,
    }


def block_cipher_block_size(algo):
    return {"AES": 16, "SM4": 16, "DES": 8, "TripleDES": 8,
            "Blowfish": 8, "RC2": 8}.get(algo, 16)


# ---------------- SM4（走 gmssl） ----------------


def sm4_process(key, iv, mode, data, encrypt):
    """SM4 统一处理入口，逐块调用 gmssl 的无填充原语。

    注意不要用 gmssl 的 crypt_ecb：它按整段输入处理，且默认带 PKCS7
    自动填充（ZERO 模式也会给已对齐的输入补一整块），会破坏分块边界。
    这里直接用它内部的 one_round，填充完全由本模块负责。
    """
    block_cipher, cbc = make_sm4(key, iv, mode, encrypt)
    if len(data) % 16:
        raise CryptoError(
            f"SM4 的数据长度必须是 16 字节的整数倍，当前为 {len(data)} 字节"
        )
    out = bytearray()
    for index in range(0, len(data), 16):
        block = data[index:index + 16]
        if cbc:
            out += cbc.process(block)
        else:
            out += block_cipher(block)
    return bytes(out)


def make_sm4(key, iv, mode, encrypt):
    """返回 (单块处理函数, CBC包装器或None)。"""
    try:
        from gmssl.func import bytes_to_list, list_to_bytes
        from gmssl.sm4 import SM4_DECRYPT, SM4_ENCRYPT, CryptSM4
    except ImportError:
        raise CryptoError(
            "SM4 需要 gmssl 库，当前环境未安装。\n"
            "安装命令：pip install gmssl"
        )
    if len(key) != 16:
        raise CryptoError(f"SM4 的 Key 必须是 16 字节，当前 {len(key)} 字节")
    if mode not in ("ECB", "CBC"):
        raise CryptoError(f"SM4 目前只支持 ECB 与 CBC 模式，当前为 {mode}")

    crypt = CryptSM4()
    crypt.set_key(key, SM4_ENCRYPT if encrypt else SM4_DECRYPT)

    def crypt_block(block):
        return list_to_bytes(crypt.one_round(crypt.sk, bytes_to_list(block)))

    if mode == "CBC":
        if not iv or len(iv) != 16:
            raise CryptoError("SM4 的 CBC 模式需要 16 字节 IV")
        return crypt_block, Sm4CbcWrapper(crypt_block, iv, encrypt)
    return crypt_block, None


class Sm4CbcWrapper:
    """把单块 ECB 原语包装成 CBC 单块接口。"""

    def __init__(self, crypt_block, iv, encrypt):
        self.crypt_block = crypt_block
        self.iv = iv
        self.encrypt = encrypt

    def process(self, block):
        if self.encrypt:
            mixed = bytes(a ^ b for a, b in zip(block, self.iv))
            out = self.crypt_block(mixed)
            self.iv = out
            return out
        out = self.crypt_block(block)
        plain = bytes(a ^ b for a, b in zip(out, self.iv))
        self.iv = block
        return plain


# ---------------- RC4Drop ----------------

RC4_DROP_BYTES = 768  # CryptoJS 的 RC4Drop 默认丢弃前 768 字节


def rc4_keystream(key, length, drop=0):
    """标准 RC4，drop 为丢弃的前导字节数。"""
    state = list(range(256))
    j = 0
    for i in range(256):
        j = (j + state[i] + key[i % len(key)]) & 0xFF
        state[i], state[j] = state[j], state[i]

    out = bytearray()
    i = j = 0
    total = length + drop
    for position in range(total):
        i = (i + 1) & 0xFF
        j = (j + state[i]) & 0xFF
        state[i], state[j] = state[j], state[i]
        byte = state[(state[i] + state[j]) & 0xFF]
        if position >= drop:
            out.append(byte)
    return bytes(out)


def rc4_crypt(key, data, drop=0):
    stream = rc4_keystream(key, len(data), drop)
    return bytes(a ^ b for a, b in zip(data, stream))


# ============================================================
# Rabbit（RFC 4503 实现，pycryptodome 不支持）
# ============================================================

RABBIT_A = [0x4D34D34D, 0xD34D34D3, 0x34D34D34,
            0x4D34D34D, 0xD34D34D3, 0x34D34D34, 0x4D34D34D, 0xD34D34D3]
RABBIT_MASK = 0xFFFFFFFF


def rotl32(value, count):
    value &= RABBIT_MASK
    return ((value << count) | (value >> (32 - count))) & RABBIT_MASK


class Rabbit:
    """RFC 4503 的 Rabbit 流密码。

    密钥/IV 都按小端子密钥切分（K0 = K[15..0] 即最低 16 位），
    输出 128 位一块，块内按 S0 S1 S2 S3 顺序以小端写字节。
    """

    def __init__(self, key, iv=None):
        if len(key) != 16:
            raise CryptoError(f"Rabbit 的 Key 必须是 16 字节，当前 {len(key)} 字节")
        # K0 = K[15..0] 是密钥整数的最低 16 位，即「最后两个字节」的小端值。
        # 所以先把密钥按字节翻转，再顺序读小端 16 位。
        reversed_key = key[::-1]
        self.subkeys = [
            struct.unpack_from("<H", reversed_key, index * 2)[0] for index in range(8)
        ]
        self.state = [0] * 8
        self.counter = [0] * 8
        self.carry = 0
        self.set_key()
        if iv:
            if len(iv) != 8:
                raise CryptoError(f"Rabbit 的 IV 必须是 8 字节，当前 {len(iv)} 字节")
            self.set_iv(iv)

    def set_key(self):
        """RFC 4503 2.3 密钥装载。"""
        k = self.subkeys
        for j in range(8):
            if j % 2 == 0:
                self.state[j] = (k[(j + 1) % 8] << 16) | k[j]
                self.counter[j] = (k[(j + 4) % 8] << 16) | k[(j + 5) % 8]
            else:
                self.state[j] = (k[(j + 5) % 8] << 16) | k[(j + 4) % 8]
                self.counter[j] = (k[j] << 16) | k[(j + 1) % 8]
        self.carry = 0
        for _ in range(4):
            self.next_state()
        for j in range(8):
            self.counter[j] ^= self.state[(j + 4) % 8]

    def set_iv(self, iv):
        """RFC 4503 2.4 IV 装载。

        与密钥同理：v0 = IV[15..0] 是 IV 整数的最低 16 位，
        需要从字节尾部往前取小端 16 位。
        """
        reversed_iv = iv[::-1]
        iv0, iv1, iv2, iv3 = [
            struct.unpack_from("<H", reversed_iv, index * 2)[0] for index in range(4)
        ]
        self.counter[0] ^= (iv1 << 16) | iv0
        self.counter[1] ^= (iv3 << 16) | iv1
        self.counter[2] ^= (iv3 << 16) | iv2
        self.counter[3] ^= (iv2 << 16) | iv0
        self.counter[4] ^= (iv1 << 16) | iv0
        self.counter[5] ^= (iv3 << 16) | iv1
        self.counter[6] ^= (iv3 << 16) | iv2
        self.counter[7] ^= (iv2 << 16) | iv0
        for _ in range(4):
            self.next_state()

    def next_state(self):
        """计数器更新 + 状态变量更新（RFC 4503 2.5 / 2.6）。"""
        for j in range(8):
            total = self.counter[j] + RABBIT_A[j] + self.carry
            self.carry = total >> 32
            self.counter[j] = total & RABBIT_MASK

        g = []
        for j in range(8):
            square = (self.state[j] + self.counter[j]) & RABBIT_MASK
            square = square * square            # 64 位平方，不取模
            low = square & RABBIT_MASK          # LSW
            high = (square >> 32) & RABBIT_MASK  # MSW
            g.append(low ^ high)

        self.state[0] = (g[0] + rotl32(g[7], 16) + rotl32(g[6], 16)) & RABBIT_MASK
        self.state[1] = (g[1] + rotl32(g[0], 8) + g[7]) & RABBIT_MASK
        self.state[2] = (g[2] + rotl32(g[1], 16) + rotl32(g[0], 16)) & RABBIT_MASK
        self.state[3] = (g[3] + rotl32(g[2], 8) + g[1]) & RABBIT_MASK
        self.state[4] = (g[4] + rotl32(g[3], 16) + rotl32(g[2], 16)) & RABBIT_MASK
        self.state[5] = (g[5] + rotl32(g[4], 8) + g[3]) & RABBIT_MASK
        self.state[6] = (g[6] + rotl32(g[5], 16) + rotl32(g[4], 16)) & RABBIT_MASK
        self.state[7] = (g[7] + rotl32(g[6], 8) + g[5]) & RABBIT_MASK

    def keystream_block(self):
        """产出一个 128 位输出块，返回 4 个 32 位字。

        RFC 4503 2.7 的两点约束：
        1) 每一轮必须先做计数器更新与 next-state（2.5 + 2.6），再抽取 S；
        2) S[15..0] 是最低 16 位，按 I2OSP 大端输出，所以第一个字节来自
           S[127..112]。下面按 S 从高位到低位的顺序生成 16 位片段。
        """
        self.next_state()
        x = self.state
        chunks = [
            (x[6] >> 16) ^ (x[1] & 0xFFFF),   # S[127..112]
            (x[6] & 0xFFFF) ^ (x[3] >> 16),   # S[111..96]
            (x[4] >> 16) ^ (x[7] & 0xFFFF),   # S[95..80]
            (x[4] & 0xFFFF) ^ (x[1] >> 16),   # S[79..64]
            (x[2] >> 16) ^ (x[5] & 0xFFFF),   # S[63..48]
            (x[2] & 0xFFFF) ^ (x[7] >> 16),   # S[47..32]
            (x[0] >> 16) ^ (x[3] & 0xFFFF),   # S[31..16]
            (x[0] & 0xFFFF) ^ (x[5] >> 16),   # S[15..0]
        ]
        return [((chunks[index * 2] << 16) | chunks[index * 2 + 1]) & RABBIT_MASK
                for index in range(4)]


def rabbit_keystream(key, iv, length):
    """生成指定长度的密钥流字节。

    注意字内字节序：keystream_block 返回的 32 位字里，
    高 16 位对应 S 的高位片段，按 I2OSP 要写成大端。
    """
    rabbit = Rabbit(key, iv)
    out = bytearray()
    while len(out) < length:
        for word in rabbit.keystream_block():
            out += struct.pack(">I", word)
    return bytes(out[:length])


def rabbit_crypt(key, iv, data):
    """Rabbit 流加密/解密（对称）。"""
    if not data:
        return b""
    stream = rabbit_keystream(key, iv, len(data))
    return bytes(a ^ b for a, b in zip(data, stream))


# ============================================================
# 流密码统一入口
# ============================================================


def stream_encrypt(algo, key, iv, plain):
    if algo == "RC4":
        return rc4_crypt(key, plain, drop=0)
    if algo == "RC4Drop":
        return rc4_crypt(key, plain, drop=RC4_DROP_BYTES)
    if algo == "ChaCha20":
        return chacha20_crypt(key, iv, plain)
    if algo == "Rabbit":
        return rabbit_crypt(key, iv, plain)
    raise CryptoError(f"加密类型不支持：{algo}")


def stream_decrypt(algo, key, iv, cipher_text):
    # 流密码加解密对称
    return stream_encrypt(algo, key, iv, cipher_text)


def chacha20_crypt(key, nonce, data):
    from Crypto.Cipher import ChaCha20

    # pycryptodome 的 ChaCha20 只接受 32 字节 Key（不是 16/32 两档），
    # 这里提前拦下并说清楚，否则会被包成一句没头没尾的「处理失败」
    if len(key) != 32:
        raise CryptoError(f"ChaCha20 的 Key 必须是 32 字节，当前 {len(key)} 字节")
    if not nonce or len(nonce) not in (8, 12):
        raise CryptoError("ChaCha20 的 Nonce 必须是 8 或 12 字节")
    try:
        cipher = ChaCha20.new(key=key, nonce=nonce)
        return cipher.encrypt(data)
    except Exception as error:
        raise CryptoError(f"ChaCha20 处理失败：{error}")


# ============================================================
# 哈希
# ============================================================


def hash_digest(algo, text, encoding="Utf8"):
    raw = encode_value(text, encoding)
    if algo == "SM3":
        try:
            from gmssl.sm3 import sm3_hash

            return sm3_hash(list(raw))
        except ImportError:
            raise CryptoError("SM3 需要 gmssl 库，安装命令：pip install gmssl")
    if algo.startswith("SHA3-"):
        length = int(algo.split("-")[1])
        return hashlib.sha3_256(raw).hexdigest() if length == 256 \
            else hashlib.sha3_512(raw).hexdigest()
    mapping = {
        "MD5": hashlib.md5,
        "SHA1": hashlib.sha1,
        "SHA224": hashlib.sha224,
        "SHA256": hashlib.sha256,
        "SHA384": hashlib.sha384,
        "SHA512": hashlib.sha512,
    }
    if algo not in mapping:
        raise CryptoError(f"不支持的哈希算法：{algo}")
    return mapping[algo](raw).hexdigest()


def hmac_digest(algo, text, key, encoding="Utf8", key_encoding=None):
    name = algo.replace("Hmac", "").lower()
    digest_mod = getattr(hashlib, name, None)
    if digest_mod is None:
        raise CryptoError(f"不支持的 HMAC 算法：{algo}")
    if key_encoding is None:
        key_encoding = encoding
    raw_key = encode_value(key or "", key_encoding)
    if not raw_key:
        raise CryptoError("HMAC 需要提供秘钥")
    raw_text = encode_value(text, encoding)
    return hmac_lib.new(raw_key, raw_text, digest_mod).hexdigest()


# ============================================================
# 统一入口
# ============================================================


def is_hash(algo):
    return algo in HASH_ALGOS


def is_hmac(algo):
    return algo in HMAC_ALGOS


def is_encoding(algo):
    return algo in ENCODINGS


def is_cipher(algo):
    return algo in BLOCK_CIPHERS + STREAM_CIPHERS


def encrypt(algo, text, key="", iv="", mode="CBC", padding="Pkcs7",
            input_format="Utf8", output_format="Base64", key_format="Utf8",
            iv_format="Utf8"):
    """统一加密入口，返回展示用文本。"""
    if is_encoding(algo):
        return encode_text(algo, text)
    if is_hash(algo):
        return hash_digest(algo, text, input_format)
    if is_hmac(algo):
        return hmac_digest(algo, text, key, input_format, key_format)
    if not is_cipher(algo):
        raise CryptoError(f"加密类型不支持：{algo}")

    plain = encode_value(text, input_format)
    raw_key = parse_key(key, algo, key_format)
    raw_iv = parse_iv(iv, algo, iv_format, mode)

    if algo in STREAM_CIPHERS:
        result = stream_encrypt(algo, raw_key, raw_iv, plain)
    else:
        result = block_cipher_encrypt(algo, raw_key, raw_iv, mode, padding, plain)
    return decode_value(result, output_format)


def decrypt(algo, text, key="", iv="", mode="CBC", padding="Pkcs7",
            input_format="Base64", output_format="Utf8", key_format="Utf8",
            iv_format="Utf8"):
    """统一解密入口。"""
    if is_encoding(algo):
        return decode_text(algo, text)
    if is_cipher(algo):
        cipher_text = encode_value(text, input_format)
        raw_key = parse_key(key, algo, key_format)
        raw_iv = parse_iv(iv, algo, iv_format, mode)
        if algo in STREAM_CIPHERS:
            result = stream_decrypt(algo, raw_key, raw_iv, cipher_text)
        else:
            result = block_cipher_decrypt(algo, raw_key, raw_iv, mode,
                                          padding, cipher_text)
        return decode_value(result, output_format)
    raise CryptoError(f"{algo} 类型不支持解密")


def encode_text(algo, text):
    """纯编码类算法（Base64 / URL / Hex …）。

    Hex 的语义是「把输入当作十六进制字节」而不是「把文本转成十六进制」，
    所以需要校验字符集与长度，否则用户输错也只会得到一堆乱码。
    """
    if algo == "Base64":
        return base64.b64encode(text.encode("utf-8")).decode()
    if algo == "Base64 URL Safe":
        return base64.urlsafe_b64encode(text.encode("utf-8")).decode().rstrip("=")
    if algo == "URL Encode":
        return quote(text, safe="")
    if algo == "Hex":
        cleaned = "".join((text or "").split())
        if any(ch not in "0123456789abcdefABCDEF" for ch in cleaned):
            raise CryptoError("Hex 只能包含 0-9 和 a-f，且长度为偶数")
        if len(cleaned) % 2:
            raise CryptoError("Hex 长度必须是偶数")
        return cleaned.lower()
    if algo == "Utf8":
        return text
    if algo == "Latin1":
        return text.encode("latin-1", errors="replace").decode("latin-1")
    if algo == "Utf16":
        return text.encode("utf-16-be").hex()
    if algo == "Utf16LE":
        return text.encode("utf-16-le").hex()
    raise CryptoError(f"不支持的编码类型：{algo}")


def decode_text(algo, text):
    if algo == "Base64":
        return base64.b64decode(pad_base64(text)).decode("utf-8", errors="replace")
    if algo == "Base64 URL Safe":
        return base64.urlsafe_b64decode(pad_base64(text)).decode("utf-8", errors="replace")
    if algo == "URL Encode":
        return unquote(text)
    if algo == "Hex":
        try:
            return bytes.fromhex("".join(text.split())).decode("utf-8", errors="replace")
        except ValueError:
            raise CryptoError("Hex 只能包含 0-9 和 a-f，且长度为偶数")
    if algo == "Utf8":
        return text
    if algo == "Latin1":
        return text.encode("latin-1", errors="replace").decode("utf-8", errors="replace")
    if algo == "Utf16":
        try:
            return bytes.fromhex("".join(text.split())).decode("utf-16-be", errors="replace")
        except ValueError:
            raise CryptoError("Utf16 解密需要十六进制内容")
    if algo == "Utf16LE":
        try:
            return bytes.fromhex("".join(text.split())).decode("utf-16-le", errors="replace")
        except ValueError:
            raise CryptoError("Utf16LE 解密需要十六进制内容")
    raise CryptoError(f"不支持的编码类型：{algo}")


def encrypt_all(text, key="", iv="", mode="CBC", padding="Pkcs7",
                want_encrypt=True, key_format="Utf8", iv_format="Utf8"):
    """对全部算法跑一遍，返回 [(算法, 结果)]，单个算法失败不影响其它。"""
    import json as json_lib

    results = []
    for algo in ALL_ALGOS:
        try:
            if want_encrypt:
                value = encrypt(algo, text, key, iv, mode, padding,
                                key_format=key_format, iv_format=iv_format)
            else:
                try:
                    value = decrypt(algo, text, key, iv, mode, padding,
                                    key_format=key_format, iv_format=iv_format)
                except Exception:
                    value = "（按此算法无法还原）"
        except Exception as error:
            value = f"（不支持：{error}）"
        results.append((algo, value))
    return json_lib.dumps(dict(results), ensure_ascii=False, indent=4)
