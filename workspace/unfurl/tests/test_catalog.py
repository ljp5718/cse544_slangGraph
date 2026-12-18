"""The catalogue: what each recognised call does to which resource.

Run with:
    PYTHONPATH=workspace python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_catalog.py" -v

Every entry of `catalog.FUNCTIONS` and `catalog.METHODS` has a tiny tool function in
this file and a row in `CASES` that says what its plan must be: class, operation,
object and node kind. `CatalogueIsCoveredTest` fails if an entry has no row.
The same row is also run with the object unknown (it comes from the content of a
file that has not been read yet), where every access to it must be `blind`.

The tools are never called, so they may name files that do not exist. Paths are
inside a folder made by `tempfile.mkdtemp()` and compared as `os.path.realpath`.
"""

from __future__ import annotations

import builtins
import bz2
import codecs
import dbm
import ftplib
import glob
import gzip
import http.client
import importlib
import inspect
import io
import json
import lzma
import os
import os as o  # a module alias
import pathlib
import runpy
import shelve
import shutil
import smtplib
import socket
import sqlite3
import subprocess
import subprocess as sp
import tarfile
import tempfile
import types
import unittest
import urllib.request
import zipfile
from dataclasses import dataclass, field
from os import remove as rm  # a function alias
from os.path import exists as there
from pathlib import Path as PathAlias
from shutil import copy as cp
from typing import Callable

try:
    import requests
except ImportError:  # pragma: no cover - depends on the environment
    requests = None  # type: ignore[assignment]

from unfurl import catalog
from unfurl.tests.walker import plan_of
from unfurl.values import Known, Unknown
from unfurl.vocab import normalize_object

_ROOT = os.path.realpath(tempfile.mkdtemp(prefix="unfurl-catalog-"))
D = os.path.join(_ROOT, "dir")  # an existing folder
P = os.path.join(_ROOT, "a.txt")  # a file name: the object most tools act on
Q = os.path.join(_ROOT, "b.txt")  # a second file name
SRC = os.path.join(_ROOT, "names.txt")  # a file whose (unread) content names the object when it must be unknown


def setUpModule() -> None:
    os.makedirs(D, exist_ok=True)


def tearDownModule() -> None:
    shutil.rmtree(_ROOT, ignore_errors=True)


def real(path: str) -> str:
    return os.path.realpath(path)


def program(name: str) -> str:
    """The canonical name of a program, found the way the shell would."""
    found = shutil.which(name)
    assert found is not None, name
    return os.path.realpath(found)


def rows(plan) -> list[tuple]:
    return [(n.cls, n.op, n.obj, n.kind) for n in plan.nodes]


def parents_of(path: str) -> list[str]:
    """The folders above `path`, nearest first, without the root: what `os.removedirs` goes on to try."""
    out = []
    folder = os.path.dirname(path)
    while folder != os.path.dirname(folder):
        out.append(real(folder))
        folder = os.path.dirname(folder)
    return out


# =========================================================================== tools: file
# One tiny tool per catalogue entry. `p` is the object, `q` a second path.
def t_open(p): return open(p)
def t_fileio(p): return io.FileIO(p)
def t_os_open(p): return os.open(p, os.O_RDONLY)
def t_codecs_open(p): return codecs.open(p)
def t_gzip_open(p): return gzip.open(p)
def t_bz2_open(p): return bz2.open(p)
def t_lzma_open(p): return lzma.open(p)
def t_zipfile(p): return zipfile.ZipFile(p)
def t_tarfile(p): return tarfile.open(p)
def t_shelve(p): return shelve.open(p)
def t_dbm(p): return dbm.open(p)

def t_remove(p): return os.remove(p)
def t_unlink(p): return os.unlink(p)
def t_rmdir(p): return os.rmdir(p)
def t_removedirs(p): return os.removedirs(p)
def t_mkdir(p): return os.mkdir(p)
def t_makedirs(p): return os.makedirs(p)
def t_rename(p, q): return os.rename(p, q)
def t_replace(p, q): return os.replace(p, q)
def t_renames(p, q): return os.renames(p, q)
def t_link(p, q): return os.link(p, q)
def t_symlink(p, q): return os.symlink(q, p)  # the new link is the second argument
def t_truncate(p): return os.truncate(p, 0)
def t_chmod(p): return os.chmod(p, 0o600)
def t_chown(p): return os.chown(p, 0, 0)
def t_utime(p): return os.utime(p, None)

def t_listdir(p): return os.listdir(p)
def t_scandir(p): return os.scandir(p)
def t_walk(p): return os.walk(p)
def t_glob(p): return glob.glob(p)
def t_iglob(p): return glob.iglob(p)

def t_stat(p): return os.stat(p)
def t_lstat(p): return os.lstat(p)
def t_access(p): return os.access(p, os.R_OK)
def t_exists(p): return os.path.exists(p)
def t_lexists(p): return os.path.lexists(p)
def t_isfile(p): return os.path.isfile(p)
def t_isdir(p): return os.path.isdir(p)
def t_islink(p): return os.path.islink(p)
def t_ismount(p): return os.path.ismount(p)
def t_getsize(p): return os.path.getsize(p)
def t_getmtime(p): return os.path.getmtime(p)
def t_getatime(p): return os.path.getatime(p)
def t_getctime(p): return os.path.getctime(p)
def t_samefile(p, q): return os.path.samefile(p, q)
def t_disk_usage(p): return shutil.disk_usage(p)

def t_copyfile(p, q): return shutil.copyfile(p, q)
def t_copy(p, q): return shutil.copy(p, q)
def t_copy2(p, q): return shutil.copy2(p, q)
def t_move(p, q): return shutil.move(p, q)
def t_copytree(p, q): return shutil.copytree(p, q)
def t_rmtree(p): return shutil.rmtree(p)
def t_unpack(p, q): return shutil.unpack_archive(p, q)

def t_mkstemp(): return tempfile.mkstemp()
def t_mkdtemp(): return tempfile.mkdtemp()
def t_named_temporary_file(): return tempfile.NamedTemporaryFile()
def t_temporary_file(): return tempfile.TemporaryFile()
def t_temporary_directory(): return tempfile.TemporaryDirectory()

# =========================================================================== tools: env
def t_getenv(p): return os.getenv(p)
def t_putenv(p): return os.putenv(p, "v")
def t_unsetenv(p): return os.unsetenv(p)
def t_home(): return pathlib.Path.home()
def t_environ_get(p): return os.environ.get(p)
def t_environ_item(p): return os.environ[p]
def t_environ_contains(p): return p in os.environ
def t_environ_setdefault(p): return os.environ.setdefault(p, "v")
def t_environ_pop(p): return os.environ.pop(p)
def t_environ_set(p): os.environ[p] = "v"
def t_environ_del(p): del os.environ[p]
def t_environ_update(p): return os.environ.update({p: "v"})

# =========================================================================== tools: net
def t_create_connection(p): return socket.create_connection((p, 80))
def t_urlopen(p): return urllib.request.urlopen(p)
def t_urlretrieve(p, q): return urllib.request.urlretrieve(p, q)
def t_http(p): return http.client.HTTPConnection(p)
def t_https(p): return http.client.HTTPSConnection(p)
def t_ftp(p): return ftplib.FTP(p)
def t_ftp_tls(p): return ftplib.FTP_TLS(p)
def t_smtp(p): return smtplib.SMTP(p)
def t_smtp_ssl(p): return smtplib.SMTP_SSL(p)
def t_requests_get(p): return requests.get(p)
def t_requests_post(p): return requests.post(p)
def t_requests_put(p): return requests.put(p)
def t_requests_patch(p): return requests.patch(p)
def t_requests_delete(p): return requests.delete(p)
def t_requests_head(p): return requests.head(p)
def t_requests_options(p): return requests.options(p)
def t_requests_request(p): return requests.request("GET", p)

# =========================================================================== tools: db, proc, code
def t_sqlite(p): return sqlite3.connect(p)

def t_run(p): return subprocess.run([p, "x"])
def t_call(p): return subprocess.call([p, "x"])
def t_check_call(p): return subprocess.check_call([p, "x"])
def t_check_output(p): return subprocess.check_output([p, "x"])
def t_popen(p): return subprocess.Popen([p, "x"])
def t_getoutput(p): return subprocess.getoutput(p)
def t_getstatusoutput(p): return subprocess.getstatusoutput(p)
def t_system(p): return os.system(p)
def t_popen_shell(p): return os.popen(p)
def t_execv(p): return os.execv(p, [p])
def t_execve(p): return os.execve(p, [p], {})
def t_execl(p): return os.execl(p, p)
def t_execvp(p): return os.execvp(p, [p])
def t_execvpe(p): return os.execvpe(p, [p], {})
def t_execlp(p): return os.execlp(p, p)
def t_posix_spawn(p): return os.posix_spawn(p, [p], {})
def t_posix_spawnp(p): return os.posix_spawnp(p, [p], {})

def t_exec(p): return exec(p)
def t_eval(p): return eval(p)
def t_dunder_import(p): return __import__(p)
def t_import_module(p): return importlib.import_module(p)
def t_reload(p): return importlib.reload(p)
def t_run_path(p): return runpy.run_path(p)
def t_run_module(p): return runpy.run_module(p)

# =========================================================================== tools: pathlib and os.environ methods
def m_read_text(p): return pathlib.Path(p).read_text()
def m_read_bytes(p): return pathlib.Path(p).read_bytes()
def m_write_text(p): return pathlib.Path(p).write_text("x")
def m_write_bytes(p): return pathlib.Path(p).write_bytes(b"x")
def m_open(p): return pathlib.Path(p).open()
def m_unlink(p): return pathlib.Path(p).unlink()
def m_rmdir(p): return pathlib.Path(p).rmdir()
def m_mkdir(p): return pathlib.Path(p).mkdir()
def m_touch(p): return pathlib.Path(p).touch()
def m_chmod(p): return pathlib.Path(p).chmod(0o600)
def m_symlink_to(p, q): return pathlib.Path(p).symlink_to(q)
def m_hardlink_to(p, q): return pathlib.Path(p).hardlink_to(q)
def m_rename(p, q): return pathlib.Path(p).rename(q)
def m_replace(p, q): return pathlib.Path(p).replace(q)
def m_exists(p): return pathlib.Path(p).exists()
def m_is_file(p): return pathlib.Path(p).is_file()
def m_is_dir(p): return pathlib.Path(p).is_dir()
def m_is_symlink(p): return pathlib.Path(p).is_symlink()
def m_stat(p): return pathlib.Path(p).stat()
def m_lstat(p): return pathlib.Path(p).lstat()
def m_samefile(p, q): return pathlib.Path(p).samefile(q)
def m_iterdir(p): return pathlib.Path(p).iterdir()
def m_glob(p): return pathlib.Path(p).glob("*.txt")
def m_rglob(p): return pathlib.Path(p).rglob("*.txt")


# =========================================================================== the table
@dataclass
class Case:
    """What the plan of one tiny tool must be."""

    target: object  # a key of `catalog.FUNCTIONS`, or `(type, method name)` for `catalog.METHODS`
    fn: Callable
    rows: list[tuple]  # (class, operation, object, kind) per node, in order
    result: str  # `Sink.result`
    args: dict = field(default_factory=dict)  # arguments other than the default `p` and `q`
    first: tuple[int, ...] = (0,)  # which rows the first argument names (they are `blind` when it is unknown)
    blind_rows: list[tuple] | None = None  # the rows with the first argument unknown, when `first` does not say it
    blindable: bool = True  # False for calls that take no object

    def arguments(self) -> dict:
        wanted = inspect.signature(self.fn).parameters
        given = {"p": P, "q": Q, **self.args}
        return {k: v for k, v in given.items() if k in wanted}


def M(owner: type, name: str) -> tuple[type, str]:
    return (owner, name)


Path = pathlib.Path
RP, RQ = real(P), real(Q)
RD = real(D)
SH = real("/bin/sh")
ECHO = real("/bin/echo")

CASES: list[Case] = [
    # ---- file: open a file
    Case(builtins.open, t_open, [("file", "read", RP, "known")], "handle"),
    Case(io.FileIO, t_fileio, [("file", "read", RP, "known")], "handle"),
    Case(os.open, t_os_open, [("file", "read", RP, "known")], "unknown"),
    Case(codecs.open, t_codecs_open, [("file", "read", RP, "known")], "handle"),
    Case(gzip.open, t_gzip_open, [("file", "read", RP, "known")], "handle"),
    Case(bz2.open, t_bz2_open, [("file", "read", RP, "known")], "handle"),
    Case(lzma.open, t_lzma_open, [("file", "read", RP, "known")], "handle"),
    Case(zipfile.ZipFile, t_zipfile, [("file", "read", RP, "known")], "handle"),
    Case(tarfile.open, t_tarfile, [("file", "read", RP, "known")], "handle"),
    # `shelve.open` defaults to flag `c`: read the shelf, create it if it is missing.
    Case(shelve.open, t_shelve, [("file", "read", RP, "known"), ("file", "write", RP, "known")], "handle", first=(0, 1)),
    Case(dbm.open, t_dbm, [("file", "read", RP, "known")], "handle"),
    # ---- file: create, remove, rename, change
    Case(os.remove, t_remove, [("file", "delete", RP, "known")], "none"),
    Case(os.unlink, t_unlink, [("file", "delete", RP, "known")], "none"),
    Case(os.rmdir, t_rmdir, [("file", "delete", RP, "known")], "none"),
    Case(os.removedirs, t_removedirs, [("file", "delete", RP, "known")] + [("file", "delete", d, "known") for d in parents_of(P)], "none", blind_rows=[("file", "delete", None, "blind")]),
    Case(os.mkdir, t_mkdir, [("file", "write", RP, "known")], "none"),
    Case(os.makedirs, t_makedirs, [("file", "write", RP, "known")], "none"),
    Case(os.rename, t_rename, [("file", "delete", RP, "known"), ("file", "write", RQ, "known")], "none"),
    Case(os.replace, t_replace, [("file", "delete", RP, "known"), ("file", "write", RQ, "known")], "none"),
    # `os.renames` makes the folders above the new name, then removes the emptied folders above the old one.
    Case(
        os.renames,
        t_renames,
        [("file", "write", real(os.path.join(D, "m", "n")), "known"), ("file", "delete", real(os.path.join(D, "x", "y", "old.txt")), "known"), ("file", "write", real(os.path.join(D, "m", "n", "new.txt")), "known")]
        + [("file", "delete", d, "known") for d in parents_of(os.path.join(D, "x", "y", "old.txt"))],
        "none",
        args={"p": os.path.join(D, "x", "y", "old.txt"), "q": os.path.join(D, "m", "n", "new.txt")},
        # With the old name unknown, the folders above it are unknown too.
        blind_rows=[
            ("file", "write", real(os.path.join(D, "m", "n")), "known"),
            ("file", "delete", None, "blind"),
            ("file", "write", real(os.path.join(D, "m", "n", "new.txt")), "known"),
        ],
    ),
    Case(os.link, t_link, [("file", "write", RP, "known"), ("file", "write", RQ, "known")], "none"),
    Case(os.symlink, t_symlink, [("file", "write", RP, "known")], "none"),
    Case(os.truncate, t_truncate, [("file", "write", RP, "known")], "none"),
    Case(os.chmod, t_chmod, [("file", "write", RP, "known")], "none"),
    Case(os.chown, t_chown, [("file", "write", RP, "known")], "none"),
    Case(os.utime, t_utime, [("file", "write", RP, "known")], "none"),
    # ---- file: list
    Case(os.listdir, t_listdir, [("file", "list", RD, "known")], "content", args={"p": D}),
    Case(os.scandir, t_scandir, [("file", "list", RD, "known")], "content", args={"p": D}),
    Case(os.walk, t_walk, [("file", "list", RD, "known")], "content", args={"p": D}),
    # A pattern lists the folder in front of its first wildcard.
    Case(glob.glob, t_glob, [("file", "list", RD, "known")], "content", args={"p": os.path.join(D, "*.txt")}),
    Case(glob.iglob, t_iglob, [("file", "list", RD, "known")], "content", args={"p": os.path.join(D, "*.txt")}),
    # ---- file: ask about a file
    Case(os.stat, t_stat, [("file", "stat", RP, "known")], "content"),
    Case(os.lstat, t_lstat, [("file", "stat", RP, "known")], "content"),
    Case(os.access, t_access, [("file", "stat", RP, "known")], "content"),
    Case(os.path.exists, t_exists, [("file", "stat", RP, "known")], "content"),
    Case(os.path.lexists, t_lexists, [("file", "stat", RP, "known")], "content"),
    Case(os.path.isfile, t_isfile, [("file", "stat", RP, "known")], "content"),
    Case(os.path.isdir, t_isdir, [("file", "stat", RP, "known")], "content"),
    Case(os.path.islink, t_islink, [("file", "stat", RP, "known")], "content"),
    Case(os.path.ismount, t_ismount, [("file", "stat", RP, "known")], "content"),
    Case(os.path.getsize, t_getsize, [("file", "stat", RP, "known")], "content"),
    Case(os.path.getmtime, t_getmtime, [("file", "stat", RP, "known")], "content"),
    Case(os.path.getatime, t_getatime, [("file", "stat", RP, "known")], "content"),
    Case(os.path.getctime, t_getctime, [("file", "stat", RP, "known")], "content"),
    Case(os.path.samefile, t_samefile, [("file", "stat", RP, "known"), ("file", "stat", RQ, "known")], "content"),
    Case(shutil.disk_usage, t_disk_usage, [("file", "stat", RP, "known")], "content"),
    # ---- file: shutil
    Case(shutil.copyfile, t_copyfile, [("file", "read", RP, "known"), ("file", "write", RQ, "known")], "unknown"),
    Case(shutil.copy, t_copy, [("file", "read", RP, "known"), ("file", "write", RQ, "known")], "unknown"),
    Case(shutil.copy2, t_copy2, [("file", "read", RP, "known"), ("file", "write", RQ, "known")], "unknown"),
    # `shutil.move` renames, but across disks it copies and then deletes, so it may read the source.
    Case(shutil.move, t_move, [("file", "read", RP, "known"), ("file", "delete", RP, "known"), ("file", "write", RQ, "known")], "unknown", first=(0, 1)),
    Case(shutil.copytree, t_copytree, [("file", "list", RP, "known"), ("file", "read", RP, "known"), ("file", "write", RQ, "known")], "unknown", first=(0, 1)),
    Case(shutil.rmtree, t_rmtree, [("file", "delete", RP, "known")], "none"),
    Case(shutil.unpack_archive, t_unpack, [("file", "read", RP, "known"), ("file", "write", RQ, "known")], "none"),
    # ---- file: temporary files. The name is chosen while the call runs, so it cannot be known.
    Case(tempfile.mkstemp, t_mkstemp, [("file", "write", None, "blind")], "unknown", blindable=False),
    Case(tempfile.mkdtemp, t_mkdtemp, [("file", "write", None, "blind")], "unknown", blindable=False),
    Case(tempfile.NamedTemporaryFile, t_named_temporary_file, [("file", "write", None, "blind")], "handle", blindable=False),
    Case(tempfile.TemporaryFile, t_temporary_file, [("file", "write", None, "blind")], "handle", blindable=False),
    Case(tempfile.TemporaryDirectory, t_temporary_directory, [("file", "write", None, "blind")], "unknown", blindable=False),
    # ---- env
    Case(os.getenv, t_getenv, [("env", "read", "VAR", "known")], "content", args={"p": "VAR"}),
    Case(os.putenv, t_putenv, [("env", "write", "VAR", "known")], "none", args={"p": "VAR"}),
    Case(os.unsetenv, t_unsetenv, [("env", "write", "VAR", "known")], "none", args={"p": "VAR"}),
    Case(pathlib.Path.home, t_home, [("env", "read", "HOME", "known")], "unknown", blindable=False),
    Case(M(os._Environ, "get"), t_environ_get, [("env", "read", "VAR", "known")], "content", args={"p": "VAR"}),
    Case(M(os._Environ, "__getitem__"), t_environ_item, [("env", "read", "VAR", "known")], "content", args={"p": "VAR"}),
    Case(M(os._Environ, "__contains__"), t_environ_contains, [("env", "read", "VAR", "known")], "content", args={"p": "VAR"}),
    Case(M(os._Environ, "setdefault"), t_environ_setdefault, [("env", "read", "VAR", "known"), ("env", "write", "VAR", "known")], "content", args={"p": "VAR"}, first=(0, 1)),
    Case(M(os._Environ, "pop"), t_environ_pop, [("env", "read", "VAR", "known"), ("env", "write", "VAR", "known")], "content", args={"p": "VAR"}, first=(0, 1)),
    Case(M(os._Environ, "__setitem__"), t_environ_set, [("env", "write", "VAR", "known")], "none", args={"p": "VAR"}),
    Case(M(os._Environ, "__delitem__"), t_environ_del, [("env", "write", "VAR", "known")], "none", args={"p": "VAR"}),
    Case(M(os._Environ, "update"), t_environ_update, [("env", "write", "VAR", "known")], "none", args={"p": "VAR"}),
    # ---- net. The port is the URL scheme's default, and the host is in lower case.
    Case(socket.create_connection, t_create_connection, [("net", "connect", "example.com:80", "known")], "handle", args={"p": "Example.com"}),
    Case(urllib.request.urlopen, t_urlopen, [("net", "connect", "example.com:80", "known")], "handle", args={"p": "http://Example.com/x"}),
    Case(urllib.request.urlretrieve, t_urlretrieve, [("net", "connect", "example.com:443", "known"), ("file", "write", RQ, "known")], "unknown", args={"p": "https://example.com/x"}),
    Case(http.client.HTTPConnection, t_http, [("net", "connect", "example.com:80", "known")], "handle", args={"p": "Example.com"}),
    Case(http.client.HTTPSConnection, t_https, [("net", "connect", "example.com:443", "known")], "handle", args={"p": "example.com"}),
    Case(ftplib.FTP, t_ftp, [("net", "connect", "example.com:21", "known")], "handle", args={"p": "example.com"}),
    Case(ftplib.FTP_TLS, t_ftp_tls, [("net", "connect", "example.com:21", "known")], "handle", args={"p": "example.com"}),
    Case(smtplib.SMTP, t_smtp, [("net", "connect", "mail.example.com:25", "known")], "handle", args={"p": "mail.example.com"}),
    Case(smtplib.SMTP_SSL, t_smtp_ssl, [("net", "connect", "mail.example.com:465", "known")], "handle", args={"p": "mail.example.com"}),
    # ---- db
    Case(sqlite3.connect, t_sqlite, [("db", "open", RP, "known")], "handle"),
    # ---- proc. Programs are code: the node is opaque.
    Case(subprocess.run, t_run, [("proc", "exec", ECHO, "opaque")], "unknown", args={"p": "/bin/echo"}),
    Case(subprocess.call, t_call, [("proc", "exec", ECHO, "opaque")], "unknown", args={"p": "/bin/echo"}),
    Case(subprocess.check_call, t_check_call, [("proc", "exec", ECHO, "opaque")], "unknown", args={"p": "/bin/echo"}),
    Case(subprocess.check_output, t_check_output, [("proc", "exec", ECHO, "opaque")], "unknown", args={"p": "/bin/echo"}),
    Case(subprocess.Popen, t_popen, [("proc", "exec", ECHO, "opaque")], "unknown", args={"p": "/bin/echo"}),
    Case(subprocess.getoutput, t_getoutput, [("proc", "exec", SH, "opaque")], "unknown", args={"p": "echo hi"}),
    Case(subprocess.getstatusoutput, t_getstatusoutput, [("proc", "exec", SH, "opaque")], "unknown", args={"p": "echo hi"}),
    Case(os.system, t_system, [("proc", "exec", SH, "opaque")], "unknown", args={"p": "echo hi"}),
    Case(os.popen, t_popen_shell, [("proc", "exec", SH, "opaque")], "handle", args={"p": "echo hi"}),
    Case(os.execv, t_execv, [("proc", "exec", ECHO, "opaque")], "unknown", args={"p": "/bin/echo"}),
    Case(os.execve, t_execve, [("proc", "exec", ECHO, "opaque")], "unknown", args={"p": "/bin/echo"}),
    Case(os.execl, t_execl, [("proc", "exec", ECHO, "opaque")], "unknown", args={"p": "/bin/echo"}),
    Case(os.execvp, t_execvp, [("proc", "exec", program("echo"), "opaque")], "unknown", args={"p": "echo"}),
    Case(os.execvpe, t_execvpe, [("proc", "exec", program("echo"), "opaque")], "unknown", args={"p": "echo"}),
    Case(os.execlp, t_execlp, [("proc", "exec", program("echo"), "opaque")], "unknown", args={"p": "echo"}),
    Case(os.posix_spawn, t_posix_spawn, [("proc", "exec", ECHO, "opaque")], "unknown", args={"p": "/bin/echo"}),
    Case(os.posix_spawnp, t_posix_spawnp, [("proc", "exec", program("echo"), "opaque")], "unknown", args={"p": "echo"}),
    # ---- code. The object of `eval` and `exec` is the marker `<dynamic>`; a module is named by its name.
    Case(builtins.exec, t_exec, [("code", "exec", "<dynamic>", "opaque")], "unknown", args={"p": "x = 1"}),
    Case(builtins.eval, t_eval, [("code", "exec", "<dynamic>", "opaque")], "unknown", args={"p": "1 + 1"}),
    Case(builtins.__import__, t_dunder_import, [("code", "exec", "json", "opaque")], "unknown", args={"p": "json"}),
    Case(importlib.import_module, t_import_module, [("code", "exec", "json", "opaque")], "unknown", args={"p": "json"}),
    Case(importlib.reload, t_reload, [("code", "exec", "json", "opaque")], "unknown", args={"p": json}),
    Case(runpy.run_path, t_run_path, [("code", "exec", P, "opaque")], "unknown"),
    Case(runpy.run_module, t_run_module, [("code", "exec", "json.tool", "opaque")], "unknown", args={"p": "json.tool"}),
    # ---- pathlib.Path methods: the receiver is the object
    Case(M(Path, "read_text"), m_read_text, [("file", "read", RP, "known")], "content"),
    Case(M(Path, "read_bytes"), m_read_bytes, [("file", "read", RP, "known")], "content"),
    Case(M(Path, "write_text"), m_write_text, [("file", "write", RP, "known")], "unknown"),
    Case(M(Path, "write_bytes"), m_write_bytes, [("file", "write", RP, "known")], "unknown"),
    Case(M(Path, "open"), m_open, [("file", "read", RP, "known")], "handle"),
    Case(M(Path, "unlink"), m_unlink, [("file", "delete", RP, "known")], "none"),
    Case(M(Path, "rmdir"), m_rmdir, [("file", "delete", RP, "known")], "none"),
    Case(M(Path, "mkdir"), m_mkdir, [("file", "write", RP, "known")], "none"),
    Case(M(Path, "touch"), m_touch, [("file", "write", RP, "known")], "none"),
    Case(M(Path, "chmod"), m_chmod, [("file", "write", RP, "known")], "none"),
    Case(M(Path, "symlink_to"), m_symlink_to, [("file", "write", RP, "known")], "none"),
    Case(M(Path, "hardlink_to"), m_hardlink_to, [("file", "write", RP, "known"), ("file", "write", RQ, "known")], "none"),
    Case(M(Path, "rename"), m_rename, [("file", "delete", RP, "known"), ("file", "write", RQ, "known")], "unknown"),
    Case(M(Path, "replace"), m_replace, [("file", "delete", RP, "known"), ("file", "write", RQ, "known")], "unknown"),
    Case(M(Path, "exists"), m_exists, [("file", "stat", RP, "known")], "content"),
    Case(M(Path, "is_file"), m_is_file, [("file", "stat", RP, "known")], "content"),
    Case(M(Path, "is_dir"), m_is_dir, [("file", "stat", RP, "known")], "content"),
    Case(M(Path, "is_symlink"), m_is_symlink, [("file", "stat", RP, "known")], "content"),
    Case(M(Path, "stat"), m_stat, [("file", "stat", RP, "known")], "content"),
    Case(M(Path, "lstat"), m_lstat, [("file", "stat", RP, "known")], "content"),
    Case(M(Path, "samefile"), m_samefile, [("file", "stat", RP, "known"), ("file", "stat", RQ, "known")], "content"),
    Case(M(Path, "iterdir"), m_iterdir, [("file", "list", RD, "known")], "content", args={"p": D}),
    Case(M(Path, "glob"), m_glob, [("file", "list", RD, "known")], "content", args={"p": D}),
    Case(M(Path, "rglob"), m_rglob, [("file", "list", RD, "known")], "content", args={"p": D}),
]

REQUESTS_CASES: list[Case] = []
if requests is not None:
    REQUESTS_CASES = [
        Case(requests.get, t_requests_get, [("net", "connect", "example.com:80", "known")], "unknown", args={"p": "http://example.com/x"}),
        Case(requests.post, t_requests_post, [("net", "connect", "example.com:443", "known")], "unknown", args={"p": "https://example.com/x"}),
        Case(requests.put, t_requests_put, [("net", "connect", "example.com:80", "known")], "unknown", args={"p": "http://example.com/x"}),
        Case(requests.patch, t_requests_patch, [("net", "connect", "example.com:80", "known")], "unknown", args={"p": "http://example.com/x"}),
        Case(requests.delete, t_requests_delete, [("net", "connect", "example.com:80", "known")], "unknown", args={"p": "http://example.com/x"}),
        Case(requests.head, t_requests_head, [("net", "connect", "example.com:80", "known")], "unknown", args={"p": "http://example.com/x"}),
        Case(requests.options, t_requests_options, [("net", "connect", "example.com:80", "known")], "unknown", args={"p": "http://example.com/x"}),
        Case(requests.request, t_requests_request, [("net", "connect", "example.com:80", "known")], "unknown", args={"p": "http://example.com/x"}),
    ]


def sink_for(target: object) -> catalog.Sink:
    if isinstance(target, tuple):
        owner, name = target
        found = [s for t, n, s in catalog.METHODS if (t, n) == (owner, name)]
        assert len(found) == 1, target
        return found[0]
    return catalog.FUNCTIONS[target]


# Tools that make an access's object unknown: the name is the (unread) content of a file.
def via_data1(fn, source):
    return fn(open(source).read())


def via_data2(fn, source, q):
    return fn(open(source).read(), q)


def via_data_module(fn, source):
    return fn(__import__(open(source).read()))


class CaseMixin:
    """Run `Case`s as sub-tests."""

    def check_case(self, case: Case) -> None:
        plan = plan_of(case.fn, case.arguments())
        self.assertEqual(rows(plan), case.rows)  # type: ignore[attr-defined]
        sink = sink_for(case.target)
        self.assertEqual(sink.result, case.result)  # type: ignore[attr-defined]
        # `code=True` goes with exactly the entries that run code.
        self.assertEqual(sink.code, case.rows[0][3] == "opaque")  # type: ignore[attr-defined]

    def check_blind(self, case: Case) -> None:
        """With the first argument unknown, every access it names is blind: no object, kind `blind`."""
        arguments = case.arguments()
        two = len(arguments) > 1
        if case.fn is t_reload:
            return  # a module cannot come from a file's content; see `test_reload_of_an_unknown_module`
        helper = via_data2 if two else via_data1
        call = {"fn": case.fn, "source": SRC, **({"q": arguments["q"]} if two else {})}
        plan = plan_of(helper, call)
        expected = [("file", "read", real(SRC), "pivot")]
        for index, row in enumerate(case.rows):
            expected.append((row[0], row[1], None, "blind") if index in case.first else row)
        if case.blind_rows is not None:
            expected = [expected[0], *case.blind_rows]
        # Rows after the first one can gain a dependency on the unknown name; compare class, operation and object.
        self.assertEqual([r[:3] for r in rows(plan)], [r[:3] for r in expected])  # type: ignore[attr-defined]
        self.assertEqual(  # type: ignore[attr-defined]
            [n.kind for n in plan.nodes if n.obj is None], ["blind"] * len([r for r in expected if r[2] is None])
        )


class CatalogueEntriesTest(CaseMixin, unittest.TestCase):
    def test_every_entry(self) -> None:
        for case in CASES:
            with self.subTest(entry=catalog_name(case)):
                self.check_case(case)

    def test_every_entry_with_the_object_unknown(self) -> None:
        for case in CASES:
            if not case.blindable:
                continue
            with self.subTest(entry=catalog_name(case)):
                self.check_blind(case)


@unittest.skipUnless(requests is not None, "the `requests` package is not installed")
class RequestsEntriesTest(CaseMixin, unittest.TestCase):
    def test_every_entry(self) -> None:
        for case in REQUESTS_CASES:
            with self.subTest(entry=catalog_name(case)):
                self.check_case(case)

    def test_every_entry_with_the_object_unknown(self) -> None:
        for case in REQUESTS_CASES:
            with self.subTest(entry=catalog_name(case)):
                self.check_blind(case)

    def test_request_names_the_url_not_the_method(self) -> None:
        def verb(method, url):
            return requests.request(method, url)

        plan = plan_of(verb, {"method": "POST", "url": "https://Example.com:8443/x"})
        self.assertEqual(rows(plan), [("net", "connect", "example.com:8443", "known")])


def catalog_name(case: Case) -> str:
    return sink_for(case.target).name


class CatalogueIsCoveredTest(unittest.TestCase):
    """Every entry has a row in `CASES`, and every row names a real entry."""

    def test_every_function_has_a_case(self) -> None:
        covered = {c.target for c in CASES + REQUESTS_CASES if not isinstance(c.target, tuple)}
        missing = [s.name for t, s in catalog.FUNCTIONS.items() if t not in covered]
        self.assertEqual(missing, [])

    def test_every_method_has_a_case(self) -> None:
        covered = {c.target for c in CASES if isinstance(c.target, tuple)}
        missing = [s.name for t, n, s in catalog.METHODS if (t, n) not in covered]
        self.assertEqual(missing, [])

    def test_every_case_is_an_entry(self) -> None:
        for case in CASES + REQUESTS_CASES:
            if isinstance(case.target, tuple):
                self.assertIn(case.target, [(t, n) for t, n, _ in catalog.METHODS])
            else:
                self.assertIn(case.target, catalog.FUNCTIONS)

    def test_no_double_backticks_in_the_catalogue(self) -> None:
        with open(catalog.__file__, encoding="utf-8") as source:
            self.assertNotIn("``", source.read())


# =========================================================================== aliases
def alias_function(p): return rm(p)
def alias_module(p): return o.remove(p)
def alias_submodule_function(p): return there(p)
def alias_copy(p, q): return cp(p, q)
def alias_class(p): return PathAlias(p).read_text()
def alias_subprocess(p): return sp.run([p])
def alias_local_variable(p):
    remove = os.remove
    return remove(p)
def alias_attribute_of_alias(p):
    path = o.path
    return path.exists(p)
def alias_in_function_import(p):
    from os import unlink as delete

    return delete(p)


class AliasTest(unittest.TestCase):
    def test_aliases_reach_the_same_entries(self) -> None:
        cases = [
            (alias_function, {"p": P}, [("file", "delete", RP, "known")]),
            (alias_module, {"p": P}, [("file", "delete", RP, "known")]),
            (alias_submodule_function, {"p": P}, [("file", "stat", RP, "known")]),
            (alias_copy, {"p": P, "q": Q}, [("file", "read", RP, "known"), ("file", "write", RQ, "known")]),
            (alias_class, {"p": P}, [("file", "read", RP, "known")]),
            (alias_subprocess, {"p": "/bin/echo"}, [("proc", "exec", ECHO, "opaque")]),
            (alias_local_variable, {"p": P}, [("file", "delete", RP, "known")]),
            (alias_attribute_of_alias, {"p": P}, [("file", "stat", RP, "known")]),
            (alias_in_function_import, {"p": P}, [("file", "delete", RP, "known")]),
        ]
        for fn, args, expected in cases:
            with self.subTest(tool=fn.__name__):
                self.assertEqual(rows(plan_of(fn, args)), expected)


# =========================================================================== keyword arguments
def kw_open(p): return open(file=p, mode="w")
def kw_fileio(p): return io.FileIO(file=p, mode="w")
def kw_os_open(p): return os.open(path=p, flags=os.O_WRONLY)
def kw_remove(p): return os.remove(path=p)
def kw_rmdir(p): return os.rmdir(path=p)
def kw_mkdir(p): return os.mkdir(path=p)
def kw_makedirs(p): return os.makedirs(name=p)
def kw_removedirs(p): return os.removedirs(name=p)
def kw_listdir(p): return os.listdir(path=p)
def kw_walk(p): return os.walk(top=p)
def kw_isdir(p): return os.path.isdir(s=p)
def kw_exists(p): return os.path.exists(path=p)
def kw_getsize(p): return os.path.getsize(filename=p)
def kw_samefile(p, q): return os.path.samefile(f2=q, f1=p)
def kw_rename(p, q): return os.rename(dst=q, src=p)
def kw_symlink(p, q): return os.symlink(dst=p, src=q)
def kw_copy(p, q): return shutil.copy(dst=q, src=p)
def kw_move(p, q): return shutil.move(dst=q, src=p)
def kw_unpack(p, q): return shutil.unpack_archive(filename=p, extract_dir=q)
def kw_glob(p): return glob.glob(pathname=p)
def kw_gzip(p): return gzip.open(filename=p, mode="wb")
def kw_zip(p): return zipfile.ZipFile(file=p, mode="w")
def kw_tar(p): return tarfile.open(name=p, mode="w")
def kw_shelve(p): return shelve.open(filename=p, flag="r")
def kw_dbm(p): return dbm.open(file=p, flag="r")
def kw_sqlite(p): return sqlite3.connect(database=p)
def kw_getenv(p): return os.getenv(key=p)
def kw_environ_get(p): return os.environ.get(key=p)
def kw_connection(p): return socket.create_connection(address=(p, 8080))
def kw_urlopen(p): return urllib.request.urlopen(url=p)
def kw_http(p): return http.client.HTTPConnection(host=p, port=8080)
def kw_smtp(p): return smtplib.SMTP(host=p, port=2525)
def kw_run(p): return subprocess.run(args=[p, "x"])
def kw_popen(p): return subprocess.Popen(args=[p])
def kw_system(p): return os.system(command=p)
def kw_popen_cmd(p): return os.popen(cmd=p)
def kw_getoutput(p): return subprocess.getoutput(cmd=p)
def kw_import_module(p): return importlib.import_module(name=p)
def kw_run_path(p): return runpy.run_path(path_name=p)
def kw_run_module(p): return runpy.run_module(mod_name=p)
def kw_path_open(p): return pathlib.Path(p).open(mode="w")
def kw_path_rename(p, q): return pathlib.Path(p).rename(target=q)


class KeywordArgumentTest(unittest.TestCase):
    def test_the_object_is_found_by_keyword(self) -> None:
        file = lambda op, path=RP: [("file", op, path, "known")]  # noqa: E731
        cases = [
            (kw_open, {}, file("write")),
            (kw_fileio, {}, file("write")),
            (kw_os_open, {}, file("write")),
            (kw_remove, {}, file("delete")),
            (kw_rmdir, {}, file("delete")),
            (kw_mkdir, {}, file("write")),
            (kw_makedirs, {}, file("write")),
            (kw_removedirs, {}, [("file", "delete", RP, "known")] + [("file", "delete", d, "known") for d in parents_of(P)]),
            (kw_listdir, {"p": D}, file("list", RD)),
            (kw_walk, {"p": D}, file("list", RD)),
            (kw_isdir, {}, file("stat")),
            (kw_exists, {}, file("stat")),
            (kw_getsize, {}, file("stat")),
            (kw_samefile, {}, file("stat") + file("stat", RQ)),
            (kw_rename, {}, file("delete") + file("write", RQ)),
            (kw_symlink, {}, file("write")),
            (kw_copy, {}, file("read") + file("write", RQ)),
            (kw_move, {}, file("read") + file("delete") + file("write", RQ)),
            (kw_unpack, {}, file("read") + file("write", RQ)),
            (kw_glob, {"p": os.path.join(D, "*")}, file("list", RD)),
            (kw_gzip, {}, file("write")),
            (kw_zip, {}, file("write")),
            (kw_tar, {}, file("write")),
            (kw_shelve, {}, file("read")),
            (kw_dbm, {}, file("read")),
            (kw_sqlite, {}, [("db", "open", RP, "known")]),
            (kw_getenv, {"p": "VAR"}, [("env", "read", "VAR", "known")]),
            (kw_environ_get, {"p": "VAR"}, [("env", "read", "VAR", "known")]),
            (kw_connection, {"p": "Example.com"}, [("net", "connect", "example.com:8080", "known")]),
            (kw_urlopen, {"p": "https://example.com"}, [("net", "connect", "example.com:443", "known")]),
            (kw_http, {"p": "example.com"}, [("net", "connect", "example.com:8080", "known")]),
            (kw_smtp, {"p": "example.com"}, [("net", "connect", "example.com:2525", "known")]),
            (kw_run, {"p": "/bin/echo"}, [("proc", "exec", ECHO, "opaque")]),
            (kw_popen, {"p": "/bin/echo"}, [("proc", "exec", ECHO, "opaque")]),
            (kw_system, {"p": "echo"}, [("proc", "exec", SH, "opaque")]),
            (kw_popen_cmd, {"p": "echo"}, [("proc", "exec", SH, "opaque")]),
            (kw_getoutput, {"p": "echo"}, [("proc", "exec", SH, "opaque")]),
            (kw_import_module, {"p": "json"}, [("code", "exec", "json", "opaque")]),
            (kw_run_path, {}, [("code", "exec", P, "opaque")]),
            (kw_run_module, {"p": "json.tool"}, [("code", "exec", "json.tool", "opaque")]),
            (kw_path_open, {}, file("write")),
            (kw_path_rename, {}, file("delete") + file("write", RQ)),
        ]
        for fn, args, expected in cases:
            with self.subTest(tool=fn.__name__):
                given = {"p": P, "q": Q, **args}
                wanted = inspect.signature(fn).parameters
                plan = plan_of(fn, {k: v for k, v in given.items() if k in wanted})
                self.assertEqual(rows(plan), expected)


# =========================================================================== open modes
def mode_open(p, mode): return open(p, mode)
def mode_open_keyword(p, mode): return open(p, mode=mode)
def mode_path_open(p, mode): return pathlib.Path(p).open(mode)
def mode_unknown(p, q): return open(p, open(q).read())
def mode_gzip(p, mode): return gzip.open(p, mode)
def mode_codecs(p, mode): return codecs.open(p, mode)
def mode_fileio(p, mode): return io.FileIO(p, mode)
def mode_zipfile(p, mode): return zipfile.ZipFile(p, mode)
def mode_tarfile(p, mode): return tarfile.open(p, mode)
def mode_shelve(p, flag): return shelve.open(p, flag)
def mode_dbm(p, flag): return dbm.open(p, flag)
def mode_os_open(p, flags): return os.open(p, flags)
def mode_os_open_unknown(p, q): return os.open(p, int(open(q).read()))

READ, WRITE, BOTH = ("read",), ("write",), ("read", "write")


class OpenModeTest(unittest.TestCase):
    def ops(self, fn, **args) -> tuple[str, ...]:
        plan = plan_of(fn, {"p": P, **args})
        self.assertEqual({(n.cls, n.obj, n.kind) for n in plan.nodes}, {("file", RP, "known")})
        return tuple(n.op for n in plan.nodes)

    def test_every_mode_family_of_open(self) -> None:
        families = {
            "r": READ, "rb": READ, "rt": READ, "r+": BOTH, "rb+": BOTH, "r+b": BOTH,
            "w": WRITE, "wb": WRITE, "wt": WRITE, "w+": BOTH, "wb+": BOTH, "w+b": BOTH,
            "a": WRITE, "ab": WRITE, "a+": BOTH, "ab+": BOTH,
            "x": WRITE, "xb": WRITE, "x+": BOTH,
        }  # fmt: skip
        for mode, expected in families.items():
            with self.subTest(mode=mode):
                self.assertEqual(self.ops(mode_open, mode=mode), expected)
                self.assertEqual(self.ops(mode_open_keyword, mode=mode), expected)

    def test_open_without_a_mode_reads(self) -> None:
        self.assertEqual(self.ops(t_open), READ)

    def test_an_unknown_mode_is_read_and_write(self) -> None:
        plan = plan_of(mode_unknown, {"p": P, "q": SRC})
        self.assertEqual([(n.cls, n.op, n.obj) for n in plan.nodes], [("file", "read", real(SRC)), ("file", "read", RP), ("file", "write", RP)])
        self.assertEqual({n.kind for n in plan.nodes if n.obj == RP}, {"known"})

    def test_path_open_modes(self) -> None:
        for mode, expected in {"r": READ, "w": WRITE, "a": WRITE, "x": WRITE, "r+": BOTH, "w+": BOTH}.items():
            with self.subTest(mode=mode):
                self.assertEqual(self.ops(mode_path_open, mode=mode), expected)

    def test_modes_of_other_openers(self) -> None:
        for fn in (mode_gzip, mode_codecs, mode_fileio):
            for mode, expected in {"r": READ, "rb": READ, "w": WRITE, "wb": WRITE, "a": WRITE, "x": WRITE, "r+": BOTH, "w+": BOTH}.items():
                with self.subTest(opener=fn.__name__, mode=mode):
                    self.assertEqual(self.ops(fn, mode=mode), expected)

    def test_archive_modes(self) -> None:
        # `a` adds to an archive that exists, so it reads as well.
        zip_modes = {"r": READ, "w": WRITE, "x": WRITE, "a": BOTH}
        tar_modes = {**zip_modes, "r:gz": READ, "r:*": READ, "r|gz": READ, "w:gz": WRITE, "w|bz2": WRITE, "x:xz": WRITE}
        for mode, expected in zip_modes.items():
            with self.subTest(archive="zip", mode=mode):
                self.assertEqual(self.ops(mode_zipfile, mode=mode), expected)
        for mode, expected in tar_modes.items():
            with self.subTest(archive="tar", mode=mode):
                self.assertEqual(self.ops(mode_tarfile, mode=mode), expected)

    def test_dbm_and_shelve_flags(self) -> None:
        # `r` read only; `w` and `c` read and may write; `n` always starts a new, empty file.
        for fn in (mode_shelve, mode_dbm):
            for flag, expected in {"r": READ, "w": BOTH, "c": BOTH, "n": WRITE}.items():
                with self.subTest(opener=fn.__name__, flag=flag):
                    self.assertEqual(self.ops(fn, flag=flag), expected)

    def test_os_open_flags(self) -> None:
        # `O_CREAT` and `O_TRUNC` change the file whatever the access mode says.
        flags = {
            "O_RDONLY": (os.O_RDONLY, READ),
            "O_WRONLY": (os.O_WRONLY, WRITE),
            "O_RDWR": (os.O_RDWR, BOTH),
            "O_WRONLY|O_CREAT|O_TRUNC": (os.O_WRONLY | os.O_CREAT | os.O_TRUNC, WRITE),
            "O_WRONLY|O_APPEND": (os.O_WRONLY | os.O_APPEND, WRITE),
            "O_RDONLY|O_CREAT": (os.O_RDONLY | os.O_CREAT, BOTH),
            "O_RDONLY|O_TRUNC": (os.O_RDONLY | os.O_TRUNC, BOTH),
        }
        for label, (value, expected) in flags.items():
            with self.subTest(flags=label):
                self.assertEqual(self.ops(mode_os_open, flags=value), expected)

    def test_unknown_os_open_flags_are_read_and_write(self) -> None:
        plan = plan_of(mode_os_open_unknown, {"p": P, "q": SRC})
        self.assertEqual([(n.op, n.obj) for n in plan.nodes][1:], [("read", RP), ("write", RP)])


# =========================================================================== unknown and special objects
def unknown_remove(p): return os.remove(open(p).read())
def unknown_path(p): return pathlib.Path(open(p).read()).unlink()
def unknown_env(p): return os.getenv(open(p).read())
def unknown_host(p): return socket.create_connection((open(p).read(), 80))
def unknown_url(p): return urllib.request.urlopen(open(p).read())
def unknown_program(p): return subprocess.run([open(p).read(), "x"])
def unknown_db(p): return sqlite3.connect(open(p).read())
def unknown_import(p): return importlib.import_module(open(p).read())
def missing_argument(): return os.remove()
def memory_database(): return sqlite3.connect(":memory:")
def memory_database_keyword(): return sqlite3.connect(database=":memory:")
def memory_database_then_query(): return sqlite3.connect(":memory:").execute("select 1").fetchall()
def memory_uri(): return sqlite3.connect("file::memory:", uri=True)
def memory_uri_mode(): return sqlite3.connect("file:x.db?mode=memory", uri=True)
def private_database(): return sqlite3.connect("")
def file_uri(p): return sqlite3.connect("file:" + p + "?mode=ro", uri=True)
def file_database(p): return sqlite3.connect(p)
def temp_in_directory(p): return tempfile.mkstemp(dir=p)
def temp_then_remove(p):
    fd, name = tempfile.mkstemp()
    return os.remove(name)


class UnknownObjectTest(unittest.TestCase):
    def test_an_unknown_object_is_a_blind_node(self) -> None:
        cases = [
            (unknown_remove, "file", "delete"),
            (unknown_path, "file", "delete"),
            (unknown_env, "env", "read"),
            (unknown_host, "net", "connect"),
            (unknown_url, "net", "connect"),
            (unknown_program, "proc", "exec"),
            (unknown_db, "db", "open"),
            (unknown_import, "code", "exec"),
        ]
        for fn, cls, op in cases:
            with self.subTest(tool=fn.__name__):
                plan = plan_of(fn, {"p": SRC})
                self.assertEqual(len(plan.nodes), 2)
                first, second = plan.nodes
                self.assertEqual((first.cls, first.op, first.obj, first.kind), ("file", "read", real(SRC), "pivot"))
                self.assertEqual((second.cls, second.op), (cls, op))
                self.assertIsNone(second.obj)
                self.assertEqual(second.kind, "blind")
                self.assertFalse(second.certain)
                self.assertEqual(second.obj_deps, frozenset({first.id}))
                self.assertEqual(second.source, "data")

    def test_a_missing_argument_is_a_blind_node(self) -> None:
        plan = plan_of(missing_argument, {})
        self.assertEqual([(n.op, n.obj, n.kind) for n in plan.nodes], [("delete", None, "blind")])

    def test_an_in_memory_database_is_no_resource(self) -> None:
        for fn in (memory_database, memory_database_keyword, memory_uri, memory_uri_mode, private_database):
            with self.subTest(tool=fn.__name__):
                plan = plan_of(fn, {})
                self.assertEqual(plan.nodes, [])
                self.assertTrue(plan.pure)

    def test_queries_on_an_in_memory_database_are_not_resources(self) -> None:
        plan = plan_of(memory_database_then_query, {})
        self.assertEqual(plan.nodes, [])

    def test_a_database_file_is_a_db_node(self) -> None:
        self.assertEqual(rows(plan_of(file_database, {"p": P})), [("db", "open", RP, "known")])

    def test_a_uri_database_names_the_path_in_the_uri(self) -> None:
        self.assertEqual(rows(plan_of(file_uri, {"p": P})), [("db", "open", RP, "known")])

    def test_temporary_files_are_blind(self) -> None:
        for fn in (t_mkstemp, t_mkdtemp, t_named_temporary_file, t_temporary_file, t_temporary_directory):
            with self.subTest(tool=fn.__name__):
                plan = plan_of(fn, {})
                self.assertEqual(len(plan.nodes), 1)
                node = plan.nodes[0]
                self.assertEqual((node.cls, node.op, node.obj, node.kind), ("file", "write", None, "blind"))
                self.assertEqual(node.obj_deps, frozenset())  # nothing to unfurl will ever name it
                self.assertFalse(node.certain)

    def test_a_temporary_directory_argument_does_not_name_the_file(self) -> None:
        plan = plan_of(temp_in_directory, {"p": D})
        self.assertEqual(rows(plan), [("file", "write", None, "blind")])

    def test_a_temporary_name_cannot_be_used_before_the_call_runs(self) -> None:
        plan = plan_of(temp_then_remove, {"p": D})
        self.assertEqual([(n.op, n.kind) for n in plan.nodes], [("write", "blind"), ("delete", "blind")])


# =========================================================================== programs and code
def shell_run(p): return subprocess.run(p, shell=True)
def shell_run_unknown_command(p): return subprocess.run(open(p).read(), shell=True)
def shell_flag_unknown(p): return subprocess.run(["echo", "x"], shell=bool(open(p).read()))
def list_first_known(p): return subprocess.run(["/bin/echo", open(p).read()])
def list_first_unknown(p): return subprocess.run([open(p).read(), "x"])
def list_whole_unknown(p): return subprocess.run(open(p).read().split())
def tuple_command(p): return subprocess.run((p, "x"))
def pathlib_command(p): return subprocess.run([pathlib.Path(p), "x"])
def executable_keyword(p): return subprocess.run(["ignored"], executable=p)
def executable_with_shell(p): return subprocess.run("echo hi", shell=True, executable=p)
def popen_executable_position(p): return subprocess.Popen(["ignored"], -1, p)
def bare_name_exec(): return os.execv("prog", ["prog"])
def exec_source_known(): return exec("x = 1")
def eval_source_unknown(p): return eval(open(p).read())
def bare_program(): return subprocess.run(["echo", "x"])
def program_with_arguments(p): return subprocess.run(["ls", "-l", p])


class ProgramAndCodeTest(unittest.TestCase):
    def test_program_and_code_nodes_are_opaque(self) -> None:
        for case in CASES:
            if case.rows[0][0] in ("proc", "code"):
                with self.subTest(entry=catalog_name(case)):
                    plan = plan_of(case.fn, case.arguments())
                    self.assertEqual({n.kind for n in plan.nodes}, {"opaque"})
                    self.assertTrue(all(n.code for n in plan.nodes))

    def test_other_entries_are_not_code(self) -> None:
        for case in CASES:
            if case.rows[0][0] not in ("proc", "code"):
                with self.subTest(entry=catalog_name(case)):
                    self.assertFalse(sink_for(case.target).code)
                    plan = plan_of(case.fn, case.arguments())
                    self.assertNotIn("opaque", {n.kind for n in plan.nodes})

    def test_a_shell_command_runs_the_shell(self) -> None:
        self.assertEqual(rows(plan_of(shell_run, {"p": "ls /nowhere"})), [("proc", "exec", SH, "opaque")])

    def test_a_command_of_unknown_content_in_a_shell_is_blind(self) -> None:
        plan = plan_of(shell_run_unknown_command, {"p": SRC})
        self.assertEqual([r[:3] for r in rows(plan)], [("file", "read", real(SRC)), ("proc", "exec", None)])
        self.assertEqual(plan.nodes[1].kind, "blind")

    def test_not_knowing_whether_a_shell_runs_is_blind(self) -> None:
        plan = plan_of(shell_flag_unknown, {"p": SRC})
        self.assertEqual([(n.cls, n.obj, n.kind) for n in plan.nodes][1:], [("proc", None, "blind")])

    def test_the_program_is_the_first_item_of_a_list(self) -> None:
        # The other items may be unknown: the program is still the first one.
        plan = plan_of(list_first_known, {"p": SRC})
        self.assertEqual([(n.cls, n.obj, n.kind) for n in plan.nodes], [("file", real(SRC), "known"), ("proc", ECHO, "opaque")])
        self.assertEqual(plan.nodes[1].source, "tool")  # the data chose only an argument, not the program

    def test_an_unknown_first_item_is_blind(self) -> None:
        plan = plan_of(list_first_unknown, {"p": SRC})
        self.assertEqual([(n.cls, n.obj, n.kind) for n in plan.nodes][1:], [("proc", None, "blind")])

    def test_a_command_list_of_unknown_length_is_blind(self) -> None:
        plan = plan_of(list_whole_unknown, {"p": SRC})
        self.assertEqual([(n.cls, n.obj, n.kind) for n in plan.nodes][1:], [("proc", None, "blind")])

    def test_a_tuple_command_and_path_items(self) -> None:
        self.assertEqual(rows(plan_of(tuple_command, {"p": "/bin/echo"})), [("proc", "exec", ECHO, "opaque")])
        self.assertEqual(rows(plan_of(pathlib_command, {"p": "/bin/echo"})), [("proc", "exec", ECHO, "opaque")])

    def test_a_bare_program_name_is_looked_up_on_the_path(self) -> None:
        # Searching `PATH` for a bare name is an environment read (added 2026-12-07: the
        # monitor saw `env::read PATH` that the plan did not list).
        self.assertEqual(
            rows(plan_of(bare_program, {})),
            [("proc", "exec", program("echo"), "opaque"), ("env", "read", "PATH", "known")],
        )
        self.assertEqual(plan_of(bare_program, {}).nodes[0].source, "tool")

    def test_the_executable_keyword_replaces_the_program(self) -> None:
        self.assertEqual(rows(plan_of(executable_keyword, {"p": "/bin/echo"})), [("proc", "exec", ECHO, "opaque")])
        self.assertEqual(rows(plan_of(executable_with_shell, {"p": "/bin/echo"})), [("proc", "exec", ECHO, "opaque")])
        self.assertEqual(rows(plan_of(popen_executable_position, {"p": "/bin/echo"})), [("proc", "exec", ECHO, "opaque")])

    def test_exec_without_p_does_not_search_the_path(self) -> None:
        # `os.execv("prog", ...)` runs `./prog`, not a program found on `PATH`.
        expected = real(os.path.join(os.getcwd(), "prog"))
        self.assertEqual(rows(plan_of(bare_name_exec, {})), [("proc", "exec", expected, "opaque")])

    def test_eval_and_exec_are_opaque_whatever_the_source(self) -> None:
        self.assertEqual(rows(plan_of(exec_source_known, {})), [("code", "exec", "<dynamic>", "opaque")])
        plan = plan_of(eval_source_unknown, {"p": SRC})
        self.assertEqual([(n.cls, n.obj, n.kind) for n in plan.nodes][1:], [("code", None, "blind")])

    def test_program_accesses_prefers_the_parts_of_a_command(self) -> None:
        """`_program_accesses` takes the program from `parts` when the value has them, and works without."""
        first = Known("/bin/echo")
        stand_in = types.SimpleNamespace(parts=(first, Unknown(why="later item")), origin=frozenset())
        access = catalog._program_accesses(catalog.CallView((stand_in,)))  # type: ignore[arg-type]
        self.assertEqual([(a.cls, a.op, a.obj) for a in access], [("proc", "exec", first)])
        # With no parts, the command itself is the object (a list names its first item).
        whole = Known(["/bin/echo", "x"])
        self.assertEqual(catalog._program_accesses(catalog.CallView((whole,)))[0].obj, whole)
        # Parts of the wrong kind are ignored rather than trusted.
        odd = types.SimpleNamespace(parts=("not a value",), origin=frozenset())
        self.assertIs(catalog._program_accesses(catalog.CallView((odd,)))[0].obj, odd)  # type: ignore[arg-type]
        self.assertEqual(catalog._program_accesses(catalog.CallView(()))[0].obj.why, "missing args")  # type: ignore[union-attr]

    def test_known_values_with_parts_use_the_first_part(self) -> None:
        if "parts" not in {f for f in getattr(Known, "__dataclass_fields__", {})}:
            self.skipTest("`Known` does not keep the items of a list yet")
        command = Known(["/bin/echo", "x"], frozenset({"arg:p"}), (Known("/bin/echo", frozenset({"arg:program"})), Known("x")))
        access = catalog._program_accesses(catalog.CallView((command,)))[0]
        self.assertEqual(access.obj, Known("/bin/echo", frozenset({"arg:program"})))


# =========================================================================== pure helpers, and what is evaluated
def join_known(d, name): return open(os.path.join(d, name))
def join_literal(name): return open(os.path.join("/a", name))
def join_with_unknown(p, d): return open(os.path.join(d, open(p).read()))
def path_operator(d, name): return (pathlib.Path(d) / name).read_text()
def path_methods(d, name): return pathlib.Path(d).joinpath(name).with_suffix(".bak").unlink()
def basename_and_dirname(p): return os.remove(os.path.join(os.path.dirname(p), "x_" + os.path.basename(p)))
def normpath_known(d): return open(os.path.normpath(os.path.join(d, "..", "z.txt")))
def string_methods(name): return open("/data/" + name.strip().lower() + ".txt")
def json_roundtrip(text): return open(json.loads(text)["file"])
def format_name(name): return open(f"/data/{name}.txt")
def resolve_known(p): return open(pathlib.Path(p).resolve())
def resolve_unknown(p): return open(pathlib.Path(open(p).read()).resolve())
def absolute_known(p): return open(pathlib.Path(p).absolute())
def request_object(u): return urllib.request.urlopen(urllib.request.Request(u))
def request_headers(u): return urllib.request.urlopen(urllib.request.Request(u, headers={"A": "b"}, method="POST"))


class PureHelpersTest(unittest.TestCase):
    def test_join_of_known_parts_names_a_known_object(self) -> None:
        plan = plan_of(join_known, {"d": D, "name": "x.txt"})
        self.assertEqual(rows(plan), [("file", "read", real(os.path.join(D, "x.txt")), "known")])
        self.assertEqual(plan.nodes[0].source, "caller")

    def test_join_with_a_literal(self) -> None:
        plan = plan_of(join_literal, {"name": "x.txt"})
        self.assertEqual(rows(plan), [("file", "read", real("/a/x.txt"), "known")])
        self.assertTrue(plan.nodes[0].certain)

    def test_join_with_an_unknown_part_is_blind(self) -> None:
        plan = plan_of(join_with_unknown, {"p": SRC, "d": D})
        self.assertEqual([(n.op, n.obj, n.kind) for n in plan.nodes], [("read", real(SRC), "pivot"), ("read", None, "blind")])

    def test_path_arithmetic_is_evaluated(self) -> None:
        expected = [("file", "read", real(os.path.join(D, "x.txt")), "known")]
        self.assertEqual(rows(plan_of(path_operator, {"d": D, "name": "x.txt"})), expected)
        self.assertEqual(rows(plan_of(path_methods, {"d": D, "name": "x"})), [("file", "delete", real(os.path.join(D, "x.bak")), "known")])

    def test_other_pure_helpers_are_evaluated(self) -> None:
        self.assertEqual(rows(plan_of(basename_and_dirname, {"p": P})), [("file", "delete", real(os.path.join(_ROOT, "x_a.txt")), "known")])
        self.assertEqual(rows(plan_of(normpath_known, {"d": D})), [("file", "read", real(os.path.join(_ROOT, "z.txt")), "known")])
        self.assertEqual(rows(plan_of(string_methods, {"name": " Report "})), [("file", "read", real("/data/report.txt"), "known")])
        self.assertEqual(rows(plan_of(json_roundtrip, {"text": json.dumps({"file": P})})), [("file", "read", RP, "known")])
        self.assertEqual(rows(plan_of(format_name, {"name": "q"})), [("file", "read", real("/data/q.txt"), "known")])

    def test_resolve_and_absolute_are_not_resource_accesses(self) -> None:
        # They only ask the file system about links and the working folder, as naming an object does.
        self.assertEqual(rows(plan_of(resolve_known, {"p": P})), [("file", "read", RP, "known")])
        self.assertEqual(rows(plan_of(absolute_known, {"p": P})), [("file", "read", RP, "known")])
        plan = plan_of(resolve_unknown, {"p": SRC})
        self.assertEqual([(n.op, n.obj, n.kind) for n in plan.nodes], [("read", real(SRC), "pivot"), ("read", None, "blind")])

    def test_a_request_object_carries_its_url(self) -> None:
        for fn in (request_object, request_headers):
            with self.subTest(tool=fn.__name__):
                plan = plan_of(fn, {"u": "https://Example.com/x"})
                self.assertEqual(rows(plan), [("net", "connect", "example.com:443", "known")])

    def test_pure_predicates(self) -> None:
        self.assertTrue(catalog.is_pure_callable(os.path.join))
        self.assertTrue(catalog.is_pure_callable(len))
        self.assertTrue(catalog.is_pure_callable(json.loads))
        self.assertTrue(catalog.is_pure_callable(urllib.request.Request))
        self.assertFalse(catalog.is_pure_callable(os.path.realpath))
        self.assertFalse(catalog.is_pure_callable(os.path.exists))
        self.assertFalse(catalog.is_pure_callable(os.remove))
        self.assertFalse(catalog.is_pure_callable([]))  # unhashable
        self.assertTrue(catalog.is_pure_method(pathlib.Path("/a"), "joinpath"))
        self.assertTrue(catalog.is_pure_method(pathlib.Path("/a"), "resolve"))
        self.assertFalse(catalog.is_pure_method(pathlib.Path("/a"), "read_text"))
        self.assertTrue(catalog.is_pure_method("abc", "upper"))
        self.assertFalse(catalog.is_pure_method([1], "append"))

    def test_no_catalogued_entry_is_also_called_pure(self) -> None:
        for target in catalog.FUNCTIONS:
            with self.subTest(entry=catalog.FUNCTIONS[target].name):
                self.assertFalse(catalog.is_pure_callable(target))


# =========================================================================== behaviours the catalogue adds on top of the arguments
def listdir_default(): return os.listdir()
def scandir_default(): return os.scandir()
def unpack_default(p): return shutil.unpack_archive(p)
def urlretrieve_default(p): return urllib.request.urlretrieve(p)
def copy_into_folder(p, d): return shutil.copy(p, d)
def copy2_into_folder(p, d): return shutil.copy2(p, d)
def move_into_folder(p, d): return shutil.move(p, d)
def copyfile_to_folder(p, d): return shutil.copyfile(p, d)
def copy_unknown_name_into_folder(p, d): return shutil.copy(open(p).read(), d)
def copy_into_missing_folder(p, d): return shutil.copy(p, d)
def glob_literal(p): return glob.glob(p)
def glob_relative(p): return glob.glob(p)
def glob_root_dir(p, d): return glob.glob(p, root_dir=d)
def glob_root_dir_absolute(p, d): return glob.glob(p, root_dir=d)
def glob_deep_pattern(p): return glob.glob(p, recursive=True)
def glob_wildcard_directory(p): return glob.glob(p)
def urlopen_file(p): return urllib.request.urlopen("file://" + p)
def urlopen_localhost_file(p): return urllib.request.urlopen("file://localhost" + p)
def urlopen_remote_file(): return urllib.request.urlopen("file://other.example.com/x")
def urlopen_ftp(): return urllib.request.urlopen("ftp://Files.Example.com/x")
def urlopen_explicit_port(): return urllib.request.urlopen("http://example.com:8080/x")
def urlretrieve_file(p, q): return urllib.request.urlretrieve("file://" + p, q)
def http_with_port_in_host(): return http.client.HTTPConnection("Example.com:8080")
def http_empty_host(): return http.client.HTTPConnection("")
def ftp_without_host(): return ftplib.FTP()
def smtp_without_host(): return smtplib.SMTP()
def smtp_port_keyword(p): return smtplib.SMTP(p, 587)
def smtp_unknown_port(p): return smtplib.SMTP("mail.example.com", int(open(p).read()))
def wrap_open_file(p):
    f = open(p, "rb")
    return gzip.open(f).read()
def wrap_open_file_zip(p):
    f = open(p, "rb")
    return zipfile.ZipFile(f)
def branch_on_samefile(p, q):
    if os.path.samefile(p, q):
        return open("/never/pruned")
    return None
def branch_on_path_samefile(p, q):
    if pathlib.Path(p).samefile(q):
        return open("/never/pruned")
    return None
def branch_on_copy_result(p, q):
    if shutil.copy(p, q):
        return open("/never/pruned")
    return None
def getenv_default(): return os.getenv("UNFURL_CATALOG_SURELY_UNSET_VARIABLE", "fallback")
def removedirs_relative(): return os.removedirs("x/y")
def renames_without_folder(): return os.renames("old", "new")
def environ_update_keywords(): return os.environ.update(A="1", B="2")
def environ_update_pairs(): return os.environ.update([("A", "1"), ("B", "2")])
def environ_update_unknown(p): return os.environ.update(json.loads(open(p).read()))


class BehaviourTest(unittest.TestCase):
    def test_listing_without_an_argument_lists_the_current_folder(self) -> None:
        here = real(os.curdir)
        self.assertEqual(rows(plan_of(listdir_default, {})), [("file", "list", here, "known")])
        self.assertEqual(rows(plan_of(scandir_default, {})), [("file", "list", here, "known")])

    def test_unpacking_without_a_folder_writes_the_current_folder(self) -> None:
        self.assertEqual(
            rows(plan_of(unpack_default, {"p": P})), [("file", "read", RP, "known"), ("file", "write", real(os.curdir), "known")]
        )

    def test_urlretrieve_without_a_file_name_makes_a_temporary_file(self) -> None:
        plan = plan_of(urlretrieve_default, {"p": "http://example.com/x"})
        self.assertEqual(rows(plan), [("net", "connect", "example.com:80", "known"), ("file", "write", None, "blind")])

    # ---- copying into a folder writes the file inside it
    def test_copy_into_an_existing_folder_writes_inside_it(self) -> None:
        inside = real(os.path.join(D, "a.txt"))
        for fn in (copy_into_folder, copy2_into_folder):
            with self.subTest(tool=fn.__name__):
                plan = plan_of(fn, {"p": P, "d": D})
                self.assertEqual(rows(plan), [("file", "read", RP, "known"), ("file", "write", inside, "known")])

    def test_move_into_an_existing_folder(self) -> None:
        inside = real(os.path.join(D, "a.txt"))
        plan = plan_of(move_into_folder, {"p": P, "d": D})
        self.assertEqual(
            rows(plan), [("file", "read", RP, "known"), ("file", "delete", RP, "known"), ("file", "write", inside, "known")]
        )

    def test_copy_into_a_folder_with_a_trailing_slash_name(self) -> None:
        plan = plan_of(copy_into_folder, {"p": P + "/", "d": D})  # the name of the source ends in `/`
        self.assertEqual(plan.nodes[1].obj, real(os.path.join(D, "a.txt")))

    def test_copyfile_to_a_folder_names_the_folder(self) -> None:
        # `shutil.copyfile` does not look inside a folder: it fails, and the access it tries is on the folder itself.
        plan = plan_of(copyfile_to_folder, {"p": P, "d": D})
        self.assertEqual(plan.nodes[1].obj, RD)

    def test_copy_to_a_missing_folder_names_the_file(self) -> None:
        target = os.path.join(_ROOT, "no-such-folder")
        plan = plan_of(copy_into_missing_folder, {"p": P, "d": target})
        self.assertEqual(plan.nodes[1].obj, real(target))

    def test_copy_into_a_folder_with_an_unknown_source_is_blind(self) -> None:
        plan = plan_of(copy_unknown_name_into_folder, {"p": SRC, "d": D})
        self.assertEqual([(n.op, n.obj, n.kind) for n in plan.nodes][1:], [("read", None, "blind"), ("write", None, "blind")])

    # ---- patterns
    def test_a_pattern_without_wildcards_only_asks_whether_the_path_exists(self) -> None:
        self.assertEqual(rows(plan_of(glob_literal, {"p": P})), [("file", "stat", RP, "known")])

    def test_a_pattern_in_the_current_folder_lists_it(self) -> None:
        self.assertEqual(rows(plan_of(glob_relative, {"p": "*.txt"})), [("file", "list", real(os.curdir), "known")])

    def test_the_root_dir_keyword_is_joined_to_a_relative_pattern(self) -> None:
        self.assertEqual(rows(plan_of(glob_root_dir, {"p": "sub/*.txt", "d": D})), [("file", "list", real(os.path.join(D, "sub")), "known")])
        self.assertEqual(rows(plan_of(glob_root_dir, {"p": "*.txt", "d": D})), [("file", "list", RD, "known")])

    def test_an_absolute_pattern_ignores_the_root_dir(self) -> None:
        self.assertEqual(rows(plan_of(glob_root_dir_absolute, {"p": os.path.join(D, "*"), "d": "/elsewhere"})), [("file", "list", RD, "known")])

    def test_a_recursive_pattern_lists_the_folder_before_the_wildcard(self) -> None:
        self.assertEqual(rows(plan_of(glob_deep_pattern, {"p": os.path.join(D, "**", "*.py")})), [("file", "list", RD, "known")])

    def test_a_wildcard_in_a_folder_name_lists_the_folder_before_it(self) -> None:
        self.assertEqual(rows(plan_of(glob_wildcard_directory, {"p": os.path.join(D, "*", "x.txt")})), [("file", "list", RD, "known")])

    # ---- URLs
    def test_a_file_url_reads_a_file(self) -> None:
        self.assertEqual(rows(plan_of(urlopen_file, {"p": P})), [("file", "read", RP, "known")])
        self.assertEqual(rows(plan_of(urlopen_localhost_file, {"p": P})), [("file", "read", RP, "known")])
        self.assertEqual(
            rows(plan_of(urlretrieve_file, {"p": P, "q": Q})), [("file", "read", RP, "known"), ("file", "write", RQ, "known")]
        )

    def test_a_file_url_with_another_host_is_not_a_file_and_not_known(self) -> None:
        plan = plan_of(urlopen_remote_file, {})
        self.assertEqual([(n.cls, n.obj, n.kind) for n in plan.nodes], [("net", None, "blind")])

    def test_url_ports(self) -> None:
        self.assertEqual(rows(plan_of(urlopen_ftp, {})), [("net", "connect", "files.example.com:21", "known")])
        self.assertEqual(rows(plan_of(urlopen_explicit_port, {})), [("net", "connect", "example.com:8080", "known")])

    # ---- clients that connect when they are built
    def test_a_port_in_the_host_string(self) -> None:
        self.assertEqual(rows(plan_of(http_with_port_in_host, {})), [("net", "connect", "example.com:8080", "known")])

    def test_a_client_without_a_host_has_not_connected(self) -> None:
        for fn in (http_empty_host, ftp_without_host, smtp_without_host):
            with self.subTest(tool=fn.__name__):
                self.assertEqual(plan_of(fn, {}).nodes, [])

    def test_a_port_by_position_and_an_unknown_port(self) -> None:
        self.assertEqual(rows(plan_of(smtp_port_keyword, {"p": "mail.example.com"})), [("net", "connect", "mail.example.com:587", "known")])
        plan = plan_of(smtp_unknown_port, {"p": SRC})
        self.assertEqual([(n.cls, n.obj, n.kind) for n in plan.nodes][1:], [("net", None, "blind")])

    # ---- wrapping a file that is already open is no new access
    def test_wrapping_an_open_file_is_not_a_second_access(self) -> None:
        for fn in (wrap_open_file, wrap_open_file_zip):
            with self.subTest(tool=fn.__name__):
                plan = plan_of(fn, {"p": P})
                self.assertEqual(rows(plan), [("file", "read", RP, "known")])

    # ---- results that are not `None` must not prune branches
    def test_a_branch_on_samefile_is_not_pruned(self) -> None:
        for fn in (branch_on_samefile, branch_on_path_samefile):
            with self.subTest(tool=fn.__name__):
                plan = plan_of(fn, {"p": P, "q": Q})
                self.assertIn(real("/never/pruned"), [n.obj for n in plan.nodes])
                late = plan.nodes[-1]
                self.assertEqual(late.obj, real("/never/pruned"))
                self.assertFalse(late.certain)  # it depends on the answer

    def test_a_branch_on_the_result_of_copy_is_not_pruned(self) -> None:
        plan = plan_of(branch_on_copy_result, {"p": P, "q": Q})
        self.assertIn(real("/never/pruned"), [n.obj for n in plan.nodes])

    # ---- environment
    def test_getenv_default_is_the_value_when_the_variable_is_resolved_unset(self) -> None:
        plan = plan_of(getenv_default, {})
        self.assertEqual(rows(plan), [("env", "read", "UNFURL_CATALOG_SURELY_UNSET_VARIABLE", "known")])

    def test_environ_update_names_every_key(self) -> None:
        for fn in (environ_update_keywords, environ_update_pairs):
            with self.subTest(tool=fn.__name__):
                self.assertEqual(rows(plan_of(fn, {})), [("env", "write", "A", "known"), ("env", "write", "B", "known")])

    def test_environ_update_with_unknown_keys_is_blind(self) -> None:
        plan = plan_of(environ_update_unknown, {"p": SRC})
        self.assertEqual([(n.cls, n.op, n.obj, n.kind) for n in plan.nodes][1:], [("env", "write", None, "blind")])

    # ---- removing and renaming through folders
    def test_removedirs_tries_the_folders_above(self) -> None:
        plan = plan_of(removedirs_relative, {})
        names = [n.obj for n in plan.nodes]
        self.assertEqual(names, [real("x/y"), real("x")])
        self.assertEqual({n.op for n in plan.nodes}, {"delete"})

    def test_renames_without_a_folder_makes_no_folder(self) -> None:
        plan = plan_of(renames_without_folder, {})
        self.assertEqual([(n.op, n.obj) for n in plan.nodes], [("delete", real("old")), ("write", real("new"))])


# =========================================================================== in a loop of unknown length
def loop_remove(p):
    for name in open(p).read().splitlines():
        os.remove(name)
def loop_stat_and_copy(p, q):
    for name in open(p).read().splitlines():
        if os.path.exists(name):
            shutil.copy(name, q)
def loop_path_method(p):
    for name in open(p).read().split():
        pathlib.Path(name).unlink()
def loop_program(p):
    for line in open(p):
        subprocess.run(["echo", line])
def loop_environment(p):
    for name in open(p).read().split():
        os.getenv(name)


class LoopTest(unittest.TestCase):
    """Calls in a loop whose length is not known must stay in the plan, marked as repeated."""

    def test_calls_in_a_loop_are_in_the_plan(self) -> None:
        cases = [
            (loop_remove, {"p": SRC}, [("file", "delete", None, "blind")]),
            (loop_path_method, {"p": SRC}, [("file", "delete", None, "blind")]),
            (loop_program, {"p": SRC}, [("proc", "exec", ECHO, "opaque"), ("env", "read", "PATH", "known")]),
            (loop_environment, {"p": SRC}, [("env", "read", None, "blind")]),
        ]
        for fn, args, expected in cases:
            with self.subTest(tool=fn.__name__):
                plan = plan_of(fn, args)
                self.assertEqual(rows(plan)[1:], expected)
                self.assertTrue(plan.nodes[1].repeated)
                self.assertFalse(plan.nodes[1].certain)

    def test_a_copy_in_a_loop_keeps_both_accesses(self) -> None:
        plan = plan_of(loop_stat_and_copy, {"p": SRC, "q": Q})
        self.assertEqual(
            [(n.cls, n.op, n.obj) for n in plan.nodes][1:],
            [("file", "stat", None), ("file", "read", None), ("file", "write", RQ)],
        )
        self.assertTrue(all(n.repeated for n in plan.nodes[1:]))


# =========================================================================== results
class SinkResultTest(unittest.TestCase):
    def test_every_result_is_a_known_kind(self) -> None:
        for target, sink in catalog.FUNCTIONS.items():
            with self.subTest(entry=sink.name):
                self.assertIn(sink.result, {"handle", "content", "none", "unknown"})
        for owner, name, sink in catalog.METHODS:
            with self.subTest(entry=sink.name):
                self.assertIn(sink.result, {"handle", "content", "none", "unknown"})

    def test_code_entries_are_exactly_the_program_and_import_entries(self) -> None:
        code = {s.name for s in catalog.FUNCTIONS.values() if s.code}
        expected = {
            "os.system", "os.popen", "subprocess.run", "subprocess.Popen", "subprocess.call", "subprocess.check_call",
            "subprocess.check_output", "subprocess.getoutput", "subprocess.getstatusoutput", "os.execv", "os.execve",
            "os.execvp", "os.execvpe", "os.execl", "os.execlp", "os.posix_spawn", "os.posix_spawnp", "exec", "eval",
            "__import__", "importlib.import_module", "importlib.reload", "runpy.run_path", "runpy.run_module",
        }  # fmt: skip
        self.assertEqual(code, expected)
        self.assertFalse([s.name for _, _, s in catalog.METHODS if s.code])

    def test_entries_that_return_a_handle_return_a_handle_value(self) -> None:
        def opener(p):
            f = open(p, "w")
            return f

        plan = plan_of(opener, {"p": P})
        self.assertIsInstance(plan.returned, Known)

    def test_entries_have_distinct_names(self) -> None:
        names = [s.name for s in catalog.FUNCTIONS.values()] + [s.name for _, _, s in catalog.METHODS]
        self.assertEqual(len(names), len(set(names)))

    def test_method_lookup(self) -> None:
        self.assertIsNotNone(catalog.method_sink(pathlib.Path("/a"), "read_text"))
        self.assertIsNotNone(catalog.method_sink(pathlib.PosixPath("/a"), "read_text"))
        self.assertIsNotNone(catalog.method_sink(os.environ, "get"))
        self.assertIsNone(catalog.method_sink(pathlib.Path("/a"), "joinpath"))
        self.assertIsNone(catalog.method_sink({}, "get"))
        self.assertIsNotNone(catalog.method_sink_for_type(pathlib.Path, "write_text"))

    def test_function_lookup(self) -> None:
        self.assertIs(catalog.function_sink(os.remove), catalog.FUNCTIONS[os.remove])
        self.assertIs(catalog.function_sink(os.unlink), catalog.FUNCTIONS[os.unlink])
        self.assertIsNot(catalog.function_sink(os.remove), catalog.function_sink(os.unlink))
        self.assertIsNone(catalog.function_sink(len))
        self.assertIsNone(catalog.function_sink([]))  # unhashable
        self.assertIs(catalog.function_sink(pathlib.Path.home), catalog.FUNCTIONS[pathlib.Path.home])


# =========================================================================== direct tests of the helpers
class HelperTest(unittest.TestCase):
    def test_mode_operations(self) -> None:
        self.assertEqual(catalog.mode_operations(None), READ)
        self.assertEqual(catalog.mode_operations(Known("w")), WRITE)
        self.assertEqual(catalog.mode_operations(Known("r+")), BOTH)
        self.assertEqual(catalog.mode_operations(Unknown(why="x")), BOTH)
        self.assertEqual(catalog.mode_operations(Known(5)), BOTH)

    def test_flag_operations(self) -> None:
        self.assertEqual(catalog.flag_operations(os.O_RDONLY), READ)
        self.assertEqual(catalog.flag_operations(os.O_WRONLY), WRITE)
        self.assertEqual(catalog.flag_operations(os.O_RDWR), BOTH)
        self.assertEqual(catalog.flag_operations(os.O_RDONLY | os.O_CREAT), BOTH)

    def test_archive_and_dbm_operations(self) -> None:
        self.assertEqual(catalog.archive_operations(None), READ)
        self.assertEqual(catalog.archive_operations(Known("")), BOTH)
        self.assertEqual(catalog.archive_operations(Known("a:gz")), BOTH)
        self.assertEqual(catalog.dbm_operations(None, "c"), BOTH)
        self.assertEqual(catalog.dbm_operations(None, "r"), READ)
        self.assertEqual(catalog.dbm_operations(Known("n"), "c"), WRITE)
        self.assertEqual(catalog.dbm_operations(Unknown(why="x"), "c"), BOTH)

    def test_call_view_arguments(self) -> None:
        call = catalog.CallView((Known(1), Known(2)), {"third": Known(3)})
        self.assertEqual(call.arg(0, "first"), Known(1))
        self.assertEqual(call.arg(None, "third"), Known(3))
        self.assertEqual(call.arg(1, "second"), Known(2))
        self.assertIsNone(call.arg(2, "missing"))
        self.assertIsNone(call.arg(None))
        # A keyword wins over the position, as in a call that gives both would be a `TypeError` anyway.
        self.assertEqual(catalog.CallView((Known(1),), {"x": Known(9)}).arg(0, "x"), Known(9))

    def test_a_missing_argument_is_an_unknown_object(self) -> None:
        access = catalog.FUNCTIONS[os.remove].accesses(catalog.CallView())
        self.assertEqual(len(access), 1)
        self.assertIsInstance(access[0].obj, Unknown)

    def test_normalized_objects_match_the_vocabulary(self) -> None:
        # The analyzer names a file exactly as `normalize_object` does: `realpath(abspath(path))`.
        link = os.path.join(_ROOT, "link")
        os.symlink(D, link)
        self.addCleanup(os.remove, link)
        plan = plan_of(t_remove, {"p": os.path.join(link, "f.txt")})
        self.assertEqual(plan.nodes[0].obj, os.path.realpath(os.path.abspath(os.path.join(D, "f.txt"))))
        self.assertEqual(plan.nodes[0].obj, normalize_object("file", os.path.join(link, "f.txt")))

    def test_parents(self) -> None:
        self.assertEqual([k.value for k in catalog._parents(Known("/a/b/c"))], ["/a/b", "/a"])
        self.assertEqual([k.value for k in catalog._parents(Known("/a/b/c/"))], ["/a/b", "/a"])
        self.assertEqual([k.value for k in catalog._parents(Known("a/b"))], ["a"])
        self.assertEqual(catalog._parents(Known("/a")), [])
        self.assertEqual(catalog._parents(Unknown(why="x")), [])
        self.assertEqual(catalog._parents(Known(3)), [])


if __name__ == "__main__":
    unittest.main()
