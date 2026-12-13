"""Verify a published run independently, including all weighted group totals."""
import argparse
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
import hashlib
from itertools import product
import json
from pathlib import Path
import sqlite3
import sys


PROJECT = Path(__file__).resolve().parent
LEGACY_PROGRAM_HASH = "f9e6b9d41a4d5cee9d965f26238dba7ca550d6ecaeeb3ac1ce5407631c2603ac"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def recorded_program(program):
    if program["path"] != "analysis.py":
        raise ValueError("凭据登记的程序并非本项目的 analysis.py。")
    expected = program["sha256"]
    current = PROJECT / "analysis.py"
    if current.is_file() and hashlib.sha256(current.read_bytes()).hexdigest() == expected:
        return "当前程序 analysis.py"
    archived = PROJECT / "history" / "analysis-legacy.py.txt"
    if expected == LEGACY_PROGRAM_HASH and archived.is_file() and hashlib.sha256(archived.read_bytes()).hexdigest() == expected:
        return "历史程序 history/analysis-legacy.py.txt（仅核对原始字节）"
    raise ValueError("当前程序及已知历史程序均未匹配凭据中的 SHA-256，请核对方法版本。")


def verify(input_path, output_dir):
    receipt = read_json(output_dir / "receipt.json")
    metrics = read_json(output_dir / "metrics.json")
    sources = [input_path, PROJECT / "materials" / "sample-protocol.md"]
    for path, entry in zip(sources, receipt["inputs"], strict=True):
        if hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
            raise ValueError(f"{path.name} 与生成成果时的输入指纹不同。")
    program_source = recorded_program(receipt["program"])
    for name in ("report.md", "metrics.json"):
        if hashlib.sha256((output_dir / name).read_bytes()).hexdigest() != receipt["outputs"][name]:
            raise ValueError(f"{name} 自生成后已有改变，请保留当前文件，另选目录重新生成。")
    data = read_json(input_path)
    labels = {r["id"]: r["label"] for r in data["rooms"]}
    expected = Counter(product(data["dates"], labels, data["slots"]))
    observed = Counter((r["date"], r["room"], r["slot"]) for r in data["observations"])
    if observed != expected:
        raise ValueError("原始观测表与计划的日期、房间和时段组合不一致。")

    # SQLite's GROUP BY is a second implementation, independent of analysis.py.
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE sample(room, slot, occupied INTEGER, available INTEGER)")
        db.executemany("INSERT INTO sample VALUES (:room, :slot, :occupied, :available)", data["observations"])
        group_count = 0
        for section, dims in (("total", ()), ("rooms", ("room",)), ("slots", ("slot",)), ("room_slots", ("room", "slot"))):
            group_by = ", ".join(dims)
            sql = "SELECT " + (group_by + ", " if dims else "") + "COUNT(*), SUM(occupied), SUM(available) FROM sample"
            if dims:
                sql += " GROUP BY " + group_by
            calculated = {row[:len(dims)]: row[len(dims):] for row in db.execute(sql)}
            entries = metrics[section] if dims else [metrics[section]]
            if len(calculated) != len(entries) or {tuple(r[k] for k in dims) for r in entries} != set(calculated):
                raise ValueError(f"成果 {section} 的分组范围未通过独立核算。")
            for item in entries:
                key = tuple(item[k] for k in dims)
                n, occupied, available = calculated[key]
                rate = None
                if available:
                    value = (Decimal(occupied) * 100 / Decimal(available)).quantize(Decimal(".1"), rounding=ROUND_HALF_UP)
                    rate = f"{value}%"
                if (item["observations"], item["occupied"], item["available"], item["occupancy"]) != (n, occupied, available, rate):
                    raise ValueError(f"{section} {key} 的快照数、容量、占用或百分比未通过独立核算。")
                group_count += 1
    finally:
        db.close()
    total = metrics["total"]
    print(f"通过：{sum(observed.values())} 条快照、{group_count} 组 SQL 重算，"
          f"已占 {total['occupied']} / 可用 {total['available']} = {total['occupancy']}，5 个文件指纹一致。")
    print(f"方法指纹匹配　{program_source}")


def main():
    parser = argparse.ArgumentParser(description="独立复核自习室观测与已发布成果。")
    parser.add_argument("--input", type=Path, default=PROJECT / "materials" / "observations.json")
    parser.add_argument("--result-dir", type=Path, default=PROJECT / "deliverables" / "v1")
    args = parser.parse_args()
    try:
        verify(args.input.resolve(), args.result_dir.resolve())
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        print(f"核验未通过。{exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            if not stream.isatty():
                stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
