from .. import __version__
from .. import alerts
from .. import assurance
from .. import interactions
from .. import modes
from .. import pdf_report
from .. import replica
from .. import secret_module
from .. import tuning
from ..access import AccessControl
from ..account_bulk import AccountBulk
from ..account_export import AccountExport
from ..history_forward import HistoryForward
from ..anchoring import anchor_loop
from ..app import create_app
from ..collector import Collector, storage_failed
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
from ..provenance import run_receipt
from ..security import InstanceLock
from ..security import Vault
from ..storage import Storage, remote_media
from ..store import Store
from ..store import version_key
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
        storage_task = operator_bot_task = None
        alert_task = None
        integrity_task = None
        host_task = address_task = None
        pool_task = None
        collector = None
        journal_ready = False
        profiles = None
        try:
            cleanup_exports(self.root)
            repair_live_exports(self.root)
            threading.Thread(
                target=pdf_report.available, name="pdf-preload", daemon=True
            ).start()
            vault = Vault(self.root)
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
            await complete_in_thread(modes.migrate, store)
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
            last_version = store.last_software_version()
            if (last_version and version_key(last_version) > version_key(__version__)
                    and os.environ.get("TGWITNESS_ALLOW_DOWNGRADE") != "1"):
                raise RuntimeError(
                    "This journal was last opened by TgWitness " + last_version + ", newer than this "
                    + __version__ + ". Start " + last_version + " or newer. To go back on purpose, restore the "
                    "backup made before the update (tgwitness backup), or set TGWITNESS_ALLOW_DOWNGRADE=1 for this start.")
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
            app.state.storage = Storage(store, vault, collector.outside_route)
            from ..capture_connections import CaptureConnections

            app.state.capture = CaptureConnections(store, vault, collector.outside_route)
            app.state.operator_bot = OperatorBot(app.state)
            integrity_wakeup, loop = asyncio.Event(), asyncio.get_running_loop()
            store.listeners.append(lambda event: loop.is_closed() or loop.call_soon_threadsafe(integrity_wakeup.set))
            integrity_task = asyncio.create_task(journal_check_loop(store, vault, integrity_wakeup))
            if not store.get_setting("demo", False):
                storage_task = asyncio.create_task(app.state.storage.loop())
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

            async def resume():
                try:
                    async with self.op_lock:
                        await collector.start()
                except Exception as exc:
                    if storage_failed(exc):
                        collector.storage_stopped(exc)
                        return
                    collector.phase = (
                        "authorization_required"
                        if collector.authorization_required
                        else "resume_failed"
                    )
                    collector.last_error = type(exc).__name__
                    try:
                        store.append(
                            "coverage.gap",
                            {"reason": "resume_failed", "error_type": type(exc).__name__},
                        )
                    except Exception as write_error:
                        if not storage_failed(write_error):
                            raise
                        collector.storage_stopped(write_error)

            collector.restart_observation = resume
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
            try:
                if self.allow_profiles:
                    from ..archive_api import shutdown as stop_mcp

                    await stop_mcp(app)
                if getattr(app.state, "media_analysis", None):
                    await app.state.media_analysis.close()
                if getattr(app.state, "swarm_bulk", None):
                    await app.state.swarm_bulk.close()
                if getattr(app.state, "account_bulk", None):
                    await app.state.account_bulk.close()
                if getattr(app.state, "swarm_exports", None):
                    await app.state.swarm_exports.close()
                if getattr(app.state, "multi_export", None):
                    await app.state.multi_export.close()
                if profiles:
                    await app.state.connection.halt()
                    await profiles.close()
                if getattr(app.state, "disclosures", None):
                    await app.state.disclosures.close()
                if getattr(app.state, "history_forward", None):
                    await app.state.history_forward.close()
                if getattr(app.state, "account_export", None):
                    await app.state.account_export.close()
                check_task = (
                    self.shared_pool.check_task if self.proxy_pool is None else None
                )
                for task in (
                    resume_task,
                    anchor_task,
                    replica_task,
                    alert_task,
                    integrity_task,
                    host_task,
                    address_task,
                    pool_task,
                    check_task,
                    storage_task,
                    operator_bot_task,
                    getattr(getattr(app.state, "storage", None), "task", None),
                    *self.action_tasks,
                ):
                    if task:
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                if collector:
                    await collector.stop(shutdown=True)
                if getattr(app.state, "connection", None):
                    await app.state.connection.close()
                if store and journal_ready:
                    store.append("process.stopped", {"reason": "graceful shutdown"})
                    retain_checkpoint(store, vault)
            finally:
                from ..network_observer import detach

                detach(collector)
                if store:
                    store.close()
                instance.close()
                if self.console:
                    self.console.detach()
