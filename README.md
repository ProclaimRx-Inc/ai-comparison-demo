# NoclaimRx

Internal chat app for exploring data with an LLM. **Next.js 16** (App Router), **React 19**, **TypeScript**, **Tailwind CSS**, **shadcn/ui**, and **Clerk** for authentication. Conversations live in the browser (**localStorage** only—no chat database).

The **library** is a set of **static files** under `public/library/` (mostly CSV). Users check which files to include; the **server** loads those files from disk and attaches them to the model prompt—no upload UI.

---

## Features

- **Sign-in** with Clerk; everything except `/sign-in` is protected.
- **Chat** at `/chat` with **multiple sessions** (sidebar). The active session id is in the URL: `/chat?c=<sessionId>`. `/` redirects to `/chat`.
- **Model picker** (OpenAI, Anthropic, Google Gemini)—allowlisted ids in `lib/llm-models.ts`. Choice is stored in **localStorage**.
- **Library panel** on the chat page: pick files, preview, rough **token / row / column / size** metadata, **export** current session as JSON.
- **Token estimate** in the header (library files use offline provider counts; message turns use a rough estimate) via `POST /api/chat/token-estimate`.
- **System prompt** is **checked library files only** (wrapped plaintext + doc preamble in `lib/llm-chat-providers.ts`). No per-model base prompt files.

---

## Tech stack

| Area | Notes |
|------|--------|
| Framework | Next.js **16.2**, App Router |
| UI | Tailwind v4, Radix/shadcn components |
| Auth | `@clerk/nextjs` |
| LLMs | `openai`, `@anthropic-ai/sdk`, `@google/generative-ai` (routed in `lib/llm-chat-providers.ts`) |
| Package manager | **pnpm** (`packageManager` in `package.json`); `npm` works for one-off scripts if you prefer |

---

## Local development

```bash
pnpm install
# Add Clerk + provider keys to .env.local (see below)
pnpm dev
```

- **Build:** `pnpm build` runs **`prebuild`**, which executes `node scripts/generate-library-token-meta.cjs` so library metadata stays in sync with `public/library/` (see [Library file updates & build metadata](#library-file-updates--build-metadata)).

---

## Auth: `proxy.ts` (not `middleware.ts`)

Next.js 16 deprecates the root **`middleware.ts`** name in favor of **`proxy.ts`**. This repo uses **`proxy.ts`** at the project root with **`export const proxy = clerkMiddleware(...)`** so Clerk runs at the edge-compatible entrypoint. Public routes: `/sign-in`, `/sign-up` (see `proxy.ts`).

---

## Chat API and library behavior

- **`POST /api/chat`** — body includes `messages`, `model`, and **`selectedLibraryIds`** (manifest entry ids). The server resolves files from `public/library/` and builds the same document blocks the UI would show; it does **not** trust client-sent file blobs for library content.
- **`POST /api/chat/token-estimate`** — same `selectedLibraryIds` to estimate prompt size for the next turn.
- **`POST /api/chat/system-preview`** — optional debug view of the composed system string for the current model + selection.

**Oversized library files:** each row shows token count and fit for the **currently selected model**. Files that exceed that model’s context window are disabled (server + UI). Every allowlisted model has a ~1M-token window (see `lib/model-context-limits.ts`), so no file in the current library is blocked.

**One combined library (SCRUM-2014):** the library is a single slice of the full Neurexa data: one 12-month window (2024-07-01 to 2025-06-30) and one sample of 170 HCPs, so every file joins to every other (Rx → claims → patients, calls/email/samples/speaker programs → HCPs). With every file checked it is about 583k tokens on Claude Opus 4.7 and 682k on Gemini, so the whole library fits every allowlisted model (all have a ~1M window). `data_guide.md` describes the files and keys for the model. The same files are loaded into the Proclaim platform's Noclaim workspace, so both demos answer from identical data. This replaced SCRUM-1197's per-file truncation, which cut each file to a different date window and left almost nothing joinable.

---

## Static library (`public/library/`)

| File | Role |
|------|------|
| **`manifest.json`** | Array of `{ id, name, path }`. `path` is relative to `public/library/`. |
| **`*.csv`** (etc.) | Committed data files referenced by the manifest. |
| **`library-token-meta.json`** | Generated: per-file **estimated tokens** (chars÷4 on the same wrapped plaintext shape as the API), **row/column counts**, **file size**. The chat library UI reads this. |
| **`library-token-meta.json`** also carries, per file, a detected **`dateRange`** (date column + min/max) shown for every file. |
| **`library-full-file-stats.json`** | Legacy frozen-stats overrides for the older **header + 100-row** guardrail (see below). Empty for the current library. |

Large **`.parquet`** sources can live next to CSVs for local rebuilds but are **gitignored** (`public/library/*.parquet` in `.gitignore`).

---

## Library file updates & build metadata

Whenever you **add, remove, or materially change** a library file or a **`manifest.json`** entry, refresh the generated JSON so token estimates, row counts, and truncation stay correct.

### What runs automatically

`package.json` **`prebuild`** runs:

```bash
node scripts/generate-library-token-meta.cjs
```

So a normal **`pnpm build`** updates metadata before production bundles.

### What the script does

1. Reads **`manifest.json`** and each listed file under `public/library/`.
2. For each file, computes the same **wrapped plaintext** shape the chat API uses and estimates tokens as **`ceil(chars / 4)`** (rough lower bound, not vendor tokenizer output).
3. Writes **`library-token-meta.json`** (`byManifestId`, `byFilePath`, `fileStats` keyed by `path`).
4. For each CSV, detects a **date column** and records its min/max as **`dateRange`** in `fileStats` (shown for every file in the UI).
5. Merges any **`library-truncation.json`** entry into the matching `fileStats` as a **`truncation`** block. The current library has none.
6. **Large CSV guardrail (legacy fallback):** if estimated tokens for a `.csv` are **> 1,000,000** and the path has **no** force-truncation entry, it **rewrites that CSV on disk** to **header + 100 data rows** and records the **pre-truncation** stats in **`library-full-file-stats.json`**. Rebuild with `scripts/build_combined_library.py` (below) rather than relying on it.

If you **shrink** a file enough that it no longer needs frozen stats, **remove its key** from `library-full-file-stats.json` before re-running the script so stats recompute from the actual file.

### Rebuilding the combined library (SCRUM-2014)

**`scripts/build_combined_library.py`** rebuilds every library file from the full Neurexa parquets in `s3://neurexa-neurexa/<table>/`. It is deterministic: the same sources and `--cohort` give the same HCPs (it prints a cohort fingerprint) and the same files.

- **Window:** 2024-07-01 to 2025-06-30, the only 12 months where every activity source has data.
- **HCPs:** a hash sample of HCPs with Rx in the window, 75% "engaged" (rep calls and email in the window too) and 25% Rx-only. Every HCP-level file is limited to them; patients and claims follow their Rx.
- **Combined tables:** `hcp` folds in specialty names and the specialty/ZIP file; `claims` folds in claim processing as one date per milestone; `paid_media_weekly` merges paid search, paid social and digital media by week and channel.
- **National files** (paid media, website, copay, marketing cost) keep the whole market for the window.

```bash
# 1. Full sources (gitignored; prod-pcrx profile on our machines)
for s in claims_processing_activity claims_status copay_activity cost_activity \
         digitalmedia_activity dim_hcpspecialty dim_patient email_activity hcp_list \
         hcp_prescribing_activity hcp_specialty_zip paidsearch_activity \
         paidsocial_activity sales_rep_call_activity sample_activity \
         speaker_activity speaker_hcp_activity website_activity; do
  aws s3 cp --recursive "s3://neurexa-neurexa/$s/" "data-src/$s/" --profile <profile> --only-show-errors
done

# 2. Build (pip install duckdb pyarrow pytz); --measure prints real Claude token counts
python3 scripts/build_combined_library.py --source data-src --measure

# 3. Refresh token meta, then exact per-model counts
node scripts/generate-library-token-meta.cjs
pnpm precalculate-library-tokens
```

Size the library with `--cohort` (default 170). Keep the Gemini total, the highest of the six models, well under its 1,048,576-token window so there is room left for the conversation. `--parquet-out <dir>` writes the same tables as parquet for loading into the Proclaim workspace.

### Typical workflow for a new dataset

1. (Optional) Keep a **`.parquet`** in `public/library/` for local-only regeneration (ignored by git).
2. Convert or export to **UTF-8 CSV** — helper: `scripts/parquet_to_csv.py` (requires `pyarrow`):

   ```bash
   python3 -m venv .venv-parquet && . .venv-parquet/bin/activate && pip install pyarrow
   python3 scripts/parquet_to_csv.py public/library/source.parquet public/library/source.csv
   ```

3. Apply any **column/row filters** you want (spreadsheet, Python, etc.). For complex pipelines (joins, date normalization, dropping columns), use a **one-off script** or notebook; the repo does not enforce a single ETL format beyond “valid UTF-8 text the model can read”.
4. Add an entry to **`manifest.json`** (`id` stable for stored `localStorage` selections).
5. Run **`node scripts/generate-library-token-meta.cjs`** (or **`pnpm build`**) and commit **`library-token-meta.json`**, the CSV/text file, **`manifest.json`**, and **`library-full-file-stats.json`** if it changed.
6. Optionally run **`pnpm precalculate-library-tokens`** (requires API keys in `.env`) to refresh per-model provider token counts in **`library-token-meta.json`**.


---

## System prompt

The model **`system`** string (Anthropic `system`, OpenAI `system` message, Gemini `systemInstruction`) contains **only wrapped library file text** (`lib/llm-chat-providers.ts`). When nothing is checked, no system string is sent.

---

## Environment variables

| Variable | Purpose |
|----------|---------|
| **Clerk** `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY`, `CLERK_SECRET_KEY`, … | As in your Clerk dashboard / Vercel project. |
| `OPENAI_API_KEY` | OpenAI models (`gpt-*`). |
| `ANTHROPIC_API_KEY` | Anthropic models (`claude-*`). |
| `GEMINI_API_KEY` (or `GOOGLE_GENERATIVE_AI_API_KEY` / `GOOGLE_API_KEY`) | Gemini models. |

Only configure providers you actually use. Redeploy after changing env vars on Vercel.

---

## Deploy (Vercel)

1. Connect the repo; ensure env vars above are set for **Production** (and **Preview** if needed).
2. Push to trigger a build; **`prebuild`** refreshes library metadata during `pnpm build`.
3. After changing **`public/library/`** assets, hard-refresh the chat page if the browser caches old `manifest.json` / `library-token-meta.json`.

---

## Useful paths

| Path | Description |
|------|-------------|
| `app/(protected)/chat/` | Chat UI and session handling |
| `app/api/chat/` | Chat, token estimate, system preview routes |
| `components/chat-library-panel.tsx` | Library list + metadata + preview |
| `lib/library-resolve-server.ts` | Manifest + file read + “blocked selection” checks |
| `lib/library-file-token-policy.ts` | Per-model library file token lookup + context-window blocking |
| `scripts/generate-library-token-meta.cjs` | Metadata + dateRange + merged truncation block (legacy CSV guardrail) |
| `scripts/build_combined_library.py` | Rebuild the whole library: one window, one HCP sample, every file joinable (SCRUM-2014) |
| `scripts/parquet_to_csv.py` | Parquet → UTF-8 CSV helper |
| `proxy.ts` | Clerk auth at the network boundary |
