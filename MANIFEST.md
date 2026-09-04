# serve-local tool manifest

A `tool-manifest.json` is optional. A folder with an HTML file still works without one. Add a manifest when a tool needs a permanent identity, better metadata, multiple routes, or a custom runtime.

## Core fields

| Field | Purpose |
| --- | --- |
| `manifest_version` | Manifest format version. Use `1`. |
| `id` | Stable tool identity used in `<id>.localhost:9999`. Keep it unique. |
| `display_name` | Human-readable name in the registry. |
| `description` | One-line description of the tool. |
| `version` | Tool version shown in the launcher. |
| `category` | Registry grouping/filter. |
| `tags` | Searchable labels. |
| `icon` | Short text/initials reserved for launcher use. |
| `pinned` | Puts the tool ahead of non-pinned tools. |
| `entry_file` | Main HTML file for static tools. |
| `default_route` | Route opened for the permanent tool URL. |
| `server_type` | `static` or `node`. |
| `auto_start_on_access` | If `true`, visiting the permanent URL wakes a stopped tool. |
| `auto_restart` | If `true`, restarts tool automatically after an unexpected crash. |
| `max_restarts` | Maximum watchdog crash restarts before tripping circuit breaker (default: `5`). |
| `launch_routes` | Named alternate routes shown in the launcher. |

## Node runtime fields

Node tools can also use:

```json
{
  "server_type": "node",
  "command": "node",
  "args": ["server.js", "--port", "{{PORT}}"],
  "environment": {
    "PORT": "{{PORT}}",
    "PROJECT_PATH": "{{PROJECT_PATH}}"
  }
}
```

`{{PORT}}` is replaced with the temporary internal port assigned by serve-local. `{{PROJECT_PATH}}` resolves to the tool folder.
