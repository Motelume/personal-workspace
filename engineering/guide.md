# 个人工作区 2.0 使用手册

## 先从一件正在做的事开始

在工作区根目录打开 PowerShell。以下以“期末论文”为例，把项目名和目录换成自己的。`setup` 可重复执行，本机首次需要创建同级的私人目录。已有工作区不要重新初始化。

```powershell
.\ws.cmd setup
.\ws.cmd summary
.\ws.cmd link 期末论文 "原来的论文目录" --workflow brief
.\ws.cmd connect 期末论文
```

先看预览，确认是这个项目，再用 `.\ws.cmd connect 期末论文 --apply`。只接 Codex 可加 `--client codex`，只接 Claude Code 可加 `--client claude`。已有工作区内部项目可以跳过 link。接入会将原配置备份到私人目录，请保护这个目录，备份可能包括原配置中的敏感值。接入前后在项目里检查 Git 差异，不要提交含个人路径的接入配置。未接入的目录没有全局监听器。

接入后在原项目中重开客户端，信任自己核对过的项目和钩子。用 `/hooks` 核对加载情况。先在新对话说“继续这个项目”。确认它读了正确的目录、有效决定和凭据。`connect 期末论文 --check` 只检查本地文件，实际触发要看客户端。客户端不支持钩子时，用项目指令中的命令启动接续。

```powershell
.\ws.cmd context 期末论文 --task "论文图表" --budget 2400
.\ws.cmd resume 期末论文
.\ws.cmd verify --history --project 期末论文
.\ws.cmd workflow check --project 期末论文
```

`context` 的上限以字符计。摘要被截短或标有“待核对”时打开完整交接。`verify --history` 同时检查旧版完整性和当前适用性。旧版有指纹也可能已经采用旧口径。决定需要长期遵守时使用 `checkpoint --decision-key`，同键新值取代旧值。具体参数见根目录 README。

## 一项工作如何记完

```powershell
.\ws.cmd today
.\ws.cmd records list --project 期末论文
.\ws.cmd records start "复核第一章" --project 期末论文 --kind 审校
```

后续把“编号”替换为返回的 task 编号。有客户端事件提供的会话别名时，按提示加 `--agent` 与 `--session`，避免为自动任务重复登记。普通 Shell 命令难以判断是否会改文件，可能提前创建记录。若本机钩子没有触发，请照常使用工作记录命令。

```powershell
.\ws.cmd records plan 编号 --text "先核对引用，再重算图表"
.\ws.cmd records progress 编号 --text "引用核对完毕" --next "重算图表"
.\ws.cmd records check 编号 --text "记录实际执行的检查及结果"
.\ws.cmd checkpoint --project 期末论文 --record 编号 --done "完成内容" --checked "实际验证结果" --next "下一步"
.\ws.cmd records finish 编号
```

任务未完成用 `records pause` 或 `records wait 编号 --text "等待条件"`，继续时用 `records resume`。`records show 编号` 展示时间线。`records list` 可按 `--date`、`--agent`、`--kind` 和 `--state` 过滤。交接被中断时，先查任务和工作稿，再用 `verify --handoff` 核对已保存的依据。Stop 只标记待核实，不会凭聊天内容猜测结果。

私人事项可用 `todo add "等回执" --project 期末论文`。同一项目中用 `--after 前一编号` 登记依赖，完成前项后再 resume。用 `--kind 风险` 或 `--kind 改进` 登记专门的任务。区分项目暂停与单项任务暂停。项目用 `state 项目名 --set paused --reason "条件"`，只在确定要改变项目状态时使用。

## 个人技能库

```powershell
.\ws.cmd skill list
.\ws.cmd skill doctor
.\ws.cmd skill select "论文图表" --project 期末论文
.\ws.cmd skill adopt --client codex
.\ws.cmd skill versions 技能名
.\ws.cmd skill usage
```

- 用户添加的独立技能放在 `skills/`，原调用位置保留为受控副本。平台自带和依附插件的入口保留原位置。插件缓存只代表文件可见，调用前按客户端实际可用清单核实。
- `list` 与 `doctor` 每次重新发现常见安装目录。`adopt 名称 --client claude` 可以只收录一项。外部文件夹用 `import --source 文件夹`。用 `init 名称 --description "用途"` 建立新技能。预览无误后加 `--apply`。
- 在个人库里编辑文件，用 `update 名称 --apply` 记录新版本。`sync 名称 --client codex --apply` 将主版本发到客户端目录。若原位置独立改过，先对比两份内容，按需用 `update 名称 --source 文件夹` 收录。`restore 名称 --version 恢复点 --apply` 可恢复已核验的版本，再显式同步需要的客户端。
- `disable` 和 `enable` 控制工作区推荐，不卸载宿主技能。`profile 项目名 --add skills 技能名` 为项目指定技能，`catalog usage skills 技能名` 查配置引用。实际使用后 `skill use 技能名 --project 项目名` 记录次数。用 `skill bundle --include 甲 --include 乙 --apply` 建立私人组合包。对外分发另用 `release`。
- 新旧 Skill 都在盘点范围内。不检索过去的聊天，不从缓存恢复已卸载工具。仅当你确认要把某个来源作为个人版本时执行收录。跨平台使用同一个技能之前检查依赖、授权和宿主兼容性。

## 只读助手和修改范围

`agent list` 查看平台上限，`agent roles` 查看角色。外部项目可指定 `--path src`，内部项目改动限定在 `work`。下面的会话名仅用于说明，接入的会话用客户端给出的别名。

```powershell
.\ws.cmd changes preflight --project 期末论文
.\ws.cmd changes plan --task 编号 --path work
.\ws.cmd agent lease codex --task 编号 --session 主会话 --permission write --path work
.\ws.cmd agent delegate claude --task 编号 --session 助手会话 --role reviewer --parent 主授权编号
.\ws.cmd agent validate 主授权编号 --task 编号 --session 主会话 --permission write --target work/file.txt
.\ws.cmd agent audit --task 编号
.\ws.cmd changes verify --task 编号
.\ws.cmd agent revoke 主授权编号
```

先做变更核对，再保存最终交接。委派命令登记只读范围并返回职责，实际启动由宿主完成。用[复核单](../templates/review.md)交回结果。两名只读助手的上限按主任务计算。任务暂停、关闭、到期或撤销后重新申请。Hermes 写记录和环境变更采用 `agent request` 与 `agent approve 授权编号 --confirm`。授权表是协作规则，本机用户仍能直接执行系统命令。只对可辨认结构化编辑进行目标核对，无法按 Shell 命令推断全部效果。

## 知识、迁移和恢复

具名决定可成为私人候选。Agent 另可用 `knowledge suggest "通用方法" --topic 图表 --project 期末论文 --source HANDOFF.md` 提交。查看 `knowledge inbox`，核实来源并删去项目细节，再用 `knowledge approve 编号 --text "已审核的方法" --topic 图表 --confirm` 共享。其他选择包括 reject、list、find 和 retire。共享版本只包含确认过的方法和主题，依据留在私人目录。

首次接入默认对照 Claude Code 的会话文件名和 OpenCode 的索引，可用 `--skip-sessions` 跳过。不会导入聊天。搬家前执行 `migration check 项目名 --save`、`connect 项目名 --remove`，再搬目录，用 `link 项目名 "新目录" --replace` 更新，执行 `migration check 项目名` 比较，最后重新 connect。未核验不能当作恢复成功。客户端目录命名可能有碰撞，应在原客户端确认。项目接入文件被独立修改时会保留现状并停止自动撤销，先核对差异。

`maintenance backup` 预览，追加 `--apply` 生成带指纹的私人包。`maintenance verify 备份编号` 核验后用 `maintenance restore 备份编号 --dest "独立空位置" --apply` 恢复到不存在的新目录。恢复不继承授予的权限或原机外部目录关联。原项目源码、Git 历史、客户端配置、工作区 .local 下自行存放的文件及缓存另行备份。`maintenance cache --apply` 只把工作区缓存隔离到备份区。

## 本机服务与分发

`integration list` 列出 GitHub、WPS 和本机 MCP 模板。用 `integration mcp github --apply` 生成含占位符的本机配置。`integration check github` 只检查环境变量或程序。`integration notify "复核完成" --seconds 120 --apply` 设置本机提醒，`integration cancel 计时编号` 取消。`--quiet` 只写通知记录。`gateway-start`、`gateway-status` 和 `gateway-stop` 管理由工作区启动的本地网关，变更操作均需 `--apply`。

`release preview` 看公开候选。`release build --apply` 生成框架包，另加 `--skill 名称` 单独生成技能包。`release verify 编号` 核验指纹。`release sync 编号 --dest "新位置" --apply` 解包到新目录。只有同时明确指定 `--push` 和 `--remote` 才尝试发布到独立分支。公开前人工核对每一份文本，自动检测只能识别一部分凭据和私人路径。

`report refresh` 生成本地报告，`report status` 看时效，`health --clients` 查当前异常。`explain` 可查模块入口。遇到错误先核对目标和原始证据，再继续操作。
