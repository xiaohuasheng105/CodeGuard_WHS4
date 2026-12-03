/*
 * busythreads N MS : 스레드 N개가 각각 CPU 시간 MS 밀리초를 사용한다. (E8 CPU 시간 비교)
 *   busy.c는 '벽시계 시간' MS 동안 CPU를 쓰지만, 이 프로그램은 스레드마다 자기 'CPU 시간'이
 *   MS에 도달할 때까지 계산한다. 그래서 CPU 할당량과 관계없이 총 CPU 시간의 기대값은 N x MS이다.
 *   실행 시간(wall)은 쓸 수 있는 CPU 수에 따라 달라진다.
 *     CPU 1개 할당: 스레드들이 CPU 하나를 나눠 쓰므로 약 N x MS
 *     CPU N개 이상: 스레드들이 동시에 실행되므로 약 MS
 *   메인 스레드는 생성과 합류만 하며, 모든 스레드는 장벽(barrier)에서 동시에 출발한다.
 *   동시에 존재하는 Task 수 = N + 1 (메인 포함)
 */
#include "lab_common.h"
#include <pthread.h>
#include <unistd.h>

static pthread_barrier_t barrier;
static unsigned long long cpu_budget_ns;

static unsigned long long thread_cpu_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &ts);
    return (unsigned long long)ts.tv_sec * 1000000000ULL + (unsigned long long)ts.tv_nsec;
}

static void *worker(void *unused)
{
    volatile unsigned long long sink = 0;
    unsigned long long end;

    (void)unused;
    pthread_barrier_wait(&barrier);
    end = thread_cpu_ns() + cpu_budget_ns;
    /* CLOCK_THREAD_CPUTIME_ID는 시스템 호출이므로 매번 읽으면 CPU 시간 대부분이 커널 시간이 된다.
       계산을 2만 번 한 뒤 한 번씩만 확인해 사용자 공간 계산이 대부분을 차지하게 한다. */
    while (thread_cpu_ns() < end) {
        for (int i = 0; i < 20000; i++)
            sink++;
    }
    return NULL;
}

int main(int argc, char **argv)
{
    long n = lab_arg(argc, argv, 1, 2);
    long ms = lab_arg(argc, argv, 2, 100);
    pthread_t *threads;
    long created = 0;
    unsigned long long t0 = lab_now_ns();

    if (n < 1 || ms < 0)
        return 2;
    threads = calloc((size_t)n, sizeof(*threads));
    if (!threads)
        return 1;
    cpu_budget_ns = (unsigned long long)ms * 1000000ULL;

    /* 생성이 하나라도 실패하면 장벽이 풀리지 않으므로 threads.c처럼 실패 수만 기록하고 끝낸다. */
    pthread_barrier_init(&barrier, NULL, (unsigned)(n + 1));
    for (long i = 0; i < n; i++) {
        if (pthread_create(&threads[i], NULL, worker, NULL) != 0)
            break;
        created++;
    }
    if (created != n) {
        printf("LAB_CREATED=%ld\nLAB_FAILED=%ld\n", created, n - created);
        lab_report(t0, lab_now_ns());
        _exit(3);
    }
    pthread_barrier_wait(&barrier);
    for (long i = 0; i < n; i++)
        pthread_join(threads[i], NULL);
    printf("LAB_CREATED=%ld\nLAB_FAILED=0\n", created);
    lab_report(t0, lab_now_ns());
    return 0;
}
