# Generic Python text exports: A to D

Use `PythonExportHost` when an evaluator needs a **registered artifact** from
C's `python.run`. At C commit `fb91130`, the broker returns a UUID4-shaped
transfer handle derived from the destination, SHA-256 and size. The same
bytes at the same destination have the same handle across jobs. D reads the
operation-scoped ID from the host's committed export to establish ownership.

## Host wiring

The host, not the model, configures the script bytes, a digest-pinned Docker
executor and the permitted output paths. Keep the private journal outside the
tool workspace and separate from the control database. Pass both configurations
to the same bridge:

```python
from macp.runtime.python_exports import PythonExportHost
from macp.sandbox.docker import DockerExecutor
from macp.storage.sqlite_store import SQLiteStore
from macp.workspace.bridge import WorkspaceBridge

host = PythonExportHost(
    journal_path=private_dir / "python-jobs.sqlite3",
    script_path="write_report.py",
    script=trusted_script_bytes,
    artifact_paths=("report.txt",),
    sandbox=DockerExecutor(pinned_image_id),
)
runtime = SQLiteStore(database, tool_argument_models=host.tools.argument_models)
bridge = WorkspaceBridge(runtime, workspace_store, tools=host.tools, exports=host.exports)
```

Use normal workspace claim/admission and the runtime's `python.exec` capability
with `resource_id`, `path`, `artifact_paths` and optional `args`. This invokes
C's existing Python handler through its registered alias. Only the named script
is staged. The admitted workspace resource must permit both read and write;
one to sixteen declared UTF-8 `.txt`/`.md` outputs must all be present. No
default Coder profile, D validator, fixed-fixture behavior or public HTTP
endpoint changes.

The adapter checks C's handles against the exported bytes after fenced
publication and cleanup. It seals those bytes with the exact job/request and
derives IDs from the operation, job, path and content digest. A's existing
`ExportRuntimeConfig` verifies the manifest and current authority before
atomically committing the artifact rows, operation result and export receipt.
A repeated inspection of that job keeps the ID; a new operation producing the
same bytes gets a new ID. A missing file or failed operation has no registered
export. If termination/cleanup is unknown, an inspectable job is retained; it
is not run again automatically.

## What D should read

After dispatch, pass the persisted intake and operation ID to
`host.registered_result(bridge.controller, intake, operation_id)`. It raises
`LookupError` unless that run has a matching committed export. Do **not** feed
a bare broker or private executor result to the evaluator. For D's strict
converter the payload is `result.model_dump(mode="json")` and the expected
operation ID comes from the admitted request, not from the payload.

Use `bridge.controller.committed_exports(intake)` for the matching job, fence
and artifact entries; check `runtime.get_operation(operation_id)` and the
registered artifact row. A trusted host-side verifier can use
`host.read_artifact(request, job, artifact_id)` to rehash retained bytes.
That method is not an ACL-checked download API. Exporting a file does not
mark a test, handoff or task accepted.

## Reproduce PR #21, diagnostic five

The standalone A check runs the exact `write_report.py` from D's diagnostic in
real Docker. Set `MACP_SANDBOX_IMAGE` to an existing image on the trusted Docker
daemon (default tag `macp-sandbox:week2`). The check resolves the image ID; it
does not build or pull. Run from the repository root:

```text
python -m pytest -q -m sandbox tests/macp/integration/test_python_export_bridge.py::test_real_python_run_exports_report_with_registered_host_id
```

On D, keep the recorder's existing node name and consume the registered result
instead of creating a standalone grant. The test helper
`run_registered_python_report(tmp_path, record_property)` returns the request,
job, committed observation, export receipt, artifact row and file bytes so D can
make the comparisons independently:

```text
python -m pytest -q -m sandbox tests/macp/integration/test_docker_repair_fixtures.py::test_published_report_reference_reaches_evaluator
```

On November 22, 2026 the second command passed on an isolated copy of D
`8ae8528` with the A bridge and the one-test handoff. The unchanged D converter
returned the same ID as the stored artifact:

| Observed field | Value from that invocation |
| --- | --- |
| Process and bytes | exit `0`; `report.txt` = `Fixture report.\n`, 16 bytes |
| File SHA-256 | `cc03c2637da3f6e730aba2d8f931e410d87892a0423e359f724751e7c4ec9ade` |
| Operation | `operation_9d8df014198c896642d519b6a3142e541226acc561dad911f28fddc3634988c0` |
| Job | `job_37e970e17f7b46ad8e9daaae2fad2a0a` |
| Registered ID = D's ID | `artifact_282473508cc44e22b5f51df70250a906` |

The ID is evidence from one run, not a golden value. The other four generic
Docker controls on that PR exercise multi-file inputs. They are outside this
single-script export check and have not been fixed by it.
