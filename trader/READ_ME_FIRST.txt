KEX-FTP TRADER

Sends trades to your own Polymarket US account from this computer. You need Python 3.10 or newer.

1. Unzip this folder and keep the files together. If the older US Trader is open, close it first.
2. Double-click start.bat. (Mac or Linux: python3 kex_trader.py)
   The first run installs Polymarket's own Python package.
3. A page opens at http://127.0.0.1:8770, with $1,000 of practice money.
4. Press Connect account and paste your Polymarket US key. It stays on this computer.
5. To trade from the KEX-FTP signals website, open Settings and tick
   "Let my KEX-FTP signals website send trades". Then press Connect on the website.
6. For real money, press Practice at the top of this page. It turns off when you close the app.

GOOD TO KNOW
- The app trades one market: Bitcoin, 5 minutes. A trade you made in another market with an older version stays
  under Positions until it ends, and you can still sell it there.
- One click on Buy Up or Buy Down sends the order at once. There is no second question.
- Sell Up and Sell Down sell everything you hold on that side of the market on show, at once.
  A waiting take profit is taken off first, so nothing is sold twice.
- A sell gets the best price on offer when it arrives. If the price drops while your click is on its way, it still
  sells, up to 20 cents below the price you clicked. If it has dropped further, nothing is sold and your take profit
  stays, so click again to take the new price. You can change the 20 in Settings. 99 sells at any price.
  A buy is stricter: it pays at most 2 cents more than the price you clicked.
- The amount you type stays until you change it. Practice and real money each keep their own.
- Your take profit is the green line on the big chart. Drag it to move the take profit. The real order changes
  once, when you let go. Press Escape before letting go to leave it as it was. With no take profit set, drag
  the dashed green line beside the price instead. There is no line until you buy, and it goes away once the
  trade is sold or the market ends.
- The Bitcoin chart is in dollars and a take profit is in cents, so read the line by its tag, not by the dollar
  scale. It is above the price for Up and below it for Down, and it stays at that level so it is easy to grab.
  It sells when the odds reach the price on the tag, which can be before Bitcoin's price gets to the line. If
  Bitcoin gets there first, the line moves on, and the tag still shows the real take profit and the price now.
- Up odds and Down odds are in cents: they show your entry, the price now and the take profit where they are.
- The line can't be dropped at or below the price now, because that would sell at once. If Polymarket US turns
  the new order away, the app puts the old take profit back and says so.
- On the Bitcoin chart, "Bought Up" or "Bought Down" marks Bitcoin's price when you bought.
- The Finished row shows whether the last markets ended Up or Down. A result takes about a minute to come in.
- The chart and the calls are the KEX-FTP website's. The app tells that chart only when you bought, which side
  and at what price, and where the green line is. It can't see the rest of your account or your
  key, and it can't move your take profit: the app draws the line on top and sends the change itself.
- Move the charts like a trading chart. Drag to go back in time, turn the wheel or pinch to zoom, and drag the
  prices or the times to stretch that scale. Double-click a scale, or press Reset, to go back to normal.
- Chart settings changes the candle size, the gap between candles, the height of the volume, the blue line and
  the grid. The app remembers your choices and uses the same candle size on Up odds and Down odds.
- If you move a chart so far that the price now is out of sight, the green line waits at the edge, and you can
  still drag it. Press Reset to see both in place again.
- The Candles button above the chart turns the candles off, so only the Polymarket line and the volume are left.
  The app remembers your choice.
- Support and Resistance above the chart draw lines and zones: click for a line, drag for a zone. The app and
  the website show the same drawings while they are connected.
- Polymarket US allows 25 requests a second from one internet connection, and your other programs and open
  pages count too. The app stays well under that, and your buys and sells go before everything else. If
  Polymarket US still turns an order away, the app says so and doesn't send it again by itself.
- Your limits are in Settings: the largest single buy ($100) and the most the website may buy in
  a day ($200). The website can't change them, turn on real money or see your key.
- Take profit is a real sell order waiting on Polymarket US. It stays there if you close the app.
- Take profit can be in cents above your entry, or in dollars. In dollars it is the profit after fees on
  everything you hold on that side, so buying more moves it. If no price up to 99 cents can make that
  much, the page says so and no take profit is set.
- There is no stop loss. Polymarket US has no stop order.
- This has been tested with a stand-in exchange and practice money, not with a real key.
  Make your first real trade $1 and compare it with the Polymarket US app.
- Your settings, history and saved key are in the PolymarketUSTrader folder in your user folder.
