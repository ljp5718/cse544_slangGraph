"""The loop's parts of the catalogue: sockets, statements, `snapshot`, `read`, `replay` and `live_sink`.

Run with:
    PYTHONPATH=workspace python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_catalog_loop.py" -v

Files are made only inside a temporary folder. No raw socket is ever created: the kind of a raw or
packet socket is only computed.
"""

from __future__ import annotations

import io
import json
import operator
import os
import pathlib
import socket
import sqlite3
import subprocess
import tempfile
import unittest

from unfurl import catalog
from unfurl.catalog import Access, CallView, Sink
from unfurl.records import MISSING, LiveCall
from unfurl.values import Known, Unknown


def view(*args, receiver=None, **kwargs) -> CallView:
    return CallView(tuple(Known(a) for a in args), {k: Known(v) for k, v in kwargs.items()}, receiver)


def accesses_of(sink: Sink, *args, receiver=None, **kwargs) -> list[Access]:
    return sink.accesses(view(*args, receiver=receiver, **kwargs))


def live(fn, *args, **kwargs) -> LiveCall:
    return LiveCall(fn, args, kwargs)


class TempFolderCase(unittest.TestCase):
    def setUp(self) -> None:
        self._folder = tempfile.TemporaryDirectory()
        self.addCleanup(self._folder.cleanup)
        self.folder = os.path.realpath(self._folder.name)

    def path(self, name: str) -> str:
        return os.path.join(self.folder, name)

    def make(self, name: str, content: bytes = b"") -> str:
        path = self.path(name)
        with open(path, "wb") as handle:
            handle.write(content)
        return path


# --------------------------------------------------------------------------- sockets
class SocketKindTest(unittest.TestCase):
    def test_kind_names(self) -> None:
        cases = [
            (socket.AF_UNIX, socket.SOCK_STREAM, "unix/stream"),
            (socket.AF_INET, socket.SOCK_DGRAM, "inet/dgram"),
            (socket.AF_INET6, socket.SOCK_STREAM, "inet6/stream"),
            (socket.AF_INET, socket.SOCK_STREAM | socket.SOCK_NONBLOCK, "inet/stream"),
            (socket.AF_INET, socket.SOCK_STREAM | socket.SOCK_NONBLOCK | socket.SOCK_CLOEXEC, "inet/stream"),
            (socket.AF_PACKET, socket.SOCK_RAW, "packet/raw"),
            (socket.AF_NETLINK, socket.SOCK_RAW, "netlink/raw"),
            (socket.AF_UNIX, socket.SOCK_SEQPACKET, "unix/seqpacket"),
            (40, socket.SOCK_STREAM, "family-40/stream"),
            (socket.AF_INET, 9, "inet/type-9"),
        ]
        for family, type_, kind in cases:
            with self.subTest(kind=kind):
                self.assertEqual(catalog.socket_kind_of(family, type_), kind)

    def test_create_entry(self) -> None:
        sink = catalog.function_sink(socket.socket)
        self.assertEqual(sink.result, "handle")

        def kind(*args, **kwargs):
            [access] = accesses_of(sink, *args, **kwargs)
            self.assertEqual((access.cls, access.op), ("socket", "create"))
            return access.obj

        self.assertEqual(kind(socket.AF_UNIX, socket.SOCK_STREAM), Known("unix/stream"))
        self.assertEqual(kind(socket.AF_INET, socket.SOCK_DGRAM), Known("inet/dgram"))
        self.assertEqual(kind(family=socket.AF_INET6), Known("inet6/stream"))
        self.assertEqual(kind(socket.AF_INET, socket.SOCK_STREAM | socket.SOCK_NONBLOCK), Known("inet/stream"))
        self.assertEqual(kind(socket.AF_PACKET, socket.SOCK_RAW), Known("packet/raw"))
        self.assertEqual(kind(), Known("inet/stream"))  # the defaults

    def test_unknown_family_or_type_is_an_unknown_object(self) -> None:
        sink = catalog.function_sink(socket.socket)
        for call in (
            CallView((Unknown(why="x"),)),
            CallView((Known(socket.AF_INET), Unknown(why="x"))),
            CallView((Known("inet"),)),
        ):
            [access] = sink.accesses(call)
            self.assertIsInstance(access.obj, Unknown)

    def test_wrapping_a_descriptor_does_not_guess_the_kind(self) -> None:
        sink = catalog.function_sink(socket.socket)
        [access] = accesses_of(sink, fileno=7)
        self.assertIsInstance(access.obj, Unknown)
        [access] = accesses_of(sink, socket.AF_UNIX, socket.SOCK_STREAM, fileno=7)
        self.assertEqual(access.obj, Known("unix/stream"))

    def test_socketpair_is_not_an_access(self) -> None:
        self.assertIsNone(catalog.function_sink(socket.socketpair))


class SocketMethodTest(unittest.TestCase):
    def sink(self, name: str) -> Sink:
        sink = catalog.method_sink_for_type(socket.socket, name)
        self.assertIsNotNone(sink, name)
        return sink

    def test_connect_and_bind_objects(self) -> None:
        self.assertEqual(accesses_of(self.sink("connect"), "/run/pump.sock"), [Access("net", "connect", Known("unix:/run/pump.sock"))])
        self.assertEqual(accesses_of(self.sink("connect"), b"/run/pump.sock")[0].obj, Known("unix:/run/pump.sock"))
        self.assertEqual(accesses_of(self.sink("connect"), ("example.org", 80))[0].obj, Known(("example.org", 80)))
        self.assertEqual(accesses_of(self.sink("bind"), ("0.0.0.0", 8080)), [Access("net", "listen", Known(("0.0.0.0", 8080)))])
        self.assertEqual(accesses_of(self.sink("bind"), "/tmp/x.sock")[0].obj, Known("unix:/tmp/x.sock"))
        self.assertIsInstance(sink_obj(self.sink("connect")), Unknown)

    def test_sendto_address_position(self) -> None:
        sink = self.sink("sendto")
        self.assertEqual(accesses_of(sink, b"hi", ("h", 9)), [Access("net", "send", Known(("h", 9)))])
        self.assertEqual(accesses_of(sink, b"hi", 0, ("h", 9))[0].obj, Known(("h", 9)))
        self.assertEqual(accesses_of(sink, b"hi", address="/tmp/s")[0].obj, Known("unix:/tmp/s"))

    def test_receiver_is_the_object(self) -> None:
        handle = Known(object())
        for name, op in (("send", "send"), ("sendall", "send"), ("recv", "recv"), ("recv_into", "recv"), ("recvfrom", "recv")):
            with self.subTest(name=name):
                call = CallView((Known(b"x"),), receiver=handle)
                self.assertEqual(self.sink(name).accesses(call), [Access("net", op, handle)])

    def test_results(self) -> None:
        results = {name: self.sink(name).result for name in ("connect", "bind", "send", "sendall", "recv")}
        self.assertEqual(results, {"connect": "none", "bind": "none", "send": "none", "sendall": "none", "recv": "content"})


def sink_obj(sink: Sink) -> object:
    return sink.accesses(CallView((Unknown(why="x"),)))[0].obj


# --------------------------------------------------------------------------- statements
class StatementKindTest(unittest.TestCase):
    def test_reads(self) -> None:
        for sql in (
            "SELECT * FROM t",
            "  \n\tselect 1",
            "-- the lot\nSELECT * FROM t",
            "/* note */ -- more\n  SELECT 1",
            "VALUES (1), (2)",
            "EXPLAIN QUERY PLAN SELECT 1",
            "WITH c AS (SELECT 1) SELECT * FROM c",
            "WITH RECURSIVE c(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM c WHERE n < 3) SELECT n FROM c",
            "with a as (select 'insert (' ), b as materialized (select 2) select * from a, b",
            'WITH "update" AS (SELECT 1) SELECT 1',
        ):
            with self.subTest(sql=sql):
                self.assertEqual(catalog.statement_kind(sql), "read")

    def test_writes(self) -> None:
        for sql in (
            "INSERT INTO t VALUES (1)",
            "UPDATE t SET a = 1",
            "DELETE FROM t",
            "PRAGMA journal_mode = wal",
            "CREATE TABLE t (a)",
            "WITH c AS (SELECT 1) INSERT INTO t SELECT * FROM c",
            "WITH c AS (SELECT 1) DELETE FROM t WHERE a IN (SELECT * FROM c)",
            "-- SELECT\nDROP TABLE t",
            "",
            "   ",
            "selected_things",
            "WITH",
        ):
            with self.subTest(sql=sql):
                self.assertEqual(catalog.statement_kind(sql), "write")

    def test_non_string_is_a_write(self) -> None:
        for value in (None, b"SELECT 1", 5, ["SELECT 1"]):
            with self.subTest(value=value):
                self.assertEqual(catalog.statement_kind(value), "write")  # type: ignore[arg-type]


class StatementEntryTest(unittest.TestCase):
    def test_entries_on_connection_and_cursor(self) -> None:
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        cursor = connection.cursor()
        receiver = Known(connection)
        for owner in (connection, cursor):
            for method, sql, op in (
                ("execute", "SELECT 1", "read"),
                ("execute", "UPDATE t SET a = 1", "write"),
                ("executemany", "INSERT INTO t VALUES (?)", "write"),
                ("executescript", "SELECT 1", "write"),
            ):
                with self.subTest(owner=type(owner).__name__, method=method, sql=sql):
                    sink = catalog.method_sink(owner, method)
                    self.assertEqual(sink.result, "handle")
                    self.assertEqual(sink.accesses(CallView((Known(sql),), receiver=receiver)), [Access("db", op, receiver)])

    def test_statement_not_known_is_a_write(self) -> None:
        sink = catalog.method_sink_for_type(sqlite3.Connection, "execute")
        receiver = Known(object())
        self.assertEqual(sink.accesses(CallView((Unknown(why="x"),), receiver=receiver))[0].op, "write")

    def test_script_keyword(self) -> None:
        sink = catalog.method_sink_for_type(sqlite3.Cursor, "executescript")
        self.assertEqual(sink.accesses(CallView((), {"sql_script": Known("SELECT 1")}, Known(1)))[0].op, "write")


class ChdirTest(unittest.TestCase):
    def test_chdir_stats_its_path(self) -> None:
        sink = catalog.function_sink(os.chdir)
        self.assertEqual(accesses_of(sink, "/srv/data"), [Access("file", "stat", Known("/srv/data"))])
        self.assertEqual(accesses_of(sink, path="/srv/x")[0].obj, Known("/srv/x"))


class HandleWritersTest(unittest.TestCase):
    def test_json_dump(self) -> None:
        writer = catalog.HANDLE_WRITERS[json.dump]
        data = {"b": [1, 2], "a": "x"}
        self.assertEqual(writer((data, object()), {}), json.dumps(data))
        self.assertEqual(writer((data, object()), {"indent": 2, "sort_keys": True}), json.dumps(data, indent=2, sort_keys=True))
        self.assertEqual(writer((), {"obj": [1], "fp": object()}), "[1]")
        self.assertNotIn(json.dump, catalog.FUNCTIONS)  # not a sink
        self.assertNotIn(json.dump, catalog.LOOP_FUNCTIONS)


# --------------------------------------------------------------------------- read and replay: files
class ReadFileTest(TempFolderCase):
    def test_read_returns_bytes(self) -> None:
        path = self.make("a.bin", b"\x00abc\r\n")
        self.assertEqual(catalog.function_sink(open).read(path), b"\x00abc\r\n")
        self.assertEqual(catalog.function_sink(open).read(self.make("empty")), b"")

    def test_read_raises_what_open_raises(self) -> None:
        read = catalog.function_sink(open).read
        with self.assertRaises(FileNotFoundError):
            read(self.path("missing"))
        with self.assertRaises(IsADirectoryError):
            read(self.folder)

    def test_read_a_file_nobody_may_read(self) -> None:
        path = self.make("secret", b"x")
        os.chmod(path, 0)
        if os.access(path, os.R_OK):  # running as root
            self.skipTest("permissions are not enforced here")
        with self.assertRaises(PermissionError):
            catalog.function_sink(open).read(path)

    def test_too_large(self) -> None:
        read = catalog.function_sink(open).read
        limit = catalog.MAX_READ_BYTES
        self.assertEqual(limit, 1024 * 1024)
        self.assertEqual(len(read(self.make("exact", b"x" * limit))), limit)
        with self.assertRaises(catalog.TooLarge):
            read(self.make("big", b"x" * (limit + 1)))

    def test_a_pipe_is_not_waited_for(self) -> None:
        fifo = self.path("fifo")
        os.mkfifo(fifo)
        with self.assertRaises(catalog.TooLarge):
            catalog.function_sink(open).read(fifo)

    def test_the_same_read_is_on_the_path_readers(self) -> None:
        for method in ("open", "read_text", "read_bytes"):
            sink = catalog.method_sink_for_type(pathlib.Path, method)
            self.assertIs(sink.read, catalog.read_file_bytes)
        self.assertIs(catalog.function_sink(io.open), catalog.function_sink(open))


class ReplayOpenTest(TempFolderCase):
    """The replayed file is what `open` returns for the same arguments, over a private copy."""

    def check(self, path: str, *args, **kwargs) -> None:
        sink = catalog.function_sink(open)
        pinned = sink.read(path)
        with open(path, *args, **kwargs) as real, sink.replay(pinned, live(open, path, *args, **kwargs)) as copy:
            self.assertIs(type(copy), type(real))
            self.assertEqual(copy.name, real.name)
            self.assertEqual(copy.mode, real.mode)
            self.assertEqual(copy.read(), real.read())
            self.assertTrue(copy.seekable())

    def test_text(self) -> None:
        path = self.make("t.txt", "line one\r\nline two\n".encode())
        self.check(path)
        self.check(path, "r")
        self.check(path, "rt")

    def test_binary(self) -> None:
        path = self.make("b.bin", b"\x00\x01\x02\r\n")
        self.check(path, "rb")
        self.check(path, "rb", buffering=0)
        self.check(path, "rb", 0)

    def test_encoding_and_newline(self) -> None:
        path = self.make("e.txt", "café\r\nx\ry\n".encode("latin-1"))
        self.check(path, encoding="latin-1")
        self.check(path, "r", encoding="latin-1", newline="")
        self.check(path, "r", -1, "latin-1", None, "\r")
        self.check(path, encoding="utf-8", errors="replace")

    def test_decoding_error_surfaces_on_read(self) -> None:
        path = self.make("bad.txt", b"\xff\xfe")
        sink = catalog.function_sink(open)
        with sink.replay(sink.read(path), live(open, path, encoding="utf-8")) as copy:
            with self.assertRaises(UnicodeDecodeError):
                copy.read()

    def test_file_as_keyword_and_path_object(self) -> None:
        path = self.make("k.txt", b"kk")
        sink = catalog.function_sink(open)
        with sink.replay(b"kk", live(open, file=path)) as copy:
            self.assertEqual(copy.name, path)
        with sink.replay(b"kk", live(open, pathlib.Path(path))) as copy, open(pathlib.Path(path)) as real:
            self.assertEqual(copy.name, real.name)
            self.assertIs(type(copy.name), str)

    def test_the_copy_is_private(self) -> None:
        path = self.make("p.txt", b"before")
        sink = catalog.function_sink(open)
        pinned = sink.read(path)
        with open(path, "wb") as handle:
            handle.write(b"after")
        with sink.replay(pinned, live(open, path)) as copy:
            self.assertEqual(copy.read(), "before")  # what was read, not what is there now
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), b"after")

    def test_write_modes_are_refused(self) -> None:
        sink = catalog.function_sink(open)
        for mode in ("w", "a", "x", "r+", "wb", "ab+"):
            with self.subTest(mode=mode), self.assertRaises(TypeError):
                sink.replay(b"", live(open, "/x", mode))

    def test_a_bad_mode_is_the_error_open_gives(self) -> None:
        sink = catalog.function_sink(open)
        with self.assertRaises(ValueError):
            sink.replay(b"", live(open, "/x", "rq"))

    def test_no_descriptor_is_left_open(self) -> None:
        sink = catalog.function_sink(open)
        before = len(os.listdir("/proc/self/fd"))
        for _ in range(5):
            with self.assertRaises(ValueError):
                sink.replay(b"", live(open, "/x", "rq"))
        self.assertEqual(len(os.listdir("/proc/self/fd")), before)

    def test_path_open(self) -> None:
        path = self.make("po.txt", b"a\r\nb")
        sink = catalog.method_sink_for_type(pathlib.Path, "open")
        target = pathlib.Path(path)
        pinned = sink.read(path)
        for args, kwargs in (((), {}), (("rb",), {}), (("r",), {"encoding": "ascii", "newline": ""})):
            with self.subTest(args=args, kwargs=kwargs):
                with target.open(*args, **kwargs) as real, sink.replay(pinned, live(target.open, *args, **kwargs)) as copy:
                    self.assertIs(type(copy), type(real))
                    self.assertEqual(copy.name, real.name)
                    self.assertEqual(copy.read(), real.read())
        with self.assertRaises(TypeError):
            sink.replay(pinned, live(target.open, "w"))

    def test_read_text_and_read_bytes(self) -> None:
        path = self.make("rt.txt", "café\r\nx".encode("latin-1"))
        target = pathlib.Path(path)
        read_text = catalog.method_sink_for_type(pathlib.Path, "read_text")
        read_bytes = catalog.method_sink_for_type(pathlib.Path, "read_bytes")
        pinned = read_text.read(path)
        for kwargs in ({"encoding": "latin-1"}, {"encoding": "latin-1", "errors": "strict"}):
            self.assertEqual(read_text.replay(pinned, live(target.read_text, **kwargs)), target.read_text(**kwargs))
        self.assertEqual(read_text.replay(pinned, live(target.read_text, "latin-1")), target.read_text("latin-1"))
        self.assertEqual(read_text.replay(b"a\r\nb", live(target.read_text)), "a\nb")  # universal newlines
        self.assertEqual(read_bytes.replay(pinned, live(target.read_bytes)), target.read_bytes())
        self.assertIs(type(read_bytes.replay(pinned, live(target.read_bytes))), bytes)
        with self.assertRaises(UnicodeDecodeError):
            read_text.replay(b"\xff", live(target.read_text, encoding="utf-8"))


# --------------------------------------------------------------------------- read and replay: environment, folders, checks
class EnvironmentTest(unittest.TestCase):
    SET = "UNFURL_TEST_SET"
    UNSET = "UNFURL_TEST_UNSET"

    def setUp(self) -> None:
        os.environ[self.SET] = "value"
        os.environ.pop(self.UNSET, None)
        self.addCleanup(os.environ.pop, self.SET, None)

    def entry(self, name: str) -> Sink:
        sink = catalog.method_sink(os.environ, name)
        self.assertIsNotNone(sink.read)
        return sink

    def test_read(self) -> None:
        read = self.entry("get").read
        self.assertEqual(read(self.SET), "value")
        self.assertIsNone(read(self.UNSET))
        self.assertIs(catalog.function_sink(os.getenv).read, read)

    def test_get(self) -> None:
        sink = self.entry("get")
        for name, pinned, default_given, expected in (
            (self.SET, "value", False, "value"),
            (self.SET, "value", True, "value"),
            (self.UNSET, None, False, None),
            (self.UNSET, None, True, "fallback"),
        ):
            with self.subTest(name=name, default=default_given):
                args = (name, "fallback") if default_given else (name,)
                self.assertEqual(sink.replay(pinned, live(os.environ.get, *args)), expected)
        self.assertEqual(sink.replay(None, live(os.environ.get, self.UNSET, default="kw")), "kw")

    def test_getenv(self) -> None:
        sink = catalog.function_sink(os.getenv)
        self.assertEqual(sink.replay("value", live(os.getenv, self.SET)), "value")
        self.assertIsNone(sink.replay(None, live(os.getenv, self.UNSET)))
        self.assertEqual(sink.replay(None, live(os.getenv, self.UNSET, "d")), "d")
        self.assertEqual(sink.replay(None, live(os.getenv, self.UNSET, default="d")), "d")

    def test_getitem(self) -> None:
        sink = self.entry("__getitem__")
        self.assertEqual(sink.replay("value", live(os.environ.__getitem__, self.SET)), "value")
        with self.assertRaises(KeyError) as bound:
            sink.replay(None, live(os.environ.__getitem__, self.UNSET))
        self.assertEqual(bound.exception.args, (self.UNSET,))
        with self.assertRaises(KeyError) as via_operator:
            sink.replay(None, live(operator.getitem, os.environ, self.UNSET))
        self.assertEqual(via_operator.exception.args, (self.UNSET,))

    def test_contains(self) -> None:
        sink = self.entry("__contains__")
        self.assertIs(sink.replay("value", live(os.environ.__contains__, self.SET)), True)
        self.assertIs(sink.replay("", live(os.environ.__contains__, self.SET)), True)  # set, but empty
        self.assertIs(sink.replay(None, live(os.environ.__contains__, self.UNSET)), False)


class ListdirTest(TempFolderCase):
    def test_read_and_replay(self) -> None:
        self.make("a")
        self.make("b")
        os.mkdir(self.path("sub"))
        sink = catalog.function_sink(os.listdir)
        pinned = sink.read(self.folder)
        self.assertIsInstance(pinned, tuple)
        self.assertEqual(sorted(pinned), ["a", "b", "sub"])
        first = sink.replay(pinned, live(os.listdir, self.folder))
        self.assertIsInstance(first, list)
        self.assertEqual(first, list(pinned))
        first.append("changed")
        self.assertEqual(sink.replay(pinned, live(os.listdir)), list(pinned))  # a fresh list each time
        self.assertEqual(sink.replay(pinned, live(os.listdir, self.folder.encode())), [os.fsencode(x) for x in pinned])

    def test_read_raises(self) -> None:
        sink = catalog.function_sink(os.listdir)
        with self.assertRaises(FileNotFoundError):
            sink.read(self.path("missing"))
        with self.assertRaises(NotADirectoryError):
            sink.read(self.make("plain"))


class PathFactsTest(TempFolderCase):
    FUNCTIONS = (os.path.exists, os.path.isfile, os.path.isdir)

    def test_read(self) -> None:
        file = self.make("f", b"12345")
        read = catalog.function_sink(os.path.exists).read
        self.assertEqual(read(file), {"exists": True, "is_file": True, "is_dir": False, "size": 5})
        self.assertEqual(read(self.folder)["is_dir"], True)
        self.assertEqual(read(self.folder)["is_file"], False)
        self.assertEqual(read(self.path("missing")), {"exists": False, "is_file": False, "is_dir": False, "size": None})
        self.assertEqual(read(os.path.join(file, "below")), {"exists": False, "is_file": False, "is_dir": False, "size": None})

    def test_links_are_followed(self) -> None:
        file = self.make("target", b"abc")
        os.symlink(file, self.path("link"))
        os.symlink(self.path("nowhere"), self.path("dangling"))
        read = catalog.function_sink(os.path.exists).read
        self.assertEqual(read(self.path("link")), {"exists": True, "is_file": True, "is_dir": False, "size": 3})
        self.assertFalse(read(self.path("dangling"))["exists"])

    def test_replay_returns_what_the_real_function_returns(self) -> None:
        file = self.make("f", b"12345")
        os.mkdir(self.path("d"))
        read = catalog.function_sink(os.path.exists).read
        for path in (file, self.path("d"), self.path("missing")):
            pinned = read(path)
            for function in self.FUNCTIONS:
                with self.subTest(function=function.__name__, path=path):
                    self.assertIs(catalog.function_sink(function).replay(pinned, live(function, path)), function(path))
            target = pathlib.Path(path)
            for name in ("exists", "is_file", "is_dir"):
                with self.subTest(method=name, path=path):
                    sink = catalog.method_sink_for_type(pathlib.Path, name)
                    self.assertEqual(sink.read(path), pinned)
                    self.assertIs(sink.replay(pinned, live(getattr(target, name))), getattr(target, name)())

    def test_getsize(self) -> None:
        file = self.make("f", b"12345")
        sink = catalog.function_sink(os.path.getsize)
        self.assertEqual(sink.replay(sink.read(file), live(os.path.getsize, file)), 5)
        missing = self.path("missing")
        with self.assertRaises(FileNotFoundError) as raised:
            sink.replay(sink.read(missing), live(os.path.getsize, missing))
        self.assertEqual(raised.exception.filename, missing)
        with self.assertRaises(FileNotFoundError):
            os.path.getsize(missing)


# --------------------------------------------------------------------------- snapshots
class SnapshotTest(unittest.TestCase):
    def test_plain_data_is_returned_as_it_is(self) -> None:
        for value in (None, True, 3, 2.5, "s", b"b", (1, "a"), [1, [2, 3]], frozenset({1, 2}), {"a": [1, {"b": None}]}, (), {}):
            with self.subTest(value=value):
                self.assertEqual(catalog.snapshot_of(None, value), value)
                self.assertEqual(catalog.snapshot_of(catalog.function_sink(os.path.exists), True), True)

    def test_a_snapshot_does_not_alias_the_tool_s_list(self) -> None:
        rows = [1, 2]
        snap = catalog.snapshot_of(None, rows)
        rows.append(3)
        self.assertEqual(snap, [1, 2])

    def test_depth(self) -> None:
        four = [[[[1]]]]
        self.assertEqual(catalog.snapshot_of(None, four), four)
        self.assertIs(catalog.snapshot_of(None, [[[[[1]]]]]), MISSING)
        self.assertEqual(catalog.snapshot_of(None, {"a": ({"b": [1]},)}), {"a": ({"b": [1]},)})
        self.assertIs(catalog.snapshot_of(None, {"a": ({"b": [[1]]},)}), MISSING)

    def test_size(self) -> None:
        self.assertEqual(len(catalog.snapshot_of(None, list(range(10_000)))), 10_000)
        self.assertIs(catalog.snapshot_of(None, list(range(10_001))), MISSING)
        self.assertIs(catalog.snapshot_of(None, [list(range(6_000)), list(range(6_000))]), MISSING)

    def test_not_plain(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "x")
            with open(path, "w") as handle:
                self.assertIs(catalog.snapshot_of(None, handle), MISSING)
            self.assertIs(catalog.snapshot_of(None, os.stat(folder)), MISSING)  # a tuple, but not plain
            self.assertIs(catalog.snapshot_of(None, pathlib.Path(folder)), MISSING)
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        self.assertIs(catalog.snapshot_of(None, connection), MISSING)
        with socket.socket() as plain_socket:
            self.assertIs(catalog.snapshot_of(None, plain_socket), MISSING)
        self.assertIs(catalog.snapshot_of(None, [object()]), MISSING)
        self.assertIs(catalog.snapshot_of(None, {"a": {1, 2}}), MISSING)  # a `set` is mutable and not in the list

    def test_cursor(self) -> None:
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        connection.execute("CREATE TABLE t (a)")
        connection.executemany("INSERT INTO t VALUES (?)", [(1,), (2,), (3,)])
        sink = catalog.method_sink(connection, "execute")
        cursor = connection.execute("UPDATE t SET a = a + 1 WHERE a > 1")
        snap = catalog.snapshot_of(sink, cursor)
        self.assertIsInstance(snap, catalog.Snap)
        self.assertEqual(snap.rowcount, 2)
        self.assertEqual(snap.lastrowid, cursor.lastrowid)
        # Without the sink's snapshot a cursor is a live object.
        self.assertIs(catalog.snapshot_of(None, cursor), MISSING)
        # On a cursor's own `execute` too.
        own = connection.cursor()
        again = catalog.snapshot_of(catalog.method_sink(own, "executemany"), own.executemany("INSERT INTO t VALUES (?)", [(9,)]))
        self.assertEqual(again.rowcount, 1)
        self.assertIs(sink.snapshot(object()), MISSING)

    def test_subprocess_run(self) -> None:
        sink = catalog.function_sink(subprocess.run)
        done = subprocess.run(["true"])
        snap = catalog.snapshot_of(sink, done)
        self.assertEqual((snap.returncode, snap.stdout, snap.stderr, snap.args), (0, None, None, ["true"]))
        captured = subprocess.run(["echo", "hi"], capture_output=True)
        snap = catalog.snapshot_of(sink, captured)
        self.assertEqual((snap.returncode, snap.stdout, snap.stderr), (0, b"hi\n", b""))
        text = subprocess.run(["echo", "hi"], capture_output=True, text=True)
        self.assertEqual(catalog.snapshot_of(sink, text).stdout, "hi\n")
        failed = subprocess.run(["false"])
        self.assertEqual(catalog.snapshot_of(sink, failed).returncode, 1)

    def test_other_subprocess_calls_are_plain(self) -> None:
        self.assertEqual(catalog.snapshot_of(catalog.function_sink(subprocess.call), subprocess.call(["true"])), 0)
        self.assertEqual(catalog.snapshot_of(catalog.function_sink(subprocess.check_call), subprocess.check_call(["true"])), 0)
        self.assertEqual(catalog.snapshot_of(catalog.function_sink(subprocess.check_output), subprocess.check_output(["echo", "x"])), b"x\n")

    def test_live_objects(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "w"), "w") as handle:
                self.assertIs(catalog.snapshot_of(catalog.function_sink(open), handle), MISSING)
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        self.assertIs(catalog.snapshot_of(catalog.function_sink(sqlite3.connect), connection), MISSING)
        with socket.socket() as plain_socket:
            self.assertIs(catalog.snapshot_of(catalog.function_sink(socket.create_connection), plain_socket), MISSING)


# --------------------------------------------------------------------------- live_sink
class LiveSinkTest(TempFolderCase):
    def test_plain_function(self) -> None:
        sink, call = catalog.live_sink(live(open, "/a/b", "rb"))
        self.assertIs(sink, catalog.function_sink(open))
        self.assertEqual(call.args, (Known("/a/b"), Known("rb")))
        self.assertIsNone(call.receiver)
        self.assertEqual(sink.accesses(call), [Access("file", "read", Known("/a/b"))])

        sink, call = catalog.live_sink(live(os.remove, path="/x"))
        self.assertEqual(sink.accesses(call), [Access("file", "delete", Known("/x"))])
        self.assertEqual(call.kwargs, {"path": Known("/x")})

    def test_loop_entries_are_found(self) -> None:
        sink, call = catalog.live_sink(live(socket.socket, socket.AF_UNIX, socket.SOCK_STREAM))
        self.assertEqual(sink.accesses(call), [Access("socket", "create", Known("unix/stream"))])
        sink, call = catalog.live_sink(live(os.chdir, "/srv"))
        self.assertEqual(sink.accesses(call), [Access("file", "stat", Known("/srv"))])

    def test_bound_method_of_the_environment(self) -> None:
        sink, call = catalog.live_sink(live(os.environ.get, "HOME", "x"))
        self.assertIs(sink, catalog.method_sink(os.environ, "get"))
        self.assertEqual(call.args, (Known("HOME"), Known("x")))
        self.assertEqual(call.receiver, Known(os.environ))
        self.assertEqual(sink.accesses(call), [Access("env", "read", Known("HOME"))])

    def test_operator_forms_on_the_environment(self) -> None:
        for function, method, args, op in (
            (operator.getitem, "__getitem__", ("X",), "read"),
            (operator.setitem, "__setitem__", ("X", "v"), "write"),
            (operator.delitem, "__delitem__", ("X",), "write"),
            (operator.contains, "__contains__", ("X",), "read"),
        ):
            with self.subTest(function=function.__name__):
                sink, call = catalog.live_sink(live(function, os.environ, *args))
                self.assertIs(sink, catalog.method_sink(os.environ, method))
                self.assertEqual(call.args, tuple(Known(a) for a in args))
                self.assertEqual(call.receiver, Known(os.environ))
                self.assertEqual(sink.accesses(call), [Access("env", op, Known("X"))])

    def test_operator_on_something_else_is_not_an_access(self) -> None:
        self.assertIsNone(catalog.live_sink(live(operator.getitem, {"X": 1}, "X")))
        self.assertIsNone(catalog.live_sink(live(operator.getitem, [1], 0)))
        self.assertIsNone(catalog.live_sink(live(operator.getitem)))

    def test_path_method(self) -> None:
        path = pathlib.Path(self.folder) / "f.txt"
        sink, call = catalog.live_sink(live(path.read_text, encoding="utf-8"))
        self.assertIs(sink, catalog.method_sink(path, "read_text"))
        self.assertEqual(call.receiver, Known(path))
        self.assertEqual(sink.accesses(call), [Access("file", "read", Known(path))])
        self.assertEqual(call.kwargs, {"encoding": Known("utf-8")})

    def test_sqlite_connection_execute(self) -> None:
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        sink, call = catalog.live_sink(live(connection.execute, "SELECT 1"))
        self.assertEqual(sink.accesses(call), [Access("db", "read", Known(connection))])
        sink, call = catalog.live_sink(live(connection.cursor().execute, "DELETE FROM t"))
        self.assertEqual(sink.accesses(call)[0].op, "write")

    def test_socket_method(self) -> None:
        with socket.socket(socket.AF_UNIX) as unix:
            sink, call = catalog.live_sink(live(unix.connect, "/run/x.sock"))
            self.assertEqual(sink.accesses(call), [Access("net", "connect", Known("unix:/run/x.sock"))])
            sink, call = catalog.live_sink(live(unix.send, b"hi"))
            self.assertEqual(sink.accesses(call), [Access("net", "send", Known(unix))])

    def test_calls_that_are_not_accesses(self) -> None:
        self.assertIsNone(catalog.live_sink(live(len, "x")))
        self.assertIsNone(catalog.live_sink(live(socket.socketpair)))
        self.assertIsNone(catalog.live_sink(live(json.dumps, {})))
        self.assertIsNone(catalog.live_sink(live(lambda: None)))
        self.assertIsNone(catalog.live_sink(live("not callable")))
        self.assertIsNone(catalog.live_sink(live(os.environ.keys)))
        self.assertIsNone(catalog.live_sink(live(io.StringIO().write, "x")))

    def test_the_view_holds_real_values(self) -> None:
        _, call = catalog.live_sink(live(open, pathlib.Path("/p"), mode="r"))
        self.assertEqual(call.args[0].value, pathlib.Path("/p"))
        self.assertIsInstance(call, CallView)
        self.assertEqual(call.arg(1, "mode"), Known("r"))


# --------------------------------------------------------------------------- Phase A2 additions
class ShowStatementTest(unittest.TestCase):
    def test_marks_are_replaced_in_order_by_sql_literals(self) -> None:
        shown = catalog.show_statement("UPDATE s SET n = n - 1 WHERE id = ? AND k = ?", ("sku-7", 3))
        self.assertEqual(shown, "UPDATE s SET n = n - 1 WHERE id = 'sku-7' AND k = 3")

    def test_values_are_written_the_way_sqlite_reads_them(self) -> None:
        cases = [(None, "NULL"), (True, "1"), (2.5, "2.5"), ("o'k", "'o''k'"), (b"\x01\xff", "X'01ff'")]
        for value, text in cases:
            with self.subTest(value=value):
                self.assertEqual(catalog.show_statement("SELECT ?", [value]), f"SELECT {text}")

    def test_named_parameters_take_a_mapping(self) -> None:
        self.assertEqual(catalog.show_statement("SELECT :a, @b, $c", {"a": 1, "b": "x", "c": None}), "SELECT 1, 'x', NULL")

    def test_marks_in_quotes_comments_and_brackets_are_left_alone(self) -> None:
        sql = "SELECT '?', \"?\", [?], `?` -- ?\n/* ? */ FROM t WHERE a = ?"
        shown = catalog.show_statement(sql, (5,))
        self.assertEqual(shown, "SELECT '?', \"?\", [?], `?` -- ?\n/* ? */ FROM t WHERE a = 5")

    def test_a_statement_that_does_not_fit_its_parameters_is_not_shown(self) -> None:
        self.assertIsNone(catalog.show_statement("SELECT ?, ?", (1,)))
        self.assertIsNone(catalog.show_statement("SELECT ?", (1, 2)))
        self.assertIsNone(catalog.show_statement("SELECT :a", {"b": 1}))
        self.assertIsNone(catalog.show_statement("SELECT ?1", (1,)))
        self.assertIsNone(catalog.show_statement("SELECT ?", {"a": 1}))
        self.assertIsNone(catalog.show_statement("SELECT 1", None))
        self.assertIsNone(catalog.show_statement(b"SELECT ?", (1,)))  # type: ignore[arg-type]

    def test_a_statement_with_no_marks_and_no_parameters(self) -> None:
        self.assertEqual(catalog.show_statement("SELECT 1", ()), "SELECT 1")


class RunValuedTest(unittest.TestCase):
    def test_the_clock_randomness_and_the_process_id_are_listed(self) -> None:
        import datetime
        import random
        import secrets
        import time
        import uuid

        for fn in (
            time.time, time.monotonic_ns, time.perf_counter, datetime.datetime.now, datetime.datetime.utcnow,
            datetime.date.today, random.random, random.randint, random.choice, uuid.uuid4, secrets.token_hex,
            secrets.choice, os.getpid, os.urandom,
        ):  # fmt: skip
            with self.subTest(fn=fn):
                self.assertIn(fn, catalog.RUN_VALUED)

    def test_they_are_not_resource_accesses_and_the_old_tables_do_not_know_them(self) -> None:
        import time

        self.assertIsNone(catalog.function_sink(time.time))
        self.assertNotIn(time.time, catalog.FUNCTIONS)
        self.assertNotIn(time.time, catalog.LOOP_FUNCTIONS)

    def test_calls_that_do_touch_a_resource_are_not_among_them(self) -> None:
        for fn in (open, os.listdir, os.getcwd, os.getenv):
            self.assertNotIn(fn, catalog.RUN_VALUED)


class PureInTheLoopTest(unittest.TestCase):
    def test_bytearray_is_pure(self) -> None:
        self.assertTrue(catalog.is_pure_callable(bytearray))
        buffer = bytearray(b"ab\n")
        self.assertTrue(catalog.is_pure_method(buffer, "endswith"))
        self.assertTrue(catalog.is_pure_method(buffer, "decode"))

    def test_the_changing_methods_of_a_bytearray_are_never_pure(self) -> None:
        buffer = bytearray()
        for name in ("extend", "append", "insert", "pop", "clear", "remove", "reverse"):
            with self.subTest(name=name):
                self.assertFalse(catalog.is_pure_method(buffer, name))


class OpenedObjectTest(unittest.TestCase):
    def test_a_write_through_an_open_file_is_a_write_of_the_files_name(self) -> None:
        for method, action in (("write", "write"), ("writelines", "write"), ("read", "read"), ("readline", "read"), ("__iter__", "read")):
            with self.subTest(method=method):
                sink = catalog.OPENED_FILE_METHODS[method]
                self.assertEqual(
                    sink.accesses(CallView((), {}, Known("/srv/x.log"))), [Access("file", action, Known("/srv/x.log"))]
                )

    def test_the_reads_give_a_value_only_the_tool_has(self) -> None:
        for method in ("read", "readline", "readlines", "__iter__", "__next__", "readinto"):
            self.assertIn(catalog.OPENED_FILE_METHODS[method].name, catalog.POSITIONAL_SINKS)
        self.assertNotIn(catalog.OPENED_FILE_METHODS["write"].name, catalog.POSITIONAL_SINKS)

    def test_what_stays_part_of_the_object_is_quiet(self) -> None:
        for name in ("close", "flush", "commit", "rollback", "settimeout", "setsockopt", "shutdown"):
            self.assertIn(name, catalog.OPENED_QUIET)
        for name in ("write", "send", "sendall", "truncate"):
            self.assertNotIn(name, catalog.OPENED_QUIET)

    def test_the_handles_the_walk_makes_keep_their_quiet_methods(self) -> None:
        for name in ("settimeout", "setblocking", "setsockopt", "shutdown", "listen"):
            self.assertIn(name, catalog.LOOP_HANDLE_QUIET)
        self.assertIn("commit", catalog.HANDLE_QUIET)


if __name__ == "__main__":
    unittest.main()
