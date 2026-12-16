# 贡献指南

感谢你愿意改进 HillTools！无论是修复缺陷、补充工具、完善文档，还是提供使用反馈，都很有帮助。

## 开始之前

- 提交较大的功能或重构前，建议先开一个 Issue 说明目标和方案，避免重复劳动；
- 小型文档修正、测试补充和明确的缺陷修复可以直接提交 Pull Request；
- 参与本项目即表示你同意以 [MIT License](../LICENSE) 授权你的贡献，并遵守 [行为准则](CODE_OF_CONDUCT.md)；
- **不要公开提交安全问题**，请按 [SECURITY.md](SECURITY.md) 私下报告。

## 开发流程

1. Fork 仓库并创建分支，例如 `fix/json-tree-copy` 或 `feat/new-tool-name`；
2. 按 [开发指南](../docs/DEVELOPMENT.md) 初始化环境；
3. 修改代码并补充对应测试；
4. 本地运行全部测试；
5. 确认 `git diff` 不包含无关改动、用户数据或截图临时文件；
6. 提交 PR，说明变更动机、实现方式、测试结果和界面截图（若适用）。

```bat
py -3.12 scripts\setup_venv.py
.\venv\Scripts\python.exe tests\run_all.py
```

## Pull Request 清单

- [ ] 已关联相关 Issue（若有）；
- [ ] 新功能或缺陷修复包含可复现的测试；
- [ ] `tests\run_all.py` 全部通过；
- [ ] 没有提交 `data/`、`venv/`、`dist/`、`build/`、`.reviews/`、`.internal/`、`*_report.txt`、真实日志或凭据；
- [ ] 界面截图使用合成演示数据，不暴露用户名、真实路径、Token、Cookie、私钥、进程列表或业务数据；
- [ ] 必要时同步更新 README、工具手册或 CHANGELOG；
- [ ] 变更保持聚焦，不混入格式化整个仓库等无关修改。

## 代码风格

- Python 3.12，UTF-8 编码，4 空格缩进；
- 沿用项目现有的命名与中文业务注释风格；提交信息建议使用简洁的中文或英文，说明「做了什么」与「为什么」；
- 纯算法尽量放进 `tools/*_core.py` 或其他无 Qt 依赖的数据层模块，便于脱离 GUI 测试；
- 界面颜色通过 `app_theme.COLOR_*` 在运行时读取，不要写死只适配单一主题的颜色；
- 涉及系统修改、进程控制、注册表或文件批量操作的逻辑，优先考虑失败回滚、备份与二次确认；
- 不要引入遥测、静默上传用户数据或未在文档与界面中说明的联网行为。

## 新增工具

请先阅读 [开发指南 · 新增一个工具](../docs/DEVELOPMENT.md#新增一个工具)。至少需要：

1. 页面模块与纯逻辑数据层分离；
2. 在 `app_config.TOOL_LIST` 注册；
3. 为命令行启动补别名或验证现有名称模式可解析；
4. 通过 `tests\test_cli_all_tools.py` 与全量页面回归；
5. 更新 README 的分类表和 `docs/TOOLS.md`。

## 界面截图与隐私

HillTools 有不少工具会接触本机真实信息（进程、服务、启动项、剪贴板、便签、证书、路径等）。提交截图、测试报告或 Issue 附件前，请：

- 使用合成文本、示例 URL 和虚构数据重新截图；
- 对确实必须展示的日志进行脱敏；
- 不要上传整个 `data/` 目录或 `%APPDATA%\HillTools`；
- 不要附上真实私钥、密码、访问 Token、Cookie、会话信息或未公开的业务响应。

## 反馈缺陷

使用 Bug Report 模板并尽量提供：

- HillTools 版本（界面左下角或 `APP_VERSION`）；
- Windows 版本与位数；
- 复现步骤、期望结果与实际结果；
- 是否以管理员身份运行；
- 必要的错误文本或脱敏截图。

遵守 [行为准则](CODE_OF_CONDUCT.md)，共同维护友善、具体的协作氛围。
