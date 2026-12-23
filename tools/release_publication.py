"""Assemble a release as a draft and publish it only when it is complete.

notes    prints the changelog section of the version and fails when there is none
draft    writes the checksums and the manifest, uploads every file to a draft and compares what GitHub stored
publish  compares the draft with the recorded files once more and makes it public
"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

REPOSITORY = "phishdestroy/TgWitness"
ROOT = Path(__file__).resolve().parents[1]
PLATFORMS = ("windows-amd64", "linux-x86_64", "macos-arm64")
INVENTORY = "release-files.json"


class PublicationError(ValueError):
    pass


def packages(version):
    return [f"TgWitness-{version}-source.zip", f"TgWitness-{version}-windows-amd64-portable.zip",
            f"tgwitness-{version}-py3-none-any.whl",
            *(f"TgWitness-verifier-{version}-{platform}-all.zip" for platform in PLATFORMS)]


def built_files(version):
    checked = packages(version) + [f"TgWitness-{version}.zip"]
    return checked + [name + ".sha256" for name in checked] + [
        "RELEASE-ACCEPTANCE.json", "provenance.sigstore.json", "sbom.sigstore.json", "sbom.spdx.json"]


def notes(changelog, version):
    sections = re.split(r"(?m)^## ", changelog.replace("\r\n", "\n"))[1:]
    titles = [section.partition("\n")[0].split(" ")[0] for section in sections]
    if titles.count(version) != 1:
        raise PublicationError("docs/CHANGELOG.md needs exactly one section for " + version)
    index = titles.index(version)
    text = sections[index].partition("\n")[2].strip()
    if not text:
        raise PublicationError("The changelog section of " + version + " is empty")
    previous = next((title for title in titles[index + 1:] if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", title)), None)
    if previous:
        text += f"\n\n**Full Changelog**: https://github.com/{REPOSITORY}/compare/v{previous}...v{version}"
    return text + "\n"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def assemble(root, version, revision):
    """Require exactly the built files with matching checksums, then add the checksum list and the manifest."""
    if any(path.is_symlink() or not path.is_file() for path in root.iterdir()):
        raise PublicationError("The release directory may hold regular files only")
    names, expected = {path.name for path in root.iterdir()}, set(built_files(version))
    if names != expected:
        raise PublicationError("Release files differ: missing " + str(sorted(expected - names)) + ", unexpected "
                               + str(sorted(names - expected)))
    for name in expected:
        if name.endswith(".sha256"):
            target = name.removesuffix(".sha256")
            if (root / name).read_text(encoding="ascii").split() != [digest(root / target), target]:
                raise PublicationError("Release checksum mismatch: " + target)
    acceptance = json.loads((root / "RELEASE-ACCEPTANCE.json").read_text(encoding="utf-8"))
    if (acceptance.get("passed") is not True or acceptance.get("version") != version
            or acceptance.get("source_revision") != revision):
        raise PublicationError("The acceptance receipt does not cover this version and revision")
    files = {name: {"sha256": digest(root / name), "bytes": (root / name).stat().st_size} for name in packages(version)}
    (root / "SHA256SUMS.txt").write_text("".join(files[name]["sha256"] + "  " + name + "\n" for name in files),
                                         encoding="ascii", newline="\n")
    manifest = {"schema": "tgwitness-release-v1", "version": version, "source_revision": revision, "files": files}
    (root / "RELEASE-MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="ascii", newline="\n")
    return {path.name: digest(path) for path in sorted(root.iterdir())}


def gh(*arguments):
    try:
        result = subprocess.run(["gh", *arguments], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=900)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PublicationError("GitHub command could not finish: gh " + " ".join(arguments[:2])) from error
    if result.returncode:
        raise PublicationError("GitHub command failed: gh " + " ".join(arguments[:2]) + ": "
                               + result.stderr.decode("utf-8", errors="replace").strip()[-400:])
    return result.stdout


def releases(tag, call=gh):
    pages = json.loads(call("api", "--paginate", "--slurp", "repos/" + REPOSITORY + "/releases?per_page=100"))
    return [release for page in pages for release in page if release.get("tag_name") == tag]


def the_draft(tag, call=gh):
    found = releases(tag, call)
    if any(release.get("draft") is not True for release in found):
        raise PublicationError("Release " + tag + " is already published; use a new version")
    if len(found) > 1:
        raise PublicationError("Several drafts exist for " + tag + "; keep one")
    return found[0] if found else None


def require_files(release, files):
    stored = {asset.get("name"): asset.get("digest") if asset.get("state") == "uploaded" else None
              for asset in release.get("assets") or []}
    expected = {name: "sha256:" + value for name, value in files.items()}
    wrong = sorted(name for name in stored.keys() | expected.keys() if stored.get(name) != expected.get(name))
    if wrong:
        raise PublicationError("The draft does not hold exactly the checked files: " + ", ".join(wrong))


def require_tag(tag, revision, call=gh):
    commit = json.loads(call("api", "repos/" + REPOSITORY + "/commits/refs%2Ftags%2F" + tag)).get("sha")
    if commit != revision:
        raise PublicationError("Tag " + tag + " no longer names the checked commit " + revision)


def draft(root, version, revision, notes_file, call=gh):
    tag, release = "v" + version, the_draft("v" + version, call)
    files = assemble(root, version, revision)
    require_tag(tag, revision, call)
    if release is None:
        call("release", "create", tag, "--repo", REPOSITORY, "--draft", "--verify-tag", "--title", "TgWitness " + version,
             "--notes-file", str(notes_file))
    call("release", "upload", tag, "--repo", REPOSITORY, "--clobber", *(str(root / name) for name in files))
    release = the_draft(tag, call)
    if release is None:
        raise PublicationError("The draft of " + tag + " was not created")
    require_files(release, files)
    return files


def publish(version, revision, files, call=gh):
    tag = "v" + version
    release = the_draft(tag, call)
    if release is None:
        raise PublicationError("There is no draft for " + tag)
    require_files(release, files)
    require_tag(tag, revision, call)
    final = re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) is not None
    call("api", "--method", "PATCH", "repos/" + REPOSITORY + "/releases/" + str(release["id"]), "-F", "draft=false",
         "-F", "prerelease=" + ("false" if final else "true"), "-f", "make_latest=" + ("true" if final else "false"))
    public = releases(tag, call)
    if len(public) != 1 or public[0].get("draft") is not False:
        raise PublicationError("GitHub did not confirm the publication of " + tag)
    require_files(public[0], files)
    return public[0].get("html_url")


def main(arguments):
    try:
        version = os.environ["VERSION"]
        if arguments == ["notes"]:
            sys.stdout.reconfigure(encoding="utf-8", newline="\n")
            sys.stdout.write(notes((ROOT / "docs/CHANGELOG.md").read_text(encoding="utf-8"), version))
        elif arguments == ["draft"]:
            files = draft(Path("dist"), version, os.environ["SOURCE_REVISION"], Path("release-notes.md"))
            Path(INVENTORY).write_text(json.dumps(files, indent=2) + "\n", encoding="utf-8", newline="\n")
            print("The draft holds", len(files), "checked files")
        elif arguments == ["publish"]:
            files = json.loads(Path(INVENTORY).read_text(encoding="utf-8"))
            print("Published", publish(version, os.environ["SOURCE_REVISION"], files))
        else:
            raise PublicationError("Use notes, draft or publish")
    except (OSError, ValueError, KeyError) as error:
        print("Release publication refused: " + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
