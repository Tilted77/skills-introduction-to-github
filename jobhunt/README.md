# jobhunt

Finds open jobs that fit you, scores them against your resume, drafts a cover letter for the good ones,
and fills in the application form. You read each form, finish it, and press Submit yourself.

It never submits anything on its own.

## How it works

| Step | Command | What happens |
|---|---|---|
| 1 | `fetch` | Reads the public job feeds of the companies in `companies.txt` and keeps postings that match your titles and locations. |
| 2 | `score` | Claude rates each new posting 0-100 against your resume. Anything under your threshold is dropped. |
| 3 | `tailor` | For the best matches, Claude drafts a cover letter, resume bullets to lead with, and a list of things to check. |
| 4 | `apply` | Opens each form in a browser window, fills your details, attaches your resume and cover letter, and waits for you. |

Jobs come from Greenhouse, Lever, Ashby and Workday, the systems many employers use for their careers pages.
LinkedIn and Indeed are not used: they forbid automation and restrict accounts that try it.

## Windows: the easy way

1. Press the Windows key, type `PowerShell`, press Enter.
2. Paste this line and press Enter:

   ```
   irm https://raw.githubusercontent.com/Tilted77/skills-introduction-to-github/claude/happy-einstein-n3qja8/jobhunt/install.ps1 | iex
   ```

It installs Python if needed, downloads the tool into a `jobhunt` folder in your user folder, asks for
your Claude API key, and puts a **Job Hunt** shortcut on your desktop. Double-click the shortcut for a
numbered menu: apply, find new jobs, score, draft, show the list.

If a file named `jobhunt-personal.zip` (your profile, search settings, resume and drafts) is in your
Downloads folder, the installer copies those into place. Running the line again later updates the tool
and keeps your files.

The key is saved in `api_key.txt` inside the `jobhunt` folder. Keep that file private.

## Setup by hand (once)

You need Python 3.11 or newer.

```bash
cd jobhunt
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
playwright install chromium
python -m jobhunt init
```

Then:

1. Put your resume in this folder as `resume.pdf`.
2. Edit `profile.toml`: your name, email, phone, links.
3. Edit `config.toml`: the job titles and locations you want.
4. Edit `companies.txt`: the starter list is tech companies. To add employers in your field:

   ```bash
   python -m jobhunt companies spotify duolingo
   ```

   The name is the one in the company's careers-page URL (`jobs.lever.co/spotify` is `spotify`).

   Many large employers, hospitals and universities use Workday. Their careers address contains
   `myworkdayjobs.com`; paste the whole address to add one:

   ```bash
   python -m jobhunt companies https://osu.wd1.myworkdayjobs.com/OSUCareers
   ```
5. Get a Claude API key from https://platform.claude.com (Settings, then API keys) and save it:

   ```bash
   python -m jobhunt key
   ```

   It is stored in `api_key.txt` in this folder. Setting the `ANTHROPIC_API_KEY` environment variable works too.

## Daily use

```bash
python -m jobhunt fetch
python -m jobhunt score
python -m jobhunt tailor
python -m jobhunt apply
```

During `apply`, each job gets a browser tab. Fields the tool filled are outlined in green, required
fields it left for you in orange. Finish the form, press Submit, then answer in the terminal:

- `a` you submitted it
- `f` fill the page now showing (for forms with several pages, and for Workday)
- `s` skip this job for good
- `l` leave it in the queue for later
- `q` stop for now

`python -m jobhunt menu` offers the same steps as a numbered menu.

### A job you found yourself

For a job on an employer's own site (found on Indeed, LinkedIn or anywhere else), give the tool its link:

```bash
python -m jobhunt link https://careers.example.com/jobs/12345
```

It opens the page in the same browser. Sign in if the site asks, open the application form, then press
`f` in the terminal to fill the page, and again on each new page. The job is added to your tracker and the
answers you give are remembered like any other. The tool does not apply on Indeed or LinkedIn themselves.

Other commands:

```bash
python -m jobhunt list                 # everything tracked, best score first
python -m jobhunt list --status scored
python -m jobhunt show stripe:8172510  # one job: score, reasons, links
python -m jobhunt skip stripe:8172510
python -m jobhunt export               # data/tracker.csv, opens in Excel or Google Sheets
```

Before `apply`, you can edit any draft in `data/materials/<job>/cover_letter.txt`. The edited file is what gets used.

## Standard questions

Most applications ask the same things: work authorization, sponsorship, relocation, your address and
school, and the voluntary demographic questions. You answer them once and the tool fills them in from
then on, whether the form uses a text box, a dropdown or multiple choice.

- The first time you choose Apply, the tool asks the standard questions. Press Enter to keep an answer,
  type a new one, or skip any you would rather answer on each form. `python -m jobhunt answers` (or the
  menu) reopens the list.
- When you mark an application as submitted, the tool remembers the other short answers you gave on that
  form and reuses them when the same question appears again. Long written answers are not remembered.
- A question about another country ("authorized to work in Canada?") is never answered from your US
  answer, a yes/no answer is never guessed from a loosely similar option, and a consent or agreement box
  is never ticked for you.

Your answers are kept in `answers.json` in this folder, on your computer only.

## What the form filler does and does not do

It fills: name, email, phone, LinkedIn, GitHub, website, current company and title, resume upload,
cover letter, and every question you have a saved answer for (see Standard questions).

It leaves for you: the city or location picker, consent boxes, date pickers, written questions
specific to one employer, and any question it has no saved answer for or cannot match with confidence.
The terminal lists the required fields it could detect; check the form itself for the rest.
Captchas appear when you press Submit and are yours to solve.

One role is tracked once per company even if it is posted for several offices, so you are not
queued to apply to the same job twice.

## Workday employers

Workday works differently from the other three, in two ways.

**Reading jobs is slow.** Workday pauses anyone who asks too fast, so the tool asks about once a
second and waits when told to. The first `fetch` can take several minutes. If Workday keeps
refusing, the tool stops reading that site, says it was paused, and continues from the same place
the next time you run `fetch`. Later runs are quick, because the tool remembers what it has read
and stops at the first page of familiar postings.
Only postings from the last 30 days are read: beyond that Workday does not give a date.

**Applying needs an account with each employer.** `apply` opens the job page and stops. Press
Apply, sign in or create your account, and when the form appears press `f` in the terminal to
fill that page. Press `f` again on each new page. The browser remembers your sign-in for next time.
Workday also offers its own "Autofill with Resume" option on the first screen.

## Without an API key

`python -m jobhunt score --no-llm` scores by counting the `keywords` from `config.toml` in each posting.
`apply` then works without drafts: it fills your details and attaches your resume. `tailor` needs a key.

## Cost and privacy

- Scoring and tailoring send your resume text and the job posting to the Claude API, billed to your key.
  As a rough estimate at current list prices for the default model: about 2 cents per job scored and
  5 cents per application tailored. `fetch` filters by title and location first, so only matching jobs are scored.
  Change the model under `[scoring]` in `config.toml`.
- `config.toml`, `profile.toml`, `api_key.txt`, `answers.json`, `resume.*`, `data/` and `browser-profile/` are in `.gitignore`.
  Git will not upload them. Do not remove those lines if this repository is public.
- `apply` stops at `daily_limit` applications a day (default 25). Fewer, better-matched applications get more replies.

## Tests

```bash
python -m unittest discover tests
```
