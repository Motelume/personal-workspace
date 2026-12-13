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


def verify_handoff(project, location, checkpoint, location_error=None):
    snapshot = read_snapshot(checkpoint)
    rows = [f"核对 {checkpoint.date} 的交接依据　{project.name}"]
    passed = total = 0
    for scope, directory in (("project", project), ("repo", location)):
        for name, expected in snapshot[scope].items():
            total += 1
            reference = f"{LABELS[scope]}　{name}"
            try:
                if scope == "repo" and location_error:
                    raise ValueError(location_error)
                actual = file_digest(directory, name)
            except (ValueError, OSError) as exc:
                rows.append(f"未能核对　{reference}。{exc}")
            else:
                if actual == expected:
                    passed += 1
                    rows.append(f"指纹相符　{reference}")
                else:
                    rows.append(f"内容已变化　{reference}")
    rows.append(f"与交接时的内容一致　{passed}/{total}。")
    if passed < total:
        rows.append("请核对变化与本次任务的关系，再采用交接中的结论或执行原计划。")
    return "\n".join(rows), 0 if passed == total else 3


def verify_latest(root, project):
    note, issue, _ = project_document(project, "HANDOFF.md")
    if issue:
        raise ValueError(issue)
    checkpoint = latest_handoff(note)
    location, location_error = None, None
    if any(line.startswith(REPO_EVIDENCE) for line in checkpoint.prose()):
        try:
            location = read_locations(root).get(project.name)
        except (ValueError, OSError) as exc:
            location_error = str(exc)
    return verify_handoff(project, location, checkpoint, location_error)
