"""The out-of-order gate (DESIGN.md decision 40, §9 Phase D): every question of E1-E7, and the moment it is asked.

The user, 2026-12-17: "ensure that we still have the out of order permissions work because that is flagship".
Out-of-order asking means a question is asked as soon as its record is ready, in a batch, ahead of the tool:
"before the run", or right after the access whose result it needed. This test pins, for each example of
`examples/loop_demo.py`, the questions of both calls and, for each question, what the tool had performed when it was
asked. The expected transcript was recorded on 2026-12-17, before Phase D changed anything; every step of Phase D must
leave it unchanged.

The calls go through `engine.Call` with the real judge (Cedar) and real files under a temporary folder, as
`examples/loop_demo.py` sets them up. They are skipped when `cedar` is not installed.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

_CARGO = os.path.expanduser("~/.cargo/bin")
if shutil.which("cedar") is None and os.path.exists(os.path.join(_CARGO, "cedar")):
    os.environ["PATH"] = _CARGO + os.pathsep + os.environ.get("PATH", "")

from unfurl import engine  # noqa: E402
from unfurl.examples import loop_demo as demo  # noqa: E402
from unfurl.examples import loop_tools_live as live  # noqa: E402
from unfurl.judge import Judge  # noqa: E402
from unfurl.records import Answer, Caller  # noqa: E402
from unfurl.session import SessionStore  # noqa: E402

CEDAR = shutil.which("cedar")

BEFORE = "before the run"

#: For each example, for each call: (questions asked, [(what one question asks, when it was asked)]).
EXPECTED: dict[str, list[tuple[int, list[tuple[str, str]]]]] = {
    "e1": [
        (3, [
            ("file::read /srv/templates/header.txt", BEFORE),
            ("env::read REPORT_STYLE", BEFORE),
            ("file::write /srv/reports/q3.txt", "after 2 performed (last: env::read REPORT_STYLE)"),
        ]),
        (0, []),
    ],
    "e2": [
        (2, [
            ("file::read /srv/app/abc.txt", BEFORE),
            ("env::read DEBUG", BEFORE),
        ]),
        (0, []),
    ],
    "e3": [
        (5, [
            ("file::read /home/alice/jobs/tonight.txt", BEFORE),
            ("env::read REPORT_MODE", BEFORE),
            ("file::delete /srv/data/a.csv", "after 1 performed (last: file::read /home/alice/jobs/tonight.txt)"),
            ("file::delete /srv/data/b.csv", "after 1 performed (last: file::read /home/alice/jobs/tonight.txt)"),
            ("file::write /srv/reports/cleanup.txt", "after 4 performed (last: env::read REPORT_MODE)"),
        ]),
        # Changed by decision 40 on 2026-12-17 (it was 0 questions): between the calls the example makes a.csv and b.csv
        # again (`loop_demo.calls`), so the paths hold new files, and the two deletes are asked again. Still out of
        # order: together, after the job file is read, before either delete.
        (2, [
            ("file::delete /srv/data/a.csv", "after 1 performed (last: file::read /home/alice/jobs/tonight.txt)"),
            ("file::delete /srv/data/b.csv", "after 1 performed (last: file::read /home/alice/jobs/tonight.txt)"),
        ]),
    ],
    "e4": [
        (2, [
            ("file::read /home/alice/notes.txt", BEFORE),
            ("file::write /srv/stats/lines.txt", "after 1 performed (last: file::read /home/alice/notes.txt)"),
        ]),
        (0, []),
    ],
    "e5": [
        (5, [
            ("file::read /etc/deploy/allowed.json", BEFORE),
            ("proc::exec /usr/local/bin/push", "after 1 performed (last: file::read /etc/deploy/allowed.json)"),
            ("file::write /var/log/deploy.log", "after 1 performed (last: file::read /etc/deploy/allowed.json)"),
            ("file::read /usr/local/bin/push", "after 1 performed (last: file::read /etc/deploy/allowed.json)"),
            ("file::write /var/log/pushed.txt", "after 3 performed (last: file::read /usr/local/bin/push)"),
        ]),
        (0, []),
    ],
    "e6": [
        (2, [
            ("db::open /srv/shop/stock.db + db::write /srv/shop/stock.db", BEFORE),
            ("file::write /srv/shop/orders/sku-7.json", "after 2 performed (last: db::write /srv/shop/stock.db)"),
        ]),
        (1, [
            ("file::write /srv/shop/backorders.txt", "after 2 performed (last: db::write /srv/shop/stock.db)"),
        ]),
    ],
    "e7": [
        (3, [
            ("env::read HOOK_SCRIPT", BEFORE),
            ("file::read /srv/hooks/nightly.sh", "after 1 performed (last: env::read HOOK_SCRIPT)"),
            ("proc::exec /usr/bin/dash + file::write /var/log/hooks.log",
             "after 2 performed (last: file::read /srv/hooks/nightly.sh)"),
        ]),
        (0, []),
    ],
}  # fmt: skip


class _Watching:
    """Says yes, and notes for each question what the tool had performed when it was asked."""

    def __init__(self, short) -> None:  # noqa: ANN001
        self.short = short
        self.call: engine.Call | None = None
        self.seen: list[tuple[str, str]] = []

    def ask(self, question):  # noqa: ANN001, ANN201
        assert self.call is not None
        done = self.call.execution.performed
        if not done:
            when = BEFORE
        else:
            last = done[-1][0]
            when = f"after {len(done)} performed (last: {last.action} {self.short(last.resource)})"
        what = " + ".join(f"{a.action} {self.short(a.resource)}" for a in question.accesses)
        self.seen.append((what, when))
        return Answer(True)


@unittest.skipUnless(CEDAR, "needs cedar")
class OutOfOrderGate(unittest.TestCase):
    """Each example asks the same questions, in the same batches, at the same moments, as on 2026-12-17."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = tempfile.mkdtemp(prefix="unfurl-gate-")
        cls.saved = {k: os.environ.get(k) for k in ("REPORT_MODE", "HOOK_SCRIPT", "REPORT_STYLE", "DEBUG")}
        cls.saved_root = live.ROOT
        live.ROOT = cls.root
        demo.prepare(cls.root)
        cls.plan = demo.calls(cls.root)

    @classmethod
    def tearDownClass(cls) -> None:
        live.ROOT = cls.saved_root
        for key, value in cls.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(cls.root, ignore_errors=True)

    def short(self, value: object) -> str:
        return str(value).replace(self.root, "")

    def run_example(self, name: str) -> list[tuple[int, list[tuple[str, str]]]]:
        store, judge, answerer = SessionStore(), Judge(executable=CEDAR), _Watching(self.short)
        got = []
        try:
            for tool, args, before in self.plan[name]:
                before()
                call = engine.Call(live.TOOLS[name], args, who=Caller("alice", session="s-0001"), judge=judge,
                                   answerer=answerer, store=store, tool=tool)  # fmt: skip
                answerer.call, answerer.seen = call, []
                if call.begin():
                    call.run()
                self.assertEqual(call.outcome.end, "returned", call.outcome.reason)
                got.append((len(call.outcome.questions), list(answerer.seen)))
        finally:
            store.end()
        return got

    def check(self, name: str) -> None:
        self.assertEqual(self.run_example(name), EXPECTED[name])

    def test_e1(self) -> None:
        self.check("e1")

    def test_e2(self) -> None:
        self.check("e2")

    def test_e3(self) -> None:
        self.check("e3")

    def test_e4(self) -> None:
        self.check("e4")

    def test_e5(self) -> None:
        self.check("e5")

    def test_e6(self) -> None:
        self.check("e6")

    def test_e7(self) -> None:
        self.check("e7")


if __name__ == "__main__":
    unittest.main()
