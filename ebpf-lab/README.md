# ebpf-lab: CodeGuard eBPF 측정 실험용 최소 구성

CodeGuard에서 **사용자 코드 실행 측정**에 필요한 부분만 떼어 낸 실험 환경이다.
백엔드·DB·프론트엔드, 그리고 측정과 무관한 보안 기능(Landlock 파일 제한, 네트워크 제한, strace 추적)은 넣지 않았다.

## 무엇을 가져왔고 무엇을 뺐나

| 구성 요소 | 출처 | 처리 |
|---|---|---|
| eBPF 커널 프로그램 `task_tracker.bpf.c` | `runner/native/task_tracker/` | 그대로 복사 |
| 측정기 데몬 `task_trackerd.c`, `task_tracker_shared.h`, systemd unit | 같은 곳 | 그대로 복사 |
| 측정기 클라이언트 `lab/tracker_client.py` | `runner/metrics/task_tracker.py` | 오류 플래그를 예외 대신 값으로 돌려주도록 단순화 |
| 시작 동기화 `container/lab_init.c` | `codeguard_init.c` + `start_gate.py` | 시작 파일 대기 → 같은 TID에서 exec 하는 핵심만 남김. 권한 검증·Landlock 제거 |
| 컨테이너 PID 1 | CodeGuard는 `strace` | `lab-init`이 자손을 회수하고 cgroup 값을 기록 |
| Runner 실행 흐름 | `pipeline/execution.py` (약 1,100줄) | `lab/harness.py` 한 함수로 재구성 |
| 테스트 프로그램 | `tests/integration/...` | 인자로 조건을 바꿀 수 있는 워크로드 7개로 재작성 |

측정 원리(시작 전 Root TID 등록 → exec 시각 기록 → 사용자 계보 Task 집계 → 마지막 Task 종료 시각 기록)는 CodeGuard와 같다.
다만 실제 서비스는 strace가 사용자 코드를 추적하므로 실행 시간이 더 길다. 논문에는 "측정 구조를 분리 구현한 실험용 하네스"로 적는다.

## 폴더 구조

```
ebpf-lab/
├── setup.sh               # 환경 준비 (측정기 확인 → 이미지 빌드 → venv → smoke 테스트)
├── native/                # eBPF 측정기 소스 (이미 설치되어 있으면 빌드하지 않음)
├── container/
│   ├── Dockerfile         # gcc:15.2.0 + lab-init + 워크로드
│   └── lab_init.c         # 실험용 PID 1 (시작 동기화)
├── workloads/             # 실험용 C 프로그램
│   ├── busy.c  sleeper.c  # E1: 정해진 시간 동안 CPU 사용 / 잠들기
│   ├── threads.c forks.c  # E2·E3·E4: N개 Task를 동시에 유지
│   ├── leader_exit.c      # E4: 메인 스레드가 먼저 종료
│   ├── forkloop.c threadloop.c execloop.c  # E5: fork·스레드 생성·exec 반복 마이크로벤치마크
│   └── memspike.c         # E6: 짧은 메모리 급증
├── lab/
│   ├── harness.py         # 실행 1회 = 모든 측정 방식을 동시에 기록
│   ├── experiments.py     # E1~E6 실행
│   └── analyze.py         # CSV → 요약 표
└── results/               # 실험 결과 CSV (자동 생성)
```

## 실행 순서

```bash
cd ebpf-lab
bash setup.sh                       # 마지막에 smoke 결과가 출력되면 준비 완료

.venv/bin/python lab/experiments.py e1 --reps 30   # 약 20~30분
.venv/bin/python lab/experiments.py e2 --reps 50
.venv/bin/python lab/experiments.py e3 --reps 30
.venv/bin/python lab/experiments.py e4 --reps 30
.venv/bin/python lab/experiments.py e6 --reps 30

# E5는 세 번에 나눠 실행한다
.venv/bin/python lab/experiments.py e5 --mode registered   --reps 20
.venv/bin/python lab/experiments.py e5 --mode unregistered --reps 20
sudo systemctl stop codeguard-task-tracker
.venv/bin/python lab/experiments.py e5 --mode detached     --reps 20
sudo systemctl start codeguard-task-tracker

.venv/bin/python lab/analyze.py results/*.csv > results/summary.md
```

처음에는 `--reps 3`으로 짧게 돌려서 오류가 없는지 먼저 확인한다.

## smoke 결과 읽는 법

`sleeper 200`(200ms 잠들기)을 한 번 실행한 결과다. 정상이면 대략 다음과 같다.

| 항목 | 기대값 |
|---|---|
| `wall_ebpf_ms` | 200을 조금 넘음 |
| `wall_gate_ms` | eBPF보다 수십~수백 ms 큼 (컨테이너 종료 시간 포함) |
| `wall_container_ms` | 가장 큼 (컨테이너 시작 시간까지 포함) |
| `user_task_peak / process_at_peak / thread_at_peak` | 1 / 1 / 0 |
| `cg_pids_peak` | 2 이상 (lab-init 포함) |
| `tracker_error`, `tracker_error_flags` | 비어 있음 / 0 |

## 실험별 기록 항목

| 실험 | 비교하는 값 |
|---|---|
| E1 | `wall_container_ms`, `wall_gate_ms`, `wall_ebpf_ms`, `wall_self_ms` 와 목표 시간 |
| E2 | `cg_pids_peak`, `poll_pids_100ms`, `user_task_peak` 의 반복 분포 (사용자 Task 1·4·32·64개) |
| E3 | `poll_pids_{10,50,100}ms`, `cg_pids_peak`, `user_task_peak` 가 동시 Task 최댓값을 잡았는지 |
| E4 | 경계 사례별 user/process/thread 값, pids 제한 동작, 준비 지연 제외 여부, 동시 실행 격리 |
| E5 | forkloop·threadloop·execloop의 `wall_self_ms` (측정기 등록 / 미등록 / 정지) × 동시 실행 1·2·4 |
| E6 | `poll_mem_{50,100}ms` / `cg_memory_peak` |

## 주의

- 측정기 소켓(`/run/codeguard/task-tracker.sock`)은 `codeguard` 그룹만 쓸 수 있다. `groups`에 `codeguard`와 `docker`가 있어야 한다.
- 실험 중에는 다른 프로그램을 꺼 두고, Windows 전원 모드를 "최고 성능"으로 둔다.
- 컨테이너 안과 호스트, eBPF가 모두 `CLOCK_MONOTONIC`을 쓰므로 시각을 직접 빼서 비교할 수 있다.

## 보강 실험 (10/24 추가)

| 실험 | 목적 | 실행 |
|---|---|---|
| E5b | 측정기 비용을 교차 배치로 다시 잰다. 한 블록 안에서 detached·unregistered·registered를 무작위 순서로 번갈아 실행하고, 같은 블록끼리 비교(쌍대 비교)해 시간에 따른 VM 상태 변화를 상쇄한다. 스크립트가 측정기 서비스를 직접 껐다 켠다(root 필요). | `.venv/bin/python lab/experiments.py e5b --reps 30` |
| E7 | CodeGuard 실서비스 조건 재현. strace를 PID 1로 두고(root 시작 → `-u codeguard`, 파일 관련 시스템 호출 추적) 하네스 기본 조건과 섞어 실행한다. 실행 시간 오차·경계 판정·Task 수 분포를 두 조건에서 비교한다. | `.venv/bin/python lab/experiments.py e7 --reps 30` |

먼저 `.venv/bin/python lab/experiments.py smoke-strace` 로 strace 조건이 동작하는지 확인한다.
분석 결과의 비율(오판정률, 포착률)에는 Wilson 95% 신뢰구간이 함께 표시된다.

## CPU 시간 비교 실험 E8 (12/3 추가)

cgroup `cpu.stat`의 `usage_usec`(사용자+커널 CPU 시간)로 잰 값을 기존 실행 시간 측정 방식과 함께 기록한다.

| 값 | 뜻 |
|---|---|
| `cpu_container_ms` | 컨테이너 cgroup이 쓴 CPU 시간 전체 (lab-init이 자손 회수 후 읽은 값) |
| `cpu_gate_ms` | 위 값 − 시작 파일 생성 직전에 호스트가 읽은 값 (`cpu_usage_at_release_usec`). 컨테이너 준비 단계의 CPU 사용을 뺀 값 |

| 구성 | 워크로드 | 기대 wall / 기대 CPU |
|---|---|---|
| accuracy | `busy T` | T / T |
| accuracy | `sleeper T` | T / 0 |
| accuracy | `busythreads 2 T` (CPU 1개) | 2T / 2T |
| accuracy | `busythreads 2 T` (CPU 2개) | T / 2T |
| boundary | `busy` 900~1100 ms, 제한 1000 ms | wall 기준 판정과 CPU 기준 판정 비교 |

`busythreads.c`는 스레드마다 자기 CPU 시간(`CLOCK_THREAD_CPUTIME_ID`)이 목표에 도달할 때까지 계산한다. 그래서 CPU 할당량과 관계없이 총 CPU 시간이 N × T로 고정된다.
하네스의 `RunConfig(cpu_stat=True)`일 때만 값을 기록하므로 E1~E7의 동작은 바뀌지 않는다.

```bash
docker build -f container/Dockerfile -t codeguard-lab:dev .   # busythreads 추가 후 한 번
.venv/bin/python lab/exp_cpu.py smoke
.venv/bin/python lab/exp_cpu.py run --reps 3     # 동작 확인
.venv/bin/python lab/exp_cpu.py run --reps 30    # 본 실험 390회
.venv/bin/python lab/exp_cpu.py analyze results/e8_*.csv
```
