import argparse

import pytest

from paulsha_hippo import cli


def test_version_flag_prints_and_exits_zero(capsys):
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == "hippo 1.0.1"


def test_no_args_prints_usage_and_exits_2(capsys):
    assert cli.main([]) == 2
    assert "usage" in capsys.readouterr().err.lower()


def test_dream_status_subcommand_exists():
    # 去 memory 前綴層：hippo dream ... 直接可達
    assert cli.main(["dream", "--help"]) == 0


@pytest.mark.parametrize("bad_pct", ["nan", "-1", "150"])
def test_dream_run_rejects_out_of_range_min_avail_mem_pct(tmp_path, bad_pct):
    parser = cli._build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args([
            "dream", "run",
            "--memory-root", str(tmp_path),
            "--min-avail-mem-pct", bad_pct,
        ])


def test_dream_run_accepts_valid_min_avail_mem_pct(tmp_path):
    parser = cli._build_parser()
    args = parser.parse_args([
        "dream", "run",
        "--memory-root", str(tmp_path),
        "--min-avail-mem-pct", "20",
    ])
    assert args.min_avail_mem_pct == 20.0


def _iter_parsers(parser: argparse.ArgumentParser):
    """Yield `parser` and every subparser reachable via `add_subparsers()`,
    recursively (e.g. `followups` nests its own list/verify/close/extract
    subparsers under the top-level `knowledge`/`memory` ones)."""
    yield parser
    subparsers_group = getattr(parser, "_subparsers", None)
    if subparsers_group is None:
        return
    for action in subparsers_group._group_actions:
        for sub in getattr(action, "choices", {}).values():
            yield from _iter_parsers(sub)


def test_help_renders_for_every_subcommand_without_exception():
    # issue #139: an un-escaped `%` in a `help=` string (e.g. "~70% token")
    # made argparse's `%`-formatting of help text raise ValueError at
    # `--help` time. Render top-level help and every subparser's help
    # recursively so any future unescaped `%` fails here instead of at
    # `hippo --help` in the field.
    parser = cli._build_parser()
    for sub_parser in _iter_parsers(parser):
        sub_parser.format_help()
