"""Main CLI application entry point."""

import importlib
import pathlib
import pkgutil

import typer
from acex_client import AcexError
from rich.console import Console

from acex_cli.context import CLIContext
from acex_cli.errors import CliError, explain
from acex_cli.output import console

cli_context = CLIContext()


class AcexTyper(typer.Typer):
    """Says what went wrong in a sentence, where an error from the API or a missing context would show a traceback."""

    def __call__(self, *args, **kwargs):
        try:
            return super().__call__(*args, **kwargs)
        except (AcexError, CliError) as error:
            Console(stderr=True).print(
                explain(error, cli_context.get_active_url()), markup=False, highlight=False, soft_wrap=True
            )
            raise SystemExit(1) from None


app = AcexTyper(
    name="acex", help="ACE-X - Automation & Control Ecosystem CLI", add_completion=True, pretty_exceptions_enable=False
)


# Dynamiskt importera och lägg till alla Typer-appar från commands-mappen
commands_path = pathlib.Path(__file__).parent / "commands"
for module_info in pkgutil.iter_modules([str(commands_path)]):
    if module_info.name.startswith("_"):
        continue
    module = importlib.import_module(f"acex_cli.commands.{module_info.name}")
    if hasattr(module, "app"):
        app.add_typer(module.app, name=module_info.name.replace("_", "-"))


@app.callback(invoke_without_command=True)
def main(ctx: typer.Context):
    ctx.obj = cli_context
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit()


@app.command()
def version():
    """Show version information."""
    from acex_cli import __version__

    console.print(f"ACE-X CLI version: {__version__}")


if __name__ == "__main__":
    app()
