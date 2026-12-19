"""No live site, saved profile, inbox, credential store or real password is used."""

import re
from unittest.mock import Mock

import pytest

from automation import workday_account as account

HOST = "example.wd1.myworkdayjobs.com"
URL = f"https://{HOST}/en-US/Careers"
EMAIL = "test@example.invalid"


def configure(monkeypatch, url=URL):
    monkeypatch.setattr(account.config, "ats_companies", lambda: {
        "workday": [{"name": "Example", "site_url": url}],
    })


@pytest.mark.parametrize("url", [
    URL.replace("https:", "http:"), URL.replace(HOST, HOST + ".example.com"),
    URL.replace(HOST, "example.com@" + HOST), URL + "?next=elsewhere", URL + "/../login",
])
def test_reject_non_tenant_urls(monkeypatch, url):
    configure(monkeypatch, url)
    with pytest.raises(account.Stop):
        account.sites()


def test_operator_confirmation_before_browser(monkeypatch):
    configure(monkeypatch)
    assert account.sites() == {"Example": URL}
    with pytest.raises(account.Stop, match="configured"):
        account.run("login", "Unknown")
    monkeypatch.setattr(account.sys, "stdin", Mock(isatty=lambda: True))
    monkeypatch.delenv("DEBUG", raising=False)
    monkeypatch.delenv("PWDEBUG", raising=False)
    monkeypatch.setattr(account, "load_profile", lambda: {"verified": True, "email": EMAIL})
    monkeypatch.setattr("builtins.input", lambda prompt: "no")
    monkeypatch.setattr(account, "open_context", lambda _: pytest.fail("Browser opened"))
    with pytest.raises(account.Stop, match="Cancelled"):
        account.run("create", "Example")


def test_reject_untrusted_keyring_and_redirect(monkeypatch):
    import keyring

    monkeypatch.setattr(keyring, "get_keyring", Mock)
    with pytest.raises(account.Stop, match="OS credential"):
        account._keyring()
    with pytest.raises(account.Stop, match="left"):
        account._signed_in(Mock(url=URL.replace(HOST, HOST + ".example.org")), HOST, EMAIL)


def test_errors_never_echo_password(monkeypatch, capsys):
    monkeypatch.setattr(account.sys, "argv", ["jobctl", "create", "Example"])
    monkeypatch.setattr(account, "run", Mock(side_effect=RuntimeError("sensitive")))
    assert account.main() == 1
    assert "sensitive" not in capsys.readouterr().err


@pytest.fixture(scope="module")
def page():
    from playwright.sync_api import Error, sync_playwright

    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Error as exc:
            if "Executable doesn't exist" in str(exc):
                pytest.skip("Install Playwright Chromium for offline account form tests")
            raise
        try:
            tab = browser.new_page(offline=True, service_workers="block")
            tab.route("**/*", lambda route: route.fulfill(status=200, body="<main></main>", content_type="text/html"))
            tab.goto(URL)
            yield tab
        finally:
            browser.close()


CREATE = """
    <form method="post" onsubmit="event.preventDefault(); document.body.innerHTML =
        '<span>test@example.invalid</span><button>Sign Out</button>'">
      <input type=email required>
      <input type=password required>
      <input type=password required>
      <button>Create Account</button>
    </form>
"""


def test_offline_create_and_reuse(page, monkeypatch, capsys):
    page.set_content(CREATE)
    secrets = {}
    vault = Mock()
    vault.get_password.side_effect = lambda service, user: secrets.get((service, user))
    vault.set_password.side_effect = lambda service, user, secret: secrets.update({(service, user): secret})
    monkeypatch.setattr(account, "_keyring", lambda: vault)
    account._fill(page, HOST, EMAIL, "create")
    saved = secrets[("jobctl-workday:" + HOST, EMAIL)]
    assert len(saved) == 24 and all(re.search(p, saved) for p in ("[a-z]", "[A-Z]", "[0-9]", "[^a-zA-Z0-9]"))
    assert saved not in capsys.readouterr().out
    assert all(field.input_value() == saved for field in page.locator(account.PASSWORD).all())
    assert not account._signed_in(page, HOST, EMAIL)
    account._submit(page, HOST, EMAIL, "Create Account")
    assert account._signed_in(page, HOST, EMAIL)
    assert not account._signed_in(page, HOST, "elsewhere@example.invalid")
    page.set_content('<form method=post><input type=email><input type=password></form>')
    account._fill(page, HOST, EMAIL, "login")
    assert page.locator(account.PASSWORD).input_value() == saved
    vault.set_password.assert_called_once()


def test_offline_mismatch_never_reads_keyring(page, monkeypatch):
    monkeypatch.setattr(account, "_keyring", lambda: pytest.fail("Read keyring"))
    page.set_content(CREATE)
    with pytest.raises(account.Stop, match="Unrecognized"):
        account._fill(page, HOST, EMAIL, "login")
    page.set_content(CREATE.replace('method="post"', 'method="post" action="https://external.invalid"'))
    with pytest.raises(account.Stop, match="destination"):
        account._fill(page, HOST, EMAIL, "create")
    page.set_content("<span>Account created</span>")
    assert not account._signed_in(page, HOST, EMAIL)
