---
hide:
- navigation
- toc
---

<div class="gs-hero" markdown>
<div markdown>

# graflo-sources

Provider kits for [GraFlo](https://github.com/growgraph/graflo): what a SaaS
API serves, declared as data, and the small runtime that lands it.
{ .gs-lead }

A kit reads a provider's records through GraFlo's API connectors, lands each one
once in a lake, indexes every run, and turns the text in those records into
source records and episodes. An emulator of the provider APIs lets a kit be
tested end to end, offline.

```bash
pip install graflo-sources
```

[Quick start](getting_started/quickstart.md){ .md-button .md-button--primary }
[Why graflo-sources](getting_started/why.md){ .md-button }

</div>
<div markdown>

```bash title="Slack, from the API to episodes"
# 1. Land every record once in ./lake, and index the run
graflo-sources land --kit slack \
    --base-url http://localhost:8790/slack/api \
    --token-env SLACK_SOURCE_TOKEN \
    --lake ./lake --installation T0ORCHARD

# 2. One source record per message and reply
graflo-sources records --kit slack --lake ./lake \
    --installation T0ORCHARD --all --out records.jsonl

# 3. Each text with its thread as context
graflo-sources episodes --lake ./lake \
    --records records.jsonl --out episodes.jsonl
```

</div>
</div>

## Sources in the package

<div class="grid cards gs-sources" markdown>

-   :material-forum-outline:{ .lg .middle } __Slack__

    ---

    Conversations, members, user groups and accounts; every message and reply.

    [:octicons-arrow-right-24: The Slack kit](sources/slack.md)

-   :material-ticket-outline:{ .lg .middle } __Jira Cloud__

    ---

    Projects, issues, links and comments, with groups, roles, grants and
    security levels.

    [:octicons-arrow-right-24: The Jira kit](sources/jira.md)

-   :material-file-document-outline:{ .lg .middle } __Markdown documents__

    ---

    An uploaded document, section by section, dated by its front-matter.

    [:octicons-arrow-right-24: Documents](sources/documents.md)

-   :material-puzzle-outline:{ .lg .middle } __Your provider__

    ---

    A new provider is a new kit: manifests and a `texts.yaml`, no code.

    [:octicons-arrow-right-24: Writing a kit](sources/writing_a_kit.md)

</div>

## What it does

<div class="gs-columns" markdown>
<div markdown>

### An immutable lake

Every record lands once, by content hash, in a directory or an S3 bucket. Each
run is indexed beside the records, so a stopped run resumes and the next one
starts from the last mark.
[The pipeline](guides/pipeline.md)

</div>
<div markdown>

### Text with its source

Each message, reply or section becomes a source record with its permalink,
author, thread, access container and the hash of its exact text.
[Text units](guides/texts.md)

</div>
<div markdown>

### An emulator

Slack, Jira and a generic façade over one world file, with each provider's own
access rules, paging, faults, a clock and signed webhooks.
[The emulator](guides/emulator.md)

</div>
</div>
