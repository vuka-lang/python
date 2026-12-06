# The vuka Command

[[toc]]

`python app.py` is all an app needs to run. The `vuka` command is the
project tool beside it: it scaffolds a new app, adds islands and vendored
components, formats pages, checks your setup and upgrades the package.
This page covers what it does in a Python project; the
[full command reference](https://vuka-lang.github.io/tools/cli) covers
everything else.

## Getting the command

`pip install vuka` puts it on `PATH`: the install carries a `vuka`
command (and a `vuka-engine` one, for running the engine by hand) that
runs the binary the platform wheel bundles. The commands pass everything
through to the binary and add nothing of their own, so `vuka new`,
`vuka doctor` and the rest behave exactly as the
[full command reference](https://vuka-lang.github.io/tools/cli)
describes, and the command you run is the compiler your app compiles
with.

On an install without bundled binaries (the sdist, `pip install -e .`, a
platform with no wheel) the command instead points you at the wheels and
at installing the binary with Go (1.25 or newer):

```console
$ go install github.com/vuka-lang/vuka/cmd/vuka/v2@v2.28.1
```

A go-installed `vuka` works the same from `PATH`; when both exist, the
installed command and the SDK keep using the wheel's own copy (or the one
`VUKA_BIN` names). `vuka version` reports the compiler and the engine it
finds and warns when they come from different releases (see
[Checking versions](#checking-versions)).

## Creating an app: `vuka new --lang=python`

```console
$ vuka new shop --lang=python
$ cd shop && python -m venv .venv && . .venv/bin/activate
$ pip install -e '.[test]'
$ python app.py --dev
```

The new app has a page (`pages/index.vuka.html`, a class with a field and
two events), a layout showing flash messages, a component, `public/`,
Tailwind in `app.css`, `app.py`, `pyproject.toml`, `vuka.toml`, and a test
using [`vuka.testing`](/guide/testing) that is skipped where the engine
isn't installed. It asks up to three questions; each has a flag for
scripts:

| question | choices (the first is the default) | flag |
|---|---|---|
| Database | none · SQLite · PostgreSQL · MySQL | `--db=none\|sqlite\|postgres\|mysql` |
| Authentication (asked with a database) | no · yes | `--auth` |
| Island sample | no · yes | `--islands` |

`--yes` takes every default, `--name` sets the app's name, and `--force`
writes into a directory that isn't empty, keeping every file it finds.

- **`--db`** adds `[db] url` to `vuka.toml`, the driver extra to
  `pyproject.toml`, and Alembic's `alembic.ini` and `migrations/`
  ([Databases](/guide/databases)).
- **`--auth`** adds sign-in, keeping users in the database (so it implies
  `--db`, SQLite when none is named; `--db=none` is refused):
  - `accounts.py`: the users table's queries, passwords hashed with
    `hashlib.scrypt` and a random salt per password (nothing to install),
    the `@vuka.users` loader that gives handlers `ctx.user`, and the
    `/login` and `/logout` endpoints. `/login` asks `vuka.login_wait`
    first and counts a wrong password with `vuka.login_failed`, so the
    engine locks a login that keeps failing, and redirects only to a
    `next` path inside the app.
  - `migrations/versions/0001_create_users.py`: the `users` table
    (`email` unique and lower-cased, `name`, `password_hash`, `perms`,
    `created_at`); `alembic upgrade head` creates it.
  - `pages/register.vuka.html` (its form's errors are `vuka.Invalid`),
    `pages/login.vuka.html` (a form posting to `/login`, showing
    `?error=invalid|throttled`) and `pages/account/index.vuka.html`, gated
    with `guards=[vuka.require_user]`, with the sign-out form.
  - `tests/test_accounts.py`: register, sign in, the account page and
    sign out over the real engine, field errors, a wrong password, the
    lock after failed sign-ins, and `app.as_user`.

  See [Sessions, users and sign-in](/guide/users).
- **`--islands`** adds `islands/Counter.ts`, placed in the home page, and
  a `tsconfig.json` mapping `vuka:island`
  ([Components](/guide/components)).

## Adding an island: `vuka add island`

```console
$ vuka add island Chart              # islands/Chart.ts, needing no Node
$ vuka add island Chart --vue        # islands/Chart.vue (also --react, --svelte)
```

It writes `islands/Chart.ts` (or `.vue`, `.tsx`, `.svelte`) and a
`tsconfig.json` when there is none. Pages place it as
`<Chart title="Sales" count={3} client:load />`.

## Vendored components: `vuka ui`

The ui kit's components render on your pages with nothing to install. To
own a component's markup instead — change its classes, add a variant —
copy it into the app:

```console
$ vuka ui init
$ vuka ui add button card input label
```

```text
wrote styles/app.css: the design tokens
wrote vuka.toml: [ui]
wrote components/ui/button.vuka.html
wrote components/ui/card.vuka.html
```

`vuka ui init` writes the design tokens and a `[ui]` table. The
components land in `components/ui` as ordinary
[template components](/guide/components), so their tags stay
`<ui.Button>`, `<ui.Card>`: a component of the app named like a kit
component is the one its pages get. `--dir components/design` names them
`<design.Button>` instead. They render the same HTML as the kit's own.

## Checking the setup: `vuka doctor`

In a Python app (`pages/` beside `app.py`, no `go.mod`), `vuka doctor`
checks what running it takes, one line each, with the fix beside a
problem: the project's Python (its `.venv`, 3.11 or newer), the vuka
package importable there, the engine and the compiler found as the package
finds them, Tailwind when `app.css` imports it, `vuka.toml`, and each
island.

```text
python          3.12.4 (/srv/shop/.venv/bin/python)
vuka            0.1.0 (/srv/shop/.venv/lib/python3.12/site-packages/vuka)
engine          /home/me/go/bin/vuka-engine
compiler        /home/me/go/bin/vuka
tailwind        not found  app.css imports tailwindcss: brew install tailwindcss, or Tailwind's standalone binary on PATH
vuka.toml       ok
island Counter  islands/Counter.ts (vanilla, in-process esbuild)
```

## Upgrading: `vuka upgrade`

The platform wheels bundle the engine and the compiler, so upgrading the
`vuka` package upgrades all of it. In a Python project `vuka upgrade`
upgrades the package and never runs the Go toolchain. A directory is in a
Python project when, walking up from it, a `pyproject.toml` declaring the
`vuka` package, or a `vuka.toml` with no `go.mod` above it, comes before
any `go.mod`.

- **The environment** is `.venv` beside the project's `pyproject.toml`
  (or `vuka.toml`), else the active one (`VIRTUAL_ENV`). With neither it
  refuses and says how to make one.
- **The tool.** A project with a `uv.lock` runs `uv sync
  --upgrade-package vuka --inexact`; otherwise `uv pip install --upgrade`
  when `uv` is on `PATH`, else the environment's `pip install --upgrade`.
- **The source** is the one `pyproject.toml` declares. A PyPI requirement
  keeps its specifier (`vuka[testing]>=0.1`), and a named version pins
  `vuka==X.Y.Z`. A git source is reinstalled from its ref, since new
  commits on a branch keep the version string.

It prints the environment, the source and the command, then the
package's version before and after; `-n` stops after printing the
command. A build from source has no bundled binaries, and it says so: the
SDK then uses the `vuka` and `vuka-engine` on `PATH`.

## Checking versions

`vuka version` prints the command's version and the `vuka-engine` it
finds, and warns when the two aren't from the same release. In a Python
project the warning says to run `vuka upgrade`.

## Formatting

`vuka fmt` formats `.vuka.html` files: it prints the formatted file, or
with `-w` writes it back; `-l` lists the files whose formatting differs,
`-d` shows the diff, and `-check` fails when there are any (the flag for
CI). No path means the current directory.

A page's markup is laid out as any page's. Its `<script lang="python">`
block is formatted by `ruff format`, else `black`, when one is on `PATH`,
run in the page's directory so your `pyproject.toml` or `ruff.toml`
applies. The code starts on the line after the opening tag, keeps the
block's indentation, and `</script>` stays on its own line. With neither
installed, or code the formatter can't read, the block stays as written.

`vuka.toml`'s `[fmt]` table sets the line width and whether class lists
are sorted in Tailwind's order:

```toml
[fmt]
width = 100      # the column a tag's attributes wrap at
tailwind = true  # sort class lists in Tailwind's order (off by default)
```

## What a page compiles to: `vuka ir`

`vuka ir page.vuka.html` prints the template IR the SDK sends the engine
for a page's markup — useful when a page renders something you didn't
expect. `vuka ir -kit` prints every ui kit component's props.

```text
$ vuka ir -compact counter.vuka.html
{"s":["<p>","</p><button",">+1</button>"],"d":[{"t":"v","p":["count"],"esc":"text"},{"t":"send","event":"Add","on":"click","args":[{"lit":1}]}]}
```

What the markup language can't express on a Python page is a compile
error with its code, such as
[E0317](https://vuka-lang.github.io/errors/E0317) or
[E0377](https://vuka-lang.github.io/errors/E0377) (a signal read where the
server renders); [the error index](https://vuka-lang.github.io/errors/)
explains each.

## Editors

The Vuka extension for VS Code (from the
[Marketplace](https://marketplace.visualstudio.com/items?itemName=vuka-lang.vuka)
or [Open VSX](https://open-vsx.org/extension/vuka-lang/vuka)) highlights a
page's `<script lang="python">` block as Python and its markup as markup.
Inside the block, completion, hover, go to definition and Python's
diagnostics come from your Python extension: set the workspace's
interpreter to the environment the app runs in, with `vuka` installed, so
`import vuka` resolves. Format on save formats the block with your Python
formatter and the markup with `vuka fmt`. Other editors use `vuka lsp`;
see [Editors](https://vuka-lang.github.io/tools/editors).
