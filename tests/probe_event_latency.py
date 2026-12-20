"""Optional local timing probe. A synthetic Git checkout and an isolated Codex home."""
from argparse import ArgumentParser
from collections import defaultdict
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

ENGINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ENGINE))
from workspace_resume import git_info


def trial(base, files, trials):
    root, repo, home = (base / part for part in ("station", "外部 工程", "empty-home"))
    repo.mkdir()
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_") and k != "CODEX_THREAD_ID"}
    env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / ".codex"),
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_OPTIONAL_LOCKS="0",
               GIT_TERMINAL_PROMPT="0")
    py = [sys.executable, "-X", "utf8", "-B"]
    engine = [*py, root / "ws.py", "--root", root]

    def run(*args, payload=None):
        result = subprocess.run(args, cwd=repo, capture_output=True, input=payload, env=env,
                                encoding="utf8", timeout=25, check=True)
        return result.stdout

    git = ["git", "-c", "core.hooksPath=" + os.devnull, "-c", "user.name=Local",
           "-c", "user.email=local@example.invalid"]
    run(*git, "init", "-q", "-b", "trial")
    for n in range(files):
        (repo / f"sample-{n}.txt").write_bytes(b"x")
    run(*git, "add", "--all")
    run(*git, "commit", "-qm", "fixture")
    run(*py, ENGINE / "ws.py", "init", root)
    run(*engine, "link", "trial", repo, "--workflow", "code")
    run(*engine, "connect", "trial", "--client", "codex", "--skip-sessions", "--apply")
    run(*engine, "checkpoint", "--done", "准备样例", "--next", "核实样例是否变化", "--checked", "已检查",
        "--repo-evidence", "sample-0.txt", "--fingerprint")
    for n in range(0, files, 5):
        (repo / f"sample-{n}.txt").write_bytes(b"y")

    before = (repo / ".git/index").read_bytes()
    times = defaultdict(list)

    def measure(name, function):
        start = time.perf_counter()
        result = function()
        times[name].append((time.perf_counter() - start) * 1000)
        return result

    def event(kind, **opts):
        obj = dict(cwd=str(repo), session_id="reader", hook_event_name=kind, **opts)
        return json.loads(run(*engine, "hook", "codex", "trial", payload=json.dumps(obj)))

    for _ in range(trials):
        measure("python", lambda: run(*py, "-c", "pass"))
        tip = measure("git tip", lambda: git_info(repo, tip_only=True))
        status = measure("git status", lambda: git_info(repo))
        assert tip["branch"] == status["branch"] == "trial" and tip["commit"] == status["commit"]
        assert status["changed"] == len(range(0, files, 5))
        data = measure("SessionStart", lambda: event("SessionStart"))
        text = data["hookSpecificOutput"]["additionalContext"]
        assert "依据" in text and text.count("Git 变更清单") == 1 and "trial@" in text
        assert "核实样例是否变化" not in text and len(text) <= 2200
        assert not measure("UserPromptSubmit", lambda: event("UserPromptSubmit", prompt="继续这个项目"))
        assert not measure("PreToolUse", lambda: event("PreToolUse", tool_name="Bash",
                                                      tool_input={"command": "git status"}))
        assert not measure("Stop", lambda: event("Stop"))
    assert before == (repo / ".git/index").read_bytes()
    assert not (base / "station-data/records/tasks.json").exists()
    print("files", files, "dirty", status["changed"], "trials", trials)
    for name, values in times.items():
        print(name, "median_ms", round(statistics.median(values), 1), "max_ms", round(max(values), 1))


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--files", type=int, default=1000)
    parser.add_argument("--trials", type=int, default=5)
    args = parser.parse_args()
    if not __debug__ or not 1 <= args.files <= 5000 or not 1 <= args.trials <= 15:
        raise SystemExit("请保留断言，并限制工作量。")
    with tempfile.TemporaryDirectory(prefix="ws-latency-") as tmp:
        trial(Path(tmp).resolve(), args.files, args.trials)
