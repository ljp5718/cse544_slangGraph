# Dry run of the loop

A check of the algorithm in [docs/loop.md](../../docs/loop.md) §3 on the
user's ordering examples. It is an experiment, not part of the engine. The
result is [docs/loop-examples.md](../../docs/loop-examples.md).

It follows the engine's rules as of 2026-12-10: questions out of program order as
soon as a record is ready, the tool in program order with nothing read ahead
(decision 39), a question decided as soon as the result it waits on is in
(decision 29), every open asked at the `open` (decision 32), writes through one
handle asked with the access that opened it (decision 38). Its questions equal
the engine's fixtures (`tests/loop_fixtures.py`). The first version (2026-12-08)
read ahead; it is in DEVLOG.

- The access records are written by hand from each tool's code: they are what
  the analysis must output.
- Performing an access returns a value from a table, so nothing on disk
  changes.
- Cedar is real: the `cedar` CLI at `~/.cargo/bin/cedar` (override with
  `CEDAR=`).
- The compiled program is stepped for real with seccomp user notification
  (Linux x86_64; it uses
  [../kernel_boundary/seccomp_kit.py](../kernel_boundary/seccomp_kit.py)).

| File | What it is |
| --- | --- |
| `algorithm.py` | the records, the derived fields (waits, hops, ready, pruned), and the loop: prune, check, ask, run, stop, and decide again after a result |
| `examples.py` | the user's examples E1 and E3-E7, plus E2 in Python: records, results, answers; it writes `out/<tool>/` |
| `reader.c`, `binary_step.py` | E2b: the compiled program and its stepping |
| `verify_slanggraph.py` | gives slangGraph's parser and authorizer the stored manifests and permits |
| `fragments.py`, `build_doc.py`, `loop-examples.template.md` | build docs/loop-examples.md from the real output |

Run from this folder, in this order:

```bash
rm -rf out && mkdir -p out/bin/work
python3 -I -u examples.py > out/dryrun_examples.txt
cc -O1 -o out/bin/reader reader.c && echo "line one of abc.txt" > out/bin/work/abc.txt
(for a in "false s-0001" "true s-0001" "true s-0001"; do echo "### binary: DEBUG=${a% *}, session ${a#* }"; echo; \
  python3 -I -u binary_step.py $a; echo; done) | sed "s#$PWD/out/bin#…/out/bin#g" > out/dryrun_binary.txt
../../../../.uv-venv/bin/python -I verify_slanggraph.py > out/verify.txt
python3 -I fragments.py > out/fragments.txt && python3 -I build_doc.py
```

`out/` is generated and can be deleted.
