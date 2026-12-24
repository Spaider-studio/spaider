# The Studio

The Studio is SpAIder in the browser: decide what agents may remember, look at the graph, manage people and sharing. It runs with and without Docker.

## Open it

```bash
spaider studio              # opens the browser, signed in
spaider studio reviews      # a certain page
spaider studio --print      # prints the link, for example over SSH
```

This needs no key. The command asks the server for a code that works once and for one minute, and opens the Studio with it. The key itself is never in the address, on the command line or in a log. If SpAIder is not running, for example after a restart of the machine, the command starts it first.

| Set up with | Address |
|---|---|
| `spaider init` outside a checkout, or `--native` | `http://localhost:8000` |
| Docker, inside a checkout | `http://localhost:3000` |

## Sign in with a key

Open the address and paste a key. Yours is in `~/.spaider/config.json`, and colleagues get theirs from a steward or admin when they are added. `spaider login` stores a key on a machine, so that `spaider studio` works there too.

If it does not work, the page says which of these it is:

| Message | What to do |
|---|---|
| This server does not know that key | Copy it again, all of it. It may also belong to another server. |
| That key was replaced or withdrawn | Use the new one. The old one stops working at once. |
| This account is disabled | Ask an administrator to enable it. |
| The server does not answer | Start it with `spaider up`, and look at `spaider doctor`. |
| This link was used already or is too old | Run `spaider studio` again. |

## Sessions

- You stay signed in for 7 days, in every tab of this browser. `STUDIO_SESSION_DAYS` changes that.
- The browser keeps no key. It holds a cookie that scripts on the page can't read, and the session ends on the server when you sign out.
- **Sign out** is at the bottom of the menu.
- Replacing your key ends your sessions. Disabling someone ends theirs.

Serve the Studio over HTTPS if anyone but you uses it. The cookie is then only sent over HTTPS.

## The graph

**Neural Studio** shows the knowledge base you choose, in 3D or 2D. The names of up to 60 things are written next to them, the largest first, and the colors are explained at the bottom. A fact is a whole sentence, so it shows when you point at it or click it. Everything stays in view until you move the graph yourself, and is fitted again when you choose another knowledge base or filter.

## The first time

An empty memory shows three steps: connect an agent, tell it one thing worth remembering, decide whether it is true. The page follows along and ticks each one off.
