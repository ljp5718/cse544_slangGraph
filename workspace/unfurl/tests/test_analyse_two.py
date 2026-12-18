"""`specialize.analyse`, second part: statements and sockets through a handle, methods of the tool's own classes,
handles opened before the call, the current folder, pinned values, `try`/`finally`, run-valued calls.

Run with:
    PYTHONPATH=workspace python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_analyse_two.py" -v

The tools below are only analysed, never run. What they reach (a database, a socket, a log file) is made in a
temporary folder by `setUpModule` and removed by `tearDownModule`; the paths in the tools themselves are made up.
"""

from __future__ import annotations

import datetime
import importlib
import json
import os
import pathlib
import random
import secrets
import socket
import sqlite3
import sys
import tempfile
import time
import unittest
import uuid

from unfurl import catalog, handles, records
from unfurl.records import RUN, After, Result, hops, validate, waits
from unfurl.specialize import analyse

from .test_analyse import by_resource, first_cond, is_, line_of

WORKSPACE = pathlib.Path(__file__).resolve().parents[2]
if str(WORKSPACE) not in sys.path:
    sys.path.insert(0, str(WORKSPACE))

# Opened when the module is set up, so that the tools below reach them as globals (docs/loop.md §8).
LOG = None
SERVICE_LOG = None
CONNECTION = None
CLIENT = None
_TEMP = None
_SERVER = None
_KEEP: list = []


def setUpModule() -> None:
    global LOG, SERVICE_LOG, CONNECTION, CLIENT, _TEMP, _SERVER
    _TEMP = tempfile.TemporaryDirectory()
    folder = os.path.realpath(_TEMP.name)
    LOG = open(os.path.join(folder, "tool.log"), "a")
    SERVICE_LOG = open(os.path.join(folder, "service.log"), "a")
    CONNECTION = sqlite3.connect(os.path.join(folder, "stock.db"))
    _SERVER = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    _SERVER.bind(os.path.join(folder, "peer.sock"))
    _SERVER.listen()
    CLIENT = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    CLIENT.connect(os.path.join(folder, "peer.sock"))


def tearDownModule() -> None:
    for thing in (LOG, SERVICE_LOG, CONNECTION, CLIENT, _SERVER, *_KEEP):
        try:
            thing.close()
        except Exception:  # noqa: BLE001
            pass
    if _TEMP is not None:
        _TEMP.cleanup()


def folder() -> str:
    return os.path.realpath(_TEMP.name)  # type: ignore[union-attr]


def pairs(S: records.Analysis) -> list[tuple[str, object]]:
    """(action, resource value or None) of every access, in program order."""
    return [(a.action, a.resource.value if a.resource.has_value else None) for a in S.accesses]


# ====================================================================================== 1. statements and sockets
DB_FILE = "/srv/shop/stock.db"


def tool_statement(item):
    con = sqlite3.connect(DB_FILE)
    con.execute("UPDATE stock SET n = n - 1 WHERE id = ?", (item,))
    con.commit()
    con.close()


def tool_statement_kinds():
    con = sqlite3.connect(DB_FILE)
    cur = con.cursor()
    cur.execute("SELECT n FROM stock")
    cur.executemany("INSERT INTO log VALUES (?)", [(1,), (2,)])
    con.executescript("DELETE FROM old")
    con.rollback()
    con.close()


def tool_with_connection():
    with sqlite3.connect(DB_FILE) as con:
        con.execute("DELETE FROM t")


def tool_statement_parameters(path):
    wanted = open(path).read()
    con = sqlite3.connect(DB_FILE)
    con.execute("DELETE FROM t WHERE id = ?", (wanted,))


def tool_named_parameters():
    con = sqlite3.connect(DB_FILE)
    con.execute("UPDATE t SET a = :a WHERE b = ? -- ?", {"a": None})


def tool_statement_text_from_a_read(path):
    text = open(path).read()
    con = sqlite3.connect(DB_FILE)
    con.execute(text)


def tool_memory_database():
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE t (x)")
    con.execute("INSERT INTO t VALUES (1)")
    return con.execute("SELECT x FROM t").fetchall()


def tool_unknown_database(path):
    where = open(path).read()
    con = sqlite3.connect(where)
    con.execute("DELETE FROM t")


def tool_rowcount():
    con = sqlite3.connect(DB_FILE)
    cur = con.execute("DELETE FROM t")
    if cur.rowcount == 0:
        os.remove("/srv/nothing-deleted")
    return cur.lastrowid


def tool_lastrowid():
    con = sqlite3.connect(DB_FILE)
    cur = con.execute("INSERT INTO t VALUES (1)")
    os.remove(f"/srv/row-{cur.lastrowid}")


def tool_statement_in_helper():
    con = sqlite3.connect(DB_FILE)
    store(con)


def store(con):
    con.execute("INSERT INTO t VALUES (1)")


def tool_statement_through_a_taken_method():
    con = sqlite3.connect(DB_FILE)
    run = con.execute
    run("DELETE FROM t")


class TestStatements(unittest.TestCase):
    def test_a_statement_is_after_the_open_and_names_the_database_the_open_named(self) -> None:
        S = analyse(tool_statement, {"item": "sku-7"}, {})
        self.assertEqual(pairs(S), [("db::open", DB_FILE), ("db::write", DB_FILE)])
        opened, statement = S.accesses
        self.assertEqual(opened.when, frozenset())
        self.assertEqual(statement.when, frozenset({After(opened.where)}))
        self.assertEqual(validate(S), [])

    def test_the_context_shows_the_parameters_in_place_of_the_marks(self) -> None:
        S = analyse(tool_statement, {"item": "sku-7"}, {})
        statement = S.accesses[1]
        self.assertEqual(statement.context.value, "UPDATE stock SET n = n - 1 WHERE id = 'sku-7'")
        self.assertEqual(statement.context.reads, frozenset())

    def test_named_parameters_and_marks_inside_text_or_comments_are_left_alone(self) -> None:
        S = analyse(tool_named_parameters, {}, {})
        # `?` is not given a value (only a mapping), so the question shows the statement as it is.
        self.assertEqual(S.accesses[1].context.value, "UPDATE t SET a = :a WHERE b = ? -- ?")

    def test_a_statement_that_only_reads_is_a_read_and_the_others_are_writes(self) -> None:
        S = analyse(tool_statement_kinds, {}, {})
        self.assertEqual(
            [a.action for a in S.accesses], ["db::open", "db::read", "db::write", "db::write"]
        )
        opened = S.accesses[0]
        for statement in S.accesses[1:]:
            self.assertEqual(statement.resource.value, DB_FILE)
            self.assertEqual(statement.when, frozenset({After(opened.where)}))  # the cursor is the connection's handle
        self.assertEqual(S.accesses[1].context.value, "SELECT n FROM stock")
        self.assertEqual(S.accesses[2].context.value, "INSERT INTO log VALUES (?)")  # many rows: the text only
        self.assertEqual(S.accesses[3].context.value, "DELETE FROM old")

    def test_commit_rollback_and_close_are_part_of_the_handle_and_make_no_record(self) -> None:
        S = analyse(tool_statement_kinds, {}, {})
        self.assertEqual(len(S.accesses), 4)
        S = analyse(tool_statement, {"item": "a"}, {})
        self.assertEqual(len(S.accesses), 2)

    def test_a_connection_used_in_a_with_block(self) -> None:
        S = analyse(tool_with_connection, {}, {})
        self.assertEqual(pairs(S), [("db::open", DB_FILE), ("db::write", DB_FILE)])
        self.assertEqual(S.accesses[1].when, frozenset({After(S.accesses[0].where)}))

    def test_parameters_not_known_yet_make_the_question_wait_for_them(self) -> None:
        S = analyse(tool_statement_parameters, {"path": "/srv/id.txt"}, {})
        read, opened, statement = S.accesses
        self.assertFalse(statement.context.has_value)
        self.assertEqual(statement.context.reads, frozenset({read.where}))
        self.assertEqual(statement.context.text, "DELETE FROM t WHERE id = ?")
        S2 = analyse(tool_statement_parameters, {"path": "/srv/id.txt"}, {read.where: Result(b"x7")})
        self.assertEqual(S2.accesses[2].context.value, "DELETE FROM t WHERE id = 'x7'")
        self.assertEqual(validate(S2, {read.where: Result(b"x7")}), [])

    def test_a_statement_text_not_known_yet_waits_for_its_reads(self) -> None:
        S = analyse(tool_statement_text_from_a_read, {"path": "/srv/q.sql"}, {})
        read, _, statement = S.accesses
        self.assertEqual(statement.action, "db::write")  # the worse case until the text is known
        self.assertFalse(statement.context.has_value)
        self.assertEqual(statement.context.reads, frozenset({read.where}))

    def test_an_in_memory_database_is_not_an_outside_resource(self) -> None:
        S = analyse(tool_memory_database, {}, {})
        self.assertEqual(S.accesses, ())

    def test_a_database_that_is_not_known_gives_a_statement_that_reads_what_the_open_reads(self) -> None:
        S = analyse(tool_unknown_database, {"path": "/srv/name.txt"}, {})
        read, opened, statement = S.accesses
        self.assertFalse(opened.resource.has_value)
        self.assertFalse(statement.resource.has_value)
        self.assertEqual(statement.resource.reads, frozenset({read.where}))
        self.assertEqual(statement.when, frozenset({After(opened.where)}))

    def test_a_statement_in_a_helper_is_after_the_open_of_its_caller(self) -> None:
        S = analyse(tool_statement_in_helper, {}, {})
        opened, statement = S.accesses
        self.assertEqual(statement.when, frozenset({After(opened.where)}))
        self.assertEqual(len(statement.where.via), 1)

    def test_a_statement_through_a_method_taken_before_it_is_called(self) -> None:
        S = analyse(tool_statement_through_a_taken_method, {}, {})
        self.assertEqual(pairs(S), [("db::open", DB_FILE), ("db::write", DB_FILE)])

    def test_a_failed_statement_ends_the_call_there(self) -> None:
        S = analyse(tool_rowcount, {}, {})
        opened, statement = S.accesses[:2]
        known = {opened.where: Result(None), statement.where: Result(None, sqlite3.OperationalError("locked"))}
        S2 = analyse(tool_rowcount, {}, known)
        self.assertEqual([a.where for a in S2.accesses], [opened.where, statement.where])
        self.assertEqual(len(S2.exits), 1)
        self.assertEqual(S2.conditions, ())


class TestCursorAttributes(unittest.TestCase):
    def setUp(self) -> None:
        S = analyse(tool_rowcount, {}, {})
        self.opened, self.statement = S.accesses[:2]

    def test_before_the_statement_is_performed_the_row_count_reads_it(self) -> None:
        S = analyse(tool_rowcount, {}, {})
        cond = first_cond(S)
        self.assertFalse(cond.test.has_value)
        self.assertEqual(cond.test.reads, frozenset({self.statement.where}))
        remove = by_resource(S, "/srv/nothing-deleted")
        self.assertEqual(remove.when, is_(cond, True))

    def test_the_row_count_is_the_attribute_of_the_snapshot(self) -> None:
        for count, removed in ((0, True), (3, False)):
            with self.subTest(rowcount=count):
                known = {
                    self.opened.where: Result(None),
                    self.statement.where: Result(catalog.Snap(rowcount=count, lastrowid=9)),
                }
                S = analyse(tool_rowcount, {}, known)
                self.assertEqual(validate(S, known), [])
                self.assertEqual(any(a.action == "file::delete" for a in S.accesses), removed)

    def test_a_snapshot_that_is_only_the_row_count_is_taken_as_that(self) -> None:
        known = {self.opened.where: Result(None), self.statement.where: Result(0)}
        S = analyse(tool_rowcount, {}, known)
        self.assertEqual(S.conditions[0].test.value, True)

    def test_the_last_row_id_names_the_object(self) -> None:
        S = analyse(tool_lastrowid, {}, {})
        delete = [a for a in S.accesses if a.action == "file::delete"][0]
        self.assertFalse(delete.resource.has_value)
        self.assertEqual(delete.resource.reads, frozenset({S.accesses[1].where}))
        known = {S.accesses[0].where: Result(None), S.accesses[1].where: Result(catalog.Snap(rowcount=1, lastrowid=7))}
        S2 = analyse(tool_lastrowid, {}, known)
        self.assertEqual(S2.accesses[2].resource.value, "/srv/row-7")
        self.assertEqual(validate(S2, known), [])

    def test_a_statement_with_no_snapshot_leaves_the_row_count_to_the_run(self) -> None:
        known = {self.opened.where: Result(None), self.statement.where: Result(records.MISSING)}
        S = analyse(tool_rowcount, {}, known)
        cond = S.conditions[0]
        self.assertFalse(cond.test.has_value)
        self.assertIn(RUN, cond.test.reads)


UNIX_PATH = "/run/pump/control.sock"


def tool_socket_conversation():
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(2.0)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    s.connect(UNIX_PATH)
    s.sendall(b"ping\n")
    s.send(b"more")
    data = s.recv(100)
    s.close()
    return data


def tool_socket_two_connects():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.connect(("alpha.example", 80))
    s.send(b"one")
    s.connect(("beta.example", 81))
    s.send(b"two")


def tool_socket_unknown_endpoint(path):
    host = open(path).read()
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.connect((host, 80))
    s.send(b"hi")
    s.recv(10)


def tool_socket_datagram():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.sendto(b"ping", ("10.0.0.1", 53))


def tool_socket_bind():
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind("/run/own.sock")
    s.listen()


def tool_socket_branches():
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    if os.environ.get("USE_A"):
        s.connect("/run/a.sock")
    else:
        s.connect("/run/b.sock")
    s.sendall(b"x")


def tool_socket_same_endpoint_on_both_branches():
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    if os.environ.get("USE_A"):
        s.connect("/run/a.sock")
    else:
        s.connect("/run/a.sock")
    s.sendall(b"x")


def tool_socket_with_block():
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.connect(UNIX_PATH)
        connection.sendall(b"hello")


def tool_socket_send_in_a_branch(flag):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect(UNIX_PATH)
    if flag:
        s.send(b"yes")


class TestSockets(unittest.TestCase):
    def test_create_connect_send_recv_each_after_the_one_before(self) -> None:
        S = analyse(tool_socket_conversation, {}, {})
        self.assertEqual(
            pairs(S),
            [
                ("socket::create", "unix/stream"),
                ("net::connect", f"unix:{UNIX_PATH}"),
                ("net::send", f"unix:{UNIX_PATH}"),
                ("net::send", f"unix:{UNIX_PATH}"),
                ("net::recv", f"unix:{UNIX_PATH}"),
            ],
        )
        create, connect, send, send_more, recv = S.accesses
        self.assertEqual(create.when, frozenset())
        self.assertEqual(connect.when, frozenset({After(create.where)}))
        for access in (send, send_more, recv):
            self.assertEqual(access.when, frozenset({After(connect.where)}))
        self.assertEqual((send.context.value, send_more.context.value), ("ping\n", "more"))
        self.assertIsNone(recv.context)
        self.assertEqual(validate(S), [])

    def test_settimeout_and_setsockopt_make_no_record(self) -> None:
        S = analyse(tool_socket_conversation, {}, {})
        self.assertEqual(len(S.accesses), 5)
        self.assertEqual([i for i in S.items if isinstance(i, records.Access) and i.action.startswith("unknown")], [])

    def test_send_goes_to_the_endpoint_of_the_last_connect_on_the_path(self) -> None:
        S = analyse(tool_socket_two_connects, {}, {})
        self.assertEqual(
            pairs(S),
            [
                ("socket::create", "inet/stream"),
                ("net::connect", "alpha.example:80"),
                ("net::send", "alpha.example:80"),
                ("net::connect", "beta.example:81"),
                ("net::send", "beta.example:81"),
            ],
        )
        create, first, send_one, second, send_two = S.accesses
        self.assertEqual(send_one.when, frozenset({After(first.where)}))
        self.assertEqual(second.when, frozenset({After(create.where)}))
        self.assertEqual(send_two.when, frozenset({After(second.where)}))

    def test_an_endpoint_not_known_gives_a_resource_with_the_right_reads(self) -> None:
        S = analyse(tool_socket_unknown_endpoint, {"path": "/srv/host.txt"}, {})
        read, create, connect, send, recv = S.accesses
        for access in (connect, send, recv):
            self.assertFalse(access.resource.has_value)
            self.assertEqual(access.resource.reads, frozenset({read.where}))
        self.assertEqual(waits(send, S), frozenset({read.where}))
        known = {read.where: Result(b"gamma.example")}
        S2 = analyse(tool_socket_unknown_endpoint, {"path": "/srv/host.txt"}, known)
        self.assertEqual([a.resource.value for a in S2.accesses[2:]], ["gamma.example:80"] * 3)
        self.assertEqual(validate(S2, known), [])

    def test_sendto_is_a_send_to_its_address_after_the_create(self) -> None:
        S = analyse(tool_socket_datagram, {}, {})
        self.assertEqual(pairs(S), [("socket::create", "inet/dgram"), ("net::send", "10.0.0.1:53")])
        self.assertEqual(S.accesses[1].when, frozenset({After(S.accesses[0].where)}))
        self.assertEqual(S.accesses[1].context.value, "ping")

    def test_bind_is_a_listen_after_the_create(self) -> None:
        S = analyse(tool_socket_bind, {}, {})
        self.assertEqual(pairs(S), [("socket::create", "unix/stream"), ("net::listen", "unix:/run/own.sock")])
        self.assertEqual(S.accesses[1].when, frozenset({After(S.accesses[0].where)}))

    def test_two_connects_on_branches_leave_the_endpoint_to_what_decides_the_branch(self) -> None:
        S = analyse(tool_socket_branches, {}, {})
        create, env, a, b, send = S.accesses
        self.assertFalse(send.resource.has_value)
        # Which connect ran is not known here: the send is after the create, never after one connect that may not run.
        self.assertEqual(send.when, frozenset({After(create.where)}))
        self.assertEqual(a.when - {After(create.where)}, is_(first_cond(S), True))
        self.assertEqual(b.when - {After(create.where)}, is_(first_cond(S), False))

    def test_the_same_endpoint_on_both_branches_is_the_endpoint(self) -> None:
        S = analyse(tool_socket_same_endpoint_on_both_branches, {}, {})
        send = S.accesses[-1]
        self.assertEqual(send.resource.value, "unix:/run/a.sock")

    def test_a_socket_in_a_with_block(self) -> None:
        S = analyse(tool_socket_with_block, {}, {})
        self.assertEqual(
            [a.action for a in S.accesses], ["socket::create", "net::connect", "net::send"]
        )

    def test_a_send_on_a_branch_requires_the_branch_and_comes_after_the_connect(self) -> None:
        S = analyse(tool_socket_send_in_a_branch, {"flag": None}, {})
        self.assertEqual(len(S.accesses), 2)
        S = analyse(tool_socket_send_in_a_branch, {"flag": 1}, {})
        connect, send = S.accesses[1:]
        self.assertEqual(send.when, frozenset({After(connect.where), records.Is(first_cond(S).where, True)}))

    def test_a_failed_connect_ends_the_call(self) -> None:
        S = analyse(tool_socket_conversation, {}, {})
        create, connect = S.accesses[:2]
        known = {create.where: Result(None), connect.where: Result(None, ConnectionRefusedError(111, "refused"))}
        S2 = analyse(tool_socket_conversation, {}, known)
        self.assertEqual([a.where for a in S2.accesses], [create.where, connect.where])


# ====================================================================================== 2. bound methods of user classes
class Gate:
    """A class of the tool's own: its methods are walked like helpers."""

    ROOT = "/srv/gate"

    def __init__(self, name):
        self.name = name

    def open_for(self, who):
        self.check(who)
        os.remove(f"{self.ROOT}/{self.name}-{who}")

    def check(self, who):
        if not who:
            raise ValueError("nobody")


GATE = Gate("front")


def tool_gate(who):
    GATE.open_for(who)
    return "ok"


def tool_gate_from_env():
    who = os.environ["WHO"]
    GATE.open_for(who)


def tool_gate_taken_method(who):
    open_it = GATE.open_for
    open_it(who)


class TestUserMethods(unittest.TestCase):
    def test_the_method_is_walked_with_the_instance_as_self(self) -> None:
        S = analyse(tool_gate, {"who": "ann"}, {})
        self.assertEqual(pairs(S), [("file::delete", "/srv/gate/front-ann")])  # `self.name` and `self.ROOT` are read

    def test_the_call_site_is_pushed_on_via_and_the_nested_helper_adds_its_own(self) -> None:
        S = analyse(tool_gate, {"who": "ann"}, {})
        delete = S.accesses[0]
        self.assertEqual([site.line for site in delete.where.via], [line_of(tool_gate, "GATE.open_for")])
        S = analyse(tool_gate, {"who": ""}, {})
        (exit_,) = [x for x in S.exits if x.where.via]
        self.assertEqual(
            [site.line for site in exit_.where.via],
            [line_of(tool_gate, "GATE.open_for"), line_of(Gate.open_for, "self.check")],
        )

    def test_a_check_in_the_method_is_an_exit_under_its_condition(self) -> None:
        S = analyse(tool_gate_from_env, {}, {})
        env = S.accesses[0]
        cond = [c for c in S.conditions if c.test.text == "not who"][0]
        self.assertEqual(cond.test.reads, frozenset({env.where}))
        (raised,) = [x for x in S.exits if x.where.via]
        self.assertEqual(raised.when, is_(cond, True))
        delete = [a for a in S.accesses if a.action == "file::delete"][0]
        self.assertFalse(delete.resource.has_value)
        self.assertEqual(delete.resource.reads, frozenset({env.where}))

    def test_a_decided_check_that_fails_is_only_the_exit(self) -> None:
        S = analyse(tool_gate, {"who": ""}, {})
        self.assertEqual(S.accesses, ())
        self.assertEqual(len(S.exits), 1)

    def test_a_method_taken_before_it_is_called(self) -> None:
        S = analyse(tool_gate_taken_method, {"who": "bob"}, {})
        self.assertEqual(pairs(S), [("file::delete", "/srv/gate/front-bob")])

    def test_an_attribute_that_would_run_code_is_not_read(self) -> None:
        class Lazy:
            @property
            def path(self):
                raise AssertionError("a property must not run during the analysis")

        lazy = Lazy()

        def tool():
            os.remove(lazy.path)

        S = analyse(tool, {}, {})
        (delete,) = S.accesses
        self.assertFalse(delete.resource.has_value)  # not read: its value is the run's


# ---- example 05: `PumpSocketAdapter` and `control_pump`
def _pump_module():
    return importlib.import_module("05_custom_class_quickstart")


def make_control_pump(adapter):
    """The tool `build_demo` makes, without the decorators and the security configuration around it."""

    def control_pump(device_id, operation, value=None):
        return adapter.execute(device_id, operation, value)

    return control_pump


def make_env_pump(adapter):
    def control_pump_from_env(device_id):
        operation = os.environ["PUMP_OPERATION"]
        return adapter.execute(device_id, operation, None)

    return control_pump_from_env


class TestExample05(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.path = os.path.join(os.path.realpath(self._temp.name), "pump.sock")
        self.module = _pump_module()
        self.adapter = self.module.PumpSocketAdapter(pathlib.Path(self.path))
        self.tool = make_control_pump(self.adapter)
        self.args = {"device_id": "pump-1", "operation": "calibrate", "value": 2.5}

    def test_the_records_of_a_calibrate_call(self) -> None:
        S = analyse(self.tool, self.args, {})
        self.assertEqual(validate(S), [])
        endpoint = f"unix:{self.path}"
        create, connect, send = S.accesses[:3]
        self.assertEqual((create.action, create.resource.value), ("socket::create", "unix/stream"))
        self.assertEqual((connect.action, connect.resource.value), ("net::connect", endpoint))
        self.assertEqual(connect.when, frozenset({After(create.where)}))
        self.assertEqual((send.action, send.resource.value), ("net::send", endpoint))
        self.assertEqual(send.when, frozenset({After(connect.where)}))
        request = {"device_id": "pump-1", "operation": "calibrate", "value": 2.5}
        self.assertEqual(send.context.value, json.dumps(request) + "\n")
        recvs = [a for a in S.accesses if a.action == "net::recv"]
        self.assertTrue(recvs)
        for recv in recvs:
            self.assertEqual(recv.resource.value, endpoint)
            self.assertIn(After(connect.where), recv.when)

    def test_nothing_in_the_adapter_is_left_to_unknown_calls(self) -> None:
        S = analyse(self.tool, self.args, {})
        self.assertEqual([a.action for a in S.accesses if a.action.startswith("unknown")], [])

    def test_the_connect_send_and_recv_come_in_program_order_after_the_create(self) -> None:
        S = analyse(self.tool, self.args, {})
        order = [a.action for a in S.accesses]
        self.assertLess(order.index("socket::create"), order.index("net::connect"))
        self.assertLess(order.index("net::connect"), order.index("net::send"))
        self.assertLess(order.index("net::send"), order.index("net::recv"))

    def test_an_unknown_operation_is_an_exit_under_a_condition_and_nothing_else(self) -> None:
        S = analyse(self.tool, {**self.args, "operation": "explode"}, {})
        self.assertEqual(S.accesses, ())
        cond = first_cond(S)
        self.assertEqual(cond.test.text, "operation not in OPERATIONS")
        self.assertEqual(cond.test.value, True)
        (raised,) = S.exits
        self.assertEqual(raised.when, is_(cond, True))
        self.assertEqual(len(raised.where.via), 1)

    def test_with_the_operation_not_known_the_early_checks_are_exits_and_the_socket_is_still_listed(self) -> None:
        S = analyse(make_env_pump(self.adapter), {"device_id": "pump-1"}, {})
        env = S.accesses[0]
        self.assertEqual(env.action, "env::read")
        checks = {c.test.text: c for c in S.conditions}
        unknown_operation = checks["operation not in OPERATIONS"]
        self.assertFalse(unknown_operation.test.has_value)
        self.assertEqual(unknown_operation.test.reads, frozenset({env.where}))
        raised = [x for x in S.exits if x.when == is_(unknown_operation, True)]
        self.assertEqual(len(raised), 1)
        self.assertIn("socket::create", [a.action for a in S.accesses])

    def test_the_wrong_device_is_an_exit_before_anything_else(self) -> None:
        S = analyse(self.tool, {**self.args, "device_id": "pump-2"}, {})
        self.assertEqual(S.accesses, ())
        self.assertEqual(len(S.exits), 1)

    def test_a_pinned_recv_gives_the_bytes_and_the_walk_goes_on(self) -> None:
        S = analyse(self.tool, self.args, {})
        known: dict = {}
        for access in S.accesses:
            if access.action == "net::recv":
                known[access.where] = Result(b'{"ok": true}\n')
                break
            known[access.where] = Result(None)
        S2 = analyse(self.tool, self.args, known)
        self.assertEqual(validate(S2, known), [])
        recvs = [a for a in S2.accesses if a.action == "net::recv"]
        self.assertEqual(len(recvs), 1)  # the line ended with a newline: the loop stops


# ====================================================================================== 3. handles opened before the call
def note(message):
    LOG.write(message + "\n")
    LOG.flush()
    return "noted"


def tool_through_the_open_objects(arg):
    LOG.writelines(["a", "b"])
    json.dump({"k": arg}, LOG)
    for line in LOG:
        pass
    with LOG as same:
        same.write("z")
    LOG.read()
    LOG.readline()
    LOG.seek(0)
    sys.stdout.write("to the terminal")
    CONNECTION.execute("INSERT INTO t VALUES (?)", (arg,))
    cursor = CONNECTION.cursor()
    cursor.execute("SELECT * FROM t")
    CONNECTION.commit()
    CLIENT.send(b"hello")
    CLIENT.recv(10)
    CLIENT.settimeout(1.0)


def tool_a_closed_log():
    handle = open(os.path.join(folder(), "gone.txt"), "w")
    handle.close()


class _Bucket:
    def __init__(self, log):
        self.log = log


def tool_through_an_attribute(bucket):
    bucket.log.write("x")


def tool_with_a_file_argument(handle):
    handle.write("from an argument")


def tool_with_a_memory_buffer(buffer):
    buffer.write("not an outside resource")


def tool_with_a_database_argument(con):
    con.execute("CREATE TABLE IF NOT EXISTS t (x)")
    con.commit()
    return con.execute("SELECT x FROM t").fetchall()


class TestOpenedBefore(unittest.TestCase):
    def test_note_writes_through_a_log_opened_when_its_module_loads(self) -> None:
        S = analyse(note, {"message": "hello"}, {})
        self.assertEqual(pairs(S), [("file::write", os.path.join(folder(), "tool.log"))])
        (write,) = S.accesses
        self.assertEqual(write.when, frozenset())  # no `after`: nothing in the walk opened it
        self.assertEqual(write.context.value, "hello\n")
        self.assertEqual(write.where.site.line, line_of(note, "LOG.write"))
        self.assertEqual(validate(S), [])

    def test_the_context_waits_for_what_the_data_is_made_from(self) -> None:
        def tool(path):
            LOG.write(open(path).read())

        S = analyse(tool, {"path": "/srv/m.txt"}, {})
        read, write = S.accesses
        self.assertEqual(read.action, "file::read")
        self.assertFalse(write.context.has_value)
        self.assertEqual(write.context.reads, frozenset({read.where}))

    def test_every_operation_through_the_open_objects_is_a_record_without_after(self) -> None:
        S = analyse(tool_through_the_open_objects, {"arg": 3}, {})
        log = os.path.join(folder(), "tool.log")
        database = os.path.join(folder(), "stock.db")
        peer = f"unix:{os.path.join(folder(), 'peer.sock')}"
        self.assertEqual(
            pairs(S),
            [
                ("file::write", log),   # writelines
                ("file::write", log),   # json.dump
                ("file::read", log),    # for line in LOG
                ("file::write", log),   # same.write
                ("file::read", log),    # read
                ("file::read", log),    # readline
                ("db::write", database),
                ("db::read", database),
                ("net::send", peer),
                ("net::recv", peer),
            ],
        )
        for access in S.accesses:
            self.assertEqual([r for r in access.when if isinstance(r, After)], [])
        contexts = [a.context.value if a.context else None for a in S.accesses]
        self.assertEqual(contexts[:2], ["ab", '{"k": 3}'])
        self.assertEqual(contexts[3], "z")
        self.assertEqual(contexts[6:9], ["INSERT INTO t VALUES (3)", "SELECT * FROM t", "hello"])

    def test_close_flush_seek_commit_and_the_terminal_make_no_record(self) -> None:
        S = analyse(tool_through_the_open_objects, {"arg": 3}, {})
        self.assertEqual([a for a in S.accesses if a.action.startswith("unknown")], [])
        self.assertEqual(len(S.accesses), 10)

    def test_a_read_through_an_open_file_is_the_tools_value_not_the_pinned_bytes(self) -> None:
        def tool():
            text = LOG.read()
            os.remove("/srv/" + text)

        S = analyse(tool, {}, {})
        read = S.accesses[0]
        S2 = analyse(tool, {}, {read.where: Result(b"whole file")})
        delete = S2.accesses[1]
        self.assertFalse(delete.resource.has_value)
        self.assertIn(RUN, delete.resource.reads)

    def test_an_object_reached_through_an_attribute_or_an_argument(self) -> None:
        S = analyse(tool_through_an_attribute, {"bucket": _Bucket(LOG)}, {})
        self.assertEqual(pairs(S), [("file::write", os.path.join(folder(), "tool.log"))])
        S = analyse(tool_with_a_file_argument, {"handle": SERVICE_LOG}, {})
        self.assertEqual(pairs(S), [("file::write", os.path.join(folder(), "service.log"))])

    def test_an_object_that_cannot_be_named_is_an_unknown_call_as_before(self) -> None:
        import io

        S = analyse(tool_with_a_memory_buffer, {"buffer": io.StringIO()}, {})
        self.assertEqual([a.action for a in S.accesses], ["unknown::call"])

    def test_a_private_database_opened_before_the_call_is_not_a_resource(self) -> None:
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        S = analyse(tool_with_a_database_argument, {"con": con}, {})
        self.assertEqual(S.accesses, ())

    def test_a_database_file_opened_before_the_call_is_the_resource_of_its_statements(self) -> None:
        S = analyse(tool_with_a_database_argument, {"con": CONNECTION}, {})
        database = os.path.join(folder(), "stock.db")
        self.assertEqual(pairs(S), [("db::write", database), ("db::read", database)])

    def test_a_pinned_failure_of_the_write_ends_the_call(self) -> None:
        S = analyse(note, {"message": "x"}, {})
        known = {S.accesses[0].where: Result(None, OSError(28, "No space left on device"))}
        S2 = analyse(note, {"message": "x"}, known)
        self.assertEqual(len(S2.accesses), 1)
        self.assertEqual(len(S2.exits), 1)


class TestName(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.folder = os.path.realpath(self._temp.name)

    def test_a_file(self) -> None:
        path = os.path.join(self.folder, "a.txt")
        with open(path, "w") as f:
            self.assertEqual(handles.name_of(f), ("file", path))
        with open(path, "rb") as f:
            self.assertEqual(handles.name_of(f), ("file", path))
        with open(path, "r+b", buffering=0) as raw:
            self.assertEqual(handles.name_of(raw), ("file", path))

    def test_a_named_temporary_file(self) -> None:
        with tempfile.NamedTemporaryFile(dir=self.folder) as f:
            self.assertEqual(handles.name_of(f), ("file", os.path.realpath(f.name)))

    def test_a_closed_file_a_memory_buffer_and_a_pipe_have_no_name(self) -> None:
        import io

        path = os.path.join(self.folder, "b.txt")
        f = open(path, "w")
        f.close()
        self.assertIsNone(handles.name_of(f))
        self.assertIsNone(handles.name_of(io.StringIO()))
        self.assertIsNone(handles.name_of(io.BytesIO()))
        read_end, write_end = os.pipe()
        with os.fdopen(read_end) as r, os.fdopen(write_end, "w") as w:
            self.assertIsNone(handles.name_of(r))
            self.assertIsNone(handles.name_of(w))

    def test_a_deleted_file_has_no_name(self) -> None:
        path = os.path.join(self.folder, "c.txt")
        with open(path, "w") as f:
            os.remove(path)
            self.assertIsNone(handles.name_of(f))

    def test_a_connected_unix_socket_is_named_by_its_peer_and_a_listening_one_by_itself(self) -> None:
        path = os.path.join(self.folder, "n.sock")
        with socket.socket(socket.AF_UNIX) as server, socket.socket(socket.AF_UNIX) as client:
            server.bind(path)
            server.listen()
            self.assertEqual(handles.name_of(server), ("net", f"unix:{path}"))
            client.connect(path)
            self.assertEqual(handles.name_of(client), ("net", f"unix:{path}"))

    def test_a_socket_with_no_address_has_no_name(self) -> None:
        a, b = socket.socketpair()
        with a, b:
            self.assertIsNone(handles.name_of(a))
        with socket.socket(socket.AF_UNIX) as lone:
            self.assertIsNone(handles.name_of(lone))

    def test_an_inet_socket_is_named_host_and_port(self) -> None:
        try:
            server = socket.socket(socket.AF_INET)
            server.bind(("127.0.0.1", 0))
            server.listen()
            client = socket.socket(socket.AF_INET)
            client.connect(server.getsockname())
        except OSError as exc:  # pragma: no cover - a sandbox without loopback
            self.skipTest(f"no loopback network: {exc}")
        with server, client:
            port = server.getsockname()[1]
            self.assertEqual(handles.name_of(client), ("net", f"127.0.0.1:{port}"))
            self.assertEqual(handles.name_of(server), ("net", f"127.0.0.1:{port}"))

    def test_a_connection_is_named_by_its_main_database_file_and_so_is_a_cursor(self) -> None:
        path = os.path.join(self.folder, "x.db")
        con = sqlite3.connect(path)
        self.addCleanup(con.close)
        self.assertEqual(handles.name_of(con), ("db", path))
        self.assertEqual(handles.name_of(con.cursor()), ("db", path))

    def test_naming_a_connection_does_not_read_or_create_the_database(self) -> None:
        path = os.path.join(self.folder, "fresh.db")
        con = sqlite3.connect(path)
        self.addCleanup(con.close)
        handles.name_of(con)
        self.assertEqual(os.path.getsize(path), 0)  # nothing was written: the file is still the empty one `connect` made

    def test_an_in_memory_or_private_database_and_a_closed_connection_have_no_name(self) -> None:
        memory = sqlite3.connect(":memory:")
        private = sqlite3.connect("")
        closed = sqlite3.connect(os.path.join(self.folder, "y.db"))
        closed.close()
        for con in (memory, private, closed):
            self.assertIsNone(handles.name_of(con))
        memory.close()
        private.close()

    def test_anything_else_has_no_name(self) -> None:
        for thing in (None, 3, "text", object(), [1], pathlib.Path("/tmp")):
            self.assertIsNone(handles.name_of(thing))
            self.assertFalse(handles.is_resource_object(thing))

    def test_the_objects_it_can_name_are_resource_objects(self) -> None:
        with socket.socket(socket.AF_UNIX) as s, tempfile.TemporaryFile() as f:
            self.assertTrue(handles.is_resource_object(s))
            self.assertTrue(handles.is_resource_object(f))
        con = sqlite3.connect(":memory:")
        self.assertTrue(handles.is_resource_object(con))
        self.assertTrue(handles.is_resource_object(con.cursor()))
        con.close()


# ====================================================================================== 4. the current folder
def tool_chdir_then_relative():
    os.chdir("/srv/out")
    with open("report.txt", "w") as f:
        f.write("done")


def tool_chdir_twice():
    os.chdir("/srv/out")
    os.chdir("sub")
    os.remove("a.txt")
    os.chdir("..")
    os.remove("b.txt")
    os.chdir("/srv/other/../elsewhere")
    os.remove("c.txt")


def tool_relative_without_chdir():
    os.remove("plain.txt")


def tool_chdir_unknown(path):
    folder_name = open(path).read()
    os.chdir(folder_name)
    os.remove("a.txt")
    os.remove("/srv/absolute.txt")


def tool_chdir_in_a_branch():
    if os.environ.get("MOVE"):
        os.chdir("/srv/moved")
    os.remove("after.txt")


def tool_chdir_in_a_helper():
    go()
    os.remove("deep.txt")


def go():
    os.chdir("/srv/helper-folder")


def tool_chdir_in_a_loop(names):
    for name in names:
        os.chdir(name)
    os.remove("last.txt")


def tool_abspath_and_realpath():
    os.chdir("/srv/out")
    os.remove(os.path.abspath("a/../b.txt"))
    os.remove(os.path.realpath("c.txt"))
    os.remove(os.path.abspath("/srv/elsewhere/../kept.txt"))
    os.remove(os.path.join(os.getcwd(), "d.txt"))


def tool_abspath_unknown(path):
    os.chdir(open(path).read())
    os.remove(os.path.abspath("a.txt"))


def tool_relative_socket_and_database():
    os.chdir("/srv/data")
    sqlite3.connect("shop.db").execute("DELETE FROM t")
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.connect("run.sock")


def tool_relative_program():
    os.chdir("/srv/bin")
    import subprocess

    subprocess.run(["./tool.sh", "arg"])


class TestCurrentFolder(unittest.TestCase):
    def test_chdir_is_a_stat_and_the_relative_path_that_follows_is_named_against_it(self) -> None:
        S = analyse(tool_chdir_then_relative, {}, {})
        self.assertEqual(pairs(S), [("file::stat", "/srv/out"), ("file::write", "/srv/out/report.txt")])

    def test_each_chdir_resolves_against_the_one_before(self) -> None:
        S = analyse(tool_chdir_twice, {}, {})
        self.assertEqual(
            [a.resource.value for a in S.accesses if a.action == "file::delete"],
            ["/srv/out/sub/a.txt", "/srv/out/b.txt", "/srv/elsewhere/c.txt"],
        )
        self.assertEqual(
            [a.resource.value for a in S.accesses if a.action == "file::stat"],
            ["/srv/out", "/srv/out/sub", "/srv/out", "/srv/elsewhere"],
        )

    def test_without_a_chdir_a_relative_path_is_against_the_process_folder(self) -> None:
        S = analyse(tool_relative_without_chdir, {}, {})
        self.assertEqual(pairs(S), [("file::delete", os.path.join(os.path.realpath(os.getcwd()), "plain.txt"))])

    def test_the_tools_arguments_are_not_rewritten(self) -> None:
        args = {"path": "rel/x.txt"}

        def tool(path):
            os.chdir("/srv/out")
            os.remove(path)

        S = analyse(tool, args, {})
        self.assertEqual(S.accesses[1].resource.value, "/srv/out/rel/x.txt")
        self.assertEqual(args, {"path": "rel/x.txt"})

    def test_a_folder_not_known_gives_a_resource_that_reads_what_the_folder_reads(self) -> None:
        S = analyse(tool_chdir_unknown, {"path": "/srv/where.txt"}, {})
        read, chdir, relative, absolute = S.accesses
        self.assertFalse(chdir.resource.has_value)
        self.assertEqual(chdir.resource.reads, frozenset({read.where}))
        self.assertFalse(relative.resource.has_value)
        self.assertEqual(relative.resource.reads, frozenset({read.where}))
        self.assertEqual(absolute.resource.value, "/srv/absolute.txt")  # an absolute path does not need the folder
        known = {read.where: Result(b"/srv/learned")}
        S2 = analyse(tool_chdir_unknown, {"path": "/srv/where.txt"}, known)
        self.assertEqual(S2.accesses[2].resource.value, "/srv/learned/a.txt")
        self.assertEqual(validate(S2, known), [])

    def test_a_chdir_on_a_branch_that_is_not_decided_leaves_the_folder_unknown_after_it(self) -> None:
        S = analyse(tool_chdir_in_a_branch, {}, {})
        after = [a for a in S.accesses if a.action == "file::delete"][0]
        self.assertFalse(after.resource.has_value)
        S2 = analyse(tool_chdir_in_a_branch, {}, {S.accesses[0].where: Result("")})
        self.assertEqual(S2.accesses[-1].resource.value, os.path.join(os.path.realpath(os.getcwd()), "after.txt"))

    def test_a_chdir_in_a_helper_changes_the_folder_of_its_caller(self) -> None:
        S = analyse(tool_chdir_in_a_helper, {}, {})
        self.assertEqual(pairs(S), [("file::stat", "/srv/helper-folder"), ("file::delete", "/srv/helper-folder/deep.txt")])

    def test_a_chdir_in_a_loop_of_unknown_length_leaves_the_folder_unknown(self) -> None:
        S = analyse(tool_chdir_in_a_loop, {"names": object()}, {})
        last = S.accesses[-1]
        self.assertEqual(last.action, "file::delete")
        self.assertFalse(last.resource.has_value)

    def test_abspath_realpath_and_getcwd_evaluate_against_the_tracked_folder(self) -> None:
        S = analyse(tool_abspath_and_realpath, {}, {})
        self.assertEqual(
            [a.resource.value for a in S.accesses if a.action == "file::delete"],
            ["/srv/out/b.txt", "/srv/out/c.txt", "/srv/kept.txt", "/srv/out/d.txt"],
        )
        self.assertEqual([a for a in S.accesses if a.action.startswith("unknown")], [])

    def test_abspath_with_an_unknown_folder_is_an_unknown_that_reads_it(self) -> None:
        S = analyse(tool_abspath_unknown, {"path": "/srv/w.txt"}, {})
        read = S.accesses[0]
        delete = S.accesses[-1]
        self.assertEqual(delete.action, "file::delete")
        self.assertEqual(delete.resource.reads, frozenset({read.where}))

    def test_a_database_a_unix_socket_and_a_program_are_named_against_the_folder_too(self) -> None:
        S = analyse(tool_relative_socket_and_database, {}, {})
        self.assertEqual(
            pairs(S),
            [
                ("file::stat", "/srv/data"),
                ("db::open", "/srv/data/shop.db"),
                ("db::write", "/srv/data/shop.db"),
                ("socket::create", "unix/stream"),
                ("net::connect", "unix:/srv/data/run.sock"),
            ],
        )
        S = analyse(tool_relative_program, {}, {})
        self.assertIn(("proc::exec", "/srv/bin/tool.sh"), pairs(S))

    def test_a_pinned_failure_of_chdir_ends_the_call_and_the_folder_does_not_change(self) -> None:
        S = analyse(tool_chdir_then_relative, {}, {})
        known = {S.accesses[0].where: Result(None, FileNotFoundError(2, "no such folder"))}
        S2 = analyse(tool_chdir_then_relative, {}, known)
        self.assertEqual(len(S2.accesses), 1)
        self.assertEqual(len(S2.exits), 1)


# ====================================================================================== 5. a pinned snapshot gives the call's value
FACTS_PRESENT = {"exists": True, "is_file": True, "is_dir": False, "size": 12}
FACTS_ABSENT = {"exists": False, "is_file": False, "is_dir": False, "size": None}


def tool_exists(path):
    if os.path.exists(path):
        os.remove(path)


def tool_exists_in_a_variable(path):
    found = os.path.exists(path)
    os.remove("/srv/found" if found else "/srv/missing")


def tool_listing(path):
    names = os.listdir(path)
    for name in names:
        os.remove(f"/srv/gone/{name}")


def tool_environment_default():
    mode = os.environ.get("MODE", "slow")
    os.remove(f"/srv/{mode}")


def tool_environment_item():
    os.remove("/srv/" + os.environ["REQUIRED"])


def tool_environment_membership():
    if "FLAG" in os.environ:
        os.remove("/srv/flag")


def tool_read_text(path):
    text = pathlib.Path(path).read_text()
    os.remove("/srv/" + text.strip())


def tool_size(path):
    if os.path.getsize(path) > 10:
        os.remove("/srv/big")


def tool_open_content(path):
    with open(path) as f:
        text = f.read()
    os.remove("/srv/" + text)


def tool_exists_of_something_not_known(path):
    name = open(path).read()
    if os.path.exists(name):
        os.remove("/srv/x")


class TestPinnedValues(unittest.TestCase):
    def test_exists_gives_a_bool_not_the_facts(self) -> None:
        S = analyse(tool_exists, {"path": "/srv/p"}, {})
        exists = S.accesses[0]
        for facts, deleted in ((FACTS_PRESENT, True), (FACTS_ABSENT, False)):
            with self.subTest(exists=facts["exists"]):
                known = {exists.where: Result(facts)}
                S2 = analyse(tool_exists, {"path": "/srv/p"}, known)
                self.assertEqual(any(a.action == "file::delete" for a in S2.accesses), deleted)
                self.assertEqual(validate(S2, known), [])

    def test_the_value_in_a_variable_is_the_bool(self) -> None:
        S = analyse(tool_exists_in_a_variable, {"path": "/srv/p"}, {})
        known = {S.accesses[0].where: Result(FACTS_PRESENT)}
        S2 = analyse(tool_exists_in_a_variable, {"path": "/srv/p"}, known)
        self.assertEqual(S2.accesses[-1].resource.value, "/srv/found")

    def test_listdir_gives_a_list_and_the_loop_is_unrolled_over_it(self) -> None:
        S = analyse(tool_listing, {"path": "/srv/d"}, {})
        known = {S.accesses[0].where: Result(("a", "b"))}
        S2 = analyse(tool_listing, {"path": "/srv/d"}, known)
        self.assertEqual([a.resource.value for a in S2.accesses[1:]], ["/srv/gone/a", "/srv/gone/b"])
        self.assertEqual([a.where.item for a in S2.accesses[1:]], [(1,), (2,)])

    def test_environ_get_gives_the_default_when_the_variable_is_not_set(self) -> None:
        S = analyse(tool_environment_default, {}, {})
        env = S.accesses[0]
        S2 = analyse(tool_environment_default, {}, {env.where: Result(None)})
        self.assertEqual(S2.accesses[1].resource.value, "/srv/slow")
        S3 = analyse(tool_environment_default, {}, {env.where: Result("fast")})
        self.assertEqual(S3.accesses[1].resource.value, "/srv/fast")

    def test_environ_item_of_a_variable_that_is_not_set_raises_there(self) -> None:
        S = analyse(tool_environment_item, {}, {})
        env = S.accesses[0]
        S2 = analyse(tool_environment_item, {}, {env.where: Result(None)})
        self.assertEqual(len(S2.accesses), 1)  # the call ended at the `KeyError`
        self.assertEqual(len(S2.exits), 1)
        S3 = analyse(tool_environment_item, {}, {env.where: Result("there")})
        self.assertEqual(S3.accesses[1].resource.value, "/srv/there")

    def test_membership_in_environ_is_a_bool(self) -> None:
        S = analyse(tool_environment_membership, {}, {})
        env = S.accesses[0]
        self.assertEqual(len(analyse(tool_environment_membership, {}, {env.where: Result(None)}).accesses), 1)
        self.assertEqual(len(analyse(tool_environment_membership, {}, {env.where: Result("1")}).accesses), 2)

    def test_path_read_text_gives_the_text_not_the_bytes(self) -> None:
        S = analyse(tool_read_text, {"path": "/srv/t"}, {})
        known = {S.accesses[0].where: Result(b"  name\n")}
        S2 = analyse(tool_read_text, {"path": "/srv/t"}, known)
        self.assertEqual(S2.accesses[1].resource.value, "/srv/name")

    def test_getsize_of_a_missing_file_raises_there(self) -> None:
        S = analyse(tool_size, {"path": "/srv/s"}, {})
        stat = S.accesses[0]
        S2 = analyse(tool_size, {"path": "/srv/s"}, {stat.where: Result(FACTS_ABSENT)})
        self.assertEqual(len(S2.accesses), 1)
        self.assertEqual(len(S2.exits), 1)
        self.assertEqual(len(analyse(tool_size, {"path": "/srv/s"}, {stat.where: Result(FACTS_PRESENT)}).accesses), 2)

    def test_an_open_keeps_its_handle_and_the_content_comes_through_the_handle(self) -> None:
        S = analyse(tool_open_content, {"path": "/srv/c"}, {})
        opened = S.accesses[0]
        S2 = analyse(tool_open_content, {"path": "/srv/c"}, {opened.where: Result(b"content")})
        self.assertEqual(S2.accesses[1].resource.value, "/srv/content")
        self.assertEqual(len(S2.accesses), 2)  # the read is the open's: no record of its own

    def test_a_call_with_an_argument_not_known_keeps_waiting(self) -> None:
        S = analyse(tool_exists_of_something_not_known, {"path": "/srv/n"}, {})
        read, exists = S.accesses[:2]
        S2 = analyse(tool_exists_of_something_not_known, {"path": "/srv/n"}, {read.where: Result(b"/srv/q")})
        exists2 = S2.accesses[1]
        self.assertEqual(exists2.resource.value, "/srv/q")
        # Its own result is not performed yet, so the condition still waits.
        self.assertFalse(S2.conditions[0].test.has_value)
        self.assertIn(exists2.where, S2.conditions[0].test.reads)
        S3 = analyse(tool_exists_of_something_not_known, {"path": "/srv/n"}, {read.where: Result(b"/srv/q"), exists2.where: Result(FACTS_ABSENT)})
        self.assertEqual(len(S3.accesses), 2)


# ====================================================================================== 6. return inside try/finally
def tool_return_in_try_finally(path):
    try:
        if os.environ.get("MODE") == "quick":
            return 1
        os.remove(path)
    finally:
        os.remove(path + ".lock")


def tool_return_in_try_finally_then_more(path):
    try:
        if os.environ.get("MODE") == "quick":
            return 1
        os.remove(path)
    finally:
        os.remove(path + ".lock")
    os.remove(path + ".after")


def tool_return_in_try_except_finally(path):
    try:
        if os.environ.get("MODE") == "quick":
            return 1
        os.remove(path)
    except OSError:
        os.remove(path + ".failed")
    finally:
        os.remove(path + ".lock")


def tool_raise_in_try_finally(path):
    try:
        if os.environ.get("MODE") == "strict":
            raise ValueError("strict")
        os.remove(path)
    finally:
        os.remove(path + ".lock")


def tool_assert_in_try_finally(path):
    try:
        assert os.environ.get("MODE") == "ok"
        os.remove(path)
    finally:
        os.remove(path + ".lock")


def tool_return_in_helper_inside_try_finally(path):
    try:
        quick(path)
        os.remove(path)
    finally:
        os.remove(path + ".lock")


def quick(path):
    if os.environ.get("MODE") == "quick":
        return 1
    return 0


class TestTryFinally(unittest.TestCase):
    def test_the_rest_of_the_try_body_carries_the_negated_condition(self) -> None:
        S = analyse(tool_return_in_try_finally, {"path": "/srv/p"}, {})
        cond = first_cond(S)
        delete = by_resource(S, "/srv/p")
        self.assertEqual(delete.when, is_(cond, False))

    def test_the_finally_runs_either_way_so_it_carries_no_condition(self) -> None:
        S = analyse(tool_return_in_try_finally, {"path": "/srv/p"}, {})
        self.assertEqual(by_resource(S, "/srv/p.lock").when, frozenset())

    def test_the_exit_stays_after_the_items_of_the_finally(self) -> None:
        S = analyse(tool_return_in_try_finally, {"path": "/srv/p"}, {})
        cond = first_cond(S)
        (exit_,) = S.exits
        self.assertEqual(exit_.when, is_(cond, True))
        self.assertGreater(S.position(exit_.where), S.position(by_resource(S, "/srv/p.lock").where))
        self.assertLess(S.position(by_resource(S, "/srv/p").where), S.position(exit_.where))

    def test_what_comes_after_the_whole_try_statement_is_after_the_exit(self) -> None:
        S = analyse(tool_return_in_try_finally_then_more, {"path": "/srv/p"}, {})
        after = by_resource(S, "/srv/p.after")
        (exit_,) = S.exits
        self.assertGreater(S.position(after.where), S.position(exit_.where))
        self.assertEqual(after.when, frozenset())  # the exit before it carries the condition

    def test_a_decided_return_still_ends_the_call_after_the_finally(self) -> None:
        S = analyse(tool_return_in_try_finally, {"path": "/srv/p"}, {})
        env = S.accesses[0]
        S2 = analyse(tool_return_in_try_finally, {"path": "/srv/p"}, {env.where: Result("quick")})
        self.assertEqual([a.resource.value for a in S2.accesses[1:]], ["/srv/p.lock"])
        S3 = analyse(tool_return_in_try_finally, {"path": "/srv/p"}, {env.where: Result("slow")})
        self.assertEqual([a.resource.value for a in S3.accesses[1:]], ["/srv/p", "/srv/p.lock"])

    def test_with_handlers_and_a_finally(self) -> None:
        S = analyse(tool_return_in_try_except_finally, {"path": "/srv/p"}, {})
        cond = first_cond(S)
        self.assertEqual(by_resource(S, "/srv/p").when, is_(cond, False))
        self.assertEqual(by_resource(S, "/srv/p.lock").when, frozenset())

    def test_a_raise_in_the_body_is_deferred_the_same_way(self) -> None:
        S = analyse(tool_raise_in_try_finally, {"path": "/srv/p"}, {})
        cond = first_cond(S)
        self.assertEqual(by_resource(S, "/srv/p").when, is_(cond, False))
        self.assertEqual(by_resource(S, "/srv/p.lock").when, frozenset())
        (exit_,) = S.exits
        self.assertEqual(exit_.when, is_(cond, True))

    def test_an_assert_that_may_fail_in_the_body(self) -> None:
        S = analyse(tool_assert_in_try_finally, {"path": "/srv/p"}, {})
        cond = [c for c in S.conditions][0]
        self.assertEqual(by_resource(S, "/srv/p").when, is_(cond, True))  # the assert held
        self.assertEqual(by_resource(S, "/srv/p.lock").when, frozenset())

    def test_a_helpers_return_still_gives_the_negation_to_what_follows(self) -> None:
        S = analyse(tool_return_in_helper_inside_try_finally, {"path": "/srv/p"}, {})
        self.assertEqual(S.exits, ())
        self.assertEqual(by_resource(S, "/srv/p.lock").when, frozenset())


# ====================================================================================== 7. values only the running tool has
def tool_clock():
    stamp = time.time()
    os.remove(f"/srv/run-{stamp}")


def tool_every_run_valued_call():
    values = [
        time.time(), time.time_ns(), time.monotonic(), time.monotonic_ns(), time.perf_counter(),
        time.perf_counter_ns(), time.process_time(),
        datetime.datetime.now(), datetime.datetime.utcnow(), datetime.datetime.today(), datetime.date.today(),
        random.random(), random.randint(1, 3), random.randrange(5), random.choice([1, 2]), random.uniform(0, 1),
        random.getrandbits(8),
        uuid.uuid1(), uuid.uuid4(),
        secrets.token_hex(4), secrets.token_bytes(4), secrets.token_urlsafe(4), secrets.choice([1, 2]),
        os.getpid(), os.urandom(4),
    ]
    os.remove(f"/srv/{values[0]}")


def tool_random_name():
    os.remove(f"/srv/tmp-{random.randint(1, 9)}.txt")


def tool_run_value_in_a_condition():
    if time.time() > 5:
        os.remove("/srv/late")


def tool_run_value_in_an_argument(n):
    os.remove(f"/srv/{random.randint(1, n)}-{n}")


class TestRunValued(unittest.TestCase):
    def test_a_clock_call_makes_no_record_and_its_value_reads_run(self) -> None:
        S = analyse(tool_clock, {}, {})
        self.assertEqual(len(S.accesses), 1)
        (delete,) = S.accesses
        self.assertFalse(delete.resource.has_value)
        self.assertEqual(delete.resource.reads, frozenset({RUN}))
        self.assertEqual(hops(delete, S, {}), 1)
        self.assertEqual(hops(delete, S, {}, at=delete.where), 0)  # known at its own stop
        self.assertEqual(validate(S), [])

    def test_every_call_of_the_list_is_run_valued(self) -> None:
        S = analyse(tool_every_run_valued_call, {}, {})
        self.assertEqual([a.action for a in S.accesses], ["file::delete"])
        self.assertEqual(S.accesses[0].resource.reads, frozenset({RUN}))
        self.assertEqual(S.conditions, ())

    def test_the_catalogue_lists_them_all(self) -> None:
        listed = {
            time.time, time.time_ns, time.monotonic, time.monotonic_ns, time.perf_counter, time.perf_counter_ns,
            time.process_time, datetime.datetime.now, datetime.datetime.utcnow, datetime.datetime.today,
            datetime.date.today, random.random, random.randint, random.randrange, random.choice, random.uniform,
            random.getrandbits, uuid.uuid1, uuid.uuid4, secrets.token_hex, secrets.token_bytes,
            secrets.token_urlsafe, secrets.choice, os.getpid, os.urandom,
        }  # fmt: skip
        self.assertEqual(listed, set(catalog.RUN_VALUED))
        self.assertIsInstance(catalog.RUN_VALUED, frozenset)

    def test_a_random_name_in_a_path(self) -> None:
        S = analyse(tool_random_name, {}, {})
        self.assertEqual([a.action for a in S.accesses], ["file::delete"])
        self.assertEqual(S.accesses[0].resource.reads, frozenset({RUN}))

    def test_a_condition_on_the_clock_waits_for_the_run(self) -> None:
        S = analyse(tool_run_value_in_a_condition, {}, {})
        cond = first_cond(S)
        self.assertFalse(cond.test.has_value)
        self.assertEqual(cond.test.reads, frozenset({RUN}))
        self.assertEqual([a.action for a in S.accesses], ["file::delete"])

    def test_the_arguments_of_the_call_stay_in_the_value(self) -> None:
        S = analyse(tool_run_value_in_an_argument, {"n": 4}, {})
        self.assertEqual(S.accesses[0].resource.reads, frozenset({RUN}))


# ====================================================================================== 8. after an `unknown::code` region
def tool_region_class(path):
    name = "a"

    class Region:
        name = 3

    os.remove("/srv/" + name)


def tool_region_try_star(path):
    name = "a"
    kept = "b"
    try:
        pass
    except* ValueError:
        name = "changed"
    os.remove("/srv/" + name)
    os.remove("/srv/" + kept)


class TestAfterUnknownCode(unittest.TestCase):
    def test_a_name_the_region_may_have_changed_is_a_run_value(self) -> None:
        S = analyse(tool_region_class, {"path": "/srv/x"}, {})
        self.assertEqual([a.action for a in S.accesses], ["unknown::code", "file::delete"])
        delete = S.accesses[1]
        self.assertFalse(delete.resource.has_value)
        self.assertEqual(delete.resource.reads, frozenset({RUN}))

    def test_a_name_it_cannot_have_changed_stays_known(self) -> None:
        S = analyse(tool_region_try_star, {"path": "/srv/x"}, {})
        deletes = [a for a in S.accesses if a.action == "file::delete"]
        self.assertEqual(deletes[0].resource.reads, frozenset({RUN}))
        self.assertEqual(deletes[1].resource.value, "/srv/b")


if __name__ == "__main__":
    unittest.main()
