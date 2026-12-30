# ple-crosscheck

A verification-first agent harness for [Physical-Engineering's Last Exam](https://www.kaggle.com/competitions/physical-engineerings-last-exam)
(Google, Kaggle, 2026). The benchmark hands an agent a real project folder - drawing
sheets, specification packages, geotechnical logs, spreadsheets, IFC models - and
grades the engineering deliverable it produces.

Most agents fail these tasks the same four ways: they misread a drawing callout,
apply the wrong code clause, drop a unit conversion, or stop before the hard part.
This harness is built around those failure modes rather than around prompt style.

## What it does per task

| Stage | Who | What it produces |
|---|---|---|
| Inventory | code, no model | A manifest of the project folder: every file, with PDF page counts, spreadsheet sheet names, CSV headers, IFC entity counts and first-page text. The agent starts from what is in the folder, not from a guess. |
| Survey | read-only model role | A work order (deliverable paths and formats, binding constraints, method, the checks it will run) and an **evidence ledger**: every value it intends to use, tied to a file and a page, sheet or row. |
| Build | tool-using model role | The engineering itself. Compute with code, never in the head; write each deliverable in the format the task asks for; re-open it after writing. A value the folder does not support is written as `UNRESOLVED:` rather than invented. |
| Machine check | code, no model | Proves the deliverables exist, are not symlinks, parse in their claimed format, contain the content the work order promised, and contain the numbers the final summary claims. Writes excerpts for the reviewer. |
| Review and repair | read-only, then tool-using | A reviewer opens the deliverables against the task statement and lists gaps; the builder repairs them while time remains. A bare `PASS` does not overrule a failed machine check. |

The final message carries the summary plus the machine-check report, so what was
verified and what stayed unresolved is on the record rather than implied.

## Layout

```
submission.yaml   how the evaluator installs and starts the harness, and the model it calls
serve.py          entry point: starts the WebSocket server on $PORT
harness.py        the harness: inventory, survey, build, checks, review
taskbridge.py     the competition's serve-protocol plumbing (Apache-2.0, from google-research/ple)
requirements.txt  openai, websockets
dev/              local scaffolding: a stub model and a mock evaluator
```

## Run it locally without Docker

The competition's own runner (`eval/run.py`) needs Docker, Harbor and the gated dev
dataset. For a fast protocol check, `dev/` has a stub model and a mock evaluator
that speak the same wire protocol:

```bash
python dev/stub_model.py 8111 &
OPENAI_BASE_URL=http://127.0.0.1:8111/v1 python dev/mock_evaluator.py \
    --fixture dev/fixture_wind_diaphragm
```

The mock evaluator starts `serve.py`, sends the fixture task, executes the
harness's requests in a sandbox directory, and prints the final message, the token
usage and the artifacts it wrote. It does not grade anything.

## Run the official dev set

```bash
uv run python -m kit check ../ple-crosscheck          # build, smoke and MCP checks
uv run python eval/run.py ../ple-crosscheck           # the 29 public dev tasks -> artifacts/
uv run python -m kit artifacts ../ple-crosscheck      # review artifacts/ before committing
```

`model_api` is set to a Google-sponsored model in `submission.yaml`. For local
runs on a model of your own, `eval/run.py --env-file local.env` accepts an
OpenAI-compatible endpoint and key; the competition only accepts the sponsored
models for scoring.

## License

Apache-2.0. `taskbridge.py` is Google's, from `google-research/ple`, under the
same license; the harness around it is original work.
