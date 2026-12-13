import threading
import time
from collections.abc import Generator

import cv2

from app.core.clock import Clock
from app.sources.timesource import FileTimeSource


class FileSource:
    def __init__(self, filepath: str, time_source: FileTimeSource, paced: bool = False):
        self.filepath = filepath
        self.time_source = time_source
        self.paced = paced
        self.cap = cv2.VideoCapture(self.filepath)
        if not self.cap.isOpened():
            raise RuntimeError(f"Could not open {filepath}")
        
        self.fps = self.cap.get(cv2.CAP_PROP_FPS)
        if self.fps <= 0:
            self.fps = 25.0
            
        self.frame_time_ms = int(1000.0 / self.fps)
        self.width = int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        self.height = int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        
    def iter_frames(self) -> Generator[tuple[object, int], None, None]:
        while True:
            start_t = time.time()
            ret, frame = self.cap.read()
            if not ret:
                break
                
            ts = self.time_source.now_ms()
            yield frame, ts
            
            self.time_source.advance(self.frame_time_ms)
            
            if self.paced:
                elapsed = time.time() - start_t
                sleep_s = (self.frame_time_ms / 1000.0) - elapsed
                if sleep_s > 0:
                    time.sleep(sleep_s)
                    
        self.cap.release()


class LoopingFileSource:
    """Plays a file over and over at its own speed and offers only the newest frame, like `RTSPSource`.

    Used by the benchmark and by tests in place of a camera. Decoding is part of the load, as with a real camera.
    """

    def __init__(self, filepath: str, clock: Clock, name: str = "file") -> None:
        self.filepath = filepath
        self.clock = clock
        self._cap = cv2.VideoCapture(filepath)
        if not self._cap.isOpened():
            raise RuntimeError(f"Could not open {filepath}")
        self.fps = self._cap.get(cv2.CAP_PROP_FPS) or 25.0
        self.width = int(self._cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        self.height = int(self._cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        self.frames = 0
        self.online = False
        self._latest: tuple[object, int] | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"file-reader-{name}", daemon=True)

    def start(self) -> None:
        self.online = True
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5.0)
        self.online = False

    def get_latest(self) -> tuple[object, int] | None:
        return self._latest

    def _run(self) -> None:
        due = time.monotonic()
        while not self._stop.is_set():
            ok, frame = self._cap.read()
            if not ok:
                self._cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                continue
            self._latest = (frame, self.clock.now_ms())
            self.frames += 1
            # When decoding is too slow the schedule moves on instead of playing faster afterwards.
            due = max(due + 1 / self.fps, time.monotonic() - 1 / self.fps)
            self._stop.wait(max(0.0, due - time.monotonic()))
        self._cap.release()
