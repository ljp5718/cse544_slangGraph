"""`scripts.analyse_shell` and `scripts.pinned_path`: what a shell script will do, read from its pinned text.

Run with:
    PYTHONPATH=workspace .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_scripts.py" -v

The script of E7 (docs/loop-examples.md), each command of the table, redirections, quotes, variables, `cd`, `&&`
and `||`, what cannot be read, and the pinned copy run by a real `/bin/sh`. The text is only analysed, never run,
except for `pinned_path`, which runs a one-line script in a temporary folder.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest

from unfurl.records import RUN, Access, Analysis, After, Cond, Is, Site, Where, validate
from unfurl.scripts import analyse_shell, pinned_path
from unfurl.vocab import normalize_object

SCRIPT = "/srv/hooks/nightly.sh"
PATH = os.environ.get("PATH", "/usr/bin:/bin")
ENV = {"PATH": PATH, "HOME": "/home/alice", "DATA": "/srv/data", "NAME": "daily"}


def run(text: str, *, env: dict[str, str] | None = None, cwd: str = "/srv", interpreter: str = "/bin/sh", after: Where | None = None):
    return analyse_shell(text, script=SCRIPT, interpreter=interpreter, env=ENV if env is None else env, cwd=cwd, after=after)


def shown(items) -> list[str]:
    """`action resource` of every access, and `COND` for a condition."""
    return [f"{i.action} {i.resource.value}" if isinstance(i, Access) else "COND" for i in items]


def exe(name: str) -> str:
    return normalize_object("proc", name)  # the path the vocabulary gives a bare name, with this process's PATH


class E7Test(unittest.TestCase):
    def test_the_script_of_e7(self) -> None:
        items = run("cp /srv/in/daily.csv /srv/out/daily.csv\necho 'hook done' >> /var/log/hooks.log\n")
        self.assertEqual(
            shown(items),
            [f"proc::exec {exe('cp')}", "file::read /srv/in/daily.csv", "file::write /srv/out/daily.csv", "file::write /var/log/hooks.log"],
        )
        self.assertEqual(items[0].context.value, '["cp", "/srv/in/daily.csv", "/srv/out/daily.csv"]')
        self.assertEqual(items[3].context.value, "hook done\n")
        self.assertEqual([i.where.site.line for i in items], [1, 1, 1, 2])
        self.assertEqual([i.where.part for i in items], [0, 1, 2, 0])
        self.assertTrue(all(i.where.site.file == SCRIPT for i in items))

    def test_where_has_the_columns_of_the_command(self) -> None:
        items = run("  cp a b  ; echo hi > c\n")
        self.assertEqual(items[0].where.site, Site(SCRIPT, 1, 2, 1, 8))
        self.assertEqual(items[-1].where.site, Site(SCRIPT, 1, 12, 1, 23))

    def test_every_record_is_after_the_interpreter(self) -> None:
        start = Where(Site("tool.py", 5, 4, 5, 40))
        items = run("cp a b\nfor i in 1; do rm $i; done\n", after=start)
        self.assertTrue(items)
        for item in items:
            self.assertEqual(item.when, frozenset({After(start)}))

    def test_the_output_is_a_well_formed_analysis(self) -> None:
        start = Where(Site("tool.py", 5, 4, 5, 40))
        first = Access(start, "proc::exec", __import__("unfurl.records", fromlist=["Expr"]).Expr.of("/bin/sh"))
        items = run("cp a b && rm c || mkdir d\nls\n", after=start)
        self.assertEqual(validate(Analysis((first, *items))), [])

    def test_a_bare_name_is_resolved_in_the_path_of_the_environment(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            folder = os.path.realpath(folder)
            program = os.path.join(folder, "mytool")
            with open(program, "w") as f:
                f.write("#!/bin/sh\n")
            os.chmod(program, 0o755)
            items = run("mytool x\ncp a b\n", env={"PATH": folder})
            self.assertEqual(items[0].resource.value, program)  # found in the given PATH
            self.assertEqual(items[2].resource.value, "cp")  # `cp` is not in that PATH: the bare name, as `vocab` does

    def test_a_program_given_by_path_is_resolved(self) -> None:
        items = run("./tool.sh a\n", cwd="/srv/bin")
        self.assertEqual(items[0].resource.value, "/srv/bin/tool.sh")
        self.assertEqual(shown(run("/bin/cp a b"))[0], f"proc::exec {os.path.realpath('/bin/cp')}")


class TableTest(unittest.TestCase):
    def check(self, text: str, expected: list[str], **kw) -> list:
        items = run(text, **kw)
        self.assertEqual(shown(items), expected, text)
        return items

    def test_cp(self) -> None:
        self.check("cp a b", [f"proc::exec {exe('cp')}", "file::read /srv/a", "file::write /srv/b"])

    def test_cp_into_a_folder_with_a_trailing_slash_and_cp_of_many(self) -> None:
        cp = f"proc::exec {exe('cp')}"
        self.check("cp a /t/", [cp, "file::read /srv/a", "file::write /t/a"])
        self.check("cp -f a b /t", [cp, "file::read /srv/a", "file::write /t/a", "file::read /srv/b", "file::write /t/b"])

    def test_mv(self) -> None:
        self.check("mv /a /b", [f"proc::exec {exe('mv')}", "file::delete /a", "file::write /b"])

    def test_rm(self) -> None:
        self.check("rm -f a /b", [f"proc::exec {exe('rm')}", "file::delete /srv/a", "file::delete /b"])
        self.check("rm -rf d", [f"proc::exec {exe('rm')}", "file::delete /srv/d"])

    def test_cat(self) -> None:
        self.check("cat a /b", [f"proc::exec {exe('cat')}", "file::read /srv/a", "file::read /b"])
        self.check("cat -", [f"proc::exec {exe('cat')}"])  # standard input is not a file

    def test_mkdir(self) -> None:
        self.check("mkdir -p /x/y", [f"proc::exec {exe('mkdir')}", "file::write /x/y"])

    def test_touch(self) -> None:
        self.check("touch f g", [f"proc::exec {exe('touch')}", "file::write /srv/f", "file::write /srv/g"])

    def test_ls(self) -> None:
        ls = f"proc::exec {exe('ls')}"
        self.check("ls /d", [ls, "file::list /d"])
        self.check("ls -la", [ls, "file::list /srv"])  # no operand: the folder it is in

    def test_tee(self) -> None:
        items = self.check("tee -a /log", [f"proc::exec {exe('tee')}", "file::write /log"])
        self.assertIn("standard input", items[1].context.value)

    def test_the_file_tests_of_test_are_stats(self) -> None:
        self.check("[ -f /etc/hosts ]", ["file::stat /etc/hosts"])
        self.check("test -d x", ["file::stat /srv/x"])
        self.check("[ -n \"$NAME\" ]", [])

    def test_an_option_the_table_does_not_know_is_unknown(self) -> None:
        items = self.check("cp -r a b", [f"proc::exec {exe('cp')}", "unknown::code " + os.path.basename(SCRIPT) + ":1-1"])
        self.assertIn("-r", items[1].context.value)
        items = self.check("rm --one-file-system x", [f"proc::exec {exe('rm')}", "unknown::code nightly.sh:1-1"])
        self.assertIn("--one-file-system", items[1].context.value)

    def test_builtins_are_not_programs(self) -> None:
        self.check("echo hi\ntrue\n:\ncd /tmp\npwd\nexport A=1\nset -e\n", [])

    def test_an_unknown_command_has_an_exec_and_an_unknown_record(self) -> None:
        items = self.check("curl -s http://example.test/x\n", ["proc::exec curl", "unknown::code nightly.sh:1-1"] if shutil.which("curl", path=PATH) is None else [f"proc::exec {exe('curl')}", "unknown::code nightly.sh:1-1"])
        self.assertEqual(items[0].context.value, '["curl", "-s", "http://example.test/x"]')
        self.assertIn("`curl`", items[1].context.value)
        self.assertEqual(items[1].resource.value, "nightly.sh:1-1")


class RedirectTest(unittest.TestCase):
    def test_redirections(self) -> None:
        items = run("echo a > /o1\necho b >> /o2\nsort < /in\nls 2> /err\nls &> /both\nls 2>&1\nls >&2\n")
        self.assertEqual(
            [s for s in shown(items) if s.startswith(("file::write", "file::read"))],
            ["file::write /o1", "file::write /o2", "file::read /in", "file::write /err", "file::write /both"],
        )
        self.assertEqual(shown(run("ls 2>&1\nls >&2\n")), [f"proc::exec {exe('ls')}", "file::list /srv"] * 2)

    def test_a_redirection_comes_before_the_exec(self) -> None:
        # the shell opens the file, then starts the program
        items = run("sort < /in > /out\n")
        self.assertEqual(shown(items)[:3], ["file::read /in", "file::write /out", f"proc::exec {exe('sort')}"])

    def test_dev_null_is_no_resource(self) -> None:
        items = run("ls > /dev/null 2>&1 < /dev/null\n")
        self.assertEqual(shown(items), [f"proc::exec {exe('ls')}", "file::list /srv"])

    def test_data_of_a_write(self) -> None:
        items = run("echo -n hi > /a\necho 'x  y' z > /b\ncat f > /c\n")
        writes = [i for i in items if i.action == "file::write"]
        self.assertEqual([w.context.value for w in writes], ["hi", "x  y z\n", "<output of `cat f`>"])

    def test_a_here_document_is_unknown(self) -> None:
        items = run("cat <<EOF > /out\nhello\nrm -rf /\nEOF\nrm /after\n")
        self.assertIn("file::write /out", shown(items))
        self.assertIn("file::delete /after", shown(items))
        self.assertNotIn("file::delete /", shown(items))  # the body is data, not commands
        unknown = [i for i in items if i.action == "unknown::code"]
        self.assertEqual(len(unknown), 1)
        self.assertIn("here-document", unknown[0].context.value)

    def test_a_target_that_cannot_be_read_is_unknown(self) -> None:
        items = run("echo a > $(mktemp)\n")
        self.assertEqual([i.action for i in items], ["unknown::code"])


class QuotesAndVariablesTest(unittest.TestCase):
    def test_single_and_double_quotes(self) -> None:
        items = run("rm 'a b' \"c d\" e\\ f '$NAME' \"$NAME\"\n")
        self.assertEqual(
            shown(items)[1:],
            ["file::delete /srv/a b", "file::delete /srv/c d", "file::delete /srv/e f", "file::delete /srv/$NAME", "file::delete /srv/daily"],
        )

    def test_a_comment_is_not_a_command(self) -> None:
        self.assertEqual(run("# rm /x\n   # rm /y\n"), [])
        items = run("rm /a # rm /b\nrm /c#d\n")
        self.assertEqual([i.resource.value for i in items if i.action == "file::delete"], ["/a", "/c#d"])

    def test_variables_from_the_environment(self) -> None:
        items = run("rm $DATA/x ${DATA}/y \"${DATA}/z\" ${MISSING:-/d}/w\n")
        self.assertEqual(
            [i.resource.value for i in items if i.action == "file::delete"],
            ["/srv/data/x", "/srv/data/y", "/srv/data/z", "/d/w"],
        )

    def test_variables_from_assignments(self) -> None:
        items = run("OUT=/srv/out\nFILE=\"$OUT/$NAME.csv\"\ncp in.csv $FILE\nOUT=/other\nrm $OUT/a\n")
        self.assertEqual(
            [i.resource.value for i in items if i.action.startswith("file::")],
            ["/srv/in.csv", "/srv/out/daily.csv", "/other/a"],
        )

    def test_a_prefix_assignment_is_for_that_command_only(self) -> None:
        items = run("X=/one rm /a\nrm $X\n")
        self.assertEqual([i.action for i in items], ["proc::exec", "file::delete", "proc::exec", "unknown::code"])
        self.assertIn("`X`", items[-1].context.value)  # not set afterwards

    def test_an_unquoted_value_splits_into_words_and_a_quoted_one_does_not(self) -> None:
        env = {**ENV, "TWO": "a b"}
        self.assertEqual([i.resource.value for i in run("rm $TWO\n", env=env) if i.action == "file::delete"], ["/srv/a", "/srv/b"])
        self.assertEqual([i.resource.value for i in run("rm \"$TWO\"\n", env=env) if i.action == "file::delete"], ["/srv/a b"])

    def test_a_variable_that_is_not_set_is_unknown_not_empty(self) -> None:
        items = run("rm $NOPE/x\n")
        self.assertEqual([i.action for i in items], ["proc::exec", "unknown::code"])
        self.assertIn("NOPE", items[1].context.value)

    def test_tilde_and_special_parameters(self) -> None:
        self.assertEqual(run("rm ~/x\n")[1].resource.value, "/home/alice/x")
        items = run("rm /tmp/f.$$\n")
        self.assertEqual(items[-1].action, "unknown::code")

    def test_dollar_zero_is_the_script(self) -> None:
        self.assertEqual(run("rm $0\n")[1].resource.value, SCRIPT)

    def test_cd_changes_the_folder_for_later_relative_paths(self) -> None:
        items = run("cat a\ncd /data\ncat a\ncd sub\ncat ../b\ncd $DATA\nls\n")
        self.assertEqual(
            [i.resource.value for i in items if i.action.startswith("file::")],
            ["/srv/a", "/data/a", "/data/b", "/srv/data"],
        )

    def test_after_cd_with_a_target_it_cannot_read_a_relative_path_is_unknown(self) -> None:
        items = run("cd $(dirname $0)\ncat a\ncat /abs\n")
        self.assertEqual(
            [i.action for i in items if i.action.startswith("file::") or i.action == "unknown::code"],
            ["unknown::code", "unknown::code", "file::read"],
        )
        self.assertEqual([i.resource.value for i in items if i.action == "file::read"], ["/abs"])

    def test_a_glob_is_unknown_because_expanding_it_touches_the_file_system(self) -> None:
        items = run("rm *.tmp\n")
        self.assertEqual([i.action for i in items], ["proc::exec", "unknown::code"])
        self.assertIn("glob", items[1].context.value)
        self.assertEqual([i.action for i in run("rm '*.tmp'\n")], ["proc::exec", "file::delete"])


class ConditionTest(unittest.TestCase):
    def test_and_gives_the_right_side_a_condition(self) -> None:
        items = run("cp a b && rm a\n")
        self.assertEqual([type(i).__name__ for i in items], ["Access"] * 3 + ["Cond"] + ["Access"] * 2)
        cond = items[3]
        left_exec = items[0]
        self.assertEqual(cond.test.reads, frozenset({left_exec.where}))  # the status is the result of that exec
        self.assertFalse(cond.test.has_value)
        for record in items[:3]:
            self.assertEqual(record.when, frozenset())
        for record in items[4:]:
            self.assertEqual(record.when, frozenset({Is(cond.where, True)}))
        self.assertEqual(cond.where.site, Site(SCRIPT, 1, 7, 1, 9))  # the place of the `&&`

    def test_or_requires_the_condition_false(self) -> None:
        items = run("test -f x || touch x\n")
        cond = next(i for i in items if isinstance(i, Cond))
        touch = [i for i in items if isinstance(i, Access) and i.action == "file::write"]
        self.assertEqual(touch[0].when, frozenset({Is(cond.where, False)}))
        self.assertEqual(cond.test.reads, frozenset({RUN}))  # a builtin: only the running shell knows

    def test_true_and_false_have_their_value(self) -> None:
        items = run("true && rm /a\nfalse || rm /b\n")
        conds = [i for i in items if isinstance(i, Cond)]
        self.assertEqual([c.test.value for c in conds], [True, False])

    def test_a_chain_is_read_from_the_left(self) -> None:
        items = run("cp a b && rm a || mkdir d\n")
        conds = [i for i in items if isinstance(i, Cond)]
        self.assertEqual(len(conds), 2)
        mkdir = [i for i in items if isinstance(i, Access) and i.action == "file::write" and i.resource.value == "/srv/d"][0]
        self.assertEqual(mkdir.when, frozenset({Is(conds[1].where, False)}))  # about the whole list to its left
        self.assertEqual(conds[1].test.reads, frozenset({RUN}))
        rm = [i for i in items if isinstance(i, Access) and i.action == "file::delete"][0]
        self.assertEqual(rm.when, frozenset({Is(conds[0].where, True)}))

    def test_a_condition_and_after_together(self) -> None:
        start = Where(Site("tool.py", 5, 4, 5, 40))
        items = run("cp a b && rm a\n", after=start)
        cond = next(i for i in items if isinstance(i, Cond))
        rm = [i for i in items if isinstance(i, Access) and i.action == "file::delete"][0]
        self.assertEqual(rm.when, frozenset({After(start), Is(cond.where, True)}))

    def test_a_pipeline_has_every_command_unconditionally(self) -> None:
        items = run("cat /a | tee /b\n")
        self.assertEqual(shown(items), [f"proc::exec {exe('cat')}", "file::read /a", f"proc::exec {exe('tee')}", "file::write /b"])
        self.assertTrue(all(i.when == frozenset() for i in items))


class UnknownTest(unittest.TestCase):
    def test_a_for_loop_is_one_unknown_record_for_the_whole_block(self) -> None:
        items = run("rm /before\nfor f in a b; do\n  rm $f\n  cp $f /bak\ndone\nrm /after\n")
        self.assertEqual(
            shown(items),
            [f"proc::exec {exe('rm')}", "file::delete /before", "unknown::code nightly.sh:2-5", f"proc::exec {exe('rm')}", "file::delete /after"],
        )
        unknown = items[2]
        self.assertEqual(unknown.where.site, Site(SCRIPT, 2, 0, 5, 4))
        self.assertIn("for", unknown.context.value)

    def test_other_blocks(self) -> None:
        for text, word in (
            ("if [ -f x ]; then\n rm x\nfi\n", "`if`"),
            ("while true; do\n rm x\ndone\n", "`while`"),
            ("case $NAME in\n daily) rm x;;\n *) rm y;;\nesac\n", "`case`"),
            ("{ rm x; rm y; }\n", "group"),
            ("( cd /t; rm x )\n", "subshell"),
        ):
            items = run(text)
            self.assertEqual([i.action for i in items], ["unknown::code"], text)
            self.assertIn(word, items[0].context.value)

    def test_a_command_substitution_is_unknown(self) -> None:
        items = run("rm $(ls /tmp)\nrm `ls`\nrm \"$(date)\"\n")
        self.assertEqual(
            [i.action for i in items], ["proc::exec", "unknown::code"] * 3
        )
        self.assertIn("command substitution", items[1].context.value)

    def test_an_assignment_from_a_substitution_makes_the_variable_unknown(self) -> None:
        items = run("D=$(mktemp -d)\nrm $D/x\n")
        self.assertEqual([i.action for i in items], ["unknown::code", "proc::exec", "unknown::code"])
        self.assertIn("`$D`", items[2].context.value)

    def test_a_function_is_not_walked_and_its_call_is_unknown(self) -> None:
        items = run("clean() {\n  rm -rf /x\n}\nclean\nrm /y\n")
        self.assertEqual(
            shown(items),
            ["unknown::code nightly.sh:1-3", "unknown::code nightly.sh:4-4", f"proc::exec {exe('rm')}", "file::delete /y"],
        )
        self.assertIn("`clean` is a shell function", items[1].context.value)

    def test_eval_and_source(self) -> None:
        items = run("eval \"rm $NAME\"\nrm /after\n")
        self.assertEqual(items[0].action, "unknown::code")
        self.assertIn("eval", items[0].context.value)
        self.assertEqual(items[-1].resource.value, "/after")  # a name written out stays known
        self.assertEqual(run("eval x\nrm $NAME\n")[-1].action, "unknown::code")  # a variable may have changed
        items = run(". /etc/profile\n")
        self.assertEqual(shown(items)[0], "file::read /etc/profile")  # code stored in a resource is read first
        self.assertEqual(items[1].action, "unknown::code")

    def test_what_a_block_may_have_changed_is_unknown_afterwards(self) -> None:
        items = run("for i in 1; do OUT=/x; cd /y; done\nrm $OUT\nrm rel\nrm /abs/$NAME\n")
        self.assertEqual(
            [(i.action, i.resource.value) for i in items if i.action != "proc::exec"][:1],
            [("unknown::code", "nightly.sh:1-1")],
        )
        reasons = [i.context.value for i in items if i.action == "unknown::code"]
        self.assertEqual(len(reasons), 3)
        self.assertIn("`$OUT`", reasons[1])  # assigned inside the loop
        self.assertIn("folder", reasons[2])  # `cd` inside the loop
        self.assertEqual([i.resource.value for i in items if i.action == "file::delete"], ["/abs/daily"])  # NAME is untouched

    def test_an_interpreter_that_is_not_a_posix_shell_is_one_unknown_record(self) -> None:
        items = run("rm /a\n", interpreter="/usr/bin/python3")
        self.assertEqual(shown(items), ["unknown::code nightly.sh:1-1"])
        self.assertIn("not a POSIX shell", items[0].context.value)
        self.assertEqual(shown(run("rm /a\n", interpreter="/bin/bash"))[1], "file::delete /a")

    def test_empty_and_comment_only_scripts_have_no_records(self) -> None:
        self.assertEqual(run(""), [])
        self.assertEqual(run("#!/bin/sh\n# nothing\n\n"), [])

    def test_a_broken_script_never_raises(self) -> None:
        for text in ("cp a b &&", "fi\n", "echo 'unterminated\nrm x", "if true; then rm x\n", "a ||\n\n", ") rm x"):
            items = run(text)  # must not raise
            self.assertIsInstance(items, list)


class NeverRaisesTest(unittest.TestCase):
    def test_random_scraps_of_shell_never_raise(self) -> None:
        import random

        rng = random.Random(7)
        pieces = ["cp", "rm", "a", "&&", "||", ";", "|", "\n", "'", '"', "$X", "${Y:-z}", "$(", "`", ">", "<", ">>", "2>", "<<",
                  "EOF", "(", ")", "{", "}", "if", "then", "fi", "for", "do", "done", "case", "esac", "in", "\\", "#", "~", "*",
                  "$", "!", "=", "f()", " "]  # fmt: skip
        for _ in range(3000):
            text = "".join(rng.choice(pieces) + rng.choice(["", " "]) for _ in range(rng.randint(1, 14)))
            self.assertIsInstance(run(text, env={"PATH": "/usr/bin", "X": "1"}, cwd="/"), list, text)


class PinnedPathTest(unittest.TestCase):
    def test_the_pinned_copy_runs_after_the_file_changed(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            script = os.path.join(folder, "hook.sh")
            marker = os.path.join(folder, "marker")
            with open(script, "w") as f:
                f.write(f"echo pinned > {marker}\n")
            with open(script, "rb") as f:
                text = f.read()
            path, fd = pinned_path(text)
            try:
                with open(script, "w") as f:  # the file changes after the text was read
                    f.write(f"echo CHANGED > {marker}\n")
                self.assertTrue(path.startswith("/dev/fd/"))
                self.assertEqual(path, f"/dev/fd/{fd}")
                subprocess.run(["/bin/sh", path], check=True, pass_fds=(fd,))
                with open(marker) as f:
                    self.assertEqual(f.read(), "pinned\n")
                subprocess.run(["/bin/sh", path], check=True, pass_fds=(fd,))  # and again, from the start
            finally:
                os.close(fd)

    def test_the_pinned_bytes_cannot_be_changed(self) -> None:
        path, fd = pinned_path(b"echo hi\n")
        try:
            with self.assertRaises(OSError):
                os.write(fd, b"more")
            with self.assertRaises(OSError):
                with open(path, "r+b") as f:
                    f.write(b"x")
            with open(path, "rb") as f:
                self.assertEqual(f.read(), b"echo hi\n")
        finally:
            os.close(fd)

    def test_without_pass_fds_the_child_does_not_see_it(self) -> None:
        path, fd = pinned_path(b"echo hi\n")
        try:
            result = subprocess.run(["/bin/sh", path], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
        finally:
            os.close(fd)


if __name__ == "__main__":
    unittest.main()
