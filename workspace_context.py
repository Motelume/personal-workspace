"""Focused on-disk handoff and diagnostic commands for operators and clients."""
import argparse
from contextlib import redirect_stdout
from io import StringIO

from workspace_common import metadata, safe_child
from workspace_decisions import render_decisions
from workspace_locations import read_locations
from workspace_runtime import engine, load, private_root, project_for
from workspace_status import latest_group, project_summary_fields
from workspace_work import pending, public_entries

TOPICS = {
    "connect": "link 登记原目录 → connect 预览 → --apply 接入 → --check 核对 → --remove 撤销。信任由客户端管理。",
    "permissions": "agent roles 查看职责，agent lease 登记限时范围。子任务只读。changes plan 和 verify 比对文件。外部命令由系统权限控制。",
    "records": "写入前 records start，核对后 records check。交接用 checkpoint --record 编号，最后 records finish 或 pause。",
    "routing": "指定项目优先，其次当前项目目录、已登记原目录和默认项目。resume 项目名 --here 可阻止误用默认项目。",
    "knowledge": "knowledge inbox 仅在私人目录保存。核对后用 approve --confirm 共享，retire --confirm 停用。",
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
    info = metadata(project)
    fields, saved, problems = project_summary_fields(project, config=info)
    note = safe_child(project, "HANDOFF.md").read_text(encoding="utf-8-sig")
    folder = read_locations(root).get(project.name, project / "work")
    out = StringIO()
    with redirect_stdout(out):
        print("项目", project.name, info["title"])
        print("工作目录", folder)
        if problems:
            print("交付记录待核对", problems)
        if saved:
            print("最新正式成果候选（尚需核验）", "、".join(f"deliverables/{name}/" for _, name, _ in latest_group(saved)))
        print("已完成", fields.get("done", "以交接为准"))
        print("下一步", fields.get("next", "请核对 TASK.md"))
        print(render_decisions(note))
        pending(root, project.name, limit=3)
        print("引用前核验", f"verify --history --project {project.name}")
        if a.task:
            from workspace_skills import inventory, select, INDEX
            from pathlib import Path
            args = argparse.Namespace(name=a.task, project=project.name)
            select(root, args, inventory(root, Path.home(), load(root, INDEX)))
            for key, entry in public_entries(root):
                if entry["topic"] in a.task or a.task in entry["text"]:
                    print("已确认方法", key, entry["text"][:300])
        code = engine().resume(root, project, requested=project.name)
    result = out.getvalue().strip()
    if len(result) > a.budget:
        tail = f"\n内容已截短，决定、材料和风险可能未列全。写入前执行 resume {project.name}。"
        result = result[:a.budget-len(tail)-1] + tail
    print(result)
    return code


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
