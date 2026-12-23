# MSEDCL Pole Mapping Pipeline

Upload pole photos; get pole folders (Front / Close / Top), GPS copied from the Top view, VLM
attribute extraction and a filled copy of your Excel template.

Architecture and design decisions: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)

## 1. Install (Ubuntu)

```bash
sudo apt install python3-venv libimage-exiftool-perl
./run.sh                      # creates .venv, installs, starts http://127.0.0.1:8000
```

Manual equivalent:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

## 2. Configure the VLM (`.env`)

**Your Ollama server (default).** The machine must be on a network that can reach it.

```
VLM_PROVIDER=ollama
OLLAMA_URL=http://192.168.0.239:11436
OLLAMA_MODEL=qwen3.6:27b
```

```bash
.venv/bin/python -m app.cli check-vlm      # must print OK before a real run
```

**Claude.** Set `VLM_PROVIDER=anthropic`, then sign in with `ant auth login`, or put
`ANTHROPIC_API_KEY=...` in `.env`. Default model `claude-opus-5-6`; `claude-sonnet-5-6` costs half
as much per token. Raise `VLM_ATTRIBUTES_PER_CALL` to 60 to send fewer requests.
If Claude Code says its own `/login` is expiring or has ended, run `/login` before `ant auth login`.

**OpenAI / Gemini-compatible / vLLM.** `VLM_PROVIDER=openai` with `OPENAI_BASE_URL`,
`OPENAI_API_KEY`, `OPENAI_MODEL`.

Cloud providers receive the images. Check that this is allowed for MSEDCL survey data.
`.env` is in `.gitignore`; never commit keys.

## 3. Master data (`feeder_info.yaml`)

Codes, names and line/DTC master columns cannot be read from a photo, so they are never guessed.
Copy `config/feeder_info.example.yaml`, fill it, and upload it in the dashboard (or save it as
`data/projects/<project>/feeder_info.yaml`). Anything listed there overrides the VLM.
Use one project per feeder/DTC batch.

## 4. Run

**Dashboard:** open the URL, name the project, choose files / a folder / a ZIP, pick the LT or HT
template, press **Upload & run pipeline**. Then review flagged poles, correct, **Run again** or
**Rebuild Excel**, and download.

**Command line** (best for thousands of images):

```bash
.venv/bin/python -m app.cli run feeder204 --images /path/to/photos --template templates/LT_template.xlsx
.venv/bin/python -m app.cli run feeder204 --images /path/to/photos --no-vlm   # check grouping/GPS first
.venv/bin/python -m app.cli run feeder204          # resume: already analysed poles are not re-sent
.venv/bin/python -m app.cli status feeder204
.venv/bin/python -m app.cli inspect-template templates/HT_template.xlsx
```

Do not run the CLI and the dashboard on the same project at the same time.

## 5. Output

```
data/projects/<project>/
  originals/                      uploaded files, untouched
  MSEDCL_PROJECT/POLE_001/        Front.jpg  Close.jpg  Top.jpg
  output/<project>_import_*.xlsx        your template structure; complete poles only
  output/<project>_full_report_*.xlsx   + Final Pole Attributes, Attribute Details,
                                          Low Confidence Attributes, Missing Images,
                                          Processing Errors, GPS Validation
  output/<project>_gps_validation_*.csv
  output/processing_report.json
  pipeline.db
```

Example input and output (synthetic, generated without a VLM): [samples/](samples/).
Regenerate with `python scripts/make_sample_data.py samples/input`.

## 6. Which columns get filled

`config/attributes.yaml` assigns each template column one source: `gps`, `system`, `master`, `vlm`
or `blank`, plus its allowed values. Both templates are fully covered. To use another template,
upload it in the dashboard and check it with `inspect-template`; unlisted columns stay blank and
are reported. Dropdown lists inside a template override the YAML.

The VLM is asked for every column that can be judged from photos, including `pole_height`,
`area_classification` and the conductor material and count. Codes, names and ratings (substation,
feeder, DTC, line) cannot be seen in a photo and come from `feeder_info.yaml`.

The allowed values were taken from your reference workbooks and the labeling-sheet dropdowns.
**Please review them** against what the MSEDCL import accepts.

The team's current process writes fixed values on every pole (for example `earth = Yes`,
`pole_condition = Rusted`). This pipeline does not. To keep a fixed rule, add it to
`feeder_info.yaml`.

`Not Visible` and `Not Applicable` are written into cells as requested. If the import rejects text
in a column, set `EXCEL_WRITE_NOT_VISIBLE=false` for blank cells instead of `Not Visible`.

### Priority attributes

`no_of_circuits`, `no_of_insulators`, `insulator_type`, `cross_arm_type` and `tree_encroachment` are
read in their own pass, with enlarged pole-top crops and the identification rules under `guide:` in
`config/attributes.yaml`. Edit those rules to match how your surveyors decide.

They are read twice (`VLM_PRIORITY_PASSES=2`) with different crops. If the readings disagree the cell
is left empty and both answers are listed under Low Confidence Attributes. Contradictions (too few
insulators for the circuit count, a cross-arm type with zero cross arms) are flagged too.
This adds two VLM calls per pole.

Measure them on hand-checked poles before trusting them:

```bash
.venv/bin/python scripts/evaluate_attributes.py --truth checked.xlsx --output <project>_import_<time>.xlsx
```

### Pole connections

After extraction the pipeline links poles with the team's `substation.py` / `connection.py` (kept
unchanged in the project root): HT and LT separately, by capture order and, if you upload `.srt`
flight logs, by the drone path. From the links it fills `end_point` (one link), `cut_point` (more than
two links), `adjacent_pole_id_prev` and `adjacent_pole_id_next`. The IDs are this pipeline's
`POLE_xxx`, not backend IDs; "previous" means captured earlier, not nearer the substation.
`previous_pole_id` and `next_pole_id` stay blank. Low-confidence links, and links that disagree with
what the VLM saw, are flagged. Link CSVs and GeoJSON are in `output/connections/`.

Survey one feeder or DTC per project, and completely: a pole that was not photographed changes
which poles look like end points. DTC placement and HT-to-LT taps need feeder folders with DTC data;
run `substation.py` itself for those.

## 7. How views and poles are decided

| Evidence | Result |
|---|---|
| gimbal pitch at or below -75 deg | Top |
| two obliques taken within 30 s at the same height and heading | the more zoomed one is Close, the other Front (equal zoom: the first taken is Front) |
| a single oblique: 35 mm focal length 45 mm or more, or digital zoom 1.8x or more | Close |
| other oblique | Front |
| two wide obliques for one pole | the nearer one is Close (flagged) |

Phone photos have no gimbal data: the trained classifier is used if present, else the VLM, else
they wait for manual review. Phone photos of one pole are grouped by time and GPS, anchored on a
Top view; without a Top view the pole is blocked and no coordinates are assigned.

## 8. Testing

```bash
.venv/bin/python -m pytest -q                     # unit, integration and API tests, offline
.venv/bin/python -m pytest -q -k grouping         # one module
.venv/bin/python scripts/evaluate_grouping.py /path/to/folder-of-pole-folders
```

Measured on 321 field photos (`OneDrive_1_7-29-2026`, 119 pole folders, 83 with three images):
78 of 83 complete folders rebuilt exactly; 7 of 116 groups mixed two neighbouring poles, 6 of
which were flagged (15 poles flagged in total). The -75 deg threshold and the flag margin were
tuned on this same set, so expect somewhat worse on new sites. Run the script on your own folders.

VLM accuracy has **not** been measured. Before relying on it, compare results with the team's
hand-labelled poles (`LT_devnagri_labeling_sheet.xlsx`).

## 9. Optional: image classifier for phone photos

```bash
.venv/bin/pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
.venv/bin/pip install -r requirements-train.txt
.venv/bin/python training/prepare_dataset.py /path/to/drone/photos --val "<held-out DTC name>"
.venv/bin/python training/train_view_classifier.py
```

It is installed as `models/view_classifier.pt`. Trained on drone photos only, it is not proven on
phone photos: add hand-labelled phone shots to `datasets/views/{train,val}/{front,close,top}` and
retrain. Gimbal data always takes priority over it. Ultralytics is AGPL-3.0 licensed; check that
fits your distribution.

## 10. Troubleshooting and limits

- `Ollama not reachable`: wrong network/VPN, or server down. The rest of the pipeline still runs;
  run again later to fill attributes.
- `answer truncated`: raise `OLLAMA_NUM_CTX` or lower `VLM_ATTRIBUTES_PER_CALL`.
- Five VLM failures in a row stop the batch; fix the cause and run again.
- Confidence scores are the model's own estimate, not a calibrated probability.
- The dashboard has no login. It listens on 127.0.0.1 only; put authentication in front of it
  before using `--host 0.0.0.0`.
- Logs: `data/logs/pipeline.log`.
