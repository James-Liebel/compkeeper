import re
from pathlib import Path

from compkeeper.cli import build_parser


def test_readme_commands_match_the_parser():
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    _, heading, section = readme.partition("\n## Commands\n")
    assert heading, "Restore the Commands heading in README.md"
    table = section.lstrip().split("\n\n", 1)[0]

    documented = set()
    for row in table.splitlines():
        if row.startswith("|"):
            # The first cell can contain escaped pipes, links and several commands.
            first = re.split(r"(?<!\\)\|", row, maxsplit=2)[1]
            documented.update(re.findall(r"`ck ([^\s`]+)", first))

    parser = build_parser()
    subcommands = next(action for action in parser._actions if action.dest == "cmd")
    actual = set(subcommands.choices)
    assert documented == actual, (
        f"Update the Commands table in README.md. Missing: {sorted(actual - documented)}. "
        f"Unknown: {sorted(documented - actual)}."
    )
