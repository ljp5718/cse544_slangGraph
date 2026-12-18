# Kernel-boundary experiments

Proof-of-concept scripts for [docs/kernel-boundary.md](../../docs/kernel-boundary.md) and
[docs/input-shapes.md](../../docs/input-shapes.md). They are experiments, not part of the
engine. Linux x86_64 only.

Run from the repository root:

```bash
# once: build the small C extension used by kernel_probe.py
cc -shared -fPIC -O2 -I/usr/include/python3.12 \
   workspace/unfurl/experiments/kernel_boundary/lib/nativeio.c \
   -o workspace/unfurl/experiments/kernel_boundary/lib/nativeio$(.uv-venv/bin/python -c "import sysconfig; print(sysconfig.get_config_var('EXT_SUFFIX'))")
echo "secret data" > workspace/unfurl/experiments/kernel_boundary/lib/data.txt

.uv-venv/bin/python -B workspace/unfurl/experiments/kernel_boundary/kernel_probe.py   # three ways to identify OS requests
.uv-venv/bin/python -B workspace/unfurl/experiments/kernel_boundary/dryrun_probe.py   # see into a program with a staged dry run
.uv-venv/bin/python -B workspace/unfurl/experiments/kernel_boundary/shape_check.py    # inputs that change a message's shape
```

| File | What it is |
| --- | --- |
| `seccomp_kit.py` | Small helpers: install a seccomp filter, receive held system calls, answer them. |
| `kernel_probe.py` | The same eight tools seen by the analyzer, the audit-hook monitor and the kernel boundary. |
| `dryrun_probe.py` | A shell script run once with staged effects (nothing changes on disk), then for real, limited to what the dry run saw. |
| `shape_check.py` | Build a message with the real input and with a harmless stand-in; compare shapes. |
| `lib/` | The probe's tools, a library whose `open` touches nothing, and a C extension that opens files directly. |
