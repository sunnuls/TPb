# Android capture

`adb_backend.py` handles discovery, screenshots and input (tap, swipe, text,
key events). `minitouch_backend.py` supplies a separate touch transport.
`launcher/emulator_manager.py` manages ADB devices; `app/main.py` also has ADB
preview and tap handlers. These existing callers still use their existing capture.

`scrcpy_backend.py` provides an independent streaming capture source. Install
`pip install -e ".[android]"` and scrcpy, enable USB debugging and verify that
`adb devices` reports the phone as `device`.

```python
from bridge.emulator.scrcpy_backend import ScrcpyBackend

with ScrcpyBackend("DEVICE_SERIAL", max_fps=15, bit_rate="2M") as capture:
    frame = capture.get_frame()  # BGR uint8 ndarray, or None after timeout
```

The backend forwards localhost port 8000 to `localabstract:scrcpy`, launches the
Android server using `app_process`, and decodes H.264 with PyAV. This avoids a
desktop preview and keeps only the newest decoded frame; BGR conversion occurs
when requested. FPS is a maximum, not a guaranteed delivery rate. No audio or
control stream is opened. Capture orientation is locked to its initial value.

Use `server_path` and matching `server_version` when the server is not beside
scrcpy on PATH. `SCRCPY_SERVER` also selects the server file. The client and server
versions must match. Modern scrcpy 3.x/4.x options are supported; validate older
versions on the target device.

Three consecutive missing or invalid frames trigger a restart. A static screen
can also reach that threshold; increase `frame_timeout` if necessary. `stop()`
closes the stream, terminates the local process and removes its forward. Calling
`get_frame()` before start or after stop returns None without starting capture.
An occupied port is not rebound. Capture errors during start raise `ScrcpyError`
or the underlying subprocess/OS exception. Restart failures are logged and
return None. CPU usage and latency depend on resolution and the device encoder;
set `max_size=1280` to reduce decoding work when native resolution is unnecessary.

Protocol options: https://github.com/Genymobile/scrcpy/blob/master/server/src/main/java/com/genymobile/scrcpy/Options.java
