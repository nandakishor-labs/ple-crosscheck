# ple-crosscheck — Kaggle Writeup (draft)

> Status: draft. Numbers marked `TODO(measured)` are placeholders that must be
> filled from a real dev-set run before this is published. Nothing here is
> invented; anything not yet measured says so.

## Headline

Engineering agents fail on the boring parts: they read the wrong revision of a
criteria document, they take a number from a drawing callout without checking
which grid it belongs to, they drop a unit, and they stop before the package is
complete. `ple-crosscheck` is a harness built around those four failures rather
than around prompt phrasing. It inventories the project folder before it plans,
keeps an evidence ledger that ties every number to a file and page, computes with
code, machine-checks its own deliverables, and only then lets a reviewer model
see them.

## 1. Architecture (figure 1)

```
task instruction ──► inventory (code, no model)
                        │  file tree, PDF page counts, sheet names, CSV headers,
                        │  IFC entity counts, first-page text
                        ▼
                 survey (read-only model role)
                        │  work order: deliverable paths/formats, binding
                        │  constraints, method, self-checks
                        │  evidence ledger: value → file, page, sheet, row
                        ▼
                  build (tool-using model role)
                        │  bash / read_file / write_file / edit_file, plus the
                        │  task's own MCP tools (documents, spreadsheets, CAD)
                        │  compute with code; UNRESOLVED for what cannot be grounded
                        ▼
              machine checks (code, no model)
                        │  exists, not a symlink, parses in its claimed format
                        │  (xlsx/docx/pdf/ifc/csv/zip, including zip contents),
                        │  promised content present, summary numbers present in
                        │  the deliverables, excerpts for the reviewer
                        ▼
                review (read-only) ──► repair (tool-using) ──► re-check
                        │  a bare PASS does not overrule a failed machine check
                        ▼
                 final message: summary + machine-check report
```

## 2. Engineering reasoning on one dev task

`TODO(measured)`: walk `wind-diaphragm-shear` (single-storey data hall, roof
diaphragm shears and shear-wall loads) as the worked example: what the document
set contains, which document governs (the criteria revision 2, not the superseded
revision 0; the 2026 federated model and roof line scan, not the 2024 drawings;
the A1 study is a different building), where the harness's reasoning held up,
where it took a shortcut, and which of those separated a partial score from a
better one.

## 3. Insight and failure analysis

`TODO(measured)`: the failure taxonomy with counts from the dev runs, plus the
controlled ablations. The ablations this harness makes possible:

| change | effect on dev score |
| --- | --- |
| inventory stage removed | TODO(measured) |
| evidence ledger removed | TODO(measured) |
| machine checks removed | TODO(measured) |
| repair rounds 0 vs 2 | TODO(measured) |

Ideas that failed: TODO(measured).

## 4. Cross-model generalizability

`TODO(measured)`: the same harness on two models, with the comparison table
(score, tokens, runtime), and which changes helped both versus one.

## 5. Efficiency and scaling

`TODO(measured)`: dev score against compute budget (tokens and wall clock), where
accuracy plateaus, and the remaining headroom. The harness caps repair rounds,
clips tool output, and reports token usage per call so the curve is measurable.

## 6. Honest limitations

- The artifacts committed with this entry were produced by `TODO(measured)`: which
  model, which judge, which tasks, and on what hardware.
- Tasks that were not measured score zero in the dev mean and are listed in the
  artifacts README rather than hidden.

## Figures

1. Architecture diagram (section 1).
2. Score vs cost: `TODO(measured)`.
3. Failure breakdown on the 29 dev tasks: `TODO(measured)`.
