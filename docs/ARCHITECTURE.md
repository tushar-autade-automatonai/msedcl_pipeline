# Architecture

```mermaid
flowchart TD
    U[Operator: browser or CLI] -->|bulk JPG / PNG / ZIP| I[1 Ingest<br/>SHA-256, unique ID, EXIF + DJI XMP,<br/>sharpness, corrupt check]
    I --> DB[(SQLite per project)]
    I --> S[2a Segregate<br/>gimbal pitch + focal length<br/>else image model, else VLM]
    S --> G[2b Group<br/>Top view = anchor<br/>time + distance + gimbal yaw]
    G --> P[3 GPS assignment<br/>MSEDCL_PROJECT/POLE_xxx<br/>Top GPS to Front + Close, re-read to verify]
    P --> V{4 Validate}
    V -->|complete and clean| L[5-7 VLM<br/>Front + Close + Top together<br/>JSON schema, confidence, conflicts]
    V -->|blocked| R[Review queue in dashboard]
    R -->|corrections / accept| S
    T[Excel template] --> SC[Schema inspector<br/>+ attributes.yaml]
    F[feeder_info.yaml<br/>master data] --> X
    SC --> L
    L --> C[Pole connections<br/>team substation.py + connection.py<br/>end / cut point, adjacent poles]
    C --> X[8 Excel<br/>import sheet + full report]
    SC --> X
    DB --- X
    X --> D[9 Dashboard: status, review, download]
    L -.-> OL[Ollama qwen3.6:27b<br/>or Claude / OpenAI-compatible]
```

## Modules

| Stage | File |
|---|---|
| Upload / IDs / EXIF | `app/modules/ingest.py`, `app/modules/metadata.py` |
| View classification | `app/modules/segregate.py` |
| Pole grouping, duplicates | `app/modules/grouping.py`, `geo.py` |
| Folders + GPS transfer | `app/modules/gps.py` |
| Quality / eligibility | `app/modules/validate.py` |
| Pole connections | `app/modules/connections.py` -> `substation.py`, `connection.py` |
| Template + attribute rules | `app/modules/schema.py`, `config/attributes.yaml` |
| VLM clients and extraction | `app/modules/vlm/` |
| Excel and reports | `app/modules/excel.py` |
| Orchestration | `app/pipeline.py`, `app/cli.py`, `app/api.py`, `app/static/` |

## Design decisions

- **Originals are read-only.** GPS is written only into the copies under `MSEDCL_PROJECT/`.
  The original drone position of Front/Close stays in the database and is what grouping uses.
- **Lossless GPS writing.** ExifTool rewrites metadata only; JPEG pixel data is not re-encoded,
  and DJI XMP coordinates are updated to match.
- **Gimbal angles never produce coordinates.** They are used to classify views and to check that
  an oblique shot points at the Top-view position.
- **No invented values.** Fields are GPS, pipeline-derived, operator master data, VLM (may answer
  "Not Visible"), or blank. Conflicting or disallowed answers are left empty and flagged.
- **Resumable.** Every stage can be re-run. VLM results are cached by image hashes + model, manual
  corrections are kept, and five consecutive VLM failures stop the batch.

## Scaling to thousands of images

Images are streamed one at a time (flat memory), ingest is multi-threaded, ExifTool runs as one
persistent process, uploads are sent in small requests, and the review UI is paginated. The VLM is
the bottleneck: time = poles x calls per pole x seconds per call / workers, where calls per pole =
ceil(VLM attributes / `VLM_ATTRIBUTES_PER_CALL`). Time one pole on your server before planning a batch.
SQLite suits one server; move to PostgreSQL only if several machines must write at once.
