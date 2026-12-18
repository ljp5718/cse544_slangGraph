"""Small, ordinary tool functions used to exercise the analyzer.

They are written the way a tool author writes them: plain Python, no security
annotations. Each one can run for real against a temporary directory. Set the
environment variable `UNFURL_EXAMPLES_DIR` before importing this module to
choose where the tools keep their own files.
"""

from __future__ import annotations

import json
import os
import pathlib
import sqlite3
import subprocess

BASE = pathlib.Path(os.environ.get("UNFURL_EXAMPLES_DIR", "/tmp/unfurl-examples"))


def word_count(text: str) -> int:
    """Count the words in a piece of text (touches nothing)."""
    return len(text.split())


def save_note(name: str, text: str) -> str:
    """Save a note under the tool's folder, after checking the name is plain."""
    if not name.isalnum():
        return "bad name"
    (BASE / f"{name}.txt").write_text(text)
    return "saved"


def publish(name: str, mode: str = "local") -> str:
    """Publish a note: write a local copy, or upload it with the stored token."""
    if mode == "local":
        (BASE / "published.txt").write_text(name)
        return "published locally"
    token = (BASE / "token").read_text().strip()
    result = subprocess.run(["/bin/echo", "upload", name, token], capture_output=True, text=True)
    return result.stdout.strip()


def read_file(path: str) -> str:
    """Return the text of any file the caller names."""
    with open(path) as handle:
        return handle.read()


def copy_text(src: str, dst: str) -> int:
    """Copy the text of one file into another and return its length."""
    with open(src) as source:
        data = source.read()
    with open(dst, "w") as target:
        target.write(data)
    return len(data)


def price_of(item: str) -> int:
    """Look an item up in a price table and add the call to the tool's bill file."""
    prices = {"apple": 3, "pear": 5}
    with open(BASE / "bill.log", "a") as bill:
        bill.write(f"lookup {item}\n")
    return prices.get(item, 0)


def _append_line(path: pathlib.Path, line: str) -> None:
    with open(path, "a") as handle:
        handle.write(line + "\n")


def record_event(user: str, action: str) -> str:
    """Append an event to the audit log through a helper function."""
    _append_line(BASE / "audit.log", f"{user} {action}")
    return "recorded"


def read_many(names: list[str]) -> list[str]:
    """Read one note per name in the list."""
    out = []
    for name in names:
        out.append((BASE / f"{name}.txt").read_text())
    return out


def pick_target() -> str:
    """Choose where to write by the deployment mode in the environment."""
    if os.getenv("UNFURL_EXAMPLE_MODE", "prod") == "debug":
        (BASE / "debug.log").write_text("debug run")
        return "debug"
    (BASE / "prod.log").write_text("prod run")
    return "prod"


def run_job(job: str) -> int:
    """Concatenate the input files that a job file lists into the output file it names."""
    with open(BASE / job) as handle:
        spec = json.load(handle)
    pieces = []
    for name in spec["inputs"]:
        pieces.append((BASE / name).read_text())
    (BASE / spec["output"]).write_text("".join(pieces))
    return len(pieces)


def export_table(config: str) -> list:
    """Read all rows of the table that a config file names, in the database it names."""
    with open(BASE / config) as handle:
        cfg = json.load(handle)
    conn = sqlite3.connect(BASE / cfg["db"])
    rows = conn.execute("select * from " + cfg["table"]).fetchall()
    conn.close()
    return rows


def say_hello(who: str) -> str:
    """Greet someone by running a fixed program."""
    done = subprocess.run(["/bin/echo", "hello", who], capture_output=True, text=True)
    return done.stdout.strip()


def read_or_log(path: str) -> str:
    """Read a file; if that fails, note the failure in the error log."""
    try:
        with open(path) as handle:
            return handle.read()
    except OSError:
        (BASE / "errors.log").write_text(f"cannot read {path}")
        return ""


def archive_report(day: str) -> int:
    """Move a day's report into the archive folder, building the names several ways."""
    src = os.path.join(str(BASE), f"report-{day}.txt")
    dst = BASE / "archive" / f"{day}.txt"
    with open(src) as handle:
        data = handle.read()
    dst.write_text(data)
    return len(data)


def total_lines(names: list[str]) -> int:
    """Count the lines in several notes, with a nested helper and a comprehension."""

    def count(name: str) -> int:
        return len((BASE / f"{name}.txt").read_text().splitlines())

    return sum([count(name) for name in names])


def toggle_flag(name: str) -> str:
    """Delete a flag file if it exists, create it if it does not."""
    flag = BASE / f"{name}.flag"
    if os.path.exists(flag):
        os.remove(flag)
        return "cleared"
    flag.write_text("on")
    return "set"


# ----------------------------------------------------------------------------- added for the plan-versus-run test
# These stress corners of the analyzer: helper libraries (`shutil`, `tempfile`),
# loops, `try`/`finally`, defaults of `getenv`, writes to the environment and
# deletes chosen by file content. Imports are local so the module above is unchanged.


def stage_files(names: list[str]) -> int:
    """Copy each named note into the `stage` folder with `shutil.copy`."""
    import shutil

    os.makedirs(BASE / "stage", exist_ok=True)
    for name in names:
        shutil.copy(BASE / f"{name}.txt", BASE / "stage" / f"{name}.txt")
    return len(names)


def rotate_log() -> str:
    """Move the application log aside and start a new empty one."""
    os.rename(BASE / "app.log", BASE / "app.log.1")
    (BASE / "app.log").write_text("")
    return "rotated"


def list_notes() -> list[str]:
    """Name the note files in the tool's folder."""
    return sorted(p.name for p in BASE.iterdir() if p.suffix == ".txt")


def sum_numbers(path: str) -> int:
    """Add up the numbers in a file (one per line) and store the total next to it."""
    total = 0
    with open(path) as handle:
        for line in handle:
            total += int(line)
    pathlib.Path(path + ".sum").write_text(str(total))
    return total


def delete_listed(job: str) -> int:
    """Delete the files that a job file lists, one name per line."""
    names = (BASE / job).read_text().split()
    for name in names:
        os.remove(BASE / name)
    return len(names)


def level_from_env() -> str:
    """Write to the debug or the normal log, by an environment variable that has a default."""
    if os.getenv("UNFURL_EXAMPLE_LEVEL", "debug") == "debug":
        (BASE / "level-debug.log").write_text("x")
        return "debug"
    (BASE / "level-normal.log").write_text("x")
    return "normal"


def repeat_lines(path: str, count: int) -> int:
    """Append `count` numbered lines to a file the caller names, in a `while` loop."""
    i = 0
    while i < count:
        with open(path, "a") as handle:
            handle.write(f"line {i}\n")
        i += 1
    return i


def tidy_up(name: str) -> str:
    """Read a note, and always leave a marker file, even when reading fails."""
    try:
        return (BASE / f"{name}.txt").read_text()
    finally:
        (BASE / "tidy.marker").write_text("done")


def scratch_file(text: str) -> int:
    """Write text to a temporary file with a random name inside the tool's folder."""
    import tempfile

    fd, path = tempfile.mkstemp(dir=BASE)
    os.write(fd, text.encode())
    os.close(fd)
    return len(text)


def set_mode(mode: str) -> str:
    """Set the deployment-mode environment variable and say what it was before."""
    before = os.environ.get("UNFURL_EXAMPLE_MODE", "unset")
    os.environ["UNFURL_EXAMPLE_MODE"] = mode
    return before


def walk_tree() -> int:
    """Count the files under the tool's folder."""
    return sum(len(files) for _root, _dirs, files in os.walk(BASE))


def snapshot_env() -> int:
    """Count the environment variables, by copying the whole environment."""
    return len(dict(os.environ))


def unset_mode() -> str:
    """Remove the deployment-mode environment variable."""
    del os.environ["UNFURL_EXAMPLE_MODE"]
    return "unset"


def make_tree(name: str) -> str:
    """Create a nested folder `deep/<name>/leaf` under the tool's folder in one call."""
    os.makedirs(BASE / "deep" / name / "leaf")
    return "made"


def copy_folder(src: str, dst: str) -> int:
    """Copy a whole folder of the tool's folder to a new name."""
    import shutil

    shutil.copytree(BASE / src, BASE / dst)
    return 1


def find_notes() -> list[str]:
    """Find note files at any depth under the tool's folder."""
    return sorted(str(path) for path in BASE.rglob("*.txt"))


def remove_folder(name: str) -> str:
    """Delete a whole folder of the tool's folder."""
    import shutil

    shutil.rmtree(BASE / name)
    return "removed"


def move_note(name: str) -> str:
    """Rename a note by moving it, on the same disk."""
    import shutil

    shutil.move(str(BASE / f"{name}.txt"), str(BASE / f"{name}.moved"))
    return "moved"


def link_note(name: str) -> str:
    """Give a note a second name with a hard link."""
    os.link(BASE / f"{name}.txt", BASE / f"{name}.link")
    return "linked"


def discard(text: str) -> int:
    """Throw text away by writing it to the null device."""
    with open("/dev/null", "w") as sink:
        sink.write(text)
    return len(text)
