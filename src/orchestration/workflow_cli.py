"""Command line interface of the harvest-and-ingest workflow."""

import json
from collections.abc import Callable
from pathlib import Path

import click

from .config import TARGET_TYPES, Config, ConfigError, load_config
from .workflow import Workflow, WorkflowError

accept_failures_option = click.option(
    "--accept-failures",
    is_flag=True,
    help="Finish the run although some datasets failed; they are not retried by a later update "
    "unless they change.",
)
repositories_argument = click.argument("repositories", nargs=-1)


@click.group()
@click.option(
    "--config",
    "-c",
    "config_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=Path("data/config.yml"),
    envvar="DV_CONFIG",
    show_default=True,
    help="Configuration file (env: DV_CONFIG).",
)
@click.pass_context
def main(ctx: click.Context, config_path: Path) -> None:
    """Harvest Dataverse metadata and ingest it into MongoDB and Elasticsearch."""
    try:
        ctx.obj = load_config(config_path)
    except ConfigError as e:
        raise click.ClickException(str(e))


def run_for_repositories(config: Config, names: tuple[str, ...], action: Callable[[Workflow], None]) -> None:
    """Run ``action`` for the named repositories (default: all); continue after a failure."""
    unknown = [name for name in names if name not in config.repositories]
    if unknown:
        raise click.UsageError(f"unknown repositories {unknown}; configured: {list(config.repositories)}")
    failed = []
    for name in names or config.repositories:
        workflow = Workflow(config, config.repositories[name], log=click.echo)
        try:
            action(workflow)
        except WorkflowError as e:
            click.echo(f"[{name}] error: {e}", err=True)
            failed.append(name)
        except KeyboardInterrupt:
            click.echo(f"\n[{name}] interrupted; run the command again to resume", err=True)
            raise SystemExit(130)
    if failed:
        raise SystemExit(1)


@main.command()
@repositories_argument
@click.option("--force", is_flag=True, help="Harvest everything again for an already initialized repository.")
@accept_failures_option
@click.pass_obj
def init(config: Config, repositories: tuple[str, ...], force: bool, accept_failures: bool) -> None:
    """Harvest all datasets of REPOSITORIES (default: all) for the first time.

    An interrupted init is resumed by running it again.
    """
    run_for_repositories(config, repositories, lambda w: w.init(force, accept_failures))


@main.command()
@repositories_argument
@accept_failures_option
@click.pass_obj
def update(config: Config, repositories: tuple[str, ...], accept_failures: bool) -> None:
    """Harvest the datasets changed since the previous run of REPOSITORIES (default: all).

    An interrupted update is resumed by running it again.
    """
    run_for_repositories(config, repositories, lambda w: w.update(accept_failures=accept_failures))


@main.command()
@repositories_argument
@click.option("--target", "-t", "targets", multiple=True, type=click.Choice(TARGET_TYPES), help="Only this target.")
@accept_failures_option
@click.pass_obj
def ingest(config: Config, repositories: tuple[str, ...], targets: tuple[str, ...], accept_failures: bool) -> None:
    """Ingest all harvested metadata again into the targets, for example a new one."""
    run_for_repositories(config, repositories, lambda w: w.ingest(list(targets) or None, accept_failures))


@main.command()
@repositories_argument
@click.pass_obj
def status(config: Config, repositories: tuple[str, ...]) -> None:
    """Show the state of REPOSITORIES (default: all)."""
    run_for_repositories(config, repositories, lambda w: click.echo(json.dumps(w.status(), indent=2)))
