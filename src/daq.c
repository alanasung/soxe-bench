/* Virtual data-acquisition device in front of the stack emulator. */
#include "soxedaq.h"

#include <math.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "plant.h"

#define ABI_VERSION 1
#define MAX_DEV 8
#define MAX_TASK 16
#define N_AI 9
#define N_AO 4
#define MAX_FAULT 32
#define IN_FLIGHT 4096 /* scans the link may hold in transit */
#define EPS 1e-9

enum {
    OK = 0, ERR_ARG = -1, ERR_HANDLE = -2, ERR_STATE = -3, ERR_RANGE = -4, ERR_RESOURCE = -5,
    ERR_TIMEOUT = -6, ERR_OVERRUN = -7, ERR_LINK = -8, ERR_SESSION = -9, ERR_END = -10,
    ERR_LENGTH = -11, ERR_WATCHDOG = -12, ERR_MEMORY = -13
};
enum { SAMPLE_FINITE = 1, SAMPLE_CONTINUOUS = 2, READ_OLDEST = 0, READ_NEWEST = 1 };
enum {
    FAULT_AI_BIAS = 1, FAULT_AI_GAIN = 2, FAULT_AI_STUCK = 3, FAULT_LINK_DROP = 10, FAULT_LINK_REPEAT = 11,
    FAULT_LINK_DELAY = 12, FAULT_CLOCK_RATE = 13, FAULT_AO_LOST = 14, FAULT_DENSITY = 20, FAULT_HEATER = 21,
    FAULT_ASR = 22, FAULT_PRESSURE = 23
};

static const struct { const char *name; int value; } CONSTANTS[] = {
    {"OK", OK}, {"ERR_ARG", ERR_ARG}, {"ERR_HANDLE", ERR_HANDLE}, {"ERR_STATE", ERR_STATE},
    {"ERR_RANGE", ERR_RANGE}, {"ERR_RESOURCE", ERR_RESOURCE}, {"ERR_TIMEOUT", ERR_TIMEOUT},
    {"ERR_OVERRUN", ERR_OVERRUN}, {"ERR_LINK", ERR_LINK}, {"ERR_SESSION", ERR_SESSION},
    {"ERR_END", ERR_END}, {"ERR_LENGTH", ERR_LENGTH}, {"ERR_WATCHDOG", ERR_WATCHDOG},
    {"ERR_MEMORY", ERR_MEMORY},
    {"SAMPLE_FINITE", SAMPLE_FINITE}, {"SAMPLE_CONTINUOUS", SAMPLE_CONTINUOUS},
    {"READ_OLDEST", READ_OLDEST}, {"READ_NEWEST", READ_NEWEST},
    {"FAULT_AI_BIAS", FAULT_AI_BIAS}, {"FAULT_AI_GAIN", FAULT_AI_GAIN}, {"FAULT_AI_STUCK", FAULT_AI_STUCK},
    {"FAULT_LINK_DROP", FAULT_LINK_DROP}, {"FAULT_LINK_REPEAT", FAULT_LINK_REPEAT},
    {"FAULT_LINK_DELAY", FAULT_LINK_DELAY}, {"FAULT_CLOCK_RATE", FAULT_CLOCK_RATE},
    {"FAULT_AO_LOST", FAULT_AO_LOST}, {"FAULT_DENSITY", FAULT_DENSITY}, {"FAULT_HEATER", FAULT_HEATER},
    {"FAULT_ASR", FAULT_ASR}, {"FAULT_PRESSURE", FAULT_PRESSURE},
};
#define N_CONST ((int)(sizeof CONSTANTS / sizeof *CONSTANTS))

typedef struct { int line; double slope, offset, lo_v, hi_v, range, lo, hi; } chan_t;
typedef struct {
    int kind; /* 0 undecided, 1 AI, 2 AO */
    int nch, running, mode, samples, position, overwrite, overrun;
    double rate, next_tick;
    chan_t ch[N_AI];
    /* ring of scans; absolute indices, oldest unread = tail, head = acquired */
    double *data, *stamp;
    int64_t size, head, tail, visible, lost, consumed;
    double newest_read_stamp;
    double last_scan[N_AI];
    int have_last;
} task_t;
typedef struct { int kind, line; double t0, t1, mag, held; int latched; } fault_t;
typedef struct {
    int gen, session_lost;
    plant_t plant;
    uint64_t rng;
    double gauss_spare; int have_spare;
    double time;
    double ao_volts[N_AO];
    int wd_armed, wd_expired, wd_use[N_AO];
    double wd_timeout, wd_kick, wd_volts[N_AO];
    fault_t fault[MAX_FAULT];
    int n_fault;
    task_t *task[MAX_TASK];
    int task_gen[MAX_TASK];
} dev_t_;

static dev_t_ *g_dev[MAX_DEV];
static int g_gen;
static char g_msg[256] = "no error";

static int fail(int code, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(g_msg, sizeof g_msg, fmt, ap);
    va_end(ap);
    return code;
}

/* ---- handles: task bit 30, generation bits 16-29, device 8-15, slot 0-7 ---- */
static int next_gen(void) {
    g_gen = g_gen % 16383 + 1;
    return g_gen;
}

static dev_t_ *find_dev(int h, int *err) {
    int d = h >> 8 & 0xff, gen = h >> 16 & 0x3fff;
    if (h <= 0 || h >> 30 & 1 || (h & 0xff) || d >= MAX_DEV || !g_dev[d] || g_dev[d]->gen != gen) {
        *err = fail(ERR_HANDLE, "device handle %d is not open", h);
        return 0;
    }
    return g_dev[d];
}

static const fault_t *active(const dev_t_ *d, int kind, int line) {
    for (int k = 0; k < d->n_fault; k++) {
        const fault_t *f = &d->fault[k];
        if (f->kind == kind && (line < 0 || f->line == line) && d->time >= f->t0 - EPS && d->time < f->t1 - EPS)
            return f;
    }
    return 0;
}

static int link_check(const dev_t_ *d) {
    if (active(d, FAULT_LINK_DROP, -1)) return fail(ERR_LINK, "no answer from the device");
    if (d->session_lost) return fail(ERR_SESSION, "session ended by a link drop; reconnect and rebuild tasks");
    return OK;
}

/* Device handle, with the link and session checked. */
static dev_t_ *live_dev(int h, int *err) {
    dev_t_ *d = find_dev(h, err);
    if (d && (*err = link_check(d))) return 0;
    return d;
}

static task_t *find_task(int h, dev_t_ **dev, int *err) {
    int slot = (h & 0xff) - 1, di = h >> 8 & 0xff, gen = h >> 16 & 0x3fff;
    if (h <= 0 || !(h >> 30 & 1) || di >= MAX_DEV || !g_dev[di] || slot < 0 || slot >= MAX_TASK) {
        *err = fail(ERR_HANDLE, "%d is not a task handle", h);
        return 0;
    }
    dev_t_ *d = g_dev[di];
    if ((*err = link_check(d))) return 0;
    if (!d->task[slot] || d->task_gen[slot] != gen) {
        *err = fail(ERR_HANDLE, "task handle %d is stale", h);
        return 0;
    }
    *dev = d;
    return d->task[slot];
}

static void free_task(dev_t_ *d, int slot) {
    if (!d->task[slot]) return;
    free(d->task[slot]->data);
    free(d->task[slot]->stamp);
    free(d->task[slot]);
    d->task[slot] = 0;
}

/* ---- random numbers: splitmix64 and Box-Muller, so runs repeat anywhere ---- */
static double uniform(dev_t_ *d) {
    uint64_t z = (d->rng += 0x9E3779B97F4A7C15ull);
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ull;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBull;
    return (double)((z ^ (z >> 31)) >> 11) * 0x1.0p-53;  /* 53 bits: exact */
}

static double gauss(dev_t_ *d) {
    if (d->have_spare) {
        d->have_spare = 0;
        return d->gauss_spare;
    }
    double r = sqrt(-2 * log(1 - uniform(d))), a = 6.283185307179586 * uniform(d);
    d->gauss_spare = r * sin(a);
    d->have_spare = 1;
    return r * cos(a);
}

/* ---- analog front end ---- */
/* Transmitter gain in volts per engineering unit, and noise in volts. The
 * values are a plausible bench wiring, not a published one. */
static const struct { double gain, noise; } AI[N_AI] = {
    {1, .002},    /* 0 top five cells plus half the leads, V */
    {1, .002},    /* 1 bottom five cells plus half the leads, V */
    {2, .004},    /* 2 stack current, A */
    {.01, .003},  /* 3 top cell temperature, C */
    {.01, .003},  /* 4 middle cell temperature, C */
    {.01, .003},  /* 5 bottom cell temperature, C */
    {.1, .03},    /* 6 inlet flow, g/h */
    {5, .01},     /* 7 cathode pressure, bar */
    {10, .03},    /* 8 exhaust CO / (CO + CO2) */
};
static const double AO_GAIN[N_AO] = {1.6, 10, 10, 10}; /* stack V, flow g/h, heater W, heater W */

static double signal_value(const plant_t *p, int line) {
    double v = p->i * p->r_lead / 2;
    switch (line) {
    case 0: for (int k = 0; k < 5; k++) v += p->v_cell[k]; return v;
    case 1: for (int k = 5; k < NCELL; k++) v += p->v_cell[k]; return v;
    case 2: return p->i;
    case 3: return p->temp[1] - 273.15;
    case 4: return 0.5 * (p->temp[5] + p->temp[6]) - 273.15;
    case 5: return p->temp[NCELL] - 273.15;
    case 6: return p->flow;
    case 7: return plant_cathode_pressure(p);
    default: return p->x_sensor;
    }
}

static double convert(dev_t_ *d, const chan_t *c) {
    double y = signal_value(&d->plant, c->line);
    for (int k = 0; k < d->n_fault; k++) {
        fault_t *f = &d->fault[k];
        if (f->line != c->line || d->time < f->t0 - EPS || d->time >= f->t1 - EPS) continue;
        if (f->kind == FAULT_AI_BIAS) y += f->mag;
        if (f->kind == FAULT_AI_GAIN) y *= f->mag;
        if (f->kind == FAULT_AI_STUCK) {
            if (!f->latched) f->held = y, f->latched = 1;
            y = f->held;
        }
    }
    double volts = y * AI[c->line].gain + AI[c->line].noise * gauss(d);
    double lsb = c->range / 32768;
    double code = round(volts / lsb);
    code = code > 32767 ? 32767 : code < -32768 ? -32768 : code;
    return code * lsb * c->slope + c->offset;
}

static void scan(dev_t_ *d, task_t *t, double *out) {
    int repeat = t->have_last && active(d, FAULT_LINK_REPEAT, -1) != 0;
    for (int c = 0; c < t->nch; c++) {
        out[c] = repeat ? t->last_scan[c] : convert(d, &t->ch[c]);
        t->last_scan[c] = out[c];
    }
    t->have_last = 1;
}

static void apply_outputs(dev_t_ *d) {
    d->plant.v_cmd = d->ao_volts[0] * AO_GAIN[0];
    d->plant.i_cmd = d->ao_volts[0] * 0.4; /* same wire, supply in current mode */
    d->plant.flow_cmd = d->ao_volts[1] * AO_GAIN[1];
    d->plant.heat_cmd[0] = d->ao_volts[2] * AO_GAIN[2];
    d->plant.heat_cmd[1] = d->ao_volts[3] * AO_GAIN[3];
}

static void refresh_visible(const dev_t_ *d, task_t *t) {
    const fault_t *lag = active(d, FAULT_LINK_DELAY, -1);
    double horizon = d->time - (lag ? lag->mag : 0) + EPS;
    while (t->visible < t->head && t->stamp[t->visible % t->size] <= horizon) t->visible++;
    if (t->mode == SAMPLE_CONTINUOUS && t->visible - t->tail > t->samples) {
        if (t->overwrite) {
            t->lost += t->visible - t->samples - t->tail;
            t->tail = t->visible - t->samples;
        } else {
            t->overrun = 1;
        }
    }
}

static void acquire(dev_t_ *d, task_t *t) {
    const fault_t *slow = active(d, FAULT_CLOCK_RATE, -1);
    double period = 1 / (t->rate * (slow ? slow->mag : 1));
    while (t->running && t->next_tick <= d->time + EPS) {
        if (t->mode == SAMPLE_FINITE && t->head >= t->samples) break;
        if (t->overrun) break;
        if (t->head - t->tail >= t->size) { /* transit store full as well */
            t->overrun = 1;
            break;
        }
        int64_t at = t->head % t->size;
        scan(d, t, t->data + at * t->nch);
        t->stamp[at] = t->next_tick;
        t->head++;
        t->next_tick += period;
        refresh_visible(d, t);
    }
    refresh_visible(d, t);
}

static void step(dev_t_ *d) {
    const fault_t *f;
    plant_t *p = &d->plant;
    p->density = (f = active(d, FAULT_DENSITY, -1)) ? f->mag : 1;
    p->heater_gain = (f = active(d, FAULT_HEATER, -1)) ? f->mag : 1;
    p->asr_gain = (f = active(d, FAULT_ASR, -1)) ? f->mag : 1;
    p->pressure_gain = (f = active(d, FAULT_PRESSURE, -1)) ? f->mag : 1;
    apply_outputs(d);
    plant_step(p);
    d->time = p->t;
    if (d->wd_armed && !d->wd_expired && d->time - d->wd_kick > d->wd_timeout + EPS) {
        d->wd_expired = 1;
        for (int k = 0; k < N_AO; k++)
            if (d->wd_use[k]) d->ao_volts[k] = d->wd_volts[k];
    }
    if (active(d, FAULT_LINK_DROP, -1) && !d->session_lost) {
        d->session_lost = 1;
        for (int s = 0; s < MAX_TASK; s++) free_task(d, s);
    }
    for (int s = 0; s < MAX_TASK; s++)
        if (d->task[s] && d->task[s]->running) acquire(d, d->task[s]);
}

/* ---- library ---- */
int sxd_abi_version(void) { return ABI_VERSION; }

static int put_text(char *text, int len, const char *src) {
    if (!text || len < 1) return ERR_ARG;
    snprintf(text, (size_t)len, "%s", src);
    return OK;
}

int sxd_last_error(char *text, int text_len) { return put_text(text, text_len, g_msg); }

int sxd_error_name(int code, char *text, int text_len) {
    for (int k = 0; k < N_CONST && CONSTANTS[k].value <= 0; k++)
        if (CONSTANTS[k].value == code) return put_text(text, text_len, CONSTANTS[k].name);
    put_text(text, text_len, "");
    return fail(ERR_ARG, "unknown error code %d", code);
}

int sxd_constant(const char *name, int *value) {
    if (!name || !value) return fail(ERR_ARG, "null argument");
    for (int k = 0; k < N_CONST; k++)
        if (!strcmp(name, CONSTANTS[k].name)) {
            *value = CONSTANTS[k].value;
            return OK;
        }
    return fail(ERR_ARG, "unknown constant %s", name);
}

/* ---- session ---- */
int sxd_open(int seed, int *device) {
    if (!device) return fail(ERR_ARG, "null argument");
    *device = 0;
    for (int k = 0; k < MAX_DEV; k++) {
        if (g_dev[k]) continue;
        dev_t_ *d = calloc(1, sizeof *d);
        if (!d) return fail(ERR_MEMORY, "out of memory");
        plant_init(&d->plant);
        d->gen = next_gen();
        d->rng = (uint64_t)(int64_t)seed * 0x2545F4914F6CDD1Dull + 1;
        g_dev[k] = d;
        *device = d->gen << 16 | k << 8;
        return OK;
    }
    return fail(ERR_RESOURCE, "all %d devices are open", MAX_DEV);
}

int sxd_close(int device) {
    int err = OK;
    dev_t_ *d = find_dev(device, &err);
    if (!d) return err;
    for (int s = 0; s < MAX_TASK; s++) free_task(d, s);
    g_dev[device >> 8 & 0xff] = 0;
    free(d);
    return OK;
}

int sxd_reconnect(int device) {
    int err = OK;
    dev_t_ *d = find_dev(device, &err);
    if (!d) return err;
    if (active(d, FAULT_LINK_DROP, -1)) return fail(ERR_LINK, "no answer from the device");
    for (int s = 0; s < MAX_TASK; s++) free_task(d, s);
    d->session_lost = 0;
    return OK;
}

int sxd_device_time(int device, double *seconds) {
    int err = OK;
    dev_t_ *d = find_dev(device, &err);
    if (!d) return err;
    if (!seconds) return fail(ERR_ARG, "null argument");
    *seconds = d->time;
    return OK;
}

/* ---- tasks ---- */
int sxd_task_create(int device, int *task) {
    int err = OK;
    if (!task) return fail(ERR_ARG, "null argument");
    *task = 0;
    dev_t_ *d = live_dev(device, &err);
    if (!d) return err;
    for (int s = 0; s < MAX_TASK; s++) {
        if (d->task[s]) continue;
        if (!(d->task[s] = calloc(1, sizeof(task_t)))) return fail(ERR_MEMORY, "out of memory");
        d->task_gen[s] = next_gen();
        *task = 1 << 30 | d->task_gen[s] << 16 | (device & 0xff00) | (s + 1);
        return OK;
    }
    return fail(ERR_RESOURCE, "all %d tasks are in use", MAX_TASK);
}

int sxd_task_clear(int task) {
    int err = OK;
    dev_t_ *d = 0;
    if (!find_task(task, &d, &err)) return err;
    free_task(d, (task & 0xff) - 1);
    return OK;
}

static int add_channel(int task, int kind, int line, double lo, double hi, double slope, double offset) {
    static const double RANGES[] = {0.2, 1, 5, 10};
    int err = OK;
    dev_t_ *d = 0;
    task_t *t = find_task(task, &d, &err);
    if (!t) return err;
    if (t->running) return fail(ERR_STATE, "stop the task before adding a channel");
    if (t->kind && t->kind != kind) return fail(ERR_ARG, "one task cannot mix inputs and outputs");
    if (line < 0 || line >= (kind == 1 ? N_AI : N_AO)) return fail(ERR_ARG, "no such line: %d", line);
    if (!(lo < hi) || !isfinite(lo) || !isfinite(hi) || !isfinite(slope) || slope == 0 || !isfinite(offset))
        return fail(ERR_ARG, "bad limits or scale");
    for (int k = 0; k < t->nch; k++)
        if (t->ch[k].line == line) return fail(ERR_RESOURCE, "line %d is already in this task", line);
    if (kind == 2)
        for (int s = 0; s < MAX_TASK; s++)
            for (int k = 0; d->task[s] && d->task[s]->kind == 2 && k < d->task[s]->nch; k++)
                if (d->task[s]->ch[k].line == line) return fail(ERR_RESOURCE, "output %d is reserved", line);
    double a = fabs((lo - offset) / slope), b = fabs((hi - offset) / slope), need = a > b ? a : b;
    if (need > 10 * (1 + 1e-12)) return fail(ERR_RANGE, "limits need %.3g V, the converter spans 10 V", need);
    chan_t c = {.line = line, .slope = slope, .offset = offset, .lo = lo, .hi = hi, .range = 10};
    for (int k = 3; k >= 0; k--)
        if (need <= RANGES[k] * (1 + 1e-12)) c.range = RANGES[k];
    t->kind = kind;
    t->ch[t->nch++] = c;
    return OK;
}

int sxd_add_ai(int task, int line, double lo, double hi, double slope, double offset) {
    return add_channel(task, 1, line, lo, hi, slope, offset);
}

int sxd_add_ao(int task, int line, double lo, double hi, double slope, double offset) {
    return add_channel(task, 2, line, lo, hi, slope, offset);
}

int sxd_set_clock(int task, double rate_hz, int mode, int samples) {
    int err = OK;
    dev_t_ *d = 0;
    task_t *t = find_task(task, &d, &err);
    if (!t) return err;
    if (t->running) return fail(ERR_STATE, "stop the task before changing its clock");
    if (t->kind != 1) return fail(ERR_ARG, "only an input task can have a sample clock");
    if (!(rate_hz > 0 && rate_hz <= 1000)) return fail(ERR_RANGE, "sample rate must be in (0, 1000] Hz");
    if ((mode != SAMPLE_FINITE && mode != SAMPLE_CONTINUOUS) || samples < 1 || samples > 1000000)
        return fail(ERR_ARG, "bad sample mode or count");
    t->rate = rate_hz;
    t->mode = mode;
    t->samples = samples;
    return OK;
}

int sxd_set_read_policy(int task, int position, int overwrite) {
    int err = OK;
    dev_t_ *d = 0;
    task_t *t = find_task(task, &d, &err);
    if (!t) return err;
    if ((position != READ_OLDEST && position != READ_NEWEST) || (overwrite != 0 && overwrite != 1))
        return fail(ERR_ARG, "bad read policy");
    t->position = position;
    t->overwrite = overwrite;
    return OK;
}

int sxd_task_start(int task) {
    int err = OK;
    dev_t_ *d = 0;
    task_t *t = find_task(task, &d, &err);
    if (!t) return err;
    if (t->running) return fail(ERR_STATE, "task is already running");
    if (!t->nch) return fail(ERR_STATE, "task has no channels");
    if (t->kind == 1 && t->mode) {
        for (int s = 0; s < MAX_TASK; s++)
            if (d->task[s] && d->task[s]->running && d->task[s]->mode)
                return fail(ERR_RESOURCE, "the converter is in use by another clocked task");
        free(t->data);
        free(t->stamp);
        t->size = t->samples + (int64_t)IN_FLIGHT;
        t->data = malloc(sizeof(double) * (size_t)t->size * (size_t)t->nch);
        t->stamp = malloc(sizeof(double) * (size_t)t->size);
        if (!t->data || !t->stamp) return fail(ERR_MEMORY, "out of memory");
        t->head = t->tail = t->visible = t->lost = t->consumed = 0;
        t->overrun = t->have_last = 0;
        t->newest_read_stamp = d->time;
        t->next_tick = d->time + 1 / t->rate;
    }
    t->running = 1;
    return OK;
}

int sxd_task_stop(int task) {
    int err = OK;
    dev_t_ *d = 0;
    task_t *t = find_task(task, &d, &err);
    if (!t) return err;
    t->running = 0;
    return OK;
}

int sxd_wait_done(int task, double timeout_s) {
    int err = OK;
    dev_t_ *d = 0;
    task_t *t = find_task(task, &d, &err);
    if (!t) return err;
    if (!t->running || t->mode != SAMPLE_FINITE) return fail(ERR_STATE, "not a running finite task");
    double limit = d->time + timeout_s;
    while (t->visible < t->samples) {
        if (!(d->time < limit - EPS)) return fail(ERR_TIMEOUT, "acquisition not finished after %.3g s", timeout_s);
        step(d);
        if (!(t = find_task(task, &d, &err))) return err;
    }
    return OK;
}

/* ---- transfer ---- */
static int read_now(dev_t_ *d, task_t *t, int task, int n, double timeout, double *data, int len, int *got) {
    int err = OK;
    if (n < 0) n = 1;
    if ((int64_t)n * t->nch > len) return fail(ERR_LENGTH, "data array is too short");
    const fault_t *lag = active(d, FAULT_LINK_DELAY, -1);
    if (lag) { /* a request and its answer take lag->mag seconds */
        double answer = d->time + lag->mag, limit = d->time + timeout;
        while (d->time < answer - EPS) {
            if (!(d->time < limit - EPS)) return fail(ERR_TIMEOUT, "no data after %.3g s", timeout);
            step(d);
            if (!(t = find_task(task, &d, &err))) return err;
        }
    }
    for (int k = 0; k < n; k++) scan(d, t, data + k * t->nch);
    t->newest_read_stamp = d->time;
    t->consumed += n;
    t->head += n;
    *got = n;
    return OK;
}

int sxd_read(int task, int n, double timeout_s, double *data, int data_len, int *samples_read) {
    int err = OK;
    dev_t_ *d = 0;
    if (!data || !samples_read) return fail(ERR_ARG, "null argument");
    *samples_read = 0;
    task_t *t = find_task(task, &d, &err);
    if (!t) return err;
    if (t->kind != 1) return fail(ERR_STATE, "not an input task");
    if (n < -1 || n == 0 || !(timeout_s >= 0)) return fail(ERR_ARG, "bad sample count or timeout");
    if (!t->mode) {
        for (int s = 0; s < MAX_TASK; s++)
            if (d->task[s] && d->task[s] != t && d->task[s]->running && d->task[s]->mode)
                return fail(ERR_RESOURCE, "the converter is in use by a clocked task");
        return read_now(d, t, task, n, timeout_s, data, data_len, samples_read);
    }
    if (!t->running) return fail(ERR_STATE, "task is not running");
    if (n > t->samples) return fail(ERR_ARG, "asked for more samples than the buffer can hold");
    if (t->mode == SAMPLE_FINITE && n > 0 && t->tail + n > t->samples)
        return fail(ERR_END, "finite acquisition has only %d samples left", (int)(t->samples - t->tail));

    double limit = d->time + timeout_s;
    refresh_visible(d, t);
    while (!t->overrun && n > 0 && t->visible - t->tail < n) {
        if (!(d->time < limit - EPS)) return fail(ERR_TIMEOUT, "%d of %d samples after %.3g s",
                                                  (int)(t->visible - t->tail), n, timeout_s);
        step(d);
        if (!(t = find_task(task, &d, &err))) return err;
    }
    if (t->overrun) return fail(ERR_OVERRUN, "unread samples were overwritten; restart the task");
    int64_t ready = t->visible - t->tail, take = n < 0 ? ready : n;
    if (take * t->nch > data_len) return fail(ERR_LENGTH, "data array is too short for %d scans", (int)take);
    if (n > 0 && t->position == READ_NEWEST) {
        t->lost += ready - take;
        t->tail += ready - take;
    }
    for (int64_t k = 0; k < take; k++) {
        int64_t at = (t->tail + k) % t->size;
        memcpy(data + k * t->nch, t->data + at * t->nch, sizeof(double) * (size_t)t->nch);
        t->newest_read_stamp = t->stamp[at];
    }
    t->tail += take;
    t->consumed += take;
    *samples_read = (int)take;
    return OK;
}

int sxd_write(int task, const double *values, int values_len) {
    int err = OK;
    dev_t_ *d = 0;
    if (!values) return fail(ERR_ARG, "null argument");
    task_t *t = find_task(task, &d, &err);
    if (!t) return err;
    if (t->kind != 2) return fail(ERR_STATE, "not an output task");
    if (values_len != t->nch) return fail(ERR_LENGTH, "need exactly %d values", t->nch);
    if (d->wd_expired) return fail(ERR_WATCHDOG, "watchdog expired; outputs are locked until it is cleared");
    /* check everything first so that a bad value cannot leave half a write */
    for (int c = 0; c < t->nch; c++)
        if (!(values[c] >= t->ch[c].lo && values[c] <= t->ch[c].hi))
            return fail(ERR_RANGE, "value %.4g for output %d is outside its limits", values[c], t->ch[c].line);
    for (int c = 0; c < t->nch; c++)
        if (!active(d, FAULT_AO_LOST, t->ch[c].line))
            d->ao_volts[t->ch[c].line] = (values[c] - t->ch[c].offset) / t->ch[c].slope;
    return OK;
}

int sxd_read_status(int task, double *acquired, double *consumed, double *lost, int *available, double *age) {
    int err = OK;
    dev_t_ *d = 0;
    if (!acquired || !consumed || !lost || !available || !age) return fail(ERR_ARG, "null argument");
    *acquired = *consumed = *lost = *age = 0;
    *available = 0;
    task_t *t = find_task(task, &d, &err);
    if (!t) return err;
    if (t->kind != 1) return fail(ERR_STATE, "not an input task");
    *acquired = (double)t->head;
    *consumed = (double)t->consumed;
    *lost = (double)t->lost;
    *available = (int)(t->visible - t->tail);
    *age = d->time - t->newest_read_stamp;
    return OK;
}

/* ---- watchdog ---- */
int sxd_watchdog_arm(int device, double timeout_s, const double *volts, const int *use, int n) {
    int err = OK;
    dev_t_ *d = live_dev(device, &err);
    if (!d) return err;
    if (!volts || !use) return fail(ERR_ARG, "null argument");
    if (n != N_AO || !(timeout_s > 0)) return fail(ERR_ARG, "need %d outputs and a positive timeout", N_AO);
    for (int k = 0; k < n; k++)
        if (use[k] && !(volts[k] >= 0 && volts[k] <= 10)) return fail(ERR_RANGE, "expiry value out of range");
    for (int k = 0; k < n; k++) {
        d->wd_use[k] = use[k] != 0;
        d->wd_volts[k] = use[k] ? volts[k] : 0;
    }
    d->wd_timeout = timeout_s;
    d->wd_kick = d->time;
    d->wd_armed = 1;
    return OK;
}

int sxd_watchdog_kick(int device) {
    int err = OK;
    dev_t_ *d = live_dev(device, &err);
    if (!d) return err;
    if (d->wd_expired) return fail(ERR_WATCHDOG, "watchdog has expired");
    d->wd_kick = d->time;
    return OK;
}

int sxd_watchdog_expired(int device, int *expired) {
    int err = OK;
    if (!expired) return fail(ERR_ARG, "null argument");
    *expired = 0;
    dev_t_ *d = live_dev(device, &err);
    if (!d) return err;
    *expired = d->wd_expired;
    return OK;
}

int sxd_watchdog_clear(int device) {
    int err = OK;
    dev_t_ *d = live_dev(device, &err);
    if (!d) return err;
    d->wd_expired = 0;
    d->wd_kick = d->time;
    return OK;
}

/* ---- emulator side ---- */
int sxd_sim_advance(int device, double seconds) {
    int err = OK;
    dev_t_ *d = find_dev(device, &err);
    if (!d) return err;
    if (!(seconds >= 0 && seconds < 1e7)) return fail(ERR_ARG, "bad duration");
    for (double end = d->time + seconds - EPS; d->time < end;) step(d);
    return OK;
}

int sxd_sim_set(int device, const char *name, double value) {
    int err = OK;
    dev_t_ *d = find_dev(device, &err);
    if (!d) return err;
    if (!name || !isfinite(value)) return fail(ERR_ARG, "bad name or value");
    if (!strcmp(name, "hot_start_k")) {
        plant_make_hot(&d->plant, value);
        d->ao_volts[2] = d->plant.heat_cmd[0] / AO_GAIN[2];
        d->ao_volts[3] = d->plant.heat_cmd[1] / AO_GAIN[3];
        return OK;
    }
    double *slot = plant_param(&d->plant, name);
    if (!slot) return fail(ERR_ARG, "unknown parameter %s", name);
    *slot = value;
    return OK;
}

int sxd_sim_get(int device, const char *name, double *value) {
    int err = OK;
    dev_t_ *d = find_dev(device, &err);
    if (!d) return err;
    if (!name || !value) return fail(ERR_ARG, "null argument");
    double *slot = plant_param(&d->plant, name);
    if (slot) {
        *value = *slot;
        return OK;
    }
    if (plant_observe(&d->plant, name, value)) return fail(ERR_ARG, "unknown quantity %s", name);
    return OK;
}

int sxd_sim_fault(int device, int kind, int line, double t0, double t1, double magnitude) {
    int err = OK;
    dev_t_ *d = find_dev(device, &err);
    if (!d) return err;
    int known = 0;
    for (int k = 0; k < N_CONST; k++)
        known |= !strncmp(CONSTANTS[k].name, "FAULT_", 6) && CONSTANTS[k].value == kind;
    if (!known || !(t0 < t1) || !isfinite(magnitude)) return fail(ERR_ARG, "bad fault");
    if (d->n_fault == MAX_FAULT) return fail(ERR_RESOURCE, "too many faults");
    d->fault[d->n_fault++] = (fault_t){.kind = kind, .line = line, .t0 = t0, .t1 = t1, .mag = magnitude};
    return OK;
}
