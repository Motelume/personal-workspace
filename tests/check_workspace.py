"""Local CI preflight for the distributable workspace. Never scan project contents."""
import ast
import argparse
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from workspace_bootstrap import DISTRIBUTION, read_regular
from workspace_common import decode_json
from workspace_archive import check_public
from workspace_runtime import MODULES


def check():
    errors = []
    names = set(DISTRIBUTION)
    if len(names) != len(DISTRIBUTION):
        errors.append("分发清单包含重复路径")
    for name in sorted(names):
        try:
            raw = read_regular(ROOT, name)
            check_public(name, raw)
            text = raw.decode("utf-8-sig")
            if name.endswith(".py"):
                ast.parse(text, filename=name, feature_version=(3, 11))
            elif name.endswith(".json"):
                decode_json(raw)
            elif name.endswith(".md"):
                if text.count(chr(96)*3) % 2:
                    errors.append(f"{name} 代码块未结束")
                for address in re.findall(r"\]\(([^ )]+)", text):
                    target = unquote(address.split("#", 1)[0])
                    if not target or "://" in target:
                        continue
                    resolved = (ROOT / name).parent.joinpath(target).resolve()
                    if not resolved.is_relative_to(ROOT) or resolved.relative_to(ROOT).as_posix() not in names:
                        errors.append(f"{name} 分发后找不到 {target}")
        except (OSError, SyntaxError, ValueError) as exc:
            errors.append(f"{name} {exc}")
    for module in MODULES:
        if module + ".py" not in names:
            errors.append(f"模块未列入分发 {module}")
    if errors:
        raise ValueError("\n".join(errors))
    print("分发检查通过", len(names), "个文件，已检查 Python 语法、JSON、文档相对链接、必需模块和敏感内容规则。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--tests", action="store_true")
    a = parser.parse_args()
    check()
    if a.tests:
        raise SystemExit(subprocess.call([sys.executable, "-X", "utf8", "-B", "-m", "unittest",
                                          "discover", "-s", "tests"], cwd=ROOT))
