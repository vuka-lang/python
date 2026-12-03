# Streams, Presence and Uploads

[[toc]]

Some state is too big, too shared or too heavy to sit in a page's fields:
a chat log that grows for hours, the list of who is in a room right now,
the file a visitor is sending. For each the engine keeps the data itself
and your page describes what to do with it.

<!-- docs:context
import itertools

_ids = itertools.count(1)


def load_recent() -> list[dict]:
    return [{"id": next(_ids), "text": "welcome"}]


def save(text: str) -> dict:
    return {"id": next(_ids), "text": text}


class Storage:
    def put(self, name, type, stream):
        stream.read()


class Archive:
    def write(self, name, data):
        pass


storage = Storage()
archive = Archive()
-->

## Streams

A list that grows while the page is open — a chat, an activity log, a
feed of new orders — is a `vuka.Stream`. The engine sends its rows to the
page and then forgets them, so each event's reply carries only the rows
that changed, never the whole list. A page costs the server the same with
ten rows or ten thousand.

```vuka-html
<script lang="python">
import vuka


@vuka.live("/feed")
class Feed(vuka.Live):
    count: int = 0
    messages: vuka.Stream[dict]          # rows keyed by "id"

    def mount(self):
        self.messages.insert(*load_recent())
        self.count = 1

    def post(self, form: dict):
        row = save(form["text"])
        self.count += 1
        self.messages.insert(row)        # the reply carries this row alone

    def remove(self, id: int):
        self.count -= 1
        self.messages.delete(id)         # …and this key alone
</script>

<main>
  <p>{count} messages</p>
  <ul class="log">
    for _, m := range messages.Rows() {
      <li key={m.id}>{m.text} <button onClick={remove(m.id)}>x</button></li>
    }
  </ul>
  <form onSubmit={post}>
    <input name="text"/>
    <button>Post</button>
  </form>
</main>
```

### Changing a stream

In a handler, the stream field queues operations; they apply in order
when the call returns:

| operation | what it does |
|---|---|
| `insert(*rows)` | adds rows at the end; a row whose key the page already shows is updated in place |
| `prepend(*rows)` | adds rows at the start |
| `insert_at(i, *rows)` | adds rows at position `i` |
| `delete(*keys)` | removes rows by key (a key, or a row standing for its key) |
| `reset(*rows)` | replaces every row |
| `limit(n, trim=None)` | keeps at most `n` rows |

A row is a dict or a dataclass carrying the stream's key. By default the
key is `id`; to configure the stream, call `vuka.Stream` in the
annotation and subscript the result:

```python
import vuka


@vuka.live("/log")
class Log(vuka.Live):
    entries: vuka.Stream(key="uid", limit=200, trim="end")[dict]
```

`key` is the key's path in a row (dotted for a nested key), `limit` the
most rows the page keeps, and `trim` which end the limit cuts from
(`"start"` or `"end"`).

### What a stream can't do

The rows aren't kept on the server, so a handler can't read or count
them: keep a count in a field beside the stream, as `Feed.count` does
above. Iterating a stream, a row without its key, or a position that
isn't an `int` is an error naming your line.

The markup has a fixed shape: the container's only content is the loop
over `messages.Rows()`, and each row is one element with a `key`. The
compiler reports anything else
([E0353](https://vuka-lang.github.io/errors/E0353),
[E0354](https://vuka-lang.github.io/errors/E0354),
[E0355](https://vuka-lang.github.io/errors/E0355)).

## Presence

Presence answers "who is here right now": the people viewing a document,
the members online in a room. A page joins a topic's members with
`self.track(topic, key, **meta)` and leaves with `self.untrack(topic)` —
or simply by closing. A `vuka.Presence` field lists a topic's members,
filled in by the engine as the page renders:

```vuka-html
<script lang="python">
import vuka


@vuka.live("/rooms/{room}", subscribe="room:{room}")
class Room(vuka.Live):
    room: vuka.Url[str] = "lobby"
    user: vuka.Url[str] = ""
    topic: str = ""
    online: vuka.Presence(field="topic")   # or vuka.Presence("lobby")

    def mount(self):
        self.topic = f"room:{self.room}"
        self.track(self.topic, self.user, name=self.user.title())

    def presence_diff(self, topic, joins, leaves):
        pass                                  # optional: who came and went
</script>

<ul class="online">
  for _, p := range online {
    <li key={p.key}>{p.key}</li>
  }
</ul>
```

- **The list** is `[{"key": …, "metas": [meta, …]}, …]`, one entry per
  key with a meta for each page tracking under it — one person with two
  tabs open is one key with two metas.
- `vuka.Presence("lobby")` names a fixed topic; `vuka.Presence(field="topic")`
  reads the topic from another field, set in `mount`.
- **Every page showing the list** renders again when someone joins or
  leaves.
- **`presence_diff(self, topic, joins, leaves)`** is optional. A page
  subscribed to the topic gets it on each change, `joins` and `leaves`
  each a dict of key → `{"metas": […]}` — for a "Pat joined" message.
- **Handlers see the presence field as an empty list.** It belongs to
  the engine and is never part of the page's state.
- **Several replicas.** Behind a relay ([Configuration](/guide/configuration#replicas)),
  presence lists show the members of every replica, and the diffs reach
  every one.

## Uploads

An upload field takes files a visitor sends. The engine handles the
transfer, not your code: it streams each file to its own store as it
arrives, shows its progress in the page, refuses what the field doesn't
accept, and hands your event handler the finished files.

```vuka-html
<script lang="python">
import vuka


@vuka.live("/profile")
class Profile(vuka.Live):
    avatar: vuka.Upload = vuka.Upload(accept="image/*", max_size="2MB")
    attachments: vuka.Upload = vuka.Upload(max_entries=3)
    saved: list = []

    def save(self, form: dict, ctx: vuka.Context):
        for f in ctx.uploads("avatar"):
            storage.put(f.name, f.type, f.open())     # a binary stream
        for f in ctx.uploads("attachments"):
            self.saved = self.saved + [f"{f.name} ({f.size} bytes)"]
            archive.write(f.name, f.read())           # the whole file
</script>

<form onSubmit={save}>
  <input type="file" upload={avatar}/>
  <ul>
    for _, e := range avatar.entries {
      <li>{e.name} {e.progress}%</li>
    }
  </ul>
  if avatar.error {
    <p class="error">{avatar.error}</p>
  }
  <input type="file" upload={attachments}/>
  <button>Save</button>
</form>
```

### The field

`avatar: vuka.Upload` alone takes any file of up to 10 MB, one at a time.
Give it a `vuka.Upload(...)` default to configure it:

| argument | meaning |
|---|---|
| `accept` | what it takes, as the HTML attribute does: `"image/*"`, `".pdf"`, `"application/pdf"`. Checked against the file's name, its declared type and its first bytes |
| `max_size` | bytes, or text such as `"5MB"` |
| `max_entries` | how many files it holds; with one, a new file replaces the one held |

An upload field is never part of the page's state: your code doesn't set
it.

### The control

`<input type="file" upload={avatar}/>` renders the field's file input
(keeping a static `class` if you give one). The browser sends a chosen
file at once, over HTTP, before the form is submitted, so a large file is
already uploaded by the time the visitor clicks Save.

### What the page shows

- `avatar.entries` lists the field's files, each with `name`, `size`,
  `type`, `progress` (0–100) and `done`.
- `avatar.busy` is true while a file is going up.
- `avatar.error` says why the last file was refused — `max` (too large),
  `accept` (a type it doesn't take), `entries` (the field is full) or
  `failed` — until another file is taken. A refused file never reaches
  your code.

### Reading the files

In an event handler, `ctx.uploads("avatar")` is the field's finished
files, each a `vuka.UploadedFile` with `name`, `size`, `type`, `read()`
(the bytes), `open()` (a binary stream) and `chunks()`. The bytes come
from the engine in chunks of at most 1 MiB as you read them, so `open()`
and `chunks()` never hold a whole large file in memory.

A file can only be read while the event it was given to runs.
`ctx.uploads()` reads over the engine's connection, so call it on the
worker thread; in an `async def` handler each read blocks the event loop
while its chunk arrives.

### Each file is consumed once

- When an event that read a file succeeds, the file is gone: the next
  event doesn't see it, and the page's entries drop it.
- A handler that raises keeps every file, so the visitor can try again.
  An event that reads nothing keeps them too.
- Files a page never consumed are dropped when the page closes, and the
  engine's store removes any left behind after 24 hours.

To test an upload, `LivePage.upload(field, data)` sends a file as the
browser does — see [Testing](/guide/testing).
