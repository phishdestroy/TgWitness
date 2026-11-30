import asyncio
import re

from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import ai, operations
from .access import Refused, check as access_check
from .analysis import (GENERATION_SETTINGS, Altered, Analysis, Generate, Question, Reanalysis, ReportEdit, compare,
                       prompt, report_from, report_integrity, retrieve, revision_entry, saved_context, seal_revisions,
                       verified_claims, verify_sources)
from .archive import ArchiveQuery, ArchiveReader
from .store import utcnow
from .workers import limited_in_thread


class SaveReport(BaseModel):
    plan_id: str = Field(pattern=r"^[a-f0-9]{32}$")


def register(app, authenticate):
    service = Analysis()
    reads = asyncio.Semaphore(2)

    def reader(request):
        return ArchiveReader(app.state.profiles, request.state.principal)

    def workspace(request, key):
        return reader(request).workspace(ArchiveQuery(tool="list_chats", workspace=key))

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
            return route_view(request, workspace_id, ai.public(workspace(request, workspace_id)))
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
            answer = service.remember(request.state.principal, body, result, config, route)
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
                with operations.running(state, "analysis", plan["workspace"], "AI analysis"):
                    output, generation = await service.provider.complete(state, messages, plan["provider_fingerprint"],
                                                                         plan["route_fingerprint"])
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

    def get_report(request, state, ident):
        if not re.fullmatch(r"[a-f0-9]{32}", ident):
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
        if isinstance(previous, str) and re.fullmatch(r"[a-f0-9]{32}", previous):
            earlier = state.vault.read("analysis-report-" + previous) or None
        if earlier is not None:
            try:
                report_integrity(earlier, state.vault.public_key)
            except Altered:
                raise Altered("The report this re-analysis repeats failed its integrity check.") from None
        return report_integrity(report, state.vault.public_key, earlier)

    @app.post("/api/analysis/reports", dependencies=[Depends(authenticate)])
    async def save(request: Request, body: SaveReport):
        async def write():
            plan = service.plan(body.plan_id, request.state.principal)
            if not plan.get("answer"):
                raise ValueError("Generate and review an answer first.")
            state = workspace(request, plan["workspace"])
            await asyncio.to_thread(verify_sources, reader(request), plan["selected"])
            if plan.get("report_id"):
                return get_report(request, state, plan["report_id"])
            entries = state.store.get_setting("analysis_reports", [])
            if len(entries) >= 100:
                raise ValueError("The workspace report limit has been reached.")
            report = report_from(plan, state.vault, plan.get("messages"))
            state.vault.save("analysis-report-" + report["id"], report)
            entries.append({k: report[k] for k in ("id", "title", "created_at", "owner", "version", "previous", "lineage")})
            state.store.set_setting("analysis_reports", entries)
            plan["report_id"] = report["id"]
            return report
        return await execute(write)

    @app.get("/api/analysis/reports", dependencies=[Depends(authenticate)])
    async def reports(request: Request, workspace_id: str = "default"):
        async def listed():
            state = workspace(request, workspace_id)
            result = []
            for entry in state.store.get_setting("analysis_reports", []):
                try:
                    report = await asyncio.to_thread(get_report, request, state, entry["id"])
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
            return {"reports": result}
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
            if not hasattr(state, "analysis_report_lock"):
                state.analysis_report_lock = asyncio.Lock()
            async with state.analysis_report_lock:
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
            if not hasattr(state, "analysis_report_lock"):
                state.analysis_report_lock = asyncio.Lock()
            await reauthorize(request)
            previous = await asyncio.to_thread(get_report, request, state, report_id)
            plan = saved_context(previous)
            settings = ai.settings(state)
            messages = prompt(plan["question"], plan["selected"], plan["coverage"])
            with operations.running(state, "analysis", workspace_id, "AI analysis"):
                output, generation = await service.provider.complete(state, messages)
            await reauthorize(request)
            await asyncio.to_thread(verify_sources, reader(request), plan["selected"] + plan["coverage"]["events"])
            claims = verified_claims(output, plan["selected"])
            plan.update(owner=request.state.principal.owner, settings={key: settings.get(key) for key in GENERATION_SETTINGS},
                        answer={"claims": claims, "generation": {**generation, "at": utcnow()}})
            async with state.analysis_report_lock:
                entries = state.store.get_setting("analysis_reports", [])
                if len(entries) >= 100:
                    raise ValueError("The workspace report limit has been reached.")
                report = report_from(plan, state.vault, messages, previous)
                state.vault.save("analysis-report-" + report["id"], report)
                entries.append({k: report[k] for k in ("id", "title", "created_at", "owner", "version", "previous",
                                                       "lineage")})
                state.store.set_setting("analysis_reports", entries)
            return report
        return await execute(again)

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
