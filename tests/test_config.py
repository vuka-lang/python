"""vuka.config: declaring the app's vuka.toml tables, the manifest's part, the
values the engine resolved. The resolution itself is the engine's (see
test_config_e2e.py)."""

import threading
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

import vuka
from vuka import _di, _run
from vuka import config as cfg
from vuka._errors import RemoteError, VukaError
from vuka._watch import Changes, plan


@pytest.fixture(autouse=True)
def _fresh_config():
    saved = dict(cfg._sections)
    cfg._sections.clear()
    cfg._state.__init__()
    yield
    cfg._sections.clear()
    cfg._sections.update(saved)
    cfg._state.__init__()


@dataclass
class Smtp:
    host: str = "localhost"
    port: int = 25


@dataclass
class PayConfig:
    retries: int = 3
    timeout: timedelta = timedelta(seconds=30)
    currency: str = "USD"
    hosts: list[str] = field(default_factory=lambda: ["a"])
    limits: dict[str, int] = field(default_factory=dict)
    api_key: str = field(default="", metadata={"toml": "key"})
    smtp: Smtp = field(default_factory=Smtp)
    region: str | None = None


@pytest.mark.parametrize(
    "argv, rest, explicit, dump",
    [
        (["app.py", "--dev"], ["app.py", "--dev"], None, False),
        (["app.py", "--config", "ops.toml", "--dev"], ["app.py", "--dev"], "ops.toml", False),
        (["app.py", "-config=ops.toml"], ["app.py"], "ops.toml", False),
        (["app.py", "--config-dump"], ["app.py"], None, True),
        (["app.py", "-config-dump", "x"], ["app.py", "x"], None, True),
        (["app.py", "config"], ["app.py", "config"], None, False),
        (["app.py", "--", "--config", "x"], ["app.py", "--", "--config", "x"], None, False),
    ],
)
def test_take_args(argv, rest, explicit, dump):
    assert cfg._take_args(argv) == (rest, explicit, dump)


def test_section_manifest():
    pay = vuka.config.section("pay", PayConfig)
    m = pay.manifest()
    assert m["section"] == "pay" and m["from"].endswith("test_config.py:" + str(_line('section("pay", PayConfig)')))
    assert m["fields"] == {
        "retries": "int",
        "timeout": "duration",
        "currency": "string",
        "hosts": "[]string",
        "limits": "map[string]int",
        "key": "string",
        "smtp.host": "string",
        "smtp.port": "int",
        "region": "string",
    }
    assert m["defaults"] == {
        "retries": 3,
        "timeout": "30000000us",
        "currency": "USD",
        "hosts": ["a"],
        "limits": {},
        "key": "",
        "smtp.host": "localhost",
        "smtp.port": 25,
    }


def _line(text: str) -> int:
    for n, line in enumerate(Path(__file__).read_text().splitlines(), 1):
        if text in line and "_line(" not in line:
            return n
    raise AssertionError(text)


def test_section_get():
    pay = vuka.config.section("pay", PayConfig)
    with pytest.raises(VukaError, match=r"\[pay\] read before the app's config is resolved"):
        pay.get()
    cfg.apply(
        {
            "pay": {
                "retries": 5,
                "timeout": 120.0,
                "currency": "TZS",
                "hosts": ["x", "y"],
                "limits": {"daily": 9},
                "key": "k",
                "smtp": {"host": "mail", "port": 587},
                "region": "",
            },
            "server": {"addr": "", "workers": 4},
        }
    )
    got = pay.get()
    assert got == PayConfig(5, timedelta(minutes=2), "TZS", ["x", "y"], {"daily": 9}, "k", Smtp("mail", 587), "")
    assert pay.get() is not got  # a fresh value each time
    assert cfg.server() == {"addr": "", "workers": 4}


def test_section_injected():
    pay = vuka.config.section("pay", PayConfig)
    p = _di.registry.by_type[PayConfig]
    assert p.scope == "singleton" and p.file == __file__
    assert p.where().rsplit(":", 1)[1] == pay.where.rsplit(":", 1)[1]  # the section() call
    cfg.apply({"pay": {"retries": 7}})
    assert p.func().retries == 7 and pay.get().retries == 7


def test_section_errors():
    with pytest.raises(VukaError, match=r"the table's type is a @dataclass"):
        vuka.config.section("pay", dict)
    with pytest.raises(VukaError, match=r"\[server\] is the SDK's"):
        vuka.config.section("server", PayConfig)
    with pytest.raises(VukaError, match=r"a table's name is a dotted key"):
        vuka.config.section("pay..x", PayConfig)

    @dataclass
    class Bad:
        when: complex = 0j

    with pytest.raises(VukaError, match=r"Bad\.when: a complex isn't a setting"):
        vuka.config.section("bad", Bad)
    vuka.config.section("pay", PayConfig)
    vuka.config.section("pay", PayConfig)  # the same file again: a dev-loop re-import
    with pytest.raises(VukaError, match=r"\[pay\] has two owners"):
        exec(  # noqa: S102 — a section declared in another file
            compile('vuka.config.section("pay", PayConfig)', "other.py", "exec"), {"vuka": vuka, "PayConfig": PayConfig}
        )


def test_manifest_part(tmp_path, monkeypatch):
    monkeypatch.delenv(cfg.EXPLICIT_ENV, raising=False)
    monkeypatch.setattr(cfg, "_explicit", None)
    assert cfg.manifest_part(tmp_path) == {}  # an app reading no config: the manifest an older engine takes
    (tmp_path / "vuka.toml").write_text('[server]\naddr = ":9000"\n')
    part = cfg.manifest_part(tmp_path)
    assert part["config_file"] == str((tmp_path / "vuka.toml").resolve())
    assert part["config"] == [
        {
            "section": "server",
            "fields": {
                "addr": "string",
                "workers": "int",
                "processes": "any",
                "relay": "string",
                "live_key": "string",
                "replicas": "int",
                "store": "string",
                "trusted_proxies": "[]string",
                "compression": "any",
                "max_body": "int",
                "headers.enabled": "bool",
                "headers.content_type_options": "string",
                "headers.referrer_policy": "string",
                "headers.frame_options": "string",
                "headers.csp": "string",
                "headers.hsts": "duration",
                "headers.hsts_subdomains": "bool",
                "health": "any",
                "metrics": "any",
                "call_timeout": "duration",
                "ratelimit.rate": "int",
                "ratelimit.burst": "int",
                "ratelimit.per": "duration",
            },
            "from": "the vuka SDK",
        }
    ]
    (tmp_path / "vuka.toml").unlink()
    vuka.config.section("pay", PayConfig)
    part = cfg.manifest_part(tmp_path)
    assert "config_file" not in part and [s["section"] for s in part["config"]] == ["server", "pay"]
    assert cfg.manifest_part(None, force=True)["config"][0]["section"] == "server"


def test_manifest_part_replicas(tmp_path, monkeypatch):
    # several engines (vuka-lang/web#186): the replicas' settings set by the
    # environment alone make the engine resolve [server]
    monkeypatch.delenv(cfg.EXPLICIT_ENV, raising=False)
    monkeypatch.setattr(cfg, "_explicit", None)
    for v in cfg._REPLICA_ENV:
        monkeypatch.delenv(v, raising=False)
    assert cfg.manifest_part(tmp_path) == {}
    monkeypatch.setenv("SERVER_RELAY", "redis://cache:6379")
    part = cfg.manifest_part(tmp_path)
    fields = part["config"][0]["fields"]
    assert part["config"][0]["section"] == "server"
    assert (fields["relay"], fields["live_key"], fields["replicas"]) == ("string", "string", "int")


def test_manifest_part_store(tmp_path, monkeypatch):
    # the engine's store (vuka-lang/web#226): declared beside the replicas'
    # settings, and set by the environment alone it makes the engine resolve
    # [server] — the SDK's whole part of it, the engine reading the value
    monkeypatch.delenv(cfg.EXPLICIT_ENV, raising=False)
    monkeypatch.setattr(cfg, "_explicit", None)
    for v in cfg._REPLICA_ENV:
        monkeypatch.delenv(v, raising=False)
    assert cfg.manifest_part(tmp_path) == {}
    monkeypatch.setenv("SERVER_STORE", "redis")
    part = cfg.manifest_part(tmp_path)
    assert part["config"][0]["section"] == "server"
    assert part["config"][0]["fields"]["store"] == "string"
    assert "defaults" not in part["config"][0]  # unset, the engine's default: memory


def test_manifest_part_settings(tmp_path, monkeypatch):
    # the production settings (vuka-lang/web#193): declared without defaults,
    # the engine's being a Go app's; one set by the environment alone makes
    # the engine resolve [server]
    monkeypatch.delenv(cfg.EXPLICIT_ENV, raising=False)
    monkeypatch.setattr(cfg, "_explicit", None)
    for k in cfg._SERVER_SETTINGS:
        monkeypatch.delenv("SERVER_" + k.replace(".", "_").upper(), raising=False)
    assert cfg.manifest_part(tmp_path) == {}
    for var in ("SERVER_TRUSTED_PROXIES", "SERVER_MAX_BODY", "SERVER_HEADERS_CSP"):
        monkeypatch.setenv(var, "x")
        server = cfg.manifest_part(tmp_path)["config"][0]
        assert server["section"] == "server" and "defaults" not in server
        assert server["fields"]["headers.hsts"] == "duration"
        monkeypatch.delenv(var)
    assert cfg.manifest_part(tmp_path) == {}


def test_server_table_is_the_sdks():
    @dataclass
    class Server:
        max_body: int = 0

    with pytest.raises(
        VukaError,
        match=r"\[server\] is the SDK's "
        r"\(addr, workers, processes, relay, live_key, replicas, and the engine's settings\)",
    ):
        vuka.config.section("server", Server)


def test_plan_config(tmp_path):
    pages = tmp_path / "pages"
    pages.mkdir()
    toml = (tmp_path / "vuka.toml").resolve()
    page = (pages / "index.vuka.html").resolve()
    p = plan(Changes(added=frozenset({toml})), pages_dir=pages, main_file=None, config=[toml])
    assert p.kind == "config" and p.config and p.files == [toml]
    p = plan(Changes(modified=frozenset({toml, page})), pages_dir=pages, main_file=None, config=[toml])
    assert p.kind == "pages" and p.config and p.files == sorted([page, toml])
    assert plan(Changes(modified=frozenset({page})), pages_dir=pages, main_file=None, config=[toml]).config is False


class FakeConn:
    def __init__(self, answers):
        self.closed = threading.Event()
        self.answers = answers
        self.calls = []

    def call(self, method, params, timeout=None):
        self.calls.append((method, params))
        a = self.answers[params["key"]]
        if isinstance(a, Exception):
            raise a
        return a


def test_get(capsys):
    with pytest.raises(VukaError, match=r"resolved once vuka.run\(\) has started the engine"):
        vuka.config.get("pay.retries", 3)
    conn = FakeConn(
        {
            "pay.retries": {"value": 5, "layer": "env", "from": "PAY_RETRIES"},
            "pay.timeout": {"value": 90.0},
            "feature.beta": {},
            "pay.hosts": {"value": ["a", "b"]},
            "pay.bad": RemoteError("bad_value", "config: environment variable PAY_BAD (pay.bad): not a valid int64"),
        }
    )
    cfg.apply({})
    _run._set_conn(conn)
    try:
        assert vuka.config.get("pay.retries", 3) == 5
        assert vuka.config.get("pay.retries", 3) == 5  # cached
        assert vuka.config.get("pay.timeout", timedelta(seconds=1)) == timedelta(seconds=90)
        assert vuka.config.get("feature.beta", False) is False
        assert vuka.config.get("pay.hosts", type=list[str]) == ["a", "b"]
        assert vuka.config.get("pay.bad", 1) == 1
        assert vuka.config.get("pay.bad", 1) == 1
    finally:
        _run._set_conn(None)
    kinds = [(p["key"], p["kind"]) for m, p in conn.calls]
    assert kinds == [
        ("pay.retries", "int"),
        ("pay.timeout", "duration"),
        ("feature.beta", "bool"),
        ("pay.hosts", "[]string"),
        ("pay.bad", "int"),
    ]
    assert capsys.readouterr().err.count("not a valid int64") == 1  # printed once


def test_kinds():
    assert cfg._kind_of(None, None, "k") == "any"
    assert cfg._kind_of(1.5, None, "k") == "float"
    assert cfg._kind_of(True, None, "k") == "bool"
    assert cfg._kind_of({"a": timedelta(1)}, None, "k") == "map[string]duration"
    assert cfg._kind_of(None, Any, "k") == "any"
    with pytest.raises(VukaError, match="a list of \\[\\]int"):
        cfg._kind(list[list[int]], "here")


def test_server_workers():
    class Conn:
        n = None

        def set_workers(self, n):
            self.n = n

    sup = _run.Supervisor.__new__(_run.Supervisor)
    sup.workers, sup.workers_given = 8, False
    c = Conn()
    sup._on_ready(c)({"addr": "127.0.0.1:1", "config": {"server": {"addr": "", "workers": 3}}}, None)
    assert c.n == 3 and sup.workers == 3
    sup.workers, sup.workers_given, c.n = 8, True, None  # vuka.run(workers=) or $VUKA_WORKERS wins
    sup._on_ready(c)({"addr": "127.0.0.1:1", "config": {"server": {"workers": 3}}}, None)
    assert c.n is None and sup.workers == 8


def test_connection_set_workers():
    import socket

    from vuka._protocol import Connection

    a, b = socket.socketpair()
    conn = Connection(a, None, workers=1).start()
    try:
        conn.set_workers(4)
        assert conn._pool.size == 4
    finally:
        conn.close()
        b.close()
