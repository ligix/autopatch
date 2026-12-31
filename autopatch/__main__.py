import argparse
import json
import os
from pathlib import Path

from . import android, build, config, github, release


def main():
    parser = argparse.ArgumentParser(
        description="Patch and release Android apps with Morphe"
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("apps.toml"),
        help="App settings (default: apps.toml)",
    )
    parser.add_argument(
        "--dist",
        type=Path,
        default=Path("dist"),
        help="Build directory (default: dist)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser(
        "list", help="Print configured app IDs as a JSON array"
    )
    listing.add_argument(
        "--only", default="", metavar="ID", help="Select one app by ID"
    )
    catalog = commands.add_parser(
        "catalog", help="Show compatible versions and patch names for an app"
    )
    patch = commands.add_parser(
        "build", help="Download, verify and patch an upstream APK"
    )
    patch.add_argument(
        "--check-releases",
        action="store_true",
        help="Skip apps unchanged since their last release",
    )
    patch.add_argument(
        "--force", action="store_true", help="Rebuild even if nothing has changed"
    )
    sign = commands.add_parser(
        "sign", help="Align and sign a build with the configured key"
    )
    commands.add_parser("publish", help="Publish the signed build from GitHub Actions")
    sign.add_argument("app", nargs="?", default="")
    for command in (catalog, patch):
        command.add_argument("app")
    args = parser.parse_args()
    try:
        cfg = config.load(args.config)
    except FileNotFoundError:
        if args.config == Path("apps.toml"):
            parser.error(
                "Copy apps.example.toml to apps.toml or specify a file with --config."
            )
        parser.error(f"Configuration file {args.config} does not exist.")
    except (TypeError, ValueError) as error:
        parser.error(f"{args.config}: {error}")
    if args.command == "publish":
        release.publish(os.environ["GITHUB_REPOSITORY"], cfg.apps, args.dist)
        return
    selected = args.only if args.command == "list" else args.app
    if selected and selected not in cfg.apps:
        parser.error(f"Unknown app ID {selected!r}")
    if args.command == "list":
        print(json.dumps([selected] if selected else list(cfg.apps)))
        return

    if args.command == "sign":
        android.sign(args.dist, [selected] if selected else cfg.apps)
        return
    app = cfg.apps[selected]
    directory = args.dist / selected
    if args.command == "catalog":
        build.catalog(cfg, app)
    elif args.command == "build":
        previous = (
            github.previous(os.environ["GITHUB_REPOSITORY"], selected)
            if args.check_releases
            else None
        )
        changed = build.build(cfg, app, directory, previous, args.force)
        if output := os.getenv("GITHUB_OUTPUT"):
            with open(output, "a") as stream:
                print(f"changed={str(changed).lower()}", file=stream)


if __name__ == "__main__":
    main()
