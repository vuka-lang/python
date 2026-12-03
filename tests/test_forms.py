"""Forms (vuka-lang/ui#165): ``vuka.Form[T]``, ``vuka.field(...)``, the manifest's form fields,
the form's state in a handler (values, dirty, load, reset), the submit's checked values, the
choices call and the ``forms`` cap."""

from dataclasses import dataclass

import pytest

import vuka
from vuka import VukaError
from vuka._errors import HandlerError
from vuka._worker import Worker

CITIES = {"tz": [("dar", "Dar es Salaam"), ("arusha", "Arusha")], "ke": [("nairobi", "Nairobi")]}


@dataclass
class Signup:
    name: str = vuka.field(label="Full name", validate="max=80")
    email: str = vuka.field(widget="email", validate="email")
    plan: str = vuka.field(widget="radio", choices=[("free", "Free"), ("pro", "Pro")])
    country: str = vuka.field(choices={"tz": "Tanzania", "ke": "Kenya"})
    city: str = vuka.field(depends="country")
    nickname: str | None = vuka.field(help="What we call you")
    agree: bool = vuka.field(
        label="I accept the terms", validate="required", msg={"required": "Accept the terms to continue"}
    )

    def city_choices(self):
        return CITIES.get(self.country, [])


def join_spec():
    @vuka.live("/join")
    class Join(vuka.Live):
        signup: vuka.Form[Signup]
        count: int = 0
        seen: list = []

        def save(self, form: Signup):
            if form.email == "taken@example.com":
                raise vuka.Invalid(email="That email address is already registered")
            self.seen = [form.name, form.nickname, form.agree]
            self.count += 1

        def edit(self):
            self.signup.load(
                {"name": "Ann", "email": "ann@example.com", "plan": "pro", "country": "ke", "city": "nairobi"}
            )

        def discard(self):
            self.signup.reset()

        def suggest(self):
            self.signup.name = "Server"

        def status(self):
            s = self.signup
            self.seen = [s.dirty, s.changed, s.touched, s.errors, s.valid, s.submitted, s.saved]

    return Join.__vuka__


SIGNUP_MANIFEST = {
    "kind": "form",
    "form": {
        "type": "Signup",
        "fields": [
            {"name": "name", "kind": "string", "label": "Full name", "validate": "max=80"},
            {"name": "email", "kind": "string", "widget": "email", "validate": "email"},
            {"name": "plan", "kind": "string", "widget": "radio",
             "choices": [{"value": "free", "label": "Free"}, {"value": "pro", "label": "Pro"}]},
            {"name": "country", "kind": "string",
             "choices": [{"value": "tz", "label": "Tanzania"}, {"value": "ke", "label": "Kenya"}]},
            {"name": "city", "kind": "string", "choices_call": True, "depends": ["country"]},
            {"name": "nickname", "kind": "string", "optional": True, "help": "What we call you"},
            {"name": "agree", "kind": "bool", "label": "I accept the terms", "validate": "required",
             "msg": {"required": "Accept the terms to continue"}},
        ],
    },
}  # fmt: skip

VALUES = {
    "name": "Ann",
    "email": "ann@example.com",
    "plan": "free",
    "country": "tz",
    "city": "dar",
    "nickname": None,
    "agree": True,
}


def engine_form(values=None, **status):
    """A form field's value as the engine sends it."""
    out = {"values": dict(values or VALUES), "dirty": False, "changed": [], "touched": [], "errors": {}, "valid": True,
           "submitted": False, "saved": False}  # fmt: skip
    out.update(status)
    return out


def test_form_in_the_manifest():
    c = join_spec().manifest()
    assert c["state"]["signup"] == SIGNUP_MANIFEST
    assert c["state"]["count"] == {"kind": "int"}
    assert sorted(c["events"]) == ["discard", "edit", "save", "status", "suggest"]


def test_form_state_in_a_handler():
    spec = join_spec()
    inst = spec.new({"signup": engine_form(dirty=True, changed=["name"], touched=["name"], errors={"email": "Enter an email"},
                                           valid=False)}, "event")  # fmt: skip
    s = inst.signup
    assert isinstance(s, vuka.FormState) and isinstance(s.values, Signup)
    assert (s.name, s.values.nickname, s.agree) == ("Ann", None, True)
    assert (s.dirty, s.changed, s.touched, s.errors, s.valid) == (
        True,
        ["name"],
        ["name"],
        {"email": "Enter an email"},
        False,
    )
    with pytest.raises(AttributeError, match="no field 'emial'"):
        s.emial  # noqa: B018
    with pytest.raises(AttributeError, match="the engine's"):
        s.dirty = False
    # an instance without the engine's state: the form's fields empty
    blank = spec.new({}, "mount").signup
    assert blank.values == Signup(name="", email="", plan="", country="", city="", nickname=None, agree=False)


def test_submit_gets_the_checked_values():
    w = Worker({"Join": join_spec()})
    st = {"count": 0, "seen": [], "signup": engine_form()}
    r = w.handle("event", {"component": "Join", "session": "s", "state": st, "event": "save", "args": [VALUES]})
    assert r["state"]["count"] == 1 and r["state"]["seen"] == ["Ann", None, True]
    # the form as it was: values sent back, no op
    assert r["state"]["signup"] == {"values": VALUES}
    # the handler's field errors: the state as sent
    taken = dict(VALUES, email="taken@example.com")
    r = w.handle("event", {"component": "Join", "state": st, "event": "save", "args": [taken]})
    assert r == {"state": st, "errors": {"email": ["That email address is already registered"]}}


def test_load_reset_and_writes():
    w = Worker({"Join": join_spec()})
    st = {"count": 0, "seen": [], "signup": engine_form()}
    r = w.handle("event", {"component": "Join", "state": st, "event": "edit", "args": []})
    assert r["state"]["signup"] == {
        "op": "load",
        "values": {"name": "Ann", "email": "ann@example.com", "plan": "pro", "country": "ke", "city": "nairobi",
                   "nickname": None, "agree": False},
    }  # fmt: skip
    r = w.handle("event", {"component": "Join", "state": st, "event": "discard", "args": []})
    assert r["state"]["signup"] == {"op": "reset", "values": VALUES}
    r = w.handle("event", {"component": "Join", "state": st, "event": "suggest", "args": []})
    assert r["state"]["signup"] == {"values": dict(VALUES, name="Server")}
    st["signup"] = engine_form(dirty=True, changed=["email"], saved=True)
    r = w.handle("event", {"component": "Join", "state": st, "event": "status", "args": []})
    assert r["state"]["seen"] == [True, ["email"], [], {}, True, False, True]


def test_choices_call():
    w = Worker({"Join": join_spec()})
    r = w.handle("choices", {"component": "Join", "session": "s", "state": {}, "form": "signup", "field": "city",
                             "values": dict(VALUES, country="tz")})  # fmt: skip
    assert r == {"choices": [{"value": "dar", "label": "Dar es Salaam"}, {"value": "arusha", "label": "Arusha"}]}
    r = w.handle("choices", {"component": "Join", "form": "signup", "field": "city", "values": {"country": "xx"}})
    assert r == {"choices": []}
    for params, match in [
        ({"form": "count", "field": "city", "values": {}}, "no form field 'count'"),
        ({"form": "signup", "field": "plan", "values": {}}, "gives no choices of its own"),
        ({"form": "signup", "field": "city", "values": []}, "values must be an object"),
    ]:
        with pytest.raises(HandlerError, match=match):
            w.handle("choices", {"component": "Join", **params})


@pytest.mark.parametrize(
    "decl, match",
    [
        ("when: object = vuka.field()", "a str, int, float, bool or list"),
        ("ok: bool | None = vuka.field()", "a bool is never optional"),
        ("tags: list[str] | None = vuka.field()", "a list is optional already"),
        ("a: str = vuka.field(depends='b')", "depends on 'b'"),
        ("a: bool = vuka.field(choices=['x'])", "a bool has no choices"),
        ("_a: str = vuka.field()", "starts with a letter"),
    ],
)
def test_form_declaration_errors(decl, match):
    ns = {"dataclass": dataclass, "vuka": vuka}
    exec(f"@dataclass\nclass F:\n    {decl}\n", ns)  # noqa: S102
    form = ns["F"]
    with pytest.raises(VukaError, match=match):

        @vuka.live("/")
        class P(vuka.Live):
            f: vuka.Form[form]


def test_field_and_form_argument_errors():
    with pytest.raises(VukaError, match="a dataclass"):
        vuka.Form[int]
    with pytest.raises(VukaError, match="twice"):
        vuka.field(choices=["a", "a"])
    with pytest.raises(VukaError, match="messages by rule"):
        vuka.field(msg={"required": 1})
    with pytest.raises(VukaError, match="takes no default"):

        @vuka.live("/")
        class P(vuka.Live):
            f: vuka.Form[Signup] = "x"  # type: ignore[assignment]


def test_both_choices_kinds_refused():
    @dataclass
    class F:
        city: str = vuka.field(choices=["a"])

        def city_choices(self):
            return []

    with pytest.raises(VukaError, match="not both"):

        @vuka.live("/")
        class P(vuka.Live):
            f: vuka.Form[F]


def test_forms_cap():
    from vuka._app import App

    spec = join_spec()

    class Page:
        pass

    page = Page()
    page.spec = spec
    assert "forms" in App(name="app", pages=[page], components={}, manifest={}).caps()


def test_configure_forms(monkeypatch):
    from vuka import _forms

    monkeypatch.setattr(_forms, "forms_config", None)
    vuka.configure_forms(messages={"sw": {"form.problem": "Kuna tatizo"}}, browser_checks=True)
    assert _forms.forms_config == {"messages": {"sw": {"form.problem": "Kuna tatizo"}}, "browser_checks": True}
    with pytest.raises(VukaError, match="every key and text a string"):
        vuka.configure_forms(messages={"sw": {"form.problem": ""}})
