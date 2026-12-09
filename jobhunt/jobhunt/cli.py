"""Command line: init, companies, fetch, score, tailor, list, show, apply, export."""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config, sources
from .answers import SLOTS, Answers, pick_option
from .config import ConfigError
from .llm import Assistant, LLMError, Posting, keyword_score
from .store import Store

ROOT = config.ROOT


def store() -> Store:
    return Store(ROOT / "data" / "jobs.db")


def posting_of(row) -> Posting:
    return Posting(title=row["title"], company=row["company_name"], location=row["location"],
                   description=row["description"])


def cmd_init(args) -> None:
    for name in ("config", "profile"):
        target = ROOT / f"{name}.toml"
        if target.exists():
            print(f"{target.name} already exists, left as is.")
        else:
            shutil.copy(ROOT / f"{name}.example.toml", target)
            print(f"Created {target.name}.")
    print("Next: edit config.toml (what you are looking for) and profile.toml (your details), "
          "put your resume next to them, then run `python -m jobhunt fetch`.")


def cmd_companies(args) -> None:
    path = ROOT / "companies.txt"
    known = config.load_companies()
    if not args.names:
        for source, token in known:
            print(f"{source}:{token}")
        print(f"{len(known)} boards. Add more with `python -m jobhunt companies stripe figma ...`.")
        return
    for name in args.names:
        if "myworkdayjobs.com" in name.lower():
            # Workday sites are added by address: there is no way to look one up by company name.
            try:
                token = sources.workday_token(name)
                hits = [("workday", sources.workday_total(token))]
            except ValueError:
                print(f"{name}: paste the careers-site address, like https://osu.wd1.myworkdayjobs.com/OSUCareers")
                continue
            except sources.FeedError as e:
                print(f"{name}: could not read that Workday site ({e}). Check the address.")
                continue
        else:
            token = name.strip().lower()
            hits = []
            for source in ("greenhouse", "lever", "ashby"):
                try:
                    count = sources.fetch_company(source, token).total
                except sources.FeedError:
                    continue
                if count:
                    hits.append((source, count))
            if not hits:
                print(f"{token}: no board found on Greenhouse, Lever or Ashby. Try the name from their careers-page "
                      "URL, or paste the address if their careers site is on myworkdayjobs.com.")
        for source, count in hits:
            if (source, token) in known:
                print(f"{source}:{token} already listed ({count} open jobs).")
            else:
                with path.open("a", encoding="utf-8") as f:
                    f.write(f"{source}:{token}\n")
                known.append((source, token))
                print(f"Added {source}:{token} ({count} open jobs).")


def cmd_fetch(args) -> None:
    settings = config.load_settings()
    companies = config.load_companies()
    db = store()

    search_key = json.dumps([settings.search.titles, settings.search.exclude_titles])
    read_before, resume_at = db.workday_progress(search_key)
    if any(source == "workday" for source, _ in companies):
        print("Workday sites limit how fast they can be read. The first run takes several minutes; later runs are quick.")

    def pull(pair):
        try:
            token = pair[1]
            return pair, sources.fetch_company(*pair, settings.search, read_before.get(token), resume_at.get(token)), None
        except sources.FeedError as e:
            return pair, None, str(e)

    seen = matched = added = repeats = paused = 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        for (source, token), got, error in pool.map(pull, companies):
            if error:
                print(f"  {source}:{token}  failed: {error}", flush=True)
                continue
            total = got.total
            keep = [j for j in got.jobs if sources.matches(j, settings.search)]
            new, same_role = db.add_jobs(keep)
            if source == "workday":
                db.save_workday_progress(token, got.read, got.resume, search_key)
                paused += got.resume is not None
            seen, matched, added, repeats = seen + total, matched + len(keep), added + new, repeats + same_role
            print(f"  {source}:{token}  {total} open, {len(keep)} match, {new} new"
                  + ("  (paused by Workday, not finished)" if got.resume is not None else ""), flush=True)
    print(f"Read {seen} postings from {len(companies)} boards: {matched} match your search, {added} are new."
          + (f" Ignored {repeats} repeat listings of a role already tracked." if repeats else ""))
    if paused:
        print(f"{paused} Workday site(s) paused us before we finished. Run `python -m jobhunt fetch` again "
              "later and it continues where it stopped.")
    if added:
        print("Next: `python -m jobhunt score`")


def cmd_score(args) -> None:
    settings = config.load_settings()
    db = store()
    rows = db.by_status("new")[: args.limit]
    if not rows:
        print("Nothing new to score. Run `python -m jobhunt fetch` first.")
        return
    if args.no_llm:
        def judge(row):
            return keyword_score(posting_of(row), settings.search.keywords)
        workers = 1
    else:
        assistant = Assistant(settings.model, config.load_resume_text(config.load_profile()), settings.preferences)

        def judge(row):
            return assistant.score(posting_of(row))
        workers = 4

    def run(row):
        try:
            return row, judge(row), None
        except LLMError as e:
            return row, None, str(e)

    kept = failed = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for row, result, error in pool.map(run, rows):
            label = f"{row['title']} at {row['company_name']}"
            if error:
                failed += 1
                print(f"  --  {label}: {error}")
                continue
            status = db.set_score(row["id"], result["score"], result["verdict"], result, settings.min_score)
            kept += status == "scored"
            print(f"  {result['score']:>3}  {label}{'' if status == 'scored' else '  (below threshold)'}")
    print(f"Scored {len(rows) - failed}: {kept} at or above {settings.min_score}."
          + (f" {failed} failed and stay in the queue." if failed else ""))
    if kept:
        print("Next: `python -m jobhunt tailor`, or `python -m jobhunt list` to look first.")


def write_materials(row, result: dict) -> Path:
    folder = ROOT / "data" / "materials" / re.sub(r"[^A-Za-z0-9.-]+", "_", row["id"])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "application.json").write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    (folder / "cover_letter.txt").write_text(result["cover_letter"].strip() + "\n", encoding="utf-8")
    bullets = "\n".join(f"- {b}" for b in result["resume_bullets"])
    checks = "\n".join(f"- {c}" for c in result["check_before_sending"]) or "- Nothing flagged."
    (folder / "summary.md").write_text(
        f"# {row['title']} at {row['company_name']}\n\n{row['url']}\n\n"
        f"## Check before sending\n\n{checks}\n\n## Cover letter\n\n{result['cover_letter'].strip()}\n\n"
        f"## Resume bullets to lead with\n\n{bullets}\n\n## Why this company\n\n{result['why_this_company'].strip()}\n",
        encoding="utf-8")
    return folder


def cmd_tailor(args) -> None:
    settings = config.load_settings()
    db = store()
    # A job added from a link has no posting text to write from.
    rows = [r for r in db.by_status("scored") if r["description"].strip()][: args.limit]
    if not rows:
        print("No scored jobs waiting for drafts. Run `python -m jobhunt score` first.")
        return
    assistant = Assistant(settings.model, config.load_resume_text(config.load_profile()), settings.preferences)

    def run(row):
        try:
            return row, assistant.tailor(posting_of(row)), None
        except LLMError as e:
            return row, None, str(e)

    done = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        for row, result, error in pool.map(run, rows):
            label = f"{row['title']} at {row['company_name']}"
            if error:
                print(f"  failed  {label}: {error}")
                continue
            folder = write_materials(row, result)
            # Stored relative to the jobhunt folder, so the data folder can be moved to another computer.
            db.set_drafted(row["id"], folder.relative_to(ROOT))
            done += 1
            flags = len(result["check_before_sending"])
            print(f"  drafted  {label}" + (f"  ({flags} to check)" if flags else ""))
    print(f"Drafted {done} of {len(rows)}. Drafts are in data/materials/. Next: `python -m jobhunt apply`")


def cmd_list(args) -> None:
    db = store()
    rows = db.by_status(args.status) if args.status else db.all()
    for row in rows[: args.limit]:
        score = "" if row["score"] is None else row["score"]
        print(f"{score:>3}  {row['status']:<8} {row['title'][:44]:<44} {row['company_name'][:16]:<16} "
              f"{row['location'][:26]:<26} {row['id']}")
    counts = db.counts()
    print(", ".join(f"{n} {s}" for s, n in sorted(counts.items())) or "No jobs yet. Run `python -m jobhunt fetch`.")


def pick(db: Store, fragment: str):
    found = db.find(fragment)
    if len(found) != 1:
        raise ConfigError(f"{fragment!r} matches {len(found)} jobs; use a full id from `python -m jobhunt list`.")
    return found[0]


def cmd_show(args) -> None:
    row = pick(store(), args.job)
    print(f"{row['title']} at {row['company_name']}  [{row['status']}]\n{row['location']}  posted {row['posted_at']}")
    print(f"Posting: {row['url']}\nApply:   {row['apply_url']}")
    if row["score"] is not None:
        detail = json.loads(row["score_detail"] or "{}")
        print(f"\nScore {row['score']}: {row['verdict']}")
        for key in ("matches", "gaps"):
            if detail.get(key):
                print(f"  {key}: " + "; ".join(detail[key]))
    if row["materials_dir"]:
        print(f"\nDrafts: {ROOT / row['materials_dir']}")
    if args.full:
        print("\n" + row["description"])


def cmd_skip(args) -> None:
    db = store()
    row = pick(db, args.job)
    db.set_skipped(row["id"], "skipped by you")
    print(f"Skipped {row['title']} at {row['company_name']}.")


def cmd_export(args) -> None:
    out = ROOT / "data" / "tracker.csv"
    columns = ["status", "score", "title", "company_name", "location", "posted_at", "applied_at", "url", "verdict", "note", "id"]
    rows = store().all()
    with out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(columns)
        writer.writerows([row[c] for c in columns] for row in rows)
    print(f"Wrote {len(rows)} jobs to {out}")


def cmd_key(args, ask=input) -> None:
    print("Get a key at https://platform.claude.com (Settings, then API keys). It starts with sk-ant-")
    key = ask("Paste your Claude API key and press Enter (or just Enter to cancel): ").strip()
    if not key:
        print("No key saved.")
        return
    config.save_api_key(key)
    print(f"Saved in {ROOT / config.KEY_FILE}. Keep that file private.")


def cmd_answers(args, ask=input) -> None:
    """Go through the standard application questions once; the answers are filled in on later forms."""
    answers = Answers(ROOT)
    print("Standard application questions. Your answers stay on this computer and are filled in on future forms.")
    print("For each: press Enter to keep the answer shown, type a new one, type - to clear it, or type q to stop.")
    print("Skip any question you would rather answer yourself on each form.\n")
    for number, slot in enumerate(SLOTS, 1):
        print(f"{number} of {len(SLOTS)}: {slot.ask}")
        for i, choice in enumerate(slot.choices, 1):
            print(f"     {i}. {choice}")
        while True:
            reply = ask(f"     [{answers.standard.get(slot.key) or 'no answer saved'}] > ").strip()
            if slot.choices and reply and reply not in ("-", "q", "Q"):
                picked = slot.choices[int(reply) - 1] if reply.isdigit() and 1 <= int(reply) <= len(slot.choices) \
                    else pick_option(reply, slot.choices)
                if not picked:
                    print("     Please type one of the numbers shown.")
                    continue
                reply = picked
            break
        if reply.lower() == "q":
            break
        if reply == "-":
            answers.standard.pop(slot.key, None)
        elif reply:
            answers.standard[slot.key] = reply
    answers.reviewed = True
    answers.save()
    print(f"\nSaved. {len(answers.standard)} of {len(SLOTS)} standard questions have an answer.")


MENU = [
    ("Apply: open the next applications in a browser (you check each one and press Submit)", ["apply"]),
    ("Apply to one job from its link (any employer's own site)", ["link"]),
    ("Find new jobs (Workday employers can take several minutes)", ["fetch"]),
    ("Score new jobs against my resume (needs an API key)", ["score"]),
    ("Draft cover letters for the best matches (needs an API key)", ["tailor"]),
    ("Show my list", ["list", "--limit", "30"]),
    ("Save the list as a spreadsheet", ["export"]),
    ("Add or change my API key", ["key"]),
    ("Answer the standard application questions (once; they are filled in for you afterwards)", ["answers"]),
]


def cmd_menu(args, ask=input) -> None:
    """A numbered menu, for running the tool without typing commands."""
    while True:
        db = store()
        counts = db.counts()
        db.db.close()
        print("\n=== Job Hunt ===")
        saved = Answers(ROOT)
        print(f"Ready to apply: {counts.get('drafted', 0) + counts.get('scored', 0)}   "
              f"New, not scored yet: {counts.get('new', 0)}   Applied: {counts.get('applied', 0)}"
              + ("" if config.load_api_key() else "   (no API key saved)"))
        print(f"Standard answers saved: {len(saved.standard)} of {len(SLOTS)}, plus {len(saved.learned)} remembered from forms")
        for number, (label, _) in enumerate(MENU, 1):
            print(f"  {number}. {label}")
        print("  0. Close")
        choice = ask("Type a number and press Enter: ").strip()
        if choice in ("0", "q", ""):
            return
        if not choice.isdigit() or not 1 <= int(choice) <= len(MENU):
            print("Please type one of the numbers shown.")
            continue
        print()
        main(MENU[int(choice) - 1][1])


def first_time_questions(args, ask) -> None:
    if not Answers(ROOT).reviewed:
        print("Before your first application: a few standard questions, asked once.\n")
        cmd_answers(args, ask)
        print()


def cmd_link(args, ask=input) -> None:
    """Apply to a job on any employer's site: open its link, fill what can be filled, remember your answers."""
    from .apply import run_session
    url = (args.url or ask("Paste the link to the job and press Enter: ")).strip()
    try:
        job = sources.link_job(url)
    except ValueError:
        raise ConfigError("That is not a web link. It should start with https://") from None
    # Drafts prepared for this exact link (in the chat, say) sit in a folder named after it.
    folder = ROOT / "data" / "materials" / re.sub(r"[^A-Za-z0-9.-]+", "_", job.id)
    drafted, score, verdict = None, None, "Added by you from a link."
    try:
        drafted = json.loads((folder / "application.json").read_text(encoding="utf-8"))
        known = drafted.get("job", {})
        job = sources.link_job(url, known.get("title", ""), known.get("company", ""), known.get("location", ""))
        score, verdict = drafted.get("score"), drafted.get("verdict", verdict)
    except (OSError, ValueError):
        title = ask("What is the job title? (press Enter to skip): ").strip()
        job = sources.link_job(url, title)
    db = store()
    row = db.add_link(job, score, verdict)
    if drafted and row["status"] == "scored":
        db.set_drafted(job.id, folder.relative_to(ROOT))
        row = db.find(job.id)[0]
    first_time_questions(args, ask)
    run_session(db, config.load_settings(), config.load_profile(), ask=ask, only=[row])


def cmd_apply(args, ask=input) -> None:
    from .apply import run_session
    first_time_questions(args, ask)
    run_session(store(), config.load_settings(), config.load_profile(), limit=args.limit)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m jobhunt", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, func, help):
        p = sub.add_parser(name, help=help)
        p.set_defaults(func=func)
        return p

    add("init", cmd_init, "create config.toml and profile.toml from the examples")
    add("companies", cmd_companies, "list boards, or look companies up and add them").add_argument("names", nargs="*")
    add("fetch", cmd_fetch, "pull open jobs from every board and keep the ones matching your search")
    p = add("score", cmd_score, "rate each new job against your resume")
    p.add_argument("--no-llm", action="store_true", help="keyword scoring, no API key needed")
    p.add_argument("--limit", type=int, default=500)
    add("tailor", cmd_tailor, "draft a cover letter and talking points for the best matches").add_argument(
        "--limit", type=int, default=20)
    p = add("list", cmd_list, "show tracked jobs, best score first")
    p.add_argument("--status", choices=["new", "scored", "drafted", "applied", "skipped"])
    p.add_argument("--limit", type=int, default=50)
    p = add("show", cmd_show, "details for one job")
    p.add_argument("job")
    p.add_argument("--full", action="store_true", help="include the posting text")
    add("skip", cmd_skip, "drop a job from the queue").add_argument("job")
    add("apply", cmd_apply, "open each drafted job, prefill the form, and wait for you to submit").add_argument(
        "--limit", type=int, default=None)
    add("link", cmd_link, "apply to a job on any employer's site, given its link").add_argument("url", nargs="?")
    add("export", cmd_export, "write the tracker to data/tracker.csv")
    add("key", cmd_key, "save your Claude API key on this computer")
    add("answers", cmd_answers, "answer the standard application questions once, to be filled in on later forms")
    add("menu", cmd_menu, "a numbered menu, for running everything without typing commands")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # a job title with an unusual character must not crash a Windows console
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except ConfigError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130
    except BrokenPipeError:
        sys.stderr.close()  # output was piped into something like `head` that stopped reading
    return 0
