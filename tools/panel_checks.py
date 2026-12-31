import base64
import copy
import hashlib
import json
import os
import re
import shutil
import socket
import stat
import sys
import tempfile
import threading
import time
import types as types_module
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fault_injection as fi  # noqa: E402
from fault_injection import CHAT, bulk_collectors, Panel, ROOT, analysis_answers, analysis_first_report, analysis_panel, check, module_timeline, standalone_timeline  # noqa: E402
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
        second = http.post("/api/analysis/reports/%s/reanalyze" % first["id"], json=fi.reanalysis_body(http, {})).json()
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
const view=(page.getElementById('view-evidence')||page.getElementById('workspace-template').content.getElementById('view-evidence'));view.hidden=false;document.getElementById('host').append(document.adoptNode(view));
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


SIX_CHATS = [{"chat_id": -1009000000000 - number, "title": "Chat %d" % number, "kind": "supergroup", "archived": False}
             for number in range(1, 7)]


def settings_chats_summary(root, port=18979):
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness.app import create_app
    root.mkdir()
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    store = app.state.store
    store.set_setting("first_run", {"completed": True, "skipped": False})
    scope_before = store.get_setting("scope", None)
    base, token = "http://127.0.0.1:%d" % port, app.state.access.vault.token
    scenario = {"account": 7001, "mode": "account", "targets": [], "dialogs": "ok"}
    held, saved, errors = [], [], []

    def patched(status):
        collector = status.setdefault("collector", {})
        collector.update(has_session=True, authorization_required=False, running=False, connected=False,
                         account={"id": scenario["account"], "first_name": "Test %d" % scenario["account"]})
        status["scope"] = {**(status.get("scope") or {}), "mode": scenario["mode"]}
        collector["scope"] = status["scope"]
        status["targets"] = [{"chat_id": chat["chat_id"], "title": chat["title"], "kind": chat["kind"], "enabled": True,
                              "origin": "manual", "priority": 0} for chat in scenario["targets"]]

    def on_status(route):
        response = route.fetch()
        body = response.json()
        if isinstance(body.get("status"), dict):
            patched(body["status"])
        elif "collector" in body:
            patched(body)
        route.fulfill(response=response, json=body)

    def on_dialogs(route):
        if scenario["dialogs"] == "hold":
            held.append(route)
        elif scenario["dialogs"] == "fail":
            route.fulfill(status=502, json={"detail": "Telegram did not return the chat list."})
        else:
            route.fulfill(json={"dialogs": SIX_CHATS, "folders": [], "limit": 500, "may_be_truncated": False})

    def summary(page):
        return page.evaluate("() => document.querySelector('.hub-summary[data-section=\"chats\"] .hub-summary-value')"
                             "?.textContent || null")

    def settled(page, wanted, seconds=20):
        deadline, text = time.monotonic() + seconds, None
        while time.monotonic() < deadline:
            text = summary(page)
            if text == wanted:
                return text
            page.wait_for_timeout(200)
        return text

    def open_chats(page):
        page.locator('.hub-summary[data-section="chats"]').click()

    def close_chats(page):
        page.locator(".hub-sheet .hub-close").click()
        page.wait_for_timeout(500)

    seen, scope_after = {}, "not read"
    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.on("pageerror", lambda exc: errors.append(str(exc)[:200]))
            page.on("request", lambda request: saved.append(request.url) if request.url.endswith("/settings/scope") else None)
            page.route("**/api/status", on_status)
            page.route("**/api/bootstrap*", on_status)
            page.route("**/api/dialogs", on_dialogs)
            page.add_init_script("sessionStorage.setItem('tgwitness-token', %s)" % json.dumps(token))
            page.goto(base + "/settings?ws=default")
            page.wait_for_selector('.hub-summary[data-section="chats"]', timeout=30000)
            seen["all, nothing loaded"] = settled(page, "All available chats")
            scenario["dialogs"] = "hold"
            open_chats(page)
            for _ in range(100):
                if held:
                    break
                page.wait_for_timeout(100)
            seen["loading"] = settled(page, "All available chats · Loading the chat list…")
            scenario["dialogs"] = "ok"
            if held:
                held.pop().fulfill(json={"dialogs": SIX_CHATS, "folders": [], "limit": 500, "may_be_truncated": False})
            page.wait_for_selector(".hub-sheet >> text=6 chats loaded", timeout=20000)
            close_chats(page)
            seen["all, six loaded"] = settled(page, "All available chats · Now: 6 · Paused")
            page.evaluate("navigate('chats')")
            page.wait_for_timeout(1000)
            page.evaluate("navigate('settings')")
            page.wait_for_selector('.hub-summary[data-section="chats"]', timeout=20000)
            seen["back from another view"] = settled(page, "All available chats · Now: 6 · Paused")
            scenario["account"] = 7002
            page.evaluate("refreshStatus()")
            seen["other account"] = settled(page, "All available chats")
            scenario["dialogs"] = "fail"
            open_chats(page)
            page.wait_for_selector(".hub-sheet >> text=Telegram did not return the chat list.", timeout=20000)
            close_chats(page)
            seen["list failed"] = settled(page, "All available chats · The chat list could not be loaded")
            scenario.update(mode="selected", targets=SIX_CHATS[:3], dialogs="ok")
            page.evaluate("refreshStatus()")
            seen["chosen, list unknown"] = settled(page, "Chosen chats · Chosen: 3 · Paused")
            open_chats(page)
            page.wait_for_selector(".hub-sheet >> text=6 chats loaded", timeout=20000)
            close_chats(page)
            seen["chosen, six loaded"] = settled(page, "Chosen chats · Chosen: 3 of 6 · Paused")
            scenario.update(mode="account", targets=[])
            page.evaluate("refreshStatus()")
            seen["all again, explicit empty"] = settled(page, "All available chats · Now: 6 · Paused")
            browser.close()
        scope_after = store.get_setting("scope", None)
    except Exception as exc:
        seen["stopped"] = "%s: %s" % (type(exc).__name__, str(exc).splitlines()[0][:200])
    finally:
        server.should_exit = True
        time.sleep(2)
    expected = {"all, nothing loaded": "All available chats", "loading": "All available chats · Loading the chat list…",
                "all, six loaded": "All available chats · Now: 6 · Paused",
                "back from another view": "All available chats · Now: 6 · Paused",
                "other account": "All available chats",
                "list failed": "All available chats · The chat list could not be loaded",
                "chosen, list unknown": "Chosen chats · Chosen: 3 · Paused",
                "chosen, six loaded": "Chosen chats · Chosen: 3 of 6 · Paused",
                "all again, explicit empty": "All available chats · Now: 6 · Paused"}
    check("in All mode with no explicit selection the chats summary names the mode, then the loading state, then the "
          "number of available chats, and keeps it on return from another view",
          all(seen.get(key) == expected[key] for key in ("all, nothing loaded", "loading", "all, six loaded",
                                                         "back from another view", "all again, explicit empty")), seen)
    check("a chat list of another account is not shown after an account change, and a failed list is named, "
          "not counted as 0 chats",
          seen.get("other account") == expected["other account"] and seen.get("list failed") == expected["list failed"]
          and not any(" 0 " in (text or "") + " " or "0 chats" in (text or "") for text in seen.values()), seen)
    check("an explicit selection is shown as chosen of available chats only in the chosen-chats mode",
          seen.get("chosen, list unknown") == expected["chosen, list unknown"]
          and seen.get("chosen, six loaded") == expected["chosen, six loaded"], seen)
    check("showing the chats summary saves no chat selection and leaves the collection scope unchanged",
          not saved and scope_after == scope_before and not errors,
          {"saved": saved, "scope": scope_after, "errors": errors})


MARKS_STATE = """() => { const box = document.querySelector('.hub-visibility');
  if (!box || !box.querySelector('.vis-effect')) return null;
  const field = name => [...box.querySelectorAll('label.vis-field')].find(l => l.firstChild.textContent === name);
  const preset = field('Preset').querySelector('select'), reads = field('Read receipts');
  return {checks: [...box.querySelectorAll('label.vis-check')].map(l => [l.querySelector('span').textContent,
            l.querySelector('input').checked, l.querySelector('.vis-forced')?.textContent || '']),
          preset: preset.options[preset.selectedIndex].text, preset_note: field('Preset').querySelector('.vis-forced')?.textContent || '',
          reads: reads.querySelector('select').value, reads_note: reads.querySelector('.vis-forced')?.textContent || '',
          effect: [...box.querySelectorAll('.vis-effect li')].map(li => li.textContent),
          text: box.textContent}; }"""
MARKS_FIELD = """([name, value]) => { const l = [...document.querySelectorAll('.hub-visibility label.vis-field')]
  .find(l => l.firstChild.textContent === name); const s = l.querySelector('select'); s.value = value;
  s.dispatchEvent(new Event('change')); }"""
MARKS_CHECK = """(name) => [...document.querySelectorAll('.hub-visibility label.vis-check')]
  .find(l => l.querySelector('span').textContent === name).querySelector('input').click()"""
NONE_SENT = ["Read receipts are not sent.", "Opened-media notices are not sent.", "Story views are not sent.",
             "Typing status is hidden."]


def settings_activity_marks(root, port=18981):
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness import visibility
    from tgwitness.app import create_app
    root.mkdir()
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    store = app.state.store
    store.set_setting("first_run", {"completed": True, "skipped": False})
    base, token = "http://127.0.0.1:%d" % port, app.state.access.vault.token
    saved_before = (store.get_setting(visibility.SETTING, None), store.get_setting(visibility.OFFLINE, None))
    posts, errors, seen, stored = [], [], {}, {}

    def stored_now():
        current = store.get_setting(visibility.SETTING, None) or {}
        return {"workspace": dict(current.get("workspace") or {}), "offline_before": current.get("offline_before"),
                "offline": store.get_setting(visibility.OFFLINE, None)}

    def opened(page):
        page.goto(base + "/settings?ws=default")
        page.wait_for_selector('.hub-summary[data-section="activity"]', timeout=30000)
        page.locator('.hub-summary[data-section="activity"]').click()
        return until(page, lambda state: state is not None)

    def until(page, done, seconds=20):
        deadline, state = time.monotonic() + seconds, None
        while time.monotonic() < deadline:
            state = page.evaluate(MARKS_STATE)
            if done(state):
                return state
            page.wait_for_timeout(200)
        return state

    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 1000})
            page.on("pageerror", lambda exc: errors.append(str(exc)[:200]))
            page.on("request", lambda request: posts.append(request.url)
                    if request.method == "POST" and request.url.endswith("/api/visibility") else None)
            page.add_init_script("sessionStorage.setItem('tgwitness-token', %s)" % json.dumps(token))
            seen["loaded"] = opened(page)
            stored["loaded"] = (store.get_setting(visibility.SETTING, None), store.get_setting(visibility.OFFLINE, None))
            seen["posts on load"] = list(posts)
            page.evaluate(MARKS_FIELD, ["Read receipts", "on_open"])
            seen["custom"] = until(page, lambda state: state and state["reads"] == "on_open" and state["preset"] == "Custom")
            stored["custom"] = stored_now()
            page.evaluate(MARKS_CHECK, "Block all activity marks")
            seen["blocked"] = until(page, lambda state: state and state["checks"] and state["checks"][0][1]
                                    and "The account goes offline after each panel action." in state["effect"])
            stored["blocked"] = stored_now()
            page.evaluate(MARKS_CHECK, "Block all activity marks")
            seen["unblocked"] = until(page, lambda state: state and state["checks"] and not state["checks"][0][1]
                                      and state["effect"] == (seen.get("custom") or {}).get("effect"))
            stored["unblocked"] = stored_now()
            page.reload()
            seen["reloaded"] = opened(page)
            browser.close()
        stored["journal"] = [event["kind"] for event in store.events(limit=1000)
                             if event["kind"].endswith(("_requested", "_result"))]
    except Exception as exc:
        seen["stopped"] = "%s: %s" % (type(exc).__name__, str(exc).splitlines()[0][:200])
    finally:
        server.should_exit = True
        time.sleep(2)
    loaded, custom, blocked = seen.get("loaded") or {}, seen.get("custom") or {}, seen.get("blocked") or {}
    unblocked, reloaded = seen.get("unblocked") or {}, seen.get("reloaded") or {}
    read_on_open = "Read receipts are sent when you open a chat in the panel."
    brief = {key: {k: v for k, v in (value or {}).items() if k != "text"} if isinstance(value, dict) else value
             for key, value in seen.items()}
    check("the activity marks override and the preset have different names, and no control is called Invisible",
          [name for name, _, _ in loaded.get("checks", [])][:1] == ["Block all activity marks"]
          and loaded.get("preset") == "Send no activity marks"
          and "Invisible" not in [name for name, _, _ in loaded.get("checks", [])] and loaded.get("checks", [[0, True]])[0][1] is False,
          brief.get("loaded"))
    check("the summary states the rules in effect, not only the preset name, and promises no full invisibility",
          loaded.get("effect") == NONE_SENT + ["Going offline after panel actions is off."]
          and custom.get("effect") == [read_on_open] + NONE_SENT[1:] + ["Going offline after panel actions is off."]
          and "invisible" not in (loaded.get("text") or "x").lower(), {"loaded": loaded.get("effect"), "custom": custom.get("effect")})
    check("while all activity marks are blocked, the saved field values stay and are marked as not applied; turning the "
          "block off applies them again",
          blocked.get("effect") == NONE_SENT + ["The account goes offline after each panel action."]
          and blocked.get("reads") == "on_open" and blocked.get("reads_note") == "Not applied while all activity marks are blocked. Now: Never"
          and blocked.get("preset") == "Custom" and blocked.get("preset_note") == "Not applied while all activity marks are blocked."
          and stored.get("blocked", {}).get("workspace", {}).get("read_receipts") == "on_open"
          and stored.get("blocked", {}).get("offline") is True and stored.get("blocked", {}).get("offline_before") is False
          and unblocked.get("effect") == custom.get("effect") and stored.get("unblocked", {}).get("offline") is False,
          {"blocked": brief.get("blocked"), "unblocked": brief.get("unblocked"), "stored": stored})
    check("opening the settings saves nothing; saved values and the summary are the same after a reload",
          not seen.get("posts on load") and stored.get("loaded") == saved_before and len(posts) == 3
          and reloaded.get("effect") == custom.get("effect") and reloaded.get("reads") == "on_open"
          and reloaded.get("checks", [[0, True]])[0][1] is False,
          {"posts": posts, "before": saved_before, "loaded": stored.get("loaded"), "reloaded": brief.get("reloaded")})
    check("changing these settings sent nothing to Telegram and raised no page error",
          stored.get("journal") == [] and not errors and "stopped" not in seen,
          {"journal": stored.get("journal"), "errors": errors, "stopped": seen.get("stopped")})


HUB_STATE = """() => { const rows = Object.fromEntries([...document.querySelectorAll('.hub-summary[data-section]')]
    .map(b => [b.dataset.section, [b.querySelector('strong')?.textContent, b.querySelector('.hub-summary-value')?.textContent]]));
  const sheet = document.querySelector('dialog.hub-sheet[open]');
  const terms = sheet ? [...sheet.querySelectorAll('.hub-evidence-state dt')].map(dt => [dt.textContent, dt.nextElementSibling?.textContent]) : [];
  return {rows, open: !!sheet, title: sheet?.querySelector('#hub-sheet-title')?.textContent || null,
    visibility: !!sheet?.querySelector('.hub-visibility'), state: terms,
    more: sheet ? [...sheet.querySelectorAll('.hub-more-options > summary')].map(s => s.textContent) : [],
    moved: sheet?.querySelector('.hub-moved')?.textContent || '', path: location.pathname,
    text: document.body.textContent.includes('Show 1 more setting') || document.body.textContent.includes('Record protection')}; }"""


def settings_protection_split(root, port=18983):
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness import visibility
    from tgwitness.app import create_app
    root.mkdir()
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    store = app.state.store
    store.set_setting("first_run", {"completed": True, "skipped": False})
    base, token = "http://127.0.0.1:%d" % port, app.state.access.vault.token
    keys = ("evidence", visibility.SETTING, visibility.OFFLINE, "drand", "timestamps")
    before = {key: store.get_setting(key, None) for key in keys}
    health = {"mode": "working"}
    posts, errors, seen = [], [], {}

    def on_evidence(route):
        if route.request.method != "GET":
            route.continue_()
            return
        body = route.fetch().json()
        if health["mode"] == "working":
            body["settings"] = {**body.get("settings", {}), "enabled": True}
            body["health"] = {**body.get("health", {}), "state": "working", "reason": "stamped",
                              "last_attempt_at": "2026-11-30T10:00:00+00:00", "last_success_at": "2026-11-30T10:00:00+00:00",
                              "checkpoint": {"file": "checkpoint-000120.json", "event_count": 120}}
        else:
            body["settings"] = {**body.get("settings", {}), "enabled": True}
            body["health"] = {**body.get("health", {}), "state": "failed", "reason": "no_answer",
                              "last_attempt_at": "2026-11-30T10:00:00+00:00", "last_success_at": None,
                              "checkpoint": {"file": "checkpoint-000120.json", "event_count": 120}}
        route.fulfill(json=body)

    def state(page, done=lambda value: True, seconds=20):
        deadline, value = time.monotonic() + seconds, None
        while time.monotonic() < deadline:
            value = page.evaluate(HUB_STATE)
            if done(value):
                return value
            page.wait_for_timeout(200)
        return value

    def search(page, words):
        field = page.locator(".hub-search")
        field.fill(words)
        page.wait_for_timeout(400)
        return page.evaluate("() => [...document.querySelectorAll('.hub-results .hub-result strong')].map(s => s.textContent)")

    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 1000})
            page.on("pageerror", lambda exc: errors.append(str(exc)[:200]))
            page.on("request", lambda request: posts.append(request.url) if request.method == "POST" else None)
            page.route("**/api/evidence", on_evidence)
            page.add_init_script("sessionStorage.setItem('tgwitness-token', %s)" % json.dumps(token))
            page.goto(base + "/settings?ws=default")
            page.wait_for_selector('.hub-summary[data-section="activity"]', timeout=30000)
            seen["hub"] = state(page, lambda value: (value["rows"].get("activity") or [None, ""])[1] == "Send no activity marks")
            page.evaluate("() => { const s = document.querySelector('select[data-ui-level]'); s.value = 'standard';"
                          " s.dispatchEvent(new Event('change')); }")
            page.wait_for_timeout(1500)
            page.goto(base + "/settings/protection?ws=default")
            seen["old link"] = state(page, lambda value: value["open"] and len(value["state"]) == 3)
            page.locator(".hub-moved button").click()
            seen["moved"] = state(page, lambda value: value["visibility"])
            page.goto(base + "/settings/activity?ws=default")
            seen["activity link"] = state(page, lambda value: value["visibility"])
            health["mode"] = "failed"
            page.goto(base + "/settings/protection?ws=default")
            seen["failed"] = state(page, lambda value: value["open"] and len(value["state"]) == 3
                                   and value["state"][1][1].startswith("Not working"))
            page.goto(base + "/settings?ws=default")
            page.wait_for_selector(".hub-search", timeout=20000)
            seen["search old section"] = search(page, "Record protection")
            seen["search invisible"] = search(page, "Invisible")
            seen["search beacon"] = search(page, "Recording time confirmation")
            seen["search reads"] = search(page, "Read receipts")
            search(page, "Invisible")
            page.locator(".hub-results .hub-result", has=page.locator("strong", has_text=re.compile("^Block all activity marks$"))).first.click()
            for _ in range(100):
                focused = page.evaluate("() => document.activeElement?.closest('[data-setting]')?.dataset.setting || null")
                if focused:
                    break
                page.wait_for_timeout(200)
            seen["search focus"] = focused
            browser.close()
        seen["after"] = {key: store.get_setting(key, None) for key in keys}
    except Exception as exc:
        seen["stopped"] = "%s: %s" % (type(exc).__name__, str(exc).splitlines()[0][:200])
    finally:
        server.should_exit = True
        time.sleep(2)
    hub, old, failed = seen.get("hub") or {"rows": {}}, seen.get("old link") or {}, seen.get("failed") or {}
    rows = hub["rows"]
    brief = {key: {k: v for k, v in value.items() if k != "rows"} if isinstance(value, dict) and key != "after" else value
             for key, value in seen.items()}
    check("Settings lists evidence and verification apart from activity visible in Telegram, each with a summary of "
          "its current settings, and no longer shows Record protection",
          (rows.get("protection") or [None])[0] == "Evidence and verification"
          and str((rows.get("protection") or [None, ""])[1]).startswith("Independent timestamps: ")
          and rows.get("activity") == ["Activity visible in Telegram", "Send no activity marks"]
          and hub.get("text") is False, rows)
    check("the evidence section tells the setting, whether it works and which records the result covers apart, and "
          "names its further setting instead of counting it",
          old.get("title") == "Evidence and verification" and not old.get("visibility")
          and old.get("state") == [["Setting", "Independent timestamps are on."], ["Status", "Working: the latest pass succeeded."],
                                   ["Covered records", (old.get("state") or [[], [], [None, ""]])[2][1]]]
          and str((old.get("state") or [[], [], [None, ""]])[2][1]).startswith("Records covered by the latest answered checkpoint: 120 (from the start of the journal). Time: ")
          and old.get("more") == ["Recording time confirmation"]
          and failed.get("state", [[], [], [None, None]])[2][1] == "No record is covered by an independent timestamp yet.",
          {"old": brief.get("old link"), "failed": brief.get("failed")})
    check("the old protection link opens evidence and verification and leads to the moved activity settings; the new "
          "section has its own link",
          old.get("path") == "/settings/protection" and "now under Activity visible in Telegram" in (old.get("moved") or "")
          and (seen.get("moved") or {}).get("title") == "Activity visible in Telegram"
          and (seen.get("activity link") or {}).get("visibility") is True
          and (seen.get("activity link") or {}).get("path") == "/settings/activity", brief)
    check("settings search finds the sections and fields by their old and new names and opens the field it found",
          {"Evidence and verification", "Activity visible in Telegram"} <= set(seen.get("search old section") or [])
          and "Block all activity marks" in (seen.get("search invisible") or [])
          and "Proof of live recording" in (seen.get("search beacon") or [])
          and "Read receipts" in (seen.get("search reads") or [])
          and seen.get("search focus") == "visibility:invisible",
          {key: seen.get(key) for key in ("search old section", "search invisible", "search beacon", "search reads",
                                          "search focus")})
    check("splitting the sections changes no saved setting and raises no page error",
          seen.get("after") == before and not [url for url in posts if not url.endswith("/api/preferences")]
          and not errors and "stopped" not in seen,
          {"before": before, "after": seen.get("after"), "posts": posts, "errors": errors, "stopped": seen.get("stopped")})



def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def call(base, token, method, path, body=None):
    request = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(), method=method,
                                     headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


def secret_view(available, enabled):
    return {"available": available, "settings": {"enabled": enabled, "accept_incoming": False, "module_policy": "pinned"},
            "connected": False, "error": None, "has_session": False, "interaction_problem": None, "interaction_goal": False,
            "module": {"name": "telethon-secret-chat", "version": "1.0.0", "author": "Example author", "license": "MIT",
                       "source": "https://example.invalid/module", "state": "checked" if available else None,
                       "sha256": "ab" * 32, "commit": "c0ffee"},
            "install_route": None, "chats": [], "people": {}, "records": [], "next_before": None, "next_after": None,
            "pending_files": 0, "unavailable_reason": None if available else "Pseudo-secret needs its protocol module."}


def soft(work):
    try:
        work()
        return True
    except Exception as exc:
        print("  step did not complete: %s %s" % (type(exc).__name__, str(exc).splitlines()[0][:200]), flush=True)
        return False


def attempt(name, work):
    try:
        work()
    except Exception as exc:
        check(name, False, "%s: %s" % (type(exc).__name__, str(exc)[:300]))


def browser_page(browser, token, width, height=860, mobile=False):
    context = browser.new_context(viewport={"width": width, "height": height}, timezone_id="UTC", locale="en-US",
                                  is_mobile=mobile)
    context.set_default_timeout(20000)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)[:300]))
    page.add_init_script("sessionStorage.setItem('tgwitness-token', %s);" % json.dumps(token))
    return context, page, errors


def switch_workspace(page, target):
    page.evaluate("id => { const s = document.getElementById('profile-select'); s.value = id; s.dispatchEvent(new Event('change')); }", target)
    page.wait_for_function("id => document.getElementById('profile-select').value === id && !document.getElementById('workspace').inert",
                           arg=target, timeout=30000)
    page.wait_for_timeout(1500)


def panel_people_rhythm(browser, base, token, shots, results):
    calls = []

    def rhythm(route):
        calls.append(route.request.url)
        if len(calls) == 1:
            route.abort("internetdisconnected")
        else:
            route.continue_()

    for width, label in ((1280, "desktop"), (390, "mobile")):
        calls.clear()
        context, page, errors = browser_page(browser, token, width, mobile=width < 500)
        page.route(re.compile(r".*/people/7001/rhythm$"), rhythm)
        page.goto(base + "/chats/%d?ws=default" % CHAT)
        page.wait_for_selector("#chat-info-toggle", state="visible", timeout=60000)
        if page.locator("#chat-info").is_hidden():
            page.click("#chat-info-toggle")
        page.click('#chat-info-tabs [data-panel="activity"]', timeout=30000)
        page.click('#chat-info-body [data-person-id="7001"]', timeout=30000)
        page.wait_for_selector("#chat-info-body .person-rhythm summary", timeout=30000)
        page.locator("#chat-info-body .person-rhythm summary").focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(1500)
        failed = page.evaluate("""() => { const d = document.querySelector('#chat-info-body .person-rhythm');
            return {state: d.dataset.state || '', retry: !!d.querySelector('.person-rhythm-error button'), text: d.innerText}; }""")
        page.keyboard.press("Enter")
        page.wait_for_timeout(300)
        page.keyboard.press("Enter")
        soft(lambda: page.wait_for_selector("#chat-info-body .person-rhythm table"))
        ready = page.evaluate("""() => { const d = document.querySelector('#chat-info-body .person-rhythm'), t = d.querySelector('table');
            return {state: d.dataset.state || '', role: t?.getAttribute('role') || '', labelled: !!t && [...t.querySelectorAll('td')].every(c => /Messages: \\d/.test(c.getAttribute('aria-label') || '')),
              focusable: t ? t.querySelectorAll('td[tabindex="0"]').length : 0}; }""")
        check("people %s: a failed rhythm load shows a retry, and opening the block again loads it" % label,
              failed["state"] == "error" and failed["retry"] and len(calls) == 2 and ready["state"] == "ready",
              {"failed": failed, "calls": len(calls), "ready": ready["state"]})
        for _ in range(8):
            page.keyboard.press("Tab")
            if page.evaluate("document.activeElement.matches('#chat-info-body .person-rhythm-mode')"):
                page.keyboard.press("Enter")
                break
        page.keyboard.press("Tab")
        start = page.evaluate("[document.activeElement.tagName, document.activeElement.dataset.day, document.activeElement.dataset.hour]")
        page.keyboard.press("ArrowRight")
        page.keyboard.press("ArrowDown")
        moved = page.evaluate("""() => { const c = document.activeElement, v = c.querySelector('.person-rhythm-value');
            return {day: c.dataset.day, hour: c.dataset.hour, readout: document.querySelector('#chat-info-body .person-rhythm-readout')?.textContent || '',
              shown: !!v && v.getBoundingClientRect().width > 4, pressed: document.querySelector('#chat-info-body .person-rhythm-mode')?.getAttribute('aria-pressed')}; }""")
        check("people %s: the rhythm table is a keyboard grid with every value readable as text, not only as colour" % label,
              ready["role"] == "grid" and ready["labelled"] and ready["focusable"] == 1 and start[0] == "TD"
              and moved["day"] == str(min(6, int(start[1] or 0) + 1)) and moved["hour"] == str(min(23, int(start[2] or 0) + 1))
              and "Messages:" in moved["readout"] and moved["shown"] and moved["pressed"] == "true",
              {"ready": ready, "start": start, "moved": moved})
        page.evaluate("""() => { const h = document.querySelector('#chat-info-body .profile-history'); if (h) h.open = true; }""")
        page.wait_for_timeout(300)
        page.evaluate("document.getElementById('chat-info-body').scrollTop = 260")
        before = page.evaluate("document.getElementById('chat-info-body').scrollTop")
        page.click('#chat-info-tabs [data-panel="profile"]')
        page.wait_for_timeout(1200)
        page.click('#chat-info-tabs [data-panel="activity"]')
        soft(lambda: page.wait_for_selector("#chat-info-body .person-rhythm"))
        page.wait_for_timeout(1500)
        after = page.evaluate("""() => { const d = document.querySelector('#chat-info-body .person-rhythm');
            return {open: !!d?.open, state: d?.dataset.state || '', numbers: !!d?.querySelector('table.numbers'),
              history: !!document.querySelector('#chat-info-body .profile-history')?.open, top: document.getElementById('chat-info-body').scrollTop,
              list: !!document.querySelector('#chat-info-body [data-person-id]')}; }""")
        check("people %s: leaving and reopening the People tab keeps the chosen person, the open blocks and the scroll position" % label,
              after["open"] and after["state"] == "ready" and after["numbers"] and after["history"] and abs(after["top"] - before) <= 2
              and not after["list"] and len(calls) == 2,
              {"before": before, "after": after, "calls": len(calls)})
        if width == 390:
            wide = page.evaluate("document.documentElement.scrollWidth")
            check("people 390px: the rhythm block fits a phone screen without page overflow or script errors",
                  wide <= 392 and after["state"] == "ready" and not errors, {"width": wide, "errors": errors})
        soft(lambda: page.locator("#chat-info-body .person-rhythm").scroll_into_view_if_needed())
        page.screenshot(path=str(shots / ("people-rhythm-%s.png" % label)))
        results["people_" + label] = errors
        context.close()


def panel_secret(browser, base, token, other, shots, results):
    world = {"available": False, "enabled": {"default": False, other: False}}
    calls, held, plan = [], [], {"hold": True, "settings": []}

    def workspace(url):
        found = re.search(r"/profiles/([a-f0-9]{32})/api/", url)
        return found.group(1) if found else "default"

    def handler(route):
        request, ws = route.request, workspace(route.request.url)
        path = re.sub(r"^.*/api/", "", route.request.url.split("?")[0])
        body = json.loads(request.post_data or "null") if request.method == "POST" else None
        calls.append((request.method, ws, path, body))
        if request.method == "GET" and path == "secret-chats":
            route.fulfill(json=secret_view(world["available"], world["enabled"][ws]))
        elif path == "secret-chats/install":
            world["available"] = True
            if plan["hold"]:
                held.append((route, ws))
            else:
                route.fulfill(json=secret_view(True, world["enabled"][ws]))
        elif path == "secret-chats/settings":
            outcome = plan["settings"].pop(0) if plan["settings"] else "ok"
            if outcome == "abort":
                route.abort("internetdisconnected")
            else:
                world["enabled"][ws] = bool(body.get("enabled"))
                route.fulfill(json=secret_view(world["available"], world["enabled"][ws]))
        else:
            route.continue_()

    def posts(path, ws=None):
        return [entry for entry in calls if entry[0] == "POST" and entry[2] == path and (ws is None or entry[1] == ws)]

    context, page, errors = browser_page(browser, token, 1280, 900)
    page.route(re.compile(r".*/api/secret-chats(/install|/settings)?(\?.*)?$"), handler)
    page.goto(base + "/secret-chats?ws=default")
    page.wait_for_selector("#secret-install-run", state="visible", timeout=60000)
    page.wait_for_timeout(800)
    reason = page.evaluate("""() => { const r = document.querySelector('#view-secret-chats .secret-settings-reason');
        return r ? {shown: !r.hidden, text: r.innerText, button: r.querySelector('button:not([hidden])')?.textContent || '',
          described: document.getElementById('secret-accept').getAttribute('aria-describedby')} : null; }""")
    check("pseudo-secret: disabled switches state why and offer the next action",
          bool(reason) and reason["shown"] and "Install the protocol module first" in reason["text"]
          and reason["button"] == "Install and turn on" and reason["described"] == "secret-settings-reason", reason)
    page.screenshot(path=str(shots / "secret-reason-desktop.png"))
    if not soft(lambda: page.locator("#view-secret-chats .secret-settings-reason button").click(timeout=5000)):
        page.click("#secret-install-run")
    deadline = time.time() + 20
    while not held and time.time() < deadline:
        page.wait_for_timeout(100)
    switch_workspace(page, other)
    for route, _ in held:
        route.fulfill(json=secret_view(True, False))
    page.wait_for_timeout(2500)
    after_switch = posts("secret-chats/settings")
    switch_workspace(page, "default")
    soft(lambda: page.wait_for_selector("#view-secret-chats .secret-setup:not([hidden])"))
    partial = page.evaluate("""() => { const b = document.querySelector('#view-secret-chats .secret-setup');
        return {state: b?.dataset.state || '', text: b?.innerText || '', finish: !!b && [...b.querySelectorAll('button')].some(x => !x.hidden && x.textContent === 'Finish turning on'),
          install: !document.getElementById('secret-install').hidden,
          reason: document.querySelector('#view-secret-chats .secret-settings-reason')?.innerText || ''}; }""")
    page.screenshot(path=str(shots / "secret-partial-desktop.png"))
    check("pseudo-secret: switching workspace during the install sends no further step to either workspace, and back in the "
          "workspace the installed module is offered to finish turning on without reinstalling",
          len(held) == 1 and held[0][1] == "default" and after_switch == []
          and partial["state"] == "partial" and partial["finish"] and not partial["install"]
          and "Automatic acceptance becomes available" in partial["reason"],
          {"held": [ws for _, ws in held], "settings": after_switch, "partial": partial})
    installs = len(posts("secret-chats/install"))
    before = len(posts("secret-chats/settings"))
    if soft(lambda: page.locator("#view-secret-chats .secret-setup button", has_text="Finish turning on").focus(timeout=5000)):
        page.keyboard.press("Enter")
    soft(lambda: page.wait_for_function("() => document.querySelector('#view-secret-chats .secret-setup')?.dataset.state === 'done'"))
    settings = posts("secret-chats/settings")[before:]
    check("pseudo-secret: finishing sends only the turn-on step, to the original workspace, by keyboard",
          installs == 1 and len(posts("secret-chats/install")) == 1 and before == 0
          and [(ws, (body or {}).get("workspace"), (body or {}).get("enabled")) for _, ws, _, body in settings] == [("default", "default", True)],
          {"installs": installs, "before": before, "settings": settings})
    world["available"] = False
    plan.update(hold=False, settings=["abort"])
    switch_workspace(page, other)
    mark = len(calls)
    page.wait_for_selector("#secret-install-run", state="visible")
    page.click("#secret-install-run")
    soft(lambda: page.wait_for_selector("#view-secret-chats .secret-setup[data-state=partial]"))
    lost = page.evaluate("""() => { const b = document.querySelector('#view-secret-chats .secret-setup');
        return {text: b?.innerText || '', error: !!b && !b.querySelector('.secret-setup-error').hidden}; }""")
    soft(lambda: page.locator("#view-secret-chats .secret-setup button", has_text="Finish turning on").click(timeout=5000))
    soft(lambda: page.wait_for_function("() => document.querySelector('#view-secret-chats .secret-setup')?.dataset.state === 'done'"))
    page.wait_for_timeout(1000)
    mine = [(method, path) for method, ws, path, _ in calls[mark:] if ws == other and method == "POST"]
    check("pseudo-secret: after a lost connection the turn-on step is retried alone and the module is not downloaded again",
          lost["error"] and mine == [("POST", "secret-chats/install"), ("POST", "secret-chats/settings"), ("POST", "secret-chats/settings")],
          {"lost": lost, "calls": mine})
    results["secret"] = errors
    context.close()
    context, page, errors = browser_page(browser, token, 390, 844, mobile=True)
    world.update(available=True)
    world["enabled"]["default"] = False
    page.route(re.compile(r".*/api/secret-chats(/install|/settings)?(\?.*)?$"), handler)
    page.goto(base + "/secret-chats?ws=default")
    page.wait_for_selector("#secret-enabled", timeout=60000)
    shown = soft(lambda: page.wait_for_selector("#view-secret-chats .secret-settings-reason:not([hidden])"))
    page.wait_for_timeout(1500)
    wide = page.evaluate("document.documentElement.scrollWidth")
    page.screenshot(path=str(shots / "secret-reason-mobile.png"))
    check("pseudo-secret 390px: the reason line fits a phone screen and the view raised no script errors",
          shown and wide <= 392 and not errors and not results["secret"], {"shown": shown, "width": wide, "errors": errors + results["secret"]})
    context.close()


def panel_accounts(app, browser, base, token, shots, results):
    outcomes, gates = {}, {}
    entries = app.state.profiles.entries
    ids = sorted(entries, key=lambda key: entries[key]["label"])
    for key in ids:
        if entries[key]["label"] in ("Workspace 03", "Workspace 17"):
            outcomes[key] = "fail"
    hanging = next(key for key in ids if entries[key]["label"] == "Workspace 21")
    gates[hanging] = threading.Event()
    bulk_collectors(app, outcomes, gates)
    lost = {"on": False}

    def profiles(route):
        response = route.fetch()
        data = response.json()
        listing = data.get("profiles", {}) if "me" in data else data
        for item in listing.get("profiles", []) if isinstance(listing, dict) else []:
            if item.get("collector"):
                item["collector"]["has_session"] = True
                item["collector"]["authorization_required"] = False
            item["sources_enabled"] = max(1, item.get("sources_enabled") or 0)
        route.fulfill(response=response, json=data)

    def bulk(route):
        if lost["on"] and route.request.method == "GET":
            route.abort("internetdisconnected")
        else:
            route.continue_()

    def opened(width):
        context, page, errors = browser_page(browser, token, width, 900, mobile=width < 500)
        page.route(re.compile(r".*/api/(profiles|bootstrap)(\?.*)?$"), profiles)
        page.route(re.compile(r".*/api/accounts/bulk/[0-9a-f]+$"), bulk)
        page.goto(base + "/accounts?ws=default")
        page.wait_for_selector("#view-accounts .account-card", timeout=60000)
        page.wait_for_timeout(1500)
        return context, page, errors

    def select_all(page):
        for _ in range(5):
            box = page.locator("#accounts-select-page")
            if not box.is_checked():
                box.check()
            if page.locator("#accounts-next").is_disabled():
                break
            page.click("#accounts-next")
            page.wait_for_timeout(300)

    def text(page, selector):
        return page.evaluate("s => document.querySelector(s)?.textContent || ''", selector)

    context, page, errors = opened(1280)
    total = page.evaluate("document.querySelectorAll('#view-accounts .account-card').length")
    select_all(page)
    chosen = text(page, "#accounts-selected")
    page.locator("#accounts-resume").focus()
    page.keyboard.press("Enter")
    page.wait_for_selector("dialog.panel-dialog[open]")
    page.keyboard.press("Enter")
    soft(lambda: page.wait_for_function("n => document.querySelector('#view-accounts .accounts-operation-counts')?.textContent.startsWith('Done: ' + n + ' ')",
                                        arg=str(total - 3)))
    running = text(page, "#view-accounts .accounts-operation-title")
    page.screenshot(path=str(shots / "accounts-running-desktop.png"))
    page.reload()
    page.wait_for_selector("#view-accounts .account-card", timeout=60000)
    soft(lambda: page.wait_for_selector("#view-accounts .accounts-operation:not([hidden])"))
    recovered = text(page, "#view-accounts .accounts-operation-title")
    check("accounts: a bulk resume of every page runs on the server and is found again after reloading the tab",
          total >= 23 and chosen.startswith(str(total)) and "Resuming workspaces: %d" % total in running and "Resuming workspaces: %d" % total in recovered,
          {"total": total, "chosen": chosen, "running": running, "recovered": recovered})
    lost["on"] = True
    soft(lambda: page.wait_for_selector("#view-accounts .accounts-operation-notice:not([hidden])", timeout=30000))
    notice = page.evaluate("document.querySelector('#view-accounts .accounts-operation-notice')?.innerText || ''")
    gates[hanging].set()
    lost["on"] = False
    soft(lambda: page.locator("#view-accounts .accounts-operation-notice button").click(timeout=5000))
    soft(lambda: page.wait_for_function("() => document.querySelector('#view-accounts .accounts-operation-title')?.textContent === 'Resume finished'", timeout=60000))
    finished = page.evaluate("""() => ({counts: document.querySelector('#view-accounts .accounts-operation-counts')?.textContent || '',
        notice: !!document.querySelector('#view-accounts .accounts-operation-notice')?.hidden,
        failed: [...document.querySelectorAll('#view-accounts .accounts-operation-item[data-state=failed]')].map(n => n.textContent),
        retry: document.querySelector('#view-accounts .accounts-operation-actions button')?.textContent || ''})""")
    check("accounts: a lost connection is shown and the state is recovered from the server, with failures listed per workspace",
          "Lost contact" in notice and finished["notice"] and "failed: 2" in finished["counts"] and len(finished["failed"]) == 2
          and all("Select at least one group" in item for item in finished["failed"]) and finished["retry"] == "Retry failed (2)",
          {"notice": notice, "finished": finished})
    page.screenshot(path=str(shots / "accounts-failed-desktop.png"))
    outcomes.clear()
    for _ in range(80):
        page.keyboard.press("Tab")
        if page.evaluate("document.activeElement.textContent === 'Retry failed (2)'"):
            page.keyboard.press("Enter")
            break
    soft(lambda: page.wait_for_function("n => document.querySelector('#view-accounts .accounts-operation-counts')?.textContent.startsWith('Done: ' + n + ' ')",
                                        arg=str(total), timeout=60000))
    retried = text(page, "#view-accounts .accounts-operation-counts")
    jobs = list(app.state.account_bulk.jobs.values()) if getattr(app.state, "account_bulk", None) else []
    attempts = [item["attempts"] for job in jobs for item in job["items"]]
    check("accounts: retrying from the keyboard repeats only the two failed workspaces",
          retried.startswith("Done: %d " % total) and sorted(attempts).count(2) == 2 and set(attempts) == {1, 2},
          {"counts": retried, "attempts": sorted(set(attempts))})
    switch_workspace(page, next(key for key in ids if key != "default"))
    page.wait_for_timeout(1000)
    after_switch = text(page, "#view-accounts .accounts-operation-counts")
    check("accounts: switching workspace keeps showing the server's bulk operation", after_switch.startswith("Done: %d " % total), after_switch)
    results["accounts"] = errors
    context.close()

    for key in ids:
        entries[key]["app"].state.collector.running = True
        gates[key] = threading.Event()
    context, page, errors = opened(390)
    select_all(page)
    page.click("#accounts-pause")
    page.wait_for_selector("dialog.panel-dialog[open]")
    page.locator("dialog.panel-dialog[open] button[type=submit]").click()
    soft(lambda: page.wait_for_function("() => document.querySelector('#view-accounts .accounts-operation-title')?.textContent.startsWith('Pausing')"))
    soft(lambda: page.locator("#view-accounts .accounts-operation-actions button", has_text="Cancel remaining").click(timeout=5000))
    for gate in gates.values():
        gate.set()
    soft(lambda: page.wait_for_function("() => document.querySelector('#view-accounts .accounts-operation-title')?.textContent === 'Bulk operation cancelled'", timeout=60000))
    page.evaluate("() => { const d = document.querySelector('#view-accounts .accounts-operation-items'); if (d) d.open = true; }")
    cancelled = page.evaluate("""() => ({counts: document.querySelector('#view-accounts .accounts-operation-counts')?.textContent || '',
        skipped: document.querySelectorAll('#view-accounts .accounts-operation-item[data-state=skipped]').length,
        reasons: [...new Set([...document.querySelectorAll('#view-accounts .accounts-operation-item[data-state=skipped] .accounts-operation-reason')].map(n => n.textContent))],
        wide: document.documentElement.scrollWidth})""")
    soft(lambda: page.locator("#view-accounts .accounts-operation").scroll_into_view_if_needed(timeout=5000))
    page.screenshot(path=str(shots / "accounts-cancelled-mobile.png"))
    check("accounts 390px: cancelling a bulk pause skips the actions not yet started, fits the phone screen and raises no script errors",
          cancelled["skipped"] > 0 and cancelled["reasons"] == ["Cancelled before it ran"] and cancelled["wide"] <= 392
          and not errors and not results["accounts"], {**cancelled, "errors": errors + results["accounts"]})
    context.close()
    for key in ids:
        gates[key].set()
        entries[key]["app"].state.collector.running = False


def panel2_ui(root, shots):
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness.app import create_app
    root.mkdir()
    shots.mkdir(parents=True, exist_ok=True)
    app = create_app(data_dir=root)
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(600):
        if server.started:
            break
        time.sleep(0.1)
    base, token = "http://127.0.0.1:%d" % port, app.state.access.vault.token
    store = app.state.store
    store.set_target(CHAT, "Rhythm chat", "supergroup", True)
    number = 0
    for day in range(7):
        for hour in (2, 9, 14, 14, 21):
            number += 1
            store.append("message.new", {"text": "rhythm %d" % number, "sender_id": 7001,
                                         "sent_at": "2026-11-%02dT%02d:%02d:00+00:00" % (9 + day, hour, number % 60),
                                         "sender_observation": {"id": 7001, "display_name": "Rhythm Person"}}, CHAT, number)
    for index in range(1, 23):
        call(base, token, "POST", "/api/profiles", {"label": "Workspace %02d" % index})
    for entry in app.state.profiles.entries.values():
        entry["app"].state.store.set_setting("first_run", {"skipped": True})
    other = sorted(key for key in app.state.profiles.entries if key != "default")[0]
    results = {"secret": [], "accounts": []}
    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            attempt("people rhythm panel ran", lambda: panel_people_rhythm(browser, base, token, shots, results))
            attempt("pseudo-secret panel ran", lambda: panel_secret(browser, base, token, other, shots, results))
            attempt("accounts panel ran", lambda: panel_accounts(app, browser, base, token, shots, results))
            browser.close()
    finally:
        for entry in app.state.profiles.entries.values():
            entry["app"].state.collector.running = False
        server.should_exit = True
        thread.join(60)

def domain_details(root, port=18961):
    """The form turns the option on, and what a registry answered shows in the list, in the chat and in the journal."""
    from datetime import datetime, timedelta, timezone
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness import domain_facts
    from tgwitness.app import create_app
    from tgwitness.network import NetworkConfig
    root.mkdir()
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    store, looked, now = app.state.store, app.state.domain_facts, datetime.now(timezone.utc)
    store.set_setting("first_run", {"completed": True, "skipped": False})
    store.set_target(CHAT, "Shops", "supergroup", True)
    looked.network = lambda: NetworkConfig(kind="direct")
    ages, asked, errors = {"fresh-shop.com": 5, "old-shop.com": 900}, [], []

    async def fetch(url, accept):
        if url == domain_facts.TLDS:
            return "\n".join(["COM"] + ["X%03d" % n for n in range(120)]).encode()
        if url == domain_facts.REGISTRIES:
            return json.dumps({"services": [[["com"], ["https://rdap.example/"]]]}).encode()
        asked.append(url.rsplit("/", 1)[-1])
        return json.dumps({"events": [{"eventAction": "registration", "eventDate": (now - timedelta(days=ages[asked[-1]])).strftime(
            "%Y-%m-%dT%H:%M:%SZ")}], "entities": [{"roles": ["registrar"], "vcardArray": ["vcard", [["fn", {}, "text", "Some Registrar"]]],
            "entities": [{"roles": ["abuse"], "vcardArray": ["vcard", [["email", {}, "text", "abuse@reg.example"]]]}]}]}).encode()

    looked.fetch = fetch
    base, token = "http://127.0.0.1:%d" % port, app.state.access.vault.token
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 390, "height": 860})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.add_init_script("sessionStorage.setItem('tgwitness-token',%s)" % json.dumps(token))
            page.goto(base + "/extras/domains?lang=en")
            page.wait_for_selector("#domains-form", state="visible")
            page.wait_for_selector("#extra-domains-badge:text-is('Off')", state="attached")
            page.select_option("#domains-chats", "all")
            page.check("#domains-enabled")
            page.click("#domains-form button[type=submit]")
            page.wait_for_selector("#extra-domains-badge:text-is('On')", state="attached")
            waiting = page.inner_text("#domains-status")
            for number, name in enumerate(ages, 1):
                store.append("message.new", {"text": "buy at https://" + name + "/pay"}, CHAT, number, source_at=now.isoformat())
            deadline = time.monotonic() + 30
            while looked.public()["counts"]["saved"] < 2 and time.monotonic() < deadline:
                page.wait_for_timeout(300)
            page.goto(base + "/extras/domains?lang=en")
            page.wait_for_selector("#domains-list .links-row >> nth=1")
            rows = page.locator("#domains-list .links-row").all_inner_texts()
            wide = page.evaluate("document.documentElement.scrollWidth-innerWidth")
            check("the form turns domain details on and lists what the registry answered", "No new domain" in waiting
                  and sorted(asked) == ["fresh-shop.com", "old-shop.com"] and "fresh-shop[.]com" in rows[1] and "New domain" in rows[1]
                  and "New domain" not in rows[0] and "Complaints: abuse@reg.example" in rows[0]
                  and str((now - timedelta(days=5)).year) in rows[1] and wide <= 0, {"waiting": waiting, "rows": rows, "wide": wide})
            page.goto(base + "/chats/" + str(CHAT) + "?lang=en")
            page.wait_for_selector(".domain-facts")
            lines = page.locator(".link-copy").all_inner_texts()
            check("the chat shows the details under each message and marks the young domain", len(lines) == 2
                  and "New domain" in lines[0] and "New domain" not in lines[1] and "Some Registrar" in lines[1], lines)
            page.goto(base + "/journal?lang=en")
            page.wait_for_selector("text=Domain details recorded")
            check("the journal names the record in words and the panel has no errors",
                  "fresh-shop.com · Registered" in page.inner_text("body") and not errors, errors)
            browser.close()
    finally:
        server.should_exit = True


def telegram_search_paths(root, port=18959):
    """A name typed in Sources or in the chat list leads to Telegram's search, and a read-only account is offered only
    what it can do."""
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness.app import create_app
    root.mkdir()
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    store = app.state.store
    store.set_setting("first_run", {"completed": True, "skipped": False})
    store.set_setting("storage_last", {"at": "2026-12-31T00:00:00+00:00", "error": None, "skipped_new": 3})
    base, token = "http://127.0.0.1:%d" % port, app.state.access.vault.token
    mode, asked, posted, errors = {"read_only": True, "running": False, "queue": True}, [], [], []
    channel, group = ({"chat_id": -1001111111111 - n, "title": kind.title(), "kind": kind, "username": "news_" + kind, "forum": False,
                       "participants_count": 10, "member": False, "verified": False, "scam": False, "fake": False}
                      for n, kind in enumerate(("channel", "supergroup")))

    def on_status(route):
        answer = route.fetch()
        data = answer.json()
        if "collector" in data:
            data["collector"].update(has_session=True, authorization_required=False, phase="stopped", running=mode["running"],
                                     account={"id": 77, "username": None, "name": "Ann Example"})
            data["actions"]["read_only"] = mode["read_only"]
        route.fulfill(json=data)

    def on_post(route):
        path = route.request.url.split(str(port))[1].split("?")[0]
        posted.append((path, route.request.post_data_json))
        if path == "/api/interactions/preview":
            route.fulfill(json={"preview_id": "p1", "link": route.request.post_data_json["link"], "title": "Group", "kind": "supergroup"})
        elif path == "/api/interactions":
            route.fulfill(json={"status": "queued", "request_id": "r", "run_at": time.time() + 900} if mode["queue"] else
                          {"status": "succeeded", "request_id": "s", "chat_id": group["chat_id"]})
        else:
            if path == "/api/targets/public":
                store.set_target(channel["chat_id"], "Channel", "channel", True)
            mode["running"] = mode["running"] or path == "/api/collector/start"
            route.fulfill(json={})

    def on_search(route):
        asked.append(route.request.url.split("q=")[1].split("&")[0])
        route.fulfill(json={"query": "x", "results": [channel, group]})

    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            page = browser.new_page(viewport={"width": 390, "height": 860})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.add_init_script("sessionStorage.setItem('tgwitness-token',%s)" % json.dumps(token))
            page.route("**/api/status*", on_status)
            page.route("**/api/dialogs*", lambda route: route.fulfill(json={"dialogs": [], "folders": [], "limit": 100}))
            page.route("**/api/telegram-search*", on_search)
            for path in ("interactions", "interactions/preview", "targets", "targets/public", "collector/start"):
                page.route("**/api/" + path, on_post)
            page.goto(base + "/sources?lang=en")
            page.locator("[data-source-tab=chats]").click()
            page.wait_for_selector("#available-card", state="visible")
            page.fill("#dialog-search", "@news_channel")
            page.locator("#dialog-list .source-global-search").click()
            page.wait_for_selector(".chat-item-global >> nth=1")
            labels = page.locator(".chat-item-global .chat-watch").all_inner_texts()
            check("a name that Sources does not know is searched in Telegram, and a read-only account is not offered to join",
                  asked == ["news_channel"] and page.input_value("#chat-search") == "@news_channel" and labels == ["Observe", "Open"],
                  (asked, labels))
            page.locator(".chat-item-global .chat-watch").nth(1).click()
            page.wait_for_selector("#chat-link-preview .check-label")
            box = page.evaluate("document.querySelector('#chat-link-observe').getBoundingClientRect().width")
            card = page.inner_text("#chat-link-preview")
            check("the card of a group offers to leave Read-only, does not speak of bots and keeps its checkbox small",
                  "Turn off Read-only" in card and "/start" not in card and box < 30 and not posted[1:], (card, box, posted))
            page.locator(".chat-item-global .chat-watch").first.click()
            page.wait_for_url("**/chats/-1001111111111*")
            check("a channel is followed without joining", posted[-1] == ("/api/targets/public",
                  {"chat_id": -1001111111111, "name": "news_channel"}), posted)
            store.remove_target(channel["chat_id"])
            mode["read_only"] = False
            posted.clear()
            page.goto(base + "/chats?lang=en&q=news")
            page.locator(".chat-item-global .chat-watch").nth(1).click()
            page.wait_for_selector("#chat-action-title")
            title = page.inner_text("#chat-action-title")
            page.locator(".dialog-actions button.primary").click()
            page.wait_for_selector("#toast:has-text('Queued to keep a safe pace')")
            check("the confirmation names the account, and a queued join is said at once", "Ann Example" in title
                  and posted[-1][0] == "/api/interactions" and posted[-1][1]["observe"] is True, (title, posted))
            mode["queue"] = False
            page.locator(".chat-item-global .chat-watch").nth(1).click()
            page.locator(".dialog-actions button.primary").click()
            started = pump(page, lambda: posted[-1][0] == "/api/collector/start")
            check("observation starts with the first chat", started and [path for path, _ in posted].count("/api/collector/start") == 1, posted)
            page.goto(base + "/extras/storage?lang=en")
            page.wait_for_selector("#storage-status:has-text('3 file(s) wait: only files older than 7 days')", state="attached")
            check("files too new to be copied are explained and the panel has no errors", not errors, errors)
            browser.close()
    finally:
        server.should_exit = True


def news_since_last_visit(root, port=18957):
    """What arrived, was deleted or edited since the last visit is counted, marked in the chat and one click away."""
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness.app import create_app
    root.mkdir()
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    store = app.state.store
    store.set_setting("first_run", {"completed": True, "skipped": False})
    base, token = "http://127.0.0.1:%d" % port, app.state.access.vault.token
    busy, calm, errors = -1001111111111, -1002222222222, []

    def write(kind, chat, number, text=None):
        payload = {"text": text, "sender_id": 7, "sender_observation": {"id": 7, "display_name": "Ann Example"},
                   "sent_at": "2026-12-31T%02d:%02d:00+00:00" % (number // 60 % 24, number % 60)} if text else {}
        store.append(kind, payload, chat, number)

    for chat, title in ((busy, "Busy group"), (calm, "Calm channel")):
        store.set_target(chat, title, "supergroup", True)
        for number in range(1, 11):
            write("message.new", chat, number, "%s %d" % (title, number))
    write("message.new", calm, 900, "the newest of all")
    call(base, token, "GET", "/api/chats")
    for number in range(11, 131):
        write("message.new", busy, number, "Fresh %d" % number)
    write("message.edited", busy, 40, "Pay to the second wallet")
    write("message.deleted", busy, 20)
    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 860})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.add_init_script("sessionStorage.setItem('tgwitness-token',%s)" % json.dumps(token))
            page.goto(base + "/start?lang=en")
            page.wait_for_selector(".home-change >> nth=1")
            rows = page.locator(".home-change").all_inner_texts()
            marks = [page.inner_text(".home-news-count"), page.inner_text(".home-news-deleted").strip(),
                     page.get_attribute(".rail-item[data-rail-view=chats]", "data-count")]
            check("Home shows the deleted text, the text before and after an edit and the chats with new messages",
                  "Fresh 20" in rows[0] and "Fresh 40" in rows[1] and "Pay to the second wallet" in rows[1]
                  and marks == ["120", "1", "1"], (rows, marks))
            page.locator(".home-change-list .home-change").first.click()
            page.wait_for_selector("#msg-20.flash, #msg-20 .bubble:focus")
            check("a click on a change opens the chat at this message", page.url.split("?")[0].endswith("/chats/%d" % busy)
                  and page.evaluate("(()=>{const r=document.querySelector('#msg-20').getBoundingClientRect();return r.top>0&&r.bottom<innerHeight})()"),
                  page.url)
            wait_js(page, "() => !document.querySelector('.rail-item[data-rail-view=chats]').dataset.count")
            for number in range(131, 134):
                write("message.new", busy, number, "Later %d" % number)
            page.goto(base + "/chats/%d?lang=en" % calm)
            page.wait_for_selector("#chats-list .pill-new")
            marks = page.locator("#chats-list .pill-new").all_inner_texts()
            page.locator("[data-chat-list-view=new]").click()
            shown = page.locator("#chats-list .chat-item .chat-item-title").all_inner_texts()
            page.locator("#chats-list .chat-item:has(.pill-new) .chat-choice").click()
            page.wait_for_selector(".chat-unseen")
            after = page.evaluate("document.querySelector('.chat-unseen').nextElementSibling.id")
            wait_js(page, "() => !document.querySelector('#chats-list .pill-new')")
            check("the chat list counts new messages, filters by them, and the chat opens at a line before the first one",
                  marks == ["3"] and sorted(shown) == ["Busy group", "Calm channel"] and after == "msg-131", (marks, shown, after))
            page.goto(base + "/journal?lang=en")
            for number in range(134, 300):
                write("message.new", busy, number, "Night %d" % number)
            page.goto(base + "/chats/%d?lang=en" % calm)
            page.wait_for_selector("#chats-list .pill-new")
            page.keyboard.press("Control+k")
            page.wait_for_selector(".quick-chat .quick-new")
            names = page.locator(".quick-chat .quick-label").all_inner_texts()
            page.fill("#quick-search", "busy")
            page.keyboard.press("Enter")
            page.wait_for_selector(".chat-unseen")
            place = page.evaluate("""(() => {const line = document.querySelector('.chat-unseen'), feed = document.querySelector('#chat-feed');
                return [line.nextElementSibling.id, line.getBoundingClientRect().top - feed.getBoundingClientRect().top < feed.clientHeight / 2]})()""")
            check("Ctrl+K offers the latest chats at once, and more news than one page still open at the first of them",
                  sorted(names) == ["Busy group", "Calm channel"] and place == ["msg-134", True], (names, place))
            write("message.new", busy, 300, "One more")
            page.goto(base + "/chats/%d?lang=en" % calm)
            page.locator("[data-chat-list-view=new]").click()
            page.get_by_role("button", name="Mark all as read").click()
            wait_js(page, "() => !document.querySelector('#chats-list .pill-new')")
            check("everything can be marked as read at once", call(base, token, "GET", "/api/status")[1]["chats_with_news"] == 0
                  and not errors, errors)
            browser.close()
    finally:
        server.should_exit = True


def busy_workspace_fits(root, port=18955):
    """Seven-digit totals stay inside their tiles on a phone, and the bar of a chat takes one row at 1366 px."""
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness.app import create_app
    root.mkdir()
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    store = app.state.store
    store.set_setting("first_run", {"completed": True, "skipped": False})
    store.set_target(-1001111111111, "Example", "channel", True)
    store.append("message.new", {"text": "First", "sender_id": 7, "raw": {"views": 1}}, -1001111111111, 1)
    base, token, errors = "http://127.0.0.1:%d" % port, app.state.access.vault.token, []

    def large(route):
        answer = route.fetch()
        data = answer.json()
        if "collector" in data:
            data["collector"].update(has_session=True, authorization_required=False, phase="observing", running=True, connected=True,
                                     account={"id": 77, "username": None, "name": "Ann Example"})
        if "stats" in data:
            data["stats"]["total"] = 1234567
            data["stats"]["counts"] = {**data["stats"]["counts"], "message.new": 1174871, "coverage.gap": 1118}
        route.fulfill(json=data)

    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            for width in (390, 360):
                page = browser.new_page(viewport={"width": width, "height": 844})
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.add_init_script("sessionStorage.setItem('tgwitness-token',%s)" % json.dumps(token))
                page.route("**/api/status*", large)
                page.goto(base + "/start?lang=ru")
                page.wait_for_selector(".pulse-kpis", state="visible")
                page.wait_for_selector(".pulse-num:has-text('1 234 567')")
                out = page.evaluate("""() => [...document.querySelectorAll('.pulse-kpi')].flatMap(tile => {
                  const box = tile.getBoundingClientRect(), range = document.createRange(); range.selectNodeContents(tile.querySelector('.pulse-num'));
                  const text = range.getBoundingClientRect(); return text.right > box.right || text.left < box.left ? [[tile.textContent, text.right - box.right]] : []; })""")
                check("at %d px seven-digit totals stay inside their tiles" % width, not out, out)
                cut = page.evaluate("""names => { document.getElementById('operations-menu').hidden = false;
                  return names.flatMap(name => [...document.querySelectorAll(name)])
                    .filter(n => n.scrollWidth > n.clientWidth).map(n => [n.textContent, n.scrollWidth, n.clientWidth]); }""",
                                    [".pulse-kpi .pulse-label"] + ([".account-switch-name"] if width == 390 else []))
                check("at %d px the names of the totals%s are whole while work is running"
                      % (width, " and of the account" if width == 390 else ""), not cut, cut)
                page.close()
            page = browser.new_page(viewport={"width": 1366, "height": 820})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.add_init_script("sessionStorage.setItem('tgwitness-token',%s)" % json.dumps(token))
            page.route("**/api/status*", large)
            page.goto(base + "/chats/-1001111111111?lang=ru")
            page.wait_for_selector(".chat-view-bar .chat-pick-toggle")
            page.wait_for_selector(".views-count")
            page.evaluate("refreshStatus()")
            page.wait_for_selector("#chat-status:not(:has(.chat-state))")
            rows = page.evaluate("""() => { const middles = [...document.querySelectorAll('.chat-view-bar > *, #chat-message-search')]
              .filter(n => n.checkVisibility()).map(n => { const r = n.getBoundingClientRect(); return r.top + r.height / 2; });
              return Math.max(...middles) - Math.min(...middles); }""")
            check("at 1366 px the filters, the switch, the buttons and the search of a chat stand in one row", rows < 12, rows)
            views = page.evaluate("(n => [n.title, n.textContent])(document.querySelector('.views-count'))")
            check("one view is not counted in the plural, and the panel has no errors",
                  views == ["просмотров: 1", "просмотров: 11"] and not errors, (views, errors))
            browser.close()
    finally:
        server.should_exit = True


def first_look_and_account_menu(root, port=18956):
    """An empty workspace says what to do first, and the menu of the current account survives a refresh of the list."""
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness.app import create_app
    root.mkdir()
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    store = app.state.store
    store.set_setting("first_run", {"completed": True, "skipped": False})
    base, token, errors = "http://127.0.0.1:%d" % port, app.state.access.vault.token, []
    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 860})
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.add_init_script("sessionStorage.setItem('tgwitness-token',%s)" % json.dumps(token))
            page.goto(base + "/start?lang=en")
            page.wait_for_selector("#home-dashboard.home-blank .home-hero")
            empty = page.is_visible(".pulse-kpis"), page.inner_text(".home-hero"), page.inner_text("#view-start h1")
            store.set_target(-1001111111111, "Example", "supergroup", True)
            store.append("message.new", {"text": "First", "sender_id": 7}, -1001111111111, 1)
            page.evaluate("refreshStatus()")
            page.wait_for_selector("#home-dashboard:not(.home-blank)")
            page.wait_for_selector(".pulse-kpis", state="visible")
            check("an empty workspace shows how to connect an account and no row of zeros, and the totals appear with the first message",
                  not empty[0] and "phone number, QR code or session file" in empty[1] and "Last record" not in empty[1]
                  and empty[2].startswith("Home"), empty)
            page.goto(base + "/accounts?lang=en")
            page.wait_for_selector("#view-accounts .account-more")
            for _ in range(3):
                page.evaluate("async()=>{await loadProfiles();renderAccounts();}")
            menus = page.locator("#view-accounts .account-actions details")
            page.locator("#view-accounts .account-more > summary").click()
            page.wait_for_selector("#view-accounts .account-more button[data-action=rename]", state="visible")
            page.evaluate("async()=>{await loadProfiles();renderAccounts();}")
            check("the Actions menu of the current account keeps its buttons and stays open while the list refreshes",
                  menus.count() == 1 and page.evaluate("""() => { const b = document.querySelector('#view-accounts .account-more button[data-action=rename]'),
                    r = b.getBoundingClientRect(); return b.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)); }"""),
                  menus.evaluate_all("list => list.map(item => item.outerHTML)"))
            page.set_viewport_size({"width": 390, "height": 844})
            placed = {}
            for language in ("en", "ar", "ja"):
                page.goto(base + "/accounts?lang=" + language)
                page.wait_for_selector("#view-accounts .account-more")
                page.locator("#view-accounts .account-more > summary").click()
                page.wait_for_selector("#view-accounts .account-more .action-menu-panel", state="visible")
                page.wait_for_timeout(400)
                placed[language] = page.evaluate("""() => {
                  const box = name => document.querySelector('#view-accounts .account-card ' + name).getBoundingClientRect(),
                    menu = box('.action-menu-panel'), tick = box('.account-select input'), face = box('.avatar');
                  return {menu: menu.left >= 0 && menu.right <= innerWidth, tick: tick.right <= face.left || face.right <= tick.left};}""")
            check("on a phone the Actions menu stays on the screen and the tick stays beside the picture, in both writing directions",
                  all(one["menu"] and one["tick"] for one in placed.values()), placed)
            reset = {}
            for language in ("en", "fr", "ar"):
                page.goto(base + "/parameters?lang=" + language)
                page.locator("#parameters-menu > summary").click()
                page.wait_for_selector("#parameters-reset", state="visible")
                reset[language] = page.evaluate("""() => { const r = document.getElementById('parameters-reset').getBoundingClientRect();
                  return r.left >= 0 && r.right <= innerWidth; }""")
            check("on a phone the menu of the parameters stays on the screen", all(reset.values()), reset)
            check("the first look and the account list raise no page errors", not errors, errors)
            browser.close()
    finally:
        server.should_exit = True


def chats_retry_target(root, port=18985):
    import urllib.parse
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness.app import create_app
    root.mkdir()
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    store = app.state.store
    store.set_setting("first_run", {"completed": True, "skipped": False})
    store.set_target(CHAT, "Retry chat", "supergroup", True)
    for number in range(1, 201):
        store.append("message.new", {"text": "retry message %d" % number, "source": "live_update"}, CHAT, number)
    base, token = "http://127.0.0.1:%d" % port, app.state.access.vault.token
    failing = {"messages": None, "pinned": True}
    asked, seen, errors = [], {}, []
    pinned = {"items": [{"message_id": 5, "saved": True, "text": "retry message 5", "sent_at": "2026-11-30T05:00:00+00:00"}],
              "snapshot": {"observed_at": "2026-11-30T06:00:00+00:00", "listed": 1, "pinned_total": 1}}

    def on_messages(route):
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(route.request.url).query))
        asked.append(query)
        if failing["messages"] and failing["messages"](query):
            route.abort()
        else:
            route.continue_()

    def on_pinned(route):
        if failing["pinned"]:
            route.fulfill(status=503, json={"detail": "Service unavailable"})
        else:
            route.fulfill(json=pinned)

    def visible(page, message_id):
        return page.evaluate("""(id) => { const el = document.getElementById('msg-' + id), feed = document.getElementById('chat-feed');
          if (!el || !feed) return false; const a = el.getBoundingClientRect(), b = feed.getBoundingClientRect();
          return a.bottom > b.top && a.top < b.bottom; }""", message_id)

    def wait(page, done, seconds=20):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if done():
                return True
            page.wait_for_timeout(200)
        return False

    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.on("pageerror", lambda exc: errors.append(str(exc)[:200]))
            page.route("**/api/chats/*/messages*", on_messages)
            page.route("**/api/chats/*/pinned", on_pinned)
            page.add_init_script("sessionStorage.setItem('tgwitness-token', %s)" % json.dumps(token))
            page.goto(base + "/chats?ws=default")
            wait(page, lambda: page.evaluate("() => typeof openChat === 'function'"), 30)
            page.evaluate("(id) => openChat(id)", CHAT)
            page.wait_for_selector("#msg-200", timeout=30000)
            seen["pinned failed"] = wait(page, lambda: page.evaluate(
                "() => !document.getElementById('chat-pinned').hidden && document.getElementById('chat-pinned-body').textContent"
                ".includes('The pinned messages could not be loaded.')"))
            failing["pinned"] = False
            page.locator("#chat-pinned-body button").click()
            seen["pinned after retry"] = wait(page, lambda: page.evaluate(
                "() => document.getElementById('chat-pinned-title').textContent === 'Pinned messages (1)'"))
            failing["messages"] = lambda query: query.get("before_id") == "68"
            before = len(asked)
            page.evaluate("(id) => showChatMessage(id)", 37)
            seen["error shown"] = wait(page, lambda: page.locator("#chat-feed .refresh-notice button, #chat-feed button",
                                                                 has_text="Retry").count() > 0)
            failed = [query for query in asked[before:] if query.get("before_id") == "68"]
            failing["messages"] = None
            before = len(asked)
            page.locator("#chat-feed button", has_text="Retry").first.click()
            seen["retried"] = wait(page, lambda: visible(page, 37))
            seen["retry query"] = asked[before:]
            seen["same query"] = bool(failed) and failed[0] in asked[before:]
            failing["messages"] = lambda query: query.get("before_id") == "121"
            page.evaluate("(id) => showChatMessage(id)", 90)
            wait(page, lambda: page.locator("#chat-feed button", has_text="Retry").count() > 0)
            failing["messages"] = None
            before = len(asked)
            page.evaluate("() => window.dispatchEvent(new Event('online'))")
            seen["online retry"] = wait(page, lambda: visible(page, 90))
            seen["online query"] = asked[before:]
            browser.close()
    except Exception as exc:
        seen["stopped"] = "%s: %s" % (type(exc).__name__, str(exc).splitlines()[0][:200])
    finally:
        server.should_exit = True
        time.sleep(2)
    check("a failed jump to a message is retried for the same message, filters and range, and the message is shown",
          seen.get("error shown") and seen.get("same query") and seen.get("retried")
          and all(query.get("before_id") == "68" for query in seen.get("retry query") or [{}]), seen)
    check("when the connection returns, the failed jump is repeated for the original message",
          seen.get("online retry") and any(query.get("before_id") == "121" for query in seen.get("online query") or []), seen)
    check("a failed load of pinned messages is shown with a retry that loads them without reopening the chat",
          seen.get("pinned failed") and seen.get("pinned after retry") and not errors and "stopped" not in seen,
          {"pinned failed": seen.get("pinned failed"), "after": seen.get("pinned after retry"), "errors": errors,
           "stopped": seen.get("stopped")})


GATE_WATCH = """window.__gateSeen = false; window.__splashSeen = false;
  const tick = () => { const gate = document.getElementById('gate'), splash = document.getElementById('boot-splash');
    if (gate && !gate.hidden && getComputedStyle(gate).display !== 'none' && gate.getClientRects().length) window.__gateSeen = true;
    if (splash && getComputedStyle(splash).display !== 'none') window.__splashSeen = true;
    requestAnimationFrame(tick); };
  requestAnimationFrame(tick);"""
DRAWER_STATE = """() => { const d = document.querySelector('.doc-drawer'); if (!d) return null;
  const heading = d.getAttribute('aria-labelledby') && document.getElementById(d.getAttribute('aria-labelledby'));
  const box = d.getBoundingClientRect(), points = [[box.left + 20, box.top + 20], [box.left + box.width / 2, box.top + 40],
    [box.left + box.width / 2, box.bottom - 30], [box.right - 20, box.bottom - 20]];
  return {open: !d.hidden, role: d.getAttribute('role'), modal: d.getAttribute('aria-modal'), titled: !!heading && d.contains(heading),
    covered: d.hidden ? [] : points.filter(([x, y]) => { const hit = document.elementFromPoint(x, y); return hit && !d.contains(hit); }).length,
    focus_inside: d.contains(document.activeElement), path: location.pathname, entries: history.length,
    draft: d.querySelector('.doc-start input')?.value ?? null}; }"""


def gate_and_investigation(root, port=18987):
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness.app import create_app
    root.mkdir()
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    store = app.state.store
    store.set_setting("first_run", {"completed": True, "skipped": False})
    store.set_target(CHAT, "Gate chat", "supergroup", True)
    base, token = "http://127.0.0.1:%d" % port, app.state.access.vault.token
    seen, errors, logins, held = {}, [], [], []

    def on_login(route):
        logins.append(json.loads(route.request.post_data or "{}").get("token"))
        held.append(route)

    def release():
        for _ in range(50):
            if held:
                held.pop().continue_()
                return True
            time.sleep(0.1)
        return False

    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            page = context.new_page()
            page.on("pageerror", lambda exc: errors.append(str(exc)[:200]))
            page.route("**/api/access/login", on_login)
            page.goto(base + "/chats?ws=default")
            page.wait_for_selector("#panel-token", state="visible", timeout=30000)
            page.evaluate("""() => { const field = document.getElementById('panel-token'); field.focus();
              const data = new DataTransfer(); data.setData('text/plain', '  wrong-token \\n');
              field.dispatchEvent(new ClipboardEvent('paste', {clipboardData: data, bubbles: true, cancelable: true})); }""")
            seen["pasted"] = page.evaluate("() => document.getElementById('panel-token').value")
            page.keyboard.press("Enter")
            page.wait_for_timeout(300)
            seen["while sending"] = page.evaluate("""() => { const b = document.querySelector('#unlock-form button[type=submit]');
              return {busy: b.getAttribute('aria-busy'), disabled: b.disabled}; }""")
            release()
            for _ in range(100):
                if page.evaluate("() => document.getElementById('login-error').textContent.length > 0"):
                    break
                page.wait_for_timeout(200)
            seen["after error"] = page.evaluate("""() => { const f = document.getElementById('panel-token');
              return {value: f.value, start: f.selectionStart, end: f.selectionEnd, focused: document.activeElement === f,
                invalid: f.getAttribute('aria-invalid'), described: f.getAttribute('aria-describedby'),
                alert: document.getElementById('login-error').getAttribute('role')}; }""")
            page.locator("#panel-token-reveal").click()
            seen["revealed"] = page.evaluate("""() => [document.getElementById('panel-token').type,
              document.getElementById('panel-token-reveal').getAttribute('aria-pressed')]""")
            page.locator("#panel-token").press("Enter")
            release()
            page.wait_for_timeout(1500)
            seen["second attempt"] = logins[-1:]
            page.locator("#panel-token").fill(token)
            page.locator("#panel-token").press("Enter")
            release()
            page.wait_for_selector("#workspace:not([hidden])", timeout=30000)
            context.close()

            def splash_run(stored, wait_ms):
                context = browser.new_context(viewport={"width": 1280, "height": 900})
                context.add_init_script("sessionStorage.setItem('tgwitness-token', %s);" % json.dumps(stored) + GATE_WATCH)
                page = context.new_page()
                page.on("pageerror", lambda exc: errors.append(str(exc)[:200]))
                boots = []
                page.route("**/api/bootstrap*", lambda route: boots.append(route))
                page.goto(base + "/board?ws=default")
                for _ in range(100):
                    if boots:
                        break
                    page.wait_for_timeout(100)
                page.wait_for_timeout(wait_ms)
                during = page.evaluate("() => ({gate: window.__gateSeen, splash: window.__splashSeen, session: document.documentElement.dataset.session})")
                for route in boots:
                    route.continue_()
                page.route("**/api/bootstrap*", lambda route: route.continue_())
                return context, page, during

            context, page, during = splash_run(token, 1500)
            page.wait_for_selector("#workspace:not([hidden])", timeout=30000)
            page.wait_for_timeout(500)
            seen["live session"] = {**during, "gate after": page.evaluate("() => window.__gateSeen"),
                                    "session after": page.evaluate("() => document.documentElement.dataset.session")}
            context.close()
            context, page, during = splash_run("tgws_" + "0" * 40, 300)
            page.wait_for_selector("#panel-token", state="visible", timeout=30000)
            seen["refused session"] = {**during, "splash after": page.evaluate(
                "() => getComputedStyle(document.getElementById('boot-splash')).display")}
            context.close()

            context = browser.new_context(viewport={"width": 375, "height": 800}, is_mobile=True, has_touch=True)
            context.add_init_script("sessionStorage.setItem('tgwitness-token', %s);" % json.dumps(token))
            page = context.new_page()
            page.on("pageerror", lambda exc: errors.append(str(exc)[:200]))
            page.goto(base + "/board?ws=default")
            page.wait_for_selector("#workspace:not([hidden])", timeout=30000)
            def open_panel():
                page.locator("#navigation-toggle").click()
                page.locator(".sidebar .doc-toggle").click(timeout=10000)
                page.wait_for_selector(".doc-drawer:not([hidden]) .doc-start input", timeout=30000)

            page.wait_for_selector("#navigation-toggle", state="visible", timeout=30000)
            open_panel()
            seen["opened"] = page.evaluate(DRAWER_STATE)
            page.locator(".doc-drawer .doc-start input").first.fill("Draft A")
            for _ in range(30):
                page.keyboard.press("Tab")
            seen["after tabbing"] = page.evaluate(DRAWER_STATE)
            page.evaluate("() => document.activeElement.blur()")
            page.keyboard.press("Escape")
            page.wait_for_timeout(400)
            seen["escape"] = page.evaluate(DRAWER_STATE)
            seen["focus back"] = page.evaluate("""() => { const a = document.activeElement;
              return !!a && a !== document.body && !a.closest('.doc-drawer') && a.getClientRects().length > 0; }""")
            open_panel()
            seen["reopened"] = page.evaluate(DRAWER_STATE)
            page.keyboard.press("Control+k")
            page.wait_for_selector("#quick-dialog[open]", timeout=10000)
            page.keyboard.type("Settings")
            page.wait_for_timeout(500)
            page.keyboard.press("Enter")
            page.wait_for_timeout(1500)
            seen["after quick navigation"] = page.evaluate(DRAWER_STATE)
            open_panel()
            before = page.evaluate("() => location.href")
            page.go_back()
            page.wait_for_timeout(800)
            seen["after back"] = {**page.evaluate(DRAWER_STATE), "same page": page.evaluate("() => location.href") == before}
            page.go_back()
            page.wait_for_timeout(800)
            seen["second back"] = page.evaluate(DRAWER_STATE)
            context.close()
            browser.close()
    except Exception as exc:
        seen["stopped"] = "%s: %s" % (type(exc).__name__, str(exc).splitlines()[0][:200])
    finally:
        server.should_exit = True
        time.sleep(2)
    after = seen.get("after error") or {}
    check("a refused token stays in the field, selected and marked invalid, can be shown, and Enter sends the same value; "
          "pasted spaces and line breaks are trimmed and the button is busy while the request runs",
          seen.get("pasted") == "wrong-token" and (seen.get("while sending") or {}).get("busy") == "true"
          and (seen.get("while sending") or {}).get("disabled") is True
          and after.get("value") == "wrong-token" and after.get("start") == 0 and after.get("end") == len("wrong-token")
          and after.get("focused") and after.get("invalid") == "true" and "login-error" in (after.get("described") or "")
          and after.get("alert") == "alert" and seen.get("revealed") == ["text", "true"]
          and seen.get("second attempt") == ["wrong-token"], {k: seen.get(k) for k in ("pasted", "while sending", "after error",
                                                                                         "revealed", "second attempt", "stopped")})
    live, refused = seen.get("live session") or {}, seen.get("refused session") or {}
    check("with a live session a reload shows a neutral splash, never the token form, until the workspace opens; a refused "
          "session shows the form",
          live.get("splash") is True and live.get("gate") is False and live.get("gate after") is False
          and live.get("session after") == "ready" and refused.get("splash after") == "none",
          {"live": live, "refused": refused})
    opened, tabbing, escape = seen.get("opened") or {}, seen.get("after tabbing") or {}, seen.get("escape") or {}
    check("on a narrow screen the Investigation panel is a labelled modal dialog above everything else and keeps Tab inside",
          opened.get("open") and opened.get("role") == "dialog" and opened.get("modal") == "true" and opened.get("titled")
          and opened.get("covered") == 0 and tabbing.get("focus_inside"), {"opened": opened, "tabbing": tabbing})
    check("Esc closes the Investigation panel, returns focus to its button and keeps the draft for the next opening",
          escape.get("open") is False and seen.get("focus back") and (seen.get("reopened") or {}).get("draft") == "Draft A",
          {"escape": escape, "focus back": seen.get("focus back"), "reopened": seen.get("reopened")})
    quick, back = seen.get("after quick navigation") or {}, seen.get("after back") or {}
    second, reopened = seen.get("second back") or {}, seen.get("reopened") or {}
    check("moving to another section closes the Investigation panel without leaving its history entry behind, Back closes "
          "the panel without leaving the page, and the next Back returns to the previous section",
          quick.get("open") is False and quick.get("path") == "/settings" and back.get("open") is False
          and back.get("same page") and quick.get("entries") == reopened.get("entries")
          and second.get("path") == reopened.get("path") != "/settings" and not errors and "stopped" not in seen,
          {"quick": quick, "back": back, "second": second, "reopened": reopened, "errors": errors,
           "stopped": seen.get("stopped")})


def watch_language(root, port=18994):
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness.app import create_app
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    base, token, seen = "http://127.0.0.1:%d" % port, app.state.access.vault.token, {}
    app.state.store.set_setting("first_run", {"completed": True, "skipped": False})
    call(base, token, "POST", "/api/preferences", {"language": "en", "timezone": "UTC", "level": "expert"})
    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            def shows(page, language):
                page.wait_for_function("lang => document.documentElement.lang === lang && document.readyState === 'complete'",
                                       arg=language, timeout=15000)
                return page.evaluate("document.documentElement.lang")
            context = browser.new_context(locale="ru-RU")
            context.add_init_script("sessionStorage.setItem('tgwitness-token', %s)" % json.dumps(token))
            page = context.new_page()
            page.goto(base + "/watch")
            seen["saved"] = shows(page, "en")
            page.wait_for_selector("#add:not([hidden])", timeout=15000)
            page.wait_for_timeout(500)
            page.select_option("select.language-select", "de")
            seen["chosen"] = shows(page, "de")
            seen["kept"] = call(base, token, "GET", "/api/preferences")[1]["saved"]
            context.close()
            context = browser.new_context(locale="en-US")
            context.add_init_script("sessionStorage.setItem('tgwitness-token', %s)" % json.dumps(token))
            page = context.new_page()
            page.goto(base + "/start?ws=default")
            seen["panel"] = shows(page, "de")
            context.close()
            browser.close()
    except Exception as exc:
        seen["stopped"] = "%s: %s" % (type(exc).__name__, str(exc).splitlines()[0][:200])
    finally:
        server.should_exit = True
        time.sleep(2)
    kept = seen.get("kept") or {}
    check("the public channels page opens in the panel's saved language, not the browser's, and a language chosen there "
          "is saved for the whole panel without changing the other preferences",
          seen.get("saved") == "en" and seen.get("chosen") == seen.get("panel") == kept.get("language") == "de"
          and kept.get("level") == "expert", seen)


def watch_analysis(root, port=18995):
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness.app import create_app
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    base, token, store, seen, errors = "http://127.0.0.1:%d" % port, app.state.access.vault.token, app.state.store, {}, []
    store.set_setting("first_run", {"completed": True, "skipped": False})
    call(base, token, "POST", "/api/preferences", {"language": "en", "timezone": "UTC", "level": "expert"})
    for chat, name in ((-1001111111111, "first_one"), (-1002222222222, "second_one")):
        app.state.public_channels.entries[chat] = {"name": name, "title": name, "paused": True, "next": 0, "files": {}, "tally": {},
                                                   "pages": 0, "reported": time.time()}
        store.append("message.new", {"text": "One text that both of the channels published @" + name + "_help"}, chat, 1)
    short = store.append("message.new", {"text": "soon"}, -1001111111111, 2)
    store.append("message.edited", {"text": "The short word became a long advertisement",
                                    "previous_version": {"seq": short["seq"], "hash": short["hash"]}}, -1001111111111, 2)
    asked = []

    def slow_start(route):
        """The first answers come while the channels are still being read: the texts are not known yet."""
        answer = route.fetch()
        asked.append(route.request.url)
        page = answer.json()
        if len(asked) < 3:
            page = {**page, "totals": {**page["totals"], "texts": 0}, "items": [], "waiting_chats": 1}
        route.fulfill(json=page)

    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            context = browser.new_context(locale="en-US")
            context.add_init_script("sessionStorage.setItem('tgwitness-token', %s)" % json.dumps(token))
            page = context.new_page()
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.route("**/api/public-channels/patterns*", slow_start)
            page.goto(base + "/watch")
            page.click("#filters button[value=signs]", timeout=15000)
            page.wait_for_selector(".sign", timeout=15000)
            pressed = lambda: page.get_attribute("#groups button[aria-pressed=true]", "value")
            seen["first"] = pressed(), page.locator(".sign .copies li").count(), page.locator(".sign .tag.edited").count()
            page.click("#groups button[value=wipes]")
            page.wait_for_selector("#feed .empty", timeout=15000)
            seen["empty"] = pressed()
            page.click("#groups button[value=swaps]")
            page.wait_for_selector(".sign del", timeout=15000)
            seen["swap"] = page.locator(".sign .text").inner_text()
            page.click("#groups button[value=texts]")
            page.wait_for_selector(".sign .copies", timeout=15000)
            page.click(".sign .actions button")
            page.wait_for_selector(".row", timeout=15000)
            seen["posts"] = page.locator(".row").count()
            context.close()
            browser.close()
    except Exception as exc:
        seen["stopped"] = "%s: %s" % (type(exc).__name__, str(exc).splitlines()[0][:200])
    finally:
        server.should_exit = True
        time.sleep(2)
    check("the analysis tab waits for every channel to be read before it chooses a group, keeps the group that was chosen "
          "and opens the posts behind an entry",
          seen == {"first": ("texts", 2, 1), "empty": "wipes", "swap": "soon \u2192 The short word became a long advertisement",
                   "posts": 2} and not errors, (seen, errors))


def watch_search(root, port=18998):
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness import netclient
    from tgwitness.app import create_app
    app = create_app(data_dir=root)
    asked, original = [], netclient.request

    async def request(method, url, network, **options):
        asked.append(url)
        if url.startswith("https://qusou.app/"):
            return 200, {}, json.dumps({"hits": [
                {"kind": "channel", "username": "found_one", "title": "<b>Found</b> one", "about": "About it", "member_count": 1234},
                {"kind": "channel", "username": "found_two", "title": "Found two", "about": "", "member_count": 0}]}).encode()
        name = url.removeprefix("https://t.me/s/").partition("?")[0]
        if name == "found_two":
            raise netclient.HTTPError(404)
        view = base64.urlsafe_b64encode(json.dumps({"c": -1555666777, "p": 1}).encode()).decode()
        return 200, {}, ('<div class="tgme_channel_info"><div class="tgme_channel_info_header_title"><span>Found one</span></div></div>'
                         '<div class="tgme_widget_message js-widget_message" data-post="%s/1" data-view="%s">'
                         '<div class="tgme_widget_message_text js-message_text">a post</div><a class="tgme_widget_message_date">'
                         '<time datetime="2026-12-24T10:00:00+00:00">x</time></a></div>' % (name, view)).encode()

    netclient.request = request
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    base, token, seen, errors = "http://127.0.0.1:%d" % port, app.state.access.vault.token, {}, []
    app.state.store.set_setting("first_run", {"completed": True, "skipped": False})
    call(base, token, "POST", "/api/preferences", {"language": "en", "timezone": "UTC", "level": "expert"})
    call(base, token, "POST", "/api/public-channels/route", {"direct": True})
    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            context = browser.new_context(locale="en-US")
            context.add_init_script("sessionStorage.setItem('tgwitness-token', %s)" % json.dumps(token))
            page = context.new_page()
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(base + "/watch")
            page.fill("#link", "a topic")
            page.press("#link", "Enter")
            seen["asks"] = page.is_visible("#look-allow"), page.is_visible("#look-form"), len(asked)
            page.click("#look-allow")
            page.wait_for_selector("#look-list li", timeout=15000)
            seen["found"] = page.locator("#look-list b").all_inner_texts(), page.inner_text("#look-list small >> nth=0"), len(asked)
            page.click("#look-list li:first-child button[aria-expanded]")
            page.wait_for_selector("#look-list .glance time", timeout=15000)
            seen["glance"] = "a post" in page.inner_text("#look-list .glance"), page.locator(".channel").count()
            page.click("#look-list li:last-child button:not([aria-expanded])")
            page.click("#look-list li:first-child button:not([aria-expanded])")
            page.wait_for_selector("#look-list li:last-child .bad", timeout=30000)
            page.wait_for_selector("#look-list li:first-child button:disabled", timeout=30000)
            page.wait_for_selector(".channel", timeout=15000)
            seen["added"] = page.locator(".channel").count(), page.locator("#look-list button:disabled").count()
            seen["focus"] = page.evaluate("document.activeElement.closest('li')?.dataset.name")
            page.set_viewport_size({"width": 360, "height": 740})
            seen["narrow"] = page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.click("#look-off")
            page.wait_for_selector("#look-allow", timeout=15000)
            seen["off"] = page.is_visible("#look-form"), page.locator("#look-list li").count()
            page.set_viewport_size({"width": 1280, "height": 800})
            before = len(asked)
            for text in ("crypto news", "casino"):
                page.fill("#link", text)
                page.press("#link", "Enter")
                page.wait_for_timeout(300)
            seen["words"] = [url for url in asked[before:] if "found_one" not in url], page.locator("#look-list b").all_inner_texts(), page.evaluate(
                "document.activeElement.closest('li')?.dataset.name"), page.locator(".channel").count()
            page.reload()
            page.wait_for_selector(".channel", timeout=15000)
            page.click("#direct-off")
            page.wait_for_selector("#consent:not([hidden])", timeout=15000)
            seen["closed"] = page.is_visible("#direct-off"), app.state.public_channels.route().kind
            context.close()
            browser.close()
    except Exception as exc:
        seen["stopped"] = "%s: %s" % (type(exc).__name__, str(exc).splitlines()[0][:200])
    finally:
        server.should_exit = True
        time.sleep(2)
        netclient.request = original
    check("a topic is looked for on the outside catalogue only after a permission, a found channel can be read before it is "
          "added, each one answers in its own line, and the search can be turned off again",
          seen == {"asks": (True, False, 0), "found": (["<b>Found</b> one", "Found two"], "@found_one · Subscribers: 1,234", 1),
                   "glance": (True, 0), "added": (1, 1), "focus": "found_one", "narrow": True, "off": (False, 0),
                   "words": ([], ["@casino"], "casino", 1), "closed": (False, "none")} and not errors, {**seen, "errors": errors})


def home_public_channels(root, port=18999):
    """A panel with public channels and no account: the way to them, and a press that outlasts a rebuild of the page."""
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness.app import create_app
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    base, token, seen, errors = "http://127.0.0.1:%d" % port, app.state.access.vault.token, {}, []
    app.state.store.set_setting("first_run", {"completed": True, "skipped": False})
    call(base, token, "POST", "/api/preferences", {"language": "en", "timezone": "UTC", "level": "expert"})
    entries = app.state.public_channels.entries
    for chat, name in ((-1001111111111, "first_one"), (-1002222222222, "second_one")):
        entries[chat] = {"name": name, "title": name, "paused": False, "state": "watching", "next": time.time() + 9999, "files": {},
                         "tally": {}, "pages": 0, "reported": time.time(), "low": 1}
    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            context = browser.new_context(locale="en-US", viewport={"width": 1280, "height": 900})
            context.add_init_script("sessionStorage.setItem('tgwitness-token', %s)" % json.dumps(token))
            page = context.new_page()
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(base + "/start")
            wait_js(page, "() => document.querySelector('.home-hero')?.innerText.includes('Public channels')")
            page.wait_for_timeout(1000)
            seen["hero"] = page.evaluate("""() => [document.querySelector('.home-hero-title').textContent,
                ...[...document.querySelectorAll('.home-hero-head button')].map(button => button.textContent)]""")
            page.evaluate("""() => {window.rebuilt = 0; new MutationObserver(() => {window.rebuilt++;})
                .observe(document.getElementById('home-dashboard'), {childList: true});}""")
            wait_js(page, "() => window.rebuilt > 0")
            spot = page.evaluate("""() => {const box = document.querySelectorAll('.home-hero-head button')[1].getBoundingClientRect();
                window.rebuilt = 0; return [box.x + box.width / 2, box.y + box.height / 2];}""")
            page.focus(".home-hero-head button >> nth=0")
            page.mouse.move(*spot)
            page.mouse.down()
            before = page.evaluate("window.rebuilt")
            page.wait_for_timeout(7000)
            seen["held"] = page.evaluate("window.rebuilt") - before
            page.mouse.up()
            seen["pressed"] = wait_js(page, "() => location.pathname === '/account'", timeout=8)
            page.goto(base + "/start")
            page.wait_for_selector("[data-rail-view=public]", timeout=20000)
            page.click("[data-rail-view=public]")
            page.wait_for_url("**/watch*", timeout=15000)
            page.wait_for_selector(".channel", timeout=15000)
            seen["menu"] = page.locator(".channel").count()
            context.close()
            browser.close()
    except Exception as exc:
        seen["stopped"] = "%s: %s" % (type(exc).__name__, str(exc).splitlines()[0][:200])
    finally:
        server.should_exit = True
        time.sleep(2)
    check("without an account the home page names the watched public channels, the menu leads to them, and a button that is held "
          "down while the page has new data still works", seen == {"hero": ["Public channels · 2", "Open", "Connect account"],
                                                                 "held": 0, "pressed": True, "menu": 2} and not errors, {**seen, "errors": errors})


def watch_state(root, port=18997):
    """What the page keeps while its parts are drawn again: whose panel is open, the focus, the text, the newest posts."""
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness.app import create_app
    from tgwitness.store import utcnow
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    base, token, seen, errors = "http://127.0.0.1:%d" % port, app.state.access.vault.token, {}, []
    app.state.store.set_setting("first_run", {"completed": True, "skipped": False})
    call(base, token, "POST", "/api/preferences", {"language": "en", "timezone": "UTC", "level": "expert"})
    call(base, token, "POST", "/api/public-channels/route", {"direct": True})
    chats = {"first_one": -1001111111111, "second_one": -1002222222222}
    for name, chat in chats.items():
        app.state.public_channels.entries[chat] = {
            "name": name, "title": name, "paused": False, "state": "watching", "next": time.time() + 9999, "files": {}, "tally": {},
            "pages": 0, "reported": time.time(), "added_at": utcnow(), "checked_at": utcnow(), "low": 1}
        for number in range(1, 51):
            app.state.store.append("message.new", {"text": "%s post %d 0x%040x" % (name, number, number), "source": "public_web"}, chat, number)
    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            context = browser.new_context(locale="en-US", viewport={"width": 1280, "height": 800})
            context.add_init_script("sessionStorage.setItem('tgwitness-token', %s)" % json.dumps(token))
            page = context.new_page()
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(base + "/watch")
            page.wait_for_selector(".row", timeout=15000)
            first, second = page.locator(".channel", has_text="first_one"), page.locator(".channel", has_text="second_one")

            held = []
            page.route("**/check", lambda route: held.append(route))
            first.click()
            page.click("#manage button[data-key=check]")
            second.click()
            seen["panel"] = page.inner_text("#manage b"), page.locator("#manage button:disabled").count()
            page.focus("#manage button[data-key=pause]")
            page.keyboard.press("Enter")
            page.wait_for_selector("#manage button[data-key=pause]:text('Resume')", timeout=15000)
            seen["paused"] = [app.state.public_channels.entries[chat]["paused"] for chat in chats.values()]
            seen["pause_focus"] = page.evaluate("document.activeElement.dataset.key")
            held[0].fulfill(status=409, json={"detail": "refused by the check"})
            page.wait_for_selector("text=refused by the check", timeout=15000)

            page.click("#manage button[data-key=witnesses]")
            page.wait_for_selector("#witnesses .witness", timeout=15000)
            first.click()
            page.wait_for_selector("#witnesses .witness", timeout=15000)
            seen["witnesses"] = page.inner_text("#manage b"), page.get_attribute("#manage button[data-key=witnesses]", "aria-expanded")
            first.click()

            page.click("#filters button[value=found]")
            page.wait_for_selector("#groups button[value=wallets]", timeout=15000)
            page.focus("#groups button[value=wallets]")
            page.keyboard.press("Enter")
            page.wait_for_timeout(800)
            seen["group_focus"] = page.evaluate("document.activeElement.value")

            page.click("#filters button[value=all]")
            page.wait_for_selector("#more:not([hidden])", timeout=15000)
            app.state.store.append("message.new", {"text": "a post that must not be lost", "source": "public_web"}, chats["first_one"], 51)
            page.click("#more")
            page.wait_for_selector("text=a post that must not be lost", timeout=25000)
            page.route("**/feed?*", lambda route: route.fulfill(status=503, json={"detail": "too busy"}))
            page.locator("#more").scroll_into_view_if_needed()
            page.click("#more")
            page.wait_for_selector("#status.float", timeout=15000)
            seen["error"] = page.evaluate("(r => r.top >= 0 && r.bottom <= innerHeight)(document.querySelector('#status').getBoundingClientRect())")
            page.unroute("**/feed?*")

            page.click("#bundle button")
            page.click("#bundle button:text('Select all')")
            page.route("**/api/handover", lambda route: route.fulfill(status=503, json={"detail": "too busy"}))
            page.click("#bundle .primary")
            page.wait_for_timeout(500)
            seen["bundle"] = page.inner_text("#bundle b"), page.locator("#bundle button:disabled, .channel:disabled").count()
            page.click("#bundle button:text('Cancel')")

            adding = []
            page.route("**/api/public-channels", lambda route: adding.append(route) if route.request.method == "POST" else route.continue_())
            page.fill("#link", "@refused_one")
            page.press("#link", "Enter")
            page.wait_for_timeout(300)
            page.fill("#link", "@typed_meanwhile")
            adding[0].fulfill(status=409, json={"detail": "refused again"})
            page.wait_for_selector("text=refused again", timeout=15000)
            page.wait_for_timeout(200)
            seen["typed"] = page.input_value("#link")
            page.unroute("**/api/public-channels")
            page.route("**/api/public-channels", lambda route: route.abort())
            page.wait_for_selector("text=The panel did not answer", timeout=25000)
            page.unroute("**/api/public-channels")
            page.wait_for_selector("text=The panel did not answer", state="detached", timeout=25000)
            seen["recovered"] = page.inner_text("#status")
            context.close()
            browser.close()
    except Exception as exc:
        seen["stopped"] = "%s: %s" % (type(exc).__name__, str(exc).splitlines()[0][:200])
    finally:
        server.should_exit = True
        time.sleep(2)
    check("the panels follow the chosen channel, the keyboard focus, typed text and selections survive, new posts are not lost and "
          "errors are seen where the reader is",
          seen == {"panel": ("second_one", 0), "paused": [False, True], "pause_focus": "pause", "witnesses": ("first_one", "true"),
                   "group_focus": "wallets", "error": True, "bundle": ("Channels selected: 2", 0),
                   "typed": "@refused_one @typed_meanwhile", "recovered": ""} and not errors, {**seen, "errors": errors})


def watch_witnesses(root, port=18996):
    import uvicorn
    from datetime import timedelta
    from playwright.sync_api import sync_playwright
    from tgwitness import channel_witnesses
    from tgwitness.app import create_app
    from tgwitness.store import utcnow
    channel_witnesses.GRACE = timedelta(0)
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    base, token, seen, errors, chat = "http://127.0.0.1:%d" % port, app.state.access.vault.token, {}, [], -1001111111111
    app.state.store.set_setting("first_run", {"completed": True, "skipped": False})
    call(base, token, "POST", "/api/preferences", {"language": "en", "timezone": "UTC", "level": "expert"})
    other = call(base, token, "POST", "/api/profiles", {"label": "Second account"})[1]["id"]
    page_store, account = app.state.store, app.state.profiles.entries[other]["app"].state.store
    entry = app.state.public_channels.entries[chat] = {
        "name": "one_channel", "title": "one_channel", "paused": False, "state": "watching", "next": time.time() + 9999, "files": {},
        "tally": {}, "pages": 0, "reported": time.time(), "added_at": utcnow(), "checked_at": utcnow(), "low": 1}
    account.set_target(chat, "one_channel", "channel", True)
    account.append("target.changed", {"enabled": True}, chat)
    picture = hashlib.sha256(b"picture").hexdigest()
    (account.root / "media").mkdir(exist_ok=True)
    (account.root / "media" / picture).write_bytes(b"picture")

    def edit(before, text):
        return account.append("message.edited", {"text": text, "previous_version": {"seq": before["seq"], "hash": before["hash"]}}, chat, 1)

    first = account.append("message.new", {"text": "seen by both"}, chat, 1)
    page_store.append("message.new", {"text": "seen by both", "source": "public_web"}, chat, 1)
    time.sleep(.01)
    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            context = browser.new_context(locale="en-US")
            context.add_init_script("sessionStorage.setItem('tgwitness-token', %s)" % json.dumps(token))
            page = context.new_page()
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.goto(base + "/watch")
            page.wait_for_selector(".row .times", timeout=15000)
            page.click(".row .times")
            seen["both"] = page.inner_text(".row .times"), page.locator(".seen li").count(), page.locator(".seen b").all_inner_texts()
            changed = edit(first, "only the account saw this")
            saved = account.append("message.new", {"text": "with a file"}, chat, 2)
            account.append("media.saved", {"message_event": saved["seq"], "media_sha256": picture, "mime_type": "application/pdf",
                                           "size": 7}, chat, 2)
            time.sleep(.01)
            entry["checked_at"] = utcnow()
            page.wait_for_selector(".row >> text=with a file", timeout=30000)
            seen["arrived"] = page.locator(".row").count(), page.locator(".row .times.some").count()
            with page.expect_response("**/profiles/" + other + "/api/media/*") as answer:
                page.click(".row .body > .button")
            seen["file"] = answer.value.status
            page.click("#filters button[value=partial]")
            page.wait_for_selector("#feed:not([aria-busy]) .row", timeout=15000)
            page.wait_for_timeout(1000)
            seen["partial"] = page.locator("#feed .row").count(), page.locator("#hints p").count()
            page.click(".channel")
            page.click("#manage button[aria-expanded]")
            page.wait_for_selector(".witness", timeout=15000)
            seen["panel"] = page.locator(".witness b").all_inner_texts()
            with page.expect_download(timeout=30000) as report:
                page.click(".agreement button")
            seen["report"] = report.value.suggested_filename.startswith("tgwitness-witnesses-one_channel-")
            page.click(".witness .actions .danger")
            page.wait_for_selector("#filters button[value=partial]", state="hidden", timeout=15000)
            seen["removed"] = [target["enabled"] for target in account.targets()], page.is_visible("#filters button[value=partial]")
            edit(changed, "after")
            page.goto(base + "/chats")
            page.wait_for_selector("#chat-status .chat-state button", timeout=30000)
            seen["chats"] = page.inner_text("#chat-status .chat-state > span"), page.locator(".chat-record-toggle").count()
            page.click("#chat-status .chat-state button")
            page.wait_for_selector(".channel[aria-pressed=true]", timeout=15000)
            app.state.store.set_setting("public_channels_direct", None)
            app.state.public_channels.entries.clear()
            page.goto(base + "/watch")
            page.wait_for_selector("#consent:not([hidden])", timeout=15000)
            asked = []
            page.route("**/api/public-channels", lambda route: (asked.append(route.request.post_data_json["link"]), route.fulfill(
                status=409, json={"detail": "stopped by the check"})) if route.request.method == "POST" else route.continue_())
            page.fill("#link", "@one_channel")
            page.press("#link", "Enter")
            seen["asks"] = list(asked), page.evaluate("document.activeElement.id")
            page.click("#allow")
            page.wait_for_selector("text=stopped by the check", timeout=15000)
            seen["goes_on"] = asked
            context.close()
            browser.close()
    except Exception as exc:
        seen["stopped"] = "%s: %s" % (type(exc).__name__, str(exc).splitlines()[0][:200])
    finally:
        server.should_exit = True
        time.sleep(2)
    check("a post shows how many witnesses recorded it and who, new records of another workspace arrive with their files, and "
          "an account can be taken off the channel; the witnesses give a report, the panel shows a watched channel as such, and a link typed "
          "before the permission is used after it",
          seen == {"both": ("\u00d72", 3, ["Second account", "Main workspace"]), "arrived": (3, 2), "file": 200, "partial": (2, 1),
                   "panel": ["Main workspace", "Second account"], "report": True, "removed": ([0], False),
                   "chats": ("Web page \u00b7 Watching", 0), "asks": ([], "allow"), "goes_on": ["@one_channel"]} and not errors, (seen, errors))


UNDER_TOP_BAR = """() => { const item = document.activeElement;
  if (!item || item === document.body || item.closest('.topbar')) return 0;
  const box = item.getBoundingClientRect(); if (!box.width && !box.height) return 0;
  const hit = document.elementFromPoint(box.left + Math.min(box.width / 2, 20), box.top + Math.min(box.height / 2, 10));
  return hit && hit.closest('.topbar') ? (item.id || item.textContent.trim().slice(0, 40) || item.tagName) : 0; }"""


HIT_TEST = """(scope) => { const root = document.querySelector(scope); if (!root) return null;
  const items = [...root.querySelectorAll('button, a[href], input:not([type=hidden]), select, summary, [role=button]')]
    .filter(el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden' && !el.closest('[hidden], dialog:not([open])'));
  const small = [];
  for (const el of items) {
    const owner = el.closest('label') || el, box = owner.getBoundingClientRect();
    if (box.bottom < 0 || box.top > innerHeight * 4) continue;
    owner.scrollIntoView({block: 'center', inline: 'nearest'});
    const r = owner.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
    const centre = document.elementFromPoint(x, y);
    if (!centre || !(centre === el || owner.contains(centre) || el.contains(centre))) continue;
    const missed = [[x - 20, y], [x + 20, y], [x, y - 20], [x, y + 20]].filter(([px, py]) => {
      const hit = document.elementFromPoint(px, py); return !hit || !(hit === el || owner.contains(hit) || el.contains(hit)); });
    if (missed.length) small.push([el.tagName, el.className || el.type || '', (el.getAttribute('aria-label') || el.textContent || '').trim().slice(0, 30),
      Math.round(r.width), Math.round(r.height), missed.length]);
  }
  return {count: items.length, small}; }"""


def tap_targets_and_states(root, port=18989):
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness.app import create_app
    root.mkdir()
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    store = app.state.store
    store.set_setting("first_run", {"completed": True, "skipped": False})
    store.set_target(CHAT, "Tap chat", "supergroup", True)
    store.append("message.new", {"text": "First", "sender_id": 7}, CHAT, 1)
    base, token = "http://127.0.0.1:%d" % port, app.state.access.vault.token
    seen, errors, held = {}, [], []
    call(base, token, "POST", "/api/preferences", {"language": "en", "timezone": "UTC", "level": "expert"})
    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            context = browser.new_context(viewport={"width": 1920, "height": 1080})
            context.add_init_script("sessionStorage.setItem('tgwitness-token', %s)" % json.dumps(token))
            page = context.new_page()
            page.on("pageerror", lambda exc: errors.append(str(exc)[:200]))
            page.goto(base + "/parameters?ws=default")
            page.wait_for_selector("#view-parameters:not([hidden]) .parameter-row", timeout=30000)
            page.wait_for_timeout(1500)
            page.fill("#parameters-search", "e")
            page.wait_for_timeout(400)
            first = page.locator("#view-parameters .parameter-row input:not([type=checkbox]):visible").first
            first.click()
            first.press("Control+a")
            first.type("1234")
            page.wait_for_selector("#parameters-savebar.is-dirty", timeout=10000)
            covered, scrolled = [], 0
            for step in range(100):
                page.keyboard.press("Tab" if step < 50 else "Shift+Tab")
                spot = page.evaluate(UNDER_TOP_BAR)
                scrolled = max(scrolled, page.evaluate("() => scrollY"))
                if spot:
                    covered.append(spot)
            seen["under top bar"] = {"covered": covered, "scrolled": scrolled}
            parked = page.evaluate("() => { scrollTo(0, 1e5); return Math.round(scrollY); }")
            page.locator(".topbar button:visible").first.focus()
            seen["top bar focus"] = {"before": parked, "after": page.evaluate("() => Math.round(scrollY)")}
            context.close()
            call(base, token, "POST", "/api/preferences", {"language": "en", "timezone": "UTC"})
            context = browser.new_context(viewport={"width": 360, "height": 780}, is_mobile=True, has_touch=True)
            context.add_init_script("sessionStorage.setItem('tgwitness-token', %s)" % json.dumps(token))
            page = context.new_page()
            page.on("pageerror", lambda exc: errors.append(str(exc)[:200]))
            for view in ("accounts", "sources", "access"):
                page.goto(base + "/%s?ws=default" % view)
                page.wait_for_selector("#view-%s:not([hidden])" % view, timeout=30000)
                page.wait_for_timeout(2500)
                seen[view] = page.evaluate(HIT_TEST, "#view-" + view)
            context.close()
            context = browser.new_context(viewport={"width": 1280, "height": 900})
            context.add_init_script("sessionStorage.setItem('tgwitness-token', %s)" % json.dumps(token))
            page = context.new_page()
            page.on("pageerror", lambda exc: errors.append(str(exc)[:200]))
            page.route("**/api/chats", lambda route: held.append(route))
            page.goto(base + "/chats?ws=default")
            page.wait_for_selector("#view-chats:not([hidden])", timeout=30000)
            for _ in range(100):
                if held:
                    break
                page.wait_for_timeout(100)
            page.wait_for_timeout(500)
            seen["chats loading"] = page.evaluate("""() => { const v = document.getElementById('view-chats');
              return {all: v.querySelector('[data-chat-list-view="all"] .chat-list-view-count')?.textContent,
                empty: v.textContent.includes('No chats chosen yet.'), loading: !!v.querySelector('.chat-list-skeleton')}; }""")
            for route in held:
                route.continue_()
            page.unroute("**/api/chats")
            page.wait_for_timeout(2500)
            seen["chats loaded"] = page.evaluate("""() => { const v = document.getElementById('view-chats');
              return {all: v.querySelector('[data-chat-list-view="all"] .chat-list-view-count')?.textContent,
                loading: !!v.querySelector('.chat-list-skeleton')}; }""")
            context.close()
            context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
            context.add_init_script("sessionStorage.setItem('tgwitness-token', %s)" % json.dumps(token))
            page = context.new_page()
            page.goto(base + "/start?ws=default")
            page.wait_for_selector("#view-start:not([hidden])", timeout=30000)
            page.wait_for_timeout(2000)
            card = page.locator("button.pulse-kpi").first
            if card.count():
                card.hover()
                page.wait_for_timeout(800)
                seen["touched card"] = page.evaluate("""() => { const c = document.querySelector('button.pulse-kpi');
                  return c ? [getComputedStyle(c).transform, getComputedStyle(c.querySelector('.tile') || c).transform] : null; }""")
            else:
                seen["touched card"] = "no card"
            context.close()
            browser.close()
    except Exception as exc:
        seen["stopped"] = "%s: %s" % (type(exc).__name__, str(exc).splitlines()[0][:200])
    finally:
        server.should_exit = True
        time.sleep(2)
    check("at 360 px every control in Accounts, Sources and Access answers a touch anywhere within 44 x 44 px of its centre",
          all(seen.get(view) and seen[view]["count"] and not seen[view]["small"] for view in ("accounts", "sources", "access")),
          {view: seen.get(view) for view in ("accounts", "sources", "access", "stopped")})
    loading, loaded = seen.get("chats loading") or {}, seen.get("chats loaded") or {}
    check("while the chat list loads only the skeleton shows and the All count is a dash, not 0 or an empty-state message",
          loading.get("all") == "—" and loading.get("loading") and not loading.get("empty")
          and loaded.get("all") == "1" and not loaded.get("loading"), {"loading": loading, "loaded": loaded})
    under = seen.get("under top bar") or {}
    check("at 1920 x 1080, with unsaved Parameters and the save bar shown, Tab and Shift+Tab never leave the focused "
          "control under the sticky top bar",
          under.get("scrolled", 0) > 0 and under.get("covered") == [], under)
    parked = seen.get("top bar focus") or {}
    check("at 1920 x 1080, focusing a top bar button keeps the scrolled page where it was",
          parked.get("before", 0) > 0 and parked.get("after") == parked.get("before"), parked)
    touched = seen.get("touched card")
    check("on a touch screen a tapped Home card keeps no hover lift or turned icon",
          isinstance(touched, list) and all(value in ("none", "matrix(1, 0, 0, 1, 0, 0)") for value in touched)
          and not errors and "stopped" not in seen, {"touched": touched, "errors": errors, "stopped": seen.get("stopped")})


def journal_first_page(root, port=18993):
    import urllib.parse
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness.app import create_app
    root.mkdir()
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    store = app.state.store
    store.set_setting("first_run", {"completed": True, "skipped": False})
    store.set_target(CHAT, "Journal chat", "supergroup", True)
    newest = None
    for number in range(1, 301):
        newest = store.append("message.new", {"text": "journal message %d " % number + "x" * 120, "source": "live_update",
                                              "raw": {"entities": [{"offset": index, "length": 1} for index in range(40)]}},
                               CHAT, number)
    base, token = "http://127.0.0.1:%d" % port, app.state.access.vault.token
    asked, seen, errors = [], {}, []
    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.on("pageerror", lambda exc: errors.append(str(exc)[:200]))
            page.on("request", lambda request: asked.append(dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(request.url).query)))
                    if urllib.parse.urlsplit(request.url).path.endswith("/api/events") else None)
            page.add_init_script("sessionStorage.setItem('tgwitness-token', %s)" % json.dumps(token))
            page.goto(base + "/chats?ws=default")
            page.wait_for_selector("#workspace:not([hidden])", timeout=30000)
            started = time.monotonic()
            page.evaluate("() => navigate('observations')")
            page.wait_for_selector("#events-body tr:not(.journal-skeleton)", timeout=30000)
            seen["first rows ms"] = round((time.monotonic() - started) * 1000)
            for _ in range(50):
                if page.evaluate("() => /of 30[0-9] matching/.test(document.getElementById('view-observations').textContent)"):
                    break
                page.wait_for_timeout(200)
            seen["page"] = page.evaluate("""() => { const v = document.getElementById('view-observations');
              return {rows: v.querySelectorAll('#events-body tr').length, nodes: v.querySelectorAll('*').length,
                counted: /50 of 30[0-9] matching records/.test(v.textContent), matched: state.eventMatched,
                shown: document.getElementById('shown-count')?.textContent}; }""")
            seen["requests"] = list(asked)
            seen["count answer"] = page.evaluate("""() => fetch('/api/events?limit=1&include_count=true&hide_system=true',
              {headers: {Authorization: 'Bearer ' + sessionStorage.getItem('tgwitness-token')}}).then(r => r.json()).then(j => [j.matched, j.count_exact])""")
            page.goto(base + "/journal/event/%d?ws=default" % newest["seq"])
            page.wait_for_selector("details.journal-json", timeout=30000)
            before = page.evaluate("() => document.querySelectorAll('*').length")
            page.locator("details.journal-json > summary").first.click()
            page.wait_for_timeout(500)
            seen["record"] = page.evaluate("""(before) => { const d = document.querySelector('details.journal-json');
              return {open: d.open, inside: d.querySelector('pre').querySelectorAll('*').length,
                text: (d.querySelector('pre').textContent || '').includes('journal message 300'), added: document.querySelectorAll('*').length - before}; }""", before)
            browser.close()
    except Exception as exc:
        seen["stopped"] = "%s: %s" % (type(exc).__name__, str(exc).splitlines()[0][:200])
    finally:
        server.should_exit = True
        time.sleep(2)
    requests = seen.get("requests") or []
    lists = [query for query in requests if query.get("limit") != "1"]
    counts = [query for query in requests if query.get("limit") == "1" and query.get("include_count") == "true"]
    page = seen.get("page") or {}
    check("the journal asks for its first 50 records without counting them and counts the matches in a separate request; "
          "the page keeps under 2,000 elements",
          lists and lists[0].get("limit") == "50" and lists[0].get("include_count", "false") == "false" and counts
          and page.get("rows", 99) <= 50 and page.get("nodes", 99999) < 2000 and page.get("counted"),
          {"first rows ms": seen.get("first rows ms"), "page": page, "lists": lists[:2], "counts": counts[:1],
           "stopped": seen.get("stopped")})
    record = seen.get("record") or {}
    check("the original signed record is drawn as one block of text only when opened",
          record.get("open") and record.get("inside", 99) <= 1 and record.get("text") and not errors and "stopped" not in seen,
          {"record": record, "errors": errors, "stopped": seen.get("stopped")})



SHOTS = Path(os.environ.get("TGWITNESS_SHOTS") or tempfile.gettempdir()) / "studio"


INIT = ("sessionStorage.setItem('tgwitness-token', %s);"
        "Object.defineProperty(window, 'showSaveFilePicker', {value: undefined, configurable: true});")


STATE = """() => { const q = s => document.querySelector(s), shown = s => !!q(s) && !q(s).hidden;
  return {steps: [...document.querySelectorAll('#report-form [data-report-step]')].map(b => [b.textContent.trim(), b.dataset.state || '',
      b.getAttribute('aria-current') || '']),
    stages: [...document.querySelectorAll('#exports-stages > li')].map(li => [li.dataset.stage, li.dataset.state, li.querySelector('small')?.textContent || '']),
    label: q('#exports-progress-label')?.textContent || '', bytes: q('#exports-progress-bytes')?.textContent || '',
    studio: shown('#report-form'), downloads: shown('#exports-downloads'), placed: !!q('#report-outcome-body #exports-outcome'),
    outcome: shown('#exports-outcome') || shown('#exports-progress'), page: shown('#report-outcome'),
    result: shown('#exports-result') ? q('#exports-result').textContent : '', verify: q('#exports-verify-command')?.textContent || '',
    verifyText: shown('#exports-verify') ? q('#exports-verify').textContent : '',
    actions: [...document.querySelectorAll('.exports-outcome-actions button, #exports-result button')].filter(b => !b.hidden).map(b => b.textContent),
    retry: q('#exports-retry') ? !q('#exports-retry').hidden : null, stale: shown('#report-outcome-stale'),
    limits: q('#report-limits')?.textContent || '', position: q('#report-step-position')?.textContent || '',
    focus: document.activeElement?.id || (document.activeElement?.textContent || '').trim().slice(0, 60)}; }"""


def until(work, timeout=20, step=0.1):
    deadline, value = time.time() + timeout, None
    while time.time() < deadline:
        value = work()
        if value:
            return value
        time.sleep(step)
    return value


def held_exports():
    import tgwitness.app as application
    original, gate, hold = application.export_file, threading.Event(), {"on": False}

    def held(*args, **kwargs):
        if hold["on"]:
            gate.wait(90)
        return original(*args, **kwargs)
    application.export_file = held
    return gate, hold, lambda: setattr(application, "export_file", original)


def fill_journal(store, count):
    store.set_setting("first_run", {"completed": True, "skipped": False})
    store.set_setting("evidence", {"enabled": False})
    store.set_target(CHAT, "Report chat", "supergroup", True)
    for number in range(1, count + 1):
        store.append("message.new", {"text": "report message %d" % number, "source": "live_update"}, CHAT, number)


def build_record(http, headers, build):
    answer = http.get("/api/export-builds/" + build, headers=headers)
    return answer.json() if answer.status_code == 200 else {"status": answer.status_code}


def export_build_stages(root):
    from tgwitness.access import GrantSettings
    from tgwitness.app import create_app
    root.mkdir()
    app = create_app(data_dir=root)
    gate, hold, restore = held_exports()
    answers, builds = {}, {name: name[0] * 32 for name in ("abcdef")}
    try:
        with Panel(app) as http:
            fill_journal(app.state.store, 30)
            admin = {"Authorization": "Bearer " + app.state.access.vault.token}
            first_token, first_grant = app.state.access.issue(GrantSettings(label="exporter", permissions=["view", "export"],
                                                                             workspaces={"default": None}))
            first = {"Authorization": "Bearer " + app.state.access.login(first_token, "testclient", "")[0]}
            second_token, _ = app.state.access.issue(GrantSettings(label="second exporter", permissions=["view", "export"],
                                                                   workspaces={"default": None}))
            second = {"Authorization": "Bearer " + app.state.access.login(second_token, "testclient", "")[0]}

            def start(name, headers, build, body=None, fmt="html"):
                work = threading.Thread(target=lambda: answers.__setitem__(name, http.post(
                    "/api/export/" + fmt, headers={**headers, "X-TgWitness-Build": build}, json=body or {})), daemon=True)
                work.start()
                return work

            hold["on"] = True
            gate.clear()
            running = start("first", first, builds["a"])
            building = until(lambda: (lambda value: value if value.get("stage") == "building" else None)(
                build_record(http, first, builds["a"])), 30) or {}
            foreign = http.get("/api/export-builds/" + builds["a"], headers=second).status_code
            by_admin = http.get("/api/export-builds/" + builds["a"], headers=admin).status_code
            waiting = start("second", second, builds["b"])
            queued = until(lambda: (lambda value: value if value.get("stage") == "queued" else None)(
                build_record(http, second, builds["b"])), 20) or {}
            hold["on"] = False
            gate.set()
            running.join(90)
            waiting.join(90)
            done = build_record(http, first, builds["a"])
            later = build_record(http, second, builds["b"])
            listed = http.get("/api/exports/history", headers=first)
            history = {item["id"]: item for item in (listed.json()["exports"] if listed.status_code == 200 else [])}
            made = history.get((done.get("export") or {}).get("id"), {})
            check("an export build reports its real server stages, only to the access that started it",
                  [item["stage"] for item in building.get("stages", [])] == ["sealing", "building"]
                  and (building.get("seal") or {}).get("skipped") == "timestamps turned off"
                  and foreign == 404 and by_admin == 404 and getattr(answers.get("first"), "status_code", None) == 200
                  and done.get("stage") == "ready" and made.get("sha256") == done["export"]["sha256"]
                  and done["export"]["bytes"] == made.get("bytes") and done["export"]["kept"] is True,
                  {"building": [item["stage"] for item in building.get("stages", [])], "seal": building.get("seal"),
                   "foreign": foreign, "admin": by_admin, "status": getattr(answers.get("first"), "status_code", None),
                   "done": {key: done.get(key) for key in ("stage", "export", "status")}})
            check("a second export of the workspace shows that it waits for the first, then builds",
                  [item["stage"] for item in queued.get("stages", [])] == ["sealing", "queued"]
                  and [item["stage"] for item in later.get("stages", [])] == ["sealing", "queued", "building", "access", "ready"]
                  and getattr(answers.get("second"), "status_code", None) == 200,
                  {"queued": [item["stage"] for item in queued.get("stages", [])],
                   "later": [item["stage"] for item in later.get("stages", [])],
                   "status": getattr(answers.get("second"), "status_code", None)})

            empty = http.post("/api/export/html", headers={**first, "X-TgWitness-Build": builds["c"]},
                              json={"options": {"selection": {"enabled": True, "chats": [999]}}})
            failed = build_record(http, first, builds["c"])
            again = http.post("/api/export/html", headers={**first, "X-TgWitness-Build": builds["c"]}, json={})
            same = build_record(http, first, builds["c"])
            check("a build that fails keeps its stage, status and reason; its ID cannot be reused to overwrite it",
                  empty.status_code == 409 and failed.get("stage") == "failed" and failed.get("status") == 409
                  and str(failed.get("error", "")).startswith("No records match these choices")
                  and again.status_code == 200 and same.get("stage") == "failed" and same.get("stages") == failed.get("stages"),
                  {"status": empty.status_code, "failed": {key: failed.get(key) for key in ("stage", "status", "error")},
                   "again": again.status_code, "same": same.get("stage")})

            hold["on"] = True
            gate.clear()
            revoked = start("revoked", first, builds["d"])
            seen = until(lambda: (lambda value: value if value.get("stage") == "building" else None)(
                build_record(http, first, builds["d"])), 30) or {}
            app.state.access.change(first_grant["id"], GrantSettings(label="exporter", permissions=["view"],
                                                                     workspaces={"default": None}))
            after = http.get("/api/export-builds/" + builds["d"], headers=first)
            hold["on"] = False
            gate.set()
            revoked.join(90)
            check("when the export permission is withdrawn during a build, its stages are refused to that access",
                  seen.get("stage") == "building" and after.status_code == 403,
                  {"seen": seen.get("stage"), "after": after.status_code, "export": getattr(answers.get("revoked"), "status_code", None)})

            refs = [{"chat": CHAT, "message": number} for number in range(1, 1001)]
            draft = {"selection": {"enabled": True, "messages": refs}, "review_findings": "Ж" * 8000}
            previewed = http.post("/api/report-preview", headers=admin, json=draft)
            saved = http.post("/api/report-options", headers=admin, json=draft)
            built = http.post("/api/export/html", headers={**admin, "X-TgWitness-Build": builds["e"]}, json={"options": draft})
            check("the largest selection Case Board hands over (1,000 messages) with a full examination note previews, saves and builds",
                  previewed.status_code == 200 and previewed.json()["counts"]["selected_records"] == 30
                  and len(previewed.json()["messages_not_found"]) == 970 and saved.status_code == 200 and built.status_code == 200
                  and build_record(http, admin, builds["e"]).get("stage") == "ready",
                  {"preview": previewed.status_code, "save": saved.status_code, "build": built.status_code,
                   "bytes": len(json.dumps(draft))})
    finally:
        gate.set()
        restore()


def start_server(app):
    import uvicorn
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    until(lambda: server.started, 120, 0.2)
    return server, "http://127.0.0.1:%d" % port


def wait_js(page, script, arg=None, timeout=20):
    deadline, value = time.time() + timeout, None
    while time.time() < deadline:
        try:
            value = page.evaluate(script, arg)
        except Exception:
            value = None
        if value:
            return value
        page.wait_for_timeout(120)
    return value


def focus(page, selector):
    return page.evaluate("s => { const el = document.querySelector(s); el?.focus(); return !!el; }", selector)


def pump(page, work, timeout=20):
    deadline, value = time.time() + timeout, None
    while time.time() < deadline:
        value = work()
        if value:
            return value
        page.wait_for_timeout(120)
    return value


def accept(page, timeout=12, keyboard=False):
    if not wait_js(page, "() => !!document.querySelector('dialog.panel-dialog[open]')", timeout=timeout):
        return False
    if keyboard:
        page.keyboard.press("Enter")
    else:
        page.evaluate("() => document.querySelector('dialog.panel-dialog[open] button[type=submit]').click()")
    return True


def state(page):
    try:
        return page.evaluate(STATE)
    except Exception as exc:
        return {"error": str(exc)[:200]}


def open_studio(page, base, workspace="default"):
    page.goto(base + "/exports?ws=%s&tab=settings" % workspace)
    return wait_js(page, "() => !document.getElementById('report-form').hidden && !document.getElementById('report-fields').disabled", timeout=45)


def to_preview(page):
    page.evaluate("() => document.querySelector('#report-form [data-report-step=\"report-preview\"]').click()")
    return wait_js(page, """() => !!document.querySelector('#report-preview-result .report-preview-counts')
      && !document.querySelector('#report-draft-downloads [data-export=pdf]').disabled
      && document.getElementById('report-preview-stale').hidden""", timeout=45)


def hand_over(page, refs):
    page.evaluate("() => navigate('start')")
    wait_js(page, "() => !document.getElementById('view-start').hidden", timeout=20)
    page.evaluate("refs => reportFor(null, null, null, refs)", refs)
    return wait_js(page, "n => document.getElementById('report-selection-messages').value.split('message').length - 1 === n",
                   len(refs), timeout=30)


def press_build(page, fmt="pdf"):
    page.evaluate("f => document.querySelector('#report-draft-downloads [data-export=' + f + ']').click()", fmt)
    return accept(page)


def browser_context(browser, token, width=1280, height=900, mobile=False, scheme="light"):
    context = browser.new_context(viewport={"width": width, "height": height}, is_mobile=mobile, has_touch=mobile,
                                  timezone_id="UTC", locale="en-US", accept_downloads=True, color_scheme=scheme)
    context.set_default_timeout(20000)
    context.add_init_script(INIT % json.dumps(token))
    page = context.new_page()
    errors, polls, downloads = [], [], []
    page.on("pageerror", lambda exc: errors.append(str(exc)[:300]))
    page.on("request", lambda request: polls.append((time.time(), request.url)) if "/api/export-builds/" in request.url else None)
    page.on("download", lambda item: downloads.append(item.suggested_filename))
    return context, page, errors, polls, downloads


def switch_to(page, workspace):
    page.evaluate("id => { const s = document.getElementById('profile-select'); s.value = id; s.dispatchEvent(new Event('change')); }",
                  workspace)
    return wait_js(page, "id => document.getElementById('profile-select').value === id && !document.getElementById('workspace').inert",
                   workspace, timeout=40)


def studio_flow(root):
    from playwright.sync_api import sync_playwright
    from tgwitness.app import create_app
    from tgwitness.verify import fingerprint as key_fingerprint
    import tgwitness.pdf_report as pdf_report
    root.mkdir()
    app = create_app(data_dir=root)
    gate, hold, restore = held_exports()
    server, base = start_server(app)
    fill_journal(app.state.store, 620)
    token = app.state.access.vault.token
    key = key_fingerprint(app.state.vault.public_key)
    call(base, token, "POST", "/api/report-options", {"part_size": 500, "language": "en"})
    status, made = call(base, token, "POST", "/api/profiles", {"label": "Second"})
    other = made.get("id") if status == 200 and isinstance(made, dict) else None
    child = getattr(app.state.profiles.entries.get(other, {}).get("app"), "state", None) if other else None
    if child is not None and hasattr(child, "store"):
        child.store.set_setting("first_run", {"completed": True, "skipped": False})
    seen, errors_all = {}, []
    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            context, page, errors, polls, downloads = browser_context(browser, token)
            opened = open_studio(page, base)
            first = state(page)
            seen["steps"] = first.get("steps")
            check("Report Studio shows the whole sequence as six steps: materials, parameters, preview, build, result and verification",
                  bool(opened) and [step[0] for step in first.get("steps", [])]
                  == ["1 Data", "2 Design & contents", "3 Preview", "4 Build", "5 Result", "6 Verification"]
                  and [step[1] for step in first.get("steps", [])][3:] == ["todo", "todo", "todo"]
                  and first.get("position") == "1 / 6", {"opened": bool(opened), "steps": first.get("steps"), "position": first.get("position")})

            refs = [{"chat": CHAT, "message": number} for number in range(1, 1001)]
            hand_over(page, refs)
            wait_js(page, "() => document.getElementById('report-picked-count').textContent.includes('1,000')", timeout=30)
            previewed = to_preview(page)
            limits = state(page).get("limits", "")
            check("before building, a large selection states its limits: 1,000 chosen messages at most, 380 without a record, "
                  "and a PDF that leaves out a record list above 500 records",
                  bool(previewed) and "Chosen messages: 1,000. Limit per report: 1,000" in limits and "left out: 380" in limits
                  and "PDF record list limit of 500" in limits, {"previewed": bool(previewed), "limits": limits[:400]})

            hold["on"] = True
            gate.clear()
            focus(page, "#report-draft-downloads [data-export=pdf]")
            page.keyboard.press("Enter")
            accepted = accept(page, keyboard=True)
            wait_js(page, "() => document.querySelector('#exports-stages li[data-stage=building][data-state=current]')", timeout=30)
            during = state(page)
            tabbed = []
            for _ in range(3):
                page.keyboard.press("Tab")
                tabbed.append(state(page).get("focus"))
                if tabbed[-1] == "Stop waiting":
                    break
            hold["on"] = False
            gate.set()
            wait_js(page, "() => !!document.getElementById('exports-verify-command')", timeout=60)
            after = state(page)
            entry = ((call(base, token, "GET", "/api/exports/history")[1] or {}).get("exports") or [{}])[0]
            check("a keyboard build stays in Report Studio, moves focus to the build step and shows the server's stages as they happen",
                  accepted and during.get("studio") and not during.get("downloads") and during.get("placed") and during.get("page")
                  and during.get("focus") == "report-outcome-title" and tabbed[-1:] == ["Stop waiting"]
                  and [item[:2] for item in during.get("stages", [])][:4]
                  == [["confirm", "done"], ["sealing", "done"], ["building", "current"], ["transfer", "todo"]]
                  and "timestamps turned off" in during["stages"][1][2]
                  and [step[2] for step in during.get("steps", [])].index("step") == 3 and during.get("position") == "4 / 6",
                  {"accepted": accepted, "studio": during.get("studio"), "downloads": during.get("downloads"), "focus": during.get("focus"),
                   "tab": tabbed, "stages": during.get("stages"), "steps": during.get("steps")})
            check("the finished file is the result step: its SHA-256, size and scope, and the exact verify.py command with this workspace's key",
                  entry.get("sha256", "-") in after.get("result", "") and "1,000 messages" in after.get("result", "")
                  and after.get("verify") == "python verify.py tgwitness-report.pdf --fingerprint " + key
                  and entry.get("sha256", "-") in after.get("verifyText", "")
                  and [step[1] for step in after.get("steps", [])][3:] == ["done", "current", "todo"]
                  and all(item[1] == "done" for item in after.get("stages", [])),
                  {"result": after.get("result", "")[:300], "verify": after.get("verify"), "steps": after.get("steps"),
                   "stages": after.get("stages"), "sha": entry.get("sha256")})

            focus(page, "#report-form [data-report-step=report-outcome][data-report-stage=result]")
            page.keyboard.press("Enter")
            focused = state(page).get("focus")
            reached = None
            for _ in range(25):
                page.keyboard.press("Tab")
                current = state(page).get("focus")
                if current == "Check the copy saved on this server":
                    reached = current
                    page.keyboard.press("Enter")
                    break
            checked = wait_js(page, "() => document.querySelector('#exports-verify [role=status]')?.textContent", timeout=20) or ""
            verified = state(page)
            check("by keyboard alone the result step opens and the saved copy is checked, which marks the verification step",
                  focused == "Result" and reached and checked.startswith("Saved file unchanged (SHA-256)")
                  and [step[1] for step in verified.get("steps", [])][3:] == ["done", "done", "current"],
                  {"focused": focused, "reached": reached, "checked": checked, "steps": verified.get("steps")})

            page.evaluate("() => document.querySelector('#report-form [data-report-step=\"report-data\"]').click()")
            page.evaluate("() => { const box = document.getElementById('report-kind-edited'); box.checked = !box.checked; box.dispatchEvent(new Event('input', {bubbles: true})); }")
            page.evaluate("() => document.querySelector('#report-form [data-report-step=report-outcome][data-report-stage=result]')?.click()")
            changed = state(page)
            check("changing the materials after a build marks the shown file as made with the earlier choices",
                  changed.get("stale") is True and changed.get("result"), {"stale": changed.get("stale"), "result": bool(changed.get("result"))})

            to_preview(page)
            hold["on"] = True
            gate.clear()
            count = len(downloads)
            press_build(page)
            wait_js(page, "() => document.querySelector('#exports-stages li[data-stage=building][data-state=current]')", timeout=30)
            page.evaluate("() => [...document.querySelectorAll('.exports-outcome-actions button')].find(b => b.textContent === 'Stop waiting')?.click()")
            wait_js(page, "() => document.getElementById('exports-progress-label').textContent.startsWith('Stopped')", timeout=10)
            stopped = state(page)
            hold["on"] = False
            gate.set()
            wait_js(page, "() => [...document.querySelectorAll('#exports-result button')].some(b => b.textContent === 'Download the prepared copy')", timeout=60)
            recovered = state(page)
            saved = len(downloads) - count
            page.evaluate("() => [...document.querySelectorAll('#exports-result button')].find(b => b.textContent === 'Download the prepared copy')?.click()")
            accept(page)
            pump(page, lambda: len(downloads) - count >= 1, 20)
            check("stopping the wait leaves the server build running; when it finishes its kept copy is offered and no file was saved meanwhile",
                  stopped.get("label") == "Stopped waiting for this file."
                  and ["building", "current", ""] in [item for item in stopped.get("stages", [])]
                  and "The server finished this file" in recovered.get("label", "") and saved == 0
                  and [step[1] for step in recovered.get("steps", [])][3:5] == ["done", "current"]
                  and len(downloads) - count == 1,
                  {"stopped": stopped.get("label"), "stages": stopped.get("stages"), "recovered": recovered.get("label"),
                   "during": saved, "downloads": downloads[count:]})

            page.route("**/api/export/html**", lambda route: route.fulfill(status=403, content_type="application/json",
                                                                            body=json.dumps({"detail": "This access does not allow this action."})))
            press_build(page, "html")
            wait_js(page, "() => document.getElementById('exports-progress-label').textContent === 'The export was refused.'", timeout=20)
            refused_at = time.time()
            page.wait_for_timeout(3500)
            refused = state(page)
            late_polls = [url for moment, url in polls if moment > refused_at + 0.3]
            page.unroute("**/api/export/html**")
            check("a refused export says so, offers no retry and stops asking the server about that build",
                  refused.get("label") == "The export was refused." and refused.get("retry") is False and not late_polls
                  and "This access does not allow this action." in refused.get("bytes", "")
                  and [step[1] for step in refused.get("steps", [])][3] == "failed" and not refused.get("actions"),
                  {"label": refused.get("label"), "retry": refused.get("retry"), "polls": len(late_polls), "bytes": refused.get("bytes"),
                   "actions": refused.get("actions")})

            def lose(route):
                try:
                    route.fetch(timeout=90000)
                except Exception:
                    pass
                route.abort("connectionreset")
            page.route("**/api/export/pdf**", lose)
            press_build(page)
            wait_js(page, "() => [...document.querySelectorAll('#exports-result button')].some(b => b.textContent === 'Download the prepared copy')", timeout=60)
            lost = state(page)
            page.unroute("**/api/export/pdf**")
            check("after the connection drops while the server builds, the finished file it kept is offered with its result and verification",
                  "The server finished this file" in lost.get("label", "") and lost.get("verify", "").startswith("python verify.py tgwitness-report.pdf")
                  and "after this page stopped waiting" in lost.get("result", "") and lost.get("retry") is False,
                  {"label": lost.get("label"), "result": lost.get("result", "")[:200], "verify": lost.get("verify")})

            original_pdf = pdf_report.report_pdf

            def broken(*args, **kwargs):
                raise RuntimeError("synthetic renderer fault")
            pdf_report.report_pdf = broken
            try:
                page.evaluate("() => document.getElementById('exports-tab-downloads').click()")
                page.evaluate("() => document.querySelector('.evidence-hero [data-export=zip]').click()")
                accept(page)
                wait_js(page, "() => (document.getElementById('exports-verify-command')?.textContent || '')"
                        ".startsWith('python verify.py tgwitness-evidence.zip')", timeout=90)
                partial = state(page)
                page.evaluate("() => [...document.querySelectorAll('#exports-result button')].find(b => b.textContent === 'Build the PDF report on its own')?.click()")
                accept(page)
                wait_js(page, "() => document.getElementById('exports-progress-label').textContent === 'The server could not finish the file.'", timeout=60)
                wait_js(page, "() => !!document.querySelector('#exports-stages li[data-state=failed] small')", timeout=10)
                alone = state(page)
            finally:
                pdf_report.report_pdf = original_pdf
            check("a ZIP whose PDF failed names the file, status and reason, verifies with its command, and offers to build the PDF alone",
                  "report.pdf (generation failed: the renderer stopped with an error)" in partial.get("result", "")
                  and partial.get("verify", "").startswith("python verify.py tgwitness-evidence.zip --fingerprint " + key)
                  and not partial.get("studio") and partial.get("downloads"),
                  {"result": partial.get("result", "")[:500], "verify": partial.get("verify")})
            failed_stage = [item for item in alone.get("stages", []) if item[1] == "failed"]
            check("the PDF built alone shows the stage that failed and the server's error ID",
                  alone.get("label") == "The server could not finish the file." and failed_stage
                  and failed_stage[0][0] == "building" and "Error ID for the panel log" in failed_stage[0][2],
                  {"label": alone.get("label"), "stages": alone.get("stages")})

            open_studio(page, base)
            hand_over(page, refs[:50])
            to_preview(page)
            hold["on"] = True
            gate.clear()
            press_build(page)
            wait_js(page, "() => document.querySelector('#exports-stages li[data-stage=building][data-state=current]')", timeout=30)
            switched = switch_to(page, other) if other else False
            page.wait_for_timeout(1500)
            in_b = state(page)
            switch_polls = len(polls)
            hold["on"] = False
            gate.set()
            page.wait_for_timeout(4000)
            still_b = state(page)
            b_polls = len(polls) - switch_polls
            back = switch_to(page, "default")
            if back:
                page.evaluate("() => navigate('evidence')")
                wait_js(page, "() => !document.getElementById('view-evidence').hidden", timeout=20)
                page.evaluate("() => document.getElementById('exports-tab-settings').click()")
            wait_js(page, "() => [...document.querySelectorAll('#exports-result button')].some(b => b.textContent === 'Download the prepared copy')", timeout=40)
            in_a = state(page)
            check("a build started in workspace A never shows in workspace B, and returning to A offers the file the server finished",
                  bool(switched) and not in_b.get("outcome") and not still_b.get("outcome") and not still_b.get("result")
                  and [step[1] for step in still_b.get("steps", [])][3:] == ["todo", "todo", "todo"] and b_polls == 0
                  and "The server finished this file" in in_a.get("label", "") and in_a.get("verify"),
                  {"switched": bool(switched), "b": {k: in_b.get(k) for k in ("outcome", "label", "steps")},
                   "later": {k: still_b.get(k) for k in ("outcome", "result")}, "b_polls": b_polls, "a": in_a.get("label")})

            to_preview(page)
            hold["on"] = True
            gate.clear()
            press_build(page)
            wait_js(page, "() => document.querySelector('#exports-stages li[data-stage=building][data-state=current]')", timeout=30)
            page.reload()
            wait_js(page, "() => document.querySelector('#exports-stages li[data-stage=building][data-state=current]')", timeout=45)
            reloaded = state(page)
            hold["on"] = False
            gate.set()
            wait_js(page, "() => [...document.querySelectorAll('#exports-result button')].some(b => b.textContent === 'Download the prepared copy')", timeout=60)
            finished = state(page)
            check("after a reload during a build, the panel finds the build on the server, follows it and offers the finished file",
                  reloaded.get("label") == "Checking the export started before this page was reloaded…" and reloaded.get("placed")
                  and reloaded.get("page") and "The server finished this file" in finished.get("label", "") and finished.get("verify"),
                  {"label": reloaded.get("label"), "placed": reloaded.get("placed"), "stages": reloaded.get("stages"),
                   "finished": finished.get("label")})
            page.screenshot(path=str(SHOTS / "studio-wide.png"), full_page=False)
            errors_all += errors
            context.close()

            context, page, errors, polls, downloads = browser_context(browser, token)
            bodies = []
            case = "e" * 32
            page.route(lambda url: "/api/board?limit=1" in url, lambda route: route.fulfill(
                status=200, content_type="application/json", body=json.dumps({"collections": [{"id": case, "title": "Case Alpha"}]})))
            page.route("**/api/timeline-export", lambda route: (bodies.append(route.request.post_data_json),
                                                                 route.fulfill(status=200, content_type="application/zip", body=b"PK\x05\x06" + b"\0" * 18)))
            page.goto(base + "/exports?ws=default&tab=downloads")
            wait_js(page, "() => document.querySelectorAll('#timeline-case option').length > 1 && document.querySelectorAll('#timeline-chats option').length > 0", timeout=40)
            before_case = page.evaluate("() => document.getElementById('timeline-case-scope')?.disabled")
            page.evaluate("""c => { document.getElementById('timeline-export').open = true; const chats = document.getElementById('timeline-chats');
              chats.options[0].selected = true; const pick = document.getElementById('timeline-case'); pick.value = c; pick.dispatchEvent(new Event('change'));
              const scope = document.getElementById('timeline-case-scope'); if (scope) { scope.value = 'case_board'; scope.dispatchEvent(new Event('change')); }
              document.querySelector('#timeline-form button[type=submit]').click(); }""", case)
            accept(page)
            pump(page, lambda: bodies, 15)
            sent = bodies[0] if bodies else {}
            check("the timeline export has a Case Board scope control that applies only with a chosen case",
                  before_case is True and sent.get("case_id") == case and sent.get("case_scope") == "case_board",
                  {"disabled_without_case": before_case, "sent": {k: sent.get(k) for k in ("case_id", "case_scope", "chats")}})
            errors_all += errors
            context.close()

            context, page, errors, polls, downloads = browser_context(browser, token, 390, 844, True, "dark")
            open_studio(page, base)
            layout = page.evaluate("""() => { const buttons = [...document.querySelectorAll('#report-form [data-report-step]')].map(b => b.getBoundingClientRect());
              return {count: buttons.length, rows: buttons.length > 3 ? [Math.round(buttons[0].left) === Math.round(buttons[3].left), buttons[3].top > buttons[0].bottom - 1] : [],
                small: buttons.filter(r => r.height < 44 || r.width < 44).length, width: document.documentElement.scrollWidth}; }""")
            to_preview(page)
            press_build(page, "html")
            wait_js(page, "() => !!document.getElementById('exports-verify-command')", timeout=60)
            page.evaluate("() => document.getElementById('exports-verify')?.scrollIntoView({block: 'start'})")
            mobile = page.evaluate("""() => { const form = document.getElementById('report-form'), outcome = document.getElementById('exports-outcome');
              if (!outcome) return {width: document.documentElement.scrollWidth, form: false, wide: ['no outcome'], taps: []};
              const wide = [...outcome.querySelectorAll('*')].filter(el => el.getBoundingClientRect().right > innerWidth + 1).map(el => el.tagName + '.' + el.className).slice(0, 5);
              const taps = [...outcome.querySelectorAll('button')].filter(b => b.offsetParent && b.getBoundingClientRect().height < 44).map(b => b.textContent).slice(0, 5);
              return {width: document.documentElement.scrollWidth, form: form.scrollWidth <= form.clientWidth + 1, wide, taps}; }""")
            page.screenshot(path=str(SHOTS / "studio-390.png"), full_page=False)
            if page.evaluate("() => !!document.getElementById('exports-outcome')"):
                page.locator("#exports-outcome").screenshot(path=str(SHOTS / "outcome-390.png"))
            check("at 390 px the six steps wrap into two rows of 44 px targets and the build, result and verification fit the screen",
                  layout.get("count") == 6 and layout.get("rows") == [True, True] and layout.get("small") == 0
                  and layout.get("width") <= 390 and mobile.get("width") <= 390 and mobile.get("form") and not mobile.get("wide")
                  and not mobile.get("taps"), {"layout": layout, "mobile": mobile})
            errors_all += errors
            context.close()
            browser.close()
    finally:
        gate.set()
        restore()
        server.should_exit = True
        time.sleep(2)
    check("the export flows raise no script errors", not errors_all, errors_all[:3])

SECTION_STYLES = {"services.css", "independent-capture.css", "investigate.css", "workspace-safety.css", "account-import.css",
                  "cloud-capture.css", "cloud-capture-story.css"}
WORKSPACE_FILES = {"services.js", "independent-capture.js", "investigate.js", "account-import.js", "integrations.js",
                   "analysis.js", "media-analysis.js", "webhooks.js", "operations.js", "proxies.js", "fleet.js", "review.js",
                   "live.js"}


def login_weight_and_capture(root, port=18997):
    import uvicorn
    from playwright.sync_api import sync_playwright
    from tgwitness.app import create_app
    root.mkdir()
    app = create_app(data_dir=root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(240):
        if server.started:
            break
        time.sleep(0.5)
    app.state.store.set_setting("first_run", {"completed": True, "skipped": False})
    base, token = "http://127.0.0.1:%d" % port, app.state.access.vault.token
    seen, errors, loaded = {}, [], []
    try:
        with sync_playwright() as play:
            browser = play.chromium.launch()
            page = browser.new_page()
            page.on("pageerror", lambda exc: errors.append(str(exc)[:200]))

            def answered(response):
                try:
                    size = len(response.body())
                except Exception:
                    size = 0
                loaded.append((response.request.resource_type, response.url.split("?")[0][len(base):], size))

            page.on("response", answered)
            page.goto(base + "/", wait_until="networkidle")
            seen["login nodes"] = page.evaluate("() => document.querySelectorAll('*').length")
            seen["login"] = {"requests": len(loaded), "script_kib": round(sum(s for kind, _, s in loaded if kind == "script") / 1024),
                             "capture": [url for _, url, _ in loaded if "cloud-capture" in url and url.endswith(".js")],
                             "views": sorted(url for _, url, _ in loaded if url.startswith("/views/") and url.endswith(".js")),
                             "workspace": sorted(url for _, url, _ in loaded if url.lstrip("/") in WORKSPACE_FILES),
                             "section_styles": sorted(url for kind, url, _ in loaded if kind == "stylesheet"
                                                      and (url.startswith("/views/") or url.lstrip("/") in SECTION_STYLES))}
            page.close()
            page = browser.new_page()
            page.on("pageerror", lambda exc: errors.append(str(exc)[:200]))
            page.add_init_script("sessionStorage.setItem('tgwitness-token', %s)" % json.dumps(token))
            page.goto(base + "/sealed?ws=default")
            page.wait_for_selector("#workspace:not([hidden])", timeout=30000)
            filled = False
            for _ in range(100):
                filled = page.evaluate("() => (document.querySelector('[data-capture-wizard]')?.children.length || 0) > 0")
                if filled:
                    break
                page.wait_for_timeout(200)
            seen["capture view"] = filled
            seen["styles left off"] = page.evaluate("() => document.querySelectorAll('link[data-workspace-style][disabled]').length")
            seen["signed in scripts"] = page.evaluate("""(names) => names.filter(name => [...document.scripts]
              .some(s => new URL(s.src || location.href).pathname === '/' + name)).length""", sorted(WORKSPACE_FILES))
            browser.close()
    except Exception as exc:
        seen["stopped"] = "%s: %s" % (type(exc).__name__, str(exc).splitlines()[0][:200])
    finally:
        server.should_exit = True
        time.sleep(2)
    check("the sign-in screen no longer loads the GitHub Actions capture scripts and their 24-language catalogue; the "
          "capture view loads them when it opens and works",
          (seen.get("login") or {}).get("capture") == [] and seen.get("capture view") is True and not errors
          and "stopped" not in seen, {"seen": seen, "errors": errors})
    check("the sign-in screen holds under 500 elements, under 25 requests and under 300 KiB of scripts; the workspace "
          "markup is added only once the workspace opens",
          (seen.get("login nodes") or 9999) < 500 and (seen.get("login") or {}).get("requests", 999) < 25
          and (seen.get("login") or {}).get("script_kib", 9999) < 300 and seen.get("capture view") is True,
          {"nodes": seen.get("login nodes"), "requests": (seen.get("login") or {}).get("requests"),
           "script_kib": (seen.get("login") or {}).get("script_kib")})
    check("the sign-in screen fetches no section stylesheet; all of them are enabled once the workspace opens",
          (seen.get("login") or {}).get("section_styles") == [] and seen.get("styles left off") == 0,
          {"styles": (seen.get("login") or {}).get("section_styles"), "left off": seen.get("styles left off")})
    check("the sign-in screen loads no section view module and none of the workspace-only scripts; they load once the "
          "workspace opens",
          (seen.get("login") or {}).get("views") == [] and (seen.get("login") or {}).get("workspace") == []
          and seen.get("capture view") is True and seen.get("signed in scripts") == len(WORKSPACE_FILES),
          {"views": (seen.get("login") or {}).get("views"), "requests": (seen.get("login") or {}).get("requests"),
           "script_kib": (seen.get("login") or {}).get("script_kib")})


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
        print("-- settings_chats_summary", flush=True)
        settings_chats_summary(Path(folder) / "settings_chats_summary")
        print("-- settings_activity_marks", flush=True)
        settings_activity_marks(Path(folder) / "settings_activity_marks")
        print("-- settings_protection_split", flush=True)
        settings_protection_split(Path(folder) / "settings_protection_split")
        print("-- domain_details", flush=True)
        domain_details(Path(folder) / "domain_details")
        print("-- telegram_search_paths", flush=True)
        telegram_search_paths(Path(folder) / "telegram_search_paths")
        print("-- news_since_last_visit", flush=True)
        news_since_last_visit(Path(folder) / "news_since_last_visit")
        print("-- busy_workspace_fits", flush=True)
        busy_workspace_fits(Path(folder) / "busy_workspace_fits")
        print("-- first_look_and_account_menu", flush=True)
        first_look_and_account_menu(Path(folder) / "first_look_and_account_menu")
        print("-- chats_retry_target", flush=True)
        chats_retry_target(Path(folder) / "chats_retry_target")
        print("-- gate_and_investigation", flush=True)
        gate_and_investigation(Path(folder) / "gate_and_investigation")
        print("-- tap_targets_and_states", flush=True)
        tap_targets_and_states(Path(folder) / "tap_targets_and_states")
        print("-- watch_language", flush=True)
        watch_language(Path(folder) / "watch_language")
        print("-- watch_analysis", flush=True)
        watch_analysis(Path(folder) / "watch_analysis")
        print("-- home_public_channels", flush=True)
        home_public_channels(Path(folder) / "home_public_channels")
        print("-- watch_state", flush=True)
        watch_state(Path(folder) / "watch_state")
        print("-- watch_search", flush=True)
        watch_search(Path(folder) / "watch_search")
        print("-- watch_witnesses", flush=True)
        watch_witnesses(Path(folder) / "watch_witnesses")
        print("-- journal_first_page", flush=True)
        journal_first_page(Path(folder) / "journal_first_page")
        print("-- export_build_stages", flush=True)
        export_build_stages(Path(folder) / "export_build_stages")
        print("-- studio_flow", flush=True)
        SHOTS.mkdir(parents=True, exist_ok=True)
        studio_flow(Path(folder) / "studio_flow")
        print("-- login_weight_and_capture", flush=True)
        login_weight_and_capture(Path(folder) / "login_weight_and_capture")
        print("-- panel2_ui", flush=True)
        panel2_ui(Path(folder) / "panel2_ui", Path(os.environ.get("TGWITNESS_SHOTS") or Path(folder) / "shots") / "panel2")
    print("FAILED %d" % len(fi.failures) if fi.failures else "ALL PASSED")
    return 1 if fi.failures else 0


if __name__ == "__main__":
    sys.exit(main())
