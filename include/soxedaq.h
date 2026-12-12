/* soxedaq.h - C ABI of a virtual data-acquisition device wired to an emulated
 * solid-oxide CO2 electrolysis stack.
 *
 * The header is restricted on purpose so that MATLAB's loadlibrary should be
 * able to parse it: arguments are int, double, or a single-level pointer to
 * int, double or char; no structs, no callbacks, no varargs, no pointer to
 * pointer, no types from other headers. tests/test_abi.py enforces that and
 * generates the Python binding from this file, so the two cannot drift apart.
 * It has never been loaded by MATLAB.
 *
 * Rules for every function except sxd_abi_version:
 *   returns 0 on success and a negative code on failure;
 *   on failure every output argument is either untouched or zeroed;
 *   sxd_last_error gives a sentence about the most recent failure.
 * Handles are positive ints that carry a generation count, so a handle kept
 * after a disconnect or a clear is reported as stale and never aliases a new
 * object. The library is not thread safe.
 *
 * Time is virtual. It moves only inside sxd_sim_advance and inside a read or
 * wait that blocks. */
#ifndef SOXEDAQ_H
#define SOXEDAQ_H

/* ---- library ---- */
int sxd_abi_version(void);
int sxd_last_error(char *text, int text_len);
int sxd_error_name(int code, char *text, int text_len);
/* A caller that loads the library at run time cannot see #define values, so
 * constants go by name. */
int sxd_constant(const char *name, int *value);

/* ---- device session ---- */
int sxd_open(int seed, int *device);
int sxd_close(int device);
/* After a link drop the old task handles are dead. This starts a new session
 * on the same running hardware: outputs and plant state are kept. */
int sxd_reconnect(int device);
int sxd_device_time(int device, double *seconds);

/* ---- tasks and channels ---- */
int sxd_task_create(int device, int *task);
int sxd_task_clear(int task);
/* Units = volts * slope + offset. min and max are in scaled units and choose
 * the converter range; a signal outside that range clips silently. */
int sxd_add_ai(int task, int line, double min, double max, double slope, double offset);
int sxd_add_ao(int task, int line, double min, double max, double slope, double offset);
/* mode: SAMPLE_FINITE or SAMPLE_CONTINUOUS. For FINITE, samples is the total
 * per channel. For CONTINUOUS it is the host buffer size per channel. Without
 * this call a task is on-demand: each read converts at once. */
int sxd_set_clock(int task, double rate_hz, int mode, int samples);
/* position: READ_OLDEST or READ_NEWEST. overwrite: 0 makes an overrun a
 * sticky error, 1 drops the oldest samples and counts them. */
int sxd_set_read_policy(int task, int position, int overwrite);
int sxd_task_start(int task);
int sxd_task_stop(int task);
int sxd_wait_done(int task, double timeout_s);

/* ---- transfer ---- */
/* Reads samples_per_channel scans, or everything available when it is -1.
 * Data are interleaved by channel. All or nothing: on timeout no sample is
 * consumed and samples_read is 0. */
int sxd_read(int task, int samples_per_channel, double timeout_s, double *data, int data_len, int *samples_read);
int sxd_write(int task, const double *values, int values_len);
/* newest_age_s is measured from the time stamp of the newest delivered
 * sample. It cannot reveal a link that repeats old data with new stamps. */
int sxd_read_status(int task, double *acquired, double *consumed, double *lost, int *available, double *newest_age_s);

/* ---- device-side watchdog ---- */
/* If no kick arrives for timeout_s the device itself drives each analog output
 * to its expiry value (volts) and refuses writes until the watchdog is
 * cleared. An output with use[i] == 0 holds its last value. */
int sxd_watchdog_arm(int device, double timeout_s, const double *volts, const int *use, int n);
int sxd_watchdog_kick(int device);
int sxd_watchdog_expired(int device, int *expired);
int sxd_watchdog_clear(int device);

/* ---- emulator side: not part of a driver, used by tests and studies ---- */
int sxd_sim_advance(int device, double seconds);
int sxd_sim_set(int device, const char *name, double value);
int sxd_sim_get(int device, const char *name, double *value);
/* Active for t0 <= t < t1. line is an AI or AO number where that applies. */
int sxd_sim_fault(int device, int kind, int line, double t0, double t1, double magnitude);

#endif
