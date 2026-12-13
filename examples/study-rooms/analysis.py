"""Publish a capacity-weighted study-room report using only the Python standard library."""
import argparse
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
import hashlib
from itertools import product
import json
import os
from pathlib import Path
import re
import sys


PROJECT = Path(__file__).resolve().parent
MATERIALS = PROJECT / "materials"
DEFAULT_INPUT = MATERIALS / "observations.json"
PROTOCOL = MATERIALS / "sample-protocol.md"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def as_json(value):
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def file_data(path, purpose):
    if not path.is_file():
        raise ValueError(f"缺少{purpose}：{path}。请从项目 materials 恢复资料，或用 --input 指定完整观测表。")
    return path.read_bytes()


def nonempty_list(obj, key):
    values = obj.get(key)
    if not isinstance(values, list) or not values:
        raise ValueError(f"{key} 应为非空列表，请对照 materials/observations.json 补齐。")
    return values


def validate(data):
    if not isinstance(data, dict) or not isinstance(data.get("dataset"), str) or not data["dataset"].strip():
        raise ValueError("请填写资料集名称 dataset。")
    dates = nonempty_list(data, "dates")
    slots = nonempty_list(data, "slots")
    room_list = nonempty_list(data, "rooms")
    rows = nonempty_list(data, "observations")
    for dim, values, pattern in (("dates", dates, r"\d{4}-\d{2}-\d{2}"), ("slots", slots, r"(?:[01]\d|2[0-3]):[0-5]\d")):
        if any(not isinstance(s, str) or not re.fullmatch(pattern, s) for s in values):
            raise ValueError(f"{dim} 有无法识别的值，请使用 YYYY-MM-DD 日期、HH:MM 时间。")
        if len(values) != len(set(values)):
            raise ValueError(f"{dim} 含重复项，请核对采样计划。")
    for day in dates:
        try:
            date.fromisoformat(day)
        except ValueError:
            raise ValueError(f"日期 {day} 不存在，请核对采样计划。") from None
    rooms = {}
    for row in room_list:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"].strip():
            raise ValueError("房间列表缺少有效 id。")
        if row["id"] in rooms:
            raise ValueError(f"房间 id 重复：{row['id']}。")
        if not isinstance(row.get("label"), str) or not row["label"].strip():
            raise ValueError(f"请填写房间 {row['id']} 的显示名 label。")
        if type(row.get("capacity")) is not int or row["capacity"] <= 0:
            raise ValueError(f"房间 {row['id']} 的设计容量 capacity 应为正整数。")
        rooms[row["id"]] = row

    expected = set(product(dates, rooms, slots))
    seen = Counter()
    for i, obs in enumerate(rows, start=1):
        if not isinstance(obs, dict) or any(not isinstance(obs.get(k), str) for k in ("date", "room", "slot")):
            raise ValueError(f"第 {i} 条观测缺少日期、房间或时段。")
        key = (obs["date"], obs["room"], obs["slot"])
        if key not in expected:
            raise ValueError(f"第 {i} 条 {key} 超出采样计划，请核对日期、房间和时段。")
        seen[key] += 1
        if seen[key] > 1:
            raise ValueError(f"重复观测 {key}，请核对原始记录，保证每个组合只有一次。")
        available, occupied = obs.get("available"), obs.get("occupied")
        if type(available) is not int or type(occupied) is not int:
            raise ValueError(f"{key} 的 available 和 occupied 必须是整数。")
        if not 0 <= occupied <= available <= rooms[key[1]]["capacity"]:
            raise ValueError(f"{key} 座位数越界，请核对 0 ≤ occupied ≤ available ≤ 设计容量。")
    missing = sorted(expected.difference(seen))
    if missing:
        raise ValueError(f"缺少 {len(missing)} 个观测组合，例如 {missing[0]}。请补原始记录后复跑。")
    return rooms


def percent(occupied, available):
    if available == 0:
        return None
    # Round the exact rational rate half-up to one decimal percentage point.
    tenths = (2 * occupied * 1000 + available) // (2 * available)
    return f"{tenths // 10}.{tenths % 10}%"


def summarize(rows):
    occupied = sum(o["occupied"] for o in rows)
    available = sum(o["available"] for o in rows)
    return {"observations": len(rows), "occupied": occupied, "available": available,
            "occupancy": percent(occupied, available)}


def analyze(data, rooms):
    rows = data["observations"]
    return {
        "dataset": data["dataset"],
        "dates": sorted(data["dates"]),
        "total": summarize(rows),
        "rooms": [{"room": rid, "label": room["label"], **summarize([o for o in rows if o["room"] == rid])}
                  for rid, room in rooms.items()],
        "slots": [{"slot": slot, **summarize([o for o in rows if o["slot"] == slot])} for slot in sorted(data["slots"])],
        "room_slots": [{"room": rid, "slot": slot,
                        **summarize([o for o in rows if o["room"] == rid and o["slot"] == slot])}
                       for rid, slot in product(rooms, sorted(data["slots"]))],
    }


def table(label, rows, name):
    result = [f"| {label} | 快照数 | 已占座次 | 可用座次 | 占用率 |", "| --- | ---: | ---: | ---: | ---: |"]
    for row in rows:
        title = str(row[name]).replace("|", "\\|").replace("\n", " ")
        rate = row["occupancy"] or "无可用座位"
        result.append(f"| {title} | {row['observations']} | {row['occupied']} | {row['available']} | {rate} |")
    return "\n".join(result)


def leaders(rows, key):
    eligible = [(Fraction(row["occupied"], row["available"]), row) for row in rows if row["available"]]
    if not eligible:
        return "本组无可用座位，无法进行排序"
    maximum = max(ratio for ratio, _ in eligible)
    winners = [r for ratio, r in eligible if ratio == maximum]
    names = "、".join(str(r[key]) for r in winners)
    return f"{names}（{winners[0]['occupancy']}）"


def make_report(metrics):
    total = metrics["total"]
    rooms, slots, pairs = metrics["rooms"], metrics["slots"], metrics["room_slots"]
    labels = {r["room"]: r["label"] for r in rooms}
    cross = [{**r, "name": f"{labels[r['room']]} · {r['slot']}"} for r in pairs]
    dates = metrics["dates"]
    rate = total["occupancy"] or "无可用座位"
    return f"""# 自习室座位占用分析

{metrics['dataset']}，观测期 {dates[0]} 至 {dates[-1]}。在 {len(dates)} 天、{len(rooms)} 个房间和 {len(slots)} 个时段共取得 {total['observations']} 次快照。

全部快照累计可用 {total['available']} 座次、已占 {total['occupied']} 座次，容量加权占用率为 **{rate}**。按房间汇总，最高为 {leaders(rooms, 'label')}。按时段汇总，最高为 {leaders(slots, 'slot')}。房间与时段的最高组合为 {leaders(cross, 'name')}。

## 房间

{table('房间', rooms, 'label')}

## 时段

{table('北京时间', slots, 'slot')}

## 房间与时段

{table('房间 · 时段', cross, 'name')}

## 口径与证据

每组将已占座位数相加，再除以该组实际可用座位数之和，显示到百分比小数点后一位。排序按未四舍五入的分数进行。临时停用的座位从该次分母扣除。一个座位在不同快照中可以多次计入。

本报告描述合成样本的观察瞬间。要判断真实的高峰是否持续，需要依同一协议采集更多日期及周末的观测。`metrics.json` 保存表中每一组的原始整数，`receipt.json` 登记观测表、采样说明、计算程序和成果的 SHA-256。
"""


def record(path, payload):
    try:
        name = path.relative_to(PROJECT).as_posix()
    except ValueError:
        name = str(path)
    return {"path": name, "sha256": sha(payload)}


def run(input_path, destination):
    # This script also runs standalone in a newly initialized example project.
    destination = Path(os.path.abspath(destination))
    parent = destination.parent
    if parent not in (PROJECT / "deliverables", PROJECT / "runs") or destination.resolve() != destination:
        raise ValueError("输出必须是本项目 deliverables 或 runs 下面的新同级目录，如 deliverables/v3。")
    raw = file_data(input_path, "观测表")
    protocol = file_data(PROTOCOL, "采样说明")
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"观测表不是有效的 UTF-8 JSON，请修正后复跑。{exc}") from exc
    rooms = validate(data)
    metrics = analyze(data, rooms)
    outputs = {"report.md": make_report(metrics).encode("utf-8"), "metrics.json": as_json(metrics)}
    receipt = {
        "schema": 1,
        "created_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "inputs": [record(input_path, raw), record(PROTOCOL, protocol)],
        "program": record(PROJECT / "analysis.py", Path(__file__).read_bytes()),
        "outputs": {name: sha(payload) for name, payload in outputs.items()},
        "method": "sum(occupied) / sum(available); percentage rounded half-up to one decimal",
        "checks": {"planned_combinations": len(data["dates"]) * len(rooms) * len(data["slots"]),
                   "observed_combinations": len(data["observations"]), "duplicate_combinations": 0, "invalid_counts": 0},
    }
    # Exclusive creation also protects a concurrent run. The receipt is the last
    # file written, so an interrupted publication can be identified and reviewed.
    parent.mkdir(exist_ok=True)
    try:
        destination.mkdir(exist_ok=False)
    except FileExistsError:
        raise ValueError(f"输出目录已存在：{destination}。现有内容保留，请指定新的 --output-dir。") from None
    for name, payload in {**outputs, "receipt.json": as_json(receipt)}.items():
        with (destination / name).open("xb") as stream:
            stream.write(payload)
    return destination


def main():
    parser = argparse.ArgumentParser(description="按房间和时段分析容量加权座位占用率。")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT, help="观测表，默认使用项目 materials 内的 JSON")
    parser.add_argument("--output-dir", type=Path, required=True, help="本项目 deliverables 或 runs 下的新同级目录")
    args = parser.parse_args()
    try:
        output = run(args.input.resolve(), args.output_dir)
    except (ValueError, OSError) as exc:
        print(f"分析未完成。{exc}", file=sys.stderr)
        return 2
    print(f"已写入 {output / 'report.md'}")
    return 0


if __name__ == "__main__":
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            if not stream.isatty():
                stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
