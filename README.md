# record-finder

Hourly scan of chosen Discogs sellers' inventories. Anything priced well
below Discogs' suggested price for its condition is sent to Telegram.

## How it decides

A listing is flagged when all of these are true (defaults in `finder.py`):

- Media grade VG+ or better
- Seller feedback 98%+ with at least 10 ratings
- Discogs' suggested price for that grade is at least **1.5×** the asking price plus postage
- …and at least **£6** more than price plus postage

Every candidate is re-priced in GBP by Discogs before an alert is sent.

## Managing it from Telegram

| Command | What it does |
|---|---|
| `/add seller_name` | Start watching a seller (several names at once is fine) |
| `/remove seller_name` | Stop watching a seller |
| `/list` | Show watched sellers |
| `/status` | Show scan progress |

Commands are picked up at the next hourly run.

## Privacy

This repository is public. Tokens are GitHub secrets, and the seller
list and finds are kept in the Actions cache, never in the code or the
logs. Run logs only show counts.

## Setup

Repository **Settings → Secrets and variables → Actions → New repository secret**:

- `DISCOGS_TOKEN`
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`
- `SELLERS` (optional, comma-separated starting list)
