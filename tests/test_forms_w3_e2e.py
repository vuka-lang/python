"""Forms in stream rows, form outcome chains, file fields, clean methods and
dates, end to end (vuka-lang/vuka#825, #827, #807). Each test is the Python
twin of vuka/embed form_test.go's of the same name, with the same markup and
the same requests: the engine renders and checks the form, the SDK declares
it and runs the handlers."""

import re
import urllib.error
import urllib.parse
import urllib.request
import uuid

import pytest
from conftest import compiler_has_kit

import vuka
import vuka.testing

pytestmark = vuka.testing.requires_engine

needs_row_forms = pytest.mark.skipif(not compiler_has_kit("ui.RowForm"), reason="the vuka compiler's ui kit has no ui.RowForm")
needs_outcome_chains = pytest.mark.skipif(
    not compiler_has_kit("ui.Form", "onSuccess", "chain"), reason="the vuka compiler's ui kit takes no chain for ui.Form's onSuccess"
)


def serve(tmp_path, name, src):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / f"{name}.vuka.html").write_text(src)
    return vuka.testing.start(tmp_path, name=name)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _open(req):
    try:
        res = urllib.request.build_opener(_NoRedirect).open(req, timeout=10)
        return res.status, res.headers.get("Location"), res.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Location"), e.read().decode()


def hidden(page):
    """A no-script form's hidden fields, as form_test.go's hiddenRE reads them."""
    return {i.attr("name"): i.attr("value") or "" for i in page.find_all("input[type=hidden]")}


def post_form(app, path, page, fields):
    """form_test.go's postForm: the page's hidden fields and ``fields``, posted as a browser without script does."""
    data = urllib.parse.urlencode({**hidden(page), **fields}, doseq=True).encode()
    req = urllib.request.Request(app.url(path), data=data, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    return _open(req)


TASKS = """<script lang="python">
from dataclasses import dataclass

import vuka


@dataclass
class Task:
    id: int
    name: str


@dataclass
class RenameForm:
    name: str = vuka.field(validate="required")


@vuka.live("/tasks")
class Tasks(vuka.Live):
    list: vuka.Stream[Task]
    rename: vuka.RowForm[RenameForm]
    last: str = ""

    def mount(self):
        self.list.insert(Task(1, "one"), Task(2, "two"))

    def save_name(self, id: int, f: RenameForm):
        if f.name == "taken":
            raise vuka.Invalid(name="That name is taken")
        self.last = f"{id}={f.name}"
</script>
<main>
  <p class="last">{last}</p>
  <ul>
    for _, t := range list.Rows() {
      <li key={t.id}>
        <ui.RowForm form="rename" values={t} key={t.id} onSubmit={save_name(t.id)} submitLabel="Save"/>
      </li>
    }
  </ul>
</main>
"""


# TestFormInStreamRows: a form in a stream row is built from the row's record
# at each render, checked as it is submitted.
@needs_row_forms
def test_form_in_stream_rows(tmp_path):
    with serve(tmp_path, "tasks", TASKS) as app:
        page = app.get("/tasks")
        for want in ('value="one"', 'value="two"', "data-vk-row-form"):
            assert want in page.html, page.html
        with app.join("/tasks") as live:

            def submit(name):
                return live.event(
                    f"{live.instance}:vkrow~rename~save_name",
                    2,
                    event="submit",
                    form={"name": name, "_vk_form": "rename-form-2", "_vk_row": "2"},
                )

            got = submit("")
            assert "2=" not in live.find(".last").text, got
            got = submit("taken")
            assert "That name is taken" in str(got), got
            submit("Zed")
            assert live.find(".last").text == "2=Zed"


@needs_row_forms
def test_row_forms_in_the_manifest(tmp_path):
    from vuka._app import load_app
    from vuka._ir import CliCompiler
    from vuka._run import _binary

    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "tasks.vuka.html").write_text(TASKS)
    app = load_app(tmp_path / "pages", CliCompiler(_binary("VUKA_BIN", None, "vuka")))
    comp = app.manifest["components"][0]
    assert comp["row_forms"] == {"rename": {"type": "RenameForm", "fields": [{"name": "name", "kind": "string", "validate": "required"}]}}
    assert "rename" not in comp["state"]
    assert "forms" in app.caps()


JOIN = """<script lang="python">
from dataclasses import dataclass

import vuka


@dataclass
class Signup:
    name: str = vuka.field(label="Full name")
    email: str = vuka.field(widget="email", validate="email")


@vuka.live("/join")
class Join(vuka.Live):
    form: vuka.Form[Signup]

    def save(self, f: Signup):
        pass
</script>
<main>
  <ui.Form for={form} onSubmit={save} onSuccess={ui.JS.Hide(ui.Sel("#dialog"))} onError={ui.JS.Show(ui.Sel("#help"))}/>
</main>
"""


# TestFormOutcomeChains: a form's onSuccess, onError and onInvalid are ui.JS
# chains the browser runs after a submit.
@needs_outcome_chains
def test_form_outcome_chains(tmp_path):
    with serve(tmp_path, "join", JOIN) as app:
        page = app.get("/join").html
        for want in ("data-vk-js-vksuccess=", "data-vk-js-vkerror=", "#dialog", "#help"):
            assert want in page, page


PHOTOS = """<script lang="python">
from dataclasses import dataclass

import vuka


@dataclass
class PhotoForm:
    caption: str = vuka.field()
    avatar: vuka.FormFile | None = vuka.field(accept="image/*,.txt", max_size=1024, validate="required")


@vuka.live("/photos")
class Photos(vuka.Live):
    form: vuka.Form[PhotoForm]
    saved: str = ""

    def save(self, f: PhotoForm):
        body = f.avatar.read().decode()
        self.saved = f"{f.caption}|{f.avatar.name}|{f.avatar.size}|{f.avatar.type}|{body}"
        self.navigate("/photos?saved=" + urllib.parse.quote(self.saved))
</script>
<ui.Form for={form} onSubmit={save}/>
"""


def multipart(fields, files):
    boundary = uuid.uuid4().hex
    out = []
    for k, v in fields.items():
        out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    for k, (fname, data) in files.items():
        out.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{fname}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n".encode()
            + data
            + b"\r\n"
        )
    out.append(f"--{boundary}--\r\n".encode())
    return b"".join(out), f"multipart/form-data; boundary={boundary}"


# TestFormFileField: a file field is a form's own: the browser sends it ahead,
# or without script with the post, and the submit's event reads it.
def test_form_file_field(tmp_path):
    src = PHOTOS.replace("import vuka\n", "import urllib.parse\n\nimport vuka\n", 1)
    with serve(tmp_path, "photos", src) as app:
        page = app.get("/photos")
        for want in ('type="file"', 'accept="image/*,.txt"', 'name="_vk_upload.avatar"'):
            assert want in page.html, page.html

        def post(caption, data):
            body, ctype = multipart({**hidden(page), "caption": caption}, {"_vk_file.avatar": ("note.txt", data)} if data else {})
            req = urllib.request.Request(app.url("/photos"), data=body, method="POST")
            req.add_header("Content-Type", ctype)
            return _open(req)

        status, _, out = post("hello", None)
        assert status == 422, out
        page = app.get("/photos")
        status, loc, out = post("hello", b"file bytes")
        assert status == 303, out
        assert "hello|note.txt|10|text/plain; charset=utf-8|file bytes" in urllib.parse.unquote(loc)


REGISTER = """<script lang="python">
from dataclasses import dataclass

import vuka

TAKEN = {"taken@example.com"}


@dataclass
class RegisterForm:
    email: str = vuka.field(widget="email", validate="email")
    password: str = vuka.field(widget="password")

    def clean_email(self, live: bool = False):
        if not live and self.email in TAKEN:
            return "That email address is already registered"

    def clean(self):
        if self.password == self.email:
            return {"password": "Choose a password that isn't your email"}
        if self.password == "password1":
            return {"": "That password is too common"}


@vuka.live("/register")
class Register(vuka.Live):
    form: vuka.Form[RegisterForm]
    count: int = 0

    def save(self, f: RegisterForm):
        self.count += 1
</script>
<main><p class="count">{count}</p><ui.Form for={form} onSubmit={save}/></main>
"""


# TestFormCleanMethods: clean_<field> and clean are the form's checks after
# its rules; their errors land at their fields and the summary.
def test_form_clean_methods(tmp_path):
    with serve(tmp_path, "register", REGISTER) as app:
        page = app.get("/register")

        def post(email, pw):
            return post_form(app, "/register", page, {"email": email, "password": pw})

        status, _, body = post("taken@example.com", "longenough")
        assert status == 422 and "That email address is already registered" in body, body
        status, _, body = post("ann@example.com", "ann@example.com")
        assert status == 422 and "Choose a password that isn&#39;t your email" in body, body
        status, _, body = post("ann@example.com", "password1")
        assert status == 422 and "That password is too common" in body and "There is a problem" in body, body
        # a field failing its rules is never asked: the rule's message shows
        status, _, body = post("bad", "longenough")
        assert status == 422 and "Enter an email address in the correct format" in body, body
        assert "already registered" not in body
        status, _, body = post("ann@example.com", "longenough")
        assert status in (200, 303), body


# TestFormCleanLiveFlag: the clean call as the engine sends it — while the
# visitor types (live) the slow check passes; on submit it answers.
def test_form_clean_live_flag():
    from vuka._forms import clean, form_spec
    from vuka._live import build_spec

    ns = {}
    exec(REGISTER.split("</script>")[0].split('<script lang="python">')[1].replace("@vuka.live(\"/register\")", ""), ns)
    spec = build_spec(ns["Register"], None, None, None)
    spec.name = "Register"

    class W:
        def _spec(self, params):
            return spec

    params = {"component": "Register", "form": "form", "field": "email", "values": {"email": "taken@example.com", "password": "x"}}
    assert clean(W(), params) == {"errors": {"email": ["That email address is already registered"]}}
    assert clean(W(), dict(params, live=True)) == {"errors": {}}
    with pytest.raises(Exception, match="no clean_password"):
        clean(W(), dict(params, field="password"))
    assert form_spec("Register", "form", ns["RegisterForm"]).manifest()["fields"][0]["clean"] is True


BOOKING = """<script lang="python">
import datetime
from dataclasses import dataclass

import vuka


@dataclass
class BookingForm:
    day: datetime.date = vuka.field()
    starts: datetime.datetime | None = vuka.field()


@vuka.live("/booking")
class Booking(vuka.Live):
    form: vuka.Form[BookingForm]
    taken: str = ""

    def mount(self):
        self.form.load(day=datetime.date(2026, 12, 25))

    def book(self, f: BookingForm):
        self.taken = f.day.strftime("%Y-%m-%d")
        if f.starts is not None:
            self.taken += " " + f.starts.strftime("%H:%M")
        self.navigate("/booked?" + self.taken)
</script>
<ui.Form for={form} onSubmit={book}/>
"""


# TestFormDates: a date is a datetime field: its control is a date's, empty is
# None for an optional one, and the handler gets dates.
def test_form_dates(tmp_path):
    with serve(tmp_path, "booking", BOOKING) as app:
        page = app.get("/booking")
        for want in ('type="date"', 'value="2026-12-25"', 'type="datetime-local"'):
            assert want in page.html, page.html
        status, loc, body = post_form(app, "/booking", page, {"day": "2026-12-31", "starts": "2026-12-31T18:30"})
        assert status == 303 and urllib.parse.unquote(loc) == "/booked?2026-12-31 18:30", body
        page = app.get("/booking")
        status, loc, body = post_form(app, "/booking", page, {"day": "2027-01-02", "starts": ""})
        assert status == 303 and urllib.parse.unquote(loc) == "/booked?2027-01-02", body
        page = app.get("/booking")
        status, _, body = post_form(app, "/booking", page, {"day": "someday"})
        assert status == 422, body


@pytest.mark.parametrize(
    "decl,why",
    [
        ('caption: str = vuka.field(accept="image/*")', "a file field's"),
        ('when: datetime.date = vuka.field(widget="week")', "date, datetime-local or time"),
    ],
)
def test_form_field_declarations(tmp_path, decl, why):
    src = PHOTOS.replace('caption: str = vuka.field()', decl).replace("import vuka\n", "import datetime\nimport urllib.parse\n\nimport vuka\n", 1)
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "photos.vuka.html").write_text(src)
    with pytest.raises(vuka.VukaError, match=re.escape(why)):
        vuka.testing.start(tmp_path, name="photos")
