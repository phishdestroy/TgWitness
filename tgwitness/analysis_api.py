import asyncio
import hashlib
import hmac
import os
import re
import secrets

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import ai, operations
from .access import Refused, check as access_check
from .analysis import (GENERATION_SETTINGS, Altered, Analysis, Generate, Question, Reanalysis, ReportEdit, compare,
                       prompt, report_from, report_integrity, retrieve, revision_entry, saved_context, seal_revisions,
                       verified_claims, verify_sources)
from .archive import ArchiveQuery, ArchiveReader
from .security import VaultUnreadable
from .store import utcnow
from .verifier.analysis import analysis_digest
from .workers import limited_in_thread

LIMIT = 100
LIMIT_TEXT = "The workspace report limit has been reached. Archive or delete reports you no longer need."
FIELDS = ("id", "title", "created_at", "owner", "version", "previous", "lineage")
IDENT = re.compile(r"[a-f0-9]{32}")


class SaveReport(BaseModel):
    plan_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    workspace: str = "default"


def status(entry):
    return entry.get("state", "visible")


def entry_of(entries, ident):
    return next((entry for entry in entries if entry.get("id") == ident), None)


def active(entries):
    return sum(status(entry) in ("visible", "pending") for entry in entries)


def sealed_digest(report):
    seal = report.get("seal")
    return analysis_digest(seal["statement"]) if isinstance(seal, dict) else report.get("manifest_sha256")


def epoch(state):
    if not hasattr(state, "analysis_epoch"):
        state.analysis_epoch = secrets.token_hex(8)
    return state.analysis_epoch


def report_lock(state):
    if not hasattr(state, "analysis_report_lock"):
        state.analysis_report_lock = asyncio.Lock()
    return state.analysis_report_lock


def artifact(state, ident):
    return state.vault.root / ("analysis-report-" + ident + ".enc")


def quarantine(state, ident):
    path = artifact(state, ident)
    if path.exists():
        os.replace(path, path.with_name("analysis-quarantine-" + ident + ".enc"))


def register(app, authenticate):
    service = Analysis()
    reads = asyncio.Semaphore(2)
    keyring = secrets.token_bytes(32)

    def reader(request):
        return ArchiveReader(app.state.profiles, request.state.principal)

    def workspace(request, key):
        return reader(request).workspace(ArchiveQuery(tool="list_chats", workspace=key))

    def settings_revision(state):
        mark = ai.fingerprint(ai.settings(state)) + ai.route_fingerprint(state.collector.outside_route())
        return hmac.new(keyring, mark.encode(), hashlib.sha256).hexdigest()

    def route_view(request, key, value):
        from .operator_privacy import connection_details, hide_addresses
        principal = request.state.principal
        if connection_details(principal, principal.chats(key)):
            return value
        return {**value, "route_host": "", "route_port": None, "route_error": hide_addresses(value.get("route_error") or "")}

    async def reauthorize(request):
        token = request.headers.get("authorization", "").partition(" ")[2]
        who = app.state.access.resolve(token, request.client.host if request.client else "unknown")
        if who is None:
            raise Refused("This access is no longer available.")
        await authenticate(request, who)
        request.state.principal = who

    async def execute(function, *args):
        try:
            return await function(*args)
        except Refused as exc:
            raise HTTPException(403, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        except TimeoutError:
            raise HTTPException(504, "The operation timed out. Narrow the selection or retry.") from None
        except OSError:
            raise HTTPException(502, "The configured processing service could not be reached.") from None
        except ai.netclient.RouteError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.get("/api/analysis/provider", dependencies=[Depends(authenticate)])
    async def provider(request: Request, workspace_id: str = "default"):
        try:
            state = workspace(request, workspace_id)
            return route_view(request, workspace_id, {**ai.public(state), "settings_revision": settings_revision(state)})
        except Refused as exc:
            raise HTTPException(403, str(exc)) from None

    @app.post("/api/analysis/provider", dependencies=[Depends(authenticate)])
    async def configure(request: Request, body: ai.ProviderSettings, workspace_id: str = "default"):
        if not request.state.principal.admin:
            raise HTTPException(403, "Only the main administrator can configure AI.")
        return ai.configure(workspace(request, workspace_id), body)

    @app.post("/api/analysis/provider/test", dependencies=[Depends(authenticate)])
    async def connection(request: Request, workspace_id: str = "default"):
        if not request.state.principal.admin:
            raise HTTPException(403, "Only the main administrator can configure AI.")
        async def test():
            state = workspace(request, workspace_id)
            _, generation = await service.provider.complete(state, [
                {"role": "system", "content": 'Return JSON {"ok":true}.'},
                {"role": "user", "content": "Synthetic connection check. No archive data."}])
            return {"ok": True, "messages_read": 0, "generation": generation}
        return await execute(test)

    @app.post("/api/analysis/preview", dependencies=[Depends(authenticate)])
    async def preview(request: Request, body: Question):
        async def search():
            scoped = reader(request)
            state = workspace(request, body.workspace)
            config = ai.settings(state)
            route = state.collector.outside_route()
            async with asyncio.timeout(10):
                result = await limited_in_thread(reads, retrieve, scoped, body, config["context_chars"])
            answer = service.remember(request.state.principal, body, result, config, route, epoch(state))
            return {**answer, "provider": route_view(request, body.workspace, answer["provider"])}
        return await execute(search)

    @app.post("/api/analysis/context", dependencies=[Depends(authenticate)])
    async def context(request: Request, body: ArchiveQuery):
        async def read_context():
            if body.tool not in ("get_message_context", "get_message_versions"):
                raise ValueError("Choose message context or saved versions.")
            async with asyncio.timeout(8):
                return await limited_in_thread(reads, reader(request).read, body)
        return await execute(read_context)

    @app.post("/api/analysis/context-export", dependencies=[Depends(authenticate)])
    async def context_export(request: Request, body: Generate):
        async def build():
            from .research_export import package
            plan = service.plan(body.plan_id, request.state.principal)
            selected = [s for s in plan["sources"] if s["id"] in body.source_ids]
            if set(body.source_ids) != {s["id"] for s in selected}:
                raise ValueError("Select only sources from this preview.")
            await reauthorize(request)
            await asyncio.to_thread(verify_sources, reader(request), selected + plan["coverage"]["events"])
            await reauthorize(request)
            current = workspace(request, plan["workspace"])
            for source in selected + plan['coverage']['events']:
                ref = source['source']
                access_check(request.state.principal, ref['workspace'],
                             ('export', 'path' if ref['chat_id'] is not None else None),
                             {'chat_id': ref['chat_id']})
            from .downloads import TemporaryDownload, build_file
            try:
                path = await build_file(lambda: package(plan, selected, current.vault,
                                                        current.store.root / "temporary-exports"))
            except OSError:
                raise ValueError("The research context could not be written. Free disk space, then try again.") from None
            return TemporaryDownload(path, filename="tgwitness-research-context.zip", media_type="application/zip")
        return await execute(build)

    @app.post("/api/analysis/generate", dependencies=[Depends(authenticate)])
    async def generate(request: Request, body: Generate):
        async def answer():
            if not body.consent:
                raise ValueError("Review and explicitly approve the selected data before processing.")
            plan = service.plan(body.plan_id, request.state.principal)
            if plan.get("generating") or plan.get("answer"):
                raise ValueError("This preview has already been submitted. Search again for a new request.")
            selected = [s for s in plan["sources"] if s["id"] in body.source_ids]
            if set(body.source_ids) != {s["id"] for s in selected}:
                raise ValueError("Select only sources from this preview.")
            plan["generating"] = True
            try:
                await reauthorize(request)
                await asyncio.to_thread(verify_sources, reader(request), selected + plan["coverage"]["events"])
                state = workspace(request, plan["workspace"])
                settings = ai.settings(state)
                messages = prompt(plan["question"], selected, plan["coverage"])

                async def recheck():
                    await reauthorize(request)
                    if (service.plan(body.plan_id, request.state.principal) is not plan
                            or epoch(workspace(request, plan["workspace"])) != plan.get("workspace_epoch")):
                        raise Refused("This workspace changed while the request waited. Search again.")
                    await asyncio.to_thread(verify_sources, reader(request), selected + plan["coverage"]["events"])
                with operations.running(state, "analysis", plan["workspace"], "AI analysis"):
                    output, generation = await service.provider.complete(state, messages, plan["provider_fingerprint"],
                                                                         plan["route_fingerprint"], recheck)
                await reauthorize(request)
                await asyncio.to_thread(verify_sources, reader(request), selected + plan["coverage"]["events"])
                claims = verified_claims(output, selected)
                plan["selected"], plan["messages"] = selected, messages
                plan["settings"] = {key: settings.get(key) for key in GENERATION_SETTINGS}
                plan["answer"] = {"claims": claims, "generation": {**generation, "at": utcnow()},
                                  "not_found": not bool(claims), "sources": selected, "coverage": plan["coverage"]}
                return plan["answer"]
            finally:
                plan["generating"] = False
        return await execute(answer)

    def get_report(request, state, ident, entries=None):
        if not IDENT.fullmatch(ident):
            raise Refused("Report is unavailable.")
        entry = entry_of(state.store.get_setting("analysis_reports", []) if entries is None else entries, ident)
        if entry is None or status(entry) not in ("visible", "archived"):
            raise Refused("Report is unavailable.")
        report = state.vault.read("analysis-report-" + ident)
        if not report or (report["owner"] != request.state.principal.owner and not request.state.principal.admin):
            raise Refused("Report is unavailable.")
        integrity(state, report)
        verify_sources(reader(request), report["sources"] + report["coverage"]["events"])
        return report

    def integrity(state, report):
        previous = report.get("previous")
        earlier = None
        if isinstance(previous, str) and IDENT.fullmatch(previous):
            earlier = state.vault.read("analysis-report-" + previous) or None
        if earlier is not None:
            try:
                report_integrity(earlier, state.vault.public_key)
            except Altered:
                raise Altered("The report this re-analysis repeats failed its integrity check.") from None
        result = report_integrity(report, state.vault.public_key, earlier)
        removed = earlier is None and result.get("reanalysis") and entry_of(
            state.store.get_setting("analysis_reports", []), previous)
        if removed and status(removed) == "deleted":
            stated = ((report.get("seal") or {}).get("statement") or {}).get("previous_seal_sha256")
            result["reanalysis"].update(deleted_at=removed.get("deleted_at"),
                                        recorded_seal=bool(stated) and stated == removed.get("seal_sha256"))
        return result

    def recover(state):
        entries, changed = state.store.get_setting("analysis_reports", []), False
        for entry in entries:
            if status(entry) == "deleted":
                artifact(state, entry["id"]).unlink(missing_ok=True)
            if status(entry) != "pending":
                continue
            try:
                report = state.vault.read("analysis-report-" + entry["id"])
                intact = report.get("id") == entry["id"] and sealed_digest(report) == entry.get("seal_sha256")
                if intact:
                    integrity(state, report)
            except (Altered, VaultUnreadable):
                intact = False
            entry["state"] = "visible" if intact else "failed"
            if not intact:
                quarantine(state, entry["id"])
            changed = True
        known = {entry.get("id") for entry in entries}
        for path in state.vault.root.glob("analysis-report-*.enc"):
            ident = path.name[len("analysis-report-"):-len(".enc")]
            if IDENT.fullmatch(ident) and ident not in known:
                quarantine(state, ident)
        if changed:
            state.store.set_setting("analysis_reports", entries)
        state.analysis_recovered = True

    def existing(state, key, owner):
        return next((entry for entry in state.store.get_setting("analysis_reports", [])
                     if entry.get("request") == key and entry.get("owner") == owner
                     and status(entry) in ("visible", "archived")), None)

    def publish(state, report, key):
        entries = state.store.get_setting("analysis_reports", [])
        if active(entries) >= LIMIT:
            raise ValueError(LIMIT_TEXT)
        entry = {**{k: report[k] for k in FIELDS}, "state": "pending", "request": key, "seal_sha256": sealed_digest(report)}
        entries.append(entry)
        state.store.set_setting("analysis_reports", entries)
        try:
            state.vault.save("analysis-report-" + report["id"], report)
        except BaseException:
            entry["state"] = "failed"
            state.store.set_setting("analysis_reports", entries)
            raise
        entry["state"] = "visible"
        state.store.set_setting("analysis_reports", entries)

    @app.post("/api/analysis/reports", dependencies=[Depends(authenticate)])
    async def save(request: Request, body: SaveReport):
        async def write():
            principal = request.state.principal
            known = service.plans.get(body.plan_id)
            known = known if known and known["owner"] == principal.owner else None
            state = workspace(request, known["workspace"] if known else body.workspace)
            async with report_lock(state):
                await asyncio.to_thread(recover, state)
                found = existing(state, body.plan_id, principal.owner)
                if found is None:
                    plan = service.plan(body.plan_id, principal)
                    if not plan.get("answer"):
                        raise ValueError("Generate and review an answer first.")
                    if epoch(state) != plan.get("workspace_epoch"):
                        raise Refused("This workspace changed after the preview. Search again.")
                    await asyncio.to_thread(verify_sources, reader(request), plan["selected"])
                    report = report_from(plan, state.vault, plan.get("messages"))
                    publish(state, report, body.plan_id)
                    plan["report_id"] = report["id"]
                    return report
            return await asyncio.to_thread(get_report, request, state, found["id"])
        return await execute(write)

    @app.get("/api/analysis/reports", dependencies=[Depends(authenticate)])
    async def reports(request: Request, workspace_id: str = "default"):
        async def listed():
            state = workspace(request, workspace_id)
            principal = request.state.principal
            async with report_lock(state):
                entries = state.store.get_setting("analysis_reports", [])
                if not getattr(state, "analysis_recovered", False) or any(status(e) == "pending" for e in entries):
                    await asyncio.to_thread(recover, state)
                    entries = state.store.get_setting("analysis_reports", [])
            result, archived = [], []
            for entry in entries:
                if status(entry) == "archived" and (entry.get("owner") == principal.owner or principal.admin):
                    archived.append({k: entry.get(k) for k in ("id", "title", "created_at", "version")})
                if status(entry) != "visible":
                    continue
                try:
                    report = await asyncio.to_thread(get_report, request, state, entry["id"], entries)
                    result.append({"id": report["id"], "title": report["title"], "created_at": report["created_at"],
                                   "version": report.get("version", 1), "previous": report.get("previous"),
                                   "model": report["generation"].get("model"),
                                   "review_state": (report.get("review") or {}).get("state", "unreviewed")})
                except Altered as exc:
                    result.append({"id": entry["id"], "title": entry.get("title"), "created_at": entry.get("created_at"),
                                   "version": entry.get("version", 1), "previous": entry.get("previous"), "model": None,
                                   "review_state": None, "integrity": "failed", "error": str(exc)})
                except Refused:
                    pass
            return {"reports": result, "archived": archived, "active": active(entries), "limit": LIMIT}
        return await execute(listed)

    @app.get("/api/analysis/reports/{report_id}", dependencies=[Depends(authenticate)])
    async def report(request: Request, report_id: str, workspace_id: str = "default"):
        async def load():
            return await asyncio.to_thread(get_report, request, workspace(request, workspace_id), report_id)
        return await execute(load)

    @app.patch("/api/analysis/reports/{report_id}", dependencies=[Depends(authenticate)])
    async def edit(request: Request, report_id: str, body: ReportEdit, workspace_id: str = "default"):
        async def revise():
            state = workspace(request, workspace_id)
            async with report_lock(state):
                await reauthorize(request)
                if workspace(request, workspace_id) is not state:
                    raise Refused("This workspace is no longer available.")
                report = await asyncio.to_thread(get_report, request, state, report_id)
                revision = len(report["analyst_revisions"])
                if body.expected_revision is not None and body.expected_revision != revision:
                    raise HTTPException(409, "This report changed. Reopen it before saving your note.")
                if revision >= 100:
                    raise ValueError("The report revision limit has been reached.")
                report["title"] = body.title
                entry = revision_entry(report, body, request.state.principal)
                report["analyst_revisions"].append(entry)
                if body.review_state:
                    report["review"] = {"state": body.review_state, "by": request.state.principal.label, "at": entry["at"]}
                seal_revisions(report, state.vault)
                state.vault.save("analysis-report-" + report_id, report)
                entries = state.store.get_setting("analysis_reports", [])
                listed = entry_of(entries, report_id)
                if listed is not None and listed.get("title") != report["title"]:
                    listed["title"] = report["title"]
                    state.store.set_setting("analysis_reports", entries)
                return report
        return await execute(revise)

    @app.post("/api/analysis/reports/{report_id}/reanalyze", dependencies=[Depends(authenticate)])
    async def reanalyze(request: Request, report_id: str, body: Reanalysis, workspace_id: str = "default"):
        """Sends the saved context of a report, unchanged, to the model configured now and saves the answer as a new
        version that names the report it repeats. The earlier report is not changed."""
        async def again():
            if not body.consent:
                raise ValueError("Review and explicitly approve the selected data before processing.")
            state = workspace(request, workspace_id)
            owner, opened, key = request.state.principal.owner, epoch(state), body.request_id or secrets.token_hex(16)
            async with report_lock(state):
                await asyncio.to_thread(recover, state)
                found = existing(state, key, owner)
            if found is not None:
                return await asyncio.to_thread(get_report, request, state, found["id"])
            if not hasattr(state, "analysis_requests"):
                state.analysis_requests = set()
            running = state.analysis_requests
            if key in running:
                raise HTTPException(409, "This re-analysis is still running. Refresh the report list in a moment.")
            running.add(key)
            try:
                await reauthorize(request)
                previous = await asyncio.to_thread(get_report, request, state, report_id)
                plan = saved_context(previous)
                if body.settings_revision != settings_revision(state):
                    raise ValueError("AI settings changed. Review the model and route again, then confirm.")
                settings = ai.settings(state)
                expected, route = ai.fingerprint(settings), ai.route_fingerprint(state.collector.outside_route())
                messages = prompt(plan["question"], plan["selected"], plan["coverage"])

                async def recheck():
                    await reauthorize(request)
                    if epoch(workspace(request, workspace_id)) != opened:
                        raise Refused("This workspace changed while the request waited.")
                    await asyncio.to_thread(verify_sources, reader(request), plan["selected"] + plan["coverage"]["events"])
                with operations.running(state, "analysis", workspace_id, "AI analysis"):
                    output, generation = await service.provider.complete(state, messages, expected, route, recheck)
                await reauthorize(request)
                await asyncio.to_thread(verify_sources, reader(request), plan["selected"] + plan["coverage"]["events"])
                claims = verified_claims(output, plan["selected"])
                plan.update(owner=owner, settings={name: settings.get(name) for name in GENERATION_SETTINGS},
                            answer={"claims": claims, "generation": {**generation, "at": utcnow()}})
                async with report_lock(state):
                    if epoch(workspace(request, workspace_id)) != opened:
                        raise Refused("This workspace changed while the request ran.")
                    report = report_from(plan, state.vault, messages, previous)
                    publish(state, report, key)
                return report
            finally:
                running.discard(key)
        return await execute(again)

    async def change(request, report_id, workspace_id, action):
        state = workspace(request, workspace_id)
        async with report_lock(state):
            await reauthorize(request)
            if workspace(request, workspace_id) is not state:
                raise Refused("This workspace is no longer available.")
            await asyncio.to_thread(recover, state)
            principal = request.state.principal
            entries = state.store.get_setting("analysis_reports", [])
            entry = entry_of(entries, report_id) if IDENT.fullmatch(report_id) else None
            allowed = {"archive": ("visible",), "restore": ("archived",), "delete": ("visible", "archived")}[action]
            if entry is None or status(entry) not in allowed or (entry.get("owner") != principal.owner and not principal.admin):
                raise Refused("Report is unavailable.")
            if action == "restore" and active(entries) >= LIMIT:
                raise ValueError(LIMIT_TEXT)
            if action == "delete":
                if not entry.get("seal_sha256"):
                    try:
                        entry["seal_sha256"] = sealed_digest(state.vault.read("analysis-report-" + report_id)) or None
                    except VaultUnreadable:
                        entry["seal_sha256"] = None
                for name in ("title", "request"):
                    entry.pop(name, None)
                entry.update(state="deleted", deleted_at=utcnow(), deleted_by=principal.label)
                state.store.set_setting("analysis_reports", entries)
                artifact(state, report_id).unlink(missing_ok=True)
            else:
                entry["state"] = "archived" if action == "archive" else "visible"
                state.store.set_setting("analysis_reports", entries)
            return {"id": report_id, "state": status(entry), "active": active(entries), "limit": LIMIT}

    @app.post("/api/analysis/reports/{report_id}/archive", dependencies=[Depends(authenticate)])
    async def archive(request: Request, report_id: str, workspace_id: str = "default"):
        return await execute(change, request, report_id, workspace_id, "archive")

    @app.post("/api/analysis/reports/{report_id}/restore", dependencies=[Depends(authenticate)])
    async def restore(request: Request, report_id: str, workspace_id: str = "default"):
        return await execute(change, request, report_id, workspace_id, "restore")

    @app.delete("/api/analysis/reports/{report_id}", dependencies=[Depends(authenticate)])
    async def delete(request: Request, report_id: str, workspace_id: str = "default"):
        return await execute(change, request, report_id, workspace_id, "delete")

    @app.get("/api/analysis/reports/{report_id}/verification", dependencies=[Depends(authenticate)])
    async def verification(request: Request, report_id: str, workspace_id: str = "default"):
        async def checked():
            state = workspace(request, workspace_id)
            report = await asyncio.to_thread(get_report, request, state, report_id)
            return await asyncio.to_thread(integrity, state, report)
        return await execute(checked)

    @app.get("/api/analysis/reports/{report_id}/compare/{other_id}", dependencies=[Depends(authenticate)])
    async def comparison(request: Request, report_id: str, other_id: str, workspace_id: str = "default"):
        async def both():
            state = workspace(request, workspace_id)
            first = await asyncio.to_thread(get_report, request, state, report_id)
            second = await asyncio.to_thread(get_report, request, state, other_id)
            return compare(first, second)
        return await execute(both)

    @app.get("/api/analysis/reports/{report_id}/download", dependencies=[Depends(authenticate)])
    async def download(request: Request, report_id: str, workspace_id: str = "default"):
        async def export():
            report = await asyncio.to_thread(get_report, request, workspace(request, workspace_id), report_id)
            report.pop("owner", None)
            return JSONResponse(report, headers={"Content-Disposition": 'attachment; filename="tgwitness-analysis.json"'})
        return await execute(export)
