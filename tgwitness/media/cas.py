"""Content-addressed attachment library: identical saved files of several workspaces share one copy on disk.

A workspace chooses how far its files are shared, its storage trust domain:
- shared: with every workspace of this server, in cas/ of the data directory (the default);
- domain: only with the workspaces that name the same domain, in cas-domains/NAME/;
- workspace: with nobody; identical files of the workspace itself still share one copy, in its own cas-workspace/.
A workspace set up for case evidence uses workspace unless another choice is saved. Changing the choice never
rewrites files by itself; isolate() gives files that share bytes with other workspaces their own copy."""
import hashlib
import logging
import os
import re
import shutil
from contextlib import suppress
from pathlib import Path

DIGEST = re.compile(r"[0-9a-f]{64}")
DOMAIN = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
MODES = ("shared", "domain", "workspace")
SETTING = "media_sharing"
STRICT_GOAL = "evidence"
log = logging.getLogger(__name__)


def goal(store):
    preset = store.get_setting("goal_preset", None) or store.get_setting("setup", None) or {}
    return preset.get("goal") if isinstance(preset, dict) else None


def sharing(store):
    """The workspace's storage trust domain: the saved choice, or the default for its goal."""
    saved = store.get_setting(SETTING, None)
    if isinstance(saved, dict) and saved.get("mode") in MODES and (
            saved["mode"] != "domain" or DOMAIN.fullmatch(str(saved.get("domain") or ""))):
        return {"mode": saved["mode"], "domain": saved.get("domain") if saved["mode"] == "domain" else None,
                "chosen": True}
    return {"mode": "workspace" if goal(store) == STRICT_GOAL else "shared", "domain": None, "chosen": False}


def choose(store, mode, domain=None):
    if mode not in MODES:
        raise ValueError("Choose shared, domain or workspace storage.")
    if mode == "domain" and not DOMAIN.fullmatch(str(domain or "")):
        raise ValueError("Name the domain with lowercase letters, digits and hyphens, at most 40 characters.")
    store.set_setting(SETTING, {"mode": mode, **({"domain": domain} if mode == "domain" else {})})
    return sharing(store)


def library_root(server_root, workspace_root, choice):
    """Where the workspace's shared copies live, or None when this copy of TgWitness has no server data directory."""
    if choice["mode"] == "workspace":
        return Path(workspace_root) / "cas-workspace"
    if server_root is None:
        return None
    if choice["mode"] == "domain":
        return Path(server_root) / "cas-domains" / choice["domain"]
    return Path(server_root) / "cas"


def libraries(server_root):
    """Every shared library of the server data directory: the common one and each domain's."""
    server_root = Path(server_root)
    found = [server_root / "cas"]
    domains = server_root / "cas-domains"
    if domains.is_dir() and not linked(domains):
        found += [path for path in sorted(domains.iterdir()) if path.is_dir() and not linked(path)
                  and DOMAIN.fullmatch(path.name)]
    return found


def files(media_root):
    media_root = Path(media_root)
    if not media_root.is_dir() or linked(media_root):
        return
    for path in sorted(media_root.iterdir()):
        if DIGEST.fullmatch(path.name) and not linked(path) and path.is_file():
            yield path


def usage(media_root):
    """Disk use of a workspace's saved files: their total size, the size of distinct copies on disk, and how much of it
    shares its bytes with a library or another workspace (hard links)."""
    logical = physical = shared = shared_bytes = count = 0
    seen = set()
    for path in files(media_root):
        with suppress(OSError):
            info = path.stat()
            count += 1
            logical += info.st_size
            if (info.st_dev, info.st_ino) not in seen:
                seen.add((info.st_dev, info.st_ino))
                physical += info.st_size
            if info.st_nlink > 1:
                shared += 1
                shared_bytes += info.st_size
    return {"files": count, "logical_bytes": logical, "physical_bytes": physical, "shared_files": shared,
            "shared_bytes": shared_bytes, "own_bytes": physical - shared_bytes}


def isolate(media_root, progress=None):
    """Gives every saved file that shares its bytes with another file its own copy. Each copy is written beside the
    file, synced and hashed again before it replaces the file in one step, so a stop leaves either form intact."""
    isolated = isolated_bytes = 0
    damaged = []
    for path in files(media_root):
        try:
            info = path.stat()
            if info.st_nlink < 2:
                continue
            temporary = path.with_name(path.name + ".isolating")
            temporary.unlink(missing_ok=True)
            with open(path, "rb") as source, open(temporary, "xb") as target:
                shutil.copyfileobj(source, target, 1024 * 1024)
                target.flush()
                os.fsync(target.fileno())
            if digest_of(temporary) != path.name:
                temporary.unlink(missing_ok=True)
                damaged.append(path.name)
                continue
            os.replace(temporary, path)
            isolated, isolated_bytes = isolated + 1, isolated_bytes + info.st_size
            if progress:
                progress(isolated)
        except OSError as exc:
            log.warning("A saved file kept its shared copy: %s", type(exc).__name__)
    return {"isolated": isolated, "isolated_bytes": isolated_bytes, "damaged": damaged}


def digest_of(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def linked(path):
    return path.is_symlink() or bool(getattr(path, "is_junction", lambda: False)())


class MediaLibrary:
    def __init__(self, root):
        self.root = Path(root)

    def shared(self, digest):
        return self.root / digest[:2] / digest

    def adopt(self, path, digest):
        path = Path(path)
        if not DIGEST.fullmatch(digest) or linked(path) or not path.is_file() or linked(self.root):
            return "skipped"
        shared = self.shared(digest)
        for _ in range(2):
            try:
                if shared.exists():
                    if linked(shared) or os.path.samefile(shared, path):
                        return "kept"
                    if shared.stat().st_size != path.stat().st_size or digest_of(shared) != digest:
                        return "kept"
                    temporary = path.with_name(path.name + ".shared")
                    temporary.unlink(missing_ok=True)
                    os.link(shared, temporary)
                    os.replace(temporary, path)
                    return "joined"
                shared.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                os.link(path, shared)
                return "shared"
            except FileExistsError:
                continue
            except OSError as exc:
                log.info("Attachment kept as a separate copy: %s", type(exc).__name__)
                return "kept"
        return "kept"

    def join(self, media_root):
        """Offers every saved file of a workspace to this library, as adopt() does for a newly saved file."""
        outcome = {}
        for path in files(media_root):
            result = self.adopt(path, path.name)
            outcome[result] = outcome.get(result, 0) + 1
        return outcome

    def scrub(self):
        """Hashes every copy in the library again. A copy whose bytes no longer match its name is reported with the
        number of files that share it; it is neither removed nor linked to again (adopt() hashes before linking)."""
        objects = size = 0
        corrupt = []
        if not self.root.is_dir() or linked(self.root):
            return {"objects": 0, "bytes": 0, "corrupt": []}
        for folder in sorted(self.root.iterdir()):
            if linked(folder) or not folder.is_dir():
                continue
            for path in sorted(folder.iterdir()):
                if not DIGEST.fullmatch(path.name) or linked(path):
                    continue
                with suppress(OSError):
                    info = path.stat()
                    objects, size = objects + 1, size + info.st_size
                    if digest_of(path) != path.name:
                        corrupt.append({"sha256": path.name, "bytes": info.st_size, "links": info.st_nlink - 1})
        if corrupt:
            log.warning("Shared attachment library: %s copies no longer match their SHA-256", len(corrupt))
        return {"objects": objects, "bytes": size, "corrupt": corrupt}

    def sweep(self):
        removed = freed = 0
        if not self.root.is_dir() or linked(self.root):
            return removed, freed
        for folder in self.root.iterdir():
            if linked(folder) or not folder.is_dir():
                continue
            for path in folder.iterdir():
                with suppress(OSError):
                    info = path.stat(follow_symlinks=False)
                    if DIGEST.fullmatch(path.name) and info.st_nlink == 1 and not linked(path):
                        path.unlink()
                        removed, freed = removed + 1, freed + info.st_size
        if removed:
            log.info("Shared attachment library: %s unused copies removed, %s bytes freed", removed, freed)
        return removed, freed
