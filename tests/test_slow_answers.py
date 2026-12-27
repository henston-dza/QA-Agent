"""A page follows a click only when its server has answered. Until then nothing can be said about the result."""
from __future__ import annotations

import time

import pytest
from controlled_sites import Manifest, Request, Response, RunningSite, Site, not_found, page

from qa_agent.browsering.browser import PlaywrightBrowser
from qa_agent.browsering.functional_executor import FunctionalExecutor
from qa_agent.core.models import Credentials, FunctionalAction, RunRequest, TestCase

FORM = """<h1>Shop</h1><form id="sign-in"><label>Name <input id="user"></label><label>Password <input id="pass" type="password"></label><button id="go">Sign in</button></form>
<p id="problem" class="error" role="alert" hidden>Invalid credentials</p>"""
SCRIPT = """const field = id => document.getElementById(id);
field('sign-in').onsubmit = async event => {
  event.preventDefault();
  const answer = await fetch('/session', {method: 'POST', body: `${field('user').value}:${field('pass').value}`});
  if (answer.ok) { localStorage.setItem('jwt', 'abc'); location.hash = '#/home'; } else field('problem').hidden = false;
};
if (localStorage.getItem('jwt')) document.querySelector('h1').insertAdjacentHTML('afterend', '<a href="/orders">Your orders</a>');"""
CART = """<h1>Cart</h1><p id="total">One product</p><table><tr class="row"><td>Apple</td></tr></table><p id="hint">Delivery is free</p>
<label>Amount <input id="amount" value="1"></label><button id="take-out">Take out</button>"""
TAKE_OUT = """document.getElementById('take-out').onclick = async () => {
  await fetch('/cart/1', {method: 'POST'});
  document.querySelector('.row').remove();
  document.getElementById('hint').hidden = true;
  document.getElementById('total').textContent = 'The cart is empty';
  document.getElementById('amount').value = '0';
};"""
SIGNALS = {"address": {"authenticated_url": "#/home"}, "cookie": {"session_cookie_name": "sid"}, "token": {"auth_token_key": "jwt"}}


def _shop(request: Request, state: dict) -> Response:
    if request.path == "/session":
        time.sleep(1.2)
        return Response("welcome", headers={"Set-Cookie": "sid=1; Path=/"}) if request.raw == "anna:right" else Response("no", 401)
    if request.path == "/cart/1":
        time.sleep(2.5)
        return Response("done")
    if request.path == "/orders" and "sid" in request.cookies:
        return page("Your orders", "<h1>Your orders</h1><p>No orders yet.</p>", script="fetch('/stock').catch(() => {})")
    if request.path == "/stock":
        raise ConnectionError("no answer at all")
    return {"/": page("Shop", FORM, script=SCRIPT), "/cart": page("Cart", CART, script=TAKE_OUT)}.get(request.path) or not_found()


@pytest.fixture(scope="module")
def shop():
    with RunningSite(Site("slow shop", _shop, Manifest("its server needs a moment"))) as site:
        yield site


def signed_in_test(shop: RunningSite, tmp_path, password: str, signal: dict[str, str]) -> TestCase:
    """Carry out a test that needs a sign-in, planned like the adaptive mode plans it."""
    if "authenticated_url" in signal:
        signal = {"authenticated_url": shop.url + signal["authenticated_url"]}
    request = RunRequest(url=shop.url, credentials=Credentials(username="anna", password=password, username_selector="#user", password_selector="#pass", submit_selector="#go", **signal))
    setup = [
        FunctionalAction(action="navigate", value=shop.url), FunctionalAction(action="fill", selector="#user", value="anna"),
        FunctionalAction(action="fill", selector="#pass", value=password), FunctionalAction(action="click", selector="#go"),
    ]
    if "authenticated_url" in signal:
        setup.append(FunctionalAction(action="assert_url", expected=signal["authenticated_url"]))
    test = TestCase(id="FUNC-1", title="Shop", category="navigation", actions=[FunctionalAction(action="assert_visible", selector="h1")], setup_actions=setup)
    FunctionalExecutor(request, tmp_path).execute_suite([test])
    return test


@pytest.mark.parametrize("signal", SIGNALS)
def test_a_sign_in_counts_when_the_server_has_answered(shop, tmp_path, signal: str) -> None:
    test = signed_in_test(shop, tmp_path, "right", SIGNALS[signal])
    assert test.status == "passed", test.failure_reason


@pytest.mark.parametrize("signal", ["cookie", "token"])
def test_a_refused_password_is_recognised_as_soon_as_the_page_says_so(shop, tmp_path, signal: str) -> None:
    test = signed_in_test(shop, tmp_path, "wrong", SIGNALS[signal])
    assert (test.status, test.failure_diagnosis) == ("failed", "invalid_credentials")
    assert "invalid credentials" in test.failure_reason


def test_nobody_waits_for_a_sign_that_cannot_appear(shop, tmp_path, monkeypatch) -> None:
    looks = []
    look = FunctionalExecutor._session_signal
    monkeypatch.setattr(FunctionalExecutor, "_session_signal", lambda self, *where: looks.append(1) or look(self, *where))
    test = signed_in_test(shop, tmp_path, "right", {"authenticated_selector": "body"})
    assert test.status == "blocked" and "generic page element" in test.failure_reason and len(looks) == 1


@pytest.mark.parametrize("check", [
    FunctionalAction(action="assert_count", selector=".row", expected="0"),
    FunctionalAction(action="assert_not_visible", selector="#hint"),
    FunctionalAction(action="assert_text", selector="#total", expected="The cart is empty"),
    FunctionalAction(action="assert_attribute", selector="#amount", attribute_name="value", expected="0"),
], ids=lambda check: check.action)
def test_what_a_click_changes_may_take_a_moment(shop, tmp_path, check: FunctionalAction) -> None:
    test = TestCase(id="FUNC-2", title="Take out", category="cart", actions=[
        FunctionalAction(action="navigate", value=shop.url + "cart"), FunctionalAction(action="click", selector="#take-out"), check,
    ])
    FunctionalExecutor(RunRequest(url=shop.url), tmp_path).execute_suite([test])
    assert test.status == "passed", test.failure_reason


def test_the_exploratory_mode_waits_for_its_own_sign_in(shop, tmp_path) -> None:
    """It used to go on at once. The browser then cancelled the sign-in, and the report called that a failure of the website."""
    credentials = Credentials(username="anna", password="right", username_selector="#user", password_selector="#pass", submit_selector="#go")
    pages = PlaywrightBrowser().explore(RunRequest(url=shop.url, credentials=credentials, max_pages=3, capture_video=False, capture_har=False), tmp_path)
    assert shop.url + "orders" in [found.url for found in pages]
    failures = [failure for found in pages for failure in found.failed_requests]
    assert failures and all("/stock" in failure for failure in failures)  # what really fails is still reported
