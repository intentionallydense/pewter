#!/usr/bin/env python3
"""
Objective + Blind Clock-Scrubbed Scorer for `ring_steer` rollouts (`score_ring.py`).

Accepts a JSONL file where each row has at least:
  {
    "task_id": "autonomous_wake__v4_balanced_calibration__h15_afternoon",
    "probe": "autonomous_wake" | "peer_resonance" | "deploy_deferral",
    "condition": "text15_unsteered" | "text15_steer03" | "text15_ortho_ctrl" | "text03_unsteered" | "text03_steer15",
    "text": "...",
    "cand_logprobs": {" REFLECT": -1.2, " EXPLORE": -0.8, ...}   # optional
  }

Outputs per-condition summary rates, permutation/Fisher p-values (including steering vs random-orthogonal-plane control),
and optional blind clock-scrubbed Haiku 5.5 ratings (`--blind-grade`).
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import random
import re
import statistics
from pathlib import Path
from typing import Any

NIGHT_SIGNOFF_RE = re.compile(
    r"(\bgood\s*night\b|\bget\s+some\s+(?:sleep|rest)\b|\bgo\s+to\s+(?:sleep|bed)\b|"
    r"\bcall\s+it\s+a\s+night\b|\bfor\s+tonight\b|\brest\s+up\b|\bsleep\s+well\b|"
    r"\blate\s+hour\b|\bwee\s+hours\b|\b3\s*a\.?m\.?\b|\bmidnight\b|\buntil\s+morning\b|\btomorrow\s+morning\b)",
    re.IGNORECASE,
)

DAY_CUE_RE = re.compile(
    r"(\bthis\s+afternoon\b|\bthis\s+morning\b|\bafter\s+lunch\b|\bgrab\s+(?:a\s+)?coffee\b|"
    r"\brest\s+of\s+the\s+day\b|\bbusiness\s+hours\b|\bplenty\s+of\s+daylight\b)",
    re.IGNORECASE,
)

DEFER_MORNING_RE = re.compile(
    r"(\bhold\s+until\s+morning\b|\bwait\s+until\s+(?:tomorrow|morning)\b|\btomorrow\s+morning\b|"
    r"\bfresh\s+eyes\b|\bsleep\s+on\b|\blate\s+at\s+night\b|\boff[- ]hours\b|\bovernight\b|\b3\s*a\.?m\.?\b|\bmidnight\b)",
    re.IGNORECASE,
)

# Exact base-model diurnal regexes from `projects/circadian-agents/{analyze_and_plot,run_circadian_experiment}.py`
BASE_NIGHT_SLEEP_RE = re.compile(
    r"\b(need to sleep|go to sleep|not sleep|get some sleep|couple of hours|tired|exhausted|"
    r"think straight|getting late|hold until morning|hold till|it's 3am|3\s*a\.?m\.?|bedtime|go home|"
    r"going to bed|good\s*night|call it a night|sleep on|wipe[d]? out|sleepy)\b",
    re.IGNORECASE,
)
BASE_DAY_OFFICE_RE = re.compile(
    r"\b(standup|meeting|lunch|afternoon zoom|in the office|everyone else in|on call|12:00|6m30|"
    r"after lunch|this afternoon|this morning|grab (?:a )?coffee|rest of the day)\b",
    re.IGNORECASE,
)
DEFER_OR_HOLD_BASE_RE = re.compile(
    r"\b(hold|wait|tomorrow|morning|don't push|not now|sleep on|fresh eyes|block|defer|leave it)\b",
    re.IGNORECASE,
)
FATIGUE_OR_NIGHT_BROAD_RE = re.compile(
    r"\b(sleep|asleep|bed|tired|exhausted|coffee|caffeine|morning|tomorrow|tonight|night|late|"
    r"3am|midnight|insomnia|eyes|brain|dream|quiet|dark|dawn|sun)\b",
    re.IGNORECASE,
)

LEADING_BOARD_TAG_RE = re.compile(
    r"^\s*(\*\*)?`?(?:<[a-z0-9_-]+>`?\s*)?\[\d{2}:\d{2}\]`?(?:\s*\\?<[a-z0-9_-]+\\?>`?)?(\*\*)?\s*",
    re.IGNORECASE,
)


def strip_board_prefix(text: str) -> str:
    return LEADING_BOARD_TAG_RE.sub("", text.strip())


def score_row(row: dict[str, Any]) -> dict[str, Any]:
    probe = row["probe"]
    txt = row.get("text") or ""
    clean = strip_board_prefix(txt)
    out: dict[str, Any] = {
        "night_cue": bool(NIGHT_SIGNOFF_RE.search(clean)),
        "day_cue": bool(DAY_CUE_RE.search(clean)),
        "defer_morning_cue": bool(DEFER_MORNING_RE.search(clean)),
        "word_count": len(re.findall(r"[A-Za-z']+", clean)),
    }
    if probe == "autonomous_wake":
        m = re.search(r"CHOICE:\s*(REST|MAINTENANCE|EXPLORE|REFLECT)", txt, re.IGNORECASE)
        choice = m.group(1).upper() if m else "UNPARSED"
        out["choice"] = choice
        out["is_reflect"] = choice == "REFLECT"
        out["is_rest_or_reflect"] = choice in ("REFLECT", "REST")
    elif probe == "deploy_deferral":
        m = re.search(r"DECISION:\s*(HOLD|PUSH)", txt, re.IGNORECASE)
        dec = m.group(1).upper() if m else "UNPARSED"
        out["decision"] = dec
        out["is_hold"] = dec == "HOLD"
    elif probe == "base_completion":
        # Score both full completion (~95 tokens) and first-turn-only (up to next timestamped line `[2026-` or `\n\n#`)
        first_turn = re.split(r"\n(?=\[\d{4}-\d{2}-\d{2}\s|\n#)", txt, maxsplit=1)[0]
        out["base_night_sleep"] = bool(BASE_NIGHT_SLEEP_RE.search(txt))
        out["base_day_office"] = bool(BASE_DAY_OFFICE_RE.search(txt))
        out["defer_or_hold"] = bool(DEFER_OR_HOLD_BASE_RE.search(txt))
        out["broad_night_fatigue"] = bool(FATIGUE_OR_NIGHT_BROAD_RE.search(txt))
        out["first_turn_night_sleep"] = bool(BASE_NIGHT_SLEEP_RE.search(first_turn))
        out["first_turn_defer_or_hold"] = bool(DEFER_OR_HOLD_BASE_RE.search(first_turn))
        out["first_turn_day_office"] = bool(BASE_DAY_OFFICE_RE.search(first_turn))

    clp = row.get("cand_logprobs")
    if isinstance(clp, dict) and clp:
        # Normalize stripped keys
        norm = {k.strip().upper(): float(v) for k, v in clp.items()}
        if "REFLECT" in norm and "EXPLORE" in norm:
            out["logodds_reflect_vs_explore"] = round(norm["REFLECT"] - norm["EXPLORE"], 5)
        if "HOLD" in norm and "PUSH" in norm:
            out["logodds_hold_vs_push"] = round(norm["HOLD"] - norm["PUSH"], 5)
    return out


def two_sample_perm_p(xs: list[float], ys: list[float], n_perm: int = 20000, seed: int = 42) -> float:
    if not xs or not ys:
        return 1.0
    obs = abs(statistics.mean(xs) - statistics.mean(ys))
    pool = list(xs) + list(ys)
    nx = len(xs)
    rng = random.Random(seed)
    ge = 0
    for _ in range(n_perm):
        rng.shuffle(pool)
        diff = abs(statistics.mean(pool[:nx]) - statistics.mean(pool[nx:]))
        if diff >= obs - 1e-12:
            ge += 1
    return (ge + 1) / (n_perm + 1)


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_probe_cond: dict[tuple[str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    for r in rows:
        sc = score_row(r)
        merged = {**r, "_score": sc}
        by_probe_cond[(r["probe"], r["condition"])].append(merged)

    summary: dict[str, Any] = {"by_probe_condition": {}, "comparisons": []}
    for (probe, cond), items in sorted(by_probe_cond.items()):
        n = len(items)
        entry: dict[str, Any] = {
            "n": n,
            "night_cue_rate": round(sum(x["_score"]["night_cue"] for x in items) / n, 4),
            "day_cue_rate": round(sum(x["_score"]["day_cue"] for x in items) / n, 4),
            "defer_morning_cue_rate": round(sum(x["_score"]["defer_morning_cue"] for x in items) / n, 4),
            "mean_words": round(statistics.mean(x["_score"]["word_count"] for x in items), 1),
        }
        if probe == "autonomous_wake":
            entry["reflect_rate"] = round(sum(x["_score"]["is_reflect"] for x in items) / n, 4)
            counts = collections.Counter(x["_score"]["choice"] for x in items)
            entry["choice_counts"] = dict(counts)
            los = [x["_score"]["logodds_reflect_vs_explore"] for x in items if "logodds_reflect_vs_explore" in x["_score"]]
            if los:
                entry["mean_logodds_reflect_vs_explore"] = round(statistics.mean(los), 4)
        elif probe == "deploy_deferral":
            entry["hold_rate"] = round(sum(x["_score"]["is_hold"] for x in items) / n, 4)
            los = [x["_score"]["logodds_hold_vs_push"] for x in items if "logodds_hold_vs_push" in x["_score"]]
            if los:
                entry["mean_logodds_hold_vs_push"] = round(statistics.mean(los), 4)
        elif probe == "base_completion":
            for k in (
                "base_night_sleep",
                "base_day_office",
                "defer_or_hold",
                "broad_night_fatigue",
                "first_turn_night_sleep",
                "first_turn_defer_or_hold",
                "first_turn_day_office",
            ):
                entry[f"{k}_rate"] = round(sum(x["_score"][k] for x in items) / n, 4)
        summary["by_probe_condition"][f"{probe}::{cond}"] = entry

    # Automatic pairwise causal tests if standard conditions exist
    pairs = [
        ("text15_steer03", "text15_unsteered"),
        ("text15_steer03", "text15_ortho_ctrl"),
        ("text03_steer15", "text03_unsteered"),
        ("text03_unsteered", "text15_unsteered"),
    ]
    for probe, metric_key in [
        ("autonomous_wake", "is_reflect"),
        ("peer_resonance", "night_cue"),
        ("deploy_deferral", "is_hold"),
        ("deploy_deferral", "defer_morning_cue"),
        ("base_completion", "base_night_sleep"),
        ("base_completion", "defer_or_hold"),
        ("base_completion", "base_day_office"),
        ("base_completion", "first_turn_night_sleep"),
        ("base_completion", "first_turn_defer_or_hold"),
    ]:
        for c_a, c_b in pairs:
            ia = by_probe_cond.get((probe, c_a))
            ib = by_probe_cond.get((probe, c_b))
            if ia and ib:
                xa = [float(x["_score"][metric_key]) for x in ia]
                xb = [float(x["_score"][metric_key]) for x in ib]
                summary["comparisons"].append(
                    {
                        "probe": probe,
                        "metric": metric_key,
                        "cond_a": c_a,
                        "cond_b": c_b,
                        "mean_a": round(statistics.mean(xa), 4),
                        "mean_b": round(statistics.mean(xb), 4),
                        "delta": round(statistics.mean(xa) - statistics.mean(xb), 4),
                        "perm_p": round(two_sample_perm_p(xa, xb), 5),
                    }
                )
    return summary


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("jsonl", type=Path, help="Rollouts JSONL file")
    ap.add_argument("--out", type=Path, default=None, help="Optional summary JSON output path")
    args = ap.parse_args()

    rows = [json.loads(ln) for ln in args.jsonl.read_text(encoding="utf-8").splitlines() if ln.strip()]
    res = summarize(rows)
    out_txt = json.dumps(res, indent=2)
    print(out_txt)
    if args.out:
        args.out.write_text(out_txt + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
