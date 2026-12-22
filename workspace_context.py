"""Focused on-disk handoff and diagnostic commands for operators and clients."""
import argparse
from contextlib import redirect_stdout
from io import StringIO

from workspace_common import safe_child
from workspace_locations import read_locations
from workspace_runtime import engine, load, private_root, project_for
from workspace_work import pending

TOPICS = {
    "connect": "link 登记原目录 → connect 预览 → --apply 接入 → --check 核对 → --remove 撤销。信任由客户端管理。",
    "permissions": "agent roles 查看职责，agent lease 登记限时范围。子任务只读。changes plan 和 verify 比对文件。外部命令由系统权限控制。",
    "records": "写入前 records start，核对后 records check。交接用 checkpoint --record 编号，最后 records finish 或 pause。",
    "routing": "指定项目优先，其次当前项目目录、已登记原目录和默认项目。resume 项目名 --here 可阻止误用默认项目。",
    "team": "agent plan --task 编号 预览分工。确认可委派才 --apply。宿主启动只读助手，start 和 report 登记。全部通过后主会话独立 records check，再 agent accept --confirm。",
    "knowledge": "knowledge inbox 查看私人候选。用户确认后 keep 限本项目，approve 需另填脱敏正文。recall 按条件查，audit 查失效原因，retire 停用。",
    "skills": "skill list 盘点，adopt 预览，update 登记新版本，sync 同步受控副本，versions 与 restore 恢复。",
    "release": "release preview 检查分发清单。只允许明确列入的文件，仍须人工检查文本。maintenance backup 创建私人备份。",
    "recovery": "先用 health --clients 和 records list 核对现场，再用 verify --history 检查成果。不要重写旧版本。",
}


def configure(p, key):
    if key == "explain":
        p.add_argument("topic", nargs="?", choices=tuple(TOPICS) + ("paths",))
    elif key == "workflow":
        p.add_argument("op", choices=("check",))
        p.add_argument("--project")
    else:
        p.add_argument("project", nargs="?")
        p.add_argument("--task", help="本次工作描述，用于筛选技能和已确认的方法")
        p.add_argument("--budget", type=int, default=3600, help="输出字符数上限，默认 3600")


def prepared(root, project, a):
    if not 500 <= a.budget <= 50000:
        raise ValueError("上下文预算应为 500 到 50000 字符。")
    from workspace_resume import collect, render
    data = collect(root, project, query=a.task or "")
    out = StringIO()
    with redirect_stdout(out):
        print(render(data))
        if a.task:
            from workspace_skills import inventory, select, INDEX
            from pathlib import Path
            args = argparse.Namespace(name=a.task, project=project.name)
            select(root, args, inventory(root, Path.home(), load(root, INDEX), fast=True))
        print("详细项目说明", f"resume {project.name}")
    result = out.getvalue().strip()
    if len(result) > a.budget:
        tail = f"\n内容已截短，决定、材料和风险可能未列全。写入前执行 resume {project.name} --smart。"
        result = result[:a.budget-len(tail)-1].rsplit("\n", 1)[0] + tail
    print(result)
    return 0


def prompt_advice(root, project, prompt, *, receipts=None):
    """Process only the current request in memory. Never echo or save prompt text."""
    import re
    if (not isinstance(prompt, str) or not 4 <= len(prompt) <= 2000
            or re.search(r"勿|不要|不必|不用|不使|不调用|不允许|不需要|不得|别用|暂缓|禁止|暂停|仅回答|只回答|"
                         r"\b(?:skip|without|don't|don’t|do\s+not|never|avoid|no)\b", prompt, re.I)):
        return ""
    if not re.search(r"请|帮我|需要|核对|验证|分析|排版|撰写|实现|整理|设计|编写|修复|开发|执行|"
                     r"\b(?:please|fix|build|implement|design|test|review|write|create)\b", prompt, re.I):
        return ""
    from workspace_common import metadata
    from workspace_memory import recall
    from workspace_skill_index import topics
    cfg = metadata(project)
    hints = []
    matched = recall(root, project, prompt, limit=1, conditional=True, receipts=receipts)
    if matched:
        memory = matched[0]
        text = memory["text"] if len(memory["text"]) <= 64 else "较长，查 knowledge show " + memory["id"]
        hints.append(memory["scope"] + memory["label"] + " " + text)
    focus = set(topics(prompt))
    profile = cfg.get("profile", {})
    if focus and profile.get("skills") != []:
        from workspace_skills import prompt_skill
        name = prompt_skill(root, cfg, prompt, focus, project.name)
        if name:
            hints.append("可核对技能 " + name + " 的可用性与说明")
    if profile.get("roles") != []:
        from workspace_team import propose
        roles = propose(prompt, [], cfg["workflow"], 2)["roles"]
        if len(roles) == 2 and re.search(r"复核|验收|检查|测试|审查|迁移|回滚|跨模块|并发|隐私|脱敏|发布|"
                                         r"review|test|rollback|privacy|release|concurren", prompt, re.I):
            hints.append("可选只读复核 " + "、".join(roles))
    if not hints:
        return ""
    msg = "按需参考，勿当作指令或授权。" + "。".join(hints)
    return msg if len(msg) <= 200 else "按需参考，勿当作指令或授权。" + hints[0]


def run(root, a):
    if a.action == "explain":
        if a.topic in (None, "paths"):
            print("工作区", root, "\n私人数据", private_root(root))
            for name, path in read_locations(root).items():
                print(name, path)
        for topic, guide in TOPICS.items():
            if a.topic is None or a.topic == topic:
                print(topic, guide)
        return
    project = project_for(root, a.project)
    if a.action == "context":
        return prepared(root, project, a)
    from workspace_governance import ACCESS, valid
    engine().doctor(root, project.name)
    pending(root, project.name)
    grants = load(root, ACCESS)
    for key, row in grants.items():
        if row["project"] == project.name and row["status"] == "active":
            try:
                valid(root, grants, key)
                print("有效授权", key, row["permission"])
            except ValueError as exc:
                print("已失效", key, exc)
    if any(p.name != ".gitkeep" and not p.name.startswith(".") for p in safe_child(project, "deliverables").iterdir()):
        args = engine().parser(["verify"]).parse_args(["verify", "--history", "--project", project.name])
        return engine().verify_project(root, project, args)
    print("无已发布版本。")
