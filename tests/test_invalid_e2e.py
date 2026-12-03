"""vuka.Invalid against the real engine: a register form refusing a duplicate email.

Runs when the engine and the compiler are found as vuka.run() finds them;
skipped otherwise (the requires_engine mark).
"""

import vuka
import vuka.testing

pytestmark = vuka.testing.requires_engine

REGISTER = """<script lang="python">
from dataclasses import dataclass

import vuka


@dataclass
class Signup:
    email: str
    name: str = ""


@vuka.live("/")
class Register(vuka.Live):
    emails: list = ["taken@example.com"]
    count: int = 1

    def save(self, form: Signup):
        self.count += 100  # dropped: Invalid keeps the state the engine sent
        if form.email in self.emails:
            raise vuka.Invalid(email="That email address is already registered", _="Please fix the form")
        self.emails = self.emails + [form.email]
        self.count = len(self.emails)
</script>

<section class="register">
  <form onSubmit={save}>
    <label for="email">Email</label>
    <input type="email" name="email" id="email"/>
    <input name="name"/>
    <button>Create account</button>
  </form>
  <p class="count">{count}</p>
</section>
"""


def test_duplicate_email_shows_field_errors(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(REGISTER)
    with vuka.testing.start(tmp_path, name="register") as app, app.join("/") as live:
        live.submit({"email": "taken@example.com", "name": "Ann"})
        live.expect("That email address is already registered")
        assert live.find("#register-save-summary li").text == "Please fix the form"
        link = live.find('#register-save-summary a[href="#email"]')
        assert link is not None and link.text == "That email address is already registered"
        assert live.find("#email-error").text.endswith("That email address is already registered")
        email = live.find("input#email")
        assert email.attr("aria-invalid") == "true" and email.attr("aria-describedby") == "email-error"
        assert live.find("form").attr("data-vk-form") == "register-save"
        assert live.find("p.count").text == "1"  # the state unchanged

        live.submit({"email": "new@example.com", "name": "Ann"})
        live.expect('<p class="count">2</p>')
        assert live.find("#register-save-summary") is None
        assert live.find("#email-error") is None
        assert live.find("input#email").attr("aria-invalid") is None
        assert live.find("form").attr("data-vk-form") is None
