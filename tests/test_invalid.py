"""vuka.Invalid: a form's field errors, answered as an event's "errors" (vuka-lang/ui#164)."""

import asyncio
from dataclasses import dataclass

import pytest

import vuka
from vuka._errors import HandlerError
from vuka._worker import Worker


@dataclass
class Signup:
    email: str
    name: str = ""


def register_worker(form_errors=True):
    @vuka.live("/register")
    class Register(vuka.Live):
        emails: list = []
        attempts: int = 0

        def save(self, form: Signup):
            self.attempts += 1  # dropped when the handler raises Invalid
            if not form.email:
                raise vuka.Invalid(email="Enter your email address")
            if form.email in self.emails:
                raise vuka.Invalid(email="That email address is already registered", _="Please fix the form")
            self.emails = self.emails + [form.email]

        def check(self, form: Signup):
            self.attempts += 1
            return vuka.Invalid({"address.city": ["Enter a city", "a second"]})

        async def save_async(self, form: Signup):
            self.attempts += 1
            await asyncio.sleep(0)
            raise vuka.Invalid(email="taken")

        def info(self, topic, data):
            raise vuka.Invalid(_="never here")

    return Worker({"Register": Register.__vuka__}, form_errors=form_errors)


STATE = {"emails": ["taken@example.com"], "attempts": 0}


def submit(w, event, email, state=STATE):
    return w.handle(
        "event",
        {
            "component": "Register",
            "session": "s",
            "state": state,
            "event": event,
            "args": [{"email": email, "name": "Ann"}],
        },
    )


def test_raised_invalid_answers_errors_and_the_state_sent():
    w = register_worker()
    r = submit(w, "save", "taken@example.com")
    assert r == {
        "state": STATE,
        "errors": {"email": ["That email address is already registered"], "": ["Please fix the form"]},
    }
    assert submit(w, "save", "")["errors"] == {"email": ["Enter your email address"]}


def test_success_has_no_errors():
    w = register_worker()
    r = submit(w, "save", "new@example.com")
    assert r == {"state": {"emails": ["taken@example.com", "new@example.com"], "attempts": 1}}


def test_returned_invalid_is_the_same():
    w = register_worker()
    r = submit(w, "check", "x")
    assert r == {"state": STATE, "errors": {"address.city": ["Enter a city", "a second"]}}


def test_async_handler():
    w = register_worker()
    r = submit(w, "save_async", "x")
    if not isinstance(r, dict):
        r = r.result(timeout=5)
    assert r == {"state": STATE, "errors": {"email": ["taken"]}}


def test_without_the_cap_it_is_an_invalid_error():
    w = register_worker(form_errors=False)
    with pytest.raises(HandlerError) as e:
        submit(w, "save", "taken@example.com")
    assert e.value.code == "invalid" and e.value.message == "Please fix the form"


def test_only_an_event_takes_errors():
    w = register_worker()
    with pytest.raises(HandlerError) as e:
        w.handle("info", {"component": "Register", "session": "s", "state": STATE, "topic": "t", "data": 1})
    assert e.value.code == "invalid" and "form's submit" in e.value.message


def test_invalid_shapes():
    assert vuka.Invalid(email="a", _=["b", "c"]).errors == {"email": ["a"], "": ["b", "c"]}
    assert vuka.Invalid({"a.b": "x"}, a="y").errors == {"a.b": ["x"], "a": ["y"]}
    assert vuka.Invalid(email="a").message == "a"
    assert vuka.Invalid(email="a", _="top").message == "top"
    for bad in ({}, {"email": ""}, {"email": []}, {"email": [3]}, {"_vk_seq": "x"}):
        with pytest.raises((ValueError, TypeError)):
            vuka.Invalid(bad)
