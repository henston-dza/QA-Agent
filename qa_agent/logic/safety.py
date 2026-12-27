import ast
import ipaddress
import operator
import os
import posixpath
import re
import socket
from collections.abc import Iterable
from fnmatch import fnmatchcase
from functools import lru_cache
from urllib.parse import unquote, urljoin, urlparse, urlunparse

from qa_agent.core.models import RunRequest


class SafetyError(ValueError):
    pass


# ---------------------------------------------------------------------------
# Safe AST Arithmetic Evaluation for CAPTCHA & Math Verification
# ---------------------------------------------------------------------------

_ALLOWED_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}

_ALLOWED_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def safe_eval_arithmetic(expr: str, max_length: int = 100, max_val: int = 1_000_000) -> float | int | None:
    """Safely parse and evaluate arithmetic expressions using Python's AST module.

    Allows only explicitly supported arithmetic operations (+, -, *, /, //, %) and numeric constants.
    Rejects:
    - Function calls, attributes, variables, imports, comprehensions, lambdas
    - Exponentiation (ast.Pow) or bitwise operations
    - Strings, booleans, complex numbers, None
    - Expressions longer than max_length or resulting in values exceeding max_val
    - Division by zero
    """
    try:
        if not isinstance(expr, str):
            return None

        cleaned = expr.strip()
        if not cleaned or len(cleaned) > max_length:
            return None

        parsed = ast.parse(cleaned, mode="eval")

        node_count = 0
        max_nodes = 30

        def _eval_node(node: ast.AST) -> float | int:
            nonlocal node_count
            node_count += 1
            if node_count > max_nodes:
                raise ValueError("Expression complexity exceeds limit")

            if isinstance(node, ast.Expression):
                return _eval_node(node.body)

            elif isinstance(node, ast.Constant):
                val = node.value
                # Explicitly reject booleans (bool is a subclass of int in Python)
                if isinstance(val, bool) or not isinstance(val, (int, float)):
                    raise ValueError(f"Disallowed constant type in arithmetic: {type(val).__name__}")
                if abs(val) > max_val:
                    raise ValueError(f"Numeric constant {val} exceeds maximum allowed value {max_val}")
                return val

            elif isinstance(node, ast.UnaryOp):
                op_type = type(node.op)
                if op_type not in _ALLOWED_UNARY_OPS:
                    raise ValueError(f"Disallowed unary operator: {op_type.__name__}")
                operand = _eval_node(node.operand)
                res = _ALLOWED_UNARY_OPS[op_type](operand)
                if abs(res) > max_val:
                    raise ValueError(f"Intermediate result exceeds maximum allowed value {max_val}")
                return res

            elif isinstance(node, ast.BinOp):
                op_type = type(node.op)
                if op_type not in _ALLOWED_BIN_OPS:
                    raise ValueError(f"Disallowed binary operator: {op_type.__name__}")
                left = _eval_node(node.left)
                right = _eval_node(node.right)
                if op_type in (ast.Div, ast.FloorDiv, ast.Mod) and right == 0:
                    raise ValueError("Division by zero in arithmetic expression")
                res = _ALLOWED_BIN_OPS[op_type](left, right)
                if abs(res) > max_val:
                    raise ValueError(f"Intermediate result exceeds maximum allowed value {max_val}")
                return res

            else:
                raise ValueError(f"Disallowed AST element in arithmetic expression: {type(node).__name__}")

        raw_result = _eval_node(parsed)
        if isinstance(raw_result, float) and raw_result.is_integer():
            return int(raw_result)
        return raw_result
    except Exception:
        return None


_METADATA_HOSTNAMES = {
    "169.254.169.254",
    "metadata",
    "metadata.google.internal",
    "metadata.goog",
    "metadata.azure.internal",
    "instance-data",
    "100.100.100.200",
}

_HOST_GATEWAY_HOSTNAMES = {
    "host.docker.internal",
    "gateway.docker.internal",
}

_HOST_GATEWAY_ADMIN_ROUTE_RE = re.compile(
    r"(?i)^/(?:admin|administrator|wp-admin|actuator|manage|management|metrics|"
    r"phpmyadmin|_cluster|_cat|_nodes|server-status|console|swagger-ui|graphql/console)(?:[/?#]|$)"
)


def _parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse standard, IPv4-mapped IPv6, and integer/hex/octal IP literals."""
    clean = host.strip().strip("[]")
    if not clean:
        return None
    try:
        ip = ipaddress.ip_address(clean)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            return ip.ipv4_mapped
        return ip
    except ValueError:
        pass
    # Catch integer / hex / octal IPv4 literals (e.g. 0xa9fea9fe, 2852039166)
    try:
        packed = socket.inet_aton(clean)
        return ipaddress.IPv4Address(packed)
    except OSError:
        return None


def _is_cloud_metadata_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_link_local:
        return True
    text = str(ip)
    if text in {"169.254.169.254", "100.100.100.200", "fd00:ec2::254"}:
        return True
    return False


_NAT64 = ipaddress.ip_network("64:ff9b::/96")


def _is_restricted_internal_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        # Tunnels and translators carry an IPv4 address inside; the packet ends up there.
        inside = ip.sixtofour or (ip.teredo[1] if ip.teredo else None) or (ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF) if ip in _NAT64 else None)
        if ip.is_site_local or (inside is not None and not inside.is_global):
            return True
    # CGNAT 100.64.0.0/10
    if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("100.64.0.0/10"):
        return True
    return bool(ip.is_private or ip.is_reserved or ip.is_multicast or ip.is_unspecified or ip.is_link_local)


def _parse_allowed_host_targets() -> set[tuple[str, int]]:
    """Parse QA_ALLOWED_HOST_TARGETS into explicit (hostname, port) tuples."""
    raw = os.environ.get("QA_ALLOWED_HOST_TARGETS", "")
    allowed: set[tuple[str, int]] = set()
    for token in raw.split(","):
        item = token.strip()
        if not item or "*" in item:
            continue
        candidate = item if "://" in item else f"http://{item}"
        try:
            parsed = urlparse(candidate)
            h = (parsed.hostname or "").lower().rstrip(".")
            if not h or parsed.port is None:
                continue
            allowed.add((h, int(parsed.port)))
        except Exception:
            continue
    return allowed


_PRODUCTION = re.compile(r"\W*(?:prod|production|prd|live)(?![a-z])", re.IGNORECASE)
_METADATA_REFUSED = "Access to cloud metadata endpoints (169.254.169.254) is blocked for safety"
# Browsers end a host name at a backslash and drop control characters, Python does neither. An address that
# contains them has no single meaning, so it cannot be judged.
_UNCLEAR_IN_AUTHORITY = re.compile(r'[\s\\<>^|"`{}\x00-\x1f\x7f]')


def is_host_gateway(url: str) -> bool:
    """Whether an address uses one of Docker's names for the host, which always lead to a private address."""
    return (urlparse(url).hostname or "").lower().rstrip(".") in _HOST_GATEWAY_HOSTNAMES


def has_fixed_address(url: str) -> bool:
    """Whether an address names its server without a lookup that could be answered differently the next time."""
    hostname = (urlparse(url).hostname or "").lower()
    return _is_this_computer(hostname) or _parse_ip_literal(hostname) is not None


def _is_this_computer(hostname: str, ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None) -> bool:
    return ip.is_loopback if ip is not None else hostname == "localhost" or hostname.endswith(".localhost")


def permitted_addresses(host: str, port: int, allow_loopback: bool = True) -> list[str]:
    """Look a host up and return its addresses, or an empty list if it has none.

    Raises :class:`SafetyError` if any of them must not be contacted. This is the only place that judges a host,
    for the check of an address in advance as well as for the moment a connection is opened.
    """
    hostname = host.lower().strip("[]").rstrip(".")
    if hostname in _METADATA_HOSTNAMES or hostname.startswith("169.254."):
        raise SafetyError(_METADATA_REFUSED)
    # Docker names for the host must be allowed by the operator, port by port. They always are private addresses.
    gateway = hostname in _HOST_GATEWAY_HOSTNAMES
    if gateway and (hostname, port) not in _parse_allowed_host_targets():
        raise SafetyError(f"Access to host-gateway target '{hostname}:{port}' is blocked unless explicitly authorized in QA_ALLOWED_HOST_TARGETS.")

    literal = _parse_ip_literal(hostname)
    if literal is not None:
        found = [str(literal)]
    elif _is_this_computer(hostname) and not allow_loopback:
        found = ["127.0.0.1"]
    else:
        try:
            found = [info[4][0].split("%")[0] for info in socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)]
        except UnicodeError as exc:
            raise SafetyError("url must include a valid hostname") from exc
        except OSError:
            return []  # no address, so nothing can be sent there

    for address in found:
        ip = _parse_ip_literal(address)
        if ip is None:
            continue
        if _is_cloud_metadata_ip(ip):
            raise SafetyError(_METADATA_REFUSED)
        if _is_restricted_internal_ip(ip) and not gateway:
            raise SafetyError(f"Access to private or internal network address '{hostname}' is blocked for safety")
        if _is_this_computer(hostname, ip) and not allow_loopback:
            raise SafetyError(f"'{hostname}' is the computer that runs this test, which only a test of a local website may reach")
    return list(dict.fromkeys(found))


def validate_network_target_safety(url: str, allow_loopback: bool = True) -> tuple[bool, str]:
    """Enforce SSRF, cloud-metadata, private-network, and Docker host-gateway restrictions.

    The computer that runs HINSHO may be tested itself, which is how local development works. ``allow_loopback``
    is switched off for addresses that a website or an API description names during a test of something else.
    """
    try:
        parsed = urlparse(str(url or "").strip())
        scheme, hostname = parsed.scheme.lower(), (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError:
        return False, "url must be an absolute http(s) URL with a valid host and port"
    if scheme not in {"http", "https"} or not parsed.netloc:
        return False, "url must be an absolute http(s) URL"
    if not hostname or _UNCLEAR_IN_AUTHORITY.search(parsed.netloc) or ("%" in hostname and ":" not in hostname):
        return False, "url must include a valid hostname"

    try:
        if hostname != "localhost" or not allow_loopback:
            permitted_addresses(hostname, port, allow_loopback)
    except SafetyError as exc:
        return False, str(exc)
    if is_host_gateway(url) and _HOST_GATEWAY_ADMIN_ROUTE_RE.search(normal_path(parsed.path)):
        return False, f"Blocked: Host administrative endpoint '{parsed.path}' is prohibited over host-gateway."
    return True, "Valid target URL"


def _leads_here(hostname: str) -> bool:
    literal = _parse_ip_literal(hostname)
    if literal is not None or _is_this_computer(hostname):
        return _is_this_computer(hostname, literal)
    try:
        return any(ipaddress.ip_address(address).is_loopback for address in permitted_addresses(hostname, 0))
    except (SafetyError, ValueError):
        return False


@lru_cache(maxsize=1024)
def _led_here(hostname: str, run_id: str) -> bool:
    return _leads_here(hostname)


def leads_to_this_computer(url: str, run_id: str = "") -> bool:
    """Whether the tester chose an address on the computer that runs HINSHO.

    With ``run_id`` the first answer counts for the whole run. A name that belongs to a public website when
    the run starts must not open the way to local services by answering differently later on.
    """
    try:
        hostname = (urlparse(str(url or "").strip()).hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    return bool(hostname) and (_led_here(hostname, run_id) if run_id else _leads_here(hostname))


def resolve_url(base: str, reference: str) -> str:
    """The address a browser opens for a link or redirect on a page.

    Browsers read a backslash as a slash and ignore surplus slashes before a host name. ``/\\other.host`` and
    ``http:///other.host`` therefore leave the website, while ``urljoin`` alone takes them for paths on it.
    A reference that no browser could open is returned as it is; every check refuses it.
    """
    reference = re.sub(r"[\t\r\n]", "", str(reference)).strip()
    scheme, slashes = re.match(r"(?i)(?:(https?):)?([/\\]*)", reference).groups()
    own_scheme = urlparse(base).scheme
    if len(slashes) > 1 or (scheme and scheme.lower() != own_scheme.lower()):
        rest = reference[len(scheme) + 1 if scheme else 0:].lstrip("/" + chr(92))
        reference = f"{scheme or own_scheme}://{rest}"
        if not rest:
            return reference
    path = re.match(r"[^?#]*", reference).group()
    try:
        return urljoin(base, path.replace("\\", "/") + reference[len(path):])
    except ValueError:  # such as an unclosed bracket
        return reference


def normal_path(path: str) -> str:
    """A path the way servers read it: decoded, without parameters, surplus slashes and dot segments."""
    for _ in range(3):
        path, before = unquote(path or ""), path
        if path == before:
            break
    segments = (segment.split(";", 1)[0] for segment in path.replace("\\", "/").split("/"))
    return posixpath.normpath("/" + "/".join(segments).lstrip("/"))


def validate_scope(request: RunRequest) -> None:
    ok, reason = validate_network_target_safety(request.url)
    if not ok:
        raise SafetyError(reason)
    leads_to_this_computer(request.url, request.run_id)  # decided now, before the website can influence it
    for name in ("api_documentation_url", "api_base_url", "jira_webhook_url"):
        address = getattr(request, name)
        if address:
            _require_safe(name, address)
    for address in request.notification_webhooks:
        _require_safe("notification_webhooks", address)
    if is_production(request) and not request.allow_production:
        raise SafetyError("production testing requires allow_production=true")
    for wanted, address in ((request.allow_mutations or request.allow_active_security_probes, request.url), (request.allow_api_mutations, request.api_base_url or request.url)):
        if wanted and not changes_permitted_at(address):
            raise SafetyError(f"this installation does not permit changes to data at {urlparse(address).hostname}; its operator lists the permitted websites in QA_MUTATION_TARGETS")
    if request.max_pages < 1 or request.max_pages > 100:
        raise SafetyError("max_pages must be between 1 and 100")
    if request.max_depth < 0 or request.max_depth > 5:
        raise SafetyError("max_depth must be between 0 and 5")
    if request.allow_active_security_probes and not request.security_authorized:
        raise SafetyError("active security probes require security_authorized=true")
    if request.load_test_authorized and is_production(request):
        raise SafetyError("load testing is blocked against production targets")


def is_production(request: RunRequest) -> bool:
    """Whether the tester calls the target a production system, in whichever spelling."""
    return _PRODUCTION.match(str(getattr(request, "environment", "") or "")) is not None


def changes_permitted_at(url: str) -> bool:
    """Whether the operator of this installation lets runs change data on a website.

    ``QA_MUTATION_TARGETS`` lists the isolated test systems, such as ``staging.example.com, *.test.example.com:8443``.
    Without it the tester decides for each run. Local addresses are always permitted.
    """
    targets = [entry.strip().lower().rpartition("://")[2].partition("/")[0] for entry in os.environ.get("QA_MUTATION_TARGETS", "").split(",")]
    if not any(targets) or is_local_target(url):
        return True
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").rstrip(".")
        names = (host, f"{host}:{parsed.port or (443 if parsed.scheme == 'https' else 80)}")
    except ValueError:
        return False
    return any(fnmatchcase(name, target) for name in names for target in targets if target)


def _require_safe(name: str, address: str) -> None:
    ok, reason = validate_network_target_safety(address)
    if not ok:
        raise SafetyError(f"{name}: {reason}")


def same_origin(candidate: str, target: str) -> bool:
    try:
        cand = urlparse(candidate)
        targ = urlparse(target)
        if _UNCLEAR_IN_AUTHORITY.search(cand.netloc):
            return False
        default = {"http": 80, "https": 443}
        return (cand.scheme.lower() == targ.scheme.lower() and
                cand.hostname.lower() == targ.hostname.lower() and
                (cand.port or default.get(cand.scheme.lower())) == (targ.port or default.get(targ.scheme.lower())))
    except Exception:
        return False


def is_excluded_path(url: str, patterns: Iterable[str]) -> bool:
    """Whether the tester put this address out of bounds.

    A pattern is a path such as ``/admin``, which covers everything below it, or contains ``*`` as a
    wildcard. Hash routes (``#/admin``) are compared in the same way.
    """
    parsed = urlparse(url)
    paths = [unquote(parsed.path or "/").lower(), normal_path(parsed.path).lower()]
    if parsed.fragment.startswith(("/", "!/")):
        route = parsed.fragment.lstrip("!")
        paths += [unquote(route).lower(), normal_path(route).lower()]
    for pattern in patterns:
        rule = str(pattern).strip().lower().lstrip("#!")
        if not rule:
            continue
        rule = rule if rule.startswith(("/", "*")) else f"/{rule}"
        for path in paths:
            if fnmatchcase(path, rule) if "*" in rule else path == rule.rstrip("/") or path.startswith(rule.rstrip("/") + "/"):
                return True
    return False


def is_local_target(url: str) -> bool:
    """Return True if the target URL resolves strictly to a local loopback environment.

    Validates scheme, hostname, and IP address.
    Rejects lookalike hostnames (e.g. localhost.attacker.com, 127.0.0.1.nip.io).
    """
    try:
        parsed = urlparse(url)
        if parsed.scheme.lower() not in {"http", "https"}:
            return False
        host = (parsed.hostname or "").lower().rstrip(".")
        if not host:
            return False

        # Validate port if present
        if parsed.port is not None and not (1 <= parsed.port <= 65535):
            return False

        # Exact localhost name
        if host == "localhost":
            return True

        # Check loopback IP address (127.0.0.1, ::1, etc.)
        try:
            ip = ipaddress.ip_address(host)
            return ip.is_loopback
        except ValueError:
            return False
    except Exception:
        return False


# Payments, purchases and messages to other people have consequences outside the tested application.
_CONSEQUENTIAL = (
    "payment", "checkout_purchase", "real_payment", "external_notify",
    "external_notification", "order_completion", "payment_submission",
    "place_order", "complete_purchase", "webhook", "sms", "email",
    "checkout", "purchase", "notification", "pay", "buy",
)


def is_consequential(category: str) -> bool:
    """Whether an action, named like ``place_order``, is never carried out, whatever was permitted."""
    return any(term in category for term in _CONSEQUENTIAL)


def is_workflow_mutation_authorized(request: RunRequest, target_url: str = "", category: str = "") -> bool:
    """Authorize test-data mutations narrowly for approved local targets or when explicitly permitted.

    Protects production targets and blocks dangerous operations (real payments, external notifications).
    """
    effective_url = target_url or getattr(request, "url", "")
    production = is_production(request)

    # Production targets are NEVER authorized for mutations without allow_production and allow_mutations
    if production or not is_local_target(effective_url):
        if not getattr(request, "allow_mutations", False):
            return False
        if production and not getattr(request, "allow_production", False):
            return False
        if not changes_permitted_at(effective_url):
            return False

    # Safely handle non-string or malformed category types
    if not isinstance(category, (str, type(None))):
        return False

    # Reject whitespace-only non-empty strings as malformed
    if category is not None and category != "" and not category.strip():
        return False

    cat_raw = str(category if category is not None else "").strip().lower()
    cat_cleaned = re.sub(r"^[^a-z0-9]+|[^a-z0-9]+$", "", cat_raw)
    cat = re.sub(r"[\s\-_]+", "_", cat_cleaned)

    # If raw input had content but contained zero alphanumeric characters (e.g. "[]", "   ", "---"),
    # reject as malformed to prevent normalization gaps
    if cat_raw and not cat:
        return False

    # DANGEROUS OPERATIONS: payment, real checkout purchases, external notifications, admin destructions
    # are NEVER authorized as ordinary functional mutations, even if allow_mutations=True
    if is_consequential(cat):
        return False

    # If allow_mutations is globally set, allow unless dangerous
    if getattr(request, "allow_mutations", False):
        return True

    # If approved local target, authorize only narrowly scoped safe functional categories
    if is_local_target(effective_url):
        safe_workflow_categories = {
            "cart", "shopping_cart", "product", "products", "form", "forms",
            "form_validation", "flow", "search", "availability", "ui", "navigation",
            "feedback", "catalog"
        }
        if not cat or cat in safe_workflow_categories:
            return True

    return False


def canonical_url(value: str) -> str:
    """Normalize crawl keys so `/` and an empty root path are one page.

    Preserves client-side SPA hash routes (e.g. `#/login`, `#!/about`)
    while stripping standard in-page document anchors (e.g. `#top`).
    """
    parsed = urlparse(value)
    path = parsed.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    fragment = parsed.fragment
    if fragment and (fragment.startswith("/") or fragment.startswith("!/")):
        clean_frag = fragment.rstrip("/")
    else:
        clean_frag = ""
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), path, "", parsed.query, clean_frag))


def safety_check(request: RunRequest) -> list[str]:
    """Validate request scope and return list of safety failure messages if any."""
    try:
        validate_scope(request)
        return []
    except SafetyError as exc:
        return [str(exc)]
