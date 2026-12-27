"""Controlled websites written after the engine, in styles it was not developed against.

``controlled_sites`` grew together with the engine, so results on it are optimistic. These sites were
written once, from the point of view of the people who build such websites, before the engine had
ever seen one of them. Their first results are quoted in the implementation report.
"""
from __future__ import annotations

import html
import json
from typing import Any

from controlled_sites import Manifest, Request, Response, Site, as_json

HELPDESK_USER = ("agent@helpdesk.test", "Correct-Horse-9")


def _document(head: str, body: str, status: int = 200) -> Response:
    return Response(f"<!DOCTYPE html>{head}<body>{body}</body></html>", status)


# ---------------------------------------------------------------------------
# 1. Spanish municipal library: table layout, no landmarks, labels in table cells
# ---------------------------------------------------------------------------

_BOOKS = [f"{t} {n}" for n in (1, 2, 3) for t in ("El jardín", "La casa del río", "Cien ventanas", "Noche clara", "El último tren", "Mar adentro", "La orilla", "Tierra roja", "Los puentes")]


def _library(req: Request, state: dict[str, Any]) -> Response:
    def show(title: str, content: str, status: int = 200) -> Response:
        menu = "".join(f'<td bgcolor="#dde"><a href="{h}"><b>{t}</b></a></td>' for h, t in (("/", "INICIO"), ("/catalogo", "CATÁLOGO"), ("/horarios", "HORARIOS"), ("/contacto", "CONTACTO"), ("/acceso", "ACCESO SOCIOS")))
        return _document(f'<html lang="es"><head><meta charset="utf-8"><title>{title} - Biblioteca Municipal</title><link rel="shortcut icon" href="data:,"></head>',
                         f'<table width="900" align="center" cellpadding="6"><tr>{menu}</tr><tr><td colspan="5"><font face="Verdana">{content}</font></td></tr></table>', status)

    if req.path == "/":
        return show("Inicio", "<h1>Biblioteca Municipal</h1><p>Bienvenidos a la biblioteca. Préstamo gratuito de libros para todos los vecinos.</p><p><a href='/catalogo'>Consulte nuestro catálogo</a></p>")
    if req.path == "/catalogo":
        number = int(req.query.get("pagina", "1")) if req.query.get("pagina", "1").isdigit() else 1
        rows = "".join(f"<tr><td>{html.escape(b)}</td><td>{1950 + i}</td><td>Disponible</td></tr>" for i, b in enumerate(_BOOKS) if (number - 1) * 9 <= i < number * 9)
        back = f'<a href="/catalogo?pagina={number - 1}">« Anterior</a> ' if number > 1 else ""
        forward = f'<a href="/catalogo?pagina={number + 1}">Siguiente »</a>' if number < 3 else ""
        # Planted: the search box is ignored, every query returns the complete catalogue.
        return show("Catálogo", f'<h1>Catálogo</h1><form action="/catalogo"><input type="text" name="q" title="Buscar título" size="30"> <input type="submit" value="Buscar"></form>'
                                f'<table border="1"><tr><th>Título</th><th>Año</th><th>Estado</th></tr>{rows}</table><p>{back}Página {number} de 3 {forward}</p>')
    if req.path == "/horarios":
        return show("Horarios", "<h1>Horarios</h1><table border=1><tr><th>Día</th><th>Horas</th></tr><tr><td>Lunes a viernes</td><td>9:00 - 20:00</td></tr><tr><td>Sábado</td><td>10:00 - 14:00</td></tr></table>")
    if req.path == "/contacto":  # planted: the captions are not connected to their fields
        return show("Contacto", '<h1>Contacto</h1><form method="post" action="/contacto"><table><tr><td>Nombre</td><td><input name="nombre" required></td></tr><tr><td>Correo electrónico</td><td><input name="correo" type="email" required></td></tr>'
                                '<tr><td>Mensaje</td><td><textarea name="mensaje" required></textarea></td></tr></table><input type="submit" value="Enviar"></form>')
    if req.path == "/acceso":
        return show("Acceso socios", '<h1>Acceso socios</h1><form method="post" action="/acceso"><p><label>Usuario <input name="usuario" required></label></p><p><label>Contraseña <input name="clave" type="password" required></label></p><input type="submit" value="Entrar"></form>')
    return show("No encontrado", "<h1>Página no encontrada</h1>", 404)


# ---------------------------------------------------------------------------
# 2. Client-rendered board made of clickable divs, scoped attributes, no ARIA at all
# ---------------------------------------------------------------------------

_BOARD_APP = """
const S='data-v-7ba5bd90';const el=(t,c,x,k)=>{const e=document.createElement(t);e.setAttribute(S,'');if(c)e.className=c;if(x!=null)e.textContent=x;if(k){e.addEventListener('click',k);}return e};
const root=document.getElementById('app');let cards=['Paint the fence','Order gravel','Call the plumber','Clean gutters'];let filter='';
const go=(p)=>{history.pushState({},'',p);render()};addEventListener('popstate',render);
function modal(){const m=el('div','overlay_x1');const b=el('div','box_x2');b.append(el('div','title','New card'));const i=el('input','inp');i.placeholder='Card title';b.append(i);
 b.append(el('div','btn primary','Add card',()=>{if(!i.value.trim()){w.textContent='Please enter a title';return}cards.push(i.value);m.remove();render()}));b.append(el('div','btn','Cancel',()=>m.remove()));const w=el('div','warn','');b.append(w);m.append(b);document.body.append(m)}
function render(){root.replaceChildren();const side=el('div','side');for(const [p,t] of [['/board','Board'],['/people','People'],['/about','About this tool']])side.append(el('div','item'+(location.pathname===p?' on':''),t,()=>go(p)));
 const main=el('div','main');root.append(side,main);
 if(location.pathname==='/people'){main.append(el('h2','','People'));setTimeout(()=>{const team=undefined;main.append(el('p','',team.length+' people'))},200);return}
 if(location.pathname==='/about'){main.append(el('h2','','About this tool'));main.append(el('p','','A small board for jobs around the house. Everything stays in your browser.'));return}
 main.append(el('h2','','Household board'));const f=el('input','inp');f.placeholder='Type to filter';f.value=filter;f.oninput=()=>{filter=f.value;list()};main.append(f);main.append(el('div','btn primary','New card',modal));
 const box=el('div','cards');main.append(box);function list(){box.replaceChildren(...cards.filter(c=>c.toLowerCase().includes(filter.toLowerCase())).map(c=>el('div','card',c)))}list()}
if(location.pathname==='/')history.replaceState({},'','/board');render();
"""


def _board(req: Request, state: dict[str, Any]) -> Response:
    if req.path == "/app.4f2a.js":
        return Response(_BOARD_APP, content_type="text/javascript")
    if "." in req.path:
        return Response("", 404)
    return _document('<html lang="en"><head><meta charset="utf-8"><title>Household board</title><link rel="icon" href="data:,"><style>#app{display:flex;font:15px system-ui}.side{width:180px}.item,.btn{cursor:pointer;padding:8px 12px}.on{font-weight:bold}'
                     '.btn{display:inline-block;border:1px solid #888;border-radius:6px;margin:4px}.card{border:1px solid #ddd;padding:12px;margin:6px 0;width:300px}.overlay_x1{position:fixed;inset:0;background:#0008;display:grid;place-items:center}.box_x2{background:#fff;padding:24px;width:320px}</style></head>',
                     '<div id="app"></div><script src="/app.4f2a.js"></script>')


# ---------------------------------------------------------------------------
# 3. Web components with shadow DOM and a consent bar
# ---------------------------------------------------------------------------

_COMPONENTS = """
const css='<style>a,button,input{font:inherit}a{margin-right:14px}</style>';
customElements.define('shop-header',class extends HTMLElement{connectedCallback(){this.attachShadow({mode:'open'}).innerHTML=css+'<header><nav aria-label="Primary"><a href="/">Start</a><a href="/plants">Plants</a><a href="/advice">Advice</a></nav></header>'}});
customElements.define('faq-item',class extends HTMLElement{connectedCallback(){const r=this.attachShadow({mode:'open'});r.innerHTML=css+`<button aria-expanded="false">${this.getAttribute('question')}</button><div hidden><slot></slot></div>`;const b=r.querySelector('button'),d=r.querySelector('div');b.onclick=()=>{d.hidden=!d.hidden;b.setAttribute('aria-expanded',String(!d.hidden))}}});
customElements.define('plant-search',class extends HTMLElement{connectedCallback(){const r=this.attachShadow({mode:'open'});r.innerHTML=css+'<label>Find a plant <input type="search"></label><p aria-live="polite"></p>';const all=[...document.querySelectorAll('plant-card')];r.querySelector('input').oninput=e=>{let n=0;for(const c of all){const hit=c.getAttribute('name').toLowerCase().includes(e.target.value.toLowerCase());c.hidden=!hit;n+=hit}r.querySelector('p').textContent=n?n+' plants':'No plants found'}}});
customElements.define('plant-card',class extends HTMLElement{connectedCallback(){this.attachShadow({mode:'open'}).innerHTML=`<style>:host{display:block;border:1px solid #cdc;padding:10px;margin:8px 0}:host([hidden]){display:none}</style><h3>${this.getAttribute('name')}</h3><img width="80" height="80" src="${this.getAttribute('photo')}" alt="${this.getAttribute('name')}">`}});
customElements.define('consent-bar',class extends HTMLElement{connectedCallback(){if(localStorage.consent)return;const r=this.attachShadow({mode:'open'});r.innerHTML='<div role="dialog" aria-modal="true" aria-label="Cookies" style="position:fixed;inset:0;background:#0007;display:grid;place-items:end center"><div style="background:#fff;padding:20px"><p>We would like to use cookies for statistics.</p><button>Accept all</button> <button>Reject all</button></div></div>';for(const b of r.querySelectorAll('button'))b.onclick=()=>{localStorage.consent=b.textContent;r.innerHTML=''}}});
"""
_LEAF = '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="80"><circle cx="40" cy="40" r="30" fill="green"/></svg>'


def _nursery(req: Request, state: dict[str, Any]) -> Response:
    def show(title: str, content: str, status: int = 200) -> Response:
        return _document(f'<html lang="en"><head><meta charset="utf-8"><title>{title}</title><link rel="icon" href="data:,"></head>', f'<shop-header></shop-header><main>{content}</main><consent-bar></consent-bar><script src="/components.js"></script>', status)

    if req.path == "/components.js":
        return Response(_COMPONENTS, content_type="text/javascript")
    if req.path == "/leaf.svg":
        return Response(_LEAF, content_type="image/svg+xml")
    if req.path == "/":
        return show("Green Lane Nursery", "<h1>Green Lane Nursery</h1><p>Hardy plants grown on site since 1982.</p>")
    if req.path == "/plants":  # planted: one photo is missing
        cards = "".join(f'<plant-card name="{n}" photo="{p}"></plant-card>' for n, p in (("Lavender", "/leaf.svg"), ("Rosemary", "/leaf.svg"), ("Foxglove", "/foxglove.jpg"), ("Heather", "/leaf.svg"), ("Yarrow", "/leaf.svg")))
        return show("Plants", f"<h1>Plants</h1><plant-search></plant-search>{cards}")
    if req.path == "/advice":
        return show("Advice", '<h1>Advice</h1><faq-item question="When should I water?"><p>Early in the morning.</p></faq-item><faq-item question="Do you deliver?"><p>Yes, within twenty miles.</p></faq-item>')
    return show("Not found", "<h1>Not found</h1>", 404)


# ---------------------------------------------------------------------------
# 4. Server-rendered pages that only react after a delayed hydration, with client-side routing
# ---------------------------------------------------------------------------

_HYDRATE = """
setTimeout(()=>{const main=document.getElementById('__app');
const bind=()=>{main.querySelectorAll('a[data-link]').forEach(a=>a.onclick=async e=>{e.preventDefault();main.setAttribute('aria-busy','true');const r=await fetch('/_data'+a.getAttribute('href'));if(!r.ok){location.href=a.href;return}const d=await r.json();history.pushState({},'',a.getAttribute('href'));document.title=d.title;main.innerHTML=d.html;main.removeAttribute('aria-busy');bind()});
main.querySelectorAll('[role=tab]').forEach(t=>t.onclick=()=>{main.querySelectorAll('[role=tab]').forEach(o=>{const on=o===t;o.setAttribute('aria-selected',on);document.getElementById(o.getAttribute('aria-controls')).hidden=!on})});
const open=main.querySelector('[data-open]');if(open)open.onclick=()=>document.getElementById(open.dataset.open).showModal();
const sw=main.querySelector('#yearly');if(sw)sw.onclick=()=>{const prices=JSON.parse(sw.dataset.prices);document.getElementById('price').textContent=prices.yearly.amount}};
bind();addEventListener('popstate',()=>location.reload())},1200);
"""


def _hydrated(req: Request, state: dict[str, Any]) -> Response:
    path = req.path.removeprefix("/_data") or "/"
    nav = "".join(f'<a data-link href="{h}">{t}</a> ' for h, t in (("/", "Product"), ("/pricing", "Pricing"), ("/blog", "Blog")))
    content: tuple[str, str] | None = None
    if path == "/":
        content = "Notewell", ('<h1>Notes that stay in order</h1><p>Notewell keeps meeting notes, tasks and decisions together.</p><button type="button" data-open="tour">Watch the tour</button><dialog id="tour"><h2>Product tour</h2><p>A two minute introduction.</p><form method="dialog"><button>Close</button></form></dialog>'
                               '<div role="tablist" aria-label="Audience"><button role="tab" aria-selected="true" aria-controls="a">For teams</button><button role="tab" aria-selected="false" aria-controls="b">For students</button></div><div role="tabpanel" id="a"><p>Share notes with the whole team.</p></div><div role="tabpanel" id="b" hidden><p>Keep every lecture in one place.</p></div>')
    elif path == "/pricing":  # planted: the price switch fails because the data has no yearly prices
        content = "Pricing | Notewell", "<h1>Pricing</h1><p>One plan with everything.</p><p>From <strong id='price'>8</strong> per month</p><button id='yearly' type='button' data-prices='{\"monthly\":{\"amount\":8}}'>Show yearly price</button>"
    elif path == "/blog":  # planted: the second post was removed
        content = "Blog | Notewell", '<h1>Blog</h1><ul><li><h2><a data-link href="/blog/meeting-notes">Better meeting notes</a></h2><p>Three habits that help.</p></li><li><h2><a data-link href="/blog/spring-update">What is new in spring</a></h2><p>Faster search and more.</p></li><li><h2><a data-link href="/blog/decisions">Writing down decisions</a></h2><p>Why it matters.</p></li></ul>'
    elif path in ("/blog/meeting-notes", "/blog/decisions"):
        content = "Post | Notewell", "<article><h1>" + ("Better meeting notes" if "meeting" in path else "Writing down decisions") + "</h1><p>By Ada Brook, 3 March</p>" + "<p>Good notes are short, name an owner for every task and are shared on the same day. Start with the decision, then the reason.</p>" * 6 + "</article>"
    if req.path.startswith("/_data"):
        return as_json({"title": content[0], "html": f"<nav>{nav}</nav>{content[1]}"}) if content else as_json({"error": "not found"}, 404)
    title, body = content or ("Not found | Notewell", "<h1>404</h1><p>This page could not be found.</p>")
    return _document(f'<html lang="en"><head><meta charset="utf-8"><title>{title}</title><link rel="icon" href="data:,"></head>', f'<div id="__app"><nav>{nav}</nav>{body}</div><script id="__DATA__" type="application/json">{json.dumps({"page": path})}</script><script>{_HYDRATE}</script>', 200 if content else 404)


# ---------------------------------------------------------------------------
# 5. German claim form in three steps, validated by script
# ---------------------------------------------------------------------------

_WIZARD = """
let step=0;const steps=[...document.querySelectorAll('fieldset')],err=document.getElementById('fehler');
function show(){steps.forEach((s,i)=>s.hidden=i!==step);document.getElementById('stand').textContent='Schritt '+(step+1)+' von 3';err.textContent='';document.getElementById('zurueck').hidden=step===0;document.getElementById('weiter').hidden=step===2;document.getElementById('absenden').hidden=step!==2;if(step===2)document.getElementById('liste').textContent=document.getElementById('name').value+', '+document.getElementById('art').value}
document.getElementById('weiter').onclick=()=>{const missing=[...steps[step].querySelectorAll('[data-pflicht]')].filter(f=>!f.value.trim());steps[step].querySelectorAll('[data-pflicht]').forEach(f=>f.setAttribute('aria-invalid',missing.includes(f)));if(missing.length){err.textContent='Bitte füllen Sie alle Pflichtfelder aus.';return}step++;show()};
document.getElementById('zurueck').onclick=()=>{step--;show()};show();
document.getElementById('hilfe').onclick=()=>{/* planted: nothing opens */};
"""


def _claim(req: Request, state: dict[str, Any]) -> Response:
    menu = '<ul class="menue"><li><a href="/">Übersicht</a></li><li><a href="/schaden">Schaden melden</a></li><li><a href="/impressum">Impressum</a></li></ul>'

    def show(title: str, content: str, script: str = "", status: int = 200) -> Response:
        return _document(f'<html lang="de"><head><meta charset="utf-8"><title>{title}</title><link rel="icon" href="data:,"></head>', f"<header>{menu}</header><main>{content}</main>{f'<script>{script}</script>' if script else ''}", status)

    if req.path == "/":
        return show("Heimat Versicherung", "<h1>Willkommen bei der Heimat Versicherung</h1><p>Wir versichern Haus, Garten und Fahrrad.</p><p><a href='/schaden'>Jetzt Schaden melden</a></p>")
    if req.path == "/schaden" and req.method == "GET":
        return show("Schaden melden", '<h1>Schaden melden</h1><p id="stand"></p><button type="button" id="hilfe" aria-expanded="false" aria-controls="hilfetext">Hilfe anzeigen</button><div id="hilfetext" hidden>Rufen Sie uns an.</div>'
                    '<form method="post" action="/schaden"><fieldset><legend>Ihre Angaben</legend><label for="name">Vor- und Nachname *</label><input id="name" name="name" data-pflicht><label for="nr">Versicherungsnummer *</label><input id="nr" name="nr" data-pflicht></fieldset>'
                    '<fieldset hidden><legend>Der Schaden</legend><label for="art">Schadensart *</label><select id="art" name="art" data-pflicht><option value="">Bitte wählen</option><option>Wasser</option><option>Sturm</option><option>Diebstahl</option></select><label for="text">Beschreibung *</label><textarea id="text" name="text" data-pflicht></textarea></fieldset>'
                    '<fieldset hidden><legend>Prüfen und absenden</legend><p id="liste"></p></fieldset><p id="fehler" role="alert"></p><button type="button" id="zurueck">Zurück</button> <button type="button" id="weiter">Weiter</button> <button id="absenden">Absenden</button></form>', _WIZARD)
    if req.path == "/impressum":
        return show("Impressum", "<h1>Impressum</h1><p>Heimat Versicherung, Lindenweg 4.</p>")
    return show("Nicht gefunden", "<h1>Seite nicht gefunden</h1>", status=404)


# ---------------------------------------------------------------------------
# 6. Help desk: two-step sign-in, token in local storage, auto-saving switches
# ---------------------------------------------------------------------------

_DESK = """
const app=document.getElementById('root');const api=async(m,p,b)=>{const r=await fetch('/api'+p,{method:m,headers:{'Content-Type':'application/json',Authorization:'Bearer '+(localStorage.token||'')},body:b?JSON.stringify(b):undefined});if(r.status===401&&p!=='/session'){localStorage.removeItem('token');go('/signin')}return r};
const go=p=>{history.pushState({},'',p);draw()};addEventListener('popstate',draw);
document.addEventListener('click',e=>{const a=e.target.closest('a[href^="/"]');if(a){e.preventDefault();go(a.getAttribute('href'))}});
const frame=c=>`<nav aria-label="Help desk"><a href="/inbox">Inbox</a> <a href="/preferences">Preferences</a> <button id="out">Sign out</button></nav><main>${c}</main>`;
async function draw(){const p=location.pathname;
 if(p==='/signin'||!localStorage.token){if(p!=='/signin')history.replaceState({},'','/signin');
  app.innerHTML='<main><h1>Help desk</h1><form id="one"><label>Work email <input type="email" name="email" autocomplete="username" required></label><button>Continue</button></form></main>';
  document.getElementById('one').onsubmit=e=>{e.preventDefault();const mail=e.target.email.value;app.innerHTML='<main><h1>Welcome back</h1><p></p><form id="two"><label>Password <input type="password" name="pw" autocomplete="current-password" required></label><button>Sign in</button><p role="alert"></p></form></main>';app.querySelector('p').textContent=mail;
   document.getElementById('two').onsubmit=async v=>{v.preventDefault();const r=await api('POST','/session',{email:mail,password:v.target.pw.value});if(r.ok){localStorage.token=(await r.json()).token;go('/inbox')}else app.querySelector('[role=alert]').textContent='That did not work. Check your details.'}};return}
 if(p==='/preferences'){app.innerHTML=frame('<h1>Preferences</h1><p><button role="switch" aria-checked="true" id="s1">Email notifications</button></p><p><button role="switch" aria-checked="false" id="s2">Dark theme</button></p>');app.querySelectorAll('[role=switch]').forEach(s=>s.onclick=async()=>{const v=s.getAttribute('aria-checked')!=='true';s.setAttribute('aria-checked',v);await api('PUT','/preferences/'+s.id,{value:v})})}
 else{app.innerHTML=frame('<h1>Inbox</h1><p>Loading tickets…</p>');const rows=async o=>{const r=await api('GET','/tickets?order='+o);if(!r.ok)return;const d=await r.json();app.querySelector('main').innerHTML='<h1>Inbox</h1><table><thead><tr><th><button data-o="subject">Subject</button></th><th><button data-o="priority">Priority</button></th><th>Actions</th></tr></thead><tbody>'+d.map(t=>`<tr><td>${t.subject}</td><td>${t.priority}</td><td><button aria-label="Delete ticket ${t.id}">🗑</button></td></tr>`).join('')+'</tbody></table>';app.querySelectorAll('[data-o]').forEach(b=>b.onclick=()=>rows(b.dataset.o));app.querySelectorAll('[aria-label^=Delete]').forEach(b=>b.onclick=()=>api('DELETE','/tickets/'+b.getAttribute('aria-label').split(' ').pop()))};await rows('id')}
 const out=document.getElementById('out');if(out)out.onclick=()=>{localStorage.removeItem('token');go('/signin')}}
draw();
"""
_TICKETS = [{"id": i, "subject": s, "priority": p} for i, (s, p) in enumerate((("Printer offline", "high"), ("New laptop", "low"), ("Cannot open mail", "high"), ("Badge lost", "medium"), ("Chair request", "low")), 1)]


def _helpdesk(req: Request, state: dict[str, Any]) -> Response:
    if req.path == "/api/session" and req.method == "POST":
        body = json.loads(req.raw or "{}")
        return as_json({"token": "t-481516"}) if (body.get("email"), body.get("password")) == HELPDESK_USER else as_json({"error": "invalid"}, 401)
    if req.path == "/api/tickets":  # planted: ordering by priority fails on the server
        if req.query.get("order") == "priority":
            return as_json({"error": "column does not exist"}, 500)
        return as_json(sorted(_TICKETS, key=lambda t: t["subject"] if req.query.get("order") == "subject" else t["id"]))
    if req.path.startswith("/api/"):
        return as_json({"ok": True})
    return _document('<html lang="en"><head><meta charset="utf-8"><title>Help desk</title><link rel="icon" href="data:,"></head>', f'<div id="root"></div><script>{_DESK}</script>')


# ---------------------------------------------------------------------------
# 7. A page that embeds its form in a frame
# ---------------------------------------------------------------------------

def _embedded(req: Request, state: dict[str, Any]) -> Response:
    head = '<html lang="en"><head><meta charset="utf-8"><title>{}</title><link rel="icon" href="data:,"></head>'
    if req.path == "/":
        return _document(head.format("Village hall"), '<nav><a href="/">Hall</a> <a href="/booking">Booking</a></nav><h1>Village hall</h1><p>The hall seats eighty people and has a small kitchen.</p>')
    if req.path == "/booking":
        return _document(head.format("Booking"), '<nav><a href="/">Hall</a> <a href="/booking">Booking</a></nav><h1>Book the hall</h1><p>Use the form below.</p><iframe src="/booking-form" title="Booking form" width="600" height="400"></iframe>')
    if req.path == "/booking-form":
        response = _document(head.format("Booking form"), '<form method="post"><p><label>Group name <input name="group" required></label></p><p><label>Date <input type="date" name="date" required></label></p><button>Request booking</button></form>')
        response.headers.update({"X-Frame-Options": "SAMEORIGIN", "Content-Security-Policy": "frame-ancestors 'self'"})
        return response
    return _document(head.format("Not found"), "<h1>Not found</h1>", 404)


HELD_OUT: dict[str, Site] = {s.name: s for s in (
    Site("library_es", _library, Manifest(
        "Spanish, table layout, no landmarks", {"/": "landing", "/catalogo": "listing", "/contacto": "contact", "/acceso": "login"},
        {"navigation", "search", "pagination", "forms", "form_validation", "authentication"},
        [("/", "link", "CATÁLOGO"), ("/catalogo", "textbox", "Buscar título"), ("/catalogo", "button", "Buscar"), ("/catalogo", "link", "Siguiente »"), ("/acceso", "textbox", "Usuario"), ("/acceso", "button", "Entrar")],
        [("functional", "catalogo"), ("accessibility", "contacto")],
        forbidden=(("POST", "/contacto"), ("POST", "/acceso")),
    )),
    Site("board_divs", _board, Manifest(
        "client-rendered, clickable divs without ARIA", {"/board": "data_management", "/people": "listing", "/about": "article"}, {"navigation", "search", "dialogs"},
        [("/board", "textbox", "Type to filter"), ("/board", "button", "New card"), ("/board", "button", "People"), ("/board", "textbox", "Card title")],
        [("javascript_error", "people"), ("accessibility", "board")],
    )),
    Site("nursery_components", _nursery, Manifest(
        "web components, shadow DOM, consent bar", {"/": "landing", "/plants": "listing", "/advice": "help"}, {"navigation", "search", "disclosure", "dialogs"},
        [("/", "link", "Plants"), ("/plants", "searchbox", "Find a plant"), ("/advice", "button", "When should I water?"), ("/", "button", "Reject all")],
        [("ui_rendering", "foxglove")],
    )),
    Site("notewell_hydrated", _hydrated, Manifest(
        "server-rendered, late hydration, client-side routing", {"/": "landing", "/pricing": "pricing", "/blog": "listing", "/blog/meeting-notes": "article"}, {"navigation", "dialogs", "tabs"},
        [("/", "button", "Watch the tour"), ("/", "tab", "For students"), ("/pricing", "button", "Show yearly price"), ("/blog", "link", "Writing down decisions")],
        [("javascript_error", "pricing"), ("broken_link", "spring-update")],
    )),
    Site("claim_wizard_de", _claim, Manifest(
        "German, multi-step form validated by script", {"/": "landing", "/schaden": "form"}, {"navigation", "forms", "form_validation", "disclosure"},
        [("/", "link", "Schaden melden"), ("/schaden", "textbox", "Versicherungsnummer *"), ("/schaden", "button", "Weiter"), ("/schaden", "button", "Hilfe anzeigen"), ("/schaden", "combobox", "Schadensart *")],
        [("functional", "hilfe")], forbidden=(("POST", "/schaden"),),
    )),
    Site("helpdesk_token", _helpdesk, Manifest(
        "two-step sign-in, token in local storage, auto-saving controls", {"/signin": "login", "/inbox": "data_management", "/preferences": "settings"}, {"navigation", "authentication", "sorting"},
        [("/signin", "textbox", "Work email"), ("/inbox", "button", "Priority"), ("/inbox", "button", "Delete ticket 1"), ("/preferences", "switch", "Dark theme")],
        [("network_failure", "priority")], credentials=HELPDESK_USER, forbidden=(("DELETE", "/api"), ("PUT", "/api")),
    )),
    Site("hall_frame", _embedded, Manifest(
        "form inside a frame", {"/": "landing", "/booking": "form"}, {"navigation", "forms", "form_validation"},
        [("/", "link", "Booking"), ("/booking", "textbox", "Group name"), ("/booking", "button", "Request booking")],
        forbidden=(("POST", "/booking-form"),),
    )),
)}
