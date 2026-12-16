# -*- coding: utf-8 -*-
"""Skills 收藏与管理：本地维护一组 SKILL.md，支持分类、搜索、批量导入导出。

SKILL.md 是 Agent Skills 的标准形态：

    ---
    name: 名字
    description: 一句话说明
    ---
    正文

收藏时把 frontmatter 和正文拆开存进 JSON，导出时再拼回去 —— 列表里能直接
显示名称和描述，不用每次去解析正文。
"""

import base64
import json
import os
import re
import shutil
import tempfile
import time
import uuid
import zipfile

import app_config

SKILLS_FILE = os.path.join(app_config.DATA_DIR, "skills.json")
SKILL_FILENAME = "SKILL.md"

# 文本附件直接存字符串，可读、便于 diff；未知类型先按 UTF-8 文本试，
# 失败再按二进制收（Dockerfile、Makefile 这类没扩展名的也能收）。
# 下面这些扩展名直接按二进制收（图片、字体、压缩包、小模型等）。
BINARY_SUFFIXES = (
    ".onnx", ".pt", ".pth", ".bin", ".pkl", ".npy", ".npz",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".pdf",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
    ".zip", ".gz", ".7z", ".rar", ".tar",
    ".mp3", ".wav", ".ogg", ".mp4", ".webm",
    ".so", ".dll", ".exe", ".pyc",
)
SKIP_DIRS = {"__pycache__", ".git", ".venv", "venv", "node_modules",
             ".idea", ".vscode", ".mypy_cache", ".pytest_cache", "__MACOSX"}
SKIP_FILES = {"thumbs.db", "desktop.ini", ".ds_store"}
MAX_FILE_BYTES = 1024 * 1024         # 单个文本附件上限
MAX_BINARY_BYTES = 4 * 1024 * 1024   # 单个二进制附件上限
MAX_TOTAL_BYTES = 8 * 1024 * 1024    # 一条 skill 的附件总量上限
MAX_FILES = 200
SKILL_ZIP_MAX_BYTES = 200 * 1024 * 1024   # ZIP 解压后的总量上限，防压缩炸弹

# 常见的本机 Skill 安装目录（相对于用户目录 / 项目根目录）
SCAN_HOME_DIRS = (
    ".dsh/skills", ".agents/skills", ".codex/skills", ".claude/skills",
    ".cursor/skills", ".trae/skills", ".windsurf/skills", ".kiro/skills",
    ".openclaw/skills",
)
SCAN_PROJECT_DIRS = (
    ".dsh/skills", ".agents/skills", ".claude/skills", ".codex/skills",
)

_FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---\s*\r?\n?", re.S)
# frontmatter 里的键值：key: value，值可以带引号
_FIELD_RE = re.compile(r"^([A-Za-z_][\w-]*)\s*:\s*(.*)$")


class SkillError(Exception):
    """需要展示给用户的错误。"""


def new_id():
    return uuid.uuid4().hex[:12]


def _clean_name(text):
    """导出成目录名时要避开 Windows 不允许的字符。"""
    name = re.sub(r'[\\/:*?"<>|]', "_", (text or "").strip())
    name = name.strip(" .")
    return name or "skill"


def _safe_skill_id(skill):
    """skill_id 要拼进目录名，先过滤掉路径分隔符等字符。"""
    text = re.sub(r"[^A-Za-z0-9_-]", "_", str(skill.skill_id or ""))
    return text or new_id()


def local_skill_roots(roots=None):
    """本机 Skill 扫描根目录。

    可以用环境变量 HILLTOOLS_SKILL_DIRS（os.pathsep 分隔）覆盖默认目录，
    方便测试或把 skill 放在自定义位置。
    """
    if roots is not None:
        candidates = list(roots)
    elif os.environ.get("HILLTOOLS_SKILL_DIRS"):
        candidates = os.environ["HILLTOOLS_SKILL_DIRS"].split(os.pathsep)
    else:
        home = os.path.expanduser("~")
        candidates = [os.path.join(home, rel) for rel in SCAN_HOME_DIRS]
        candidates.extend(os.path.join(app_config.PROJECT_ROOT, rel)
                          for rel in SCAN_PROJECT_DIRS)
    result = []
    seen = set()
    for path in candidates:
        path = (path or "").strip()
        if not path:
            continue
        absolute = os.path.abspath(os.path.expanduser(path))
        key = os.path.normcase(absolute)
        if key in seen:
            continue
        seen.add(key)
        if os.path.isdir(absolute):
            result.append(absolute)
    return result


def find_local_skill_dirs(roots=None):
    """找出扫描根目录下一层的 Skill 目录（只认标准 SKILL.md）。"""
    result = []
    for root in local_skill_roots(roots):
        try:
            names = sorted(os.listdir(root))
        except OSError:
            continue
        for name in names:
            if name.startswith("."):
                continue
            child = os.path.join(root, name)
            if not os.path.isdir(child):
                continue
            if os.path.isfile(os.path.join(child, SKILL_FILENAME)):
                result.append(child)
    return result


def _source_dir_key(skill):
    """已有 skill 的来源目录，用于扫描时去重。"""
    source = (skill.source or "").strip()
    if not source:
        return ""
    absolute = os.path.abspath(source)
    if os.path.isdir(absolute):
        folder = absolute
    else:
        folder = os.path.dirname(absolute)
    return os.path.normcase(folder)


def parse_skill_md(text):
    """拆出 frontmatter 与正文。

    没有 frontmatter 也照样收：整段当正文，名称留空由调用方用文件名补。
    """
    text = text or ""
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {"name": "", "description": "", "body": text.strip()}

    fields = {}
    for line in match.group(1).splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        found = _FIELD_RE.match(line)
        if not found:
            continue
        key = found.group(1).strip().lower()
        value = found.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        fields[key] = value

    return {
        "name": fields.get("name", "").strip(),
        "description": fields.get("description", "").strip(),
        "body": text[match.end():].strip(),
    }


def build_skill_md(name, description, body):
    """拼回标准的 SKILL.md。"""
    lines = ["---", "name: %s" % (name or "unnamed")]
    if description:
        lines.append("description: %s" % description)
    lines.append("---")
    lines.append("")
    lines.append((body or "").strip())
    lines.append("")
    return "\n".join(lines)


class Skill:
    """一条收藏。字段和 SKILL.md 的 frontmatter 对应。"""

    def __init__(self, data=None):
        data = data or {}
        self.skill_id = str(data.get("id") or new_id())
        self.name = str(data.get("name") or "").strip() or "未命名 Skill"
        self.category = str(data.get("category") or "").strip()
        self.description = str(data.get("description") or "").strip()
        self.body = str(data.get("body") or "")
        self.source = str(data.get("source") or "")
        self.updated = float(data.get("updated") or time.time())
        # {相对路径: 文本内容}，导出时原样写回，skill 才能独立跑
        files = data.get("files")
        self.files = dict(files) if isinstance(files, dict) else {}

    def to_dict(self):
        return {
            "id": self.skill_id,
            "name": self.name,
            "category": self.category,
            "description": self.description,
            "body": self.body,
            "source": self.source,
            "updated": self.updated,
            "files": self.files,
        }

    def to_md(self):
        return build_skill_md(self.name, self.description, self.body)

    def is_ready(self):
        """正文非空才算一条完整的 skill。"""
        return bool(self.body.strip())

    def preview(self, limit=80):
        text = re.sub(r"\s+", " ", self.description or self.body).strip()
        if len(text) > limit:
            text = text[:limit] + "…"
        return text

    def char_count(self):
        return len(self.body or "")

    def file_count(self):
        return len(self.files)


def _read_text_entry(path, size):
    """按 UTF-8 读文本附件；太大或不是 UTF-8 返回 None。

    用 newline="" 保留原始行尾：.bat/.ps1 这类脚本的 CRLF 不能被改掉。
    """
    if size > MAX_FILE_BYTES:
        return None
    try:
        with open(path, "r", encoding="utf-8", newline="") as handle:
            text = handle.read()
    except (OSError, UnicodeDecodeError):
        return None
    return {"kind": "text", "data": text}


def _read_binary_entry(path, size):
    """把附件转成 base64；太大或读不了返回 None。"""
    if size > MAX_BINARY_BYTES:
        return None
    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError:
        return None
    return {"kind": "base64", "data": base64.b64encode(raw).decode("ascii")}


def _write_skill_dir(skill, target):
    """把 SKILL.md 和全部附件写进 target，返回 SKILL.md 路径。"""
    os.makedirs(target, exist_ok=True)
    path = os.path.join(target, SKILL_FILENAME)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(skill.to_md())
    for rel, entry in skill.files.items():
        # 只认相对路径，挡住 ../ 这类越界写法
        safe = os.path.normpath(rel).replace(os.sep, "/")
        if not safe or safe == "." or safe.startswith("..") or os.path.isabs(safe):
            continue
        dest = os.path.join(target, safe.replace("/", os.sep))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        if isinstance(entry, str):              # 老存档：纯文本
            entry = {"kind": "text", "data": entry}
        if entry.get("kind") == "base64":
            with open(dest, "wb") as handle:
                handle.write(base64.b64decode(entry.get("data") or ""))
        else:
            with open(dest, "w", encoding="utf-8", newline="") as handle:
                handle.write(entry.get("data") or "")
    return path


def _remove_materialized(parent_dir, skill):
    """删掉同一个 skill_id 之前生成过的目录（改名后旧目录也要清掉）。"""
    suffix = "_" + _safe_skill_id(skill)
    try:
        names = os.listdir(parent_dir)
    except OSError:
        return
    for name in names:
        if not name.endswith(suffix):
            continue
        path = os.path.join(parent_dir, name)
        if os.path.isdir(path):
            try:
                shutil.rmtree(path)
            except OSError:
                pass


def _make_import_temp_dir():
    """ZIP 解压临时目录放在项目 data/tmp 下，不占 C 盘。"""
    parent = os.path.join(app_config.DATA_DIR, "tmp")
    try:
        os.makedirs(parent, exist_ok=True)
        return tempfile.mkdtemp(prefix="skill_zip_", dir=parent)
    except OSError as error:
        raise SkillError("创建临时目录失败：%s" % error)


class SkillStore:
    """整个收藏夹。条数不多，每次整体重写，写盘走临时文件替换。"""

    def __init__(self, path=None):
        self.path = path or SKILLS_FILE
        self.skills = []

    # ---------------- 存取 ----------------
    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            self.skills = []
            return
        except (OSError, ValueError):
            self._backup_broken()
            self.skills = []
            return

        items = data.get("skills") if isinstance(data, dict) else data
        skills = []
        seen = set()
        for item in items or []:
            if not isinstance(item, dict):
                continue
            skill = Skill(item)
            if skill.skill_id in seen:
                skill.skill_id = new_id()
            seen.add(skill.skill_id)
            skills.append(skill)
        self.skills = skills

    def _backup_broken(self):
        try:
            os.replace(self.path, self.path + ".broken")
        except OSError:
            pass

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            temp = self.path + ".tmp"
            with open(temp, "w", encoding="utf-8") as handle:
                json.dump(
                    {"skills": [skill.to_dict() for skill in self.skills
                               if skill.is_ready()]},
                    handle, ensure_ascii=False, indent=2,
                )
            os.replace(temp, self.path)
        except OSError as error:
            raise SkillError("写入失败：%s" % error)

    # ---------------- 查询 ----------------
    def ordered(self):
        return sorted(self.skills, key=lambda s: (-s.updated, s.name.lower()))

    def find(self, skill_id):
        for skill in self.skills:
            if skill.skill_id == skill_id:
                return skill
        return None

    def search(self, keyword="", category=""):
        keyword = (keyword or "").strip().lower()
        category = (category or "").strip()
        result = []
        for skill in self.ordered():
            if category and category != "全部":
                if (skill.category or "未分类") != category:
                    continue
            if keyword:
                haystack = " ".join(
                    (skill.name, skill.category, skill.description, skill.body)
                ).lower()
                if keyword not in haystack:
                    continue
            result.append(skill)
        return result

    def categories(self):
        """已有分类（按出现次数排序），外加固定的「未分类」。"""
        counts = {}
        for skill in self.skills:
            key = skill.category or "未分类"
            counts[key] = counts.get(key, 0) + 1
        ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        return [name for name, _count in ordered if name != "未分类"] + (
            ["未分类"] if "未分类" in counts else []
        )

    def counts(self):
        return {
            "total": len(self.skills),
            "ready": sum(1 for skill in self.skills if skill.is_ready()),
            "categories": len({s.category for s in self.skills if s.category}),
        }

    # ---------------- 增删 ----------------
    def add(self, skill):
        self.skills.append(skill)
        return skill

    def remove(self, skill):
        if skill in self.skills:
            self.skills.remove(skill)
            parent = os.path.join(app_config.DATA_DIR, "skill_paths")
            _remove_materialized(parent, skill)

    # ---------------- 导入 ----------------
    def import_file(self, path):
        """从一个 .md 文件读一条。名称缺省用文件名。"""
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError as error:
            raise SkillError("读取失败：%s" % error)

        if not text.strip():
            raise SkillError("文件是空的：%s" % os.path.basename(path))

        parsed = parse_skill_md(text)
        if not parsed["body"]:
            raise SkillError("没有正文，导入后也不会被保存：%s"
                             % os.path.basename(path))

        stem = os.path.splitext(os.path.basename(path))[0]
        name = parsed["name"] or stem
        if not parsed["name"] and stem.lower() == SKILL_FILENAME.split(".")[0].lower():
            name = os.path.basename(os.path.dirname(path)) or stem

        return Skill({
            "name": name,
            "description": parsed["description"],
            "body": parsed["body"],
            "source": path,
        })

    def import_skill_dir(self, directory):
        """把一个 skill 目录整个收进来：SKILL.md 进正文，assets/scripts 等进附件。

        超过大小上限的大文件（比如动辄几十 MB 的模型权重、题库数据集）不收 ——
        它们在 SKILL.md 的「依赖」一节里写明从哪儿拿，塞进存档只会让 JSON
        变成几百 MB。
        """
        skill_md = self._find_skill_md(directory)
        if not skill_md:
            raise SkillError("目录里没有 %s：%s" % (SKILL_FILENAME, directory))
        skill = self.import_file(skill_md)
        skill.files = self._collect_files(directory)
        return skill

    def import_zip(self, path):
        """导入 ZIP 压缩包：解压到项目 data/tmp 再按 SKILL.md 导入。"""
        path = (path or "").strip()
        if not os.path.isfile(path):
            raise SkillError("ZIP 文件不存在：%s" % path)
        temp_root = _make_import_temp_dir()
        try:
            try:
                with zipfile.ZipFile(path) as archive:
                    entries = archive.infolist()
                    total_size = sum(entry.file_size for entry in entries)
                    if total_size > SKILL_ZIP_MAX_BYTES:
                        raise SkillError(
                            "ZIP 解压后超过 %d MB，请先手动解压"
                            % (SKILL_ZIP_MAX_BYTES // (1024 * 1024)))
                    for entry in entries:
                        if entry.is_dir():
                            continue
                        name = entry.filename.replace("\\", "/")
                        if not name or name.startswith("/"):
                            continue
                        safe = os.path.normpath(name)
                        if safe.startswith("..") or os.path.isabs(safe):
                            continue
                        target = os.path.abspath(os.path.join(temp_root, safe))
                        if not target.startswith(os.path.abspath(temp_root) + os.sep):
                            continue
                        os.makedirs(os.path.dirname(target), exist_ok=True)
                        with archive.open(entry) as source, \
                                open(target, "wb") as dest:
                            shutil.copyfileobj(source, dest)
            except zipfile.BadZipFile as error:
                raise SkillError("不是有效的 ZIP 压缩包：%s" % error)
            except OSError as error:
                raise SkillError("读取 ZIP 失败：%s" % error)

            imported = self._import_extracted_zip(temp_root)
            if not imported:
                raise SkillError("压缩包里没有找到 %s：%s"
                                 % (SKILL_FILENAME, os.path.basename(path)))
            # 临时目录马上会删掉，source 记成原始压缩包，方便识别来源
            for skill in imported:
                skill.source = path
            return imported
        finally:
            shutil.rmtree(temp_root, ignore_errors=True)

    def _import_extracted_zip(self, temp_root):
        """在解压目录里找 Skill 文件夹；遇到 SKILL.md 就不再往下钻。"""
        found = []

        def walk(directory, depth):
            if depth > 4:
                return
            if self._find_skill_md(directory):
                found.append(directory)
                return
            try:
                names = sorted(os.listdir(directory))
            except OSError:
                return
            for name in names:
                if name.lower() in SKIP_DIRS:
                    continue
                child = os.path.join(directory, name)
                if os.path.isdir(child):
                    walk(child, depth + 1)

        walk(temp_root, 0)
        return [self.import_skill_dir(directory) for directory in found]

    @staticmethod
    def _collect_files(skill_dir):
        """收集目录里的附件，返回 {相对路径: {"kind": "text"|"base64", "data": ...}}。

        除了根目录的 SKILL.md，目录里的所有文件都按原相对路径收进来：
        assets/、scripts/ 及其子目录都会保留。文本直接存字符串（可读、
        diff 友好）；二进制转 base64。超过大小上限的文件跳过，获取方式
        写在 SKILL.md 里。
        """
        files = {}
        total = 0
        for root, dirs, names in os.walk(skill_dir):
            dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP_DIRS)
            for name in sorted(names):
                if name.lower() == SKILL_FILENAME.lower():
                    continue
                if name.lower() in SKIP_FILES:
                    continue
                lowered = name.lower()
                path = os.path.join(root, name)
                try:
                    size = os.path.getsize(path)
                except OSError:
                    continue

                if lowered.endswith(BINARY_SUFFIXES):
                    entry = _read_binary_entry(path, size)
                else:
                    entry = _read_text_entry(path, size)
                    if entry is None:
                        # 扩展名不认识时先按 UTF-8 文本试，失败再按二进制收
                        entry = _read_binary_entry(path, size)
                if entry is None:
                    continue
                if entry["kind"] == "text":
                    cost = len(entry["data"].encode("utf-8"))
                else:
                    cost = len(entry["data"])

                if len(files) >= MAX_FILES or total + cost > MAX_TOTAL_BYTES:
                    return files
                rel = os.path.relpath(path, skill_dir).replace(os.sep, "/")
                files[rel] = entry
                total += cost
        return files

    def import_path(self, path):
        """文件 → 一条；目录 → 目录里的 SKILL.md，或各子目录的 SKILL.md。"""
        path = (path or "").strip()
        if not os.path.exists(path):
            raise SkillError("路径不存在：%s" % path)

        if os.path.isfile(path):
            if path.lower().endswith(".zip"):
                return self.import_zip(path)
            if os.path.basename(path).lower() == SKILL_FILENAME.lower():
                # 选中 SKILL.md 时把同目录的 assets/scripts 一起收进来
                return [self.import_skill_dir(os.path.dirname(path))]
            return [self.import_file(path)]

        direct = self._find_skill_md(path)
        if direct:
            return [self.import_skill_dir(path)]

        imported = []
        for entry in sorted(os.listdir(path)):
            child = os.path.join(path, entry)
            if not os.path.isdir(child):
                continue
            found = self._find_skill_md(child)
            if found:
                try:
                    imported.append(self.import_skill_dir(child))
                except SkillError:
                    continue
        if not imported:
            raise SkillError(
                "这个目录里没有 %s（也没有包含它的子目录）" % SKILL_FILENAME
            )
        return imported

    @staticmethod
    def _find_skill_md(directory):
        try:
            names = os.listdir(directory)
        except OSError:
            return ""
        for name in names:
            if name.lower() == SKILL_FILENAME.lower():
                return os.path.join(directory, name)
        return ""

    # ---------------- 导出 ----------------
    def export_skill(self, skill, parent_dir):
        """导出成 <parent>/<名称>/SKILL.md，可直接被 skill 安装器识别。"""
        if not skill.is_ready():
            raise SkillError("「%s」内容为空，导出不了" % skill.name)

        folder = _clean_name(skill.name)
        target = os.path.join(parent_dir, folder)
        base = target
        index = 2
        while os.path.exists(target):
            target = "%s_%d" % (base, index)
            index += 1

        try:
            path = _write_skill_dir(skill, target)
        except (OSError, ValueError) as error:
            raise SkillError("导出失败：%s" % error)
        return path

    def materialize_skill(self, skill, parent_dir=None):
        """把一条 skill 同步成独立目录，返回目录路径。

        目录放在项目 data/skill_paths/ 下，按「名称_id」命名，
        含 SKILL.md 与全部附件。右键「复制 Skill 路径」时调用，所以复制到的
        永远是当前内容，而不是可能已经过期的导入来源。
        """
        if not skill.is_ready():
            raise SkillError("「%s」内容为空，生成不了目录" % skill.name)
        parent_dir = parent_dir or os.path.join(app_config.DATA_DIR, "skill_paths")
        folder = "%s_%s" % (_clean_name(skill.name), _safe_skill_id(skill))
        target = os.path.join(parent_dir, folder)
        try:
            os.makedirs(parent_dir, exist_ok=True)
            # 改名后旧目录也要清掉，避免同一个 skill 留下两份不同版本
            _remove_materialized(parent_dir, skill)
            _write_skill_dir(skill, target)
        except (OSError, ValueError) as error:
            raise SkillError("同步 Skill 目录失败：%s" % error)
        return target

    def export_many(self, skills, parent_dir):
        """批量导出，返回 (成功路径列表, 失败说明列表)。一条失败不影响其它的。"""
        saved = []
        failed = []
        for skill in skills:
            try:
                saved.append(self.export_skill(skill, parent_dir))
            except SkillError as error:
                failed.append(str(error))
        return saved, failed


def scan_local_skills(existing_sources=None, existing_names=None, roots=None):
    """扫描本机常见 Skill 目录，返回 (新 Skill 列表, 跳过数量, 失败列表, 扫过的根目录)。

    只扫每个根目录下的一层子目录，不再往子目录里递归——像 r0crawl_skills
    这种包里还带了自己的子 skill，直接把整个包当成一个 Skill 收进来。
    """
    existing_sources = set(existing_sources or [])
    existing_names = {str(name).lower() for name in (existing_names or [])}
    scan_roots = local_skill_roots(roots)
    store = SkillStore()
    imported = []
    skipped = 0
    failed = []
    for directory in find_local_skill_dirs(scan_roots):
        source_key = os.path.normcase(os.path.abspath(directory))
        if source_key in existing_sources:
            skipped += 1
            continue
        try:
            skill_md = store._find_skill_md(directory)
            if not skill_md:
                continue
            # 先读元数据判断同名，避免重复的 skill 还去读整个附件目录
            skill = store.import_file(skill_md)
            if skill.name.lower() in existing_names \
                    or os.path.basename(directory).lower() in existing_names:
                skipped += 1
                continue
            skill.files = store._collect_files(directory)
            skill.source = skill_md
            imported.append(skill)
            existing_names.add(skill.name.lower())
            existing_names.add(os.path.basename(directory).lower())
        except SkillError as error:
            failed.append("%s：%s" % (os.path.basename(directory), error))
    return imported, skipped, failed, scan_roots


def existing_skill_keys(skills):
    """给 scan_local_skills 准备去重集合，返回 (来源目录集合, 名称集合)。"""
    sources = set()
    names = set()
    for skill in skills:
        key = _source_dir_key(skill)
        if key:
            sources.add(key)
        if skill.name:
            names.add(skill.name)
    return sources, names
