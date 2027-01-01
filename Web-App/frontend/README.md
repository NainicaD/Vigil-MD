# Vigil MD: front end

The website for Vigil MD: **search** for a medical device, company or FDA product code,
open its **device page** to see what FDA adverse-event reports and recalls say about it, and
ask the **assistant** (a chat panel on every page). The assistant only reports what FDA data
says; it never gives medical advice or judges whether a device is safe.

Built to the front-end handover of 2026-11-09, against its draft API. The result is a
**static build** (`dist/`: HTML, JS, CSS). There is no Node server at runtime; the API serves
`dist/` in one container. Docker, the web server, Cloud Run, login, the API and the model are
handled separately.

## Contents

1. [Requirements](#requirements)
2. [Install and run with example data](#install-and-run-with-example-data)
3. [Build](#build)
4. [Settings](#settings)
5. [Run against a local API](#run-against-a-local-api)
6. [Checks](#checks)
7. [Pages](#pages)
8. [Example data (mock mode)](#example-data-mock-mode)
9. [API contract used](#api-contract-used)
10. [Rules the code follows](#rules-the-code-follows)
11. [Code layout](#code-layout)
12. [Notes for the API and hosting team](#notes-for-the-api-and-hosting-team)
13. [Handover checklist](#handover-checklist)

## Requirements

- **Node 22** (pinned in `.nvmrc` and `engines` in `package.json`). Check with `node --version`.
  `.npmrc` has `engine-strict=true`, so npm refuses to install on another Node version.
  On Windows: `winget install --id OpenJS.NodeJS.22 -e`.
- Nothing else: no API, database or cloud login is needed in mock mode.

## Install and run with example data

From `Web-App/frontend/`:

```bash
npm ci                    # installs the exact versions in package-lock.json
cp .env.example .env      # PowerShell: Copy-Item .env.example .env
npm run dev               # open http://localhost:5173
```

`.env.example` has `VITE_USE_MOCKS=true`, so the site answers from the example files in
`src/mocks/` and the header shows an **Example data** badge. Saved changes appear in the
browser straight away. After changing `.env`, stop the server (Ctrl+C) and start it again.

## Build

```bash
npm ci && npm run build   # type check + static build into dist/
npm run preview           # serve dist/ at http://localhost:4173 to check it
```

Settings are read **at build time**. A build made without `VITE_USE_MOCKS=true` contains no
mock code or example data and calls the API at `VITE_API_BASE_URL` (default `/api`).

## Settings

In `.env` (copy of `.env.example`), `.env.local`, or the environment of the build:

| Variable | Default | Meaning |
|---|---|---|
| `VITE_API_BASE_URL` | `/api` | API address. The default is the same origin that serves the site. No other address is written in the code. |
| `VITE_USE_MOCKS` | not set (off) | Exactly `true` = answer from `src/mocks/`; anything else = call the API. |
| `DEV_API_PROXY` | empty | `npm run dev` only, never in the build: forward `/api` to a local API, e.g. `http://127.0.0.1:8000`. |

A request that gets no answer within **30 seconds** is abandoned; a PDF or Excel download
waits **60 seconds**, as long as Cloud Run lets a request run (see `src/config.ts`).

## Run against a local API

When the API exists, run it locally (e.g. on port 8000), then in `.env`:

```
VITE_USE_MOCKS=false
VITE_API_BASE_URL=/api
DEV_API_PROXY=http://127.0.0.1:8000
```

and restart `npm run dev`. The browser keeps talking to `localhost:5173/api/...`, and the
dev server forwards those requests to the API, so no CORS setup is needed.

## Checks

```bash
npm run lint        # ESLint
npm run typecheck   # TypeScript
npm test            # Vitest (jsdom), 233 tests (2026-12-05)
npm run build       # must also pass
```

ESLint also blocks, as errors: `console` calls (questions can contain health details),
`localStorage` / `sessionStorage` (with or without `window.`; the two exceptions, both in this
tab's `sessionStorage`, are the log-in session in `src/auth/authStore.ts` and the light/dark
choice in `src/lib/themeStore.ts`), and `dangerouslySetInnerHTML` (no raw HTML from responses).

## Pages

| Page | Address | What it shows |
|---|---|---|
| Search | `/` (`/?q=…`) | A search box. Searches 300 ms after typing stops, from 2 characters. Results grouped as Devices / Companies / Product codes (then up to 5 premarket approvals, PMA, linking to their PMA pages), each with its title, company and its count from each FDA source, labelled (**MAUDE** reports, **Recalls**, **Enforcement**; a legend under the list says what each source is), in the API's order. An API without `recalls`/`enforcement` shows MAUDE only. Each result also says in words whether it was recalled (**Recall still going on** / **Past recalls only** / **No recalls found**, from the API's `open_recalls`; an open recall in bold, no colour); an API without `open_recalls` shows no tag. Above the list, a **summary by source** (the API's `summary`): "What these 10 results hold, by source": MAUDE adverse-event reports per kind of result (devices, companies, product codes; not added together), FDA device recalls and FDA enforcement reports (each counted once); not shown when the API sends no summary. A result opens its device page. No results: *"Nothing found. Try the brand name, the company or the 3-letter product code."* Logged in: in the empty box, a **Recent searches** list shows the last 5 searches a result was opened from (each once; click, or arrow keys and Enter; Escape closes). It is read from `GET /api/history` once per login and kept in memory only; nothing is shown or kept for visitors. |
| Device page | `/device/<kind>/<entity_id>` | Under the name, an **At a glance** box (the API's `status`, all records, filters do not apply) for readers who know nothing about recalls: "Has this device been recalled?" (Yes, and N still going on / Yes, but all finished / No recalls found in the FDA data we hold, with FDA's class in plain words) and "Have people reported problems with it?" (report total, years, deaths, injuries, malfunctions), then what this means (a recall covers certain models or batches; a report is not proof; ask a doctor or the seller, FDA's recall database) and, folded, FDA's terms. Neutral style, no colour or icon, never "safe". Then a **summary by source** (the API's `source_summary`): "What this device holds, by source" (with filters: "What matches the filters …"): MAUDE adverse-event reports, FDA device recalls, FDA enforcement reports. Name, company, product codes; total reports with the API's `counts_note` beside them; reports by event type; reports per year (bars, plus a table by event type); top device and patient problems and the "no patient harm reported" count; recalls in the API's order (newest first) with class, date, status, reason and more details; sources and data date. `found: false`: a note that there is no data. Unknown entry: "Page not found". Failure: the service message and **Try again**. |
| Recalls (recall finder) | `/recalls` (`?category=…&class=…&page=…`) | Every recall across all devices. A filter bar (category, class, status, years, text in product/firm/reason, manufacturer picked from the search box's manufacturer hits, 3-letter product code) kept in the address, so a shared link shows the same results; "Clear filters" resets. The count ("1,284 recalls match"), a table of 50 per page (newest first) and **Download PDF** / **Download Excel** for exactly what the filters select. Over the PDF limit (1,000) the PDF button is off and says why; Excel stays available up to 30,000 rows (over that it is off too, with "Narrow the filters"), and above 10,000 rows a hint says the file is large and can take up to a minute. |
| Premarket section (device page) | `/device/<kind>/<entity_id>` | "Premarket approval and clearance", after Recalls, when the API sends `premarket` (hidden when it is null or missing). A device: the PMA / 510(k) / HDE / De Novo numbers of its GUDID records; a product code or company: its PMAs. A PMA shows its decision, date, supplement count, applicant and the supplements the device's records name, and links to its PMA page; every kind with an FDA page links to the FDA database (new tab). The API's note is always shown (no PMA ≠ unapproved; approved ≠ free of problems). Filters do not change it. |
| PMA page | `/pma/<number>` | One premarket approval: device name, applicant, generic name; the original approval (decision, date, product code, supplement count, latest supplement) with an FDA link and the note that an approval is not a safety rating; the site's devices whose GUDID records cite it (links to their pages); every decision, original first, then supplements newest first, each with type, reason and an FDA link. "PMA not found" for a number the data does not hold. Decision codes FDA documents are spelled out ("Approved (APPR)"); others (e.g. OK30) are shown as written. |
| Downloads | recall finder, device page, search | **Download PDF** / **Download Excel**, off while a file is made ("Preparing file…"). The file is fetched (not a plain link), so an error from the API (413 too many rows, 429 too many downloads, 503) shows as its `text` next to the buttons. The device page has the same filter bar (plus event type for the report counts) above its cards; with filters it shows the filtered data, the same the file holds. The search page shows two sets under the results when there are hits: **This list of results** (the list with each result's counts) and **All records of these results** (one sheet or section per FDA source: the newest 50 recalls of each result, their enforcement records, the newest 50 MAUDE reports of each device result). |
| Assistant | panel on every page | Opened from the header ("Ask the assistant") or a device page's button. On a device page it sends that device as `entity` and says so; elsewhere `entity: null`, plus the last finished turn as `context` (short-term memory, one turn back: "any deaths?" then "DreamStation" works; when the answer used it, the question shows "About: … (from your previous question)"). Conversation kept on screen for the session only; Clear or a reload drops it and the memory. Enter sends, Shift+Enter is a new line, Esc closes. Side panel on wide screens, full screen at 720 px and below. On a device or company page, once it has loaded, a card above the conversation offers to add the device and its company (when the company has a page) to the watchlist; it says when one is already there, and when a list is full (20 devices, 10 companies) that one must be removed on the Watchlist page first. Visitors who are not logged in get a "Log in" link instead. "Not now" hides it for that page until a reload (in memory only). |
| Log in | `/login` | Username and password (with **Show password**) and a **Forgot password?** link. Errors show the API's text, e.g. *"Wrong username or password."* After logging in, goes back to the page the header's **Log in** link was clicked on. |
| Forgot password | `/forgot-password` | Username, recovery code (dashes, spaces and lower case accepted), new password and confirmation, checked before sending. A wrong username or code: *"Wrong username or recovery code."* On success the new recovery code is shown once (as after sign-up), then **Continue to log in**. Below the form, what to do without a code (a new account; the password cannot be reset). Logged in: goes to the History page. |
| Create an account | `/register` | Username (3–20 letters, numbers, `.` `_` `-`), optional full name, password (8+ characters) and confirmation. The form is checked before sending, with the same rules as the API, and the first problem is focused. A new account is logged in straight away, and its **recovery code** is shown once before going on: what it is for (the only way back in after a forgotten password; there is no e-mail reset), **Copy**, **Download as a text file**, how to keep it, that each code works once and that a new one can be made on the History page; **Continue** stays off until *"I have saved my recovery code"* is ticked. The code is kept in memory only. Above the form, one line on what an account keeps (questions, answers, pages and searches; private; deleted after 15 days); the History page shows the full notice. |
| History | `/history` | Logged in: what is kept (questions with answers, device pages, searches; only you see it; deleted after 15 days), then **Questions you asked** (with **Show the answer** and **Ask again**), **Device pages you opened** and **Searches you used**, newest first, each page or search once. **Account**: **Make a new recovery code** (asks for the password; the new code is shown once; an account without a code is asked to make one) and **Change password** (current, new, confirmation; this tab stays logged in with the new token, other log-ins end). **Delete my history…** asks for confirmation; **Delete my account** asks for the password, then logs out. Logged out: *"Log in to see the questions you asked and the pages you opened."* |

**Accounts.** The header shows **Log in**, or *"Signed in as …"* and **Log out**. The token and
the user's name are kept in this tab's `sessionStorage`: a reload keeps you logged in, closing
the tab logs you out (a browser that restores tabs after a restart can restore it too), and the
session always ends when the token expires (60 minutes by default). After a reload the token is
checked once with `GET /api/auth/me`; if the API rejects it (account deleted, token no longer
valid) you are logged out. Questions and the chat are still kept in memory only. The trade-off
against the earlier memory-only token: a script running on the page could read the token while
it is valid ([`ISSUES.md`](../../ISSUES.md)). Nothing on the site requires logging in; an
account only adds the History page. The notice text is in `src/auth/privacy.ts`.
In mock mode accounts last until reload, and one example account exists:
**demo** / **password123**.

Assistant replies, by `status` (handover §5):

| status | Shown |
|---|---|
| `answered` | All sections, in the order received (a medical refusal, if present, comes first) |
| `refused` | The refusal text only |
| `help`, `scope`, `unclear`, `budget` | The text |
| `need_device` | The text; the cursor goes back into the question box |
| `not_found` | The text and a link to the search page |
| `ambiguous` | The whole text, and one button per `search.matches` entry; a click sends the same question with `{entity_type: match.type, entity_id: match.id}` |
| `error` | The text and a **Try again** button (same question, same entity) |
| `glossary`, `ranking_scope` | The text (a fixed definition; or a question back when a ranking's device type or company is not known) |
| `ranking` | The heading and the rows in order from `ranking.rows` (`RankingSection`): each row a link to its device, company or product code page, or for a recall ranking's years and firms to the recall finder with the ranking's filters (`lib/answerLinks.ts`, built from kinds and ids, never from text); rows without a page (companies counted by their devices) are plain. A recall ranking the finder can show exactly (`ranking.finder`) gets **Open these recalls in the recall finder**. The note section follows. Without `ranking` data: the text |
| `recall_list` | The text (the count, companies, categories or classes, the newest recalls) and **Open these recalls in the recall finder** with the same filters (`recall_list.finder`), or **Open the device page** when one device's recalls were counted |
| a `compare` section (in `answered`) | `CompareSection`: one table (entries as linked column headings, facts as rows; scrolls sideways inside its box on a narrow screen, row labels stay in view), then the "X has more … than Y" lines and the notes. Without `table` data: the text |
| HTTP error with `{status, text}` (e.g. 429 rate limit) | That `text`, as given, and **Try again** |
| no answer in 30 s / network failure | *"Can't reach the service, please try again."* and **Try again** |

While an answer is awaited the reply shows *"Looking this up…"* and a second question can't be
sent.

## Example data (mock mode)

`src/mocks/` holds placeholder responses in the contract's shapes. The devices, companies and
numbers are **fictional** (AcmeAir CPAP, Example Medical Inc., …); the fixed texts (refusal,
help, disclaimer, UDI note) are the chatbot's own. **Replace them with the real example
responses from the development dataset when they arrive**: drop the files in, keeping the
folder layout below. Entity files are matched on `entity.type` + `entity.id` inside each
file, so file names don't matter.

```
src/mocks/
├── search.json          GET /api/search: all hits; mock search filters them by the words typed
├── entities/*.json      GET /api/entity/<kind>/<id>
├── answers/*.json       POST /api/answer, one per case below
└── mockApi.ts           answers from these files, with small delays to show loading states
```

The example set covers long data (very long names and recall reasons, 600-character report
excerpts, one containing `<script>`) and missing data (null fields, 0 reports, no recalls, an
entry with `found: false`).

**Questions to try** (answers are picked by keywords, first match wins):

| Ask | Reply |
|---|---|
| Was the AcmeAir CPAP recalled, and why? | `answered` |
| Any deaths for the AcmeAir CPAP? Should I stop using it? | `answered`, refusal first |
| Should I stop using it? | `refused` |
| What can you do? | `help` |
| Write me a poem | `scope` |
| asdf | `unclear` |
| How many deaths were reported? | `need_device` |
| Recalls for xyz | `not_found` |
| How many reports for acme pumps? | `ambiguous` (choice buttons) |
| What do reports say about the GlucoSense insulin system? | `answered`, long, with `<script>` in an excerpt |
| Was the Acme Infusion Pump recalled? | `answered`, no reports |
| AcmeAir vs Acme Infusion vs nebulizer vs ZZZ | `answered`, comparison with a `note` |
| mock budget / mock error | `budget` / `error` |
| mock offline | network failure |

On the AcmeAir CPAP, Acme GlucoSense and Acme Infusion Pump pages, questions get that device's
answer; on the other pages they get the AcmeAir answer (the mocks have no answers for them).
**Search** for `acme`, `example` or `zzz` to see every kind of result and entry.

## API contract used

From the handover (section 2). Field names are fixed; types are in `src/api/types.ts`; every
call goes through `src/api/client.ts`.

| Call | Request | Used for |
|---|---|---|
| `GET {base}/search?q=<text>&limit=10` | | Search page (devices, companies, product codes, and up to 5 PMAs in `pma`, listed after them) |
| `GET {base}/pma/<number>` | the number URL-encoded | PMA page |
| `GET {base}/entity/<kind>/<entity_id>` | `kind`: `device`, `manufacturer`, `product_code`; both parts URL-encoded (`dev:…` → `dev%3A…`) | Device page |
| `POST {base}/answer` | `{"question": "...", "entity": null}` or `{"question": "...", "entity": {"entity_type": "...", "entity_id": "..."}}`; without a page entity, plus `"context": {"previous_question", "previous_status", "entity"}` from the last finished turn when there is one | Assistant |
| `GET {base}/recalls?<filters>&page=1` | filters as in `src/api/export.ts` | Recall finder |
| `GET {base}/export/entity/<kind>/<id>?format=json&<filters>` | | Device page with filters |
| `GET {base}/export/recalls\|entity/…\|search\|records?format=pdf\|xlsx&…` | the same filters (search, records: `q`) | Download buttons (a file, saved through an object URL) |

Errors: HTTP 404 → "Page not found" on a device page. Any other error whose JSON body has a
`text` (the API sends `{status, text}` for 429 rate limit, 413 budget and 503 data down) → that
text, as given. Network failure, other errors, an unreadable response or no response in 30 s →
*"Can't reach the service, please try again."* Questions are limited to 1,000 characters, the
API's limit (`MAX_QUESTION_LENGTH`).

## Rules the code follows

From handover sections 4 and 7:

- **The bot's text is shown as given:** sections in the order received, never reworded,
  shortened or reordered. `SafeText` turns only `**bold**`, `*italic*` and `- ` list lines
  into formatting; everything else, including `<script>`, HTML, links and headings in report
  excerpts, shows as plain text. No raw HTML is ever inserted (and ESLint forbids it).
- **The medical refusal** is shown first and unchanged, as a neutral note, never as an error.
- **The footer** (disclaimer, UDI note, sources with the data date) is always shown.
- **No judgement in the UI:** no safe/unsafe labels, ratings, scores, or rankings by safety;
  the assistant's top lists rank report and recall counts only, say that counts are reports,
  not failure rates, and use the same neutral style as the rest of the page; search
  cards show kind, title, company, their count per FDA source and FDA's recall status in words; one neutral accent colour, no red or
  green. Device-page numbers are always called **reports**, with `counts_note` beside them.
- **Suggested questions:** an empty chat shows the API's starters (`GET /api/suggestions`, for a
  device page about its entry) as buttons under "You can ask, for example:"; the newest reply
  shows its `suggestions` as buttons. A click sends that question with its own entry (never the
  page's: a comparison has none) and `suggested: true`; buttons are plain text and disabled while
  an answer is awaited. Without suggestions (an error, an older API) the panel works as before.
- **Assistant width:** on screens wider than 840px a tab in the middle of the assistant's left
  edge (‹ / ›) switches between the normal panel (420px) and half the screen
  (`chat-panel-wide`); the page
  beside it narrows. Kept in memory like the panel's open state (normal again after a reload),
  so nothing is stored in the browser. Hidden on phones, where the panel is full screen.
- **Privacy:** no analytics, trackers or third-party scripts; questions are kept in memory
  only (not in `localStorage`, cookies or the address) and never logged; the browser talks
  only to our API.
- **Accessibility:** labelled inputs and buttons, keyboard use (skip link, focus outlines, Esc
  closes the assistant, focus moves into and out of it), live regions for loading and
  results, the year chart also as a table, layout down to 360 px wide, light and dark mode
  (the computer's setting until the header button is used; that choice is kept in this tab's
  `sessionStorage` as the word `light` or `dark`, so a reload keeps it and a new tab starts
  from the computer's setting again).

## Code layout

```
Web-App/frontend/
├── .env.example  .nvmrc  .npmrc  .gitignore  package.json  package-lock.json
├── index.html  vite.config.ts  tsconfig.json  eslint.config.js
└── src/
    ├── main.tsx, App.tsx       entry point; routes: /, /device/:kind/:entityId, /recalls, /pma/:pmaNumber
    ├── config.ts               build-time settings (API base URL, mocks, 30 s / 60 s download timeout)
    ├── routes.ts               page addresses
    ├── styles.css              all styles (colour tokens for light and dark mode)
    ├── api/
    │   ├── types.ts            the contract's shapes
    │   ├── client.ts           the only code that calls the API (timeout, errors, mock switch)
    │   ├── export.ts           filters, export addresses, download and save (recall finder, exports)
    │   └── errors.ts           "Can't reach the service…", not found, cancelled
    ├── chat/                   the assistant conversation (in memory) and the device-page entity
    ├── hooks/                  useSearch, useEntity (with filters), useRecalls, useRecentSearches, useDebouncedValue
    ├── lib/                    formatting, safe-text parsing, status rules, data date, premarket (FDA links, decision names)
    ├── components/
    │   ├── SafeText.tsx        safe rendering of the bot's text
    │   ├── SearchResults.tsx
    │   ├── Layout.tsx          header (assistant toggle), page, panel, footer
    │   ├── chat/               ChatPanel, BotReply (status table), ChatToggle
    │   ├── device/             ReportCounts, YearChart, ProblemsList, RecallsList, PremarketList, DataSources
    │   └── export/             FilterBar, DownloadButtons, export.css
    ├── pages/                  SearchPage, DevicePage, RecallsPage, PmaPage
    ├── mocks/                  example data and the mock API (mockRecalls.ts: example recalls, a placeholder file)
    └── test/setup.ts           test setup (jsdom matchers)
```

Tests sit next to the code they test (`*.test.ts(x)`).

## Notes for the API and hosting team

1. **Page addresses:** the site uses normal paths (`/device/device/dev%3A…`). When such a page
   is opened or reloaded directly, the server must answer with `index.html` (a single-page app
   fallback) for any path that isn't `/api/...` or a file in `dist/`. Assets are referenced from
   the site root (`/assets/...`), so the site must be served at `/`.
2. **Unknown entity:** the device page treats HTTP 404 as "Page not found" and
   `found: false` as "no data for this entry". Please confirm which one the API returns for an
   id it doesn't know.
3. **Kinds:** the device page calls `/api/entity/` for all three kinds (`device`,
   `manufacturer`, `product_code`), because search results of every kind open a page.
4. **Null fields:** the front end accepts `null` for `subtitle`, `reports`, `deaths`,
   `injuries`, `product_codes`, `counts_note`, `no_harm_reports` and every recall field.
5. **Site footer wording:** "Vigil MD shows what FDA adverse-event reports and recalls say. It
   does not give medical advice." Please confirm or replace it.

## Handover checklist

| Item | Where |
|---|---|
| `npm ci && npm run build` works on a clean copy and outputs `dist/` | [Build](#build) |
| API address only via `VITE_API_BASE_URL`; mocks via `VITE_USE_MOCKS`; `.env.example` | [Settings](#settings) |
| Search, device page and chat work fully in mock mode | [Example data](#example-data-mock-mode) |
| All statuses in section 5 handled; ambiguous choices clickable | [Pages](#pages), `ChatPanel.test.tsx` |
| Footer, disclaimer, UDI note and sources always shown; no judgement wording, ratings or danger colours | [Rules](#rules-the-code-follows) |
| Safe Markdown rendering (test included); no raw HTML from responses | `SafeText.test.tsx`, ESLint rule |
| No secrets, no analytics, no storage of questions | [Rules](#rules-the-code-follows), ESLint rules |
| Works at phone width and by keyboard | Checked by hand in the browser (2026-11-09) |
| README; lint and tests pass | this file, [Checks](#checks) |
