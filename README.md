# iCloud Mail Organizer (OpenAI)
LLM-assisted iCloud inbox triage over IMAP with conservative safety defaults.

## Overview
This project helps organize iCloud Mail by classifying messages into practical categories (`receipts`, `finance`, `work`, `newsletters`, `social`, `travel`, `personal`, `keep`, `delete`) using an OpenAI model.

The script is designed for safe iteration:
- **Dry run by default** (no mailbox changes).
- Every model decision is written to a CSV log for review.
- `delete` decisions are moved to **AI Review Delete** unless you explicitly allow permanent deletion.

## Key features
- IMAP connection to iCloud (`imap.mail.me.com`).
- Batch classification with structured JSON schema enforcement.
- Conservative fallback behavior: invalid/missing model outputs default to `keep`.
- Mailbox-folder automation (`AI Finance`, `AI Receipts`, `AI Work`, etc.).
- Safe operational modes for review-first workflows.

## Safety-first workflow
1. Run a dry run and inspect the decision CSV.
2. Re-run with `--apply` to move emails into review folders.
3. Use `--allow-delete` only when you are fully confident in your policy.

## Requirements
- Python 3.10+
- iCloud app-specific password
- OpenAI API key

## Installation
```bash
python3 -m pip install -r requirements.txt
```

## Configuration
Set environment variables (or use a local `.env` that is not committed):
```bash
export ICLOUD_EMAIL="you@icloud.com"
export ICLOUD_APP_PASSWORD="xxxx-xxxx-xxxx-xxxx"
export OPENAI_API_KEY="sk-..."
export OPENAI_MODEL="gpt-4.1-mini"
```

Environment variable details:
- `ICLOUD_EMAIL`: iCloud account email.
- `ICLOUD_APP_PASSWORD`: Apple app-specific password for IMAP access.
- `OPENAI_API_KEY`: API key for OpenAI requests.
- `OPENAI_MODEL` (optional): defaults to `gpt-4.1-mini`.

## Usage
Dry run (recommended first):
```bash
python3 icloud_llm_cleaner_openai.py --limit 25
```

Apply moves after review:
```bash
python3 icloud_llm_cleaner_openai.py --limit 100 --apply
```

Allow permanent deletion for `delete` decisions (high risk):
```bash
python3 icloud_llm_cleaner_openai.py --limit 100 --apply --allow-delete
```

Process oldest messages first:
```bash
python3 icloud_llm_cleaner_openai.py --limit 50 --oldest-first
```

Custom log path:
```bash
python3 icloud_llm_cleaner_openai.py --limit 50 --log ./logs/review.csv
```

## Command options
- `--mailbox`: mailbox/folder to scan (default `INBOX`)
- `--limit`: number of messages to process
- `--batch-size`: messages per model call (1-25)
- `--oldest-first`: process oldest first instead of newest
- `--apply`: apply IMAP move/delete actions
- `--allow-delete`: permanently expunge delete-classified emails
- `--log`: custom CSV output path

## Folder behavior in apply mode
When `--apply` is enabled, messages are moved into:
- `delete` -> `AI Review Delete` (unless `--allow-delete`)
- `newsletters` -> `AI Newsletters`
- `receipts` -> `AI Receipts`
- `work` -> `AI Work`
- `personal` -> `AI Personal`
- `social` -> `AI Social`
- `travel` -> `AI Travel`
- `finance` -> `AI Finance`
- `keep` -> left in place

## Privacy and data handling
- No credentials are hardcoded in source.
- Credentials are read from environment variables.
- CSV logs default to `logs/` and are ignored by git.
- Historical CSV patterns (`icloud_cleaner_decisions_*.csv`) are also ignored by git.

## Publishing checklist
- Verify `.env` is not committed.
- Verify no CSV logs are staged.
- Run `git status` and inspect staged files before push.

## License
This project is licensed under the MIT License. See `LICENSE`.

## Third-party notices
See `THIRD_PARTY_NOTICES.md` for dependency licensing pointers.
