# SPDX-License-Identifier: GPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 OesusDevelopmentStudios

"""Cuts the current process off from the network, whatever the libraries it loads try: the tagger needs none, and
onnxruntime reports its use to Microsoft unless told not to."""

import ctypes
import errno
import platform
import socket
import struct
from dataclasses import dataclass

_PR_SET_SECCOMP = 22
_PR_SET_NO_NEW_PRIVS = 38
_SECCOMP_MODE_FILTER = 2
_IO_URING_SETUP = 425  # on every processor; through it a program could open sockets without calling socket()
_X32_CALLS = 0x40000000  # x86's second set of call numbers

# Instructions of the kernel's packet filter language, in which system call filters are written
_LOAD, _JUMP_IF_EQUAL, _JUMP_IF_AT_LEAST, _RETURN = 0x20, 0x15, 0x35, 0x06
_CALL_NUMBER_AT, _ARCHITECTURE_AT = 0, 4  # offsets in the kernel's seccomp_data
_ALLOW, _REFUSE, _KILL_PROCESS = 0x7FFF0000, 0x00050000 | errno.EACCES, 0x80000000


@dataclass(frozen=True)
class _Processor:
    architecture: int  # as the kernel names it (AUDIT_ARCH_…)
    socket_call: int


_PROCESSORS = {"x86_64": _Processor(0xC000003E, 41), "aarch64": _Processor(0xC00000B7, 198)}


class NetworkLockFailed(Exception):
    """The message says why."""


def refuse_network() -> None:
    """From now on this process, its later threads and its children cannot open a socket of any kind; it cannot be
    undone. Call it before starting threads. Raises NetworkLockFailed."""
    processor = _PROCESSORS.get(platform.machine())
    if processor is None:
        raise NetworkLockFailed(f"no network lock for the processor {platform.machine()}")

    _install(_filter(processor))
    try:
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM).close()
    except PermissionError:
        return

    raise NetworkLockFailed("the kernel accepted the network lock but still opens sockets")


def _filter(processor: _Processor) -> bytes:
    """A jump skips so many of the following instructions if true, and so many if not."""
    program = [
        (_LOAD, 0, 0, _ARCHITECTURE_AT),
        (_JUMP_IF_EQUAL, 1, 0, processor.architecture),
        (_RETURN, 0, 0, _KILL_PROCESS),  # a 32-bit call, whose numbers mean something else
        (_LOAD, 0, 0, _CALL_NUMBER_AT),
        (_JUMP_IF_AT_LEAST, 2, 0, _X32_CALLS),
        (_JUMP_IF_EQUAL, 1, 0, processor.socket_call),
        (_JUMP_IF_EQUAL, 0, 1, _IO_URING_SETUP),
        (_RETURN, 0, 0, _REFUSE),
        (_RETURN, 0, 0, _ALLOW),
    ]
    return b"".join(struct.pack("HBBI", *instruction) for instruction in program)


def _install(program: bytes) -> None:
    instructions = ctypes.create_string_buffer(program, len(program))
    count = len(program) // struct.calcsize("HBBI")
    description = ctypes.create_string_buffer(struct.pack("HP", count, ctypes.addressof(instructions)))
    library = ctypes.CDLL(None, use_errno=True)
    library.prctl.argtypes = [ctypes.c_int, *[ctypes.c_ulong] * 4]
    # A process without extra rights may only filter its calls once it gives up gaining any.
    if library.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
        raise NetworkLockFailed(f"the kernel refuses no_new_privs: errno {ctypes.get_errno()}")

    if library.prctl(_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER, ctypes.addressof(description), 0, 0) != 0:
        raise NetworkLockFailed(f"the kernel refuses the system call filter: errno {ctypes.get_errno()}")
