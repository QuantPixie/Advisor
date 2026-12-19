# Security policy

QuantPixie Advisor can be connected to a brokerage account and, when its owner switches that on, sends
the orders they confirm. A flaw here can cost somebody money, so reports are taken seriously.

## Reporting a vulnerability

Please do not open a public issue. Report it privately through GitHub: on this repository open
**Security → Report a vulnerability**. Say what you found, how to reproduce it, which version or
commit, and what it would let somebody do. You should have an acknowledgement within a week; we will
tell you what we make of it, keep you posted on the fix, and credit you when it is published unless
you would rather not be named.

Only the latest commit on the default branch is supported. There are no maintained release branches.

## What matters most

- An order submitted, changed or cancelled without the reader's confirmation of that order: the first
  invariant in [AGENTS.md](AGENTS.md). Anything a loop, an alert or a model can do on its own
  initiative that ends at a broker's write API.
- Reading or changing the dashboard without its password, or obtaining the credentials it keeps.
- Text the service reads - a news item, a web page, a model's answer - being acted on as an
  instruction: a prompt injection that reaches a setting, a prompt, the watchlist or an order.
- The page reader fetching an address it should not: anything but a public address on the web's own
  ports, a redirect that is not checked again, a name that resolves to one address when it is checked
  and to another when it is connected to.
- The two tool endpoints a model run reaches (`/mcp/tools` and `/mcp/pages`) being used by anything
  other than the run they were opened for.

## If you run it

- It listens on `127.0.0.1` unless told otherwise. Set a password before serving it anywhere else
  (`ADVISOR_HOST`), and put it behind HTTPS outside a private network: the session cookie is marked
  `Secure` only when the page is served over https.
- Whoever has the dashboard's password can trade in the connected account once orders are switched
  on. A password set on the Settings page is kept as a salted scrypt digest, and repeated wrong
  attempts from one client are refused for a while; choose it as you would choose the broker's own.
- Credentials entered on the Settings page are stored unencrypted in the SQLite file in the data
  directory. The service makes that file readable by its owner only, and a data directory it creates
  likewise; a directory that already existed keeps the permissions you gave it. Keep the directory
  and its backups to yourself.
- Prefer a paper account, or keys that can only read, until you have seen for yourself what the
  dashboard does. Orders, orders confirmed in advance and option orders are each off until you switch
  them on.
- Alerts leave the machine through the channels you configure and carry the stock, the advice and
  plan steps. Do not point one at a place you would not show your positions to.
- Model calls send the material of an analysis (prices, news, your position in that stock and your
  notes on it) to the model vendor you chose, and the assistant sends what its tools read, your
  account's figures among them. Choose the vendor with that in mind.
