from typing import Annotated

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import webhooks
from .workers import complete_in_thread

EventID = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class FailureChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_ids: list[EventID] | None = Field(default=None, max_length=1000)
    destination: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    all: bool = False

    @model_validator(mode="after")
    def chosen(self):
        if (self.event_ids is None) == (not self.all):
            raise ValueError("Choose failed deliveries by event ID, or all of them.")
        return self


def register(app, authenticate, workspace_id):
    @app.get("/api/integrations/webhooks", dependencies=[Depends(authenticate)])
    async def overview():
        data = await complete_in_thread(webhooks.overview, app.state.store)
        return {"connections": [webhooks.public(h) for h in app.state.vault.read("webhooks").get("entries", [])], **data}

    @app.post("/api/integrations/webhooks", dependencies=[Depends(authenticate)])
    async def create(body: webhooks.HookSettings):
        try:
            await webhooks.check_destination(body.url, app.state.collector.outside_route())
            async with webhooks.lock(app.state.store):
                return await complete_in_thread(webhooks.create, app.state.store, app.state.vault, body)
        except (ValueError, webhooks.netclient.InternalDestination) as exc:
            raise HTTPException(422, str(exc)) from None

    @app.delete("/api/integrations/webhooks/{hook_id}", dependencies=[Depends(authenticate)])
    async def remove(hook_id: str):
        async with webhooks.lock(app.state.store):
            entries = app.state.vault.read("webhooks").get("entries", [])
            app.state.vault.save("webhooks", {"entries": [h for h in entries if h["id"] != hook_id]})
            await complete_in_thread(webhooks.forget_destination, app.state.store, hook_id)
        return {"removed": True}

    @app.post("/api/integrations/webhooks/{hook_id}/test", dependencies=[Depends(authenticate)])
    async def test(request: Request, hook_id: str):
        try:
            hook = next((h for h in app.state.vault.read("webhooks").get("entries", []) if h["id"] == hook_id), None)
            if hook:
                await webhooks.check_destination(hook["url"], app.state.collector.outside_route())
            result = await webhooks.enqueue_test(app.state.store, app.state.vault, workspace_id, hook_id)
            app.state.alert_wakeup.set()
            return result
        except (ValueError, webhooks.netclient.InternalDestination) as exc:
            raise HTTPException(422, str(exc)) from None

    @app.get("/api/integrations/webhooks/failures", dependencies=[Depends(authenticate)])
    async def failures(destination: str | None = None, limit: int = 50, before: float | None = None):
        if not 1 <= limit <= 500:
            raise HTTPException(422, "Choose 1–500 failed deliveries.")
        return await complete_in_thread(webhooks.failures, app.state.store, destination, limit, before)

    @app.post("/api/integrations/webhooks/failures/retry", dependencies=[Depends(authenticate)])
    async def retry(body: FailureChoice):
        async with webhooks.lock(app.state.store):
            result = await complete_in_thread(webhooks.retry_failures, app.state.store, body.event_ids, body.destination)
        app.state.alert_wakeup.set()
        return result

    @app.post("/api/integrations/webhooks/failures/discard", dependencies=[Depends(authenticate)])
    async def discard(body: FailureChoice):
        async with webhooks.lock(app.state.store):
            return await complete_in_thread(webhooks.discard_failures, app.state.store, body.event_ids, body.destination)
