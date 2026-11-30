# agentos

A command-line client for AgentOS. It runs agents and prints their answers, follows runs, reviews tool calls, and manages webhooks and the workspace budget. It needs Python 3.11 or later and nothing else.

```powershell
pip install ./cli
agentos login --tenant <tenant-id>
agentos run "Demo assistant" --text "What can you do?"
```

The full guide is [docs/operations/cli.md](../docs/operations/cli.md).
