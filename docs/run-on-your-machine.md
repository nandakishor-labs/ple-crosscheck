# Running the dev set on your own machine

The dev tasks each declare 4 CPUs and 8 GB of memory, so the official evaluator
cannot run on a 2-CPU hosted runner. On a laptop with Docker Desktop it takes
about ten minutes of setup and then runs unattended.

## What you need

- Docker Desktop, with **at least 4 CPUs and 16 GB of memory** given to it
  (Settings → Resources). 8 CPUs makes it noticeably faster.
- About 60 GB of free disk for the images.
- `git` and `uv` (`curl -LsSf https://astral.sh/uv/install.sh | sh`).
- Two secrets, both in your Instinct Vault:
  - the Hugging Face read token with access to the PLE dataset
    ("Hugging Face CI read token (PLE competition)"),
  - your Groq API key ("Groq API key (Crosscheck hackathon)").
  The script asks for them and hides what you type; they are written only to a
  file outside the repository.

## Steps

```bash
git clone https://github.com/nandakishor-labs/ple-crosscheck.git
cd ple-crosscheck

# macOS / Linux
./scripts/run-local.sh wind-diaphragm-shear,seismic-diaphragm-shear,roof-deck-design

# Windows: run the same command inside WSL 2, from the Linux filesystem (~),
# not from /mnt/c.
```

The script clones Google's kit, installs Harbor, points a copy of the entry at
your model, and runs the official `eval/run.py`. It prints a table of scores and
writes `~/ple-work/entry/artifacts/`.

## After it finishes

```bash
cp -r ~/ple-work/entry/artifacts ./artifacts
git add -A && git commit -m "dev artifacts" && git push
```

Tell Instinct it is done and the artifacts are pushed; the writeup, the figures
and the Kaggle submission are handled from there.

## Which tasks to run

Start with the `checks`-graded tasks, which are cheap and give a real score
without an LLM judge:

```
wind-diaphragm-shear,seismic-diaphragm-shear,roof-deck-design,
data-hall-mep-routing,data-hall-mep-routing-offset,data-center-site-model,
mv-conveyance-study,data-hall-device-takeoff,division-26-specifications,
heat-rejection-life-cycle-cost,cooling-water-flush-plan,frame-extension-method
```

The 12 `rubric` tasks build much larger application images (about 17 GB each) and
are better left for a second run if the first one goes well.
