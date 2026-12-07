"""Real CV pipeline: vehicle tracking + licence-plate recognition on video.

    pip install -r requirements-cv.txt
    python -m vision_edge.pipeline --source ramp.mp4 --gate "RAMP 3" --api http://localhost:8000 --token ...

* vehicles: Ultralytics YOLO (COCO ``truck``/``car``/``bus``) with ByteTrack ids
* plates:   fast-alpr (ONNX plate detector + fast-plate-ocr), run on the
            lower part of each tracked vehicle box only
* every track collects PlateReads; when the track disappears for
  ``--lost-frames`` frames its reads are voted into one plate and emitted as a
  ``RAMP_ARRIVAL`` event through the durable outbox.

The heavy dependencies are imported lazily so the rest of the package (voting,
outbox, simulator) runs without a GPU or model weights.
"""

from __future__ import annotations

import argparse
import time
from collections import defaultdict
from datetime import datetime, timezone

from .client import ApiClient
from .outbox import Outbox
from .voting import PlateRead, vote

VEHICLE_CLASSES = {2: "car", 5: "bus", 7: "truck"}


def sharpness(crop) -> float:
    """Variance of Laplacian mapped to 0..1 - a cheap readability proxy."""
    import cv2

    if crop is None or crop.size == 0:
        return 0.0
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    return float(min(1.0, cv2.Laplacian(gray, cv2.CV_64F).var() / 400.0))


class PlateTrackPipeline:
    def __init__(self, vehicle_model: str = "yolo11n.pt", min_track_reads: int = 3, lost_frames: int = 30):
        from fast_alpr import ALPR
        from ultralytics import YOLO

        self.detector = YOLO(vehicle_model)
        self.alpr = ALPR(
            detector_model="yolo-v9-t-384-license-plate-end2end",
            ocr_model="cct-xs-v1-global-model",
        )
        self.min_track_reads = min_track_reads
        self.lost_frames = lost_frames
        self.reads: dict[int, list[PlateRead]] = defaultdict(list)
        self.kind: dict[int, str] = {}
        self.last_seen: dict[int, int] = {}

    def process(self, frame, frame_idx: int) -> list[dict]:
        result = self.detector.track(
            frame, persist=True, tracker="bytetrack.yaml", classes=list(VEHICLE_CLASSES), verbose=False
        )[0]
        if result.boxes.id is not None:
            for box, tid, cls in zip(
                result.boxes.xyxy.int().tolist(), result.boxes.id.int().tolist(), result.boxes.cls.int().tolist()
            ):
                x1, y1, x2, y2 = box
                self.last_seen[tid] = frame_idx
                self.kind[tid] = VEHICLE_CLASSES[cls]
                roi = frame[y1 + (y2 - y1) // 3 : y2, x1:x2]
                for res in self.alpr.predict(roi):
                    if res.ocr is None or not res.ocr.text:
                        continue
                    dx1, dy1, dx2, dy2 = (
                        res.detection.bounding_box.x1,
                        res.detection.bounding_box.y1,
                        res.detection.bounding_box.x2,
                        res.detection.bounding_box.y2,
                    )
                    conf = res.ocr.confidence
                    ocr_conf = sum(conf) / len(conf) if isinstance(conf, list) else float(conf)
                    self.reads[tid].append(
                        PlateRead(
                            text=res.ocr.text,
                            ocr_conf=ocr_conf,
                            plate_conf=float(res.detection.confidence),
                            readability=sharpness(roi[dy1:dy2, dx1:dx2]),
                        )
                    )
        return self._flush(frame_idx)

    def _flush(self, frame_idx: int, force: bool = False) -> list[dict]:
        done = [t for t, seen in self.last_seen.items() if force or frame_idx - seen > self.lost_frames]
        events = []
        for tid in done:
            reads = self.reads.pop(tid, [])
            self.last_seen.pop(tid)
            kind = self.kind.pop(tid, "vehicle")
            if len(reads) < self.min_track_reads:
                continue
            result = vote(reads)
            if result.plate:
                events.append(
                    {
                        "plate": result.plate,
                        "vehicle_type": kind,
                        "confidence": result.confidence,
                        "reads": len(reads),
                        "candidates": result.candidates,
                    }
                )
        return events

    def finish(self) -> list[dict]:
        return self._flush(0, force=True)


def main() -> None:
    import cv2

    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--source", required=True, help="video file, RTSP url or camera index")
    p.add_argument("--gate", required=True, help="gate name as configured on the server")
    p.add_argument("--api", default="http://localhost:8000")
    p.add_argument("--token", required=True)
    p.add_argument("--outbox", default="outbox.sqlite3")
    p.add_argument("--stride", type=int, default=2, help="process every n-th frame")
    args = p.parse_args()

    source = int(args.source) if args.source.isdigit() else args.source
    cap = cv2.VideoCapture(source)
    pipeline = PlateTrackPipeline()
    outbox = Outbox(args.outbox)
    client = ApiClient(args.api, args.token)

    def emit(events: list[dict]) -> None:
        for e in events:
            outbox.enqueue({
                "kind": "RAMP_ARRIVAL", "gate": args.gate, "trailer_plate": e["plate"],
                "ts": datetime.now(timezone.utc).isoformat(), "payload": e,
            })
            print(f"[{e['vehicle_type']}] {e['plate']}  conf={e['confidence']:.2f} reads={e['reads']}")
        outbox.drain(client.send_event)

    idx = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        idx += 1
        if idx % args.stride:
            continue
        emit(pipeline.process(frame, idx))
    emit(pipeline.finish())
    while outbox.pending():
        outbox.drain(client.send_event)
        time.sleep(1)


if __name__ == "__main__":
    main()
