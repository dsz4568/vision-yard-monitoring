# Vision · Yard & Dock Monitoring

Computer-vision platform that tracks every truck through a distribution warehouse — **entry barrier → yard → loading ramp → dock door → pallets → exit** — using edge cameras, licence-plate recognition and a central event-correlation backend.

> **About this repository.** This is an independent, from-scratch reimplementation of a production system I designed and built for a distribution warehouse (15 edge booths, ~90 cameras, 30 ramps and barriers). It contains no proprietary code or data: the architecture and the hard problems are the same, every plate, pallet code and event shown here is synthetic.

![Dashboard](docs/screenshots/dashboard.png)

## What it does

| Problem in the warehouse | What Vision provides |
|---|---|
| Nobody knows which trucks are on the yard and for how long | **Yard register**: every visit from entry to exit barrier, overstay (>24 h) and "ghost exit" detection |
| Loading turnaround is measured by hand, if at all | **Loading sessions**: trailer at ramp → door open → pallets scanned → door closed → departure, with durations per step |
| Dock doors are left open with no trailer, heating the outside | **Gate energy audit**: door-open time with vs. without a trailer, per ramp |
| Which pallet left on which trailer? | **Pallet traceability**: DataMatrix codes linked to the loading session, searchable |
| 15 booths, 4 services each, flaky Wi-Fi | **Edge fleet view**: online state, camera health, software versions per booth |

## Architecture

```mermaid
flowchart LR
    subgraph Booth["Edge booth (×15) · Jetson / mini-PC"]
        CAM1[Hikvision<br/>plate camera] --> LPR
        CAM2[Hikrobot<br/>dock door camera] --> DOOR[Door state<br/>classifier]
        CAM3[OAK-D<br/>depth + RGB] --> PAL[Pallet DataMatrix<br/>detector + decoder]
        LPR[YOLO vehicle tracking<br/>+ plate detector + OCR] --> VOTE[Score gate<br/>+ multi-read voting]
        VOTE --> OB[(SQLite outbox)]
        DOOR --> OB
        PAL --> OB
    end
    OB -- "HTTPS · X-Stand-Token<br/>at-least-once, idempotent" --> API
    subgraph Central["Central server"]
        API[Django edge API] --> ING[Event correlation<br/>visits · sessions · door openings]
        ING --> DB[(PostgreSQL)]
        CEL[Celery beat/worker<br/>overstay · offline booths] --> DB
        DB --> UI[Dashboard<br/>Yard · Sessions · Gate Audit · Devices]
    end
```

**Design decisions**

* **Booths report facts, the server correlates.** A booth only says "RAMP 7 door opened at 10:02" or "plate KN903PF at entry barrier". Linking events into visits and loading sessions happens centrally, so rules can change without redeploying 15 devices.
* **Raw events are immutable**; visits, sessions and door openings are derived from them and can be rebuilt.
* **Every event has a client-generated `event_uid`.** Booths retry until acknowledged; the server de-duplicates. At-least-once delivery + idempotent ingestion = effectively exactly-once.
* **Edge code is stdlib-only** except the CV pipeline, so the outbox and voting logic run on anything.

## Engineering challenges (and what didn't work the first time)

### 1. The OCR was right — the system still sent the wrong plate
Per-frame plate recognition looked accurate, yet the plate sent to the server was often wrong. A tuning view that stored every read per passage, with the ground truth typed in, showed why: the correct text *was* among the reads, but the selection logic picked the first or the single most confident one. OCR models are regularly confidently wrong on blurred or glared frames.

Fix ([`edge/vision_edge/voting.py`](edge/vision_edge/voting.py)):
1. score each read as `ocr_conf × plate_conf × readability` — a read is only as good as its weakest stage,
2. drop reads below a quality gate,
3. cluster near-identical strings (edit distance ≤ 1),
4. choose the cluster with the highest summed score and resolve it with a score-weighted per-character vote.

```
$ python -m vision_edge.benchmark --passages 3000
strategy                   accuracy  (3000 synthetic passages)
first read                   18.9%
best single confidence       73.6%
score gate + voting          93.3%
```
*(Synthetic noise model: distance blur, glare dips, lookalike characters 0/O/D, 8/B, 5/S…, dropped edge characters, overconfident OCR, and a persistent per-passage defect such as dirt on one character. Absolute numbers depend on the model; the ranking is what matters.)*

### 2. Warehouse Wi-Fi drops; events must not
Booths lose connectivity several times a day. The first version posted events directly and lost them. Now every event goes into a durable SQLite outbox ([`outbox.py`](edge/vision_edge/outbox.py)):
* network errors / 5xx → the whole queue waits with exponential backoff, **order preserved**;
* 4xx → retried a few times, then **parked**, so one malformed event cannot block everything behind it;
* the server acknowledges duplicates instead of re-processing them.

### 3. Booths deliver out of order
When the barrier booth replays its backlog before the ramp booth, the server sees a truck *leave* before it *arrived at a ramp*. Matching a ramp arrival only against vehicles currently "on yard" silently dropped those links. Sessions are now linked by **time window** (entered before the arrival, not left before it), not by current status — covered by `test_session_links_visit_even_if_exit_arrived_first`.

### 4. One wrong character must not split a visit in two
Entry and exit cameras read the same plate independently. Exact matching turned every misread into a "ghost exit" plus a truck that never left. Plates are matched with edit distance ≤ 1 within the open visits.

### 5. Door open ≠ loading
The energy audit needs to know whether a trailer was at the ramp while the door was open. Door openings are stored as intervals and tagged with whether a loading session was active, giving loading time vs. wasted time per ramp.

## Screenshots (demo data)

| Yard | Loading sessions |
|---|---|
| ![Yard](docs/screenshots/yard.png) | ![Loading sessions](docs/screenshots/loading-sessions.png) |
| **Gate energy audit** | **Edge devices** |
| ![Gate audit](docs/screenshots/gate-audit.png) | ![Edge devices](docs/screenshots/edge-devices.png) |

## Run it

### Docker (everything, with a simulated day of traffic)
```bash
docker compose up --build
# open http://localhost:8000
```
Starts PostgreSQL, Redis, the Django app, a Celery worker and beat, seeds a demo warehouse (12 ramps, 2 barriers, 7 booths, 38 cameras) and runs the booth simulator, which pushes ~1,800 events for 70 trucks through the real edge API.

### Locally without Docker
```bash
cd backend && pip install -r requirements.txt
python manage.py migrate && python manage.py seed_demo
python manage.py runserver &
cd ../edge && python -m vision_edge.simulator --tokens ../backend/demo_tokens.json --trucks 70
```

### Real video (CV pipeline)
```bash
cd edge && pip install -r requirements-cv.txt
python -m vision_edge.pipeline --source ramp.mp4 --gate "RAMP 1" --token demo-demo-2409438801
```
Vehicles are tracked with YOLO + ByteTrack; for each track, plates are detected and read with [fast-alpr](https://github.com/ankandrew/fast-alpr) (ONNX) on the lower part of the vehicle box, readability is estimated from crop sharpness, and when the track leaves the frame its reads are voted into one `RAMP_ARRIVAL` event and sent through the outbox.

### Tests
```bash
cd edge && pytest -q      # voting, outbox ordering/backoff/parking, benchmark sanity
cd backend && pytest -q   # auth, foreign-gate rejection, full truck lifecycle, idempotency,
                          # ghost exits, out-of-order delivery, energy audit, overstay task, pages
```

## Edge API

```http
POST /api/v1/edge/events/
X-Stand-Token: <per-booth token, stored server-side as SHA-256>
Content-Type: application/json

{"event_uid": "8f0c…", "kind": "RAMP_ARRIVAL", "gate": "RAMP 7",
 "ts": "2026-12-07T09:55:12+01:00", "trailer_plate": "WAA3529",
 "confidence": 0.91, "reads": 23}
```
Kinds: `BARRIER_IN`, `BARRIER_OUT`, `RAMP_ARRIVAL`, `RAMP_DEPARTURE`, `GATE_OPEN`, `GATE_CLOSED`, `PALLET`. A batch `{"events": [...]}` is accepted too. A booth can only report for the gates assigned to it. `POST /api/v1/edge/heartbeat/` reports software versions and camera health.

## Repository layout

```
edge/
  vision_edge/
    voting.py       plate read scoring, clustering, per-character voting
    outbox.py       durable SQLite outbox: backoff, ordering, parking
    client.py       stdlib HTTP client with token auth
    pipeline.py     YOLO + ByteTrack + fast-alpr video pipeline
    synthetic.py    plate generator and noisy-OCR model
    benchmark.py    plate selection strategies compared
    simulator.py    a warehouse day of booth events, incl. anomalies
backend/
  yard/
    models.py       Warehouse, Gate, Stand, Camera, Event, Visit, LoadingSession, GateOpening, Pallet
    services.py     event ingestion and correlation
    analytics.py    gate energy audit, yard KPIs
    tasks.py        Celery: overstay flags, offline booths
    views_api.py    edge API
    views_ui.py     dashboard
docker-compose.yml
```

## Production system vs. this repo

| | Production | This repo |
|---|---|---|
| Edge hardware | NVIDIA Jetson, mini-PCs, Luxonis OAK-D, Hikvision, Hikrobot | any machine; video file or simulator |
| Models | custom-trained YOLO detectors/segmenters/classifiers (trucks, plates, people, DataMatrix, door state) | pretrained YOLO (COCO) + fast-alpr |
| Deployment | own OTA service: versioned packages, mass deploy, per-booth JSON config, watchdog | Docker Compose |
| Extras | operator TV screens with open-door alarms, 2D maintenance map, OCR tuning tool, metrics | — |

## Tech stack
Python · Django · Celery · PostgreSQL · Redis · YOLO (Ultralytics) · ONNX Runtime · fast-alpr · OpenCV · SQLite · Docker · GitHub Actions

---
Author: **Dominik Szałwiński** — AI/ML Engineer · [LinkedIn](https://www.linkedin.com/in/d-szalwinski/)
