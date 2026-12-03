"""Upload fields: vuka.Upload, the manifest, ctx.uploads() and the files'
reads over read_upload; end to end through the real engine and compiler.
"""

import base64
import hashlib
import os

import pytest
from conftest import stub_compiler

import vuka
import vuka.testing
from vuka._app import load_app
from vuka._di import context_of
from vuka._errors import RemoteError, VukaError

UPLOAD_IR = {
    "s": ["<form", ">", "", "<button>save</button></form>"],
    "d": [{"t": "submit", "event": "save"}, {"t": "upload", "field": "avatar"}, {"t": "upload", "field": "docs"}],
}

HEADER = """
import vuka

@vuka.live("/")
class Index(vuka.Live):
    avatar: vuka.Upload = vuka.Upload(accept="image/*", max_size="2KB")
    docs: vuka.Upload = vuka.Upload(max_entries=3)
    note: str = ""

    def save(self, form: dict, ctx: vuka.Context):
        self.note = ",".join(f.name for f in ctx.uploads("avatar"))
"""


def test_upload_config():
    assert vuka.Upload().manifest() == {"kind": "upload"}
    assert vuka.Upload(accept=" .pdf, image/* ", max_size="1.5MB", max_entries=2).manifest() == {
        "kind": "upload",
        "accept": ".pdf, image/*",
        "max_size": 1572864,
        "max_entries": 2,
    }
    assert vuka.Upload(max_size=500).max_size == 500
    for bad in ({"max_size": "lots"}, {"max_size": 0}, {"max_size": True}, {"max_entries": 0}, {"accept": 1}):
        with pytest.raises(VukaError):
            vuka.Upload(**bad)


def test_manifest_and_state(write_page, tmp_path):
    write_page("index", HEADER)
    app = load_app(tmp_path / "pages", stub_compiler(UPLOAD_IR))
    comp = app.manifest["components"][0]
    assert comp["state"] == {
        "avatar": {"kind": "upload", "accept": "image/*", "max_size": 2048},
        "docs": {"kind": "upload", "max_entries": 3},
        "note": {"kind": "string"},
    }
    assert "uploads" in app.caps()
    spec = app.components["Index"]
    inst = spec.new({"note": "x"}, "event")
    # an upload field is never the page's state
    assert spec.dump(inst) == {"note": "x"}


def test_bare_upload_field(write_page, tmp_path):
    write_page("index", HEADER.replace(" = vuka.Upload(max_entries=3)", ""))
    app = load_app(tmp_path / "pages", stub_compiler(UPLOAD_IR))
    assert app.manifest["components"][0]["state"]["docs"] == {"kind": "upload"}


def test_upload_field_errors(write_page, tmp_path):
    write_page("index", HEADER.replace("vuka.Upload(max_entries=3)", "3"))
    with pytest.raises(VukaError, match=r"Index.docs: a vuka.Upload field's default configures it"):
        load_app(tmp_path / "pages", stub_compiler(UPLOAD_IR))


def test_control_needs_an_upload_field(write_page, tmp_path):
    write_page("index", HEADER, '<form onSubmit={save}><input type="file" upload={note}/></form>\n')
    ir = {"s": ["<form", ">", "</form>"], "d": [{"t": "submit", "event": "save"}, {"t": "upload", "field": "note"}]}
    with pytest.raises(
        VukaError,
        match=r"index.vuka.html:\d+: the markup renders an upload control for note, but note is a string field",
    ):
        load_app(tmp_path / "pages", stub_compiler(ir))
    ir["d"][1]["field"] = "avatr"
    with pytest.raises(VukaError, match=r"avatr isn't a field of Index \(did you mean \"avatar\"\?\)"):
        load_app(tmp_path / "pages", stub_compiler(ir))


def test_context_uploads_read_in_chunks():
    blob = bytes(range(256)) * 10  # 2560 bytes, every byte value
    calls = []

    def read(p):
        calls.append(p)
        if p["ref"] == "gone":
            raise RemoteError("gone", "consumed")
        chunk = blob[p["offset"] : p["offset"] + min(p["max"], 1000)]
        return {"data": base64.b64encode(chunk).decode(), "eof": p["offset"] + len(chunk) >= len(blob)}

    params = {
        "uploads": {"docs": [{"ref": "up_1", "name": "a.bin", "size": len(blob), "type": "application/octet-stream"}]}
    }
    ctx = context_of("event", params, "save", read=read)
    (f,) = ctx.uploads("docs")
    assert (f.name, f.size, f.type) == ("a.bin", 2560, "application/octet-stream")
    assert ctx.uploads("avatar") == []
    assert f.read() == blob
    assert [c["offset"] for c in calls] == [0, 1000, 2000]
    assert f.open().read() == blob
    assert b"".join(f.chunks(100)) == blob
    with pytest.raises(vuka.UploadError) as e:
        vuka.UploadedFile({"ref": "gone"}, read).read()
    assert e.value.code == "gone"
    # only an event's call carries files
    assert context_of("mount", params, read=read).uploads("docs") == []


# -- end to end: the real engine and compiler ---------------------------------

E2E = """<script lang="python">
import hashlib
import vuka

@vuka.live("/")
class Index(vuka.Live):
    avatar: vuka.Upload = vuka.Upload(accept="image/*", max_size="4KB")
    docs: vuka.Upload = vuka.Upload(max_entries=2)
    saved: list = []

    def save(self, form: dict, ctx: vuka.Context):
        for field in ("avatar", "docs"):
            for f in ctx.uploads(field):
                data = f.read() if field == "docs" else f.open().read()
                self.saved = self.saved + [f"{field}/{f.name}:{len(data)}:{hashlib.sha256(data).hexdigest()[:8]}"]

    def peek(self, ctx: vuka.Context):
        pass

    def fail(self, ctx: vuka.Context):
        for f in ctx.uploads("avatar"):
            f.read()
        raise ValueError("no")
</script>

<main>
  <form onSubmit={save}>
    <input type="file" upload={avatar} class="photo"/>
    <input type="file" upload={docs}/>
    <button>save</button>
  </form>
  <ul class="avatar">
    for _, e := range avatar.entries {
      <li>{e.name} {e.progress}%</li>
    }
  </ul>
  if avatar.error {
    <p class="err">{avatar.error}</p>
  }
  <ul class="docs">
    for _, e := range docs.entries {
      <li>{e.name}</li>
    }
  </ul>
  <ul class="saved">
    for _, s := range saved {
      <li>{s}</li>
    }
  </ul>
  <button onClick={peek}>peek</button>
  <button onClick={fail}>fail</button>
</main>
"""


def digest(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()[:8]


@vuka.testing.requires_engine
def test_uploads_end_to_end(tmp_path):
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "index.vuka.html").write_text(E2E)
    png = b"\x89PNG\r\n\x1a\n" + bytes((i * 7) % 256 for i in range(3000))
    (tmp_path / "me.png").write_bytes(png)
    blob = os.urandom(2_500_000)  # three chunks of read_upload

    with vuka.testing.start(tmp_path, name="uploads") as app:
        live = app.join("/")
        assert live.find("div.vk-file.photo input[type=file]").attr("accept") == "image/*"

        # a real file from disk, and a binary one from bytes
        ans = live.upload("avatar", tmp_path / "me.png", content_type="image/png")
        assert ans["status"] == 200 and ans["name"] == "me.png" and ans["size"] == len(png)
        live.expect("<li>me.png 100%</li>")
        assert live.upload("docs", blob, name="data.bin")["status"] == 200
        live.expect("<li>data.bin</li>")

        # the engine refuses what a field doesn't take; the page hears nothing
        assert live.upload("avatar", b"just words", name="notes.txt", content_type="text/plain") == {
            "status": 415,
            "error": "accept",
        }
        assert live.upload("avatar", png * 2, name="big.png", content_type="image/png") == {
            "status": 413,
            "error": "max",
        }
        live.expect('<p class="err">max</p>')

        # a failing event keeps the files; an event not reading them too
        with pytest.raises(vuka.testing.EventError):
            live.click("fail")
        live.click("peek")
        assert live.find("ul.avatar").text.strip() == "me.png 100%"

        # the submit reads them through the engine, bytes intact, and consumes them
        live.submit({})
        assert [li.text for li in live.find_all("ul.saved li")] == [
            f"avatar/me.png:{len(png)}:{digest(png)}",
            f"docs/data.bin:{len(blob)}:{digest(blob)}",
        ]
        assert live.find_all("ul.avatar li") == [] and live.find_all("ul.docs li") == []
        live.submit({})
        assert len(live.find_all("ul.saved li")) == 2
