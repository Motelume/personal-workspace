"""Install a repository-local Git hook. No global configuration or network requests."""
import os
from pathlib import Path
import shlex
import sys
import tempfile

from workspace_common import safe_child, workspace_lock
from workspace_connect import linked_checkout
from workspace_locations import location_issue, read_locations
from workspace_privacy import Blocked, MAX_BYTES, OID, git, policy, scan
from workspace_runtime import data_file, engine, load, save

AUTO = "privacy/auto.json"


def configure(p, key):
    p.add_argument("op", choices=("status", "check", "install", "remove"))
    target = p.add_mutually_exclusive_group()
    target.add_argument("--project", help="按项目名使用已登记的实际目录")
    target.add_argument("--public", action="store_true", help="工作区旁同名加 -public 的公开仓库")
    target.add_argument("--workspace", action="store_true", help="禁止直接推送私人工作区")
    target.add_argument("--all", action="store_true", help="私人工作区、现有公开副本及全部登记项目")
    p.add_argument("--auto", action="store_true", help="配合 --all，管理以后 link 时的自动安装")
    p.add_argument("--apply", action="store_true", help="执行安装或撤销，默认仅预览")
    p.add_argument("--file", help="仅核验项目内一个相对路径，可用于未初始化 Git 的项目")


def hook(root, private):
    try:
        updates = []
        for line in sys.stdin.buffer:
            fields = line.decode("utf8").rstrip("\r\n").split(" ")
            if len(fields) != 4 or not all(fields) or not OID.fullmatch(fields[3]):
                raise Blocked("无法核验 Git 推送信息。")
            _, oid, remote, _ = fields
            if not OID.fullmatch(oid):
                raise Blocked("无效的 Git 对象编号。")
            if oid.strip("0"):
                updates.append((remote, oid))
        if not updates:
            return 0
        if private:
            raise Blocked("私人工作区禁止直接推送，请使用独立公开副本或 release。")
        count = scan(Path.cwd(), policy(Path(root)), updates)
        print(f"Workspace 隐私检查通过，已核验 {count} 个历史对象。", file=sys.stderr)
        return 0
    except Blocked as exc:
        print(f"Workspace 阻止推送　{exc}", file=sys.stderr)
    except Exception:
        print("Workspace 无法完成隐私检查，已阻止推送。请运行 privacy status。", file=sys.stderr)
    return 1


def script(root, private):
    # -I -S keeps imports independent of the repository, PYTHONPATH and user site.
    command = ["import sys", "sys.path.insert(0,sys.argv[1])", "from workspace_push import hook",
               f"sys.exit(hook(sys.argv[2],{private}))"]
    args = [Path(sys.executable).as_posix(), "-I", "-S", "-B", "-X", "utf8", "-c", ";".join(command),
            Path(__file__).resolve().parent.as_posix(), root.as_posix()]
    return ("#!/bin/sh\n# Workspace privacy pre-push v1\nexec " + shlex.join(args) + "\n").encode()


def hook_path(repo):
    if location_issue(repo):
        raise Blocked("目录已移动或经过链接。")
    marker = safe_child(repo, ".git")
    if not marker.exists():
        return None, False
    home = linked_checkout(repo) if marker.is_file() else repo
    if not home or location_issue(home) or not safe_child(home, ".git").is_dir():
        raise Blocked("无法核对 Git 主目录。")
    if Path(git(repo, "rev-parse", "--show-toplevel")) != repo:
        raise Blocked("项目不是独立 Git 根目录。")
    path = safe_child(home, ".git/hooks/pre-push")
    actual = git(repo, "rev-parse", "--path-format=absolute", "--git-path", "hooks/pre-push")
    if path != Path(actual):
        raise Blocked("已有自定义 hooksPath，保留原配置，自动检查未接管。")
    return path, home != repo


def manage(root, repo, private, op, apply):
    path, shared = hook_path(repo)
    if path is None:
        return "无独立 Git 仓库"
    expected = script(root, private)
    note = "（同仓库工作树共用）" if shared else ""
    if path.exists():
        if (not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_size != len(expected)
                or path.read_bytes() != expected):
            raise Blocked("已有其他或已改动的 pre-push，原件已保留。")
        if op == "remove":
            if not apply:
                return "将撤销" + note
            path.unlink()
            return "已撤销" + note
        if not os.access(path, os.X_OK):
            raise Blocked("pre-push 不可执行。")
        return ("已禁止直接推送" if private else "已启用") + note
    if op != "install":
        return "未安装"
    if not apply:
        return "将安装" + note
    path.parent.mkdir(exist_ok=True)
    # Publish a complete executable without replacing any concurrent installer.
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".ws-push-", delete=False) as tmp:
        staged = Path(tmp.name)
    try:
        staged.write_bytes(expected)
        staged.chmod(0o755)
        os.link(staged, path)
    finally:
        staged.unlink(missing_ok=True)
    return manage(root, repo, private, "status", False)


def auto_enabled(root):
    state = load(root, AUTO)
    if state and state != {"workspace": str(root)}:
        raise Blocked("自动安装的本机归属不符，先核对 privacy/auto.json。")
    return bool(state)


def after_link(root, location):
    try:
        if auto_enabled(root):
            print("推送前隐私检查", manage(root, location, False, "install", True))
    except (OSError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, Blocked) else "本机安装失败。"
        print("关联已保存，推送保护待核对", reason, "请运行 privacy status。", file=sys.stderr)


def before_detach(root, name, replacement=None):
    old = next((path for key, path in read_locations(root).items()
                if os.path.normcase(key) == os.path.normcase(name)), None)
    if old is None or old == replacement or not old.exists():
        return
    try:
        path, _ = hook_path(old)
        owned = path and path.is_file() and path.stat().st_size < 8192 and path.read_bytes() == script(root, False)
    except (OSError, ValueError):
        # Preserve the ability to remove an offline association.
        return
    if owned:
        raise ValueError(f"先核对同仓库的工作树，再运行 privacy remove --project {name} --apply 撤销原钩子。")


def targets(root, a=None):
    public = root.with_name(root.name + "-public")
    if (a and a.public) or (not (a and (a.workspace or a.project)) and public.is_dir()):
        yield "公开副本", public, False
        if a and a.public:
            return
    if not a or not a.project:
        yield "私人工作区", root, True
        if a and a.workspace:
            return
    locations = read_locations(root)
    names = [engine().named_project(root, a.project).name] if a and a.project else engine().project_ids(root)
    for name in names:
        yield name, locations.get(name, safe_child(root, "projects/" + name)), False


def coverage_issues(root):
    try:
        if not auto_enabled(root):
            return
        policy(root)
        for label, repo, private in targets(root):
            try:
                result = manage(root, repo, private, "status", False)
                if result == "未安装":
                    yield f"{label} 缺少推送保护，请用 privacy status 核对。"
            except (ValueError, OSError):
                yield f"{label} 推送保护无法核验，请用 privacy status 核对。"
    except (OSError, ValueError):
        yield "推送保护配置无法读取，请核对工作区和本机隐私设置。"


def check(root, repo, private, file):
    if private:
        raise Blocked("私人工作区禁止直接推送，请检查 --public 或指定 --project。")
    if file:
        if location_issue(repo):
            raise Blocked("原目录不可用。")
        rules = policy(root)
        rules.path(file)
        path = safe_child(repo, file)
        if not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_size > MAX_BYTES:
            raise Blocked("仅能检查上限以内的独立普通文件。")
        with path.open("rb") as stream:
            rules.content(stream.read(MAX_BYTES + 1), "指定文件")
        return "通过，仅检查指定文件，未检查 Git 历史"
    if location_issue(repo) or not safe_child(repo, ".git").exists():
        raise Blocked("没有可检查的独立仓库。")
    if Path(git(repo, "rev-parse", "--show-toplevel")) != repo:
        raise Blocked("仓库根目录不匹配。")
    refs = git(repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads", "refs/tags")
    updates = [line.split(" ", 1) for line in refs.splitlines()]
    if not updates:
        raise Blocked("没有可核验的本地分支或标签。")
    count = scan(repo, policy(root), updates)
    return f"通过，{len(updates)} 个分支或标签，核验 {count} 个历史对象"


def run(root, a):
    write = a.op in ("install", "remove")
    if a.op == "check" and not (a.project or a.public):
        raise ValueError("核验完整历史请显式指定 --public 或 --project 项目名。")
    if a.file is not None and (not a.file or a.op != "check"):
        raise ValueError("--file 只适用于 check，请指定非空的相对路径。")
    if write and not (a.all or a.project or a.public or a.workspace):
        raise ValueError("请指定 --project、--workspace、--public 或 --all。")
    if (a.auto and not (a.all and write)) or (a.apply and not write):
        raise ValueError("--auto 只适用于批量安装或撤销，--apply 只用于写入。")
    if a.op == "status":
        print("关联新项目时自动安装", "已启用" if auto_enabled(root) else "未启用")
    errors = 0
    for label, repo, private in targets(root, a):
        try:
            if a.op == "check":
                result = check(root, repo, private, a.file)
            else:
                result = manage(root, repo, private, a.op, a.apply)
                if write and not a.all and result == "无独立 Git 仓库":
                    raise Blocked("没有独立 Git 仓库，未改动上层目录。")
            print(label, result)
        except (ValueError, OSError) as exc:
            errors += 1
            print(label, str(exc) if isinstance(exc, Blocked) else "无法核验仓库或钩子，原配置请人工核对。",
                  file=sys.stderr)
    if a.auto:
        print("关联新项目时自动安装", "开启" if a.op == "install" else "关闭")
        if a.apply:
            with workspace_lock(root):
                auto_enabled(root)
                save(data_file(root, AUTO, True), {"workspace": str(root)} if a.op == "install" else {})
    if write and not a.apply:
        print("仅预览。实际执行请加 --apply。")
    return 2 if errors else 0
