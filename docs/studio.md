# The Studio

The Studio is SpAIder in the browser: decide what agents may remember, ask what is known, manage people and sharing. It runs with and without Docker.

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

![The sign-in page. It says to run spaider studio, or to paste an API key.](images/sign-in.webp)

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

## The memory

![The Memory page with the knowledge of a webshop. On the left the question, on the right the picture. People, products and places carry their names, and a line at the bottom explains the colors.](images/graph.webp)

**Memory** is where you ask, add and look around in the knowledge base you choose. The picture is in 3D or 2D, and the panel beside it folds away. On a phone, the button at the top changes between the two. With several knowledge bases, you choose whether a question goes to this one or to all that you can open. The names of up to 60 things are written next to them, the largest first, and the colors are explained at the bottom. A fact is a whole sentence, so it shows when you point at it or click it. Everything stays in view until you move the picture yourself, and is fitted again when you choose another knowledge base or filter.

## The first time

An empty memory shows three steps: connect an agent, tell it one thing worth remembering, decide whether it is true. The page follows along and ticks each one off.

## The menu

On a phone it is a bar at the bottom, and what is missing there is under **More**. The Studio is light or dark, as your device is set.

The Studio opens on **Reviews** when something waits for you, on the first steps while the memory is empty, and on **Memory** otherwise. What your role does not allow is switched off on a page, and says who could do it.

- **Reviews** is where people decide what agents may remember. It has [a page of its own](review.md).
- **Memory**: see [above](#the-memory).
- **Knowledge bases** lists them, makes new ones, and holds the settings of each: whether it learns from use, when it tidies up, export, a copy for offline use, its key. **Links** shows which of them may read each other.
- **Activity** has three pages. The **Audit log** says who did what and when, without the knowledge itself. **Learning** shows what the last sleep cycle merged, forgot and learned, and starts one. **Usage** counts how often a knowledge base was written to and asked, by day and by person. The first and the last are for stewards and auditors.
- **Settings** shows what the server runs with, replaces your key, and erases data.

Under **Advanced**:

- **People and sharing.** **Members** says who may open the knowledge base, and with which role. Administrators also see all accounts and groups there. **Sharing** lets one knowledge base read another, or proposes single facts to it. Both need the approval of the other side. Reading can end on a date.
- **Training.** **Training data** makes examples from what is known, see [Training-data export](finetuning-export.md). **Training** turns the use of a knowledge base into a model of its own, compares it with the usual one, and goes back to that.
- **All knowledge bases** shows everything in one picture. Only administrators have it.

## Words that changed in 0.9

| Before | Now |
|---|---|
| Neural Studio | Memory |
| Multiverse | All knowledge bases |
| Agents (as a page) | Knowledge bases |
| Swarm Intelligence | Ask all knowledge bases |
| Synaptic Memory | Learn from use |
| Supersede updates: Archive or Working | When a fact changes: Keep both or Replace |
| Hibernation, Consolidate | Tidying up |
| Synaptic bridges | Links |
| Export Brain, Import Brain | Export, Import |
| Offline snapshot | Export for offline use |
| Nodes and edges | Things and connections |
| Synthesizer, Train | Training data, Training |

The API, the commands and the addresses of the pages keep their names.
