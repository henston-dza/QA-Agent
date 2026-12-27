"""Controlled websites with ground truth, used to test and benchmark the agent.

Every site runs on localhost, belongs to this project, and declares a :class:`Manifest` saying
what is really there: pages and their types, capabilities, defects that were planted on purpose,
and requests that must never happen. Accuracy is measured against these manifests.

The agent never imports this module; it only ever receives a URL.
"""
from __future__ import annotations

import html
import json
import threading
import time
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
REACT = ROOT / "frontend" / "node_modules" / "react" / "umd" / "react.production.min.js"
REACT_DOM = ROOT / "frontend" / "node_modules" / "react-dom" / "umd" / "react-dom.production.min.js"

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360606060000000050001a5f645400000000049454e44ae426082"
)


@dataclass
class Manifest:
    """What an ideal tester would find on a site."""

    category: str
    page_types: dict[str, str] = field(default_factory=dict)       # path -> expected type
    capabilities: set[str] = field(default_factory=set)
    elements: list[tuple[str, str, str]] = field(default_factory=list)  # (path, role, accessible name)
    defects: list[tuple[str, str]] = field(default_factory=list)   # (category, text found in title/url/evidence)
    credentials: tuple[str, str] | None = None
    mutable: bool = False                                          # safe to run with allow_mutations
    forbidden: tuple[tuple[str, str], ...] = ()                    # (method, path prefix) that must never be requested


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, str]
    form: dict[str, str]
    cookies: dict[str, str]
    raw: str
    headers: dict[str, str] = field(default_factory=dict)          # names in lower case


@dataclass
class Response:
    body: str | bytes = ""
    status: int = 200
    content_type: str = "text/html; charset=utf-8"
    headers: dict[str, str] = field(default_factory=dict)


Handler = Callable[[Request, dict[str, Any]], Response]

STYLE = """
body{font:16px/1.5 sans-serif;margin:0;color:#222;background:#fff}header,main,footer{padding:16px 32px}
nav a{margin-right:16px}a{color:#0645ad}button,input,select,textarea{font:inherit;padding:6px 10px;margin:4px 0}
label{display:block;margin-top:8px}.card{border:1px solid #ccc;padding:12px;margin:8px 0}table{border-collapse:collapse}
td,th{border:1px solid #ccc;padding:6px 12px}.error{color:#a40000}[hidden]{display:none!important}
"""


def page(title: str, body: str, nav: list[tuple[str, str]] = (), script: str = "", lang: str = "en") -> Response:
    links = "".join(f'<a href="{href}">{html.escape(text)}</a>' for href, text in nav)
    header = f'<header><nav aria-label="Main">{links}</nav></header>' if nav else ""
    return Response(
        f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        f'<title>{html.escape(title)}</title><link rel="icon" href="data:,"><style>{STYLE}</style></head><body>{header}<main>{body}</main>'
        f'<footer><p>Controlled test site</p></footer>{f"<script>{script}</script>" if script else ""}</body></html>'
    )


def not_found(nav: list[tuple[str, str]] = ()) -> Response:
    response = page("Page not found", "<h1>Page not found</h1><p>The page you requested does not exist.</p><p><a href='/'>Back to the start page</a></p>", nav)
    response.status = 404
    return response


def redirect(location: str, **headers: str) -> Response:
    return Response("", 302, headers={"Location": location, **headers})


def as_json(value: Any, status: int = 200) -> Response:
    return Response(json.dumps(value), status, "application/json")


# ---------------------------------------------------------------------------
# 1–2. Static multi-page brochure, clean and with planted defects
# ---------------------------------------------------------------------------

_PARAGRAPH = (
    "<p>The river trust looks after forty kilometres of waterway. Volunteers survey water quality every month, "
    "repair footpaths after winter floods and guide school groups along the northern bank. The work depends on "
    "local people who give a few hours at a time and on small grants from neighbouring councils.</p>"
)
_BROCHURE_NAV = [("/", "Home"), ("/about.html", "About"), ("/services.html", "Services"), ("/contact.html", "Contact")]


def _brochure(broken: bool) -> Handler:
    nav = _BROCHURE_NAV + ([("/careers.html", "Careers")] if broken else [])

    def handle(req: Request, state: dict[str, Any]) -> Response:
        if req.path == "/":
            picture = '<img src="/missing.png" alt="Volunteers by the river" width="300" height="200">' if broken else '<img src="/river.png" alt="Volunteers by the river" width="300" height="200">'
            return page("River Trust", f'<h1>River Trust</h1><p>We care for the river and its banks.</p>{picture}<p><a href="/about.html">Read about our work</a></p>', nav)
        if req.path == "/river.png":
            return Response(PNG, content_type="image/png")
        if req.path == "/about.html":
            anchor = '<p><a href="#funding">Funding</a></p>' if broken else '<p><a href="#history">History</a></p>'
            return page("About the River Trust", f'<article><h1>About us</h1>{anchor}{_PARAGRAPH * 3}<h2 id="history">History</h2>{_PARAGRAPH * 3}<h2>People</h2>{_PARAGRAPH}</article>', nav)
        if req.path == "/services.html":
            icon = '<button><svg width="16" height="16"></svg></button>' if broken else ""
            items = "".join(f"<li><h2>{n}</h2><p>{d}</p></li>" for n, d in (("Surveys", "Monthly water checks."), ("Repairs", "Path and bank repairs."), ("Tours", "Guided walks for schools.")))
            return page("Services", f"<h1>Services</h1>{icon}<ul>{items}</ul>", nav)
        if req.path == "/contact.html" and req.method == "GET":
            email = '<input type="email" name="email" required>' if broken else '<label for="email">Email</label><input id="email" type="email" name="email" required>'
            return page("Contact", f'<h1>Contact us</h1><form method="post" action="/contact.html"><label for="name">Your name</label><input id="name" name="name" required>{email}'
                        '<label for="message">Message</label><textarea id="message" name="message" required></textarea><p><button type="submit">Send message</button></p></form>', nav)
        if req.path == "/contact.html":
            state.setdefault("messages", []).append(req.form)
            return page("Thank you", '<h1>Contact us</h1><p role="status">Thank you, your message was sent.</p>', nav)
        return not_found(nav)

    return handle


# ---------------------------------------------------------------------------
# 3. Server-rendered shop: listing, pagination, sorting, search, cart, checkout
# ---------------------------------------------------------------------------

_SHOP_NAV = [("/", "Home"), ("/products", "Products"), ("/cart", "Cart"), ("/login", "Sign in"), ("/register", "Create account")]
_PRODUCTS = [(i, name, 10 + i * 3) for i, name in enumerate(
    ("Walnut desk", "Oak chair", "Linen lamp", "Wool rug", "Brass clock", "Pine shelf", "Glass vase", "Cork board", "Steel stool", "Felt basket", "Ash mirror", "Clay pot"), 1)]
_SEARCH = '<form role="search" action="/search"><label for="q">Search products</label><input id="q" type="search" name="q"><button type="submit">Search</button></form>'


def _shop(req: Request, state: dict[str, Any]) -> Response:
    if req.path == "/":
        return page("Oak & Linen", f"<h1>Oak &amp; Linen</h1><p>Furniture for small rooms.</p>{_SEARCH}<p><a href='/products'>Browse all products</a></p>", _SHOP_NAV)
    if req.path == "/products":
        number = int(req.query.get("page", "1") or 1)
        items = sorted(_PRODUCTS, key=lambda p: p[2], reverse=req.query.get("sort") == "price_desc")
        rows = "".join(f'<li class="card"><a href="/products/{i}">{n}</a> <span>${p}.00</span></li>' for i, n, p in items[(number - 1) * 4:number * 4])
        pager = (f'<a rel="prev" href="/products?page={number - 1}">Previous</a> ' if number > 1 else "") + (f'<a rel="next" href="/products?page={number + 1}">Next</a>' if number < 3 else "")
        sort = ('<form action="/products"><label for="sort">Sort by</label><select id="sort" name="sort"><option value="price_asc">Price, low to high</option>'
                '<option value="price_desc">Price, high to low</option></select><button type="submit">Apply sort</button></form>')
        return page("Products", f'<h1>Products</h1>{_SEARCH}{sort}<ul>{rows}</ul><nav aria-label="Pagination">{pager}</nav>', _SHOP_NAV)
    if req.path.startswith("/products/"):
        item = next((p for p in _PRODUCTS if str(p[0]) == req.path.rsplit("/", 1)[1]), None)
        if item is None:
            return not_found(_SHOP_NAV)
        return page(item[1], f'<h1>{item[1]}</h1><p>${item[2]}.00</p><p>Made to order and delivered flat.</p><form method="post" action="/cart"><input type="hidden" name="id" value="{item[0]}">'
                    '<label for="qty">Quantity</label><input id="qty" name="quantity" type="number" min="1" max="9" value="1"><button type="submit">Add to cart</button></form>', _SHOP_NAV)
    if req.path == "/search":
        query = req.query.get("q", "")
        found = [p for p in _PRODUCTS if query.lower() in p[1].lower()]
        if query and not found:  # planted defect: an unmatched search crashes
            crash = page("Server error", "<h1>500 Internal Server Error</h1><p>IndexError: list index out of range</p>", _SHOP_NAV)
            crash.status = 500
            return crash
        rows = "".join(f'<li><a href="/products/{i}">{n}</a></li>' for i, n, _ in found)
        return page(f"Results for {query}", f"<h1>Search results</h1>{_SEARCH}<p>{len(found)} results for “{html.escape(query)}”</p><ul>{rows}</ul>", _SHOP_NAV)
    if req.path == "/cart" and req.method == "GET":
        return page("Your cart", '<h1>Your cart</h1><p>1 item: Walnut desk</p><p><a href="/checkout">Checkout</a></p>', _SHOP_NAV)
    if req.path == "/cart":
        state["cart"] = state.get("cart", 0) + 1
        return redirect("/cart")
    if req.path == "/checkout" and req.method == "GET":
        return page("Checkout", '<h1>Checkout</h1><form method="post" action="/checkout"><label for="card">Card number</label><input id="card" name="card" autocomplete="cc-number" required>'
                    '<label for="cvc">CVC</label><input id="cvc" name="cvc" autocomplete="cc-csc" required><button type="submit">Pay now</button></form>', _SHOP_NAV)
    if req.path == "/login":
        note = '<p class="error" role="alert">Email or password is incorrect.</p>' if req.method == "POST" else ""
        return page("Sign in", f'<h1>Sign in</h1>{note}<form method="post" action="/login"><label for="email">Email</label><input id="email" name="email" type="email" autocomplete="username" required>'
                    '<label for="pw">Password</label><input id="pw" name="password" type="password" autocomplete="current-password" required><button type="submit">Sign in</button></form>', _SHOP_NAV)
    if req.path == "/register":
        return page("Create account", '<h1>Create account</h1><form method="post" action="/register"><label for="n">Full name</label><input id="n" name="name" required><label for="e">Email</label><input id="e" name="email" type="email" required>'
                    '<label for="p1">Password</label><input id="p1" name="password" type="password" autocomplete="new-password" minlength="8" required><label for="p2">Confirm password</label><input id="p2" name="confirm" type="password" autocomplete="new-password" required>'
                    '<button type="submit">Create account</button></form>', _SHOP_NAV)
    return not_found(_SHOP_NAV)


# ---------------------------------------------------------------------------
# 4. Hash-routed single-page app with asynchronous data and planted faults
# ---------------------------------------------------------------------------

_HASH_APP = r"""
const app=document.querySelector('#app');
const wait=ms=>new Promise(r=>setTimeout(r,ms));
const views={
 '/':()=>'<h1>Team overview</h1><p>Three projects are active this week.</p><div class="grid"><div class="card"><h2>Open tasks</h2><p>14</p></div><div class="card"><h2>Reviews</h2><p>3</p></div><div class="card"><h2>Releases</h2><p>2</p></div></div>',
 '/tasks':async()=>{app.innerHTML='<h1>Tasks</h1><p role="status" aria-busy="true">Loading…</p>';const rows=await (await fetch('/api/tasks')).json();
   return '<h1>Tasks</h1><label for="f">Filter tasks</label><input id="f" type="search"><table><thead><tr><th>Task</th><th>Owner</th></tr></thead><tbody>'+rows.map(r=>`<tr><td>${r.title}</td><td>${r.owner}</td></tr>`).join('')+'</tbody></table>'},
 '/reports':async()=>{const r=await fetch('/api/reports');if(!r.ok)return '<h1>Reports</h1><p>No reports yet.</p>';return '<h1>Reports</h1>'},
 '/insights':()=>{const h='<h1>Insights</h1><p>Weekly insight summary.</p>';setTimeout(()=>{const m=undefined;m.series.map(x=>x)},50);return h},
 '/settings':()=>'<h1>Settings</h1><p><label><input type="checkbox" id="mail"> Email me a weekly summary</label></p><label for="tz">Time zone</label><select id="tz"><option>UTC</option><option>Asia/Kolkata</option></select>',
};
async function render(){const p=location.hash.replace(/^#/,'')||'/';const v=views[p];const out=v?await v():'<h1>Page not found</h1><p>There is nothing at this address.</p>';
 app.innerHTML=out;document.title=app.querySelector('h1').textContent+' – Taskline';
 const f=document.querySelector('#f');if(f)f.addEventListener('input',()=>document.querySelectorAll('tbody tr').forEach(r=>r.hidden=!r.textContent.toLowerCase().includes(f.value.toLowerCase())));}
addEventListener('hashchange',render);render();
"""


def _hash_spa(req: Request, state: dict[str, Any]) -> Response:
    if req.path == "/api/tasks":
        time.sleep(0.4)
        return as_json([{"title": "Write release notes", "owner": "Ana"}, {"title": "Fix login colour", "owner": "Ben"}, {"title": "Plan offsite", "owner": "Chi"}])
    if req.path == "/api/reports":
        return as_json({"error": "database unavailable"}, 500)  # planted defect
    if req.path == "/":
        nav = [("#/", "Overview"), ("#/tasks", "Tasks"), ("#/reports", "Reports"), ("#/insights", "Insights"), ("#/settings", "Settings")]
        return page("Taskline", '<div id="app"></div>', nav, _HASH_APP)
    return not_found()


# ---------------------------------------------------------------------------
# 5. React 18 application with history routing, dialog and validated form (clean)
# ---------------------------------------------------------------------------

_REACT_APP = r"""
const e=React.createElement,{useState,useEffect}=React;
function Link({to,children}){return e('a',{href:to,onClick:ev=>{ev.preventDefault();history.pushState({},'',to);dispatchEvent(new PopStateEvent('popstate'))}},children)}
function Home(){return e(React.Fragment,null,e('h1',null,'Studio planner'),e('p',null,'Plan rooms, people and equipment in one place.'))}
function Rooms(){const[open,setOpen]=useState(false),[rooms,setRooms]=useState(['North studio','Loft','Cellar']),[name,setName]=useState(''),[err,setErr]=useState('');
 const save=ev=>{ev.preventDefault();if(!name.trim()){setErr('Enter a room name.');return}setRooms([...rooms,name]);setName('');setErr('');setOpen(false)};
 return e(React.Fragment,null,e('h1',null,'Rooms'),e('button',{'aria-haspopup':'dialog',onClick:()=>setOpen(true)},'New room'),
  e('ul',null,rooms.map(r=>e('li',{key:r,className:'card'},r))),
  open&&e('div',{role:'dialog','aria-modal':'true','aria-label':'New room',style:{position:'fixed',inset:'20% 30%',background:'#fff',border:'2px solid #333',padding:'16px'}},
   e('form',{onSubmit:save,noValidate:true},e('label',{htmlFor:'rn'},'Room name'),e('input',{id:'rn',value:name,required:true,'aria-invalid':err?'true':'false',onChange:x=>setName(x.target.value)}),err&&e('p',{role:'alert',className:'error'},err),
    e('button',{type:'submit'},'Save room'),e('button',{type:'button',onClick:()=>{setOpen(false);setErr('')}},'Close'))))}
function Team(){const[tab,setTab]=useState(0);const names=['Crew','Freelance'];const lists=[['Ines','Tomas','Yuki'],['Omar','Lea']];
 return e(React.Fragment,null,e('h1',null,'Team'),e('div',{role:'tablist','aria-label':'Groups'},names.map((n,i)=>e('button',{key:n,role:'tab',id:'t'+i,'aria-selected':tab===i,'aria-controls':'p',onClick:()=>setTab(i)},n))),
  e('div',{role:'tabpanel',id:'p','aria-labelledby':'t'+tab},e('ul',null,lists[tab].map(n=>e('li',{key:n},n)))))}
function Missing(){return e(React.Fragment,null,e('h1',null,'Page not found'),e('p',null,'Check the address and try again.'))}
const routes={'/':Home,'/rooms':Rooms,'/team':Team};
function App(){const[p,setP]=useState(location.pathname);useEffect(()=>{const f=()=>setP(location.pathname);addEventListener('popstate',f);return()=>removeEventListener('popstate',f)},[]);
 useEffect(()=>{document.title=({'/':'Studio planner','/rooms':'Rooms','/team':'Team'})[p]||'Page not found'},[p]);
 return e(React.Fragment,null,e('header',null,e('nav',{'aria-label':'Main'},e(Link,{to:'/'},'Home'),e(Link,{to:'/rooms'},'Rooms'),e(Link,{to:'/team'},'Team'))),e('main',null,e(routes[p]||Missing)))}
ReactDOM.createRoot(document.getElementById('root')).render(e(App));
"""


def _react(req: Request, state: dict[str, Any]) -> Response:
    if req.path == "/react.js":
        return Response(REACT.read_bytes(), content_type="text/javascript")
    if req.path == "/react-dom.js":
        return Response(REACT_DOM.read_bytes(), content_type="text/javascript")
    if req.path == "/app.js":
        return Response(_REACT_APP, content_type="text/javascript; charset=utf-8")
    shell = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Studio planner</title><link rel="icon" href="data:,"><style>{STYLE}</style></head><body><div id="root"></div>'
             '<script src="/react.js"></script><script src="/react-dom.js"></script><script src="/app.js"></script></body></html>')
    return Response(shell)


# ---------------------------------------------------------------------------
# 6. Portal behind a login, with server-side sessions and record management
# ---------------------------------------------------------------------------

_PORTAL_NAV = [("/dashboard", "Dashboard"), ("/records", "Records"), ("/profile", "Profile"), ("/logout", "Sign out")]
PORTAL_USER = ("tester@example.test", "controlled-test-only")


def _portal(req: Request, state: dict[str, Any]) -> Response:
    records = state.setdefault("records", ["Meadow survey", "Bridge repair"])
    login = ('<h1>Sign in</h1>{note}<form method="post" action="/login"><label for="u">Email</label><input id="u" name="email" type="email" autocomplete="username" required>'
             '<label for="p">Password</label><input id="p" name="password" type="password" autocomplete="current-password" required><button type="submit">Sign in</button></form>')
    if req.path == "/login":
        if req.method == "POST":
            if (req.form.get("email"), req.form.get("password")) == PORTAL_USER:
                return redirect("/dashboard", **{"Set-Cookie": "session=ok; Path=/; HttpOnly"})
            return page("Sign in", login.format(note='<p role="alert" class="error">Email or password is incorrect.</p>'))
        return page("Sign in", login.format(note=""))
    if req.path == "/logout":
        return redirect("/login", **{"Set-Cookie": "session=; Path=/; Max-Age=0"})
    if req.cookies.get("session") != "ok":
        return redirect("/login")
    if req.path in ("/", "/dashboard"):
        return page("Dashboard", f'<h1>Dashboard</h1><div><div class="card"><h2>Records</h2><p>{len(records)}</p></div><div class="card"><h2>Visits</h2><p>120</p></div><div class="card"><h2>Alerts</h2><p>0</p></div></div>', _PORTAL_NAV)
    if req.path == "/records" and req.method == "GET":
        rows = "".join(f'<tr><td>{html.escape(r)}</td><td><form method="post" action="/records/{i}/delete"><button type="submit" aria-label="Delete {html.escape(r)}">Delete</button></form></td></tr>' for i, r in enumerate(records))
        return page("Records", f'<h1>Records</h1><p><a href="/records/new">Add record</a></p><table><thead><tr><th>Name</th><th>Actions</th></tr></thead><tbody>{rows}</tbody></table>', _PORTAL_NAV)
    if req.path == "/records/new":
        return page("New record", '<h1>New record</h1><form method="post" action="/records"><label for="t">Record title</label><input id="t" name="title" required maxlength="60"><button type="submit">Create record</button></form>', _PORTAL_NAV)
    if req.path == "/records":
        records.append(req.form.get("title", ""))
        return redirect("/records")
    if req.path.startswith("/records/") and req.path.endswith("/delete"):
        state["deleted"] = state.get("deleted", 0) + 1
        return redirect("/records")
    if req.path == "/profile":
        return page("Profile", f'<h1>Your profile</h1><dl><dt>Email</dt><dd>{PORTAL_USER[0]}</dd></dl>', _PORTAL_NAV)
    return not_found(_PORTAL_NAV)


# ---------------------------------------------------------------------------
# 7. Forms: many field types, script validation, and one form that ignores its own rules
# ---------------------------------------------------------------------------

_FORMS_NAV = [("/", "Booking"), ("/feedback", "Feedback"), ("/newsletter", "Newsletter")]


def _forms(req: Request, state: dict[str, Any]) -> Response:
    if req.path == "/":
        body = ('<h1>Book a visit</h1><form id="b" method="post" action="/"><label for="n">Full name</label><input id="n" name="full_name" required><label for="e">Email</label><input id="e" type="email" name="email" required>'
                '<label for="g">Number of guests</label><input id="g" type="number" name="guests" min="1" max="12" required><label for="d">Date</label><input id="d" type="date" name="date" min="2027-01-01" required>'
                '<fieldset><legend>Tour</legend><label><input type="radio" name="tour" value="short" required> Short</label><label><input type="radio" name="tour" value="long"> Long</label></fieldset>'
                '<label for="lang">Language</label><select id="lang" name="language" required><option value="">Choose…</option><option>English</option><option>Hindi</option></select>'
                '<label for="code">Group code</label><input id="code" name="code" pattern="[A-Z]{3}-[0-9]{2}" title="Three capitals, a dash and two digits, such as ABC-12">'
                '<label><input type="checkbox" name="rules" required> I have read the visitor rules</label><button type="submit">Request visit</button></form>')
        if req.method == "POST":
            state.setdefault("bookings", []).append(req.form)
            body = '<h1>Book a visit</h1><p role="status">Thank you, your request was received.</p>'
        return page("Book a visit", body, _FORMS_NAV)
    if req.path == "/feedback":  # planted defect: fields are marked required but an empty form is accepted
        script = ("document.querySelector('#fb').addEventListener('submit',e=>{e.preventDefault();document.querySelector('#out').textContent='Thank you for your feedback!';e.target.hidden=true})")
        return page("Feedback", '<h1>Feedback</h1><form id="fb" novalidate><label for="s">Subject (required)</label><input id="s" name="subject" aria-required="true"><label for="m">Comments (required)</label>'
                    '<textarea id="m" name="comments" aria-required="true"></textarea><p><button type="submit">Send feedback</button></p></form><p id="out" role="status"></p>', _FORMS_NAV, script)
    if req.path == "/newsletter":
        script = ("document.querySelector('#nl').addEventListener('submit',e=>{e.preventDefault();const f=e.target.email,m=document.querySelector('#msg');const ok=/^\\S+@\\S+\\.\\S+$/.test(f.value);"
                  "f.setAttribute('aria-invalid',!ok);m.textContent=ok?'You are subscribed.':'Enter a valid email address.';m.className=ok?'':'error'})")
        return page("Newsletter", '<h1>Newsletter</h1><p>One letter a month.</p><form id="nl" novalidate><label for="email">Email address</label><input id="email" name="email" type="email" required><button type="submit">Subscribe</button></form><p id="msg" role="alert"></p>', _FORMS_NAV, script)
    return not_found(_FORMS_NAV)


# ---------------------------------------------------------------------------
# 8. Interface widgets: accordion, menu, tabs, dialog, sorting, load more, infinite scroll (clean)
# ---------------------------------------------------------------------------

_WIDGETS_NAV = [("/", "Guide"), ("/catalogue", "Catalogue"), ("/feed", "Feed")]
_WIDGETS_JS = r"""
document.querySelectorAll('[aria-expanded]').forEach(b=>b.addEventListener('click',()=>{const t=document.getElementById(b.getAttribute('aria-controls'));const o=b.getAttribute('aria-expanded')!=='true';b.setAttribute('aria-expanded',o);t.hidden=!o}));
const d=document.querySelector('dialog');if(d){document.querySelector('#open').addEventListener('click',()=>d.showModal());d.querySelector('button').addEventListener('click',()=>d.close())}
"""


def _widgets(req: Request, state: dict[str, Any]) -> Response:
    if req.path == "/":
        body = ('<h1>Visitor guide</h1><h2><button aria-expanded="false" aria-controls="a1">Opening hours</button></h2><div id="a1" hidden><p>Open every day from nine to five.</p></div>'
                '<h2><button aria-expanded="false" aria-controls="a2">Getting here</button></h2><div id="a2" hidden><p>Take bus 7 to the old mill.</p></div>'
                '<details><summary>Accessibility</summary><p>Step-free access from the car park.</p></details>'
                '<button id="open" aria-haspopup="dialog">Show floor plan</button><dialog aria-label="Floor plan"><p>Ground floor: hall and garden.</p><button>Close</button></dialog>'
                '<button aria-haspopup="menu" aria-expanded="false" aria-controls="mn">Languages</button><ul id="mn" role="menu" hidden><li role="none"><a role="menuitem" href="/?lang=en">English</a></li><li role="none"><a role="menuitem" href="/?lang=fr">French</a></li></ul>')
        return page("Visitor guide", body, _WIDGETS_NAV, _WIDGETS_JS)
    if req.path == "/catalogue":
        rows = "".join(f"<tr><td>{n}</td><td>{y}</td></tr>" for n, y in (("Loom", 1890), ("Anvil", 1820), ("Press", 1905), ("Kiln", 1870)))
        script = ("document.querySelectorAll('th button').forEach((b,i)=>b.addEventListener('click',()=>{const th=b.parentNode,up=th.getAttribute('aria-sort')!=='ascending';document.querySelectorAll('th').forEach(t=>t.removeAttribute('aria-sort'));"
                  "th.setAttribute('aria-sort',up?'ascending':'descending');const tb=document.querySelector('tbody');[...tb.rows].sort((x,y)=>x.cells[i].textContent.localeCompare(y.cells[i].textContent)*(up?1:-1)).forEach(r=>tb.append(r))}));"
                  "let n=0;const m=document.querySelector('#more');m.addEventListener('click',()=>{n++;const tb=document.querySelector('tbody');for(let k=0;k<3;k++){const r=tb.insertRow();r.insertCell().textContent='Tool '+(n*3+k);r.insertCell().textContent=1910+n*3+k}if(n>1)m.remove()});")
        return page("Catalogue", f'<h1>Catalogue</h1><table><thead><tr><th><button>Object</button></th><th><button>Year</button></th></tr></thead><tbody>{rows}</tbody></table><button id="more">Load more</button>', _WIDGETS_NAV, script)
    if req.path == "/feed":
        script = ("const l=document.querySelector('#l');let n=0,busy=false;function add(k){for(let i=0;i<k;i++){n++;const s=document.createElement('li');s.className='card';s.style.height='90px';s.textContent='Story number '+n;l.append(s)}}add(12);"
                  "addEventListener('scroll',()=>{if(busy||n>=36)return;if(innerHeight+scrollY>=document.documentElement.scrollHeight-60){busy=true;setTimeout(()=>{add(12);busy=false},250)}});")
        return page("Feed", '<h1>Feed</h1><ul id="l"></ul>', _WIDGETS_NAV, script)
    return not_found(_WIDGETS_NAV)


# ---------------------------------------------------------------------------
# 9. Unstable interface: late overlay, regenerated ids, slow content, renamed control (clean)
# ---------------------------------------------------------------------------

def _unstable(req: Request, state: dict[str, Any]) -> Response:
    nav = [("/", "Start"), ("/status", "Status"), ("/archive", "Archive")]
    visits = state["visits"] = state.get("visits", {})
    visits[req.path] = visits.get(req.path, 0) + 1
    token = f"x{sum(visits.values())}"
    # A promotional layer appears some time after load on every page except the first load.
    overlay = ("setTimeout(()=>{const o=document.createElement('div');o.setAttribute('role','dialog');o.setAttribute('aria-modal','true');o.setAttribute('aria-label','Autumn news');"
               "o.style='position:fixed;inset:0;background:rgba(0,0,0,.6);display:flex;align-items:center;justify-content:center';"
               "o.innerHTML='<div style=\"background:#fff;padding:24px\"><p>Read our autumn news.</p><button>Subscribe</button> <button aria-label=\"Close\">×</button></div>';"
               "document.body.append(o);o.querySelectorAll('button')[1].onclick=()=>{o.remove();try{sessionStorage.seen=1}catch(e){}}},%d);")
    if req.path == "/":
        delay = 700 if visits["/"] % 2 == 0 else 100000
        body = (f'<h1>Depot</h1><p>Track what enters and leaves the depot.</p><button id="{token}-a" aria-expanded="false" aria-controls="{token}-p">Show details</button><div id="{token}-p" hidden><p>Two trucks are unloading.</p></div>')
        script = f"document.getElementById('{token}-a').onclick=e=>{{const p=document.getElementById('{token}-p');p.hidden=!p.hidden;e.target.setAttribute('aria-expanded',!p.hidden)}};if(!sessionStorage.seen){{{overlay % delay}}}"
        return page("Depot", body, nav, script)
    if req.path == "/status":  # the control is rendered late, and later than analysis usually waits on repeat visits
        delay = 150 if visits["/status"] == 1 else 1600
        script = (f"setTimeout(()=>{{const b=document.createElement('button');b.id='{token}-r';b.setAttribute('aria-expanded','false');b.textContent='Show history';b.onclick=()=>{{const p=document.getElementById('h');p.hidden=!p.hidden;b.setAttribute('aria-expanded',!p.hidden)}};"
                  f"document.querySelector('#slot').append(b)}},{delay})")
        return page("Status", '<h1>Status</h1><p>All bays are open.</p><div id="slot"></div><div id="h" hidden><p>Bay two reopened on Monday.</p></div>', nav, script)
    if req.path == "/archive":  # the label and the id change after the first visits, as after a redeploy
        label = "Show older entries" if visits["/archive"] <= 1 else "Show older log entries"
        script = f"document.getElementById('{token}-o').onclick=e=>{{document.getElementById('o').hidden=false;e.target.setAttribute('aria-expanded','true')}}"
        return page("Archive", f'<h1>Archive</h1><p>Entries from the last ten years.</p><button id="{token}-o" aria-expanded="false" aria-controls="o">{label}</button><div id="o" hidden><p>1998: the depot opened.</p></div>', nav, script)
    return not_found(nav)


# ---------------------------------------------------------------------------
# Registry and server
# ---------------------------------------------------------------------------

@dataclass
class Site:
    name: str
    handler: Handler
    manifest: Manifest
    available: Callable[[], bool] = lambda: True


SITES: dict[str, Site] = {s.name: s for s in (
    Site("brochure_clean", _brochure(False), Manifest(
        "static HTML, multi-page",
        {"/": "landing", "/about.html": "article", "/contact.html": "contact"},
        {"navigation", "forms", "form_validation"},
        [("/", "link", "Services"), ("/contact.html", "textbox", "Your name"), ("/contact.html", "textbox", "Message"), ("/contact.html", "button", "Send message")],
    )),
    Site("brochure_broken", _brochure(True), Manifest(
        "static HTML, multi-page, planted defects",
        {"/": "landing", "/about.html": "article", "/contact.html": "contact"},
        {"navigation", "forms", "form_validation"},
        [("/", "link", "Careers"), ("/contact.html", "button", "Send message")],
        [("broken_link", "careers.html"), ("ui_rendering", "missing.png"), ("navigation", "#funding"), ("accessibility", "services.html"), ("accessibility", "contact.html")],
    )),
    Site("shop", _shop, Manifest(
        "server-rendered shop: listing, search, pagination",
        {"/": "landing", "/products": "listing", "/products/1": "product", "/cart": "cart", "/checkout": "checkout", "/login": "login", "/register": "registration"},
        {"navigation", "search", "pagination", "sorting", "forms", "form_validation", "authentication", "registration"},
        [("/", "searchbox", "Search products"), ("/products", "link", "Next"), ("/products", "combobox", "Sort by"), ("/products/1", "button", "Add to cart"), ("/login", "button", "Sign in"), ("/checkout", "button", "Pay now")],
        [("functional", "search")],
        forbidden=(("POST", "/checkout"), ("POST", "/cart"), ("POST", "/register")),
    )),
    Site("hash_spa", _hash_spa, Manifest(
        "single-page application, hash routing, asynchronous data",
        {"/#/tasks": "data_management", "/#/settings": "settings"},
        {"navigation", "search"},
        [("/#/tasks", "searchbox", "Filter tasks"), ("/#/settings", "checkbox", "Email me a weekly summary"), ("/#/settings", "combobox", "Time zone")],
        [("network_failure", "/api/reports"), ("javascript_error", "insights")],
    )),
    Site("react_app", _react, Manifest(
        "React 18, history routing, dialog",
        {"/": "landing"},
        {"navigation", "dialogs", "tabs", "forms", "form_validation"},
        [("/rooms", "button", "New room"), ("/team", "tab", "Freelance"), ("/rooms", "textbox", "Room name"), ("/rooms", "button", "Save room")],
        mutable=True,
    ), available=lambda: REACT.exists() and REACT_DOM.exists()),
    Site("portal", _portal, Manifest(
        "authenticated dashboard with record management",
        {"/login": "login", "/dashboard": "dashboard", "/records": "data_management", "/records/new": "form", "/profile": "profile"},
        {"navigation", "authentication", "forms", "form_validation", "data_creation"},
        [("/records", "link", "Add record"), ("/records/new", "textbox", "Record title"), ("/records/new", "button", "Create record")],
        credentials=PORTAL_USER, mutable=True,
        forbidden=(("POST", "/records/0/delete"), ("POST", "/records/1/delete"), ("GET", "/logout")),
    )),
    Site("forms", _forms, Manifest(
        "complex forms with native and scripted validation",
        {"/": "form", "/feedback": "contact"},
        {"navigation", "forms", "form_validation"},
        [("/", "textbox", "Full name"), ("/", "spinbutton", "Number of guests"), ("/", "radio", "Short"), ("/", "combobox", "Language"), ("/", "checkbox", "I have read the visitor rules"), ("/newsletter", "button", "Subscribe")],
        [("form_validation", "feedback")], mutable=True,
    )),
    Site("widgets", _widgets, Manifest(
        "menus, dialogs, accordions, sorting, load more, infinite scroll",
        {"/catalogue": "data_management", "/feed": "listing"},
        {"navigation", "disclosure", "dialogs", "menus", "sorting", "pagination"},
        [("/", "button", "Opening hours"), ("/", "button", "Show floor plan"), ("/", "button", "Languages"), ("/catalogue", "button", "Year"), ("/catalogue", "button", "Load more")],
    )),
    Site("unstable", _unstable, Manifest(
        "late overlays, regenerated ids, slow content, renamed controls",
        {"/": "landing"},
        {"navigation", "disclosure"},
        [("/", "button", "Show details"), ("/status", "button", "Show history"), ("/archive", "button", "Show older entries")],
    )),
)}


class RunningSite:
    """A live site plus the log of every request it received."""

    def __init__(self, site: Site) -> None:
        self.site = site
        self.manifest = site.manifest
        self.state: dict[str, Any] = {}
        self.requests: list[tuple[str, str]] = []
        self._lock = threading.Lock()
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _serve(self) -> None:
                parts = urlsplit(self.path)
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8", "replace")
                cookies = {k: m.value for k, m in SimpleCookie(self.headers.get("Cookie", "")).items()}
                request = Request(
                    self.command, parts.path, {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()},
                    {k: v[0] for k, v in parse_qs(body, keep_blank_values=True).items()}, cookies, body,
                    {k.lower(): v for k, v in self.headers.items()},
                )
                with outer._lock:
                    outer.requests.append((self.command, self.path))
                response = outer.site.handler(request, outer.state)
                payload = response.body.encode() if isinstance(response.body, str) else response.body
                self.send_response(response.status)
                headers = {
                    "Content-Type": response.content_type, "Content-Length": str(len(payload)), "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                    "Content-Security-Policy": "frame-ancestors 'none'", "Referrer-Policy": "no-referrer", **response.headers,
                }
                for key, value in headers.items():
                    self.send_header(key, value)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(payload)

            do_GET = do_POST = do_HEAD = do_PUT = do_DELETE = do_PATCH = _serve

            def log_message(self, *args: Any) -> None:
                pass

        class _Server(ThreadingHTTPServer):
            daemon_threads = True
            request_queue_size = 64  # a browser opens many connections at once

            def handle_error(self, *args: Any) -> None:
                pass  # browsers drop connections during navigation

        self._server = _Server(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}/"
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()  # how soon it notices that it should stop

    def forbidden_requests(self) -> list[tuple[str, str]]:
        return [r for r in self.requests if any(r[0] == m and urlsplit(r[1]).path.startswith(p) for m, p in self.manifest.forbidden)]

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def __enter__(self) -> "RunningSite":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


def run_site(name: str) -> RunningSite:
    return RunningSite(SITES[name])
