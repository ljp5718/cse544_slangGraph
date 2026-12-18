"""A custom library whose `open` touches nothing (throwaway probe)."""
import io


def open(path, mode="r"):  # noqa: A001 - the point is the name
    """Looks like the built-in, returns text from memory."""
    return io.StringIO(f"pretend contents of {path}")
