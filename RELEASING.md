# Releasing

A release is a `v*` tag on `main`. `.github/workflows/release.yml` builds
the five platform wheels and the sdist, tests and checks them, and
publishes them to PyPI with Trusted Publishing — no API token is stored
anywhere. The version lives in one place, `__version__` in
`src/vuka/__init__.py`; `pyproject.toml` reads it from there.

## One-time setup

Do these once, before the first release.

1. **PyPI: a pending trusted publisher for `vuka`.** Signed in to PyPI
   with the account that will own the project (2FA on), open
   <https://pypi.org/manage/account/publishing/> and add a pending
   publisher under "GitHub":

   | Field | Value |
   |---|---|
   | PyPI Project Name | `vuka` |
   | Owner | `vuka-lang` |
   | Repository name | `python` |
   | Workflow name | `release.yml` |
   | Environment name | `pypi` |

   A pending publisher doesn't reserve the name: the project is created,
   and the name taken, by the first successful upload.

2. **TestPyPI (optional, for a dry run): the same on TestPyPI.** TestPyPI
   is a separate site with separate accounts: at
   <https://test.pypi.org/manage/account/publishing/> add the same pending
   publisher with Environment name `testpypi`.

3. **GitHub: the two environments.** In vuka-lang/python, Settings →
   Environments, create `pypi` and (for step 2) `testpypi`. For `pypi`,
   add yourself (or a team) under "Required reviewers", so a tag waits for
   a click before anything is uploaded, and under "Deployment branches and
   tags" allow only tags matching `v*`.

4. **GitHub: protect release tags (recommended).** Settings → Rules →
   Rulesets, a tag ruleset for `v*` restricting who can create, update
   and delete them.

## Each release

1. **Check the pinned binaries.** The wheels bundle the engine and the
   compiler at the versions in `scripts/gopins/go.mod`. A release pins
   them at a vuka release, never `@main` (0.1.0: v2.27.0; 0.2.0: v2.28.0;
   0.2.1: compiler v2.28.1, engine v2.28.0 — the two may differ; 0.2.2:
   v2.28.2; 0.2.3: v2.28.3). Move the pins
   when the release needs newer ones (the docs' "Building the wheels from
   source", docs/guide/deploying.md), with `GO_RELEASE` in
   `src/vuka/_run.py` (the no-binaries message names it) and the
   `go install` lines of the README and the docs:

   ```console
   $ cd scripts/gopins
   $ go get -tool github.com/vuka-lang/web/v2/cmd/vuka-engine@v2.28.3
   $ go get -tool github.com/vuka-lang/vuka/cmd/vuka/v2@v2.28.3
   ```

   Let the wheels workflow pass on that pull request.

2. **Set the version and the changelog** in a pull request:
   - `__version__` in `src/vuka/__init__.py` (`0.1.0` for the first
     release).
   - `CHANGELOG.md`: move "Unreleased" under a heading for the version and
     update the compare links at the bottom.

   Merge it.

3. **Dry run on TestPyPI (optional).** Actions → release → Run workflow,
   on `main`, with "Publish the built files to TestPyPI" ticked. Then, in a
   fresh venv:

   ```console
   $ python -m venv /tmp/vuka-test && . /tmp/vuka-test/bin/activate
   $ pip install --index-url https://test.pypi.org/simple/ vuka==0.1.0
   $ python -c "import vuka; print(vuka.__version__)"
   ```

   TestPyPI takes each version only once; a second dry run of the same
   version skips the files already there.

4. **Tag the merge commit and push the tag:**

   ```console
   $ git checkout main && git pull --ff-only
   $ git tag -a v0.1.0 -m "vuka 0.1.0"
   $ git push origin v0.1.0
   ```

   The tag must be `v` + `__version__` exactly; the workflow fails before
   building otherwise.

## What the workflow does

On the tag, `release.yml`:

1. **wheels** (`wheels.yml`): builds one wheel per platform (macOS arm64
   and x86_64, Linux x86_64 and arm64, Windows amd64), each with the
   engine and compiler built from `scripts/gopins`. Each wheel is
   installed into a fresh venv on a runner of its platform and tested
   with no binary overrides: the smoke check, then the test suite, failing
   if the end-to-end test skipped (its binaries weren't found). The
   Windows wheel gets the smoke check only.
2. **sdist**: checks the tag against `__version__`, builds the sdist,
   checks it carries no binaries, installs it into a fresh venv and runs
   the unit tests there.
3. **check**: `twine check --strict` on every file, and exactly five
   platform wheels and one sdist, all of one version.
4. **pypi**: waits for the `pypi` environment's approval (when reviewers
   are set), then uploads with `pypa/gh-action-pypi-publish` over OIDC.

If any job fails nothing is uploaded; fix it, then delete and re-push the
tag (or tag a new patch version — PyPI never takes a file name twice,
even after a deletion).

## Verify

1. <https://pypi.org/project/vuka/> shows the version, the README as the
   description, and five wheels plus the sdist under "Download files".
2. On macOS or Linux, in a fresh venv:

   ```console
   $ python -m venv /tmp/vuka-check && . /tmp/vuka-check/bin/activate
   $ pip install 'vuka[testing]'
   $ python -c "import vuka, vuka._run as r; print(vuka.__version__, r.BUNDLED)"
   ```

   then serve a one-page app (the README's counter) with `python app.py`
   and open it.
3. Create a GitHub release for the tag with the changelog's section
   (optional; the workflow doesn't create one).

## Known limitations to keep in the description

- The Windows wheel installs and compiles pages, but `vuka.run()` doesn't
  serve on Windows: the SDK reaches the engine over a unix socket, which
  CPython doesn't offer there. The README's "Platform notes" (and docs/guide/getting-started.md) say so; keep
  them current.
- The sdist carries no binaries: installed from it, the SDK needs
  `go install`ed binaries and says so when it finds none.
