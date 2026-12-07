# gitweave

Peer-to-peer Git collaboration with no server in the middle, inspired by
[Radicle](https://radicle.xyz).

Git already copies data between machines. What a hosted forge still decides for
you is *who* wrote a change, *how* others hear about it, and *what* `main` is.
gitweave moves all three to the peers:

- **Identity is a key.** Each peer has an Ed25519 key pair; the public key is its
  ID (`did:key:z6Mk…`). No accounts, no registry.
- **Branches are signed.** Every peer publishes a signed list of its branch heads.
  Each new list points back to the previous one, so forged, edited or replayed
  records are rejected.
- **News spreads by gossip.** A new commit is announced to a few random peers,
  who pass it on. A periodic exchange between pairs of peers (anti-entropy)
  catches anyone the gossip missed.
- **`main` is computed, not pushed.** Every peer works out `main` from the
  maintainers' signed heads using the same rule. If maintainers diverge, `main`
  stays at their last shared commit and the split is reported until someone
  merges. Nothing is silently thrown away.

Underneath it is plain Git: objects are fetched with `git fetch`, and only the
missing ones are sent.

## Quick start

Needs Linux, Python 3.12+ and Git 2.40+.

```bash
git clone https://github.com/amrithav27/gitweave.git && cd gitweave
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest
```

The fastest way to see it work:

```bash
gw lab        # then open http://127.0.0.1:8090/
```

This starts a few real peers on your machine and lets you drive them from the
browser. Take peers offline, commit on both sides, reconnect, and watch the
divergence get detected and resolved. Peers stop when you press Ctrl-C.

## Using it

Each peer is a profile directory (`--home`, or `GW_HOME`).

```bash
# Alice shares an existing Git project
gw --home ~/gw-alice id init --alias alice --gossip-port 8770 --git-port 9418
gw --home ~/gw-alice id show                         # her seed entry, for others
gw --home ~/gw-alice repo init ./myproject --name myproject   # prints rad:z…
gw --home ~/gw-alice node start

# Bob joins
gw --home ~/gw-bob id init --alias bob --gossip-port 8771 --git-port 9419
gw --home ~/gw-bob seed add <alice's seed entry>
gw --home ~/gw-bob repo clone rad:z… ./bobwork
gw --home ~/gw-bob node start

# Work as usual, then publish
git -C ./bobwork commit -am "..."
gw --home ~/gw-bob push ./bobwork
gw --home ~/gw-bob status
```

| Command | What it does |
|---|---|
| `id init`, `id show` | create or print this peer's identity |
| `seed add <entry>` | add a known peer to connect to |
| `repo init <dir>` | share a Git working copy (`--delegate`, `--threshold` for co-maintainers) |
| `repo clone <rid> <dir>` | follow a repo, fetch, verify, check out `main` |
| `follow`, `unfollow <rid>` | choose which repos this peer keeps a copy of |
| `push <dir>` | publish your branches, sign them, announce |
| `track <dir>` | add a Git remote per peer, so you can `git merge` their work |
| `sync` | compare notes with every known peer now |
| `status` | branches per peer, verification, current `main`, any divergence |
| `node start`, `stop`, `status` | run the background node |
| `web`, `lab` | one node's page in the browser; the multi-peer sandbox |

**Two maintainers.** Create the repo with
`--delegate <alice did> --delegate <bob did> --threshold 1`. If they diverge,
resolving it is ordinary Git: `gw track`, `git merge peer-xxxxxxxx/main`,
`gw push`.

**Across machines.** Pass `--host <your LAN address>` to `id init`, open the
gossip and git ports, and add each other with `gw seed add`.

## How it is organised

```
gitweave/
  identity.py      Ed25519 keys and peer IDs
  sigrefs.py       signed, chained branch records
  storage.py       one repo per project, one namespace per peer
  canonical.py     the rule that computes main
  replication/     fetch, verify, accept; serving via git daemon
  gossip/          announcements, peer table, anti-entropy
  web/             gw web and gw lab
  cli.py           the gw command
tests/             pytest suite
docs/              design notes
```

## Limitations

This is a research prototype. There is no encryption on the wire, no NAT
traversal, and no way to revoke a key or change the maintainer list after a
repo is created.

## Authors

Amritha Vinod and Korlapati Keerthana.
