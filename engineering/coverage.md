# 功能对照与验证边界

对照 [原工作区的早版](https://github.com/AnieerLhayK/Frame-for-AI-workspace/tree/23ccbc1b69a4bcaa8515e3f3816f4cf9bf7f2787) 和 [后版](https://github.com/AnieerLhayK/Frame-for-AI-workspace/tree/02e1dda14a9d8d843509105cbe9549e4a65f74e9)。按可完成的工作归类，沿用本地入口。两个公开版本文件不完全相同，原作者的私人项目和独立个人技能未纳入。

## 使用和管理

| 原项目能力 | 本地入口 | 验证或边界 |
|---|---|---|
| 初始化、清单、路径映射、启动器 | init、setup、explain paths、ws.cmd | test_bootstrap、test_portability、test_ws2_operations，按目录使用，无需全局安装 |
| 项目注册、定位、最小上下文、领域规则 | new、link、profile、context、resume --here | test_linked_project、test_ws2_scenarios，字符预算，未依赖特定分词器 |
| 现场核验与接续建议 | resume --smart、resume --json、context | test_smart_resume，覆盖错误目录、分支隔离、任务中断、交接后进展、依据漂移、旧成果和有效约定 |
| 计划、任务登记、历史记录、待办、风险及改进项 | records、todo、today、log | test_ws2_runtime，依赖和暂停按项目隔离 |
| 项目记忆、现行决定、来源追溯 | checkpoint、decisions、register、verify | test_decision_scope、test_material_versions、test_ws2_scenarios |
| 连续工作、只读会话核对 | connect、migration、resume | test_ws2_runtime，Claude 目录名与 OpenCode 只读索引，未核验 Codex 历史聊天 |
| 平台登记、授权申请、撤销、到期 | agent list、register、request、approve、lease、validate、audit | test_ws2_operations，含 Hermes 写入审批，外部客户端自主行为不在强制边界内 |
| 委派、独立交付复核 | agent plan、start、progress、report、board、accept，另有手工 delegate | test_team、test_ws2_operations，宿主启动，按文件、会话和轮次核对，主会话独立验收 |
| 技能生命周期、依赖入口、按任务选择 | skill list、doctor、init、import、adopt、select、use、usage | test_ws2_runtime，插件目录需要核对宿主安装状态，外部工具依赖仍需实测 |
| 主版本、平台副本、版本恢复、技能组合包 | skill sync、versions、restore、bundle、pack | test_ws2_runtime、test_ws2_scenarios，禁止覆盖已漂移副本 |
| 偏好、项目记忆、通用方法和失败经验 | knowledge suggest、inbox、show、keep、approve、recall、audit、retire | test_memory、test_ws2_runtime，用户确认后限定本项目或共享脱敏文字，按来源和条件过滤 |
| 修改范围、预检、冲突保护 | changes preflight、plan、verify | test_ws2_operations，提供预检和差异，不自动合并冲突 |
| 诊断、报告、维护 | doctor、health、workflow check、report、maintenance | test_ws2_operations，报告反映记录及配置变动，成果仍须单独 verify |
| 同项目 Codex 对话协作 | sync、records、connect --upgrade | test_dialog_sync、test_parallel_io、probe_parallel 覆盖增量进展、会话归属、并发写入、文件重叠和完成通知 |
| 项目目录与已登记的 Windows 联接 | health、connect --check、resume --here | test_entry_junction 覆盖入口缺失、改指、嵌套仓库及两条路径的冲突检测 |
| Codex 收尾检查 | PreToolUse、Stop、records progress、checkpoint | test_stop_handoff 覆盖文件实际变化、遗漏交接、旧进度失效、重复事件与保底记录 |
| 备份、恢复、缓存迁移 | maintenance backup、verify、restore、cache | test_ws2_operations，恢复到全新位置，外部项目原件单独备份 |
| 区分框架与技能公开包、扫描和同步 | release preview、build、verify、sync | test_ws2_scenarios 使用本地裸 Git 仓库，不发布真实远端 |
| GitHub、WPS、已安装工具 | integration list、mcp、check | 生成配置模板、检查本机参数，未连接真实账号 |
| 通知、网关与计划任务 | integration notify、cancel、gateway-start、gateway-stop、tasks-clean | 本地通知记录和模拟进程验证，真实 Hermes、远程通知及操作系统任务清理待验 |
| 文档、质量检查与回归 | 使用手册、任务复核模板、unittest | 项目说明以中文为主，不依赖原项目双语文档结构 |

## 复测

在开发工作区根目录运行。测试会创建隔离项目。公开精简包不包含开发测试集或私人样例。

```powershell
py -3 -X utf8 -B -m unittest discover -s tests
py -3 -X utf8 -B -m unittest discover -s tests -p "test_ws2*.py" -v
py -3 -X utf8 -B tests\probe_clients.py
py -3 -X utf8 -B tests\probe_dialog_sync.py
```

最后两条适用于已安装对应 npm 客户端的 Windows。`probe_clients.py` 在临时环境检查 Codex 发现四个事件，以及 Claude Code 的 SessionStart。`probe_dialog_sync.py` 在隔离项目中使用 Codex app-server、临时信任配置和本机回环响应，检查两个已打开的对话能否相互收到进度、跳过重复更新、拦截冲突补丁，以及已有和新对话能否收到完成结果。收尾演练由脚本模拟文件变化和通过命令行补写，实际客户端负责触发 Stop 和自动续行。另测一次不补写的情况。两个检查都不调用外部模型或改变日常信任配置。

## 后台接续与故障演练

以下命令在开发副本根目录运行，创建独立临时项目。模拟事件验证命令输出和持久化行为，无法证明在线模型采用了建议。`probe_dialog_sync.py` 另测实际 Codex 客户端事件、同一对话记忆停用提示和本地回环响应。压缩与恢复来源由 `test_session_brief` 构造，未强制让在线模型触发上下文压缩。

```powershell
py -3.13 -X utf8 -B tests\probe_overnight.py
py -3.13 -X utf8 -B tests\probe_reopen.py
py -3.13 -X utf8 -B tests\probe_event_latency.py --files 2500 --trials 7
py -3.13 -X utf8 -B tests\probe_parallel.py --rounds 10 --historical 10000
py -3.13 -X utf8 -B tests\probe_checkpoint_load.py --rounds 5 --tasks 10000 --notes 1000
py -3.13 -X utf8 -B tests\probe_crash_recovery.py
py -3.13 -X utf8 -B tests\probe_capacity.py --projects 200 --tasks 10000 --memories 500 --history 5000
```

- `probe_reopen` 演练工单分析。两次交接间发布首版、替换输入与计数规则，从含空格和方括号的外部目录重新定位。核对读阶段的文件摘要、计算修订统计、拒绝覆盖、另发新版，再查未结任务与同事的草稿。独立只读助手的核算属于额外人工调度步骤，脚本不调模型。
- `probe_overnight` 以合成读书会为例，覆盖默认项目错位、长文本、过期条件和上下文预算。`probe_reopen` 以合成工单练习核对输入修订和成果保留。
- `probe_parallel` 在真实子进程中模拟三写两读，检查重复通知、任务覆盖和历史完整性。`test_parallel_checkpoints` 验证同名决定、同一交接并发重放及三方各自的交接回执。`test_git_continuity` 包含无交接换分支、跨分支复核和核验时缺失已登记材料的回归。`test_claims` 复核冲突、暂停与恢复。`test_project_updates` 检查项目和依据变更能否触达已开对话。
- `probe_checkpoint_load` 用三路同时保存新的正式交接。检查每一份交接只带一张对应回执、按会话正确归属、原有历史任务和交接原文都保留。可单独设置历史任务数和交接篇数。
- `probe_crash_recovery` 仅中止自己创建的临时进程。`test_hook_resilience`、`test_private_diagnostics` 和 `test_portable_recovery` 分别覆盖损坏降级、私人账本与异地恢复。
- `probe_event_latency` 在隔离 Git 仓库改动每五份文件中的一份，比较实际分支查询和完整状态读取、每个模拟事件的独立 Python 命令耗时并核对 Git 索引内容。
- `probe_capacity` 按合成样本测量进程内耗时与任务文件解析次数，不含 Python 启动、客户端和模型耗时。`test_prompt_advice`、`test_skill_index` 与 `test_memory` 验证按需提示、版本归属、证据与记忆撤回。

当前不做跨 AI 自动接手、全量聊天搬迁、原作者个人脱敏工具、真实私人档案或独立存储项目接入。
