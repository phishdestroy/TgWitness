from .. import __version__
from .. import alerts
from .. import assurance
from .. import interactions
from .. import pdf_report
from .. import replica
from .. import secret_module
from .. import tuning
from ..access import AccessControl
from ..account_bulk import AccountBulk
from ..account_export import AccountExport
from ..history_forward import HistoryForward
from ..domain_facts import DomainFacts
from ..link_copies import KINDS as LINK_KINDS, LinkCopies
from ..anchoring import anchor_loop
from ..app import create_app
from ..collector import Collector, storage_busy, storage_failed, unanswered
from ..demo import seed_demo
from ..disclosure import Disclosures
from ..distributed_export import DistributedExport
from ..swarm.bulk_actions import BulkActions
from ..swarm.exports import SwarmExports
from ..evidence import cleanup_exports
from ..evidence import check_journal, check_new_records, retain_checkpoint
from ..export.live_export import repair as repair_live_exports
from ..media.cas import MediaLibrary, library_root, libraries as media_libraries, sharing as media_sharing
from ..obs.flight_recorder import RECORDER
from ..swarm.dashboard import meter
from ..monitoring import capture_settings
from ..operator_bot import OperatorBot
from ..profiles import Profiles
from ..public_channels import FILE_WORKERS, PublicChannels
from ..provenance import run_receipt
from ..scope import scope_settings
from ..security import InstanceLock
from ..security import Vault
from ..storage import Storage, remote_media
from .. import storage_schema
from ..store import Store
from ..workers import complete_in_thread
from contextlib import asynccontextmanager, suppress
from pathlib import Path
import asyncio
import logging
import os
import secrets
import threading
import time

LOG = logging.getLogger("tgwitness.lifecycle")



JOURNAL_CHECK_DELAY = 600
JOURNAL_CHECK_SECONDS = 6 * 3600
NEW_RECORDS_SECONDS = 300
NEW_RECORDS_PAUSE = 5


async def journal_check_loop(store, vault, wakeup):
    full_at = time.monotonic() + JOURNAL_CHECK_DELAY
    while True:
        with suppress(TimeoutError):
            await asyncio.wait_for(wakeup.wait(), min(NEW_RECORDS_SECONDS, max(0, full_at - time.monotonic())))
        wakeup.clear()
        try:
            if time.monotonic() >= full_at:
                full_at = time.monotonic() + JOURNAL_CHECK_SECONDS
                await asyncio.to_thread(check_journal, store, vault)
            while await asyncio.to_thread(check_new_records, store, vault):
                await asyncio.sleep(0)
        except Exception:
            LOG.exception("Background journal check could not run")
        await asyncio.sleep(NEW_RECORDS_PAUSE)

class LifecycleOperations:
    @asynccontextmanager
    async def lifespan(self, app):
        app.state.closing = False
        if self.console:
            self.console.attach()
        instance = InstanceLock(self.root)
        store = None
        resume_task = None
        anchor_task = None
        replica_task = None
        storage_task = links_task = domains_task = operator_bot_task = None
        alert_task = None
        public_tasks = ()
        integrity_task = None
        host_task = address_task = None
        pool_task = None
        collector = None
        journal_ready = False
        profiles = None
        try:
            found = await complete_in_thread(storage_schema.inspect, self.root, __version__,
                                             os.environ.get("TGWITNESS_ALLOW_DOWNGRADE") == "1")
            storage_schema.check_keys(self.root, found)
            vault = Vault(self.root)
            storage_schema.check_identity(found, vault.public_key)
            cleanup_exports(self.root)
            repair_live_exports(self.root)
            threading.Thread(
                target=pdf_report.available, name="pdf-preload", daemon=True
            ).start()
            if self.token_override:
                vault.token = self.token_override

            def open_journal():
                nonlocal store
                store = Store(self.root)
                store.bind(vault)

            await complete_in_thread(open_journal)
            if tuning.value(store, "journal_fast_writes"):
                store.db.execute("PRAGMA synchronous=NORMAL")
            RECORDER.attach()
            if self.allow_profiles:
                RECORDER.root = self.root
            RECORDER.watch(store, self.profile_id)
            meter(store)
            await complete_in_thread(store.verify_since_checkpoint, vault.public_key)
            if self.demo:
                if store.stats()["total"] and (not store.get_setting("demo", False)):
                    raise RuntimeError(
                        "Refusing to mix synthetic data into a real journal."
                    )
                seed_demo(store)
            elif store.get_setting("capture", None) is None:
                policy = capture_settings(store)
                if store.stats()["total"]:
                    for rule in policy["types"].values():
                        rule["enabled"] = True
                store.set_setting("capture", policy)
            if not self.access:
                await complete_in_thread(secret_module.restore, self.root)
            collector = Collector(
                store,
                vault,
                **{"client_factory": self.client_factory}
                if self.client_factory
                else {},
            )
            collector.account_guard = self.account_guard
            collector.proxy_pool = self.shared_pool
            server = self.root if self.allow_profiles else (
                self.root.parent.parent if self.root.parent.name == "profiles" else None)
            choice = media_sharing(store)
            library = library_root(server, self.root, choice)
            collector.media_library = MediaLibrary(library) if library is not None and not self.demo else None
            if collector.media_library is not None:
                sweeps = [MediaLibrary(path) for path in media_libraries(server)] if self.allow_profiles else []
                if choice["mode"] == "workspace":
                    sweeps.append(collector.media_library)
                if sweeps:
                    threading.Thread(target=lambda: [item.sweep() for item in sweeps], name="media-library-sweep",
                                     daemon=True).start()
            app.state.store, app.state.vault, app.state.collector = (
                store,
                vault,
                collector,
            )
            app.state.account_export = AccountExport(collector, store, vault)
            app.state.history_forward = HistoryForward(collector, self.op_lock)
            from ..guided_connection import GuidedConnection

            app.state.connection = GuidedConnection(app, self.profile_id)
            collector.portable_routes = app.state.connection.portable
            if not self.demo:
                try:
                    await app.state.connection.portable.restore()
                except Exception as exc:
                    store.append(
                        "network.tunnel_unavailable", {"error_type": type(exc).__name__}
                    )
                app.state.connection.maintenance = asyncio.create_task(
                    app.state.connection.maintain()
                )
            app.state.disclosures = Disclosures(app.state.account_export, vault)
            app.state.access = self.access or AccessControl(vault, store, self.console)
            self.login_loop = asyncio.get_running_loop()
            app.state.access.session_end_listeners.add(self.end_qr_session)
            from ..network_observer import attach

            app.state.network_observer = attach(app.state.access, collector, self.profile_id)
            if not self.access:

                def workspace_label(pid):
                    registry = getattr(app.state, "profiles", None)
                    if registry and pid in registry.entries:
                        return registry.entries[pid]["label"]
                    if registry and pid in registry.opening:
                        return registry.opening[pid]
                    if pid == "default":
                        return store.get_setting("profile_label", "Main workspace")
                    return next(
                        (
                            p["label"]
                            for p in store.get_setting("profiles", [])
                            if p["id"] == pid
                        ),
                        pid,
                    )

                app.state.access.labels = workspace_label
            store.listeners.append(app.state.access.journal_listener(self.profile_id))
            app.state.local_demo_token = secrets.token_urlsafe(32)
            app.state.run_receipt = run_receipt(store, vault)
            selected = assurance.mode()
            app.state.assurance = None
            if selected and (not self.demo):
                provider = await asyncio.to_thread(assurance.current_provider_record, selected)
                app.state.assurance = {"mode": selected, "provider": provider}
                app.state.run_receipt["host"] = await asyncio.to_thread(
                    assurance.snapshot, selected, provider, detail=True
                )
                quote = await asyncio.to_thread(
                    assurance.start_attestation, selected, app.state.run_receipt
                )
                if quote is not None:
                    app.state.run_receipt["tdx_start"] = quote
            collector.run_id = app.state.run_receipt["run_id"]
            from .. import rollback

            rolled_back = await asyncio.to_thread(rollback.check, store, vault.public_key)
            previous = store.stats()["head"]
            unclean_after = store.unclean_stop()
            process_event = store.append(
                "process.started",
                {
                    "version": __version__,
                    "previous_observation": previous,
                    "run": app.state.run_receipt,
                    "coverage": "No collection while process was offline.",
                },
            )
            app.state.run_event_seq = process_event["seq"]
            if rolled_back:
                with store.transaction():
                    store.append("journal.rolled_back", rolled_back)
                    store.set_setting("journal_rollback", {**rolled_back, "detected_at": process_event["observed_at"]})
                LOG.warning("Journal head #%d does not continue head #%d recorded for this data directory (%s): "
                            "restored from an older copy or replaced", previous["seq"] if previous else 0,
                            rolled_back["remembered"]["seq"], rolled_back["reason"])
            interactions.abandon(store, interactions.RESTART_STOP)
            if unclean_after is not None:
                await complete_in_thread(store.reconcile_saved_media, unclean_after, remote_media(store.root))
            retain_checkpoint(store, vault)
            journal_ready = True
            await complete_in_thread(store.fulltext.start)
            app.state.anchor_wakeup, app.state.anchor_status = (
                asyncio.Event(),
                {"busy": False},
            )
            app.state.replica_wakeup, app.state.replica_status = (
                asyncio.Event(),
                {"busy": False},
            )
            app.state.host_status = {}
            app.state.alert_wakeup = asyncio.Event()
            app.state.storage = Storage(store, vault, collector.outside_route, collector)
            app.state.link_copies = LinkCopies(store, vault, collector.outside_route)
            app.state.domain_facts = DomainFacts(store, collector.outside_route)
            from ..capture_connections import CaptureConnections

            app.state.capture = CaptureConnections(store, vault, collector.outside_route)
            app.state.operator_bot = OperatorBot(app.state)
            app.state.public_channels = PublicChannels(collector)
            integrity_wakeup, loop = asyncio.Event(), asyncio.get_running_loop()
            store.listeners.append(lambda event: loop.is_closed() or loop.call_soon_threadsafe(integrity_wakeup.set))
            integrity_task = asyncio.create_task(journal_check_loop(store, vault, integrity_wakeup))
            if not store.get_setting("demo", False):
                storage_task = asyncio.create_task(app.state.storage.loop())
                links_task = asyncio.create_task(app.state.link_copies.loop())
                store.listeners.append(lambda event: event["kind"] in LINK_KINDS and not loop.is_closed()
                                       and loop.call_soon_threadsafe(app.state.link_copies.wake.set))
                domains_task = asyncio.create_task(app.state.domain_facts.loop())
                store.listeners.append(lambda event: event["kind"] in LINK_KINDS and not loop.is_closed()
                                       and loop.call_soon_threadsafe(app.state.domain_facts.wake.set))
                public_tasks = (asyncio.create_task(app.state.public_channels.loop()),
                                *(asyncio.create_task(app.state.public_channels.files_loop())
                                  for _ in range(FILE_WORKERS)),
                                asyncio.create_task(app.state.public_channels.codes_loop()))
                operator_bot_task = asyncio.create_task(app.state.operator_bot.loop())
                alert_task = asyncio.create_task(
                    alerts.alert_loop(
                        store,
                        vault,
                        collector.outside_route,
                        app.state.alert_wakeup,
                        self.profile_id,
                    )
                )
                anchor_task = asyncio.create_task(
                    anchor_loop(
                        store,
                        collector.outside_route,
                        app.state.anchor_wakeup,
                        app.state.anchor_status,
                        collector.signed_in_devices,
                        lambda: (
                            vault.read("gateway").get("token") and vault.read("gateway")
                        ),
                    )
                )
                replica_task = asyncio.create_task(
                    replica.replica_loop(
                        store,
                        vault,
                        collector.outside_route,
                        app.state.replica_wakeup,
                        app.state.replica_status,
                    )
                )
                if app.state.assurance:
                    host_task = asyncio.create_task(
                        assurance.assurance_loop(
                            store,
                            app.state.assurance["mode"],
                            app.state.assurance["provider"],
                            status=app.state.host_status,
                        )
                    )
                    beacon = (assurance.deployment() or {}).get("beacon")
                    if beacon:
                        address_task = asyncio.create_task(
                            assurance.address_loop(vault, beacon)
                        )
                if self.proxy_pool is None:
                    self.shared_pool.intervals = lambda: {
                        "lists": tuning.value(store, "proxy_lists_minutes") * 60,
                        "probe": tuning.value(store, "proxy_probe_minutes") * 60,
                    }
                    self.shared_pool.outside = collector.outside_route
                    self.shared_pool.catalog.vault = vault
                    self.shared_pool.catalog.changed()
                    pool_task = asyncio.create_task(self.shared_pool.run())

            async def restart():
                async with self.op_lock:
                    if app.state.closing or collector.closing:
                        return
                    await collector.start()

            async def resume():
                # Nothing is chosen, as with public channels alone: there is no observation to resume and no gap to record.
                if scope_settings(store)["mode"] == "selected" and not store.targets(True):
                    return
                try:
                    await restart()
                except Exception as exc:
                    if storage_failed(exc) and not storage_busy(exc):
                        collector.storage_stopped(exc)
                        return
                    collector.phase = (
                        "authorization_required"
                        if collector.authorization_required
                        else "resume_failed"
                    )
                    collector.last_error = type(exc).__name__
                    if app.state.closing:
                        return
                    try:
                        store.append(
                            "coverage.gap",
                            {"reason": "resume_failed", "error_type": type(exc).__name__},
                        )
                    except Exception as write_error:
                        if not storage_failed(write_error):
                            raise
                        collector.storage_stopped(write_error)
                        return
                    if not collector.authorization_required and (
                        not isinstance(exc, ValueError) or unanswered(exc) or collector.account_busy()
                    ):
                        collector.recover("transient", type(exc).__name__, gap_recorded=True)

            collector.restart_observation = restart
            if not store.get_setting("demo", False):
                try:
                    collector.close_interrupted_export("process_ended")
                except Exception:
                    LOG.exception("The end of an interrupted chat export could not be recorded")
            if store.get_setting("resume", False) and (
                not store.get_setting("demo", False)
            ) and not store.get_setting("account_loss", None):
                resume_task = asyncio.create_task(resume())
            if not store.get_setting("demo", False):
                collector.profiling.restore()
            if self.allow_profiles:

                def child_factory(path, **options):
                    return create_app(
                        path,
                        client_factory=self.client_factory,
                        proxy_pool=self.shared_pool,
                        access=app.state.access,
                        profile_id=Path(path).name,
                        **options,
                    )

                profiles = Profiles(app, self.root, child_factory)
                app.state.profiles = profiles
                app.state.access.group_of = profiles.group_of
                await profiles.open()
                app.state.multi_export = DistributedExport(profiles)
                app.state.swarm_exports = SwarmExports(app)
                app.state.swarm_bulk = BulkActions(app)
                app.state.account_bulk = AccountBulk(app, self.root)
                from ..archive_api import startup as start_mcp

                await start_mcp(app)
            yield
        finally:
            app.state.closing = True
            if getattr(app.state, "access", None):
                app.state.access.session_end_listeners.discard(self.end_qr_session)
                if not self.access:
                    try:
                        with app.state.access.lock:
                            app.state.access.save()
                    except Exception:
                        LOG.exception("Panel sessions could not be saved at shutdown")
            if collector:
                collector.closing = True
            interrupted = []

            async def close_step(name, step):
                try:
                    await step()
                except asyncio.CancelledError as exc:
                    interrupted.append(exc)
                except Exception:
                    LOG.exception("%s did not close cleanly at shutdown", name)

            try:
                if self.allow_profiles:
                    from ..archive_api import shutdown as stop_mcp

                    await close_step("MCP", lambda: stop_mcp(app))
                for name in ("media_analysis", "swarm_bulk", "account_bulk", "swarm_exports", "multi_export"):
                    if getattr(app.state, name, None):
                        await close_step(name, getattr(app.state, name).close)
                if profiles:
                    await close_step("connection", app.state.connection.halt)
                    await close_step("workspaces", profiles.close)
                for name in ("disclosures", "history_forward", "account_export"):
                    if getattr(app.state, name, None):
                        await close_step(name, getattr(app.state, name).close)
                check_task = (
                    self.shared_pool.check_task if self.proxy_pool is None else None
                )
                for task in (
                    resume_task,
                    anchor_task,
                    replica_task,
                    alert_task,
                    *public_tasks,
                    integrity_task,
                    host_task,
                    address_task,
                    pool_task,
                    check_task,
                    storage_task,
                    links_task,
                    domains_task,
                    operator_bot_task,
                    getattr(getattr(app.state, "storage", None), "task", None),
                    *self.action_tasks,
                ):
                    if task:
                        task.cancel()
                        await close_step("background task", lambda task=task: asyncio.gather(task, return_exceptions=True))
                if public_tasks:
                    await close_step("public channels", app.state.public_channels.close)
                if collector:
                    await close_step("collector", lambda: collector.stop(shutdown=True))
                if getattr(app.state, "connection", None):
                    await close_step("connection", app.state.connection.close)
                if store and journal_ready:
                    try:
                        store.append("process.stopped", {"reason": "graceful shutdown"})
                        retain_checkpoint(store, vault)
                    except Exception:
                        LOG.exception("The shutdown record could not be written")
            finally:
                from ..network_observer import detach

                try:
                    detach(collector)
                except Exception:
                    LOG.exception("The network observer could not be detached at shutdown")
                try:
                    if store:
                        store.close()
                finally:
                    instance.close()
                    if self.console:
                        self.console.detach()
            if interrupted:
                raise interrupted[0]
