# ACE - Assignment & Coursework Engine

UAlberta uses Canvas and I got tired of clicking through every course to find slides, due dates and announcements. ACE downloads all of it to my laptop, pulls the text out of the PDFs/slides/docs, and puts it in a searchable SQLite db. Then I can query it from the terminal, a small REST API, or straight from Claude through an MCP server.

> There's also a Go version in [`go/`](go/README.md) that runs in Docker with Postgres, syncs on a schedule by itself, tracks what changed (new files, moved deadlines, stuff getting graded) and has an API + MCP for AI agents. That's the one I leave running.

## What it syncs

- files (PDF, PPTX, DOCX, code, text)
- pages + syllabus
- assignments, quizzes and discussions with due dates **and whether I submitted them** (todo / submitted / graded / missing / excused)
- calendar events the profs post (exams, labs, office hours)
- planner to-dos (ungraded discussions, pages with to-do dates, my own notes)
- announcements
- modules (as an outline of the course)

Re-running `ace sync` only grabs things that changed since last time.

A lot of profs hide the Files or Pages tab, which makes Canvas return 403/404 for the normal file list. ACE gets around that by collecting every file and page linked from modules, assignments, announcements and the syllabus and downloading those one by one. Anything that's still locked or unpublished gets counted as "no access" at the end.

Everything is saved per course:

```
data/courses/
  CMPUT 201/
    files/            the actual pdfs, slides, etc.
    assignments/      one .md per assignment (with due date + link)
    announcements/    named by date so they sort
    pages/            course pages + syllabus
    modules/          outline of each module
```

## Layout

```
src/ace/
  canvas_client.py   talks to the Canvas API (auth, pagination, rate limits)
  extract.py         text extraction for pdf / pptx / docx / html
  storage.py         sqlite + FTS5 full text search
  sync.py            pulls everything from canvas into the db
  drive.py           google drive api client
  drive_push.py      uploads the course folders to drive without duplicates
  google_auth.py     google sign in (ace drive login)
  deadlines.py       turns assignments/events/planner items into calendar rows + works out status
  service.py         queries shared by the cli, api and mcp server
  ics.py             .ics export for calendar apps
  api.py             REST API (FastAPI)
  mcp_server.py      MCP tools for Claude
  cli.py             `ace` command
```

## Setup

Needs Python 3.11+.

```bash
python -m venv .venv
.venv\Scripts\activate        # mac/linux: source .venv/bin/activate
pip install -e ".[dev]"
copy .env.example .env        # mac/linux: cp .env.example .env
```

Fill in `.env`:

- `CANVAS_BASE_URL` - the Canvas address you log into
- `CANVAS_TOKEN` - Canvas > Account > Settings > **+ New Access Token**

`.env` is gitignored, don't commit your token.

## Usage

```bash
ace sync                  # download / refresh everything
ace sync --course 12345   # just one course
ace courses               # list courses + what got downloaded for each
ace due                   # what's due in the next 14 days (--days 30, --course cmput201, --all)
ace missing               # past due and not submitted
ace ics                   # write ace.ics with all deadlines + events
ace search "midterm"      # results grouped by course (--course to filter)
ace serve                 # API docs at http://127.0.0.1:8000/docs
ace sync --drive          # sync, then upload anything new to Google Drive
ace watch                 # keep checking Canvas every 30 min and push new stuff to Drive
```

Anywhere it asks for a course you can use the code (`cmput201`, `"CMPUT 201"`), part of the name, or the id.

### Google Drive

ACE can copy everything it downloads into a folder in your Google Drive, laid out the same way as `data/courses/`:

```
My Drive/
  ACE/
    CMPUT 201/
      files/          lecture slides etc. with their real names
      assignments/
      announcements/
      ...
```

It never uploads the same thing twice:

- each upload is remembered (Canvas id + md5 of the file) in the db, so unchanged files are skipped without even asking Drive
- each Drive file is tagged with its Canvas id, so if you lose the db (new laptop) it finds the old uploads instead of making copies
- if a prof updates a file on Canvas, the Drive copy gets **updated in place** (same link), not duplicated
- if a prof uploads the exact same file twice, it only goes up once (same content in the same folder = already there)

ACE only asks for the `drive.file` permission, so it can only see and touch the files it uploaded itself, not the rest of your Drive.

#### One time setup (about 10 min)

You need your own Google "OAuth client" so ACE can sign in as you. It's free.

1. Go to https://console.cloud.google.com/ and make a new project (top left project picker > **New project**, call it `ace`).
2. **APIs & Services > Library**, search **Google Drive API**, click **Enable**.
3. **APIs & Services > OAuth consent screen** (now called **Google Auth Platform**). Click **Get started**:
   - app name `ace`, your email as support + contact email
   - audience: **External**
   - then under **Audience** add your own Gmail as a **test user**
4. **Clients > Create client**, type **Desktop app**, name it `ace`. Copy the **Client ID** and **Client secret**.
5. Put them in `.env`:
   ```
   GOOGLE_CLIENT_ID=1234-abc.apps.googleusercontent.com
   GOOGLE_CLIENT_SECRET=GOCSPX-...
   ```
6. Sign in once:
   ```bash
   ace drive login
   ```
   A browser tab opens. Google will say the app isn't verified, that's fine since it's your own app: **Continue**. The token is saved to `data/google_token.json` (gitignored, keep it private).
7. Upload:
   ```bash
   ace drive push
   ```

> While the app is in "Testing" mode Google expires the sign in after 7 days and you'd have to `ace drive login` again. To stop that, go to **Audience** and click **Publish app**. Because ACE only uses `drive.file` there's no Google review needed.

Options:

```bash
ace drive push --files-only   # just the real files, skip the .md notes
ace drive push --recheck      # check every file against Drive again (re-uploads stuff you deleted there)
```

`DRIVE_FOLDER` in `.env` changes the folder name (default `ACE`).

#### Getting new files automatically

When a prof uploads something, the next sync downloads it and the push sends it to Drive. Two ways to have that happen by itself:

**Leave it running** (easiest):

```bash
ace watch              # every 30 min
ace watch --every 15   # every 15 min
```

Each round prints what changed, like `uploaded CMPUT 201/files/Lecture 7.pdf`. If the wifi drops it just tries again next round. Ctrl+C stops it.

**Windows Task Scheduler** (runs even if you forget, no window open). In a terminal, change the path to where your `ace` folder is:

```bat
schtasks /create /tn "ACE sync" /sc hourly /tr "cmd /c cd /d C:\path\to\ace && .venv\Scripts\ace.exe sync --drive >> data\ace.log 2>&1"
```

It runs every hour while you're logged in, output goes to `data\ace.log`. Remove it with `schtasks /delete /tn "ACE sync"`. (mac/linux: same idea with `crontab -e`.)

### Adding deadlines to your calendar

Run `ace ics` and import `ace.ics` (Google Calendar: Settings > Import & export > Import). Deadlines show as 30 min blocks ending at the due time with a reminder the day before, and anything already submitted is marked "(done)". Re-importing updates the same events instead of making duplicates.

### REST API

`ace serve`, then everything is documented at http://127.0.0.1:8000/docs. The main ones:

| endpoint | what it gives you |
|---|---|
| `GET /courses` | courses + how much content each has |
| `GET /courses/{course}/overview` | syllabus, modules, upcoming + missing work, recent announcements |
| `GET /deadlines?days=14&course=&include_done=false` | upcoming deadlines with status |
| `GET /deadlines/missing` | overdue work |
| `GET /calendar?start=2026-11-01&end=2026-12-15` | deadlines + events in a date range |
| `GET /calendar.ics` | same thing as an iCalendar file |
| `GET /search?q=&course=` | full text search |
| `GET /documents/{id}` | full text of one file/page/assignment |

All times are UTC (ISO 8601).

### Using it with Claude Desktop

Run this and follow what it prints, it fills in the right paths for your machine:

```bash
ace mcp-config
```

Then restart Claude Desktop (fully quit it from the tray). Claude gets these tools:

- `list_courses`, `course_overview`
- `upcoming_deadlines`, `missing_work`, `calendar`
- `search_course_content`, `list_documents`, `get_document` (reads long PDFs in chunks)

and three prompts you can pick from the + menu: **study_plan**, **quiz_me**, **explain_assignment**.

Things to ask it: "what do I have due this week?", "make me a study plan for my CMPUT 201 midterm", "quiz me on pointers using the lecture slides".

## Tests

```bash
pytest
```

The tests fake the Canvas and Google Drive APIs so they run without a token or internet.

## TODO

- semantic search with embeddings
- ~~auto sync on a schedule~~ done in the go version
- push straight to Google Calendar instead of importing a file
- ~~upload to google drive~~ done (`ace drive push`, `ace watch`)
- web UI
