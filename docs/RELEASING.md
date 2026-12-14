# Releasing

Most of this is in `.github/workflows/release.yml` — a pushed tag builds, checks
that the tag and the version agree, publishes to PyPI, and then creates the
GitHub release. What follows is the part that is not in the workflow, and the
order to do it in.

## Why the version starts at 0.6.5

addle's first release is numbered 0.6.5 because that is the DLe it implements.
The two repositories move together — `grammar/DLESyntax.g4`, `src/addle/header.txt`
and `tests/data/wildlife-reserve-test.dle` are verbatim copies checked for drift,
and every behavioural change here answers one there. One number for both means
"which DLe does this addle implement" is answerable without a table.

So there are no 0.1.0 … 0.6.4 releases, and there never were. Bump in step with
DLe from here.

## The steps

1. Bump the version in **two** places: `version` in `pyproject.toml` and
   `__version__` in `src/addle/__init__.py`. They are separate literals and have
   drifted before; the release workflow compares both against the tag and stops
   if either disagrees.

   **Merging a PR does not bump anything.** The tree is perfectly valid at the
   version already released, so nothing fails until PyPI rejects a version it
   already has. Ask first:

   ```
   V=$(python -c 'import tomllib,pathlib; print(tomllib.loads(pathlib.Path("pyproject.toml").read_text())["project"]["version"])')
   curl -s -o /dev/null -w "%{http_code}\n" https://pypi.org/pypi/addle/$V/json
   ```

   `404` means the version is free. `200` means it is published and the bump was
   missed. PyPI is append-only: a released version cannot be replaced or
   reused, only superseded.

2. Open a PR and let the checks pass — `test` on six Python versions, `lint`,
   and `package`, which builds the distributions, runs `twine check`, installs
   the wheel into a clean environment and runs it. That last job is the one that
   catches a missing package-data file, so a green `package` means the artifact
   itself is sound, not just the source tree.

3. Merge, then tag **the merge commit** and push the tag. Pull first and tag by
   hash, not by whatever `main` points at locally:

   ```
   git pull --ff-only
   git log --oneline -1                         # the bump's merge commit
   git show HEAD:pyproject.toml | grep ^version # must equal the tag
   git tag -a v0.6.5 -m "addle 0.6.5" <hash> && git push origin v0.6.5
   ```

4. The workflow does the rest. Watch it: `gh run watch`.

## Trusted Publishing

There is no PyPI API token — not in repository secrets, not on anyone's machine.
The `publish` job requests an OIDC token from GitHub and PyPI exchanges it for a
short-lived upload token, scoped to this repository and this workflow.

It has to be configured on PyPI once, before the first tag, or the job fails with
`invalid-publisher`. On pypi.org, under the project's **Publishing** settings — or,
before the project exists, **Your projects → Publishing → Add a pending publisher**:

| field | value |
|---|---|
| PyPI project name | `addle` |
| Owner | `quoll` |
| Repository name | `addle` |
| Workflow name | `release.yml` |
| Environment name | `pypi` |

The environment name matters: the `publish` job declares `environment: pypi`, and
a publisher configured without it will not match.

## If the tag was wrong

The tag and the GitHub release can be redone; PyPI cannot.

```
gh release delete v0.6.5 --yes --cleanup-tag
```

then re-tag the fixed commit and push. If the upload already reached PyPI, the
remedy is another bump, not another attempt. Beware `git fetch --prune-tags`,
which also deletes local-only tags that were never pushed.

## What gets published

`addle` — the library and the `addle` console script, as a wheel and an sdist. The
wheel carries the generated ANTLR parser from `src/addle/_antlr` and
`src/addle/header.txt`; both are needed at runtime, which is why the `package` job
installs the wheel somewhere the source tree cannot be seen.
