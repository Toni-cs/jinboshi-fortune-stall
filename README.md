# Dr. Jin's Construction-Site Fortune Stall（金博士工地算命摊）

> **力工 · 拆除 · 钻眼**
> Labor · Demolition · Drilling

The tackiest fortune-telling agent on a Fly.io Sprite, built for the
**Fly.io Hack-mas** "Ugliest Sweater" award ($1,000 for the most gloriously
tacky agent: interface, design, concept). Ugly on purpose. Three brothers
（闫老三 / 金博士 / 小眼镜）run a fortune stall at a construction-site gate:
animated pixel characters, birth-chart fortune （八字排盘）, sign drawing
（抽签， 24 construction-themed signs), daily fortune, ask-anything with a
supporting sign, GitHub repo patrol via connector, prize wheel, guestbook.

## The concept

Jinboshi （金博士， "Dr. Jin") is a personal agent who lives on a Fly.io Sprite
and holds a cardboard sign listing his three skill tags:

| Sign | Skill tag | Meaning |
|------|-----------|---------|
| 力工 | Labor | Write new code / build features 🧱 |
| 拆除 | Demolition | Delete code / refactor / clean up 🔨 |
| 钻眼 | Drilling | Hunt bugs / drill into the wall to find the fault 🕳️ |

His homepage is a love letter to early-2000s Chinese personal homepages:
red 喜报 (good-news) banner, double marquees, LED ticker, rainbow title,
gold ridge borders, honor pennants, a visitor counter stuck at 000888,
stamps, a photo wall (same photo three times), quotes, and a guestbook.

## What's on the page

- **自我介绍 (about)** — Dr. Jin, his sign, his counter, his stamps.
- **技能标签 (skill tags)** — 力工/拆除/钻眼 as personality, not services.
- **荣誉墙 + 群众评价 (honor wall & reviews)** — pennants and five-star praise.
- **金博士语录 (quotes)** and **照片墙 (photo wall)**.
- **金博士的 GitHub 工地** — enter `owner/repo`; the agent reads open issues
  via the GitHub REST API and tags each with a skill （力工/拆除/钻眼 by
  labels + keywords). On a Sprite, the **GitHub connector** supplies auth —
  the key never enters the Sprite.
- **访客留言板 (guestbook)** — leave a message, persisted to `messages.json`.

Zero dependencies: Python 3 standard library only, no model subscription needed.

## Run it

```bash
python3 server.py            # http://localhost:8080
PORT=3000 python3 server.py  # custom port
./run.sh                     # same thing
```

Optional: `GITHUB_TOKEN=...` in the environment raises GitHub rate limits and
enables private repos. No token is hardcoded.

## Run it on a Fly.io Sprite

1. Create a Sprite and connect the **GitHub connector** (OAuth; the token never
   lands inside the Sprite — that's the point of connectors).
2. Copy this directory into the Sprite, run `./run.sh`, expose port 8080.
3. Watch usage: without a card you only have the $1 welcome credit.

## Demo script (60 seconds)

1. Open the page — 喜报 banner, marquees, LED ticker, Dr. Jin staring at you.
2. Scroll the honor wall, quotes, and the photo wall (same photo, three captions).
3. GitHub 工地： enter a public repo → open issues appear with skill tags.
4. Sign the guestbook. Point at the sign. 力工、拆除、钻眼. Ugly on purpose.

## Files

```
server.py            # zero-dependency server (stdlib http.server)
run.sh               # start script
static/index.html    # the tacky homepage
static/jinboshi.webp # pixel-art Dr. Jin holding his sign
messages.json        # guestbook messages (created at runtime)
```
