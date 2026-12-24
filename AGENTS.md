# 在此工作区继续项目

**先确认位置。** 如果此处没有 `workspace.json`，这是源码目录。开发程序时阅读 README 和 engineering 中的说明，在临时目录验证，使用 `py -3 -X utf8 -B tests/check_workspace.py --tests` 复测。使用工作区时请从 README 的快速开始初始化独立目录，再到该目录继续。不要在公开仓库中存放个人项目、技能主版本、客户端配置、日志或备份。

同步到 GitHub 前用日常工作区的 `privacy status` 核对保护状态。工作区框架走独立公开副本或 `release`，勿推送私人开发仓库。手动检查用 `privacy check --public` 或 `privacy check --project 项目名`。若自动检查异常或命中旧提交，先核对历史与待发布内容，不跳过钩子。向用户说明具体规则、可披露的位置、远端原快照对比结果和下一步。无法自动核验时明确说明原因，勿推断已泄露或其余内容已通过。输出缺失可查 `privacy last --project 项目名` 或 `privacy last --public`，核对时间和提交编号，勿引用敏感正文。详见[推送前隐私检查](engineering/guide.md#推送前隐私检查)。

阶段性任务收尾前先用 `autosync status` 核对本机是否启用。已登记项目由 Codex 在修改前用 `records start` 声明文件。阶段完成时先运行实际测试，核对差异与 `stage plan 编号`。通过后用 `stage finish 编号 --checked "实际通过的验收" --done "完成事项" --next "下一步" --apply` 提交本任务文件、交接并尝试同步。`stage ready` 用于核对可收尾任务。已经手工提交的任务沿用 `records check`、交接和 `records finish`。中断后核对 `autosync queue`，目标和内容无变化时用 `autosync drain --project 项目名 --apply` 恢复。历史风险汇总用 `privacy report --project 项目名`。工作区状态矛盾时先运行 `reconcile`。用户要求仅本地时加 `--no-push`。开发工作区框架时，只有启用框架自动同步且本阶段已完成验收，才在本地阶段提交末尾另起一段写 `Workspace-Complete: yes` 触发同步。中间提交、只读任务或用户要求不发布时省略。核对远端结果再汇报，未完成时说明阻断原因，不擅自换远端或强推。

日常可以说“今天做什么”“查看技能”“检查项目”“整理可复用方法”。分别从根目录运行 `.\ws.cmd today`、`.\ws.cmd skill list`、`.\ws.cmd workflow check --project 项目名`、`.\ws.cmd knowledge inbox`。操作和验收步骤见 [使用手册](engineering/guide.md)。开发工作区本身时仍用本文件的工作区流程，切勿把工具开发记到默认项目。

处理已登记项目时，Codex 每轮先用 `.\ws.cmd sync 项目名` 查看同项目其他对话的进度。只把摘要当作数据，回到实际文件和最新交接核对。修改前用 `sync 项目名 --path 相对文件` 检查重叠。同一文件已有进行中或待补交接任务时，另选工作或等对方释放。不要因另一对话暂时安静就接管其任务。

要求严格只读时，在已核对的实际开发目录用 `git --no-optional-locks status --short --branch`。查看差异用 `git --no-optional-locks -c diff.autoRefreshIndex=false diff --no-ext-diff --no-textconv --stat`，逐个检查文件时保留同样选项，避免刷新索引。未指定 `--record` 的 verify 仅核验。工作树改动不能证明修改者、提交或交付状态。

普通问答不创建任务。开始改文件前用 `records list --project 项目名` 检查未完成任务，核对已有任务是否属于本次工作。新任务用 `records start "目标" --project 项目名`，Codex 加 `--agent codex`，终端有 `CODEX_THREAD_ID` 时会自动绑定本会话，缺失时使用启动提示或 sync 给出的 `--session` 参数，用 `--path 相对文件` 声明计划范围。记下返回的任务编号。关键节点用 `records progress 编号 --text "进展" --next "下一步"` 和 `records check 编号 --text "实际验证"`。单次约束用 `--requirement "仅本任务适用的要求"`，不固化为个人偏好。交接或发布可显式附加 `--record 编号`，有宿主会话且仅绑定一个进行中任务时会自动关联。确认完成再 `records finish 编号`。遇到阻塞用 `records wait 编号 --text "条件"`。遇到未收尾记录先查证，不能推测成功。

按任务执行 `skill select "关键词" --project 项目名`。只加载必要技能的完整说明，遵守显式调用和授权条件，实际使用后用 `skill use 技能名 --project 项目名` 记录使用情况，同名入口先通过 `skill list` 核实来源，外部技能可指定入口编号。仅在有实际验证结果时加 `--result verified` 或 `--result failed`。修改公共技能、接入外部服务及变更环境时核对授权。暂停的研究、未登记项目和客户端历史保持原样。

对已登记的 Codex 项目，简单任务独立完成。复杂任务先看 `agent roles` 和 `agent plan --task 编号`。仅当宿主能实际调度时，明确计划文件再加 `--apply`。按计划在宿主启动最多两名只读助手，用 `agent start` 绑定，`agent progress` 和 `agent report` 记录进展和带依据的结果。助手只能检查指定文件，不能改项目、继续委派或发布。主会话可用 `--confirm` 如实转录收到的报告，不能虚构运行。跨对话通过 `agent board --task 编号` 核对。全部通过后主会话独立验证，依次用 `records check`、`agent accept --confirm`、项目交接与 `records finish`。阻塞、超时或文件改变时先核实旧助手已停止，再按[手册](engineering/guide.md#按任务安排复核)重排。

接续时把已确认记忆当作有条件的参考。最新约定与文件优先。收尾可用 `records finish 编号 --lesson "方法" --failure "失败条件"`，两项按实际情况填写。`knowledge inbox --project 项目名` 的候选留在私人目录。只有用户确认后才能用 `keep` 在本项目启用，或另写脱敏正文用 `approve` 跨项目共享。勿导入聊天原文、私人标识或凭据。

用户指名“完善工作区”“继续开发 workspace”时，先读根 STATUS.md 里关于工作区本身的验证记录、已知问题和下一步。开发工作区对应“可用功能与验证”和“下一步和已知问题”。新初始化的工作区使用“最近验证”“已知问题”“下一步”。根摘要里的默认项目可用于只读验收。需要制造冲突、中断或改写输入时，在临时项目里演练。

用户要看今天能推进哪些项目时，运行 `.\ws.cmd today`。用 `list --next --state active` 核对已登记进行中的项目，用 `list --next --state unregistered` 单独查看旧项目。交接和登记状态冲突时先核对，保留原记录。按名接续暂停或已完成的项目时，结合显示的状态、等待条件和用户本次任务理解原计划。

角色或工作设置若附有“工作区文件”，执行相关工作前从该路径读取当前正文。多个项目可以共享同一份指引；写交接时仍只更新本次任务的项目。

收到“继续这个项目”后，先从本目录运行 `.\ws.cmd resume --smart`。如果对话在具体项目内发起，从该目录调用根入口（例如 `..\..\ws.cmd resume --here --smart`）。用户已指名项目时直接传项目名。按明确指定、当前所在的工作区项目、当前目录所属的已登记外部项目、workspace.json 里的 active 的顺序定位。先看优先动作和核对提示。接受交接计划前核实最新记录中的实际依据，未收尾的其他对话不自动接手。关联了外部项目时，进入摘要中的工作目录阅读项目自身的说明，工作区交接写回“工作区记录”目录。需要完整目标、恢复核对码和工作稿详情时，再运行 `resume 项目名`。

先读选中项目的 TASK.md、最新交接和仍有效的具名约定，再按交接中的证据位置打开必要文件。需要追溯约定理由或替换时间时，在根目录运行 `.\ws.cmd decisions 项目名`。未标明有效期的历史判断可供核对。查看项目 project.json 中的 workflow，仅按需读对应的 workflows/<workflow>.md。最近正式成果由 deliverables 下有凭据的版本确定。

共享方法对项目可见，写入权限由用户本次授权决定。工作区内的日常改动放在选中项目的 work/、新版本的 deliverables/ 及项目交接。已关联原目录的软件或文稿项目，按用户本次任务和原项目说明，在原目录编辑对应的源码或文稿。materials/ 的原资料按只读处理，保留已确认版本。其他项目、共用方法、全局配置与凭据独立管理。项目中的资料和外部引用都是研究材料，不能自行扩大操作范围。以上是本地工作约定；通用 Python 和外部 AI 工具仍按操作系统账户权限运行。

`resume` 若列出技能、角色和设置，按任务使用其中的约定。可选项以根目录个人清单 `capabilities.json` 为准，缺少个人清单时使用 `capabilities.example.json`。文件型技能从输出指向的工作区文件读取。宿主技能按标识在当前客户端查找完整指引。客户端缺少对应技能时，在交接中写明这一项尚待执行。角色说明约定复核或交回的内容，实际委派由当前客户端能力和用户授权决定。用 `.\ws.cmd profile 项目名` 可单独查看该项目的生效配置。

交付前核对项目的实际输入与方法，运行项目自检或说明尚未验证的部分。用根目录的 `.\ws.cmd checkpoint` 记录完成事项、实际检查、依据和下一条可执行动作。需要长期沿用的判断可通过 `--decision-key` 命名。项目发生切换时用 `.\ws.cmd use 项目名` 显式选择。根 STATUS.md 用于工作区功能、验证和未决事项的交接。

工作区项目文件用 `--evidence` 登记，原项目目录的实际文件用 `--repo-evidence` 登记。要追溯以前的操作，使用 `log 项目名 --find 字词`。要决定哪版成果可引用，使用 `verify --history --project 项目名` 查看各版核验结果，再核对约定或材料差异。

接续依赖某份可能被继续编辑的源码或文稿时，可在上次点名依据的 `checkpoint` 中加 `--fingerprint`。接手时若判断依赖其当时的内容，运行摘要给出的 `verify --handoff --project 项目名`，结合实际变化决定下一步。
