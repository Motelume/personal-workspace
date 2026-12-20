"""Optional local-only readiness check. Starts no model conversation."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]


def check_codex(exe, cwd, env):
    conf = Path(env["CODEX_HOME"])
    conf.mkdir()
    (conf / "config.toml").write_text("[projects." + json.dumps(str(cwd), ensure_ascii=False) +
                                       ']\ntrust_level = "trusted"\n', encoding="utf8")
    proc = subprocess.Popen([exe, "app-server", "--listen", "stdio://"], cwd=cwd, env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            encoding="utf8")
    timer = threading.Timer(20, proc.kill)
    timer.start()
    def send(**obj):
        print(json.dumps(obj), file=proc.stdin, flush=True)
    try:
        send(id=1, method="initialize", params={"clientInfo": {"name": "ws_probe", "version": "1"},
                                                 "capabilities": {"experimentalApi": True}})
        for line in proc.stdout:
            reply = json.loads(line)
            if reply.get("id") == 1:
                send(method="initialized", params={})
                send(id=2, method="hooks/list", params={"cwds": [str(cwd)]})
            elif reply.get("id") == 2:
                if "error" in reply:
                    print("Codex", reply["error"]["message"][:220])
                    return False
                hooks = reply["result"]["data"][0]["hooks"]
                found = [(h.get("eventName"), h.get("trustStatus")) for h in hooks if h.get("source") == "project"]
                print("Codex 项目钩子", found)
                return {"sessionStart", "userPromptSubmit", "preToolUse", "stop"} <= {k for k, _ in found}
        return False
    finally:
        timer.cancel()
        proc.kill()
        proc.wait()


def check_claude(exe, cwd, env, base):
    log = base / "probe.log"
    out = subprocess.run([exe, "--init-only", "--debug-file", log, "--setting-sources", "local,project"],
                         env=env, cwd=cwd, capture_output=True, timeout=35)
    lines = log.read_text(encoding="utf8", errors="replace").splitlines() if log.exists() else []
    print("Claude Code --init-only", out.returncode)
    for line in [s for s in lines if "SessionStart" in s or "ws.py" in s or "hook error" in s.lower()][-12:]:
        print(line[:250])
    return out.returncode == 0 and any("resume demo" in s for s in lines)


def main():
    npm = Path.home() / "AppData/Roaming/npm/node_modules"
    codex = next((npm / "@openai/codex").rglob("codex.exe"), None)
    claude = npm / "@anthropic-ai/claude-code/bin/claude.exe"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        base = Path(tmp).resolve()
        def ws(*args):
            subprocess.run([sys.executable, "-B", "-X", "utf8", ROOT / "ws.py", *args],
                           check=True, stdout=subprocess.DEVNULL)
        root, folder = base / "工作区 ws", base / "test-project"
        folder.mkdir()
        subprocess.run(["git", "init", "-q", str(folder)], check=True)
        ws("init", root)
        ws("--root", root, "link", "demo", folder)
        ws("--root", root, "connect", "demo", "--skip-sessions", "--apply")
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "COMSPEC", "OS", "SYSTEMROOT",
            "WINDIR", "PATHEXT", "SYSTEMDRIVE", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS"}}
        env.update({k: str(base) for k in ("TEMP", "TMP", "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA")})
        env.update(CODEX_HOME=str(base / "codex"), CLAUDE_CONFIG_DIR=str(base / "claude"),
                   CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_AUTOUPDATER="1",
                   CLAUDE_CODE_GIT_BASH_PATH="C:/Program Files/Git/bin/bash.exe",
                   HTTPS_PROXY="http://127.0.0.1:1", HTTP_PROXY="http://127.0.0.1:1",
                   ANTHROPIC_BASE_URL="http://127.0.0.1:1", OPENAI_BASE_URL="http://127.0.0.1:1")
        codex_ok = codex and check_codex(codex, folder, env)
        claude_ok = claude.is_file() and check_claude(claude, folder, env, base)
        return 0 if codex_ok and claude_ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
