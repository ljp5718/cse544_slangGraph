# Input-shape check

**Status:** decided on 2026-12-07 ([DESIGN.md](../DESIGN.md) §10). We build it,
and do not claim it as new. Not built yet. The experiment is
[shape_check.py](../experiments/kernel_boundary/shape_check.py).

## 1. The problem

We trust tools to be written honestly. We do not trust their inputs: the
arguments come from a language model that may have read hostile text, and data
read from files may have been written by someone else. The course handout asks
whether "hostile inputs can escape inferred resource boundaries"
([project-handout.md:50-51](../../notes/project-handout.md#L50)).

An honest tool can still be steered. This tool from the research notes
([naive_tools.py:31-34](../../research/evidence/naive_tools.py#L31)) writes one
command per line:

```python
def send_command(device_id, operation, value):
    """Drive the pump through its command file, one command per line."""
    with open("pump.txt", "w") as f:
        f.write(f"{operation} {value}\n")
```

With `value = "5\ncalibrate 9"`, the file holds two commands: `set_flow 5` and
`calibrate 9`. The permission was for one.

## 2. The rule

An input may change what goes in its own slot, never the shape of the message.
"Shape" means the structure a parser sees: how many lines, how many SQL
statements and tokens, how many shell commands, which folder a path ends up in.

## 3. The method

For each message a tool sends that contains outside input (data written to a
file, SQL text, a shell command, a path, bytes on a socket):

1. Build the message as the code does, with the real input.
2. Build it again with a harmless stand-in for each outside input: `"1"` for a
   number, `"a"` for text. This copy shows the shape the author intended.
3. Parse both with a parser for the message's format and compare their shapes.
4. If the shapes differ, the input left its slot. Refuse, or ask while showing
   the real structure: "this sends two commands: set_flow 5 and calibrate 9".

**Where the format comes from:**
- From the code: `json.dumps`, a trailing `"\n"`, `subprocess.run(..., shell=True)`,
  `sqlite3`'s `execute`, a path built under a folder.
- From docstrings, which can confirm it: "one command per line".

**Where outside input comes from:** the origins the analyzer already keeps
([vocab-and-values.md](vocab-and-values.md)): arguments, and data from reads.
Constants in the tool's code are trusted.

## 4. Experiment

Real output (`.uv-venv/bin/python -B workspace/unfurl/experiments/kernel_boundary/shape_check.py`):

| What the code builds | Real input | Intended shape | Real shape | Result |
| --- | --- | --- | --- | --- |
| `f"set_flow {v}\n"` into a command file | `5\ncalibrate 9` | 1 line | 2 lines | caught |
| `json.dumps({"operation": ..., "value": v})`, as example 05 does | same | 1 line, 2 fields | 1 line, 2 fields | passed: `json.dumps` keeps the newline inside the string |
| `f"DELETE FROM notes WHERE owner = '{v}'"` | `x' OR '1'='1` | 7 SQL tokens | 11 | caught |
| `f"grep {v} /srv/log.txt"` run by a shell | `x; rm -rf ~` | 1 command | 2 commands joined by `;` | caught |
| `f"/srv/data/{v}"` | `../../etc/passwd` | inside `/srv/data` | outside | caught |
| `f"set_flow {v}\n"` | `42` | 1 line | 1 line | passed |

Messages built with a structure-keeping encoder pass by construction:
`json.dumps`, SQL with `?` placeholders, `subprocess` with an argument list
instead of a shell string.

## 5. Where it will sit

| Step | What it does |
| --- | --- |
| The analyzer | computes the message for this call (it already evaluates f-strings and `json.dumps` on known values), and keeps which parts came from outside |
| The executor | checks the shape before asking. A changed shape becomes part of the question, or a refusal |
| The kernel boundary | could compare the bytes actually written with the approved message, for sockets and devices; this is the check that matters if the bytes are computed while the tool runs |

## 6. Prior work

- CANDID (CCS 2007) mines the "programmer-intended query structure" by running
  on benign candidate inputs, and compares it with the real query
  ([DOI](https://www.doi.org/10.1145/1315245.1315249); abstract only).
- Diglossia (CCS 2013) parses the real query and a shadow copy, and requires the
  two parses to match ([PDF](https://www.cs.utexas.edu/~shmat/shmat_ccs13.pdf);
  abstract only).
- Su and Wassermann (POPL 2006) define injection as input that does not stay one
  piece of the parse ([DOI](https://doi.org/10.1145/1111037.1111070); partly
  read in an earlier round).

All three handle SQL in web applications.

## 7. Limits

- **One parser per format.** An unknown format falls back to a question at the
  operating-system level ("write these bytes to `pump.txt`").
- **Same path for the stand-in.** It must take the same path through the code as
  the real input; when the input itself picks a branch, the comparison has to
  follow the real branch.
- **The shapes in the experiment are coarse:** line counts, token counts, path
  prefix. A real parser for each format is better.
