# Text units

Which text in a record becomes a source record, and with what id, container and
subject?

A kit's `texts.yaml` declares its text units. Each unit is one kind of text in
one resource: a message, a comment, the sections of a description.

```yaml title="texts.yaml, every field"
version: "1"
provider: example                    # prefix of unit ids
records:                             # how the lander names each resource's records
  messages: {id: [container, id]}
  containers: {id: [id], container: {container_id: id}}   # optional: a record's own container
units:
  - name: message
    resource: messages
    path: null                       # or a list inside each record: one unit per item
    text: text
    unit_id: [container, id]         # -> example:C200:M1
    written_at: created_at
    author: author
    container:                       # name -> path of an immutable native id
      container_id: container
      level_id: {path: security.id, none_without: security}   # "" where security is null
      visibility: {path: visibility.type, none_without: visibility, none_when: unset}   # or absent
    thread: [container, thread]      # a missing field makes the unit its own thread
    format: plain                    # or markdown, html: rendered to plain text
    split: null                      # or headings: one unit per section, <unit id>#<anchor>
    max_chars: null                  # cut a longer section between paragraphs
    permalink: "{base_url}/archives/{container}/{id}"   # {ts|digits} keeps only digits
    metadata: [container]
    written_at_format: iso           # or epoch (Unix seconds); records carry ISO 8601 UTC
    skip_when_same: [id, thread]     # optional: an item with both equal is no unit of this kind
    skip_if: {subtype: [channel_join]}   # optional: path -> values that make an item no unit
    join:                            # optional: other landed records paths read, in order
      - {resource: containers, by: container}
      - {name: role, resource: roles, by: visibility.value, match: name, when: {visibility.type: role}}
    subject: {type: Container, key: {container_id: container}, label: name}   # optional
people:                              # optional: author id -> person key, as `author_key`
  resource: people
  id: id
  key: email
staleness: P1D                       # optional: how far landed access data may lag the provider
```

## Paths and joins

Paths are dot paths, resolved on the list item first, then on the record, then on
each `join`ed record, then as `<join name>.<path>`.

A join finds the latest landed record of its resource whose id (or value at
`match`) is the value at `by`. It applies only where its `when` holds, and one
that applies but finds no record skips the unit.

## Containers

A container path may be a list, tried in order. A container id is a scalar, not
empty, not `-` and not padded.

- `none_without` makes it `""` where that path holds null or nothing, and
  required where it holds a restriction.
- An absent key skips the unit, unless `none_when: unset` says the provider
  leaves the key out for no restriction.

## Subjects

A `subject` names the record the unit is about: a vertex type, identity field →
path, and an optional label path. Where a key path holds no scalar the record has
no subject, and is still emitted.

A unit landed several times (re-pulled, edited, moved) is emitted once, as read
last.

## Formats and sections

A `plain` unit without `split` or `max_chars` points into its landed record
(`lake_pointer`). Any other unit is rendered to plain text first:

- HTML block elements become paragraphs and `<br>` a line break; script and style
  are dropped, entities unescaped.
- Markdown loses heading markers, emphasis and link syntax, and keeps code blocks
  verbatim.

`split: headings` starts a section at every heading (Markdown `#`, HTML
`h1`-`h6`), the heading as its first line; `max_chars` cuts a longer section
between paragraphs (a longer paragraph stays whole).

A section is `<unit id>#<anchor>`:

| Anchor | For |
|---|---|
| the heading, lower-cased, other characters as `-` (`#next-steps`) | A section |
| `~<k>` after it | The k-th section under the same heading |
| `_top` | Text before the first heading |
| `.<n>` after it | The second and later pieces `max_chars` cuts |

An anchor does not move when sections are added above it. A section whose heading
is renamed gets a new id, and one that disappears is no longer emitted, while the
records emitted for it before remain. A text that fails to render skips its unit,
with the reason.

The rendered text is stored in the lake on its own; the raw record stays as
landed. Texts land in segments of their resource's units folder:

```text title="Where rendered texts live"
lake/<installation>/<kit>/<resource>/units/<segment hash>.zst
```

The record points at its text with `lake_pointer: ""`, `media_type: text/plain`
and `content_hash` over exactly that text; `build_episodes()` checks it as for any
unit. The run index holds each rendered text's hash and address, so an unchanged
text keeps its address and is not written again.
