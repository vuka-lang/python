"""vuka.Form against the real engine: a register form checked as the visitor goes, its errors shown,
emptied on success, its city's choices following its country.

Runs when the engine and the compiler are found as vuka.run() finds them;
skipped otherwise (the requires_engine mark).
"""

import vuka
import vuka.testing

pytestmark = vuka.testing.requires_engine

JOIN = """<script lang="python">
from dataclasses import dataclass

import vuka

CITIES = {"tz": [("dar", "Dar es Salaam"), ("arusha", "Arusha")], "ke": [("nairobi", "Nairobi")]}


@dataclass
class Signup:
    name: str = vuka.field(label="Full name", validate="max=80")
    email: str = vuka.field(widget="email", validate="email")
    plan: str = vuka.field(widget="radio", choices=[("free", "Free"), ("pro", "Pro")])
    country: str = vuka.field(choices={"tz": "Tanzania", "ke": "Kenya"})
    city: str = vuka.field(depends="country")
    nickname: str | None = vuka.field(help="What we call you")
    agree: bool = vuka.field(label="I accept the terms", validate="required", msg={"required": "Accept the terms to continue"})

    def city_choices(self):
        return CITIES.get(self.country, [])


@vuka.live("/")
class Join(vuka.Live):
    signup: vuka.Form[Signup]
    names: list = []

    def save(self, form: Signup):
        if form.email == "taken@example.com":
            raise vuka.Invalid(email="That email address is already registered")
        self.names = self.names + [f"{form.name}/{form.nickname}/{form.city}"]

    def edit(self):
        self.signup.load({"name": "Ann", "email": "ann@example.com", "country": "ke", "city": "nairobi", "agree": True})
</script>

<main class="join">
  <ui.Form for={signup} onSubmit={save} submitLabel="Join"/>
  <p class="names">{names}</p>
  <p class="dirty">{signup.dirty}</p>
  <button class="edit" onClick={edit}>Edit</button>
</main>
"""  # noqa: E501

FILLED = {
    "name": "Ann",
    "email": "ann@example.com",
    "plan": "free",
    "country": "tz",
    "city": "arusha",
    "nickname": "",
    "agree": "true",
}


def handlers(live):
    form = live.find("form#signup")
    assert form is not None, live.html
    return {ev: form.attr(f"data-vk-on-{ev}") for ev in ("submit", "focusout", "change")}


def test_register_form(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(JOIN)
    with vuka.testing.start(tmp_path, name="join") as app, app.join("/") as live:
        on = handlers(live)
        assert live.find("label[for=signup-name]").text == "Full name"
        assert live.find("input#signup-email").attr("type") == "email"
        assert live.find("#signup-nickname-hint").text == "What we call you"

        # live validation: leaving the email with "bad" in it shows its error
        live.event(on["focusout"], event="focusout", form={"email": "bad", "_vk_used": "email"})
        live.expect("Enter an email address in the correct format, like name@example.com")
        assert live.find("input#signup-email").attr("aria-invalid") == "true"
        assert live.find("p.dirty").text == "true"

        # the city's choices follow the country (the dataclass's city_choices)
        live.event(on["change"], event="change", form={"country": "tz", "_vk_used": "country"})
        assert [o.attr("value") for o in live.find_all("select#signup-city option")] == ["", "dar", "arusha"]

        # an empty submit: every error and the summary; the handler not run
        live.submit({"_vk_seq": "5"}, on["submit"])
        live.expect("There is a problem")
        live.expect("Enter full name")
        live.expect("Accept the terms to continue")
        assert live.find("p.names").text == "[]"

        # the handler's own error, at its field
        live.submit(dict(FILLED, email="taken@example.com"), on["submit"])
        link = live.find('#signup-summary a[href="#signup-email"]')
        assert link is not None and link.text == "That email address is already registered"
        assert live.find("p.names").text == "[]"

        # success: the handler gets the checked values (an empty nickname is None), the form empties
        live.submit(FILLED, on["submit"])
        live.expect('["Ann/None/arusha"]')
        assert live.find("#signup-summary li") is None
        assert live.find("input#signup-name").attr("value") == ""
        assert live.find("input#signup-agree").attr("checked") is None

        # a load: the record's values in every field
        live.click("edit")
        assert live.find("input#signup-name").attr("value") == "Ann"
        assert live.find("input#signup-agree").attr("checked") is not None
        assert live.find("form#signup").attr("data-vk-gen") is not None
        assert live.find("p.dirty").text == "false"


def test_register_form_posted_without_script(tmp_path, monkeypatch):
    from vuka import _forms

    monkeypatch.setattr(_forms, "forms_config", None)
    (tmp_path / "pages").mkdir()
    page_src = JOIN.replace(
        "@dataclass\nclass Signup:",
        'vuka.configure_forms(messages={"sw": {"form.problem": "Kuna tatizo"}})\n\n\n@dataclass\nclass Signup:',
    )
    (tmp_path / "pages" / "index.vuka.html").write_text(page_src)
    with vuka.testing.start(tmp_path, name="join") as app:
        page = app.get("/")
        hidden = {i.attr("name"): i.attr("value") for i in page.find_all("form#signup input[type=hidden]")}
        assert "_vk_form" in hidden and "_vk_fields" in hidden
        import urllib.error
        import urllib.parse
        import urllib.request

        def post(fields, lang=None):
            data = urllib.parse.urlencode({**hidden, **fields}).encode()
            req = urllib.request.Request(app.url("/"), data=data, method="POST")
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
            if lang:
                req.add_header("Accept-Language", lang)

            class NoRedirect(urllib.request.HTTPRedirectHandler):
                def redirect_request(self, *a, **k):
                    return None

            try:
                res = urllib.request.build_opener(NoRedirect).open(req, timeout=10)
                return res.status, res.headers.get("Location"), res.read().decode()
            except urllib.error.HTTPError as e:
                return e.code, e.headers.get("Location"), e.read().decode()

        code, _, body = post(dict(FILLED, agree=""))
        assert code == 422, body
        assert "Accept the terms to continue" in body and "<title>Error: " in body
        code, _, body = post(dict(FILLED, agree=""), "sw")
        assert code == 422 and "Kuna tatizo" in body, body
        code, loc, _ = post(FILLED)
        assert code == 303 and loc == "/"
