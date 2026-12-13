import logging
import queue
import threading
import time
from collections.abc import Callable

from app.core.types import TrackedFrame
from app.sources.rtsp import RTSPSource
from app.vision.detector import Detector
from app.vision.tracker import Tracker

logger = logging.getLogger(__name__)

SUBSCRIBER_STOP_S = 10.0  # longest wait for one subscriber when a camera stops

class Analyzer:
    def __init__(self, camera_id: str, source: RTSPSource, detector: Detector, tracker: Tracker):
        self.camera_id = camera_id
        self.source = source
        self.detector = detector
        self.tracker = tracker
        
        self.subscribers: list[tuple[Callable[[TrackedFrame], None], queue.Queue]] = []
        self.running = False
        self.thread: threading.Thread | None = None
        self._subscriber_threads: list[threading.Thread] = []
        
    def subscribe(self, callback: Callable[[TrackedFrame], None], maxsize: int = 2):
        q = queue.Queue(maxsize=maxsize)
        self.subscribers.append((callback, q))
        
    def start(self):
        self.running = True
        
        # Start subscriber threads
        for cb, q in self.subscribers:
            def worker(callback, sub_q):
                while self.running or not sub_q.empty():
                    try:
                        tf = sub_q.get(timeout=0.1)
                        try:
                            callback(tf)
                        except Exception as e:
                            logger.error(f"Subscriber error: {e}")
                    except queue.Empty:
                        pass
            
            name = f"{getattr(cb, '__name__', 'subscriber')}-{self.camera_id}"
            t = threading.Thread(target=worker, args=(cb, q), name=name, daemon=True)
            t.start()
            self._subscriber_threads.append(t)
            
        self.thread = threading.Thread(target=self._run, name=f"analyzer-{self.camera_id}", daemon=True)
        self.thread.start()
        
    def stop(self):
        self.running = False
        if self.thread:
            self.thread.join(timeout=2.0)
        # Each one finishes its queued frames first; cutting a clip can take some seconds.
        for t in self._subscriber_threads:
            t.join(timeout=SUBSCRIBER_STOP_S)
            if t.is_alive():
                logger.warning("Thread %s is still busy after %s s", t.name, SUBSCRIBER_STOP_S)
        self._subscriber_threads.clear()
            
    def _run(self):
        last_ts = 0
        while self.running:
            latest = self.source.get_latest()
            if not latest:
                time.sleep(0.01)
                continue
                
            frame, ts = latest
            if ts <= last_ts:
                time.sleep(0.01)
                continue
                
            last_ts = ts
            
            try:
                detections = self.detector.detect(frame)
                tracked_objects = self.tracker.update(detections, frame, ts)
                
                h, w = frame.shape[:2]
                tracked_frame = TrackedFrame(
                    camera_id=self.camera_id,
                    ts_ms=ts,
                    frame_size=(w, h),
                    objects=tracked_objects,
                    image=frame
                )
                
                for cb, q in self.subscribers:
                    try:
                        q.put_nowait(tracked_frame)
                    except queue.Full:
                        try:
                            q.get_nowait()
                            q.put_nowait(tracked_frame)
                        except queue.Empty:
                            pass
                        
            except Exception as e:
                logger.error(f"Analyzer error on {self.camera_id}: {e}")
                time.sleep(0.1)
