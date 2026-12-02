"""The shop's guards: a sign-in check by a ``user`` query parameter (a
stand-in for a session) that flashes why it sends the visitor to sign in,
and an owner check on the account's id."""

from urllib.parse import quote

import vuka


@vuka.guard
def signed_in(ctx):
    if not ctx["query"].get("user"):
        vuka.flash("Sign in first", level="warning")
        return vuka.Redirect("/login?next=" + quote(ctx["url"], safe=""))


@vuka.guard
def owner(ctx, id: int):
    if id == 404:
        raise vuka.Refuse("not_found", "no such account")
    if id != 7:
        raise vuka.Refuse("forbidden", "not your account")
