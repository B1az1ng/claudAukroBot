# claudAukroBot

A Telegram bot that watches Czech second-hand marketplaces — **Aukro**, **Bazoš** and **Sbazar** — and alerts you when a used phone, tablet or laptop is listed cheaply enough to resell at a profit.

Built in Python with the help of [Claude](https://claude.ai).

## What it does

- **Scrapes search pages** you choose on Aukro, Bazoš and Sbazar and picks up new listings and price cuts.
- **Recognises the model** (iPhone, iPad, AirPods, MacBook, gaming laptops…) and its condition from the title and description, and flags defects, locked devices and likely fakes.
- **Estimates the market price** from samples it collects across the marketplaces (or from prices you set by hand).
- **Calculates real profit**: purchase price, shipping, Aukro fees and your selling costs, checked against your minimum profit and ROI.
- **Sends Telegram alerts** for deals, "almost a deal" offers with a suggested haggle price, and reminders before Aukro auctions end.
- **Keeps itself running**: a supervisor restarts crashed services, warns you when a site stops returning listings (block or layout change), and sends a daily summary.

## Architecture

`main.py` is a supervisor that starts and watches these services:

| Service | Role |
|---|---|
| `scraper_aukro.py`, `scraper_bazos.py`, `scraper_sbazar.py` | Read search pages and store listings |
| `market_builder.py` | Collects price samples to estimate market prices |
| `arbitrage_engine.py` | Classifies listings and decides what is a deal |
| `auction_watcher.py` | Tracks Aukro auctions and their end times |
| `notifier_bot.py` | Sends Telegram messages |

Data is stored in a local SQLite database (`market_arbitrage.db`).

## Setup

Requires Python 3.10+.

```bash
git clone https://github.com/B1az1ng/claudAukroBot.git
cd claudAukroBot
pip install -r requirements.txt
```

1. Create a Telegram bot with [@BotFather](https://t.me/BotFather) and get your chat ID.
2. Copy `.env.example` to `.env` and fill in the required block:
   ```
   TELEGRAM_BOT_TOKEN=...
   TELEGRAM_CHAT_ID=...
   AUKRO_URLS=https://aukro.cz/...|https://aukro.cz/...
   BAZOS_URLS=https://...
   SBAZAR_URLS=https://www.sbazar.cz/hledej/iphone%2013
   ```
   Separate several search URLs with `|`. All other settings (minimum profit, ROI, selling costs, notification options) are optional and documented in `.env.example`.
3. Optional:
   - `market_queries.example.txt` → `market_queries.txt` to choose which models the market builder prices.
   - `manual_prices.example.json` → `manual_prices.json` to set market prices by hand.

## Run

```bash
python main.py
```

Only one instance can run per database. Logs go to `logs/`.

Useful extras:

```bash
python near_miss.py   # report of offers that almost passed the thresholds
pytest                # run the tests
```

## Disclaimer

This is a personal project for finding resale deals. Scrape responsibly, respect each site's terms of use, and always check a listing yourself before buying.

## License

MIT
