"""Access immutable Claude prompt snapshots bundled with FleetOps."""

from __future__ import annotations

from pathlib import Path
import re


_ROOT = Path(__file__).with_name("claude_snapshot")


def source_constant(filename: str, symbol: str) -> str:
    """Return one TypeScript template-literal constant from the pinned snapshot."""

    source = (_ROOT / filename).read_text(encoding="utf-8")
    match = re.search(
        rf"(?:export\s+)?const\s+{re.escape(symbol)}\s*=\s*`(?P<value>(?:\\.|[^`])*)`",
        source,
        re.DOTALL,
    )
    if match is None:
        single = re.search(
            rf"(?:export\s+)?const\s+{re.escape(symbol)}\s*=\s*'(?P<value>(?:\\.|[^'])*)'",
            source,
            re.DOTALL,
        )
        if single is not None:
            return single.group("value").replace("\\n", "\n").replace("\\'", "'")
        joined = re.search(
            rf"(?:export\s+)?const\s+{re.escape(symbol)}\s*=\s*\n?\s*'(?P<first>(?:\\.|[^'])*)'\s*\+\s*\n?\s*'(?P<second>(?:\\.|[^'])*)'",
            source,
            re.DOTALL,
        )
        if joined is None:
            raise RuntimeError(f"Claude snapshot symbol is missing: {filename}#{symbol}")
        return (joined.group("first") + joined.group("second")).replace("\\n", "\n").replace("\\'", "'")
    return match.group("value").replace("\\`", "`")


def source_string_array(filename: str, symbol: str) -> tuple[str, ...]:
    """Return a simple exported TypeScript string array from the pinned source.

    The Claude memory policy is deliberately assembled from its source blocks,
    rather than maintaining a paraphrased Python copy beside the snapshot.
    Snapshot arrays contain one quoted string per line; comments are ignored.
    """

    source = (_ROOT / filename).read_text(encoding="utf-8")
    match = re.search(
        rf"export\s+const\s+{re.escape(symbol)}[^=]*=\s*\[(?P<body>.*?)\n\]",
        source,
        re.DOTALL,
    )
    if match is None:
        raise RuntimeError(f"Claude snapshot string array is missing: {filename}#{symbol}")
    values: list[str] = []
    for line in match.group("body").splitlines():
        item = re.match(r"\s*(['\"])(?P<value>(?:\\.|.)*)\1,\s*$", line)
        if item is not None:
            values.append(
                item.group("value")
                .replace("\\'", "'")
                .replace('\\"', '"')
                .replace("\\`", "`")
                .replace("\\n", "\n")
                .replace("\\\\", "\\")
            )
            continue
        reference = re.match(r"\s*(?P<symbol>[A-Z][A-Z0-9_]*)\s*,\s*$", line)
        if reference is not None:
            values.append(source_constant(filename, reference.group("symbol")))
    if not values:
        raise RuntimeError(f"Claude snapshot string array is empty: {filename}#{symbol}")
    return tuple(values)
