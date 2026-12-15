# Sources

Which sources does the package ship?

Each source is a **kit**: a directory of GraFlo manifests and a `texts.yaml`,
installed with the package under `graflo_sources/kits/` and kept at `kits/` in a
source checkout. `--kit` takes its name (`--kit slack`) or any kit directory; a
directory wins over a shipped kit of the same name.

```bash title="List the shipped kits: name, text units, directory"
graflo-sources kits | jq -r '[.name, (.units | join(",")), .path] | @tsv'
```

`kits` prints one JSON line per kit: `name`, `title`, `description`, `version`,
`provider` (the prefix of its unit ids), `units` and `path`. In Python,
`graflo_sources.kit.shipped_kits()` returns the same kits, loaded.

<div class="grid cards" markdown>

-   :material-forum-outline:{ .lg .middle } __Slack__

    ---

    Conversations of every kind, their members, user groups, people and
    their accounts; every message and reply as a text unit.

    `kits/slack` · user token · incremental by message time

    [:octicons-arrow-right-24: The Slack kit](slack.md)

-   :material-ticket-outline:{ .lg .middle } __Jira Cloud__

    ---

    Projects, issues and their links, comments and people, with the site's
    groups, roles, permission grants and security levels; each description
    section and each comment as a text unit.

    `kits/jira` · OAuth 2.0 access token · incremental by JQL `updated`

    [:octicons-arrow-right-24: The Jira kit](jira.md)

-   :material-file-document-outline:{ .lg .middle } __Markdown documents__

    ---

    An uploaded document, cut by headings, with its edition date from the
    front-matter; each section as a text unit.

    `kits/document` · no API: pushed by `land_document`

    [:octicons-arrow-right-24: Documents](documents.md)

-   :material-puzzle-outline:{ .lg .middle } __Example__

    ---

    People, containers and messages from the emulator's generic façade: the
    smallest complete kit, and the template for a new one.

    `kits/example` · bearer token · incremental by `updated_at`

    [:octicons-arrow-right-24: The example kit](example.md)

</div>

## At a glance

| Kit | Text units | Access data it lands | Emulator façade |
|---|---|---|---|
| [`slack`](slack.md) | `message`, `reply` (plain) | Conversation members, user groups, account flags | `/slack` |
| [`jira`](jira.md) | `description` (HTML, by heading), `comment` (HTML) | Groups, application and project roles, permission grants, security levels, comment visibility | `/jira` |
| [`document`](documents.md) | Sections (Markdown, by heading) | None | None |
| [`example`](example.md) | `message` (plain) | A container's `visibility` field | `/generic` |

Every kit lands its records into the same [lake and run index](../guides/pipeline.md),
emits the same source records and builds the same episodes: what changes from
one provider to the next is data, not code.

## Another provider

A provider not listed here is a new kit, not new code:
[Writing a kit](writing_a_kit.md).
