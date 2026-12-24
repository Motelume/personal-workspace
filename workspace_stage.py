"""Finish an explicitly verified task from its own file scope, never the whole checkout."""
import os
from pathlib import Path
import re
import subprocess
import tempfile

from workspace_autosync import Stopped, git, value
from workspace_common import safe_child, workspace_lock
from workspace_privacy import Blocked, MAX_BYTES, policy
from workspace_runtime import data_file, edit, engine, identity, load, verify_id
from workspace_work import (OPEN, TASKS, blocked, check_dialog_owner, claimed_files,
                            require_current_check, verification_files)


def configure(p, key):
    p.add_argument("op", choices=("ready", "plan", "finish"))
    p.add_argument("task", nargs="?")
    p.add_argument("--project", help="ready 只核对此项目的进行中任务")
    p.add_argument("--checked", help="确认本阶段已通过的实际验收，未提供时使用上次有效核验")
    p.add_argument("--done", help="交接摘要，默认从任务范围生成")
    p.add_argument("--next", dest="next_step", help="下一步，省略沿用任务记录")
    p.add_argument("--no-push", action="store_true", help="只提交到本地并保存交接")
    p.add_argument("--apply", action="store_true", help="finish 默认预览，确认后才写入")


def dirty(repo):
    raw = git(repo, "status", "--porcelain=v1", "--no-renames", "-z", "-uall")
    return {entry[3:].decode(): entry[:2] for entry in raw.split(b"\0") if entry}


def capture(repo, task):
    # Paths that were already dirty at task start are never auto-committed.
    task["stage_base"] = dict(branch=identity(value(repo, "symbolic-ref", "HEAD")),
                              repo=identity(str(repo)), tip=value(repo, "rev-parse", "HEAD"),
                              occupied=[identity(os.path.normcase(n)) for n in dirty(repo)])


def validate(root, rows, key):
    from workspace_sync import check_overlap
    from workspace_team import require_accepted
    task = rows.get(verify_id(key))
    if not task or task["state"] != "active" or task["agent"] != "codex" or blocked(rows, task):
        raise ValueError("需要当前对话可接手且依赖已完成的 Codex 任务。")
    check_dialog_owner(task)
    require_accepted(root, task)
    paths = claimed_files(task)
    check_overlap(rows, task["project"], None, paths, exclude=key)
    return task, paths


def safe_name(rules, path):
    try:
        rules.path(path)
        return path
    except Blocked:
        return "（路径已隐藏）"


def inspect_scope(root, repo, rows, task, paths):
    from workspace_push import hook_path
    hook_path(repo)
    base = task.get("stage_base", {})
    if (base.get("repo") != identity(str(repo)) or
            base.get("branch") != identity(value(repo, "symbolic-ref", "HEAD"))):
        raise ValueError("缺少本次任务的初始目录或分支依据，请人工核对。")
    head = value(repo, "rev-parse", "HEAD")
    work = dirty(repo)
    own = sorted(set(paths) & set(work))
    rules = policy(root, repo)
    occupied = {n for n in work if identity(os.path.normcase(n)) in base["occupied"]}
    if set(own) & occupied:
        raise ValueError("本任务开始前目标文件已有改动，保留现场，请单独分离。")
    if any(mark[:1] != b" " and mark != b"??" for mark in work.values()):
        raise ValueError("暂存区已有改动或冲突，未触碰索引。")
    for flag in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-apply", "rebase-merge"):
        if Path(value(repo, "rev-parse", "--path-format=absolute", "--git-path", flag)).exists():
            raise ValueError("Git 正在合并、变基或恢复，请先处理。")
    peers = {n for row in rows.values() if row["project"] == task["project"]
             and row["id"] != task["id"] and row["state"] in OPEN for n in claimed_files(row)}
    unknown = sorted(work.keys() - set(paths) - occupied - peers)
    if unknown:
        names = "、".join(safe_name(rules, n) for n in unknown[:5])
        raise ValueError(f"有 {len(unknown)} 个未归属的改动，先核对新增文件或用 records plan 补齐范围。{names}")
    for name in own:
        rules.path(name)
        path = safe_child(repo, name)
        if (not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_size > MAX_BYTES
                or re.search(r"(?i)(?:^|/)(?:__pycache__|node_modules|\.venv|\.cache|dist|build|output)(?:/|$)"
                             r"|(?:\.tmp|\.bak|\.log|\.pyc|~)$", name)):
            raise ValueError("删除、临时文件、链接或大文件需单独核对。")
        rules.content(path.read_bytes(), "任务文件 " + name, name)
    if head != base["tip"] and not own and task.get("stage_commit") != head:
        raise ValueError("当前提交不属于本次收尾，不能代替其他对话交接。")
    if head != base["tip"] and own:
        # Re-anchor only after a disjoint conversation has already published its exact tip.
        from workspace_project_sync import binding
        match, _, _, tracking = binding(root, repo)
        if match != task.get("publish_target") or value(repo, "rev-parse", tracking) != head:
            raise ValueError("任务开始后分支已前进，先检查其他对话的提交和上游。")
        git(repo, "merge-base", "--is-ancestor", base["tip"], head)
        for rev in value(repo, "rev-list", base["tip"] + ".." + head).splitlines():
            if git(repo, "--literal-pathspecs", "diff-tree", "--no-commit-id", "--name-only",
                   "-r", "-m", rev, "--", *paths):
                raise ValueError("之前的提交修改了相同范围，不能自动接管。")
    return head, own, len(work) - len(own)


def summary(paths):
    areas = {"测试" if p.startswith("tests/") else "文档" if p.endswith((".md", ".rst")) else "实现"
             for p in paths}
    return "更新" + "、".join(sorted(areas)) + f"（{len(paths)} 个文件）"


def commit(root, repo, task, head, paths):
    # First inspect the exact filtered blobs in a disposable index. The actual
    # path-limited porcelain commit retains repository hooks and index semantics.
    rules = policy(root, repo)
    with tempfile.TemporaryDirectory(prefix="ws-stage-") as folder:
        index = Path(folder) / "index"
        git(repo, "read-tree", head, index=index)
        git(repo, "--literal-pathspecs", "add", "--", *paths, index=index)
        tree = value(repo, "write-tree", index=index)
        git(repo, "diff", "--cached", "--check", head, index=index)
        changed = git(repo, "diff", "--cached", "--name-only", "--no-renames", "-z", head, index=index)
        if set(changed.decode().strip("\0").split("\0")) != set(paths):
            raise ValueError("暂存预演范围与任务不一致。")
        for path in paths:
            raw = git(repo, "show", ":" + path, index=index)
            rules.content(raw, "提交候选 " + path, path)
    def same_branch():
        return identity(value(repo, "symbolic-ref", "HEAD")) == task["stage_base"]["branch"]

    require_current_check(root, task)
    if (not same_branch() or value(repo, "rev-parse", "HEAD") != head or git(repo, "diff", "--cached", "--name-only")
            or verification_files(root, task) != task["checked_files"]):
        raise ValueError("预检后文件、暂存区或分支变化，未提交。")
    new = [n for n, mark in dirty(repo).items() if n in paths and mark == b"??"]
    if new:
        git(repo, "--literal-pathspecs", "add", "--intent-to-add", "--", *new)
        intention = git(repo, "ls-files", "--stage", "-z")
    try:
        if not same_branch() or value(repo, "rev-parse", "HEAD") != head:
            raise ValueError("提交前分支已变。")
        git(repo, "-c", "user.name=Workspace", "-c", "user.email=workspace@localhost",
            "--literal-pathspecs", "commit", "--only", "-m", summary(paths), "--", *paths)
    except (subprocess.SubprocessError, OSError, ValueError):
        if (new and same_branch() and value(repo, "rev-parse", "HEAD") == head
                and git(repo, "ls-files", "--stage", "-z") == intention
                and all(dirty(repo).get(n) == b" A" for n in new)):
            git(repo, "--literal-pathspecs", "restore", "--staged", "--source=" + head, "--", *new)
        raise
    revision = value(repo, "rev-parse", "HEAD")
    if (not same_branch() or value(repo, "rev-parse", revision + "^") != head or value(repo, "rev-parse", revision + "^{tree}") != tree
            or verification_files(root, task) != task["checked_files"]):
        raise ValueError("提交后树或文件发生变化，已停止收尾。请核对本地 Git 现场。")
    return revision

def command(root, *args):
    if engine().main(["--root", str(root), *args]):
        raise ValueError("收尾在上一步停止，已保存的提交和记录可复查。")


def passed(note):
    return bool(re.search(r"(?i)通过|成功|符合预期|无误|\b(pass(?:ed)?|ok|verified|success)\b", note)
                and not re.search(r"(?i)(未|不|没)(?:全部|能|完全|有)?(?:通过|成功|测试|验收|验证)|失败|"
                                  r"\b(fail(?:ed|ure)?|untested|not|error|pending)\b", note))


def readiness(root, a):
    from workspace_project_sync import locations, receipt
    rows = load(root, TASKS)
    repos = locations(root)
    if a.project and a.project not in repos:
        raise ValueError("项目未登记。")
    total = ready = 0
    for key, task in rows.items():
        if (task["state"] != "active" or task["agent"] != "codex"
                or (a.project and task["project"] != a.project)):
            continue
        total += 1
        try:
            _, paths = validate(root, rows, key)
            check = receipt(task)
            if not check or not passed(check.get("acceptance", check["text"])) or (
                    task.get("checked_attempts", 0) != task.get("attempts", 0)):
                raise ValueError("等待本阶段通过验收")
            require_current_check(root, task)
            repo = repos[task["project"]]
            if (repo / ".git").exists():
                if not paths:
                    raise ValueError("等待声明任务文件")
                inspect_scope(root, repo, rows, task, paths)
            note = "可收尾，先核对 stage plan " + key
            ready += 1
        except (OSError, KeyError, UnicodeError, subprocess.SubprocessError, Stopped):
            note = "请核对仓库或记录"
        except ValueError as exc:
            note = str(exc)
        print(task["project"], key, note)
    print(f"共 {total} 项进行中，{ready} 项可收尾。仅核对，未提交或推送。")


def run(root, a):
    if a.op == "ready":
        if a.task or a.apply or a.checked or a.next_step or a.done or a.no_push:
            raise ValueError("stage ready 仅可选 --project 项目名。")
        return readiness(root, a)
    if not a.task or a.project:
        raise ValueError("请指定任务编号。")
    if a.op == "finish" and a.apply:
        lockdir = data_file(root, "stages", True)
        lockdir.mkdir(exist_ok=True)
        with workspace_lock(lockdir, wait=30):
            return advance(root, a)
    return advance(root, a)


def advance(root, a):
    from workspace_project_sync import locations
    apply = a.op == "finish" and a.apply
    if (a.apply and not apply) or (a.checked is not None and not a.checked.strip()):
        raise ValueError("用 stage finish 编号 --checked 实际通过的检查 --apply 收尾。")
    if a.checked and not passed(a.checked):
        raise ValueError("本次检查尚未明确通过，保留进行中状态。")
    key = verify_id(a.task)
    try:
        rows = load(root, TASKS)
        task, paths = validate(root, rows, key)
        project = task["project"]
        repo = locations(root)[project]
        is_repo = (repo / ".git").exists()
        if apply and a.checked:
            command(root, "records", "check", key, "--text", a.checked)
        with edit(root, TASKS, wait=2) as rows:
            task, paths = validate(root, rows, key)
            if task["project"] != project or locations(root)[project] != repo:
                raise ValueError("任务归属或目录已变。")
            last = next((e for e in reversed(task["history"]) if e["event"] in ("check", "checkpoint")), None)
            if is_repo:
                if not paths:
                    raise ValueError("请先用 records plan --path 声明本任务文件。")
                head, own, others = inspect_scope(root, repo, rows, task, paths)
                print("待提交", len(own), "个文件，保留范围外改动", others, "个。")
                for path in own:
                    print("  " + path)
            else:
                own = []
                print("没有独立 Git 仓库，只保存交接和任务结果。")
            if not last or task.get("checked_attempts", 0) != task.get("attempts", 0):
                if not apply:
                    print("待核验，确认测试通过后提供 --checked。")
                    return
                raise ValueError("需先提供本阶段实际通过的核验记录。")
            require_current_check(root, task)
            if not passed(a.checked or last.get("acceptance", last["text"])):
                raise ValueError("最近一次记录未明确通过，需重新验收后用 --checked 确认。")
            if not apply:
                print("文件核验仍有效。仅预览，未提交、交接或推送。")
                return
            next_step = a.next_step or task.get("step") or "本阶段已完成，核对后续需求。"
            done = a.done or task["title"]
            checked = a.checked or last.get("acceptance", last["text"])
            if not all(s.strip() and len(s) <= 1000 for s in (done, checked, next_step)):
                raise ValueError("请提供简短明确的完成内容、检查与下一步。")
            if own:
                if task.get("checked_files") != verification_files(root, task):
                    raise ValueError("文件未完成核验。")
                revision = commit(root, repo, task, head, own)
                task["publish_start"] = head
                task["stage_commit"] = revision
                print("已提交本阶段", revision[:12])
            if a.no_push:
                task["stage_local_only"] = True
            if is_repo:
                task["stage_verified"] = task["checked_files"]
        args = ["checkpoint", "--project", project, "--record", key,
                "--done", done, "--checked", checked, "--next", next_step]
        if is_repo:
            for path in paths:
                if safe_child(repo, path).is_file():
                    args.extend(["--repo-evidence", path])
            args.append("--fingerprint")
        command(root, *args)
        updated = load(root, TASKS)[key]
        event = updated["history"][-1]
        if (event["event"] != "checkpoint" or event.get("acceptance") != checked
                or updated["state"] != "active"):
            raise ValueError("没有取得本任务的交接确认，保留现场。请核对 records show 和 log。")
        command(root, "records", "finish", key, *(["--no-push"] if a.no_push else []))
    except Blocked as exc:
        raise ValueError("隐私检查已阻止提交。" + str(exc)) from None
    except (subprocess.SubprocessError, UnicodeError, OSError, Stopped):
        raise ValueError("无法完成 Git 操作或文件核验，已停止。请核对本地提交、暂存区及任务状态。") from None
