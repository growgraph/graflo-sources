# The Slack kit

What does the Slack kit read and write?

## Reads

`kits/slack/` reads, with a user token:

- `users.list` and `conversations.list` (public and private channels, group DMs
  and DMs, archived ones too);
- per conversation, `conversations.members` and `conversations.history`, then
  `conversations.replies` per thread;
- `usergroups.list` with `usergroups.users.list`.

The token reads what its user may, so the landing covers exactly that user's
visibility: another user's DM is never landed. A bot token fails on a public
channel it is not in (`not_in_channel`).

## Writes

| Element | Holds |
|---|---|
| `Agent` | A person, keyed by email, with `slack_id` (secondary identity `by_slack_id`) |
| `SlackAccount` | Each user: `slack_id`, `team_id`, `email`, and the flags `deleted`, `is_admin`, `is_owner`, `is_primary_owner`, `is_restricted`, `is_ultra_restricted`, `is_bot`, `is_app_user`, `is_workflow_bot`, `is_invited_user`, `is_stranger`; `accountOf` its Agent |
| `Channel` | Each conversation: `channel_id`, `name`, `is_private`, `is_im`, `is_mpim`, `is_archived`, `is_general` |
| `memberOf` | Current members of a conversation |
| `inGroup` | User group members |
| `SourceRecord` | Every message and reply (`slack:<channel>:<ts>`, `channel_id` its container), attributed to its author's `Agent` and `postedIn` its `Channel` |

Slack's own messages (joins, leaves, conversions) are skipped. A message edited
after it was landed is not read again: the watermark is on `ts`.

[Run stamps](../guides/pipeline.md#access-data): `memberOf{seen_at}` with
`Channel.members_seen_at`, `inGroup{seen_at}` with `UserGroup.members_seen_at`.

## Against the emulator

From a source checkout:

```bash title="Land the Slack kit from the emulator, then post a message"
# The emulator, serving the access test world
graflo-sources-emulator --world test/worlds/access.yaml &

# Land as Ada: exactly what her user token reads
export SLACK_SOURCE_TOKEN=xoxp-emu-ada
graflo-sources land --kit slack --base-url http://localhost:8790/slack/api \
    --token-env SLACK_SOURCE_TOKEN --lake ./lake --installation T0ORCHARD

# One source record per message and reply, with Slack permalinks
graflo-sources records --kit slack --lake ./lake --installation T0ORCHARD --all \
    --base-url http://localhost:8790/slack --out records.jsonl

# Jon posts; the next `land --since last` picks it up
curl -H "Authorization: Bearer xoxp-emu-jon" -d channel=C0SUPPORT1 \
    -d text="The Oslo sync stopped again." http://localhost:8790/slack/api/chat.postMessage
```
