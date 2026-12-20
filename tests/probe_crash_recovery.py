"""Kill a disposable writer at defined boundaries. No application or host data is used."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import threading

ENGINE = Path(__file__).resolve().parents[1]
PY = [sys.executable, "-B", "-X", "utf8", "-u"]

# Exercise the installed CLI with an injected pause. The parent only terminates the
# specific child which acknowledged that it reached the requested write boundary.
WRITER = """
import os, sys, time, ws, workspace_common
mode = sys.argv[1]
def pause(*args, **kwargs):
    print('checkpoint-reached',flush=True)
    time.sleep(30)
    raise SystemExit(99)
if mode == 'after-checkpoint':
    ws.update_after_save = pause
else:
    original = os.fsync
    def blocked(fd):
        original(fd)
        pause()
    workspace_common.os.fsync = blocked
sys.exit(ws.main(sys.argv[2:]))
"""


def exercise(base, baseline=False):
    root = base / "资料 [测试] & 表一"
    data = root.with_name(root.name + "-data")
    home = base / "home"
    home.mkdir()
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / ".codex"),
               CODEX_THREAD_ID="", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, PYTHONPATH="")
    subprocess.run([*PY, ENGINE / "ws.py", "init", root], cwd=base, env=env, check=True, timeout=20)
    sid = "isolated-test"
    owner = dict(env, CODEX_THREAD_ID=sid)

    def cli(*args, cwd=root, who=env, stdin="", expect=0):
        r = subprocess.run([*PY, root / "ws.py", "--root", root, *args], cwd=cwd, input=stdin, env=who,
                           capture_output=True, encoding="utf8", timeout=20)
        if expect is not None and r.returncode != expect:
            raise AssertionError((r.returncode, r.stdout[-160:], r.stderr[-320:]))
        return r.stdout + r.stderr

    def crash(where, *args, who=env):
        with subprocess.Popen([*PY, "-c", WRITER, where, *args], cwd=root, env=who, encoding="utf8",
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as child:
            guard = threading.Timer(20, child.kill)
            guard.start()
            try:
                first = child.stdout.readline().strip()
                assert first == "checkpoint-reached", first
                child.kill()
                assert child.wait(timeout=5) != 0
            finally:
                guard.cancel()
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)

    cli("new", "lab", "--goal", "故障恢复")
    project = root / "projects/lab"
    cli("connect", "lab", "--client", "codex", "--skip-sessions", "--apply")
    key = cli("records", "start", "检查恢复", "--agent", "codex", who=owner).split()[0]
    ledger = data / "records/tasks.json"
    progress = ("records", "progress", key, "--text", "INTERRUPTED", "--next", "不执行")
    actual = ("records", "progress", key, "--text", "已读原件", "--next", "重新核对")

    def prepare():
        payload = dict(cwd=str(project), session_id=sid, hook_event_name="PreToolUse",
                       tool_name="Bash", tool_input={"command": f"python ws.py records progress {key}"})
        response = cli("hook", "codex", "lab", cwd=project, stdin=json.dumps(payload))
        assert "permissionDecision" not in response, response

    results = {}
    early = ledger.read_bytes()
    crash("before-replace", *progress)
    assert ledger.read_bytes() == early
    results["atomic_file_detected"] = "暂存" in cli("health", expect=2)
    start = time.monotonic()
    cli(*actual)
    print("异常退出后首次写入 ms", round(1000 * (time.monotonic() - start), 1))
    results["lock_released"] = b"INTERRUPTED" not in ledger.read_bytes()
    if os.name == "nt":
        early = ledger.read_bytes()
        prepare()
        alias = hashlib.sha256(sid.encode()).hexdigest()[:24]
        slot = data / "cache/task-writes" / (hashlib.sha256(alias.encode()).hexdigest() + ".tmp")
        assert slot.is_file() and not slot.stat().st_size
        crash("before-replace", *progress, who=owner)
        assert ledger.read_bytes() == early
        unfinished = slot.read_bytes()
        assert b"INTERRUPTED" in unfinished
        results["sandbox_slot_detected"] = "task-writes" in cli("health", expect=2)
        prepare()
        reply = cli(*actual, who=owner, expect=None)
        results["sandbox_can_write"] = key in reply and not slot.exists()
        results["preserved_not_replayed"] = any(f.read_bytes() == unfinished for f in
            (data / "recovery").rglob("*") if f.is_file()) and b"INTERRUPTED" not in ledger.read_bytes()
    note = ("checkpoint", "--record", key, "--done", "整理了第一份清单", "--checked", "三行", "--next", "核对遗漏")
    crash("after-checkpoint", *note)
    handoff = project / "HANDOFF.md"
    saved = handoff.read_bytes()
    assert saved.count("整理了第一份清单".encode()) == 1
    reply = cli(*note)
    results["safe_replay"] = saved == handoff.read_bytes() and "相同交接已保存" in reply
    results["sidecar_gap_visible"] = "未同步" in reply and "records progress" in reply
    print(json.dumps(results, ensure_ascii=False))
    if not baseline:
        assert all(results.values())


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("请启用断言。")
    args = argparse.ArgumentParser()
    args.add_argument("--baseline", action="store_true")
    with tempfile.TemporaryDirectory(prefix="workspace-crash-") as tmp:
        exercise(Path(tmp).resolve(), args.parse_args().baseline)
