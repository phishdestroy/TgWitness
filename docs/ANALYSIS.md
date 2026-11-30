[TgWitness](../README.md) / [Documentation](README.md) · [Investigation](INVESTIGATION.md)

**English** · [Русский](ru/ANALYSIS.md)

![Investigation](assets/presentation/chapter-investigate.svg)

# Archive analysis

[Workflow guide](https://phishdestroy.github.io/TgWitness/docs/archive/) · [Wiki](wiki/Archive-and-Integrations.md)

Use **Journal** for local search without AI; [full-text search](SEARCH.md) (preview)
matches word forms, phrases, domains and @usernames. For **More tools → Ask the archive**, first enable
and configure a provider in **More tools → Integrations**. The workspace selector chooses the
account; the form chooses chats and the observation period. Retrieval runs
locally. An exact phrase or domain narrows retrieval; a message ID requests saved
versions. Review the excerpts and open their journal records or context.
There is no vector database or automatic Telegram action.

## Providers and consent

AI starts disabled in every workspace. Only the main administrator can configure
the model, endpoint, encrypted API key, context/output limits, timeout and daily
request budget. The key is never returned to the browser. Keep a blank key field
to retain the current key, or explicitly remove it.

Ollama uses its documented [`/api/chat` endpoint](https://docs.ollama.com/api/chat)
with non-streaming JSON output. Its default address is `http://127.0.0.1:11434` on
the TgWitness server. The operator can change it using
`TGWITNESS_AI_LOCAL_ENDPOINT`; this is not a model-controlled address. Install
the selected model yourself. TgWitness does not download it automatically.

The compatible provider expects a base URL ending in `/v1` and the
[Chat Completions protocol](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create):
`messages`, JSON response mode, `max_completion_tokens`, and
`choices[0].message.content`. Services lacking these fields are not supported.
Connection testing sends synthetic text and counts toward the request budget.

Every request uses the workspace's configured outside route. A blocked route or
Telegram-only MTProxy is an error; there is no direct retry. A deliberately
configured local Ollama address permits a private destination. A loopback AI
endpoint requires the workspace's Direct outside route; proxy routes are rejected
before transmission. For other private services the existing server-level private
destination opt-in applies. The preview shows the endpoint and outside route,
including the proxy host when applicable. Changing that route requires a new preview.

Before generation, **Data sent to the model** shows the request: question,
checked excerpts, event kinds, observation times and coverage markers. Telegram
sessions, raw fields, provider keys, attachment bytes and the full journal are
not part of that context. Uncheck unwanted sources, then explicitly approve
processing. External providers may retain submitted content under their own
policies. Local execution means the endpoint is local; a separately configured
service follows its own configuration.

There are at most two concurrent provider requests globally and one per
workspace. A preview expires after ten minutes and can generate one answer.
The provider's reported token counts are shown; a cost estimate appears only
when both input and output tariffs have been configured. Failed attempts also
consume the daily request budget. No automatic retries spend additional budget.

## Sources and limits

Retrieval uses the [full-text index](SEARCH.md#ask-the-archive-and-mcp) when it is
complete: the best matches across the selected chats, with word forms. Questions
about recent changes or one message's versions, and searches while the index is
building, use a bounded lexical search of the newest records. The preview names the
method. Retrieval returns up to 24 sources; long texts are cut around their match.
Truncated excerpts and incomplete result sets are marked. The
period refers to **observation time**, not a claim that Telegram history is
complete. Workspace-wide coverage events are withheld from chat-scoped access.
Missing data is described as not found in the available archive.

The model receives no tools. Its source IDs are resolved against the selected
records, hashes are rechecked, and quoted strings must occur in those records.
Unknown IDs, changed quotes and uncited claims reject the answer. The application
creates links; model-generated URLs are not used as citations. These checks
establish source existence and quote accuracy.
Review inferences against the records before relying on them.

## Reports

Save a reviewed answer as a separate analytical report. It includes the model
summary, observed chronology, extracted links and handles, edit/deletion records,
coverage limits, and source event hashes. The provider, model, endpoint, time and
prompt-template version accompany it. No identities are automatically merged.

Analyst revisions and notes are stored separately from the model summary. Reports
live in encrypted derived files, with an index outside the signed event stream;
the original events and media do not change. Only the owner or administrator can
open a report, and source access is checked again. Download also requires export
permission. Limits: 100 reports per workspace, counting every version, and 100
analyst revisions per report.

### Context manifest and versions

Each report carries a context manifest (`tgwitness.analysis-context/1`) that is
written once: the analysis ID, provider, model and endpoint, the prompt template
and a digest of its instructions, the output, context and time limits, every
source in the order it was sent with its workspace, chat, message, record sequence
and hash, whether and where its text was shortened and a digest of that text, the
coverage records, whether retrieval was partial, a digest of the exact request and
the generation time. It holds no API key and no message text. The workspace key
signs the manifest; opening a report recomputes its digests against the saved
sources.

The model labels each finding as an inference, a contradiction between cited
sources (at least two) or insufficient evidence. Quoted records appear as observed
facts. An analyst adds conclusions of their own, tied to the report's sources, and
a review state: not reviewed, in review, accepted or disputed.

**Analyze the saved context again** sends the same sources, in the same order and
with the same excerpts, to the model configured now, after the records are checked
against the journal again and with the same consent step. The answer becomes a new
report version that names the one it repeats; the earlier report is not changed.
**Compare with the previous version** lists identical findings, findings only one
version made and findings worded differently on the same sources. A model may
answer differently on the same context; the comparison shows where to look again,
not which run is right. Reports saved before manifests open and compare as before,
without a manifest.

### Seals and integrity checks

A new report also carries an analysis seal (`tgwitness.analysis-seal/1`), signed
with the workspace key: digests of the model's answer, the generation details, the
saved sources and coverage, the chronology and extracted values, the context
manifest and the question, with the version, the report it repeats and the digest
of that report's seal. Its signed context manifest names the seal, so a seal cannot
be removed unnoticed. Each analyst revision re-signs the revision history
(`tgwitness.analysis-revisions/1`): a digest of every revision in order, the title
and the review state.

Opening, listing, revising, re-analysing or downloading a report first checks it:
the manifest signature and digests against the saved sources, the seals, every
model quotation against the saved text of the source it cites and every cited
reference against the saved sources, the exact request recomputed from the saved
context, and for a re-analysis that it repeats the context of the report it names.
A report that fails is refused and listed as failing its integrity check.
`GET /api/analysis/reports/{id}/verification` returns what was checked.

A quotation that matches its saved record proves the quotation, not the conclusion
drawn from it. The check labels each finding's quotations as found in the record
and its conclusion as a model inference (or an analyst's conclusion) that is not
verified.

A downloaded report is checked offline with `verify.py analysis
tgwitness-analysis.json --fingerprint FINGERPRINT`; add `--previous` with the
downloaded report it repeats to check a re-analysis. Reports saved before seals
keep their signed manifest and open as before: their manifest signature, digests,
quotations and references are checked, their answer is reported as not signed,
and revisions added later are sealed from then on, with the earlier ones counted.
A seal shows that nothing changed since signing; it cannot show that an earlier,
equally signed state of the report was not put back.

For manual OCR and transcripts, see [media processing](MEDIA-ANALYSIS.md).
For client access, see [MCP](MCP.md).
