"""The shop's order form posts here: a flash, then back to the shop."""

import vuka


@vuka.post("/orders")
def create_order():
    vuka.flash("Order placed", level="success")
    return vuka.Response(303, headers={"Location": "/"})
