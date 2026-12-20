"""Compare explicitly fingerprinted checkpoint evidence across two sessions."""
from contextlib import ExitStack
import os
import re

from workspace_common import decode_json
from workspace_decisions import FINGERPRINTS, REPO_EVIDENCE, inline_json, latest_handoff
from workspace_delivery import fingerprint, open_input, project_root, state_of
from workspace_locations import read_locations, repo_evidence_name
from workspace_status import project_document


LABELS = {"project": "工作区记录", "repo": "原项目目录"}


def file_digest(directory, name):
    if directory is None:
        raise ValueError("本机尚未关联原项目目录。")
    root = project_root(directory)
    with ExitStack() as stack:
        stream = open_input(stack, set(), root, name)
        before = state_of(os.fstat(stream.fileno()))
        digest = fingerprint(stream)
        if before != state_of(os.fstat(stream.fileno())) or before != state_of((root / name).stat()):
            raise ValueError(f"读取期间文件发生变化，请在保存完成后重试：{name}")
    return digest


def snapshot_field(project, location, project_files, repo_files):
    if not (project_files or repo_files):
        raise ValueError("--fingerprint 需要至少一项 --evidence 或 --repo-evidence。")
    selected = {}
    for scope, directory, names in (("project", project, project_files), ("repo", location, repo_files)):
        selected[scope] = {name: file_digest(directory, name) for name in dict.fromkeys(names)}
    return FINGERPRINTS + inline_json(selected)


def declared_repo_files(checkpoint):
    declared = set()
    for line in checkpoint.prose():
        if line.startswith(REPO_EVIDENCE):
            rows = decode_json(line[len(REPO_EVIDENCE):].encode("utf-8"))
            if not isinstance(rows, list):
                raise ValueError("HANDOFF.md 中的原目录依据需要是文件路径列表。")
            declared.update(repo_evidence_name(name) for name in rows)
    return declared


def read_snapshot(checkpoint):
    fields = [line[len(FINGERPRINTS):] for line in checkpoint.prose() if line.startswith(FINGERPRINTS)]
    if not fields or checkpoint.date is None:
        raise ValueError("最新交接没有保存依据指纹。下次希望对照文件内容时，在 checkpoint 中同时指定依据和 --fingerprint。")
    if len(fields) != 1:
        raise ValueError("最新交接有多条依据指纹记录，请核对 HANDOFF.md。")
    snapshot = decode_json(fields[0].encode("utf-8"))
    if not isinstance(snapshot, dict) or snapshot.keys() != LABELS.keys():
        raise ValueError("依据指纹的来源字段不完整，请核对 HANDOFF.md。")
    issues = []
    declared = {"project": set(checkpoint.evidence(issues=issues)), "repo": declared_repo_files(checkpoint)}
    if issues:
        raise ValueError("交接中的依据路径需要核对。" + " ".join(issues))
    if not any(declared.values()):
        raise ValueError("最新交接没有列出指纹所对应的依据。")
    for scope, records in snapshot.items():
        if not isinstance(records, dict) or records.keys() != declared[scope]:
            raise ValueError(f"{LABELS[scope]}的指纹路径与本次交接列出的依据不一致，请核对 HANDOFF.md。")
        if not all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) for value in records.values()):
            raise ValueError(f"{LABELS[scope]}的 SHA-256 格式无效，请核对 HANDOFF.md。")
    return snapshot


def compare_snapshot(project, location, checkpoint, location_error=None):
    snapshot = read_snapshot(checkpoint)
    for scope, directory in (("project", project), ("repo", location)):
        for name, expected in snapshot[scope].items():
            reference = f"{LABELS[scope]}　{name}"
            try:
                if scope == "repo" and location_error:
                    raise ValueError(location_error)
                actual = file_digest(directory, name)
            except (ValueError, OSError) as exc:
                yield False, f"未能核对　{reference}。{exc}"
            else:
                if actual == expected:
                    yield True, f"指纹相符　{reference}"
                else:
                    yield False, f"内容已变化　{reference}"


def verify_handoff(project, location, checkpoint, location_error=None):
    checks = list(compare_snapshot(project, location, checkpoint, location_error))
    rows = [f"核对 {checkpoint.date} 的交接依据　{project.name}"]
    rows.extend(message for _, message in checks)
    passed, total = sum(ok for ok, _ in checks), len(checks)
    rows.append(f"与交接时的内容一致　{passed}/{total}。")
    if passed < total:
        rows.append("请核对变化与本次任务的关系，再采用交接中的结论或执行原计划。")
    return "\n".join(rows), 0 if passed == total else 3


def verify_latest(root, project):
    note, issue, _ = project_document(project, "HANDOFF.md")
    if issue:
        raise ValueError(issue)
    from workspace_decisions import matching_stamp
    checkpoint = latest_handoff(note)
    marker = matching_stamp(checkpoint)
    if not marker and any(block is None and raw.lstrip().startswith("<!-- workspace-checkpoint:")
                          for raw, block in checkpoint.lines):
        raise ValueError("最新交接正文与保存时的指纹不符，请核对原件。")
    location, location_error = None, None
    if any(line.startswith(REPO_EVIDENCE) for line in checkpoint.prose()):
        try:
            location = read_locations(root).get(project.name)
        except (ValueError, OSError) as exc:
            location_error = str(exc)
    report, code = verify_handoff(project, location, checkpoint, location_error)
    return report, code, marker[2] if marker else None


def journal_index(project, cache):
    from workspace_decisions import handoff_sections, matching_stamp, parse_decisions
    key = ("journal", project)
    if key not in cache:
        note, issue, _ = project_document(project, "HANDOFF.md")
        if issue:
            raise ValueError(issue)
        stamps, receipts = {}, {}
        for section in handoff_sections(note):
            marker = matching_stamp(section)
            if marker:
                stamps[marker[1]] = (marker[2], section.date)
                receipts[marker[2]] = section
        cache[key] = stamps, receipts, parse_decisions(note)
    return cache[key]


def check_receipt(root, project, last, cache, *, require_fingerprints=True):
    """Recheck this exact historical section, never a newer, unrelated handoff."""
    receipt = last.get("receipt") or last.get("verified_receipt")
    section = journal_index(project, cache)[1].get(receipt)
    if not section:
        raise ValueError("找不到任务原交接或其内容已变化。")
    if not any(line.startswith(("依据　", REPO_EVIDENCE, FINGERPRINTS)) for line in section.prose()):
        return
    if not require_fingerprints and not any(line.startswith(FINGERPRINTS) for line in section.prose()):
        return
    key = ("verified", project, receipt)
    if key not in cache:
        if "locations" not in cache:
            cache["locations"] = read_locations(root)
        location = cache["locations"].get(project.name)
        if not all(ok for ok, _ in compare_snapshot(project, location, section)):
            raise ValueError("任务原交接引用的文件已变化或无法核实。")
        cache[key] = True


def live_marks(project, location, versions):
    """Cheap change hints, never proof. Keep only opaque digests in per-dialog cursors."""
    from workspace_common import safe_child
    from workspace_delivery import unpack_receipt
    from workspace_runtime import identity
    from workspace_status import latest_group, scan_versions

    def watch(items):
        stamps = []
        for base, relative in items[:64]:
            try:
                info = safe_child(base, relative).lstat() if base else None
                stamp = (state_of(info), info.st_nlink) if info else None
            except (OSError, ValueError):
                stamp = None
            stamps.append((relative, stamp))
        return ("!" if len(items) > 64 else "") + identity(stamps)[:24]

    values = {}
    try:
        refs = []
        note, issue, _ = project_document(project, "HANDOFF.md", limit=4_194_305)
        if issue or len(note) > 4_194_304:
            raise ValueError("交接过长或不可读")
        if "依据　" in note or REPO_EVIDENCE in note:
            checkpoint = latest_handoff(note)
            issues = []
            refs.extend((project, path) for path in checkpoint.evidence(issues=issues))
            refs.extend((location, path) for path in sorted(declared_repo_files(checkpoint)))
            if issues:
                raise ValueError("交接依据无法识别")
        values["_evidence"] = watch(refs)
    except (ValueError, OSError, TypeError, KeyError):
        values["_evidence"] = "!"

    try:
        refs = []
        if versions is None or len(versions) > 32:
            raise ValueError("需要完整核验历史")
        if versions:
            available, problems = scan_versions(project)
            for _, version, filename in latest_group(available):
                name = f"deliverables/{version}/{filename}"
                refs.append((project, name))
                with ExitStack() as stack:
                    stream = open_input(stack, set(), project, name)
                    raw = stream.read(1_048_577)
                    if len(raw) > 1_048_576:
                        raise ValueError("交付清单过长")
                    sources, outputs, _, _ = unpack_receipt(decode_json(raw), filename, version)
                refs.extend((project, f"deliverables/{version}/" + row["path"]) for row in outputs)
                refs.extend((project, row["path"]) for row in sources)
            if problems:
                raise ValueError("交付清单不完整")
        values["_proof"] = watch(refs)
    except (ValueError, OSError, TypeError, KeyError, AttributeError, RecursionError):
        values["_proof"] = "!"
    return values
