<div align="center">

# HillTools

**把常用开发、运维与效率工具，装进一个安静利落的 Windows 桌面工作台。**

[![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-2f6fed?style=flat-square)](#系统要求)
[![Python](https://img.shields.io/badge/Python-3.12-3776ab?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![PyQt5](https://img.shields.io/badge/GUI-PyQt5%205.15-41cd52?style=flat-square)](https://pypi.org/project/PyQt5/)
[![Version](https://img.shields.io/badge/version-2.0-ff8060?style=flat-square)](docs/CHANGELOG.md)
[![License](https://img.shields.io/badge/license-MIT-2ea44f?style=flat-square)](LICENSE)

[功能亮点](#功能亮点) · [界面预览](#界面预览) · [快速开始](#快速开始) · [使用指南](#使用指南) · [工具清单](docs/TOOLS.md) · [开发与测试](docs/DEVELOPMENT.md)

<img src="docs/images/home-dark.png" alt="HillTools 深色主题首页：墨色与炽橙的桌面工作台" width="100%">

</div>

HillTools 是一个 **本地优先（local-first）** 的 Windows 桌面工具箱：35 个开发、运维、效率与逆向安全工具，收进同一个 PyQt5 单窗口应用。无需登录、没有遥测，便签、收藏夹、剪贴板历史等用户数据默认只保存在本机的 `data/` 目录。

项目采用「墨色与炽橙 / Ink & Ember」双主题设计，支持浏览器式多标签、全局热键、命令行直达和按需 UAC 提权。算法核心与界面分离，仓库自带 17 组可执行测试，覆盖 35/35 个工具页面、加密算法向量、CLI、主题对比度与启动流程。

## 功能亮点

### 一个窗口，五类工作流

| 分组 | 数量 | 能做什么 |
|---|---:|---|
| **系统运维** | 6 | 配置信息、任务管理器、启动项管理、端口与连接、服务管理、右键菜单管理 |
| **开发调试** | 5 | 文本解码、正则校验、时间转换、加解密、Base64 转图片 |
| **效率助手** | 8 | 批量重命名、剪贴板历史、二维码、便签、收藏夹、翻译、快捷键截图、Skills 管理 |
| **逆向安全** | 4 | PE 信息、证书与密钥、Frida 脚本管理、编码嗅探 |
| **其他工具** | 12 | 格式化（6）、curl 转请求、URL 工具（3）、文本对比（2） |

完整能力说明见 **[工具清单与使用详解](docs/TOOLS.md)**。

### 为桌面体验而设计

- **双主题即时切换**：暖墨色深色与暖燕麦浅色，两套配色逐项通过 WCAG AA 对比度校验，切换不重建界面。
- **流畅但有分寸的动效**：首页数字环扫入、快捷卡片悬停抬升、导航折叠缓动；支持 `HILLTOOLS_REDUCE_MOTION=1` 或系统「显示动画」设置。
- **为高频操作省力**：侧栏折叠、懒加载页面、可拖拽分栏、代码树搜索与查询、批量操作、双击复制、右键菜单。
- **多标签试验场**：「其他工具」支持浏览器式多标签，同一个 JSON 格式化可以同时开多份对照。
- **原生 Windows 集成**：全局热键、托盘外独立窗口、按需 UAC、系统服务 / 启动项 / 右键菜单管理。

### 本地优先，也足够透明

- **数据留给自己**：`data/` 默认被 Git 忽略，包含便签、剪贴板、收藏夹、截图取色板、Skills 与操作备份。
- **默认最小权限**：程序以普通权限运行；只有修改 HKLM、服务项或计划任务时，才为单次操作弹出 UAC。
- **危险操作有护栏**：结束进程、批量重命名、删除存档等操作均二次确认；启动项与右键菜单采用「先备份、再移除」，可恢复。
- **不隐藏外部依赖**：核心转换与算法在本机完成；快速翻译、词典与发音访问有道公开接口，需要联网；Frida 注入需要可用的本地 Frida 环境与目标权限。

### 命令行与快捷键

一次安装 `ht` 命令后，可以从任意终端直达单个工具，或者调用全局热键：

```bat
ht                      :: 打开完整工作台
ht json                 :: 只打开 JSON格式化 独立窗口
ht --tool crypto        :: 显式指定工具
ht 加解密                :: 中文名也可以
ht --list               :: 输出全部工具短名
ht --help               :: 查看完整命令帮助
```

## 界面预览

> 以下截图来自当前源码实际运行界面，使用合成演示数据，不包含任何个人数据。

| 深色首页 · Ink & Ember | 浅色首页 · Oat & Caramel |
|---|---|
| ![深色首页](docs/images/home-dark.png) | ![浅色首页](docs/images/home-light.png) |
| **JSON格式化 · 代码树、搜索与即时统计** | **JSON对比 · 语义差异与行级定位** |
| ![JSON格式化](docs/images/json-format-dark.png) | ![JSON对比](docs/images/json-compare-dark.png) |
| **文本对比 · 左右分栏高亮与差异清单** | **加解密 · 多算法、多模式与填充** |
| ![文本对比](docs/images/text-compare-dark.png) | ![加解密](docs/images/crypto-light.png) |

## 快速开始

### 系统要求

- Windows 10 / 11（x64）
- Python 3.12（x64）；推荐让 `scripts/setup_venv.py` 创建隔离环境
- 首次安装依赖需要联网；应用的核心功能可离线使用

部分能力依赖 Windows 或外部环境：

- 服务管理、启动项与右键菜单的部分操作需要管理员确认；
- 快捷键截图的 OCR 使用 Windows 自带语言包与 `Windows.Media.Ocr`；
- Frida 脚本管理需要可用的 Frida 运行环境；安全软件可能拦截对目标进程的注入操作；
- 快速翻译与词典使用第三方公开接口，接口可用性由服务方决定。

### 一键初始化

```bat
git clone https://github.com/Py-Hill/HillTools.git
cd HillTools

:: 推荐：自动创建 venv\，安装 requirements.txt 并做一次导入自检
py -3.12 scripts\setup_venv.py

:: 启动（pythonw 无黑框）
run.bat
```

如果系统没有 `py` 启动器，请改用 `python scripts\setup_venv.py`。脚本在检测到 `uv` 时可以下载独立的 CPython 3.12；没有 `uv` 时会使用当前 Python 3.12 解释器。已有 `venv/` 时会先询问，不会静默覆盖。

也可以手动启动：

```bat
.\venv\Scripts\python.exe main.py
```

<details>
<summary>没有使用 scripts/setup_venv.py？手动创建环境</summary>

```bat
py -3.12 -m venv venv
.\venv\Scripts\python.exe -m pip install --upgrade pip
.\venv\Scripts\python.exe -m pip install -r requirements.txt
.\venv\Scripts\python.exe main.py
```

虚拟环境与 `dist/`、`build/`、`data/` 均已被 `.gitignore` 忽略，不会误提交。

</details>

## 使用指南

### 1. 从首页或侧栏打开工具

- 首次启动会停在**首页**：常用工具卡片、工作台概览、本次会话「最近使用」和命令行直达入口都在这里。
- 左侧导航按分组列出 35 个工具；点击即可切换，页面按需创建，首次打开某个工具时才加载它。
- 左下角版本号旁的侧栏折叠按钮可临时收起导航，把宽度让给内容区。
- 右下角的太阳 / 月亮按钮随时切换深色与浅色主题。

### 2. 安装 `ht` 命令行入口

在项目根目录执行一次（仅修改当前用户的 `Path`，不需要管理员）：

```bat
.\venv\Scripts\python.exe scripts\setup_cli.py
```

**新开一个终端窗口**后即可使用：

| 命令 | 说明 |
|---|---|
| `ht` | 打开完整工作台 |
| `ht json` | 用别名打开独立窗口 |
| `ht c_format_json` | 用完整工具 key 打开 |
| `ht --tool crypto` | 显式 `--tool` 写法 |
| `ht 加解密` | 用中文名打开 |
| `ht --list` | 每行输出一个工具短名，便于脚本消费 |
| `ht --help` | 查看全部工具及可用名称 |

工具名支持**别名、短名、完整 key、中文名**四种写法，大小写不敏感。卸载命令行入口：

```bat
.\venv\Scripts\python.exe scripts\setup_cli.py --uninstall
```

> 已打开的 `cmd.exe` 不会自动刷新 `Path`，安装或卸载后都需要新开窗口。

### 3. 全局热键

主窗口最小化时热键仍然有效；若某个组合被其他程序占用，只会跳过该热键并提示，不影响工具本身使用。

| 热键 | 工具 |
|---|---|
| `Ctrl+Alt+N` | 快捷便签 |
| `Ctrl+Alt+R` | 批量重命名 |
| `Ctrl+Alt+C` | 剪贴板历史 |
| `Ctrl+Alt+Q` | 二维码工具 |
| `Ctrl+Alt+B` | 网址收藏夹 |
| `Ctrl+Shift+A` | 快捷键截图（直接唤起全屏遮罩） |
| `Ctrl+Alt+J` | JSON格式化 |
| `Ctrl+Alt+D` | JSON对比 |

### 4. 数据在哪里？

所有用户数据统一保存在项目根目录的 `data/` 下：

| 路径 | 用途 |
|---|---|
| `data/notes.json` | 快捷便签 |
| `data/bookmarks.json` | 网址收藏夹 |
| `data/clipboard.json`、`data/clipboard_images/` | 剪贴板文本历史与图片 |
| `data/frida_scripts.json` | 自定义 Frida 脚本库 |
| `data/startup_disabled.json`、`data/contextmenu_disabled.json` | 启动项 / 右键菜单的禁用备份 |
| `data/screenshot.json`、`data/palette.json` | 截图设置与取色板 |
| `data/skills.json`、`data/skill_paths/` | Skills 收藏与导出目录 |

可用环境变量 `HILLTOOLS_DATA_DIR` 指向其他数据目录（适合把便携版放到移动硬盘）。旧版本位于 `%APPDATA%\HillTools` 的数据会在启动时自动迁移；名称相同且内容不同的文件会保留 `.legacy` 备份。

> `data/`、`.reviews/`、`.internal/` 均不会进入 Git 仓库；公开发布截图、Issue 或日志前，仍请自行检查是否包含隐私信息。

### 5. 单实例与多开

会写入共享存档的工具（剪贴板历史、快捷便签、网址收藏夹、Frida 脚本、启动项管理、右键菜单管理、Skills 管理）同一时间只允许一个实例，防止两个进程互相覆盖数据。重复启动时会激活已有窗口。

JSON 格式化、加解密、编码嗅探等无共享状态的工具可以随意多开；在侧栏右键工具也可新建独立的单工具窗口。

## 工具清单

| 分组 | 工具 |
|---|---|
| **系统运维** | 配置信息查看器 · 任务管理器 · 启动项管理 · 右键菜单管理 · 端口与连接 · 服务管理 |
| **开发调试** | 文本解码 · 正则校验 · 时间转换 · 加解密 · Base64转图片 |
| **效率助手** | 批量重命名 · 剪贴板历史 · 二维码工具 · 快捷便签 · 网址收藏夹 · 快速翻译 · 快捷键截图 · Skills收藏与管理 |
| **逆向安全** | PE 信息查看 · 证书与密钥 · Frida 脚本管理 · 编码嗅探 |
| **其他工具** | JSON格式化 · Header格式化 · Cookie格式化 · JS格式化 · HTML格式化 · HTML渲染 · curl转请求 · url参数提取 · url编码 · url解码 · JSON对比 · 文本对比 |

每个工具的输入格式、支持范围、操作方式与已知限制，详见 **[docs/TOOLS.md](docs/TOOLS.md)**。

## 开发与测试

```bat
:: 一条命令依次运行 17 组测试
.\venv\Scripts\python.exe tests\run_all.py

:: 或只跑某一组
.\venv\Scripts\python.exe tests\regress_all.py
.\venv\Scripts\python.exe tests\test_theme_contrast.py
.\venv\Scripts\python.exe tests\test_cli.py

:: 可选静态检查（使用 uv；也可在安装 requirements-dev.txt 后直接运行 ruff check .）
uv tool run ruff check .
```

测试覆盖：

- 逐页驱动 35 个工具并校验算法向量（`tests/regress_all.py`）；
- JSONata 风格查询引擎、curl 转代码、CLI、剪贴板 / 收藏夹存储、数据迁移、主题对比度、界面动效、对比页面、UAC 回传、逆向数据层等；
- 跨进程单实例锁与 35 个工具 CLI 单启审计。

静态检查启用 Ruff 的未定义名称、未使用导入 / 变量、语法错误与可变默认参数规则；`app_theme.py` 的运行时主题色导出在 `ruff.toml` 中做了定向说明。

开发环境、架构说明、新增工具步骤、打包注意事项见 **[docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)**。

### 打包为单文件 EXE

```bat
build.bat
```

产物位于 `dist\HillTools.exe`，由 PyInstaller 单文件模式生成，可单独拷贝分发。首次启动会先解压到临时目录，因此比后续启动慢几秒。打包默认排除体积较大的 QtWebEngine，此时「HTML渲染」页退化为提取纯文本；源码运行则包含完整的内置浏览器预览。

> 生成的 EXE 未进行代码签名，Windows SmartScreen 可能提示未知发布者。正式分发时建议自行签名，或直接从源码运行。

## 项目结构

```text
HillTools/
├─ main.py                 主窗口、懒加载、页面切换、状态栏
├─ cli.py                  命令行入口解析与别名
├─ app_config.py           应用信息、工具注册表、路径与热键
├─ app_theme.py            「墨色与炽橙」双主题与 QSS
├─ ui_motion.py            可降级 / 可中断的界面动效
├─ widgets.py              通用页面组件
├─ tools/
│  ├─ page_*.py            每个工具的界面与交互
│  ├─ *_core.py            可独立测试的算法 / 数据层
│  ├─ crawler_*.py         格式化、转换、URL、对比等工具组
│  └─ json_tree.py         JSON 代码树
├─ tests/                  17 组测试与统一运行脚本
├─ .github/
│  ├─ CONTRIBUTING.md      贡献指南
│  ├─ CODE_OF_CONDUCT.md   行为准则
│  ├─ SECURITY.md          安全策略与私下报告渠道
│  ├─ workflows/           GitHub Actions 检查
│  └─ ISSUE_TEMPLATE/      Issue 模板
├─ docs/
│  ├─ TOOLS.md             全部工具的使用手册
│  ├─ DEVELOPMENT.md       开发、测试与打包说明
│  ├─ CHANGELOG.md         版本更新日志
│  └─ images/              README 界面截图
├─ bin/                    ht 命令与无控制台启动器
├─ scripts/
│  ├─ setup_venv.py        创建隔离环境并自检
│  └─ setup_cli.py         安装 / 卸载 ht 命令
├─ build.bat               PyInstaller 打包脚本
├─ ruff.toml               静态检查配置
├─ requirements.txt        固定版本运行时依赖
└─ requirements-dev.txt    开发期静态检查工具
```

## 参与贡献

欢迎提交 Issue 和 Pull Request！

- 提交缺陷前，请先搜索现有 Issue，并附上 Windows 版本、复现步骤、期望结果和实际结果；
- 提交 PR 前，请阅读 [CONTRIBUTING.md](.github/CONTRIBUTING.md)，并尽量附上对应测试；
- 界面截图与日志请使用**合成演示数据**，不要提交真实密钥、密码、Cookie、进程列表或用户存档；
- 发现安全问题请不要公开提交 Issue，按 [SECURITY.md](.github/SECURITY.md) 的私下渠道报告。

如果 HillTools 对你有帮助，欢迎点一个 Star 让更多人看到。

## 许可协议

本项目基于 [MIT License](LICENSE) 开源。第三方 Python 包的许可证由其各自项目维护；请在再分发时遵守对应条款。

<div align="center">

**HillTools v2.0** · 让日常开发更简单

</div>
