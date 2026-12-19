# Multitask Workbench

This directory contains the static UI for the Multitask workbench in
`live-generic/` and its shared font assets.

From the repository root, start the local workbench:

```cmd
python scripts\live_generic_server.py
```

Open <http://127.0.0.1:8773/>. The server binds only to the local machine.
Stop it with Ctrl+C. No build step is needed.

See [the Multitask operator guide](../docs/acceptance/live-generic-test.md) for
provider setup, task/skill documents, review controls, tool permissions and
run records. Provider settings are held in server memory; saving them does not
verify the key or contact the provider. The shared font license is in
`assets/fonts/OFL.txt`.