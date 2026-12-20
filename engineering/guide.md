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

项目位于 Git 附加工作树时，`link` 仍指向实际开发目录。若接入提示 Codex 需要主检出目录，请先在开发目录运行 `git worktree list` 核对路径。在工作区执行 `.\ws.cmd connect 期末论文 --codex-root "同一仓库的主检出目录"`，确认预览后在同一命令末尾加 `--apply`。仅 Codex 的 `.codex/hooks.json` 放在主检出目录。项目指令和 Claude Code 配置留在开发工作树。主检出目录及其他工作树的事件会跳过。若此前已在附加工作树安装旧配置，先核对文件，再用 `.\ws.cmd connect 期末论文 --remove` 撤销接入，保留项目记录。

接入后在原项目中重开客户端，信任自己核对过的项目和钩子。用 `/hooks` 核对加载情况。先在新对话说“继续这个项目”。确认它读了正确的目录、有效决定和凭据。`connect 期末论文 --check` 只检查本地文件，实际触发要看客户端。客户端不支持钩子时，用项目指令中的命令启动接续。

```powershell
.\ws.cmd context 期末论文 --task "论文图表" --budget 2400
.\ws.cmd resume 期末论文
.\ws.cmd verify --history --project 期末论文
.\ws.cmd workflow check --project 期末论文
```

`context` 的上限以字符计。摘要被截短或标有“待核对”时打开完整交接。`verify --history` 同时检查旧版完整性和当前适用性。旧版有指纹也可能已经采用旧口径。决定需要长期遵守时使用 `checkpoint --decision-key`，同键新值取代旧值。具体参数见根目录 README。

### Windows 上保留原有的 Codex 项目入口

如果 Codex 已经在使用另一个项目目录，可以把该入口设置为直接指向实际工作树的 NTFS 目录联接。先保留原目录内容和 Git 元数据，确认入口中没有需要保留的文件。`workspace.json` 的 `locations` 仍登记实际开发目录，`junctions` 用同一项目名登记入口绝对路径。两条路径访问同一份文件，在其中一处修改或删除文件会影响另一处。不要将入口当成独立副本或备份。

工作区逐次检查入口的类型、直接目标和实际目录。只接受明确登记且直接指向对应工作树的目录联接。若入口改指其他地方，先核对真实位置。用项目指令中的命令前缀，在入口和实际开发目录分别运行 `sync --here`、`resume --here`，确认显示相同的项目和分支。两个入口共用任务、交接和文件冲突检查。旧对话的工作目录不会随项目分组自动迁移。

解除项目关联或更换实际目录时，工作区会清除对应入口登记。恢复备份时不会沿用旧机器上的这两项路径设置。这些操作不会删除 Windows 上的目录联接或它指向的开发文件。

移动目录后，先在工作区根目录运行 `.\ws.cmd health`，再运行 `.\ws.cmd connect 期末论文 --check`。实际目录缺失、已登记入口消失、被换成普通目录或改指其他工作树时会报告问题。先核对项目名、实际文件和 Git 分支。检查命令不会重建目录或改写联接。

## 同一项目的多个 Codex 对话

在同一已接入目录中打开两个对话，可以让一个对话核对引用，另一个重算图表。项目指令要求每轮先查看同项目任务，关键节点登记进度。其他对话看到的是任务目标、状态、最近进展、文件、核验结果和下一步。历史任务只反映当时情况，继续开发前以最新交接和实际文件为准。普通问答没有项目记录，聊天正文和未保存的想法不会同步。

首次接入已包含此功能。旧接入在工作区根目录先预览 `.\ws.cmd connect 期末论文 --upgrade`，确认后追加 `--apply`。仅升级受管的 Codex 项目指令和钩子，保留首次备份。检测到用户后续修改就停止。重开项目，在 `/hooks` 中核对并信任指向本工作区的四个动作。

- `SessionStart` 核对项目、交接、成果、约定和当前任务，附其他对话未结束的任务及最近三项完成记录。压缩或恢复会话时，若宿主给出 `compact` 或 `resume`，会重点核对本对话的进展、约束及下一步。过长的约定和行动只给原文入口。总预算 2200 字。工作区路径过长时从项目 AGENTS.md 取命令前缀，给其他会话的风险提示留出空间。恢复时对比此前的已读位置，首次未能完整显示的普通进展会在后续事件补发。超大记录按编号查 `records show`。需要全貌时看 `sync`。
- `UserPromptSubmit` 检查上次以来的变化。`PreToolUse` 核对写入目标和任务冲突，并再次同步进度。空闲对话不会被唤醒。每次最多五条短摘要，剩余项目留待后续事件。普通问答不会创建任务。连接回执不全或账本异常时，常用只读查询仍可使用，无法核实的编辑先停下，请运行 `health`。
- `Stop` 检查本轮改动是否已留下交接。进行中和待核对的任务会保护已声明或能识别的编辑目标。同一文件有冲突时，结构化编辑会被拒绝并带上原任务编号。不同文件可以并行修改。确认停止编辑后用 `pause`、`wait` 或验证后的 `finish` 释放。恢复任务会重新检查重叠和同名竞领。多个会话使用相同任务标题时，须明确各自独立的文件范围。自动创建的通用标题不单独判作冲突。旧对话中断时按下文的接手流程核对。
- 钩子未受信任时，项目指令仍要求每轮运行 `sync` 和登记进展。自动拦截依赖客户端加载钩子。Shell 命令的写入目标可能无法识别，请先声明文件并复核差异。文件保护只协调同一登记项目的 Codex 任务，不覆盖手动编辑、其他客户端或未接入的工作树。

工作区根目录可随时查看，以下检查不占用文件。在项目目录使用项目指令给出的命令前缀，加 `--here` 可核对当前目录。

```powershell
.\ws.cmd sync 期末论文
.\ws.cmd sync 期末论文 --path work/chapter.md
```

用当前对话自己的启动提示或终端里 `sync` 显示的参数登记任务。先确认本对话尚无未关闭任务，再按下例替换别名和编号。`start`、`plan` 和 `progress` 都能使用 `--path`。相对路径从登记目录算起，多个文件重复指定，重新传入会替换计划清单，省略时保留。此前尝试编辑的文件仍受保护。不要复制别人的会话参数。

```powershell
.\ws.cmd records start "核对引用" --project 期末论文 --agent codex --session 本对话别名 --path work/chapter.md
.\ws.cmd records progress 编号 --text "已核对前五条" --next "检查第六条页码"
```

进度来自私人任务记录。同一项目的其他 Codex 对话可见，勿写入密钥、聊天原文或无关隐私。每个项目最多记住 64 个对话的送达情况，每次同步最多处理 128 项。私人缓存保留会话摘要、任务与已提示记忆的编号、版本和建议摘要，不保留提示词。清除缓存后可能再次看到旧提醒。计划范围最多 32 个文件，结构化编辑的额外跟踪见下方中断流程。

新登记的 Codex 计划和核验各自记录当时的 Git 分支标记。即使没有正式交接，换到同一提交的不同分支，或在游离 HEAD 状态切换提交，也会提示重新核对。更新计划不等于重新核验。应核对分支后分别用 `records progress 编号 --text 进展 --next 新计划` 和 `records check 编号 --text 实测结果`，再按需发布或收尾。同一分支正常提交不会单独使任务核验失效，声明文件、依据和正式交接的检查仍然生效。新复核轮次也绑定分支。旧任务缺少分支标记时不能回推当时分支。核验时如出现项目依据无法完整读取的提示，记录会保留。恢复后重新核验，再关联发布或收尾。

收到“旧计划需要核对”的提醒时，先看 `resume 项目名 --here --smart`。项目文件、分支、提交或正式版本变动可以独立于任务进展触发提醒。启动和提交消息时还会核对最近交接声明的文件、最新一组交付凭据的材料与输出。日常提醒各检查前 64 项的文件标识、长度、修改时间和链接数，限 32 个正式版本及 4,194,304 字符以内的交接文件。超出时会提示完整核验。元数据相同的变更可能漏报。需要据此作判断时，使用 `verify --handoff --project 项目名` 和 `verify --history --project 项目名` 检查文件内容。

## 一项工作如何记完

```powershell
.\ws.cmd today
.\ws.cmd records list --project 期末论文
.\ws.cmd records start "复核第一章" --project 期末论文 --kind 审校
```

后续把“编号”替换为返回的 task 编号。有 `CODEX_THREAD_ID` 时，`records start 标题 --agent codex` 自动绑定本对话。`import`、`register`、`checkpoint`、`publish` 可自动关联该项目中本对话的唯一进行中任务。暂停、等待或上轮已停止时先读 `records show 编号`，确认继续后 `records resume 编号`。如有人改过同名约定，先读 `decisions 项目名`，核实后用 `records progress 编号 --text 核对结果 --next 新计划` 留下依据。多写者提交相同交接会检查原有记录及任务回执。缺回执时按提示补进展，勿直接重复发布。

`records start` 或 `records progress` 加 `--requirement "本轮只在副本试验"` 可保存最多 100 字的临时要求。`--clear-requirement` 主动解除，完成后自动清除，不作为长期规则。

有客户端事件提供的会话别名时，先用 `.\ws.cmd records list --project 期末论文 --agent codex --session 会话别名` 查本次对话。按启动提示替换客户端和别名，确认没有本会话的未关闭任务，再用相同参数新建任务。不要认领其他对话的记录。常见 Git 只读查询和接续命令会跳过自动登记，复杂 Shell 命令仍可能提前创建记录。若本机钩子没有触发，请照常使用工作记录命令。

```powershell
.\ws.cmd records plan 编号 --text "先核对引用，再重算图表"
.\ws.cmd records progress 编号 --text "引用核对完毕" --next "重算图表"
.\ws.cmd records check 编号 --text "记录实际执行的检查及结果"
.\ws.cmd checkpoint --project 期末论文 --record 编号 --done "完成内容" --checked "实际验证结果" --next "下一步"
.\ws.cmd records finish 编号
```

任务未完成用 `records pause` 或 `records wait 编号 --text "等待条件"`，继续时用 `records resume`。`records show 编号` 展示时间线。`records list` 可按 `--date`、`--agent`、`--kind` 和 `--state` 过滤。交接被中断时，先查任务和工作稿，再用 `verify --handoff` 核对已保存的依据。

### Codex 自动检查交接

已启用工作区钩子的项目无需另行配置。Codex 每轮结束时比较可核对文件的指纹。最后一次变化后，`records progress 编号 --text "本轮进展和实际验证情况" --next "下一条动作"` 或关联本任务的 `checkpoint --record 编号` 都能满足检查。只写计划、只记验证结果或沿用以前的下一步，仍可能漏掉本轮进展。普通问答和文件没有实际变化的尝试不会触发补写。

发现缺口时，工作区先在本任务记录中留下新增、修改或删除的文件，再请求 Codex 自动继续一次，只补本任务的进展和下一步。这可能多用一次模型续行的额度。补写的摘要可从 `sync` 查到，不覆盖项目的正式交接，不会自动确认验证通过或关闭任务。若客户端无法继续或无权写入，保留文件变化和待核对提示，不循环重试。主动暂停、等待、完成会保留可核对的文件变化，不会重开任务。

一次最多观察 520 个目标。自动检查对每份至多 4 MiB 的普通文件核对内容，更大的文件在显式核验、接手或收尾时分块读取。Shell 操作依赖预先声明的 `--path`。未知路径、链接、超限目标或未收到 `Stop` 时须按中断流程核对。文件发生变化无法证明变化由谁写入，也无法保证进展描述准确。

在提供 `CODEX_THREAD_ID` 的终端中，已绑定的 Codex 任务只能由相应对话登记或更新。其他对话可读，确认原会话停止后按下方接手流程转交。此检查用于防止误操作，普通终端仍由本机用户管理。请把每次任务写入单独作为一条命令执行。

在 Windows 隔离终端里，钩子会为即将写入的会话在私人 `cache/task-writes` 下准备一次性空文件，便于主机读取原子替换后的任务记录。`health` 会提示非空暂存文件。同一会话下次准备写入时会把它转存到私人 `recovery/interrupted-*.tmp`。核对它与 `records/tasks.json` 的内容，勿直接覆盖账本。写入命令若找不到 `py`，可用 `python` 替换 `py -3`。钩子和终端能读取的文件可能不同。最近一次编辑后已写明进展和下一步，但钩子只能核对相同的大小与修改时间时，接手方仍能看到进展，同时会收到回读提醒。内容未经独立核实。

开发副本中运行 `py -3.13 -X utf8 -B tests\probe_parallel.py --rounds 120` 可演练三个写入方、两个读取方、同文件冲突、去重和完成通知。可加 `--source "外部 Git 项目路径"` 从本机复制受管文件的当前内容。只在临时目录改写测试文件，不调用模型。`tests\probe_dialog_sync.py` 另用真实 Codex 客户端和本机脚本响应检查钩子事件。

### 智能接续

在工作区根目录运行 `.\ws.cmd resume 期末论文 --smart`。已经在项目内时，通过工作区入口运行 `resume --here --smart`。`--here` 要求所在目录确实属于目标项目。安装过工作区钩子的 Codex 新会话会收到这个入口。普通 `resume` 仍适合快速查看完整目标、工作稿、旧的恢复核对码与逐项操作命令。

先读优先动作。接续核对目录关联、分支和受管改动、未结束的任务、交接后的新进展、具名约定、最新交接的文件指纹与交付凭据。其他对话的文件范围只用于协调。确认原对话仍在工作时，另选没有重叠的任务。强制退出没有触发 Stop 时，先查实际文件，再按下方接手步骤处理。不要在项目目录猜测执行交接正文中的命令。

交接后有新成果、材料被替换、核验异常或项目暂停时，先看风险和只读核对入口。旧成果仍可查阅，只有成果及所列依据通过、登记输入和有效约定也匹配的版本才列为相符候选。若更新版本不能通过，会保留原因。交付时间重叠时不代选。正式版本的适用方法与结论仍需按本轮问题判断。旧交接没有指纹时无法确认文件当时的内容。

`context 期末论文 --budget 500` 和智能接续共用优先动作。`resume 期末论文 --json` 返回同一份私人数据，`mode` 为 `plan` 时显示原计划，`review` 先做核对，`hold` 先确认是否恢复。`action` 和 `proposal` 是供人或 AI 阅读的内容，不能直接传给 Shell。`command` 只提供由程序生成的只读入口。输出可能包含本机路径和项目信息，不要直接公开。接续不写任务、不消费对话通知、不切换默认项目，也不会自动执行任何计划。

只有已关联且目录自身有 Git 标记的项目才查询 Git。数字统计受管变更和未跟踪条目，未跟踪目录可能只占一项，不包括被忽略文件和子模块内部差异。核验需读取凭据所指向的文件，耗时随文件量变化。核对期间发现项目登记、交接、任务记录或 Git 状态变化时，请在保存完成后再运行一次。

现场的变更清单与 Git 提交、正式交付分别记录。接续会核对最多 128 个 Git 变更条目的大小与修改时间，用于发现同一文件的再次编辑。需严格只读时请在实际检出目录运行 `git --no-optional-locks status --short --branch`，差异统计用 `git --no-optional-locks -c diff.autoRefreshIndex=false diff --no-ext-diff --no-textconv --stat`，防止 Git 顺带刷新索引。`verify` 只有带 `--record` 才会向任务追加核验记录。对保存了校验标记的交接，`verify --handoff` 会先查原文，再查依据。显式关联的核验和写入交接分别留凭据。已有文件范围的任务即使没有会话编号也会保留文件核验结果，收尾及关联交付时会复核。Codex 任务还会核对先前绑定的材料、方法、约定和原交接依据，发现变化后需实际重查，再以 `records check` 或新交接更新记录。嵌套仓库和其他工作树需单独核对所属项目，勿套用外层项目的任务和权限。

### 新会话接手续做

在项目目录按项目指令运行 `resume`。如果前一次写入后额度用尽或程序退出，可能仍显示“进行中”。这也可能表示另一会话仍在运行。先查 `records show 编号`、实际工作稿和 Git 差异，确认原会话已停止。尚未落盘的聊天和想法无法恢复。

在同一客户端的新会话中，按启动提示取得会话别名，在工作区根目录使用下面的命令。把项目名、任务编号、客户端、别名、核对码和核对结果换成实际值。核对码来自最近的 `records show`。新会话第一次写入前完成接手，避免重复登记。

```powershell
.\ws.cmd records show 编号
.\ws.cmd records recover 编号 --project 期末论文 --agent codex --session 新会话别名 --seen 核对码 --confirm-stopped --text "旧进程已退出，核对了草稿和测试差异"
```

任务记录或可核验文件又有变化时，需要重新核对。新会话已有未结任务、旧任务已暂停或有单独授权记录时，不能直接转交。原会话仍在时不要接管。没有客户端别名时，先看现有记录，独立检查文件，按实际验证结果手动记进展和交接。不要猜测会话别名。

每项 Codex 任务常规记录 8 个结构化编辑目标，并对额外至多 512 个目标保存相对路径和首次尝试前的文件状态，支持中文、空格和长路径。旧版只有摘要的目标需要用 `records plan 编号 --text 说明 --path 路径` 补齐。文件大于 4 MiB、链接、不可读取的目标及 Shell 命令的具体影响须另行检查。摘要中的差异只表明当前文件与先前不同。日志不会保存命令正文、补丁内容、聊天或原始会话 ID。再次写入或接手后需重新记录验证结果，核实完成后再 `records finish`。

私人事项可用 `todo add "等回执" --project 期末论文`。同一项目中用 `--after 前一编号` 登记依赖，完成前项后再 resume。用 `--kind 风险` 或 `--kind 改进` 登记专门的任务。区分项目暂停与单项任务暂停。项目用 `state 项目名 --set paused --reason "条件"`，只在确定要改变项目状态时使用。

## 今天可以推进什么

`.\ws.cmd today` 先核对每个项目的交接、任务、Git 和交付凭据，再分组列出优先动作。`list --state active` 只筛选登记状态，不能代替接续前的核验。新建项目会登记为进行中。旧项目可通过 `list --state unregistered --next` 单独查看。只有确认后才用 `state 项目名 --set active`、`--set paused` 或 `--set done` 修改登记。

最近交接的下一步如果明确以“工作已暂停”“等待用户确认”“等待其他对话”或“取得回执”等条件开头，智能接续先提示核对。这个判断只识别部分常用句式，不会修改登记状态。长期暂停时建议同时设置项目状态。等待单个事项时，可用 `records wait 编号 --waiting-for materials --text "等两份原表"`。`user` 表示等待用户决定，`dialog` 表示等待其他对话，`todo wait` 同样适用。等待或暂停的任务会释放登记的编辑范围，恢复时重新检查。

## 中断后的核对

在原对话写入文件后，即使没有收到 Stop，`sync`、自动通知、`resume --smart`、`context` 和任务列表也会核对最新可观察差异。看到“待补交接”时先运行 `records show 编号`。未观察到变化时，工具可能只知道发生过写入尝试。过往计划只供追溯。对话确认新状态后，用 `records progress 编号 --text "实际进展" --next "新动作"` 或 `checkpoint --record 编号` 更新。普通 `records check` 只登记验证结果。

核对码覆盖任务记录、可检查的结构化目标、已登记的计划文件和本轮观察的文件。Shell 只有提前声明的路径可以逐项比较。Shell 尝试范围累计最多 32 个目标，手工计划可声明至多 32 项，变更计划依然保留此前实际尝试过的目标。检查后如果可核对的文件发生变化，先重新查看变化再接手或收尾。文件差异不能单独证明写入者、操作成功或旧对话已经停止。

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

### 增量盘点与选择

`skill list`、`scan`、`select` 和 `similar` 在调用时发现本机入口，无需常驻服务。首次盘点会读取文件，之后按大小、时间和文件标识复用未变文件的指纹。扫描记录位于私人数据的 `cache` 下，按主目录区分。主声明与调用策略每次重读。`scan` 比较上一次成功保存的盘点，`scan --full` 强制重算。恢复时间戳、同尺寸覆盖等情况用 `doctor` 深查。导入、版本更新、备份与同步独立核对完整目录。

```powershell
.\ws.cmd skill scan --json
.\ws.cmd skill list --category 设计
.\ws.cmd skill similar
.\ws.cmd skill select "审校论文和图表" --project 期末论文
.\ws.cmd skill group 写作 --include 甲 --include 乙
.\ws.cmd skill group 写作 --include 甲 --include 乙 --apply
.\ws.cmd skill select "校对" --group 写作 --project 期末论文
.\ws.cmd skill use 甲 --project 期末论文 --result verified
.\ws.cmd skill usage --project 期末论文
```

将甲、乙替换为清单中的技能名或入口编号。组合同名保存会替换成员清单，`skill group 写作 --remove --apply` 只移除该组合。使用 `skill group 写作` 检查入口是否缺失、停用或版本有变化。组合只关联入口，不会替你安装、启用或执行技能。

盘点包括个人库、Codex、Claude、Agents 的常规目录、Codex 内置技能和两种客户端的插件缓存。按约定查找 `subskills` 或 `skills` 下最多三层子技能，跳过依赖目录。内置、插件及子技能只登记声明和调用策略指纹。插件缓存不能证明已启用，需按宿主可用清单核对。`similar` 依据同名、声明正文和词项重合度找候选，不会自动合并。推荐结合任务词、用途、项目配置和同版本验证记录。显式技能须点名，停用项不推荐。`skill use` 只记录你提供的使用事实，`verified` 和 `failed` 表示核验结果，缺省为未核验。不会从原始聊天推断使用次数。

### 当前会话究竟能用什么

`skill list --json` 区分发现来源、安装、个人库、版本、调用限制和本次可用状态。传入当前宿主实际列出的技能名或入口编号，例如 `skill select "排版" --project 期末论文 --available 入口甲 --available 入口乙`。同名多版本时指定准确入口。未提供宿主清单时可用性未知。提供清单后，只列其中的明确匹配，个人库偏好和历史效果可沿用到同名、同指纹的受管副本。新发现的未核验包不据此认定版本相同。

自动提示只在提交任务时按需匹配，整个建议最多 200 字，最多一条有明确适用条件的记忆、一项 Codex 本地技能和两种可选的只读复核角色。候选只检查常规安装目录排序靠前的 64 项，跳过过大声明、显式调用项、插件缓存及分数相同的首选。完整盘点仍用 `skill scan`。`select` 和 `similar` 不会消耗相对上次盘点的变更。项目显式 `profile 期末论文 --clear skills --clear roles` 后不再主动推荐对应类别，`--inherit skills` 或 `--inherit roles` 恢复继承，显式查询仍可用。

实际使用后可用 `skill use 入口编号 --project 期末论文 --version 版本 --result verified --evidence-task 任务编号`，按 `skill list --json` 的当前版本和本项目已完成的任务填写。任务关联可回查结果，无法证明技能自动执行过。不要仅凭推荐登记使用。

## 按任务安排复核

`agent plan` 根据目标中的关键词、文件数量和项目流程给出角色建议。单文件改字通常独立完成。涉及隐私、交付、多个职责或多份文件时，按需建议一至两名助手。`--limit 0` 可以在安排前选择独立完成。预览只读。已登记为进行中的 Codex 项目可把计划保存到当前会话的任务。

```powershell
.\ws.cmd agent roles
.\ws.cmd agent plan "复核论文引用和数据依据" --project 期末论文 --path work/chapter.md
.\ws.cmd agent plan --task 任务编号 --limit 1 --minutes 30
.\ws.cmd agent plan --task 任务编号 --limit 1 --minutes 30 --apply
.\ws.cmd agent board --task 任务编号 --json
```

请用已绑定主会话的 `records start` 返回值替换任务编号。若自动登记的任务标题太笼统，可在预览和保存时用 `agent plan "复核数据依据" --task 任务编号` 指明具体目标。任务要声明计划文件，也可在 `agent plan` 中重复指定 `--path` 补齐，最多 32 个。示例的单助手名额和 30 分钟时限在保存时也要提供。默认上限为两名、60 分钟。未启用子任务或只需自己完成时，停在预览即可。工作区不会在后台发起模型请求，时限约束报告和验收，不能替宿主关停进程或计算额度。

主会话完成编辑后，让宿主按分工中列明的职责和路径启动助手，对应文件应已存在。助手只读，不执行项目脚本。真实客户端优先使用 `sync` 显示的会话别名。若宿主只把答复返回主会话，给每名助手分配不同的独立别名。用实际收到的内容替换示例，`--confirm` 表示主会话核实并转录。助手直接交回时省略 `--confirm`。别名用于对照记录，不是操作系统身份验证。

```powershell
.\ws.cmd agent start 分工编号 --task 任务编号 --session 助手别名
.\ws.cmd agent progress 分工编号 --task 任务编号 --session 助手别名 --text "已核对第一节" --confirm
.\ws.cmd agent report 分工编号 --task 任务编号 --session 助手别名 --result pass --path work/chapter.md --text "逐条比对文内引用和文末条目，未查外部原文" --confirm
.\ws.cmd agent board --task 任务编号
```

每个分工各交回一次，结果为 `pass`、`fail` 或 `blocked`。通过报告须给出文件，所有报告合计须覆盖全部计划文件。`sync` 和 `resume --smart` 可看进展。主会话自行重算、检查或运行测试，再记录真实结果。修改文件、发布和收尾均由主会话负责。下列文本仅为演示。

```powershell
.\ws.cmd records check 任务编号 --text "我逐项复查了正文 12 条引用和 12 条书目"
.\ws.cmd agent accept --task 任务编号 --text "序号和出处相符，未核验外部原文" --confirm
.\ws.cmd checkpoint --project 期末论文 --record 任务编号 --done "核对引用" --checked "检查了正文和书目" --evidence work/chapter.md --next "逐项核验原文"
.\ws.cmd records finish 任务编号 --lesson "核对引用时同时检查缺项和重复项"
```

交付用 `publish --record 任务编号` 并放在验收后、收尾前。内部项目只能提交已复核的工作稿。外部项目仍从工作区的 `work/` 交付。存在未关闭的分工时必须用 `--record` 指定对应复核任务，内容须与已复核的开发目录文件一致。复核绑定文件内容、任务轮次和主会话。换人、暂停、超时、文件内容变化或核验后有新操作时，先检查 `agent board`。主验证前可以执行测试，验证后再运行可能写文件的命令须复查。旧结果不能直接作为新一轮的验收。

需要重排时先确认旧助手已停止。用 `agent plan --task 任务编号 --apply --confirm --text "已停止旧助手，修正了引用"`。路径改名时再加 `--replace-paths --path work/new.md`，逐项列出完整新范围。`agent board --task 任务编号 --json` 中的 `previous` 保留旧报告及重排原因。该任务不再混用下面的手工委派。

复核快照覆盖文件、登记输入、方法和有效具名约定。报告、主验证、验收或交付时发现依据变化，先核对并重排，避免把旧结论套到新输入。首次复核自动带入曾尝试编辑的目标，超过 32 项需按独立任务拆分。助手未覆盖全部文件时主验证不会通过。文件观察、Git 提交、历史交付和当前可引用的成果应分别核查。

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

## 审核与使用记忆

| 类型 | 适合记录的内容 |
| --- | --- |
| `preference` | 用户明确表达的输出偏好 |
| `project` | 有来源的项目事实、具名决定或阶段结论 |
| `method` | 可以重复使用且有验证记录的做法 |
| `failure` | 失败条件、现象和防范办法 |

带 `--decision-key` 的决定会生成项目候选。`records finish` 从该任务的进展、验收或核验摘要中提取候选，可选填 `--lesson` 明确方法，`--failure` 写明教训。旧轮次有受阻或失败报告时也会生成失败候选。只处理工作区的结构化记录，不扫描聊天。候选默认不参与接续。

```powershell
.\ws.cmd knowledge suggest "图表附带单位和样本量" --project 期末论文 --source TASK.md --kind preference --topic 图表 --checked "用户已在任务要求中指定"
.\ws.cmd knowledge inbox --project 期末论文
.\ws.cmd knowledge show 候选编号 --project 期末论文
.\ws.cmd knowledge keep 候选编号 --project 期末论文 --confirm
.\ws.cmd knowledge recall --project 期末论文
.\ws.cmd context 期末论文 --task "复查图表"
```

`--source` 使用工作区项目相对路径，外部开发文件用 `--repo-source`。候选、核验说明、来源和关联记录留在私人目录。`keep` 需要用户确认，仅限来源项目。要让其他项目复用时，须单独征得用户同意，并重新填写去除原项目名称、路径、身份和敏感细节的正文与适用条件。检查提示只能识别部分明显风险。共享文件保存在本地 `knowledge/`，不会发送给外部服务。

```powershell
.\ws.cmd knowledge approve 候选编号 --text "汇总前确认去重单位" --topic 统计 --when "统计,去重" --workflow analysis --confirm
.\ws.cmd knowledge recall "统计" --project 我的课题 --json
.\ws.cmd knowledge audit --project 期末论文
.\ws.cmd knowledge retire 候选编号 --confirm
```

`--when` 的多个关键词命中任意一个才显示。未给任务描述的接续不会加载限定了关键词的条目。`--workflow` 可限定 `brief`、`analysis` 或 `code`。`--until` 填北京时间日期（YYYY-MM-DD），含当天。`knowledge list` 和 `find` 用来浏览共享库，按任务使用请查 `recall`。`resume --smart` 最多展示六条，记忆不改变最新约定、执行权限或项目选择。

不采用的候选用 `knowledge reject 编号`。启用新条目时用 `--replaces 旧编号` 停用同项目、同范围旧条目。来源文件变化、具名决定被替换或撤销、共享副本被改写或缺少原批准指纹时自动跳过。`knowledge audit` 可查原因。重新核实后重新提报。归档任务仍可追溯。私人备份同时保存候选及共享记录。

从项目目录只能使用本项目及确认共享的记忆。启动时可显示一条已确认且无关键词限制的偏好。来自任务的项目事实还会核对当时的有效约定、登记来源、已验证的文件及交接原文。用 `checkpoint` 列出 `--evidence` 或 `--repo-evidence` 时需要同时加 `--fingerprint` 才能把相应任务事实用于自动回忆。

每个对话只跟踪最近六条实际提示过的记忆。下次提交问题或恢复对话时，已停用、过期或依据变化的记忆会收到一次撤回提醒。已有聊天里原先的文字仍然存在。缓存被清理、早期提示超出范围或会话不再接收事件时，须主动用 `knowledge recall` 和 `knowledge audit` 核对。

## 知识、迁移和恢复

首次接入默认对照 Claude Code 的会话文件名和 OpenCode 的索引，可用 `--skip-sessions` 跳过。不会导入聊天。搬家前执行 `migration check 项目名 --save`、`connect 项目名 --remove`，再搬目录，用 `link 项目名 "新目录" --replace` 更新，执行 `migration check 项目名` 比较，最后重新 connect。未核验不能当作恢复成功。客户端目录命名可能有碰撞，应在原客户端确认。项目接入文件被独立修改时会保留现状并停止自动撤销，先核对差异。

`maintenance backup` 预览，追加 `--apply` 生成带指纹的私人包。`maintenance verify 备份编号` 核验后用 `maintenance restore 备份编号 --dest "独立空位置" --apply` 恢复到不存在的新目录。备份核验会比较实际文件集和清单。恢复时内部工作区项目的任务路径跟随新位置，外部项目仍须重新确认目录。恢复不继承授予的权限或原机外部目录关联。原项目源码、Git 历史、客户端配置、工作区 .local 下自行存放的文件及缓存另行备份。`maintenance cache --apply` 只把工作区缓存隔离到备份区。

私人包还保存现有开发文档、受支持的测试脚本、项目记录和接入前的回退凭据。恢复后的私人 `recovery/connections` 和 `recovery/locations-*.json` 仅供核对，可能包含敏感配置与原机路径。不要把私人包、这些文件或私人 Git 历史上传到公开仓库。恢复后先检查实际工作树，再用 `link` 重新关联，核对 `resume` 和 `verify --handoff --project 项目名`，需要时再单独接入客户端。

## 推送前隐私检查

从日常工作区运行下面的命令。使用独立公开副本时，将它放在工作区旁同名加 `-public` 的目录。批量安装会包含该位置已有的仓库，先核对预览中的目标。

```powershell
.\ws.cmd privacy status
.\ws.cmd privacy install --all --auto
.\ws.cmd privacy install --all --auto --apply
.\ws.cmd privacy check --public
.\ws.cmd privacy check --project 期末论文
.\ws.cmd privacy check --project 读书会 --file "work/讨论稿.md"
```

- 安装只写本机仓库的 `.git/hooks/pre-push` 和工作区的私人设置。私人工作区拒绝直接推送。公开副本和有独立 Git 仓库的项目对每个远端执行相同的检查，包括本地远端。共用同一 Git 仓库的工作树共用钩子，已有钩子、自定义钩子路径和上层仓库均保留。若预览报冲突，自动保护尚未生效。
- `--auto` 让以后通过 `link` 关联的独立 Git 仓库自动安装。先关联后初始化 Git、移动目录、克隆到新电脑或更换解释器时，运行 `privacy status` 和 `health` 核对。用 `privacy install --project 期末论文 --apply` 补装，公开副本将项目参数换成 `--public`。修改或解除关联前，用 `privacy remove --project 期末论文 --apply` 撤销原钩子。批量撤销并关闭自动安装用 `privacy remove --all --auto --apply`。撤销只匹配本机当前工作区生成的完整脚本。
- 推送时以 Git 交给钩子的目标引用和对象编号为准，在本机遍历到根提交，包括合并的全部父提交、标签、文件名、正文、提交说明和作者邮箱。逐项检查，首个问题即阻止整次推送。删除引用不发布新内容。手动 `check` 核验本机所有分支及标签，不含未提交改动。没有独立 Git 仓库时可用 `--file` 核验指定的项目内文件。
- 规则覆盖登记的外部项目名、内部项目的特征名称、私人目录、常见凭据、邮箱和手机号。名称匹配兼顾大小写、全半角及常见分隔符。内置公开示例和不超过七个小写字母的内部项目名不自动作为禁用词。短英文标识按完整单词匹配。五行合成脱敏测试仅按原路径和已复核行指纹识别。Git 提交可用 GitHub 的无回复邮箱。遇到无法核验的历史、非 UTF-8 内容、二进制、超过 8 MiB 的对象、子模块或 LFS 指针会停止。
- 用 `setup` 初始化后，可在同级私人目录的 `privacy/terms.json` 中用 JSON 字符串数组补充不应公开的别名。确实允许公开的项目 ID 可单独登记到 `privacy/public-projects.json`，只豁免该名称的自动匹配，对所有仓库生效。手工禁用词仍优先。两个文件在本机维护，不随公开包或迁移包转移。
- 发现旧提交含有私人信息时，先保留私人备份，再从已核对的公开基线重新准备干净提交。只在最新版本中删掉内容仍会被拦截。若真正的密钥已泄露，还应在对应服务撤销或轮换。报告只给出定位信息和规则类别，不回显命中正文。

`release preview/build/verify/sync` 自动使用同一套规则，推送时还会独立检查准备发送的确切提交。普通本地交接、私人备份和 `publish` 归档仍可包含私人资料。自动检查有误报和漏报，发布前仍要核对实际范围。直接使用网页、API、其他克隆或跳过 Git 钩子的客户端不会触发本机保护。

## 本机服务与分发

`integration list` 列出 GitHub、WPS 和本机 MCP 模板。用 `integration mcp github --apply` 生成含占位符的本机配置。`integration check github` 只检查环境变量或程序。`integration notify "复核完成" --seconds 120 --apply` 设置本机提醒，`integration cancel 计时编号` 取消。`--quiet` 只写通知记录。`gateway-start`、`gateway-status` 和 `gateway-stop` 管理由工作区启动的本地网关，变更操作均需 `--apply`。

`release preview` 看公开候选。`release build --apply` 生成框架包，另加 `--skill 名称` 单独生成技能包。`release verify 编号` 核验指纹。`release sync 编号 --dest "新位置" --apply` 解包到新目录。只有同时明确指定 `--push` 和 `--remote` 才尝试发布到独立分支。公开前人工核对每一份文本，自动检测只能识别一部分凭据和私人路径。

`report refresh` 生成本地报告，`report status` 看时效，`health --clients` 查当前异常。`explain` 可查模块入口。遇到错误先核对目标和原始证据，再继续操作。
