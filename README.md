# KEX-FTP signals

Live Up or Down signals for Bitcoin, Ethereum and Solana 5 and 15 minute markets on Polymarket US, with a track record.

Everything is in `index.html`. There is no server, no key and nothing to install. Double-click it to run it on your computer.

## Live site

https://jacob-dean-design.github.io/Kex-FTP-Trading-Bot/

GitHub Pages publishes it from the `main` branch, `/ (root)` folder. To turn that on, open Settings, then Pages, choose "Deploy from a branch", pick `main` and `/ (root)`, and Save. Changes pushed to `main` go live in a minute or two.

## Where the prices come from

All public, with no key: Polymarket US (blue line, target, costs, results), Coinbase (candles) and Binance (the one second prices the call rules use).

## Changing the rules

The rules are in `RULES`, in the script marked `engine`. Live calls and the track record use the same rules. After a change, also change `rec1:` to `rec2:` (one place, in `KEY`), so old saved results are worked out again.

For research and education. Not financial advice. No rule here has a proven profit.
