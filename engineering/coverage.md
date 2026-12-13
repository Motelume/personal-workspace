# 功能对照与验证边界

对照 [原工作区的早版](https://github.com/AnieerLhayK/Frame-for-AI-workspace/tree/23ccbc1b69a4bcaa8515e3f3816f4cf9bf7f2787) 和 [后版](https://github.com/AnieerLhayK/Frame-for-AI-workspace/tree/02e1dda14a9d8d843509105cbe9549e4a65f74e9)。按可完成的工作归类，沿用本地入口。两个公开版本文件不完全相同，原作者的私人项目和独立个人技能未纳入。

## 使用和管理

| 原项目能力 | 本地入口 | 验证或边界 |
|---|---|---|
| 初始化、清单、路径映射、启动器 | init、setup、explain paths、ws.cmd | test_bootstrap、test_portability、test_ws2_operations，按目录使用，无需全局安装 |
| 项目注册、定位、最小上下文、领域规则 | new、link、profile、context、resume --here | test_linked_project、test_ws2_scenarios，字符预算，未依赖特定分词器 |
| 计划、任务登记、历史记录、待办、风险及改进项 | records、todo、today、log | test_ws2_runtime，依赖和暂停按项目隔离 |
| 项目记忆、现行决定、来源追溯 | checkpoint、decisions、register、verify | test_decision_scope、test_material_versions、test_ws2_scenarios |
| 连续工作、只读会话核对 | connect、migration、resume | test_ws2_runtime，Claude 目录名与 OpenCode 只读索引，未核验 Codex 历史聊天 |
| 平台登记、授权申请、撤销、到期 | agent list、register、request、approve、lease、validate、audit | test_ws2_operations，含 Hermes 写入审批，外部客户端自主行为不在强制边界内 |
| 委派、独立交付复核 | agent roles、delegate、delivery-audit 权限 | test_ws2_operations，实际委派由宿主启动 |
| 技能生命周期、依赖入口、按任务选择 | skill list、doctor、init、import、adopt、select、use、usage | test_ws2_runtime，插件目录需要核对宿主安装状态，外部工具依赖仍需实测 |
| 主版本、平台副本、版本恢复、技能组合包 | skill sync、versions、restore、bundle、pack | test_ws2_runtime、test_ws2_scenarios，禁止覆盖已漂移副本 |
| 公共知识、私人候选与来源管理 | knowledge suggest、inbox、approve、find、retire | test_ws2_runtime，经验要经确认，私人档案默认不接入 |
| 修改范围、预检、冲突保护 | changes preflight、plan、verify | test_ws2_operations，提供预检和差异，不自动合并冲突 |
| 诊断、报告、维护 | doctor、health、workflow check、report、maintenance | test_ws2_operations，报告反映记录及配置变动，成果仍须单独 verify |
| 备份、恢复、缓存迁移 | maintenance backup、verify、restore、cache | test_ws2_operations，恢复到全新位置，外部项目原件单独备份 |
| 区分框架与技能公开包、扫描和同步 | release preview、build、verify、sync | test_ws2_scenarios 使用本地裸 Git 仓库，不发布真实远端 |
| GitHub、WPS、已安装工具 | integration list、mcp、check | 生成配置模板、检查本机参数，未连接真实账号 |
| 通知、网关与计划任务 | integration notify、cancel、gateway-start、gateway-stop、tasks-clean | 本地通知记录和模拟进程验证，真实 Hermes、远程通知及操作系统任务清理待验 |
| 文档、质量检查与回归 | 使用手册、任务复核模板、unittest | 项目说明以中文为主，不依赖原项目双语文档结构 |

## 复测

在 GitHub 克隆的源码目录运行。测试会创建隔离项目。通过 init 安装的个人工作区和 release 生成的精简包不包含开发测试集。

```powershell
py -3 -X utf8 -B -m unittest discover -s tests
py -3 -X utf8 -B -m unittest discover -s tests -p "test_ws2*.py" -v
py -3 -X utf8 -B tests\probe_clients.py
```

最后一条只适用于已安装对应 npm 客户端的 Windows。本机临时配置、临时项目和回环地址用于核验 Codex 对三个事件的发现，以及 Claude Code 的 SessionStart。它不调用模型，也不替用户信任脚本。事件的写入、冲突和中断另有合成输入测试。

当前不做跨 AI 自动接手、全量聊天搬迁、原作者个人脱敏工具、真实私人档案或独立存储项目接入。
