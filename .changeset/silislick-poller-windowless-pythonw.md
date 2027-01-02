---
type: patch
---
Switch `SiliSlick-OpsPoller` scheduled task registration to windowless `pythonw.exe` with `-Hidden` and add detached `os.devnull` stream guards in `silislick/silislick_ops.py` to stop the every-2-hour `:30` console flash.
