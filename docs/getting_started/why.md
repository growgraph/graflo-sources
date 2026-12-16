# Why graflo-sources

What problem does it solve, and how?

## The problem

Much of what an organisation knows lives in its workplace tools: who decided
what, in which channel, about which issue, and who was allowed to see it. Each
tool serves that knowledge through its own API, with its own paging, envelopes,
identifiers, rate limits and access rules. Getting it into a graph raises four
problems at once:

- **Every provider is different.** A connector written in code per provider
  repeats the same HTTP mechanics again and again, and each copy drifts.
- **Text needs a source.** Facts extracted from a message or a comment are only
  as good as the trail back to it: which record, which version, which permalink,
  which bytes.
- **Access matters.** A message from a private channel must not become a fact
  everyone reads. The provider's own access data has to come along, as the
  provider states it.
- **Providers can't be tested against live.** No test suite or demo should read
  a real team's tools, and a real API never fails on request.

## The approach

**A provider is a kit of data, not code.** GraFlo's API connectors already page,
retry, authenticate and track a watermark. A kit declares the rest as YAML:
which endpoints, which envelope, which identity keys, and which fields hold
text. A new provider is a new directory, checked by `graflo-sources check`.
[The kits shipped →](../sources/index.md)

**Every record lands once, in an immutable lake.** Records are stored by content
hash, so an unchanged record writes nothing and an edited one lands beside its
earlier version. Every run is indexed beside the records, so a stopped run
resumes and the next one starts from the last mark.
[The pipeline →](../guides/pipeline.md)

**Text becomes source records and episodes.** Each text unit (a message, a
reply, a section of a description) becomes one record that carries its
permalink, author, thread, access container, subject and a hash of its exact
text. Episodes add earlier units of the same thread as context, for whatever
extracts facts from the text next.
[Text units →](../guides/texts.md)

**Access data is landed, never decided.** Kits ingest accounts, memberships,
roles, grants and security levels as graph elements, stamped with the run that
saw them. Deciding who may read what is left to whoever reads the graph.

**An emulator stands in for the providers.** Slack, Jira and a generic façade
serve one world file with each provider's own access rules, paging, faults, a
clock and signed webhooks, so a kit is tested end to end, offline.
[The emulator →](../guides/emulator.md)

## Where it sits

```text title="From a provider to a graph"
provider API ──► kit (manifests + texts.yaml)
                   │  land: GraFlo's API connectors
                   ▼
                 lake (record versions in segments) + run index
                   │  records: one per text unit
                   ▼
                 source records ──► your GraFlo manifest ──► graph
                   │  episodes: text + thread context
                   ▼
                 text extraction of your choice
```

graflo-sources holds no credentials and no state of its own besides the lake:
tokens arrive at run time, and scheduling the runs is up to the caller.
