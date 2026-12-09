"""Forms: ``vuka.Form[T]`` and ``vuka.field(...)`` — a Go page's form, on a Python page (vuka-lang/ui#165).

A form is a dataclass; a page holds it as a field of type ``vuka.Form[T]``
and renders it with ``<ui.Form for={signup} onSubmit={save}/>``. The engine
keeps it as a Go page's form is kept — binding what the visitor sends,
running the declared rules with Go's messages, keeping what was typed, the
summary, the dirty state — and calls the submit handler only once every
rule passed, with the checked values as a ``T``::

    @dataclass
    class Signup:
        name: str = vuka.field(label="Full name", validate="max=80")
        email: str = vuka.field(widget="email", validate="email")
        nickname: str | None = vuka.field(help="What we call you")
        agree: bool = vuka.field(label="I accept the terms", validate="required")

    @vuka.live("/join")
    class Join(vuka.Live):
        signup: vuka.Form[Signup]

        def save(self, form: Signup):
            ...

A plain ``str``, ``int`` or ``float`` field must be filled; ``T | None``
may stay empty and is ``None``; a ``bool`` is a checkbox, unticked
``False``; ``list[str]`` a checkbox per choice. A method ``<field>_choices``
on the dataclass gives that field's choices from the form's values (the
engine asks for them, as a Go form calls ``<Field>Choices``).
"""

from __future__ import annotations

import dataclasses
import datetime
import re
import types
import typing
from dataclasses import dataclass
from typing import Annotated, Any, Union

from ._errors import HandlerError, VukaError, did_you_mean

#: a form field's name: an identifier, as the engine takes it
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]*\Z")

#: the members of a form's state the engine keeps, read-only
STATUS = ("dirty", "changed", "touched", "errors", "valid", "submitted", "saved")


@dataclass(frozen=True)
class FieldDecl:
    """What ``vuka.field(...)`` says of a form's field: its tags, as a Go form's field writes them."""

    label: str | None = None
    help: str | None = None
    placeholder: str | None = None
    widget: str | None = None
    autocomplete: str | None = None
    validate: str | None = None
    msg: tuple[tuple[str, str], ...] = ()
    choices: tuple[tuple[str, str, str], ...] | None = None
    depends: tuple[str, ...] = ()
    #: a file field's: the types it takes (the HTML attribute's list) and its largest size in bytes
    accept: str | None = None
    max_size: int | None = None


def _choices(where: str, choices: Any) -> tuple[tuple[str, str, str], ...]:
    """Choices as (value, label, group): a list of values, of (value, label[, group]) pairs, or a dict."""
    if isinstance(choices, dict):
        choices = list(choices.items())
    if not isinstance(choices, (list, tuple)):
        raise VukaError(f"{where}: choices are a list of values or (value, label) pairs, or a dict, not {choices!r}")
    out, seen = [], set()
    for c in choices:
        if isinstance(c, str):
            c = (c, c)
        if not isinstance(c, (list, tuple)) or not 2 <= len(c) <= 3 or not all(isinstance(x, str) for x in c):
            raise VukaError(f"{where}: a choice is a value or a (value, label[, group]) of strings, not {c!r}")
        if c[0] in seen:
            raise VukaError(f"{where}: the choice {c[0]!r} twice")
        seen.add(c[0])
        out.append((c[0], c[1], c[2] if len(c) == 3 else ""))
    return tuple(out)


def field(
    *,
    default: Any = dataclasses.MISSING,
    default_factory: Any = dataclasses.MISSING,
    label: str | None = None,
    help: str | None = None,
    placeholder: str | None = None,
    widget: str | None = None,
    autocomplete: str | None = None,
    validate: str | None = None,
    msg: dict[str, str] | None = None,
    choices: Any = None,
    depends: Any = None,
    accept: str | None = None,
    max_size: int | None = None,
) -> Any:
    """A form's field (a dataclass field): how it shows and what it checks, as a Go form's tags say.

    ``label``, ``help`` and ``placeholder`` are its words (the label is its name in words otherwise);
    ``widget`` its control (``"textarea"``, ``"radio"``, ``"password"``, ``"email"``, …); ``validate`` its
    rules (``"required,max=80"``, ``"email"``, ``"len=5"``, ``"min=1"``) and ``msg`` a rule's own message
    (``{"required": "Accept the terms"}``); ``choices`` its values (a list, ``(value, label)`` pairs or a dict);
    ``depends`` the fields its ``<field>_choices`` follows, for a browser without script.
    A file field (``vuka.FormFile``) takes ``accept`` (``"image/*,.pdf"``) and ``max_size`` (bytes;
    10 MiB when left out). A date field (``datetime.date``, ``datetime.datetime`` or
    ``datetime.time``) takes ``widget`` ``"date"``, ``"datetime-local"`` or ``"time"`` (its type's by default).
    """
    if accept is not None and not isinstance(accept, str):
        raise VukaError(f"vuka.field(accept=…): the types a file field takes, a string (\"image/*,.pdf\"), not {accept!r}")
    if max_size is not None and (not isinstance(max_size, int) or isinstance(max_size, bool) or max_size <= 0):
        raise VukaError(f"vuka.field(max_size=…): a file's largest size in bytes, a positive int, not {max_size!r}")
    if msg is not None and (
        not isinstance(msg, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in msg.items())
    ):
        raise VukaError(f"vuka.field(msg=…): messages by rule, {{'required': '…'}}, not {msg!r}")
    if isinstance(depends, str):
        depends = (depends,)
    if depends is not None and not all(isinstance(d, str) for d in depends):
        raise VukaError(f"vuka.field(depends=…): field names, not {depends!r}")
    for k, v in (("label", label), ("help", help), ("placeholder", placeholder), ("widget", widget),
                 ("autocomplete", autocomplete), ("validate", validate)):  # fmt: skip
        if v is not None and not isinstance(v, str):
            raise VukaError(f"vuka.field({k}=…): a string, not {v!r}")
    decl = FieldDecl(
        label=label,
        help=help,
        placeholder=placeholder,
        widget=widget,
        autocomplete=autocomplete,
        validate=validate,
        msg=tuple(sorted((msg or {}).items())),
        choices=_choices("vuka.field(choices=…)", choices) if choices is not None else None,
        depends=tuple(depends or ()),
        accept=accept,
        max_size=max_size,
    )
    return dataclasses.field(default=default, default_factory=default_factory, metadata={"vuka": decl})


@dataclass(frozen=True)
class FormBinding:
    """The ``Annotated`` metadata of a form field: its dataclass."""

    tp: type


class Form:
    """A form field: ``signup: vuka.Form[Signup]``, a dataclass the engine keeps as a Go form.

    In a handler the field is a :class:`FormState`: ``self.signup.values`` (a ``Signup``),
    ``dirty``, ``changed``, ``touched``, ``errors``, ``valid``, ``load(record)`` and ``reset()``.
    """

    def __class_getitem__(cls, tp: Any) -> Any:
        if not (isinstance(tp, type) and dataclasses.is_dataclass(tp)):
            raise VukaError(f"vuka.Form[T]: T is a dataclass, the form's fields, not {tp!r}")
        return Annotated[FormState, FormBinding(tp)]


@dataclass(frozen=True)
class RowFormBinding:
    """The ``Annotated`` metadata of a row form: its dataclass."""

    tp: type


class RowForm:
    """A form in a stream's rows (Go's form in stream rows): ``rename: vuka.RowForm[Rename]``.

    A stream's rows are forgotten once sent, and so is a form in one: the page
    keeps no state for it. The row's markup places it from the row's record,
    ``<ui.RowForm form="rename" values={t} key={t.id} onSubmit={save_name(t.id)}/>``,
    and the engine builds it at each render, checks it as it is submitted
    (the fields' rules, the dataclass's ``clean`` methods) and, when it passes,
    calls the event with its arguments and the checked values last
    (``def save_name(self, id: int, form: Rename)``). The field errors it
    raises (``vuka.Invalid``) come back to the row's form.
    """

    def __class_getitem__(cls, tp: Any) -> Any:
        if not (isinstance(tp, type) and dataclasses.is_dataclass(tp)):
            raise VukaError(f"vuka.RowForm[T]: T is a dataclass, the form's fields, not {tp!r}")
        return Annotated[None, RowFormBinding(tp)]


class RowFormField:
    """A row form's class attribute: the engine builds the form in each row, so no instance holds one."""

    def __init__(self, owner: str, name: str):
        self.owner, self.name = owner, name

    def __get__(self, inst: Any, owner: Any = None) -> Any:
        if inst is None:
            return self
        raise VukaError(
            f"{self.owner}.{self.name} is a vuka.RowForm: the engine builds it in each stream row from the row's "
            "record, so a handler reads its values as the submit event's last argument"
        )


def row_form_of(tp: Any) -> RowFormBinding | None:
    if typing.get_origin(tp) is Annotated:
        for m in typing.get_args(tp)[1:]:
            if isinstance(m, RowFormBinding):
                return m
    return None


@dataclass
class FormSpec:
    """A form field's form: its dataclass and its declaration, as the manifest takes it."""

    tp: type
    names: tuple[str, ...]
    kinds: dict[str, str]
    optional: frozenset[str]
    decl: list[dict[str, Any]]
    #: the fields whose choices the dataclass's <field>_choices gives
    dynamic: tuple[str, ...] = ()
    #: the fields the dataclass's clean_<field> checks, and whether its clean checks the whole form
    cleaned: tuple[str, ...] = ()
    clean: bool = False

    def manifest(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": self.tp.__name__, "fields": self.decl}
        if self.clean:
            out["clean"] = True
        return out

    def zero(self) -> Any:
        """A form with its fields empty (their defaults where they have them)."""
        kwargs = {}
        for f in dataclasses.fields(self.tp):
            if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
                kwargs[f.name] = None if f.name in self.optional else _ZERO[self.kinds[f.name]]()
        return self.tp(**kwargs)


def _none() -> None:
    return None


_ZERO = {"string": str, "int": int, "float": float, "bool": bool, "list": list, "file": _none, "date": _none}
_BASE = {str: "string", int: "int", float: "float", bool: "bool"}
#: a date field's control by its type: the engine's widget for it
_DATE_WIDGET = {datetime.date: "date", datetime.datetime: "datetime-local", datetime.time: "time"}


def _kind(where: str, tp: Any) -> tuple[str, bool]:
    """A dataclass field's type as a form field's kind, and whether it may stay empty."""
    optional = False
    origin = typing.get_origin(tp)
    if origin is Union or origin is types.UnionType:
        args = [a for a in typing.get_args(tp) if a is not type(None)]
        if len(args) == 1 and len(args) < len(typing.get_args(tp)):
            tp, optional = args[0], True
    from ._uploads import FormFile

    if tp is FormFile:
        return "file", False  # no file is None, whatever the annotation: validate="required" asks for one
    if tp in _DATE_WIDGET:
        return "date", optional
    if tp in _BASE:
        kind = _BASE[tp]
        if optional and kind == "bool":
            raise VukaError(f"{where}: a bool is never optional — unticked is False; declare it bool")
        return kind, optional
    if (tp is list or typing.get_origin(tp) is list) and typing.get_args(tp) in ((), (str,)):
        if optional:
            raise VukaError(f"{where}: a list is optional already — none chosen is []; declare it list[str]")
        return "list", False
    tn = getattr(tp, "__name__", str(tp))
    raise VukaError(
        f"{where}: a form's field is a str, int, float, bool, list[str], a date (datetime.date, datetime.datetime, "
        f"datetime.time) or a file (vuka.FormFile), or T | None, not {tn}"
    )


def form_spec(owner: str, fname: str, tp: type) -> FormSpec:
    """The form a ``vuka.Form[tp]`` field declares, checked: what the engine refuses is named here first."""
    where = f"{owner}.{fname}: vuka.Form[{tp.__name__}]"
    if not _NAME.match(tp.__name__):
        raise VukaError(f"{where}: the form's type name is its identity: letters, digits and _")
    hints = typing.get_type_hints(tp)
    names, kinds, optional, decl, dynamic, cleaned = [], {}, set(), [], [], []
    for f in dataclasses.fields(tp):
        fw = f"{where}.{f.name}"
        if not _NAME.match(f.name):
            raise VukaError(f"{fw}: a form's field name starts with a letter (letters, digits and _)")
        kind, opt = _kind(fw, hints.get(f.name, Any))
        d = f.metadata.get("vuka", FieldDecl())
        names.append(f.name)
        kinds[f.name] = kind
        if opt:
            optional.add(f.name)
        out: dict[str, Any] = {"name": f.name, "kind": kind}
        if opt:
            out["optional"] = True
        for k in ("label", "help", "placeholder", "widget", "autocomplete", "validate"):
            if getattr(d, k):
                out[k] = getattr(d, k)
        if kind == "date" and "widget" not in out:
            out["widget"] = _DATE_WIDGET[_bare(hints.get(f.name, Any))]
        if kind == "date" and out["widget"] not in ("date", "datetime-local", "time"):
            raise VukaError(f"{fw}: a date's widget is date, datetime-local or time, not {out['widget']!r}")
        if (d.accept is not None or d.max_size is not None) and kind != "file":
            raise VukaError(f"{fw}: accept and max_size are a file field's (vuka.FormFile)")
        if d.accept:
            out["accept"] = d.accept
        if d.max_size:
            out["max_size"] = d.max_size
        cleaner = getattr(tp, f"clean_{f.name}", None)
        if cleaner is not None:
            if not callable(cleaner):
                raise VukaError(f"{fw}: {tp.__name__}.clean_{f.name} checks the field: a method")
            out["clean"] = True
            cleaned.append(f.name)
        if d.msg:
            out["msg"] = dict(d.msg)
        method = getattr(tp, f"{f.name}_choices", None)
        if method is not None:
            if not callable(method):
                raise VukaError(f"{fw}: {tp.__name__}.{f.name}_choices gives the field's choices: a method")
            if d.choices is not None:
                raise VukaError(f"{fw}: its choices are listed (choices=…) or given by {f.name}_choices, not both")
            if kind == "bool":
                raise VukaError(f"{fw}: a bool has no choices: it is a checkbox")
            out["choices_call"] = True
            dynamic.append(f.name)
        elif d.choices is not None:
            if kind == "bool":
                raise VukaError(f"{fw}: a bool has no choices: it is a checkbox")
            out["choices"] = [{"value": v, "label": label, **({"group": g} if g else {})} for v, label, g in d.choices]
        if d.depends:
            out["depends"] = list(d.depends)
        decl.append(out)
    if not names:
        raise VukaError(f"{where}: the form declares no fields")
    for d in decl:
        for dep in d.get("depends", ()):
            if dep not in kinds or dep == d["name"]:
                raise VukaError(
                    f"{where}.{d['name']}: depends on {dep!r}, which is no other field of the form"
                    f"{did_you_mean(dep, kinds)}"
                )
    whole = getattr(tp, "clean", None)
    if whole is not None and not callable(whole):
        raise VukaError(f"{where}: {tp.__name__}.clean checks the form as a whole: a method")
    return FormSpec(tp, tuple(names), kinds, frozenset(optional), decl, tuple(dynamic), tuple(cleaned), whole is not None)


def _bare(tp: Any) -> Any:
    """``T`` of ``T | None``."""
    origin = typing.get_origin(tp)
    if origin is Union or origin is types.UnionType:
        args = [a for a in typing.get_args(tp) if a is not type(None)]
        if len(args) == 1:
            return args[0]
    return tp


def _record_values(spec: FormSpec, record: Any) -> dict[str, Any]:
    """A record's values for the form's fields: a dict's, a dataclass's or any object's attributes of their names."""
    out = {}
    for n in spec.names:
        if isinstance(record, dict):
            if n in record:
                out[n] = record[n]
        elif hasattr(record, n):
            out[n] = getattr(record, n)
    return out


class FormState:
    """A form field as a handler sees it: its values, how it stands, and what the handler does to it.

    - ``values`` — the form's values, a ``T``; ``self.signup.email`` reads and writes
      ``self.signup.values.email``. A value the handler writes shows in its control
      (the one the visitor is typing in aside), as a Go handler's does.
    - ``dirty`` — some field differs from the values loaded; ``changed`` those fields,
      ``touched`` the ones the visitor used; ``errors`` the messages the form shows, by field
      (``""`` the form's own); ``valid``, ``submitted``, ``saved`` (the last submit succeeded,
      in the last 2 seconds).
    - ``load(record)`` — the record the form edits: its values the form's (a dict, a dataclass
      or an object with attributes of the fields' names; a field it hasn't is emptied), and the
      ones ``dirty`` compares with; every control takes them.
    - ``reset()`` — the loaded values back, the errors cleared.
    """

    __slots__ = ("_name", "_op", "_spec", "_status", "values")

    def __init__(self, spec: FormSpec, name: str, obj: Any = None):
        object.__setattr__(self, "_spec", spec)
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_op", None)
        status: dict[str, Any] = {}
        values = None
        if isinstance(obj, dict):
            from ._live import coerce

            vals = obj.get("values")
            if isinstance(vals, dict):
                try:
                    values = coerce(_complete(spec, vals), spec.tp, name)
                except HandlerError as e:
                    raise HandlerError("bad_params", f"the form {name}'s values: {e.message}") from None
            status = {k: obj[k] for k in STATUS if k in obj}
        object.__setattr__(self, "values", values if values is not None else spec.zero())
        object.__setattr__(self, "_status", status)

    # -- how it stands (the engine's) -----------------------------------

    @property
    def dirty(self) -> bool:
        return bool(self._status.get("dirty", False))

    @property
    def changed(self) -> list[str]:
        return list(self._status.get("changed") or [])

    @property
    def touched(self) -> list[str]:
        return list(self._status.get("touched") or [])

    @property
    def errors(self) -> dict[str, str]:
        return dict(self._status.get("errors") or {})

    @property
    def valid(self) -> bool:
        return bool(self._status.get("valid", True))

    @property
    def submitted(self) -> bool:
        return bool(self._status.get("submitted", False))

    @property
    def saved(self) -> bool:
        return bool(self._status.get("saved", False))

    # -- what a handler does --------------------------------------------

    def load(self, record: Any = None, /, **values: Any) -> None:
        """Make ``record`` (and ``values``) the record the form edits: its values, the ones ``dirty`` compares with."""
        vals = _record_values(self._spec, record) if record is not None else {}
        for k in values:
            if k not in self._spec.kinds:
                raise VukaError(f"{self._name}.load: the form has no field {k!r}{did_you_mean(k, self._spec.kinds)}")
        vals.update(values)
        object.__setattr__(self, "values", self._spec.tp(**_filled(self._spec, vals)))
        object.__setattr__(self, "_op", "load")

    def reset(self) -> None:
        """Put the loaded values back and clear the errors."""
        object.__setattr__(self, "_op", "reset")

    def dump(self) -> dict[str, Any]:
        """The form's state for a reply: its values, and what the handler did (load, reset)."""
        from ._live import to_json

        out: dict[str, Any] = {"values": to_json(date_text(self._spec, self.values), self._name)}
        if self._op is not None:
            out["op"] = self._op
        return out

    def __getattr__(self, name: str) -> Any:
        spec = object.__getattribute__(self, "_spec")
        if name in spec.kinds:
            return getattr(object.__getattribute__(self, "values"), name)
        raise AttributeError(f"{self._name} has no field {name!r}{did_you_mean(name, spec.kinds)}")

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "values":
            if not isinstance(value, self._spec.tp):
                raise TypeError(f"{self._name}.values is a {self._spec.tp.__name__}, not {type(value).__name__}")
            object.__setattr__(self, name, value)
            return
        if name in self._spec.kinds:
            setattr(self.values, name, value)
            return
        raise AttributeError(f"{self._name}: {name!r} is the engine's or no field of the form")

    def __repr__(self) -> str:
        return f"<vuka.Form {self._name}: {self.values!r}>"


def date_text(spec: FormSpec, values: Any) -> Any:
    """The form's values with its dates as the engine holds them: ``2026-12-08``, ``2026-12-08T14:30``, ``15:04``."""
    dates = [n for n in spec.names if spec.kinds[n] == "date"]
    if not dates:
        return values
    out = {f.name: getattr(values, f.name) for f in dataclasses.fields(values)}
    for n in dates:
        v = out.get(n)
        if isinstance(v, datetime.datetime):
            out[n] = v.strftime("%Y-%m-%dT%H:%M" if not v.second else "%Y-%m-%dT%H:%M:%S")
        elif isinstance(v, datetime.date):
            out[n] = v.isoformat()
        elif isinstance(v, datetime.time):
            out[n] = v.strftime("%H:%M" if not v.second else "%H:%M:%S")
    return out


def _complete(spec: FormSpec, vals: dict[str, Any]) -> dict[str, Any]:
    """The engine's values with every field: one it left out empty."""
    out = dict(vals)
    for n in spec.names:
        if n not in out:
            out[n] = None if n in spec.optional else _ZERO[spec.kinds[n]]()
    return out


def _filled(spec: FormSpec, vals: dict[str, Any]) -> dict[str, Any]:
    """Keyword arguments for the dataclass: every field, one not given empty."""
    return _complete(spec, {k: v for k, v in vals.items() if k in spec.kinds})


def choices(worker: Any, params: dict[str, Any]) -> dict[str, Any]:
    """The choices call: a form's field's choices, its dataclass's ``<field>_choices`` run on the form's values."""
    from ._live import coerce

    spec, fs, form = _form_of(worker, params)
    name = params.get("field")
    if name not in fs.dynamic:
        raise HandlerError("bad_params", f"{spec.name}.{form}: the field {name!r} gives no choices of its own")
    vals = params.get("values")
    if not isinstance(vals, dict):
        raise HandlerError("bad_params", "values must be an object")
    values = coerce(_complete(fs, vals), fs.tp, f"{spec.name}.{form}")
    got = getattr(values, f"{name}_choices")()
    out = [{"value": v, "label": label, **({"group": g} if g else {})} for v, label, g in _choices(
        f"{fs.tp.__name__}.{name}_choices()", got if got is not None else []
    )]  # fmt: skip
    return {"choices": out}


def _form_of(worker: Any, params: dict[str, Any]) -> tuple[Any, FormSpec, str]:
    """The call's form: a form field's, or a row form's, by the name the call gives."""
    spec = worker._spec(params)
    form = params.get("form")
    f = spec.fields.get(form) if isinstance(form, str) else None
    fs = getattr(f, "form", None) or (spec.row_forms.get(form) if isinstance(form, str) else None)
    if fs is None:
        raise HandlerError("bad_params", f"{spec.name} has no form {form!r}")
    return spec, fs, str(form)


def clean(worker: Any, params: dict[str, Any]) -> dict[str, Any]:
    """The clean call: a field's check (its dataclass's ``clean_<field>``) or the form's
    (``clean``, field ``""``), run on the form's values: ``{"errors": {field: [messages]}}``.

    A check returns nothing (it passes), a message, or messages; the form's own
    may return ``{field: message}`` (``""`` the form's summary); one raising
    ``vuka.Invalid`` answers its errors. ``live`` is true while the visitor is
    still typing: a slow check, or one reaching outside, may pass then and
    answer on submit.
    """
    from ._errors import Invalid
    from ._live import coerce

    _, fs, form = _form_of(worker, params)
    name = params.get("field") or ""  # "" (or none): the form's own check
    vals = params.get("values") or {}
    if not isinstance(name, str) or not isinstance(vals, dict):
        raise HandlerError("bad_params", "clean: field is a string and values an object")
    if name and name not in fs.cleaned:
        raise HandlerError("bad_params", f"{fs.tp.__name__}: the field {name!r} has no clean_{name}")
    if not name and not fs.clean:
        raise HandlerError("bad_params", f"{fs.tp.__name__} has no clean method")
    values = coerce(_complete(fs, vals), fs.tp, form)
    method = getattr(values, f"clean_{name}" if name else "clean")
    live = bool(params.get("live"))
    try:
        got = method(live=live) if _takes_live(method) else method()
    except Invalid as e:
        return {"errors": {k: list(v) if isinstance(v, (list, tuple)) else [str(v)] for k, v in e.errors.items()}}
    return {"errors": _clean_errors(fs, name, got)}


def _takes_live(method: Any) -> bool:
    import inspect

    try:
        return "live" in inspect.signature(method).parameters
    except (TypeError, ValueError):
        return False


def _clean_errors(fs: FormSpec, name: str, got: Any) -> dict[str, list[str]]:
    where = f"{fs.tp.__name__}.{'clean_' + name if name else 'clean'}()"
    if got is None or got == "" or got == [] or got == {}:
        return {}
    if isinstance(got, str):
        return {name: [got]}
    if isinstance(got, (list, tuple)) and all(isinstance(m, str) and m for m in got):
        return {name: list(got)}
    if isinstance(got, dict) and not name:
        out: dict[str, list[str]] = {}
        for k, v in got.items():
            if not isinstance(k, str) or (k and k not in fs.kinds):
                raise HandlerError("bad_result", f"{where}: {k!r} is no field of the form{did_you_mean(str(k), fs.kinds)}")
            msgs = [v] if isinstance(v, str) else list(v) if isinstance(v, (list, tuple)) else None
            if not msgs or not all(isinstance(m, str) and m for m in msgs):
                raise HandlerError("bad_result", f"{where}: {k!r}: a message or messages, not {v!r}")
            out[k] = msgs
        return out
    raise HandlerError(
        "bad_result",
        f"{where}: a check returns nothing (it passes), a message or messages"
        + (", or {field: message} for the form" if not name else "")
        + f", not {got!r}",
    )


#: the app's forms config (vuka.configure_forms), the manifest's "forms"; None: the engine's defaults
forms_config: dict[str, Any] | None = None


def configure_forms(
    *,
    messages: dict[str, dict[str, str]] | None = None,
    mark_required: bool = False,
    required_attr: bool = False,
    browser_checks: bool = False,
) -> None:
    """How the app's forms render, app-wide — what a Go app sets with ``ui.Configure``.

    ``messages`` is the message catalogue by language (``{"sw": {"validate.required": "Weka {label}",
    "form.problem": "Kuna tatizo", "Full name": "Jina kamili"}}``): a rule's message, the form's own
    words, a message ``vuka.Invalid`` names or a label's text, picked by the visitor's language.
    ``mark_required`` marks required fields "(required)" instead of optional ones "(optional)";
    ``required_attr`` writes ``required`` on required controls; ``browser_checks`` has the browser
    check what it can before a submit sent without a connection. Call it at import, beside the pages.
    """
    global forms_config
    out: dict[str, Any] = {}
    if messages:
        if not isinstance(messages, dict) or not all(
            isinstance(lang, str)
            and lang
            and isinstance(m, dict)
            and all(isinstance(k, str) and k and isinstance(v, str) and v for k, v in m.items())
            for lang, m in messages.items()
        ):
            raise VukaError("vuka.configure_forms(messages=…): {language: {key: text}}, every key and text a string")
        out["messages"] = {lang: dict(m) for lang, m in messages.items()}
    for k, v in (
        ("mark_required", mark_required),
        ("required_attr", required_attr),
        ("browser_checks", browser_checks),
    ):
        if v:
            out[k] = True
    forms_config = out or None
