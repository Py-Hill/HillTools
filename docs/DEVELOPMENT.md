# HillTools 开发与测试指南

本文面向准备修改、调试或打包 HillTools 的贡献者。使用说明见 [README](../README.md)，全部工具行为见 [工具手册](TOOLS.md)。

## 技术栈

- Python 3.12.13（x64）
- PyQt5 5.15.10 / Qt 5.15.2
- Windows 10 / 11
- 系统与逆向能力：`psutil`、`pywin32`、`wmi`、`frida`、`pefile`、`cryptography`
- 算法与格式：`pycryptodome`、`gmssl`、`jsbeautifier`、`beautifulsoup4`、`segno`、`zxing-cpp`
- 打包：PyInstaller 单文件 + `--windowed`

依赖的精确版本固定在 [requirements.txt](../requirements.txt)，完整列表与用途见文件内注释。

## 初始化开发环境

```bat
py -3.12 scripts\setup_venv.py
.\venv\Scripts\python.exe tests\run_all.py
.\venv\Scripts\python.exe main.py
```

如果已有自己的 Python 3.12 虚拟环境，也可以直接安装依赖：

```bat
py -3.12 -m venv venv
.\venv\Scripts\python.exe -m pip install --upgrade pip
.\venv\Scripts\python.exe -m pip install -r requirements.txt
```

`scripts\setup_venv.py` 在能用 `uv` 时会自行准备隔离的 Python，并执行导入、QtWebEngine、二维码生成与识别自检。所有开发脚本都默认使用仓库根目录的 `venv\Scripts\python.exe`；`run.bat`、`build.bat`、`ht.bat` 也是按这个路径寻找环境。

## 架构概览

### 入口与窗口

| 文件 | 职责 |
|---|---|
| `main.py` | `Launcher`、启动画面、`ToolWindow` 主窗口、`SingleToolWindow` 单工具窗口、懒加载与主题切换 |
| `cli.py` | 解析 `ht [工具]` / `--tool` / `--list` / `--help`，解析别名、短名、完整 key、中文名 |
| `app_config.py` | 应用常量、`TOOL_LIST` 工具注册表、别名、热键、路径、数据迁移 |
| `app_theme.py` | 深 / 浅色调色板、QSS 生成、主题切换；页面在运行时读取 `COLOR_*` |
| `ui_motion.py` | 淡入上浮、脉冲、减少动画开关 |
| `widgets.py` | `PageHeader`、`Card`、`GlowButton`、`ThemeToggleButton` 等通用组件 |
| `hotkey.py` | Win32 `RegisterHotKey` 与 Qt 原生事件过滤 |
| `splash.py` | 启动画面与进度 |
| `app_utils.py` | 子进程封装、单实例锁等 |

### 页面与算法分层

- `tools/page_*.py`：工具界面、信号与交互；
- `tools/*_core.py`、`tools/crawler_*.py`、`tools/curl_codegen.py`、`tools/jsonata_lite.py`、`tools/json_tree.py`：数据层与算法层，尽量保持纯函数、不依赖 Qt，可直接写单元测试；
- `tools/panel_base.py`：输入 / 输出双栏工具页的公共骨架，提供 `CodeEdit`、`ToolPanel`、状态包装等；
- `tools/startup_elevate.py`：按需提权的子进程助手，只执行传入的作业文件并写回结果。

主窗口按 `app_config.TOOL_LIST` 顺序创建导航项与占位页。页面不是启动时全部构造，而是在用户首次打开时由 `load_page()` 实例化；`preload_next()` 在启动阶段分批预建，让启动画面保持响应。导航索引和堆栈下标一一对应，新增工具时不要手动改映射。

### 数据位置

`app_config.DATA_DIR` 默认是项目根目录的 `data/`；打包后，若可执行文件位于 `dist/`，项目根会取 `dist/` 的上一级。可通过环境变量 `HILLTOOLS_DATA_DIR` 覆盖，测试也通过它隔离数据。

`app_config.migrate_legacy_data()` 会在启动时迁移旧版 `%APPDATA%\HillTools`：同名且内容相同就删旧文件，内容不同则按修改时间选择较新的一份，另一份保存为 `.legacy`。所有运行数据都应位于 `DATA_DIR`，不要写入源码目录或注册表（除工具明确需要管理的系统项外）。

## 新增一个工具

1. 在 `tools/` 新建页面模块，类名通常为 `XxxPage`；简单文本转换工具可继承 `panel_base.ToolPanel`，覆写 `build_actions`、`build_options` 与动作方法。
2. 在 `app_config.TOOL_LIST` 添加一条注册项：`key`、`name`、`desc`、`section`、`group`、`module`、`cls`、`icon`（参考相邻条目）。
3. 若新增二级分组，把分组名加入 `NAV_SECTIONS` 对应分组的 `groups`；平铺分组填 `None`。
4. 可选实现 `on_show()` / `on_hide()` / `stop()`：切换页面与关闭窗口时由主窗口调用，用于启动、暂停、释放定时器或线程。避免让动作方法以 `do_` / `to_` 开头——全量回归会自动调用这些前缀的方法。
5. 如希望提供独立窗口或 CLI 别名，更新 `TOOL_LIST` 中的 `key` / `cli_name` 与 `cli.py`（或 `app_config` 的别名表）；`tests/test_cli.py` 会检查别名冲突，`tests/test_cli_all_tools.py` 会逐个构造单工具窗口。
6. 为纯算法补充单元测试；为界面补充动作或状态断言。完成后运行 `tests\run_all.py`。

### 代码约定

- 文件编码 UTF-8，4 空格缩进，业务注释保持简洁中文；
- 颜色必须在绘制 / 生成样式时读取 `app_theme.COLOR_*`，不要在模块导入时复制色值，否则切换主题不会更新；
- 页面状态变化优先通过 `set_status()` 交给窗口底部状态栏；不要再在页面里画第二条常驻状态栏；
- 输入、输出、选项较多时使用 `Card` / `ToolPanel` 的现有布局，不重复造样式；
- 所有不可逆或有副作用的操作必须二次确认，并在用户取消时保持原状；
- 写共享存档的工具必须加入 `EXCLUSIVE_TOOLS`，避免多实例互相覆盖；
- 新增依赖请固定版本并写明用途，修改 `requirements.txt` 后重新运行环境和测试。

## 测试

### 运行全部测试

```bat
.\venv\Scripts\python.exe tests\run_all.py
```

脚本按顺序调用 `tests/regress_all.py` 与全部 `tests/test_*.py`，任一失败即返回非零退出码。首次执行 GUI 测试需要真实的 Windows 桌面会话；不要在无字体、无窗口的 offscreen Qt 平台下判断截图或控件可见性问题。

### 单独运行

```bat
.\venv\Scripts\python.exe tests\regress_all.py
.\venv\Scripts\python.exe tests\test_cli.py
.\venv\Scripts\python.exe tests\test_cli_all_tools.py
.\venv\Scripts\python.exe tests\test_theme_contrast.py
.\venv\Scripts\python.exe tests\test_ui_motion.py
.\venv\Scripts\python.exe tests\test_startup.py
.\venv\Scripts\python.exe tests\test_startup_uac.py
.\venv\Scripts\python.exe tests\test_compare_pages.py
.\venv\Scripts\python.exe tests\test_jsonata_lite.py
.\venv\Scripts\python.exe tests\test_json_literal.py
.\venv\Scripts\python.exe tests\test_curl_codegen.py
.\venv\Scripts\python.exe tests\test_reverse_core.py
.\venv\Scripts\python.exe tests\test_clipboard_store.py
.\venv\Scripts\python.exe tests\test_bookmark_store.py
.\venv\Scripts\python.exe tests\test_single_instance.py
.\venv\Scripts\python.exe tests\test_skill_folder.py
.\venv\Scripts\python.exe tests\test_data_migration.py
.\venv\Scripts\python.exe tests\test_maintenance.py
```

### 静态检查

```bat
:: 已安装 Ruff 时（见 requirements-dev.txt）
.\venv\Scripts\python.exe -m ruff check .
:: 或通过 uv 临时运行
uv tool run ruff check .
```

`ruff.toml` 仅启用高价值的 `F`（未定义名称、未使用导入 / 变量等）与 `B006`（可变默认参数）规则。主题模块的颜色由 `_export_colors()` 在运行时导出，因此只对 `app_theme.py` 的 `F821` 做了定向放行。

### 覆盖范围

- **全量页面回归**：逐页构造全部 35 个工具，触发 `do_*` / `to_*` 动作，校验 MD5、SM4、Rabbit RFC 4503、JSON 查询、curl、URL、时间戳、正则等向量；
- **算法与数据层**：JSONata 子集、Python 字面量内嵌 JSON 的解析优先级、curl 转代码、剪贴板 / 收藏夹 / Skills 存储、URL 规范化、证书与 PE、编码嗅探、Frida 容错、重命名规则、数据迁移；
- **界面与主题**：主题对比度（WCAG AA 4.5:1）、动效启动与降级、对比页面高亮与定位、启动流程与 HTML 渲染切换；
- **入口与系统集成**：CLI 四种命名、35 个工具单启、全局热键归属、单实例锁（跨进程验证）、UAC 作业目录权限与结果回传。

测试脚本会在仓库根目录生成 `*_report.txt`，这些是运行产物，已被 `.gitignore` 忽略。提 PR 前请把它们与临时截图清理掉，或保留在工作区但不提交。

### CI

`.github/workflows/syntax.yml` 会在 push / pull request 时用 Python 3.12 对源码与测试执行 `compileall` 语法检查，并运行 `ruff check .`。完整 GUI 测试依赖 Windows 桌面与较重依赖，建议在本地或自托管 Windows Runner 中执行。

## 界面开发注意事项

- `QtWebEngine` 必须在创建 `QApplication` 之前设置 `Qt.AA_ShareOpenGLContexts`；各入口（包括测试）要自行负责；
- Windows 上 PyQt5 的槽函数若抛出未捕获异常，可能直接让进程 abort 且没有 traceback。调试时使用可见控制台，必要时安装 `sys.excepthook` / `faulthandler`；
- 多屏 DPI 不同会影响 `grabWindow` 的物理 / 逻辑像素换算，截图与取色相关改动需要真实多屏数据验证；
- 高 DPI 下 `pixmap.devicePixelRatio()` 不可忽略；截图工具统一在逻辑坐标中工作；
- 动画必须尊重 `HILLTOOLS_REDUCE_MOTION=1` 与系统「显示动画」设置；
- 全局热键仅在拥有对应工具的窗口注册（`BaseWindow.registered_hotkeys`），避免多开互相抢占；
- Python 3.12 的 `tempfile.mkdtemp` 会创建仅管理员 / SYSTEM 可继承的目录；UAC 提权作业目录必须使用普通 `os.mkdir` 并继承父目录权限，否则提权子进程写出的结果无法被普通进程读回（`test_startup_uac.py` 防回归）。

## 打包

```bat
build.bat
```

`build.bat` 使用 `venv\Scripts\python.exe -m PyInstaller`，主要参数：

- `--onefile --windowed --name HillTools`：单文件、无控制台窗口；
- `--collect-submodules tools`：页面由 `importlib` 动态导入，必须显式收集；
- `--collect-submodules winsdk`：截图 OCR 运行时需要的模块；
- `--paths .`：确保资源 / 模块在打包时可发现；
- `--exclude-module PyQt5.QtWebEngineWidgets`：控制体积，代价是打包版没有内置 HTML 预览。

注意：

- 单文件 EXE 首次启动会解压到临时目录，启动比后续慢几秒；
- 打包前确认磁盘有足够空间（产物约 120 MB，PyInstaller 中间目录会再占数百 MB）；
- 不要提交 `build/`、`dist/`、`*.spec`（已在 `.gitignore`）；
- 修改源码并准备发布时，记得重新打包后再上传 Release 产物；
- EXE 未签名时 SmartScreen 可能警告，这是预期的分发限制。

## 发布前检查清单

- [ ] `.\venv\Scripts\python.exe tests\run_all.py` 全部通过；
- [ ] `ruff check .` 通过（配置见 `ruff.toml`）；
- [ ] 检查 `git status`，确认没有 `data/`、`venv/`、`dist/`、`build/`、`.reviews/`、`.internal/` 或报告文件；
- [ ] README 截图使用合成数据，不含真实路径、用户名、Token、Cookie、私钥或业务数据；
- [ ] 新增或修改功能已同步 `README.md` / `docs/TOOLS.md` / `docs/CHANGELOG.md`；
- [ ] 如修改版本号，同步 `app_config.APP_VERSION`、README 徽章与发布 Tag；
- [ ] 如提供 EXE，确认它由当前发布源码重新打包，并在 Release Notes 说明签名与运行要求。

## 常见问题

### 为什么 `ht` 已安装，但当前终端提示找不到？

`scripts\setup_cli.py` 只向当前用户注册表写入 `Path`。已打开的 `cmd.exe` 使用旧环境副本，必须新开终端。若从其他 `.bat` 调用 `ht`，需要写 `call ht ...`，否则外层批处理会被结束。

### 为什么打包版不能预览 HTML？

默认构建特意排除了 `PyQt5.QtWebEngineWidgets` 以减小约 100 MB 体积。需要预览时请从源码运行，或自行修改 `build.bat` 移除排除项并补充 hidden import。

### 为什么部分应用无法注入 Frida？

目标进程可能缺少权限、架构不匹配，或被安全软件用户态保护拦截。先使用页面里的「自检拦截链路」排查；仅在授权的目标上操作。

### 调试时出现 `Win32 exception occurred releasing IUnknown`？

这是 pywin32 在解释器退出阶段回收 COM 对象的提示，通常不影响功能；`--windowed` 打包后没有控制台，不会显示。
