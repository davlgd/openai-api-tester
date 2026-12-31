# Publish a release

A release is complete when GitHub and PyPI serve the same tested wheel and source archive and the installed command passes a check outside the checkout. Publish one version at a time. Stop if a check fails.

These are manual steps for maintainers. Use a fresh POSIX shell with Python 3.12 or later, `uv`, `git` and `shasum`. Keep the package shell open to preserve its variables. Start with `UV_PUBLISH_TOKEN` unset. To continue after an interruption or to publish a release already on GitHub, [resume with the tested files](#resume-an-existing-release).

At any stop, clear any exported upload token with `unset UV_PUBLISH_TOKEN`. If the README on `main` recommends an unavailable or broken installation, [correct those instructions](#keep-installation-instructions-usable) immediately.

## Prepare the release

- [ ] Update `pyproject.toml`, `uv.lock`, the changelog and the expected analyzer version in [the package tests](../tests/packages.py). The analyzer reads its version from the installed package metadata.
- [ ] Update the name and target in the [qualification manifest](../examples/qualification/manifest.json). Recompute the [collection digest](qualification.md), update `NAME` and `DIGEST` in [the runner](../tests/qualification.py) and record the new results in the qualification guide.
- [ ] Check version references in the [roadmap](../ROADMAP.md), [format guide](formats.md) and installation examples. Review the README links and commands before building because its contents become the project description on PyPI.
- [ ] Run the [development checks](../README.md#development) and review the change locally. Resolve the pull request feedback, group the changes into logical commits and confirm that the merged tree matches the reviewed tree.

## Record the merged commit

Start the package shell at the root of a fresh clone checked out at the merged commit. Ignored files can end up in the package. Continue only if this command succeeds and prints nothing.

```sh
git status --short --ignored
```

Record the full commit ID and confirm the version. Check that the [changelog](../CHANGELOG.md) uses the planned UTC date of the GitHub release. Keep that publication date when adding existing releases to PyPI later.

```sh
git rev-parse HEAD &&
  version=$(uv version --short) &&
  printf 'Release v%s\n' "${version:?Missing release version}"
```

## Build and test the files

Set `release_root` to the absolute path of an existing, persistent directory outside the checkout. Use a location that survives a restart. Keep the tested files and the independent test record until both publication checks pass.

```sh
test -d "${release_root:?Choose a persistent directory for the release files}" &&
  release_dir=$(mktemp -d "$release_root/openai-api-tester-${version:?Missing version}.XXXXXX") &&
  printf 'Package directory %s\n' "$release_dir" &&
  wheel="openai_api_tester-${version}-py3-none-any.whl" &&
  source="openai_api_tester-${version}.tar.gz" &&
  uv build --out-dir "$release_dir" &&
  uv run --locked python tests/packages.py "$release_dir"
```

The [package tests](../tests/packages.py) install each file in its own environment. After they pass, write the checksums in the release directory.

```sh
cd "${release_dir:?Missing package directory}" &&
  shasum -a 256 "$wheel" "$source" > SHA256SUMS &&
  shasum -a 256 -c SHA256SUMS
```

- [ ] Before creating the tag, save a test record outside the package directory and the release page. Include the version, commit ID, package test result, package directory and both filenames with their SHA-256 digests. Keep this independent record for retries.

## Check the index before tagging

Run a publication preview from the package directory. It checks metadata and looks for existing files without uploading anything. It cannot confirm upload permission or detect deleted files. Check the project's publication history for previously used filenames, which PyPI reserves even after deletion.

```sh
uv publish --no-config --dry-run --publish-url https://upload.pypi.org/legacy/ \
  --check-url https://pypi.org/simple "$wheel" "$source"
```

- [ ] If the metadata is invalid or the version is already in use, stop before creating the tag. [Correct any unusable installation instructions](#keep-installation-instructions-usable) on `main` and investigate the existing files. If GitHub already has this release, [resume it](#resume-an-existing-release).
- [ ] For any change to the release source, repeat the review and [record the new merged commit](#record-the-merged-commit) in a fresh clone. Read the version again, use a new package directory and replace the test record.

## Publish on GitHub

Leave the package shell in the package directory. Open a second terminal in the checkout for all Git commands, including tree comparisons and tag checks.

- [ ] Confirm that the Linux, macOS and Windows package jobs passed for the reviewed source. If commits were regrouped, compare the tested and merged Git tree IDs. Use those results only when the trees match.
- [ ] Before tagging, recheck the date with `date -u +%F`. If the UTC publication date has changed, stop and correct the changelog. The source archive includes that file. Repeat the review and [restart from the new merged commit](#record-the-merged-commit) with a new package directory and test record.
- [ ] Create the `v<version>` tag at the recorded commit and verify its target. Open the existing draft or create one for that tag. In the release notes, link each successful job and give its operating system version, architecture and Python version.
- [ ] Attach the wheel, source archive and `SHA256SUMS`. Check the draft downloads against the tested files and [investigate any mismatch](#handle-a-github-asset-mismatch). Publish the draft for the verified tag.

### Verify the public release

- [ ] Confirm the release is public and the tag points to the recorded commit. Compare the actual UTC publication date with the changelog on `main`. If they differ, give the publication date in the release notes and correct the changelog on `main`. Keep the tag and the tested files unchanged.
- [ ] Download all three public assets without signing in. Use an empty directory and compare the files with the verified originals or the independent test record. [Investigate any mismatch](#handle-a-github-asset-mismatch) before continuing. Return to the package shell for the next step.

Continue with [publication on PyPI](#publish-on-pypi).

## Resume an existing release

Find the independent test record and check which files remain available.

- **No tag, public release or PyPI file exists for this version.** If the record is missing or any file is lost, incomplete or damaged, set the old directory, record and any unfinished draft aside. [Restart from the merged commit](#record-the-merged-commit), build and test in a new directory and save a new record. Use only the newly tested files for that draft.
- **A tag or publication exists.** Retrieve the independent record from its separate storage. Recover the original files from the recorded directory or GitHub. A fresh build cannot establish which bytes passed the original tests. If the record or a verified original cannot be recovered, stop publication of this version. Keep any existing tag, explain the interruption in any existing release notes and [prepare a new version](#prepare-the-release).

Check any existing tag against the recorded commit from a terminal in the checkout. If the tag differs or a public release has lost its tag, stop and investigate. In the package shell, set `version` to the recorded version without a leading `v` and use the directory below.

| Current state | Files to verify | Next step after verification |
| --- | --- | --- |
| No tag or publication yet, including an untagged draft | Tested originals | [Check the index](#check-the-index-before-tagging) before tagging and publishing on GitHub |
| Tag exists, no release or draft | Tested originals | [Create and publish the draft](#publish-on-github) for the existing verified tag |
| Tag and draft exist | Tested originals | Check the release notes, attach missing files and verify all three downloads. [Resolve any mismatch](#handle-a-github-asset-mismatch), publish the draft for that tag and [verify the public release](#verify-the-public-release) |
| Public release with missing assets | Tested originals | Compare existing assets, [investigate any mismatch](#handle-a-github-asset-mismatch), attach missing files and [verify the public release](#verify-the-public-release) |
| Public release with all assets | All three downloads in an empty directory | [Verify the public release](#verify-the-public-release) |

Use the recorded package directory for tested originals. When downloading files, use the wheel, `openai_api_tester-<version>.tar.gz` and `SHA256SUMS` attached to the [selected release](https://github.com/davlgd/openai-api-tester/releases). Skip the automatically generated repository archives. Run these checks in the directory containing the files.

```sh
wheel="openai_api_tester-${version:?Set the recorded version first}-py3-none-any.whl" &&
  source="openai_api_tester-${version}.tar.gz" &&
  shasum -a 256 "$wheel" "$source" &&
  shasum -a 256 -c SHA256SUMS
```

Require an `OK` line for each of those two filenames. Compare both digests with the independent record before proceeding. If a check fails or a file is missing, stop using that set of files and follow the [recovery rule for the current state](#resume-an-existing-release). A restart under the same version is possible only before any tag or publication exists.

### Handle a GitHub asset mismatch

Pause publication and download the assets again into an empty directory. Compare them with the independent record and the verified originals. If the discrepancy persists, determine which files are affected.

- For an unpublished draft, replace the incorrect asset with the verified original and check all three downloads again before publishing.
- For a public release, keep the tag and preserve the evidence. Warn users in the release notes, [correct affected instructions](#keep-installation-instructions-usable) and [prepare a new version](#prepare-the-release). Do not overwrite a file users may already have downloaded. If PyPI also serves a broken package, [withdraw it](#if-verification-fails).

## Publish on PyPI

Continue only after [verifying the public GitHub release](#verify-the-public-release), including on a retry. A draft is insufficient. Repeat the preview before uploading. Check both filenames and the destination.

```sh
uv publish --no-config --dry-run --publish-url https://upload.pypi.org/legacy/ \
  --check-url https://pypi.org/simple "$wheel" "$source"
```

If a file already exists, compare its SHA-256 digest on PyPI with `SHA256SUMS`. Stop on any mismatch. If both files already match, proceed to verification. If a file is missing, publish the verified pair. A retry can skip an identical file already on the index.

Supply a project-scoped upload token privately through `UV_PUBLISH_TOKEN` only for the upload process below. Keep it out of command history, repository files, logs and release notes. If you exported the token in the shell, run `unset UV_PUBLISH_TOKEN` immediately after the command, including on failure.

```sh
uv publish --no-config --publish-url https://upload.pypi.org/legacy/ \
  --check-url https://pypi.org/simple "$wheel" "$source"
```

## Verify the published version

- [ ] Clear `UV_PUBLISH_TOKEN` from the shell before installing or running the package.
- [ ] Open the version on [PyPI](https://pypi.org/project/openai-api-tester/#history). Check both filenames, the Python requirement and each SHA-256 digest against the GitHub release. Allow time for the index to update.
- [ ] Install the exact version outside the checkout. Use an environment where you can test newly published files directly from PyPI. The subshell clears alternate package sources and the release date cutoff for this check only.

```sh
check_dir=$(mktemp -d) &&
  cd "$check_dir" &&
  uv venv --no-config --python 3.12 &&
  (
    unset UV_INDEX UV_INDEX_URL UV_EXTRA_INDEX_URL UV_FIND_LINKS UV_NO_INDEX UV_CONFIG_FILE UV_EXCLUDE_NEWER &&
    uv pip install --no-config --no-cache --python .venv/bin/python \
      --default-index https://pypi.org/simple "openai-api-tester==${version:?Missing version}"
  ) &&
  .venv/bin/python -I -c 'from importlib.metadata import version; print(version("openai-api-tester"))'
```

- [ ] Confirm that the installed version matches `$version`. For **0.3.0 and later**, compare the launcher's output with the expected version before running the offline control. For older web-only builds, skip this block because the launcher starts a server.

```sh
reported_version=$(.venv/bin/openai-api-tester --version) &&
  printf 'Launcher version %s\n' "$reported_version" &&
  test "$reported_version" = "${version:?Missing expected version}" &&
  .venv/bin/openai-api-tester sample control > control.sse &&
  .venv/bin/openai-api-tester inspect control.sse --at client-input
```

- [ ] For the control, expect a `pass` verdict and exit code 0. Add both publication links and the verification results to the test record.

## If verification fails

First run `unset UV_PUBLISH_TOKEN`. Supply the token again only for an upload retry. Compare the public filenames and digests with the test record. If the project page shows the files but the installer cannot find them yet, let the index update and repeat the clean installation. For a partial upload, [resume with the tested files](#resume-an-existing-release).

If PyPI refuses the upload and users cannot install the release, [correct the installation examples](#keep-installation-instructions-usable) immediately. If PyPI denies upload permission, correct the credentials and resume with the same files. If a filename is permanently reserved and the matching file is unavailable, keep the tag, explain the missing or incomplete PyPI release in the GitHub release notes and prepare a new version.

If a complete or partial release on PyPI is broken, [yank the release](https://docs.pypi.org/project-management/yanking/) and include a reason. New unpinned installations will skip it. Exact pins can still select it. Follow the steps below immediately.

### Keep installation instructions usable

Review the [installation examples](../README.md#installation) on `main` separately for each distribution channel.

| Installation method | If the recommended version is unavailable or broken |
| --- | --- |
| PyPI | Point the `uvx` and `pip` pins and the `uv tool install` minimum to a working release on PyPI that supports the examples. If only 0.2.1 or earlier is available, omit the CLI examples. Those launchers can start a server even with `--version`. |
| GitHub | Keep a working download link and wheel filename when only PyPI is affected. If the assets are missing or broken, link to a verified GitHub release and use its matching filename and checksums. |

Label the versions separately if they differ. Test each command and update the expected output. Remove any example without a working replacement. If release notes exist, identify the affected version and any verified alternative there. If no version works, warn users to wait for a fix.

For a withdrawn release, publish the fix under a new version number. PyPI [does not allow reusing a distribution filename](https://docs.pypi.org/publishing/troubleshooting/). After the retry or replacement passes [verification](#verify-the-published-version), update the examples and release notes to reflect the verified version.
