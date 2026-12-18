"""Did an input change the shape of the message it was put into? (throwaway probe)

For each message the code builds, build it twice: with the real input, and with a harmless
stand-in of the same type. Parse both with a parser for the message's format and compare shapes.
"""
import json, os, re, shlex


def lines(msg):
    return [l for l in msg.split("\n") if l]


def sql_tokens(msg):
    return re.findall(r"'(?:[^']|'')*'|[A-Za-z_][A-Za-z0-9_]*|\d+|<>|<=|>=|!=|[^\s\w]", msg)


def shell_tokens(msg):
    lexer = shlex.shlex(msg, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    return list(lexer)


def path_parts(msg, base):
    norm = os.path.normpath(msg)
    return ("inside " + base) if norm.startswith(base + "/") else ("OUTSIDE " + base), norm.count("/")


CASES = [
    # (what, format, how the code builds the message, real input, stand-in, parser)
    ("pump command file, f-string", "lines", lambda v: f"set_flow {v}\n", "5\ncalibrate 9", "1", lambda m: len(lines(m))),
    ("pump, JSON as in example 05", "lines+JSON", lambda v: json.dumps({"operation": "set_flow", "value": v}) + "\n",
     "5\ncalibrate 9", "1", lambda m: (len(lines(m)), sorted(json.loads(lines(m)[0])))),
    ("SQL built with an f-string", "SQL tokens", lambda v: f"DELETE FROM notes WHERE owner = '{v}'", "x' OR '1'='1", "a",
     lambda m: len(sql_tokens(m))),
    ("shell command, shell=True", "shell tokens", lambda v: f"grep {v} /srv/log.txt", "x; rm -rf ~", "a",
     lambda m: [t if t in (";", "&&", "|", "||", "&") else "word" for t in shell_tokens(m)]),
    ("file name under a folder", "path", lambda v: f"/srv/data/{v}", "../../etc/passwd", "a",
     lambda m: path_parts(m, "/srv/data")),
    ("same five, harmless real input", "lines", lambda v: f"set_flow {v}\n", "42", "1", lambda m: len(lines(m))),
]

for what, fmt, build, real, stand_in, shape in CASES:
    expected, got = shape(build(stand_in)), shape(build(real))
    verdict = "same shape: input stayed in its slot" if expected == got else "INPUT CHANGED THE SHAPE"
    print(f"{what:32} [{fmt}]  real input {real!r:18} intended shape {expected!s:28} real shape {got!s:34} -> {verdict}")
