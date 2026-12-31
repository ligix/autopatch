import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_PATCH_REPO = "MorpheApp/morphe-patches"


@dataclass(frozen=True)
class App:
    id: str
    package: str
    patches: tuple[str, ...]  # Empty means Morphe defaults.
    url: str = ""
    github: str = ""
    google_play: str = ""
    arch: str = "arm64"
    asset: str = "*.apk"
    signer_sha256: str = ""
    patch_repo: str = DEFAULT_PATCH_REPO
    patch_tag: str = ""
    patch_asset: str = "*.mpp"


@dataclass(frozen=True)
class Config:
    apps: dict[str, App]
    desktop: str = "latest"
    patches: str = "latest"


def table(value, allowed, label):
    if not isinstance(value, dict):
        raise TypeError(f"Expected a table for {label}")
    if extra := value.keys() - set(allowed):
        raise ValueError(f"Unknown {label} settings {sorted(extra)}")
    return dict(value)


def validate_repo(value, label):
    if not isinstance(value, str) or not re.fullmatch(
        r"[a-zA-Z0-9][\w-]*/(?!\.{1,2}$)[\w.-]+", value, re.ASCII
    ):
        raise ValueError(f"{label} must be owner/repository")


def validate_tag(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][\w.-]*", value):
        raise ValueError(f"Invalid release tag for {label}")


def parse_app(slug, raw, *, default_repo=DEFAULT_PATCH_REPO):
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", slug):
        raise ValueError(
            f"Invalid app ID {slug!r}. Start with a lowercase letter and use up to "
            "48 lowercase letters, digits or hyphens."
        )
    data = table(
        raw,
        (
            "package",
            "patches",
            "patch_repo",
            "patch_tag",
            "patch_asset",
            "url",
            "github",
            "google_play",
            "arch",
            "asset",
            "signer_sha256",
        ),
        slug,
    )
    patches = data.pop("patches", "default")
    if patches == "default":
        patches = []
    elif (
        not isinstance(patches, list)
        or not patches
        or any(
            not isinstance(p, str) or not p.isprintable() or not p or p != p.strip()
            for p in patches
        )
        or len(set(patches)) != len(patches)
    ):
        raise ValueError(
            f'{slug} needs patches = "default" or a nonempty list of unique patch names'
        )

    for key, value in data.items():
        if not isinstance(value, str) or not value.strip() or not value.isprintable():
            raise ValueError(f"Expected a nonempty string for {slug}.{key}")
    if "patch_repo" in data:
        validate_repo(data["patch_repo"], f"{slug}.patch_repo")
    else:
        data["patch_repo"] = default_repo
    if "patch_tag" in data:
        validate_tag(data["patch_tag"], f"{slug}.patch_tag")
    if "patch_asset" in data and not data["patch_asset"].endswith(".mpp"):
        raise ValueError(f"{slug}.patch_asset must be a glob ending in .mpp")
    if not re.fullmatch(
        r"[a-zA-Z]\w*(?:\.[a-zA-Z]\w*)+", data.get("package", ""), re.ASCII
    ):
        raise ValueError(f"Missing or invalid Android package for {slug}")
    if len(data.keys() & {"url", "github", "google_play"}) != 1:
        raise ValueError(f"Choose one source for {slug} (google_play, github or url).")
    if "asset" in data and "github" not in data:
        raise ValueError(f"{slug}.asset requires github")
    if "arch" in data and "google_play" not in data:
        raise ValueError(f"{slug}.arch requires google_play")
    if "url" in data:
        url = urlsplit(data["url"])
        if url.scheme != "https" or not url.hostname or url.username is not None:
            raise ValueError(
                f"Set {slug}.url to a direct HTTPS download link without credentials."
            )
    elif "google_play" in data:
        if not re.fullmatch(r"latest|recommended|[0-9][\w.-]*", data["google_play"]):
            raise ValueError(
                f"{slug}.google_play needs latest, recommended or a version"
            )
        if data.get("arch", "arm64") not in ("arm64", "armv7", "x86", "x86_64"):
            raise ValueError(f"Unsupported Google Play architecture for {slug}")
    else:
        validate_repo(data["github"], f"{slug}.github")
    if "signer_sha256" in data:
        if not re.fullmatch(r"[0-9a-fA-F]{64}", data["signer_sha256"]):
            raise ValueError(f"{slug}.signer_sha256 must have 64 hexadecimal digits")
        data["signer_sha256"] = data["signer_sha256"].lower()
    return App(slug, patches=tuple(patches), **data)


def load(path: Path) -> Config:
    with path.open("rb") as file:
        root = table(tomllib.load(file), ("morphe", "apps"), "top-level")
    tools = table(
        root.get("morphe", {}), ("desktop", "patches", "patch_repo"), "morphe"
    )
    repo = tools.pop("patch_repo", DEFAULT_PATCH_REPO)
    validate_repo(repo, "morphe.patch_repo")
    for key, tag in tools.items():
        validate_tag(tag, f"morphe.{key}")
    apps = root.get("apps")
    if not isinstance(apps, dict) or not apps:
        raise ValueError("Configure at least one [apps.ID] table")
    return Config(
        {slug: parse_app(slug, data, default_repo=repo) for slug, data in apps.items()},
        **tools,
    )
