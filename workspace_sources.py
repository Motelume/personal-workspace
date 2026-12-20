"""Register existing project evidence without reading, copying or modifying its contents."""
import json
from pathlib import Path
import stat

from workspace_common import atomic_text, metadata
from workspace_delivery import local_path, material_path, project_root


ROLES = ("inputs", "methods")
LABELS = {"inputs": "材料", "methods": "方法"}


def unregistered_materials(project, inputs):
    """List independent, visible material files by metadata, without opening their contents."""
    known = {Path(entry.replace("\\", "/")) for entry in inputs}
    materials = local_path(project, "materials")
    if not materials.is_dir():
        raise ValueError("找不到 materials/ 目录，无法对照未登记材料。")
    pending, found = [materials], []
    while pending:
        folder = pending.pop()
        for path in folder.iterdir():
            if path.name.startswith("."):
                continue
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            attributes = getattr(info, "st_file_attributes", 0)
            if attributes & (stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM | stat.FILE_ATTRIBUTE_REPARSE_POINT):
                continue
            if stat.S_ISDIR(info.st_mode):
                pending.append(path)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                relative = path.relative_to(project)
                if relative not in known:
                    found.append(relative.as_posix())
    return sorted(found)


def relative_name(value):
    if not isinstance(value, str):
        raise ValueError("请明确提供每份文件相对于当前项目的路径。")
    path = value.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    path = material_path(path)
    if path.casefold() == "project.json":
        raise ValueError("project.json 保存登记信息，请选择原始资料或独立的方法文件。")
    return path


def existing_file(root, value):
    name = relative_name(value)
    path = local_path(root, name)
    if not path.is_file():
        raise ValueError(f"找不到独立的项目文件 {name}。请先保存文件，或核对相对于项目的完整路径。")
    return path.resolve().relative_to(root.resolve()).as_posix()


def check_spelling(root, first, second):
    if first != second:
        old = local_path(root, first)
        new = local_path(root, second)
        if not old.is_file() or not new.is_file() or not old.samefile(new):
            raise ValueError(f"{first} 和 {second} 仅大小写不同，无法在 Windows 上区分，请核对登记路径。")


def check_receipt_role(name, role):
    material = name.casefold().startswith("materials/")
    if role == "methods" and material:
        raise ValueError(f"{name} 位于 materials/，交付清单会将它标为原始材料。可用 --input 登记并保留原位置。")
    if role == "inputs" and not material:
        raise ValueError(f"{name} 位于 materials/ 之外，交付清单会将它标为方法。"
                         "原始材料请登记 materials/ 内的文件，项目方法请用 --method。")


def input_scope(config):
    """Return active inputs in registration order and validated direct replacement edges."""
    inputs = config.get("inputs", [])
    edges = config.get("input_replacements", {})
    if not isinstance(edges, dict):
        raise ValueError("project.json 中的 input_replacements 应按旧材料路径登记对应的新材料路径。")
    if not edges:
        return list(inputs), {}
    registered = {}
    for value in inputs:
        name = relative_name(value)
        registered.setdefault(name.casefold(), name)
    direct = {}
    for raw_old, raw_new in edges.items():
        old = relative_name(raw_old)
        new = relative_name(raw_new)
        for name in (old, new):
            check_receipt_role(name, "inputs")
            if name.casefold() not in registered:
                raise ValueError(f"替换关系中的 {name} 未登记为项目材料。请核对 project.json。")
        old, new = registered[old.casefold()], registered[new.casefold()]
        if old == new:
            raise ValueError(f"材料不能替换自身：{old}")
        if old in direct:
            raise ValueError(f"同一份旧材料存在重复的替换声明：{old}")
        direct[old] = new
    checked = set()
    for name in direct:
        path = set()
        while name in direct and name not in checked:
            if name in path:
                raise ValueError(f"材料替换关系成环：{name}。请核对旧材料与新材料的顺序。")
            path.add(name)
            name = direct[name]
        checked.update(path)
    active = [name for name in registered.values() if name not in direct]
    return active, direct


def replacement_chain(path, direct_replacements):
    """Return the full chain including the recorded path, or [] if it is still active."""
    if not direct_replacements:
        return []
    name = relative_name(path)
    if name not in direct_replacements:
        name = next((old for old in direct_replacements if old.casefold() == name.casefold()), None)
    if name is None:
        return []
    chain, visited = [name], set()
    while name in direct_replacements:
        if name in visited:
            raise ValueError(f"材料替换关系成环：{name}")
        visited.add(name)
        name = direct_replacements[name]
        chain.append(name)
    return chain


def material_context(config):
    try:
        inputs, replacements = input_scope(config)
    except ValueError as exc:
        return [], {}, f"材料替换记录需要核对，暂不能判断哪些登记材料仍适用。{exc}"
    return inputs, replacements, None


def handoff_material_note(checkpoint, replacements):
    """Compare only evidence used by this checkpoint to the user's declared replacements."""
    if not replacements or checkpoint is None:
        return ""
    references = {name.replace("\\", "/").casefold() for name in checkpoint.evidence()}
    affected = []
    for old in replacements:
        if old.casefold() in references:
            chain = replacement_chain(old, replacements)
            if chain[-1].casefold() not in references:
                affected.append(" → ".join(chain))
    if not affected:
        return ""
    shown = "；".join(affected[:3])
    if len(affected) > 3:
        shown += f"（共 {len(affected)} 条，完整关系见 project.json）"
    return f"交接引用的材料已被替换。执行原定下一步前，请先核对 {shown}。"


def config_and_entries(root, *, raw=None):
    local_path(root, "project.json")  # Reject a linked metadata file before reading it.
    config = metadata(root, raw=raw)
    entries = {}
    for role in ROLES:
        for value in config.get(role, []):
            name = relative_name(value)
            key = name.casefold()
            if key in entries and entries[key][0] != role:
                raise ValueError(f"{name} 同时登记为材料和方法，请先在 project.json 中确定它的用途。")
            if key in entries:
                check_spelling(root, entries[key][1], name)
            entries.setdefault(key, (role, name))
    return config, entries


def _update_replacement(root, config, entries, direct, old_value, new_value):
    old = relative_name(old_value)
    previous = entries.get(old.casefold())
    if previous is None or previous[0] != "inputs":
        raise ValueError(f"请用旧材料已登记的完整相对路径：{old}")
    check_receipt_role(old, "inputs")
    check_spelling(root, previous[1], old)
    old = previous[1]
    if new_value is None:
        if old not in direct:
            return False, f"该材料尚无替换关系　{old}"
        removed = direct.pop(old)
        message = f"已解除材料替换　{old} → {removed}"
    else:
        new = entries[relative_name(new_value).casefold()][1]
        if new == old:
            raise ValueError(f"材料不能替换自身：{old}")
        if direct.get(old) == new:
            return False, f"已登记材料替换　{old} → {new}"
        if old in direct:
            raise ValueError(f"{old} 已由 {direct[old]} 替换。更改前请用 --undo-replacement 解除原关系。")
        direct[old] = new
        message = f"登记材料替换　{old} → {new}"
    if direct:
        config["input_replacements"] = direct
        input_scope(config)  # Check the complete graph before committing this batch.
    else:
        config.pop("input_replacements", None)
    return True, message


def register_sources(project: Path, inputs: list[str], methods: list[str], *, replaces=None, undo_replacement=None) -> dict:
    """Call under the workspace writer lock. Validate the whole request before one metadata write."""
    if not isinstance(inputs, list) or not isinstance(methods, list):
        raise ValueError("请用列表指定要登记的材料和方法。")
    if undo_replacement is not None and (replaces is not None or inputs or methods):
        raise ValueError("--undo-replacement 每次单独解除一份旧材料的替换关系。")
    if replaces is not None and (len(inputs) != 1 or methods):
        raise ValueError("--replaces 每次须配合一项 --input 新材料，旧材料与新材料均用完整相对路径。")
    if not (inputs or methods) and undo_replacement is None:
        raise ValueError("请至少指定一个项目内现有的材料或方法文件。")
    root = project_root(project)
    config_file = local_path(root, "project.json")
    original_bytes = config_file.read_bytes()
    config, entries = config_and_entries(root, raw=original_bytes)
    _, direct = input_scope(config)
    added = {role: [] for role in ROLES}
    unchanged = {role: [] for role in ROLES}
    requested = set()
    for role, values in (("inputs", inputs), ("methods", methods)):
        for raw in values:
            name = existing_file(root, raw)
            key = name.casefold()
            previous = entries.get(key)
            if previous and previous[0] != role:
                raise ValueError(f"{name} 已作为{LABELS[previous[0]]}登记，不能再作为{LABELS[role]}重复登记。")
            if previous:
                check_spelling(root, previous[1], name)
            if key in requested:
                continue
            requested.add(key)
            if previous:
                unchanged[role].append(previous[1])
                continue
            check_receipt_role(name, role)
            entries[key] = (role, name)
            added[role].append(name)
    for role in ROLES:
        if added[role]:
            config.setdefault(role, []).extend(added[role])
    relation_changed = False
    message = None
    if replaces is not None:
        relation_changed, message = _update_replacement(root, config, entries, direct, replaces, inputs[0])
    elif undo_replacement is not None:
        relation_changed, message = _update_replacement(root, config, entries, direct, undo_replacement, None)
    if any(added.values()) or relation_changed:
        atomic_text(config_file, json.dumps(config, ensure_ascii=False, indent=2) + "\n",
                    expected_bytes=original_bytes)

    # A repeated basename across folders is legitimate. Keep and show the full
    # relative paths so the user can distinguish them without changing originals.
    by_name = {}
    for _, name in entries.values():
        by_name.setdefault(Path(name).name.casefold(), []).append(name)
    same_names = [{"name": Path(paths[0]).name, "paths": paths} for paths in by_name.values()
                  if len(paths) > 1 and any(p.casefold() in requested for p in paths)]
    result = {"added": added, "unchanged": unchanged, "same_names": same_names}
    if message:
        result["replacement"] = message
    return result


def review_basis(project, *, explicit=None):
    """Bind conclusions to current named rules and actual registered inputs and methods."""
    from workspace_delivery import verification_decisions
    from workspace_runtime import file_digest, identity

    root = project_root(project)
    decisions = verification_decisions(root)
    if decisions is None:
        raise ValueError("当前约定无法核实，请核对 HANDOFF.md 后再复核。")
    config, entries = config_and_entries(root)
    _, replaced = input_scope(config)
    evidence = {}
    for role, name in entries.values():
        if name not in replaced:
            check_receipt_role(name, role)
            path = local_path(root, existing_file(root, name))
            evidence[path] = (role, name, file_digest(path))
    if explicit is not None and {local_path(root, name) for name in explicit} != set(evidence):
        raise ValueError("交付依据与复核范围不一致。请按实际依据登记并重新复核，或交付已复核的完整依据。")
    return identity((sorted(decisions.items()), sorted(evidence.values())))


def registered_sources(project: Path, *, raw=None) -> list[str]:
    """Return the full, currently available list only when explicitly requested."""
    root = project_root(project)
    config, entries = config_and_entries(root, raw=raw)
    _, replaced = input_scope(config)
    if not entries:
        raise ValueError("项目尚未登记依据。请先登记材料和方法，或为本次交付显式提供 --source。")
    sources = []
    for role, name in entries.values():
        check_receipt_role(name, role)
        if name not in replaced:
            sources.append(existing_file(root, name))
    return sources
