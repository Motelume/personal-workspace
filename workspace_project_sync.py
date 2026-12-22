"""Stage completion for enrolled project checkouts. No automatic staging or committing."""
import subprocess
import sys

from workspace_autosync import (RESULTS, Stopped, git, public, push, remote_format, require, value)
from workspace_common import workspace_lock
from workspace_locations import read_locations
from workspace_privacy import Blocked, OID, policy, scan
from workspace_push import manage
from workspace_runtime import data_file, engine, identity, load, save, timestamp

PROJECTS = "publication/projects.json"
ERRORS = (OSError, KeyError, ValueError, TypeError, subprocess.SubprocessError, Stopped)


def locations(root):
    paths = {n: root / "projects" / n for n in engine().project_ids(root)}
    paths.update(read_locations(root))
    return paths


def binding(root, repo):
    require(repo != root and repo != public(root) and (repo / ".git").exists(), "target")
    require(manage(root, repo, False, "status", False).startswith("已启用"))
    branch = value(repo, "symbolic-ref", "HEAD")
    line = value(repo, "for-each-ref", "--format=%(refname) %(upstream:remotename) %(upstream:remoteref) %(upstream)",
                 branch)
    fields = line.split()
    require(len(fields) == 4 and fields[:2] == [branch, "origin"], "target")
    target, tracking = fields[2:]
    require(target.startswith("refs/heads/") and tracking == "refs/remotes/origin/" + target[11:], "target")
    url = value(repo, "remote", "get-url", "--push", "--all", "origin")
    require(remote_format(url) and value(repo, "remote", "get-url", "--all", "origin") == url, "target")
    if (public(root) / ".git").exists():
        other = value(public(root), "remote", "get-url", "--push", "--all", "origin")
        require(url.casefold().removesuffix(".git") != other.casefold().removesuffix(".git"))
    key = identity("\n".join([str(repo), url, branch, target]))
    return key, url, target, tracking


def configure_projects(root, op, apply):
    existing = load(root, PROJECTS)
    chosen = {}
    if op != "pause-projects":
        for label, repo in locations(root).items():
            try:
                key = binding(root, repo)[0] if op == "projects" or label in existing else None
            except ERRORS:
                key = None
            if op == "projects":
                chosen[label] = key
            else:
                key = key if key and existing.get(label) == key else None
            history = load(root, "publication/result-" + identity(label) + ".json") if op == "status" else {}
            outcome = history.get("result")
            message = "已确认远端" if outcome == "ok" else RESULTS.get(outcome)
            print(label, "已匹配独立目标" if key else "暂无匹配目标，保留本地",
                  ("· 最近一次 " + message) if message else "")
    if op == "status":
        print("项目验收后尝试推送", "已启用" if existing else "未启用")
        return 0
    if apply:
        with workspace_lock(root, wait=2):
            save(data_file(root, PROJECTS, True), chosen)
        print("已登记当前项目，只有匹配的目标可推送。" if chosen else "已暂停项目自动推送。")
    else:
        print("仅预览，未更改登记。执行请加 --apply。")
    return 0


def snapshot(root, task, *, starting=False):
    """Record the checked commit, not a mutable branch name. Never infer verification at finish."""
    try:
        config = load(root, PROJECTS)
        key = config.get(task["project"])
        if not key or task["agent"] != "codex" or not (starting or task.get("checked_files")):
            return
        repo = locations(root)[task["project"]]
        require(binding(root, repo)[0] == key)
        if starting:
            task["publish_start"] = value(repo, "rev-parse", "HEAD")
            task["publish_target"] = key
            return
        require(not git(repo, "status", "--porcelain"))
        task["history"][-1]["publish_tip"] = value(repo, "rev-parse", "HEAD")
        task["history"][-1]["publish_binding"] = key
    except ERRORS:
        pass  # A publication problem must never discard a verification record.


def verify_range(repo, old, tip, paths):
    git(repo, "merge-base", "--is-ancestor", old, tip)
    commits = value(repo, "rev-list", "--parents", "--max-count=51", old + ".." + tip).splitlines()
    require(0 < len(commits) <= 50 and paths, "other")
    seen = set()
    for row in commits:
        parents = row.split()
        require(len(parents) == 2, "other")
        files = git(repo, "diff", "--name-only", "--no-renames", "--no-ext-diff", "--no-textconv",
                    "-z", parents[1], parents[0], "--").decode().split("\0")
        seen.update(n for n in files if n)
    require(seen and seen.issubset(paths), "other")


def publish(root, task, key):
    label = task["project"]
    repo = locations(root)[label]
    matched, url, target, tracking = binding(root, repo)
    require(matched == key)
    last = next((e for e in reversed(task["history"]) if e["event"] in ("check", "checkpoint")), {})
    tip = last.get("publish_tip", "")
    require(last.get("publish_binding") == key and OID.fullmatch(tip)
            and tip == value(repo, "rev-parse", "HEAD") and not git(repo, "status", "--porcelain"), "unverified")
    old = value(repo, "rev-parse", "--verify", tracking)
    require(OID.fullmatch(old))
    if old == tip:
        return "current"
    require(task.get("publish_start") == old and task.get("publish_target") == key, "other")
    verify_range(repo, old, tip, set(task["checked_files"]))
    scan(repo, policy(root, repo, pushing=True), [(target, tip)], remote_tips=[old])
    require(binding(root, repo)[0] == key and load(root, PROJECTS).get(label) == key
            and tip == value(repo, "rev-parse", "HEAD") and not git(repo, "status", "--porcelain"), "unverified")
    try:
        push(repo, url, target, tip, old)
    except (OSError, subprocess.SubprocessError):
        raise Stopped("push") from None
    try:
        if value(repo, "rev-parse", tracking) != tip:
            git(repo, "update-ref", tracking, tip, old)
    except (OSError, subprocess.SubprocessError):
        raise Stopped("local") from None
    return "ok"


def finish(root, task, skip):
    try:
        config = load(root, PROJECTS)
        if task["project"] not in config:
            return
        key = config[task["project"]]
        if skip:
            result = "skip"
        elif not key:
            result = "target"
        else:
            with workspace_lock(data_file(root, "publication").parent, wait=2):
                result = publish(root, task, key)
    except Stopped as exc:
        result = str(exc)
    except Blocked as exc:
        print(str(exc), file=sys.stderr)
        result = "privacy"
    except ERRORS:
        result = "error"
    print("任务已在本地完成。项目同步", "已核对远端跟踪分支" if result == "ok" else RESULTS[result])
    try:
        name = "publication/result-" + identity(task["project"]) + ".json"
        save(data_file(root, name, True), dict(time=timestamp(), result=result, task=task["id"]))
    except ERRORS:
        print("本次同步结果未保存。", file=sys.stderr)
