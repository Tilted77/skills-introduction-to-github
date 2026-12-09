"""The review loop: one job at a time, form prefilled, you check it and press Submit yourself."""

from __future__ import annotations

import json
from pathlib import Path

from .answers import Answers, normalize
from .config import ROOT, ConfigError, Profile, Settings
from .prefill import FORM_JS, WATCH_JS, answers_worth_keeping, open_form, prefill, question_of
from .store import Store

PROMPT = "[a] I submitted it   [f] fill this page   [s] skip this job   [l] leave for later   [q] quit  > "
LINK_HINT = ("  This is a site the tool does not know. Sign in or create an account if it asks, open the\n"
             "  application form, then press f here to fill the page. Press f again on each new page.")
WORKDAY_HINT = ("  Workday: press Apply, sign in or create your account for this employer, and when the form\n"
                "  appears press f here to fill it. Press f again on each new page of the form.")


def load_drafts(row) -> tuple[str, Path | None, list[str]]:
    """(cover letter text, cover letter file, things to check) for a job; empty if it was not tailored."""
    if not row["materials_dir"]:
        return "", None, []
    folder = ROOT / row["materials_dir"]  # an absolute path from an older version is kept as is
    try:
        result = json.loads((folder / "application.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "", None, []
    letter_file = folder / "cover_letter.txt"
    # Read the file, not the JSON: you may have edited the letter by hand.
    letter = letter_file.read_text(encoding="utf-8").strip() if letter_file.exists() else result.get("cover_letter", "")
    return letter, (letter_file if letter_file.exists() else None), result.get("check_before_sending", [])


def remember_answers(browser, watched: dict, answers: Answers, profile: Profile) -> int:
    """Save the reusable answers from the form just completed. `watched` holds what the pages reported
    while you worked; a form still on screen is read once more, since it is the most up to date."""
    for page in browser.pages:
        for frame in page.frames:
            try:
                for f in frame.evaluate(FORM_JS, False)["fields"]:
                    if f["value"]:
                        watched[normalize(question_of(f))] = f
            except Exception:
                pass  # a page that has closed or moved on; what it reported earlier is already in `watched`
    return answers.learn(answers_worth_keeping(list(watched.values()), profile))


def fill_and_report(page, profile: Profile, letter: str, letter_file: Path | None, answers: Answers | None = None) -> None:
    try:  # a form that is still loading redraws itself and loses what was typed
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass
    page.wait_for_timeout(500)
    report = prefill(page, profile, letter, letter_file, answers)
    print("  Filled: " + (", ".join(report.filled) or "nothing recognised on this page"))
    if report.needs_you:
        print("  Needs you: " + ", ".join(report.needs_you))
    if report.choice_questions:
        print(f"  Plus {report.choice_questions} checkbox or multiple-choice question(s).")


def run_session(store: Store, settings: Settings, profile: Profile, limit: int | None = None, ask=input,
                only: list | None = None) -> None:
    """Work through the apply queue, or just the jobs in `only`."""
    if not profile.resume_pdf or not profile.resume_pdf.exists():
        raise ConfigError("profile.toml: resume_pdf must point to your resume file so it can be attached.")
    queue = only if only is not None else store.by_status("drafted") + store.by_status("scored")
    room = settings.daily_limit - store.applied_today()
    if room <= 0:
        print(f"You have reached today's limit of {settings.daily_limit} applications ([apply] daily_limit in config.toml).")
        return
    queue = queue[: min(room, limit) if limit else room]
    if not queue:
        print("Nothing in the queue. Run fetch, score and tailor first.")
        return
    try:
        from playwright.sync_api import Error as BrowserError, sync_playwright
    except ImportError as e:
        raise ConfigError("Playwright is missing: pip install -r requirements.txt && playwright install chromium") from e

    print(f"{len(queue)} applications queued. Nothing is submitted unless you press Submit in the browser.\n")
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch_persistent_context(str(ROOT / "browser-profile"), headless=False, no_viewport=True)
        except BrowserError as e:
            raise ConfigError(f"Could not open a browser window ({str(e).splitlines()[0]}). "
                              "Run `playwright install chromium` once, on a computer with a screen.") from e
        answers = Answers(ROOT)
        watched: dict[str, dict] = {}  # question -> the control and its current answer, for the job on screen

        def on_answers(source, payload: str) -> None:
            try:
                for f in json.loads(payload):
                    watched[normalize(question_of(f))] = f
            except (ValueError, KeyError, TypeError):
                pass

        # Forms vanish on Submit, so each page reports its answers as you fill it in.
        browser.expose_binding("jobhuntAnswers", on_answers)
        browser.add_init_script(WATCH_JS)
        submitted = 0
        for i, row in enumerate(queue, 1):
            watched.clear()
            letter, letter_file, checks = load_drafts(row)
            print(f"[{i}/{len(queue)}] {row['title']} at {row['company_name']}  ({row['location']})")
            print(f"  Score {row['score']}: {row['verdict']}" if row["score"] is not None else f"  {row['verdict']}")
            for check in checks:
                print(f"  Check: {check}")
            if row["materials_dir"]:
                print(f"  Drafts: {ROOT / row['materials_dir'] / 'summary.md'}")
            page = browser.new_page()
            try:
                if row["source"] in ("workday", "link"):
                    page.goto(row["apply_url"], wait_until="domcontentloaded", timeout=60000)
                    print(WORKDAY_HINT if row["source"] == "workday" else LINK_HINT)
                else:
                    open_form(page, row["apply_url"])
                    fill_and_report(page, profile, letter, letter_file, answers)
            except BrowserError as e:
                print(f"  Could not load the form: {str(e).splitlines()[0]}\n  Posting: {row['url']}")
            choice = ""
            while choice not in ("a", "s", "l", "q"):
                choice = ask(f"  {PROMPT}").strip().lower()[:1]
                if choice == "f":
                    try:
                        # The form may have moved on to a new page or tab since the job was opened.
                        fill_and_report(browser.pages[-1], profile, letter, letter_file, answers)
                    except BrowserError as e:
                        print(f"  Could not fill this page: {str(e).splitlines()[0]}")
            if choice == "a":
                store.set_applied(row["id"])
                submitted += 1
                new = remember_answers(browser, watched, answers, profile)
                if new:
                    print(f"  Remembered {new} of your answers for future applications.")
            elif choice == "s":
                store.set_skipped(row["id"], "skipped by you")
            try:
                page.close()
            except BrowserError:
                pass
            print()
            if choice == "q":
                break
        browser.close()
    print(f"Marked {submitted} as applied this session. `python -m jobhunt export` writes the tracker spreadsheet.")
