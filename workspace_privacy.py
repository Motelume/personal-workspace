"""Local-only publication checks. Inspect immutable Git objects, never the checkout."""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import unicodedata
from urllib.parse import unquote

from workspace_locations import read_locations
import workspace_office as office
import workspace_media as media
from workspace_runtime import engine, load


HIT = "命中隐私规则"
UNKNOWN = "无法自动核验"
DENIED = "推送策略限制"
METADATA_FIELDS = {b"author": "作者信息", b"committer": "提交者信息", b"tagger": "标签创建者"}
# Only constant rule labels and suggestions may be replayed from a local receipt.
REASONS = {
    "私人项目名或禁用词": (HIT, "核对项目名、别名和禁用词，脱敏后复查相关历史。"),
    "私人绝对路径": (HIT, "改用相对路径，检查历史版本是否仍含私人目录。"),
    "疑似凭据或私钥": (HIT, "移除凭据并核对历史。如已暴露，请在对应服务撤销或轮换。"),
    "联系邮箱": (HIT, "核对提交身份、说明或文件中的邮箱。新提交可用 GitHub 无回复邮箱，旧记录仍需复核。"),
    "疑似手机号": (HIT, "核对联系方式并脱敏，检查旧提交中是否仍有原值。"),
    "受保护的文件名": (HIT, "核对该路径是否包含私人配置或原始资料，将其排除在公开历史之外。"),
    "Word 文档": (UNKNOWN, "在本机核对正文、批注、修订、属性和嵌入文件。公开时另备可核验的脱敏文本和干净历史。"),
    "非 UTF-8 内容": (UNKNOWN, "确认文件类型。文本请转换为 UTF-8，其他格式需单独审查并准备可核验的发布版本。"),
    "二进制内容": (UNKNOWN, "单独核对实际文件，准备可核验的发布版本，勿只改扩展名。"),
    "未核验的 LFS 内容": (UNKNOWN, "这里只看到了 LFS 指针，请单独核对实际文件。"),
    "对象超过 8 MiB": (UNKNOWN, "单独审查大文件，准备不含未核验大对象的公开历史。"),
    "未核验的子模块": (UNKNOWN, "请单独核验子模块指向的仓库和版本。"),
    "历史对象缺失": (UNKNOWN, "在完整克隆中重新检查，浅克隆可能缺少父提交。"),
    "项目禁止推送": (DENIED, "核对项目的本机推送策略和授权，不要跳过钩子。"),
    "私人工作区禁止直接推送": (DENIED, "请使用独立公开副本或 release。"),
    "隐私配置异常": (UNKNOWN, "核对本机项目登记与隐私配置，再运行 privacy status。"),
    "Office 无法安全生成副本": (UNKNOWN, "保留原件，请在原应用中人工核对后再试。"),
    "检查未完成": (UNKNOWN, "运行 privacy status 核对钩子和项目配置，再在完整仓库中复查。"),
}
REVIEW = "需人工复核"
REASONS.update({rule: (REVIEW if rule == office.IDENTITY else UNKNOWN, advice)
                for rule, advice in office.ADVICE.items()})
REASONS.update({rule: (REVIEW if rule == media.IDENTITY else HIT if rule == media.GPS else UNKNOWN, advice)
                for rule, advice in media.ADVICE.items()})
COMPARISONS = {
    "same": "该文件与远端原快照同一路径的内容相同。完整历史检查也覆盖已有文件。",
    "changed": "该文件与远端原快照同一路径的内容不同，需核对变更来源。",
    "absent": "远端原快照未找到同一路径，不能据此判断首次引入时间。",
    "new": "新建远端引用，没有该引用的旧快照可供对比。",
    "unknown": "本地无法对比远端原快照，文件来源待核实。",
    "multiple": "涉及多个推送目标，未将问题归到单一远端快照。",
}


class Blocked(ValueError):
    """Keep printable locations separate from the path-free receipt."""
    def __init__(self, message, rule="检查未完成", *, line=None):
        super().__init__(message)
        self.rule = rule
        self.line = line
        self.snapshot = self.blob = self.comparison = self.base = ""
        self.path = self.field = self.prefix = ""
        self.document, self.findings = "", []
        self.copy_review = False

    def __str__(self):
        category, advice = REASONS[self.rule]
        number = f" 第 {self.line} 行" if self.line else ""
        rows = [f"{category} · {self.rule}{number}"]
        if self.args[0]:
            rows.append(self.prefix + str(self.args[0]) + (f"（{self.field}）" if self.field else ""))
        if category == HIT:
            rows[0] += "（敏感值已隐藏）"
        if self.findings:
            rows[0] = f"{category} · {self.document} 文档（仅列代表位置，字段值已隐藏）"
            grouped = {}
            for rule, area, loc in self.findings:
                grouped.setdefault(rule, []).append(area + (" · " + loc if loc else ""))
            for rule, places in grouped.items():
                label = "、".join(places)
                if rule == office.IDENTITY:
                    rows.append(f"需人工复核　{label}等身份字段非空，可能是人名或应用默认值。")
                elif rule == office.OPAQUE:
                    rows.append(f"无法自动核验　{label}。")
                else:
                    rows.append(f"{REASONS[rule][0]}　{rule}（{label}）")
            if any(REASONS[rule][0] == UNKNOWN for rule in grouped):
                rows.append("检查不完整，不能据此判断有无隐私泄露。")
            advice = "".join(dict.fromkeys(REASONS[rule][1] for rule in grouped))
            if self.document in office.LABELS and not self.copy_review and any(area in {
                    *office.FIELDS.values(), "预览缩略图", "WMF 预览缩略图", "打印机设置", "批注"
            } for _, area, _ in self.findings):
                advice += " 可用 privacy sanitize --project 项目名 --file 相对路径 预览当前文件，仍需核验历史。"
        elif self.rule == "Word 文档":
            rows.append("旧版检查器未解析 Word 文档内部，未判定存在隐私泄露。请用新版重新核验。")
        elif category == UNKNOWN:
            rows.append("检查未完成，不能据此判断内容是否含隐私。")
        if self.comparison:
            base = (" " + self.base) if self.base else ""
            rows.append(f"对比{base}　" + COMPARISONS[self.comparison])
        rows.append("下一步　" + advice)
        return "\n".join(rows)


MAX_BYTES = 8 * 1024 * 1024
OID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
EMAIL = re.compile(r"(?i)[\w.%+-]{1,64}@([\w.-]{1,253}\.[a-z]{2,})(?![a-z0-9_-])")
EXAMPLES = {"users.noreply.github.com", "example.com", "example.org", "example.net", "example.invalid"}
KEY = re.compile(
    r"(?i)-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|"
    r"(?:gh[pousr]_|github_pat_|sk-|xox[baprs]-)[\w-]{15,}|(?:AKIA|ASIA)[A-Z0-9]{16}\b|"
    r"\b(?:https?|ssh|postgres(?:ql)?|mysql)://[^\s/@]+:[^\s/@]+@|"
    r"\bbearer[ \t]+[a-z0-9._~+/-]{12,}")
ASSIGNMENT = re.compile(
    r"""(?i)(?<![a-z0-9])(?:api[_-]?key|password|passwd|(?:access[_-]?|auth[_-]?|refresh[_-]?)?token|"""
    r"""(?:client[_-]?)?secret(?:[_-]?access[_-]?key)?)["']?\s*[:=]\s*"""
    r"""(?:["']([^"'\r\n]{8,})["']|([\w+/.=-]{8,})(?![\w+/.=(\-]))""")
HOME = re.compile(r"(?i)(?:[a-z]:[\\/]+(?:users|documents and settings)[\\/]+|/(?:home|users)/)[^/\\\s]+")
PHONE = re.compile(r"(?<![0-9A-Za-z_])(?:\+?86[ -]?)?1[3-9]\d[ -]?\d{4}[ -]?\d{4}(?![0-9A-Za-z_])")
PRIVATE = {".env", ".local", ".git", ".codex", ".claude", ".ssh", ".aws", ".git-credentials",
           "id_rsa", "id_ed25519", "credentials.json", "workspace.json", "capabilities.json",
           "sessions", "backups", ".npmrc", ".pypirc"}
SEPARATORS = re.compile(r"[\s._\-\u200b-\u200f\ufeff]+")
# SHA-256 prefixes of five complete, reviewed synthetic credential test lines.
FIXTURES = {
    "tests/test_hook_resilience.py": {"338ba36b6e06e22b14056b816a142b43", "2a09a318e218976c9f22acf3f4923713",
                                     "2a5db5600d4b6c55f08291e139591e1b"},
    "tests/test_prompt_advice.py": {"1d2973a26a98a796268a512b2428c968"},
    "tests/test_smart_resume.py": {"18c9508cf26535c1d938f6f4737f07e7"},
}


def folded(value):
    return SEPARATORS.sub("", unicodedata.normalize("NFKC", value).casefold())


def project_rules(root, name):
    from workspace_common import validate_slug
    options = load(root, f"privacy/projects/{validate_slug(name)}.json")
    if (not isinstance(options, dict) or set(options) - {"allow_own_name", "terms", "block_push", "aliases"}
            or any(type(options.get(key, False)) is not bool for key in ("allow_own_name", "block_push"))):
        raise ValueError()
    for key in ("terms", "aliases"):
        values = options.get(key, [])
        if not isinstance(values, list) or any(not isinstance(x, str) or not folded(x) for x in values):
            raise ValueError()
    return options


def policy(root, repo=None, *, pushing=False, sharing_from=None):
    try:
        locations = read_locations(root)
        # Protect external IDs and distinctive internal slugs. Single common words
        # such as 'report' collide with the distribution's own commands.
        names = set(locations)
        for name in engine().project_ids(root):
            if name != "study-rooms" and not re.fullmatch("[a-z]{1,7}", name):
                names.add(name)
        extra = load(root, "privacy/terms.json", [])
        public = load(root, "privacy/public-projects.json", [])
        for items in (extra, public):
            if not isinstance(items, list) or any(not isinstance(x, str) or not folded(x) for x in items):
                raise ValueError()
        names.difference_update(public)
        restricted = set(extra)
        for name in sorted(set(engine().project_ids(root)) | set(locations)):
            rules = project_rules(root, name)
            if not rules:
                continue
            target = locations.get(name, root / "projects" / name)
            own = repo is not None and repo == target
            if own and rules.get("allow_own_name"):
                names.discard(name)
            restricted.update(rules.get("aliases", ()))
            # A shared checkout may inherit restrictions, never a name exemption.
            shared = False
            if repo and not own and (target / ".git").exists() and (repo / ".git").exists():
                from workspace_connect import linked_checkout
                shared = (linked_checkout(target) or target) == (linked_checkout(repo) or repo)
            if own or shared or name == sharing_from:
                restricted.update(rules.get("terms", ()))
                if pushing and rules.get("block_push"):
                    raise Blocked("本项目设置了禁止推送。", "项目禁止推送")
        return Policy(names | restricted, [root, root.with_name(root.name + "-data"), *locations.values()])
    except Blocked:
        raise
    except (OSError, ValueError, TypeError, RecursionError):
        raise Blocked("隐私规则或项目登记无法读取。", "隐私配置异常") from None


class Policy:
    def __init__(self, names=(), directories=()):
        short = {x.casefold() for x in names if re.fullmatch("[a-zA-Z0-9]{1,7}", x)}
        self.words = [re.compile(r"(?<![a-z0-9])" + re.escape(x) + r"(?![a-z0-9])", re.I) for x in short]
        self.names = {folded(x) for x in names if folded(x) and x.casefold() not in short}
        self.paths = {p.as_posix().casefold() for p in (*directories, Path.home()) if p != p.parent}

    def reason(self, text, path=""):
        reason = self._reason(text, path)
        if reason:
            return reason
        # Inspect one decoded representation as well as the original bytes.
        value = unquote(text) if "%" in text else text
        if "\\u" in value:
            value = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), value)
        if value != text:
            return self._reason(value, path)

    def _reason(self, text, path):
        if "\0" in text:
            return "二进制内容"
        if any(pattern.search(text) for pattern in self.words):
            return "私人项目名或禁用词"
        if self.names:
            value = folded(text)
            if any(x in value for x in self.names):
                return "私人项目名或禁用词"
        check = text
        if path in FIXTURES:
            check = "\n".join("" if hashlib.sha256(s.encode()).hexdigest()[:32] in FIXTURES[path] else s
                              for s in text.split("\n"))
        if KEY.search(check) or ASSIGNMENT.search(check):
            return "疑似凭据或私钥"
        portable = re.sub(r"[\\/]+", "/", text).casefold()
        user = Path.home().name.casefold()
        if (HOME.search(text) or any(p in portable for p in self.paths)
                or (user and re.search("[a-z]:/" + re.escape(user) + "/", portable))):
            return "私人绝对路径"
        if "@" in text and any(m[1].casefold() not in EXAMPLES for m in EMAIL.finditer(text)):
            return "联系邮箱"
        if PHONE.search(text):
            return "疑似手机号"
        if "version https://git-lfs.github.com/spec/v1" == text.split("\n", 1)[0].strip():
            return "未核验的 LFS 内容"
        return None

    def path(self, name, where="文件名"):
        reason = self.reason(name)
        parts = name.casefold().replace("\\", "/").split("/")
        if (any(p in PRIVATE or p.startswith(".env.") or p.endswith((".p12", ".pfx", ".key", ".pem", ".bundle"))
                for p in parts) or parts[0] in {"projects", "materials", "deliverables"}
                or not name.isprintable()):
            reason = "受保护的文件名"
        if reason:
            raise Blocked(f"{where}，路径已隐藏。", reason)

    def content(self, data, where, path="", *, format_hint=""):
        if len(data) > MAX_BYTES:
            raise Blocked(f"{where} 超过单对象检查上限。", "对象超过 8 MiB")
        ext = office.suffix(format_hint or path) or media.suffix(format_hint or path)
        if ext:
            if data[:128].partition(b"\n")[0].strip() == b"version https://git-lfs.github.com/spec/v1":
                raise Blocked(where, "未核验的 LFS 内容")
            inspect = office.inspect_office if office.suffix("x" + ext) else media.inspect_media
            document, findings = inspect(data, ext, self.reason)
            if findings:
                error = Blocked(where, findings[0][0])
                error.document, error.findings = document, findings
                raise error
            return
        try:
            text = data.decode("utf-8-sig")
        except UnicodeError:
            raise Blocked(f"{where} 无法按 UTF-8 文本核验。", "非 UTF-8 内容") from None
        reason = self.reason(text, path)
        if reason:
            if reason == "二进制内容":
                raise Blocked(f"{where} 无法按 UTF-8 文本核验。", reason)
            # A different rule on an earlier line must not be attributed to this match.
            line = next((n for n, s in enumerate(text.splitlines(), 1) if self.reason(s, path) == reason), None)
            raise Blocked(where, reason, line=line)


def local_env():
    clean = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    clean.update(GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0",
                 GIT_OPTIONAL_LOCKS="0", GIT_ALLOW_PROTOCOL="")
    return clean


def git(repo, *args):
    try:
        return subprocess.run(["git", *args], cwd=repo, capture_output=True, env=local_env(),
                              check=True, timeout=20).stdout.decode("utf8").rstrip("\n")
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise Blocked("Git 信息不完整，无法执行隐私检查。") from None


def read_object(proc, oid, *, drain=False):
    if not OID.fullmatch(oid):
        raise Blocked("无效的 Git 对象编号。")
    proc.stdin.write(oid.encode("ascii") + b"\n")
    proc.stdin.flush()
    header = proc.stdout.readline(128).split()
    if len(header) != 3 or header[0].decode() != oid or not header[2].isdigit():
        raise Blocked(f"历史对象缺失 {oid[:12]}。", "历史对象缺失")
    size = int(header[2])
    if size > MAX_BYTES:
        if drain and header[1] == b"blob":
            # Keep the batch stream aligned without buffering an oversized blob.
            remaining = size
            while remaining:
                chunk = proc.stdout.read(min(remaining, 65536))
                if not chunk:
                    raise Blocked("Git 对象读取中断。")
                remaining -= len(chunk)
            if proc.stdout.read(1) != b"\n":
                raise Blocked("Git 对象边界异常。")
            return header[1], None
        raise Blocked(f"对象 {oid[:12]} 超过单对象检查上限。", "对象超过 8 MiB")
    raw = proc.stdout.read(size)
    if len(raw) != size or proc.stdout.read(1) != b"\n":
        raise Blocked("Git 对象读取中断。")
    return header[1], raw


def walk(proc, rules, tips, report=None):
    # Walk raw parents (including merges) and annotated tag targets. Inspect
    # every tree entry even when a rename reuses an already checked blob.
    seen, trees = set(), set()
    pending = [(oid, "", "") for oid in reversed(tips)]
    while pending:
        oid, name, commit = pending.pop()
        if report and ((oid, name) in seen or (oid, name) in trees):
            continue
        label = name
        if name:
            try:
                rules.path(name, f"提交快照 {commit} 路径（对象 {oid[:12]}）")
            except Blocked as exc:
                exc.snapshot = commit
                if not report:
                    raise
                label = "（路径已隐藏）"
                report(exc)
        # A rename can change the required parser even when the blob is identical.
        key = (oid, name if report else office.suffix(name) or media.suffix(name))
        if key in seen or (oid, name) in trees:
            continue
        try:
            kind, data = read_object(proc, oid, drain=bool(report))
        except Blocked as exc:
            if name:
                exc.snapshot = commit
                exc.prefix = f"提交快照 {commit} 路径 {label}，"
                if exc.rule == "对象超过 8 MiB":
                    exc.path, exc.blob = name, oid
            raise
        short = oid[:12]
        if kind == b"tree":
            trees.add((oid, name))
            pos = 0
            while pos < len(data):
                end = data.index(b"\0", pos)
                mode, part = data[pos:end].split(b" ", 1)
                pos = end + 1 + len(oid) // 2
                if mode == b"160000":
                    error = Blocked(f"提交快照 {commit} 包含未独立核验的子模块。", "未核验的子模块")
                    if not report:
                        raise error
                    report(error)
                    continue
                if not part or b"/" in part or pos > len(data):
                    raise Blocked("Git 目录结构异常。")
                child = data[end + 1:pos].hex()
                path = (name + "/" if name else "") + part.decode("utf8")
                pending.append((child, path, commit))
            continue
        seen.add(key)
        if kind == b"blob":
            where = f"提交快照 {commit} 文件 {label}（对象 {short}）" if name else f"文件对象 {short}"
            try:
                if data is None:
                    raise Blocked(where, "对象超过 8 MiB")
                rules.content(data, where, name)
            except Blocked as exc:
                exc.snapshot, exc.blob, exc.path = commit, oid, label
                if not report:
                    raise
                report(exc)
        elif kind in (b"commit", b"tag"):
            reported_email = False
            try:
                rules.content(data, ("提交元数据 " if kind == b"commit" else "标签 ") + short)
            except Blocked as exc:
                if kind == b"commit":
                    exc.snapshot = short
                # Locate metadata without echoing a name, address or commit subject.
                if exc.line:
                    rows = data.split(b"\n", exc.line)
                    if exc.line <= len(rows):
                        field = rows[exc.line - 1].partition(b" ")[0]
                        if b"" in rows[:exc.line - 1]:
                            exc.field = "说明正文"
                        else:
                            exc.field = METADATA_FIELDS.get(field, "")
                if not report:
                    raise
                reported_email = exc.rule == "联系邮箱"
                report(exc)
            header = data.partition(b"\n\n")[0].splitlines()
            for row in header:
                if row.startswith((b"author ", b"committer ", b"tagger ")):
                    address = row.rpartition(b"<")[2].partition(b">")[0].lower()
                    if (address != b"workspace@localhost" and
                            address.rpartition(b"@")[2].decode("utf8") not in EXAMPLES):
                        error = Blocked(f"对象 {short} 含未核准的联系邮箱。", "联系邮箱")
                        if not report:
                            raise error
                        if not reported_email:
                            report(error)
                            reported_email = True
            prefix = b"tree " if kind == b"commit" else b"object "
            if not header or not header[0].startswith(prefix):
                raise Blocked("Git 历史结构异常。")
            for row in header[1:]:
                if row.startswith(b"parent "):
                    pending.append((row[7:].decode("ascii"), "", ""))
            pending.append((header[0][len(prefix):].decode("ascii"), "", short))
        else:
            raise Blocked("遇到无法核验的 Git 对象。")
    return len({oid for oid, _ in seen | trees})


def compare_remote(repo, error, remote_tips):
    """Explain one rejected snapshot using the old OID supplied by Git, never a tracking ref."""
    if not error.path or not error.blob or not remote_tips:
        return
    if len(remote_tips) != 1:
        error.comparison = "multiple"
        return
    old = remote_tips[0]
    if not OID.fullmatch(old):
        return
    if not old.strip("0"):
        error.comparison = "new"
        return
    error.base = old[:12]
    error.comparison = "unknown"
    try:
        row = git(repo, "--literal-pathspecs", "ls-tree", "--full-tree", "-z", old, "--", error.path)
    except Blocked:
        return  # A missing remote object must not obscure the original finding.
    if not row:
        error.comparison = "absent"
        return
    header, _, path = row.partition("\t")
    info = header.split()
    if len(info) == 3 and path == error.path + "\0" and info[1] == "blob" and OID.fullmatch(info[2]):
        error.comparison = "same" if info[2] == error.blob else "changed"


def scan(repo, rules, updates, *, remote_tips=None, report=None):
    # Stable first blocker, even with multiple refs and randomized hash seeds.
    tips = {}
    for name, oid in updates:
        if not OID.fullmatch(oid):
            raise Blocked("无效的推送目标。")
        if oid.strip("0"):  # Deleting a ref publishes no new object.
            try:
                rules.path(name, "远端分支或标签名")
            except Blocked as exc:
                if not report:
                    raise
                report(exc)
            tips[oid] = None
    if not tips:
        return 0
    try:
        with subprocess.Popen(["git", "cat-file", "--batch"], cwd=repo, env=local_env(),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            try:
                count = walk(proc, rules, tips, report) if report else walk(proc, rules, tips)
                proc.stdin.close()
                if proc.wait(timeout=10):
                    raise Blocked("Git 对象核验未完成。")
                return count
            finally:
                if proc.poll() is None:
                    proc.kill()
    except Blocked as exc:
        compare_remote(repo, exc, remote_tips)
        raise
    except (OSError, ValueError, subprocess.SubprocessError):
        raise Blocked("Git 历史读取异常，已阻止发布。") from None
