"""Receive one explicitly selected file, verify its bytes and register its project copy."""
from contextlib import ExitStack
import errno
import os
from pathlib import Path
import tempfile

from workspace_common import project_path, read_state, workspace_lock
from workspace_delivery import (
    commit_version, fingerprint, local_path, material_path, open_input, parts,
    pin_directories, project_root, state_of,
)
from workspace_sources import register_sources


def existing_matches(stack, pinned, project, relative, digest):
    destination = local_path(project, relative)
    if destination.is_file():
        existing = open_input(stack, pinned, project, relative)
        if fingerprint(existing) == digest:
            return
    raise ValueError(f"{relative} 已有同名文件或目录。现有内容已保留。"
                     "请用 --as 指定其他文件名，例如 2026-11-19/通知.md。")


def checked_snapshot(source, original, before, writer):
    digest = fingerprint(original, copy_to=writer)
    writer.flush()
    os.fsync(writer.fileno())
    if fingerprint(writer) != digest or state_of(source.stat()) != before:
        raise ValueError("文件在收件期间发生变化或复制核验失败，请保留原件并重试。")
    return digest


def discard_owned_scratch(path, identity):
    try:
        current = path.lstat()
    except FileNotFoundError:
        return
    if os.path.samestat(current, identity) and current.st_nlink == 1:
        path.unlink()


def checked_copy(stack, pinned, root, project, source, relative):
    parent = project_root(source.parent)
    original = open_input(stack, pinned, parent, source.name)
    before = state_of(os.fstat(original.fileno()))
    destination = local_path(project, relative)
    materials = local_path(project, "materials")
    if not materials.is_dir():
        raise ValueError("项目缺少 materials/ 目录，请先检查项目结构。")
    pin_directories(stack, pinned, root, materials)
    folder = materials
    for name in destination.parent.relative_to(materials).parts:
        folder = folder / name
        folder.mkdir(exist_ok=True)
        pin_directories(stack, pinned, root, folder)

    if destination.exists():
        digest = fingerprint(original)
        existing_matches(stack, pinned, project, relative, digest)
        if state_of(source.stat()) != before:
            raise ValueError("读取期间来源发生变化，请保存并关闭来源文件后重试。")
        return False, digest

    staging = local_path(root, ".local")
    if os.name == "nt":
        # Windows deletes this particular staging name on last handle close,
        # even on forced exit. Only a verified file acquires a destination name.
        with tempfile.NamedTemporaryFile(dir=staging, prefix="intake-", suffix=".part") as writer:
            digest = checked_snapshot(source, original, before, writer)
            try:
                os.link(writer.name, destination)
            except FileExistsError:
                existing_matches(stack, pinned, project, relative, digest)
                return False, digest
            except OSError as exc:
                unsupported = exc.errno in (errno.ENOTSUP, errno.EXDEV, errno.EACCES, errno.EPERM)
                if not unsupported and getattr(exc, "winerror", None) not in (1, 17, 50):
                    raise
            else:
                return True, digest

    # A filesystem without the Windows link-and-close operation still supports
    # no-overwrite publication. An abrupt exit may leave a private .local file.
    with tempfile.NamedTemporaryFile(dir=staging, prefix="intake-", suffix=".part",
                                     mode="w+b", delete=False) as writer:
        scratch = Path(writer.name)
        stack.callback(discard_owned_scratch, scratch, os.fstat(writer.fileno()))
        digest = checked_snapshot(source, original, before, writer)
        verified = state_of(os.fstat(writer.fileno()))
    if state_of(scratch.stat()) != verified:
        raise ValueError("已核验的暂存文件发生变化，请保留来源并重新收件。")
    try:
        commit_version(scratch, destination)
    except FileExistsError:
        existing_matches(stack, pinned, project, relative, digest)
        return False, digest
    return True, digest


def import_material(root: Path, project: Path, source: Path, as_name: str | None = None, *, confirm_target=None) -> dict:
    """Return the relative path, SHA-256 and whether the file/registration was new.

    The operation takes the workspace writer lock itself. The source is read
    directly from the selected path. --as is relative to this project's materials/.
    """
    root = project_root(root)
    project = project_root(project)
    if project != project_path(root, project.name):
        raise ValueError("收件目标须是当前工作区 projects/ 下的一个项目。")
    read_state(root, check_active=False)
    source = Path(os.path.abspath(source))
    name = source.name if as_name is None else as_name
    relative = material_path("materials/" + "/".join(parts(name)))

    with workspace_lock(root), ExitStack() as stack:
        if confirm_target is not None:
            confirm_target()
        copied, digest = checked_copy(stack, set(), root, project, source, relative)
        try:
            registry = register_sources(project, [relative], [])
        except (OSError, ValueError) as exc:
            raise ValueError(f"材料已保存在 {relative}，登记尚未完成。"
                             f"修复后可重试原命令，或用 doctor --unregistered {project.name} 查看可选的 register 命令。{exc}") from exc
    return {"path": relative, "sha256": digest, "copied": copied,
            "registered": bool(registry["added"]["inputs"])}
