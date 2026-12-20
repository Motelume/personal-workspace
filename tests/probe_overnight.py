"""Measure installed CLI/hook behavior in a disposable workspace. No host configuration."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time


def probe(engine, temp, *, baseline=False):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_") and k != "CODEX_THREAD_ID"}
    home = temp / "empty-home"
    home.mkdir()
    env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / ".codex"),
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    root = temp / "验收 [space] & #"
    py = [sys.executable, "-X", "utf8", "-B"]
    subprocess.run([*py, engine / "ws.py", "init", root], cwd=temp, env=env, check=True, timeout=30)
    p = root / "projects/club"
    data = root.with_name(root.name + "-data")
    timings = {}

    def cli(*args, inp=None, code=0):
        t = time.perf_counter()
        res = subprocess.run([*py, root / "ws.py", *args], env=env, cwd=p if p.exists() else root,
                             encoding="utf8", input=inp, capture_output=True, timeout=30)
        timings.setdefault(args[0], []).append(round((time.perf_counter()-t)*1000))
        if code is not None and res.returncode != code:
            raise AssertionError((args[0:2], res.returncode, res.stderr[-240:]))
        return res.stdout

    def event(sid, kind="SessionStart", **kw):
        payload = dict(session_id=sid, cwd=str(p), hook_event_name=kind, **kw)
        raw = cli("hook", "codex", "club", inp=json.dumps(payload), code=None)
        return json.loads(raw or '{"failed":true}')

    def note(*args, **kw):
        return event(*args, **kw).get("hookSpecificOutput", {}).get("additionalContext", "")

    def start(sid, title, *opts):
        return cli("records", "start", title, "--agent", "codex", "--session",
                   hashlib.sha256(sid.encode()).hexdigest()[:24], *opts).split()[0]

    observed = {}
    cli("new", "club", "--goal", "统计报名人数")
    cli("connect", "club", "--client", "codex", "--apply", "--skip-sessions")
    cli("checkpoint", "--done", "清洗完成", "--checked", "检查名单", "--next", "统计去重人数",
        "--decision", "按编号去重", "--decision-key", "Scope")
    observed["normalized_decision"] = "按编号去重" in cli("knowledge", "inbox")
    fresh = note("first")
    observed["fresh"] = "清洗完成" in fresh and "统计去重人数" in fresh
    key = start("author", "统计去重人数", "--path", "work/名单.txt")
    cli("records", "check", key, "--text", "复算确认 23 人")
    cli("records", "finish", key, "--text", "人数已统计 23 人")
    view = json.loads(cli("resume", "--json"))
    observed["after_finish"] = view["mode"] != "plan" and "23" in str(view["recent"])
    cli("checkpoint", "--done", "计数完成", "--checked", "按编号核实", "--next", "核对出席")
    note_file = p / "HANDOFF.md"
    original = note_file.read_bytes()
    note_file.write_bytes(original.replace("按编号去重".encode(), "按行".encode()))
    observed["history"] = json.loads(cli("resume", "--json"))["decisions"] is None
    note_file.write_bytes(original)
    key = start("author", "核对出席", "--path", "work/名单.txt")
    event("author", "PreToolUse", tool_name="Bash", tool_input={"command": "python example.py"})
    (p / "work/名单.txt").write_text("名单", encoding="utf8")
    cli("records", "progress", key, "--text", "已复查第一个班", "--next", "复查二班", "--path", "work/出席.txt")
    compact = note("author", source="compact")
    observed["compact"] = "已复查第一个班" in compact and "复查二班" in compact
    observed["shell_range"] = "deny" in str(event("peer", "PreToolUse", tool_name="Write",
                                                  tool_input={"file_path": "work/名单.txt"}))
    observed["helper_write"] = "deny" in str(event("child", "PreToolUse", agent_id="helper", tool_name="Bash",
                                                   tool_input={"command": "ws.cmd records start BAD"}))
    for i in range(7):
        start("peer-" + str(i), "不同目标" + str(i) + "长文本" * 100)
    crowded = note("new")
    for _ in range(5):
        note("new", "UserPromptSubmit", prompt="DO_NOT_CAPTURE")
    tasks = data / "records/tasks.json"
    before = tasks.read_bytes()
    assert b"DO_NOT_CAPTURE" not in before
    tasks.write_bytes(b"{")
    bad = event("bad")
    observed["fault"] = "failed" not in bad and "核对" in str(bad)
    observed["fault_write"] = "deny" in str(event("unknown", "PreToolUse", tool_name="Write",
                                                   tool_input={"file_path": "work/test"}))
    assert tasks.read_bytes() == b"{"
    tasks.write_bytes(before)
    print(json.dumps(dict(chars=[len(t) for t in (fresh, compact, crowded)],
                          hook_median_ms=statistics.median(timings["hook"]), checks=observed), ensure_ascii=False))
    if not baseline:
        assert all(observed.values()) and len(crowded) <= 2200


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", action="store_true", help="Measure without checking the new contract.")
    a = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="ws-overnight-") as directory:
        probe(Path(__file__).resolve().parents[1], Path(directory).resolve(), baseline=a.baseline)
