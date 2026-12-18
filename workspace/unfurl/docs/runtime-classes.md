# Runtime classes: the class blocks and the owner's ceiling

Code: [runtime_classes.py](../runtime_classes.py). Tests: [tests/test_runtime_classes.py](../tests/test_runtime_classes.py).
Used by: [loop_executor.py](../loop_executor.py) (the manifest handed to slangGraph), [judge.py](../judge.py) (the
manifest each Cedar question is asked through), [session.py](../session.py) and [decide.py](../decide.py) (the class
blocks a session stores).

Until 2026-12-10 this module also wrote the whole manifest of a call from the first pipeline's plan (`build`,
`CallManifest`). That pipeline was removed; the loop writes its lines itself, one per acquired record. What is left
here is what every manifest of the engine shares.

## 1. What this component is for

slangGraph decides a tool call by reading a short text, a **manifest**, that lists what the tool needs. Normally a
developer writes that text by hand, once, before the program starts. The engine does not know in advance what a call
needs: it works that out from the tool's code and the call's arguments, one record at a time. So the manifest is
written per call, and this module gives the parts that do not depend on the call:

- `class_declaration(name)`: the `class` block of one class of the vocabulary;
- `exact_normalizer`, registered as `unfurl.exact`: it accepts an object name unchanged, because the analysis already
  made it canonical;
- `owner_ceiling(tool, operations)`: the tool owner's side of slangGraph's check;
- the constants `ENFORCED_BY` (`framework`), `NORMALIZER` (`unfurl.exact`) and `SOURCE_ATTR` (`source`), which
  `domain.py` uses for the class blocks of domain classes too.

## 2. Terms

The library's own definitions are in [docs/security/manifests.md](../../../docs/security/manifests.md) and
[docs/security/object-classes.md](../../../docs/security/object-classes.md). The right-hand column is what each term
means in this package.

| Term | The library's definition | In `unfurl` |
| --- | --- | --- |
| **resource class** | "A class extends the vocabulary of resources and operations understood by the manifest, generated Cedar schema, and enforcement layer" ([manifests.md:114-115](../../../docs/security/manifests.md)). | The classes of [vocab.py](../vocab.py), each declared by `class_declaration`; domain classes (`domain.py`) are declared by their own `class_block`. |
| **manifest** | "A manifest describes the finite set of object capabilities a tool requests" ([manifests.md:3-5](../../../docs/security/manifests.md)). | Every class block, then one `tool` block with one `need` line per record acquired before the run ([loop_executor.py](../loop_executor.py), `_hand_to_slanggraph`). |
| **need line** | A resource rule `CLASS OPERATION OBJECT_PATTERN need` ([manifests.md:195-196](../../../docs/security/manifests.md)). | Always `need`, never `want`. |
| **bound variable** | An object pattern may contain `@{NAME}`; slangGraph substitutes the call's value ([manifests.md:263-291](../../../docs/security/manifests.md)). | Every need line has a pattern `@{unfurl_N}`; the object travels in the call's `normalized` values. The numbering skips the tool's own argument names. |
| **owner ceiling** | slangGraph asks the tool's owner and the caller about every line, and both must say yes ([manifests.md:383-385](../../../docs/security/manifests.md)). | A generated Cedar policy that permits the call and the given class operations for this tool. |
| **normalizer** | Trusted code that turns a bound value into a canonical name ([manifests.md:293-325](../../../docs/security/manifests.md)). | `exact_normalizer`: the name unchanged. |

In the library's schema, the Cedar *action* is `CLASS::OPERATION` (for example `file::write`), the *resource* is the
object (with `resource.selector` holding its canonical name).

## 3. Real output

```python
from unfurl.runtime_classes import class_declaration, owner_ceiling
from unfurl.vocab import Op
print(class_declaration("file"), end="")
print(owner_ceiling("save_report", [Op("file", "write", "/home/alice/r.txt"), Op("file", "write", "/srv/bill.log")]), end="")
```

```
class file {
  operations read write delete list stat
  object path
  normalizer unfurl.exact
  attrs source
  enforced_by framework
}
permit (principal, action == slangGraph::Action::"call", resource == slangGraph::Tool::"save_report");
permit (principal, action == slangGraph::Action::"file::write", resource) when { context.tool == slangGraph::Tool::"save_report" };
```

The ceiling names the class operation once, whatever the number of objects, and never names an object.

## 4. Why it is built this way

**Why objects are passed as bound variables.** The manifest syntax has "no quoting or escaping syntax. Whitespace
separates fields, so an object pattern cannot contain literal whitespace" ([manifests.md:95-96](../../../docs/security/manifests.md)).
A path such as `/home/alice/my notes.txt` written into the text would split into two fields. Values passed as variables
are only substituted, and slangGraph rejects missing values and control characters
([manifests.md:279-286](../../../docs/security/manifests.md)). The test
`test_a_need_line_with_a_bound_object_comes_back_exactly` checks a name with spaces and quotes.

**Why every class is declared for every call.** The Cedar schema then stays the same each time, so one policy file can
mention any class. Cedar checks every policy against the schema: a policy that names an action of an undeclared class
is refused (`cedar:validation:envelope` or `cedar:validation:mac`). `loop_executor._class_blocks` and
`judge._manifest` declare every class of the vocabulary, then the domain classes.

**Why `enforced_by framework`.** Each class must say who enforces it ([manifests.md:144-154](../../../docs/security/manifests.md)).
`framework` means "a slangGraph hook enforces access" and requires a registered enforcer for that kind. The loop
registers `_LoopEnforcer`: the loop itself performs every access at its stop, in program order.

**Why a generated owner ceiling.** The library requires both an owner permit set and a caller permit set
([object-classes.md:161-164](../../../docs/security/object-classes.md)). Here the owner side is derived from the
accesses being granted, so it cannot refuse; the caller's policy (the base policy plus the session's permits) is where
the decision is made. A fixed, reviewed ceiling per tool would go here later.

**The `source` attribute.** Every class declares `attrs source`, so a policy may read `resource.source`. The first
pipeline filled it with who chose the object (`tool`, `caller`, `data`). The loop does not label objects today: the
attribute is declared so that policies written for it still validate.

## 5. Known defect: file names that contain braces

slangGraph's `_bind` ([object_policy.py:1593-1609](../../../libs/prebuilt/langgraph/prebuilt/security/object_policy.py#L1593))
substitutes the value for `@{name}` and then checks the result with `_validate_template`, which refuses any `@{` or
`}` that is not part of a complete `@{name}`. So a bound value containing those characters is refused with
`invalid_object:...:malformed object pattern`. A lone `{` is accepted. It fails closed: nothing wrong is granted, but a
legal file name cannot be used. The test is `test_a_name_with_a_brace_cannot_be_carried` in
[tests/test_mechanisms.py](../tests/test_mechanisms.py). The defect is in `libs/`, which the engine does not edit.

## 6. Running the tests

```
PYTHONPATH=workspace .uv-venv/bin/python -m unittest discover -s workspace/unfurl/tests -t workspace -p "test_runtime_classes.py" -v
```

10 tests. One needs the `cedar` program (`check-parse` of the owner policy); it is skipped if the program is missing.

| Test class | Checks |
| --- | --- |
| `ClassDeclarationTest` | every class of the vocabulary parses with slangGraph's parser, with the framework kind and the `source` attribute; tool names with dots and dashes; a bound object comes back exactly |
| `OwnerCeilingTest` | the call and exactly the given class operations; per class operation, never per object; tied to this tool; a quote or backslash in the tool name escaped; valid Cedar |

## 7. File map

| File | What it holds |
| --- | --- |
| [runtime_classes.py](../runtime_classes.py) | `class_declaration`, `owner_ceiling`, `exact_normalizer`, the constants |
| [loop_executor.py](../loop_executor.py) | the manifest of a call: class blocks, the tool block, the bindings, the ceiling |
| [judge.py](../judge.py) | the manifest each Cedar question goes through |
| [vocab.py](../vocab.py) | the classes (`VOCAB`) and `Op` |
| `libs/prebuilt/langgraph/prebuilt/security/object_policy.py` | slangGraph's manifest parser, `_bind`, authorizer |
