"""Install a standalone workspace and create one project without scanning personal files."""
import hashlib
import json
import os
from pathlib import Path

from workspace_common import protected_component, DIRECTORY_MARKER, PROJECT_DIRS, WORKFLOWS, decode_json, linked, metadata, project_path, read_state, safe_child, validate_slug, workspace_lock


DISTRIBUTION = ("ws.py", "workspace_common.py", "workspace_delivery.py", "workspace_bootstrap.py", "workspace_status.py", "workspace_sources.py", "workspace_intake.py", "workspace_decisions.py", "workspace_profile.py", "workspace_locations.py", "workspace_catalog.py", "workspace_evidence.py", "capabilities.example.json", "ws.cmd",
                "workspace_runtime.py", "workspace_work.py", "workspace_connect.py", "workspace_skills.py",
                "workspace_skill_index.py", "workspace_team.py", "workspace_memory.py",
                "workspace_governance.py", "agents/registry.json", "governance/roles.json",
                "workspace_archive.py", "workspace_ops.py", "integrations/templates.json",
                "workspace_consistency.py", "workspace_stage.py", "workspace_media.py",
                "workspace_autosync.py", "workspace_project_sync.py", "workspace_privacy.py", "workspace_office.py", "workspace_sanitize.py", "workspace_push.py",
                "workspace_context.py", "workspace_sync.py", "workspace_resume.py",
                "engineering/guide.md", "engineering/coverage.md", "templates/review.md",
                "README.md", "AGENTS.md", ".gitattributes", ".gitignore", *(f"workflows/{name}.md" for name in WORKFLOWS))
PUBLIC_MANIFEST = "56c7e43d3bc583825a2b635013a39ca5b5021f6cabe1afdbfbadf18abebd232b"


def json_file(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def checked_root(value, *, destination=False):
    root = Path(os.path.abspath(os.path.expanduser(str(value))))
    if destination and (root == Path(root.anchor) or
                        any(protected_component(p)
                            for p in root.parts)):
        raise ValueError("请选择独立工作目录，资料库、原始资料、正式成果和 Git 管理目录受保护。")
    for part in (*reversed(root.parents), root):
        if linked(part):
            raise ValueError(f"目录经过链接或 Windows 重解析点：{part}")
        if part.exists() and not part.is_dir():
            raise ValueError(f"目录路径被文件占用：{part}")
        if destination and part.is_dir() and (part / "_整理规则" / "分类配置.json").is_file():
            raise ValueError(f"目标属于已有资料库，请另选工作目录：{part}")
    return root


def read_regular(root, relative):
    path = safe_child(root, relative)
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError(f"缺少独立的分发文件 {relative}。请从完整分发目录运行。")
    return path.read_bytes()


def demo_files(root):
    # Look at five known files. Extra student work or private notes are never enumerated.
    source = safe_child(root, "examples/study-rooms")
    if not source.is_dir():
        source = safe_child(root, "projects/study-rooms")
    if not source.is_dir():
        raise ValueError("当前工作区未包含合成示例。请从完整分发目录运行 init 新目录 --with-example。")
    try:
        manifest = decode_json(read_regular(root, "demo-manifest.json"))
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"示例清单不可用。{exc}") from None
    canonical = json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(canonical).hexdigest() != PUBLIC_MANIFEST:
        raise ValueError("示例清单与随程序发布的校验值不同，请取回原始分发文件。")
    result = {}
    for path, digest in manifest["files"].items():
        payload = read_regular(source, path)
        if hashlib.sha256(payload).hexdigest() != digest:
            raise ValueError(f"示例文件 {path} 已改变，请从原始分发目录恢复后重试。")
        result[path] = payload
    return manifest, result


def publish_file(root, name, payload, transaction):
    path = safe_child(root, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = safe_child(transaction, "payload.part")
    if path.exists():
        if temp.is_file() and temp.samefile(path) and path.stat().st_nlink == 2:
            # POSIX interruption between publishing the hard link and removing its staging name.
            temp.unlink()
        if not path.is_file() or path.stat().st_nlink != 1 or path.read_bytes() != payload:
            raise ValueError(f"发现同名文件且内容不同：{name}。现有文件已保留，请检查或换一个目标目录。")
        return
    # A durable recipe-specific transaction directory owns this scratch file.
    # Replacing an interrupted prefix is safe; destination files are never reopened for writing.
    if temp.exists():
        if not temp.is_file() or temp.stat().st_nlink != 1:
            raise ValueError("未完成初始化的临时文件类型异常，请检查目标目录。")
        temp.unlink()
    with temp.open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    if os.name == "nt":
        os.rename(temp, path)  # Windows rename refuses an existing destination.
    else:
        os.link(temp, path)  # Atomic no-replace on POSIX.
        temp.unlink()


def transaction_for(root):
    key = hashlib.sha256(root.name.casefold().encode()).hexdigest()[:24]
    return safe_child(root.parent, ".ws-bootstrap-" + key)


def finish_transaction(transaction, recipe):
    # Remove only the named bookkeeping entries. A user file placed beside them
    # stays available for inspection. A competing cleanup can finish first.
    try:
        if recipe.is_dir() and not any(recipe.iterdir()):
            recipe.rmdir()
        lock_dir = safe_child(transaction, ".local")
        safe_child(lock_dir, "workspace.lock").unlink(missing_ok=True)
        if lock_dir.is_dir() and not any(lock_dir.iterdir()):
            lock_dir.rmdir()
        if transaction.is_dir() and not any(transaction.iterdir()):
            transaction.rmdir()
    except (FileNotFoundError, PermissionError):
        pass


def install_tree(root, files, directories, *, allow_empty):
    """A sibling transaction survives interruptions, including before the root exists."""
    # Git stores files, so keep even an unused project's required directories on checkout.
    markers = {f"{name}/{DIRECTORY_MARKER}": b"" for name in directories}
    files = {**markers, **files}
    plan = {name: hashlib.sha256(payload).hexdigest() for name, payload in sorted(files.items())}
    stamp = hashlib.sha256(json_file([root.name.casefold(), plan, sorted(directories)])).hexdigest()[:24]
    transaction = transaction_for(root)
    recipe = safe_child(transaction, "recipe-" + stamp)
    if root.exists() and not recipe.is_dir() and (not allow_empty or any(root.iterdir())):
        raise ValueError(f"目标目录已存在，请改用新目录{'或空目录' if allow_empty else ''}：{root}")
    root.parent.mkdir(parents=True, exist_ok=True)
    transaction.mkdir(exist_ok=True)
    with workspace_lock(transaction):
        if any(child.name.startswith("recipe-") and child != recipe for child in transaction.iterdir()):
            raise ValueError("此目录有另一项未完成的创建操作，请用原版本和原参数重试，或选择新目录。")
        recipe.mkdir(exist_ok=True)
        root.mkdir(exist_ok=True)
        for relative in directories:
            safe_child(root, relative).mkdir(parents=True, exist_ok=True)
        for name, payload in files.items():
            publish_file(root, name, payload, transaction)
    finish_transaction(transaction, recipe)


def init_workspace(source_root: Path, destination: Path, with_example: bool = False) -> str:
    root = checked_root(destination, destination=True)
    source = checked_root(source_root)
    config = safe_child(root, "workspace.json")
    if config.is_file():
        read_state(root)
        if not safe_child(root, "projects").is_dir() or not all(safe_child(root, name).is_file() for name in DISTRIBUTION):
            raise ValueError("目标已有工作区配置，可能来自较早版本或缺少分发文件。原目录已保留，请按新版 README 的“迁移已有工作区”在新目录接续。")
        if with_example and not safe_child(root, "examples/study-rooms").is_dir():
            if source != root or not safe_child(root, "projects/study-rooms").is_dir():
                raise ValueError("该空间已初始化且未随附示例。要使用内置数据，请另选新目录并添加 --with-example。")
        if with_example:
            demo_files(root)
        # A hard exit just after workspace.json was published can leave the
        # installer marker. The root is already usable and its files stay intact.
        transaction = transaction_for(root)
        if transaction.is_dir():
            recipes = [p for p in transaction.iterdir() if p.name.startswith("recipe-") and
                       len(p.name) == 31 and all(ch in "0123456789abcdef" for ch in p.name[7:]) and not linked(p)]
            if len(recipes) == 1:
                with workspace_lock(transaction):
                    pass
                finish_transaction(transaction, recipes[0])
        return str(root)
    files = {name: read_regular(source, name) for name in DISTRIBUTION}
    if with_example:
        manifest, assets = demo_files(source)
        files["demo-manifest.json"] = json_file(manifest)
        files.update({"examples/study-rooms/" + path: contents for path, contents in assets.items()})
    files["STATUS.md"] = (
        "# 当前状态\n\n工作区已初始化，可创建项目并从落盘材料接续。\n\n"
        "<!-- workspace-status:begin -->\n当前尚未选中项目。\n<!-- workspace-status:end -->\n\n"
        "**最近验证**　初始化时已检查所需分发文件。\n\n"
        "**已知问题**　真实资料的完整性和正式成果需在对应项目核验。\n\n"
        "**下一步**　在工作区根目录运行 `.\\ws.cmd resume` 继续当前项目。新空间先用 `.\\ws.cmd new 我的课题 --goal \"写下本轮要交付的结果\"` 创建项目。\n"
    ).encode()
    # The descriptor is published last, making an interrupted install distinguishable.
    files["workspace.json"] = json_file({"schema": 1, "active": None})
    install_tree(root, files, ("projects",), allow_empty=True)
    return str(root)


def new_project(root: Path, slug: str, title: str, goal: str, example: bool = False, workflow: str | None = None,
                *, external_work: bool = False) -> Path:
    root = checked_root(root, destination=True)
    read_state(root, check_active=False)
    path = project_path(root, validate_slug(slug))
    if not isinstance(title, str) or not title.strip() or not isinstance(goal, str):
        raise ValueError("请提供项目标题，目标可以稍后在 TASK.md 补充。")
    title = title.strip()
    goal = goal.strip()
    workflow = workflow or ("analysis" if example else "brief")
    if workflow not in WORKFLOWS:
        raise ValueError("可选工作流为 analysis（数据分析）、brief（资料整理）和 code（软件开发）。")
    if example and workflow != "analysis":
        raise ValueError("自习室示例使用 analysis 工作流。若要创建普通资料整理项目，请省略 --example。")
    files = demo_files(root)[1] if example else {}
    if example:
        template_body = files["TASK.md"].decode("utf-8-sig").partition("\n")[2].strip()
        if goal:
            # Keep the published example unchanged in examples/. In this new
            # project, its original question and sampling rules serve as reference.
            context = "\n".join("#" + line if line.startswith("## ") else line for line in template_body.splitlines())
            body = f"## 本轮目标\n\n{goal}\n\n## 示例资料与原始口径\n\n{context}"
        else:
            body = template_body
            goal = template_body.partition("\n")[2].strip().split("\n\n", 1)[0]
        files["TASK.md"] = f"# {title}\n\n{body}\n".encode()
        inputs = ["materials/observations.json", "materials/sample-protocol.md"]
        methods = ["analysis.py", "verify.py"]
        next_step = (f"在工作区根目录运行 `py -3 -X utf8 projects/{slug}/analysis.py --output-dir projects/{slug}/deliverables/v1`，"
                     f"然后用 `py -3 -X utf8 projects/{slug}/verify.py` 独立核对结果。")
    elif external_work:
        goal = goal or "接续原目录里的项目，在这里保存目标、决定、核验记录与下一步。"
        inputs, methods = [], []
        files["TASK.md"] = (f"# {title}\n\n## 本轮目标\n\n{goal}\n\n"
                            "## 工作位置\n\n运行工作区的 `ws.cmd resume 项目名` 查看本机登记的原目录。"
                            "源码和项目说明在原目录，交接、登记材料和正式版本保存在本记录目录。\n").encode()
        next_step = "进入接续摘要显示的原项目目录，先读项目说明，核对当前进展，再把下一项具体工作记入交接。"
    else:
        goal = goal or "请在 TASK.md 填入本轮要交付的结果。"
        inputs, methods = [], []
        files["TASK.md"] = (f"# {title}\n\n## 本轮目标\n\n{goal}\n\n"
                            "## 输入和交付\n\n将原始资料放入 materials，草稿放入 work，正式成果放入 deliverables。\n").encode()
        next_step = "将第一份资料放入 materials，在 TASK.md 记下来源与验收条件，再开始处理。"
        if workflow == "code":
            next_step = "在 TASK.md 写下要实现的行为与验收条件，在 work/ 从最小可运行示例开始。"
    intro = (f"> 下方是首次登记时的说明。接续前请在工作区根目录运行 `.\\ws.cmd resume {slug}`，"
             "按当前项目状态和最后一条接续记录判断是否可以推进。\n\n"
             if external_work else "")
    files["HANDOFF.md"] = (f"# {title}交接\n\n{intro}**目标**　{goal}\n\n"
                           "**当前状态**　已建项目，任务见 [TASK.md](TASK.md)。尚无本项目的正式成果。\n\n"
                           f"**下一步**　{next_step}\n").encode()
    config = {"schema": 1, "title": title, "kind": workflow, "inputs": inputs, "methods": methods, "workflow": workflow,
              "project_state": {"status": "active"}}
    if external_work:
        config["external_work"] = True
    files["project.json"] = json_file(config)
    install_tree(path, files, PROJECT_DIRS, allow_empty=False)
    metadata(path)
    return path
