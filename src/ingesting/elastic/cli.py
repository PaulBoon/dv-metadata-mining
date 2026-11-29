"""Command line interface."""

from pathlib import Path

import click
from elasticsearch import Elasticsearch
from elasticsearch import exceptions as es_exceptions

from .dataverse import DEFAULT_NESTED_LIMIT
from .ingest import ingest_directory


@click.group()
def main() -> None:
    """Dataverse metadata mining tools."""


@main.command()
@click.argument(
    "directory",
    type=click.Path(exists=True, file_okay=False, dir_okay=True, path_type=Path),
)
@click.option("--index", "-i", required=True, help="Target Elasticsearch index.")
@click.option(
    "--url",
    envvar="ELASTICSEARCH_URL",
    default="http://localhost:9200",
    show_default=True,
    help="Elasticsearch URL (env: ELASTICSEARCH_URL).",
)
@click.option(
    "--api-key",
    envvar="ELASTICSEARCH_API_KEY",
    default=None,
    help="Elasticsearch API key (env: ELASTICSEARCH_API_KEY).",
)
@click.option("--recursive", "-r", is_flag=True, help="Also search subdirectories.")
@click.option(
    "--batch-size",
    type=click.IntRange(min=1),
    default=500,
    show_default=True,
    help="Documents per bulk request.",
)
@click.option(
    "--normalize/--raw",
    default=True,
    show_default=True,
    help="Flatten Dataverse metadata and use the Dataverse index mapping.",
)
@click.option(
    "--recreate",
    is_flag=True,
    help="Delete and recreate the index first (applies the Dataverse mapping).",
)
@click.option(
    "--max-nested-objects",
    type=click.IntRange(min=1),
    default=DEFAULT_NESTED_LIMIT,
    show_default=True,
    help="Index limit for nested objects (files) per dataset.",
)
def ingest(
    directory: Path,
    index: str,
    url: str,
    api_key: str | None,
    recursive: bool,
    batch_size: int,
    normalize: bool,
    recreate: bool,
    max_nested_objects: int,
) -> None:
    """Ingest all JSON files in DIRECTORY into an Elasticsearch index."""
    client = Elasticsearch(url, api_key=api_key)
    try:
        result = ingest_directory(
            client,
            directory,
            index,
            recursive,
            batch_size,
            normalize,
            recreate,
            max_nested_objects,
        )
    except es_exceptions.ConnectionError as e:
        raise click.ClickException(f"Cannot connect to Elasticsearch at {url}: {e}")
    except es_exceptions.ApiError as e:
        raise click.ClickException(f"Elasticsearch error: {e}")
    finally:
        client.close()

    for warning in result.warnings:
        click.echo(f"warning: {warning}", err=True)
    for error in result.errors:
        click.echo(f"error: {error}", err=True)
    click.echo(
        f"Files found: {result.files_found}, failed: {result.files_failed}. "
        f"Documents indexed: {result.documents_indexed}, "
        f"failed: {result.documents_failed}."
    )
    if result.files_failed or result.documents_failed:
        raise SystemExit(1)
