"""Generate and verify the synthetic E3 task set (#7). No model is called here.

The generator is deterministic for a given --seed.  Tasks cover short answers,
Chinese instructions, structured JSON output and long-input boundary cases.
Predictions are supplied separately as JSONL: {"id": "...", "output": "..."}.
"""

import argparse
import json
import random
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

CATEGORIES = ("short_answer", "chinese", "structured", "boundary")
DEFAULT_SEED = 20261228

_CITIES = ("杭州", "成都", "苏州", "青岛", "厦门", "长沙", "昆明", "宁波")
_WORDS = ("alpha", "bravo", "cobalt", "delta", "ember", "frost", "gamma", "harbor")
_TASKS = ("整理日志", "核对清单", "生成摘要", "标注样本", "压缩报告")
_FILLER = (
    "夜间的机房只保留必要的照明，值班人员按既定顺序检查每组柜体的指示灯。",
    "培训材料强调，任何配置调整都应先在隔离环境登记，再按步骤复核。",
    "巡检记录写道，走廊尽头的备用电源保持待机，环境温度处于正常范围。",
    "示例段落不包含真实门店信息，所有编号、时间与名称均为合成内容。",
    "阅读长文本时可以先定位关键词，再核对它前后相邻的少量字符。",
)


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"\s+", "", text)
    return text.strip("。.!！;；")


def _gen_short(rng: random.Random, index: int) -> dict[str, Any]:
    if index % 3 == 0:
        a, b, c = rng.randint(2, 20), rng.randint(2, 20), rng.randint(2, 9)
        answer = (a + b) * c
        prompt = f"计算 ({a} + {b}) × {c} 的结果，只输出一个整数。"
    elif index % 3 == 1:
        a, b = rng.randint(30, 200), rng.randint(2, 29)
        answer = a - b
        prompt = f"计算 {a} − {b} 的结果，只输出一个整数。"
    else:
        a, b = rng.randint(11, 99), rng.randint(3, 12)
        answer = a * b
        prompt = f"计算 {a} × {b} 的结果，只输出一个整数。"
    return {"category": "short_answer", "prompt": prompt, "expected": str(answer),
            "check": {"type": "exact"}}


def _gen_chinese(rng: random.Random, index: int) -> dict[str, Any]:
    if index % 2 == 0:
        numbers = rng.sample(range(10, 300), k=rng.randint(5, 8))
        expected = ",".join(str(n) for n in sorted(numbers, reverse=True))
        prompt = ("将下列整数按从大到小的顺序排列，用英文逗号分隔，不要输出其他内容："
                  + ", ".join(str(n) for n in numbers))
        return {"category": "chinese", "prompt": prompt, "expected": expected, "check": {"type": "exact"}}
    pool = ("今天", "的", "值班", "的", "记录", "的", "很", "清楚", "的", "设备", "稳定", "的")
    sentence = "".join(rng.choices(pool, k=rng.randint(9, 16))) + "。"
    expected = str(sentence.count("的"))
    prompt = f"统计下面这句话中汉字“的”出现的次数，只输出一个整数。\n{sentence}"
    return {"category": "chinese", "prompt": prompt, "expected": expected, "check": {"type": "exact"}}


def _gen_structured(rng: random.Random, index: int) -> dict[str, Any]:
    kind = index % 3
    if kind == 0:
        expected = {"city": rng.choice(_CITIES), "days": rng.randint(1, 30),
                    "items": rng.sample(_WORDS, 2)}
        prompt = ("只输出一个 JSON 对象，不要输出其他文字。"
                  f'字段 "city" 为字符串 "{expected["city"]}"，'
                  f'字段 "days" 为整数 {expected["days"]}，'
                  f'字段 "items" 为数组 ["{expected["items"][0]}", "{expected["items"][1]}"]。')
    elif kind == 1:
        expected = {"task": rng.choice(_TASKS), "priority": rng.randint(1, 5),
                    "enabled": rng.choice([True, False])}
        prompt = ("只输出一个 JSON 对象，不要输出其他文字。"
                  f'字段 "task" 为字符串 "{expected["task"]}"，'
                  f'字段 "priority" 为整数 {expected["priority"]}，'
                  f'字段 "enabled" 为布尔值 {"true" if expected["enabled"] else "false"}。')
    else:
        expected = {"ok": rng.choice([True, False]), "count": rng.randint(1, 20),
                    "tags": rng.sample(_WORDS, 3)}
        prompt = ("只输出一个 JSON 对象，不要输出其他文字。"
                  f'字段 "ok" 为布尔值 {"true" if expected["ok"] else "false"}，'
                  f'字段 "count" 为整数 {expected["count"]}，'
                  f'字段 "tags" 为数组 ["{expected["tags"][0]}", "{expected["tags"][1]}", "{expected["tags"][2]}"]。')
    return {"category": "structured", "prompt": prompt, "expected": expected,
            "check": {"type": "json_fields", "fields": sorted(expected)}}


def _gen_boundary(rng: random.Random, index: int) -> dict[str, Any]:
    letters = "ABCDEFGHJKLMNPQRSTUVWXYZ"
    def pair() -> str:
        return rng.choice(letters) + rng.choice(letters)
    needle = f"{pair()}-{rng.randint(1000, 9999)}-{pair()}"
    paragraphs = [rng.choice(_FILLER) for _ in range(36)]
    position = rng.randint(8, 27)
    paragraphs[position] = f"登记编号：{needle}。这一段只用于核对边界长度。"
    text = "\n".join(paragraphs)
    prompt = ("阅读下面的文本，找到其中唯一出现的“登记编号”（格式为两个大写字母-四位数字-两个大写字母），"
              "只输出该编号，不要输出其他内容。\n\n" + text)
    return {"category": "boundary", "prompt": prompt, "expected": needle, "check": {"type": "exact"}}


_GENERATORS = {"short_answer": _gen_short, "chinese": _gen_chinese,
               "structured": _gen_structured, "boundary": _gen_boundary}


def generate(count: int = 100, seed: int = DEFAULT_SEED) -> list[dict[str, Any]]:
    if count < 1:
        raise ValueError("count must be >= 1")
    rng = random.Random(seed)
    tasks = []
    for i in range(count):
        category = CATEGORIES[i % len(CATEGORIES)]
        task = _GENERATORS[category](rng, i // len(CATEGORIES))
        task["id"] = f"e3-{i + 1:03d}"
        task["seed"] = seed
        tasks.append(task)
    return tasks


def _extract_json(output: str) -> Any:
    text = unicodedata.normalize("NFKC", output).strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.S)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object found")
    return json.loads(text[start:end + 1])


def _field_equal(expected: Any, actual: Any) -> bool:
    if isinstance(expected, bool):
        return isinstance(actual, bool) and actual == expected
    if isinstance(expected, (int, float)):
        return isinstance(actual, (int, float)) and not isinstance(actual, bool) and float(actual) == float(expected)
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(
            _field_equal(e, a) for e, a in zip(expected, actual))
    if isinstance(expected, str):
        return isinstance(actual, str) and actual.strip() == expected
    return actual == expected


def verify(task: dict[str, Any], output: str) -> bool:
    if not isinstance(output, str) or not output.strip():
        return False
    check = task["check"]
    kind = check["type"]
    if kind == "exact":
        return _norm(output) == _norm(str(task["expected"]))
    if kind == "contains":
        return _norm(str(task["expected"])) in _norm(output)
    if kind == "json_fields":
        try:
            parsed = _extract_json(output)
        except (ValueError, json.JSONDecodeError):
            return False
        if not isinstance(parsed, dict):
            return False
        fields = check.get("fields", list(task["expected"].keys()))
        return all(field in parsed and _field_equal(task["expected"][field], parsed[field]) for field in fields)
    raise ValueError(f"unknown check type {kind!r}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="Write generated tasks as JSONL")
    parser.add_argument("--count", type=int, default=100)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--tasks", type=Path, help="Existing task JSONL for --verify")
    parser.add_argument("--verify", type=Path, help="Predictions JSONL {id, output} to score")
    parser.add_argument("--json-out", type=Path, help="Write verification summary JSON")
    args = parser.parse_args()

    if args.verify is None and args.out is None:
        parser.error("give --out to generate tasks, or --verify to score predictions")

    if args.out is not None:
        if args.verify is not None and args.tasks is None:
            parser.error("--verify with --out needs --tasks pointing at the task file being scored")
        tasks = generate(args.count, args.seed)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text("".join(json.dumps(t, ensure_ascii=False) + "\n" for t in tasks),
                            encoding="utf-8", newline="\n")
        counts = Counter(t["category"] for t in tasks)
        print(f"Wrote {len(tasks)} tasks to {args.out} (seed={args.seed}): "
              + ", ".join(f"{k}={counts[k]}" for k in CATEGORIES))

    if args.verify is not None:
        task_path = args.tasks or args.out
        task_list = [json.loads(line) for line in task_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        by_id = {t["id"]: t for t in task_list}
        predictions: dict[str, str] = {}
        unreadable = 0
        for line in args.verify.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                predictions[str(row["id"])] = row["output"]
            except (json.JSONDecodeError, KeyError, TypeError):
                unreadable += 1
        passed, failed_ids, missing = 0, [], 0
        cat_total, cat_pass = Counter(), Counter()
        for task in task_list:
            cat_total[task["category"]] += 1
            if task["id"] not in predictions:
                missing += 1
                if len(failed_ids) < 20:
                    failed_ids.append(task["id"])
                continue
            if verify(task, predictions[task["id"]]):
                passed += 1
                cat_pass[task["category"]] += 1
            elif len(failed_ids) < 20:
                failed_ids.append(task["id"])
        summary = {
            "tasks": len(task_list), "predictions": len(predictions), "unreadable_lines": unreadable,
            "passed": passed, "missing": missing,
            "pass_rate": passed / len(task_list) if task_list else 0.0,
            "per_category": {c: {"total": cat_total[c], "passed": cat_pass[c]} for c in CATEGORIES if cat_total[c]},
            "first_failed_ids": failed_ids,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        if args.json_out:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            args.json_out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
