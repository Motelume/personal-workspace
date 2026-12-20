"""Opt-in sustained CLI exercise. All writes stay in a temporary project."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ENGINE = Path(__file__).resolve().parents[1]


def copy_tracked(source, target):
    # This optional source is never a subprocess cwd for a workspace command.
    names = subprocess.check_output(["git", "--no-optional-locks", "-C", source, "ls-files", "-z"])
    sys.path.insert(0, str(ENGINE))
    from workspace_common import safe_child
    for raw in filter(None, names.split(b"\0")):
        name = raw.decode("utf8")
        src, dst = safe_child(source, name), safe_child(target, name)
        if src.stat().st_nlink != 1 or not src.is_file():
            raise ValueError(name)
        dst.parent.mkdir(parents=True, exist_ok=True)
        with dst.open("xb") as stream:
            stream.write(src.read_bytes())
    print("受管文件副本", names.count(b"\0"), flush=True)


def exercise(base, source, rounds, historical=0):
    root, repo = base/"station", base/"copy"
    repo.mkdir()
    if source:
        copy_tracked(source.resolve(strict=True), repo)
    host = base / "isolated-host"
    host.mkdir()
    env = {k: v for k, v in os.environ.items() if k != "CODEX_THREAD_ID" and not k.upper().startswith("GIT_")}
    env.update(USERPROFILE=str(host), HOME=str(host), CODEX_HOME=str(host / ".codex"),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    py = [sys.executable, "-X", "utf8", "-B"]
    subprocess.run([*py, ENGINE/"ws.py", "init", root], env=env, check=True)

    def cli(*args, sid="", stdin=None):
        out = subprocess.run([*py, root/"ws.py", "--root", root, *args], cwd=repo,
                             env={**env, "CODEX_THREAD_ID": sid}, input=stdin,
                             capture_output=True, encoding="utf8", timeout=40)
        if out.returncode:
            raise RuntimeError((out.stderr + out.stdout)[-400:])
        return out.stdout

    def hook(sid, event, **kw):
        obj = dict(cwd=str(repo), session_id=sid, hook_event_name=event, **kw)
        return json.loads(cli("hook", "codex", "trial", sid=sid, stdin=json.dumps(obj)))

    cli("link", "trial", repo, "--workflow", "code")
    cli("connect", "trial", "--client", "codex", "--skip-sessions", "--apply")
    saved = {}
    if historical:
        sys.path.insert(0, str(ENGINE))
        from workspace_work import add, record, TASKS
        from workspace_runtime import data_file, save
        cli("new", "archive")
        cli("use", "trial")
        for n in range(historical):
            item = add(saved, "archive" if n % 2 else "trial", "归档条目 " + str(n))
            record(item, "check", "已核对")
            record(item, "finish", "归档前确认", "done")
            record(item, "archive", "已归档", "archived")
        file = data_file(root, TASKS, True)
        save(file, saved)
        print("历史记录", historical, "字节", file.stat().st_size, flush=True)
    writers, readers = ("red", "green", "blue"), ("first", "second")
    keys = {}
    start = time.monotonic()
    folder = repo/"parallel-test"
    folder.mkdir()

    def begin(sid):
        hook(sid, "SessionStart")
        alias = hashlib.sha256(sid.encode()).hexdigest()[:24]
        return cli("records", "start", sid, "--agent", "codex", "--session", alias,
                   "--path", f"parallel-test/{sid}.txt", sid=sid).split()[0]

    def write(sid):
        path = folder/f"{sid}.txt"
        rel = path.relative_to(repo).as_posix()
        reply = hook(sid, "PreToolUse", turn_id=str(i), tool_name="Write", tool_input={"file_path": rel})
        assert "permissionDecision" not in str(reply), reply
        marker = f"{sid}-{i:04d}"
        path.write_text(marker, encoding="utf8")
        reply = hook(sid, "PreToolUse", turn_id=str(i), tool_name="Bash",
                     tool_input={"command": "python ws.py records progress " + keys[sid]})
        assert "permissionDecision" not in str(reply), reply
        cli("records", "progress", keys[sid], "--text", "复核配套文件，" * 16 + marker,
            "--next", "对照预览", sid=sid)
        assert hook(sid, "Stop", turn_id=str(i)) == {}
        return marker

    def poll(sid):
        result = hook(sid, "UserPromptSubmit")
        context = result.get("hookSpecificOutput", {}).get("additionalContext", "")
        assert all(code in context for code in markers), (i, sid, markers, context[:220])
        assert hook(sid, "UserPromptSubmit") == {}, "duplicate delivery"

    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(lambda s: hook(s, "SessionStart"), readers))
        keys.update(zip(writers, pool.map(begin, writers)))
        assert len(set(keys.values())) == 3
        for i in range(1, rounds + 1):
            markers = list(pool.map(write, writers))
            list(pool.map(poll, readers))
            if i == 1 or i % 10 == 0 or i == rounds:
                conflict = hook("red", "PreToolUse", tool_name="Write",
                                tool_input={"file_path": "parallel-test/green.txt"})
                assert keys["green"] in conflict["hookSpecificOutput"]["permissionDecisionReason"]
                print("轮次", i, "耗时", round(time.monotonic()-start, 1), flush=True)
        for sid in writers:
            assert (folder/f"{sid}.txt").read_text() == f"{sid}-{rounds:04d}"
            cli("records", "check", keys[sid], "--text", "末轮文件核对通过", sid=sid)
            cli("records", "finish", keys[sid], "--text", "验收完成-"+sid, sid=sid)
        markers = ["验收完成-"+s for s in writers]
        list(pool.map(poll, readers))
        log = json.loads((base/"station-data"/"records/tasks.json").read_bytes())
        for key, row in saved.items():
            assert log.pop(key) == row
        assert set(log) == set(keys.values())
        assert not list((base/"station-data"/"cache"/"task-writes").glob("*.tmp"))
        for row in log.values():
            assert row["state"] == "done"
            for event in ("progress", "stop"):
                assert sum(e["event"] == event for e in row["history"]) == rounds
        assert cli("health")
    print("PASS", rounds, "轮", rounds*3, "次进展", rounds*6, "次送达，双读者去重和完成通知通过")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, help="可选，复制指定仓库的受管文件到临时目录")
    parser.add_argument("--rounds", type=int, choices=range(1, 501), metavar="1..500", default=20)
    parser.add_argument("--historical", type=int, default=0, help="预先放置的历史任务数量，最多一万项")
    args = parser.parse_args()
    if not __debug__ or not 0 <= args.historical <= 10000:
        raise SystemExit("请启用断言并限制历史任务量")
    with tempfile.TemporaryDirectory(prefix="ws-parallel-") as tmp:
        exercise(Path(tmp).resolve(), args.source, args.rounds, args.historical)
