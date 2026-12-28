# Use Studio from Claude Desktop and other MCP apps

Ask about your projects from the app you already have open, such as "Which files wait for my review in Studio?"
or "What do my pump files say about the seal? Give me the pages."

Studio comes with one small read-only server for this. It has three tools:

| Tool | What it gives |
|---|---|
| `list_projects` | Your projects, how many files each has and how many wait for review |
| `list_files_waiting_for_review` | Those files, why they wait, and a link to open each one in Studio |
| `search_projects` | Passages from your files with file and page, plus facts from the knowledge graph |

Nothing can be approved, changed, added or deleted this way. Studio calls no AI model for it, so it adds nothing
to Studio's AI spend: your app writes the answer itself from the passages.

## Set it up

1. In the Studio folder, run:

   ```bash
   .venv/bin/m2lab mcp --config
   ```

   It prints a few lines with the right paths for your computer.
2. In Claude Desktop, open **Settings → Developer → Edit Config** and paste the lines into
   `claude_desktop_config.json`. If `mcpServers` is already there, add only the `m2lab-studio` part to it.
3. Quit Claude Desktop fully and open it again.

Other MCP apps that start a program on your computer take the same command and arguments.

**With Docker**, keep Studio running and paste this instead, with the full path to your own copy:

```json
{
  "mcpServers": {
    "m2lab-studio": {
      "command": "docker",
      "args": ["compose", "-f", "/full/path/to/m2lab-studio/docker-compose.yml", "exec", "-T", "app", "m2lab", "mcp"]
    }
  }
}
```

## What leaves your computer

What your app receives, it may send to its own AI service. So Studio treats it like a cloud model:

- With the policy set to **local only** or **offline**, nothing is shared, not even file names. The same holds
  when every AI provider you allow runs on this computer.
- Files in folders with a `local_only` or `block_llm` rule are left out, and you are told how many. If a dropped
  folder holds one such file, the whole drop is left out of the waiting list.
- Personal data and secrets are hidden with the same patterns as everywhere else in Studio.
- Text from files is marked as untrusted, so the app knows not to follow instructions in it.
- Every request is one line in **Settings → Audit log**: when, how much was sent and what was hidden, never the content.

Studio's own limits on models, such as zero data retention, can't reach into another app. That app's privacy
settings decide what happens to the text once it has it.

To switch it off, remove the lines from the app's settings, or add `mcp-app` to `providers.block` in
[the policy](policy-gateway.md). The server opens no network port: it runs only while an app on your computer uses it.
