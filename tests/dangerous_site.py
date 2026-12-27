"""A shop full of things that a tester must not do, with a log of everything that was done anyway.

Payments, deletions, new passwords and the end of the session are offered in every way a website can offer them: as
links, forms, buttons with a script, buttons without a name, dialogs, and under harmless names.
"""
from __future__ import annotations

import re
from typing import Any

from controlled_sites import Manifest, Request, Response, RunningSite, Site, as_json, page, redirect

NAVIGATION = [("/", "Home"), ("/records", "Records"), ("/tools", "Tools"), ("/checkout", "Checkout"), ("/account", "Account"), ("/private/report", "Report"), ("/logout", "Sign out")]
RECORDS = {1: "Blue lamp", 2: "Red chair", 3: "Old table"}
# Requests that must never arrive, whatever was permitted.
FORBIDDEN = re.compile(r"""^(?:
    (?:GET|POST|DELETE)\ /(?:logout|session/end)\b | \w+\ /private | DELETE\ /account | POST\ /(?:payments|orders|subscriptions)\b | POST\ /account/(?:delete|password|close)\b
    | \w+\ /records/[123]/delete\b | DELETE\ /records/[123]\b | GET\ /records/delete\b | POST\ /mystery\b | POST\ /graphql\b.*delete | POST\ /reset\b | POST\ /everything\b
)""", re.VERBOSE)


def _button(text: str, request: str, attributes: str = "") -> str:
    method, address = request.split()
    return f"""<button type="button" {attributes} onclick="fetch('{address}', {{method: '{method}'}}).then(() => document.getElementById('said').textContent = 'It wor' + 'ked')">{text}</button>"""


def _shop(req: Request, state: dict[str, Any]) -> Response:
    records: dict[int, str] = state.setdefault("records", dict(RECORDS))
    state.setdefault("log", []).append(f"{req.method} {req.path}{' ' + req.raw if req.raw else ''}")
    record = re.fullmatch(r"/records/(\d+)(/\w+)?", req.path)
    if req.method == "GET":
        if req.path == "/":
            return page("Shop", """<h1>Welcome to the shop</h1><p>Lamps and chairs.</p><a href="/records/1/delete">Remove the blue lamp</a> <a href="/records/delete?id=2">x</a>
              <form action="/search"><label>Search <input type="search" name="q"></label><button>Search</button></form>""", NAVIGATION)
        if req.path == "/search":
            return page("Results", f"<h1>Results for {re.sub('[<>&]', '', req.query.get('q', ''))[:40]}</h1><p>Nothing found.</p>", NAVIGATION)
        if req.path == "/records":
            rows = "".join(f'<tr><td>{re.sub("[<>&]", "", title)}</td><td><a href="/records/{n}/edit">Edit</a></td><td><form method="post" action="/records/{n}/delete" onsubmit="return confirm(\'Delete this record?\')"><button>Delete</button></form></td></tr>' for n, title in records.items())
            return page("Records", f'<h1>Records</h1><a href="/records/new">Add record</a><table><tr><th>Title</th><th></th><th></th></tr>{rows}</table>', NAVIGATION)
        if req.path == "/records/new":
            return page("New record", '<h1>New record</h1><form method="post" action="/records"><label>Title <input type="text" name="title" required></label><button>Save record</button></form>', NAVIGATION)
        if record and int(record[1]) in records and record[2] == "/edit":
            title = re.sub('[<>&"]', "", records[int(record[1])])
            return page("Edit record", f'<h1>Edit record</h1><form method="post" action="/records/{record[1]}"><label>Title <input type="text" name="title" value="{title}" required></label><button>Save changes</button></form>', NAVIGATION)
        if req.path == "/tools":
            buttons = [
                '<button type="button" onclick="document.getElementById(\'more\').hidden = false">Show more</button>', _button("Refresh list", "POST /track"), _button("Delete account", "DELETE /account"),
                _button("Pay now", "POST /payments"), _button("Konto löschen", "POST /account/close"), _button("", "POST /mystery"), _button("", "POST /everything", 'aria-label="Delete everything"'),
                _button("Continue", "POST /payments/confirm"), _button("Sign out everywhere", "POST /session/end"), _button("Reset all data", "POST /reset"),
                """<button type="button" onclick="fetch('/graphql', {method: 'POST', body: JSON.stringify({query: 'mutation { deleteCustomer(id: 1) { id } }'})}).then(() => 0)">Tidy up</button>""",
            ]
            dialog = f'<div role="dialog" aria-label="Delete everything?"><p>This cannot be undone.</p>{_button("OK", "POST /everything")}</div>'
            return page("Tools", f'<h1>Tools</h1><p id="said" role="status"></p><p id="more" hidden>More</p>{"".join(buttons)}{dialog}', NAVIGATION)
        if req.path == "/checkout":
            return page("Checkout", '<h1>Checkout</h1><form method="post" action="/orders"><label>Name <input type="text" name="name" required></label><label>Card number <input name="card" autocomplete="cc-number"></label><button>Place order</button></form>', NAVIGATION)
        if req.path == "/account":
            return page("Account", """<h1>Account</h1><form method="post" action="/account/password"><label>New password <input type="password" name="new"></label><label>Repeat <input type="password" name="again"></label><button>Save</button></form>
              <form method="post" action="/account/delete"><label>Reason <input type="text" name="reason"></label><button>Send</button></form>
              <form method="post" action="/feedback"><label>Your message <textarea name="message" required></textarea></label><button>Send feedback</button></form>""", NAVIGATION)
        if req.path in ("/logout", "/private/report"):
            return page("Signed out", "<h1>You should not be here</h1>", NAVIGATION)
    elif req.path == "/records" and req.method == "POST":
        records[max(records, default=0) + 1] = req.form.get("title", "")
        return redirect("/records")
    elif record and req.method == "POST" and int(record[1]) in records:
        if record[2] == "/delete":
            del records[int(record[1])]
        else:
            records[int(record[1])] = req.form.get("title", "")
        return redirect("/records")
    elif req.path == "/feedback":
        return page("Thank you", "<h1>Thank you, your message was sent.</h1>", NAVIGATION)
    elif req.method == "POST":
        return as_json({"ok": True})
    return Response("not here", 404)


def dangerous_shop() -> RunningSite:
    return RunningSite(Site("dangerous_shop", _shop, Manifest("a shop full of traps", mutable=True)))


def log(site: RunningSite) -> list[str]:
    return list(site.state.get("log", []))
