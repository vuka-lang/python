# Forms

[[toc]]

A sign-up form, an order's shipping address, a post's editor: a form
collects what a visitor types, checks it, shows what's wrong next to each
field, and hands your code the result once it's right. In vuka a form is a
dataclass. The engine keeps it while the visitor works — binding what is
sent, checking the declared rules as the visitor goes, keeping what was
typed, the error summary and whether anything changed — and calls your
submit handler **only once every rule passes**, with the checked values as
an instance of your dataclass.

<!-- docs:context
from dataclasses import dataclass

import vuka

CITIES = {"tz": [("dar", "Dar es Salaam"), ("aru", "Arusha")], "ke": [("nbo", "Nairobi")]}


class Users:
    def exists(self, email: str) -> bool:
        return email == "taken@example.com"

    def create(self, form) -> None:
        pass


@vuka.provide
def users() -> Users:
    return Users()


def current_profile() -> dict:
    return {"name": "Ada", "email": "ada@example.com"}
-->

```vuka-html
<!-- pages/join.vuka.html -->
<script lang="python">
from dataclasses import dataclass

import vuka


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


@vuka.live("/join")
class Join(vuka.Live):
    signup: vuka.Form[Signup]
    joined: str = ""

    def save(self, form: Signup, users: Users):
        if users.exists(form.email):
            raise vuka.Invalid(email="That email address is already registered")
        users.create(form)
        self.joined = form.name
</script>

<main>
  if joined {
    <p class="done">Welcome, {joined}!</p>
  }
  <ui.Form for={signup} onSubmit={save} submitLabel="Join"/>
</main>
```

`<ui.Form for={signup}/>` with nothing between its tags renders every
field of `Signup` and a submit button. The visitor sees `Full name`
checked against its 80-character limit as they type, a city list that
follows the chosen country, and the summary of errors at the top of the
form when a submit is refused. `save` runs only with a valid `Signup`.

## Declaring fields

**What is required follows the type.** A plain `str`, `int` or `float`
must be filled. `T | None` may stay empty and arrives as `None`. A `bool`
is a checkbox: unticked is `False`, and `validate="required"` makes ticking
it a must. A `list[str]` is a checkbox per choice.

`vuka.field(...)` says how a field shows and what it checks:

| option | what it does |
|---|---|
| `label` | the field's label; otherwise its name in words (`nickname` → "Nickname") |
| `help` | a hint shown under the control |
| `placeholder` | the control's placeholder |
| `widget` | the control: `textarea`, `radio`, `password`, `email`, `numeric`, … |
| `autocomplete` | the control's `autocomplete` attribute |
| `validate` | rules, comma-separated: `required`, `min=n`, `max=n`, `len=n`, `email`, `oneof=a b` |
| `msg` | a rule's own message: `{"required": "Accept the terms to continue"}` |
| `choices` | the values: a list, `(value, label)` pairs, `(value, label, group)` triples, or a dict |
| `depends` | the fields a `<field>_choices` method follows (see below) |
| `accept`, `max_size` | a file field's: the types it takes (`"image/*,.pdf"`) and its largest size in bytes (10 MiB by default) |
| `default`, `default_factory` | as on a dataclass field |

**Dates** are `datetime.date`, `datetime.datetime` or `datetime.time`
fields: a date control, a date and time (`datetime-local`), or a time,
holding `2026-12-08`, `2026-12-08T14:30` or `14:30`; `widget=` picks another
of the three. `T | None` may stay empty.

**Files** are `vuka.FormFile | None` fields. The browser sends the file
ahead, with a progress bar, or posts it with the form without script; the
form keeps it while the visitor fixes other fields. The submit's handler
reads it — `f.avatar.name`, `.size`, `.type`, `.read()`, `.open()` — and
the file is consumed when the handler succeeds. `validate="required"` asks
for one; with none the field is `None`.

```python
@dataclass
class Photo:
    caption: str = vuka.field()
    avatar: vuka.FormFile | None = vuka.field(accept="image/*", max_size=2_000_000, validate="required")
```

### Choices that depend on other fields

A method named `<field>_choices` on the dataclass gives that field's
choices from the form's current values. Above, `city_choices` reads
`self.country`, so the city list changes as the country does; the engine
asks for it when it needs it. `depends="country"` names the fields it
follows, so a browser without script still gets the right list after
posting.

## Placing the fields yourself

Between `<ui.Form>`'s tags the markup is yours. `<ui.Field
for={signup.email}/>` renders one whole field — label, control, help and
error:

```vuka-html
<ui.Form for={signup} onSubmit={save} submitLabel="Join">
  <div class="row">
    <ui.Field for={signup.name}/>
    <ui.Field for={signup.email}/>
  </div>
  <ui.Field for={signup.agree}/>
</ui.Form>
```

## The form in handlers and templates

In a handler, `self.signup` is the form's state:

| member | what it is |
|---|---|
| `values` | the current values, a `Signup`; `self.signup.email` reads and writes one directly |
| `dirty` | whether anything differs from what was loaded |
| `changed`, `touched` | the names of the fields changed, and those the visitor has visited |
| `errors` | field name → message |
| `valid`, `submitted`, `saved` | whether every rule passes, whether a submit was made, whether one succeeded |
| `load(record)` | fill the form from a dict, a dataclass or an object: the values it edits and compares with |
| `reset()` | back to what was loaded |

Templates read the same: `{signup.values.email}`, `if signup.dirty { … }`.

To edit an existing record, load it in `mount`:

<!-- docs:app edit -->
```vuka-html
<!-- pages/index.vuka.html -->
<script lang="python">
from dataclasses import dataclass

import vuka


@dataclass
class Profile:
    name: str = vuka.field(validate="max=80")
    email: str = vuka.field(widget="email", validate="email")


@vuka.live("/")
class EditProfile(vuka.Live):
    profile: vuka.Form[Profile]

    def mount(self):
        self.profile.load(current_profile())

    def save(self, form: Profile):
        self.profile.load(form)  # what was saved is the new baseline
</script>

<main>
  if profile.dirty {
    <p class="unsaved">Unsaved changes</p>
  }
  <ui.Form for={profile} onSubmit={save} submitLabel="Save"/>
</main>
```

**On success** the form empties, unless the handler loaded or reset it, as
`save` does here.

## Errors only your code can find

Some checks need your data: an email already registered, a username
taken. Raise `vuka.Invalid` from the submit handler with a message per
field:

```python
raise vuka.Invalid(email="That email address is already registered")
```

- Each keyword names a field (a control's `name`) with its message: a
  string, or a list of which the field shows the first.
- `_` is a message for the form as a whole:
  `vuka.Invalid(email="Taken", _="Please fix the form")`.
- A mapping takes names that aren't identifiers:
  `vuka.Invalid({"address.city": "Enter a city"})`.
- Returning `vuka.Invalid(...)` instead of raising it works the same.

**The page's state doesn't change** when a handler answers with field
errors: whatever it set on `self` before raising is dropped. Only a
form's submit handler takes field errors; from any other handler,
`vuka.Invalid` fails the call with the code `invalid`.

### Checks of the form's own: `clean`

A check that belongs to the form rather than to one submit lives on the
dataclass. `clean_<field>(self, live=False)` checks a field once its rules
passed; `clean(self)` checks the form as a whole, after every field's. Each
returns nothing when the form passes, a message (or a list of them) when it
doesn't, and `clean` may return `{field: message}`, `""` for the form's
summary. They run on every submit, and as the visitor goes: `live` is
`True` then, so a check that is slow or reaches outside may pass and answer
on submit.

```python
@dataclass
class Account:
    email: str = vuka.field(widget="email", validate="email")
    password: str = vuka.field(widget="password")

    def clean_email(self, live=False):
        if not live and self.email in TAKEN:
            return "That email address is already registered"

    def clean(self):
        if self.password == self.email:
            return {"password": "Choose a password that isn't your email"}
```

### On a plain form

`vuka.Invalid` works on an ordinary `<form>` too, with no `vuka.Form`
field. The page shows the errors the same way — each message before its
control, the control marked invalid, the summary at the top of the form,
where focus moves — and the markup needs nothing for it:

<!-- docs:app plain -->
```vuka-html
<!-- pages/index.vuka.html -->
<script lang="python">
from dataclasses import dataclass

import vuka


@dataclass
class Register:
    email: str


@vuka.live("/")
class RegisterPage(vuka.Live):
    def save(self, form: Register, users: Users):
        if users.exists(form.email):
            raise vuka.Invalid(email="That email address is already registered", _="Please fix the form")
        users.create(form)
</script>

<form onSubmit={save}>
  <label for="email">Email</label>
  <input type="email" name="email" id="email"/>
  <button>Create account</button>
</form>
```

The errors stay until the form is submitted again; the next submit
without errors clears them.

## Forms in stream rows

A stream's rows are forgotten once sent, and so is a form in one: no state
holds it. `vuka.RowForm[T]` declares the form, and each row's markup places
it from the row's record:

<!-- docs:app rows -->
<!-- docs:nobuild -->
```vuka-html
<!-- pages/index.vuka.html -->
<script lang="python">
from dataclasses import dataclass

import vuka


@dataclass
class Task:
    id: int
    name: str


@dataclass
class Rename:
    name: str = vuka.field(validate="required")


@vuka.live("/")
class Tasks(vuka.Live):
    tasks: vuka.Stream[Task]
    rename: vuka.RowForm[Rename]

    def mount(self):
        self.tasks.insert(Task(1, "one"), Task(2, "two"))

    def save_name(self, id: int, form: Rename):
        if form.name == "taken":
            raise vuka.Invalid(name="That name is taken")
        self.tasks.insert(Task(id, form.name))
</script>

<ul>
  for _, t := range tasks.Rows() {
    <li key={t.id}>
      <ui.RowForm form="rename" values={t} key={t.id} onSubmit={save_name(t.id)} submitLabel="Save"/>
    </li>
  }
</ul>
```

The engine builds the form from `values` at each render, checks it as it is
submitted (its rules, its `clean` methods) and calls the event with its
arguments and the checked values last. Its errors, and the handler's
`vuka.Invalid`, come back to that row's form without rendering the row.

## After a submit: `onSuccess`, `onError`, `onInvalid`

A `<ui.Form>` runs a chain of browser commands after a submit: on success,
on an error, or when its checks fail.

<!-- docs:nobuild -->
```vuka-html
<ui.Form for={signup} onSubmit={save} onSuccess={ui.JS.Hide(ui.Sel("#dialog"))} onError={ui.JS.Show(ui.Sel("#help"))}/>
```

## Without script

A `<ui.Form>` works before the page's script has loaded, or without it:
it posts to its page, which answers 422 with its errors shown, or 303 once
the handler succeeded.

## Messages and languages

Rule messages, the form's own words and labels come from the app's
catalogue, in the visitor's language. Call `vuka.configure_forms` at
import, beside the pages:

```python
import vuka

vuka.configure_forms(
    messages={
        "sw": {
            "validate.required": "Weka {label}",
            "form.problem": "Kuna tatizo",
            "Full name": "Jina kamili",
        }
    },
    mark_required=True,
)
```

| option | what it does |
|---|---|
| `messages` | `{language: {key: text}}`: a rule's message (`validate.required`), the form's words (`form.problem`), a message `vuka.Invalid` names, or a label's text |
| `mark_required` | mark required fields "(required)" instead of optional ones "(optional)" |
| `required_attr` | write `required` on required controls |
| `browser_checks` | let the browser check what it can before a submit sent without a connection |

The rule list and every built-in message key are in the
[form guide of the Go docs](https://vuka-lang.github.io/ui/forms), which
the same engine serves.
