import copy
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import types as types_module
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fault_injection as fi  # noqa: E402
from fault_injection import CHAT, Panel, ROOT, analysis_answers, analysis_first_report, analysis_panel, check, module_timeline, standalone_timeline  # noqa: E402
from tgwitness import ai  # noqa: E402


def base_written_artifacts(folder):
    from tgwitness.app import create_app
    from tgwitness.verify import fingerprint as key_fingerprint
    folder = Path(folder)
    work = Path(tempfile.mkdtemp(dir=folder.parent)) / "copy"
    shutil.copytree(folder / "workspace", work)
    app = create_app(data_dir=work)
    ident = json.loads((folder / "report-id.json").read_text())["id"]
    with Panel(app) as http:
        pin = key_fingerprint(app.state.vault.public_key)
        timeline, problem = module_timeline(folder / "timeline-base.zip", pin)
        code, _ = standalone_timeline("timeline", folder / "timeline-base.zip", "--fingerprint", pin, "--json")
        check("a timeline package written by the base tree verifies offline",
              timeline is not None and timeline["format"] == "tgwitness-timeline-v1" and code == 0, problem or code)
        admin = {"Authorization": "Bearer " + app.state.access.vault.token}
        opened = http.get("/api/analysis/reports/" + ident, headers=admin)
        result = http.get("/api/analysis/reports/%s/verification" % ident, headers=admin)
        result = result.json() if result.status_code == 200 else {"status": result.status_code}
        second = http.get("/api/analysis/reports/" + json.loads((folder / "report-id.json").read_text())["second"],
                          headers=admin)
        revised = http.patch("/api/analysis/reports/" + ident, headers=admin, json={"title": "Base report"})
        after = http.get("/api/analysis/reports/%s/verification" % ident, headers=admin)
        after = after.json() if after.status_code == 200 else {"status": after.status_code}
    check("an analysis written by the base tree, with its re-analysis and an earlier revision, still verifies",
          opened.status_code == 200 and second.status_code == 200 and result.get("context") == "signed"
          and result.get("answer") == "not signed" and result.get("request") == "recomputed from the saved context"
          and revised.status_code == 200 and after.get("revisions") == {"entries": 2, "sealed": 1, "unsealed_before": 1},
          {"opened": opened.status_code, "second": second.status_code, "result": str(result)[:300],
           "after": str(after)[:300]})


class HttpPanel:
    def __init__(self, base, token):
        self.base, self.token = base, token

    def request(self, method, path, json_body=None):
        import urllib.error
        import urllib.request
        data = None if json_body is None else json.dumps(json_body).encode()
        request = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers={"Authorization": "Bearer " + self.token,
                                                  "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                status, content = response.status, response.read()
        except urllib.error.HTTPError as exc:
            status, content = exc.code, exc.read()
        return types_module.SimpleNamespace(status_code=status, content=content, text=content.decode("utf-8", "replace"),
                                            json=lambda: json.loads(content))

    def get(self, path, headers=None):
        return self.request("GET", path)

    def post(self, path, headers=None, json=None):
        return self.request("POST", path, json)

    def patch(self, path, headers=None, json=None):
        return self.request("PATCH", path, json)


def analysis_panel_view(root, shots=None):
    import socket
    import uvicorn
    from tgwitness.analysis import digest
    from tgwitness.app import create_app
    from tgwitness.store import canonical
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        check("the report list marks a report that failed its integrity check with the reason", False, exc)
        return
    root.mkdir()
    original = ai.Provider.complete
    answer, answers = analysis_answers()
    ai.Provider.complete = answer
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(600):
            if server.started:
                break
            time.sleep(0.1)
        analysis_panel(app)
        vault, store = app.state.vault, app.state.store
        token = app.state.access.vault.token
        http = HttpPanel("http://127.0.0.1:%d" % port, token)
        first, first_id, _ = analysis_first_report(http, {}, answers)
        answers.append({"claims": [{"type": "inference", "text": "The seller named wallet TQ1.",
                                    "citations": [{"id": first_id, "quote": "The wallet is TQ1"}]}]})
        second = http.post("/api/analysis/reports/%s/reanalyze" % first["id"], json={"consent": True}).json()
        http.patch("/api/analysis/reports/" + first["id"], json={"title": "First report", "analyst_note": "Checked."})
        http.patch("/api/analysis/reports/" + second["id"], json={"title": "Second version"})
        tampered, _, _ = analysis_first_report(http, {}, answers)
        http.patch("/api/analysis/reports/" + tampered["id"], json={"title": "Tampered report"})
        stored = vault.read("analysis-report-" + tampered["id"])
        stored["model_summary"][0]["text"] = "The seller is guilty of fraud."
        vault.save("analysis-report-" + tampered["id"], stored)
        earlier = copy.deepcopy(first)
        for key in ("seal", "revisions_seal"):
            earlier.pop(key, None)
        earlier["id"] = earlier["lineage"] = "ab" * 16
        earlier["title"] = "Earlier report"
        earlier["manifest"] = {key: value for key, value in earlier["manifest"].items() if key != "answer_seal"}
        earlier["manifest"]["analysis_id"] = earlier["id"]
        earlier["manifest_sha256"] = digest(earlier["manifest"])
        earlier["manifest_signature"] = vault.sign(canonical(earlier["manifest"]))
        vault.save("analysis-report-" + earlier["id"], earlier)
        store.set_setting("analysis_reports", store.get_setting("analysis_reports", []) + [
            {k: earlier[k] for k in ("id", "title", "created_at", "owner", "version", "previous", "lineage")}])
        seen, errors = {}, []
        with sync_playwright() as play:
            browser = play.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 1700})
            page.on("pageerror", lambda exc: errors.append(str(exc)[:200]))
            page.add_init_script("sessionStorage.setItem('tgwitness-token', %s)" % json.dumps(token))
            page.goto("http://127.0.0.1:%d/#/analysis" % port)

            def opened(title, marker, name):
                try:
                    page.evaluate("document.getElementById('ask-report-content').replaceChildren()")
                    (page.locator('#ask-reports button:has(+ [data-integrity="failed"])') if title is None
                     else page.locator("#ask-reports button", has_text=title)).first.click(timeout=20000)
                    page.wait_for_selector('#ask-report-content [data-integrity="%s"]' % marker, timeout=20000)
                    seen[name] = {"text": page.inner_text("#ask-report-content"),
                                  "findings": page.locator('#ask-report-content [data-integrity="finding"]').all_inner_texts()}
                except Exception as exc:
                    seen[name] = {"error": type(exc).__name__ + ": " + str(exc)[:160], "text": "", "findings": []}
                if shots:
                    page.screenshot(path=str(Path(shots) / ("analysis-" + name + ".png")), full_page=True)
            try:
                page.wait_for_selector("#ask-reports button", timeout=60000)
                seen["list"] = page.locator('#ask-reports [data-integrity="failed"]').all_inner_texts()
            except Exception as exc:
                seen["list"] = [type(exc).__name__ + ": " + str(exc)[:160]]
            if shots:
                page.screenshot(path=str(Path(shots) / "analysis-list.png"), full_page=True)
            opened("Second version", "sealed", "second")
            opened("First report", "sealed", "first")
            opened("Earlier report", "unsealed", "earlier")
            opened(None, "failed", "tampered")
            browser.close()
        check("the report list marks a report that failed its integrity check with the reason",
              len(seen["list"]) == 1 and "Integrity check failed" in seen["list"][0]
              and "answer changed since the analysis was sealed" in seen["list"][0], seen["list"])
        second_view, first_view = seen["second"], seen["first"]
        check("an opened report shows its seals, revisions and re-analysis lineage, and each finding's quotation result "
              "apart from its unverified conclusion",
              "Model answer: sealed with the workspace key" in second_view["text"]
              and "re-analysis of report " + first["id"][:12] + ": repeats its saved context" in second_view["text"]
              and "Analyst revisions: 1 sealed, 0 written before revision seals" in first_view["text"]
              and len(second_view["findings"]) == 1 and len(first_view["findings"]) == 2
              and all("Quotations: each found in the saved record it cites" in item and "not verified" in item
                      for item in second_view["findings"] + first_view["findings"])
              and "Conclusion: Model inference, not verified" in first_view["findings"][0]
              and "Conclusion: Contradictory evidence, not verified" in first_view["findings"][1],
              {"second": second_view.get("error") or second_view["text"][:400], "first": first_view.get("error"),
               "findings": first_view["findings"]})
        check("a report saved before seals shows its answer as not signed",
              "Model answer: not signed, the report was saved before analysis seals" in seen["earlier"]["text"]
              and "Context manifest: signed" in seen["earlier"]["text"],
              seen["earlier"].get("error") or seen["earlier"]["text"][:300])
        check("opening a report that failed its integrity check shows the reason instead of a generic error",
              "This report failed its integrity check" in seen["tampered"]["text"]
              and "answer changed since the analysis was sealed" in seen["tampered"]["text"] and not errors,
              {"view": seen["tampered"].get("error") or seen["tampered"]["text"][:300], "errors": errors})
    finally:
        server.should_exit = True
        thread.join(30)
        ai.Provider.complete = original


def media_engines(root):
    from tgwitness import media_analysis

    root.mkdir()
    keys = ("TGWITNESS_MEDIA_IMAGE", "TGWITNESS_DOCKER_SOCKET", "TGWITNESS_WHISPER_MODEL_DIR", "PATH",
            "TGWITNESS_WHISPER_LOCAL")
    before = {key: os.environ.get(key) for key in keys}
    tools = root / "bin"
    tools.mkdir()
    docker = tools / "docker"
    socket = root / "docker.sock"

    def fake_docker(code, message=""):
        docker.write_text("#!/bin/sh\necho '" + message + "' >&2\nexit " + str(code) + "\n")
        docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
        getattr(media_analysis, "_PROBES", {}).clear()

    def status(probe=True):
        try:
            caps = media_analysis.capabilities(None, probe)
        except TypeError:
            caps = media_analysis.capabilities()
        return caps, caps.get("engine_status", {})

    try:
        os.environ["PATH"] = str(tools) + os.pathsep + before["PATH"]
        os.environ["TGWITNESS_WHISPER_LOCAL"] = "0"
        os.environ.pop("TGWITNESS_WHISPER_MODEL_DIR", None)
        os.environ.pop("TGWITNESS_MEDIA_IMAGE", None)
        fake_docker(0)
        caps, engines = status()
        check("without a configured worker image no engine is shown as available, with the reason",
              not caps["engines"]["ocr"] and not caps["engines"]["transcription"]
              and any("TGWITNESS_MEDIA_IMAGE" in reason for reason in engines.get("ocr", {}).get("reasons", []))
              and any("TGWITNESS_WHISPER_LOCAL" in reason for reason in engines.get("transcription", {}).get("reasons", [])),
              engines)

        os.environ["TGWITNESS_MEDIA_IMAGE"] = "tgwitness-media:local"
        os.environ["TGWITNESS_DOCKER_SOCKET"] = str(socket)
        caps, engines = status()
        check("OCR is unavailable while the Docker socket is missing, with the reason",
              not caps["engines"]["ocr"] and any("socket" in reason for reason in engines.get("ocr", {}).get("reasons", [])),
              engines.get("ocr"))

        socket.write_bytes(b"")
        fake_docker(1, "Error: No such image: tgwitness-media:local")
        caps, engines = status()
        check("OCR is unavailable while the worker image is not in local Docker, with the reason",
              not caps["engines"]["ocr"] and any("image" in reason for reason in engines.get("ocr", {}).get("reasons", [])),
              engines.get("ocr"))

        fake_docker(0)
        caps, engines = status()
        check("with the image present OCR is available, and container transcription still needs a model folder",
              caps["engines"]["ocr"] and engines.get("ocr", {}).get("backend") == "local-container"
              and not caps["engines"]["transcription"]
              and any("TGWITNESS_WHISPER_MODEL_DIR" in reason for reason in engines.get("transcription", {}).get("reasons", [])),
              engines)

        model = root / "model"
        model.mkdir()
        (model / "model.bin").write_bytes(b"model")
        os.environ["TGWITNESS_WHISPER_MODEL_DIR"] = str(model)
        caps, engines = status()
        check("transcription becomes available once the container worker has a model folder",
              caps["engines"]["transcription"] and engines.get("transcription", {}).get("backend") == "local-container",
              engines.get("transcription"))
    finally:
        for key, value in before.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        getattr(media_analysis, "_PROBES", {}).clear()


HARNESS = """<!doctype html><html><head><meta charset="utf-8"></head><body><main id="host"></main>
<script type="module">
const page=new DOMParser().parseFromString(await (await fetch('/index.html')).text(),'text/html');
for(const link of page.querySelectorAll('link[rel=stylesheet]')){const copy=document.createElement('link');copy.rel='stylesheet';
  copy.href=link.getAttribute('href');document.head.append(copy);}
const view=page.getElementById('view-evidence');view.hidden=false;document.getElementById('host').append(document.adoptNode(view));
const {createExports}=await import('/views/exports.js');
window.session='1:A';window.calls=[];
const json=(path,body,options)=>new Promise((resolve,reject)=>window.calls.push({path,session:window.session,resolve,reject,done:false}));
const tr=(text,values={})=>String(text).replace(/\\{(\\w+)\\}/g,(all,key)=>key in values?values[key]:all);
window.view=createExports({root:document.getElementById('view-evidence'),tr,trn:(one,many,n)=>tr(n===1?one:many,{n}),json,
  getSession:()=>window.session,fmtTime:value=>String(value),toast:()=>{},downloadAgain:()=>{},onTab:()=>{}});
window.answer=(prefix,session,data,newest=false)=>{const open=window.calls.filter(call=>!call.done&&call.session===session
  &&call.path.startsWith(prefix));for(const call of newest?open.slice(-1):open){call.done=true;call.resolve(structuredClone(data));}
  return open.length;};
window.paths=()=>window.calls.map(call=>call.session+' '+call.path);
window.text=id=>document.getElementById(id)?.textContent||'';
window.options=id=>[...document.getElementById(id).options].map(option=>option.textContent);
window.ready=true;
</script></body></html>"""


def exports_view_isolation(root):
    from playwright.sync_api import sync_playwright
    root.mkdir()
    static = ROOT / "tgwitness" / "static"
    kinds = {".js": "text/javascript", ".css": "text/css", ".html": "text/html", ".svg": "image/svg+xml"}

    def serve(route):
        path = route.request.url.split("panel.test", 1)[1].split("?", 1)[0]
        if path == "/harness.html":
            return route.fulfill(status=200, body=HARNESS, content_type="text/html")
        target = (static / path.lstrip("/")).resolve()
        if static.resolve() not in target.parents or not target.is_file():
            return route.fulfill(status=404, body="")
        return route.fulfill(status=200, body=target.read_bytes(), content_type=kinds.get(target.suffix, "application/octet-stream"))

    a1, a2, b1 = "a" * 64, "c" * 64, "b" * 64
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1200, "height": 900})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("http://panel.test/**", serve)
        page.goto("http://panel.test/harness.html")
        page.wait_for_function("window.ready===true", timeout=20000)
        settle = lambda: page.wait_for_timeout(150)

        page.evaluate("window.view.enter({});0")
        page.evaluate("window.session='2:B';window.view.resetSession();window.view.enter({});0")
        page.evaluate("""([b])=>{answer('exports/catalog','2:B',{exports:[{id:'b'.repeat(32),created_at:'2026-11-02T10:00:00+00:00',format:'zip',
          artifact_sha256:b,manifest_sha256:b,records:3,storage:'saved on this server',composition:true}],note:'',total:1,next:null,formats:['zip']});
          answer('chats','2:B',{chats:[{chat_id:2,title:'Chat of workspace B'}]});answer('board','2:B',{collections:[]});
          answer('exports/history','2:B',{exports:[]});}""", [b1])
        settle()
        page.evaluate("""([a])=>{answer('exports/catalog','1:A',{exports:[{id:'a'.repeat(32),created_at:'2026-11-01T10:00:00+00:00',format:'zip',
          artifact_sha256:a,manifest_sha256:a,records:5,storage:'saved on this server',composition:true}],note:'',total:1,next:null,formats:['zip']});
          answer('chats','1:A',{chats:[{chat_id:1,title:'Chat of workspace A'}]});answer('board','1:A',{collections:[{id:'case-a',title:'Case of workspace A'}]});
          answer('exports/history','1:A',{exports:[]});}""", [a1])
        settle()
        listed = page.evaluate("text('exports-catalog-list')")
        chats = page.evaluate("options('timeline-chats')")
        cases = page.evaluate("options('timeline-case')")
        check("late catalog and timeline answers for workspace A are not shown after switching to workspace B",
              b1 in listed and a1 not in listed and chats == ["Chat of workspace B"] and "Case of workspace A" not in cases,
              {"catalog_has_a": a1 in listed, "catalog_has_b": b1 in listed, "chats": chats, "cases": cases})

        page.evaluate("window.session='3:A';window.view.resetSession();window.view.enter({});0")
        page.evaluate("""([a1,a2])=>{answer('exports/catalog','3:A',{exports:[
          {id:'1'.repeat(32),created_at:'2026-11-03T10:00:00+00:00',format:'zip',artifact_sha256:a2,manifest_sha256:a2,records:7,storage:'x',composition:true},
          {id:'2'.repeat(32),created_at:'2026-11-01T10:00:00+00:00',format:'zip',artifact_sha256:a1,manifest_sha256:a1,records:5,storage:'x',composition:true}],
          note:'',total:2,next:null,formats:['zip']});
          answer('chats','3:A',{chats:[{chat_id:1,title:'Chat of workspace A'}]});answer('board','3:A',{collections:[{id:'case-a',title:'Case of workspace A'}]});
          answer('exports/history','3:A',{exports:[]});}""", [a1, a2])
        settle()

        def start_compare():
            return page.evaluate("""()=>{const rows=[...document.querySelectorAll('#exports-catalog-list .export-receipt')];
              const pick=rows[0]?.querySelector('select');
              if(pick){pick.value=pick.options[1].value;pick.dispatchEvent(new Event('change'));return 'select';}
              const first=[...rows[0].querySelectorAll('button')].find(b=>b.textContent==='Choose for comparison');first?.click();
              const second=[...document.querySelectorAll('#exports-catalog-list .export-receipt')][1];
              const button=[...second.querySelectorAll('button')].find(b=>b.textContent==='Compare with the chosen package');button?.click();
              return button?'buttons':'none';}""")
        comparison = {"counts": {"same": 5, "missing": 0, "added": 2, "different": 0}, "manifest_match": "different",
                      "same_manifest": False, "note": "",
                      "samples": {"added": [{"seq": 6, "kind": "message.new", "chat_id": 1, "message_id": 6}], "missing": [], "different": []}}
        mode = start_compare()
        settle()
        page.evaluate("([c])=>answer('exports/catalog/','3:A',c)", [comparison])
        settle()
        shown = page.evaluate("text('exports-catalog-compare')")
        page.evaluate("window.session='4:B';window.view.resetSession()")
        settle()
        cleared = {"catalog": page.evaluate("text('exports-catalog-list')"), "compare": page.evaluate("text('exports-catalog-compare')"),
                   "status": page.evaluate("text('exports-catalog-status')"), "chats": page.evaluate("options('timeline-chats')"),
                   "cases": page.evaluate("options('timeline-case')")}
        check("resetSession clears the catalog, the comparison and the timeline choices of the previous workspace",
              "Comparison of two packages" in shown and not cleared["catalog"] and not cleared["compare"]
              and not cleared["status"] and not cleared["chats"] and cleared["cases"] == ["No case"],
              {"mode": mode, "compared": "Comparison of two packages" in shown, **cleared})

        page.evaluate("window.session='5:A';window.view.resetSession();window.view.enter({});0")
        page.evaluate("""([a1,a2])=>{answer('exports/catalog','5:A',{exports:[
          {id:'1'.repeat(32),created_at:'2026-11-03T10:00:00+00:00',format:'zip',artifact_sha256:a2,manifest_sha256:a2,records:7,storage:'x',composition:true},
          {id:'2'.repeat(32),created_at:'2026-11-01T10:00:00+00:00',format:'zip',artifact_sha256:a1,manifest_sha256:a1,records:5,storage:'x',composition:true}],
          note:'',total:2,next:null,formats:['zip']});answer('chats','5:A',{chats:[]});answer('board','5:A',{collections:[]});
          answer('exports/history','5:A',{exports:[]});}""", [a1, a2])
        settle()
        start_compare()
        settle()
        page.evaluate("window.session='6:B';window.view.resetSession();window.view.enter({});0")
        page.evaluate("""()=>{answer('exports/catalog','6:B',{exports:[],note:'',total:0,next:null,formats:[]});
          answer('chats','6:B',{chats:[]});answer('board','6:B',{collections:[]});answer('exports/history','6:B',{exports:[]});}""")
        settle()
        page.evaluate("([c])=>answer('exports/catalog/','5:A',c)", [comparison])
        settle()
        late = page.evaluate("text('exports-catalog-compare')")
        check("a comparison answered after the switch to another workspace is discarded", "Comparison" not in late, late[:120])

        page.evaluate("""()=>{const button=document.getElementById('exports-history-refresh');button.click();
          button.disabled=false;button.click();}""")
        settle()
        pending = page.evaluate("calls.filter(c=>!c.done&&c.session==='6:B'&&c.path.startsWith('exports/catalog')).length")
        page.evaluate("""([b1])=>{answer('exports/catalog','6:B',{exports:[{id:'b'.repeat(32),created_at:'2026-11-05T10:00:00+00:00',format:'zip',
          artifact_sha256:b1,manifest_sha256:b1,records:9,storage:'x',composition:true}],note:'',total:1,next:null,formats:['zip']},true);}""", [b1])
        settle()
        page.evaluate("""()=>answer('exports/catalog','6:B',{exports:[{id:'e'.repeat(32),created_at:'2026-10-05T10:00:00+00:00',format:'zip',
          artifact_sha256:'e'.repeat(64),manifest_sha256:'e'.repeat(64),records:1,storage:'x',composition:true}],note:'',total:1,next:null,formats:['zip']})""")
        settle()
        order = page.evaluate("text('exports-catalog-list')")
        check("an older catalog answer of the same workspace does not replace a newer one",
              pending == 2 and b1 in order and "e" * 64 not in order,
              {"pending": pending, "newest": b1 in order, "older_shown": "e" * 64 in order})

        page.evaluate("window.session='7:A';window.view.resetSession();window.view.enter({});0")
        page.evaluate("""()=>{const rows=[];for(let i=0;i<50;i++){const h=(i.toString(16).padStart(2,'0')).repeat(32);
          rows.push({id:h.slice(0,32),created_at:'2026-11-'+String(28-(i%28)).padStart(2,'0')+'T10:00:00+00:00',format:i%3?'zip':'asice',
          artifact_sha256:h,manifest_sha256:i===4?null:h,records:100+i,storage:'saved on this server',composition:true,
          about:{case:{title:'Case \\u05e9\\u05dc\\u05d5\\u05dd \\ud83d\\udd12 with a rather long title that should wrap inside the row'}}});}
          answer('exports/catalog','7:A',{exports:rows,note:'A new package of the same scope is a new file.',total:260,next:2000,formats:['asice','zip']});
          answer('chats','7:A',{chats:[]});answer('board','7:A',{collections:[]});answer('exports/history','7:A',{exports:[]});}""")
        settle()
        page.evaluate("document.getElementById('exports-catalog').open=true")
        pager_text = page.evaluate("document.querySelector('.exports-catalog-pager')?.textContent||''")
        page.locator(".exports-catalog-tools").screenshot(path=str(root / "catalog-tools.png"))
        page.evaluate("document.querySelector('.exports-catalog-pager').scrollIntoView({block:'center'})")
        page.screenshot(path=str(root / "catalog-pager.png"))
        page.evaluate("[...document.querySelectorAll('.exports-catalog-pager button')].find(b=>b.textContent==='Older packages')?.click()")
        settle()
        older_path = page.evaluate("paths().filter(p=>p.startsWith('7:A exports/catalog')).pop()")
        page.evaluate("""()=>answer('exports/catalog','7:A',{exports:[{id:'f'.repeat(32),created_at:'2025-01-01T10:00:00+00:00',format:'zip',
          artifact_sha256:'f'.repeat(64),manifest_sha256:null,records:3,storage:'x',composition:true}],note:'',total:260,next:null,formats:['zip']})""")
        settle()
        page.evaluate("""()=>{document.getElementById('exports-catalog-sha256').value='ABCDEF0123';
          document.querySelector('.exports-catalog-tools').requestSubmit();}""")
        settle()
        search_path = page.evaluate("paths().filter(p=>p.startsWith('7:A exports/catalog')).pop()")
        check("the catalog view pages with the server cursor and searches by SHA-256",
              "51–100 of 260" not in pager_text and "1–50 of 260" in pager_text and older_path.endswith("exports/catalog?before=2000")
              and search_path.endswith("exports/catalog?sha256=ABCDEF0123"),
              {"pager": pager_text, "older": older_path, "search": search_path})
        page.evaluate("""()=>answer('exports/catalog','7:A',{exports:[{id:'9'.repeat(32),created_at:'2024-02-01T10:00:00+00:00',format:'zip',
          artifact_sha256:'abcdef0123'+'9'.repeat(54),manifest_sha256:null,records:3,storage:'saved copy removed; keep the downloaded file',
          composition:true,matched:['package']},{id:'8'.repeat(32),created_at:'2026-11-29T10:00:00+00:00',format:'asice',
          artifact_sha256:'8'.repeat(64),manifest_sha256:'abcdef0123'+'8'.repeat(54),records:4000000,storage:'saved on this server',
          composition:true,matched:['manifest'],about:{case:{title:'\\u0642\\u0636\\u064a\\u0629 \\u0645\\u0647\\u0645\\u0629 \\u2014 RTL case'}}}],
          note:'A new package of the same scope is a new file.',total:2,next:null,formats:['asice','zip']})""")
        settle()
        page.evaluate("""()=>{const rows=[...document.querySelectorAll('#exports-catalog-list .export-receipt')];
          [...rows[0].querySelectorAll('button')].find(b=>b.textContent==='Choose for comparison').click();
          for(const d of document.querySelectorAll('#exports-catalog-list details'))d.open=true;}""")
        settle()
        page.evaluate("""()=>{const rows=[...document.querySelectorAll('#exports-catalog-list .export-receipt')];
          [...rows[1].querySelectorAll('button')].find(b=>b.textContent==='Compare with the chosen package').click();}""")
        settle()
        compare_path = page.evaluate("paths().filter(p=>p.includes('/compare/')).pop()")
        page.evaluate("""()=>answer('exports/catalog/','7:A',{counts:{same:3,missing:0,added:3999997,different:0},manifest_match:'missing',
          same_manifest:null,note:'A new package of the same scope is a new file.',samples:{added:[{seq:4,kind:'message.new',chat_id:1,message_id:4}],missing:[],different:[]}})""")
        settle()
        missing_text = page.evaluate("text('exports-catalog-compare')")
        check("an old archive found by SHA-256 compares with a newer one, earlier first, and a missing manifest digest is not shown as a match",
              compare_path.endswith("9" * 32 + "/compare/" + "8" * 32) and "is not known" in missing_text
              and "Same manifest" not in missing_text, {"path": compare_path, "text": missing_text[:200]})
        page.locator("#exports-catalog").screenshot(path=str(root / "catalog-wide.png"))
        page.set_viewport_size({"width": 390, "height": 900})
        settle()
        page.locator("#exports-catalog").screenshot(path=str(root / "catalog-narrow.png"))
        check("the exports view raises no script errors", not errors, errors[:3])
        browser.close()


BOARD_FETCH_SPY = r"""
(() => {
  const original = window.fetch;
  window.__boardUrls = []; window.__boardAborted = 0; window.__boardDelay = 0;
  window.fetch = function(input, init) {
    const url = String(input && input.url || input);
    if (/\/api\/board(\?|\/selection)/.test(url)) window.__boardUrls.push(url);
    const pending = original.apply(this, arguments);
    if (!window.__boardDelay || !/^\/api\/board\?/.test(url)) return pending;
    const signal = init && init.signal;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => pending.then(resolve, reject), window.__boardDelay);
      if (signal) signal.addEventListener('abort', () => { clearTimeout(timer); window.__boardAborted += 1;
        reject(new DOMException('Aborted', 'AbortError')); });
    });
  };
})();
"""


def board_panel_ui(root, shots, port=18977):
    import requests
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness import board as board_module
    from tgwitness.access import Principal
    from tgwitness.app import create_app
    root.mkdir()
    shots.mkdir(parents=True, exist_ok=True)
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    base = "http://127.0.0.1:%d" % port
    store, token = app.state.store, app.state.access.vault.token
    headers = {"Authorization": "Bearer " + token}
    owner = Principal(True, "Main administrator")
    store.set_target(CHAT, "Board panel chat", "supergroup", True)
    service = board_module.Board(store, "default")
    events = [store.append("message.new", {"text": "panel message %d" % number, "source": "live_update"}, CHAT, number)
              for number in range(1, 31)]
    alpha = [service.append("bookmark", {"target": {"event_hash": events[index]["hash"]}, "title": "alpha %d" % index,
                                         "labels": ["lead"] if index < 6 else []}, owner)["payload"]["id"] for index in range(10)]
    service.append("comment", {"parent_id": alpha[0], "text": "Checked against the saved version."}, owner)
    service.append("slice", {"title": "alpha slice", "labels": ["lead"], "query": {"chat_ids": [CHAT]}}, owner)
    results = {}

    def opened(browser, width=1280, zone=None):
        context = browser.new_context(viewport={"width": width, "height": 900}, timezone_id=zone or "UTC")
        page = context.new_page()
        page.add_init_script("sessionStorage.setItem('tgwitness-token', %s);" % json.dumps(token) + BOARD_FETCH_SPY)
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(base + "/board?ws=default")
        try:
            page.wait_for_selector("#view-board .board-card", timeout=30000)
        except Exception:
            page.evaluate("navigate('board')")
            page.wait_for_selector("#view-board .board-card", timeout=30000)
        page.wait_for_timeout(800)
        return context, page, errors

    def board_values(page):
        return page.evaluate("""() => { const v = document.getElementById('view-board');
          if (!v || !v.querySelector('input[type=search]')) return {search: null, label: null, status: null, picked: null, count: null, titles: [], checked: 0};
          const field = name => [...v.querySelectorAll('.board-field')].find(l => l.firstChild && l.firstChild.textContent.trim() === name);
          const input = name => field(name)?.querySelector('input,select');
          return {search: v.querySelector('input[type=search]').value, label: input('Label')?.value, status: input('Status')?.value,
            picked: v.querySelector('.board-picked').textContent, count: v.querySelector('.board-more-filters summary b').textContent,
            titles: [...v.querySelectorAll('.board-feed .board-card h3')].map(x => x.textContent),
            checked: [...v.querySelectorAll('.board-pick input:checked')].length}; }""")

    def label_of(page, name):
        return page.locator("#view-board .board-field", has_text=name).first.locator("input,select").first

    def handed_refs(page, wanted=None, seconds=60):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            value = page.evaluate("() => { const field = document.getElementById('report-selection-messages'); "
                                  "return field ? JSON.parse(field.value || '[]') : []; }")
            if value and (wanted is None or len(value) == wanted):
                return value
            page.wait_for_timeout(250)
        raise TimeoutError("Report Studio did not show the selected messages")

    def counts_shown(page):
        return page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('.board-selection-counts > div')]
          .map(row => [row.querySelector('dt').textContent, row.querySelector('dd').textContent]))""")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context, page, errors = opened(browser)
        page.locator("#view-board .board-more-filters summary").click()
        label_of(page, "Label").fill("lead")
        page.wait_for_timeout(1500)
        page.get_by_role("button", name="Build report from these cards").click()
        dialog = page.locator("dialog.board-selection-dialog")
        shown = {}
        try:
            dialog.wait_for(timeout=15000)
            shown = counts_shown(page)
        except Exception:
            pass
        page.wait_for_timeout(500)
        if dialog.count():
            dialog.screenshot(path=str(shots / "selection-desktop.png"))
        changes = [requests.post(base + "/api/board/bookmark", headers=headers, timeout=60,
                                 json={"target": {"event_hash": events[25]["hash"]}, "title": "late lead", "labels": ["lead"]}).status_code]
        card = requests.get(base + "/api/board/card/" + alpha[1], headers=headers, timeout=60).json()["card"]
        changes.append(requests.post(base + "/api/board/bookmark", headers=headers, timeout=60, json={
            "id": alpha[1], "supersedes": card["annotation_hash"], "title": "alpha 1 revised",
            "target": {"event_hash": card["target"]["event_hash"]}, "labels": ["lead"]}).status_code)
        page.evaluate("""() => { const input = [...document.querySelectorAll('#view-board .board-field')]
          .find(l => l.firstChild.textContent.trim() === 'Label')?.querySelector('input');
          if (!input) return; input.value = 'nothing'; input.dispatchEvent(new Event('input', {bubbles: true})); }""")
        page.wait_for_timeout(600)
        handed = []
        if dialog.count():
            dialog.get_by_role("button", name="Build report", exact=True).click()
            try:
                handed = handed_refs(page)
            except Exception:
                handed = []
        wanted = sorted((CHAT, index + 1) for index in range(6))
        check("the report selection dialog shows the server counts, and Report Studio receives exactly the cards fixed "
              "at selection although filters and cards changed meanwhile",
              shown == {"Cards": "6", "Messages": "6", "Comments": "1", "Excluded": "1"}
              and sorted((item["chat"], item["message"]) for item in handed) == wanted
              and changes == [200, 200],
              {"shown": shown, "handed": handed[:8], "changes": changes})
        results["selection_errors"] = list(errors)
        context.close()

        context, page, errors = opened(browser)
        page.locator("#view-board .board-pick input").nth(0).check()
        page.locator("#view-board .board-pick input").nth(1).check()
        page.route("**/api/board/selection/*", lambda route: route.abort())
        page.get_by_role("button", name="Build report from these cards").click()
        lost_page = page.locator("dialog.board-selection-dialog")
        error_text = ""
        try:
            lost_page.wait_for(timeout=15000)
            lost_page.get_by_role("button", name="Build report", exact=True).click()
            page.wait_for_selector("dialog.board-selection-dialog .form-error", timeout=15000)
            error_text = lost_page.locator(".form-error").last.inner_text()
            lost_page.get_by_role("button", name="Cancel").click()
        except Exception:
            pass
        page.unroute("**/api/board/selection/*")
        kept_after_page = board_values(page)["picked"]
        page.route("**/api/report-options*", lambda route: route.abort())
        try:
            page.get_by_role("button", name="Build report from these cards").click()
            page.locator("dialog.board-selection-dialog").get_by_role("button", name="Build report", exact=True).click(timeout=15000)
        except Exception:
            pass
        page.wait_for_timeout(4000)
        page.unroute("**/api/report-options*")
        page.evaluate("navigate('board')")
        page.wait_for_selector("#view-board .board-card", timeout=30000)
        page.wait_for_timeout(1000)
        kept = board_values(page)
        handed = []
        try:
            page.get_by_role("button", name="Build report from these cards").click()
            page.locator("dialog.board-selection-dialog").get_by_role("button", name="Build report", exact=True).click(timeout=15000)
            handed = handed_refs(page, 2)
            page.evaluate("navigate('board')")
            page.wait_for_selector("#view-board .board-card", timeout=30000)
            page.wait_for_timeout(800)
        except Exception:
            pass
        cleared = board_values(page)
        check("a connection loss while the selection is read or handed to Report Studio keeps the selected cards; "
              "they are cleared only after Report Studio received them",
              bool(error_text) and kept_after_page == "2 selected" and kept["picked"] == "2 selected" and kept["checked"] == 2
              and len(handed) == 2 and cleared["picked"] == "",
              {"error": error_text, "after_page": kept_after_page, "kept": kept["picked"], "handed": handed,
               "cleared": cleared["picked"]})
        results["loss_errors"] = list(errors)
        context.close()

        context, page, errors = opened(browser, width=390)
        reached, steps = False, 0
        while steps < 250 and not reached:
            page.keyboard.press("Tab")
            steps += 1
            reached = page.evaluate("document.activeElement && document.activeElement.matches('#view-board .board-pick input')")
        page.keyboard.press("Space")
        found, back_steps = False, 0
        while back_steps < 250 and not found:
            page.keyboard.press("Shift+Tab")
            back_steps += 1
            found = page.evaluate("document.activeElement && document.activeElement.textContent === 'Build report from these cards'")
        page.keyboard.press("Enter")
        focus_inside, overflow, inside, handed = False, None, None, []
        try:
            page.wait_for_selector("dialog.board-selection-dialog", timeout=15000)
            page.wait_for_timeout(500)
            focus_inside = page.evaluate("!!document.activeElement.closest('dialog.board-selection-dialog') && "
                                         "document.activeElement.textContent === 'Build report'")
            box = page.locator("dialog.board-selection-dialog").bounding_box()
            inside = box is not None and box["x"] >= 0 and box["x"] + box["width"] <= 390
            overflow = page.evaluate("document.querySelector('dialog.board-selection-dialog').scrollWidth - "
                                     "document.querySelector('dialog.board-selection-dialog').clientWidth")
            page.locator("dialog.board-selection-dialog").screenshot(path=str(shots / "selection-390.png"))
            page.keyboard.press("Enter")
            handed = handed_refs(page, 1)
        except Exception:
            pass
        page.evaluate("navigate('board')")
        page.wait_for_timeout(1500)
        page.locator("#view-board .board-more-filters summary").click()
        page.wait_for_timeout(300)
        page.screenshot(path=str(shots / "board-390.png"), full_page=False)
        width = page.evaluate("document.documentElement.scrollWidth")
        check("on a 390-pixel screen the selection controls work with the keyboard alone and fit the screen",
              reached and found and focus_inside and inside and overflow == 0 and len(handed) == 1 and width <= 390,
              {"reached": reached, "found": found, "focus": focus_inside, "inside": inside, "overflow": overflow,
               "handed": handed, "width": width})
        results["mobile_errors"] = list(errors)
        context.close()

        context, page, errors = opened(browser, zone="Asia/Tokyo")
        page.evaluate("""() => { const select = document.getElementById('time-zone'); select.value = 'local';
          select.dispatchEvent(new Event('change', {bubbles: true})); }""")
        page.wait_for_timeout(800)
        page.locator("#view-board .board-more-filters summary").click()
        texts = page.evaluate("""() => ({labels: [...document.querySelectorAll('#view-board .board-field')].map(l => l.firstChild.textContent),
          note: document.getElementById('board-time-zone')?.textContent || '',
          day: document.querySelector('#view-board .board-day')?.textContent || '',
          time: document.querySelector('#view-board .board-card-head small')?.textContent || ''})""")
        start = len(page.evaluate("window.__boardUrls"))
        since = page.locator("#view-board input[type=datetime-local]").first
        since.fill("2026-11-30T09:00")
        since.dispatch_event("change")
        page.wait_for_timeout(1500)
        sent = [url for url in page.evaluate("window.__boardUrls")[start:] if "from=" in url]
        page.screenshot(path=str(shots / "board-tokyo.png"))
        zone_switched = page.evaluate("""() => { const select = document.getElementById('time-zone'); if (!select) return false;
          select.value = 'UTC'; select.dispatchEvent(new Event('change', {bubbles: true})); return true; }""")
        page.wait_for_timeout(800)
        after = page.evaluate("""() => ({since: document.querySelector('#view-board input[type=datetime-local]').value,
          note: document.getElementById('board-time-zone')?.textContent || '',
          day: document.querySelector('#view-board .board-day')?.textContent || ''})""")
        check("Case Board time filters use the panel's selected time zone, name it and say which time they filter",
              "Card saved from" in texts["labels"] and not any("(UTC)" in label for label in texts["labels"])
              and "Asia/Tokyo" in texts["note"] and "signed" in texts["note"] and texts["day"].endswith("Asia/Tokyo")
              and "GMT+9" in texts["time"] and sent and "from=2026-11-30T00%3A00%3A00.000Z" in sent[-1]
              and zone_switched and after["since"] == "2026-11-30T00:00" and "UTC" in after["note"] and after["day"].endswith("UTC"),
              {"labels": texts["labels"][:12], "note": texts["note"], "day": texts["day"], "time": texts["time"],
               "sent": sent[-1:] if sent else [], "after": after})
        results["zone_errors"] = list(errors)
        context.close()

        created = requests.post(base + "/api/profiles", headers=headers, json={"label": "Second workspace"}, timeout=120)
        second = created.json().get("id") if created.status_code == 200 else None
        if second:
            child = app.state.profiles.entries[second]["app"].state.store
            child.set_target(CHAT - 5, "Second chat", "supergroup", True)
            theirs = board_module.Board(child, second)
            for number in range(1, 4):
                event = child.append("message.new", {"text": "beta %d" % number, "source": "live_update"}, CHAT - 5, number)
                theirs.append("bookmark", {"target": {"event_hash": event["hash"]}, "title": "beta %d" % number}, owner)
        context, page, errors = opened(browser)
        page.locator("#view-board input[type=search]").fill("alpha")
        page.wait_for_timeout(1200)
        page.locator("#view-board .board-more-filters summary").click()
        page.locator("#view-board .board-pick input").first.check()
        before = board_values(page)
        page.evaluate("window.__boardDelay = 4000")
        label_of(page, "Status").select_option("open")
        page.wait_for_timeout(200)
        label_of(page, "Label").fill("lead")
        sent_before = page.evaluate("window.__boardUrls.length")
        switched = page.evaluate("(id) => switchProfile(id).then(() => true, e => String(e))", second) if second else False
        page.wait_for_timeout(5000)
        away = board_values(page)
        late = [url for url in page.evaluate("window.__boardUrls")[sent_before:] if "label=lead" in url or "q=alpha" in url
                or "state=open" in url]
        aborted = page.evaluate("window.__boardAborted")
        page.evaluate("window.__boardDelay = 0")
        check("a workspace switch aborts the board request in flight, drops the pending debounced search and clears "
              "filters, filter count and selected cards; the other workspace shows only its own cards",
              switched is True and aborted >= 1 and not late and away["search"] == "" and away["label"] == ""
              and away["status"] == "" and away["picked"] == "" and away["count"] == "" and away["checked"] == 0
              and away["titles"] and all(title.startswith("beta") for title in away["titles"]),
              {"switched": switched, "aborted": aborted, "late": late, "away": away})
        back = page.evaluate("() => switchProfile('default').then(() => true, e => String(e))")
        page.wait_for_timeout(2500)
        home = board_values(page)
        check("returning to the workspace restores its own search, filters and selected cards",
              back is True and home["search"] == "alpha" and home["label"] == "lead" and home["status"] == "open"
              and home["picked"] == before["picked"] != "" and home["checked"] == 1,
              {"before": before, "home": home})
        results["switch_errors"] = list(errors)
        context.close()

        context, page, errors = opened(browser)
        page.locator("#view-board .board-more-filters summary").click()
        page.wait_for_timeout(300)
        page.screenshot(path=str(shots / "board-desktop.png"))
        context.close()
        browser.close()
    server.should_exit = True
    time.sleep(2)
    print("page errors", results)


def main():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        print("-- analysis_panel_view", flush=True)
        analysis_panel_view(Path(folder) / "analysis_panel_view", os.environ.get("TGWITNESS_SHOTS"))
        print("-- exports_view_isolation", flush=True)
        exports_view_isolation(Path(folder) / "exports_view_isolation")
        if sys.platform.startswith("linux"):
            print("-- media_engines", flush=True)
            media_engines(Path(folder) / "media_engines")
        if os.environ.get("TIME_LEGACY"):
            print("-- base_written_artifacts", flush=True)
            base_written_artifacts(os.environ["TIME_LEGACY"])
        print("-- board_panel_ui", flush=True)
        board_panel_ui(Path(folder) / "board_panel_ui", Path(os.environ.get("TGWITNESS_SHOTS") or Path(folder) / "shots"))
    print("FAILED %d" % len(fi.failures) if fi.failures else "ALL PASSED")
    return 1 if fi.failures else 0


if __name__ == "__main__":
    sys.exit(main())
