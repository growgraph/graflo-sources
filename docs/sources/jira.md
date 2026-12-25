# The Jira kit

What does the Jira kit read and write?

## Reads

`kits/jira/` reads Jira Cloud's REST API v3:

- `users/search` and `project/search` (with its lead);
- issues by JQL search (`search/jql`, paged by `nextPageToken`, fields plus
  `renderedFields`), and per issue its comments (`issue/{id}/comment`,
  `renderedBody`);
- the site's access data: `group/bulk` and `group/member` (inactive members
  too), `applicationrole`, `role`, per project its roles and their actors
  (`roledetails`, `role/{id}`) and its permission scheme, `permissionscheme`, and
  the issue security schemes (`issuesecurityschemes`, `.../project`, `.../{id}`,
  `.../{id}/members`).

The access routes need an administrator's token; another token lands with
`--resource users --resource projects --resource issues --resource comments`.
Secured issues and restricted comments are landed like any other: the ingesting
account must read every project, level, group and role the site restricts by.

## Writes

| Element | Holds |
|---|---|
| `Agent` | A person, keyed by email, with `atlassian_id` (the accountId, secondary identity `atlassian`) |
| `JiraAccount` | Each account: `account_id`, `account_type`, `app_type`, `active`, `guest`, `email`; `accountOf` its Agent |
| `Project` | `project_id`, `key`, `name`, `lead_account_id` |
| `Issue` | Keyed by the immutable issue id, the key as the `issue_key` identity; summary, status, priority, type, times, `project_id`, `security_level_id`, `parent_id`; `inProject`, `reportedBy`, `assignedTo`, and outward links named by link type (`duplicates`, `blocks`, `clones`, `relatesTo`) |
| `Group` | `group_id`, `name`; `memberOf` |
| `ApplicationRole` | `key`, `name`; `grantsApp` from its groups |
| `ProjectRole` | `role_id`, `name`; `roleActor{project_id}` from users and groups |
| `PermissionGrant` | `grant_id`, `permission`, `holder_type`, `parameter` (the holder's group id, role id, account id or product key); `grantIn` per project |
| `SecurityLevel` | `level_id`, `name`; `levelOf` per project |
| `LevelMember` | `member_id`, `holder_type`, `parameter`; `memberIn` |

An account or author without a visible email writes no `Agent` and no edge to
one, and neither does a reporter or an assignee. A grant is read with the
projects that use its scheme; a scheme no project uses writes nothing.

[Run stamps](../guides/pipeline.md#access-data), each edge's being `seen_at`:

| Edge | Container stamp |
|---|---|
| `memberOf` | `Group.members_seen_at` |
| `grantsApp` | `ApplicationRole.groups_seen_at` |
| `roleActor` | `Project.actors_seen_at` |
| `grantIn` | `Project.grants_seen_at` |
| `levelOf` | `Project.levels_seen_at` |
| `memberIn` | `SecurityLevel.members_seen_at` |

## Text

Each description section and each comment is one `SourceRecord` in the issue's
thread (`jira:<issue id>#<anchor>`, `jira:<issue id>:<comment id>`, the key in
`metadata`), rendered from HTML, with the browse URL as permalink and `about` its
`Issue`. Ids do not change when an issue moves. A description is written as of
the issue's `created`, its sections in document order.

Its container is `project_id`, `security_level_id` (a sub-task's is its
parent's), `visibility_type` (`group`, `role`) and `visibility_id` (the group's
id, or the role's id found by name among the roles), `""` for none.

## Resuming

Issues resume by JQL (`updated >= '<mark>'`): pass the printed mark back with
`--since jira_issues=<mark>`; the watermark renders it as JQL's
`yyyy-MM-dd HH:mm` in UTC. Jira reads JQL dates in the pulling account's profile
time zone, so set that account's time zone to UTC: in any other zone a resume
skips or re-reads updates by the offset.

## Against the emulator

From a source checkout, with the emulator serving `test/worlds/access.yaml`:

```bash title="Land the Jira kit from the emulator"
# Land as Ada, a site administrator, so the access data lands too
export JIRA_SOURCE_TOKEN=jira-emu-ada
graflo-sources land --kit jira --base-url http://localhost:8790/jira \
    --token-env JIRA_SOURCE_TOKEN --lake ./lake --installation T0ORCHARD

# One source record per description section and comment
graflo-sources records --kit jira --lake ./lake --installation T0ORCHARD --all \
    --base-url http://localhost:8790/jira --out records.jsonl
```
