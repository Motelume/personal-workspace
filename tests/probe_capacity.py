"""Opt-in workload on synthetic projects. Report wall time, reads and instruction lengths."""
import argparse
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time
from unittest.mock import patch

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))
import ws
from workspace_bootstrap import init_workspace
from workspace_decisions import stamped_checkpoint
from workspace_memory import end_hash, recall
from workspace_resume import collect, render
from workspace_runtime import data_file, event_reads, identity, save
from workspace_sync import updates
from workspace_work import TASKS, INBOX, add, record, agenda


def measure(label, operation, trials):
    timings = []
    import workspace_runtime as runtime
    real = runtime.read_json
    def read(path, *args, **kwargs):
        if path.name == "tasks.json":
            reads[0] += 1
        return real(path, *args, **kwargs)

    counts = []
    with patch.object(runtime, "read_json", read):
        for _ in range(trials):
            reads = [0]
            start = time.perf_counter()
            with redirect_stdout(StringIO()) as stream:
                with event_reads():
                    value = operation()
            timings.append(round(1000 * (time.perf_counter() - start), 1))
            counts.append(reads[0])
    print(label, "median_ms", statistics.median(timings), "task_json_decodes", max(counts),
          "length", len(stream.getvalue() if value is None else str(value)), flush=True)
    return value


def trial(folder, projects, tasks, memories, history, trials):
    root = folder / "容量验证"
    init_workspace(ENGINE, root)
    with redirect_stdout(StringIO()):
        for n in range(projects):
            assert not ws.main(["--root", str(root), "new", "trial-" + str(n), "--goal", "验证会议名单"])
    p = root / "projects/trial-0"
    ledger, inbox = {}, {}
    for n in range(tasks):
        project = p.name if n < memories else "trial-" + str(n % projects)
        task = add(ledger, project, "核实第 " + str(n) + " 行", agent="codex", session=identity(str(n)))
        record(task, "check", "结果与名单一致")
        record(task, "finish", "录入完成", "done")
        if n < memories:
            inbox[f"idea-{n:012x}"] = dict(project=p.name, kind="method", topic="会议", state="local",
                 text="复核名单" + str(n), task=task["id"], source=task["id"], hash=end_hash(task), time=task["updated"])
    save(data_file(root, TASKS, True), ledger)
    save(data_file(root, INBOX, True), inbox)
    with (p / "HANDOFF.md").open("a", encoding="utf8") as f:
        for n in range(history):
            f.write("\n\n" + stamped_checkpoint(["## 接续记录 · 2030-01-01T10:00:00.123456+08:00",
                    "已完成　更新第 " + str(n+1) + " 次", "已核验　数据有效", "下一步　确认名单"], identity(str(n))))
        f.write("\n")
    print("projects", projects, "tasks", tasks, "local memories", memories, "checkpoints", history,
          "ledger bytes", data_file(root, TASKS).stat().st_size, flush=True)
    for name in ("trial-0", "trial-1"):
        data = measure(name, lambda: render(collect(root, root/"projects"/name)), trials)
        assert name in data
    selected = measure("recall", lambda: recall(root, p, "会议"), trials)
    assert len(selected) == min(memories, 6)
    measure("today", lambda: agenda(root), min(trials, 2))
    alias = "reader"
    updates(root, p.name, alias, "SessionStart")
    assert not measure("idle update", lambda: updates(root, p.name, alias, "UserPromptSubmit"), trials)
    assert "更新第 " + str(history) + " 次" in render(collect(root, p))
    # Process a conditional, task-backed lesson and the cursor together, in a fake home.
    from workspace_context import prompt_advice
    from workspace_resume import session_brief
    inbox["idea-000000000000"]["when"] = "去重"
    save(data_file(root, INBOX), inbox)
    home = folder / "测试用户"
    home.mkdir()
    prompt = "请核对去重编号，测试代码并检查全部统计结果"
    def advise():
        receipts = {}
        hint = prompt_advice(root, p, prompt, receipts=receipts)
        assert "复核名单0" in hint and len(hint) <= 200
        return updates(root, p.name, alias, "UserPromptSubmit", hint=hint, receipts=receipts)
    with patch.object(Path, "home", return_value=home):
        assert "复核名单0" in advise()
        assert not measure("repeated prompt", advise, trials)
        assert not measure("idle with memory", lambda: updates(root, p.name, alias, "UserPromptSubmit"), trials)
        brief = measure("compact brief", lambda: session_brief(root, p, alias, "compact"), trials)
        assert p.name in brief and len(brief) <= 510
    cursor = data_file(root, "cache/dialogs-trial-0.json").read_text(encoding="utf8")
    assert prompt not in cursor and "复核名单" not in cursor


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--projects", type=int, default=40)
    parser.add_argument("--tasks", type=int, default=1000)
    parser.add_argument("--memories", type=int, default=80)
    parser.add_argument("--history", type=int, default=500)
    parser.add_argument("--trials", type=int, default=3)
    a = parser.parse_args()
    if not __debug__ or not (2 <= a.projects <= 200 and 1 <= a.memories <= min(a.tasks, 500)
                             and a.tasks <= 10000 and 1 <= a.history <= 5000 and 1 <= a.trials <= 10):
        raise SystemExit("参数超出隔离测试范围或断言已禁用。")
    with tempfile.TemporaryDirectory(prefix="ws-scale-") as tmp:
        trial(Path(tmp).resolve(), a.projects, a.tasks, a.memories, a.history, a.trials)
