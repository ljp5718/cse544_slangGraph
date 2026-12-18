"""Print the project venv's third-party packages as exact pins (`name==version`), one per line.

It reads only the packages' metadata files in the given site-packages folder: nothing from that folder is imported or
run, and nothing is written. Editable entries (the repository's own libs/ packages) are left out; the evaluation venv
reads those from the repository through a pointer file instead (setup_env.sh, step 3).
"""

import importlib.metadata as metadata
import json
import sys

SKIP = {"pip", "setuptools", "wheel"}


def main(site: str) -> None:
    pins: dict[str, str] = {}
    for dist in metadata.distributions(path=[site]):
        name = dist.metadata["Name"]
        if not name or name.lower() in SKIP:
            continue
        direct = dist.read_text("direct_url.json")
        if direct and json.loads(direct).get("dir_info", {}).get("editable"):
            continue
        pins[name.lower()] = f"{name}=={dist.version}"
    print("\n".join(sorted(pins.values())))


if __name__ == "__main__":
    main(sys.argv[1])
