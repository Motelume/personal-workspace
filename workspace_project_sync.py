"""Stage completion for enrolled project checkouts. No automatic staging or committing."""
import subprocess
import sys

from workspace_autosync import (RESULTS, Stopped, git, public, push, remote_format, remote_tip, require, value)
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


def safe_checkout(root, repo, task):
    """Only a checked stage commit may coexist with another active writer's unstaged edits."""
    from workspace_stage import dirty
    from workspace_work import TASKS, claimed_files
    work = dirty(repo)
    if not work:
        return True
    if (task.get("stage_commit") != value(repo, "rev-parse", "HEAD")
            or set(work).intersection(task.get("checked_files", {}))
            or any(mark not in (b" M", b"??") for mark in work.values())):
        return False
    rows = load(root, TASKS)
    peers = {n for row in rows.values() if row["project"] == task["project"]
             and row["agent"] == "codex" and row["state"] == "active"
             and row["id"] != task["id"] and row.get("stage_base")
             for n in claimed_files(row)}
    return work.keys() <= peers


def snapshot(root, task, *, starting=False):
    """Record the checked commit, not a mutable branch name. Never infer verification at finish."""
    try:
        config = load(root, PROJECTS)
        key = config.get(task["project"])
        if task["agent"] != "codex" or not (starting or task.get("checked_files")):
            return
        repo = locations(root)[task["project"]]
        if starting and (repo / ".git").exists():
            from workspace_stage import capture
            capture(repo, task)
        if not key:
            return
        require(binding(root, repo)[0] == key)
        if starting:
            task["publish_start"] = value(repo, "rev-parse", "HEAD")
            task["publish_target"] = key
            return
        require(safe_checkout(root, repo, task))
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


QUEUE = "publication/pending.json"


def receipt(task):
    return next((e for e in reversed(task["history"]) if e["event"] in ("check", "checkpoint")), {})


def publish(root, task, key):
    from workspace_work import require_current_check
    from workspace_stage import passed
    label = task["project"]
    repo = locations(root)[label]
    matched, url, target, tracking = binding(root, repo)
    require(matched == key)
    require_current_check(root, task)
    last = receipt(task)
    require(not task.get("stage_local_only") and passed(last.get("acceptance", last.get("text", ""))), "unverified")
    tip = last.get("publish_tip", "")
    require(last.get("publish_binding") == key and OID.fullmatch(tip)
            and tip == value(repo, "rev-parse", "HEAD") and safe_checkout(root, repo, task), "unverified")
    old = value(repo, "rev-parse", "--verify", tracking)
    require(OID.fullmatch(old))
    if old == tip:
        require(remote_tip(repo, url, target) == tip, "drift")
        return "current"
    require(task.get("publish_start") == old and task.get("publish_target") == key, "other")
    verify_range(repo, old, tip, set(task["checked_files"]))
    scan(repo, policy(root, repo, pushing=True), [(target, tip)], remote_tips=[old])
    actual = remote_tip(repo, url, target)
    require(actual in (old, tip), "drift")
    require(binding(root, repo)[0] == key and load(root, PROJECTS).get(label) == key
            and tip == value(repo, "rev-parse", "HEAD") and safe_checkout(root, repo, task), "unverified")
    if actual != tip:
        push(repo, url, target, tip, old)
    try:
        if value(repo, "rev-parse", tracking) != tip:
            git(repo, "update-ref", tracking, tip, old)
    except (OSError, subprocess.SubprocessError):
        raise Stopped("local") from None
    return "ok"


def pending(task, key):
    return dict(project=identity(task["project"]), binding=key, old=task.get("publish_start"),
                tip=receipt(task).get("publish_tip"))


def transient(exc):
    # Do not replay hook rejection, permission, authentication or policy errors.
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        return True
    detail = (getattr(exc, "stderr", None) or b"").lower()
    return b"rejected" not in detail and b"declined" not in detail and any(
        word in detail for word in (b"could not resolve host", b"connection timed out",
                                    b"failed to connect", b"connection reset by peer",
                                    b"remote end hung up unexpectedly", b"connection was reset"))


def remember(root, task, result):
    name = "publication/result-" + identity(task["project"]) + ".json"
    save(data_file(root, name, True), dict(time=timestamp(), result=result, task=task["id"]))


def attempt(root, task, key, *, replay=False):
    """Under the publication lock. Persist intent before touching the transport."""
    task_id = task["id"]
    queue = load(root, QUEUE)
    prior = queue.get(task_id, {})
    pin = pending(task, key)
    if replay:
        require(prior.get("pin") == pin and task["state"] in ("done", "archived"), "drift")
    require(key and load(root, PROJECTS).get(task["project"]) == key)
    if not pin["tip"]:
        return "unverified"
    for i in range(1 if replay else 2):
        entry = dict(pin=pin, attempts=prior.get("attempts", 0) + i + 1, time=timestamp(), result="pending")
        queue[task_id] = entry
        save(data_file(root, QUEUE, True), queue)
        try:
            result = publish(root, task, key)
        except Stopped as exc:
            result = str(exc)
        except Blocked as exc:
            print(str(exc), file=sys.stderr)
            result = "privacy"
        except (OSError, subprocess.SubprocessError) as exc:
            if transient(exc) and not replay and not i:
                continue
            result = "pending" if transient(exc) else "error"
        except ERRORS:
            result = "error"
        break
    remember(root, task, result)
    if result in ("pending", "push", "local") or (replay and result not in ("ok", "current")):
        entry["result"] = result
    else:
        del queue[task_id]
    save(data_file(root, QUEUE), queue)
    return result


def drain(root, label=None, apply=False):
    from workspace_work import TASKS
    if label and label not in locations(root):
        raise ValueError("项目未登记。")
    tasks = load(root, TASKS)
    selected = {k: v for k, v in load(root, QUEUE).items()
                if not label or v["pin"]["project"] == identity(label)}
    print("项目待确认同步", len(selected), "项。")
    failed = False
    for k, entry in selected.items():
        task = tasks.get(k)
        if not task or entry["pin"]["project"] != identity(task["project"]):
            print("有待确认任务已失去原记录，未重试。")
            failed = True
            continue
        print(task["project"], k, str(entry["pin"]["tip"])[:12], "已尝试", entry["attempts"],
              "次", RESULTS.get(entry.get("result"), RESULTS["error"]))
        if apply:
            try:
                with workspace_lock(data_file(root, "publication").parent, wait=2):
                    live = load(root, TASKS)[k]
                    key = load(root, PROJECTS).get(live["project"])
                    require(key and key == entry["pin"]["binding"])
                    result = attempt(root, live, key, replay=True)
            except Stopped as exc:
                result = str(exc)
            except ERRORS:
                result = "error"
            failed |= result not in ("ok", "current")
            print("已核对远端跟踪分支" if result == "ok" else RESULTS[result])
    return 2 if failed else 0


def finish(root, task, skip):
    try:
        config = load(root, PROJECTS)
        if task["project"] not in config:
            return
        key = config[task["project"]]
        if skip or not key:
            result = "skip" if skip else "target"
            remember(root, task, result)
        else:
            with workspace_lock(data_file(root, "publication").parent, wait=2):
                result = attempt(root, task, key)
                if result == "unverified":
                    remember(root, task, result)
    except Stopped as exc:
        result = str(exc)
    except ERRORS:
        result = "error"
    print("任务已在本地完成。项目同步", "已核对远端跟踪分支" if result == "ok" else RESULTS[result])
