# record-finder

Hourly Discogs deal-finder for First Press, with alerts on Telegram.

## Schedule

- **~4am UK**: the big daily scan (up to ~2.5 hours).
- **~7am UK**: digest, Google Sheet update, and Telegram commands.
- **Run workflow** button on the Actions tab runs a full scan any time.

## What each scan does

1. **Watched sellers.** Reads each seller's new listings (their whole shop on
   the first pass) and compares every listing with Discogs' suggested price
   for its grade.
2. **Your records.** Price-checks a rotating slice of the records you stock
   or have sold on Discogs, looking for unusually cheap copies of scarcer
   titles.
3. **Alerts.**
   - 🔥 Instant: 70%+ below Discogs' suggested price (and £10+ under it).
   - 📦 Batch: a seller with 50+ finds gets one message listing them.
   - 🗞 Digest at 7am UK time: everything else, ranked.

## The sheet

- **Sellers**: one row per seller, built from live formulas on Finds. Yellow boxes
  (min/max price, min vibes, format, min records) re-filter it instantly. Created once;
  your settings are kept.
- **By seller**: each seller's records, with filter controls in K:L (max/min cost,
  max Discogs price, grade, format, min vibes). Column H "Show" is TRUE for rows that
  pass; seller totals count only those. Controls are kept between runs.
- **Finds**: every live find, one row each.

## Still for sale?

Each daily scan re-checks earlier finds (least recently checked first, ~25 minutes'
worth). Sold or removed listings, and ones whose price went up past the rules, are
dropped from the sheet (both tabs) and the digest. The sheet shows only finds that were
still for sale when last checked.

## The seller pool

- **Your sellers** (added by you or from your purchase history): checked every hour.
- **Discovered sellers**: the finder samples recent Discogs listings through the
  official API to find active UK/EU shops (98%+ rating, 50+ ratings, 150+ for sale),
  growing towards 1,000 sellers (max 30% Europe). They're split into 7 groups,
  one group checked per day, so the whole pool is covered every week.
- Sellers with 3+ finds in 30 days are promoted to daily checks. Discovered
  sellers with nothing after 4 weekly checks are retired, freeing a slot.

## What counts as a find

- Media VG+ or better; sleeve VG+ or better, or a generic sleeve; seller 98%+ with 10+ ratings
- Ships from anywhere (UK ranked first, then Europe, then the rest)
- Budget sliding scale on the record price vs Discogs' suggested price: at or under it at £5 or less, 10% below at £10, 20% at £15, 30% at £20; £20–£60 only if 50%+ below; nothing over £60
- Postage defaults to £5 UK / £10 Europe / £20 elsewhere when the listing doesn't say

Each find shows the Discogs price, your likely shop price (what you sold or
listed that record for, otherwise Discogs × 0.92, your typical ratio) and
the margin at that shop price. Ranking weighs the discount, how well it fits
the styles you stock, UK first, and seller rating.

All thresholds are settings at the top of `finder.py`.

## Telegram commands

| Command | What it does |
|---|---|
| `/add name [name2 …]` | Start watching sellers |
| `/remove name` | Stop watching a seller |
| `/list` | Watched sellers |
| `/status` | Scan progress |
| `/digest` | Send the digest now |

Commands are picked up at the next run (4am / 7am, or a manual run).

## Privacy

This repository is public. Tokens are GitHub secrets; the seller list,
finds and price data live in the Actions cache, never in the code or logs.
Run logs show counts only.

## Secrets

`DISCOGS_TOKEN`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, optional `SELLERS`
(comma-separated starting list).

## Vibes score (0-10)

How credible / cool a record is. Shown on every find and used in ranking; never
used to filter anything out. Built from:

- **Collector heat** (Discogs want ÷ have). Records everyone owns and nobody chases
  score low (Cliff Richard, Foreigner ≈ 0.07); cult records score high (Can, Shuggie Otis ≈ 2).
- **Community rating** on Discogs, shrunk towards average when few people rated it.
- **Scene**: weights for Discogs styles and MusicBrainz artist tags (krautrock, spiritual
  jazz, post-punk high; easy listening, AOR, schlager low). Edit `STYLE_VIBES` / `TAG_VIBES`.
- **Devotion** (ListenBrainz, free): listens per listener. Cliff Richard 10, Foreigner 22,
  Can 36, The Mars Volta 82.

Examples: James Last 0.8, Cliff Richard 1.7, Foreigner 2.4, Dire Straits 5.4,
The Mars Volta 6.3, Talking Heads 7.0, Can 8.7.
