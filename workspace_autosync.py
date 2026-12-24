"""Opt-in publication of verified framework commits through an independent public checkout."""
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile

from workspace_archive import check_public
from workspace_bootstrap import DISTRIBUTION
from workspace_common import safe_child, timestamp, workspace_lock
from workspace_privacy import Blocked, MAX_BYTES, OID, local_env, policy, scan
from workspace_push import hook_path, manage
from workspace_runtime import data_file, load, save


CONFIG = "publication/auto.json"
LAST = "publication/last.json"
PENDING = "publication/framework-pending.json"
MAIN = "refs/heads/main"
MARK = "Workspace-Complete: yes"
RESULTS = {
    "ok": "已核对远端 main",
    "same": "没有需要同步的框架改动",
    "guard": "仓库、分支、保护钩子或目标地址与登记不符",
    "drift": "公开副本有改动、远端已更新或源版本发生变化",
    "scope": "文件新增、移除、属于公开版专用内容或超出登记范围，需单独复核",
    "privacy": "隐私核验未通过，请核对脱敏原因及文件",
    "test": "候选副本自检未通过",
    "push": "远端写入或确认未完成，请先核对远端和 privacy last --public",
    "local": "远端已确认，本机公开副本未能快进，请核对后再同步",
    "error": "检查未完成，保留现状，请核对仓库和网络",
    "target": "没有已绑定的独立仓库与跟踪分支，未推送",
    "unverified": "缺少本次提交的文件核验或有未提交改动，未推送",
    "other": "待推送历史含其他任务范围、合并或未核验改动，未推送",
    "current": "已核对实际远端和跟踪分支，内容一致",
    "pending": "连接中断或确认未完成。用 autosync queue 核对，恢复后用 autosync drain --project 项目名 --apply 复核。",
    "skip": "本次仅本地完成，未推送",
}


class Stopped(Exception):
    pass


def require(condition, reason="guard"):
    if not condition:
        raise Stopped(reason)


def git(repo, *args, data=None, index=None, network=False, expected=None):
    env = local_env()
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    if network:
        env.update(GIT_ALLOW_PROTOCOL="https:file", GCM_INTERACTIVE="never")
    if expected:
        env["WS_EXPECTED_PUSH"] = " ".join(expected)
    return subprocess.run(["git", "--no-optional-locks", "-c", "http.followRedirects=false",
                           "-c", "core.fsmonitor=false", *args],
                          cwd=repo, input=data, env=env, capture_output=True,
                          check=True, timeout=120 if network else 30).stdout


def value(repo, *args, **kwargs):
    return git(repo, *args, **kwargs).decode("utf8").strip()


def remote_format(url):
    # Local bare repositories are useful for offline tests. Never accept arbitrary transports.
    return isinstance(url, str) and (bool(re.fullmatch(
        r"https://github\.com/[A-Za-z0-9-]+/[a-zA-Z0-9_.-]+\.git", url))
        or (Path(url).is_absolute() and not url.startswith(("//", "\\")) and Path(url).is_dir()))


def public(root):
    return safe_child(root.parent, root.name + "-public")


def post_path(root):
    pre, shared = hook_path(root)
    require(pre and not shared and (root / ".git").is_dir())
    return safe_child(pre.parent, "post-commit")


def hook_bytes(root):
    cmd = ["import sys", "sys.path.insert(0,sys.argv[1])", "from workspace_autosync import after_commit",
           "sys.exit(after_commit(sys.argv[1]))"]
    argv = [Path(sys.executable).as_posix(), "-I", "-S", "-B", "-X", "utf8",
            "-c", ";".join(cmd), root.as_posix()]
    return ("#!/bin/sh\n# Workspace verified framework sync v1\nexec " + shlex.join(argv) + "\n").encode()


def installed(root):
    path = post_path(root)
    if not path.exists():
        return False
    require(path.is_file() and path.stat().st_nlink == 1 and path.stat().st_size < 4096
            and path.read_bytes() == hook_bytes(root) and os.access(path, os.X_OK))
    return True


def check_state(root, cfg, candidate_oid=None):
    pub = public(root)
    require(remote_format(cfg["remote"]) and OID.fullmatch(cfg["tip"]) and OID.fullmatch(cfg["source"]))
    require(value(root, "symbolic-ref", "HEAD") == cfg["branch"])
    require(value(pub, "symbolic-ref", "HEAD") == MAIN and (pub / ".git").is_dir())
    require(manage(root, root, True, "status", False) == "已禁止直接推送"
            and manage(root, pub, False, "status", False) == "已启用")
    require(value(pub, "remote", "get-url", "--all", "origin") == cfg["remote"]
            and value(pub, "remote", "get-url", "--push", "--all", "origin") == cfg["remote"])
    local = value(pub, "rev-parse", "HEAD")
    require(not value(pub, "status", "--porcelain") and local in (cfg["tip"], candidate_oid), "drift")
    live = remote_tip(pub, cfg["remote"])
    require(live in (cfg["tip"], candidate_oid) and (local == cfg["tip"] or live == local), "drift")
    return live


def remote_tip(pub, url, target=MAIN):
    require(remote_format(url) and value(pub, "ls-remote", "--get-url", url) == url)
    result = value(pub, "ls-remote", "--refs", url, target, network=True)
    oid, _, ref = result.partition("\t")
    require(OID.fullmatch(oid) and ref == target, "drift")
    return oid


def push(repo, url, target, tip, old):
    require(remote_tip(repo, url, target) == old, "drift")
    git(repo, "push", "--no-follow-tags", "--recurse-submodules=no", url, tip + ":" + target,
        network=True, expected=(target, tip, old))
    require(remote_tip(repo, url, target) == tip, "push")


def listing(repo, rev):
    result = {}
    for entry in git(repo, "ls-tree", "-rz", rev).split(b"\0"):
        if entry:
            header, name = entry.split(b"\t", 1)
            mode, _, oid = header.decode().split()
            result[name.decode()] = (mode, oid)
    return result


def blob(repo, item):
    mode, oid = item
    require(mode == "100644" and int(value(repo, "cat-file", "-s", oid)) <= MAX_BYTES, "scope")
    return git(repo, "cat-file", "blob", oid)


def selectable(name):
    return name in DISTRIBUTION or bool(re.fullmatch(r"tests/test_[a-z0-9_]+\.py", name))


def eligible(root, pub, tip, source):
    """Only files that were already public and matched at enrollment may update."""
    original, published = listing(root, source), listing(pub, tip)
    return sorted(n for n, item in original.items() if selectable(n) and item[0] == "100644"
                  and item == published.get(n))


def changes(root, cfg, revision):
    pub = public(root)
    git(root, "merge-base", "--is-ancestor", cfg["source"], revision)
    old, new = listing(root, cfg["source"]), listing(root, revision)
    parents = value(root, "rev-list", "--parents", "-1", revision).split()
    require(len(parents) == 2, "scope")
    before = listing(root, parents[1])
    published = listing(pub, cfg["tip"])
    allowed = set(cfg["files"])
    relevant = {n for n in old.keys() | new.keys() if selectable(n) or n in allowed}
    require(not git(root, "status", "--porcelain", "--", *sorted(relevant)), "drift")
    result = {}
    rules = policy(root, pub, pushing=True)
    for name in sorted(relevant):
        if old.get(name) == new.get(name):
            continue
        require(selectable(name) and name in allowed and name in new and name in old and before.get(name) == old[name]
                and old[name] == published.get(name), "scope")
        raw = blob(root, new[name])
        rules.path(name)
        rules.content(raw, name, name)
        if name in DISTRIBUTION:
            try:
                check_public(name, raw, rules)
            except ValueError:
                raise Stopped("privacy") from None
        result[name] = raw
    return result


def candidate(pub, tip, changed):
    # Build an isolated index from the public parent. Do not copy private commits,
    # branch names, authors, subjects, or anything from either local index.
    with tempfile.TemporaryDirectory(prefix="ws-index-") as folder:
        index = Path(folder) / "index"
        git(pub, "read-tree", tip, index=index)
        for name, raw in changed.items():
            oid = value(pub, "hash-object", "-w", "--stdin", data=raw)
            git(pub, "update-index", "--add", "--cacheinfo", "100644", oid, name, index=index)
        tree = value(pub, "write-tree", index=index)
        git(pub, "diff", "--cached", "--check", tip, index=index)
    oid = value(pub, "-c", "user.name=Workspace", "-c", "user.email=workspace@localhost",
                "commit-tree", tree, "-p", tip, "-m", "Sync verified workspace framework changes")
    require(set(value(pub, "diff", "--name-only", tip, oid).splitlines()) == changed.keys(), "scope")
    return oid


def verify_candidate(pub, oid, changed):
    # Materialize verified Git blobs without filters, local configuration or symlinks.
    with tempfile.TemporaryDirectory(prefix="ws-verify-") as folder:
        base = Path(folder)
        for name, item in listing(pub, oid).items():
            path = safe_child(base, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as out:
                out.write(blob(pub, item))
        suites = {Path(name).stem for name in changed if name.startswith("tests/test_")}
        suites.update(n for n in ("test_office_privacy", "test_privacy", "test_managed_privacy")
                      if (base / "tests" / (n + ".py")).is_file())
        commands = [["tests/check_workspace.py"], ["ws.py", "--help"]]
        if suites:
            commands.append(["-c", "import sys,unittest;sys.path.insert(0,'tests');unittest.main(module=None)",
                             *sorted(suites)])
        with tempfile.TemporaryDirectory(prefix="ws-test-home-") as temp:
            home = Path(temp)
            env = {k: v for k, v in os.environ.items() if k.upper() in
                   {"SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "TEMP", "TMP", "COMSPEC", "SYSTEMDRIVE"}}
            env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / ".codex"),
                       GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                       GIT_TERMINAL_PROMPT="0", CODEX_THREAD_ID="")
            for command in commands:
                result = subprocess.run([sys.executable, "-B", "-X", "utf8", *command],
                                        cwd=base, env=env, timeout=600, capture_output=True)
                require(result.returncode == 0, "test")


def sync(root, cfg, revision):
    pub = public(root)
    pending = load(root, PENDING)
    if pending and cfg["tip"] == pending.get("oid") and cfg["source"] == pending.get("revision"):
        check_state(root, cfg)
        save(data_file(root, PENDING), {})
        pending = {}
    changed = changes(root, cfg, revision)
    if not changed:
        require(not pending, "drift")
        return "same"
    if pending:
        oid = pending["oid"]
        require(pending["revision"] == revision and pending["parent"] == cfg["tip"]
                and OID.fullmatch(oid) and value(pub, "rev-list", "-1", "--parents", oid).split()
                == [oid, cfg["tip"]], "drift")
        expected = listing(pub, cfg["tip"])
        for name, raw in changed.items():
            expected[name] = ("100644", value(pub, "hash-object", "--stdin", data=raw))
        require(listing(pub, oid) == expected, "scope")
        check_state(root, cfg, oid)
    else:
        check_state(root, cfg)
        oid = candidate(pub, cfg["tip"], changed)
    scan(pub, policy(root, pub, pushing=True), [(MAIN, oid)])
    verify_candidate(pub, oid, changed)
    require(load(root, CONFIG) == cfg and installed(root) and value(root, "rev-parse", "HEAD") == revision, "drift")
    live = check_state(root, cfg, oid)
    require(changes(root, cfg, revision) == changed, "drift")
    save(data_file(root, PENDING, True), dict(time=timestamp(), oid=oid, revision=revision, parent=cfg["tip"]))
    save(data_file(root, LAST, True), dict(time=timestamp(), result="push", oid=oid))
    if live != oid:
        try:
            push(pub, cfg["remote"], MAIN, oid, cfg["tip"])
        except (OSError, subprocess.SubprocessError):
            raise Stopped("push") from None
    try:
        require(check_state(root, cfg, oid) == oid, "local")
        if value(pub, "rev-parse", "HEAD") == cfg["tip"]:
            git(pub, "merge", "--ff-only", oid)
        if value(pub, "rev-parse", "refs/remotes/origin/main") != oid:
            git(pub, "update-ref", "refs/remotes/origin/main", oid, cfg["tip"])
        require(value(pub, "rev-parse", "HEAD") == oid, "local")
        cfg.update(source=revision, tip=oid)
        save(data_file(root, CONFIG), cfg)
        save(data_file(root, PENDING), {})
    except (OSError, subprocess.SubprocessError, ValueError):
        raise Stopped("local") from None
    return "ok"


def complete(root, cfg):
    revision = value(root, "rev-parse", "HEAD")
    trailers = value(root, "log", "-1", "--format=%(trailers:key=Workspace-Complete,unfold)")
    require(trailers == MARK)
    try:
        result = sync(root, cfg, revision)
    except Stopped as exc:
        result = str(exc)
    except Blocked as exc:
        print(str(exc), file=sys.stderr)
        result = "privacy"
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        result = "error"
    attempted = load(root, LAST) if result in ("local", "push") else {}
    save(data_file(root, LAST, True), dict(time=timestamp(), result=result,
                                         oid=attempted.get("oid", cfg["tip"])))
    print("Workspace 自动同步", RESULTS[result], cfg["tip"][:12], file=sys.stderr)
    return 0 if result in ("ok", "same") else 2


def after_commit(folder):
    # A skipped/failed publication must not roll back the private commit.
    root = Path(folder)
    try:
        if Path.cwd().resolve() != root or value(root, "log", "-1", "--format=%(trailers:key=Workspace-Complete,unfold)") != MARK:
            return 0
        return control(root, "retry", True, None)
    except Exception:
        print("Workspace 自动同步未确认。请运行 autosync status，核对本地提交和远端。", file=sys.stderr)
        return 2


def configure(parser, key):
    parser.add_argument("op", choices=("status", "enable", "disable", "retry", "projects", "pause-projects", "queue", "drain"))
    parser.add_argument("--project", help="queue 或 drain 只处理指定项目")
    parser.add_argument("--remote", help="启用时指定已核对的公开 origin 地址")
    parser.add_argument("--apply", action="store_true", help="写入本机设置或重试验收完成的提交")


def control(root, op, apply, remote, project=None):
    from workspace_project_sync import QUEUE, configure_projects, drain
    if project and op not in ("queue", "drain"):
        raise ValueError("只允许为队列指定项目。")
    if op in ("queue", "drain"):
        if not project and load(root, PENDING):
            print("有一笔框架同步待确认，使用 autosync retry --apply 单独复核。")
        if op == "drain" and not apply:
            print("仅预览，复核并重试请加 --apply。")
        return drain(root, project, op == "drain" and apply)
    if op in ("projects", "pause-projects"):
        return configure_projects(root, op, apply)
    cfg = load(root, CONFIG)
    if op == "status":
        configure_projects(root, op, apply)
        print("待确认同步", len(load(root, QUEUE)) + bool(load(root, PENDING)), "项，详见 autosync queue。")
        print("框架自动同步", "已启用" if cfg and installed(root) else "未启用")
        if cfg:
            print("登记文件", len(cfg["files"]), "公开基线", cfg["tip"][:12])
        last = load(root, LAST)
        if last:
            print("最近结果", RESULTS.get(last.get("result"), RESULTS["error"]))
        return 0
    if op == "enable":
        require(not cfg and remote_format(remote) and not installed(root))
        pub = public(root)
        cfg = dict(remote=remote, branch=value(root, "symbolic-ref", "HEAD"),
                   tip=value(pub, "rev-parse", "HEAD"), source=value(root, "rev-parse", "HEAD"))
        check_state(root, cfg)
        scan(pub, policy(root, pub, pushing=True), [(MAIN, cfg["tip"])])
        cfg["files"] = eligible(root, pub, cfg["tip"], cfg["source"])
        require("ws.py" in cfg["files"] and "workspace_autosync.py" in cfg["files"], "scope")
        print("仅更新已公开且与源版本一致的框架文件", len(cfg["files"]), "个。目标 origin/main。")
    elif op == "retry":
        require(cfg and installed(root))
    elif op == "disable":
        require(cfg and installed(root))
    if not apply:
        print("仅预览，未写入或推送。执行请加 --apply。")
        return 0
    with workspace_lock(data_file(root, "publication", True).parent):
        if op == "retry":
            require(load(root, CONFIG) == cfg)
            return complete(root, cfg)
        path = post_path(root)
        if op == "disable":
            require(load(root, CONFIG) == cfg and installed(root))
            path.unlink()
            save(data_file(root, CONFIG), {})
            print("已关闭框架自动同步，推送前保护保持原状。")
        else:
            require(not load(root, CONFIG) and not installed(root))
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                tmp.write(hook_bytes(root))
                staged = Path(tmp.name)
            try:
                staged.chmod(0o755)
                os.link(staged, path)
                try:
                    save(data_file(root, CONFIG, True), cfg)
                except Exception:
                    path.unlink()
                    raise
            finally:
                staged.unlink(missing_ok=True)
            print("已启用。仅在本分支提交末尾有验收标记时尝试同步。")
    return 0


def run(root, args):
    try:
        return control(root, args.op, args.apply, args.remote, args.project)
    except Stopped as exc:
        print("自动同步已停止", RESULTS[str(exc)], file=sys.stderr)
    except Blocked as exc:
        print(str(exc), file=sys.stderr)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        print("自动同步未完成，核对仓库、配置与远端。", file=sys.stderr)
    return 2
