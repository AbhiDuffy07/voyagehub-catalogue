"""Command line: `python -m catalogue <command>`.

Commands: version, check, and the jobs as they are built (discover in B2, fetch-listings in B3,
enrich-wikidata, wikipedia-summary and derive-timezone in B4, photo-candidates in B5, photo-select
in B6, draft-blocks in B8, auto-check in B10, price-bands in B11, readiness in B12, publish-static
and deploy in B13, nearby in B18; the rest arrive one by one in later sessions).
A PipelineError ends the command with a one-line message and exit code 1, never a traceback.
"""

import argparse
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg

from catalogue import __version__
from catalogue.blocks.check_run import run_auto_check
from catalogue.blocks.inputs import SLUGS_PATH
from catalogue.blocks.run import run_draft_blocks
from catalogue.db import connect, tls_in_use
from catalogue.discover.dump import dump_filename, fetch_dump
from catalogue.discover.overrides import load_country_iso_overrides
from catalogue.discover.propose import run_propose_slugs
from catalogue.discover.report import write_research
from catalogue.discover.run import run_discover
from catalogue.enrich.run import run_enrich_wikidata
from catalogue.enrich.summary_run import run_wikipedia_summary
from catalogue.enrich.timezones import run_derive_timezone
from catalogue.errors import PipelineError
from catalogue.http import PoliteClient
from catalogue.listings.run import run_fetch_listings
from catalogue.nearby.run import run_nearby
from catalogue.photos.run import run_photo_candidates
from catalogue.photos.select_run import run_photo_select
from catalogue.prices.run import run_price_bands
from catalogue.publish.deploy import PROJECT_NAME_DEFAULT, deploy
from catalogue.publish.hero_sample import sample_heroes, write_sample
from catalogue.publish.run import run_publish_static
from catalogue.readiness.run import run_readiness
from catalogue.settings import Settings, SettingsError, load_settings

SITEINFO_URL = "https://en.wikivoyage.org/w/api.php"
SITEINFO_PARAMS = {"action": "query", "meta": "siteinfo", "format": "json"}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="catalogue", description="VoyageHub catalogue pipeline")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("version", help="print the version")
    check = commands.add_parser("check", help="check settings, and optionally the database/network")
    check.add_argument("--db", action="store_true", help="connect as catalogue_importer, check TLS")
    check.add_argument("--network", action="store_true", help="make one polite call to Wikivoyage")

    discover = commands.add_parser(
        "discover", help="find destinations in a Wikivoyage dump; writes local files, no database"
    )
    discover.add_argument("--dump-date", required=True, help="dump directory date, like 20261101")
    discover.add_argument("--country", help="only this ISO country code (for testing)")
    discover.add_argument(
        "--detail", action="append", default=[], metavar="CC", help="write a detail report for CC"
    )
    discover.add_argument(
        "--highlight-file", type=Path, help="destination titles to show in the detail reports"
    )
    discover.add_argument("--dumps-dir", type=Path, default=Path("dumps"))
    discover.add_argument(
        "--overrides-dir", type=Path, default=Path("overrides"), help="folder with country_iso.csv"
    )
    discover.add_argument("--out-dir", type=Path, default=Path("out/discover"))
    discover.add_argument(
        "--data-dir",
        type=Path,
        default=Path("data"),
        help="folder with the committed slug registry, slugs.json",
    )
    discover.add_argument(
        "--init-registry",
        action="store_true",
        help="allow a missing slug registry (a genuine first run only)",
    )

    propose = commands.add_parser(
        "propose-slugs",
        help="give a slug to every city article that has none and add it to data/slugs.json "
        "(offline; existing slugs never change; commit the result in a reviewed pull request)",
    )
    propose.add_argument("--dump-date", required=True, help="dump directory date, like 20261101")
    propose.add_argument(
        "--discover-dir", type=Path, default=Path("out/discover"), help="where discover wrote"
    )
    propose.add_argument(
        "--data-dir",
        type=Path,
        default=Path("data"),
        help="folder with the committed slug registry, slugs.json",
    )

    fetch = commands.add_parser(
        "fetch-listings",
        help="collect every listing and section text from the dump (offline, no settings needed)",
    )
    fetch.add_argument("--dump-date", required=True, help="dump directory date, like 20261101")
    fetch.add_argument("--country", help="only this ISO country code (for testing)")
    fetch.add_argument(
        "--detail", action="append", default=[], metavar="CC", help="write a detail report for CC"
    )
    fetch.add_argument(
        "--proving-file",
        type=Path,
        default=Path("config/proving_batch.txt"),
        help="city titles to show in proving-batch.md",
    )
    fetch.add_argument("--dumps-dir", type=Path, default=Path("dumps"))
    fetch.add_argument(
        "--discover-dir", type=Path, default=Path("out/discover"), help="where discover wrote"
    )
    fetch.add_argument("--out-dir", type=Path, default=Path("out/listings"))
    fetch.add_argument(
        "--data-dir",
        type=Path,
        default=Path("data"),
        help="folder with the committed slug registry, slugs.json",
    )

    enrich = commands.add_parser(
        "enrich-wikidata",
        help="add Wikidata facts to destinations and listings (network; writes local files only)",
    )
    enrich.add_argument("--dump-date", required=True, help="dump directory date, like 20261101")
    enrich.add_argument("--country", help="only this ISO country code (same as fetch-listings)")
    enrich.add_argument(
        "--detail", action="append", default=[], metavar="CC", help="write a detail report for CC"
    )
    enrich.add_argument(
        "--discover-dir", type=Path, default=Path("out/discover"), help="where discover wrote"
    )
    enrich.add_argument(
        "--listings-dir", type=Path, default=Path("out/listings"), help="where fetch-listings wrote"
    )
    enrich.add_argument("--out-dir", type=Path, default=Path("out/enrich"))

    summary = commands.add_parser(
        "wikipedia-summary",
        help="add short credited Wikipedia summaries (network; reads the enrich-wikidata output)",
    )
    summary.add_argument("--dump-date", required=True, help="dump directory date, like 20261101")
    summary.add_argument("--country", help="only this ISO country code (same as enrich-wikidata)")
    summary.add_argument(
        "--enrich-dir", type=Path, default=Path("out/enrich"), help="where enrich-wikidata wrote"
    )
    summary.add_argument("--out-dir", type=Path, default=Path("out/summaries"))

    photos = commands.add_parser(
        "photo-candidates",
        help="gather Commons photo candidates (network; reads the enrich-wikidata output)",
    )
    photos.add_argument("--dump-date", required=True, help="dump directory date, like 20261101")
    photos.add_argument("--country", help="only this ISO country code (same as enrich-wikidata)")
    photos.add_argument(
        "--enrich-dir", type=Path, default=Path("out/enrich"), help="where enrich-wikidata wrote"
    )
    photos.add_argument(
        "--listings-dir", type=Path, default=Path("out/listings"), help="where fetch-listings wrote"
    )
    photos.add_argument("--out-dir", type=Path, default=Path("out/photos"))

    selection = commands.add_parser(
        "photo-select",
        help="choose one main photo per subject from the photo-candidates output (offline)",
    )
    selection.add_argument("--dump-date", required=True, help="dump directory date, like 20261101")
    selection.add_argument(
        "--country", help="only this ISO country code (same as photo-candidates)"
    )
    selection.add_argument(
        "--photos-dir", type=Path, default=Path("out/photos"), help="where photo-candidates wrote"
    )
    selection.add_argument(
        "--enrich-dir", type=Path, default=Path("out/enrich"), help="where enrich-wikidata wrote"
    )
    selection.add_argument("--out-dir", type=Path, default=Path("out/photo_selection"))
    selection.add_argument(
        "--nearby-dir", type=Path, help="where nearby wrote (its candidates join the ranking)"
    )

    nearby = commands.add_parser(
        "nearby",
        help="more photographed places for short cities: Wikidata places (Commons geosearch is "
        "off in config/nearby.toml; network; reads a first photo-select pass)",
    )
    nearby.add_argument("--dump-date", required=True, help="dump directory date, like 20261101")
    nearby.add_argument("--country", help="only this ISO country code (same as photo-select)")
    for flag, default, help_text in (
        ("--discover-dir", "out/discover", "where discover wrote (the world folder)"),
        ("--listings-dir", "out/listings", "where fetch-listings wrote"),
        ("--enrich-dir", "out/enrich", "where enrich-wikidata wrote"),
        ("--photos-dir", "out/photos", "where photo-candidates wrote"),
        ("--selection-dir", "out/photo_selection_first", "where the first photo-select wrote"),
        ("--summaries-dir", "out/summaries", "where wikipedia-summary wrote"),
        ("--cache-dir", "out/cache", "where API replies are cached"),
    ):
        nearby.add_argument(flag, type=Path, default=Path(default), help=help_text)
    nearby.add_argument("--out-dir", type=Path, default=Path("out/nearby"))
    nearby.add_argument(
        "--started-at",
        type=int,
        help="when the job started, in epoch seconds (default now): the time budget counts from it",
    )

    blocks = commands.add_parser(
        "draft-blocks",
        help="build areas and draft day blocks from the see/do listings (offline, estimates)",
    )
    blocks.add_argument("--dump-date", required=True, help="dump directory date, like 20261101")
    blocks.add_argument("--country", help="only this ISO country code (same as photo-select)")
    blocks.add_argument(
        "--listings-dir", type=Path, default=Path("out/listings"), help="where fetch-listings wrote"
    )
    blocks.add_argument(
        "--enrich-dir", type=Path, default=Path("out/enrich"), help="where enrich-wikidata wrote"
    )
    blocks.add_argument(
        "--photos-dir",
        type=Path,
        default=Path("out/photo_selection"),
        help="where photo-select wrote",
    )
    blocks.add_argument(
        "--discover-dir",
        type=Path,
        default=Path("out/discover"),
        help="where discover wrote (the world folder: fetch-listings reads that one)",
    )
    blocks.add_argument(
        "--summaries-dir",
        type=Path,
        default=Path("out/summaries"),
        help="where wikipedia-summary wrote",
    )
    blocks.add_argument("--out-dir", type=Path, default=Path("out/blocks"))

    checks = commands.add_parser(
        "auto-check",
        help="give every draft day block a status, checked, flagged or rejected (offline)",
    )
    checks.add_argument("--dump-date", required=True, help="dump directory date, like 20261101")
    checks.add_argument("--country", help="only this ISO country code (same as draft-blocks)")
    checks.add_argument(
        "--blocks-dir", type=Path, default=Path("out/blocks"), help="where draft-blocks wrote"
    )
    checks.add_argument("--out-dir", type=Path, default=Path("out/block_checks"))

    prices = commands.add_parser(
        "price-bands",
        help="exact prices, per-city approximate price bands and cost estimates (offline)",
    )
    prices.add_argument("--dump-date", required=True, help="dump directory date, like 20261101")
    prices.add_argument("--country", help="only this ISO country code (same as draft-blocks)")
    prices.add_argument(
        "--listings-dir", type=Path, default=Path("out/listings"), help="where fetch-listings wrote"
    )
    prices.add_argument(
        "--blocks-dir", type=Path, default=Path("out/blocks"), help="where draft-blocks wrote"
    )
    prices.add_argument(
        "--checks-dir", type=Path, default=Path("out/block_checks"), help="where auto-check wrote"
    )
    prices.add_argument("--out-dir", type=Path, default=Path("out/prices"))

    readiness = commands.add_parser(
        "readiness",
        help="decide which cities are ready, plannable or browse only, and publish/unpublish "
        "(offline)",
    )
    readiness.add_argument("--dump-date", required=True, help="dump directory date, like 20261101")
    readiness.add_argument("--country", help="only this ISO country code (same as auto-check)")
    for flag, default, help_text in (
        ("--listings-dir", "out/listings", "where fetch-listings wrote"),
        ("--summaries-dir", "out/summaries", "where wikipedia-summary wrote"),
        ("--photos-dir", "out/photo_selection", "where photo-select wrote"),
        ("--blocks-dir", "out/blocks", "where draft-blocks wrote"),
        ("--checks-dir", "out/block_checks", "where auto-check wrote"),
        (
            "--timezones-dir",
            "out/timezones",
            "where derive-timezone wrote (the world run is used when there is no country run)",
        ),
        ("--discover-dir", "out/discover", "where discover wrote (the world folder)"),
    ):
        readiness.add_argument(flag, type=Path, default=Path(default), help=help_text)
    readiness.add_argument(
        "--slugs-path", type=Path, default=SLUGS_PATH, help="the slug registry (slugs.json)"
    )
    readiness.add_argument(
        "--previous",
        type=Path,
        help="the readiness folder of the previous run (carries the publication state)",
    )
    readiness.add_argument(
        "--nearby-dir", type=Path, help="where nearby wrote (the same folder photo-select read)"
    )
    readiness.add_argument("--out-dir", type=Path, default=Path("out/readiness"))

    publish = commands.add_parser(
        "publish-static",
        help="build the static JSON site for the published cities (offline)",
    )
    publish.add_argument("--dump-date", required=True, help="dump directory date, like 20261101")
    publish.add_argument("--country", help="only this ISO country code (same as readiness)")
    for flag, default, help_text in (
        ("--readiness-dir", "out/readiness", "where readiness wrote"),
        ("--listings-dir", "out/listings", "where fetch-listings wrote"),
        ("--summaries-dir", "out/summaries", "where wikipedia-summary wrote"),
        ("--photos-dir", "out/photo_selection", "where photo-select wrote"),
        ("--blocks-dir", "out/blocks", "where draft-blocks wrote"),
        ("--checks-dir", "out/block_checks", "where auto-check wrote"),
        (
            "--timezones-dir",
            "out/timezones",
            "where derive-timezone wrote (the world run is used when there is no country run)",
        ),
        ("--prices-dir", "out/prices", "where price-bands wrote"),
        (
            "--enrich-dir",
            "out/enrich",
            "where enrich-wikidata wrote (Wikidata classes and ids for place categories)",
        ),
    ):
        publish.add_argument(flag, type=Path, default=Path(default), help=help_text)
    publish.add_argument(
        "--nearby-dir", type=Path, help="where nearby wrote (the same folder readiness read)"
    )
    publish.add_argument("--out-dir", type=Path, default=Path("out/publish"))

    deploy_cmd = commands.add_parser(
        "deploy",
        help="upload a built site to Cloudflare Pages (pinned wrangler; run wrangler login first)",
    )
    deploy_cmd.add_argument("--site-dir", type=Path, required=True, help="the built site")
    deploy_cmd.add_argument("--project-name", default=PROJECT_NAME_DEFAULT)
    deploy_cmd.add_argument("--branch", help="Pages branch; a non-production branch is a preview")
    deploy_cmd.add_argument("--yes", action="store_true", help="confirm that the site is published")

    heroes = commands.add_parser(
        "sample-heroes",
        help="draw a seeded random sample of published city heroes (names and links) to review "
        "(offline, reads the built site)",
    )
    heroes.add_argument("--site-dir", type=Path, required=True, help="the built site")
    heroes.add_argument("--count", type=int, default=50, help="how many heroes (default 50)")
    heroes.add_argument("--seed", type=int, default=1, help="same seed, same sample")
    heroes.add_argument(
        "--out-file", type=Path, help="default: heroes_sample.md next to the site folder"
    )

    timezones = commands.add_parser(
        "derive-timezone",
        help="derive each destination's IANA time zone from its coordinates (offline)",
    )
    timezones.add_argument("--dump-date", required=True, help="dump directory date, like 20261101")
    timezones.add_argument("--country", help="only this ISO country code (same as enrich-wikidata)")
    timezones.add_argument(
        "--enrich-dir", type=Path, default=Path("out/enrich"), help="where enrich-wikidata wrote"
    )
    timezones.add_argument("--out-dir", type=Path, default=Path("out/timezones"))

    report = commands.add_parser(
        "report", help="write research files from the discover output (offline, no settings needed)"
    )
    report.add_argument("--dump-date", required=True, help="dump directory date, like 20261101")
    report.add_argument("--detail", action="append", default=[], metavar="CC")
    report.add_argument(
        "--category-total",
        action="append",
        default=[],
        metavar="STATUS=N",
        help="Wikivoyage category total to compare with, like usable=11233",
    )
    report.add_argument("--out-dir", type=Path, default=Path("out/discover"))
    return parser


def parse_category_totals(items: Sequence[str]) -> dict[str, int]:
    """Read STATUS=N pairs. Only usable, guide and star have a Wikivoyage category total."""
    totals: dict[str, int] = {}
    for item in items:
        status, _, number = item.partition("=")
        if status not in ("usable", "guide", "star") or not number.isdigit():
            raise PipelineError("category total must look like usable=11233 (usable, guide, star)")
        totals[status] = int(number)
    return totals


def _report(args: argparse.Namespace) -> None:
    folder = write_research(
        args.out_dir / args.dump_date,
        detail_countries=args.detail,
        category_totals=parse_category_totals(args.category_total) or None,
    )
    print(f"research files: {folder}")
    for path in sorted(folder.iterdir()):
        print(f"  {path.name}")


def read_highlights(path: Path) -> list[str]:
    """Titles one per line; blank lines and # comments are skipped."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        raise PipelineError("cannot read the highlight file") from None
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


def _discover(
    args: argparse.Namespace,
    environ: Mapping[str, str] | None,
    env_file: Path | str | None,
    client_factory: Callable[[Settings], PoliteClient],
) -> None:
    registry_path = args.data_dir / "slugs.json"
    if not registry_path.is_file() and not args.init_registry:
        # A missing registry would silently restart slug assignment and could hand out slugs that
        # differ from the published ones. In a checkout it is almost always a wrong folder.
        raise PipelineError(
            f"the slug registry {registry_path} does not exist; run from the repository folder "
            "or fix --data-dir (add --init-registry only for a genuine first run)"
        )
    settings = load_settings(environ, env_file)
    highlights = read_highlights(args.highlight_file) if args.highlight_file else []
    overrides = load_country_iso_overrides(args.overrides_dir / "country_iso.csv")
    client = client_factory(settings)
    try:
        dump = fetch_dump(client, args.dump_date, args.dumps_dir)
        result = run_discover(
            client,
            dump_path=dump,
            dump_date=args.dump_date,
            out_dir=args.out_dir,
            registry_path=registry_path,
            today=datetime.now(UTC).date(),
            country_iso=args.country,
            detail_countries=args.detail,
            highlight_titles=highlights,
            country_iso_overrides=overrides,
        )
    finally:
        client.close()
    print(f"dump {args.dump_date}: checksum verified")
    print(result.summary(top=10))
    print(f"files: {result.output_dir}")


def _propose_slugs(args: argparse.Namespace) -> None:
    result = run_propose_slugs(
        articles_path=args.discover_dir / args.dump_date / "articles.jsonl",
        registry_path=args.data_dir / "slugs.json",
    )
    print(result.summary())
    print(f"files: {result.report_path}")


def _fetch_listings(args: argparse.Namespace) -> None:
    registry_path = args.data_dir / "slugs.json"
    if not registry_path.is_file():
        raise PipelineError(
            f"the slug registry {registry_path} does not exist; run from the repository folder "
            "or fix --data-dir"
        )
    proving = read_highlights(args.proving_file)
    result = run_fetch_listings(
        dump_path=args.dumps_dir / args.dump_date / dump_filename(args.dump_date),
        dump_date=args.dump_date,
        discover_folder=args.discover_dir / args.dump_date,
        out_dir=args.out_dir,
        registry_path=registry_path,
        today=datetime.now(UTC).date(),
        country_iso=args.country,
        detail_countries=args.detail,
        proving_titles=proving,
    )
    print(f"dump {args.dump_date}: matches the discover run")
    print(result.summary())
    print(f"files: {result.output_dir}")


def _enrich_wikidata(
    args: argparse.Namespace,
    environ: Mapping[str, str] | None,
    env_file: Path | str | None,
    client_factory: Callable[[Settings], PoliteClient],
) -> None:
    settings = load_settings(environ, env_file)
    # `discover` always writes the world folder; `fetch-listings --country` adds the suffix.
    listings_folder = f"{args.dump_date}-{args.country.upper()}" if args.country else args.dump_date
    client = client_factory(settings)
    try:
        result = run_enrich_wikidata(
            client,
            discover_folder=args.discover_dir / args.dump_date,
            listings_folder=args.listings_dir / listings_folder,
            out_dir=args.out_dir,
            dump_date=args.dump_date,
            today=datetime.now(UTC).date(),
            country_iso=args.country,
            detail_countries=args.detail,
        )
    finally:
        client.close()
    print(result.summary())
    print(f"files: {result.output_dir}")


def _wikipedia_summary(
    args: argparse.Namespace,
    environ: Mapping[str, str] | None,
    env_file: Path | str | None,
    client_factory: Callable[[Settings], PoliteClient],
) -> None:
    settings = load_settings(environ, env_file)
    folder = f"{args.dump_date}-{args.country.upper()}" if args.country else args.dump_date
    client = client_factory(settings)
    try:
        result = run_wikipedia_summary(
            client,
            enrich_folder=args.enrich_dir / folder,
            out_dir=args.out_dir,
            dump_date=args.dump_date,
            today=datetime.now(UTC).date(),
            country_iso=args.country,
        )
    finally:
        client.close()
    print(result.summary())
    print(f"files: {result.output_dir}")


def _photo_candidates(
    args: argparse.Namespace,
    environ: Mapping[str, str] | None,
    env_file: Path | str | None,
    client_factory: Callable[[Settings], PoliteClient],
) -> None:
    settings = load_settings(environ, env_file)
    folder = f"{args.dump_date}-{args.country.upper()}" if args.country else args.dump_date
    client = client_factory(settings)
    try:
        result = run_photo_candidates(
            client,
            enrich_folder=args.enrich_dir / folder,
            listings_folder=args.listings_dir / folder,
            out_dir=args.out_dir,
            dump_date=args.dump_date,
            today=datetime.now(UTC).date(),
            country_iso=args.country,
        )
    finally:
        client.close()
    print(result.summary())
    print(f"files: {result.output_dir}")


def _nearby_folder(args: argparse.Namespace, folder: str) -> Path | None:
    return args.nearby_dir / folder if args.nearby_dir else None


def _photo_select(args: argparse.Namespace) -> None:
    folder = f"{args.dump_date}-{args.country.upper()}" if args.country else args.dump_date
    result = run_photo_select(
        photos_folder=args.photos_dir / folder,
        enrich_folder=args.enrich_dir / folder,
        out_dir=args.out_dir,
        dump_date=args.dump_date,
        today=datetime.now(UTC).date(),
        country_iso=args.country,
        nearby_folder=_nearby_folder(args, folder),
    )
    print(result.summary())
    print(f"files: {result.output_dir}")


def _nearby(
    args: argparse.Namespace,
    environ: Mapping[str, str] | None,
    env_file: Path | str | None,
    client_factory: Callable[[Settings], PoliteClient],
) -> None:
    settings = load_settings(environ, env_file)
    folder = f"{args.dump_date}-{args.country.upper()}" if args.country else args.dump_date
    client = client_factory(settings)
    try:
        result = run_nearby(
            client,
            discover_folder=args.discover_dir / args.dump_date,
            listings_folder=args.listings_dir / folder,
            enrich_folder=args.enrich_dir / folder,
            photos_folder=args.photos_dir / folder,
            selection_folder=args.selection_dir / folder,
            summaries_folder=args.summaries_dir / folder,
            out_dir=args.out_dir,
            cache_dir=args.cache_dir,
            dump_date=args.dump_date,
            today=datetime.now(UTC).date(),
            country_iso=args.country,
            started_at=args.started_at,
        )
    finally:
        client.close()
    print(result.summary())
    print(f"files: {result.output_dir}")


def _draft_blocks(args: argparse.Namespace) -> None:
    folder = f"{args.dump_date}-{args.country.upper()}" if args.country else args.dump_date
    result = run_draft_blocks(
        listings_folder=args.listings_dir / folder,
        enrich_folder=args.enrich_dir / folder,
        photos_folder=args.photos_dir / folder,
        discover_folder=args.discover_dir / args.dump_date,
        summaries_folder=args.summaries_dir / folder,
        out_dir=args.out_dir,
        dump_date=args.dump_date,
        today=datetime.now(UTC).date(),
        country_iso=args.country,
    )
    print(result.summary())
    print(f"files: {result.output_dir}")


def _auto_check(args: argparse.Namespace) -> None:
    folder = f"{args.dump_date}-{args.country.upper()}" if args.country else args.dump_date
    result = run_auto_check(
        blocks_folder=args.blocks_dir / folder,
        out_dir=args.out_dir,
        dump_date=args.dump_date,
        today=datetime.now(UTC).date(),
        country_iso=args.country,
    )
    print(result.summary())
    print(f"files: {result.output_dir}")


def _price_bands(args: argparse.Namespace) -> None:
    folder = f"{args.dump_date}-{args.country.upper()}" if args.country else args.dump_date
    result = run_price_bands(
        listings_folder=args.listings_dir / folder,
        blocks_folder=args.blocks_dir / folder,
        checks_folder=args.checks_dir / folder,
        out_dir=args.out_dir,
        dump_date=args.dump_date,
        today=datetime.now(UTC).date(),
        country_iso=args.country,
    )
    print(result.summary())
    print(f"files: {result.output_dir}")


def _readiness(args: argparse.Namespace) -> None:
    folder = f"{args.dump_date}-{args.country.upper()}" if args.country else args.dump_date
    # A country run may use the world time zones: derive-timezone has been run for the world.
    zones = args.timezones_dir / folder
    if not (zones / "manifest.json").is_file():
        zones = args.timezones_dir / args.dump_date
    result = run_readiness(
        listings_folder=args.listings_dir / folder,
        summaries_folder=args.summaries_dir / folder,
        photos_folder=args.photos_dir / folder,
        blocks_folder=args.blocks_dir / folder,
        checks_folder=args.checks_dir / folder,
        timezones_folder=zones,
        discover_folder=args.discover_dir / args.dump_date,
        out_dir=args.out_dir,
        dump_date=args.dump_date,
        today=datetime.now(UTC).date(),
        country_iso=args.country,
        previous_folder=args.previous,
        slugs_path=args.slugs_path,
        nearby_folder=_nearby_folder(args, folder),
    )
    print(result.summary())
    print(f"files: {result.output_dir}")


def _publish_static(args: argparse.Namespace) -> None:
    folder = f"{args.dump_date}-{args.country.upper()}" if args.country else args.dump_date
    zones = args.timezones_dir / folder
    if not (zones / "manifest.json").is_file():
        zones = args.timezones_dir / args.dump_date
    enrich = args.enrich_dir / folder
    if not (enrich / "manifest.json").is_file():
        # Not silent: without Wikidata facts a place is categorised by its name only and has no
        # Wikidata id, which is a weaker site than a full run produces.
        print(
            "no Wikidata facts found (run enrich-wikidata, or pass --enrich-dir): categories use "
            "names only and no Wikidata ids are published"
        )
        enrich_folder = None
    else:
        enrich_folder = enrich
    result = run_publish_static(
        readiness_folder=args.readiness_dir / folder,
        listings_folder=args.listings_dir / folder,
        summaries_folder=args.summaries_dir / folder,
        photos_folder=args.photos_dir / folder,
        blocks_folder=args.blocks_dir / folder,
        checks_folder=args.checks_dir / folder,
        timezones_folder=zones,
        prices_folder=args.prices_dir / folder,
        out_dir=args.out_dir,
        dump_date=args.dump_date,
        today=datetime.now(UTC).date(),
        country_iso=args.country,
        nearby_folder=_nearby_folder(args, folder),
        enrich_folder=enrich_folder,
    )
    print(result.summary())
    print(f"site: {result.site_dir}")


def _sample_heroes(args: argparse.Namespace) -> None:
    if args.count < 1:
        raise PipelineError("--count must be at least 1")
    sample = sample_heroes(args.site_dir, args.count, args.seed)
    target = args.out_file or args.site_dir.parent / "heroes_sample.md"
    write_sample(sample, target, args.seed)
    print(f"heroes: {len(sample.picked)} of {sample.with_hero} (seed {args.seed})")
    print(f"file: {target}")


def _deploy(args: argparse.Namespace) -> None:
    deploy(args.site_dir, project=args.project_name, branch=args.branch, confirmed=args.yes)


def _derive_timezone(args: argparse.Namespace) -> None:
    folder = f"{args.dump_date}-{args.country.upper()}" if args.country else args.dump_date
    result = run_derive_timezone(
        enrich_folder=args.enrich_dir / folder,
        out_dir=args.out_dir,
        dump_date=args.dump_date,
        today=datetime.now(UTC).date(),
        country_iso=args.country,
    )
    print(result.summary())
    print(f"files: {result.output_dir}")


def _wikivoyage_sitename(client: PoliteClient) -> str:
    response = client.get(SITEINFO_URL, params=SITEINFO_PARAMS)
    try:
        return str(response.json()["query"]["general"]["sitename"])
    except (KeyError, TypeError, ValueError):
        raise PipelineError("unexpected reply shape from Wikivoyage") from None


def _check(
    args: argparse.Namespace,
    environ: Mapping[str, str] | None,
    env_file: Path | str | None,
    db_driver: Callable[..., Any],
) -> None:
    settings = load_settings(environ, env_file)
    print("settings: ok")

    if args.db:
        if settings.database_url is None:
            raise SettingsError("CATALOGUE_DATABASE_URL is required for --db")
        connection = connect(settings.database_url, driver=db_driver)
        try:
            if not tls_in_use(connection):
                raise PipelineError("the database connection is not using TLS")
        finally:
            connection.close()
        print("database: ok (TLS on, logged in as catalogue_importer)")

    if args.network:
        client = PoliteClient(settings)
        try:
            print(f"network: ok ({_wikivoyage_sitename(client)})")
        finally:
            client.close()


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    env_file: Path | str | None = ".env",
    db_driver: Callable[..., Any] = psycopg.connect,
    client_factory: Callable[[Settings], PoliteClient] = PoliteClient,
) -> int:
    args = _parser().parse_args(argv)
    if args.command == "version":
        print(__version__)
        return 0
    try:
        if args.command == "discover":
            _discover(args, environ, env_file, client_factory)
        elif args.command == "propose-slugs":
            _propose_slugs(args)
        elif args.command == "report":
            _report(args)
        elif args.command == "fetch-listings":
            _fetch_listings(args)
        elif args.command == "derive-timezone":
            _derive_timezone(args)
        elif args.command == "enrich-wikidata":
            _enrich_wikidata(args, environ, env_file, client_factory)
        elif args.command == "wikipedia-summary":
            _wikipedia_summary(args, environ, env_file, client_factory)
        elif args.command == "photo-select":
            _photo_select(args)
        elif args.command == "draft-blocks":
            _draft_blocks(args)
        elif args.command == "auto-check":
            _auto_check(args)
        elif args.command == "price-bands":
            _price_bands(args)
        elif args.command == "readiness":
            _readiness(args)
        elif args.command == "publish-static":
            _publish_static(args)
        elif args.command == "sample-heroes":
            _sample_heroes(args)
        elif args.command == "deploy":
            _deploy(args)
        elif args.command == "photo-candidates":
            _photo_candidates(args, environ, env_file, client_factory)
        elif args.command == "nearby":
            _nearby(args, environ, env_file, client_factory)
        else:
            _check(args, environ, env_file, db_driver)
    except PipelineError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0
