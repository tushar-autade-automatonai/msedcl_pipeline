# Stage-approval dashboard

```bash
./dashboard/run.sh          # http://127.0.0.1:8100
```

Five stages. A stage runs only after the one before it is approved.\n\n**⚡ Run all to Excel** runs stages 1-4 in one go and approves 1-3 itself. It stops if an image belongs to no pole,\na pole is blocked or a stage fails. Attribute values are left for you to check.

| # | Stage | "Run" does | Check before Approve |
|---|---|---|---|
| 1 | Upload | Counts images and SRT logs | Files and GPS availability |
| 2 | Front / Close / Top segregation | Sorts views from gimbal and zoom data, groups three per pole | Each pole card; change view, move to another pole, exclude |
| 3 | Superimposition | Copies the top-view GPS into front and close, verifies it, writes it on a preview | Coordinates table; accept blocked poles only after checking |
| 4 | VLM attributes → Excel | Sends each pole's three images to the VLM and fills the template | Values, confidence; type corrections and press Enter |
| 5 | Pole connections | Links poles with `substation.py` | Map and links |

Correcting something, rejecting a stage or changing files sends later stages back to Pending.

- **Excel template:** LT or HT, chosen in the top bar. Master data (substation, feeder, DTC codes) comes from a
  `feeder_info.yaml` uploaded in stage 1; see `config/feeder_info.example.yaml`.
- **VLM:** choose the model on stage 4.
  - *Claude Haiku 5.5*: the cheapest Claude option (not free); same key as below.
  - *Claude vision*: put `ANTHROPIC_API_KEY=...` in `.env` (or sign in with `ant auth login`). The pole photos
    are sent to Anthropic's API and each run is billed; the stage message shows tokens and estimated cost.
  - *Team Ollama*: needs the network where `OLLAMA_URL` is reachable.
  - *None*: empty attribute columns, filled by hand.
- **Data:** `data/dashboard5/<id>/` (stage statuses) and `data/dashboard5/projects/<id>/` (images, pole folders,
  database, Excel files). Uploaded originals are not modified.
- The server listens on this computer only and has no user accounts.

`_yolo_version/` is a copy of the source of the earlier YOLO-detection demo. It is not used.
