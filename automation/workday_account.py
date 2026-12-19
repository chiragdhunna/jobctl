"""Interactive Workday account setup. No scheduler hook, inbox access or job submission."""

from __future__ import annotations

import argparse
import os
import re
import secrets
import string
import sys
from contextlib import closing
from urllib.parse import urlsplit

from automation.ats_apply import open_context
from backend import config
from backend.profile import load_profile

SITE = re.compile(r"https://[a-z0-9-]+\.wd[0-9]+\.myworkdayjobs\.com/(?:[a-z]{2}-[a-z]{2}/)?[a-z0-9_-]+/?", re.I | re.ASCII)
EMAIL = 'input:is([type=email], [data-automation-id=email], [name=email], [autocomplete=username]):visible'
PASSWORD = 'input[type=password]:visible'
SIGNOUT = re.compile(r"^(?:Sign Out|Log Out)$", re.I)


class Stop(Exception):
    """Display only locally defined messages, never Playwright errors or form data."""


def sites() -> dict[str, str]:
    result = {}
    for entry in config.ats_companies().get("workday", []):
        if not isinstance(entry, dict):
            raise Stop("Each Workday entry needs name and site_url.")
        name, url = entry.get("name"), entry.get("site_url")
        if not isinstance(name, str) or not name.strip() or not name.isprintable() or name in result:
            raise Stop("Each configured Workday site needs a unique, printable name.")
        if not isinstance(url, str) or not SITE.fullmatch(url):
            raise Stop("Use an HTTPS Workday careers URL ending in the configured site name.")
        result[name] = url
    return result


def _guard(page, host: str) -> None:
    url = urlsplit(page.url)
    if url.scheme != "https" or url.netloc.lower() != host:
        raise Stop("The browser left the configured Workday tenant. Stopped.")


def _signed_in(page, host: str, email: str) -> bool:
    _guard(page, host)
    signout_visible = any(
        page.get_by_role(role, name=SIGNOUT).first.is_visible()
        for role in ("button", "menuitem", "link")
    )
    identity = page.get_by_text(email, exact=True).first.is_visible()
    _guard(page, host)
    return signout_visible and identity and not page.locator(PASSWORD).count()


def _generate() -> str:
    alphabet = (string.ascii_lowercase, string.ascii_uppercase, string.digits, "!@#$%*-")
    chars = [secrets.choice(group) for group in alphabet]
    chars.extend(secrets.choice("".join(alphabet)) for _ in range(20))
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


def _keyring():
    import keyring

    vault = keyring.get_keyring()
    if type(vault).__module__ not in {
        "keyring.backends.Windows", "keyring.backends.macOS",
        "keyring.backends.SecretService", "keyring.backends.kwallet",
    }:
        raise Stop("Configure an OS credential store first. Plaintext and fallback keyrings are disabled.")
    return vault


def _fill(page, host: str, email: str, action: str) -> None:
    """Fill only recognizable same-origin Workday account fields, never an application."""
    _guard(page, host)
    creating = action == "create"
    expected = 2 if creating else 1
    fields = page.locator(PASSWORD)
    address = page.locator(EMAIL)
    if address.count() != 1 or fields.count() != expected:
        raise Stop("Unrecognized account form. Check the selected action and password fields.")
    passwords = fields.all()
    for field in [address, *passwords]:
        if not field.evaluate("""el => !el.form || (
            el.form.method === 'post' && new URL(el.form.action).origin === location.origin
        )"""):
            raise Stop("The form destination or method could not be verified.")
    if address.input_value().strip().lower() not in ("", email.lower()):
        raise Stop("A different email is already present.")
    vault = _keyring()
    service = f"jobctl-workday:{host}"
    secret = vault.get_password(service, email)
    if not secret:
        if not creating:
            raise Stop("No generated password saved for this account. Use manual sign-in.")
        # Save before attempting account creation so interruption cannot lose the password.
        # Its presence is never evidence of an account or successful authentication.
        secret = _generate()
        vault.set_password(service, email, secret)
        if vault.get_password(service, email) != secret:
            raise Stop("The password could not be saved in the OS keyring.")
        print(f"Saved a generated password in your OS keyring under {service}. Account unconfirmed.")
    else:
        print(f"Reusing the generated password from {service}.")
    _guard(page, host)
    address.fill(email)
    for field in passwords:
        _guard(page, host)
        field.fill(secret)


def _submit(page, host: str, email: str, label: str) -> None:
    """Only click a single matching account form after the owner has reviewed it."""
    _guard(page, host)
    form = page.locator("form").filter(has=page.locator(PASSWORD))
    button = form.get_by_role("button", name=label, exact=True)
    if (form.count() != 1 or button.count() != 1
            or form.locator(EMAIL).input_value().strip() != email
            or form.locator(PASSWORD).count() != (2 if label == "Create Account" else 1)
            or page.locator('input[autocomplete=one-time-code]:visible, iframe[title*="captcha" i]:visible').count()
            or not button.evaluate("""el => el.form && el.form.method === 'post'
                && new URL(el.form.action).origin === location.origin
                && !el.hasAttribute('formaction') && !el.hasAttribute('formmethod')
                && !el.form.querySelector('input:invalid')""")):
        raise Stop("Cannot verify this account form. Complete it manually next time.")
    _guard(page, host)
    button.click(timeout=5000)


def _session(page, url: str, action: str, email: str) -> None:
    host = urlsplit(url).netloc.lower()
    page.goto(url, wait_until="domcontentloaded", timeout=25000)
    _guard(page, host)
    label = "Create Account" if action == "create" else "Sign In"
    print(f"Open {label} on the careers page. Keep the original tab open.")
    if action == "create":
        print("Jobctl will generate or reuse a password in the OS keyring and fill the account form.")
    else:
        print("Sign in manually, or open the form to reuse a password created by jobctl.")
    choice = input("Type FILL for keyring autofill or press Enter for manual sign-in or an existing session. ")
    if choice == "FILL":
        if _signed_in(page, host, email):
            raise Stop("Already signed in. No credentials filled.")
        _fill(page, host, email, action)
        print(f"Review the email, terms and choices. You must handle any consent yourself.")
        confirm = input(f"Type SUBMIT to click {label} once, or press Enter to handle it yourself. ")
        if confirm == "SUBMIT":
            _submit(page, host, email, label)
        elif confirm:
            raise Stop("Cancelled.")
    elif choice:
        raise Stop("Cancelled.")
    input("Complete any OTP or CAPTCHA in the browser. Show your email and Sign Out in the account "
          "menu on the original tab, then press Enter here. ")
    if not _signed_in(page, host, email):
        raise Stop("Could not confirm a signed-in session. Check the employer site before trying again.")
    print("Confirmed a signed-in session for the profile email in the dedicated browser.")


def run(action: str, tenant: str | None) -> None:
    allowed = sites()
    if action == "list":
        for name, url in allowed.items():
            print(f"{name}  {url}")
        if not allowed:
            print("No Workday sites. Add ats_companies.workday entries in config/keywords.yaml.")
        return
    if tenant not in allowed:
        raise Stop("Choose an exact configured company name using the list command.")
    if not sys.stdin.isatty() or os.getenv("PWDEBUG") or os.getenv("DEBUG"):
        raise Stop("Use an interactive terminal with browser debugging disabled.")
    profile = load_profile()
    if not profile.get("verified") or not profile.get("email"):
        raise Stop("Verify your profile and email in CV Studio first.")
    url = allowed[tenant]
    print(f"Workday {action} for {profile['email']} at {url}")
    if input(f"Type {action.upper()} to open this employer site. ") != action.upper():
        raise Stop("Cancelled.")
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw, closing(open_context(pw)) as context:
        _session(context.new_page(), url, action, profile["email"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["list", "login", "create"])
    parser.add_argument("tenant", nargs="?", help="Exact name in config/keywords.yaml")
    args = parser.parse_args()
    try:
        run(args.action, args.tenant)
    except Stop as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (KeyboardInterrupt, Exception):
        # A Playwright exception can include the argument supplied to fill().
        print("Setup interrupted or unavailable. Check the browser, profile and OS keyring. "
              "No account result confirmed.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
