import ast
import ipaddress
import operator
import re
from urllib.parse import urlparse, urlunparse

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


def validate_scope(request: RunRequest) -> None:
    parsed = urlparse(request.url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise SafetyError("url must be an absolute http(s) URL")
    hostname = (parsed.hostname or "").lower()
    if hostname in {"169.254.169.254", "metadata.google.internal"} or hostname.startswith("169.254."):
        raise SafetyError("Access to cloud metadata endpoints (169.254.169.254) is blocked for safety")
    if request.environment.strip().lower() in {"prod", "production"} and not request.allow_production:
        raise SafetyError("production testing requires allow_production=true")
    if request.max_pages < 1 or request.max_pages > 100:
        raise SafetyError("max_pages must be between 1 and 100")
    if request.max_depth < 0 or request.max_depth > 5:
        raise SafetyError("max_depth must be between 0 and 5")
    if request.allow_active_security_probes and not request.security_authorized:
        raise SafetyError("active security probes require security_authorized=true")
    if request.load_test_authorized and request.environment.strip().lower() in {"prod", "production"}:
        raise SafetyError("load testing is blocked against production targets")


def same_origin(candidate: str, target: str) -> bool:
    try:
        cand = urlparse(candidate)
        targ = urlparse(target)
        return (cand.scheme.lower() == targ.scheme.lower() and
                cand.hostname.lower() == targ.hostname.lower() and
                cand.port == targ.port)
    except Exception:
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


def is_workflow_mutation_authorized(request: RunRequest, target_url: str = "", category: str = "") -> bool:
    """Authorize test-data mutations narrowly for approved local targets or when explicitly permitted.

    Protects production targets and blocks dangerous operations (real payments, external notifications).
    """
    effective_url = target_url or getattr(request, "url", "")
    env = getattr(request, "environment", "").strip().lower()

    # Production targets are NEVER authorized for mutations without allow_production and allow_mutations
    if env in {"prod", "production"} or not is_local_target(effective_url):
        if not getattr(request, "allow_mutations", False):
            return False
        if env in {"prod", "production"} and not getattr(request, "allow_production", False):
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
    blocked_dangerous_categories = {
        "payment", "checkout_purchase", "real_payment", "external_notify",
        "external_notification", "checkout", "purchase", "order_completion",
        "payment_submission", "email", "sms", "webhook", "notification",
        "pay", "buy", "place_order", "complete_purchase",
    }
    dangerous_fragments = [
        "payment", "checkout_purchase", "real_payment", "external_notify",
        "external_notification", "order_completion", "payment_submission",
        "place_order", "complete_purchase", "webhook", "sms", "email",
        "checkout", "purchase", "notification", "pay", "buy",
    ]
    if cat in blocked_dangerous_categories or any(term in cat for term in dangerous_fragments):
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
