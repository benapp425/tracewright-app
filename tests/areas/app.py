"""The app: projects, history, accounts, GitHub, the web server, setup, the UI in a browser."""
from kit import *


@test(needs=("kicad",))
def project_create_import_history():
    from tracewright.projects import ProjectStore
    from tracewright import history
    st = ProjectStore()
    p = st.create("Test board", "A 2-layer test board.", {"layers": 2})
    for f in ("tracewright.json", "BRIEF.md", "CLAUDE.md", "tw", ".claude/skills/new-design/SKILL.md", "tools/tw/cli.py",
              ".claude/knowledge/INDEX.md", "docs/requirements.md"):
        assert os.path.exists(os.path.join(p.root, f)), f
    assert p.tw.has_sch()
    assert history.log(p.root)[0]["message"] == "Project created"
    from tracewright import scaffold
    assert not scaffold.toolkit_outdated(p.root)
    with open(os.path.join(p.root, ".tracewright", "toolkit.sha"), "w") as f:
        f.write("an older toolkit")
    assert scaffold.toolkit_outdated(p.root)
    scaffold.refresh(p.root, p.cfg)
    assert not scaffold.toolkit_outdated(p.root) and history.log(p.root)[0]["message"] == "Before updating the toolkit"
    q = st.import_copy(FIXTURE, "Imported demo")
    assert q.tw.has_pcb() and q.cfg["kind"] == "imported"
    st_ = {x["id"]: x["status"] for x in q.stages()}          # a routed board: its stages read from the files
    assert st_["routing"] == "done" and st_["verification"] == "active" and st_["release"] == "todo", st_
    open(os.path.join(q.root, "docs", "note.md"), "w").write("x")
    h = history.snapshot(q.root, "note")
    assert h
    history.restore(q.root, history.log(q.root)[1]["hash"])
    assert not os.path.exists(os.path.join(q.root, "docs", "note.md"))
    ids = {s["id"] for s in st.list()}
    assert p.id in ids and q.id in ids


@test()
def knowledge_add_search_delete():
    from tracewright import knowledge
    assert len(knowledge.all_lessons()) >= 8
    d = knowledge.lessons_dir()                        # a newer seed replaces an unedited copy, never an edited one
    marker = os.path.join(os.path.dirname(d), ".seeded")
    seeds = sorted(f for f in os.listdir(knowledge.SEED) if f.endswith(".md"))
    a, b = seeds[0], seeds[1]
    with open(os.path.join(d, a), "w") as f:
        f.write("an older seed")
    with open(os.path.join(d, b), "w") as f:
        f.write("edited by the user")
    m = json.load(open(marker))
    m[a] = knowledge._sha(os.path.join(d, a))           # as if copied from an older app
    json.dump(m, open(marker, "w"))
    knowledge.lessons_dir()
    assert open(os.path.join(d, a)).read() == open(os.path.join(knowledge.SEED, a)).read()
    assert open(os.path.join(d, b)).read() == "edited by the user"
    l = knowledge.add("Test trap with a unique word zyzzyva", "body", ["test"])
    assert knowledge.search("zyzzyva")[0]["id"] == l["id"]
    assert knowledge.delete(l["id"])


@test(needs=("kicad",))
def web_api_smoke():
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore

    async def run():
        st = ProjectStore()
        pid = st.import_copy(FIXTURE, "API demo").id
        app = make_app()
        async with TestClient(TestServer(app)) as c:
            async def get(path):
                r = await c.get(path)
                assert r.status == 200, (path, r.status, (await r.text())[:300])
                return await r.json()
            info = await get("/api/info")
            assert info["version"] == tracewright.__version__ and "cli" in info["kicad"], info.get("version")
            listed = {x["id"]: x for x in await get("/api/projects")}
            assert listed[pid]["has_pcb"] and listed[pid]["has_sch"] and listed[pid]["cloud_only"] == 0, listed[pid]
            pr = await get(f"/api/projects/{pid}")
            assert pr["name"] == "API demo" and len(pr["stages"]) == 9 and isinstance(pr["brief"], str), pr["name"]
            b = await get(f"/api/projects/{pid}/board")
            assert len(b["footprints"]) == 22 and "GND" in b["nets"] and len(b["tracks"]) > 20 and b["outline"], (len(b["tracks"]), b["nets"][:5])
            sc = await get(f"/api/projects/{pid}/schematic")
            assert {x["name_path"] for x in sc["sheets"]} >= {"/", "/Power/", "/MCU/"}, [x["name_path"] for x in sc["sheets"]]
            assert sum(len(x.get("symbols", [])) for x in sc["sheets"]) >= 21
            ck = await get(f"/api/projects/{pid}/checks")
            assert "checks" in ck
            hist = await get(f"/api/projects/{pid}/history")
            assert hist and hist[0]["hash"] and hist[0]["message"], hist[:1]
            files = {e["name"] for e in (await get(f"/api/projects/{pid}/files"))["entries"]}
            none = await get(f"/api/projects/{pid}/files?path=firmware")          # a folder not made yet: empty, not an error
            assert none["entries"] == [] and none.get("missing"), none
            assert {"tracewright.json", "hardware"} <= files, files
            lessons = await get("/api/lessons")
            assert len(lessons) >= 5 and all(l["id"] and l["title"] for l in lessons)
            ov = await get(f"/api/projects/{pid}/overview")
            assert ov["board"]["parts"] == 22 and ov["next"], ov["board"]
            bom = await get(f"/api/projects/{pid}/bom")
            assert bom["rows"] and bom["totals"]["parts"] >= 20 and "stock" in bom, bom["totals"]
            so = await get(f"/api/projects/{pid}/signoff")
            assert so["can_sign"] is False and so["blockers"] and so["signoff"] is None, so["blockers"]
            m = await get(f"/api/projects/{pid}/mentions")
            assert any(x["ref"] == "U2" for x in m["parts"]) and m["nets"] and m["sheets"]
            nets = await get(f"/api/projects/{pid}/nets")
            assert nets["nets"] and nets["summary"]
            page = await (await c.get("/")).text()
            assert "<title>" in page and "Tracewright" in page
            r = await c.get(f"/api/projects/{pid}/schematic/svg?sheet=/Power/")
            assert r.status == 200 and "svg" in r.headers["Content-Type"]
            r = await c.get(f"/api/projects/{pid}/file?path=../../etc/passwd")
            assert r.status in (403, 404), r.status
    asyncio.run(run())


@test()
def local_server_answers_only_its_window():
    """On this machine: no API without the launch key (the Mac app's header, or the cookie a window
    gets from it or from a one-time ticket); foreign Host headers (DNS rebinding), cross-site Origins
    and Sec-Fetch-Site are refused, the WebSocket too; the server's record is owner-only."""
    import stat
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app, open_running
    from tracewright import auth

    async def go():
        webapp = make_app()
        app = webapp["app"]
        app.local_key = key = auth.new_key()
        async with TestClient(TestServer(webapp)) as c:
            app.port = c.server.port
            me = f"http://127.0.0.1:{app.port}"
            r = await c.get("/api/projects")
            assert r.status == 401 and (await r.json())["locked"] is True
            assert (await c.get("/api/health")).status == 200
            r = await c.get("/")
            assert r.status == 401 and "Open Tracewright from its app" in await r.text()
            r = await c.get("/", headers={auth.KEY_HEADER: key})                  # the Mac app's first request
            assert r.status == 200 and auth.LOCAL_COOKIE in r.cookies
            assert (await c.get("/api/projects")).status == 200                   # now the window's cookie
            assert (await c.get("/api/projects", headers={"Host": f"attacker.example:{app.port}"})).status == 403
            r = await c.post("/api/lessons", json={"title": "x"}, headers={"Origin": "https://attacker.example"})
            assert r.status == 403, r.status
            r = await c.post("/api/lessons", json={"title": "x"}, headers={"Origin": f"http://localhost:{app.port + 1}"})
            assert r.status == 403
            assert (await c.get("/api/projects", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "cors"})).status == 403
            assert (await c.get("/api/projects", headers={"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "no-cors"})).status == 403
            assert (await c.get("/api/projects", headers={"Sec-Fetch-Site": "same-origin", "Origin": me})).status == 200
            r = await c.get("/", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"})
            assert r.status == 200                                                # a link from elsewhere: the page, no data
            try:
                await c.ws_connect("/api/projects/nope/ws", headers={"Origin": "https://attacker.example"})
                raise AssertionError("a foreign page opened the WebSocket")
            except Exception as e:
                assert "403" in str(e), e
            c.session.cookie_jar.clear()
            assert (await c.get("/api/projects")).status == 401
            t = (await (await c.post("/api/ticket", json={}, headers={auth.KEY_HEADER: key})).json())["ticket"]
            assert (await c.post("/api/ticket", json={})).status == 401            # tickets only for the key holder
            r = await c.get(f"/auth?t={t}&next=/%23/settings", allow_redirects=False)
            assert r.status == 302 and r.headers["Location"] == "/#/settings" and auth.LOCAL_COOKIE in r.cookies
            assert (await c.get("/api/projects")).status == 200
            c.session.cookie_jar.clear()
            assert (await c.get(f"/auth?t={t}", allow_redirects=False)).status == 403    # one use only
            r = await c.get(f"/auth?t={app.ticket()}&next=//attacker.example", allow_redirects=False)
            assert r.headers["Location"] == "/"
    asyncio.run(go())
    auth.write_server_file({"pid": os.getpid(), "port": 1, "key": "k"})
    assert stat.S_IMODE(os.stat(auth.server_file()).st_mode) == 0o600
    assert auth.read_server_file()["key"] == "k"
    assert open_running(open_browser=False) is False                         # nothing answers on port 1
    auth.remove_server_file(os.getpid())
    assert auth.read_server_file() is None


@test(needs=("kicad",))
def github_sync_with_a_local_remote():
    """connect / push / pull against a bare repository standing in for GitHub; a conflicting change is
    refused with nothing changed; repository creation through a mocked API."""
    import subprocess
    from tracewright.projects import ProjectStore
    from tracewright import github
    st = ProjectStore()
    p = st.import_copy(FIXTURE, "GitHub demo")
    bare = os.path.join(TMP, "remote.git")
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", bare], check=True)
    real_token = github.token
    github.token = lambda: ""                                   # never reach the real GitHub
    try:
        g = github.connect(p, "file://" + bare)
        assert g["repo"].endswith("remote") and os.path.exists(os.path.join(bare, "refs", "heads", "main"))
        assert github.status(p)["ahead"] == 0
        other = os.path.join(TMP, "elsewhere")
        subprocess.run(["git", "clone", "-q", "file://" + bare, other], check=True)
        gitc = ["git", "-C", other, "-c", "user.name=t", "-c", "user.email=t@t"]
        with open(os.path.join(other, "docs", "from-elsewhere.md"), "w") as f:
            f.write("written in another clone\n")
        subprocess.run(gitc + ["add", "-A"], check=True)
        subprocess.run(gitc + ["commit", "-q", "-m", "elsewhere"], check=True)
        subprocess.run(gitc + ["push", "-q", "origin", "HEAD:main"], check=True)
        assert github.status(p)["behind"] == 1
        assert github.pull(p)["pulled"] == 1 and os.path.exists(os.path.join(p.root, "docs", "from-elsewhere.md"))
        # both sides change the same line: refused, and the project keeps its version
        target = os.path.join(p.root, "docs", "from-elsewhere.md")
        with open(target, "w") as f:
            f.write("changed here\n")
        from tracewright import history
        history.snapshot(p.root, "here")
        subprocess.run(gitc + ["pull", "-q", "origin", "main"], check=True)
        with open(os.path.join(other, "docs", "from-elsewhere.md"), "w") as f:
            f.write("changed there\n")
        subprocess.run(gitc + ["commit", "-qam", "there"], check=True)
        subprocess.run(gitc + ["push", "-q", "origin", "HEAD:main"], check=True)
        try:
            github.pull(p)
            raise AssertionError("a conflicting pull went through")
        except github.GitHubError as e:
            assert "conflict" in str(e) and "from-elsewhere.md" in str(e), e
        assert open(target).read() == "changed here\n"
        assert not os.path.exists(os.path.join(p.root, ".git", "MERGE_HEAD"))
        # creating the repository (API mocked): the new repository becomes the remote
        q = st.import_copy(FIXTURE, "GitHub demo 2")
        bare2 = os.path.join(TMP, "created.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", bare2], check=True)
        calls = []

        def fake_api(method, path, body=None, tok=None):
            calls.append((method, path, body))
            if path == "/user":
                return 200, {"login": "someone"}
            return 201, {"full_name": "someone/" + body["name"], "html_url": "https://github.com/someone/x",
                         "clone_url": "file://" + bare2}
        real_api, github._api = github._api, fake_api
        try:
            g2 = github.connect(q)
        finally:
            github._api = real_api
        assert calls[-1][:2] == ("POST", "/user/repos") and calls[-1][2]["private"] is True, calls
        assert g2["repo"] == "someone/" + q.id and os.path.exists(os.path.join(bare2, "refs", "heads", "main"))
        assert "token" not in open(os.path.join(q.root, ".git", "config")).read().lower()
        # importing from a repository keeps its history and its link (file:// stands in for GitHub)
        r = st.import_git("file://" + bare, "From git")
        assert r.cfg["kind"] == "imported" and r.cfg["github"]["remote"] == "file://" + bare
        msgs = [e["message"] for e in history.log(r.root)]
        assert msgs[0] == "Imported into Tracewright" and "elsewhere" in msgs, msgs
    finally:
        github.token = real_token


@test(needs=("kicad",))
def server_mode_sign_in_upload_download():
    """A server: every request signed in (cookie), wrong passwords refused and throttled, no start
    beyond 127.0.0.1 without a password; projects uploaded as a .zip, files uploaded, the project
    downloaded without its git history; a typed password is stored only as a hash."""
    import io, zipfile
    from aiohttp import FormData
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app, run
    from tracewright import auth, config
    try:
        run(host="0.0.0.0", port=1, open_browser=False)
        raise AssertionError("started beyond 127.0.0.1 without a password")
    except SystemExit as e:
        assert "password" in str(e)
    h = auth.hash_password("correct horse battery")
    assert h.startswith("pbkdf2$") and "correct" not in h
    tok = auth.new_session()
    assert auth.valid(tok) and not auth.valid(tok[:-2] + ("00" if tok[-2:] != "00" else "11")) and not auth.valid("x.y.z")
    zbuf = io.BytesIO()                                      # the fixture as an uploaded .zip
    with zipfile.ZipFile(zbuf, "w") as z:
        for dp, dns, fns in os.walk(FIXTURE):
            dns[:] = [d for d in dns if d != "build"]
            for f in fns:
                full = os.path.join(dp, f)
                z.write(full, os.path.join("uploaded-demo", os.path.relpath(full, FIXTURE)))

    async def go():
        os.environ["TW_PASSWORD"] = "correct horse battery"
        webapp = make_app()
        webapp["app"].require_auth = True
        try:
            async with TestClient(TestServer(webapp)) as c:
                r = await c.get("/", allow_redirects=False)
                assert r.status == 302 and r.headers["Location"] == "/login"
                assert (await c.get("/api/info")).status == 401
                assert (await c.get("/login")).status == 200 and (await c.get("/api/health")).status == 200
                assert (await c.post("/api/login", json={"password": "wrong"})).status == 401
                r = await c.post("/api/login", json={"password": "correct horse battery"})
                assert r.status == 200 and auth.COOKIE in r.cookies
                info = await (await c.get("/api/info")).json()
                assert info["auth"] is True
                fd = FormData()
                fd.add_field("name", "Uploaded demo")
                fd.add_field("file", zbuf.getvalue(), filename="uploaded-demo.zip", content_type="application/zip")
                r = await c.post("/api/projects/import/upload", data=fd)
                assert r.status == 200, await r.text()
                pid = (await r.json())["id"]
                fd = FormData()
                fd.add_field("dir", "docs/datasheets")
                fd.add_field("file", b"%PDF-1.4 test", filename="part.pdf", content_type="application/pdf")
                r = await c.post(f"/api/projects/{pid}/upload", data=fd)
                assert (await r.json())["saved"] == ["docs/datasheets/part.pdf"]
                r = await c.get(f"/api/projects/{pid}/download")
                names = zipfile.ZipFile(io.BytesIO(await r.read())).namelist()
                assert f"{pid}/docs/datasheets/part.pdf" in names and f"{pid}/tracewright.json" in names
                assert not any("/.git/" in n or n.endswith("/.git") for n in names), [n for n in names if ".git" in n][:3]
                r = await c.patch("/api/settings", json={"server_password": "another long password"})
                body = await r.text()
                assert "pbkdf2" not in body and "another long" not in body
                assert config.settings().get("server_password_hash", "").startswith("pbkdf2$")
                r = await c.patch("/api/settings", json={"github_token": "TESTONLY-github-token-1234"})
                assert (await r.json())["github_token"] == "set, ends 1234"
                assert config.settings().get("github_token") == "TESTONLY-github-token-1234"
                config.settings().update({"github_token": ""})
                await c.post("/api/logout", json={})
                c.session.cookie_jar.clear()
                assert (await c.get("/api/info")).status == 401
        finally:
            os.environ.pop("TW_PASSWORD", None)
            config.settings().update({"server_password_hash": ""})
    asyncio.run(go())


@test()
def kicad_api_setting_on_a_copy():
    from tw import live
    cfg = os.path.join(TMP, "kicad_common.json")
    with open(cfg, "w") as f:
        json.dump({"api": {"enable_server": False, "interpreter_path": "x"}, "system": {"editor": "vi"}}, f)
    real = live.api_setting_path
    live.api_setting_path = lambda: cfg                  # never touch the real KiCad settings
    try:
        assert live.api_enabled() is False
        assert live.enable_api() == (cfg, False)
        d = json.load(open(cfg))
        assert d["api"] == {"enable_server": True, "interpreter_path": "x"} and d["system"] == {"editor": "vi"}
        assert json.load(open(cfg + ".tracewright-backup"))["api"]["enable_server"] is False
        assert live.api_enabled() is True and live.enable_api() == (cfg, True)
        os.remove(cfg)
        assert live.api_enabled() is None
    finally:
        live.api_setting_path = real


@test()
def scaffold_mirror_and_icloud_conflict_copies():
    """The toolkit and skills are refreshed in place (no delete-and-recreate for iCloud to turn into
    "name 2" copies); conflict copies are removed only in Tracewright's own folders, only beside their
    original; build products the source does not have are kept."""
    from tracewright import scaffold
    src, dst = os.path.join(TMP, "mir-src"), os.path.join(TMP, "mir-dst")
    for d in (src, dst):
        os.makedirs(os.path.join(d, "pkg"), exist_ok=True)
    open(os.path.join(src, "a.py"), "w").write("new")
    open(os.path.join(src, "pkg", "b.py"), "w").write("b")
    open(os.path.join(dst, "a.py"), "w").write("old")
    open(os.path.join(dst, "stale.py"), "w").write("gone")
    os.makedirs(os.path.join(dst, "__pycache__"))
    open(os.path.join(dst, "__pycache__", "x.pyc"), "w").write("keep")
    scaffold.mirror(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    assert open(os.path.join(dst, "a.py")).read() == "new" and os.path.exists(os.path.join(dst, "pkg", "b.py"))
    assert not os.path.exists(os.path.join(dst, "stale.py")) and os.path.exists(os.path.join(dst, "__pycache__", "x.pyc"))
    root = os.path.join(TMP, "conf")
    tw_dir = os.path.join(root, "tools", "tw")
    os.makedirs(tw_dir)
    for n in ("board.py", "board 2.py", "orphan 3.py"):
        open(os.path.join(tw_dir, n), "w").write(n)
    open(os.path.join(root, "notes 2.md"), "w").write("the user's own")
    open(os.path.join(root, "notes.md"), "w").write("original")
    removed = scaffold.clean_conflicts(root)
    left = sorted(os.listdir(tw_dir))
    assert left == ["board.py", "orphan 3.py"] and os.path.exists(os.path.join(root, "notes 2.md")), (left, removed)


@test()
def history_keeps_app_state_out_of_git():
    """Caches, the timelapse and sessions are excluded from the project's history, and untracked if an
    older version committed them."""
    import subprocess
    from tracewright import history
    p = fixture_copy("hist-excl")
    cache = os.path.join(p.root, ".tracewright", "cache")
    os.makedirs(cache, exist_ok=True)
    open(os.path.join(cache, "model.glb"), "w").write("x" * 100)
    run = lambda *a: subprocess.run(["git", "-C", p.root, *a], capture_output=True, text=True)
    run("init", "-q"); run("add", "-A", "-f"); run("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "old app committed its cache")
    assert ".tracewright/cache/model.glb" in run("ls-files").stdout
    open(os.path.join(p.root, "README.md"), "a").write("\nmore\n")
    history.snapshot(p.root, "a checkpoint")
    tracked = run("ls-files").stdout
    assert ".tracewright/cache/model.glb" not in tracked and os.path.exists(os.path.join(cache, "model.glb"))
    assert ".tracewright/timelapse/" in open(os.path.join(p.root, ".git", "info", "exclude")).read()


@test(needs=("kicad",))
def new_endpoints_answer():
    """Order, stack-up, ideas, steering (refused when Claude is idle) and the timelapse video upload."""
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    pid = ProjectStore().import_copy(FIXTURE, "Endpoints demo").id

    async def go():
        async with TestClient(TestServer(make_app())) as c:
            r = await c.get("/api/ideas")
            d = await r.json()
            assert r.status == 200 and len(d["questions"]) == 5
            r = await c.get(f"/api/projects/{pid}/order?qty=10")
            d = await r.json()
            assert r.status == 200 and d["mode"] == "jlc" and d["estimate"]["qty"] == 10 and d["readiness"], d
            r = await c.put(f"/api/projects/{pid}/order/mode", json={"mode": "self"})
            assert r.status == 200 and (await r.json())["mode"] == "self"
            r = await c.put(f"/api/projects/{pid}/order/mode", json={"mode": "nope"})
            assert r.status == 400
            r = await c.get(f"/api/projects/{pid}/stackup")
            d = await r.json()
            assert d["board"] and d["layers"] == ["F.Cu", "B.Cu"], d
            r = await c.post(f"/api/projects/{pid}/chat/steer", json={"text": "hello"})
            assert r.status == 409
            r = await c.get(f"/api/projects/{pid}/file?raw=1&path=tracewright.json")     # a download keeps its own name
            assert r.status == 200 and 'filename="tracewright.json"' in r.headers.get("Content-Disposition", ""), r.headers
            r = await c.post(f"/api/projects/{pid}/timelapse/video?ext=webm", data=b"\x1a\x45\xdf\xa3" + b"0" * 1000)
            d = await r.json()
            assert r.status == 200 and d["path"].startswith("build/timelapse/") and d["bytes"] == 1004, d
    asyncio.run(go())


@test()
def accounts_sign_up_sign_in_and_the_gate():
    """With accounts on, the API needs a signed-in account; the first account is the owner; wrong
    passwords are refused (and throttled); sessions end on sign-out; owners close and open sign-ups."""
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright import accounts
    home = os.environ["TRACEWRIGHT_HOME"]
    if os.path.exists(os.path.join(home, "accounts.json")):
        os.remove(os.path.join(home, "accounts.json"))

    async def go():
        async with TestClient(TestServer(make_app())) as c:
            core = c.server.app["app"]
            core.settings.data["accounts_required"] = True
            st = await (await c.get("/api/auth/state")).json()
            assert st["user"] is None and st["required"] and st["signups"] and st["accounts"] == 0, st
            r = await c.get("/api/projects")
            assert r.status == 401 and (await r.json()).get("signin"), r.status
            assert (await c.get("/")).status == 200                                   # the page shows the sign-in screen
            r = await c.post("/api/auth/register", json={"email": "not-an-email", "password": "x"})
            assert r.status == 400
            r = await c.post("/api/auth/register", json={"email": "ada@example.com", "name": "Ada", "password": "password"})
            assert r.status == 400 and "common" in (await r.json())["error"]
            r = await c.post("/api/auth/register", json={"email": "ada@example.com", "name": "Ada", "password": "copper-pour-42"})
            d = await r.json()
            assert r.status == 200 and d["user"]["role"] == "owner" and not d["user"]["onboarded"], d
            assert (await c.get("/api/projects")).status == 200                        # the cookie is the session
            r = await c.patch("/api/auth/me", json={"onboarded": True, "name": "Ada L."})
            assert (await r.json())["onboarded"] is True
            assert (await c.post("/api/auth/logout")).status == 200
            assert (await c.get("/api/projects")).status == 401
            r = await c.post("/api/auth/login", json={"email": "ada@example.com", "password": "wrong-one-1"})
            assert r.status == 401
            r = await c.post("/api/auth/login", json={"email": "ADA@example.com", "password": "copper-pour-42", "remember": False})
            assert r.status == 200 and (await r.json())["user"]["name"] == "Ada L."
            r = await c.patch("/api/auth/config", json={"allow_signups": False})
            assert (await r.json())["signups"] is False
            r = await c.post("/api/auth/register", json={"email": "bob@example.com", "password": "bob-the-builder"})
            assert r.status == 403
            await c.patch("/api/auth/config", json={"allow_signups": True})
            users = await (await c.get("/api/auth/users")).json()
            assert [u["email"] for u in users] == ["ada@example.com"] and "pw" not in users[0]
            raw = open(os.path.join(home, "accounts.json")).read()
            assert "copper-pour-42" not in raw and "scrypt$" in raw
            assert oct(os.stat(os.path.join(home, "accounts.json")).st_mode & 0o777) == "0o600"
            core.settings.data["accounts_required"] = False
    asyncio.run(go())
    for _ in range(6):
        try:
            accounts.authenticate("ada@example.com", "nope-nope-1", ip="9.9.9.9")
        except accounts.AccountError as e:
            last = str(e)
    try:
        accounts.authenticate("ada@example.com", "copper-pour-42", ip="9.9.9.9")
        raise AssertionError("should be throttled")
    except accounts.AccountError as e:
        assert "too many" in str(e), e
    accounts._fails.clear()


@test()
def google_sign_in_with_pkce_against_a_fake_google():
    """Start, the browser's return with a code, the code traded at the token endpoint (a fake Google
    here), the ID token's audience / nonce / verified email checked, the window's poll collecting the
    session; a token for another app is refused."""
    import base64 as b64
    from aiohttp import web as aweb
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright import accounts
    from urllib.parse import urlparse, parse_qs
    settings = {"google_client_id": "cid.apps.googleusercontent.com", "google_client_secret": "shh", "allow_signups": True}
    seen = {}

    def jwt(claims):
        enc = lambda o: b64.urlsafe_b64encode(json.dumps(o).encode()).rstrip(b"=").decode()
        return f"{enc({'alg': 'RS256'})}.{enc(claims)}.sig"

    async def token(request):
        form = await request.post()
        seen.update(form)
        aud = "someone-else" if form["code"] == "evil" else settings["google_client_id"]
        return aweb.json_response({"id_token": jwt({"iss": "https://accounts.google.com", "aud": aud, "sub": "g-123",
                                                    "email": "grace@example.com", "email_verified": True, "name": "Grace",
                                                    "exp": time.time() + 600, "nonce": seen.get("nonce_expected")})})

    async def go():
        fake = aweb.Application()
        fake.router.add_post("/token", token)
        async with TestClient(TestServer(fake)) as g:
            url = str(g.make_url("/token"))
            start = accounts.google_start(settings, "http://127.0.0.1:9/api/auth/google/callback")
            q = parse_qs(urlparse(start["url"]).query)
            assert q["code_challenge_method"] == ["S256"] and q["scope"] == ["openid email profile"] and q["client_id"] == [settings["google_client_id"]]
            state = q["state"][0]
            seen["nonce_expected"] = q["nonce"][0]
            assert accounts.google_poll(start["poll"], start["secret"])[0] == "pending"
            assert accounts.google_poll(start["poll"], "wrong secret")[0] == "error"
            u = await accounts.google_finish(settings, state, "good-code", token_url=url)
            assert u["email"] == "grace@example.com" and u["google"], u
            assert seen["code_verifier"] and seen["grant_type"] == "authorization_code" and seen["client_secret"] == "shh"
            status, uid = accounts.google_poll(start["poll"], start["secret"])
            assert status == "ok" and uid == u["id"]
            assert accounts.google_poll(start["poll"], start["secret"])[0] == "error"            # collected once
            s2 = accounts.google_start(settings, "http://127.0.0.1:9/api/auth/google/callback")
            st2 = parse_qs(urlparse(s2["url"]).query)["state"][0]
            try:
                await accounts.google_finish(settings, st2, "evil", token_url=url)
                raise AssertionError("a token for another app must be refused")
            except accounts.AccountError as e:
                assert "not meant" in str(e), e
            again = accounts.google_start(settings, "http://127.0.0.1:9/api/auth/google/callback")
            st3 = parse_qs(urlparse(again["url"]).query)
            seen["nonce_expected"] = st3["nonce"][0]
            u2 = await accounts.google_finish(settings, st3["state"][0], "good-code", token_url=url)
            assert u2["id"] == u["id"]                                                            # the same person, not a new account
    asyncio.run(go())


@test()
def accounts_on_a_shared_server_owner_linking_and_reset():
    """On a server the first account takes the server's password (the first visitor is not always the
    admin) and sign-ups stay closed; a Google sign-in links an existing account only from that account's
    own Settings; with accounts off the old password sign-in still guards the page; a reset from the
    command line works at once, even after wrong tries, and signs the account's sessions out."""
    import base64 as b64, io, contextlib
    from aiohttp import web as aweb
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright import accounts, cli
    from urllib.parse import urlparse, parse_qs
    home = os.environ["TRACEWRIGHT_HOME"]
    if os.path.exists(os.path.join(home, "accounts.json")):
        os.remove(os.path.join(home, "accounts.json"))
    old_pw = os.environ.get("TW_PASSWORD")
    os.environ["TW_PASSWORD"] = "correct horse battery"
    who = {"good": ("g-1", "owner@example.com"), "rival": ("g-2", "rival@example.com"), "second": ("g-3", "second@example.com")}
    seen = {}

    def jwt(claims):
        enc = lambda o: b64.urlsafe_b64encode(json.dumps(o).encode()).rstrip(b"=").decode()
        return f"{enc({'alg': 'RS256'})}.{enc(claims)}.sig"

    async def token(request):
        form = await request.post()
        sub, email = who[form["code"]]
        return aweb.json_response({"id_token": jwt({"iss": "https://accounts.google.com", "aud": "cid", "sub": sub, "email": email,
                                                    "email_verified": True, "exp": time.time() + 600, "nonce": seen["nonce"]})})

    async def google(settings, code, url, **kw):
        st = accounts.google_start(settings, "http://x/api/auth/google/callback", **kw)
        q = parse_qs(urlparse(st["url"]).query)
        seen["nonce"] = q["nonce"][0]
        return await accounts.google_finish(settings, q["state"][0], code, token_url=url)

    async def go():
        webapp = make_app()
        core = webapp["app"]
        core.require_auth = True                                       # reachable beyond 127.0.0.1, no window key
        core.settings.data.update({"accounts_required": True, "google_client_id": "cid", "allow_signups": None})   # the default
        try:
            async with TestClient(TestServer(webapp)) as c:
                st = await (await c.get("/api/auth/state")).json()
                assert st["claim"] and st["accounts"] == 0, st
                assert (await c.get("/")).status == 200
                body = {"email": "owner@example.com", "name": "Owner", "password": "copper-pour-42"}
                r = await c.post("/api/auth/register", json=body)
                assert r.status == 403 and (await r.json())["claim"], r.status
                assert (await c.post("/api/auth/register", json={**body, "server_password": "wrong"})).status == 403
                assert (await c.post("/api/auth/google/start", json={})).status == 403          # nor by Google first
                r = await c.post("/api/auth/register", json={**body, "server_password": "correct horse battery"})
                assert r.status == 200 and (await r.json())["user"]["role"] == "owner"
                c.session.cookie_jar.clear()
                st = await (await c.get("/api/auth/state")).json()
                assert not st["claim"] and not st["signups"], st                                  # closed on a server
                r = await c.post("/api/auth/register", json={"email": "x@example.com", "password": "copper-pour-43"})
                assert r.status == 403 and "closed" in (await r.json())["error"]
                assert (await c.post("/api/auth/google/start", json={"link": True})).status == 401

                # accounts off: the server's own password sign-in guards the page again
                core.settings.data["accounts_required"] = False
                r = await c.get("/", allow_redirects=False)
                assert r.status == 302 and r.headers["Location"] == "/login"
                assert (await c.post("/api/auth/register", json={**body, "email": "y@example.com"})).status in (401, 403)
                core.settings.data["accounts_required"] = True

            # Google on a server: an existing account (same email) is linked only from its own Settings
            fake = aweb.Application()
            fake.router.add_post("/token", token)
            async with TestClient(TestServer(fake)) as g:
                url = str(g.make_url("/token"))
                cfg = {"google_client_id": "cid", "google_client_secret": ""}
                try:
                    await google(cfg, "good", url, shared=True)
                    raise AssertionError("a same-email account on a server must not be taken over by a Google sign-in")
                except accounts.AccountError as e:
                    assert "sign in with its password" in str(e).lower(), e
                owner = next(u for u in accounts.users() if u["email"] == "owner@example.com")
                u = await google(cfg, "good", url, shared=True, link_uid=owner["id"])
                assert u["id"] == owner["id"] and u["google"]
                assert (await google(cfg, "good", url, shared=True))["id"] == owner["id"]        # linked: signs in now
                try:
                    await google(cfg, "second", url, shared=True)
                    raise AssertionError("sign-ups are closed on a server")
                except accounts.AccountError as e:
                    assert "closed" in str(e)
                cfg["allow_signups"] = True
                rival = await google(cfg, "rival", url, shared=True)
                assert rival["role"] == "member"
                try:
                    await google(cfg, "good", url, shared=True, link_uid=rival["id"])
                    raise AssertionError("a Google account linked to someone else must not move")
                except accounts.AccountError as e:
                    assert "another account" in str(e)
                assert (await google(cfg, "second", url, shared=False))["role"] == "member"         # on a Mac: open

            # a reset from the command line: at once, even after wrong tries; sessions end
            tok = accounts.new_session(owner["id"])
            for _ in range(6):
                try:
                    accounts.authenticate("owner@example.com", "nope", "10.0.0.9")
                except accounts.AccountError:
                    pass
            try:
                accounts.authenticate("owner@example.com", "copper-pour-42", "10.0.0.9")
                raise AssertionError("six wrong tries should lock the account for a while")
            except accounts.AccountError as e:
                assert "too many" in str(e)
            real_stdin, sys.stdin = sys.stdin, io.StringIO("solder-bridge-77\n")
            try:
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    assert cli.main(["account", "reset", "owner@example.com", "--stdin"]) == 0
                    assert cli.main(["account", "list"]) == 0
            finally:
                sys.stdin = real_stdin
            assert "owner@example.com" in out.getvalue() and "Done" in out.getvalue(), out.getvalue()
            assert accounts.authenticate("owner@example.com", "solder-bridge-77", "10.0.0.9")["id"] == owner["id"]
            assert accounts.session_user(tok) is None
        finally:
            if old_pw is None:
                os.environ.pop("TW_PASSWORD", None)
            else:
                os.environ["TW_PASSWORD"] = old_pw
            core.settings.data.update({"accounts_required": False, "google_client_id": ""})
    asyncio.run(go())


@test()
def guided_start_canvas_ready_and_start():
    """A guided start stays in the intake (never unattended) while Claude fills the canvas through its tools;
    ready_to_start shows the Start card; Start ends the intake, marks the brief done and hands Claude the
    go-ahead (as a note when it is still working); a second Start is refused."""
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import agent_tools, canvas, prompts
    p = ProjectStore().create("Guided demo", "A USB-C sensor node", {"workflow": "guided"})
    assert p.start_phase() == "intake" and not p.intake_done() and not p.unattended() and p.run_mode() == "autonomous"
    classic = ProjectStore().create("Classic demo", "x", {})
    assert classic.start_phase() is None

    async def go():
        webapp = make_app()
        app = webapp["app"]
        rt = app.rt(p.id)
        events = []
        real_emit = rt.hub.emit
        rt.hub.emit = lambda type_, **kw: (events.append((type_, kw)), real_emit(type_, **kw))
        tools = {t.name: t for t in agent_tools.tool_list(rt, app)}
        assert "Guided start, intake" in prompts.turn_context(rt)
        r = await tools["canvas"].handler({"section": "diagram", "data": {
            "blocks": [{"id": "usb", "label": "USB-C", "kind": "connector"}, {"id": "ldo", "label": "3.3 V LDO", "kind": "power"},
                       {"id": "mcu", "label": "RP2040", "kind": "mcu"}, {"id": "x", "label": "Mystery", "kind": "nonsense"}],
            "links": [{"from": "usb", "to": "ldo", "label": "5 V", "kind": "power"}, {"from": "ldo", "to": "ghost"}]}})
        assert "2 item" not in r["content"][0]["text"] and "4 items" in r["content"][0]["text"], r
        cv = canvas.load(p.root)
        assert [b["kind"] for b in cv["diagram"]["blocks"]] == ["connector", "power", "mcu", "other"]
        assert len(cv["diagram"]["links"]) == 1                              # the link to a missing block is dropped
        await tools["canvas"].handler({"section": "parts", "data": {"items": [{"role": "Regulator", "mpn": "AMS1117-3.3",
                                                                              "lcsc": "c6186", "package": "SOT-223"}]}})
        assert canvas.load(p.root)["parts"]["items"][0]["lcsc"] == "C6186"
        assert any(t == "canvas.update" for t, _ in events)
        bad = await tools["canvas"].handler({"section": "sketches", "data": {}})
        assert bad.get("is_error")
        r = await tools["ready_to_start"].handler({"summary": "A small sensor node.", "steps": ["Parts", "Schematic", "Board"]})
        assert rt.p.start_phase() == "ready" and ("project.start", {"phase": "ready"}) in events
        assert "Guided start, ready" in prompts.turn_context(rt)

        sent = []

        class FakeAgent:
            busy = True
            async def steer(self, text): sent.append(("steer", text))
            async def send(self, text, **kw): sent.append(("send", text))
        app.agent = lambda pid: FakeAgent()
        async with TestClient(TestServer(webapp)) as c:
            d = await (await c.get(f"/api/projects/{p.id}/canvas")).json()
            assert d["phase"] == "ready" and d["plan"]["steps"] == ["Parts", "Schematic", "Board"] and d["parts"]["items"][0]["found"] in (True, False)
            r = await c.post(f"/api/projects/{p.id}/start", json={})
            assert r.status == 200, await r.text()
            assert sent and sent[0][0] == "steer" and "I pressed Start" in sent[0][1]
            assert rt.p.start_phase() is None and rt.p.intake_done() and rt.p.unattended()
            assert ("project.start", {"phase": "done"}) in events
            assert (await c.post(f"/api/projects/{p.id}/start", json={})).status == 409
        rt.stop()
    asyncio.run(go())


@test()
def project_store_is_quick_and_knows_icloud_only_files():
    """The home screen's list and every request's project lookup stay quick: a known id goes straight to its
    folder (the other projects' settings are not read again), the list reads projects side by side, a check
    report is read again only when it changed, and the main files macOS keeps in iCloud only are counted
    (and not opened just to list the project)."""
    from tracewright import projects as P
    st = P.ProjectStore()
    made = [st.create(f"Store board {i}", "", {"layers": 2}) for i in range(4)]
    ids = {s["id"] for s in st.list()}
    assert {p.id for p in made} <= ids
    reads = []
    orig = P.Project.reload
    P.Project.reload = lambda self: (reads.append(self.root), orig(self))[1]
    try:
        for _ in range(5):
            assert st.get(made[2].id).root == made[2].root
        assert set(reads) == {made[2].root}, f"lookups re-read other projects: {sorted(set(reads))}"
        try:
            st.get("no-such-project")
            raise AssertionError("an unknown id was found")
        except KeyError:
            pass
    finally:
        P.Project.reload = orig
    # the check report: read once, again only after it changes
    p = st.get(made[0].id)
    os.makedirs(p.tw.build, exist_ok=True)
    rep = os.path.join(p.tw.build, "checks.json")
    with open(rep, "w") as f:
        json.dump({"counts": {"error": 0, "warning": 1, "info": 0, "pass": 3}, "generated": "2026-09-29T10:00:00", "checks": []}, f)
    opened = []
    orig_read = P.Project._read_checks
    P.Project._read_checks = lambda self, f: (opened.append(f), orig_read(self, f))[1]
    try:
        a, b = p.checks_summary(), p.checks_summary()
        assert a == b and a["counts"]["warning"] == 1 and len(opened) == 1, (a, opened)
        time.sleep(0.01)
        with open(rep, "w") as f:
            json.dump({"counts": {"error": 1, "warning": 0, "info": 0, "pass": 3}, "generated": "2026-09-29T10:05:00", "checks": []}, f)
        assert p.checks_summary()["counts"]["error"] == 1 and len(opened) == 2
    finally:
        P.Project._read_checks = orig_read
    # iCloud only: macOS marks the placeholder with SF_DATALESS; such a report is not opened for the list
    assert P.in_cloud_only(type("St", (), {"st_flags": P.SF_DATALESS})()) and not P.in_cloud_only(os.stat(rep))
    real_stat = os.stat

    class Fake:
        def __init__(self, st):
            self._st = st
            self.st_flags = P.SF_DATALESS

        def __getattr__(self, k):
            return getattr(self._st, k)
    P.os.stat = lambda f, *a, **k: Fake(real_stat(f, *a, **k)) if str(f).endswith("checks.json") else real_stat(f, *a, **k)
    try:
        p._checks_key = None
        s = p.summary()
        assert s["cloud_only"] == 1 and s["checks"] is None, (s["cloud_only"], s["checks"])
    finally:
        P.os.stat = real_stat
    assert p.summary()["cloud_only"] == 0


@test()
def setup_says_when_a_pick_cannot_work():
    """While the guided start fills in, each pick is checked against the plan: a header longer than any edge, a
    289-ball BGA on 2 layers, a 2.54 mm header under a 5 mm height limit, a floorplan bigger than the size limit cannot
    work; Ethernet on 2 layers and 20 A on 1 oz copper are tight -- each with its fix. Claude is told about each once;
    the user's new limit is checked at once."""
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import canvas, feasible, agent_tools
    p = ProjectStore().create("Feasibility", "", {"layers": 2})
    p.cfg["constraints"] = {"layers": 2, "max_height_mm": 5, "max_size_mm": [45, 70], "max_input_a": 20}
    p.save()
    cv = {"requirements": {"items": [{"label": "Network", "value": "10/100 Ethernet over RMII"}]},
          "parts": {"items": [{"role": "MCU", "mpn": "MIMXRT1176DVMAA", "package": "BGA-289 0.8 mm", "qty": 1},
                              {"role": "GPIO", "mpn": "2x20 pin header 2.54", "package": "2.54 mm", "qty": 2}]},
          "floorplan": {"board": {"w": 40, "h": 65}, "holes": [], "keepouts": [],
                        "items": [{"id": "long", "label": "2x40 header", "ref": "J9", "edge": "top", "at": 20, "w": 101.6, "h": 5.08}]}}
    for sec in ("requirements", "parts", "floorplan"):
        canvas.update(p.root, sec, cv[sec])
    got = feasible.check(p.root)
    keys = {i["key"]: i for i in got}
    assert keys["fit:long"]["level"] == "impossible" and "make that side at least" in keys["fit:long"]["why"], keys.get("fit:long")
    assert keys["bga:MIMXRT1176DVMAA"]["level"] == "impossible" and "6 layers" in keys["bga:MIMXRT1176DVMAA"]["why"]
    assert keys["height:a 2.54 mm pin header"]["level"] == "impossible"
    assert keys["pairs-2l"]["level"] == "tight" and keys["current"]["level"] == "tight" and "2 oz" in keys["current"]["fix"]
    assert [i["level"] for i in got] == sorted([i["level"] for i in got], key=lambda l: l != "impossible"), "impossible first"
    assert all(i["fix"] and i["why"] for i in got)
    assert not any(k.startswith("sides:") for k in keys), "parts on both sides unless the user says top only"
    p.cfg["constraints"]["assembly_sides"] = "top only"                # a BGA's small capacitors belong under it
    p.save()
    side = {i["key"]: i for i in feasible.check(p.root)}.get("sides:MIMXRT1176DVMAA")
    assert side and side["level"] == "tight" and "both sides" in side["fix"], side
    del p.cfg["constraints"]["assembly_sides"]
    p.save()
    for layers, tight in ((8, True), (10, False)):                     # enough layers, but every signal layer taken?
        p.cfg["constraints"]["layers"] = layers
        p.save()
        m = {i["key"]: i for i in feasible.check(p.root)}.get("bga-margin:MIMXRT1176DVMAA")
        assert bool(m) == tight and (not m or (m["level"] == "tight" and f"{layers + 2} layers" in m["fix"])), (layers, m)
    p.cfg["constraints"]["layers"] = 2
    p.save()

    async def go():
        webapp = make_app()
        app = webapp["app"]
        async with TestClient(TestServer(webapp)) as c:
            js = await (await c.get(f"/api/projects/{p.id}/canvas")).json()
            assert any(i["key"] == "fit:long" for i in js["feasibility"]), js.get("feasibility")
            rt = app.rt(p.id)
            T = {t.name: t.handler for t in agent_tools.tool_list(rt, app)}
            out = (await T["canvas"]({"section": "requirements", "data": cv["requirements"]}))["content"][0]["text"]
            assert "CANNOT WORK: J9 2x40 header does not fit. J9 2x40 header is 80 mm long and the top edge is 40 mm: make that side" in out \
                and "tell the user now" in out, out
            out = (await T["canvas"]({"section": "requirements", "data": cv["requirements"]}))["content"][0]["text"]
            assert "CANNOT WORK" not in out, "told twice"
            events = []
            rt.hub.emit = lambda type_, **kw: events.append((type_, kw))
            r = await c.patch(f"/api/projects/{p.id}", json={"constraints": {"max_size_mm": [30, 30]}})
            assert r.status == 200
            fz = next(kw["canvas"]["feasibility"] for t, kw in events if t == "canvas.update")
            assert any(i["key"] == "size" for i in fz), fz
            assert any("cannot work" in u and "x 30 mm" in u for u in rt.user_changes), rt.user_changes
            rt.stop()
    asyncio.run(go())


@test()
def setup_check_and_new_project_defaults():
    """The setup check says what the app needs and how to fix what is missing (every row has a title and a detail; a
    missing one a fix), the info the projects page reads carries it, and a new project starts with the Design defaults
    from Settings: flat sheets, the dense router preset, test points on top."""
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import doctor, config
    rows = doctor.checks()
    ids = {r["id"] for r in rows}
    assert {"kicad", "pcbnew", "libraries", "ngspice", "claude", "packages", "workspace", "git"} <= ids, ids
    assert all(r["title"] and r["detail"] for r in rows) and all(r["fix"] for r in rows if not r["ok"]), rows
    assert next(r for r in rows if r["id"] == "kicad")["required"] is True

    async def go():
        webapp = make_app()
        app = webapp["app"]
        async with TestClient(TestServer(webapp)) as c:
            info = await (await c.get("/api/info")).json()
            assert {r["id"] for r in info["doctor"]} == ids, info["doctor"]
            d = await (await c.get("/api/doctor")).json()
            assert len(d["checks"]) == len(rows)
            app.settings.update({"default_schematic_style": "flat", "default_route_preset": "dense", "default_tp_side": "F"})
            p = ProjectStore().create("Defaults demo", "a tiny board", {})
            assert p.cfg["schematic"]["style"] == "flat" and p.cfg["route"]["preset"] == "dense" and p.cfg["make"]["tp_side"] == "F", p.cfg
            app.settings.update({"default_schematic_style": "hierarchical", "default_route_preset": "balanced", "default_tp_side": "B"})
            p2 = ProjectStore().create("Defaults demo 2", "", {})
            assert p2.cfg["schematic"]["style"] == "hierarchical" and "route" not in p2.cfg and "make" not in p2.cfg, p2.cfg
    asyncio.run(go())


@test(needs=("kicad",))
def failure_modes_answer_plainly():
    """When something underneath fails -- a board file cut short or garbled, ngspice missing, a project folder gone --
    each endpoint answers with a JSON error a person can read, and the app keeps running."""
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    store = ProjectStore()
    pid = store.import_copy(FIXTURE, "Failure demo").id
    pid2 = store.import_copy(FIXTURE, "Failure demo 2").id

    async def go():
        webapp = make_app()
        app = webapp["app"]
        async with TestClient(TestServer(webapp)) as c:
            rt = app.rt(pid)
            # ngspice missing
            os.environ["TW_NGSPICE"] = "/nonexistent/libngspice.dylib"
            try:
                r = await c.post(f"/api/projects/{pid}/simulate/signal", json={"net": "USB_D_P"})
                body = await r.json()
                assert r.status in (422, 500) and "ngspice" in body["error"].lower(), (r.status, body)
            finally:
                os.environ.pop("TW_NGSPICE", None)
            # a board cut in half, then garbled
            pcb = rt.p.tw.pcb
            whole = open(pcb, encoding="utf-8").read()
            for broken in (whole[:len(whole) // 2], "(kicad_pcb (version 2024) (oops"):
                open(pcb, "w", encoding="utf-8").write(broken)
                for method, path, body in (("get", "board", None), ("get", "routing", None), ("get", "board/space", None),
                                           ("get", "escape", None), ("get", "make", None), ("post", "simulate/drop", {"net": "+3V3"})):
                    r = await (c.get(f"/api/projects/{pid}/{path}") if method == "get" else c.post(f"/api/projects/{pid}/{path}", json=body))
                    assert r.headers.get("content-type", "").startswith("application/json"), (path, r.status, await r.text())
                    js = await r.json()
                    if r.status >= 400:
                        assert js.get("error") and "Traceback" not in js["error"], (path, js)
            open(pcb, "w", encoding="utf-8").write(whole)
            assert (await c.get(f"/api/projects/{pid}/board")).status == 200
            # the project folder gone
            shutil.rmtree(app.rt(pid2).p.root)
            r = await c.get(f"/api/projects/{pid2}/simulate")
            assert r.status >= 400 or (await r.json()).get("board") is False, r.status
            assert (await (await c.get("/api/health")).json())["ok"] is True
            rt.stop()
    asyncio.run(go())


@test()
def screenshot_comparison_spots_a_change():
    """The browser tests' screenshot comparison (--screens): the same picture passes, one with a part of it changed
    fails and leaves a picture of the difference."""
    from PIL import Image, ImageDraw
    sys.path.insert(0, os.path.join(ROOT, "tests"))
    import ui_tests
    d = os.path.join(TMP, "screens")
    os.makedirs(d, exist_ok=True)
    old = ui_tests.SCREEN_DIR, dict(ui_tests.SCREENS)
    ui_tests.SCREEN_DIR = os.path.join(d, "ref")
    try:
        img = Image.new("RGB", (960, 600), (30, 32, 36))
        ImageDraw.Draw(img).rectangle([100, 100, 400, 300], fill=(200, 120, 60))
        a = os.path.join(d, "view.png")
        img.save(a)
        ui_tests.SCREENS.update(mode="compare", failed=[])
        ui_tests.compare_screen("view", a)                         # no reference yet: this becomes it
        ui_tests.compare_screen("view", a)
        assert not ui_tests.SCREENS["failed"], ui_tests.SCREENS["failed"]
        ImageDraw.Draw(img).rectangle([300, 200, 900, 580], fill=(240, 240, 240))
        img.save(a)
        ui_tests.compare_screen("view", a)
        assert ui_tests.SCREENS["failed"] and os.path.exists(os.path.join(d, "view-diff.png")), ui_tests.SCREENS["failed"]
    finally:
        ui_tests.SCREEN_DIR = old[0]
        ui_tests.SCREENS.clear()
        ui_tests.SCREENS.update(old[1])


@test()
def web_modules_import_what_they_use():
    """Every page module imports the helpers it calls from the others (a missing import only fails when that
    button is pressed: the BOM's Save money dialog did, with modal)."""
    import glob
    web = os.path.join(ROOT, "tracewright", "web", "js")
    mods = {}
    for f in glob.glob(os.path.join(web, "*.js")):
        src = open(f).read()
        exp = set(re.findall(r"export (?:async )?function (\w+)", src)) | set(re.findall(r"export (?:const|let|class) (\w+)", src))
        mods[os.path.basename(f)] = (src, exp)
    owner = {n: f for f, (_, exp) in mods.items() for n in exp}
    bad = []
    for f, (src, _) in mods.items():
        have = set()
        for m in re.finditer(r"import\s*\{([^}]*)\}\s*from|const\s*\{([^}]*)\}\s*=\s*await\s+import\(", src):
            have |= {x.strip().split(" as ")[-1].split(":")[-1].strip() for x in (m.group(1) or m.group(2)).split(",") if x.strip()}
        have |= set(re.findall(r"(?:function|const|let|var|class)\s+(\w+)", src))
        have |= set(re.findall(r"^\s+(?:async\s+)?(\w+)\s*\([^)]*\)\s*\{", src, re.M))            # methods
        for name, where in owner.items():
            if where == f or name in have:
                continue
            if re.search(r"(?<![\w.$])" + re.escape(name) + r"\s*\(", src) or re.search(r"new\s+" + re.escape(name) + r"\b", src):
                bad.append(f"{f} calls {name} ({where}) without importing it")
    assert not bad, bad


def _browser(part):
    """The real UI in headless Chrome against a throwaway server with the demo (tests/ui_tests.py), a third of it: every
    place and its views, at several window sizes, in both themes, with no console errors along the way. Screenshots go
    to TW_UI_OUT when it is set (CI keeps them)."""
    import subprocess
    out = os.environ.get("TW_UI_OUT") or os.path.join(TMP, "ui")
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "ui_tests.py"), "--out", out, "--shard", f"{part}/3"],
                       capture_output=True, text=True, timeout=850)
    bad = [l.strip() for l in r.stdout.splitlines() if l.strip().startswith("FAIL")]
    assert r.returncode == 0, "; ".join(bad) or (r.stdout + r.stderr)[-2500:]


@test(needs=("chrome", "kicad"))
def browser_ui_first_third():
    _browser(1)


@test(needs=("chrome", "kicad"))
def browser_ui_second_third():
    _browser(2)


@test(needs=("chrome", "kicad"))
def browser_ui_last_third():
    _browser(3)


@test()
def toolkit_update_sets_local_edits_aside():
    """Claude's edits to a project's tools/tw survive an app update as copies (and Claude hears of
    them once); an untouched copy leaves nothing behind."""
    from tracewright import scaffold, prompts
    root = tempfile.mkdtemp(prefix="twtk-")
    try:
        scaffold.install_toolkit(root)
        assert scaffold.set_aside_local_edits(root) is None                  # nothing changed yet
        f = os.path.join(root, "tools", "tw", "sch", "auto.py")
        with open(f, "a") as fh:
            fh.write("\n# a local fix\n")
        with open(os.path.join(root, "tools", "tw", "mine.py"), "w") as fh:
            fh.write("X = 1\n")
        cfg = {"name": "t"}
        saved = scaffold.history.snapshot, scaffold.install_agent_files
        scaffold.history.snapshot = lambda *a, **k: None                    # no shadow repo in a temp folder
        scaffold.install_agent_files = lambda *a, **k: None
        try:
            scaffold.refresh(root, cfg)
        finally:
            scaffold.history.snapshot, scaffold.install_agent_files = saved
        tl = cfg.get("toolkit_local")
        assert tl and sorted(tl["files"]) == ["mine.py", os.path.join("sch", "auto.py")], tl
        kept = os.path.join(root, tl["dir"])
        assert open(os.path.join(kept, "sch", "auto.py")).read().endswith("# a local fix\n")
        assert "# a local fix" not in open(f).read()                          # the app's copy is back
        assert scaffold.set_aside_local_edits(root) is None                  # and recorded as installed

        class P:
            def __init__(self):
                self.cfg, self.saved = cfg, 0
            def start_phase(self):
                return None
            def unattended(self):
                return False
            def run_mode(self):
                return "check_in"
            def save(self):
                self.saved += 1

        class RT:
            def __init__(self):
                self.p, self.selection, self.live = P(), {}, {}
            def take_user_changes(self):
                return []
        rt = RT()
        first = prompts.turn_context(rt)
        assert "tools/tw" in first and tl["dir"] in first and rt.p.saved == 1, first
        assert tl["dir"] not in prompts.turn_context(rt)                      # told once
    finally:
        shutil.rmtree(root, ignore_errors=True)


@test()
def overview_update_changelog_and_board_at_a_checkpoint():
    import subprocess
    from aiohttp.test_utils import TestServer, TestClient
    from tracewright.server import make_app
    from tracewright.projects import ProjectStore
    from tracewright import update, overview
    assert update.newer("0.2.1", "0.2.0") and not update.newer("0.2.0", "0.2.0") and update.newer("v1.0.0", "0.9.9")
    prj = ProjectStore().import_copy(FIXTURE, "Overview demo")
    steps = overview.next_steps(prj, {"parts": 21, "placed": 21, "nets": 16, "routed": 13, "unrouted": 0, "tracks": 83}, {"no_lcsc": 0}, None, "jlc")
    assert steps and steps[0]["title"] == "Run checks", steps

    async def go():
        async with TestClient(TestServer(make_app())) as c:
            d = await (await c.get(f"/api/projects/{prj.id}/overview")).json()
            assert d["board"]["parts"] == 22 and d["board"]["layers"] == 2 and d["next"], d.get("board")
            ch = await (await c.get("/api/changelog")).json()
            rel = {r["version"]: r for r in ch["releases"]}
            assert ch["releases"][0]["version"] == tracewright.__version__ and ch["releases"][0]["body"].strip(), ch["releases"][0]
            assert "Accounts" in rel["0.2.0"]["body"]
            u = await (await c.get("/api/update")).json()
            assert u["current"] == tracewright.__version__
            log = await (await c.get(f"/api/projects/{prj.id}/history")).json()
            rev = log[-1]["hash"]
            r = await c.get(f"/api/projects/{prj.id}/board-at/{rev}")
            d = await r.json()
            assert r.status == 200 and len(d["picture"]["fp"]) == 22, (r.status, d)
            now = await (await c.get(f"/api/projects/{prj.id}/board-at/now")).json()
            assert now["picture"]["stats"]["tracks"] == d["picture"]["stats"]["tracks"]
            assert (await c.get(f"/api/projects/{prj.id}/board-at/..%2Fx")).status in (400, 404)
    asyncio.run(go())


@test()
def a_copy_keeps_the_designs_settings():
    """A Tracewright project copied in keeps what belongs to its design (the nets' currents, the stack-up, routing and
    schematic choices, regions) and gets an identity of its own."""
    from tracewright.projects import ProjectStore, design_settings
    src = os.path.join(TMP, "settings-src")
    shutil.copytree(FIXTURE, src)
    f = os.path.join(src, "tracewright.json")
    cfg = json.load(open(f))
    cfg.update(id="the-original", stackup={"layers": 4}, route={"minutes": 7}, regions=[{"name": "a"}], start={"phase": "intake"}, archived=True)
    json.dump(cfg, open(f, "w"))
    p = ProjectStore().import_copy(src, "Settings copy")
    assert p.cfg["nets"]["+5V"]["current"] == 0.5 and p.cfg["stackup"] == {"layers": 4} and p.cfg["route"] == {"minutes": 7}, p.cfg
    assert p.cfg["regions"] and p.cfg["schematic"]["style"] == "hierarchical", p.cfg
    assert p.cfg["id"] != "the-original" and not p.cfg.get("start") and not p.cfg.get("archived"), p.cfg
    assert design_settings(None) == {}


@test()
def the_mac_menus_name_the_places_and_views_the_app_has():
    js = open(os.path.join(ROOT, "tracewright", "web", "js", "workspace.js"), encoding="utf-8").read()
    swift = open(os.path.join(ROOT, "macos", "Tracewright.swift"), encoding="utf-8").read()
    places = re.findall(r'\["(\w+)", "([\w -]+)", "[\w-]+", \[', js[js.index("export const PLACES"):js.index("const SUB")])
    menu = lambda name: re.findall(r'\("([^"]+)", "(\w+)"\)', re.search(r"let " + name + r": \[\(String, String\)\] = \[(.*?)\]\n", swift, re.S).group(1))
    assert [(t, i) for i, t in places] == menu("places") and len(places) == 7, (places, menu("places"))
    tabs = set(re.findall(r'\["(\w+)", "[^"]+", "[\w-]+"\]', js[js.index("TABS"):js.index("export const PLACES")]))
    assert {i for _, i in menu("views")} <= tabs, {i for _, i in menu("views")} - tabs
    named = set(re.findall(r'cmd\("[^"]+", "([\w-]+)"', swift))              # every other menu entry has its command
    alljs = "".join(open(os.path.join(ROOT, "tracewright", "web", "js", f), encoding="utf-8").read() for f in ("app.js", "workspace.js", "projects.js"))
    have = set(re.findall(r'(?:command|c)\("([\w-]+)"', alljs))
    assert named <= have, named - have
