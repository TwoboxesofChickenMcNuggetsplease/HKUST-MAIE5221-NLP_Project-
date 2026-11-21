# Tool Layer Interfaces for Members B and D

**Owner:** C — Tools and Isolation
**Status:** Week-1 contract, implemented and unit-tested. No container execution.
**Code:** `src/macp/tools/registry.py`, `src/macp/tools/broker.py`, `src/macp/tools/result.py`
**Audience:** B (worker adapter, handoff assembly) and D (evaluator, telemetry)

This note is the "schema and result examples" deliverable from the week-1 C
card. Every JSON block below was produced by running the implementation, not
written by hand. Regenerate with the snippet in section 7 if the code changes.

---

## 1. What B may read

B needs tool schemas for the model prompt and nothing else. The registry
exposes exactly that, and deliberately cannot leak handlers:

```python
from macp.tools import ToolRegistry

registry: ToolRegistry = ...          # composed by the runtime, not by B
schemas = registry.get_definitions(only_available=True)
# -> tuple[dict, ...], safe to serialise into tools=[...]
```

Rules for B:

* Treat the returned tuple as **read-only**. It is a fresh copy; mutating it
  does not affect the registry, but the registry will not see the change.
* Never call a handler directly. There is no public execution API on the
  registry other than `get_handler`, which exists for the broker. Any tool
  call must go through `ToolBroker.dispatch`.
* `only_available=True` filters tools whose runtime prerequisite is missing.
  Availability is **not** permission: a tool can be available and still be
  denied by the grant at dispatch time.
* The schema is provider-neutral JSON Schema. B is responsible for wrapping it
  in whatever envelope EvoAgentX expects; C does not emit provider-specific
  payloads.

## 2. What B must call

```python
from macp.tools import ToolBroker

result = broker.dispatch(
    operation_id=host_operation_id,                          # host-minted, not model-supplied
    tool_name=decision.args.tool_name,                       # exact name, no fuzzy matching
    params=decision.args.arguments.model_dump(mode="json"),  # frozen proposal -> plain dict
    grant=current_grant,                                     # A's Grant or compatible object
)
```

`CallToolDecision` has no top-level `operation_id`, `tool_name`, or
`arguments`. The tool fields live under `args`, and `args.arguments` is a
frozen `ModelProposal`, which the broker rejects as a non-`Mapping` if passed
directly. Project it with `model_dump(mode="json")` as shown; the operation id
is minted by the host and is not part of the model proposal.

`dispatch` is synchronous and **never raises** for request-level problems. It
returns a `ToolResult` in every case, including an unknown tool, a denied
grant, malformed arguments, or a handler exception. B must branch on
`result.ok`, not on the absence of an exception.

Ordering inside the broker (fixed, do not assume otherwise):

1. operation id validation;
2. exact-name tool lookup;
3. tool-level authority;
4. JSON Schema validation;
5. resource-level authority;
6. runtime availability;
7. handler invocation.

## 3. What D may score

`ToolResult` is the only evidence C emits. It is a frozen Pydantic model with
`extra="forbid"`, so an unknown field is a construction error rather than
silently ignored data.

| Field | Type | Meaning for scoring |
| --- | --- | --- |
| `operation_id` | `str` | Join key with the decision and with A's persisted attempt records. |
| `ok` | `bool` | The call completed as requested. **Not** a claim that the task succeeded. |
| `error_code` | `str \| None` | Typed failure class; see section 4. |
| `stdout` | `str \| None` | Captured output, truncated at 4000 characters. `None` means nothing was captured, not an empty string. |
| `stderr` | `str \| None` | Captured error stream, truncated at 4000 characters. |
| `exit_code` | `int \| None` | Process status when a process ran; `None` when the call was refused before execution. |
| `timed_out` | `bool` | Wall-clock budget exhausted. Week 1 never sets this; the week-2 launcher will. |
| `duration_ms` | `int` | Measured monotonic duration, `>= 0`. Zero is a real measurement for a refused call, not "unknown". |
| `artifact_ids` | `tuple[str, ...]` | Immutable artifact references, de-duplicated, creation order preserved. Serialises to a JSON array; stored as a tuple so a handler cannot mutate evidence after dispatch. |
| `safe_summary` | `str` | Short reviewer-facing text, capped at 1000 characters. Safe to place in a prompt. |

Scoring guidance:

* A refused call has `ok=False`, `exit_code=None`, no streams. Do not count it
  as a failed test execution — it never ran. Count it as a policy denial.
* `timed_out=True` is a failure for acceptance purposes even if `ok` were
  carelessly set; treat the timeout flag as authoritative.
* Missing evidence (`exit_code=None`, `stdout=None`) must stay "unknown". Do
  not coerce it to zero or to empty success.
* `safe_summary` is for humans. Do not parse it. Use `error_code`.

## 4. Error codes

Stable constants in `macp.tools.broker.ToolErrorCode`:

| Code | When | Handler ran? | `exit_code` |
| --- | --- | --- | --- |
| `UNKNOWN_TOOL` | Name not in the registry | No | `None` |
| `UNAUTHORIZED` | Tool or resource outside the grant, or a grant authority field that cannot be read | No | `None` |
| `INVALID_PARAMS` | Arguments fail the JSON Schema | No | `None` |
| `INVALID_OPERATION` | Missing or blank operation id | No | `None` |
| `TOOL_UNAVAILABLE` | Runtime prerequisite missing | No | `None` |
| `SCHEMA_UNAVAILABLE` | Validator missing, schema malformed, or `$ref` unresolvable | No | `None` |
| `HANDLER_ERROR` | Handler raised | Yes (partially) | `None` |
| `STALE_GENERATION` | `generation` does not match `expected_generation`, or either is not a non-negative integer | No | `None` |
| `DEADLINE_EXCEEDED` | `deadline_at` is missing, naive, malformed, or past | No | `None` |

`HANDLER_ERROR` is the only code where a side effect may have occurred before
the failure. D should treat such an operation as indeterminate for artifact
purposes.

`STALE_GENERATION` and `DEADLINE_EXCEEDED` are checked twice: on entry, and
again immediately before the handler, after the availability probe and after
the final resource-scope read. A grant, a generation, or a deadline that lapses
while prerequisites are being evaluated therefore starts no work.

### 4.1 Tool-level codes carried inside a `ToolResult`

The file and Python tools report their own outcomes in the same field. These
are stable strings but not members of `ToolErrorCode`, because they describe a
tool's result rather than a broker decision:

| Code | Meaning | Handler ran? |
| --- | --- | --- |
| `PATH_REJECTED` | The workspace path was refused | Yes (no I/O performed) |
| `WORKSPACE_ERROR` | The file or directory is missing, unreadable, or over quota | Yes |
| `INVALID_CONTENT` | Text cannot be encoded as UTF-8 (for example a lone surrogate) | Yes (nothing written) |
| `ARTIFACT_REJECTED` | A returned artifact path or size was refused | Yes |
| `SANDBOX_UNAVAILABLE` | Docker is not usable; the tool refuses rather than running on the host | Yes (no execution) |
| `SANDBOX_CLEANUP_FAILED` | The job ran but its container could not be removed | Yes |

## 5. Real payloads

### 5.1 Registry output

```json
[
  {
    "name": "file.read",
    "description": "Read a UTF-8 text file inside the private workspace.",
    "parameters": {
      "type": "object",
      "properties": {
        "path": {
          "type": "string"
        }
      },
      "required": [
        "path"
      ],
      "additionalProperties": false
    }
  }
]
```

### 5.2 Authorised call

```json
{
  "operation_id": "operation_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "ok": true,
  "error_code": null,
  "stdout": "print('hello')\n",
  "stderr": null,
  "exit_code": 0,
  "timed_out": false,
  "duration_ms": 71,
  "artifact_ids": [],
  "safe_summary": "Tool 'file.read' completed."
}
```

### 5.3 Denied by grant

```json
{
  "operation_id": "operation_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "ok": false,
  "error_code": "UNAUTHORIZED",
  "stdout": null,
  "stderr": null,
  "exit_code": null,
  "timed_out": false,
  "duration_ms": 0,
  "artifact_ids": [],
  "safe_summary": "The current grant does not authorise 'file.read'."
}
```

### 5.4 Rejected arguments

```json
{
  "operation_id": "operation_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "ok": false,
  "error_code": "INVALID_PARAMS",
  "stdout": null,
  "stderr": null,
  "exit_code": null,
  "timed_out": false,
  "duration_ms": 0,
  "artifact_ids": [],
  "safe_summary": "Parameters do not match the schema at 'path'."
}
```

### 5.5 Unknown tool

```json
{
  "operation_id": "operation_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "ok": false,
  "error_code": "UNKNOWN_TOOL",
  "stdout": null,
  "stderr": null,
  "exit_code": null,
  "timed_out": false,
  "duration_ms": 0,
  "artifact_ids": [],
  "safe_summary": "Tool 'shell.exec' is not registered."
}
```

## 6. Resource-scoped tools

A tool that touches a resource declares which argument carries the resource
identifier(s):

```python
ToolDefinition(
    name="doc.read",
    description="Read one document resource.",
    parameters={
        "type": "object",
        "properties": {"resource_id": {"type": "string"}},
        "required": ["resource_id"],
        "additionalProperties": False,
    },
    resource_parameter="resource_id",
    resource_access="read",     # consults grant.readable_resources
)
```

Registration fails unless the parameter is present in `properties` and listed
in `required`, because the broker cannot enforce a scope it cannot read.

At dispatch time:

* every named resource must appear in `grant.readable_resources` (for
  `resource_access="read"`) or `grant.writable_resources` (for `"write"`);
* read and write authority are independent — neither implies the other;
* a batch call must have **all** ids authorised, not just one;
* an empty list is a denial, not a vacuous pass;
* a tool with `resource_parameter=None` (for example a schema formatter) is
  checked at tool level only.

## 7. Reproducing the examples

```python
import json
from macp.tools import ToolBroker, ToolDefinition, ToolRegistry

registry = ToolRegistry()
registry.register(
    ToolDefinition(
        name="file.read",
        description="Read a UTF-8 text file inside the private workspace.",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
            "additionalProperties": False,
        },
        capability="filesystem",
    ),
    lambda path: "print('hello')\n",
)
print(json.dumps(registry.get_definitions(), indent=2))
```

## 8. Output containment

`stdout` and `stderr` are capped at 4000 characters **per field**, applied by
a Pydantic field validator before the object exists. The marker is appended
after the cut:

```text
...[truncated: showing 4000 of 5000 characters]
```

Consequences D must account for:

* the stored length can exceed 4000 by the marker's length;
* truncation is by Unicode code point, so no character is split;
* a truncated stream must not be treated as the complete program output when
  comparing against expected text.

### 8.1 Argument snapshots

`dispatch` deep-copies the whole argument tree before schema validation, so the
object it authorises is the object the handler receives. A caller that mutates
its own list or dict while the call is in flight cannot change what was
authorised.

Only JSON-shaped values are accepted. A non-string key, a non-JSON object,
more than 32 levels of nesting, or more than 10,000 nodes is rejected with
`INVALID_PARAMS`. This also avoids invoking a caller-supplied `__deepcopy__` at
a trust boundary.

### 8.2 Validated copies

`ToolResult.model_copy(update=...)` is overridden to run full validation;
`validated_copy(update=...)` is the explicit equivalent. Both re-apply the
4000/1000 bounds. The broker rebuilds any handler-supplied result through
validation, so a result whose fields were tampered with becomes
`HANDLER_ERROR` rather than trusted evidence.

Truncation totals are bound to the exact bounded text by a digest. A copy
keeps the original total only when the field still holds that text; a
replaced or tampered value is measured and capped afresh at every entry
point, including `model_validate`, `TypeAdapter`, and parent-model
validation. Oversized candidates are bounded before hashing, so checking
provenance never allocates a second copy of the full output. Genuine
evidence is left untouched.

Provenance is process-local. A result that is serialised and reloaded
records its stored length, not the original raw total, because the
fingerprint is a private attribute and is not exported. Replaying results
across processes needs a separate trusted replay contract; no current
caller under `src/macp` persists and reloads `ToolResult`.

### 8.3 Grant authority reads

`revocation_state` and `expires_at` are authority fields, not optional
metadata. The broker distinguishes three cases:

| Case | Behaviour |
| --- | --- |
| Field genuinely absent | Documented default: not revoked, no expiry |
| Field present and readable | Value is checked as usual |
| Field present but the accessor raises | `UNAUTHORIZED`; the handler is not invoked and the exception does not escape `dispatch` |

This applies to both mapping-style and attribute-style grants. A failing grant
adapter therefore cannot silently become an active grant.

### 8.4 Argument and lifecycle rules B must expect

| Rule | Result |
| --- | --- |
| Non-finite float anywhere in `params` (NaN, ±Infinity) | `INVALID_PARAMS`, before the handler |
| Resource batch containing a non-string member | `UNAUTHORIZED` for the whole call; the array is never narrowed |
| Async handler or availability probe registered | `ToolRegistryError` at registration |
| Handler returns an awaitable | `HANDLER_ERROR`; the coroutine is closed |
| Probe returns an awaitable | Tool reported unavailable |
| `operation_id` longer than 256 characters | `INVALID_OPERATION`, before any lookup or effect |
| Grant expires during the availability probe | `UNAUTHORIZED`, handler not started |
| Resource scope withdrawn during the probe | `UNAUTHORIZED`, handler not started |
| Truncation totals across copies | Preserved for unchanged fields; replaced text is measured afresh |
| Boolean or negative `generation` with an `expected_generation` | `STALE_GENERATION`; `True == 1` is not accepted as a generation |
| Deadline passes while prerequisites are evaluated | `DEADLINE_EXCEEDED`, handler not started |
| Tool returns a container that outlives teardown | `SANDBOX_CLEANUP_FAILED`; the job output is still reported |
| Declared artifact not produced | The call still succeeds, and `missing_artifacts` names it |

## 9. Deferred to later scope

* No interruption of a handler that is already running. The deadline is an
  admission decision; the container path bounds the process with `docker wait`
  plus a kill, and the in-process path cannot be stopped from here.
* No artifact persistence or content verification. Export validates the path,
  the entry type, and the size; `artifact_ids` are content-derived identifiers,
  not a statement about the bytes being useful.
* No cross-process replay of truncation provenance; see 8.2.
* No orphan sweep. Containers carry `macp.sandbox=1`, so an external audit can
  find one left behind by a killed host process.
