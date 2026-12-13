"""Resolve a project's skill references, agent roles and working preferences."""
import json

from workspace_common import atomic_text, decode_json, metadata, safe_child, validate_slug
from workspace_delivery import parts as path_parts
from workspace_status import regular


LABELS = {"skills": "技能", "roles": "子 agent 角色", "settings": "工作设置"}


def identifier(value):
    try:
        return validate_slug(value)
    except ValueError:
        raise ValueError(f"能力 ID 无效：{value!r}。使用 1–64 个中英文、数字、短横线或下划线。") from None


def description(value, location):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{location} 需要非空说明。")
    return value.strip()


def catalog_path(root):
    path = safe_child(root, "capabilities.json")
    return path if path.exists() else safe_child(root, "capabilities.example.json")


def load_catalog(root):
    path = catalog_path(root)
    if not path.exists():
        return {"schema": 1, **{group: {} for group in (*LABELS, "defaults")}}
    return parse_catalog(path, regular(path).read_bytes())


def parse_catalog(path, raw):
    """Validate exactly the snapshot a caller read, including files edited outside the CLI."""
    try:
        data = decode_json(raw)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"无法读取 {path.name}：{exc}") from None
    if not isinstance(data, dict) or type(data.get("schema")) is not int or data["schema"] != 1:
        raise ValueError(f"{path.name} 需要 schema 为 1 的对象。")
    if data.keys() - {"schema", "defaults", *LABELS}:
        raise ValueError(f"{path.name} 含未知字段，请核对 schema、skills、roles、settings 和 defaults。")
    for group in LABELS:
        items = data.setdefault(group, {})
        if not isinstance(items, dict):
            raise ValueError(f"{path.name} 的 {group} 应为按 ID 登记的对象。")
    if not isinstance(data.setdefault("defaults", {}), dict):
        raise ValueError(f"{path.name} 的 defaults 应为按类别选择 ID 的对象。")
    return data


def entry_text(root, group, key, entry, location):
    if group != "skills":
        if isinstance(entry, str):
            return f"  {key}　{description(entry, location)}"
        if not isinstance(entry, dict) or set(entry) != {"description", "path"}:
            raise ValueError(f"{location} 需要非空说明，或包含 description 和 path 的文件记录。")
    elif not isinstance(entry, dict) or set(entry) not in (
            {"description", "path"}, {"description", "host_skill"}):
        raise ValueError(f"{location} 需要 description，并在 path 和 host_skill 中指定一个入口。")
    purpose = description(entry["description"], location)
    if "path" in entry:
        relative = entry["path"]
        try:
            path_parts(relative)
            path = regular(safe_child(root, relative))
        except (OSError, ValueError) as exc:
            raise ValueError(f"{location} 的文件 {relative} 无法从工作区 {root} 使用。{exc}") from None
        source = f"工作区文件 {path}"
    else:
        host = description(entry["host_skill"], f"{location}.host_skill")
        parts = host.split(":")
        if len(parts) > 2:
            raise ValueError(f"{location}.host_skill 应为技能名或 插件名:技能名。")
        try:
            for part in parts:
                identifier(part)
        except ValueError as exc:
            raise ValueError(f"{location}.host_skill　{exc}") from None
        source = f"客户端技能 {host}（请在当前客户端确认可用）"
    return f"  {key}　{purpose}　{source}"


def checked_choices(root, catalog, group, ids, location, filename):
    """Resolve only the requested entries. Keep actionable issues beside valid peers."""
    valid, issues = {}, []
    if not isinstance(ids, list):
        return valid, [f"{location} 应为 ID 列表，空列表表示关闭此类。"]
    seen = set()
    for key in ids:
        try:
            identifier(key)
            if key in seen:
                raise ValueError(f"重复选用 {key}。")
            seen.add(key)
            if key not in catalog[group]:
                raise ValueError(f"引用了未登记的 {key}。请核对 {filename}。")
            entry = catalog[group][key]
            valid[key] = entry_text(root, group, key, entry, f"{filename} 的 {group}.{key}")
        except (OSError, ValueError) as exc:
            issues.append(f"{location} [{key}]　{exc}")
    return valid, issues


def unknown_groups(value, location):
    return [f"{location} 的类别 {group} 无法识别，请从 skills、roles、settings 中选择。"
            for group in value if group not in LABELS]


def report_text(lines, issues, strict):
    if issues:
        issues = list(dict.fromkeys(issues))
        if strict:
            raise ValueError("\n".join(issues))
        lines.extend(["需要修复的能力配置", *("  " + issue for issue in issues)])
    return "\n".join(lines)


def catalog_text(root, *, catalog=None, strict=False):
    if catalog is None:
        catalog = load_catalog(root)
    path = catalog_path(root)
    lines = [f"工作区能力库　{path}"]
    defaults = catalog["defaults"]
    issues = unknown_groups(defaults, f"{path.name} 的 defaults")
    for group, label in LABELS.items():
        lines.append(label)
        valid, problems = checked_choices(root, catalog, group, list(catalog[group]), f"{path.name} 的 {group}", path.name)
        lines.extend(valid.values())
        issues.extend(problems)
        if not catalog[group]:
            lines.append("  尚无登记。")
        elif not valid:
            lines.append("  本类登记项均需修复。")
        selected, problems = checked_choices(root, catalog, group, defaults.get(group, []),
                                            f"{path.name} 的 defaults.{group}", path.name)
        issues.extend(problems)
        if selected:
            lines.append("  工作区默认选用　" + "、".join(selected))
    return report_text(lines, issues, strict)


def profile_text(root, config, *, catalog=None, strict=False, changed_groups=()):
    """A write must resolve every newly chosen group, even when older groups need repair."""
    if catalog is None:
        catalog = load_catalog(root)
    filename = catalog_path(root).name
    selected = config.get("profile", {})
    if not isinstance(selected, dict):
        raise ValueError("project.json 的 profile 应为按类别选择 ID 的对象。")
    issues = unknown_groups(selected, "project.json 的 profile")
    rejected = []
    lines = []
    for group, label in LABELS.items():
        ids = selected.get(group, catalog["defaults"].get(group, []))
        if ids == [] and group not in selected:
            continue
        origin = "项目选用" if group in selected else "工作区默认"
        location = "project.json 的 profile" if group in selected else f"{filename} 的 defaults"
        valid, problems = checked_choices(root, catalog, group, ids, f"{location}.{group}", filename)
        if group == "skills" and valid:
            from workspace_runtime import load
            managed = load(root, "records/skills.json").get("skills", {})
            for key in valid:
                if managed.get(key, {}).get("disabled"):
                    valid[key] = f"  {key}　工作区已停用，请勿调用。"
        lines.append(f"{label}（{origin}）")
        lines.extend(valid.values())
        issues.extend(problems)
        if group in changed_groups:
            rejected.extend(problems)
        if ids == []:
            lines.append("  本项目未启用此类。")
        elif not valid:
            lines.append("  本类选项均需修复。")
    if rejected:
        raise ValueError("\n".join(rejected))
    return report_text(lines, issues, strict)


def member_groups(pairs):
    by_group = {}
    for group, key in pairs:
        if group not in LABELS:
            raise ValueError(f"未知能力类别 {group}。可用 skills、roles 或 settings。")
        ids = by_group.setdefault(group, [])
        if key not in ids:
            ids.append(key)
    return by_group


def edit_members(root, catalog, updated, replacements, add, remove):
    """Start from each effective list, preserving inheritance on a no-op."""
    additions = member_groups(add)
    removals = member_groups(remove)
    changed = []
    for group in LABELS:
        append_ids, remove_ids = additions.get(group, []), removals.get(group, [])
        if not append_ids and not remove_ids:
            continue
        if group in replacements:
            raise ValueError(f"{group} 的单项增删不能与整类替换、--clear 或 --inherit 同时使用。")
        overlap = set(append_ids).intersection(remove_ids)
        if overlap:
            raise ValueError(f"{group} 中的 {'、'.join(sorted(overlap))} 不能同时 --add 和 --remove。")
        original = updated.get(group, catalog["defaults"].get(group, []))
        if not isinstance(original, list):
            raise ValueError(f"{group} 当前不是 ID 列表。请先修复配置，或用 --clear {group} 重新选择。")
        new = [key for key in append_ids if key not in original]
        if new:
            _, problems = checked_choices(root, catalog, group, new, f"--add {group}", catalog_path(root).name)
            if problems:
                raise ValueError("\n".join(problems))
        revised = [key for key in original if key not in remove_ids] + new
        if revised != original:
            updated[group] = revised
            changed.append(group)
    return changed


def update_profile(root, project, selections, inherit, *, add=(), remove=()):
    """Caller holds the workspace lock. Write a validated selection in a single replace."""
    path = regular(safe_child(project, "project.json"))
    original = path.read_bytes()
    config = metadata(project, raw=original)
    catalog = load_catalog(root)
    if any(group not in LABELS for group in inherit) or len(set(inherit)) != len(inherit):
        raise ValueError("恢复默认时请为每个类别指定一次 skills、roles 或 settings。")
    if set(inherit) & selections.keys():
        raise ValueError("同一类别不能同时指定项目选用和恢复默认。")
    problems = unknown_groups(selections, "项目选用")
    if problems:
        raise ValueError("\n".join(problems))
    current = config.get("profile", {})
    if not isinstance(current, dict):
        raise ValueError("请先修复 project.json 中的 profile 对象。")
    updated = {group: items for group, items in current.items() if group not in inherit}
    updated.update(selections)
    replacements = set(selections) | set(inherit)
    changed = edit_members(root, catalog, updated, replacements, add, remove)
    text = profile_text(root, {**config, "profile": updated}, catalog=catalog,
                        changed_groups=replacements)
    if current != updated:
        if updated:
            config["profile"] = updated
        else:
            config.pop("profile", None)
        atomic_text(path, json.dumps(config, ensure_ascii=False, indent=2) + "\n", expected_bytes=original)
    if changed:
        text += "\n" + "\n".join(f"{LABELS[group]}已按项目保存。恢复工作区默认可用 --inherit {group}。"
                                 for group in changed)
    elif add or remove:
        text = (text + "\n单项选择已符合本次增删要求。").strip()
    return text
