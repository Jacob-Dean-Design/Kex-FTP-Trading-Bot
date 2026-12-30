# KEX-FTP signals

Live Up or Down signals for Bitcoin 5 minute markets on Polymarket US.

The whole site is `index.html`. It has no server and no keys.

## Live site

https://jacob-dean-design.github.io/Kex-FTP-Trading-Bot/

GitHub Pages publishes it from the `main` branch, `/ (root)` folder. To turn that on, open Settings, then Pages, choose "Deploy from a branch", pick `main` and `/ (root)`, and Save. Changes pushed to `main` go live in a minute or two.

## Where the prices come from

All public, with no key: Polymarket US (blue line, target, costs, results), Coinbase (candles and live trades) and Binance (the one second prices the call rules use).

On a computer the page is exactly one screen: numbers on top, the chart on the left, the call, prices and chat on the right. Below 1000 pixels it is one column.

The chart moves like a trading chart: drag, wheel or pinch, drag a scale to stretch it, double-click to go back. How it looks is under Settings (`NORMAL` and `LIMIT` in `index.html`) and is kept in the browser.

The chat is the public comments on Polymarket's international site for the same markets, asked for every 30 seconds. It is shown as plain text. Adverts, web addresses and messages reported on Polymarket are left out (`advert` in `index.html`).

Polymarket US allows 25 requests a second from one internet connection. This page sends it about 2 a second, fewer in a hidden tab, none while a trade goes out, and rests when the limit was reached.

Coinbase has no candles shorter than 1 minute, so the 15 second ones are built in the page from its live trades, plus the latest ones asked for when you open them. They go back about 30 minutes.

Support and resistance lines and zones are kept in your browser. While the site is connected to KEX-FTP Trader, both show the same ones.

## One-click trading

`trader/` is KEX-FTP Trader, a small app for your own computer (`kex-ftp-trader.zip` is the download). The site sends a click to it at `127.0.0.1:8770`, and it places the order with your Polymarket US key. Never put a key in this repository: it is public.

The app accepts trades only from its own page and from `https://jacob-dean-design.github.io`, and only after you allow it in its Settings. The site can't read the key, turn on real money or change your limits. The app's own page shows this site's chart and calls in a sealed frame (`#embed`), which can't reach the app. The app tells it only when you bought, which side and at what price, for the "Bought Up" mark, at which heights the take profit lines are, and whether to fill the space it gets (`fill`). The app draws that line over the frame and handles the dragging itself, so the site can't change an order. Take profit is a real order waiting on Polymarket US. If the site's address changes, change `SITE` in `trader/kex_trader.py`.

Only Bitcoin's 5 minute market is shown, and the app trades no other. The chart can still show the 15 minute market inside an app from before 31 December 2026 (`RULES[900]`). To bring Ethereum and Solana back, add `'eth'` and `'sol'` to `SHOW_COINS` in `index.html`. Their prices are still read in the background, because the "All three agree" rule needs them.

The track record is hidden. To bring it back, set `SHOW_RECORD` to `true` in `index.html`.

## Changing the rules

The rules are in `RULES`, in the script marked `engine`. Live calls and the track record use the same rules. After a change, also change `rec2:` to `rec3:` (one place, in `KEY`), so old saved results are worked out again.

For research and education. Not financial advice. No rule here has a proven profit.
