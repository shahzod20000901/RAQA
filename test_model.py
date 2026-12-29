"""Kamerani tez tekshirish uchun CLI skript.

Web ilovani ishga tushirmasdan, kamera yoki video faylni to'g'ridan-to'g'ri
OpenCV oynasida realtime detection bilan sinab ko'rish uchun.

Misollar:
    python test_model.py --source 0
    python test_model.py --source "rtsp://admin:parol@192.168.1.100:554/..." --conf 0.3
    python test_model.py --source /tmp/test.mp4 --no-show
"""

import argparse
import os
import time

import cv2
from ultralytics import YOLO

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_MODEL = os.path.join(BASE_DIR, "models", "best.pt")

LABELS = {"fire": "OLOV", "smoke": "TUTUN", "other": "BOSHQA"}
COLORS = {"fire": (0, 0, 255), "smoke": (0, 165, 255), "other": (150, 150, 150)}


def parse_args():
    parser = argparse.ArgumentParser(description="YOLO realtime kamera testi")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Model .pt fayli")
    parser.add_argument("--source", default="0", help="Kamera indeksi, RTSP URL yoki video fayl")
    parser.add_argument("--conf", type=float, default=0.25, help="Ishonch chegarasi")
    parser.add_argument("--no-show", action="store_true", help="OpenCV oynasini ochmaslik")
    return parser.parse_args()


def main():
    args = parse_args()
    if not os.path.exists(args.model):
        raise SystemExit(f"Model topilmadi: {args.model}")

    model = YOLO(args.model)
    source = int(args.source) if args.source.isdigit() else args.source

    cap = cv2.VideoCapture(source)
    if not cap.isOpened():
        raise SystemExit(f"Manbaga ulanib bo'lmadi: {source}")

    print("Chiqish uchun OpenCV oynasida 'q' tugmasini bosing.")
    prev = 0.0
    while True:
        ok, frame = cap.read()
        if not ok:
            break

        results = model.predict(frame, conf=args.conf, verbose=False)
        for box in results[0].boxes:
            x1, y1, x2, y2 = map(int, box.xyxy[0].tolist())
            cls = model.names[int(box.cls[0])].lower()
            conf = float(box.conf[0])
            color = COLORS.get(cls, (0, 255, 0))
            label = f"{LABELS.get(cls, cls.upper())} {conf * 100:.0f}%"
            cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
            cv2.putText(frame, label, (x1, max(20, y1 - 8)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2, cv2.LINE_AA)

        now = time.time()
        fps = 1.0 / (now - prev) if prev else 0.0
        prev = now
        cv2.putText(frame, f"FPS {fps:.1f}", (16, 34),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 0), 2, cv2.LINE_AA)

        if not args.no_show:
            cv2.imshow("RAQA - test", frame)
            if cv2.waitKey(1) & 0xFF == ord("q"):
                break

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
