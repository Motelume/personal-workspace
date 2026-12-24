"""Install a repository-local Git hook. No global configuration or network requests."""
from datetime import datetime
import os
import re
from pathlib import Path
import shlex
import sys
import tempfile

from workspace_common import safe_child, timestamp, workspace_lock
from workspace_connect import linked_checkout
from workspace_locations import location_issue, read_locations
import workspace_office as office
import workspace_media as media
from workspace_privacy import (Blocked, COMPARISONS, MAX_BYTES, METADATA_FIELDS, OID, REASONS,
                               git, policy, scan)
from workspace_runtime import data_file, engine, identity, load, save

AUTO = "privacy/auto.json"


def configure(p, key):
    p.add_argument("op", choices=("status", "check", "report", "sanitize", "last", "install", "remove"),
                   help="report 汇总各分支和标签的历史风险，sanitize 预览 Office 脱敏副本，last 查看本机最近一次推送前检查的脱敏摘要")
    target = p.add_mutually_exclusive_group()
    target.add_argument("--project", help="按项目名使用已登记的实际目录")
    target.add_argument("--public", action="store_true", help="工作区旁同名加 -public 的公开仓库")
    target.add_argument("--workspace", action="store_true", help="禁止直接推送私人工作区")
    target.add_argument("--all", action="store_true", help="私人工作区、现有公开副本及全部登记项目")
    p.add_argument("--auto", action="store_true", help="配合 --all，管理以后 link 时的自动安装")
    p.add_argument("--apply", action="store_true", help="执行安装、撤销或生成脱敏副本，默认仅预览")
    p.add_argument("--file", help="check 或 sanitize 的项目内相对路径，可用于未初始化 Git 的项目")


def receipt_name(repo):
    return "cache/privacy-push/" + identity(os.path.normcase(str(repo))) + ".json"


def remember(root, repo, updates, error=None):
    """The last hook result only. No user text, repository paths, refs, URLs or Git stderr."""
    row = dict(time=timestamp(), rule=error.rule if error else "pass",
               tip=updates[0][1][:12] if len(updates) == 1 else "")
    if error:
        row.update(snapshot=error.snapshot, blob=error.blob[:12], line=error.line, field=error.field,
                   comparison=error.comparison, base=error.base)
        if error.findings:
            row.update(document=error.document, findings=error.findings)
    try:
        # A missing/unwritable private store never changes the decision.
        if not root.is_absolute() or not (root / "workspace.json").is_file():
            return False
        save(data_file(root, receipt_name(repo), True), row)
        return True
    except (OSError, ValueError, TypeError, RecursionError):
        return False


def last_result(root, repo):
    row = load(root, receipt_name(repo))
    if row == {}:
        return "无记录。仅保留本机新版推送钩子最近一次检查结果。"
    try:
        when = datetime.fromisoformat(row["time"]).isoformat(timespec="seconds")
        rule, tip = row["rule"], row["tip"]
        if not re.fullmatch("[a-f0-9]{12}|", tip):
            raise ValueError()
        caption = "最近一次本机推送前检查 " + when + (" · 待推送 " + tip if tip else "")
        if rule == "pass":
            return caption + "\n检查通过，不能据此确认远端已接收。"
        line = row["line"]
        if (rule not in REASONS or row["comparison"] not in ("", *COMPARISONS)
                or row["field"] not in ("", "说明正文", *METADATA_FIELDS.values())
                or (line is not None and (type(line) is not int or not 1 <= line <= MAX_BYTES))
                or any(not re.fullmatch("[a-f0-9]{12}|", row[k]) for k in ("snapshot", "blob", "base"))):
            raise ValueError()
        location = " · ".join(label + row[k] for k, label in
                              (("snapshot", "提交快照 "), ("blob", "对象 ")) if row[k])
        error = Blocked(location, rule, line=line)
        if "findings" in row or "document" in row:
            findings = row["findings"]
            schema = office if row["document"] in office.LABELS else media
            if (row["document"] not in schema.LABELS or not isinstance(findings, list)
                    or not 1 <= len(findings) <= schema.MAX_FINDINGS):
                raise ValueError()
            for item in findings:
                if (not isinstance(item, list) or len(item) != 3 or item[0] not in REASONS
                        or item[1] not in schema.AREAS or not schema.LOCATION.fullmatch(item[2])):
                    raise ValueError()
            if findings[0][0] != rule:
                raise ValueError()
            error.document, error.findings = row["document"], findings
        error.base, error.comparison, error.field = row["base"], row["comparison"], row["field"]
        return caption + "\n当时阻止推送　" + str(error) + "\n仅记录当时的首个阻断项，当前状态请重新核验。"
    except (TypeError, KeyError, ValueError, OverflowError):
        raise Blocked("最近检查摘要无效，已隐藏。请重新核验。") from None


def hook(root, private):
    updates, remote_tips = [], []
    root, repo = Path(root), Path.cwd()
    try:
        for line in sys.stdin.buffer:
            fields = line.decode("utf8").rstrip("\r\n").split(" ")
            if len(fields) != 4 or not all(fields) or not OID.fullmatch(fields[3]):
                raise Blocked("无法核验 Git 推送信息。")
            _, oid, remote, old = fields
            if not OID.fullmatch(oid):
                raise Blocked("无效的 Git 对象编号。")
            if oid.strip("0"):
                updates.append((remote, oid))
                remote_tips.append(old)
        expected = os.environ.get("WS_EXPECTED_PUSH")
        if expected and (len(updates) != 1 or expected != " ".join((*updates[0], remote_tips[0]))):
            raise Blocked("自动同步目标或远端版本已变化。")
        if not updates:
            return 0
        if private:
            raise Blocked("本次目标来自私人工作区。", "私人工作区禁止直接推送")
        count = scan(repo, policy(root, repo, pushing=True), updates, remote_tips=remote_tips)
    except Blocked as exc:
        error = exc
    except Exception:
        error = Blocked("Workspace 无法完成隐私检查，错误详情已隐藏。")
    else:
        print(f"Workspace 隐私检查通过，已核验 {count} 个历史对象。", file=sys.stderr)
        if not remember(root, repo, updates):
            print("本次未保存检查摘要。", file=sys.stderr)
        return 0
    print(f"Workspace 阻止推送　{error}", file=sys.stderr)
    print("检查在首个阻断项停止，不能据此认定其余内容已通过。", file=sys.stderr)
    if remember(root, repo, updates, error):
        print("工作区查询命令　.\\ws.cmd privacy last --all（仅在本机查看）。", file=sys.stderr)
    else:
        print("本次未保存检查摘要。", file=sys.stderr)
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


def read_file(repo, file, rules):
    if location_issue(repo):
        raise Blocked("原目录不可用。")
    rules.path(file)
    path = safe_child(repo, file)
    if not path.is_file() or path.stat().st_nlink != 1:
        raise Blocked("仅能检查独立普通文件。")
    if path.stat().st_size > MAX_BYTES:
        raise Blocked("指定文件超过单对象检查上限。", "对象超过 8 MiB")
    with path.open("rb") as stream:
        if os.fstat(stream.fileno()).st_nlink != 1:
            raise Blocked("仅能检查独立普通文件。")
        return stream.read(MAX_BYTES + 1)


def sanitize(root, repo, file, apply):
    from workspace_sanitize import prepare, refuse, save_copy
    rules = policy(root, repo)
    raw = read_file(repo, file, rules)
    ext = office.suffix(file)
    candidate, changes = prepare(raw, ext, rules)
    if not changes:
        return "单文件检查通过，没有可自动清理的项目，未生成副本。"
    summary = "清理项目　" + changes + "\n候选副本通过单文件复查，未检查 Git 历史。"
    if not apply:
        return summary + "\n仅在内存中预览，未写文件。确认生成副本请加 --apply。"

    def check_source():
        if read_file(repo, file, rules) != raw:
            refuse("原件在处理期间发生变化，请重新预览。")

    if root.with_name(root.name + "-data").resolve().is_relative_to(repo.resolve()):
        refuse("私人副本目录位于源项目内，请先核对项目根目录。")
    relative, action = save_copy(root, candidate, ext, check_source)
    return summary + f"\n已{action}副本　../{root.name}-data/{relative}\n原件和 Git 历史未改动。"


def check(root, repo, private, file, *, full=False):
    if private:
        raise Blocked("请检查 --public 或指定 --project。", "私人工作区禁止直接推送")
    if file:
        rules = policy(root, repo)
        rules.content(read_file(repo, file, rules), "指定文件", format_hint=file)
        return "通过，仅检查指定文件，未检查 Git 历史"
    if location_issue(repo) or not safe_child(repo, ".git").exists():
        raise Blocked("没有可检查的独立仓库。")
    if Path(git(repo, "rev-parse", "--show-toplevel")) != repo:
        raise Blocked("仓库根目录不匹配。")
    refs = git(repo, "for-each-ref", "--sort=refname", "--sort=-HEAD",
               "--format=%(refname) %(objectname)", "refs/heads", "refs/tags")
    updates = [line.split(" ", 1) for line in refs.splitlines()]
    if not updates:
        raise Blocked("没有可核验的本地分支或标签。")
    if full:
        from collections import Counter
        totals = Counter()

        def report(exc):
            totals[REASONS[exc.rule][0]] += 1
            print(f"风险项 {sum(totals.values())}　{exc}")

        print("仅核验本地分支和标签。相同路径与版本只列一次，未包含未提交改动。")
        count = scan(repo, policy(root, repo), updates, report=report)
        try:
            policy(root, repo, pushing=True)
        except Blocked as exc:
            report(exc)
        summary = f"核验 {count} 个历史对象，共 {sum(totals.values())} 个阻断项。"
        if totals:
            print(summary, "按每项首要类别汇总", "　".join(f"{k} {v}" for k, v in totals.items()))
            return None
        return summary
    count = scan(repo, policy(root, repo, pushing=True), updates)
    return f"通过，{len(updates)} 个分支或标签，核验 {count} 个历史对象"


def run(root, a):
    write = a.op in ("install", "remove")
    if a.op == "last" and not (a.project or a.public or a.workspace or a.all):
        raise ValueError("请用 privacy last --project 项目名、--public、--workspace 或 --all 指定查询范围。")
    if a.op in ("check", "report") and not (a.project or a.public):
        raise ValueError("核验完整历史请显式指定 --public 或 --project 项目名。")
    if a.op == "sanitize" and (not (a.project or a.public) or not a.file):
        raise ValueError("请用 privacy sanitize --project 项目名 或 --public 并指定 --file 相对路径。")
    if a.file is not None and (not a.file or a.op not in ("check", "sanitize")):
        raise ValueError("--file 只适用于 check 和 sanitize，请指定非空的相对路径。")
    if write and not (a.all or a.project or a.public or a.workspace):
        raise ValueError("请指定 --project、--workspace、--public 或 --all。")
    if (a.auto and not (a.all and write)) or (a.apply and not write and a.op != "sanitize"):
        raise ValueError("--auto 只适用于批量安装或撤销，--apply 只用于写入。")
    if a.op == "status":
        print("关联新项目时自动安装", "已启用" if auto_enabled(root) else "未启用")
    errors = 0
    for label, repo, private in targets(root, a):
        try:
            if a.op in ("check", "report"):
                result = check(root, repo, private, a.file, full=a.op == "report")
                if result is None:
                    errors += 1
                    continue
            elif a.op == "sanitize":
                result = sanitize(root, repo, a.file, a.apply)
            elif a.op == "last":
                result = last_result(root, repo)
            else:
                result = manage(root, repo, private, a.op, a.apply)
                if write and not a.all and result == "无独立 Git 仓库":
                    raise Blocked("没有独立 Git 仓库，未改动上层目录。")
            if a.op == "status" and label not in ("私人工作区", "公开副本"):
                from workspace_privacy import project_rules
                rules = project_rules(root, label)
                if rules:
                    result += f"　项目附加禁词 {len(rules.get('terms', []))}，别名 {len(rules.get('aliases', []))}"
                    result += "，禁止推送" if rules.get("block_push") else ""
                    result += "，本仓已允许自身名称" if rules.get("allow_own_name") else ""
            print(label, result)
        except (ValueError, OSError) as exc:
            errors += 1
            fallback = ("无法安全读取或保存脱敏副本，请核对相对路径、文件和私人目录。"
                        if a.op == "sanitize" else "无法核验仓库或钩子，原配置请人工核对。")
            print(label, str(exc) if isinstance(exc, Blocked) else fallback, file=sys.stderr)
            if a.op == "report":
                print("报告不完整，请核对历史与仓库状态。", file=sys.stderr)
            if a.op == "check" and not a.file:
                print("全历史检查在首个阻断项停止。此处检查本地分支和标签，未与远端比较。", file=sys.stderr)
    if a.auto:
        print("关联新项目时自动安装", "开启" if a.op == "install" else "关闭")
        if a.apply:
            with workspace_lock(root):
                auto_enabled(root)
                save(data_file(root, AUTO, True), {"workspace": str(root)} if a.op == "install" else {})
    if write and not a.apply:
        print("仅预览。实际执行请加 --apply。")
    return 2 if errors else 0
