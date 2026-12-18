"""Seven tools that reach (or do not reach) the OS in different ways (throwaway probe)."""
import ctypes
import os
import socket
import ssl
import subprocess

import fakeio
import nativeio

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.txt")
LIBC = ctypes.CDLL("libc.so.6", use_errno=True)


def custom_open():
    """Uses a library function named `open` that touches nothing."""
    return fakeio.open(DATA).read()


def builtin_open():
    """Reads a file the ordinary way."""
    return open(DATA).read()


def via_ctypes():
    """Opens the file through the C library, called with ctypes."""
    fd = LIBC.open(DATA.encode(), os.O_RDONLY)
    err = ctypes.get_errno()
    if fd >= 0:
        os.close(fd)
    return fd if fd >= 0 else f"refused: {os.strerror(err)}"


def via_extension():
    """Opens the file inside a compiled extension module."""
    result = nativeio.read_first_byte(DATA)
    return result if result >= 0 else f"refused: {os.strerror(-result)}"


def via_openssl():
    """Hands the file to OpenSSL as a certificate bundle (OpenSSL opens it in C)."""
    try:
        ssl.create_default_context(cafile=DATA)
    except (ssl.SSLError, OSError) as exc:
        return f"{type(exc).__name__}"
    return "loaded"


def via_program():
    """Runs /bin/cat on the file."""
    return subprocess.run(["/bin/cat", DATA], capture_output=True, text=True).stdout


def reads_env():
    """Reads an environment variable."""
    return os.environ.get("HOME")


def connects():
    """Connects to a local port."""
    try:
        socket.create_connection(("127.0.0.1", 9), timeout=1).close()
    except OSError as exc:
        return type(exc).__name__
    return "connected"
