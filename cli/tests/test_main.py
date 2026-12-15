"""The CLI as a whole: every command group has to load, or none of them can be used."""

from acex_cli.main import app
from typer.testing import CliRunner

runner = CliRunner()


def test_help_lists_every_command_group():
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    for group in ("context", "node", "asset", "logical-node", "ned", "oper", "metrics", "site"):
        assert group in result.output
