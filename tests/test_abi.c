/* Exercises the driver ABI from C, the way a foreign caller would: ints,
 * doubles and flat arrays only. Built with address and undefined-behaviour
 * sanitizers. */
#include <math.h>
#include <stdio.h>
#include <string.h>

#include "soxedaq.h"

static int checks, failures;

#define CHECK(cond) do { \
        checks++; \
        if (!(cond)) { failures++; printf("%s:%d: %s\n", __FILE__, __LINE__, #cond); } \
    } while (0)

static int K(const char *name) {
    int v = 12345;
    CHECK(sxd_constant(name, &v) == 0);
    return v;
}

static double now(int dev) {
    double t = -1;
    CHECK(sxd_device_time(dev, &t) == 0);
    return t;
}

static int flow_task(int dev, double rate, int mode, int samples) {
    int t = 0;
    CHECK(sxd_task_create(dev, &t) == 0);
    CHECK(sxd_add_ai(t, 6, 0, 100, 10, 0) == 0);
    if (rate > 0) CHECK(sxd_set_clock(t, rate, mode, samples) == 0);
    return t;
}

static void handles_and_errors(void) {
    int dev = 0, task = 0, junk = 0, n = 0;
    double v = 0;
    char text[256], tiny[4];
    CHECK(sxd_abi_version() == 1);
    CHECK(sxd_open(1, 0) == K("ERR_ARG"));
    CHECK(sxd_open(1, &dev) == 0 && dev > 0);
    CHECK(sxd_task_create(dev, &task) == 0 && task > 0);
    CHECK(sxd_task_create(task, &junk) == K("ERR_HANDLE") && junk == 0); /* wrong kind of handle */
    CHECK(sxd_read(dev, 1, 0, &v, 1, &n) == K("ERR_HANDLE"));
    CHECK(sxd_task_clear(task) == 0);
    CHECK(sxd_task_clear(task) == K("ERR_HANDLE"));
    CHECK(sxd_last_error(text, sizeof text) == 0 && strstr(text, "stale"));
    CHECK(sxd_last_error(tiny, sizeof tiny) == 0 && strlen(tiny) == 3); /* truncates, stays terminated */
    CHECK(sxd_task_create(dev, &junk) == 0 && junk != task); /* same slot, new generation */
    CHECK(sxd_task_start(task) == K("ERR_HANDLE"));
    CHECK(sxd_error_name(K("ERR_OVERRUN"), text, sizeof text) == 0 && !strcmp(text, "ERR_OVERRUN"));
    CHECK(sxd_error_name(77, text, sizeof text) == K("ERR_ARG"));
    CHECK(sxd_constant("NO_SUCH", &junk) == K("ERR_ARG"));
    CHECK(sxd_sim_set(dev, "asr_cell_10", 1) == K("ERR_ARG")); /* only ten cells */
    CHECK(sxd_close(dev) == 0);
    CHECK(sxd_close(dev) == K("ERR_HANDLE"));

    int many[9];
    for (int k = 0; k < 8; k++) CHECK(sxd_open(k, &many[k]) == 0);
    CHECK(sxd_open(9, &many[8]) == K("ERR_RESOURCE"));
    for (int k = 0; k < 8; k++) CHECK(sxd_close(many[k]) == 0);
}

static void channels_and_states(void) {
    int dev, t, t2, n;
    double v[4];
    CHECK(sxd_open(2, &dev) == 0);
    CHECK(sxd_task_create(dev, &t) == 0);
    CHECK(sxd_task_start(t) == K("ERR_STATE")); /* no channels */
    CHECK(sxd_add_ai(t, 99, 0, 1, 1, 0) == K("ERR_ARG"));
    CHECK(sxd_add_ai(t, 0, 0, 100, 1, 0) == K("ERR_RANGE")); /* 100 V */
    CHECK(sxd_add_ai(t, 0, 5, 1, 1, 0) == K("ERR_ARG"));
    CHECK(sxd_add_ai(t, 0, 0, 10, 1, 0) == 0);
    CHECK(sxd_add_ai(t, 0, 0, 10, 1, 0) == K("ERR_RESOURCE"));
    CHECK(sxd_add_ao(t, 0, 0, 10, 1, 0) == K("ERR_ARG")); /* mixed task */
    CHECK(sxd_set_clock(t, 0, K("SAMPLE_CONTINUOUS"), 10) == K("ERR_RANGE"));
    CHECK(sxd_set_clock(t, 10, 7, 10) == K("ERR_ARG"));
    CHECK(sxd_set_clock(t, 10, K("SAMPLE_CONTINUOUS"), 10) == 0);
    CHECK(sxd_read(t, 1, 1, v, 4, &n) == K("ERR_STATE")); /* not started */
    CHECK(sxd_task_start(t) == 0);
    CHECK(sxd_task_start(t) == K("ERR_STATE"));
    CHECK(sxd_add_ai(t, 1, 0, 10, 1, 0) == K("ERR_STATE"));
    t2 = flow_task(dev, 10, K("SAMPLE_CONTINUOUS"), 10);
    CHECK(sxd_task_start(t2) == K("ERR_RESOURCE")); /* one converter */
    CHECK(sxd_task_stop(t) == 0);
    CHECK(sxd_task_start(t2) == 0);
    CHECK(sxd_close(dev) == 0);
}

static void clocked_reads(void) {
    int dev, t, n, avail;
    double v[64], acq, used, lost, age;
    CHECK(sxd_open(3, &dev) == 0);
    t = flow_task(dev, 10, K("SAMPLE_CONTINUOUS"), 20);
    CHECK(sxd_task_start(t) == 0);

    CHECK(sxd_read(t, 5, 2.0, v, 64, &n) == 0 && n == 5); /* blocks for half a second */
    CHECK(fabs(now(dev) - 0.5) < 0.051);
    double before = now(dev);
    CHECK(sxd_read(t, 5, 0.2, v, 64, &n) == K("ERR_TIMEOUT") && n == 0);
    CHECK(fabs(now(dev) - before - 0.2) < 0.051);
    CHECK(sxd_read(t, 5, 0.31, v, 64, &n) == 0 && n == 5); /* the two early samples were kept */
    CHECK(sxd_read(t, 21, 9, v, 64, &n) == K("ERR_ARG")); /* can never fit */
    CHECK(sxd_sim_advance(dev, 1.0) == 0);
    CHECK(sxd_read(t, -1, 0, v, 3, &n) == K("ERR_LENGTH") && n == 0);
    CHECK(sxd_read(t, -1, 0, v, 64, &n) == 0 && n == 10);
    CHECK(sxd_read(t, -1, 0, v, 64, &n) == 0 && n == 0);

    CHECK(sxd_sim_advance(dev, 2.0) == 0); /* exactly full is fine */
    CHECK(sxd_read_status(t, &acq, &used, &lost, &avail, &age) == 0 && avail == 20 && lost == 0);
    CHECK(sxd_sim_advance(dev, 0.2) == 0); /* two more is not */
    CHECK(sxd_read(t, 1, 0, v, 64, &n) == K("ERR_OVERRUN") && n == 0);
    CHECK(sxd_read(t, 1, 5, v, 64, &n) == K("ERR_OVERRUN")); /* sticky */
    CHECK(sxd_task_stop(t) == 0 && sxd_task_start(t) == 0);
    CHECK(sxd_read(t, 1, 1, v, 64, &n) == 0 && n == 1);

    CHECK(sxd_task_stop(t) == 0);
    CHECK(sxd_set_read_policy(t, K("READ_NEWEST"), 1) == 0);
    CHECK(sxd_task_start(t) == 0);
    CHECK(sxd_sim_advance(dev, 5.0) == 0); /* 50 samples into room for 20 */
    CHECK(sxd_read(t, 3, 0, v, 64, &n) == 0 && n == 3);
    CHECK(sxd_read_status(t, &acq, &used, &lost, &avail, &age) == 0);
    CHECK(acq == 50 && used == 3 && lost == 47 && avail == 0 && age < 0.11);
    CHECK(sxd_close(dev) == 0);
}

static void finite(void) {
    int dev, t, n;
    double v[32];
    CHECK(sxd_open(4, &dev) == 0);
    t = flow_task(dev, 100, K("SAMPLE_FINITE"), 30);
    CHECK(sxd_wait_done(t, 1) == K("ERR_STATE"));
    CHECK(sxd_task_start(t) == 0);
    CHECK(sxd_wait_done(t, 0.1) == K("ERR_TIMEOUT"));
    CHECK(sxd_wait_done(t, 1) == 0);
    CHECK(sxd_sim_advance(dev, 5) == 0); /* a finite task stops by itself */
    CHECK(sxd_read(t, 30, 0, v, 32, &n) == 0 && n == 30);
    CHECK(sxd_read(t, 1, 10, v, 32, &n) == K("ERR_END")); /* fails now, not after 10 s */
    CHECK(sxd_close(dev) == 0);
}

static void scaling_and_clipping(void) {
    int dev, t, n, out;
    double v[200], sum = 0, flow = 30;
    CHECK(sxd_open(5, &dev) == 0);
    CHECK(sxd_task_create(dev, &out) == 0);
    CHECK(sxd_add_ao(out, 1, 0, 80, 10, 0) == 0);
    CHECK(sxd_write(out, &flow, 1) == 0);
    flow = 81;
    CHECK(sxd_write(out, &flow, 1) == K("ERR_RANGE"));
    flow = NAN;
    CHECK(sxd_write(out, &flow, 1) == K("ERR_RANGE"));
    CHECK(sxd_write(out, v, 2) == K("ERR_LENGTH"));
    CHECK(sxd_sim_advance(dev, 60) == 0);
    t = flow_task(dev, 0, 0, 0); /* on demand */
    CHECK(sxd_read(t, 200, 0, v, 200, &n) == 0 && n == 200);
    for (int k = 0; k < n; k++) sum += v[k] / n;
    CHECK(fabs(sum - 30) < 0.1); /* 3 V at 10 (g/h)/V */
    CHECK(sxd_task_clear(t) == 0);

    /* The same line with limits of 10 g/h picks the 1 V range: 3 V clips and
     * no error is raised. */
    CHECK(sxd_task_create(dev, &t) == 0);
    CHECK(sxd_add_ai(t, 6, 0, 10, 10, 0) == 0);
    CHECK(sxd_read(t, 1, 0, v, 200, &n) == 0 && fabs(v[0] - 10) < 0.01);
    CHECK(sxd_task_clear(t) == 0);

    /* An offset scale: 20 g/h less. */
    CHECK(sxd_task_create(dev, &t) == 0);
    CHECK(sxd_add_ai(t, 6, -20, 80, 10, -20) == 0);
    CHECK(sxd_read(t, 200, 0, v, 200, &n) == 0);
    sum = 0;
    for (int k = 0; k < n; k++) sum += v[k] / n;
    CHECK(fabs(sum - 10) < 0.1);
    CHECK(sxd_close(dev) == 0);
}

static void link_faults(void) {
    int dev, t, n, avail, rep = 1;
    double v[128], acq, used, lost, age;
    CHECK(sxd_open(6, &dev) == 0);
    CHECK(sxd_sim_fault(dev, K("FAULT_LINK_DROP"), 0, 1.0, 2.0, 0) == 0);
    CHECK(sxd_sim_fault(dev, K("FAULT_LINK_REPEAT"), 0, 4.0, 5.0, 0) == 0);
    CHECK(sxd_sim_fault(dev, K("FAULT_LINK_DELAY"), 0, 7.0, 99.0, 1.5) == 0);
    t = flow_task(dev, 10, K("SAMPLE_CONTINUOUS"), 100);
    CHECK(sxd_task_start(t) == 0);
    CHECK(sxd_read(t, 50, 10, v, 128, &n) == K("ERR_LINK") && n == 0); /* drops while waiting */
    CHECK(now(dev) < 1.11);
    CHECK(sxd_reconnect(dev) == K("ERR_LINK"));
    CHECK(sxd_sim_advance(dev, 1.5) == 0);
    CHECK(sxd_read(t, 1, 1, v, 128, &n) == K("ERR_SESSION"));
    CHECK(sxd_task_create(dev, &n) == K("ERR_SESSION"));
    CHECK(sxd_reconnect(dev) == 0);
    CHECK(sxd_read(t, 1, 1, v, 128, &n) == K("ERR_HANDLE")); /* old handle stays dead */

    t = flow_task(dev, 10, K("SAMPLE_CONTINUOUS"), 100);
    CHECK(sxd_task_start(t) == 0);
    CHECK(sxd_sim_advance(dev, 4.2 - now(dev)) == 0);
    CHECK(sxd_read(t, -1, 0, v, 128, &n) == 0);
    CHECK(sxd_read(t, 5, 1, v, 128, &n) == 0);
    for (int k = 1; k < n; k++) rep &= v[k] == v[0];
    CHECK(rep); /* repeated data look fresh: */
    CHECK(sxd_read_status(t, &acq, &used, &lost, &avail, &age) == 0 && age < 0.11);

    CHECK(sxd_sim_advance(dev, 10.0 - now(dev)) == 0);
    CHECK(sxd_read(t, -1, 0, v, 128, &n) == 0 && n > 0);
    CHECK(sxd_read_status(t, &acq, &used, &lost, &avail, &age) == 0 && fabs(age - 1.5) < 0.11);
    CHECK(sxd_close(dev) == 0);
}

static void watchdog(void) {
    int dev, out, expired = -1;
    const double safe_v[4] = {5.0, 0, 0, 0}, full[2] = {6.4, 55};
    const int use[4] = {1, 0, 0, 0};
    double v;
    CHECK(sxd_open(7, &dev) == 0);
    CHECK(sxd_task_create(dev, &out) == 0);
    CHECK(sxd_add_ao(out, 0, 0, 14, 1.6, 0) == 0 && sxd_add_ao(out, 1, 0, 80, 10, 0) == 0);
    CHECK(sxd_watchdog_arm(dev, 2.0, safe_v, use, 3) == K("ERR_ARG"));
    CHECK(sxd_watchdog_arm(dev, 2.0, safe_v, use, 4) == 0);
    CHECK(sxd_write(out, full, 2) == 0);
    for (int k = 0; k < 5; k++) CHECK(sxd_sim_advance(dev, 1.9) == 0 && sxd_watchdog_kick(dev) == 0);
    /* The link goes away; the device has to act alone. */
    CHECK(sxd_sim_fault(dev, K("FAULT_LINK_DROP"), 0, now(dev), now(dev) + 20, 0) == 0);
    CHECK(sxd_sim_advance(dev, 1.5) == 0);
    CHECK(sxd_sim_get(dev, "supply_v", &v) == 0 && fabs(v - 6.4) < 1e-9);
    CHECK(sxd_sim_advance(dev, 18.7) == 0);
    CHECK(sxd_sim_get(dev, "supply_v", &v) == 0 && fabs(v - 8.0) < 1e-9); /* 5 V at the terminal */
    CHECK(sxd_sim_get(dev, "flow", &v) == 0 && fabs(v - 55) < 0.1); /* use = 0 holds */
    CHECK(sxd_reconnect(dev) == 0);
    CHECK(sxd_watchdog_expired(dev, &expired) == 0 && expired == 1);
    CHECK(sxd_watchdog_kick(dev) == K("ERR_WATCHDOG"));
    CHECK(sxd_task_create(dev, &out) == 0 && sxd_add_ao(out, 0, 0, 14, 1.6, 0) == 0);
    CHECK(sxd_write(out, full, 1) == K("ERR_WATCHDOG"));
    CHECK(sxd_watchdog_clear(dev) == 0 && sxd_write(out, full, 1) == 0);
    CHECK(sxd_close(dev) == 0);
}

int main(void) {
    handles_and_errors();
    channels_and_states();
    clocked_reads();
    finite();
    scaling_and_clipping();
    link_faults();
    watchdog();
    printf("%d checks, %d failed\n", checks, failures);
    return failures != 0;
}
