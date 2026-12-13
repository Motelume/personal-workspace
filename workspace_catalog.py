"""Maintain the local capability catalog, with project references kept intact."""
import codecs
import json
from pathlib import Path
import tempfile

from workspace_bootstrap import publish_file
from workspace_common import atomic_text, metadata, project_path, read_json, safe_child, workspace_lock
from workspace_profile import (
    LABELS, catalog_path, checked_choices, description, entry_text, identifier, load_catalog, parse_catalog,
)
from workspace_status import regular


def add_catalog_commands(parsers):
    catalog = parsers.add_parser("catalog", help="维护工作区个人能力库和默认选择")
    actions = catalog.add_subparsers(dest="catalog_action", required=True)
    put = actions.add_parser("set", help="登记或更新一项能力")
    put.add_argument("group", choices=LABELS)
    put.add_argument("key", metavar="ID")
    put.add_argument("--description", required=True, help="技能说明、角色职责或工作设置")
    entry = put.add_mutually_exclusive_group()
    entry.add_argument("--path", help="工作区内已有说明文件的相对路径")
    entry.add_argument("--host-skill", help="在客户端另行提供的技能标识，仅 skills 可用")
    defaults = actions.add_parser("defaults", help="查看或更新某一类的工作区默认")
    defaults.add_argument("group", choices=LABELS)
    defaults.add_argument("ids", nargs="*", metavar="ID")
    defaults.add_argument("--clear", action="store_true", help="明确清空该类默认")
    usage = actions.add_parser("usage", help="查看修改此项会影响哪些项目，以及它们如何选用")
    usage.add_argument("group", choices=LABELS)
    usage.add_argument("key", metavar="ID")
    usage.add_argument("--all", dest="show_all", action="store_true", help="列出每个未选用项目的目录名和原因")
    remove = actions.add_parser("remove", help="移除未被项目或默认设置使用的能力")
    remove.add_argument("group", choices=LABELS)
    remove.add_argument("key", metavar="ID")


def set_entry(root, catalog, group, key, details, path, host_skill):
    identifier(key)
    details = description(details, f"{group}.{key}")
    if group == "skills" and (path is None) == (host_skill is None):
        raise ValueError("技能须指定一个入口：--path 工作区相对文件 或 --host-skill 客户端技能名。")
    if host_skill is not None and group != "skills":
        raise ValueError("--host-skill 只适用于 skills。")
    if path is not None:
        value = {"description": details, "path": path.replace("\\", "/")}
    elif host_skill is not None:
        value = {"description": details, "host_skill": description(host_skill, "--host-skill")}
    else:
        value = details
    entry_text(root, group, key, value, f"{group}.{key}")
    changed = catalog[group].get(key) != value
    catalog[group][key] = value
    return changed


def default_ids(root, catalog, group, ids):
    _, issues = checked_choices(root, catalog, group, ids, f"工作区默认 {group}", "capabilities.json")
    if issues:
        raise ValueError("\n".join(issues))
    return "、".join(ids) or "空"


def project_choices(root, group, names, *, validate_config=False):
    """An absent group inherits defaults. An explicitly empty list turns it off."""
    for slug in names:
        try:
            project = project_path(root, slug)
            path = regular(safe_child(project, "project.json"))
            data = metadata(project, raw=path.read_bytes()) if validate_config else read_json(path)
            if not isinstance(data, dict) or data.get("schema") != 1:
                raise ValueError("project.json 格式或版本不受支持。")
            profile = data.get("profile", {})
            if not isinstance(profile, dict) or not isinstance(profile.get(group, []), list):
                raise ValueError(f"请核对 project.json 中的 profile.{group}。")
        except (OSError, ValueError) as exc:
            yield slug, None, str(exc)
        else:
            yield slug, profile.get(group), None


def check_references(root, catalog, group, key, names, command):
    messages = []
    defaults = catalog["defaults"].get(group, [])
    if not isinstance(defaults, list):
        raise ValueError(f"请先核对 capabilities.json 中 defaults.{group} 的 ID 列表。")
    if key in defaults:
        remaining = [value for value in defaults if value != key]
        try:
            flags = " ".join(identifier(value) for value in remaining) or "--clear"
        except ValueError:
            flags = None
        messages.append(f"工作区默认已选用 {key}。" + (f"先运行 {command} catalog defaults {group} {flags}"
                        if flags else f"请先修复 defaults.{group} 中的 ID。"))
    for slug, choices, issue in project_choices(root, group, names):
        if issue:
            messages.append(f"无法确认项目 {slug} 的选择。{issue}")
        elif choices is not None and key in choices:
            messages.append(f"项目 {slug} 已明确选用 {key}。先运行 {command} profile {slug} --remove {group} {key}")
    if messages:
        raise ValueError("该项尚不能从个人清单移除。\n" + "\n".join(messages))


def usage_report(root, group, key, project_names, command, *, show_all):
    key = identifier(key)
    lines = [f"{LABELS[group]}使用范围　{key}"]
    issues = []
    catalog, defaults = None, None
    default_issues = []
    try:
        catalog = load_catalog(root)
    except (OSError, ValueError) as exc:
        issues.append(f"无法读取工作区能力库。{exc}")
    else:
        if key in catalog[group]:
            try:
                lines.append(entry_text(root, group, key, catalog[group][key], f"{group}.{key}"))
            except (OSError, ValueError) as exc:
                issues.append(f"该项指引待修复。{exc}")
        else:
            issues.append(f"能力库的 {group} 中未登记 {key}。请用 profile --list 核对确切 ID。")
        defaults = catalog["defaults"].get(group, [])
        _, default_issues = checked_choices(root, catalog, group, defaults, f"工作区默认 {group}", "工作区能力库")
        issues.extend(default_issues)

    if isinstance(defaults, list):
        lines.append("工作区默认　" + ("已选用" if key in defaults else "未选用"))
    else:
        lines.append("工作区默认　待核对")

    chosen, unused, unknown = [], [], []
    unused_limit = 5
    unused_count = 0
    try:
        names = project_names(root)
    except (OSError, ValueError) as exc:
        names = []
        issues.append(f"无法列出项目目录。{exc}")
    for slug, choices, issue in project_choices(root, group, names, validate_config=True):
        if issue:
            unknown.append(f"  {slug}　项目配置待核对")
            issues.append(f"{slug}　{issue}")
            continue
        if choices is None:
            if not isinstance(defaults, list):
                unknown.append(f"  {slug}　继承工作区默认，默认选择待核对")
                continue
            if key in defaults:
                chosen.append(f"  {slug}　继承工作区默认")
                continue
            if default_issues:
                unknown.append(f"  {slug}　继承的默认选择含异常，详见下方")
                continue
        elif catalog is not None:
            _, errors = checked_choices(root, catalog, group, choices, f"{slug} 的 profile.{group}", "工作区能力库")
            issues.extend(errors)
            if errors and key not in choices:
                unknown.append(f"  {slug}　项目选择含异常，详见下方")
                continue
        else:
            try:
                for choice in choices:
                    identifier(choice)
            except ValueError as exc:
                unknown.append(f"  {slug}　项目选择含无效的 ID")
                issues.append(f"{slug} 的 profile.{group}　{exc}")
                continue
        if choices is not None and key in choices:
            chosen.append(f"  {slug}　项目明确选用")
            continue
        unused_count += 1
        if show_all or unused_count <= unused_limit:
            if choices is None:
                reason = "继承的工作区默认未选用此项"
            elif not choices:
                reason = "项目已明确关闭此类"
            else:
                reason = "项目选用其他项　" + "、".join(choices)
            unused.append(f"  {slug}　{reason}")

    lines.extend([f"已配置引用此项的项目（{len(chosen)}）", *chosen])
    if unknown:
        lines.extend([f"选择待核对的项目（{len(unknown)}）", *unknown])
    lines.append(f"未选用此项的项目（{unused_count}）")
    if show_all or unused_count <= unused_limit:
        lines.extend(unused)
    else:
        lines.append(f"查看全部未选用项目及原因　{command} catalog usage {group} {key} --all")
    if not chosen and not unknown and not issues:
        lines.append("当前没有项目选用此项。")
    if issues:
        print("\n".join(lines))
        raise ValueError("使用范围有待核对的配置。\n" + "\n".join(dict.fromkeys(issues)))
    return "\n".join(lines)


def save_catalog(root, target, catalog, expected):
    text = json.dumps(catalog, ensure_ascii=False, indent=2) + "\n"
    if expected is not None:
        if expected.startswith(codecs.BOM_UTF8):
            text = "\ufeff" + text
        if b"\r\n" in expected:
            text = text.replace("\n", "\r\n")
        atomic_text(target, text, expected_bytes=expected)
        return
    with tempfile.TemporaryDirectory(prefix="catalog-", dir=safe_child(root, ".local")) as stage:
        try:
            publish_file(root, target.name, text.encode("utf-8"), Path(stage))
        except FileExistsError:
            raise ValueError("capabilities.json 刚由另一程序创建。请核对新文件后重试。") from None


def manage_catalog(root, args, project_names, command):
    group = args.group
    action = args.catalog_action
    if action == "usage":
        return usage_report(root, group, args.key, project_names, command, show_all=args.show_all)
    if action == "defaults" and not args.ids and not args.clear:
        catalog = load_catalog(root)
        summary = default_ids(root, catalog, group, catalog["defaults"].get(group, []))
        return f"{LABELS[group]}的工作区默认　{summary}"
    with workspace_lock(root):
        target = safe_child(root, "capabilities.json")
        source = catalog_path(root)
        original = regular(source).read_bytes() if source.exists() else None
        if original is None:
            if source == target:
                raise ValueError("读取期间个人清单已移走。请核对当前位置后重试。")
            catalog = {"schema": 1, **{name: {} for name in (*LABELS, "defaults")}}
        else:
            catalog = parse_catalog(source, original)
        if action == "set":
            changed = set_entry(root, catalog, group, args.key, args.description, args.path, args.host_skill)
            result = f"{LABELS[group]}　{args.key}"
        elif action == "defaults":
            if args.clear and args.ids:
                raise ValueError("--clear 用于清空这一类默认，不能同时指定 ID。")
            summary = default_ids(root, catalog, group, args.ids)
            changed = args.ids != catalog["defaults"].get(group, [])
            catalog["defaults"][group] = args.ids
            result = f"{LABELS[group]}的工作区默认　{summary}"
        else:
            key = identifier(args.key)
            changed = key in catalog[group]
            if changed:
                check_references(root, catalog, group, key, project_names(root), command)
                del catalog[group][key]
            result = f"{LABELS[group]}清单已无 {key}"
        if not changed:
            return result + "（已符合本次设置）"
        save_catalog(root, target, catalog, original if source == target else None)
        return result + f"\n个人清单已保存　{target}"
