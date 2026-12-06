"""The conformance corpus's apps as Python apps.

A group of the corpus (vuka-lang/ui live/host/conformance) describes its
app in a language-neutral form: pages with their fields, handlers as a few
operations, layouts, guards, endpoints. ``generate(app, out)`` writes that
app as a Python app — ``pages/*.vuka.html`` with ``<script lang="python">``
headers, ``layouts/``, ``components/``, ``errors/``, a module holding the
guards, endpoints, raw handlers, processors, crons and the users loader,
and ``app.py``.
The markup is the corpus's, unchanged; only the declarations and the
operations are spelled in Python.
"""

from __future__ import annotations

import json
import keyword
import re
from pathlib import Path
from typing import Any

KINDS = {"int": "int", "float": "float", "string": "str", "bool": "bool", "html": "vuka.Html"}

RUNTIME = '''\
"""What the generated handlers share: the host's store, and value helpers."""

import json
import threading

LOCK = threading.Lock()
STORE = json.loads(STORE_JSON)


def get(key):
    with LOCK:
        return json.loads(json.dumps(STORE.get(key)))


def put(key, value):
    with LOCK:
        STORE[key] = value


def s(v):
    """A value as the corpus's concat joins it."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, (str, int, float)):
        return str(v)
    return json.dumps(v, separators=(",", ":"))


def first(query, name):
    vs = query.get(name) or []
    return vs[0] if vs else None


def member(v, name):
    if v is None:
        return None
    if isinstance(v, dict):
        return v.get(name)
    return getattr(v, name, None)


def length(v):
    return len(v) if isinstance(v, (str, list, dict)) else 0


def read_uploads(files):
    return ";".join(f"{f.name}:{len(d)}:{d.decode()}" for f in files for d in [f.read()])


def job(name):
    """The @vuka.job handle conf_app holds for the corpus's job ``name``."""
    import conf_app

    return getattr(conf_app, "job_" + name)


def job_state(id):
    import vuka

    j = vuka.jobs.get(id)
    return j.get("state") if j else None
'''


class Ctx:
    """Where an expression is spelled: a page's method (``self``, its
    arguments, ``ctx``), a guard (``ctx``), an endpoint (``req``), a raw
    handler (``req``, a vuka.RawRequest), a cron, a processor (``ctx``)."""

    def __init__(self, where: str, args: dict[str, str] | None = None):
        self.where = where
        self.args = args or {}
        self.uses_ctx = False

    def request(self) -> bool:
        return self.where in ("endpoint", "raw")

    def visitor(self) -> str:
        if self.request():
            return "req.visitor"
        self.uses_ctx = True
        return "ctx.visitor"


def lit(v: Any) -> str:
    return repr(v)


def expr(x: Any, c: Ctx) -> str:
    if not isinstance(x, dict):
        return lit(x)
    ((k, a),) = x.items()
    if k == "lit":
        return lit(a)
    if k == "arg":
        return c.args[a]
    if k == "form":
        return f"form.{a}"
    if k == "field":
        return f"self.{a}"
    if k == "store":
        return f"rt.get({a!r})"
    if k == "data":
        return "data" if a is True or a == "" else f"rt.member(data, {a!r})"
    if k == "param":
        if c.where == "endpoint":
            return f"req.params.get({a!r})"
        if c.where == "guard":
            return f"(ctx.get('params') or {{}}).get({a!r})"
        c.uses_ctx = True
        return f"ctx.params.get({a!r})"
    if k == "query":
        if c.where == "guard":
            return f"ctx['query'].get({a!r})"
        return f"rt.first(req.query, {a!r})"
    if k == "body":
        if c.where == "raw":
            return "req.text()" if a == "" else f"rt.member(req.json(), {a!r})"
        return "req.body" if a == "" else f"rt.member(req.body, {a!r})"
    if k == "method":
        if not c.request():
            raise ValueError(f"{{'method'}} is a request's: not in a {c.where}")
        return "req.method"
    if k == "header":
        if not c.request():
            raise ValueError(f"{{'header'}} is a request's: not in a {c.where}")
        return f"req.headers.get({a.lower()!r})"
    if k == "session":
        return f"{c.visitor()}.get({a!r})"
    if k == "visitor_id":
        return f"{c.visitor()}.id"
    if k == "user":
        v = c.visitor()
        return f"{v}.user_id" if a == "" else f"rt.member({v}.user, {a!r})"
    if k == "config":
        return f"vuka.config.get({a!r})"
    if k == "attempt":
        if c.where != "job":
            raise ValueError(f"{{'attempt'}} is a job run's: not in a {c.where}")
        return "_job.attempt"
    if k == "job_state":
        return f"rt.job_state(rt.s({expr(a, c)}))"
    if k == "concat":
        return "(" + " + ".join(f"rt.s({expr(y, c)})" for y in a) + ")" if a else "''"
    if k == "add":
        return "(" + " + ".join(f"({expr(y, c)})" for y in a) + ")"
    if k == "eq":
        return f"(({expr(a[0], c)}) == ({expr(a[1], c)}))"
    if k == "or":
        return "(" + " or ".join(f"({expr(y, c)})" for y in a) + ")"
    if k == "not":
        return f"(not ({expr(a, c)}))"
    if k == "len":
        return f"rt.length({expr(a, c)})"
    if k == "obj":
        return "{" + ", ".join(f"{kk!r}: {expr(y, c)}" for kk, y in a.items()) + "}"
    if k == "list":
        return "[" + ", ".join(expr(y, c) for y in a) + "]"
    if k == "append":
        return f"(list({expr(a[0], c)}) + [{expr(a[1], c)}])"
    if k == "url":
        args = "".join(f", {expr(y, c)}" for y in a.get("args") or [])
        query = a.get("query") or {}
        kw = ", **{" + ", ".join(f"{kk!r}: {expr(y, c)}" for kk, y in query.items()) + "}" if query else ""
        return f"vuka.url({a['name']!r}{args}{kw})"
    raise ValueError(f"an expression the generator doesn't know: {x}")


def op_name(op: dict[str, Any]) -> str:
    from_ops = [k for k in op if k in OPS]
    if len(from_ops) != 1:
        raise ValueError(f"an operation names one of {OPS}: {op}")
    return from_ops[0]


OPS = [
    "set", "store", "publish", "fail", "invalid", "flash", "session_set",
    "session_delete", "cycle", "navigate", "patch", "push_event", "result",
    "refresh", "stream_insert", "stream_delete", "track", "sign_in",
    "sign_out", "if", "redirect", "refuse", "respond", "read_uploads",
    "stream", "echo", "enqueue", "cancel_job", "permanent",
]  # fmt: skip


def ops(body: list[dict[str, Any]], c: Ctx, ind: str) -> list[str]:
    out: list[str] = []
    for op in body:
        out += stmt(op, c, ind)
    return out


def stmt(op: dict[str, Any], c: Ctx, ind: str) -> list[str]:
    name = op_name(op)
    e = lambda k: expr(op[k], c)
    if name == "set":
        return [f"{ind}self.{op['set']} = {e('to')}"]
    if name == "store":
        return [f"{ind}rt.put({op['store']!r}, {e('to')})"]
    if name == "publish":
        return [f"{ind}vuka.publish(rt.s({e('publish')}), {e('data') if 'data' in op else 'None'})"]
    if name == "fail":
        return [f"{ind}raise RuntimeError({op['fail']!r})"]
    if name == "invalid":
        errs = {("_" if k == "" else k): v for k, v in op["invalid"].items()}
        return [f"{ind}raise vuka.Invalid({errs!r})"]
    if name == "flash":
        return [f"{ind}vuka.flash(rt.s({e('flash')}), level={op.get('level', 'info')!r})"]
    if name == "session_set":
        return [f"{ind}{c.visitor()}[{op['session_set']!r}] = {e('to')}"]
    if name == "session_delete":
        return [f"{ind}{c.visitor()}.pop({op['session_delete']!r}, None)"]
    if name == "cycle":
        return [f"{ind}{c.visitor()}.cycle()"]
    if name == "sign_in":
        return [f"{ind}vuka.sign_in(rt.s({e('sign_in')}))"]
    if name == "sign_out":
        return [f"{ind}vuka.sign_out()"]
    if name == "navigate":
        return [f"{ind}self.navigate({e('navigate')})"]
    if name == "patch":
        return [f"{ind}self.patch({e('patch')})"]
    if name == "push_event":
        return [f"{ind}self.push_event({op['push_event']!r}, {e('detail') if 'detail' in op else 'None'})"]
    if name == "result":
        return [f"{ind}_result = {e('result')}"]
    if name == "refresh":
        return [f"{ind}vuka.refresh({op['refresh']!r})"]
    if name == "stream_insert":
        return [f"{ind}self.{op['stream_insert']}.insert(*{e('rows')})"]
    if name == "stream_delete":
        return [f"{ind}self.{op['stream_delete']}.delete({e('key')})"]
    if name == "track":
        meta = e("meta") if "meta" in op else "{}"
        return [f"{ind}self.track(rt.s({e('track')}), rt.s({e('key')}), **({meta} or {{}}))"]
    if name == "if":
        out = [f"{ind}if {e('if')}:"]
        out += ops(op.get("then") or [], c, ind + "    ") or [f"{ind}    pass"]
        if op.get("else"):
            out += [f"{ind}else:"] + ops(op["else"], c, ind + "    ")
        return out
    if name == "redirect":
        return [f"{ind}return vuka.Redirect(rt.s({e('redirect')}))"]
    if name == "refuse":
        return [f"{ind}return vuka.Refuse({op['refuse']!r}, {op.get('message', '')!r})"]
    if name == "respond":
        r = op["respond"]
        body = "None"
        if "json" in r:
            body = expr(r["json"], c)
        elif "text" in r:
            body = f"rt.s({expr(r['text'], c)})"
        response = "vuka.RawResponse" if c.where == "raw" else "vuka.Response"
        return [f"{ind}return {response}({r.get('status', 200)}, {body}, {headers_of(r, c)})"]
    if name == "stream":
        r = op["stream"]
        out = [f"{ind}def _chunks():"]
        out += [f"{ind}    yield rt.s({expr(x, c)})" for x in r.get("chunks") or []] or [f"{ind}    yield from ()"]
        if r.get("sse"):
            body = f"vuka.sse(_chunks(), headers={headers_of(r, c)})"
            if "status" in r:
                response = "vuka.RawResponse" if c.where == "raw" else "vuka.Response"
                body = f"{response}({r['status']}, {body})"
        else:
            kw = f", status={r['status']}" if "status" in r else ""
            body = f"vuka.stream(_chunks(), content_type=rt.s({expr(r['type'], c)}), headers={headers_of(r, c)}{kw})"
        return [*out, f"{ind}return {body}"]
    if name == "echo":
        if c.where != "raw":
            raise ValueError("echo is a raw handler's")
        r = op["echo"]
        ct = "req.headers.get('content-type') or 'application/octet-stream'"
        body = f"vuka.stream(req.chunks(), content_type={ct})"
        return [f"{ind}return vuka.RawResponse({r.get('status', 200)}, {body}, {headers_of(r, c)})"]
    if name == "enqueue":
        parts = [expr(a, c) for a in op.get("args") or []]
        if "delay" in op:
            parts.append(f"delay={op['delay']!r}")
        out = [f"{ind}_jid = rt.job({op['enqueue']!r}).enqueue({', '.join(parts)})"]
        if op.get("into"):
            out.append(f"{ind}rt.put({op['into']!r}, _jid)")
        return out
    if name == "cancel_job":
        out = [f"{ind}_jc = vuka.jobs.cancel(rt.s({e('cancel_job')}))"]
        if op.get("into"):
            out.append(f"{ind}rt.put({op['into']!r}, _jc)")
        return out
    if name == "permanent":
        return [f"{ind}raise vuka.jobs.Permanent({op['permanent']!r})"]
    if name == "read_uploads":
        c.uses_ctx = True
        return [f"{ind}self.{op['into']} = rt.read_uploads(ctx.uploads({op['read_uploads']!r}))"]
    raise ValueError(op)


def headers_of(r: dict[str, Any], c: Ctx) -> str:
    return "{" + ", ".join(f"{k!r}: rt.s({expr(v, c)})" for k, v in (r.get("headers") or {}).items()) + "}"


def returns_result(body: list[dict[str, Any]]) -> bool:
    for op in body:
        if "result" in op:
            return True
        if "if" in op and (returns_result(op.get("then") or []) or returns_result(op.get("else") or [])):
            return True
    return False


def method(name: str, params: list[str], body: list[dict[str, Any]], c: Ctx, ind: str = "    ") -> list[str]:
    lines = ops(body, c, ind + "    ")
    if returns_result(body):
        lines = [f"{ind}    _result = None"] + lines + [f"{ind}    return _result"]
    if not lines:
        lines = [f"{ind}    pass"]
    sig = ["self", *params]
    if c.uses_ctx:
        sig.append("ctx: vuka.Context")
    return [f"{ind}def {name}({', '.join(sig)}):", *lines, ""]


def ident(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) or keyword.iskeyword(name):
        raise ValueError(f"{name!r} isn't a Python identifier")
    return name


def source_expr(s: dict[str, Any]) -> str:
    """A corpus parameter source as the SDK spells it (vuka.From)."""
    if "arg" in s:
        return f"vuka.From.arg({s['arg']!r})"
    if "form" in s:
        return f"vuka.From.form({s['form']!r})"
    if "field" in s:
        return f"vuka.From.url({s['field']!r})"
    if "visitor" in s:
        return f"vuka.From.visitor({s['visitor']!r})"
    return f"vuka.From.config({s['config']!r})"


def params_kw(params: dict[str, Any] | None) -> str:
    if not params:
        return ""
    inner = ", ".join(f"{k!r}: {source_expr(v)}" for k, v in params.items())
    return f", params={{{inner}}}"


def field_decl(f: dict[str, Any]) -> str:
    name, kind = ident(f["name"]), f["kind"]
    default = f.get("default")
    if kind == "signal":
        of = KINDS.get(f.get("of", "string"), "str")
        return f"    {name}: vuka.State[{of}] = {lit(default)}"
    if kind == "stream":
        key = f.get("key", "id")
        return f"    {name}: vuka.Stream[dict]" if key == "id" else f"    {name}: vuka.Stream(key={key!r})[dict]"
    if kind == "presence":
        return f"    {name}: vuka.Presence(field={f['topic']!r})"
    if kind == "upload":
        opts = {k: f[k] for k in ("accept", "max_size", "max_entries") if k in f}
        args = ", ".join(f"{k}={v!r}" for k, v in opts.items())
        return f"    {name}: vuka.Upload = vuka.Upload({args})"
    if f.get("query"):
        q = f["query"]
        tp = "dict | None" if q.get("one") else "list[dict]"
        one = ", one=True" if q.get("one") else ""
        return f"    {name}: {tp} = vuka.query({q['sql']!r}{params_kw(q.get('params'))}{one})"
    if kind == "any":
        tp = "dict" if isinstance(default, dict) else "list" if isinstance(default, list) else "object"
    else:
        tp = KINDS[kind]
    if default is None:
        default = {"int": 0, "float": 0.0, "string": "", "bool": False, "html": ""}.get(kind)
    if f.get("url"):
        tp = f"vuka.Url[{tp}]"
    if f.get("defer"):
        return f"    {name}: Annotated[{tp}, vuka.defer({f['defer']!r})] = {lit(default)}"
    if "bind" in f:
        return f"    {name}: vuka.Bind[{tp}] = vuka.Bind({lit(default)}, debounce={f['bind']})"
    return f"    {name}: {tp} = {lit(default)}"


def page_source(p: dict[str, Any]) -> str:
    deco = [repr(p["path"])]
    if "key" in p:
        deco.append(f"key={p['key']!r}")
    if p.get("subscribe"):
        deco.append(f"subscribe={p['subscribe']!r}")
    deco.append("layout=" + (repr(tuple(p["layouts"])) if p.get("layouts") else "None"))
    guards = ([gate(p["auth"])] if p.get("auth") else []) + [repr(g) for g in p.get("guards") or []]
    if guards:
        deco.append(f"guards=[{', '.join(guards)}]")
    if p.get("title"):
        deco.append(f"title={p['title']!r}")
    if p.get("route"):
        deco.append(f"name={p['route']!r}")
    if p.get("crumbs"):
        crumbs = [(c["label"], c["href"]) if c.get("href") else c["label"] for c in p["crumbs"]]
        deco.append(f"crumbs={crumbs!r}")
    if p.get("cache"):
        deco.append(f"cache={cache(p['cache'])}")
    if p.get("limit"):
        deco.append(f"limit={limit(p['limit'])}")
    lines = [
        '<script lang="python">',
        "from dataclasses import dataclass",
        "from typing import Annotated",
        "",
        "import vuka",
        "import conf_rt as rt",
        "import conf_app  # noqa: F401 — the guards, endpoints, processors and crons",
        "",
    ]
    forms = []
    for ev in p.get("events") or []:
        if "form" in ev:
            cls = "Form_" + ev["name"]
            forms += ["", "@dataclass", f"class {cls}:"]
            for f in ev["form"]:
                forms.append(f"    {ident(f['name'])}: {KINDS.get(f['kind'], 'object')} = {lit(zero(f['kind']))}")
    lines += forms + ["", "", f"@vuka.live({', '.join(deco)})", f"class {ident(p['name'])}(vuka.Live):"]
    for f in p.get("fields") or []:
        lines.append(field_decl(f))
    for w in p.get("writes") or []:
        kw = params_kw(w.get("params"))
        if w.get("reread"):
            kw += f", reread={list(w['reread'])!r}"
        lines.append(f"    {ident(w['name'])} = vuka.exec({w['sql']!r}{kw})")
    for hook, params in (("mount", []), ("update", []), ("info", ["topic", "data"]), ("on_change", ["changed"])):
        if p.get(hook) or (hook == "on_change" and hook in p):  # an empty on_change still declares it
            lines += method(hook, params, p[hook], Ctx("page"))
    for group, body in (p.get("loads") or {}).items():
        when = next((f["when"] for f in p.get("fields") or [] if f.get("defer") == group and f.get("when")), None)
        kw = f", when={when!r}" if when else ""
        lines += [f"    @vuka.loads({group!r}{kw})", *method("load_" + group, [], body, Ctx("page"))]
    for ev in p.get("events") or []:
        if "form" in ev:
            c = Ctx("page")
            params = ["form: Form_" + ev["name"]]
        else:
            c = Ctx("page", {a["name"]: ident(a["name"]) for a in ev.get("params") or []})
            params = [f"{ident(a['name'])}: {KINDS.get(a['kind'], 'object')}" for a in ev.get("params") or []]
        lines += method(ident(ev["name"]), params, ev.get("do") or [], c)
    if lines[-1].startswith("class "):
        lines.append("    pass")
    lines += ["</script>", "", p["markup"]]
    return "\n".join(lines)


def zero(kind: str) -> Any:
    return {"int": 0, "float": 0.0, "string": "", "bool": False}.get(kind)


def gate(s: str) -> str:
    if s.startswith("perm:"):
        return f"vuka.requires({s[5:]!r})"
    return "vuka.require_user"


def cache(c: dict[str, Any]) -> str:
    args = [f"ttl={c['ttl']!r}"]
    if c.get("tags"):
        args.append(f"tags={c['tags']!r}")
    if c.get("personal"):
        args.append("personal=True")
    return f"vuka.Cache({', '.join(args)})"


def limit(ltd: dict[str, Any]) -> str:
    args = [f"{ltd['rate']!r}"]
    if ltd.get("per"):
        args.append(f"per={_per_seconds(ltd['per'])!r}")
    if ltd.get("burst"):
        args.append(f"burst={ltd['burst']!r}")
    if ltd.get("key"):
        args.append(f"key={ltd['key']!r}")
    if ltd.get("events"):
        args.append("events=True")
    return f"vuka.Limit({', '.join(args)})"


def _per_seconds(per: str) -> float:
    """A Go duration string from the corpus as seconds for vuka.Limit(per=)."""
    import re as _re

    total, n = 0.0, 0.0
    for num, unit in _re.findall(r"([0-9.]+)([a-zµ]+)", per):
        n = float(num)
        total += n * {"h": 3600, "m": 60, "s": 1, "ms": 0.001}.get(unit, 1)
    out = total or n
    return int(out) if out == int(out) else out


def module_source(app: dict[str, Any]) -> str:
    lines = ["from dataclasses import dataclass, field", "", "import vuka", "import conf_rt as rt", ""]
    if app.get("db") is not None:
        lines += ["", 'vuka.db.use("sqlite:///app.db")  # the corpus app\'s seeded database']
    for sec in app.get("config") or []:
        cls = "Config_" + re.sub(r"\W", "_", sec["section"])
        lines += ["", "@dataclass", f"class {cls}:"]
        for name, kind in sec["fields"].items():
            d = (sec.get("defaults") or {}).get(name, zero(kind))
            lines.append(f"    {ident(name)}: {KINDS.get(kind, 'object')} = {lit(d)}")
        lines += ["", f"{cls}_section = vuka.config.section({sec['section']!r}, {cls})"]
    for a in app.get("api") or []:
        extra = f", limit={limit(a['limit'])}" if a.get("limit") else ""
        lines += [
            "",
            f"vuka.api({a['prefix']!r}, cors={a.get('cors')!r}, token_only={bool(a.get('token_only'))!r}{extra})",
        ]
    for g in app.get("guards") or []:
        c = Ctx("guard")
        body = ops(g["do"], c, "    ") or ["    pass"]
        lines += ["", "", "@vuka.guard", f"def {ident(g['name'])}(ctx):", *body]
    for i, ep in enumerate(app.get("endpoints") or []):
        c = Ctx("endpoint")
        body = ops(ep["do"], c, "    ") or ["    return None"]
        kw = ""
        if ep.get("auth"):
            kw += f", auth={gate(ep['auth'])}"
        if ep.get("cache"):
            kw += f", cache={cache(ep['cache'])}"
        if ep.get("limit"):
            kw += f", limit={limit(ep['limit'])}"
        kinds = ep.get("params") or {}
        path_params = [
            f"{ident(n)}: {KINDS.get(kinds.get(n, 'string'), 'str')}"
            for n in re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", ep["path"])
        ]
        sig = ", ".join(["req: vuka.Request", *path_params])
        lines += ["", "", f"@vuka.{ep['method'].lower()}({ep['path']!r}{kw})", f"def endpoint_{i}({sig}):", *body]
    for i, r in enumerate(app.get("raw") or []):
        c = Ctx("raw")
        body = ops(r["do"], c, "    ") or ["    return None"]
        extra = f", limit={limit(r['limit'])}" if r.get("limit") else ""
        lines += ["", "", f"@vuka.raw({r['prefix']!r}{extra})", f"def raw_{i}(req: vuka.RawRequest):", *body]
    for v in app.get("context") or []:
        c = Ctx("context")
        value = expr(v["value"], c)
        count = [f"    rt.put({v['count']!r}, (rt.get({v['count']!r}) or 0) + 1)"] if v.get("count") else []
        sig = "ctx: vuka.Context" if c.uses_ctx else ""
        personal = "(personal=True)" if v.get("personal") else ""
        lines += [
            "",
            "",
            f"@vuka.context_processor{personal}",
            f"def {ident(v['name'])}({sig}) -> dict:",
            *count,
            f"    return {value}",
        ]
    for cr in app.get("crons") or []:
        c = Ctx("cron")
        body = ops(cr["do"], c, "    ") or ["    pass"]
        lines += ["", "", f"@vuka.cron({cr['spec']!r}, name={cr['name']!r})", f"def cron_{ident(cr['name'])}():", *body]
    for j in app.get("jobs") or []:
        c = Ctx("job", {a["name"]: ident(a["name"]) for a in j.get("params") or []})
        body = ops(j["do"], c, "    ") or ["    pass"]
        params = [f"{ident(a['name'])}: {KINDS.get(a['kind'], 'object')}" for a in j.get("params") or []]
        sig = ", ".join([*params, "_job: vuka.jobs.Job"])
        kw = f"name={j['name']!r}"
        for opt in ("queue", "retries", "timeout", "unique"):
            if j.get(opt):
                kw += f", {opt}={j[opt]!r}"
        lines += ["", "", f"@vuka.job({kw})", f"def job_{ident(j['name'])}({sig}):", *body]
    if app.get("users") is not None:
        ident_kw = ", ".join(f"{k}={v!r}" for k, v in (app.get("identity") or {}).items())
        lines += [
            "",
            "",
            f"USERS = {app['users']!r}",
            "",
            "",
            f"@vuka.users({ident_kw})",
            "def load_user(id: str):",
            "    u = USERS.get(id)",
            "    if u is None:",
            "        return None",
            "    return {'id': id, **u}",
        ]
    return "\n".join(lines) + "\n"


def generate(app: dict[str, Any], out: Path) -> Path:
    """Write ``app`` as a Python app under ``out``; return its ``app.py``."""
    out.mkdir(parents=True, exist_ok=True)
    for sub in ("pages", "layouts", "components", "errors"):
        (out / sub).mkdir(exist_ok=True)
    if app.get("db") is not None:
        import sqlite3

        dbp = out / "app.db"
        if dbp.exists():
            dbp.unlink()
        with sqlite3.connect(dbp) as c:
            for q in app["db"].get("seed") or []:
                c.execute(q)
    (out / "conf_rt.py").write_text(RUNTIME.replace("STORE_JSON", repr(json.dumps(app.get("store") or {}))))
    (out / "conf_app.py").write_text(module_source(app))
    for p in app["pages"]:
        (out / "pages" / f"{p['name'].lower()}.vuka.html").write_text(page_source(p))
    for lay in app.get("layouts") or []:
        (out / "layouts" / f"{lay['name']}.vuka.html").write_text(lay["markup"])
    if app.get("head"):
        (out / "layouts" / "head.vuka.html").write_text(app["head"])
    for c in app.get("components") or []:
        (out / "components" / f"{c['name'].lower()}.vuka.html").write_text(c["markup"])
    for status, markup in (app.get("errors") or {}).items():
        (out / "errors" / f"{status}.vuka.html").write_text(markup)
    for name, body in (app.get("files") or {}).items():
        (out / name).write_text(body)
    main = out / "app.py"
    main.write_text(
        f"import vuka\n\nimport conf_app  # noqa: F401\n\nif __name__ == '__main__':\n    vuka.run(name={app['name']!r})\n"
    )
    return main
