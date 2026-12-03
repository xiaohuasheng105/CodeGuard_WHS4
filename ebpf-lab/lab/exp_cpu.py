"""E8: cgroup cpu.stat 기반 CPU 시간과 실행 시간(wall) 측정 방식 비교.

실행 1회에서 다음 값을 함께 기록한다 (harness.py의 cpu_stat=True).

  실행 시간 (wall, harness.py와 같음)
    wall_container_ms : 컨테이너 시작 요청 ~ 컨테이너 종료 확인
    wall_gate_ms      : 시작 파일 생성 ~ 컨테이너 종료 확인
    wall_ebpf_ms      : 사용자 프로그램 exec ~ 사용자 계보 마지막 Task 종료
    wall_self_ms      : 워크로드가 main 안에서 직접 잰 시간

  CPU 시간 (cgroup cpu.stat의 usage_usec, 사용자+커널 시간)
    cpu_container_ms  : 컨테이너 cgroup이 쓴 CPU 시간 전체 (lab-init이 자손 회수 후 읽은 값)
    cpu_gate_ms       : 위 값 - 시작 파일 생성 직전에 호스트가 읽은 값
                        (컨테이너 런타임 초기화와 대기 단계의 CPU 사용을 뺀 값)

실험 구성
  part=accuracy : 워크로드 성격에 따라 실행 시간과 CPU 시간이 어떻게 달라지는지 본다 (목표 100, 1000 ms)
    busy T                    단일 스레드 계산.  기대 wall = T,   기대 CPU = T
    sleeper T                 잠들기.            기대 wall = T,   기대 CPU = 0
    busythreads 2 T (CPU 1개) 스레드 2개 계산.   기대 wall = 2T,  기대 CPU = 2T
    busythreads 2 T (CPU 2개) 같은 프로그램.     기대 wall = T,   기대 CPU = 2T
  part=boundary : busy 900~1100 ms, 제한 1000 ms에서 wall 기준 판정과 CPU 기준 판정을 비교한다

사용법 (ebpf-lab 폴더에서)
  docker build -f container/Dockerfile -t codeguard-lab:dev .   # busythreads 추가 후 한 번 다시 빌드
  .venv/bin/python lab/exp_cpu.py smoke                         # 1회 실행해 값 확인
  .venv/bin/python lab/exp_cpu.py run --reps 3                  # 짧게 동작 확인
  .venv/bin/python lab/exp_cpu.py run --reps 30                 # 본 실험 (390회)
  .venv/bin/python lab/exp_cpu.py analyze results/e8_*.csv      # 요약 표
"""

from __future__ import annotations

import argparse
import csv
import statistics
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze import errors, num, summary, wilson  # noqa: E402

WALL = [("wall_container_ms", "컨테이너 단위"), ("wall_gate_ms", "시작 신호 기준"),
        ("wall_ebpf_ms", "eBPF"), ("wall_self_ms", "프로그램 내부")]
CPU = [("cpu_container_ms", "CPU(컨테이너 전체)"), ("cpu_gate_ms", "CPU(시작 신호 이후)")]
CASE_ORDER = ["busy", "sleeper", "busythreads2_cpu1", "busythreads2_cpu2"]
LIMIT_MS = 1000


# ---------------------------------------------------------------- 실험 구성

def build_trials(reps: int) -> list:
    from harness import RunConfig

    trials = []
    for target in (100, 1000):
        cases = [
            # case 이름, 워크로드, 인자, CPU 할당, 기대 wall, 기대 CPU
            ("busy", "busy", [str(target)], 1.0, target, target),
            ("sleeper", "sleeper", [str(target)], 1.0, target, 0),
            ("busythreads2_cpu1", "busythreads", ["2", str(target)], 1.0, 2 * target, 2 * target),
            ("busythreads2_cpu2", "busythreads", ["2", str(target)], 2.0, target, 2 * target),
        ]
        for case, workload, args, cpus, exp_wall, exp_cpu in cases:
            for rep in range(reps):
                trials.append(({"part": "accuracy", "case": case, "target_ms": target,
                                "expected_wall_ms": exp_wall, "expected_cpu_ms": exp_cpu,
                                "rep": rep},
                               RunConfig(workload, args, cpus=cpus, cpu_stat=True)))
    for target in (900, 950, 1000, 1050, 1100):
        for rep in range(reps):
            trials.append(({"part": "boundary", "case": "busy", "target_ms": target,
                            "limit_ms": LIMIT_MS, "expected_wall_ms": target,
                            "expected_cpu_ms": target, "rep": rep},
                           RunConfig("busy", [str(target)], cpu_stat=True)))
    return trials


def run(reps: int) -> None:
    from experiments import run_trials, save
    from tracker_client import TrackerClient

    TrackerClient().health()  # 측정기가 꺼져 있으면 여기서 바로 실패한다
    save("e8", run_trials("e8", build_trials(reps)))


def smoke() -> None:
    from harness import RunConfig, run_once

    row = run_once(RunConfig("busythreads", ["2", "200"], cpus=1.0, cpu_stat=True))
    for key, value in row.items():
        print(f"{key:28s} {value}")
    print("\n기대: wall_ebpf_ms 약 400, cpu_gate_ms 약 400, user_task_peak 3 (프로세스 1, 스레드 2)")


# ---------------------------------------------------------------- 분석

def _values(rows: list[dict], key: str, minus: str | None = None) -> list[float]:
    out = []
    for r in rows:
        v = num(r.get(key))
        if v is None:
            continue
        if minus is not None:
            base = num(r.get(minus))
            if base is None:
                continue
            v -= base
        out.append(v)
    return out


def analyze(paths: list[str]) -> None:
    rows = []
    for path in paths:
        with open(path, newline="") as f:
            rows.extend(r for r in csv.DictReader(f) if r.get("experiment") == "e8")
    print("# e8 cpu.stat 기반 CPU 시간 비교")
    errors(rows)
    ok = [r for r in rows if not r.get("harness_error")]
    no_base = sum(1 for r in ok if num(r.get("cpu_gate_ms")) is None)
    print(f"- cpu_gate_ms를 계산하지 못한 실행 {no_base}")

    acc = defaultdict(list)
    for r in ok:
        if r.get("part") == "accuracy":
            acc[(r["case"], int(r["target_ms"]))].append(r)
    keys = sorted(acc, key=lambda k: (k[1], CASE_ORDER.index(k[0]) if k[0] in CASE_ORDER else 99))

    print("\n## 실행 시간 방식: 측정값 - 기대 wall (ms)\n")
    print("| 사례 | 목표 | 기대 wall | " + " | ".join(label for _, label in WALL) + " |")
    print("|---|---|---|" + "---|" * len(WALL))
    for case, target in keys:
        rs = acc[(case, target)]
        cells = [summary(_values(rs, key, "expected_wall_ms")) for key, _ in WALL]
        print(f"| {case} | {target} | {rs[0]['expected_wall_ms']} | " + " | ".join(cells) + " |")

    print("\n## CPU 시간 방식: 측정값 - 기대 CPU (ms)\n")
    print("CPU 시간은 잠든 시간을 세지 않고, 여러 스레드가 쓴 시간을 합산한다.\n")
    print("| 사례 | 목표 | 기대 CPU | " + " | ".join(label for _, label in CPU)
          + " | 준비 단계 CPU | CPU(시작 신호 이후) / eBPF wall |")
    print("|---|---|---|" + "---|" * len(CPU) + "---|---|")
    for case, target in keys:
        rs = acc[(case, target)]
        cells = [summary(_values(rs, key, "expected_cpu_ms")) for key, _ in CPU]
        pre = [v / 1000 for v in _values(rs, "cpu_usage_at_release_usec")]
        ratios = [num(r["cpu_gate_ms"]) / num(r["wall_ebpf_ms"]) for r in rs
                  if num(r.get("cpu_gate_ms")) is not None and num(r.get("wall_ebpf_ms"))]
        ratio = f"{statistics.fmean(ratios):.2f}" if ratios else "n=0"
        print(f"| {case} | {target} | {rs[0]['expected_cpu_ms']} | " + " | ".join(cells)
              + f" | {summary(pre)} | {ratio} |")

    print(f"\n## 제한 {LIMIT_MS} ms 경계 판정 (busy, 초과로 판정한 실행 수)\n")
    bnd = defaultdict(list)
    for r in ok:
        if r.get("part") == "boundary":
            bnd[int(r["target_ms"])].append(r)
    methods = WALL + CPU
    print("| 목표 | 참 판정 | " + " | ".join(label for _, label in methods) + " |")
    print("|---|---|" + "---|" * len(methods))
    wrong, total = defaultdict(int), defaultdict(int)
    for target, rs in sorted(bnd.items()):
        truth = target > LIMIT_MS
        cells = []
        for key, label in methods:
            vals = _values(rs, key)
            over = sum(1 for v in vals if v > LIMIT_MS)
            cells.append(f"{over}/{len(vals)}")
            if target != LIMIT_MS:
                wrong[label] += sum(1 for v in vals if (v > LIMIT_MS) != truth)
                total[label] += len(vals)
        print(f"| {target} | {'초과' if truth else '정상'} | " + " | ".join(cells) + " |")
    print(f"\n오판정률 (목표 {LIMIT_MS} ms 제외):")
    for _, label in methods:
        if total[label]:
            print(f"- {label}: {wilson(wrong[label], total[label])}")


# ---------------------------------------------------------------- 실행

def main() -> None:
    parser = argparse.ArgumentParser(description="E8: cpu.stat 기반 CPU 시간 비교")
    sub = parser.add_subparsers(dest="command", required=True)
    p_run = sub.add_parser("run", help="실험 실행 (결과: results/e8_<시각>.csv)")
    p_run.add_argument("--reps", type=int, default=30)
    sub.add_parser("smoke", help="busythreads 2 200을 1회 실행해 값 확인")
    p_an = sub.add_parser("analyze", help="결과 CSV 요약")
    p_an.add_argument("paths", nargs="+")
    args = parser.parse_args()

    if args.command == "run":
        run(args.reps)
    elif args.command == "smoke":
        smoke()
    else:
        analyze(args.paths)


if __name__ == "__main__":
    main()
