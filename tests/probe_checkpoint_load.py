"""Concurrent checkpoint receipts under synthetic history. Only writes to a temporary station."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))

from workspace_decisions import stamped_checkpoint
from workspace_runtime import data_file, identity, save
from workspace_work import TASKS, add, record


def exercise(base, rounds, tasks, notes):
    root, host = base / "station", base / "home"
    host.mkdir()
    env = {k: v for k, v in os.environ.items() if k != "CODEX_THREAD_ID" and not k.upper().startswith("GIT_")}
    env.update(HOME=str(host), USERPROFILE=str(host), CODEX_HOME=str(host / ".codex"),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    py = [sys.executable, "-B", "-X", "utf8"]
    subprocess.run([*py, ENGINE / "ws.py", "init", root], cwd=base, env=env, check=True, timeout=30)

    def run(sid, *args):
        result = subprocess.run([*py, root / "ws.py", *args], cwd=root, env={**env, "CODEX_THREAD_ID": sid},
                                encoding="utf8", capture_output=True, timeout=30)
        assert not result.returncode and not result.stderr.strip(), (sid, result.stderr[-240:])
        return result.stdout

    run("", "new", "trial")
    history = {}
    for n in range(tasks):
        item = add(history, "trial", "历史" + str(n), agent="codex", session=identity(str(n)))
        record(item, "check", "已核实")
        record(item, "finish", "已通过", "done")
    ledger = data_file(root, TASKS, True)
    if history:
        save(ledger, history)
    handoff = root / "projects/trial/HANDOFF.md"
    if notes:
        with handoff.open("a", encoding="utf8") as stream:
            for i in range(notes):
                stream.write("\n\n" + stamped_checkpoint(["## 接续记录 · 2026-01-01T09:00:00.123456+08:00",
                             "已完成　旧任务第 " + str(i+1) + " 次", "已核验　数据有效", "下一步　确认名单"], identity(str(i))))
            stream.write("\n")
    original = handoff.read_bytes()
    writers = ["dialog-" + str(i) for i in range(3)]
    keys = {sid: run(sid, "records", "start", sid, "--agent", "codex").split()[0] for sid in writers}

    def marker(sid, i):
        return f"{sid} item-{i}!"

    def save_round(sid, i):
        name = marker(sid, i)
        return run(sid, "checkpoint", "--done", name, "--checked", "逐项检查", "--next", "继续核对 " + name)

    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=3) as pool:
        for i in range(rounds):
            for reply in pool.map(save_round, writers, [i] * len(writers)):
                assert "交接已保存到" in reply
    elapsed = round(time.monotonic() - start, 2)
    contents = handoff.read_bytes()
    assert contents.startswith(original)
    text = contents[len(original):].decode("utf8")
    assert text.count("已完成　dialog-") == 3 * rounds
    saved = json.loads(ledger.read_bytes())
    assert all(saved.pop(k) == v for k, v in history.items()) and set(saved) == set(keys.values())
    receipts = set()
    for sid, key in keys.items():
        recorded = [e for e in saved[key]["history"] if e["event"] == "checkpoint"]
        assert len(recorded) == rounds
        for i, entry in enumerate(recorded):
            assert marker(sid, i) in entry["text"] and text.count(entry["receipt"]) == 1
            receipts.add(entry["receipt"])
    assert len(receipts) == 3 * rounds
    print("PASS", tasks, "历史任务", notes, "历史交接", rounds, "轮", len(receipts), "唯一回执", elapsed, "秒")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--tasks", type=int, default=0)
    parser.add_argument("--notes", type=int, default=0)
    args = parser.parse_args()
    if not __debug__ or not (1 <= args.rounds <= 100 and 0 <= args.tasks <= 10000 and 0 <= args.notes <= 5000):
        parser.error("请启用断言。轮次 1–100，历史任务 0–10000，历史交接 0–5000。")
    with tempfile.TemporaryDirectory(prefix="ws-checkpoint-writers-") as temp:
        exercise(Path(temp).resolve(), args.rounds, args.tasks, args.notes)
