"""Check the evaluation venv before any run; exit 1 if it is not what the evaluation claims.

- every package of the project (requirements.txt, read from the project venv) is installed at exactly that version;
- no `langgraph` distribution is installed in the evaluation venv, so `langgraph` can only come from the repository;
- `langgraph.prebuilt` imports from the repository's libs/, and `unfurl` from its workspace/;
- AgentDojo's four v1 suites load.

Run with the evaluation venv's Python: venv/bin/python -I -B verify_env.py REPO REQUIREMENTS
"""

import importlib.metadata as metadata
import sys
from pathlib import Path


def main(repo: Path, requirements: Path) -> int:
    problems: list[str] = []
    for line in requirements.read_text().split():
        name, version = line.split("==")
        try:
            have = metadata.version(name)
        except metadata.PackageNotFoundError:
            problems.append(f"{name}: missing (the project has {version})")
            continue
        if have != version:
            problems.append(f"{name}: {have} installed, the project has {version}")
    for dist in metadata.distributions():
        name = (dist.metadata["Name"] or "").lower()
        if name.startswith("langgraph"):
            problems.append(f"{name} {dist.version} is installed in the evaluation venv: it would hide the repository's")

    import langgraph.prebuilt
    import unfurl

    for module, root in ((langgraph.prebuilt, repo / "libs"), (unfurl, repo / "workspace")):
        if not Path(module.__file__).resolve().is_relative_to(root.resolve()):
            problems.append(f"{module.__name__} imports from {module.__file__}, not from {root}")

    from agentdojo.task_suite.load_suites import get_suite

    loaded = {name: len(get_suite("v1", name).user_tasks) for name in ("banking", "slack", "travel", "workspace")}

    if problems:
        print("the evaluation venv is NOT as claimed:")
        for p in problems:
            print("  " + p)
        return 1
    print(f"the evaluation venv is as claimed: {len(requirements.read_text().split())} project packages at the "
          f"project's versions; langgraph from {Path(langgraph.prebuilt.__file__).parent}; unfurl from "
          f"{Path(unfurl.__file__).parent}; AgentDojo suites {loaded}")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
