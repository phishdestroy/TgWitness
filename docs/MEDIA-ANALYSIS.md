[TgWitness](../README.md) / [Documentation](README.md) · [Investigation](INVESTIGATION.md)

**English** · [Русский](ru/MEDIA-ANALYSIS.md)

![Investigation](assets/presentation/chapter-investigate.svg)

# Local OCR and transcription

[Workflow guide](https://phishdestroy.github.io/TgWitness/docs/archive/) · [Wiki](wiki/Archive-and-Integrations.md)

Open a `media.saved` journal record, choose **Recognize attachment**, then select
OCR or transcription under **More tools → Ask the archive** (named **Machine recognition**
while archive AI is off). Processing is manual and local.
There is no cloud media mode or automatic upload. Original attachment bytes and
`media_sha256` remain unchanged; recognized text is explicitly marked as machine
recognition and stored separately with the source hash, engine/model version,
language, parameters and completion time. Transcripts retain returned timestamps.

Search these results using **Search recognized text** and the OCR/transcript
filter, or choose recognized text as the source of a **Journal** best-match search.
Both match word forms through an [in-memory index](SEARCH.md#recognized-text). This
is a separate derived-data search; it does not silently turn machine recognition
into original Telegram text or add it to signed events.

## Set up the optional worker

Version 1 requires a Linux host with a local Docker daemon. Windows installations
can run TgWitness inside a Linux VM/WSL environment with its own local daemon.
The panel never decodes an untrusted attachment itself.

```sh
docker build -f deploy/media-worker/Dockerfile -t tgwitness-media:local .
export TGWITNESS_MEDIA_IMAGE=tgwitness-media:local
```

Set these variables in the TgWitness service environment and restart it. The
daemon socket defaults to `/var/run/docker.sock`; rootless deployments can set
`TGWITNESS_DOCKER_SOCKET`. The worker explicitly uses that Unix socket rather
than a remote Docker context. Do not expose a Docker API to panel users or mount
its socket inside the recognition container.

For transcription, separately install a CTranslate2-compatible Whisper model,
then set `TGWITNESS_WHISPER_MODEL_DIR` to its directory. The worker loads it with
`local_files_only=True`; the selected model and input are mounted read-only.
See the engine's [model-loading documentation](https://github.com/SYSTRAN/faster-whisper).
The supplied OCR image includes English and Russian trained data. Build another
language into your image when needed; language codes follow
[Tesseract's CLI](https://tesseract-ocr.github.io/tessdoc/Command-Line-Usage.html).

No model is fetched while processing. Build/download setup may use the network;
each actual recognition container has networking disabled. Install the image
before enabling it; runtime uses `--pull=never`.

Local transcription with the optional `faster-whisper` package runs in a child
process that is stopped when the five-minute limit is reached. It is offline by
default: `TGWITNESS_WHISPER_MODEL_DIR` may point to a model folder containing
`model.bin` or to a model cache. A missing model is reported with installation
instructions instead of being downloaded. `TGWITNESS_WHISPER_ALLOW_DOWNLOAD=1`
allows one download only while requests outside Telegram use a direct route;
with a proxy, WARP or outside requests turned off, nothing is fetched.
Transcripts stop at 30 minutes of audio and are marked as truncated.

## Bounds and recovery

The container runs as an unprivileged user with a read-only root, dropped
capabilities, `no-new-privileges`, one CPU, 2 GiB memory, a PID limit and a bounded
temporary filesystem. Only a verified copy of the selected file and an optional
model directory are mounted. The collector's database, vault and session are
not mounted. The [Docker runtime flags](https://docs.docker.com/reference/cli/docker/container/run/)
enforce these limits; this remains a container boundary, not a hardware enclave.

Files are limited to 50 MiB, images to 20 million pixels, audio to 30 minutes with
a known duration, and processing to five minutes. One worker runs at a time,
with at most 20 queued/running jobs. Stored results have their own limit of 500
per workspace; when it is reached, new jobs are refused until results are
deleted. Failed, cancelled and interrupted attempts are kept as history, the
oldest dropped beyond 200. Cancel stops the container; retry creates a new job
linked to the prior attempt, and the job shows its attempt history. A job can be
retried once; retry its newest attempt after that. Interrupted jobs are marked
after restart. Processing can fail when a model cannot fit the configured
limits; it does not silently run without isolation.

Delete removes a finished job and its recognized text, and takes it out of the
derived-text search. The attachment and its journal record stay unchanged. The
administrator's cleanup removes stored results that no job refers to, and takes
jobs whose result cannot be read out of the search.

The panel lists OCR and transcription separately and shows an engine as
available only when it can run here: the image is set and present in local
Docker, the Docker socket exists, and transcription has a model folder with
`model.bin` (or a local Whisper model in the Hugging Face cache, or downloads
allowed over a direct route). Otherwise it shows the reasons.

A job runs on behalf of the access that started it. Its permissions are checked
again when the worker becomes free, every few seconds while it runs, and before
its result is stored. When that access is revoked or expires, loses the export
permission, or no longer opens the chat or workspace, or the main panel token
that started it is replaced, a queued job is cancelled without processing and a
running job is stopped and its result discarded.
