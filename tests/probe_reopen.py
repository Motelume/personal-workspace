"""Close a revised analysis in a second session. All records and Git files are synthetic."""
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ENGINE = Path(__file__).resolve().parents[1]


def exercise(base, *, observe=None):
    host, root, repo = base / "home", base / "station", base / "工单 [冬季] #4"
    host.mkdir()
    repo.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_") and k != "CODEX_THREAD_ID"}
    env.update(USERPROFILE=str(host), HOME=str(host), CODEX_HOME=str(host / ".codex"),
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_OPTIONAL_LOCKS="0")
    py = [sys.executable, "-B", "-X", "utf8"]

    def run(*args, cwd=repo, code=0):
        out = subprocess.run(args, cwd=cwd, env=env, encoding="utf8", capture_output=True, timeout=30)
        assert out.returncode == code, (args[:3], out.stdout[-350:], out.stderr[-350:])
        return out.stdout

    def git(*args):
        return run("git", "-c", "core.hooksPath=" + os.devnull, "-c", "user.name=Local",
                   "-c", "user.email=fixture@example.invalid", *args)

    def cli(*args, **opts):
        return run(*py, root / "ws.py", "--root", root, *args, **opts)

    def read():
        return json.loads(cli("resume", "--json", "--here"))

    def tree(path):
        return {p.relative_to(path): hashlib.sha256(p.read_bytes()).digest()
                for p in path.rglob("*") if p.is_file()}

    git("init", "-q", "-b", "codex/intake-review")
    (repo / "README.md").write_text("统计本月有效工单和已解决率。", encoding="utf8")
    git("add", "README.md")
    git("commit", "-qm", "scope")
    run(*py, ENGINE / "ws.py", "init", root)
    cli("link", "tickets", repo, "--workflow", "analysis")
    cli("connect", "tickets", "--client", "codex", "--apply", "--skip-sessions")
    cli("new", "decoy", "--goal", "统计培训班出席率", cwd=root)
    project = root / "projects/tickets"
    old = "id,status\nA,open\nA,resolved\nB,resolved\nC,cancelled\n"
    new = old + "C,open\nD,resolved\nE,open\nE,cancelled\nB,open\nF,resolved\n"
    for phase, rows in enumerate((old, new), 1):
        name = f"materials/export-{phase}.csv"
        (project / name).write_text(rows, encoding="utf8")
        cli("register", "--input", name, *(("--replaces", "materials/export-1.csv") if phase == 2 else ()))
        if phase == 1:
            cli("checkpoint", "--done", "首轮已核对", "--checked", "原始四行", "--next", "交付首版",
                "--decision-key", "计数", "--decision", "以每一行作为一条工单", "--evidence", name, "--fingerprint")
            (project / "work/report.txt").write_text("2/4 = 50%")
            cli("publish", "v1", "--file", "work/report.txt", "--registered", "--check", "首轮计数", "--note", "首版")
            original = tree(project / "deliverables/v1")
            assert read()["release"]["version"] == "v1"
        else:
            (repo / "README.md").write_text("本月统计范围已按最新决定调整。", encoding="utf8")
            (repo / "同事的草稿.txt").write_bytes(b"preserve this file")
            cli("checkpoint", "--done", "收到第二次导出，尚未重算", "--checked", "已检查字段和记录顺序",
                "--decision-key", "计数", "--decision", "按 id 仅保留最后一行，再剔除 cancelled。已解决率为 resolved 数除以有效工单数。",
                "--next", "重算有效工单数、已解决数和百分比，写入 work/revised.txt。先复核再另发 v2。",
                "--evidence", name, "--fingerprint")
    before = tree(base)
    if observe:
        observe(repo, root)
    active = read()
    assert active["project"] == "tickets" and active["git"]["branch"] == "codex/intake-review"
    assert active["inputs"] == ["materials/export-2.csv"] and active["git"]["changed"] == 1
    assert active["mode"] == "review" and "重算" in active["proposal"]
    assert not active["release"]["version"] and "最后一行" in active["decisions"]["计数"]
    assert "1/1" in cli("verify", "--handoff")
    assert tree(base) == before
    print("接续前后", len(before), "份文件字节相同。默认项目不同，已选中实际目录，旧成果需重算。")

    state = {}
    with (project / active["inputs"][0]).open(encoding="utf8", newline="") as stream:
        for row in csv.DictReader(stream):
            state[row["id"]] = row["status"]
    valid = [value for value in state.values() if value != "cancelled"]
    solved = valid.count("resolved")
    result = f"{solved}/{len(valid)} = {solved / len(valid):.0%}"
    assert result == "3/5 = 60%", result
    key = cli("records", "start", "复算有效工单", "--agent", "codex", "--session", "reader").split()[0]
    (project / "work/revised.txt").write_text(result, encoding="utf8")
    cli("checkpoint", "--record", key, "--done", "按现行口径 " + result, "--checked", "已逐项复算",
        "--next", "交付第二版", "--evidence", active["inputs"][0], "--evidence", "work/revised.txt", "--fingerprint")
    publish = ("--record", key, "--file", "work/revised.txt", "--registered", "--check", "逐项复算通过", "--note", "修订")
    cli("publish", "v1", *publish, code=2)
    cli("publish", "v2", *publish)
    cli("records", "finish", key)
    assert tree(project / "deliverables/v1") == original
    assert (project / "deliverables/v2/revised.txt").read_text(encoding="utf8") == result
    assert read()["release"]["version"] == "v2" and not read()["tasks"]
    assert (repo / "同事的草稿.txt").read_bytes() == b"preserve this file"
    print("PASS", result, "v1 不允许覆盖且原件完整，最新可引用成果 v2，无未结任务。")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("必须启用断言")
    with tempfile.TemporaryDirectory(prefix="ws-reopen-") as tmp:
        exercise(Path(tmp).resolve())
