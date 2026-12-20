"""Optional offline Codex test on Windows. Only temporary worktrees, homes and loopback."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]


class LocalResponder(BaseHTTPRequestHandler):
    """Keep synthetic inputs in memory and request only fixed actions inside the fixture."""
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != self.server.route + "/responses":
            self.send_error(404)
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.inputs.append(json.dumps(request["input"], ensure_ascii=False))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def send(name, **args):
            payload = json.dumps(dict(type=name, **args))
            self.wfile.write(f"event: {name}\ndata: {payload}\n\n".encode())

        key = str(len(self.server.inputs))
        item = dict(type="message", id="msg_" + key, role="assistant",
                    content=[dict(type="output_text", text="OK", annotations=[])])
        if self.server.attempt_edit:
            self.server.attempt_edit = False
            edit = "*** Begin Patch\n*** Add File: view.txt\n+conflict\n*** End Patch"
            item = dict(type="custom_tool_call", id="ct_" + key, call_id="call_" + key, name="apply_patch",
                        status="completed", input=edit)
        elif self.server.repair and "工作区自动交接检查" in self.server.inputs[-1]:
            # Simulate the model's response with a fixed CLI call. Never execute model input.
            repair, self.server.repair = self.server.repair, None
            repair()
        send("response.created", response=dict(id="resp_" + key, status="in_progress", output=[]))
        send("response.output_item.done", output_index=0, item=item)
        send("response.completed", response=dict(id="resp_" + key, status="completed", output=[item],
                                                  usage=dict(input_tokens=50, output_tokens=1, total_tokens=51)))


@contextmanager
def client(exe, repo, env):
    proc = subprocess.Popen([exe, "app-server", "--listen", "stdio://"], env=env, cwd=repo,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            encoding="utf8")

    def rpc(method, **params):
        # Bound a stalled request, not the cumulative duration of all test turns.
        expired = threading.Event()

        def timeout():
            expired.set()
            proc.kill()

        timer = threading.Timer(60, timeout)
        timer.start()
        try:
            return exchange(method, params)
        finally:
            timer.cancel()
            timer.join()
            if expired.is_set():
                raise TimeoutError(f"Local Codex request timed out: {method}")

    def exchange(method, params):
        msg = dict(method=method, params=params)
        if method != "initialized":
            msg["id"] = 1
        print(json.dumps(msg), file=proc.stdin, flush=True)
        if "id" not in msg:
            return
        for line in proc.stdout:
            data = json.loads(line)
            if data.get("id") == 1:
                if "error" in data:
                    raise RuntimeError(data["error"]["message"][:200])
                if method != "turn/start":
                    return data["result"]
            if data.get("method") == "turn/completed" and method == "turn/start":
                turn = data["params"]["turn"]
                assert turn["status"] == "completed", str(turn.get("error"))[:200]
                return
        raise RuntimeError("Codex stopped before responding")

    try:
        rpc("initialize", clientInfo=dict(name="sync_probe", version="1"), capabilities=dict(experimentalApi=True))
        rpc("initialized")
        yield rpc
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stdout.close()


def exercise(base, server, exe):
    root, repo, project = base/"station", base/"example", "demo"
    repo.mkdir()
    home = base/"codex"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "PATH", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "COMSPEC", "OS", "SYSTEMROOT",
        "WINDIR", "PATHEXT", "SYSTEMDRIVE", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS"}}
    env.update({k: str(base) for k in ("TEMP", "TMP", "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA")})
    env.update(CODEX_HOME=str(home), GIT_CONFIG_NOSYSTEM="1", HTTP_PROXY="http://127.0.0.1:1",
               HTTPS_PROXY="http://127.0.0.1:1", NO_PROXY="127.0.0.1,localhost", OPENAI_BASE_URL="http://127.0.0.1:1")
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS="0")
    subprocess.run(["git", "init", "-q", repo], env=env, check=True)

    def ws(*args, stdin=""):
        return subprocess.run([sys.executable, "-B", "-X", "utf8", ROOT/"ws.py", "--root", root, *args],
                              cwd=repo, env=env, capture_output=True, encoding="utf8", check=True, input=stdin).stdout

    subprocess.run([sys.executable, "-B", "-X", "utf8", ROOT/"ws.py", "init", root], env=env, check=True)
    ws("link", "demo", repo, "--workflow", "code")
    ws("connect", "demo", "--client", "codex", "--skip-sessions", "--apply")
    # An invented model slug omits the patch tool. Only the local tool schema is needed.
    catalog = json.loads(subprocess.check_output([exe, "debug", "models", "--bundled"], env=env, cwd=repo,
                                                 stderr=subprocess.PIPE))
    models = [m["slug"] for m in catalog["models"] if m.get("apply_patch_tool_type") == "freeform"]
    model = "gpt-5.5" if "gpt-5.5" in models else models[0]
    url = f"http://127.0.0.1:{server.server_port}{server.route}"
    cf = home/"config.toml"
    cf.write_text(f'''model_provider="trial"
model={json.dumps(model)}
check_for_update_on_startup=false
[model_providers.trial]
name="Offline"
base_url="{url}"
wire_api="responses"
request_max_retries=0
stream_max_retries=0
[analytics]
enabled=false
[projects.{json.dumps(str(repo))}]
trust_level="trusted"
''', encoding="utf8")
    with client(exe, repo, env) as rpc:
        hooks = rpc("hooks/list", cwds=[str(repo)])["data"][0]["hooks"]
    assert {h["eventName"] for h in hooks} == {"sessionStart", "preToolUse", "userPromptSubmit", "stop"}
    expected = f'py -3 -X utf8 -B "{root.as_posix()}/ws.py" --root "{root.as_posix()}" hook codex {project}'
    with cf.open("a", encoding="utf8") as out:
        for hook in hooks:
            assert hook["source"] == "project" and hook["command"] == expected
            out.write(f'[hooks.state.{json.dumps(hook["key"])}]\ntrusted_hash={json.dumps(hook["currentHash"])}\n')
    with client(exe, repo, env) as rpc:
        def start():
            return rpc("thread/start", cwd=str(repo), approvalPolicy="never", sandbox="workspace-write",
                       modelProvider="trial", model=model, ephemeral=True)["thread"]["id"]

        def turn(sid, *, attempt_edit=False, prompt="核对进度"):
            n = len(server.inputs)
            server.attempt_edit = attempt_edit
            rpc("turn/start", threadId=sid, input=[dict(type="text", text=prompt)])
            assert len(server.inputs) == n + (2 if attempt_edit else 1)
            return server.inputs[-1]

        def post(sid, title, note, *options):
            alias = hashlib.sha256(sid.encode()).hexdigest()[:24]
            key = ws("records", "start", title, "--agent", "codex", "--session", alias, *options).split()[0]
            ws("records", "progress", key, "--text", note)
            return key

        a, b = start(), start()
        assert a != b
        for sid in (a, b):
            assert "resume demo --here" in turn(sid)
        first = post(a, "界面", "完成移动布局", "--path", "view.txt")
        assert turn(b).count("完成移动布局") == 1
        assert turn(b).count("完成移动布局") <= 1
        post(b, "服务", "完成时间筛选")
        assert "完成时间筛选" in turn(a)
        blocked = json.loads(turn(b, attempt_edit=True))[-1]["output"]
        assert "同一文件有并行任务" in blocked and first in blocked, blocked[-640:]
        assert not (repo/"view.txt").exists()
        ws("records", "check", first, "--text", "两种宽度通过")
        ws("records", "finish", first, "--text", "布局验收完成")
        assert "布局验收完成" in turn(b)
        assert "布局验收完成" in turn(start())
        print("两个已打开的 Codex 会话双向接收进度，同文件冲突被拦截，完成状态传到已有会话和新会话。")
        # The project change deliberately has no task ID. Existing dialogs should
        # get a bounded one-time reminder. A fresh thread should get verified facts.
        ws("checkpoint", "--project", "demo", "--done", "核实试用范围", "--checked", "已核对",
           "--decision-key", "当前统计", "--decision", "按名单去重", "--next", "核实边界")
        for reader in (a, b):
            seen = turn(reader)
            assert "项目资料已更新" in seen and "核实试用范围" not in seen, seen[-520:]
            assert turn(reader).count("项目资料已更新") <= 1
        fresh = turn(start())
        assert "核实试用范围" in fresh and "按名单去重" in fresh, fresh[-520:]
        print("无关联任务的交接已提醒两个打开的会话，新会话直接读取进展和约定。")
        # Stage a change via the isolated fixture. The real client drives Stop and continuation.
        c = start()
        alias = hashlib.sha256(c.encode()).hexdigest()[:24]
        task = ws("records", "start", "补充页面", "--agent", "codex", "--session", alias).split()[0]
        payload = dict(cwd=str(repo), session_id=c, hook_event_name="PreToolUse",
                       tool_name="Write", tool_input={"file_path": "view.txt"})
        event = json.loads(ws("hook", "codex", "demo", stdin=json.dumps(payload)))
        assert "permissionDecision" not in event.get("hookSpecificOutput", {})
        (repo/"view.txt").write_text("sample", encoding="utf8")
        args = ["records", "progress", task, "--project", "demo", "--agent", "codex", "--session", alias]
        server.repair = lambda: ws(*args, "--text", "新增页面，尚未验证", "--next", "检查页面内容")
        n = len(server.inputs)
        rpc("turn/start", threadId=c, input=[dict(type="text", text="新增页面")])
        inputs = server.inputs[n:]
        assert len(inputs) == 2 and " ".join(args) in inputs[1], inputs[-1][-540:]
        view = ws("sync", "demo")
        assert "检查页面内容" in view and "新增页面，尚未验证" in view, inputs[-1][-540:]
        assert "检查页面内容" in turn(b)
        print("模拟修改后遗漏交接，真实 Stop 自动续行一次，本地脚本补写的进展和下一步已传到另一会话。")
        ws("hook", "codex", "demo", stdin=json.dumps(payload))
        (repo/"view.txt").write_text("second change", encoding="utf8")
        n = len(server.inputs)
        rpc("turn/start", threadId=c, input=[dict(type="text", text="模拟不能补写")])
        assert len(server.inputs) == n + 2
        view = ws("sync", "demo")
        assert "检测到文件变化" in view and "检查页面内容" not in view
        print("未补写时自动留下文件变化，未循环续行，也未沿用旧的下一步。")
        skill = base / ".codex/skills/fixture-stats"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: fixture-stats\ndescription: 去重统计和数据测试\n---\n", encoding="utf8")
        idea = ws("knowledge", "suggest", "优先对照源表", "--source", "TASK.md", "--when", "去重").strip()
        ws("knowledge", "keep", idea, "--confirm")
        reader = start()
        assert "优先对照源表" not in turn(reader)
        text = "请核对去重统计，检查数据测试和脱敏"
        first = turn(reader, prompt=text)
        for mark in ("优先对照源表", "可核对技能 fixture-stats", "可选只读复核 privacy"):
            assert mark in first, first[-600:]
        assert turn(reader, prompt=text).count("可核对技能 fixture-stats") <= 1
        print("真实 UserPromptSubmit 按当前任务返回已确认经验、技能候选和只读角色，重复输入不重复添加。")
        ws("knowledge", "retire", idea, "--confirm")
        assert "先前提示的记忆" in turn(reader, prompt="继续")
        assert turn(reader, prompt="继续").count("先前提示的记忆") <= 1
        print("已收到提示的同一对话在下一轮获知记忆停用，未重复注入。")


def main():
    if not __debug__:
        raise RuntimeError("验收必须启用断言")
    exe = next((Path.home()/"AppData/Roaming/npm/node_modules/@openai/codex").rglob("codex.exe"))
    with tempfile.TemporaryDirectory(prefix="dialog-probe-", ignore_cleanup_errors=True) as tmp:
        with ThreadingHTTPServer(("127.0.0.1", 0), LocalResponder) as server:
            server.route, server.inputs, server.repair = "/" + secrets.token_hex(16), [], None
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                exercise(Path(tmp).resolve(), server, exe)
            finally:
                server.shutdown()


if __name__ == "__main__":
    main()
