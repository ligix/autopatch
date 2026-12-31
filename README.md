# Autopatch

Patch and sign Android APKs with [Morphe](https://morphe.software/) on GitHub Actions, published as GitHub Releases with [Obtainium](https://obtainium.imranr.dev/) import links.

## Setup

1. Fork this repository and enable Actions. Make the repo public if you want Obtainium to download releases without authentication.

2. Generate a signing key locally with [setup_signing.py](setup_signing.py) (requires Python 3 and `openssl`):

   ```sh
   python3 setup_signing.py
   ```

   It prints `APK_KEYSTORE_BASE64=...` and `APK_KEYSTORE_PASSWORD=...` to stdout without saving them. Add both as Actions repository secrets (**Settings -> Secrets and variables -> Actions**) and back them up; Android rejects updates signed with a different key.

3. Copy [apps.example.toml](apps.example.toml) to `apps.toml`, edit it, and push to the default branch.

4. On Android, open your repo's Releases page and tap **Add to Obtainium** (or import `<id>.obtainium.json`). If the unpatched app is already installed, uninstall it first or include a renaming patch such as `Clone app`.

## Configuration

`apps.toml` takes one `[apps.<id>]` table per app. The optional `[morphe]` table sets the default `patch_repo` (`"MorpheApp/morphe-patches"`) and the `desktop` and `patches` release tags (both `"latest"`).

```toml
[apps.clock]
package = "org.fossify.clock"
github = "FossifyOrg/Clock"
asset = "clock-*-foss-release.apk"
patches = ["Clone app", "Disable Play Store updates"]
```

`<id>` sets the release filenames (`<id>.apk`, `<id>.obtainium.json`), so don't rename it once installed. Each app requires `package` and exactly one source (`google_play`, `github`, or `url`):

| Key | Value |
| --- | --- |
| `package` | Original Android package name. |
| `google_play` | `"latest"`, `"recommended"` (first stable version listed by Morphe), a version name, or a numeric version code. |
| `arch` | Google Play ABI: `"arm64"` (default), `"armv7"`, `"x86"`, or `"x86_64"`. |
| `github` | Public `owner/repo` to pull a standalone APK from its latest release. |
| `asset` | Glob for `github` releases (default `"*.apk"`, must match one asset). |
| `url` | Direct HTTPS URL to a standalone APK. `{version}` expands to Morphe's recommended version. |
| `patch_repo` | Public `owner/repo` hosting `.mpp` patch bundles (overrides `[morphe].patch_repo`). |
| `patch_tag` | Patch release tag or `"latest"` (overrides `[morphe].patches`). |
| `patch_asset` | Glob for `.mpp` release assets (default `"*.mpp"`, must match one asset). |
| `patches` | Omit or set to `"default"` for the bundle's defaults, or list exact patch names. |
| `signer_sha256` | Upstream signing cert SHA-256. If omitted, Autopatch pins the signer seen on the first release. |

Google Play uses [goopdl](https://github.com/Villoh/goopdl) and falls back to APKPure via [apkeep](https://github.com/EFForg/apkeep) if Play fails (except when requesting a bare numeric version code). Split APKs are merged; OBBs and asset packs aren't supported. `"recommended"` uses the architecture's version code on Play when available and the version name on APKPure.

Anonymous Play downloads often get blocked on GitHub Actions IPs. To fetch directly from Play, add Actions secrets `GOOPDL_ACCOUNT_EMAIL` + `GOOPDL_AAS_TOKEN` (see [goopdl auth](https://villoh.github.io/goopdl/docs/authentication/)) and/or `GOOPDL_PROXY` (`http://` or `socks5://`). Pin `signer_sha256` when relying on APKPure fallback.

## Workflow

Runs daily, on pushes to `apps.toml`, `autopatch/**`, or `.github/workflows/autopatch.yml`, and manually via **Actions -> Autopatch** (`app` for one app, `force` to rebuild unchanged apps, `catalog` to print compatible versions and exact patch names in the job log).

Each release contains only the apps that changed, and Obtainium tracks each app across releases. Do not edit generated release titles, asset names, or hidden `<!-- autopatch ... -->` comments.

## Development

```sh
python3 -m unittest
actionlint
```
