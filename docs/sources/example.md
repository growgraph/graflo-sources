# The example kit

What does the smallest complete kit look like?

`kits/example/` reads the emulator's generic façade end to end. It names no
real provider, so it is the template to copy for a new kit.

## Reads

| Connector | Route | Paging |
|---|---|---|
| `example_people` | `/generic/v1/people` | Offset |
| `example_containers` | `/generic/v1/containers` | Cursor |
| `example_messages` | `/generic/v1/messages` | Cursor; watermark on `updated_at`, sent as `since` |

## Writes

| Element | Holds |
|---|---|
| `Agent` | A person |
| `Container` | `container_id`, `name`, `kind`, `visibility` |
| `SourceRecord` | Every message (`example:<container>:<id>`, its container `container_id`), attributed to its author's `Agent` |

## Run it

The [quick start](../getting_started/quickstart.md) lands this kit against the
emulator's base world, then emits its records and episodes.
