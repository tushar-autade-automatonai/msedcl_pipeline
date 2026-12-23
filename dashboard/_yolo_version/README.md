# Stage-approval dashboard (demo)

```bash
./dashboard/run.sh          # http://127.0.0.1:8100
```

The frontend is built once (needs Node and internet for `npm install`); after that everything runs offline.

## Flow

Nothing is approved automatically. A stage can run only after the one before it is approved.

| # | Stage | What "Run" does | What you check before Approve |
|---|---|---|---|
| 1 | Upload | Counts readable images and SRT records | Files, GPS availability |
| 2 | Preprocessing | Fixes EXIF rotation, optional CLAHE, flags blur/exposure/duplicates | Original vs processed |
| 3 | YOLO detection | Runs your trained weights | Boxes and scores; fix class, delete, draw missed |
| 4 | Superimposed | Renders boxes, numbers and GPS onto images | Approve or reject every image |
| 5 | Segregation | Crops objects from approved images into class folders | Approve each category |
| 6 | SRT / GPS | Matches capture time to SRT records (5 s window), else EXIF GPS | Table and map |

Editing a detection, rejecting a stage or changing files sends later stages back to Pending.

## Data

`data/dashboard/<project-id>/` holds the untouched originals, processed copies, superimposed images,
segregated crops and `state.json` (statuses, detections, GPS rows).

## Settings

- `YOLO_WEIGHTS`: weights file (default: your `msedcl_5class_clean_model-2/weights/best.pt`, read only).
  If it is missing the UI says the model is not configured and produces no detections.
- `DASHBOARD_PORT` (8100), `DASHBOARD_DATA` (`data/dashboard`).

## Not in the demo

Connectivity, attribute extraction, final validation, export and SAHI slicing. The server listens on
this computer only and has no user accounts.
