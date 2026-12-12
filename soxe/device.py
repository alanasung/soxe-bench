"""Python side of the driver ABI. Signatures are generated from the C header."""

from __future__ import annotations

import ctypes
import re
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
HEADER = ROOT / "include" / "soxedaq.h"
LIBRARY = ROOT / "build" / f"libsoxedaq.{'dylib' if sys.platform == 'darwin' else 'so'}"

_TYPES = {
    "int": ctypes.c_int,
    "double": ctypes.c_double,
    "const char *": ctypes.c_char_p,
    "char *": ctypes.c_char_p,
    "int *": ctypes.POINTER(ctypes.c_int),
    "const int *": ctypes.POINTER(ctypes.c_int),
    "double *": ctypes.POINTER(ctypes.c_double),
    "const double *": ctypes.POINTER(ctypes.c_double),
}


def parse_header(text: str) -> dict[str, list[tuple[str, str]]]:
    """Return {function: [(type, argument name), ...]}. Any type outside the
    table above raises KeyError when it is bound."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"^\s*#.*$", "", text, flags=re.M)
    out = {}
    for statement in filter(None, (s.strip() for s in text.split(";"))):
        m = re.fullmatch(r"int\s+(sxd_\w+)\s*\((.*)\)", statement, flags=re.S)
        if not m:
            raise ValueError(f"not a plain int prototype: {statement!r}")
        args = []
        for arg in m.group(2).split(","):
            arg = " ".join(arg.split())
            if arg == "void":
                continue
            a = re.fullmatch(r"(.*?[\s*])(\w+)", arg)
            if not a:
                raise ValueError(f"cannot parse argument {arg!r}")
            args.append((a.group(1).strip(), a.group(2)))
        out[m.group(1)] = args
    return out


def load() -> ctypes.CDLL:
    lib = ctypes.CDLL(str(LIBRARY))
    for name, args in parse_header(HEADER.read_text()).items():
        fn = getattr(lib, name)
        fn.restype = ctypes.c_int
        fn.argtypes = [_TYPES[kind] for kind, _ in args]
    return lib


LIB = load()


class DaqError(RuntimeError):
    def __init__(self, code: int):
        name, text = ctypes.create_string_buffer(64), ctypes.create_string_buffer(256)
        LIB.sxd_last_error(text, 256)
        LIB.sxd_error_name(code, name, 64)
        self.code, self.name = code, name.value.decode()
        super().__init__(f"{self.name}: {text.value.decode()}")


def check(code: int) -> None:
    if code:
        raise DaqError(code)


def constant(name: str) -> int:
    out = ctypes.c_int()
    check(LIB.sxd_constant(name.encode(), out))
    return out.value


class Device:
    """A device session. Emulator-only calls are prefixed sim_."""

    def __init__(self, seed: int = 0):
        handle = ctypes.c_int()
        check(LIB.sxd_open(seed, handle))
        self.handle = handle.value

    def __enter__(self) -> Device:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        if self.handle:
            check(LIB.sxd_close(self.handle))
            self.handle = 0

    def reconnect(self) -> None:
        check(LIB.sxd_reconnect(self.handle))

    @property
    def time(self) -> float:
        out = ctypes.c_double()
        check(LIB.sxd_device_time(self.handle, out))
        return out.value

    def task(self) -> Task:
        return Task(self)

    def arm_watchdog(self, timeout: float, expiry_volts: list[float | None]) -> None:
        n = len(expiry_volts)
        volts = (ctypes.c_double * n)(*[v or 0.0 for v in expiry_volts])
        use = (ctypes.c_int * n)(*[v is not None for v in expiry_volts])
        check(LIB.sxd_watchdog_arm(self.handle, timeout, volts, use, n))

    def kick(self) -> None:
        check(LIB.sxd_watchdog_kick(self.handle))

    def watchdog_expired(self) -> bool:
        out = ctypes.c_int()
        check(LIB.sxd_watchdog_expired(self.handle, out))
        return bool(out.value)

    def clear_watchdog(self) -> None:
        check(LIB.sxd_watchdog_clear(self.handle))

    def sim_advance(self, seconds: float) -> None:
        check(LIB.sxd_sim_advance(self.handle, seconds))

    def sim_set(self, **values: float) -> None:
        for name, value in values.items():
            check(LIB.sxd_sim_set(self.handle, name.encode(), value))

    def sim_get(self, name: str) -> float:
        out = ctypes.c_double()
        check(LIB.sxd_sim_get(self.handle, name.encode(), out))
        return out.value

    def sim_fault(self, kind: str, t0: float, t1: float = 1e9, magnitude: float = 0.0, line: int = 0) -> None:
        check(LIB.sxd_sim_fault(self.handle, constant(f"FAULT_{kind}"), line, t0, t1, magnitude))


class Task:
    def __init__(self, device: Device):
        handle = ctypes.c_int()
        check(LIB.sxd_task_create(device.handle, handle))
        self.handle, self.channels = handle.value, 0

    def add_ai(self, line: int, lo: float, hi: float, slope: float = 1.0, offset: float = 0.0) -> None:
        check(LIB.sxd_add_ai(self.handle, line, lo, hi, slope, offset))
        self.channels += 1

    def add_ao(self, line: int, lo: float, hi: float, slope: float = 1.0, offset: float = 0.0) -> None:
        check(LIB.sxd_add_ao(self.handle, line, lo, hi, slope, offset))
        self.channels += 1

    def clock(self, rate: float, mode: str, samples: int) -> None:
        check(LIB.sxd_set_clock(self.handle, rate, constant(f"SAMPLE_{mode}"), samples))

    def policy(self, position: str = "OLDEST", overwrite: bool = False) -> None:
        check(LIB.sxd_set_read_policy(self.handle, constant(f"READ_{position}"), int(overwrite)))

    def start(self) -> None:
        check(LIB.sxd_task_start(self.handle))

    def stop(self) -> None:
        check(LIB.sxd_task_stop(self.handle))

    def clear(self) -> None:
        check(LIB.sxd_task_clear(self.handle))

    def wait_done(self, timeout: float) -> None:
        check(LIB.sxd_wait_done(self.handle, timeout))

    def read(self, samples: int = -1, timeout: float = 1.0, room: int = 4096) -> np.ndarray:
        """Scans by channels."""
        size = (samples if samples > 0 else room) * max(self.channels, 1)
        data, got = np.empty(size), ctypes.c_int()
        pointer = data.ctypes.data_as(ctypes.POINTER(ctypes.c_double))
        check(LIB.sxd_read(self.handle, samples, timeout, pointer, size, got))
        return data[: got.value * self.channels].reshape(got.value, self.channels)

    def write(self, *values: float) -> None:
        check(LIB.sxd_write(self.handle, (ctypes.c_double * len(values))(*values), len(values)))

    def status(self) -> dict[str, float]:
        acquired, consumed, lost, age = (ctypes.c_double() for _ in range(4))
        available = ctypes.c_int()
        check(LIB.sxd_read_status(self.handle, acquired, consumed, lost, available, age))
        return {"acquired": acquired.value, "consumed": consumed.value, "lost": lost.value,
                "available": available.value, "age": age.value}
