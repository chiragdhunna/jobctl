"""Single-session form agents for supported, explicitly selected application sites.

No site is opened in preview mode. Only known fields are filled. Redirects,
ambiguous inputs, verification challenges and missing receipts go to review.
"""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from backend import config
from backend.profile import known_answer

PORTALS = ("greenhouse", "lever", "workday", "ashby")
HOSTS = {
    "greenhouse": {"job-boards.greenhouse.io", "boards.greenhouse.io", "job-boards.eu.greenhouse.io",
                   "boards.eu.greenhouse.io"},
    "lever": {"jobs.lever.co", "jobs.eu.lever.co"},
    "ashby": {"jobs.ashbyhq.com"},
}
RECEIPT = re.compile(
    r"thank you for (?:your application|applying)|application (?:has been |was )?(?:received|submitted)"
    r"|we(?:'ve|’ve| have)? received your application|application successfully submitted"
    r"|your application (?:has been |was )?successfully (?:received|submitted)", re.I,
)
SUBMIT = re.compile(r"^(?:submit(?: my| your)? application|submit)$", re.I)
CHALLENGE = (
    'input[type=password]:visible, input[autocomplete=one-time-code]:visible, '
    'iframe[title*="captcha" i]:visible:not(.grecaptcha-badge iframe[src*="/anchor?"][src*="size=invisible"]), '
    'iframe[src*="/bframe?"]:visible'
)


class Review(Exception):
    """The operator must complete this action."""


class Verification(Review):
    """A visible employer challenge is waiting for the applicant after Submit."""


def verified_receipt(page, job):
    target = portal_url(job)
    if not target or page.is_closed():
        return False
    origin = "https://" + urlsplit(target).netloc
    return page.url.startswith(origin + "/") and page.get_by_text(RECEIPT).first.is_visible()


def portal_url(job):
    """Trust identified ATS sites only. No fuzzy substring matching or arbitrary redirects."""
    parts = urlsplit(job.url)
    host = parts.netloc.lower()
    if parts.scheme != "https" or not parts.path.strip("/"):
        return None
    if job.source == "workday":
        allowed = {urlsplit(e.get("site_url", "")).netloc.lower()
                   for e in config.ats_companies().get("workday", []) if isinstance(e, dict)}
        if host not in allowed or not re.fullmatch(r"[\w-]+\.wd\d+\.myworkdayjobs\.com", host) or "/job/" not in parts.path:
            return None
    elif host not in HOSTS.get(job.source, set()):
        # Some Greenhouse employers publish only a custom career page.
        # Derive the canonical hosted URL solely from the configured board + numeric ID.
        if job.source != "greenhouse" or not (job.external_id or "").isdigit():
            return None
        for slug in config.ats_companies().get("greenhouse", []):
            if re.fullmatch(r"[\w-]+", slug) and slug.casefold() == job.company.casefold().removesuffix(" job board"):
                return f"https://job-boards.greenhouse.io/embed/job_app?for={slug}&token={job.external_id}"
        return None
    if job.source == "greenhouse" and host in ("boards.greenhouse.io", "boards.eu.greenhouse.io"):
        parts = parts._replace(netloc="job-" + host)
    if job.source == "lever" and not parts.path.rstrip("/").endswith("/apply"):
        parts = parts._replace(path=parts.path.rstrip("/") + "/apply")
    if job.source == "ashby" and not parts.path.rstrip("/").endswith("/application"):
        parts = parts._replace(path=parts.path.rstrip("/") + "/application")
    return urlunsplit(parts._replace(fragment=""))


def open_context(pw, *, directory=None):
    """Use a dedicated, visible profile. Reuse sessions without storing passwords in jobctl."""
    path = Path(directory or config.BROWSER_PROFILE_DIR).resolve()
    path.mkdir(parents=True, exist_ok=True)
    channel = None
    if not Path(pw.chromium.executable_path).is_file():
        channel = "msedge" if Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe").exists() else "chrome"
    context = pw.chromium.launch_persistent_context(str(path), headless=False, channel=channel)
    context.set_default_timeout(4000)
    return context


def _guard(page, origin, stopped):
    if stopped():
        raise Review("Stopped before submission")
    if not page.url.startswith(origin + "/"):
        raise Review("The application redirected to another site")
    if page.locator(CHALLENGE).count():
        raise Review("Sign in or complete verification on the employer site")


def _field_info(element):
    return element.evaluate("""el => {
        const label = el.getAttribute('aria-label') || el.labels?.[0]?.innerText
            || el.placeholder || el.name || el.id || '';
        return {label: label.trim().slice(0,500), type: el.type, id: el.id || el.name || '',
            combo: el.getAttribute('role') === 'combobox',
            required: el.required || el.getAttribute('aria-required') === 'true' || label.includes('*'),
            disabled: el.disabled || el.readOnly, value: el.value, checked: el.checked};
    }""")


def _choose(field, label, answer, profile, page):
    """Select only a unique visible choice. Never press Enter in an application form."""
    field.click()
    if field.is_editable():
        field.fill(answer)
    options = page.get_by_role("option")
    try:
        if label == "Country":
            pattern = re.compile(r"^\s*" + re.escape(answer) + r"(?:\s*\(?\+\d+\)?)?\s*$", re.I)
        elif label == "Location (City)":
            parts = [p.strip() for p in profile["location"].split(",")]
            if not parts or parts[0].casefold() != answer.casefold():
                raise Review("Check the saved city and location")
            pattern = re.compile(r"^\s*" + r",\s*".join(map(re.escape, parts)) + r"\s*$", re.I)
        else:
            pattern = re.compile(r"^\s*" + re.escape(answer) + r"\s*$", re.I)
        match = options.filter(has_text=pattern)
        match.first.wait_for(state="visible", timeout=8000)
        if match.count() != 1:
            raise Review("Ambiguous option for " + label)
        match.click()
    except Exception as exc:
        field.press("Escape")
        raise Review("Choose an option for " + label) from exc


PERSONAL = re.compile(
    r"\b(?:password|verification code|one.time|captcha|signature|certify|consent|acknowledge"
    r"|agreement|nda|gender|sex|ethnicity|race|veteran|disability|identify as)\b", re.I
)


def _fill(root, packet, profile, check, state, *, review=None):
    def missing(label):
        if review is None:
            raise Review(label)
        review.append(label)

    fields = root.locator("input, textarea, select")
    # React Select inserts/removes hidden inputs after each selection. Stable
    # element handles prevent the following field from receiving a stale value.
    for field in fields.element_handles():
        if (field.get_attribute("type") == "hidden" or
                field.get_attribute("aria-hidden") == "true"):
            continue
        info = _field_info(field)
        kind, label = info["type"], info["label"].strip(" \r\n\t*✱✳✶✲")
        if info["disabled"] or kind in ("button", "reset", "submit", "image"):
            continue
        if kind == "file":
            name = (label + " " + info["id"] + " " + (field.get_attribute("data-automation-id") or "")).lower()
            if re.search(r"resume|résumé|\bcv\b|file-upload-input-ref", name) and "cover" not in name:
                check()
                field.set_input_files(packet["pdf_path"])
                state.add("resume")
            elif "cover" in name and packet.get("cover_letter_pdf_path"):
                check()
                field.set_input_files(packet["cover_letter_pdf_path"])
            elif info["required"]:
                raise Review("Additional document requested")
            continue
        if not field.is_visible():
            continue
        if kind in ("checkbox", "radio"):
            if info["required"] and not info["checked"]:
                missing(f"Confirm the choice for {label}")
            continue
        if kind == "password" or PERSONAL.search(label):
            if info["required"] or kind == "password":
                missing("Personal selection or acknowledgment required for " + label)
            continue
        if kind == "email" and not label:
            label = "Email"
        answer = known_answer(label, profile)
        if label.lower() in ("what is your linkedin url?", "linkedin profile link"):
            answer = known_answer("LinkedIn URL", profile)
        if label == "Location (City)" and info["id"] == "candidate-location":
            answer = profile.get("city")
        if label.lower().strip(" *:") in ("cover letter", "additional information"):
            answer = packet["cover_letter"]
        if not answer:
            if info["required"]:
                missing(f"Add a verified answer for {label or 'an unlabeled field'}")
            continue
        check()
        if info["combo"]:
            try:
                _choose(field, label, answer, profile, root.page)
            except Review as exc:
                missing(str(exc))
        elif kind == "select-one":
            field.select_option(label=answer)
        elif kind in ("email", "tel", "text", "number", "url", "textarea"):
            field.fill(answer)
        else:
            raise Review(f"Check the requested format for {label}")
        if answer == profile.get("email"):
            state.add("email")


def submit(page, job, packet, profile, stopped):
    """Return a receipt only after a new success message. Never retry a submit."""
    target = portal_url(job)
    if not target or not profile.get("verified") or config.AUTOMATION_DRY_RUN or stopped():
        raise Review("Live mode unavailable or employer site needs manual handling")
    origin = "https://" + urlsplit(target).netloc

    def check():
        _guard(page, origin, stopped)

    response = page.goto(target, wait_until="domcontentloaded", timeout=25000)
    if not response or not response.ok:
        raise Review("Application page unavailable")
    check()
    if (urlsplit(page.url).path.rstrip("/") != urlsplit(target).path.rstrip("/") or
            ("/embed/job_app?" in target and urlsplit(page.url).query != urlsplit(target).query)):
        raise Review("The posting URL changed. Check for a closed or replaced role")
    if job.source == "workday":
        identity = page.get_by_text(profile["email"], exact=True).first
        if not identity.is_visible():
            menu = page.locator('[data-automation-id="accountSettings"], [data-automation-id="userMenu"]').first
            if menu.is_visible():
                menu.click()
                identity.wait_for(state="visible")
                menu.click()
            else:
                raise Review("Confirm the Workday session and profile email manually")
        if not profile["email"]:
            raise Review("Confirm the Workday session and profile email manually")
        page.locator('[data-automation-id="adventureButton"], [data-automation-id="applyButton"]').first.click()
        page.get_by_text("Apply Manually", exact=True).first.click()
    elif job.source == "greenhouse" and not page.locator('input[type="email"]').count():
        apply = page.get_by_role("button", name=re.compile("^apply( for this job)?$", re.I))
        if apply.count():
            apply.first.click()
    state = set()
    for _ in range(9):
        check()
        # Greenhouse replaces file inputs after upload and uses type=text for
        # email. A locator depending on these children would lose the form.
        root = page.locator('form#application-form, form:has(input[type="file"]), form:has(input[type="email"])').first
        if job.source == "ashby":
            # Ashby's hosted application can use a React container with no
            # form element. Scope it to the single verified candidate form.
            page.locator('input[type="email"]').first.wait_for(state="visible", timeout=10000)
            if not root.count():
                root = page.locator("body")
                if any(root.locator("#_systemfield_" + key).count() != 1 for key in ("name", "email", "resume")):
                    raise Review("Check the Ashby application fields")
                if root.locator('[role=radiogroup], [role=checkbox], input[type=checkbox], input[type=radio]').count():
                    raise Review("Review the application choices on Ashby")
        if job.source == "workday":
            root = page.locator("main, [role=main]").first
        root.wait_for(state="visible", timeout=10000)
        _fill(root, packet, profile, check, state)
        check()
        button = root.get_by_role("button", name=SUBMIT)
        if job.source != "workday":
            try:
                button.first.wait_for(state="visible", timeout=8000)
                root.locator('[aria-busy=true]:visible, [role=progressbar]:visible').first.wait_for(
                    state="hidden", timeout=12000)
            except Exception as exc:
                raise Review("Submission not attempted. Check document upload and the submit button.") from exc
            check()
        if button.count() == 1:
            if "resume" not in state or ("email" not in state and job.source != "workday"):
                raise Review("Could not verify the résumé upload or email")
            if root.locator("input:invalid:visible, textarea:invalid:visible, select:invalid:visible").count():
                raise Review("The form has unanswered or invalid fields")
            if page.get_by_text(RECEIPT).first.is_visible():
                raise Review("Existing confirmation found, check for a prior application")
            if not button.evaluate("""el => !el.form || (
                new URL(el.getAttribute("formaction") || el.form.action, location.href).origin === location.origin
                && !el.hasAttribute("formmethod")
            )"""):
                raise Review("The form sends to another site or changes submission method")
            check()
            try:
                button.click(timeout=8000)
                page.get_by_text(RECEIPT).first.wait_for(state="visible", timeout=18000)
            except Exception as exc:
                note = "Check the employer portal and email before retrying."
                if page.url.startswith(origin + "/") and not page.is_closed():
                    if page.locator(CHALLENGE).count() or page.get_by_text(
                            re.compile("verification code|security code|verify your email", re.I)).first.is_visible():
                        raise Verification(
                            "Submission unconfirmed. Complete verification in the employer tab and check your email."
                        ) from exc
                    elif root.locator('[aria-invalid=true]:visible, input:invalid:visible, [role=alert]:visible').count():
                        note = "The form shows a validation error. Check the portal before retrying."
                raise Review("Submission unconfirmed. " + note) from exc
            if not page.url.startswith(origin + "/"):
                raise Review("Check confirmation on the redirected page")
            return "Confirmed on the employer application page"
        if job.source != "workday":
            break
        next_button = root.get_by_role("button", name=re.compile("^save and continue$|^next$", re.I))
        if next_button.count() != 1:
            break
        check()
        next_button.click()
        page.wait_for_timeout(900)
    raise Review("Unsupported form step or missing Submit button")
