"""Local-only publication checks. Inspect immutable Git objects, never the checkout."""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import unicodedata

from workspace_locations import read_locations
from workspace_runtime import engine, load


class Blocked(ValueError):
    """Only rule names, object IDs and already checked paths belong in diagnostics."""


MAX_BYTES = 8 * 1024 * 1024
OID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
EMAIL = re.compile(r"(?i)[\w.%+-]{1,64}@([\w.-]{1,253}\.[a-z]{2,})\b")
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


def policy(root):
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
        return Policy((names - set(public)).union(extra), [root, root.with_name(root.name + "-data"),
                                                          *locations.values()])
    except (OSError, ValueError, TypeError, RecursionError):
        raise Blocked("隐私规则或项目登记无法读取，请核对本机配置。") from None


class Policy:
    def __init__(self, names=(), directories=()):
        short = {x.casefold() for x in names if re.fullmatch("[a-zA-Z0-9]{1,7}", x)}
        self.words = [re.compile(r"(?<![a-z0-9])" + re.escape(x) + r"(?![a-z0-9])", re.I) for x in short]
        self.names = {folded(x) for x in names if folded(x) and x.casefold() not in short}
        self.paths = {p.as_posix().casefold() for p in (*directories, Path.home()) if p != p.parent}

    def reason(self, text, path=""):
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
            raise Blocked(f"{where} 命中{reason}，路径已隐藏。")

    def content(self, data, where, path=""):
        if len(data) > MAX_BYTES:
            raise Blocked(f"{where} 超过单对象检查上限，请单独审查。")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeError:
            raise Blocked(f"{where} 无法按 UTF-8 核验，已阻止发布。") from None
        reason = self.reason(text, path)
        if reason:
            line = next((n for n, s in enumerate(text.splitlines(), 1) if self.reason(s, path)), None)
            number = f" 第 {line} 行" if line else ""
            raise Blocked(f"{where}{number} 命中{reason}，内容已隐藏。")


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


def read_object(proc, oid):
    if not OID.fullmatch(oid):
        raise Blocked("无效的 Git 对象编号。")
    proc.stdin.write(oid.encode("ascii") + b"\n")
    proc.stdin.flush()
    header = proc.stdout.readline(128).split()
    if len(header) != 3 or header[0].decode() != oid or not header[2].isdigit():
        raise Blocked("历史对象缺失，请在完整克隆中重新检查。")
    size = int(header[2])
    if size > MAX_BYTES:
        raise Blocked(f"对象 {oid[:12]} 超过单对象检查上限，请单独审查。")
    raw = proc.stdout.read(size)
    if len(raw) != size or proc.stdout.read(1) != b"\n":
        raise Blocked("Git 对象读取中断。")
    return header[1], raw


def walk(proc, rules, tips):
    # Walk raw parents (including merges) and annotated tag targets. Inspect
    # every tree entry even when a rename reuses an already checked blob.
    seen, trees = set(), set()
    pending = [(oid, "", "") for oid in tips]
    while pending:
        oid, name, commit = pending.pop()
        if name:
            rules.path(name, f"提交 {commit} 路径（对象 {oid[:12]}）")
        if oid in seen or (oid, name) in trees:
            continue
        kind, data = read_object(proc, oid)
        short = oid[:12]
        if kind == b"tree":
            trees.add((oid, name))
            pos = 0
            while pos < len(data):
                end = data.index(b"\0", pos)
                mode, part = data[pos:end].split(b" ", 1)
                pos = end + 1 + len(oid) // 2
                if mode == b"160000":
                    raise Blocked(f"提交 {commit} 包含未独立核验的子模块。")
                if not part or b"/" in part or pos > len(data):
                    raise Blocked("Git 目录结构异常。")
                child = data[end + 1:pos].hex()
                path = (name + "/" if name else "") + part.decode("utf8")
                pending.append((child, path, commit))
            continue
        seen.add(oid)
        if kind == b"blob":
            rules.content(data, f"提交 {commit} 文件 {name or short}", name)
        elif kind in (b"commit", b"tag"):
            rules.content(data, ("提交元数据 " if kind == b"commit" else "标签 ") + short)
            header = data.partition(b"\n\n")[0].splitlines()
            for row in header:
                if row.startswith((b"author ", b"committer ", b"tagger ")):
                    address = row.rpartition(b"<")[2].partition(b">")[0].lower()
                    if (address != b"workspace@localhost" and
                            address.rpartition(b"@")[2].decode("utf8") not in EXAMPLES):
                        raise Blocked(f"对象 {short} 含未核准的联系邮箱。")
            prefix = b"tree " if kind == b"commit" else b"object "
            if not header or not header[0].startswith(prefix):
                raise Blocked("Git 历史结构异常。")
            for row in header[1:]:
                if row.startswith(b"parent "):
                    pending.append((row[7:].decode("ascii"), "", ""))
            pending.append((header[0][len(prefix):].decode("ascii"), "", short))
        else:
            raise Blocked("遇到无法核验的 Git 对象。")
    return len(seen) + len(trees)


def scan(repo, rules, updates):
    tips = set()
    for name, oid in updates:
        if not OID.fullmatch(oid):
            raise Blocked("无效的推送目标。")
        if oid.strip("0"):  # Deleting a ref publishes no new object.
            rules.path(name, "远端分支或标签名")
            tips.add(oid)
    if not tips:
        return 0
    try:
        with subprocess.Popen(["git", "cat-file", "--batch"], cwd=repo, env=local_env(),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            try:
                count = walk(proc, rules, tips)
                proc.stdin.close()
                if proc.wait(timeout=10):
                    raise Blocked("Git 对象核验未完成。")
                return count
            finally:
                if proc.poll() is None:
                    proc.kill()
    except Blocked:
        raise
    except (OSError, ValueError, subprocess.SubprocessError):
        raise Blocked("Git 历史读取异常，已阻止发布。") from None
