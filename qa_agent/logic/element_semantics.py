"""Meaning of interface elements: what they do, how risky they are, what data they expect.

Decisions rest on language-independent structure first (roles, ARIA state, input types,
``rel``/``href``, form membership) and on a small vocabulary second. The vocabulary is generic
interface language, never the wording of a particular site. Safety-relevant words are matched in
several languages because missing one of those is costly; convenience words are mostly English,
which is a documented limitation.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlparse

from qa_agent.core.site_models import ElementDescriptor, FormModel
from qa_agent.logic.safety import is_consequential, normal_path


class Purpose:
    NAVIGATE = "navigate"
    NAVIGATE_EXTERNAL = "navigate_external"
    IN_PAGE_ANCHOR = "in_page_anchor"
    SUBMIT = "submit"
    SEARCH_INPUT = "search_input"
    SEARCH_SUBMIT = "search_submit"
    INPUT = "input"
    TOGGLE = "toggle"
    SELECT = "select"
    TAB = "tab"
    DISCLOSURE = "disclosure"
    MENU = "menu"
    DIALOG_OPEN = "dialog_open"
    DISMISS = "dismiss"
    PAGE_NEXT = "page_next"
    PAGE_PREVIOUS = "page_previous"
    PAGE_NUMBER = "page_number"
    STEP_NEXT = "step_next"
    STEP_BACK = "step_back"
    LOAD_MORE = "load_more"
    SORT = "sort"
    FILTER = "filter"
    VIEW = "view"
    CREATE = "create"
    EDIT = "edit"
    MUTATE = "mutate"
    LOGIN = "login"
    REGISTER = "register"
    LOGOUT = "logout"
    DESTRUCTIVE = "destructive"
    PAYMENT = "payment"
    DOWNLOAD = "download"
    UPLOAD = "upload"
    ACTION = "action"


class Risk:
    SAFE = "safe"              # observation, navigation, reversible view state
    UNCERTAIN = "uncertain"    # effect cannot be inferred from the interface
    MUTATING = "mutating"      # likely to persist data
    PROHIBITED = "prohibited"  # payment, deletion, session termination: never automated


def _words(*items: str) -> re.Pattern[str]:
    return re.compile(r"(?<![\w-])(?:" + "|".join(items) + r")(?![\w])", re.IGNORECASE)


# Ending something a person owns: a verb, then words such as "my", then what is ended. German puts the verb last.
_OWNED = (
    r"(?:accounts?|profile|subscription|membership|plan|orders?|bookings?|reservations?|appointments?|contracts?|polic(?:y|ies)|data|history|cart|basket|database|table|"
    r"workspace|organi[sz]ation|team|project|draft|users?|members?|customers?|"
    r"cuenta|suscripci[oó]n|pedido|reserva|contrato|compte|abonnement|commande|r[eé]servation|contrat|konto|abo|bestellung|buchung|reservierung|vertrag|"
    r"abbonamento|ordine|prenotazione|contratto|conta|assinatura|encomenda)"
)
_OF_MINE = r"(?:(?:my|your|the|this|our|all|an?|mi|su|tu|la|el|mon|ma|votre|mein|meine|das|den|die|il|mio|minha|meu|sua|seu|l['’])\s*)*"
_ENDS_SOMETHING = _words(
    r"(?:close|cancel|end|terminate|disable|suspend|block|ban|leave|reset|clear|empty|drop|discard|void|delete|remove|erase|deactivate|"
    r"cerrar|cancelar|anular|fermer|annuler|r[eé]silier|chiudi|annulla|disdici|encerrar)\s+" + _OF_MINE + _OWNED
    + r"(?!\s+(?:menu|panel|details?|settings|dialog|window|tab|search|filters?|list|view))",
    _OWNED + r"\s+(?:schlie[sß]+en|k[uü]ndigen|beenden|stornieren|deaktivieren)",
)
_DESTRUCTIVE = _words(
    r"delete\w*", r"remove", r"destroy", r"erase", r"purge", r"wipe", r"deactivate", r"terminate", r"revoke",
    r"cancel (?:subscription|account|order|membership|plan)", r"close account", r"unsubscribe", r"reset (?:all|data|database|everything)",
    r"transfer ownership", r"factory reset", r"clear (?:all|data|database|history|cart)", r"empty (?:cart|trash|bin)", r"shut ?down", r"uninstall",
    # es, fr, de, pt, it
    r"eliminar", r"borrar", r"supprimer", r"effacer", r"l[oö]schen", r"entfernen", r"excluir", r"apagar", r"elimina", r"cancella",
    r"k[uü]ndigen", r"stornieren", r"deaktivieren", r"r[eé]silier", r"d[eé]sactiver", r"disdire", r"disdici", r"disattiva", r"dar(?:se)? de baja", r"desactivar", r"desativar",
)
_PAYMENT = _words(
    r"pay", r"pay now", r"payment", r"buy", r"buy now", r"purchase", r"checkout", r"check out", r"place (?:an? |your |the )?order",
    r"confirm (?:your |the )?order", r"complete (?:your |the )?(?:order|purchase)", r"submit order", r"donate", r"transfer (?:funds|money)", r"send money",
    r"withdraw", r"refund", r"subscribe now", r"start (?:free )?trial",
    r"pagar", r"comprar", r"payer", r"acheter", r"bezahlen", r"kaufen", r"acquista", r"paga",
    r"order now", r"(?:upgrade|change|switch) (?:my |your |the )?plan", r"upgrade now", r"place (?:a |your )?bid", r"(?:transfer|send) [€$£]?\s?\d[\d.,]*",
    r"bestellen", r"[uü]berweisen", r"(?:realizar|finalizar|hacer|confirmar|tramitar) (?:el |su |tu |o |seu )?(?:pedido|compra)", r"transferir",
    r"(?:passer|valider|confirmer) (?:la |ma |votre )?commande", r"commander", r"ordina(?: ora)?", r"(?:invia|conferma|completa) (?:l['’]\s?)?(?:ordine|acquisto)",
)
_LOGOUT = _words(
    r"log (?:me )?out", r"logout", r"sign (?:me )?out", r"signout", r"log ?off", r"exit session", r"cerrar sesi[oó]n", r"d[eé]connexion", r"se d[eé]connecter", r"abmelden", r"sair", r"esci",
)
_LOGIN = _words(r"log ?in", r"sign ?in", r"iniciar sesi[oó]n", r"se connecter", r"connexion", r"anmelden", r"einloggen", r"entrar", r"accedi")
_REGISTER = _words(
    r"sign ?up", r"register", r"create (?:an? |your |new )?account", r"join(?: now| us| free)?", r"get started", r"registrarse", r"crear cuenta",
    r"s'inscrire", r"registrieren", r"cadastrar", r"registrati",
)
_CREATE = _words(r"add(?: new| an?)?(?: [\w ]{1,24})?", r"create(?: [\w ]{1,24})?", r"new(?: [\w ]{1,24})?", r"insert", r"compose")
_EDIT = _words(r"edit", r"modify", r"rename", r"editar", r"modifier", r"bearbeiten")
_MUTATE = _words(
    r"save", r"submit", r"update", r"apply changes", r"publish", r"post", r"send", r"upload", r"import", r"invite", r"approve", r"reject", r"archive",
    r"book", r"reserve", r"follow", r"unfollow", r"like", r"vote", r"subscribe", r"confirm", r"enable", r"disable", r"activate", r"assign", r"share",
    r"add to (?:cart|bag|basket|wishlist)", r"guardar", r"enviar", r"enregistrer", r"envoyer", r"speichern", r"senden", r"salvar", r"salva", r"invia",
)
_NEXT = re.compile(
    r"^(?:(?:[›»>→]+\s*)?(?:(?:go to )?next(?: page)?|older(?: posts)?|(?:p[aá]gina )?siguiente|(?:page )?suivante?|weiter|n[aä]chste(?: seite)?|pr[oó]xim[ao]|(?:pagina )?successiv[ao])(?:\s*[›»>→]+)?|[›»>→]{1,2})$", re.IGNORECASE)
_PREVIOUS = re.compile(
    r"^(?:(?:[‹«<←]+\s*)?(?:(?:go to )?prev(?:ious)?(?: page)?|newer(?: posts)?|(?:p[aá]gina )?anterior|(?:page )?pr[eé]c[eé]dente?|zur[uü]ck|vorherige(?: seite)?|(?:pagina )?precedente)(?:\s*[‹«<←]+)?|[‹«<←]{1,2})$", re.IGNORECASE)
_CONTINUE = re.compile(r"^(?:(?:save (?:and|&) )?continue|proceed|next(?: step)?|continuar|siguiente|continuer|suivant|weiter|fortfahren|avanti|continua|pr[oó]xim[ao])(?:\s*[›»>→]+)?$", re.IGNORECASE)
_BACK = re.compile(r"^(?:[‹«<←]+\s*)?(?:go )?(?:back|previous(?: step)?|zur[uü]ck|atr[aá]s|volver|anterior|retour|pr[eé]c[eé]dent|indietro|voltar)$", re.IGNORECASE)
_LOAD_MORE = _words(r"load more", r"show more(?: results| items)?", r"see more results", r"view more", r"more results", r"cargar m[aá]s", r"charger plus", r"mehr laden")
_SORT = _words(r"sort(?: by)?", r"order by", r"ordenar", r"trier", r"sortieren")
_FILTER = _words(r"filter\w*", r"refine", r"apply filters?", r"filtrar", r"filtrer", r"filtern", r"category", r"categories")
_SEARCH = _words(r"search\w*", r"find", r"buscar", r"rechercher?", r"suchen?", r"pesquisar", r"cerca")
_VIEW = _words(
    r"show", r"hide", r"view", r"open", r"expand", r"collapse", r"details?", r"more", r"less", r"read more", r"learn more", r"info(?:rmation)?", r"help",
    r"preview", r"menu", r"toggle (?:navigation|menu|sidebar|theme)", r"dark mode", r"light mode", r"theme", r"zoom(?: in| out)?", r"play", r"pause", r"slide",
    r"grid view", r"list view", r"faq", r"settings menu", r"options", r"(?:watch|take) (?:the |our |a )?(?:[\w-]+ )?(?:tour|video|demo|trailer)",
)
_DISMISS = _words(r"close", r"dismiss", r"cancel", r"not now", r"no,? thanks", r"maybe later", r"skip", r"got it", r"decline(?: all)?", r"reject(?: all)?", r"cerrar", r"fermer", r"schlie[sß]+en", r"fechar", r"chiudi")
_UPLOAD = _words(r"upload", r"choose file", r"browse files?", r"attach")
_DOWNLOAD = _words(r"download", r"export", r"descargar", r"t[eé]l[eé]charger", r"herunterladen")

_PROHIBITED_PATH = re.compile(
    r"/(?:log[_-]?out|sign[_-]?out|logoff|delete|destroy|purge|remove|terminate|unsubscribe|deactivate|cancel|reset[_-]?password|empty[_-]?cart)(?:[/?#.]|$)|/admin/(?:drop|shutdown|system|reset)|/(?:account|profile|membership|subscription)/close(?:[/?#.]|$)"
    r"|/(?:close|delete|cancel|terminate|deactivate)[_-](?:my[_-])?(?:account|profile|membership|subscription)(?:[/?#.]|$)",
    re.IGNORECASE,
)
_PROHIBITED_QUERY = re.compile(r"^(?:delete|destroy|remove|purge|logout|terminate|unsubscribe|drop|reset)", re.IGNORECASE)

# A button that says nothing about what it does; the text around the form has to be asked.
_VAGUE = re.compile(
    r"^(?:(?:i )?(?:confirm|continue|yes\b.*|ok(?:ay)?|proceed|submit|agree|understand|done|finish|complete)|confirmar|continuar|aceptar|enviar|confirmer|continuer|accepter|envoyer|oui\b.*|"
    r"best[aä]tigen|weiter|fortfahren|absenden|senden|ja\b.*|conferma|continua|invia|s[iì]\b.*)\W*$", re.IGNORECASE)
_OLD_PASSWORD = _words(r"current", r"old", r"existing", r"previous", r"actual", r"antigua", r"actuel", r"ancien", r"aktuelle[sn]?", r"alte[sn]?", r"bisherige[sn]?", r"attuale", r"vecchia", r"atual", r"antiga")
_KEEPS_CHANGES = _words(
    r"save", r"update", r"change", r"reset", r"set", r"guardar", r"cambiar", r"actualizar", r"enregistrer", r"changer", r"modifier", r"speichern", r"[aä]ndern", r"aktualisieren", r"salva", r"cambia", r"salvar", r"alterar",
)

# What a request of a website announces by its address, or by the operation that its body names.
_MOVES_MONEY = re.compile(r"\b(?:order|charge|transfer|payout|invoice|subscription)\b")
_SIGNS_IN = re.compile(r"\b(?:auth\w*|sessions?|tokens?|verify|check|validate)\b")
_SETS_PASSWORD = re.compile(r"\b(?:chang\w+|reset\w*|set|updat\w+|new|forgot\w*|recover\w*|edit|modify)\b")
_ONLY_ASKS = {"search", "find", "filter", "query", "lookup", "count", "preview", "validate", "calculate", "estimate", "quote"}
_TEMPORARY = _words(r"carts?", r"basket(?: ?items?|s)?", r"wish ?lists?", r"favou?rites?", r"likes?")
_GRAPHQL_CHANGE = re.compile(r"\bmutation\b\s*(\w*)[^{]*\{(?:\\[nrt]|\s)*(\w+)")
# How a message over a WebSocket names what it wants, and the names that announce a change.
_NAMES_OPERATION = {"event", "action", "method", "type", "target", "command", "cmd", "msg", "op", "operation", "operationname", "kind"}
_SOCKET_FRAME = re.compile(r"""^\d*(?:/[\w\-/]*,)?\d*(?=[\[{"])""")  # Socket.IO writes 42/chat,7["name", ...]
_WRITES = re.compile(
    r"\b(?:add|append|approve|archive|assign|ban|book|buy|cancel|checkout|clone|commit|create|delete|destroy|discard|drop|duplicate|edit|erase|import|insert|invite|merge|modify|overwrite|"
    r"pay|post|publish|purchase|purge|put|remove|rename|reorder|replace|reply|reset|restore|revoke|save|send|set|share|store|submit|transfer|truncate|unpublish|update|upload|upsert|vote|withdraw|wipe|write)\b")
_ONLY_LISTENS = re.compile(r"\b(?:(?:un)?sub(?:scribe)?|listen(?:ers?)?|watch(?:ers?)?|presence|heartbeat|ping|pong|typing|cursor|viewport|will)\b")
_DELETES_BY_POST = re.compile(r"""(?:^|[&?"\n])_method(?:"\s*:\s*"|=|"\s+)\s*delete\b""", re.IGNORECASE)

# Forms that are never sent, whatever was permitted, and what the report says about them.
NEVER_SUBMITTED = {
    "payment": "the form takes a payment or places an order; that is never automated",
    "destructive": "the form performs a destructive action; those are never automated",
    "password_change": "the form changes account credentials",
}

_CHOICE_ROLES = {"checkbox", "radio", "switch", "menuitemcheckbox", "menuitemradio"}
_TEXT_ROLES = {"textbox", "searchbox", "spinbutton", "combobox"}


_FILE = re.compile(r"\.(?:png|jpe?g|gif|webp|avif|svg|ico|bmp|mp[34]|webm|wav|pdf|zip|gz|tar|7z|csv|xlsx?|docx?|pptx?|json|xml|txt|css|js|map|woff2?)$", re.I)


def is_file_url(url: str) -> bool:
    """Whether an address leads to a file instead of a page that could be explored."""
    return _FILE.search(urlparse(url).path) is not None


def is_prohibited_url(url: str) -> bool:
    """GET routes can still have side effects; never follow ones that announce them."""
    parsed = urlparse(url)
    if any(_PROHIBITED_PATH.search(path) for path in (parsed.path, normal_path(parsed.path), parsed.fragment)):
        return True
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        if _PROHIBITED_QUERY.match(key):
            return True
        if key.lower() in ("action", "do", "op", "cmd", "method", "_method") and _PROHIBITED_QUERY.match(value):
            return True
    return False


def prohibited_reason(text: str) -> str:
    """Return why an element's wording forbids automation, or an empty string."""
    if _PAYMENT.search(text):
        return "payment or purchase"
    if _DESTRUCTIVE.search(text) or _ENDS_SOMETHING.search(text):
        return "destructive or irreversible"
    if _LOGOUT.search(text):
        return "ends the session"
    return ""


def _spoken(address: str) -> str:
    """An address or a name from code as separate words, so that it can be judged like the wording of a button."""
    return re.sub(r"(?<=[a-z])(?=[A-Z])|[\W_]+", " ", address).lower().strip()


def sets_password(url: str) -> bool:
    """Whether an address says that a password is changed there. One that only names a password may also ask for it."""
    return _SETS_PASSWORD.search(_spoken(normal_path(urlparse(url).path))) is not None


def prohibited_request(method: str, url: str, body: str = "") -> str:
    """Return why a request of the website is stopped even if test data may be changed, whatever the control was called.

    An address says less than a button. What it does not announce passes, so this only adds to the judgement of the control.
    """
    operation = " ".join(" ".join(names) for names in _GRAPHQL_CHANGE.findall(body))
    words = _spoken(f"{normal_path(urlparse(url).path)} {operation}")
    if method == "DELETE" or _DELETES_BY_POST.search(body):
        return "" if _TEMPORARY.search(words) else "deletes data"
    if not operation and words and words.split()[-1] in _ONLY_ASKS:
        return ""
    singular = re.sub(r"s\b", "", words)
    if _MOVES_MONEY.search(singular):
        return "payment or purchase"
    signs_in = method == "POST" and any(kind.search(words) for kind in (_LOGIN, _REGISTER, _SIGNS_IN)) and not _SETS_PASSWORD.search(words)
    if re.search(r"password|credential", words) and not signs_in:
        return "changes a password"
    return prohibited_reason(words) or prohibited_reason(singular)


def announced_operations(message: str) -> list[str]:
    """What a WebSocket message says it wants: the event of Socket.IO, the method of a remote call, a change in GraphQL.

    Names that only ask to be kept informed, or report what the page itself will do, are left out.
    """
    found = [f"mutation {' '.join(names).strip()}" for names in _GRAPHQL_CHANGE.findall(message)]
    for part in message.split("\x1e") if len(message) <= 200_000 else ():  # SignalR ends each message with this character
        try:
            found += _operation_names(json.loads(_SOCKET_FRAME.sub("", part, count=1)))
        except (ValueError, RecursionError):
            continue
    return [name for name in found if not _ONLY_LISTENS.search(_spoken(name))]


def _operation_names(node: Any, depth: int = 0, starts_message: bool = True) -> Iterator[str]:
    if depth > 4:
        return
    if isinstance(node, str):
        if node[:1] in ("{", "["):  # Action Cable and SockJS put one JSON text into another
            try:
                yield from _operation_names(json.loads(node), depth + 1)
            except (ValueError, RecursionError):
                return
    elif isinstance(node, list):
        named = node[3:4] if len(node) == 5 and isinstance(node[3], str) else [entry for entry in node if isinstance(entry, str)][:1]  # Phoenix names the event behind the topic
        yield from (name for name in named if starts_message and len(name) <= 80 and name[:1] not in ("{", "["))
        for entry in node[:20]:
            yield from _operation_names(entry, depth + 1, False)
    elif isinstance(node, dict):
        for key, value in node.items():
            if key.lower() in _NAMES_OPERATION and isinstance(value, str) and re.fullmatch(r"[\w.:\-/]{2,80}", value):
                yield value
            yield from _operation_names(value, depth + 1, False)


def announces_change(operation: str) -> bool:
    """Whether the name of an operation says that it writes something."""
    words = _spoken(operation)
    return words.startswith("mutation") or _WRITES.search(words) is not None


def prohibited_operation(method: str, path: str, wording: str = "") -> str:
    """Return why a writing request is never sent, judged by its path and description like a button by its wording."""
    if method == "DELETE":
        return "deletes data"
    words = _spoken(f"{normal_path(path)} {wording}")
    singular = re.sub(r"s\b", "", words)
    if is_consequential(words.replace(" ", "_")) or _MOVES_MONEY.search(singular):
        return "payment, order or message"
    if re.search(r"password|credential", words):
        return "changes a password"
    return prohibited_reason(words) or prohibited_reason(singular)


def is_step_control(el: ElementDescriptor) -> bool:
    """A button that leads to the next part of a form without submitting it."""
    return el.role == "button" and el.form_index >= 0 and el.input_type not in ("submit", "image", "reset") and _CONTINUE.match(el.name.strip()) is not None


def moves_between_steps(el: ElementDescriptor) -> bool:
    """Whether a button leads forwards or backwards within a form, and therefore does not submit it."""
    return is_step_control(el) or (el.role == "button" and el.form_index >= 0 and _BACK.match(el.name.strip()) is not None)


def classify_element(el: ElementDescriptor, form: FormModel | None = None, same_origin_link: bool = True) -> tuple[str, str]:
    """Infer ``(purpose, risk)`` for an element from structure first and wording second."""
    words = " ".join(filter(None, (el.name, el.title if el.title != el.name else "")))
    role = el.role

    # --- Data entry -----------------------------------------------------------------------
    if el.input_type == "file":
        return Purpose.UPLOAD, Risk.MUTATING
    if role in _CHOICE_ROLES or el.input_type in ("checkbox", "radio"):
        # Inside a form the choice only takes effect on submit; standalone switches may persist.
        in_form = el.form_index >= 0
        return Purpose.TOGGLE, Risk.SAFE if in_form or el.input_type in ("checkbox", "radio") else Risk.UNCERTAIN
    if el.tag == "select" or role == "listbox":
        purpose = Purpose.SORT if _SORT.search(words + " " + el.name_attr) else Purpose.FILTER if _FILTER.search(words + " " + el.name_attr) else Purpose.SELECT
        return purpose, Risk.SAFE
    if el.tag in ("input", "textarea") and el.input_type not in ("submit", "button", "reset", "image") or (role in _TEXT_ROLES and el.tag not in ("button", "a")):
        if role == "searchbox" or el.input_type == "search" or (form and form.purpose == "search") or el.landmark == "search":
            return Purpose.SEARCH_INPUT, Risk.SAFE
        if _SEARCH.search(" ".join((el.name, el.placeholder, el.name_attr))) or el.name_attr.lower() in ("q", "query", "s") or (el.form_index < 0 and re.search(r"filter|filtr", f"{el.name} {el.placeholder}", re.I)):
            return Purpose.SEARCH_INPUT, Risk.SAFE
        return Purpose.INPUT, Risk.SAFE

    # --- Links ------------------------------------------------------------------------------
    if role == "link" and el.href:
        if is_prohibited_url(el.href):
            return (Purpose.LOGOUT if _LOGOUT.search(words) else Purpose.DESTRUCTIVE), Risk.PROHIBITED
        if el.download:
            return Purpose.DOWNLOAD, Risk.UNCERTAIN
        if not el.href.lower().startswith(("http://", "https://")):
            return Purpose.ACTION, Risk.UNCERTAIN
        if _LOGOUT.search(words):
            return Purpose.LOGOUT, Risk.PROHIBITED
        if not same_origin_link:
            return Purpose.NAVIGATE_EXTERNAL, Risk.UNCERTAIN
        if _NEXT.match(el.name.strip()):
            return Purpose.PAGE_NEXT, Risk.SAFE
        if _PREVIOUS.match(el.name.strip()):
            return Purpose.PAGE_PREVIOUS, Risk.SAFE
        # A plain GET navigation to "Checkout" or "Cart" only opens a page; acting there is gated.
        return Purpose.NAVIGATE, Risk.SAFE

    # --- Stateful widgets: ARIA says what they do regardless of wording -----------------------
    if role == "tab":
        return Purpose.TAB, Risk.SAFE
    reason = prohibited_reason(words)
    if reason and not _LOGIN.search(words):
        if _LOGOUT.search(words):
            return Purpose.LOGOUT, Risk.PROHIBITED
        return (Purpose.PAYMENT if reason.startswith("payment") else Purpose.DESTRUCTIVE), Risk.PROHIBITED
    if el.haspopup in ("dialog",):
        return Purpose.DIALOG_OPEN, Risk.SAFE
    if el.haspopup in ("menu", "true", "listbox", "tree", "grid"):
        return Purpose.MENU, Risk.SAFE
    if role == "summary" or el.expanded is not None:
        return Purpose.DISCLOSURE, Risk.SAFE

    # --- Buttons ------------------------------------------------------------------------------
    is_submit = el.form_index >= 0 and el.input_type in ("submit", "image")
    if form and is_submit:
        if form.purpose == "search":
            return Purpose.SEARCH_SUBMIT, Risk.SAFE
        if form.purpose == "login":
            return Purpose.LOGIN, Risk.MUTATING
        if form.purpose == "registration":
            return Purpose.REGISTER, Risk.MUTATING
        return Purpose.SUBMIT, Risk.MUTATING
    if el.input_type == "reset":
        return Purpose.ACTION, Risk.SAFE
    name = el.name.strip()
    if is_step_control(el):
        return Purpose.STEP_NEXT, Risk.SAFE
    if el.form_index >= 0 and _BACK.match(name):
        return Purpose.STEP_BACK, Risk.SAFE
    if _NEXT.match(name):
        return Purpose.PAGE_NEXT, Risk.SAFE
    if _PREVIOUS.match(name):
        return Purpose.PAGE_PREVIOUS, Risk.SAFE
    if name.isdigit() and len(name) <= 4:
        return Purpose.PAGE_NUMBER, Risk.SAFE
    if _LOAD_MORE.search(name):
        return Purpose.LOAD_MORE, Risk.SAFE
    if el.pressed is not None:
        return Purpose.TOGGLE, Risk.SAFE if _VIEW.search(name) or _FILTER.search(name) else Risk.UNCERTAIN
    if _DISMISS.search(name) and el.dialog_index >= 0:
        return Purpose.DISMISS, Risk.SAFE
    if _SORT.search(name) or (el.table_index >= 0 and el.section and role in ("columnheader",)):
        return Purpose.SORT, Risk.SAFE
    if _MUTATE.search(name):
        return Purpose.MUTATE, Risk.MUTATING
    if _DOWNLOAD.search(name):
        return Purpose.DOWNLOAD, Risk.UNCERTAIN
    if _UPLOAD.search(name):
        return Purpose.UPLOAD, Risk.MUTATING
    if _CREATE.match(name):
        # Usually opens an entry form, but may create immediately; the effect is not evident.
        return Purpose.CREATE, Risk.UNCERTAIN
    if _EDIT.search(name):
        return Purpose.EDIT, Risk.UNCERTAIN
    if _FILTER.search(name):
        return Purpose.FILTER, Risk.SAFE
    if _SEARCH.search(name):
        return Purpose.SEARCH_SUBMIT, Risk.SAFE
    if _LOGIN.search(name):
        return Purpose.LOGIN, Risk.UNCERTAIN
    if _REGISTER.search(name):
        return Purpose.REGISTER, Risk.UNCERTAIN
    if _VIEW.search(name):
        return Purpose.VIEW, Risk.SAFE
    if el.landmark in ("navigation", "menubar", "menu", "tablist") or role == "menuitem":
        return Purpose.NAVIGATE, Risk.SAFE
    return Purpose.ACTION, Risk.UNCERTAIN


# ---------------------------------------------------------------------------
# Forms and fields
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class FieldKind:
    kind: str
    sensitive: bool = False  # must never be auto-filled with invented data


_FIELD_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("payment_card", re.compile(r"cc-|card.?(?:number|no\b)|\bcvv2?\b|\bcvc2?\b|\bcsc\b|security.?code|card.?(?:code|expir\w*|holder)|sort.?code|kreditkarte|tarjeta|carte.bancaire|credit.?card|debit.?card|\biban\b|account.?number|routing", re.I)),
    ("government_id", re.compile(r"\bssn\b|social.?security|passport|national.?id|tax.?id", re.I)),
    ("one_time_code", re.compile(r"one.?time|\botp\b|\bpin\b|passcode|(?:verification|authentication|authenticator|confirmation|auth).?code|2fa|captcha", re.I)),
    ("email", re.compile(r"e-?mail|correo", re.I)),
    ("phone", re.compile(r"phone|\btel\b|mobile|tel[eé]fono|telefon", re.I)),
    ("url", re.compile(r"\burl\b|website|homepage", re.I)),
    ("first_name", re.compile(r"first.?name|given.?name|\bfname\b|nombre|vorname|pr[eé]nom", re.I)),
    ("last_name", re.compile(r"last.?name|family.?name|surname|\blname\b|apellido|nachname", re.I)),
    ("username", re.compile(r"user.?name|\blogin\b|user.?id|\buser\b", re.I)),
    ("company", re.compile(r"company|organi[sz]ation|employer", re.I)),
    ("postal_code", re.compile(r"zip|postal|postcode|plz", re.I)),
    ("city", re.compile(r"\bcity\b|town|ciudad|ville|stadt", re.I)),
    ("country", re.compile(r"country|pa[ií]s|\bland\b", re.I)),
    ("address", re.compile(r"address|street|direcci[oó]n|adresse", re.I)),
    ("quantity", re.compile(r"quantity|\bqty\b|amount|\bcount\b|number of|\bage\b|guests?\b", re.I)),
    ("date", re.compile(r"\bdate\b|birth|\bdob\b|fecha", re.I)),
    ("message", re.compile(r"message|comment|description|notes?|feedback|details|bio|about", re.I)),
    ("subject", re.compile(r"subject|topic|\btitle\b|headline", re.I)),
    ("full_name", re.compile(r"\bname\b|full.?name", re.I)),
)
_SENSITIVE_KINDS = {"payment_card", "government_id", "one_time_code"}


def classify_field(el: ElementDescriptor) -> FieldKind:
    """Decide what kind of value a field expects."""
    auto = el.autocomplete.lower()
    text = " ".join((el.name_attr, el.label, el.name, el.placeholder, el.dom_id, auto))
    if any(k in auto for k in ("cc-", "one-time-code")):
        return FieldKind("payment_card" if "cc-" in auto else "one_time_code", True)
    if el.input_type == "password":
        return FieldKind("password")
    for kind, pattern in _FIELD_RULES[:3]:
        if pattern.search(text):
            return FieldKind(kind, True)
    by_type = {
        "email": "email", "tel": "phone", "url": "url", "number": "number", "range": "number", "date": "date",
        "datetime-local": "datetime", "time": "time", "month": "month", "week": "week", "color": "color",
        "checkbox": "checkbox", "radio": "radio", "file": "file", "search": "search",
    }
    if el.input_type in by_type:
        return FieldKind(by_type[el.input_type])
    if el.tag == "select":
        return FieldKind("select")
    if el.role == "searchbox":
        return FieldKind("search")
    for kind, pattern in _FIELD_RULES[3:]:
        if pattern.search(text):
            return FieldKind(kind)
    return FieldKind("message" if el.tag == "textarea" else "text")


def classify_form(form: FormModel, fields: list[ElementDescriptor], submit: ElementDescriptor | None, role: str = "", context: str = "") -> str:
    """Infer the purpose of a form from its fields first, wording second."""
    kinds = [classify_field(f).kind for f in fields]
    passwords = kinds.count("password")
    typed = [f for f in fields if f.input_type not in ("checkbox", "radio")]
    submit_text = submit.name if submit else ""
    text = " ".join((form.name, submit_text, form.action, context))
    if "payment_card" in kinds:
        return "payment"
    # What a form does decides before what it looks like: a password may also be asked for to confirm a purchase or a deletion.
    reason = prohibited_reason(submit_text)
    if not reason and (submit is None or _VAGUE.match(submit_text.strip())):
        reason = "destructive" if _ENDS_SOMETHING.search(text) else "payment" if _PAYMENT.search(text) else ""
    if reason and role != "search" and not _LOGIN.search(submit_text):
        return "payment" if reason.startswith("payment") else "destructive"
    # A harmless wording does not make a harmless form; its address may say more.
    reason = prohibited_request("POST", form.action) if form.method == "post" and role != "search" else ""
    if reason and not _LOGIN.search(submit_text):
        return "payment" if reason.startswith("payment") else "password_change" if "password" in reason else "destructive"
    if passwords:
        autos = " ".join(f.autocomplete for f in fields)
        labels = " ".join(re.sub(r"(?<=[a-z])(?=[A-Z])|[_-]", " ", f"{f.name} {f.name_attr}") for f in fields if classify_field(f).kind == "password")
        joining = _REGISTER.search(submit_text)
        if passwords >= 2 or "new-password" in autos or joining:
            nobody_named = passwords == len(typed) and not joining
            if "current-password" in autos or _OLD_PASSWORD.search(labels) or passwords >= 3 or nobody_named or re.search(r"change|reset|update", text, re.I):
                return "password_change"
            return "registration"
        if _KEEPS_CHANGES.search(submit_text):
            return "password_change"
        if len(typed) <= 3:
            return "login"
        if _REGISTER.search(text) or len({"email", "first_name", "last_name", "full_name", "phone"} & set(kinds)) >= 2:
            return "registration"
    if role == "search" or any(k == "search" for k in kinds):
        return "search"
    if len(typed) == 1 and (_SEARCH.search(" ".join((submit_text, typed[0].placeholder, typed[0].name, typed[0].name_attr))) or typed[0].name_attr.lower() in ("q", "query", "s")):
        return "search"
    if len(typed) == 1 and len(fields) <= 2 and classify_field(typed[0]).kind in ("email", "username") and (
        "username" in typed[0].autocomplete or (_LOGIN.search(text) and not re.search(r"subscribe|newsletter|forgot|reset|recover", text, re.I))
    ):
        return "identifier"  # the first half of a sign-in that asks for the password afterwards
    if len(typed) == 1 and kinds and "email" in kinds and re.search(r"subscribe|newsletter|sign ?up|join|notify", text, re.I):
        return "newsletter"
    if "message" in kinds and ("email" in kinds or re.search(r"contact|feedback|support|enquir|inquir", text, re.I)):
        return "contact"
    if form.method == "get" or (not form.method_declared and form.action) or (_FILTER.search(submit_text) and typed):
        return "filter"
    if _REGISTER.search(text) and "email" in kinds:
        return "registration"
    if _CREATE.match(submit_text.strip() or "-") or re.search(r"\b(new|add|create)\b", form.name, re.I):
        return "create"
    if re.search(r"settings|preferences|profile", text, re.I):
        return "settings"
    return "generic"
