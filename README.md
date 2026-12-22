# Personal Workspace · 个人 AI 工作区

把项目目标、有效决定、验证结果和下一步保存在本地，让新对话从项目文件接续工作。已有代码和文稿可以留在原目录。支持 Codex 和 Claude Code 按项目接入，也可以只使用命令行。

**推送保护**　运行 `.\ws.cmd privacy status` 查看本机覆盖范围。推送被拦后，可用 `.\ws.cmd privacy last --project 项目名` 或 `.\ws.cmd privacy last --public` 查看最近一次钩子检查的原因和处理建议。[推送前隐私检查](engineering/guide.md#推送前隐私检查) 会检查准备推送的整段历史，包括最新文件里已删除的内容。首次安装先预览 `.\ws.cmd privacy install --all --auto`。

## 快速开始

需要 Python 3.11 或更高版本。以下示例使用 Windows PowerShell。仓库是程序源目录，首次使用请在旁边初始化自己的工作区，私人项目和操作记录会保存在源码目录之外。

```powershell
git clone https://github.com/Motelume/personal-workspace.git my-workspace-public
Set-Location my-workspace-public
.\ws.cmd init "..\my-workspace" --with-example
Set-Location ..\my-workspace
.\ws.cmd setup
.\ws.cmd new study-rooms --title "座位占用练习" --example
.\ws.cmd resume study-rooms
```

示例中的 `my-workspace-public` 是配套源码目录。可以在初始化后的工作区运行 `.\ws.cmd privacy check --public` 离线核验该仓库的提交历史。安装自动检查需另行确认预览并加 `--apply`。

新建空白项目时，可以改用 `.\ws.cmd new notes --workflow brief --goal "整理读书笔记"`。自带示例只包含虚构数据。个人技能、账号配置和聊天记录不随仓库提供。其他系统可用 `python3 -X utf8 -B ws.py` 调用核心命令，平台集成以 Windows 为主要验证环境。

**复跑测试**　从克隆的源码目录运行 `py -3 -X utf8 -B tests/check_workspace.py --tests`。测试在临时目录运行，无需登录 AI 客户端。请勿提交自己的工作区数据或私人备份。

设计参考了 [Frame-for-AI-workspace](https://github.com/AnieerLhayK/Frame-for-AI-workspace)。本项目采用本地文件、Python 标准库和独立的项目接入配置，具体差异见下方功能对照。

**使用入口**　[从接入项目到第二天接续](engineering/guide.md) · [功能覆盖与验证边界](engineering/coverage.md)

在初始化后的个人目录运行 `.\ws.cmd setup`。用 `.\ws.cmd summary` 看总览，`.\ws.cmd today` 看今天可以推进的工作，`.\ws.cmd skill list` 查技能，`.\ws.cmd skill scan` 看入口变化，`.\ws.cmd skill similar` 查重，`.\ws.cmd skill group` 看技能组合，`.\ws.cmd health --clients` 查看配置异常。新增的私人记录放在工作区旁同名加 `-data` 的独立目录。迁移时请使用 `maintenance backup`，同时保留外部项目原件及本机独有资料。

在本工作区的项目目录打开新对话，说 **“继续这个项目”**。AI 会找到该项目的目标、有效决定、上次交接和正式成果。在工作区根目录开对话时，说 **“继续＋项目名”** 可以点名接续。只说“继续这个项目”会选中工作区的默认项目。

要亲自查看本轮最先该做什么，在工作区运行 `.\ws.cmd resume 我的课题 --smart`。它会核对未收尾任务、Git 现场、交接指纹和成果凭据，并指出当前适用的动作。普通 `resume` 保留完整说明和逐项核验入口。详见[智能接续](engineering/guide.md#智能接续)。

已有源码或文稿可以留在原目录。首次用 `link` 登记目录，选择 `connect` 预览项目自动接入，或使用 `guide` 仅放置文字指引。核心流程只需要本地 Python 3.11 或以上版本。[接入已有项目](#接续已经存在的本机项目)

## 在多个 Codex 对话之间接续

在初始化后的工作区用 `.\ws.cmd connect 项目名 --client codex` 预览接入内容。确认目录和变更后再加 `--apply`，按客户端提示核实并信任项目钩子。在项目目录打开新对话，说“继续这个项目”。

- 启动时核对项目、Git 分支、有效约定、未结任务和交付凭据。材料或分支有变化时先复核旧计划。
- 同项目的其他对话会在下一次事件收到进展。多个会话准备修改同一路径时，先用 `sync 项目名 --path 相对路径` 检查冲突。Shell 命令的写入范围需要主动声明。
- 工作区按任务推荐技能和只读复核角色。经验先进入私人候选清单，只有经确认的内容才能参与后续接续。项目间共享前需单独确认并脱敏。

程序更新后，已有工作区请先备份并按下文迁移。不要将使用中的工作区目录合并进公开源码仓库。

## 每天怎么用

以下命令在工作区根目录的 PowerShell 中执行。先列出项目。已有项目时可直接查看交接。

从项目的材料或工作目录调用另一份 `ws.cmd`，会接续当前目录所属的项目。要操作其他工作区，可在子命令前传入 `--root "目标工作区"`。接续时可以说完整的中文项目标题。多个项目标题相同时，入口会列出对应的目录名供选择。需要同时看几个项目的进展、下一步和接续命令时，运行 `.\ws.cmd list --next`。

```powershell
.\ws.cmd list
.\ws.cmd resume
```

按名字运行 `.\ws.cmd resume 我的课题` 只查看这个项目的交接。在工作区根目录，后续命令省略项目名时仍会选中原来的默认项目。只写一次可在 `checkpoint`、`import`、`register` 或 `publish` 后加 `--project 我的课题`。打算从根目录持续处理它，可先运行 `.\ws.cmd use 我的课题`。在另一个项目的记录目录或已登记的原目录里，省略项目名会选中所在项目，此时请显式指定项目或进入目标项目目录。

| 时机 | 操作 |
| --- | --- |
| 开始自己的项目 | `.\ws.cmd new 我的课题 --workflow analysis --goal "交付一份可复核的分析报告"`。资料整理用 `brief`，软件开发用 `code`。 |
| 接入已经存在的项目 | `.\ws.cmd link 记账工具 "D:\代码\记账工具" --workflow code`。把示例路径换成项目现在所在的目录。 |
| 同一项目开了多个 Codex 对话 | `.\ws.cmd sync 记账工具` 查看进度与文件分工。已接入并信任钩子时，下一轮会自动收到同项目更新。[配置和冲突处理](engineering/guide.md#同一项目的多个-codex-对话) |
| 决定是否需要助手 | `.\ws.cmd agent plan "复核代码并检查测试" --project 记账工具` 预览分工。简单任务由主会话完成。复杂任务最多两名助手只读复核，主会话独立验收。[协作步骤](engineering/guide.md#按任务安排复核) |
| 复用经验 | `.\ws.cmd knowledge inbox --project 记账工具` 看私人候选。用户确认后可限本项目使用，或另写脱敏版本跨项目使用。`.\ws.cmd knowledge recall --project 记账工具` 只显示当前适用的记忆。[审核与停用](engineering/guide.md#审核与使用记忆) |
| 收资料 | `.\ws.cmd import "D:\下载\记录.csv" --as "11月19日/记录.csv"` 会复制到本项目的 `materials/` 并登记。把源路径换成自己的文件。重名且字节相同会复用，内容不同会提示另选日期或名称。草稿和程序放 `work/`，项目判断规则放 `TASK.md`。 |
| 登记依据 | `.\ws.cmd register --input materials/本周记录.csv --method work/分析.py`。命令只登记已存在的文件；`--input` 与 `--method` 均可重复。 |
| 暂停 | `.\ws.cmd checkpoint --project 我的课题 --done "完成了什么" --checked "做了哪些核对" --evidence work/结果.md --decision "理由" --next "下一条具体动作"`。把「我的课题」换成项目目录名。依据可以重复指定。尚未验证时写明原因。 |
| 查以前的工作 | `.\ws.cmd log 项目名 --find "终校" --limit 3` 查最近三条含该词的交接，并给出 HANDOFF.md 的原始行号。省略查找条件可回看最近几次交接。 |
| 选择项目 | `.\ws.cmd use 我的课题` 切换默认项目。只想看另一个项目时用 `.\ws.cmd resume 项目名`。在项目内新开对话会优先接续所在项目。 |
| 暂放或结项 | `.\ws.cmd state 我的课题 --set paused --reason "等待作者确认名单"` 标记暂停。恢复用 `--set active`，结项用 `--set done`。 |
| 交付 | 新版本放在 `deliverables/版本/`。原件和既有版本均保留。下面给出了两种选取依据的方式。 |
| 核验 | `.\ws.cmd doctor` 检查结构和必需输入，`.\ws.cmd verify` 核对最近一个版本的文件、材料与方法指纹。 |

项目多时，`.\ws.cmd today` 会区分可推进、需核对、等待或暂停、状态未登记及已完成的项目。`.\ws.cmd list --next --state active` 只列明确进行中的项目。用 `.\ws.cmd list --next --state unregistered` 单独查看尚未登记状态的旧项目。用 `.\ws.cmd state 项目名 --set active` 可以正式确认该项正在进行。列表中的星号标记工作区根目录的默认项目。暂停项目仍可查看交接和核验成果，`.\ws.cmd state 项目名` 可单独查看状态和等待原因。

只记得名字里有“校样”时，用 `.\ws.cmd list --find 校样 --state active --next`。它在项目目录名和显示标题里查找这几个字，列出每个匹配项目的接续命令。

普通文稿的两种交付示例。选择符合该版实际情况的一条执行，先把文稿和依据放到相应位置。

```powershell
.\ws.cmd publish v1 --file work/结果.md --registered --check "已用独立计算逐项核对结果" --note "本轮分析报告"
.\ws.cmd publish v1 --file work/结果.md --source materials/本周记录.csv --source work/分析.py --check "已复核分子和分母" --note "本周分析"
```

第一条表示本版本使用了**当前全部有效材料**和全部登记方法。第二条适用于只使用部分资料的版本，应列出实际用过的方法。同名版本会拒绝覆盖。

收到终稿后，两份文件可按原样分别保存。若主办方明确说明终稿取代了初稿，在项目中登记这层关系。下例中的路径均相对于该项目目录。

```powershell
.\ws.cmd register --input materials/终稿/名单.txt --replaces materials/初稿/名单.txt
```

此后 `publish --registered` 会选用终稿。核验引用初稿的旧版时，会显示它被哪份材料替换，并继续核对原件指纹。两组各自提交的同名名单可以同时有效，普通 `register` 会保留两份。要撤回一条替换声明，用 `.\ws.cmd register --undo-replacement materials/初稿/名单.txt`。

如果上次交接引用了初稿，并且没有引用现行稿，登记替换后，`resume`、`list --next` 和默认项目的根摘要会在原计划前标出现行材料路径。下次交接同时引用两稿，工作区就能识别你已经把现行稿纳入了依据。

一项约定需要跨多次对话沿用时，在 `checkpoint` 命令中添加 `--decision-key 统计口径 --decision "同一编号在同一期只计一次"`。以后用同一个短键登记新口径就会替换旧值；彻底停止使用时添加 `--retire-decision 统计口径`。运行 `.\ws.cmd decisions` 可查看仍有效的约定和每次改动的日期。只写 `--decision` 的旧记录仍可查阅，其有效期由记录者判断。

保存后没看到回执，可以原样重试。命令若找到完整且内容相同的已保存记录，会给出它在 HANDOFF.md 的行号，并保留后来的进展。如果今天又做了一次内容完全相同的检查，需要独立留档，在命令后加 `--repeat`。手写交接和旧版记录仍按原文保留。

## 接续已经存在的本机项目

例如，记账工具的源码在另一个目录。先在工作区根目录登记一次，再用同一个名字查看交接。普通文件夹和 Git 仓库都可以登记。

```powershell
.\ws.cmd link 记账工具 "D:\代码\记账工具" --workflow code
.\ws.cmd resume 记账工具
```

源码、原有文档和 Git 历史都留在原目录。工作区在 `projects/记账工具/` 保存目标、交接、登记材料和正式成果。如果已经有同名的工作区项目，会沿用它的记录。`list` 显示对应的原目录，`resume` 给出进入原目录的命令。`link` 保留当前默认项目，需要在工作区根目录默认接续它时运行 `.\ws.cmd use 记账工具`。

从已登记的原目录或其子目录调用本工作区的 `ws.cmd resume` 或 `ws.cmd checkpoint`，入口会自动找到对应记录。用户明确给出的项目名优先。登记按本机目录匹配，一个目录只能属于一个项目。换电脑后从新工作区重新登记位置。原项目搬家或暂时离线时，按名字仍能查看交接。

如果平时直接在原项目目录开 Codex 对话，运行 `.\ws.cmd guide 记账工具`，把输出的短指引加入该项目自己的 `AGENTS.md`。这样说“继续这个项目”时，就有明确的入口。指引里含本机工作区位置和 `resume 记账工具 --here`，会先核对当前目录是否还属于这个项目。这个命令只打印指引，是否放入原项目由你决定。

接续摘要里的“进入原目录”与各条核验命令可以先后执行。核验命令中写有工作区入口和数据目录的完整路径，从源码目录粘贴也会使用同一份项目记录。

如果 `--here` 显示的实际运行目录与打开的项目不同，先用 `Get-Location` 查看当前位置。在 Windows PowerShell 5.1 的实测中，直接从含方括号的目录启动会遇到这种情况。用 `Set-Location -LiteralPath '原项目完整路径'` 进入正确目录，再原样运行接续命令即可。

保存交接时，`--repo-evidence` 填相对于原目录的实际文件，`--evidence` 填相对于工作区项目记录的文件。可重复传入多个。下次接续能看到每个原文件的位置，文件改名或原目录离线时会提示核对。下例需先把文件名和核验结果换成项目自己的。

```powershell
.\ws.cmd checkpoint --project 记账工具 --done "重复订单已合并" --checked "三行样本得到两个唯一编号，测试通过" --repo-evidence src/count.py --repo-evidence tests/test_count.py --next "补核对空编号的处理"
```

工作区内的依据文件名若含反引号或 Unicode 换行符，交接会用单行 JSON 保存完整路径。旧交接若把一个文件名拆成两项，请对照实际文件，用 `--evidence` 补记一次。重复原命令时加 `--repeat`。

如果下一次接手要确认这些文件与今天核对的是同一份内容，在上述命令末尾加 `--fingerprint`。它读取本次点名的工作区文件和原目录文件，在交接中保存 SHA-256。次日运行下列命令，可逐份看到内容相符、已变化或暂时找不到的文件。

```powershell
.\ws.cmd verify --handoff --project 记账工具
```

普通 `resume` 只定位文件，并在最新交接保存过指纹时显示核验命令。`verify --handoff` 的退出码 0 表示全部相符，3 表示有内容变化或文件未能核对，2 表示最新交接缺少可验证的指纹或记录有误。

```powershell
.\ws.cmd link 记账工具 "E:\项目\记账工具" --replace
.\ws.cmd unlink 记账工具
```

第一条在搬家后更新位置。第二条仅解除位置关联，原目录和工作区内的历史记录均保留。

## 项目使用哪些技能、角色和设置

在工作区根目录运行 `.\ws.cmd profile --list` 查看可选项，新工作区还没有项目时也可使用。默认读取随工具分发的[起步清单](capabilities.example.json)。运行 `.\ws.cmd profile` 查看当前项目生效的配置。下面以已有的“我的课题”为例，把它换成 `.\ws.cmd list` 显示的项目目录名。

```powershell
.\ws.cmd profile 我的课题 --skill analysis-review --role evidence-reviewer --setting preserve-approved
.\ws.cmd profile 我的课题
.\ws.cmd resume 我的课题
```

这组选择让接手者找到分析复核指引，知道复核角色需要哪些依据，以及怎样处理已确认的成果。每次只替换命令点名的类别。同一类可重复传入，例如 `--skill assignment-paper-workflow --skill assignment-paper-quality` 会把该项目的技能选为这两项，同时保留角色和设置。用 `.\ws.cmd profile 我的课题 --clear skills` 明确选择零个技能，用 `.\ws.cmd profile 我的课题 --inherit skills` 恢复使用工作区默认技能。`roles` 和 `settings` 也支持清空和恢复继承。

想保留已有选择，只增加或移除一项时，可用 `.\ws.cmd profile 我的课题 --add settings concise-handoff` 或 `.\ws.cmd profile 我的课题 --remove roles evidence-reviewer`。改变了原先继承的选择后，该类别会保存为项目自己的配置。重复添加已选项会保留原来的继承关系。

技能文件搬家或个人清单里某个条目填写有误时，`profile`、`profile --list` 和 `resume` 会列出仍可用的选项并指出问题。运行 `.\ws.cmd doctor` 核查整个清单，也可用 `.\ws.cmd doctor 项目名` 只检查项目实际用到的配置。

**维护自己的清单。** 可以直接登记常用技能、复核角色和工作偏好。下例给代码项目登记一个文件型技能，给项目增加可选的验收角色，并设定默认交接习惯。首次有效修改会从起步清单创建个人 `capabilities.json`。

```powershell
.\ws.cmd catalog set skills code-start --path workflows/code.md --description "接手代码项目时核对原目录和测试入口"
.\ws.cmd catalog set roles 验收员 --description "复核用例与实际输出，交回已验证的结果和待确认项"
.\ws.cmd catalog set settings 附复现命令 --description "交接中写出运行目录和验证命令"
.\ws.cmd catalog defaults settings 附复现命令
```

登记客户端已有技能时，把 `--path` 换成 `--host-skill 客户端技能名`。用 `catalog defaults settings` 查看默认偏好，添加 `--clear` 可清空。用 `catalog remove roles 验收员` 移除闲置条目，如果还有项目或默认值正在使用，命令会列出位置。

准备修改共享角色文件时，先运行 `.\ws.cmd catalog usage roles 验收员`。输出会列出哪些项目明确选用、哪些继承工作区默认。未选用的项目较多时先显示数量，加 `--all` 可查看每个项目的设置。查询某个技能或偏好时，将 `roles` 换成 `skills` 或 `settings`，再填入其 ID。这是一项只读查询。

较长的角色说明、投稿偏好也可以各自只维护一份。比如已将两份说明放在工作区的“我的说明”目录，可以这样登记，再用 `profile` 为项目选用相应 ID。

```powershell
.\ws.cmd catalog set roles 栏目复核 --description "交回核准的书目" --path "我的说明/签准复核.md"
.\ws.cmd catalog set settings 编辑交稿 --description "使用编辑部交稿格式" --path "我的说明/交回样式.md"
.\ws.cmd profile 我的课题 --add roles 栏目复核
.\ws.cmd profile 我的课题 --add settings 编辑交稿
```

下次接续会给出这两份说明在本机的完整路径。修改说明正文后，所有选用它的项目都能读取最新版。迁移工作区时按同样的相对路径带齐文件，`doctor` 会指出漏带的是哪一份。

若偏好手工编辑 JSON，首次定制也可以用下面的 PowerShell 命令复制起步清单。个人文件一旦存在，程序就以其中的完整清单为准。

```powershell
if (-not (Test-Path -LiteralPath '.\capabilities.json')) { Copy-Item -LiteralPath '.\capabilities.example.json' -Destination '.\capabilities.json' }
```

在 `skills` 中给每项技能取一个稳定 ID，填写 `description`，再选一种入口。用 `path` 指向工作区内可读取的说明文件，路径相对于工作区根。例如内置的 `analysis-review` 引用 [workflows/analysis.md](workflows/analysis.md)。用 `host_skill` 则填写客户端中的技能名，例如 `assignment-paper-quality`。在 `roles` 中写明角色在何时参与、需要哪些材料、交回什么。在 `settings` 中写接手者可以遵循的工作偏好。

初始的 `defaults` 是空对象。要让所有继承默认设置的项目使用简短交接，将这一项改为 `"defaults": {"settings": ["concise-handoff"]}`。默认技能和角色同样用 `skills`、`roles` 的 ID 列表登记。单个项目的选择保存在它的 `project.json` 的 `profile` 中，每一类可独立继承或覆盖。

**在不同客户端间交接。** 两个客户端都能读取这份工作区时，先工作的一端用 `checkpoint` 留下进度、证据和下一步，接手的一端从 `resume 项目名` 开始。文件型技能随可见工作区读取；宿主技能需要当前客户端已安装并允许使用对应技能。角色和设置供接手者阅读和执行，实际启动子 agent、读写文件和调用工具均使用当前客户端已有的能力和授权。客户端若只能收发聊天文本，可手工传递交接和必要产物。

## 从空目录做出第一份结果

从含合成示例的分发目录打开 PowerShell，然后整段粘贴下面的命令。它会在分发目录旁新建“我的练习工作区”，并进入其中完成练习。如该目录已经存在，命令会停下。想另做一次练习时，把 `$fresh` 行的目录名改成新的名字。已有练习可从它自己的目录运行 `.\ws.cmd resume study-rooms` 接续。

```powershell
& {
    $ErrorActionPreference = 'Stop'
    $fresh = Join-Path (Split-Path (Get-Location) -Parent) '我的练习工作区'
    if (Test-Path -LiteralPath $fresh -ErrorAction Stop) { throw "练习目录已存在，请换一个新名称：$fresh" }
    .\ws.cmd init "$fresh" --with-example
    if ($LASTEXITCODE -ne 0) { throw '请先从含合成示例的完整分发目录完成初始化。' }
    Set-Location -LiteralPath $fresh -ErrorAction Stop
    .\ws.cmd new study-rooms --title "座位占用练习" --example
    if ($LASTEXITCODE -ne 0) { throw '练习项目未创建，请查看上一步的提示。' }
    .\ws.cmd doctor study-rooms
    if ($LASTEXITCODE -ne 0) { throw '请先处理项目自检的问题。' }
    py -3 -X utf8 projects/study-rooms/analysis.py --output-dir projects/study-rooms/deliverables/v1
    if ($LASTEXITCODE -ne 0) { throw '分析未完成，请查看上一步的输出。' }
    py -3 -X utf8 projects/study-rooms/verify.py
    if ($LASTEXITCODE -ne 0) { throw '独立复算未通过，请先核对报告。' }
    .\ws.cmd verify v1 --project study-rooms
    if ($LASTEXITCODE -ne 0) { throw '正式版本或依据未通过核验。' }
    .\ws.cmd checkpoint --project study-rooms --done "完成四天的自习室占用分析" --decision-key 座位口径 --decision "按实际可用座位数加权，临时停用座位从分母扣除" --checked "SQL 独立重算 16 组，报告给出 1104/1494 = 73.9%" --evidence deliverables/v1/report.md --next "比较每一天的下午与晚间占用，检查总体差异是否一致"
    if ($LASTEXITCODE -ne 0) { throw '交接尚未保存，请查看上一步的提示。' }
    .\ws.cmd resume study-rooms
}
```

打开 `projects/study-rooms/deliverables/v1/report.md` 可读结论。`verify.py` 用 SQLite 独立重算 16 组数值，工作区的 `verify` 校验交付清单里的文件指纹。

## 上次意外中断，或方法后来有了修改

`resume` 显示最新交接、正式版本和最近修改的五个工作文件。即使生成了正式版本却来不及写交接，也会提示先核验这个版本。直接运行项目分析程序后，可以用 `.\ws.cmd status --refresh` 刷新根目录的摘要。手工记录仍然保留。

收件中断时，先在工作区根目录运行 `.\ws.cmd doctor --unregistered 项目名`，把项目名换成自己的。它会列出已经落在 `materials/` 中、尚未登记的普通文件。核对终校等文件是否应算作本项目的依据，再复制对应的 `register` 命令。也可以用原来的 `import` 命令重试，字节相同的原件会直接补登记。

如果 `.\ws.cmd doctor 项目名` 提示 `deliverables/.pending-*` 暂存目录，先确认上次发布是否还在运行。发布已经结束时，用 `.\ws.cmd resume 项目名` 查看正式版本。若目标版本已经出现，用 `verify 版本名 --project 项目名` 单独核验它。若目标版本尚未出现，可以重试原来的 `publish` 命令。

交接与交付都在同一秒时，新记录可以按微秒确认先后。旧记录可能只精确到小时、分钟或秒；时间范围重叠时，接续会保留你写下的下一步并列出需核对的版本。有某版凭据损坏时，接续摘要会列出问题和仍可单独核验的版本。最新交接引用的文件后来移位，也会在接续时标明需要核对的原路径。

在 PowerShell 用 `$LASTEXITCODE` 查看核验结果。0 表示交付及所选依据全部吻合，3 表示交付文件完好、部分依据缺失或改变，2 表示正式成果无法验证或命令有误。工作稿交付后可以继续编辑。

需要找可引用的正式文件时，运行 `.\ws.cmd verify --history --project 项目名`。开头会列出文件指纹、现行登记材料、具名约定均相符的版本。如果能确定其中交付时间最近的一版，可以直接从开头的完整路径打开封存文件。时间重叠时会列出需选择的版本。下方逐版列出具体差异，方便判断只覆盖部分材料的专题成果是否适合本次任务。旧凭据没有记录当时约定时，需要人工核对。

同一份数据可以回答不同问题。若一版按行计数、另一版按编号去重，核验会在封存文件旁和逐版概要里写出凭据列明的方法。项目新登记了另一种方法时，接手者可以根据本次问题选用相应成果。核验期间若有人交付了新版本、登记了新材料或更新了交接，按开头的提示再运行一次，即可看到新的比较结果。

各版独立核验。存在损坏的成果或凭据时，总退出码为 2，仅依据文件改变或缺失时为 3，所列文件全部相符时为 0。决定或登记范围变化会写在每版摘要里。项目配置损坏时，可以使用确切的项目目录名逐版核对归档，当前登记范围会标为待核。

如果有当前有效的登记材料未列入该版凭据，`resume` 最多提示五份，`verify 版本名` 会列出全部路径。例如 v1 引用初稿，后来又收到终校，两份原件都可保留。即使 v1 核验返回 0，引用该版结论前仍应先读终校，按当前有效约定复核。

通过 `publish` 交付时，清单还会保存项目当时所有生效的具名约定。比如 v1 按行数填报了 3 单，后来改为同一编号只计一次。`resume` 会并列显示 v1 和今天的计数口径，最多列五项变化。`verify v1` 显示每项变化的完整正文。遇到与任务相关的变化，先按新口径重算，需要交付时另发 v2。文件指纹与约定差异分别报告。

只有通过短键登记的约定参与比较。旧版凭据、项目分析程序自行生成的 `receipt.json`，以及发布时缺少可解析交接的版本，都需要查阅交付说明和当时的交接来确定适用口径。

如确实保存了旧方法文件，可用 `--method-copy` 显式指定它。程序读取其字节，与当时登记的方法指纹逐个对照。当前输入材料仍须完整匹配。例如开发工作区的自习室旧版本使用以下命令。

```powershell
.\ws.cmd verify v1 --project study-rooms --method-copy history/analysis-legacy.py.txt
```

项目的 `HANDOFF.md` 保存交接历史，根 `STATUS.md` 显示当前进展。其他系统有 Python 3.11+ 时可用 `python3 ws.py` 代替 `.\ws.cmd`；实机验收环境为 Windows。

## 迁移已有工作区

收到新版后，保留旧工作区，从新版 README 所在目录打开 PowerShell。只想先查看上次进展时，可运行以下命令。它会使用当前工具读取所选工作区。

```powershell
$old = (Resolve-Path -LiteralPath (Read-Host '旧工作区完整路径') -ErrorAction Stop).Path
.\ws.cmd --root "$old" list
.\ws.cmd --root "$old" resume
```

需要长期使用新版时，先在旧工作区旁初始化新目录，再复制完整项目。以下命令从上一步继续，到项目名提示处填写 `list` 列出的名称。若要随附教学示例，可在 `init` 行末加上 `--with-example`。

```powershell
$fresh = Join-Path (Split-Path -Parent $old) '我的工作区-新版'
if (Test-Path -LiteralPath $fresh) { throw "目标已存在，请给新工作区换一个名字：$fresh" }
.\ws.cmd init "$fresh"
if ($LASTEXITCODE -ne 0) { throw '初始化失败，请查看上一行提示。' }
Set-Location -LiteralPath $fresh -ErrorAction Stop
```

`init` 随工具提供起步能力清单和标准工作流。迁移个人配置时，将旧空间的完整 `capabilities.json` 带到新空间的同名位置，并按相同相对路径带齐自定义 `path` 指向的说明文件。目标已有个人清单时先对照合并。宿主技能在目标客户端单独核对是否可用。

每个要带过去的项目执行一次以下命令。如果中途退出 PowerShell，请再次设置 `$old`。若初始化时给新目录取了别的名字，也把 `$fresh` 重新设为它的完整路径。

```powershell
$name = Read-Host '要复制的旧项目名'
if (-not $fresh) { $fresh = Join-Path (Split-Path -Parent $old) '我的工作区-新版' }
$fresh = (Resolve-Path -LiteralPath $fresh -ErrorAction Stop).Path
$launcher = Join-Path $fresh 'ws.cmd'
if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) { throw "此处缺少新工作区的入口，请核对目录：$fresh" }
$source = Get-ChildItem -LiteralPath (Join-Path $old 'projects') -Directory -ErrorAction Stop |
    Where-Object Name -eq $name
if (-not $source) { throw "旧工作区中找不到项目：$name" }
$target = Join-Path (Join-Path $fresh 'projects') $source.Name
if (Test-Path -LiteralPath $target) { throw "已存在同名项目，请保留两边的资料：$target" }
py -3 -c "import shutil, sys; shutil.copytree(sys.argv[1], sys.argv[2], symlinks=True)" "$($source.FullName)" "$target"
if ($LASTEXITCODE -ne 0) { throw '项目未复制完整，请保留旧目录并检查上方错误。' }
& $launcher --root $fresh use $source.Name
if ($LASTEXITCODE -ne 0) { throw '项目未选中，请查看上方错误。' }
& $launcher --root $fresh doctor $source.Name
```

在新工作区运行 `.\ws.cmd resume` 核对交接。用 `.\ws.cmd verify --history --project 项目名` 一次核验该项目的各个正式版本。根目录 `AGENTS.md`、`STATUS.md` 和 `workflows/` 中自行添加的约定，请逐段合并到新版对应位置。完成后运行 `.\ws.cmd status --refresh` 并检查手写记录。

最后在新工作区运行 `.\ws.cmd doctor --migrated-from "$old"`，核对默认项目和已复制项目的原目录关联。按提示用 `link` 登记本机实际位置，再用 `use` 选回你希望默认接续的项目。从原仓库子目录运行一次新工作区的入口，确认显示的是自己的项目名和下一步。
