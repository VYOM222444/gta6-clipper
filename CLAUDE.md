# GTA6 Clipper — Project Guide for Claude Code

Read this whole file at the start of every session. Update it at the end of every session
with what changed (new files, decisions, known issues).

## 1. What this project is

An automated system that finds trending GTA 6 content, picks the best moments from other
creators' videos, turns them into vertical Shorts, and learns from results. GTA 6 launched
on Nov 19, 2026. The owner is Vyom, a Class 11 student building this solo around school and
JEE prep, so the system must run on its own and stay cheap and simple.

Principle: lean build-measure-learn. Ship the smallest working version first, then improve.

## 2. Hard constraints

- **Free only.** YouTube Data API (10,000 units/day), Gemini API free tier, GitHub Actions
  free minutes, free Colab. No paid APIs, no paid hosting.
- **The owner's laptop is a 32-bit machine with 2 GB RAM.** Nothing runs locally. Everything
  runs on GitHub Actions or Google Colab. Never suggest installing tools locally.
- **The owner usually runs Claude Code from the Claude app on an iPhone 13 Pro.** Keep
  instructions short and phone-friendly. Steps that need a bigger screen (Google Cloud
  console clicks, uploading files, running Colab notebooks) happen on the laptop's browser:
  say clearly when a step is better done on the laptop.
- **Secrets** live in GitHub Secrets only: `YOUTUBE_API_KEY`, `GEMINI_API_KEY`,
  `GOOGLE_SERVICE_ACCOUNT_JSON`. Never print, log, commit or hard-code keys.
- **Gemini quota is very limited.** As of Nov 2026 the free Flash models allow only about
  20 requests/day per project; Flash-Lite models allow more (reported ~500/day). Google no
  longer publishes exact numbers: check AI Studio for the real limits. Budget (in
  `config/settings.json`): ~15 calls/day for the Watcher on Flash, ~5 kept for retries;
  bulk tagging (Researcher) on Flash-Lite. Always filter with free signals first (Scout,
  Tracker, Signals) and send Gemini only the top candidates, ideally only short windows
  around a signal, not whole videos. Ask for 3–5 moments per call. Count every call and stop
  cleanly before the cap. Read limits from config, never assume.
- **GitHub Actions minutes:** the repo is PUBLIC since 2026-11-26, so standard GitHub-hosted
  runners are free and unlimited (no 2,000-minute cap). Still never commit secrets, cookies,
  tokens or notebook outputs: everything in the repo and its history is visible to anyone.
- **YouTube downloads may be blocked on GitHub's servers.** Downloading (yt-dlp, including
  chat replays and audio) and video rendering run in Colab if GitHub is blocked.

## 3. Channels (brands)

All content is clipped from other creators. One clip goes to exactly ONE brand, which posts
it on its YouTube (owner uploads) + Instagram + Facebook (auto-posted via the Meta API by
`agents/post_social.py` once set up). Never the same clip on two brands.

| Brand | key | YouTube handle | Instagram |
|---|---|---|---|
| Wasted Again | wasted_again | @wastedagainclips | wastedagain.clips |
| Neon Wanted | neon_wanted | @neonwanted_clips | neonwanted.clips |
| Busted Again | busted_again | @bustedagainclips | bustedagain.clips (rename from missionfailed.clips) |
| Neon Getaway | neon_getaway | @neongetaway_clips | neongetaway.clips |
| Five Star Chaos | five_star_chaos | @fivestarchaos_clips | fivestarchaos.clips |

All brands post mixed content. Every clip gets a content-type tag:
`news`, `chaos`, `reaction`, `secret`, `tip`. Batch goal: 20 clips (4 per brand), scaled up
gradually.

## 4. Architecture

- **GitHub repo** (this one): all code, config, the Playbook, raw data CSVs.
- **GitHub Actions**: scheduled jobs (Scout, Tracker, Researcher data collection, Gemini calls).
- **Google Sheet "GTA6 Clipper"**: the human-readable dashboard.
  Sheet ID: `1hq8aaJVeoPyUzQv01V1zJwxAMYvVIee5fx1ri33el9E`
  Tabs: `Candidates`, `Tracker`, `Moments`, `Playbook`, `Batch`, `Posted`, `Research`,
  `Keywords`.
  Column layout of every tab lives in `lib/schema.py` (append new columns at the END only).
  Written via a Google service account (key in `GOOGLE_SERVICE_ACCOUNT_JSON`; sheet already
  shared with the service account as Editor). All sheet access goes through `lib/sheets.py`.
- **Raw snapshot log**: `data/snapshots.csv` (append-only, never overwrite rows). The sheet
  only gets a summary (one row per video, latest numbers + status).
- **Colab**: Fetcher (yt-dlp segment downloads), Renderer (ffmpeg), and Signals steps that
  need downloads if GitHub is blocked. Notebooks pull code from this repo. Colab signs in
  with the owner's own Google account (no service account needed there).
- **Claude in chat** (the owner's chat with Claude): reads the sheet, acts as Decider and
  Analyst, designs style templates, maintains Playbook rules.
- **Gemini**: watches videos from YouTube links (no download) and returns structured JSON.
- **Hugging Face**: source of free open models run inside Colab (Whisper for captions). Its
  hosted API is not free; don't use it.

Design rules:
1. One job per agent, one file (or small module) per agent.
2. Fixed input/output formats (documented below). Agents never call each other directly;
   they communicate through the sheet / CSV files.
3. Use AI only where judgment is needed. Everything else is plain Python.
4. Every agent can be re-run on its own and is safe to re-run (idempotent, skips done work).
5. Human checkpoint (decided 2026-11-17): batches are auto-approved
   (`settings.batch.auto_approve`), so the render runs without a click. Safety comes from
   the Gatekeeper + the owner glancing at every clip while uploading it to YouTube (skip
   anything wrong; "no" in `approved` stops a clip before rendering). Instagram auto-post
   (when built) only posts after a veto window.

## 5. The agents (in pipeline order)

The **Playbook** (`playbook/PLAYBOOK.md` + `playbook/rules.json`) is read by every agent.

1. **Researcher** — studies top GTA Shorts (videos, not channels) and writes the Playbook.
   Compares winners vs average Shorts (never winners alone). Funnel: ~500 Shorts metadata
   (free) → top 50 + 50 average deep-analyzed by Gemini (Flash-Lite) → stats summary →
   Playbook rules. Analyze blind first (no view counts given to Gemini), then join with numbers.
   Also records titles, hashtags and description styles of winners → SEO rules.
   Labels a Short winner/average/low only after it is 3–7 days old.
   *Built 2026-11-17 (`agents/researcher.py`, daily): collect -> analyze -> findings, see log.*
   **Fresh tier** (2026-11-19): also Shorts 0-72 h old ("what works right now"), ranked by
   views/hour vs Shorts of the same age, incl. Scout's Shorts; findings `research.now.*`
   (SHIFT = differs from the 7-day verdict); hot topic words feed Scout's ranking.
2. **Scout** — finds trending GTA 6 long videos, live-stream VODs and Shorts via the YouTube
   Data API. Ranks by views/hour and outlier score (views ÷ channel subscribers). Checks the
   Creator Watchlist (`config/watchlist.json`) for new uploads. Works with the Researcher via
   source mapping (link viral Shorts back to the long video they were clipped from) and a
   saturation check (skip moments already clipped many times). Output → `Candidates` tab.
   Search is expensive (100 units); stats lookups are cheap (1 unit per 50 videos).
   **Campaign lead scan:** scans video descriptions and channel "About" text for clipping
   campaign signs (keywords + link domains in `playbook/rules.json` → `campaign_lead`) and
   flags `campaign_lead` + the link. The owner verifies leads weekly and adds real campaigns
   to `watchlist.json` (rate + rules); Scout ranks campaign creators first.
3. **Tracker** — snapshots every tracked video every 6 hours. Computes age, velocity
   (views/hour since last snapshot), acceleration (velocity ratio), engagement, size-adjusted
   reach. Labels: `New` (<6h), `Rising`, `Breakout`, `Fading`, `Mature` (7 days, final label).
   Thresholds live in `playbook/rules.json`. Stops tracking after 7 days or 3 fading
   snapshots. Raw → `data/snapshots.csv`; summary → `Tracker` tab.
4. **Signals** — finds *where* in a candidate video the moments are, with zero Gemini calls:
   - **Chat spikes** (main signal for live-stream VODs): download the chat replay with
     yt-dlp (`--skip-download --write-subs --sub-langs live_chat`), count reaction messages
     ("LMAO", "💀", "CLIP IT", "NO WAY", "W", "😂"…) per 10-second window, flag windows far
     above the stream's baseline. Chat reacts ~20 s after the moment, so the search window
     starts ~30 s before the spike. Only works for live-stream VODs with chat replay.
   - **Loudness peaks** (fallback, any video): audio-only download, ffmpeg loudness per
     second, flag spikes (screams, hype). Runs in Colab.
   - **Most Replayed** peaks (via yt-dlp metadata, not always available) and timestamped
     comments ("3:45 💀").
   Output: candidate windows `{video_id, start, end, signal, strength}` → `Moments` (source
   `signal`). Word lists and thresholds live in `playbook/rules.json`.
5. **Watcher (Gemini)** — watches the top candidates by YouTube URL, limited to the Signals
   windows when available (whole video only for short videos with no signals). Returns
   moments: `{start, end, reason, content_type, style_tags, suggested_brand, has_promo}`,
   3–5 per call. Supports prompt-to-clip ("every police chase"). Skips sponsor/promo
   segments. Output → `Moments`.
6. **Gatekeeper** (`agents/gatekeeper.py`, after every Watcher run) — re-checks `ready`
   moments: rejected_leak (leak / pre-release words), rejected_blocklist (channel id or
   name in `config/blocklist.json`), rejected_used (Batch/Posted), rejected_duplicate
   (overlapping weaker moment of the same video), rejected_saturated (other Shorts that
   reference the source and share >= 2 keywords with the moment already have >= 20k views).
   Notes in Moments `saturation` / `gate_note`. Promo is gated by the Watcher.
7. **Decider** — automatic every evening (`agents/decider.py`, ~18:00 IST): picks ready
   moments (quality + Tracker label - age - partly-clipped), assigns ONE brand each
   (Python), writes hook / label / title / description / hashtags / ig_caption with one
   Gemini text call (fallback text if Gemini fails), validates and writes the `Batch` tab
   (auto-approved) + `batches/<date>.json`. Claude in chat can still make or fix a batch by
   hand (procedure below).
8. **Fetcher (Colab)** — downloads only the chosen segments (`yt-dlp --download-sections`)
   to Google Drive, one folder per brand.
9. **Renderer (Colab)** — Whisper word timestamps (model from Hugging Face), crop/reframe to
   9:16 (gameplay-aware; split-screen for streamer facecam), top title label, word-by-word
   captions with keyword highlights, hook text, creator credit, audio normalization, brand
   style template (`templates/<brand>.json`, versioned). Saves MP4 + a `.txt` with title/
   description/hashtags to Drive. Reuse code from OpenShorts (MIT license,
   github.com/mutonby/openshorts) for reframing and captions instead of writing from
   scratch; keep its license notice. PeakCut (MIT, open-sourced Nov 2026, unproven) is a
   possible second reference.
10. **Publisher (owner)** — reviews on iPhone, posts, adds trending sound in-app, credits
    the creator, logs the link in `Posted`.
11. **Analyst (Claude in chat)** — reads results at 24h and 7 days, compares brands, styles
    and YouTube vs Instagram, feeds lessons back to the Playbook.

## 6. Safety rules (enforce in code where possible)

- Prefer creators who allow clipping (clipping campaigns count as permission); respect the
  blocklist; follow each campaign's own rules and disclosure settings.
- Always credit the source creator in the description.
- Every clip must be transformed (hook text, captions, edits), never a raw repost. This also
  matters for YouTube's "reused content" monetization rule.
- No leaked or pre-release footage. No watermark removal.
- Never post the same clip on two brands.
- Music is added inside the apps, not baked into the video.

## 7. Repo layout

```
CLAUDE.md
requirements.txt            # pinned deps
requirements-signals.txt    # + yt-dlp[default] (Colab Signals notebook)
requirements-render.txt     # + yt-dlp[default] + faster-whisper (Colab Render notebook) [C]
playbook/PLAYBOOK.md        # human-readable rules
playbook/rules.json         # machine-readable thresholds/weights/word lists
config/settings.json        # quotas (incl. Gemini budget), schedules, search terms, sheet ID, brands
config/watchlist.json       # creators to check (+ campaign info)
config/blocklist.json       # creators/channels never to clip
lib/config.py               # load_settings / load_rules / load_watchlist / load_blocklist  [S1]
lib/schema.py               # column layout of every sheet tab                            [S1]
lib/sheets.py               # service-account login, ensure_tab, read/append/upsert (RAW)  [S1, A]
lib/youtube.py              # YouTube Data API client, per-run quota budget, key never logged [A]
agents/setup_sheet.py       # creates/repairs the 7 tabs (safe to re-run)                 [S1]
agents/scout.py             # searches (EN + Hindi + finished streams) -> Candidates      [A]
agents/tracker.py           # 6-hourly snapshots -> data/snapshots.csv + Tracker tab       [A]
agents/signals.py           # SIGNALS_MODE=api (GitHub: comments) / full (Colab: + chat, Most Replayed) [B1,B2]
agents/watcher.py           # Gemini on Signals windows / short videos -> Moments (ready/rejected_*) [B2]
agents/publish_batch.py     # batches/<date>.json -> Batch tab, validated                 [B2]
agents/decider.py           # automatic evening batch -> Batch tab + batches/<date>.json   [D]
.github/workflows/decider.yml       # scheduler ~18:00 IST + backup cron 12:53 UTC; guard; commits batch [D]
data/gemini_usage_decider.json      # Decider's own Gemini counter                         [D]
batches/<date>.json         # Decider output, pushed on branch batch/<date>               [B2]
agents/log_posts.py         # posts/<date>.json -> Posted tab; YouTube + Instagram + Facebook stats of our posts [P, IG]
posts/<date>.json           # links the owner posted, pushed on branch posts/<date>       [P]
lib/keywords.py             # trending phrases from Scout titles -> Keywords tab (Scout run) [L]
agents/gatekeeper.py        # leaks, blocklist, used, duplicates, saturation -> Moments gate_status [G]
.github/workflows/gatekeeper.yml    # started by the Watcher (chain) + manual             [G]
agents/researcher.py        # daily: GTA 6 Shorts 3-14 d old + fresh 0-72 h -> Research tab; Flash-Lite blind tags; findings -> Playbook tab [R]
data/gemini_usage_researcher.json # Researcher's own Gemini counter; committed by its workflow [R]
.github/workflows/researcher.yml    # daily 01:23 UTC (06:53 IST, all) + 11:23 UTC (16:53 IST, fresh only) + manual [R]
lib/gemini.py               # Gemini generateContent + YouTube windows, daily counter, model fallback [B2]
lib/edits.py                # editing pack: payoff/hits from audio, zooms, SFX, slow-mo replay, end cut, Demucs [E]
lib/render.py               # caption chunks, keyword highlight, .ass builder, ffmpeg command, post .txt [C]
agents/render_batch.py      # Fetcher + Renderer: approved Batch rows -> Drive mp4 + txt  [C]
templates/<brand>.json      # v1 style per brand: accent colour, fonts, sizes, positions  [C]
colab/render.ipynb          # evening Colab run: download + render approved clips        [C]
colab/signals.ipynb         # morning Colab run: chat spikes + Most Replayed (yt-dlp works there) [B2]
data/snapshots.csv          # append-only; committed by the Tracker workflow              [A]
data/gemini_usage.json      # Gemini calls per Pacific day; committed by the Watcher workflow [B2]
.github/workflows/setup-sheet.yml   # manual "Setup sheet" button                         [S1]
.github/workflows/scout.yml         # scheduler + backup cron :37/6h + manual; guard; starts Tracker [A, Rel]
.github/workflows/tracker.yml       # started by Scout + manual; commits snapshots.csv; starts Signals [A, Rel]
.github/workflows/signals.yml       # comments only; started by Tracker + manual; starts Watcher [B2, Rel]
.github/workflows/watcher.yml       # started by Signals + backup cron 12:47 UTC; guard; commits usage [B2, Rel]
tools/apps_script_trigger.gs        # Google Apps Script: reliable 6-hourly / daily starts   [Rel]
.github/workflows/publish-batch.yml # on push to batch/** branches                        [B2]
.github/workflows/log-posts.yml     # on posts/** pushes (main or posts/** branches)      [P]
.github/workflows/tests.yml         # runs pytest on every PR / push to main              [S1]
.github/workflows/social.yml        # started by Tracker + manual (dry run); Instagram + Facebook posts [IG]
agents/post_social.py       # rendered Batch rows -> Instagram Reel + Facebook Page Reel after veto window [IG]
lib/experiments.py          # our posts with vs without each skill -> Playbook experiments.*  [X]
LiveChat tab                # live chat reactions per 10 s, written by Apps Script pollLive  [Live]
lib/styles.py               # Style Learner measurements: cuts, zoom, shake, freeze, sound hits, frame grids [SL]
agents/style_learner.py     # Colab: top Shorts not yet studied -> Styles tab + Drive _styles/<date>/ grids [SL]
lib/stickers.py             # skill 'stickers': label pills, '?', arrows, hook emoji, GTA VI logo (Pillow + ffmpeg overlay) [STK]
lib/flashes.py              # red tint flash on reactions, white flash + whip blur on cuts (one overlay pass)     [REF8]
lib/newstyle.py             # ref8 style (8 Dec reference teardown): split 50/50, framing cuts, seam captions, Gemini graphics, checker [REF8]
tests/                              # pytest; tests/fakes.py = in-memory sheet fakes      [S1]
```

## 8. Build roadmap

- Phase 0 (Nov 14): keys, repo, sheet, this file. DONE.
- Phase 1 (Nov 15–18): S1 repo structure + sheet tabs + connection test (DONE);
  Chunk A = Scout (with campaign lead scan + Hindi search) + Tracker on a 6-hour schedule.
  Goal: collecting data at launch.
- Build is grouped in chunks: A (Scout + Tracker), B (Signals + Watcher + Decider
  handoff, after real launch data), C (Fetcher + Renderer in Colab + first template).
- Phase 2 (Nov 19–~25, chunks B and C): Signals (chat spikes first, loudness fallback), Watcher on Signals
  windows, Decider handoff (`Batch` tab), Fetcher + Renderer in Colab, one template.
  Post first clips.
- Phase 3: daily batches, Gatekeeper, 5 templates, gameplay reframing, split-screen.
- Phase 4: automated Researcher, Most Replayed + timestamped comments, source mapping +
  saturation check, our own virality score from Tracker data, sound effects library.
- Phase 5: Analyst loop, template versioning comparisons, YouTube auto-post via API
  (uploads from unverified API apps stay private until Google audits the app), scale to
  20-clip batches.

## 9. How to work in this repo

- One agent or feature per session. Keep sessions small.
- Run agents from the repo root as modules: `python -m agents.<name>`.
- Write tests for pure logic (scoring, labels, parsing). Mock API calls in tests
  (see `tests/fakes.py`). Run `python -m pytest -q`.
- Run the code to check it works before finishing. Explain any manual step the owner must
  do (clicks in Google Cloud, sharing the sheet) in plain, numbered steps.
- Ship via a branch + pull request; the owner merges from the GitHub app. Open every PR against
  `main` (no PRs stacked on other PR branches: once the bottom one is merged, the others merge into
  their old base branch and never reach main, as happened to #53, #54, #56).
- Log API quota usage per run.
- Keep dependencies minimal and pinned in `requirements.txt`.
- At the end of a session, update the "Status / log" section below.

## 10. Daily schedule (IST) and the Decider procedure

Automatic (since 2026-11-17 GitHub cron is only a backup; it skipped ~half the runs):
- **Pipeline chain** every ~6 h: Scout -> (dispatches) Tracker -> Signals (comments) ->
  Watcher -> Gatekeeper.
  Started by the Apps Script scheduler (`tools/apps_script_trigger.gs`, every 6 h) and by
  Scout's own backup cron (:37 every 6 h UTC). Guard job: a scheduled / scheduler start is
  skipped if the main job really ran < 5 h ago (Watcher < 2 h, Researcher < 20 h). The
  manual "Run workflow" button and chain starts always run.
- Watcher backup cron 12:47 UTC (18:17 IST). Researcher daily ~07:00 IST (scheduler) +
  backup cron 01:23 UTC; fresh-tier run 11:23 UTC (16:53 IST, cron, before the Decider). Gemini: Watcher 15 Flash calls/day + 30 Flash-Lite fallback calls/day
  (own counter `watcher:gemini-flash-lite-latest`), max 8 calls per run.
- Decider (today's batch) ~18:00 IST (scheduler `startDecider`) + backup cron 12:53 UTC.
  5 clips per brand every day from Nov 18 (owner's choice, no ramp; optional
  `batch.clips_per_brand_by_date` changes the number from a date on).
Owner: evening Colab render (~19:00+) + YouTube uploads; morning Colab signals (optional).
- **Daily skill scout** (scheduled Claude task, 08:47 IST): reads Playbook `alerts.new_trick`; when a
  viral trick we can't do yet is in the top 5, it notifies the owner (first day + every 3rd day) with
  example links. Owner sends 2-3 examples (render notebook cell 6 saves them to Drive `_examples`, or
  screen recordings) -> Claude builds the skill OFF -> owner tests it on real clips (cell 5
  `TEST_SKILLS`) -> approves -> switched on (`render.edits.experiments` = 1.0). To use a skill that
  is still OFF on one evening's real clips (posted as usual): cell 5 `USE_SKILLS = "deadair,memesfx"`.

**Reliable scheduler setup (once, on the laptop, ~10 min):**
1. GitHub > Settings > Developer settings > Fine-grained tokens > Generate: name
   `gta6-scheduler`, repository access "Only select" -> gta6-clipper, permissions:
   **Actions: Read and write** (nothing else). Copy it (never paste it in chat).
2. script.google.com > New project, name "GTA6 scheduler"; replace the code with
   `tools/apps_script_trigger.gs` from the repo.
3. Project Settings (gear) > Script properties > Add: `GH_TOKEN` = the token. Save.
4. Back in the editor, choose `installTriggers` > Run > allow access (Google warns that the
   app is unverified: Advanced > Go to project). Then run `startPipeline` once: the log
   must say `scout.yml: HTTP 204 (started)`.
5. Live-stream mode (optional, same project): paste the new `tools/apps_script_trigger.gs`, add
   Script property `YT_API_KEY` = the YouTube API key (Google Cloud > Credentials; never in chat),
   run `installTriggers` again (adds pollLive every 5 min), then run `pollLive` once: the log says
   "No GTA 6 stream live right now" or counts messages per stream.

**Manual Decider procedure (Claude in chat, only when the owner asks to make or fix a batch by
hand; normally `agents/decider.py` does this automatically):**
1. Read the sheet (Google Drive connector `read_file_content` on the sheet ID): `Moments`
   rows with `source=watcher` and `gate_status=ready`; `Batch` and `Posted` for what's used.
2. Pick the best moments (quality, freshness, Tracker label of the source video, variety
   of content types/creators). Target: one evening batch, up to 5 clips per brand
   (25/day, `settings.batch.clips_per_brand`).
   Use the `Keywords` tab (trend rising/new, updated in the last 12 h) for titles.
3. Assign each to exactly ONE brand, spreading content types across brands.
4. Write per clip: `hook_text` (<= 6 words, works muted), `title_label` (2–5 words, caps),
   `title` (search phrase first, <= 60 chars), `description` (line 1 what happens + "GTA 6",
   line 2 "🎥 Clip from @creator", then the disclaimer from rules.json), `hashtags`
   (#GTA6 #GTA6Shorts #Shorts + 1–2 topic tags), `creator_credit` (@handle or channel name),
   `ig_caption` (Instagram + Facebook: line 1 = keywords + what happens, <= 125 chars;
   line 2 "🎥 @creator"; disclaimer; hashtags). Follow PLAYBOOK.md.
5. Save `batches/<YYYY-MM-DD>.json` (format in `agents/publish_batch.py`), commit on a
   new branch `batch/<YYYY-MM-DD>` from main, push. The Publish batch workflow validates and
   writes the Batch tab; check its log for REJECTED lines and fix them.
6. Clips are auto-approved; tell the owner the batch is in and to run the Colab render.

**Instagram + Facebook auto-post setup (once, on the laptop, ~30-40 min; `agents/post_social.py`):**
1. Each brand's Instagram: Settings > Account type and tools > Switch to professional (Creator or
   Business). Turn OFF "share reels to Facebook" (the API posts to Facebook itself).
2. One Facebook Page per brand (facebook.com/pages/create), linked to that Instagram account
   (Page > Settings > Linked accounts > Instagram).
3. developers.facebook.com > My Apps > Create app (type Business). Add "Instagram" (API setup with
   Facebook login) and "Facebook Login for Business". The app can stay in Development mode (we
   only post to our own accounts).
4. Graph API Explorer: pick the app, "Get User Access Token" with pages_show_list,
   pages_read_engagement, pages_manage_posts, publish_video, instagram_basic,
   instagram_content_publish, business_management + (for our own views in the Posted tab)
   instagram_manage_insights, read_insights, pages_manage_engagement; tick all 5 Pages +
   Instagram accounts. (Whole setup works on an iPhone: Safari > aA > Request Desktop Website.)
5. Access Token Debugger: paste the token > "Extend Access Token" (long-lived).
6. Back in Explorer with that token: GET `me/accounts?fields=name,id,access_token,instagram_business_account`.
   Each Page's access_token does not expire.
7. GitHub > Settings > Secrets > Actions > New secret `META_TOKENS_JSON`: paste Meta's whole
   answer from step 6 as-is (from the first { to the last }); Pages are matched to brands by name
   (Page name must contain the brand name, e.g. "Wasted Again Clips"). The hand-written form
   `{"wasted_again": {"ig_user_id": ..., "page_id": ..., "token": ...}, ...}` still works. Never
   paste tokens in chat.
8. Google Drive: share the "GTA6 Clipper" folder with the service account email as Viewer.
9. Actions > Social post > Run workflow with "dry run" ticked: the log lists what would post.

**Logging posts:** YouTube posts are found automatically every 6 h (Tracker workflow ->
`log_posts stats` -> discover: our 5 channels' uploads matched to Batch rows by title, so keep
the title from the .txt). Only Instagram links (or a YouTube post whose title was changed a lot)
need pasting. **When the owner pastes post links:** write `posts/<YYYY-MM-DD>.json`
(format in `agents/log_posts.py`; one entry per clip per platform, URLs without tracking
params), commit on branch `posts/<YYYY-MM-DD>` from main, push. The Log posts workflow
fills the Posted tab; the Tracker workflow refreshes YouTube views of our posts every
6 h; checkpoints views_6h / 12h / 24h / 48h / 7d are frozen automatically (interpolated
between 6-hourly readings). Instagram + Facebook numbers come from the Meta API with the same
brand tokens (`log_posts.meta_stats`, same 6-hourly run): views / likes / comments / checkpoints
plus reach_now, shares_now, saves_now, avg_watch_s (watch time, seconds); hand-pasted Instagram
links are found by shortcode. Needs the 3 insight permissions in step 4; without them the log
says so and only likes/comments are filled. Meta's numbers can lag up to 48 h.

## 11. Status / log

- 2026-11-14: Repo created. Secrets `YOUTUBE_API_KEY` and `GEMINI_API_KEY` added. Google
  Sheet created. Instagram accounts created; YouTube: Wasted Again created, other 4 pending.
- 2026-11-15: Sheets + Drive APIs enabled; service account created; secret
  `GOOGLE_SERVICE_ACCOUNT_JSON` added; sheet shared with the service account as Editor.
  Decisions: keep the service-account plan (not CSV-only); Gemini budget set for the
  ~20/day free cap; Signals moved to Phase 2 with chat-spike + loudness detection (learned
  from 5 reference reels on GTA clipping tools); Scout gets a campaign lead scan; top title
  label added to clip format. Higgsfield and Hugging Face hosted API rejected (not free).
- 2026-11-15 (S1): Skeleton built: config files, `lib/config.py`, `lib/schema.py`,
  `lib/sheets.py`, `agents/setup_sheet.py`, 15 tests passing, workflows `setup-sheet.yml`
  (manual) and `tests.yml`. Pending: owner merges the PR and runs "Setup sheet" to confirm
  the live connection. Known: Gemini model names in `settings.json` are aliases
  (`gemini-flash-latest`, `gemini-flash-lite-latest`); verify in S4.
- 2026-11-15: "Setup sheet" run succeeded after the sheet was shared with
  `gta6-clipper@gta6-clipper-514714.iam.gserviceaccount.com`; all 7 tabs created.
- 2026-11-15 (Chunk A): Scout + Tracker built. Scout: 7 searches/run from
  `settings.youtube.searches` (5 English, "GTA 6 Hindi" with relevanceLanguage=hi,
  finished live streams via eventType=completed) + watchlist uploads; filters non-GTA-6,
  blocklist, < min_views, > 48h; leak titles kept as `blocked_leak`; score =
  views/hour x (1 + log10(1 + outlier capped at 10)) x watchlist/campaign boosts; top 50
  upserted to Candidates (found_at + status preserved). New Candidates columns: score,
  found_by, updated_at; new Tracker column: url. Tracker: snapshots all non-blocked
  candidates, ignores snapshots < 1h apart, labels New/Rising/Breakout/Steady/Fading/
  Mature/Gone, stops at 7 days or 3 slowdowns. Sheet writes are RAW and reads keep strings
  (ids starting with "-" stay text). Clearer "share the sheet" error. 42 tests passing.
  Quota: ~2,900 Scout + ~50 Tracker units/day. Actions use ~8 short runs/day.
  Not yet verified against the live API: owner merges the PR and runs Scout, then Tracker.
  Known: Mature final label (winner/average/low) not computed yet (Analyst/Researcher).
- 2026-11-15: Chunk A verified live: Scout found 291 videos, wrote top 50 (10 campaign
  leads, 711 units); Tracker saved 50 snapshots and committed snapshots.csv.
  Found in real data: GTA 5 streams hashtag-spamming #gta6 ranked #1, Russian titles.
- 2026-11-15 (Chunk B1): Scout now matches GTA 6 in the title text only (hashtags
  stripped; video tags ignored) and keeps only mostly Latin/Devanagari titles
  (`scout.allowed_scripts`). Tracker labels a single-snapshot video `Watching`.
  Signals built: picks top `signals.videos_per_run` live_vod/long candidates (skips
  shorts, Fading/Gone/Mature, done statuses, bad titles); yt-dlp (--skip-download,
  info json + live_chat, 240 s cap, partial files used) -> chat reaction spikes
  (reaction words, last letter may repeat; 10 s bins; >= 3x median and >= 5; window
  starts 30 s before) + Most Replayed peaks (>= 0.6, skip first 5%) ; YouTube
  commentThreads (1 unit) -> timestamp mentions (>= 2 within 10 s). Windows merged
  (15 s gap, max 90 s, x1.5 when 2+ signals agree), top 8 per video -> Moments
  (moment_id = videoid-start, source=signal, gate_status=pending). Candidate status ->
  signals_done / no_signals (only when yt-dlp got video info). Prints YTDLP_BLOCKED if
  YouTube refuses every yt-dlp call from GitHub (then chat/replay move to Colab).
  57 tests. Pending: first live run decides GitHub vs Colab for yt-dlp; then B2
  (Watcher + Decider handoff).
- 2026-11-15: First live Signals run: YouTube blocked yt-dlp on GitHub ("Sign in to confirm
  you're not a bot") for all 6 videos; comment timestamps still gave 5 moments (6 units).
  Owner's Colab test fetched video info fine -> yt-dlp work (chat, replay, Fetcher) runs in
  Colab.
- 2026-11-15 (Chunk B2): Signals split into modes: `api` on GitHub (comments only, status
  -> comments_done) and `full` in `colab/signals.ipynb` (yt-dlp with node JS runtime; owner's
  Google login via google.colab auth in `lib/sheets.get_client`; repo cloned with a read-only
  `GH_TOKEN` Colab secret). Watcher built: jobs = videos with pending signal windows (<= 5
  windows per call via videoMetadata start/endOffset) then long videos <= 20 min whole;
  Gemini returns segment-relative start/end (absolute answers detected), quality 1-10,
  standalone, promo, hook idea; clips fitted to 12-45 s; gate -> ready / rejected_promo /
  rejected_low (< 6) / rejected_context / rejected_used (within 20 s of Batch/Posted) /
  rejected_blocklist. Signal rows -> watched, candidate -> watched. Daily Gemini counter
  `data/gemini_usage.json` (Pacific date), budget 15/day split over 2 runs; models tried in
  order ["gemini-3.8-flash", "gemini-flash-latest"]. New Moments columns: quality,
  standalone, hook_idea, title, channel_title, url, watched_at. Batch handoff:
  `agents/publish_batch.py` + workflow on `batch/**` pushes; validation per clip. 76 tests.
  Pending: owner sets up Colab secrets (GH_TOKEN), first live Watcher run (model name,
  YouTube window support), first batch.
- 2026-11-15: First live Watcher run failed: Gemini didn't answer within 300 s on the first
  video (socket timeout crashed the run; 1 call counted). Fix: timeout -> GeminiError
  (video marked `watch_failed`, run continues), 420 s per call, mediaResolution LOW,
  whole-video limit 15 min, run stops starting new calls after 22 min, unbuffered logs.
- 2026-11-15: Second live Watcher run worked: model `gemini-3.8-flash` accepts YouTube
  windows; 7 calls -> 14 moments (12 ready) in 22 min (~3 min per call, sequential); one
  503 "high demand". Two Spanish videos slipped through (Latin script). Fixes: Gemini calls
  run in parallel waves (`watcher.parallel_calls` = 4); 500/503/timeouts are `Transient`
  -> one retry after 20 s, and the video is retried next run (not watch_failed); usage
  counter thread-safe. Scout/Signals/Watcher drop Spanish/Portuguese titles
  (`scout.foreign_chars`, 2+ `scout.foreign_words`; 'los' allowed for Los Santos) and
  Scout drops videos whose declared language isn't en/hi. 82 tests.
- 2026-11-15 (Chunk C): Fetcher + Renderer built as `agents/render_batch.py` (one Colab run,
  so the downloaded file never has to survive between sessions). Rows with approved=yes
  and render_status != done: yt-dlp `--download-sections *start-end` (<= 1080p, node JS
  runtime) -> faster-whisper word timestamps (model `settings.render.whisper_model`, GPU if
  available, VAD) -> `lib/render.py` .ass + ffmpeg: 1080x1920, blurred darkened background,
  gameplay zoomed 1.25x and centred, top title label (brand accent box), hook text over the
  video for 2.5 s, 3-word uppercase captions under the video with one keyword in the accent
  colour, "via @creator" credit, loudnorm -14 LUFS, x264 veryfast crf 20 -> Drive
  `<output_dir>/clips/<date>/<brand>/<batch_id>.mp4` + `.txt` (title, description, hashtags,
  source link). Batch columns added: output_path, rendered_at, template_version; statuses
  written with one batched update per clip (`sheets.set_values`). 5 brand templates v1
  (accents: Wasted Again FF3B30, Neon Wanted FF2BD6, Mission Failed (now Busted Again) FF9500, Neon Getaway
  00E5FF, Five Star Chaos FFD60A; fonts Anton + Poppins + Noto Sans Devanagari downloaded in
  Colab). Verified locally by rendering a test clip and checking frames. 95 tests.
  Not yet done: gameplay-aware reframing, split-screen facecam (Phase 3).
- 2026-11-15: All 5 YouTube channels created. Handles with dots were taken, so they use
  underscores. "Mission Failed" was rejected by YouTube as a channel name, so that brand is
  now **Busted Again** (key `busted_again`, @bustedagainclips, orange FF9500, fails and
  funny bugs); its Instagram should be renamed to bustedagain.clips.
- 2026-11-16: GitHub delayed or skipped several cron runs overnight (Scout 00:23 skipped,
  Watcher 04:00 never ran; others ran 15 min-4.5 h late). Fix: odd-minute schedules,
  Signals 4x/day, Watcher triggered by `workflow_run` after every Signals run plus 2 backup
  cron slots; `gemini.watcher.runs_per_day` = 4 -> max 4 calls per run so the budget is
  spread over the day (evening batch still gets fresh moments). Owner skipped the Gemini-limits and
  watchlist tasks (no time): keep budget 15/day (429s are handled); watchlist to be filled
  later from recurring Candidates channels.
- 2026-11-16: First test batch (5 clips, one per brand) published to the Batch tab and
  approved. First Colab render: downloads worked, Whisper failed on all 5 with "open() got
  an unexpected keyword argument 'metadata_errors'" (Colab's newer PyAV vs faster-whisper's
  decoder). Fix: `render_batch.load_audio` decodes audio with ffmpeg to 16 kHz float32 and
  passes the array to Whisper; failed rows keep fetch_status=done if the file was fetched.
- 2026-11-16: Second Colab run failed at the clone step: the last cell had `os.chdir`
  into the repo, so re-running "Run all" deleted the working directory before cloning
  (git exit 128), and CalledProcessError printed the token in the URL. Owner told to
  delete and regenerate the token. Notebook fix (both): chdir to /content first, pass the
  token as an http.extraHeader (never in the URL), capture output, clear error message.
- 2026-11-16: The fixed render notebook was overwritten on main by a "Created using Colab"
  commit (owner saved the old open notebook back to GitHub; it also contained run outputs
  with the v2 token, now revoked). Restored the fixed version and added
  `tests/test_notebooks.py` (no outputs, no tokens, safe clone cell) so this can't pass
  review again. Owner: never save notebooks back to GitHub from Colab.
- 2026-11-16: **First clips posted.** Owner rendered the 5 test clips (CPU; Colab GPU quota
  was used up) and posted all 5 on YouTube + Instagram (one per brand). Fixed token
  permissions (fine-grained token needed Contents: Read-only). Posts log built:
  `agents/log_posts.py` (log: posts/*.json -> Posted rows `<batch_id>-<platform>`, moment_id
  from Batch; stats: YouTube views/likes/comments now, views_24h and views_7d frozen by age,
  posted_at from YouTube publish time), `log-posts.yml`, stats step added to the Tracker
  workflow. Posted columns added: platform_id, views_now, likes_now, comments_now, stats_at.
  `posts/2026-11-16.json` holds the first 10 links. 102 tests.
- 2026-11-17 (decisions): reviewed a loophole list (strategy, SEO, editing). Owner chose:
  one batch/day, up to 25 clips (5 per brand); no Sheet approval (auto-approve, glance while
  uploading); YouTube stays manual with YouTube Studio scheduling (API uploads from an
  unaudited project stay private; audit not worth it now); one editing style for all
  brands, derived from what winning Shorts do (Researcher) — only the accent colour differs;
  learn from own Shorts at 6/12/24/48 h checkpoints; Facebook added (Instagram auto-share
  now, Meta API later); Kaggle render later (Colab is fine). Build plan, one PR each:
  1 launch pack, 2 Researcher (full, daily), 3 Gatekeeper + saturation, 4 auto-Decider
  (Gemini), 5 editing pack (from Researcher findings) + Demucs music removal, 6 Instagram +
  Facebook auto-post, 7 Kaggle render test, 8 smart crop + facecam split-screen.
- 2026-11-17 (PR 1, launch pack): Signals (api) re-checks comments of videos < 48 h old every
  6 h (Candidates.signals_at; new windows overlapping known moments are dropped; up to 12
  videos/run; Hindi/extra reaction words). Watcher: clip length per content type
  (`clip_length_seconds`), a too-short clip gets <= 3 s lead-in before the action then the
  rest after (no dead air first); "Gemini busy" retried once (watch_retry) then
  watch_failed; watch_failed videos are skipped for signal jobs too. Hook text moved above
  the title label (templates v2, `hook.y`). Batch: `ig_caption` column (validated, default
  built from title), auto-approve. Scout: keyword miner -> `Keywords` tab (phrase, score,
  videos, trend vs last run). Posted: views_6h/12h/48h added; checkpoints interpolated.
  `sheets.upsert_rows` now keeps columns a record doesn't mention (Scout no longer blanks
  Signals' columns, re-publishing a batch no longer blanks render columns).
- 2026-11-17 (PR 2, Researcher): `agents/researcher.py` + daily workflow (06:53 IST).
  collect: 6 queries x 2 orders (viewCount, relevance), Shorts (videoDuration=short, <= 180 s,
  GTA 6 title) published 3-14 days ago (~1,200 units); score = log10 views + up to 0.5 for
  views/subscribers; labels per day's cohort: winner top 15%, average 30-70th pct, low
  bottom 30%, above = rest -> `Research` tab (new columns channel_title, subscribers,
  published_at, collected_at, score, features, model, credits). analyze: up to 20 winners
  + 20 average not yet tagged, youngest first; Gemini Flash-Lite (models
  ["gemini-3.8-flash-lite", "gemini-flash-lite-latest"], 45/day, own counter
  `data/gemini_usage_researcher.json`) tags BLIND: hook type, text in first second, payoff
  second, title label, caption style/position/colour, layout, facecam, zooms, cuts, slow-mo,
  freeze, replay, shake, SFX (riser/impact/whoosh/scratch/meme/ding), music, voiceover,
  emoji, loop ending, pace, content type, topic, language. findings (last 7 days, >= 8
  per group): winners vs average shares/medians, DO / AVOID when >= 15 points apart; SEO
  (title length, emoji, question, caps, hashtag count, hashtags/phrases winners use more);
  most-clipped creators (@handles in winners' descriptions -> watchlist ideas); today's
  winning topics -> `Playbook` tab rows `research.<section>.<key>`. Claude reads them for
  PLAYBOOK.md + the editing pack (PR 5). Not verified live yet: model name for Flash-Lite,
  whether Flash-Lite accepts YouTube URLs. 122 tests.
- 2026-11-17 (health check after merging PR 1 + 2): Researcher live run OK (433 Shorts found,
  322 GTA 6 Shorts kept: 49 winner / 128 average; `gemini-flash-lite-latest` works with
  YouTube URLs; `gemini-3.8-flash-lite` doesn't exist). Problems found: (1) Watcher produced
  0 moments for 2 days: gemini-3.8-flash answered 503 "high demand" to almost every call,
  each 503 + its retry was counted (15/15 used for nothing), and a per-minute 429 (free
  tier: 5 requests/min for Flash) was treated as "daily budget used". (2) GitHub ran only
  ~half the scheduled jobs in 48 h (Scout 4/8, Tracker 4/8, Signals 2/8), hours late.
  (3) Researcher analysed winners first, so the budget ran out before enough average
  Shorts were tagged (14 vs 5).
- 2026-11-17 (PR 3, reliability): `lib/gemini.py`: a 503 moves the request to the next
  model (Watcher models ["gemini-3.8-flash", "gemini-flash-lite-latest"]); if all are busy,
  wait `retry_wait_seconds` (45) and go through the list once more; 503s, 404s and per-minute
  429s are refunded (not counted); per-minute 429 waits Google's "retry in Xs" (<= 60 s) and
  retries once; client-side pacing `requests_per_minute` (Watcher 5, Researcher 10) shared by
  threads; daily 429 still stops (BudgetReached). Researcher: alternates winner/average,
  budget 100/day, models ["gemini-flash-lite-latest"]. Workflows: chain Scout -> Tracker ->
  Signals -> Watcher via workflow_dispatch from the previous job (GITHUB_TOKEN dispatch is
  allowed to start workflows); cron kept only for Scout (backup), Watcher (12:47 UTC) and
  Researcher; guard jobs; Apps Script scheduler. Actions minutes estimate: ~4 chains/day
  (~8 min) + Watcher (~25 min/day) + Researcher (~12 min/day) ≈ 1,350 min/month; skipped
  guard runs ~1 min each. 130 tests.
- 2026-11-17 (after PR 3 merge): first chain run via the Apps Script scheduler worked end to
  end: Scout -> Tracker -> Signals (12 videos, 4 windows) -> Watcher (4 calls, all answered by
  Flash-Lite because Flash was busy; 8 moments, 7 ready).
- 2026-11-17 (PR 4, Gatekeeper): `agents/gatekeeper.py` + `gatekeeper.yml` (chained after the
  Watcher). Simple gates (leak words `gatekeeper.leak_words` in source title / what happens,
  blocklist by id or name, used within 20 s of Batch/Posted), duplicates (>= 50% overlap of
  the shorter clip -> keep higher quality), saturation: per source video one
  `search_snippets` (part=snippet, videoDuration=short, q "<creator> GTA 6", published after
  the source; 100 units) + stats (1 unit); keep Shorts that reference the source (video id or
  creator name in title/description); cache top 15 in Candidates `sat_shorts` (JSON id/views/
  text) + `sat_checked_at`, refresh after 12 h, max 6 searches/run (budget 700 units/run).
  A moment is saturated if a cached Short shares >= 2 keywords with reason + hook idea + tags
  and has >= 20k views. Gemini client: per-model budgets (`model_budgets`); Watcher Flash-Lite
  fallback 30/day of its own, max 8 calls per run (GitHub minutes). Captions: strong profanity
  / slurs (English + Hindi, `rules.captions.mask_words`, `word*` = prefix) masked in burned-in
  captions ("f******"). Open decision for the owner: make the repo public for unlimited
  Actions minutes (then raise the Watcher budget). 138 tests.
- 2026-11-17 (PR 5, auto-Decider): `agents/decider.py` + `decider.yml` + Apps Script
  `startDecider` (daily 18:00 IST). Pick: ready watcher moments <= 48 h old, score = quality
  + Tracker label bonus (Breakout 1.5, Rising 1, Fading -1...) - 0.03/h after 6 h - 0.5 per
  "N Shorts already show it"; max 2 per video, 3 per creator. Assign: per-brand target from
  the ramp; best clip -> brand with most free slots, preferring brands without that content
  type / creator. Text: one Gemini call (models Flash -> Flash-Lite, own budget 4/day,
  counter `data/gemini_usage_decider.json`) with rising Keywords (last 12 h) + Researcher SEO
  DO-rules; `finish_clip` enforces limits (hook <= 6 words, label 2-5 caps words, title
  starts with GTA 6 and <= 60 chars, base + <= 2 clean topic hashtags, description with
  credit + disclaimer, ig_caption). Re-runs top up today's batch (`start_index` in
  publish_batch). Creator credit = channel name (handles not known yet). Gemini: no
  mediaResolution for text-only calls. Owner must re-paste the Apps Script and run
  installTriggers again to add startDecider. 146 tests.
- 2026-11-19 (Researcher fresh tier): new mode `fresh` (also part of `all`): Shorts 0-72 h old
  from 4 searches (`researcher.fresh.searches`, ~400 units) + Scout's own Shorts (Candidates
  kind=short, free); score = log10(views/hour) + channel-size bonus, labelled within age
  buckets 0-6/6-24/24-48/48-72 h (small buckets merged) -> Research `fresh_label`
  (rising / fresh_average / fresh_low / fresh_above), `views_per_hour`, `fresh_at`; the settled
  `label`/`score` are never touched, and analysed features are reused when the Short settles.
  Up to 10 rising + 10 fresh_average analysed per run. Findings (last 72 h, >= 6 per group,
  20-point difference) -> Playbook `research.now.<section>.<key>`; "SHIFT (7-day: X)" when the
  verdict differs from the 7-day one; `research.now.topics.word:<w>` = topic words rising Shorts
  use much more -> Scout x1.3 (`scout.topic_boost`, found_by "+hot topic"). Gemini tags now
  include `music_type` (phonk, hype_edm, ...; never the song title) and `cuts_on_beat` (for PR 5
  beat-sync). Decider's prompt gets the "now" SEO rules first. Workflow: second cron 11:23 UTC
  runs job `research-fresh` (no guard; named differently so the morning guard is unaffected);
  manual input mode=fresh. Budget: ~1,700 YouTube units/day, up to 80 Flash-Lite calls/day.
  155 tests.
- 2026-11-19 (Colab GPU fix): first render of the 24-clip batch failed on the Colab GPU
  ("libcublas.so.12 is not found": Whisper loads on the GPU, crashes when it transcribes).
  `agents/render_batch.py`: `Transcriber` preloads the pip CUDA libs (`preload_cuda_libs`), and
  if transcribing fails with a GPU/CUDA error it reloads Whisper on the CPU once and carries on
  (`is_gpu_error`); other errors still fail the clip. `colab/render.ipynb` cell 2 installs
  `nvidia-cublas-cu12 nvidia-cudnn-cu12` only when `nvidia-smi` finds a GPU. With a GPU the
  clip downloads, not Whisper, are the slow part; CPU still works (~1-2 min per clip).
  160 tests. Not verified on a real Colab GPU yet: check the first run's log line
  "CUDA libraries preloaded" / "Whisper 'small' on GPU/CPU".
- 2026-11-19 (editing pack): `lib/edits.py` + render_batch. Per clip: loudness analysis finds the
  payoff second (loudest 0.5 s after 1 s) and hits (sudden loudness jumps); plan = punch-in
  zooms (x1.12 for 0.7 s on hits + payoff, max 4, gameplay only so labels/captions stay still),
  impact SFX on the payoff, whoosh before zooms, optional slow-mo replay (payoff -1.2..+0.8 s at
  0.5x appended, second impact inside it), optional end 1.5 s after the payoff (min 8 s).
  SFX generated with ffmpeg lavfi (no files). Second ffmpeg pass only when replay/SFX are on;
  if it fails the plain clip is kept. Which effects: Playbook `research.now.*` > `research.*`
  > `settings.render.edits` defaults (zoom/impact/whoosh on, replay/end-cut/music removal off).
  Music removal: Demucs two-stem (voice kept, rest x0.3), off by default, notebook installs it
  only when on. "Beat sync" = zooms on the clip's own hits (music is added later in the apps).
  `template_version` records the edits (e.g. "2+zoom2,impact,whoosh"). Notebook: `MAX_CLIPS = 3`
  in the last cell for the first test (env CLIPPER_MAX_CLIPS); set 0 after. Checked with real
  ffmpeg on a synthetic clip (payoff/hits found, zoom visible, replay length right). 165 tests.
- 2026-11-19 (notebook fix): render notebook cell 2 crashed on a CPU runtime
  (`FileNotFoundError: nvidia-smi`, my bug in the GPU-library check). Now `shutil.which('nvidia-smi')`;
  test guards it. Lesson: never call GPU tools directly in notebook cells; test the cell logic
  on a machine without a GPU.
- 2026-11-19 (first editing-pack test, 3 clips on Colab CPU): 1 rendered; 2026-11-18-04 failed in
  ffmpeg pass 1 ("... [v] matches no streams / Error initializing complex filters"), -01 failed
  as before (download refused, skipped on purpose). Likely cause: zooms used `scale` with a time
  variable (`eval=frame`, `t`), which Colab's older ffmpeg (4.4) may not support; only clips with
  zooms are affected. Fix: zooms are now an overlay of a constant zoomed copy with
  `enable=between(t,..)` (`edits.zoom_chain`, basic filters only); render_batch retries a clip
  without zooms if ffmpeg still fails, and failed rows keep the start AND end of ffmpeg's error.
  Tested on 3 source shapes + frame check. 166 tests. Lesson: Colab's ffmpeg is older than the
  dev box's: prefer basic filters.
- 2026-11-19 (real cause of clip 04): ffmpeg said "Stream specifier ':v' ... matches no streams":
  the source file had NO video stream (stale/partial/audio-only file kept in the Colab work dir
  from an earlier run; the zoom was never the problem). `probe` now raises if there is no video;
  render_one deletes such a file and downloads again once, else fails with "bad download".
- 2026-11-19 (clip 04 again): even a fresh download of 2026-11-18-04 (video v8z3imeVPCk) has no video
  stream (probably only audio formats offered to yt-dlp for that video; -01 is refused outright).
  yt-dlp FORMAT now requires a video stream in every fallback, and on this failure the run prints
  how many video formats yt-dlp sees + its last message. Owner: skip clips that keep failing.
- 2026-11-23 (YouTube bot check in Colab): render run failed on all 3 clips with "Sign in to confirm
  you're not a bot" (YouTube now blocks Colab's IP too, sometimes). render_batch stops at the first
  bot block without marking anything failed (retried next run) and tells the owner to restart the
  runtime (new IP). Optional cookies: if Drive `GTA6 Clipper/cookies.txt` exists, both notebooks copy
  it and yt-dlp uses `--cookies` (export from a SPARE Google account, never the brand channels'
  account; the file is a login, never commit or share it). Render notebook MAX_CLIPS back to 0.
  167 tests. Clip 2026-11-18-04 had no video stream earlier; -01/-04 should be set approved=no.
- 2026-11-24 (style from winners): owner: no fixed template; every element only if winners use it;
  captions were missing in the Colab clips and text looked boring; hooks were weak. `lib/style.py`:
  the Researcher's findings step writes Playbook `style.*` rows from 7-day winners + rising fresh
  Shorts vs average: title_label / hook_text / caption_keyword_color on if >= 50% of winners use it
  (or >= 30% and 15 points more than average); captions judged only on winners WITH speech (none /
  word_by_word / phrase, position = most common); layout = most common (fill = centre crop, blur,
  black); hook_kind + hook_words + `style.hook_examples` (real winning hook texts). Not enough data
  -> `settings.render.style_defaults`. New Gemini tags: `hook_text_on_screen` (exact text),
  `hook_text_kind` (question/bold_claim/reaction/warning/number_or_list/pov/none). Renderer prints
  "Style (from winners)" with the reasons; captions pop in (scale bounce), one line only (font
  shrinks to fit, WrapStyle 2); hook pops too; label/hook/captions hidden when winners don't use
  them; template_version gets "|<style tag>". Decider prompt: hook must be specific to the clip,
  in the winning hook kind, with winning examples. Debug: each clip saves a 540px frame (middle of
  the first caption) + its .ass to Drive `GTA6 Clipper/_debug/<day>/` (Claude can read these via
  the Drive connector). Captions-missing cause still unknown (local renders show them): check the
  _debug frame of the next run. 174 tests.
- 2026-11-24 (winners = breakouts): owner chose to judge a Short against its OWN channel's normal
  views (option B), not raw views or subscribers. `lib/baselines.py`: per channel, latest 30
  uploads (playlistItems 1 unit + videos 1 unit) -> settled Shorts (>= 2 days old) -> views, cached
  in `data/channel_baselines.json` for 3 days (committed by the Researcher workflow); the Short
  being judged is left out of its channel's median. breakout = views / channel median (fallback
  0.1 x subscribers, else 5,000; `baseline_source` says which). Researcher score (settled and
  fresh, fresh still labelled within age buckets) = log10(1 + min(breakout, 100)) + 0.15 x
  log10(1 + views), -3 under the view floor (10k settled / 1k fresh). Research columns:
  channel_median_views, breakout, baseline_source. Extra quota: own 600 units per run on top of the
  run budget (first day up to ~1,200, then ~100-300/day thanks to the cache). Old rows keep their
  old labels until the daily collect finds them again. 176 tests.
- 2026-11-24 (gap report): `lib/skills.py` SKILLS = every editing trick the Researcher tags, with
  `have` = can the Renderer do it (zoom, impact, whoosh, replay, end cut, label, hook, captions,
  keyword colour, 3 layouts) or not yet (split-screen facecam, shake, freeze, in-clip slow-mo,
  emoji/stickers, loop ending, riser/scratch/meme/ding sounds, fast cuts, cuts on beat, voiceover);
  background music = NOT FOR US (added in the apps). Researcher findings step (same winners as the
  style: 7-day winners + rising fresh vs average) -> Playbook `gaps.<key>` rows ranked:
  BUILD NEXT (can't do, winners >= 15 points more and >= 20% use it), MAYBE, HAVE IT, SKIP.
  Owner reviews a sample of each skill before it ships; when built, flip `have` to True.
  Workflow: manual mode `findings` recomputes Playbook only (style + gaps, no YouTube/Gemini).
  179 tests.
- 2026-11-24 (CI fix): the Tests workflow had failed on every run since the editing pack (Nov 19):
  `ModuleNotFoundError: numpy` (tests/test_edits.py). numpy is installed only in tests.yml
  (`numpy==2.5.3`), NOT in requirements.txt, so Colab keeps its own numpy. Lesson: check the
  Tests run after each merge (`gh run list -w tests.yml`).
- 2026-11-24 (first gap report, live): 86 winners / 149 average (breakout labels): NO missing trick
  is used clearly more by winners (all SKIP). Real differences: full-screen layout (86% of winners;
  72 h: 70% vs 49%), shorter (median 29 s vs 36 s). Style now: fill layout, phrase captions middle,
  hook on, no label, no keyword colour. Owner decided to build skills anyway and TEST them on our own
  posts (build-measure-learn) instead of trusting other creators' data alone.
- 2026-11-24 (skills as experiments): `settings.render.edits.experiments` = {skill: share};
  `edits.experiment_flags` puts each skill on a stable random share of clips (sha1 of batch_id +
  skill), tags in template_version (shake / freeze) so the Analyst can compare our own posts with vs
  without. First skills in pass 2: screen shake (0.4 s jittered crop overlay at the payoff, 18 px,
  basic filters) and freeze frame (payoff frame held 0.6 s with silence; impact on the freeze; later
  whooshes/impacts shifted). Both 50%. lib/skills.py marks them have=True. Sample rendered (test
  pattern) and sent to the owner for review before merge. 181 tests.
- 2026-11-24 (smart crop + split-screen): owner sent a real screen recording (Techno Gamerz bike
  crash) and asked to test in chat; the full-screen centre crop cut off the crash and the facecam.
  `lib/reframe.py`: small grayscale frames via ffmpeg (no new deps); action path = frame-difference
  column centroid every 0.25 s (facecam excluded), median-smoothed, speed-limited (0.3 width/s) ->
  crop x as a flat piecewise-linear ffmpeg expression (no nested if; old-ffmpeg safe). Facecam =
  OpenCV Haar face in the same off-centre spot in >= 50% of 8 sampled frames; webcam box from the
  overlay's sharp edges in the AVERAGE frame (fallback 16:9 ~4 face widths). Verified on the real
  clip (box matched the webcam exactly). Layout `split` (facecam band on top, 25-42% of height,
  gameplay below following the action, hook on the seam, credit/bottom captions inside gameplay)
  is an experiment on 50% of clips WITH a facecam (`settings.render.reframe.split_share`), tag
  `split`; full-screen clips always follow the action (tag `follow`). Any reframe/zoom failure ->
  plain centre-crop retry. Needs OpenCV (preinstalled in Colab; env CLIPPER_HAAR_XML overrides the
  model path). Built on the shake/freeze branch (PR #33). 188 tests.
- 2026-11-24 (Examples tab): owner wants the system to hand him real viral Shorts per editing
  style, which he screen-records and sends to Claude in chat to build skills from. `lib/examples.py`
  + new sheet tab `Examples` (Researcher findings step, every run): "TOP breakouts (any style)"
  (10) + 3 per editing trick in lib/skills.SKILLS, from 7-day winners + rising fresh Shorts, ranked by
  breakout then views; columns url, title, channel, views, breakout, age, have_skill (can we do it
  yet), style (summary of its Gemini tags). Fixed slots `<category>#<rank>` overwritten each run.
  Workflow: owner picks examples -> screen recording to chat -> Claude studies frames -> sample ->
  owner approves -> skill PR (experiment). 183 tests.
- 2026-11-24 (example downloads): `agents/fetch_examples.py` + render notebook cell 6 (`EXAMPLES = 20`,
  0 = skip): after the render, Colab downloads up to 20 Shorts from the Examples tab to Drive
  `GTA6 Clipper/_examples/<date>/NN_<category>_<id>.mp4` + `_list.txt` (category, link, views,
  breakout, style). Order: best example of each trick we can't do yet, then TOP breakouts, then the
  rest; already-downloaded files skipped; stops on YouTube's bot check. For private study only
  (never posted). Owner sends picks to Claude in chat -> skill. 193 tests.
- 2026-11-24 (viral tricks now): owner wants the system to find which editing tricks are viral right
  now and give 10 examples of each. Examples tab reworked: `examples.viral_tricks` ranks every trick
  in lib/skills.SKILLS by lift (share of winning Shorts using it minus share of average Shorts; must
  be used by >= 15% of winners), on the last 72 h (rising vs fresh_average, if >= 6 each) else 7-day
  winners + rising vs average; top 5 tricks x 10 examples (best breakouts first), slots
  `trick<k>#<n>`, plus `top#<n>` (10 breakouts of any style). New columns trick_rank, trick_use.
  Researcher log prints "Viral tricks right now". Colab cell 6 `EXAMPLES = 30` = top 3 tricks x 10,
  files `NN_trick<k>-<name>_<id>.mp4`. Settings `researcher.examples`. 194 tests.
- 2026-11-24 (experiment report): owner: judge experiments within a day, not a week. `lib/experiments.py`
  + `log_posts.experiment_report` (runs in the Tracker workflow's stats step, every ~6 h): for each
  skill under test (`render.edits.experiments` keys + split/follow when reframe is on) compares our
  YouTube posts WITH vs WITHOUT it (tags from Batch.template_version) at the earliest checkpoint
  where both sides have >= 3 posts: views_24h, else 12h, else 6h; medians (an outlier can't
  decide); BETTER/WORSE at >= 1.3x either way, "LOOKS ..." + "(early, few posts)" until >= 10 per
  side. -> Playbook `experiments.<skill>` rows + log. Needs posted links logged (posts/*.json);
  Instagram has no stats yet. 197 tests.
- 2026-11-24 (auto-log YouTube posts): `log_posts discover` (runs inside `stats`, i.e. every
  Tracker run, and in `all`): each brand's handle -> channel id (channels forHandle) -> latest 50
  uploads -> matched to that brand's unlogged Batch rows by normalised title (difflib >= 0.75,
  hashtags/emoji ignored, not before the batch day) -> Posted rows `<batch_id>-youtube`. ~15
  units/run. Owner no longer pastes YouTube links; Instagram still by hand until the Meta API.
- 2026-11-24 (clip length from winners): Researcher findings write Playbook `style.clip_max_seconds`
  = 75th percentile length of 7-day winners + rising fresh Shorts (needs >= 8, clamped 15-60 s;
  from Research `length_s`, no Gemini needed). Watcher caps every content type's clip length at it
  (`style.apply_length`, min = max - 5 when needed) and tells Gemini the shorter lengths. Moments
  found before the cap keep their length. 198 tests.
- 2026-11-24 (@handles): Scout saves the channel's @handle (channels.list snippet.customUrl, no
  extra quota) in new Candidates column `channel_handle`. Decider credits `@handle` when known
  (YouTube links it): description "🎥 Clip from @handle (Channel Name)", ig_caption
  "🎥 Channel Name (@handle on YouTube)" (no bare @ on Instagram: it would tag a random IG account);
  renderer overlay "via @handle". Falls back to the channel name.
- 2026-11-24 (loudness signals): Signals full mode (Colab `colab/signals.ipynb`) now also finds
  LOUD moments when a video has no chat replay (normal long videos, or streams without chat):
  smallest audio-only stream via yt-dlp -> ffmpeg 4 kHz mono -> dB per second (numpy) -> seconds
  >= `loudness_spike_db` (8) above the median of the minute around them (first 5% skipped),
  grouped within 5 s, top 10 -> windows 20 s before to 10 s after, signal `loud`. Merged with
  comments/Most Replayed like the others (2 signals agreeing x1.5). Audio file deleted after.
  Tested on synthetic audio with two bursts. rules.signals.loudness_*.
- 2026-11-24 (live-stream mode): Scout gets an 8th search `eventType=live` (streams live now ->
  Candidates kind=live_now). Apps Script `pollLive` (every 5 min, free, owner's Google account):
  top 3 live_now candidates by score -> videos.list (activeLiveChatId) -> liveChatMessages.list
  (5 units, up to 3 pages of 2,000 per poll, page token kept in Script Properties) -> messages and
  reactions (same word list as rules.json, a test keeps them equal) per 10 s since actualStartTime
  -> `LiveChat` tab (one row per video+bin, added up). Live-mode quota cap 2,500 units/day
  (Script Properties counter). When the chat ends: Candidates kind -> live_vod and Signals is
  dispatched (if GH_TOKEN is set) -> Watcher -> Gatekeeper, so a stream's best moments are
  Moments minutes after it ends, without Colab. Signals (api and full) use LiveChat counts as the
  chat signal when there's no yt-dlp chat (`live_chat_counts` -> `spikes_from_counts`, same spike
  rule) and handle those videos first; loudness is skipped for them. Tested pollLive in node with
  fake Google services. Built on the loudness PR (#41). 197 tests.
  Note: YouTube's quota page now lists search.list with its own bucket of 100 calls/day (1 unit
  each); Scout (8 x 4 runs) + Researcher + Gatekeeper stay under it, but don't add many searches.
- 2026-11-24 (Instagram + Facebook auto-post): `agents/post_social.py` + `social.yml` (dispatched by
  the Tracker every ~6 h, + manual with dry-run). Posts Batch rows with render_status=done,
  approved != no, rendered >= `social.veto_hours` (2) ago and <= 48 h, max 2 per brand per run
  (spreads ~5/day). MP4 read from Drive by the service account (`<batch_id>.mp4`; owner shares the
  folder), uploaded by resumable upload (rupload.facebook.com; no public link): Instagram Reel
  (container -> upload -> wait FINISHED -> media_publish -> permalink) and Facebook Page Reel
  (video_reels start/upload/finish). Caption = ig_caption. Batch columns ig_status, ig_url,
  fb_status, fb_url, social_at; Posted rows `<batch_id>-instagram/-facebook`. Token per brand in
  secret META_TOKENS_JSON (Page tokens, no expiry; never printed, masked in errors). Does nothing
  until the secret exists. A failed post retries next run; a published post whose link lookup
  fails is still marked done (no double posts). Setup steps in section 10. 203 tests.
- 2026-11-25 (render newest first): ~88 approved clips from 20-25 Nov were never rendered, and the
  renderer took rows oldest first, so a render would spend its time on stale moments. `to_render` now
  sorts newest batch day first and skips batches older than `render.max_batch_age_days` (1 = today +
  yesterday); older unrendered rows simply stay unrendered. 212 tests.
- 2026-11-25 (skills on every clip): owner decided: once a skill is built it goes on ALL clips it fits
  (no 50/50 split); he judges skills from our own analytics over time + other creators' clips
  (Researcher). `render.edits.experiments` shake/freeze = 1.0, `reframe.split_share` = 1.0 (every
  facecam clip gets split-screen). New skills: add them at 1.0. The experiment report now in effect
  compares clips with a skill vs older clips without it (before/after), so read it with that in mind.
  The "auto shares" idea (verdicts setting 10-90%) was dropped before merge. Owner will start posting
  again once the current viral editing skills are built; old unrendered batches are skipped (#44).
- 2026-11-26 (Signals crash fix): the live-mode PR made Signals fail on GitHub from its first run
  (2026-11-25 19:06 and 21:32 UTC): inside main's loop `vid, live = ..., kind == "live_vod"`
  overwrote the LiveChat dict, then `live.get(vid)` -> AttributeError. Renamed to `is_vod`. New
  end-to-end test runs `signals.main()` in api mode on fake sheets (LiveChat tab included) and
  checks a chat moment is written; it fails on the old code. Lesson: test main(), not only helpers.
- 2026-11-26 (health check): all workflows green after #46; Signals verified (live-chat windows from
  the LiveChat tab: 601 messages -> 3 windows). Live mode works (LiveChat: 2 streams, 763 bins).
  Auto-log found 11 of our YouTube Shorts (best: 1,180 and 917 views). Fix: `style.clip_max_seconds`
  used the winners' 75th percentile = 52 s, above every content type's own limit, so it capped
  nothing; now the winners' MEDIAN (29 s today). Supply note: only 10 clips in the 25 Nov batch
  (target 25) because few ready moments; should rise now that Signals runs again.
- 2026-11-26 (story structure of winners): owner wants to know how winning Shorts start, go through
  the middle and end. Researcher's Gemini tags now include opening_type (payoff_first,
  action_already_happening, setup_context, text_question_or_claim, reaction_face, calm_intro),
  setup_seconds, middle_type (single_build_up, multiple_beats, fail_then_win, countdown_or_list,
  dialogue_banter, nonstop_chaos, explanation), beats, dead_air_seconds, ending_type (cut_on_payoff,
  reaction_after_payoff, punchline_text, loop_back, cliffhanger, replay_of_payoff, call_to_action,
  fade_out) and a one-line `story` ("start -> middle -> end"); payoff_pct = payoff_second / length.
  Findings compare them (section `structure`); `style.structure` Playbook row = the winning shape
  (each part = value winners use most more than average, numbers = winners' medians; needs >= 8
  tagged winners, so ~1 day of new analyses). The Watcher's prompt gets that shape ("START: ...;
  MIDDLE: ...; END: ..., payoff at ~X%") so it cuts clips the same way; Examples `style` shows the
  story line. Only Shorts analysed from now on get these tags. 216 tests.
- 2026-11-26 (deep research, as much data as possible): owner wants the analysis run many times a
  day. Researcher mode `deep` (no YouTube, no search quota): analyses up to `researcher.deep.per_run`
  (60) collected Shorts per run, `pick_deep` order: winners/rising never analysed -> winners missing
  the newest tags (story structure backfill) | alternating with average never analysed -> average
  missing tags -> above/low never analysed -> above/low missing tags; then findings. On 26 Nov the
  Research tab had 1,964 Shorts, only 438 analysed. Researcher Gemini budget 100 -> 350 Flash-Lite
  calls/day (parallel 4, 12/min; the ~500/day free limit is shared with the Watcher's 30 fallback
  calls + Decider). Workflow job `research-deep` every 3 h ("53 */3 * * *") ONLY when the repo
  variable DEEP_RESEARCH = on, or manual mode=deep. Actions minutes: last 7 days used ~540 min
  (~2,300 per 30 days, already above the 2,000 private-repo allowance); deep runs add ~20 min each,
  so they are meant for a PUBLIC repo (standard runners free and unlimited). Tests no longer run on
  the bots' data commits (paths-ignore data/, batches/, posts/: ~9 min/day saved); the Researcher
  guard job no longer runs for fresh/deep runs. New end-to-end test of `researcher.main(["deep"])`.
  218 tests.
- 2026-11-26 (repo public): owner deleted the old leaked token (it was in git history from the
  16 Nov notebook incident), made the repo public (unlimited Actions minutes) and set the repo
  variable DEEP_RESEARCH = on, so `research-deep` runs every 3 h. First deep run started by hand.
  Rule from now on: nothing secret in the repo or its history (it is public).
- 2026-11-27 (health check): (1) live mode's moments were all lost: pollLive starts Signals ->
  Watcher the minute a stream's chat ends, but YouTube publishes the recording ~20-25 min later,
  so Gemini answered 403 PERMISSION_DENIED and the video became watch_failed for good (3 streams,
  16 chat windows, 25-26 Nov). Now 403 = `lib.gemini.NotAccessible` -> candidate status
  `watch_wait`: its Signals windows stay pending and are retried every run until
  `watcher.not_ready_retry_hours` (24) after they were found, then watch_failed (whole-video
  jobs still fail at once). (2) YouTube's "Search Queries per day" limit (~100) ran out before the
  Pacific reset, so Scout's live + finished-stream searches failed: the Gatekeeper re-searched
  saturation every 12 h for 22 videos whose ready moments were 8-12 days old (~45 searches/day the
  Decider can never use). Saturation searches now only for moments <= decider.max_moment_age_hours
  (on the 27 Nov sheet: 25 -> 3 searches per refresh). 223 tests.
- 2026-11-27 (deep runs chain): GitHub fired the 3-hourly deep cron only ~3 times/day (239 analyses
  on 26 Nov). Now each deep run that still has backlog AND Gemini budget left writes
  data/.deep_continue (gitignored) and the workflow starts the next deep run right away
  (`actions: write`), so the daily 350-call budget is used up every day; the cron restarts the chain
  after the Pacific-midnight reset. 219 tests.
- 2026-11-27 (loop ending skill): latest gap report (152 winners): the #1 viral trick "ends right
  after the payoff" (72 h: winners 47% vs 25%) was already built and switches on from the Playbook;
  emoji, fast cuts, voiceover, meme sounds are used LESS by winners (not built). Loop ending
  (72 h: 22% vs 15%) built: `edits.loop_cmd` = last pass on the finished clip: the clip starts
  0.3 s in (`render.edits.loop_seconds`) and its last 0.3 s cross-fade (xfade + acrossfade; the
  file is opened twice because split + acrossfade gives no audio) into the first 0.3 s, so the
  last frame = the opening frame and YouTube's replay shows no jump. Never with a slow-mo replay;
  clips >= 4 s. On every clip (`experiments.loop = 1.0`), tag `loop`; failure -> clip kept without
  it. lib/skills loop_ending have=True. Verified with ffmpeg (first vs last frame mean diff 1.6/255,
  audio kept). 220 tests.
- 2026-11-27 (loop ending v2 + freeze fix, owner review): owner sent 4 screen recordings of viral
  loop Shorts. Measured: every restart is a HARD cut (one-frame jump, no fade; YouTube itself adds a
  ~0.1 s freeze + silence on replay), the end is a frame that looks like the opening, and the top text
  stays on screen the whole video. v1's 0.3 s cross-fade ghosted, so: `edits.loop_points` picks the
  (start <= 0.5 s, end) pair with the smallest picture jump (48 px grey frames at 10 fps) inside
  `edits.loop_window` = just after the payoff (+ freeze) to 2 s later (owner chose "A: end at the
  payoff" over "B: run on until the scene looks like the start"); `loop_cmd` = trim with 30 ms audio
  fades; `build_ass(hook_full=True)` keeps the hook on screen all clip, no pop, when looping.
  Settings loop_max_start/loop_tail/loop_fps (loop_seconds gone). Owner also saw a "lag" at 5-6 s: the
  freeze frame held the WHOLE frame with silence. New default `freeze_style: punch`: only the
  gameplay (`render.freeze_box`: below the hook text; a split facecam keeps reacting) freezes, zoomed
  1.08x with a 0.07 s white flash, while the sound plays on (timeline unchanged; shake moved right
  after the freeze); old behaviour = `freeze_style: hold`. Verified on the Techno Gamerz crash clip
  through render_one. 222 tests.
- 2026-11-27 (best moments, fitted to the viral tricks): owner: pick the BEST moments and fit them into
  the most viral editing style. Researcher findings now write Playbook `style.viral_tricks` (top 3
  viral-right-now tricks the Renderer CAN do, `researcher.examples.fit_tricks`) and `alerts.new_trick`
  (a trick in the viral top 3 we can't do yet + 3 example links; the daily health check tells the
  owner to screen-record one so the skill gets built the same day). Watcher prompt lists those tricks
  with what a moment needs for each (`lib/skills.FIT_NEEDS`) and Gemini returns `trick_fit` 1-10 +
  `fit_note` (new Moments columns, at the end); `quality` must stay about the moment itself. Decider:
  score += `decider.trick_fit_weight` (0.1) x (trick_fit - 5): a small bonus, so a better moment
  always beats a better-fitting one. The Renderer already applies every built trick on every clip
  (Playbook-driven edits + skills at 1.0). 225 tests.
- 2026-11-27 (stream clips vs other Shorts): owner: an editing style that works for stream clips may
  not work for other Shorts, so categorise first. Researcher's Gemini tags now include `format`
  (`lib/formats.py`: stream_clip, gameplay_clip, comparison, edit_montage, skit_irl, news_talk,
  other); `formats.group_of` -> "stream" (stream_clip) or "other"; rows tagged before `format` existed:
  facecam / split-screen facecam = stream. `researcher.skill_rows` keeps only the group in
  `settings.researcher.skill_group` ("stream") for everything that builds or chooses editing skills:
  style.*, clip length, story shape, gap report, viral tricks, Examples tab, style.viral_tricks (Watcher);
  falls back to all formats while that group has < min_group winners (log: "Editing skills judged
  on: ..."). Research findings (DO/AVOID) stay on all Shorts, plus a `format` comparison. Deep mode
  re-tags every Short missing `format` (winners first), so the backfill takes a few days of the
  350/day budget. Examples `style` starts with the format. 226 tests.
- 2026-11-27 (Meta setup made easier): `post_social.load_tokens` also accepts Meta's me/accounts answer
  pasted as-is into META_TOKENS_JSON (`tokens_from_accounts`: Page name contains the brand name ->
  token, page_id, ig_user_id), so the owner never hand-writes JSON. Every run (incl. dry run) prints
  per brand "Instagram yes/NO, Facebook yes/no" (names only, never tokens). 227 tests.
- 2026-11-28 (health check): (1) #53 (trick fit), #54 (stream-clip formats) and #56 (Meta paste) were
  stacked PRs (on loop-ending, trick-fit, format-groups). #52 merged loop-ending into main first, so the
  other three merged into those branches and never reached main: no `trick_fit`, no `alerts.new_trick`
  / `style.viral_tricks`. Merged origin/format-groups (holds all three; no conflicts). (2) The
  Researcher's counter lost half its calls: the deep job started the next run BEFORE saving the
  counter, and a dispatched run checks out the commit from when it was started, so every other run
  read the old counter and its own counter commit was dropped ("skipped previously applied commit") or
  conflicted (3 failed runs on 27 Nov). Real Flash-Lite use ~2x the counter -> Google's 500/day free
  limit hit (27 Nov 14:01 UTC, again 23:45 and in the daily 02:02 run: 7 of 37 analysed). Fix: the next
  deep run starts only after the counter is pushed, and every job that commits (Researcher x3,
  Watcher, Decider, Tracker) checks out `ref: github.ref_name` (latest main). (3) `lib/gemini`: after
  Google's daily 429 a model gets no more requests that run and counts as 0 calls left, so the deep
  chain stops instead of starting another run. (4) Deep mode no longer re-asks Shorts Gemini may not
  open (403 -> features `unavailable`; 2 wasted calls every run). Offline findings on the 28 Nov sheet
  with the merged code: viral top 3 for stream clips = loop ending, end on payoff, full-screen (all
  built; cuts on the beat #4, not built) -> no new-trick alert. 236 tests. Watch item: live VOD
  0ILzDd0o3AI got a 403 (not published yet), then 4.5 h later Gemini 400 INVALID_ARGUMENT "file or
  media data is empty, corrupted, or malformed" -> watch_failed, its 5 chat windows lost. If it
  recurs, treat that 400 on a fresh live VOD like the 403 (watch_wait, retry for 24 h).
- 2026-11-28 (Instagram + Facebook numbers): owner set up the 5 professional Instagram accounts and 5
  Facebook Pages on his iPhone and asked for our IG/FB views in the Posted tab. `log_posts.meta_stats`
  (inside `log_posts stats`, i.e. every Tracker run, + `all`): per brand token from META_TOKENS_JSON,
  Instagram Reels: media fields like_count/comments_count/timestamp + insights views, reach, saved,
  shares, ig_reels_avg_watch_time; Facebook Page Reels: created_time + comments/likes summaries +
  video_insights fb_reels_total_plays (fallback blue_reels_play_count), post_impressions_unique,
  post_video_avg_time_watched, post_video_social_actions (shares = that - comments), reactions. Same
  views_now / checkpoint logic as YouTube (`numbers_update`, shared); new Posted columns reach_now,
  shares_now, saves_now, avg_watch_s. Meta renames metrics: metric sets in order of preference
  (IG_SETS / FB_SETS), an "invalid metric" answer drops to the next set for the rest of the run;
  missing insight permission -> likes/comments only + a hint in the log; rate limit -> that brand
  next run; tokens never printed. Posts younger than `posts.meta_stats_days` (8) + one catch-up
  reading of older ones; hand-pasted IG links resolved by shortcode via `<ig_user_id>/media`.
  Token permissions now also instagram_manage_insights, read_insights, pages_manage_engagement
  (Meta's docs list the last two for Facebook video insights). Not verified against the live API
  (no token yet): check the first Tracker log after the secret exists ("Instagram stats updated
  for N posts"). Experiment report still uses YouTube posts only. 243 tests.
- 2026-11-28 (Meta setup skipped): developers.facebook.com didn't work on the owner's iPhone or laptop,
  so the Meta app + token steps (section 10, Instagram + Facebook setup steps 3-7 and 9) are skipped for
  now. The 5 Instagram accounts are professional and linked to their 5 Facebook Pages (steps 1-2 done).
  META_TOKENS_JSON stays empty: `post_social` and `log_posts.meta_stats` idle ("not set up"). Posting to
  Instagram + Facebook stays by hand, with Instagram's "share reels to Facebook" turned back ON so each
  Reel also lands on the brand's Page. Retry steps 3-7 from another computer some day; nothing else
  has to change.
- 2026-11-28 (2 new skills, OFF until tested + daily skill scout): owner wants more editing skills, kept
  up with trends daily, and every new skill tested on REAL clips before it goes live. Data (stream clips,
  28 Nov): no unbuilt trick is used clearly more by 7-day winners; rising Shorts (72 h) use "cuts on the
  beat" 56% vs 39% (#4 viral). Built, OFF (`render.edits.experiments` deadair / memesfx = 0.0):
  (1) dead-air cutter `edits.dead_air` + `deadair_cmd`: a pause = loudness > 20 dB under the clip's 90th
  percentile for >= 0.6 s; cut keeps 0.15 s each side, never the 2 s build-up before the payoff or the
  0.5 s after it, never the clip's last pause, <= 30% of the clip, >= min_seconds left; runs on the
  source before Whisper / payoff / reframe (`render_batch.cut_dead_air`, failure -> clip kept), tag
  deadair<N>. (2) payoff sound `edits.payoff_sound` + `apply_payoff_sound`: ding (generated bell) for
  tip / secret / news, boom (generated deep boom) for fails or funny beats in chaos / reaction clips
  (hook / title / description words, Busted Again brand), replacing the impact; tags boom / ding.
  Skill test: render notebook cell 5 `TEST_SKILLS = "deadair,memesfx"` (env CLIPPER_TEST_SKILLS) renders
  the newest approved clips (default 3, rendered or not) twice into Drive `_skill_tests/<day>/
  <batch_id>__base.mp4` + `__<skills>.mp4`; Batch untouched, nothing posted. On approval: experiments
  -> 1.0, lib/skills have=True for sfx_meme_sound / sfx_ding. Skill scout: `alerts.new_trick` looks at
  the viral top 5 (`researcher.examples.alert_top`), 2 links, `since` = first day (kept across runs);
  Colab cell 6 downloads examples of tricks we can't do yet first; scheduled task "GTA6 daily skill
  scout". Cuts on the beat: waiting for the owner's examples. Checked with real ffmpeg on a synthetic
  20 s clip through run_skill_test: base 16.1 s vs 14.6 s with deadair2 (2.6 s removed) + boom on the
  payoff. 252 tests.
- 2026-11-28 (use skills once + why 10 clips): owner wants the new skills on today's real batch only.
  Render notebook cell 5 `USE_SKILLS = "deadair,memesfx"` (env CLIPPER_USE_SKILLS): a NORMAL render
  (Batch tab updated, .mp4 + .txt saved to Drive, ready to post) with those skills switched on for every
  clip of that run (`ecfg["force"]`, applied after the experiment flags); settings stay as they are and
  the notebook opens with "" again next time. Names must be in render_batch.TESTABLE. template_version
  carries the tags (deadair<N>, boom/ding), so the Analyst can compare. Checked with real ffmpeg on a
  synthetic clip through render_one (tags 2+zoom1,impact,shake,freeze,loop,deadair2,boom). Why the
  28 Nov batch had 10 clips (target 25): every usable moment was picked; in 48 h the Watcher found
  moments in only 12 videos (24 moments: 21 in batches, 3 blocked by max 2 per video), because 15 of 24
  recent long videos / stream VODs had no Signals windows (GitHub: comments + live chat only) and the
  Watcher only watches windows (whole videos only up to 15 min); it used 4 of its 45 Gemini calls on
  28 Nov. Supply, not the Decider, is the limit. 253 tests.
- 2026-11-28 (reference study + dead-air v2): owner sent 9 screen recordings of viral Shorts (findings in the
  Project doc claude/reference-shorts-2026-11-28.md; 7-9 were not stream clips). Stream clips cut every
  ~0.8-1 s and leave no gap >= 0.3 s; loudness can't find those gaps (game sound under the voice). Skills
  will be built one at a time (owner's order: dead-air v2 -> jump-cut zoom -> 50/50 split -> one-word
  captions -> punchline ending -> bleep), each OFF until tested. Dead-air v2 (`edits.word_gaps` +
  `shift_words`): with deadair on, Whisper runs FIRST on the source; gaps between words >= `deadair_gap`
  (0.3, owner) are cut keeping `deadair_word_pad` (0.08) each side; the silence before the first word too;
  a gap whose loudest 10% is within `deadair_game_db` (6) dB of the clip's loud level (crash, explosion) is
  kept (owner: keep loud game moments); payoff build-up protected; max `deadair_max_share` 0.4 (owner);
  no words -> old loudness cutter. Words are shifted onto the cut clip (Whisper runs once). Still OFF
  (`experiments.deadair` = 0.0): test with cell 5 TEST_SKILLS = "deadair". Checked on real speech (24 s
  -> 20.1 s, 10 gaps cut) with ffmpeg; Whisper model can't download in the chat sandbox, so the words were
  stand-ins. 258 tests.
- 2026-11-29 (Kallaway moment checklist, owner's choice): the Watcher's same Gemini call now scores each
  moment 1-10 on subject_fast, surprise, payoff_fast, works_muted, emotion, clean_end -> Moments.kallaway
  (average); the Decider adds kallaway_weight 0.3 x (score - 5), so weak moments rank lower, never
  rejected. Gemini also flags is_cutscene / gta_on_screen / gore_or_sexual / spoiler -> Moments.warnings.
  Owner (29 Nov): these flags NEVER reject ("I'll post anything that works"); warned once that cutscenes
  draw Rockstar claims. The leak filter stays.
  Same day, owner's answers: the Watcher prompt CUTS each clip to Kallaway's structure (HOOK 0-2 s with
  subject + action on screen, up to 3 s setup only if the subject is visible; LOCK-IN 2-10 s; PAYOFF;
  END right after payoff + reaction, no next scene). Kallaway first, the Researcher's winners' shape only
  fine-tunes. Two moments in one stretch -> two clips: same-call duplicates are now judged by real overlap
  (>= duplicate_overlap 0.5), not "starts within 20 s", so neighbouring clips both stay ready.
- 2026-11-29 (28 Nov batch review, 2 fixes + re-render): owner rendered the 28 Nov batch with USE_SKILLS
  deadair,memesfx and sent all 10 clips. 6 fine (05 06 07 08 10, 01 = owner's call: near-nude character).
  Broken: (1) 03 / 04 / 09 were 4-5 s: the LOOP ending (not the new skills) ends ~2 s after the payoff, and
  the payoff = loudest moment after 1 s, so an early shout chopped the clip and lost the action. Fix:
  `edits.loop_window(..., min_end)` + `loop_min_end` = max(min_seconds 8, `loop_min_share` 0.7 x clip);
  a payoff earlier than that -> the loop ends in the clip's own last `loop_tail` s. (2) 02 / 04 Hindi
  captions were empty boxes: Noto Sans Devanagari was downloaded but never used. `render.script_font`
  switches captions / hook / label with Devanagari letters to it (checked with libass + the real fonts).
  New: notebook cell 5 `RERENDER = "id,id"` (env CLIPPER_RERENDER) renders those batch_ids again even if
  done or old (only them); the new mp4 replaces the old one in Drive. 261 tests.
- 2026-11-29 (delete after posting, owner's rule): once a clip has a row in the Posted tab, the next
  Colab render run deletes its .mp4, .txt and _debug files (render_batch.cleanup_posted; Colab is the
  owner, so they go to Drive trash for 30 days; the Drive connector/service account can't trash them).
  Clips never posted are deleted once their batch date is > 7 days old (delete_unposted_after_days).
  Clips listed in RERENDER are kept. Off: settings.render.delete_after_post = false.
- 2026-11-29 (health check): all runs green since #57 (the 3 Researcher failures 28 Nov 09:12-09:27 UTC
  were the counter race it fixed). Google's Flash-Lite 500/day limit was used up by ~09:30 UTC 28 Nov
  (Research tab: 441 analyses 08:30-09:30 vs counter 267 = the pre-#57 lost counts), so later Researcher
  runs analysed 0-8 each (111 in 24 h). 29 Nov = first full day with an honest counter: if "limit: 500"
  shows again while the counter is < ~400, Google counts calls we don't (e.g. refunded 503s). Same doubt
  for Flash: a daily 429 at 01:11 UTC with our Flash counter at 8/15 (fell back to Flash-Lite; Flash
  answered again at 07:10). A deep run that ends with a 429 seconds after the Pacific reset (07:59 run,
  429 at 08:00:07) starts no next run; the next deep cron restarts the chain. Fix: `Baselines.refresh`
  stopped at the first channel whose uploads playlist answered 404 playlistNotFound (both 29 Nov 02:03
  steps: "baselines stopped after 19/20 channels"; channels come from a set, so a random part of every
  run's refreshes was lost while that channel stays among the collected Shorts, up to 14 days; 508 of
  1,090 cached baselines were stale). Now a 404 = no uploads (cached as "no Shorts" for max_age_days, its
  Shorts use the subscriber fallback) and the refresh goes on; the run budget / other errors still stop
  it. Check the next Researcher log: no "baselines stopped", far more than 20 refreshed. 262 tests.
- 2026-11-29 (5 skills for tonight, all OFF by default, used via USE_SKILLS): from the 28 Nov reference
  study + HotClip/PeakCut study. (1) deadair v3: pads 0.18 s after a word / 0.12 s before the next,
  no cut under 0.2 s, and the clip ends on a finished sentence (last word ending . ! ? that is >= the loop
  minimum and the payoff + 0.5 s; tag sentend). (2) memesfx fix: no payoff sound before max(3 s, 30% of
  the clip) (28 Nov clip 08 had a ding at 1 s), and edits.limit_sfx: max 3 sounds, >= 1.5 s apart, none
  in the last 0.6 s (payoff sound wins). (3) bleep (new): 1 kHz beep over masked swear words, original
  audio muted there (tag bleepN; bleep_volume 0.8 = speech level). (4) centrelock (new): fill layout only;
  if reframe.centre_share >= 0.9, static centre crop instead of following. (5) oneword (new): 1 word per
  caption, 1.25x size. Checked: 268 tests; a real render_one with all forced on (fake transcriber).
- 2026-11-29 (29 Nov batch review, Hindi caption fix): Hindi captions had vowel signs split off their
  letters (clips 01 02 05 08). Cause: the templates' letter spacing (Spacing 1) makes libass place each
  Devanagari glyph on its own (no shaping). Fix: script_font adds \fsp0 with the Hindi font (checked with
  a real render). Clip 04: Whisper said "ur" and wrote Urdu script (boxes, no font) -> Transcriber now
  transcribes again with language="hi" when it detects Urdu (HINDI_AS). Review notes: 01 and 04 are story
  cutscenes (Rockstar rule: no isolated cutscenes) -> not posted; 10 has no GTA 6 on screen.  Also: Hindi captions were ~1/3 the size of English ones (Devanagari letters are short next to Anton
  capitals) -> script_font(text, size) makes Hindi bold at 1.4x the line size (checked side by side).
  Owner decisions (29 Nov): Whisper 'small' -> 'large-v3' (small got many Hindi words wrong), and Hindi
  speech gets Hinglish captions in Roman letters (settings.render.caption_script = "roman";
  lib/hinglish.py: rule-based, drops the silent a: "pigs ko khila diya"). "devanagari" = old behaviour.
- 2026-11-30 (health check): everything ran (chain 4/4 every 6 h + 6 live-mode Signals -> Watcher ->
  Gatekeeper chains, Decider 29 Nov = 22 clips, Researcher 350/350 analyses by the deep chain 18:21-18:56
  UTC, Tests green) except ONE Watcher run (29 Nov 14:47 UTC): Google closed the connection while
  answering (`http.client.RemoteDisconnected`). urllib wraps errors only while SENDING a request, so the
  raw exception escaped the thread pool and crashed the run (that video was watched fine at 15:32; in a
  full run of 8 calls a crash loses every answer, the same in a Researcher deep run of 60).
  `lib/gemini._http_post`: a dropped connection (OSError / http.client.HTTPException while reading) and
  URLError are now `Transient` (next model, one retry, video -> watch_retry; Researcher leaves the Short
  for a later run instead of saving an error). Google's daily 429 is now printed once per model per run
  with its limit + description (`quota_detail`): at 07:06 UTC 30 Nov Google refused Flash for the day with
  our counter at 10/15 and nothing in the log said why (Flash-Lite took over). Not fixed: lib/youtube.py
  has the same gap (raw RemoteDisconnected would crash Scout/Tracker), never seen yet. GitHub's fresh-tier
  cron (11:23 UTC) ran 8 h late, after the Decider. Playbook `alerts.new_trick`: emoji / sticker pop-ups
  (#2 viral for stream clips, winners 52% vs 35%) since 29 Nov. 286 tests.
- 2026-12-01 (health check): all 59 runs green (chain 4/4, 7 live-mode chains, Researcher 350/350 by the deep
  chain 14:36-15:09 UTC, so the late fresh run and the daily run analysed 0). (1) GitHub delivers the Decider's
  12:53 UTC backup cron 7-14 h late every day (19:49 UTC-03:15 UTC next day, 18 Nov-1 Dec); the 10 h guard
  let the 03:15 UTC one make the 1 Dec batch at 08:45 IST (15 clips from overnight moments; the scheduler's
  evening run tops it up) and 14 min later it would have made the guard skip that evening's scheduler run.
  decider.yml guard: a `schedule` start now needs 20 h since the last real run (scheduler starts keep 10 h),
  so the cron still covers a day the scheduler missed. Test runs the real guard script with a fake `gh`.
  (2) Gemini (Flash-Lite) often writes titles over 60 chars and `_cut` left "... wanted levels with no",
  "... shootout after store" (8 of 15 titles on 1 Dec; 9/24 on 18 Nov, 7/14 on 24 Nov). `decider._cut_title`:
  drops only the emoji if that is all that doesn't fit, ends before the phrase the cut broke (after / about /
  and / with ...) when >= half is left, never on a small dangling word, and puts the emoji back when it fits.
  Not changed: Flash's daily 429 ("limit: 20") came at 01:06 UTC with our counter at 4/15 and every counted
  Flash call that day was a 403 or 429: Flash served 0 Watcher requests (503s are refunded by us but seem to
  count at Google); the Watcher runs on Flash-Lite. Playbook style.layout flipped fill -> blur at 14:56 UTC
  30 Nov ("100% of winners" = 3 of 24 stream-clip winners: `_mode` ignores split_screen_facecam (19) and
  other (2)); renders without a facecam will use the blurred background. Alert: emoji / sticker pop-ups
  (#4 viral for stream clips). 288 tests.
- 2026-12-01 (Style Learner, piece 1 of 8): owner wants the system to study the top GTA 6 Shorts the way Claude
  does in chat (frames + measurements + sound) every batch, then compare with our skills (plan: Project doc
  claude/style-learner-plan-2026-12-01.md; later pieces: song detector, hook library, energy curve + ending,
  Whisper + Gemini style card + theirs-vs-ours gap list, comment miner, retention reader, wiring). Owner's
  answers: source = Research tab (Researcher + Scout Shorts), top 100 by views, only NEW ones each run, group by
  format, more views = more weight, download -> study -> delete, grids kept; YouTube blocks downloads on GitHub,
  so the measuring runs in Colab (render notebook cell 7, `STYLES = 5` for the first test, env CLIPPER_STYLES).
  `lib/styles.py` + `agents/style_learner.py` + new tab `Styles`: 720p download, 96 px grey frames at 30 fps ->
  cuts (frame jump >= 15 and 3x the motion around it, not the start of fast motion; on a real stream Short it
  found 11 of 13 hand-checked cuts + real cuts/glitch flashes the old list missed), freezes (no change >= 0.4 s),
  shakes (>= 3 direction flips in 0.4 s, phase correlation), zooms (frame vs centre-zoomed frame 1.5-15%, every
  0.2 s), sound hits (>= 9 dB jump vs the half second before, in the loud half; speech onsets count too until
  piece 5 separates them with Whisper words), loud share; grids: 2 fps overview 8x4, hook 0-2 s and payoff
  (loudest 0.5 s) at 10 fps -> Drive `_styles/<date>/<id>_all1.jpg/_hook.jpg/_payoff.jpg`. A failed download is
  saved as download_failed and retried next run; YouTube's bot check stops the run. Settings `style_learner`.
  Checked with ffmpeg on synthetic clips (cut, freeze, shake, zoom, beep found at the right times) and 2 real
  reference Shorts (~90 s per 57 s Short on this sandbox's CPU, mostly decoding). 298 tests.
- 2026-12-01 (Style Learner, pieces 2-4, owner: "build them together"): same Colab step (cell 7, now runs on its
  own after cells 1-4: sets the repo path, node and cookies itself). (2) Song detector: yt-dlp also writes the
  info json; `styles.song_from_info` = YouTube's own music data (track / artists) else a "Song: / Music: / ♪"
  line in the description (not checked on live YouTube data yet: how often Shorts carry track data is unknown)
  -> Styles song / song_artist; new tab `Sounds` (songs of the studied Shorts, score = uses x log10 total
  views; owner can add rows with source = owner, never overwritten); the Renderer reads it once per run and
  writes "MUSIC IDEA" (owner songs + top 5 auto, spread over clips by batch_id) at the top of each clip's .txt.
  (3) Hook library: new tab `Hooks` = hook_text_on_screen + kind of the top 100 Research Shorts by views
  (Researcher's Gemini tags, no new calls), refreshed every run; first spoken line comes with piece 5.
  (4) Energy curve: digit 0-9 per second (motion 40% absolute, loudness 40% within the Short, cuts 20%) ->
  energy, energy_peak_s, energy_shape (front_loaded / build_up / flat), hook_energy (first 2 s); ending =
  loop (last frame looks like one of the first 0.5 s) / fade_out / cut_on_payoff (<= 1.5 s after the
  loudest moment) / still_end / runs_on + end_after_payoff_s + payoff_s. New Styles columns at the end.
  Checked on synthetic clips + 2 reference Shorts (the Kai Cenat one: loop, confirmed by its first/last
  frames). 305 tests.
- 2026-12-02 (health check): all runs green except the Tracker of 01:05 UTC: its posts-stats step crashed with
  a raw `http.client.RemoteDisconnected` (YouTube closed the connection while answering channels?forHandle=,
  the lib/youtube.py gap noted on 30 Nov) and, as "Save snapshots to repo" came after that step, the run's 108
  snapshots never reached data/snapshots.csv (next run's velocities span 12 h; 13 new videos got their label 6 h
  late). Fix: `lib/youtube._http_get`: no answer (URLError, timeout, connection dropped while reading) =
  `NetworkError` (a YouTubeError, never a raw exception); `_call` tries once more after 5 s when the run budget
  has room (the retry is counted, a note is printed). `log_posts.discover`: a channel whose lookup fails is
  skipped with a note, the other channels and every post's numbers still refresh (QuotaExceeded still stops
  the step). tracker.yml: snapshots are committed right after the Tracker step, before the posts-stats step.
  Day: chain 4/4 + 2 live-mode chains; Researcher 350/350 (deep chain 03:41-04:14 UTC; GitHub delivered 1 of 7
  deep crons, and the 11:23 UTC fresh cron not at all); Decider 1 Dec = 25 clips; Watcher 9 moments (all ready,
  trick_fit filled) with 5 of its 45 Gemini calls: supply is still the limit (Signals found 3 windows in 24 h;
  13 ready moments <= 48 h old for the 2 Dec batch). Batches of 30 Nov + 1 Dec not rendered, last post 29 Nov.
  Alert: emoji / sticker pop-ups (#3 viral for stream clips; only 7 rising stream clips in 72 h, 3 use it;
  `since` restarted 2 Dec because the 02:08 run judged on 7-day data and had no alert). 315 tests.
- 2026-12-02 (Style Learner first real run, 5 Shorts): worked after one runtime restart (first try hit YouTube's
  bot check). 2 of the 5 top-by-views "GTA 6" Shorts were real-life Indian family skits ("Kanjoos Dad X GTA 6"),
  no gameplay. Fix: `styles.pick_new` studies only `style_learner.formats` (stream_clip, gameplay_clip,
  comparison, edit_montage, news_talk; Shorts tagged before `format` existed: facecam = stream_clip); skits,
  other and untagged Shorts skipped. Sounds: 0 songs (YouTube gives no track data for these Shorts): MUSIC IDEA
  needs the owner's own songs (Sounds tab, source = owner) for now. Notebook cell 6 now runs on its own after
  cells 1-4 (it crashed with "No module named agents" when cell 5 was skipped).
- 2026-12-02 (Style Learner piece 5, owner's answers: Whisper large-v3, 30 Gemini calls/day, music guess on):
  per studied Short: Whisper words (`style_learner.whisper_model`, render_batch.Transcriber, GPU if there) ->
  speech_words, words_per_s, first_line (until the first 0.5 s pause, max 12 words), first_word_s; sound
  effects = sound hits that don't start a word (sfx_count / sfx_times). Gemini style card (1 Flash-Lite call,
  `style_learner.gemini` budget 30/day, counter in Drive `_styles/gemini_usage.json`, Colab secret
  GEMINI_API_KEY; without it the cards are skipped): hook + payoff + whole-clip grids (MEDIUM resolution, so
  text is readable) + numbers + transcript -> caption style / words / position / look / animation, hook text +
  look, layout, effects with times, sound-effect types, music type + `music_guess`, `tricks` (lib/skills keys)
  + `new_tricks`, why_it_works -> Styles columns (full JSON in `card`). Music guesses go to the Sounds tab as
  source gemini_guess at half score, below YouTube-confirmed songs. Our own rendered clips still in Drive
  (Batch output_path, newest first, `ours_per_run` 10) are measured + transcribed the same way (source = ours,
  no card). Gap list = Styles rows `gap:<format>:<key>` (source gap; title = text, status, views = share /
  value, cuts = number of Shorts): per format with >= 5 studied Shorts, views-weighted (log10): tricks used by
  >= 20% -> BUILD NEXT (lib/skills have=False) / HAVE IT; Gemini's new tricks in >= 2 Shorts -> NEW TRICK;
  numbers (cuts/10 s, zooms/10 s, sound effects/10 s, hook energy, words/s, length, first cut) theirs
  (weighted median) vs ours (median) -> DIFFERENT at >= 1.5x else SAME (NO DATA before ours are measured);
  most common ending / energy shape theirs vs ours. The Colab log prints the top gaps. `lib/gemini.generate_json`
  takes `media_resolution` (default LOW as before). 314 tests.
- 2026-12-02 (Style Learner piece 5, first real run): 4 of 5 studied (1 private video), Gemini cards worked
  (4 calls), 10 of our 28 Nov / 20 Nov clips measured, Whisper large-v3 ran on CPU (no GPU runtime; slow).
  Sounds got its first song (LOVE ME NOT (Ultra Slowed)). The gap list compared the first run's family SKITS
  with ours (the only format with 5 studied Shorts). Fix: gap_rows uses only `style_learner.formats` and adds
  an `all` group (every studied Short of those formats) so comparisons start before one format has 5; gap rows
  no longer produced are marked status OLD (`styles.stale_gaps`), not deleted. 325 tests.
- 2026-12-02 (Style Learner, 13 Shorts on GPU): first real gap list (all group): BUILD NEXT emoji / sticker pop-ups
  (41% of top Shorts, 57% of gameplay clips), fast cuts (29%); DIFFERENT: length theirs 32 s vs ours 15 s, first cut
  2.1 vs 3.3 s, sound effects/10 s ours 0.0 (to check on newer clips). Checked 2 of the 7 "emoji" Shorts by their
  grids: 6kL_SHjZ6YI really has pop-up graphics (GTA VI logo with sparkles, a big "?" sticker, bold name labels,
  numbered panels); T8FzQ5cW-94 has none (one-word bold italic captions mid-screen; Gemini probably counted the
  game's button icons), so the emoji share is overstated. 5 of those 7 cards describe captions with YELLOW keyword
  highlights (our style has keyword colour off). Song reader: junk like "TikTok:", "original sound", links and
  @names are no longer taken as songs (`styles.clean_song`). 326 tests.
- 2026-12-02 (owner rule: ask as many questions as possible before building anything; transcripts + yellow
  keyword): (1) the Style Learner saves each Short's (and our clip's) full Whisper transcript as
  `_styles/<date>/<id>.transcript.txt` (title, url, words with times 8 per line, then plain text;
  `styles.transcript_text`), so Claude can read what they say in chat. (2) Owner: one YELLOW keyword (#FFD60A)
  in the captions of every clip on all brands, beating the Researcher's data (which said off): new
  `settings.render.style_force` {caption_keyword_color: true, keyword_color: "FFD60A"} applied in
  `render_batch.prepare_style` (log: "forced in settings.render.style_force (owner)"); render.build_ass uses
  style keyword_color before the brand accent. Keyword = the strongest word (numbers, long words, CAPS, "!");
  weak chunks stay white; word_by_word captions have none. Checked with libass on a test frame. Next (owner's
  answers): comment miner (daily on GitHub, ~150 videos: our posts, top Shorts, source videos; counting + 1
  Gemini summary/day -> Comments tab).
- 2026-12-02 (sticker pop-ups skill, OFF until tested): checked all 7 Shorts the Style Learner tagged for emoji /
  stickers by their grids: GTA VI logo popping in 4/7, label pills with emoji ("13 Years??", "Zameen ke Andar 😭")
  1/7, emoji at the end of the top text 2/7, red arrow at a door 1/7, "?" sticker 1/7, free-flying emoji 0/7,
  nothing 3/7. Owner's answers: emoji inside text; pills in the brand accent; the REAL GTA VI logo (owner uploads
  Drive `GTA6 Clipper/assets/gta6_logo.png`, transparent PNG; no file -> no logo) popping in at the start ~2 s;
  arrows yes; 1-3 stickers + the logo; Hinglish labels for Hindi clips; the Watcher (it sees the video) gives
  times + spots. Watcher schema + prompt: `hook_emoji` + `stickers` [{at, kind label|question|arrow, text, x, y}]
  -> Moments `hook_emoji` / `stickers` (JSON, times in seconds of the ORIGINAL video like start_s, inside the
  clip, max 3; `watcher.stickers_json`) -> publish_batch copies them to Batch (new columns at the end). Only
  moments found from now on have them. Renderer, skill `stickers` (experiments 0.0; USE_SKILLS / TEST_SKILLS
  "stickers"): `render_batch.add_stickers` after the main render + bleep, before pass 2: `lib/stickers.py`
  plans them in clip time (minus start_s, through the dead-air keep spans `row["_deadair_keep"]`, >= 0.3 s in,
  >= 0.6 s before the end, no overlap, label 1.6 s / ? 1.2 s / arrow 1.4 s), maps x,y onto the canvas (blur band /
  split band / fill crop following the reframe path; an arrow whose target is cropped away is dropped), draws
  PNGs with Pillow (pill = accent rounded box + white Anton + colour emoji from Noto Color Emoji, now in
  settings.render.fonts so cell 3 downloads it; yellow "?" with black outline; red arrow pointing down, tip on the
  target), pops each in at 72% -> 108% -> 100% (three overlays, basic ffmpeg filters), hook emoji right after the
  hook text (width = Pillow width x size / (ascent + descent), libass's sizing) for as long as the hook shows, logo
  340 px wide above the hook 0.2-2.2 s. One ffmpeg overlay pass; any failure -> clip kept without stickers. Tag
  stk<N>. Checked with real renders (blur + fill layouts, Neon Wanted pink pill, all 5 kinds) on a test pattern
  with a placeholder logo. 335 tests.
- 2026-12-02 (two GTA VI logos, owner): owner sent 7 logo images (all JPEGs with backgrounds, most ~200 px); Claude
  cut out two transparent PNGs: the full "grand theft auto VI" logo (from a 225 px white-background image, upscaled
  3x, a bit soft) and the big "VI" only (739 px, black background removed). Owner: use them "depending on the reel",
  only when it fits, the Watcher decides. Watcher schema + prompt: `logo` full / vi / none (full for news, tips,
  secrets, comparisons; vi for chaos, reactions, gameplay; none for most) -> Moments + Batch column `logo` (at the
  end) -> `render_batch.logo_file`: full -> Drive `GTA6 Clipper/assets/gta6_logo.png`, vi -> `gta6_logo_vi.png`,
  anything else / old rows -> no logo. Checked with a real render (full logo above the hook). 338 tests.
- 2026-12-03 (health check): all 60 runs green (chain 4/4 + 3 live-mode chains; Researcher 350/350 by the deep chain
  03:13-03:42 UTC; Watcher 16 new ready moments, all with trick_fit / kallaway / hook_emoji / stickers / logo, using 11
  of 45 Gemini calls; no 429s). Owner posted 9 of the 2 Dec clips on YouTube: best 1,303 views in 14 h (5 above 300).
  (1) The 28 Nov watch item recurred: live mode asked Gemini about stream RUglDhbZ7S4 (431 chat messages, 5 windows)
  1 min after its chat ended and got 400 INVALID_ARGUMENT "The YouTube video cannot be processed: no supported video
  format is available for it." (recording not processed yet) -> watch_failed, windows lost. `lib/gemini`: a 400 whose
  message says the video has no playable copy (`NOT_PROCESSED`: "video cannot be processed", "no supported video
  format", "media data is empty") is now `NotAccessible` like the 403 -> Watcher watch_wait, retried every run until
  `not_ready_retry_hours` (24) after the windows were found; other 400s stay plain errors (Researcher: such a Short ->
  `unavailable`, none in the Research tab so far). (2) GitHub delivered 1 Dec's 12:53 UTC Decider cron at 11:21 UTC
  2 Dec (22.5 h late; the delays keep growing: 7.7, 8, 14.4, 22.5 h): > 20 h after the last run, so it made the 2 Dec
  batch at 16:51 IST (11 clips), and the scheduler's 13:29 UTC start saw a run "2 h ago" and skipped: no evening top-up
  with the 13:07 UTC moments. decider.yml guard: a scheduler start now only counts runs the scheduler or the button
  started (a late cron run can't block it; a second run only tops up, no Gemini call when nothing is new); the cron
  still counts every run (20 h). Test runs the real guard with a fake `gh` that applies the guard's own jq filter.
  Alert: emoji / sticker pop-ups #2 viral for stream clips (72 h: 50% vs 26%): the skill is built (OFF, 2 Dec), both
  logos are in Drive `assets/` since 2 Dec 17:08 UTC, not tested yet; the Batch tab gets the hook_emoji / stickers /
  logo columns at the next Decider run. 343 tests.
- 2026-12-03 (2 Dec batch review + skills on for good): 2 Dec = first batch rendered with every skill forced on
  (USE_SKILLS): YouTube median 303 views after ~1 day (29 Nov: 4, best 45); best 1,315 (Five Star Chaos, satanic
  ritual easter egg); 5 of 9 >= 300. 3 dead (1-4 views, stuck at 1 after 6 h): ghost footsteps / security cam
  (GamerFleet, 4.5 h into a stream) + clothes bug (74) had the batch's 3 lowest Kallaway scores (6.0-6.7 vs
  winners 7.0-8.7) and quiet no-action moments with descriptive hooks; bodybuilder shave (7.2) died too.
  Owner: keep weak moments (rank lower, never reject); curiosity hooks: Decider prompt now demands a promise or
  an open question, never a description (2 Dec examples quoted); skills ON for good: experiments deadair,
  memesfx, bleep, centrelock, oneword = 1.0, edits.end_after_payoff default true (each still acts only when the
  clip fits); lib/skills sfx_meme_sound / sfx_ding have=True. Stickers stay OFF until reviewed (test tonight on
  the 3 Dec batch: 11 of 14 clips have stickers; the Watcher picked the VI logo for 11 of 14, owner keeps it for
  the test; hook emoji now max 2 of the same per batch, PR #82).

- 2026-12-04 (health check): (1) the scheduler's Scout run of 01:05 UTC failed in its guard: GitHub answered the
  guard's `gh api` jobs call with HTTP 502 and the step died (bash -e), so Scout was skipped and with it the whole chain
  (Tracker snapshots 19:06 -> 07:06 UTC, one Signals / Watcher / Gatekeeper round lost); GitHub delivered no Scout
  backup cron in between. Guards (Scout, Watcher, Researcher, Decider): each `gh api` call is tried 3 times (5 s,
  15 s); if GitHub still fails the job runs anyway ("running anyway" in the log: a double run costs a little quota, a
  skipped one a 6-hour cycle). Every chain start (5 dispatches + the next deep Researcher run) is tried 3 times too.
  Tests run the real guard scripts with a fake `gh` that fails like a 502. (2) Google answered the 5th deep Researcher
  run (05:27 UTC) with a bare 429 "Resource has been exhausted (e.g. check quota)." (no quota named, first time seen);
  it was taken as the daily limit, so the deep chain stopped at 301/350 calls, yet Flash-Lite served the Watcher at
  07:07 UTC, the same Pacific day. `lib/gemini`: only a 429 that names a quota ("Quota exceeded for metric ...",
  "exceeded your current quota", "limit:") ends a model's day; a bare one is `Busy` (a RateLimited): refunded, ~31 s
  wait, one retry, then the next model / a later run (Researcher: the Short stays for later; Watcher: watch_retry),
  logged once per model per run. Not fixed, owner asked: LiveChat has had no rows since 2 Dec 20:37 UTC: no live
  stream makes Scout's top 50 any more (score cut-off ~30k since 3 Dec; pollLive only polls live_now Candidates), so
  live mode is idle; idea: Scout always keeps the top 3 live_now records. Zooms are off on the 3 Dec renders by design:
  Playbook research.now.editing.zoom_ins = median winners 2 vs average 3 and `edits._verdict` (median kind) turns a
  flag off whenever winners <= average, though 86% of winners zoom (gaps.zoom_ins). 3 Dec batch: 14 clips (supply),
  8 rendered at 18:11-18:38 UTC with no `stk` tag (no stickers applied: USE_SKILLS didn't include stickers, or the
  Colab log says "stickers skipped"), 2 failed in yt-dlp's ffmpeg (exit 222 / 8). Day: chains 3/4, Researcher 300 analyses, Watcher 21 moments (16 ready, all with trick_fit + kallaway),
  Tests green; best post 2026-12-02-07 1,512 views. Alert: emoji / sticker pop-ups #1 viral for stream clips (72 h:
  38% vs 15%); the skill is built (OFF). 352 tests.
- 2026-12-04 (clips folder + yellow keyword fix): (1) Owner allowed drive.google.com,
  drive.usercontent.google.com and *.googleusercontent.com in claude.ai Settings > Capabilities so Claude's
  workspace can download clips. Renders now save to `GTA6 Clipper/clips/<date>/<brand>/` and previews to
  `GTA6 Clipper/clips/_debug/<date>/` (render_batch.CLIPS); the owner shares ONLY the `clips` folder as
  "Anyone with the link can view" (never the whole GTA6 Clipper folder: cookies.txt is a login). Claude then
  finds file ids with the Drive connector and downloads `https://drive.usercontent.google.com/download?id=<id>&export=download`.
  cleanup_posted looks in both the old and the new folders. (2) Bug: with one-word captions (on for good
  since 3 Dec) the yellow keyword (#FFD60A, style_force) never showed, because each chunk is one word.
  `render.phrase_keywords` groups the words into short phrases (sentence end / 0.45 s pause / 4 words) and
  colours each phrase's keyword_index word; word_by_word style uses it too. (3) Found in the 3 Dec review,
  NOT fixed yet (owner to decide): clips end 1.5 s after the LOUDEST sound (edits.plan end_after_payoff,
  min 8 s), then the loop ending's "natural" window (loop_window) can trim to ~6 s, so 5 of 8 clips
  (01/04/06/08/09) lost the Watcher's real payoff (e.g. 06's tip at 12-18 s, clip ends at 6.0 s). No stickers,
  logo or hook emoji appeared on 3 Dec either: most likely USE_SKILLS was not "stickers" (stickers share 0.0).
- 2026-12-04 (clip end fix, owner: "yeah do it"): the Watcher's moment is kept. `edits.plan` (end_after_payoff),
  the finished-sentence end and the loop ending (`loop_window(..., max_trim)`) may now take at most
  `edits.end_max_trim` (1.0 s) off the end of the moment. Before, the loudest sound was taken as the payoff
  (+1.5 s, min 8 s) and the loop's natural window trimmed 2 more seconds: 3 Dec clips 01/04/06/08/09 came out
  6-7 s and lost the real payoff. Next: teach the Watcher (rulebook from Kallaway + coaches + owner's taste,
  owner approves; hard rules; daily self-learning from an approved creator list, rules suggested daily and
  approved by the owner; backtest on the 2 Dec / 3 Dec videos before going live).
- 2026-12-05 (health check): all 55 runs green (chain 4/4 + 2 live-mode chains, LiveChat grew again on 4 Dec: 2
  streams; Decider 4 Dec = 16 clips; Watcher 6 moments, 5 ready, all with trick_fit + kallaway, using 8 of 45 calls;
  ~440 Shorts analysed). (1) Google's Flash-Lite daily 429 ("limit: 500") came at 16:58 UTC 4 Dec while our counters
  said ~260 (Researcher 259 + Decider 1): that day ~70 Shorts got a 503 "high demand" twice in the deep runs, and on
  29 Nov-3 Dec (no 503s) the Researcher's 350 + the others never met the limit, so Google counts 503 answers. Refunded,
  they let the Researcher use up the pool it shares with the Watcher's fallback and the Decider (the 22:46 and 02:02 runs
  then got 429s: 8 and 4 analyses). `Gemini(count_unavailable=True)` counts 503s; the Researcher sets it
  (`gemini.researcher.count_503`), so it stops at 350 real requests and leaves ~150; the Watcher and the Decider still
  refund 503s (their few calls must survive a busy hour). (2) The Watcher sent Signals windows past the video's end and
  Gemini answered 400 "the file or media data is empty, corrupted, or malformed", failing the whole call: 21 Nov
  JVXbhH7NRGw (window 45 s after the end), 28 Nov 0ILzDd0o3AI (1 of 5 windows 27 s after the end: 4 good windows lost),
  5 Dec F3GuK7d1jlo (32,735-32,775 s on a 32,751 s stream, asked twice). Not an unprocessed recording, as thought on
  3 Dec. `watcher.fit_windows` moves a window that runs past the end back inside (same length, ends at the end;
  duplicates dropped; unknown duration: unchanged); 6 windows that ended up to 23 s past the end but started >= 27 s
  inside had always worked. 361 tests. Owner side: last posts 2 Dec (3 Dec batch rendered, 4 Dec not); emoji / sticker
  pop-ups #1 viral for stream clips (50% vs 23%): the skill is built (2 Dec) but still OFF and untested.
- 2026-12-08 (health check): all 41 runs green (chain 4/4 + 1 live-mode chain, LiveChat: 1 stream, 346 bins; Researcher
  276 analyses for 350 calls by the deep chain 09:04-09:45 UTC 7 Dec, one run spent 64 calls on 503s (counted on purpose
  since 5 Dec); Watcher 17 new moments, all ready with trick_fit / kallaway / stickers, 11 of 45 calls; no quota errors,
  one bare 429 handled as busy). The 7 Dec batch (9 clips) got the simple fallback text: both models answered 503 "high
  demand", the Decider waited once (45 s) and gave up (also 21, 22, 24 Nov: 4 of ~23 batches). The fallback titles were
  broken: "GTA 6 The streamer does a wheelie on a bike in GTA 6", "... what a real life person would", Instagram line
  "... sitting on a" (278 of the 391 Watcher moments so far would have got a defective fallback title). Fix:
  `lib/gemini` `retry_waits` (one more round after each wait when every model is busy); `decider.make_gemini` waits
  `gemini.decider.busy_waits_seconds` [45, 120, 300, 600] (~18 min; the Decider's 503s are refunded; decide job timeout
  10 -> 30 min; the owner renders hours later). `decider.fallback_title` = "GTA 6 " + the Watcher's reason without its
  own "in GTA 6", leading "The" or "While ...," clause, first clause when too long; description line 1 without a second
  "GTA 6:"; Instagram first line cut on a whole phrase (`_cut_title`); modal verbs / wh-words never end a title.
  365 tests. Owner side: 6 + 7 Dec batches not rendered (last post 5 Dec); batches 7-9 clips since 5 Dec (supply:
  16 ready moments for 8 Dec). Alert: cuts on the beat #2 viral for stream clips (winners 43% vs 16%) since 7 Dec, not
  built (needs the owner's examples).
- 2026-12-08 (ref8 style, owner: no test round, straight to tonight's batch): owner sent 16 screen recordings of
  reference Shorts; measured with the reverse-video skill (Project doc claude/reference-teardown-2026-12-08.md; HF
  blocked in the chat workspace, so no Whisper/sound models: captions by OCR, SFX not measured). Owner approved all 21
  rules + 5 brand looks and chose: ALL old editing skills OFF for this style, overlapping rules rebuilt from the new
  numbers, Gemini picks the graphics per clip, the gta-editing-style-analysis skill NOT used. `settings.render.style_mode`
  = "ref8" -> `render_batch.render_ref8` (USE_SKILLS / TEST_SKILLS still use the classic renderer): `fetch` (download
  split out of render_one) -> Whisper -> swears shown as FCK (`newstyle.mask_swears`) -> reframe -> ONE Gemini editor
  call per clip on the YouTube window (`newstyle.ask_editor`, Flash-Lite, own budget `render.ref8.gemini` 40/day, counter
  Drive `GTA6 Clipper/_editor_usage.json`, Colab secret GEMINI_API_KEY now loaded in cell 5; no key -> no graphics):
  stage labels, tilted stickers, big emoji (brand set), red circle (OpenCV template tracking, stays put when lost),
  arrow, info card, countdown, reaction times -> layout: facecam -> split 50/50 (cam cropped to fill its half), else
  full-screen follow crop with a black title bar (hook) at the top (neon brands glow); while nobody talks (>= 1.2 s)
  the split goes full-screen gameplay -> "framing cuts" (100% <-> 112% zoom on word starts) at an interval set so source
  cuts + framing cuts ~ 31.4/min (`newstyle.cut_interval`; checker re-renders slower only if the cut finder sees > 1.6x
  the references, as it misses small framing jumps) -> one-word captions, all caps, brand font, on the seam / at 62%,
  each phrase's strongest word yellow / magenta / green in turn -> graphics pass -> `lib/flashes.py` (red tint on
  reactions, white flash on the cut after the longest pause, whip blur on up to 4 cuts) -> Drive. Brand looks: font Anton
  (Neon Getaway: Bebas Neue, new in settings.render.fonts; notebook cell 3 no longer stops on a font that fails to
  download), emoji sets wasted 💀😵 / neon_wanted 🚨😈 / busted 🤡😭 / getaway 🏎️💨 / five_star 🔥⭐, stickers in the accent.
  Not built: facecam grid (one stream per clip), sound effects (not measured yet; to measure in Colab). Classic path
  also got: split_band 0.5 + seam captions, stickers 1.0, flashes 1.0 (only used when style_mode = classic).
  Checked with real ffmpeg + libass on a synthetic split and full-screen clip through render_ref8 (fake Whisper, fake
  Gemini plan). Not verified live: Gemini editor answers, circle tracking on real gameplay. 374 tests.
- 2026-12-08 (Watcher taught from the two skills, owner: "do it right now"): the Watcher's same Gemini call now also
  scores (1-10) the style-short skill's story rules: hook_strange (a strange, specific thing already happening in the
  first second), stakes, escalation, turn (surprise ~two thirds in or later), promise_paid (the opening's promise paid
  off on screen), shows_not_tells -> Moments `story` (average); and the fit with the ref8 editing style from the
  reverse-video teardown: face_reaction (facecam visibly reacting early), talking (references talk almost non-stop),
  clear_target (one thing to circle) -> Moments `style_fit`. Prompt also: start ON the action (references' first action
  lands within ~0.25 s), end on the payoff or its reaction. Decider: + story_weight 0.3 x (story - 5) + style_fit_weight
  0.15 x (style_fit - 5); like Kallaway these only rank, never reject (owner's 29 Nov rule). New Moments columns at the
  end (added by ensure_tab). Only moments found from now on have the scores. 382 tests.
- 2026-12-08 (Watcher rescore mode, owner wants the new scores in today's batch): `python -m agents.watcher rescore`
  (Watcher workflow button, input mode = rescore; no Gatekeeper chain after it): ready Watcher moments <=
  decider.max_moment_age_hours (48) old with an empty `story`, grouped per video, <= 5 moment windows per Gemini call
  (`rescore_jobs`), Watcher budget + counter, max `gemini.watcher.rescore_max_calls` (15) calls; Gemini is told the
  segments ARE the clips and returns only scores (`RESCORE_SCHEMA`) -> `rescore_updates` writes ONLY story /
  style_fit (+ kallaway when it was empty) with sheets.set_values; times, quality, stickers, gate status untouched.
  Prompt text for the scores is shared with the normal prompt (`STORY_TEXT`). 388 tests (incl. main(["rescore"]) on
  fake sheets checking only those columns change).
- 2026-12-08 (evening render: every download failed): owner's Colab run of the 7 Dec batch: all 9 clips
  "ffmpeg exited with code 8", example downloads + Style Learner "HTTP Error 403: Forbidden" (YouTube refusing the
  video data; 2 sources private). yt-dlp was pinned at 2026.10.26 (six weeks old); bumped to 2026.12.6 in
  requirements-render.txt + requirements-signals.txt. Not a ref8 problem (failed in the download, before rendering).
- 2026-12-08 (ref8 review loop, round 1): owner's 8 rendered 8 Dec clips measured with the reverse-video skill against
  the 16 references (Project doc claude/ref8-loop-log.md). Right already: cut pace (median 30/min vs 31.4), caption
  size (4.4-5.0% vs 4.65%), one word, all caps, colour words, -14 LUFS. Owner chose many fixes per round (a re-render
  is slow): (1) whip blur now in the main pass BEFORE the captions (`newstyle.main_cmd(whips=)`), so the hook bar,
  captions and graphics never blur; red / white flashes stay on top. (2) stage labels / stickers max 3 words
  (`short_text`), labels shrink to fit (`fit_size`). (3) clips: minimum 8 s for every content type (rules
  clip_length_seconds, watcher.clip_min_seconds; was 15-20, 6 of 8 clips were padded to exactly 15 s and ended
  mid-word); the renderer ends right after the last finished sentence (else a pause between words) >= 8 s in
  (`newstyle.clean_end`, tag `end`). (4) first framing cut at ~0.3 s (refs 0.23 s); caption hold max 0.7 s
  (`ref8.caption_max_hold`). (5) part-time facecams: 16 samples, cam seen in >= 35% of them (`ref8.face_samples`,
  `face_min_share`); where the cam is off screen (`reframe.absent_spans`, >= 2 samples missing) the gameplay goes
  full screen (tag `camgaps`). (6) graphics "full" (owner): Gemini editor asked for heavy graphics (>= 1 emoji, >= 1
  circle or arrow, >= 3 labels/stickers, ~1 per 2 s; limits raised) and `ensure_graphics` adds an emoji on the
  biggest reaction when Gemini gave none. (7) the source creator's own burned-in captions: Gemini returns
  `source_captions_top`, the renderer crops the source above it (tag `capcrop`; circles/arrows mapped on the cropped
  frame). (8) Decider: moments with a story score < `decider.min_story` (6) never get into a batch (owner; empty story
  = not scored yet, allowed). Kept as is (owner): mild facecam boost, GTA V footage allowed. Findings not fixed:
  7 of 8 sources had no facecam at all; clip 02 opened on 5 s of flat underwater green (story gate should stop
  those). Checked on synthetic split + full clips through render_ref8. 400 tests.
- 2026-12-11 (health check): all 47 runs green (chain 4/4 + 1 live-mode chain; Researcher 350/350 calls by the deep chain
  18:59-19:58 UTC 10 Dec = 304 Shorts analysed, so the 02:02 daily and the late fresh run had no calls left; Watcher 17
  new moments, 16 ready, all with trick_fit / kallaway / story, 14 of 45 calls; Decider 10 Dec = 23 clips; no quota
  errors). Fixed: GitHub's `runs?status=success` list leaves out some successful runs (~2%: 2 of 59 Scout, 2 of 44
  Decider, 1 of 58 Researcher runs; the unfiltered list has them all), and all 4 guards read it. Scout's 19:05 UTC run
  was missing, so the 23:26 backup cron ran a chain 4.4 h after it (the 01:05 scheduler start was then skipped); the
  Decider's 13:29 UTC run was missing, so 10 Dec's 12:53 UTC cron, delivered 17 h late (06:13 UTC 11 Dec), made an
  early 7-clip 11 Dec batch at 11:43 IST (the evening scheduler run still tops it up). Guards now list the last 30 runs
  unfiltered and keep `conclusion == "success"` themselves (8 -> 30: a day of deep runs can push the daily Researcher
  run past 8). The test fake answers `?status=success` like GitHub (a run left out). Checked read-only against the
  live API (the Decider guard now sees 10 Dec 13:29). No new-trick alert (viral top 3 for stream clips all built).
  Owner side: last YouTube post 5 Dec; 10 Dec batch (23) not rendered. 404 tests.
- 2026-12-13 (health check): all 39 runs in 24 h green (chain 4/4; Decider 12 Dec = 9 clips, every usable moment;
  Researcher 350/350 calls by the deep chain 22:47-23:37 UTC 12 Dec = 347 Shorts analysed; Watcher 15 new moments, 13
  usable, all with trick_fit / kallaway / story, 14 calls; no quota errors). Fixed: `alerts.new_trick` said "NEW VIRAL
  TRICK not built yet: emoji / sticker pop-ups" (#1-#3 since 12 Dec) while ref8's Gemini graphics put emoji + stickers on
  every clip since 8 Dec (Batch tags `emoji,sticker`) and classic stickers are at 1.0: lib/skills `emoji_or_stickers`
  was never flipped to have=True. Now it counts as built (HAVE IT, Examples have_skill yes, part of `style.viral_tricks`
  for the Watcher's trick_fit). On today's sheet the alert becomes "no unbuilt trick in the viral top 5" (on the 02:03
  data: voiceover narration #5, 12 winners). New test: every trick a switched-on renderer skill adds must count as
  built. Built on #95 (unmerged) so the two CLAUDE.md entries can't conflict. Not fixed (owner's call): batch clip
  2026-12-12-05 + 2 ready moments come from The Weeknd's Game Awards performance video (casgaAIJcSs, song + cutscenes:
  claim risk); LiveChat idle since 12 Dec 07:47 UTC (no live stream in Scout's top 50). Owner side: last YouTube post
  5 Dec; 18 ref8 clips of 8-9 Dec rendered, not posted; 10-12 Dec batches (46 clips) not rendered. 405 tests.
- 2026-12-14 (health check): all 51 runs in 24 h green (one Researcher cron cancelled while the deep chain ran; chain
  4/4 + 4 live-mode chains, LiveChat 4 streams / 856 bins; Decider 13 Dec = 10 clips, every usable moment; Researcher
  350/350 calls by the deep chain 13:56-14:40 UTC 13 Dec = 324 Shorts analysed; Watcher 6 new usable moments, all with
  trick_fit / kallaway / story / style_fit; no quota errors). Fixed: (1) `alerts.new_trick` said "NEW VIRAL TRICK not
  built yet: fast cuts (8+ cuts)" (#1 for stream clips, 8 winners, since 13 Dec) while ref8's framing cuts keep every
  clip at the references' 31.4 cuts/min (8 cuts in a 15 s clip; the Batch tag cutsN counts only the added cuts):
  lib/skills `fast_cuts` now counts as built. On today's data (with #96) the alert becomes "no unbuilt trick in the
  viral top 5" and `style.viral_tricks` = fast cuts, zoom punch-ins, split-screen facecam. (2) Gemini answered 403 for
  two normal long uploads (-G3CZGKilpI, LDdxaVOHa-U; first tried 15 h / 8 h after publishing, probably age-restricted)
  on every run: 8 of the Watcher's 15 calls in 24 h, all on Flash, and each new Signals window restarted the 24 h
  wait. Since 28 Nov every 403 that cleared was a live VOD (9, within 0.5-4 h). Now a normal upload (kind long /
  short) refused twice -> watch_failed (`watcher.upload_refused_again`); streams keep waiting. Built on #96
  (unmerged). Owner side: 10-13 Dec batches (56 clips) not rendered, last YouTube post 5 Dec; the 13 Dec batch has 2
  more clips (05, 08) from The Weeknd's Game Awards video casgaAIJcSs. 407 tests.
- 2026-12-15 (health check): all 44 runs in 24 h green (chain 4/4 + 3 live-mode chains, LiveChat 3 streams; Decider
  14 Dec = 9 clips; Researcher 350/350 calls by the daily run + deep chain 02:02-03:28 UTC = 333 Shorts analysed;
  Watcher 13 new moments, all ready with trick_fit / kallaway / story / style_fit, 10 calls; no quota errors). Fixed:
  a 403 from Gemini is the MODEL's answer, not the video's. 30 Nov-14 Dec every Watcher 403 (~30) was a Flash call
  (counter), Flash-Lite later opened 8 of the 9 videos Flash refused (23 moments; LDdxaVOHa-U alone 7 ready on 14 Dec)
  and Flash never opened one it had refused; the 9th (ixA3VH_vvzo, a 10 h stream, 11 refusals 9-10 Dec) never reached
  Flash-Lite and was lost. Each video reached Flash-Lite only by luck (Flash busy or out of budget), because
  `lib/gemini` raised NotAccessible on the first model's 403. So #97's "probably age-restricted" was wrong: both of its
  uploads opened on Flash-Lite at 13:06 UTC 14 Dec. Now a 403 (or a not-processed 400) sends the request on to the
  next model; NotAccessible only when every model refused (or the others had no budget); a model that refused is not
  asked again after a busy wait; the log notes the first refusal per model per run. #97's give-up rule for uploads now
  means "every model refused twice". Built on #97 (unmerged): merging this merges #95-#97. `alerts.new_trick` still
  says fast cuts (#5, winners 45% vs 43%) only because #97 isn't merged. Owner side: last YouTube post 5 Dec; 10-14 Dec
  batches (65 clips) not rendered. 411 tests.
- 2026-12-16 (health check): all 50 runs in 24 h green (chain 4/4 + 4 live-mode chains, LiveChat 3 streams / 650 bins;
  Decider 15 Dec = 8 clips: 5 from the 12:53 cron delivered 21.5 h late at 10:21 UTC, 3 from the scheduler; Researcher
  116 Shorts analysed, the deep chain emptied the backlog at 00:08 UTC (169 of 350 calls that Pacific day; GitHub
  delivered 1 of 8 deep crons); Watcher 2 new ready moments, both with trick_fit / kallaway / story / style_fit, 13
  calls, 9 of them 403s; no quota errors). Fixed (Decider text): (1) a hook over 6 words was cut word by word and the
  broken text burned into the clip: "Worst time to run out of" (2026-12-15-08), "Bro what is happening in GTA"
  (12-10-13), "I am actually on time for" (11-24-11), "Bro is playing GTA 6 in" (11-22-01), "GTA 6 on PS5 Pro has"
  (11-18-13). `decider._cut_words` cuts like `_cut_title`: ends before the phrase the cut broke (BREAKS + in / on / at /
  of / for / from ...) when >= half is left, never on a dangling word or a split name (GTA, Vice), stops at a comma,
  keeps a cut question's "?"; the fallback hook (Watcher's hook idea) is no longer pre-cut. (2) Gemini sometimes put both
  topic hashtags in one string and the clean-up glued them: #GTA6RobberyFunnyGTA, #GTA6PoliceGamingFail,
  #GTA6GameplayViceCity (15 Dec 13:29 run), #GTA6MomentsGTA6Moments (9 Dec), #funnyTechnoGamerz, #GTA6Policegaming
  (6 Dec). `decider.topic_tags` splits on "#" and ",", drops repeats in any case. Built on #98 (unmerged): merging this
  merges #95-#98. Seen, fixed by #98: Flash refused Techno Gamerz's v4u6ag51rnE ("I RENTED $500K LAMBORGHINI", long,
  3.2M views in a day, 2 comment windows found 13:06 UTC 15 Dec) on all 8 tries and Flash-Lite was never asked; on main
  its windows expire at the first Watcher run after 13:07 UTC 16 Dec (watch_failed). `alerts.new_trick` = fast cuts (#3,
  2 of 6 rising stream clips) only because #97 isn't merged; with it (offline, today's sheet) the alert becomes cuts on
  the beat (#4, 33% vs 13%). Owner side: last YouTube post 5 Dec, last render 9 Dec; 10-15 Dec batches (73 clips) not
  rendered. 413 tests.
