/* QORKMODEM's process-local macOS scheduling guard.
 * Returns a normal error for requests that would put the modem in a
 * realtime scheduling class. Does not change other processes or SIP.
 */
#include <mach/mach.h>
#include <mach/thread_policy.h>
#include <pthread.h>
#include <sched.h>
#include <errno.h>
#include <unistd.h>

#define LOG(s) ((void)write(STDERR_FILENO, s, sizeof(s)-1))
#define INTERPOSE(replacement, original) \
    __attribute__((used,section("__DATA,__interpose"))) \
    static const struct { const void *new_fn; const void *old_fn; } \
    interpose_##original = { (const void *)&replacement, (const void *)&original }

__attribute__((constructor)) static void loaded(void) {
    LOG("QORK_SCHED_GUARD: active\n");
}

static kern_return_t normal_thread_policy(thread_act_t thread,
        thread_policy_flavor_t flavor, thread_policy_t info,
        mach_msg_type_number_t count) {
    if (flavor == THREAD_TIME_CONSTRAINT_POLICY) {
        LOG("QORK_SCHED_GUARD: refused Mach realtime request\n");
        return KERN_NOT_SUPPORTED;
    }
    return thread_policy_set(thread, flavor, info, count);
}

static int normal_pthread_policy(pthread_t thread, int policy,
        const struct sched_param *param) {
    if (policy == SCHED_FIFO || policy == SCHED_RR) {
        LOG("QORK_SCHED_GUARD: refused POSIX realtime request\n");
        return EPERM;
    }
    return pthread_setschedparam(thread, policy, param);
}
INTERPOSE(normal_thread_policy, thread_policy_set);
INTERPOSE(normal_pthread_policy, pthread_setschedparam);
