"""End to end: an app's vuka.toml settings resolved by the real engine.

Runs as test_e2e does: when VUKA_ENGINE_BIN and VUKA_BIN point at binaries
that know the manifest's ``config`` (or a platform wheel bundles them). The
app reads its ``[pay]`` table in a handler (injected and through the
handle), one key with ``vuka.config.get``, and listens where ``[server]``
says.
"""

import os
import re
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.request

import pytest
from test_css_e2e import Proc
from test_e2e import log, pytestmark  # noqa: F401 — the same skip

PAGE = textwrap.dedent(
    """\
    <script lang="python">
    from dataclasses import dataclass
    from datetime import timedelta

    import vuka


    @dataclass
    class PayConfig:
        retries: int = 3
        timeout: timedelta = timedelta(seconds=30)
        currency: str = "USD"


    Pay = vuka.config.section("pay", PayConfig)


    @vuka.live("/")
    class Index(vuka.Live):
        retries: str = ""
        timeout: str = ""
        currency: str = ""
        beta: str = ""

        def mount(self, pay: PayConfig):
            self.retries = str(pay.retries)
            self.timeout = str(pay.timeout.total_seconds())
            self.currency = Pay.get().currency
            self.beta = str(vuka.config.get("feature.beta", False))
    </script>

    <main>
      <p class="retries">{retries}</p>
      <p class="timeout">{timeout}</p>
      <p class="currency">{currency}</p>
      <p class="beta">{beta}</p>
    </main>
    """
)

FIELD = re.compile(r'<p class="(\w+)">([^<]*)</p>')


@pytest.fixture
def app(tmp_path):
    root = tmp_path / "shop"
    (root / "pages").mkdir(parents=True)
    (root / "app.py").write_text("import vuka\n\nvuka.run()\n")
    (root / "pages" / "index.vuka.html").write_text(PAGE)
    procs = []

    def start(toml, *args, env=None, wait=True):
        if toml is not None:
            (root / "vuka.toml").write_text(toml)
        e = dict(os.environ, PYTHONUNBUFFERED="1", **(env or {}))
        for k in ("VUKA_DEV", "VUKA_DEV_LIVE_KEY", "VUKA_ADDR", "VUKA_WORKERS", "PAY_CURRENCY", "PORT"):
            if k not in (env or {}):
                e.pop(k, None)
        p = Proc(root, e, *args)
        procs.append(p)
        if wait:
            p.base = p.wait_for(r"vuka: serving shop on (http://\S+) \(1 pages?\)").group(1)
        return p

    start.root = root
    yield start
    for p in procs:
        if p.proc.poll() is None:
            p.proc.kill()
            p.proc.wait()


def page(base):
    with urllib.request.urlopen(base + "/", timeout=10) as r:
        return dict(FIELD.findall(r.read().decode()))


# The environment beats the --config file, which beats vuka.toml, which beats
# the dataclass's default; [server] addr is where the engine listens.
def test_layers(app, tmp_path):
    ops = tmp_path / "ops.toml"
    ops.write_text('[pay]\ntimeout = "2m"\ncurrency = "GBP"\n')
    a = app(
        '[server]\naddr = "127.0.0.1:0"\nworkers = 2\n\n[pay]\nretries = 5\ncurrency = "EUR"\n',
        "--config",
        str(ops),
        env={"PAY_CURRENCY": "TZS", "FEATURE_BETA": "yes"},
    )
    assert a.base.startswith("http://127.0.0.1:"), a.base
    assert page(a.base) == {"retries": "5", "timeout": "120.0", "currency": "TZS", "beta": "True"}
    log("layers resolved:", a.base)


# A key of [pay] no field takes stops the app at startup with the engine's
# message: the file and line, the nearest key, where the table is declared.
def test_unknown_key(app):
    a = app('[pay]\nretrys = 4\ntimeout = "soon"\n', env={"VUKA_ADDR": "127.0.0.1:0"}, wait=False)
    assert a.proc.wait(timeout=60) == 1
    err = "".join(a.err)
    assert re.search(r"vuka\.toml:2: unknown key retrys in \[pay\]: did you mean retries\? its keys are", err), err
    assert "(declared by Section at pages/index.vuka.html:" in err, err
    assert re.search(r'vuka\.toml:3: pay\.timeout: not a duration: write it like "30s" or "1h30m"', err), err


# --config-dump prints every setting with its layer and source, and exits.
def test_config_dump(app):
    root = app.root
    (root / "vuka.toml").write_text('[pay]\nretries = 5\n\n[stripe]\napi_key = "s3cret"\n')
    out = subprocess.run(
        [sys.executable, "app.py", "--config-dump"],
        cwd=root,
        env=dict(os.environ, PAY_CURRENCY="TZS"),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    rows = {line.split()[0]: line for line in out.stdout.splitlines() if line and not line.startswith("#")}
    assert re.search(r'"TZS"\s+env\s+PAY_CURRENCY', rows["pay.currency"]), out.stdout
    assert re.search(r"5\s+embedded\s+\S*vuka\.toml:2", rows["pay.retries"]), out.stdout
    assert re.search(r'"30s"\s+default\s+\[pay\] at pages/index\.vuka\.html:\d+', rows["pay.timeout"]), out.stdout
    assert "******" in rows["stripe.api_key"] and "s3cret" not in out.stdout
    log("dump:\n" + out.stdout)


# In development a vuka.toml edit restarts the engine with the settings
# resolved again; a typo prints its error and the last good settings serve.
def test_dev_edit(app):
    a = app("[pay]\nretries = 5\n", "--dev", env={"VUKA_ADDR": "127.0.0.1:0"})
    assert page(a.base)["retries"] == "5"
    time.sleep(1.1)  # a new mtime
    (app.root / "vuka.toml").write_text("[pay]\nretries = 6\n")
    a.wait_for(r"vuka: reloaded vuka\.toml")
    assert page(a.base)["retries"] == "6"
    time.sleep(1.1)
    (app.root / "vuka.toml").write_text("[pay]\nretrys = 7\n")
    deadline = time.monotonic() + 30
    while "unknown key retrys" not in "".join(a.err) + "".join(a.lines) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert "unknown key retrys in [pay]" in "".join(a.err) + "".join(a.lines), (a.err, a.lines)
    assert page(a.base)["retries"] == "6"  # the last good build serves
    log("dev edit picked up")


# In development a startup refused for its settings waits for a fix.
def test_dev_startup_typo(app):
    a = app("[pay]\nretrys = 4\n", "--dev", env={"VUKA_ADDR": "127.0.0.1:0"}, wait=False)
    a.wait_for(r"vuka: waiting for a change to try again")
    assert "unknown key retrys in [pay]" in "".join(a.err) + "".join(a.lines)
    time.sleep(1.1)
    (app.root / "vuka.toml").write_text("[pay]\nretries = 4\n")
    base = a.wait_for(r"(http://127\.0\.0\.1:\d+)").group(1)
    assert page(base)["retries"] == "4"


# A vuka.toml created while the dev loop runs is read too.
def test_dev_create(app):
    a = app(None, "--dev", env={"VUKA_ADDR": "127.0.0.1:0"})
    assert page(a.base)["retries"] == "3"
    (app.root / "vuka.toml").write_text("[pay]\nretries = 8\n")
    a.wait_for(r"vuka: reloaded vuka\.toml")
    assert page(a.base)["retries"] == "8"


def _open(req):
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.headers


# The engine's production settings (vuka-lang/web#193), set by the
# environment alone: the headers a response carries, HSTS on an HTTPS request
# from a trusted proxy, and a 413 for a body over max_body.
def test_server_settings(app):
    a = app(
        None,
        env={
            "VUKA_ADDR": "127.0.0.1:0",
            "SERVER_TRUSTED_PROXIES": "127.0.0.1,::1",
            "SERVER_MAX_BODY": "1000",
            "SERVER_HEADERS_CSP": "default-src 'self'",
            "SERVER_HEADERS_HSTS": "1h",
        },
    )
    status, headers = _open(urllib.request.Request(a.base + "/", headers={"X-Forwarded-Proto": "https"}))
    assert status == 200
    assert headers["Content-Security-Policy"] == "default-src 'self'", dict(headers)
    assert headers["Strict-Transport-Security"] == "max-age=3600", dict(headers)
    assert headers["X-Frame-Options"] == "DENY", dict(headers)
    push = urllib.request.Request(
        a.base + "/",
        data=b"a" * 2000,
        method="POST",
        headers={"Vk-Push": "x", "Sec-Fetch-Site": "same-origin", "Content-Type": "application/x-www-form-urlencoded"},
    )
    assert _open(push)[0] == 413
    log("server settings served:", a.base)


# A setting the engine can't serve stops the app at startup, naming it and
# where it was set.
def test_server_settings_refused(app):
    a = app(None, env={"VUKA_ADDR": "127.0.0.1:0", "SERVER_COMPRESSION": "12"}, wait=False)
    assert a.proc.wait(timeout=60) == 1
    err = "".join(a.err)
    assert re.search(
        r'server\.compression \(SERVER_COMPRESSION\): a level from 1 \(fastest\) to 11 \(smallest\), or "off"', err
    ), err
