"""종료 이벤트 미반영 진단 (E5b에서 발견: threadloop x 동시 4개에서 exec_end_ns=0, user_task_peak 과대).

측정기를 켠 상태(재시작 없음)로 같은 조건을 반복 실행하면서
  1) 실행마다 exec_end_ns 누락 여부와 user_task_peak
  2) 라운드마다 BPF 프로그램의 recursion_misses 증가량(bpftool이 있을 때)
을 기록한다. recursion_misses가 늘어난 라운드에서만 누락이 생기면,
같은 CPU에서 BPF 프로그램이 겹쳐 실행되며 이벤트가 건너뛰어졌다는 가설을 지지한다.

사용법 (ebpf-lab 폴더, root):
    .venv/bin/python lab/diag_exit.py --rounds 30 --concurrency 4
    .venv/bin/python lab/diag_exit.py --rounds 30 --concurrency 1   # 대조군
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import docker

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import RunConfig, run_once  # noqa: E402
from tracker_client import TrackerClient  # noqa: E402

RESULTS = Path(__file__).resolve().parent.parent / "results"


def recursion_misses() -> dict[int, int] | None:
    """handle_sched_* 프로그램별 recursion_misses. bpftool이 없으면 None."""
    if not shutil.which("bpftool"):
        return None
    out = subprocess.run(["bpftool", "-j", "prog", "show"], capture_output=True, text=True)
    if out.returncode != 0:
        return None
    progs = json.loads(out.stdout or "[]")
    return {p["id"]: int(p.get("recursion_misses", 0))
            for p in progs if str(p.get("name", "")).startswith("handle_sched")}


def total(m: dict[int, int] | None) -> int | None:
    return None if m is None else sum(m.values())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=30)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--workload", default="threadloop")
    ap.add_argument("--args", default="5000")
    a = ap.parse_args()

    TrackerClient().health()  # 측정기가 켜져 있어야 한다
    cfg = RunConfig(a.workload, a.args.split(), use_tracker=True)
    rows = []
    before_all = recursion_misses()
    if before_all is None:
        print("bpftool을 찾지 못해 recursion_misses는 기록하지 않습니다.")

    for rnd in range(a.rounds):
        before = total(recursion_misses())

        def go(_):
            client = docker.from_env()
            try:
                return run_once(cfg, client)
            except Exception as exc:
                return {"harness_error": repr(exc)}
            finally:
                client.close()

        with ThreadPoolExecutor(max_workers=a.concurrency) as pool:
            batch = list(pool.map(go, range(a.concurrency)))
        after = total(recursion_misses())
        delta = None if before is None or after is None else after - before
        for slot, r in enumerate(batch):
            missing = str(r.get("exec_end_ns", "")) in ("", "0", "None")
            rows.append({"round": rnd, "slot": slot, "concurrency": a.concurrency,
                         "workload": a.workload, "end_missing": missing,
                         "recursion_miss_delta": delta, **r})
        bad = sum(1 for r in rows[-a.concurrency:] if r["end_missing"])
        print(f"\r라운드 {rnd + 1}/{a.rounds}  이번 누락 {bad}  recursion_misses 증가 {delta}",
              end="", flush=True)

    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"diag_exit_c{a.concurrency}_{datetime.now():%Y%m%d_%H%M%S}.csv"
    keys = sorted({k for r in rows for k in r})
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)

    n = len(rows)
    miss = [r for r in rows if r["end_missing"]]
    print(f"\n\n저장: {path}")
    print(f"종료 누락: {len(miss)}/{n}")
    peaks: dict[str, int] = {}
    for r in rows:
        key = f'{r.get("user_task_peak")}({"누락" if r["end_missing"] else "정상"})'
        peaks[key] = peaks.get(key, 0) + 1
    print("user_task_peak 분포:", peaks)
    if before_all is not None:
        rounds_with_miss = {r["round"] for r in miss}
        rec_rounds = {r["round"] for r in rows if (r["recursion_miss_delta"] or 0) > 0}
        print(f"recursion_misses가 늘어난 라운드: {len(rec_rounds)}/{a.rounds}")
        print(f"누락이 생긴 라운드: {len(rounds_with_miss)}, "
              f"그중 recursion_misses도 늘어난 라운드: {len(rounds_with_miss & rec_rounds)}")
        print(f"전체 recursion_misses 증가: {total(recursion_misses()) - total(before_all)}")


if __name__ == "__main__":
    main()
