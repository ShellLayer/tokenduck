"""Read taskbar button bounds on a dedicated COM thread. No names, actions or screen capture."""

from contextlib import contextmanager, ExitStack
import ctypes as C
from ctypes import wintypes as W
import threading
from uuid import UUID


# UIAutomationClient.h, IUIAutomation (v1). Use the original, immutable interface
# layout so no extra runtime dependency or generated COM wrappers are needed.
_PTR = C.c_void_p
_OUT = C.POINTER(_PTR)
_GUID = C.c_ubyte * 16
_CLSID = _GUID.from_buffer_copy(UUID("ff48dba4-60ef-4201-aa87-54103eef594e").bytes_le)
_IID = _GUID.from_buffer_copy(UUID("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee").bytes_le)
_RELEASE = C.WINFUNCTYPE(W.ULONG, _PTR)


def _method(index, *args):
    prototype = C.WINFUNCTYPE(C.c_long, _PTR, *args)

    def invoke(obj, *params):
        vtable = C.cast(obj, C.POINTER(_OUT))[0]
        result = prototype(vtable[index])(obj, *params)
        if result < 0:
            raise OSError(result, "Taskbar UI Automation query failed")

    return invoke


_from_handle = _method(6, W.HWND, _OUT)
_create_cache = _method(20, _OUT)
_true_condition = _method(21, _OUT)
_add_property = _method(3, C.c_int)
_element_mode = _method(11, C.c_int)
_find_all_cached = _method(8, C.c_int, _PTR, _PTR, _OUT)
_control_type = _method(53, C.POINTER(C.c_int))
_rectangle = _method(75, C.POINTER(W.RECT))
_length = _method(3, C.POINTER(C.c_int))
_element = _method(4, C.c_int, _OUT)
_BUTTON_TYPES = frozenset((50000, 50002, 50004, 50007, 50013, 50019, 50031))


@contextmanager
def _interface(create, *args):
    pointer = _PTR()
    create(*args, C.byref(pointer))
    if not pointer:
        raise OSError("Taskbar automation object unavailable")
    try:
        yield pointer
    finally:
        _RELEASE(C.cast(pointer, C.POINTER(_OUT))[0][2])(pointer)


@contextmanager
def _automation():
    ole = C.OleDLL("ole32")
    ole.CoInitializeEx.argtypes = [_PTR, W.DWORD]
    ole.CoCreateInstance.argtypes = [C.POINTER(_GUID), _PTR, W.DWORD, C.POINTER(_GUID), _OUT]
    ole.CoUninitialize.argtypes, ole.CoUninitialize.restype = [], None
    ole.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
    try:
        with ExitStack() as stack:
            api = stack.enter_context(_interface(ole.CoCreateInstance, C.byref(_CLSID), None, 1, C.byref(_IID)))
            cache = stack.enter_context(_interface(_create_cache, api))
            condition = stack.enter_context(_interface(_true_condition, api))
            _add_property(cache, 30003)  # ControlType
            _add_property(cache, 30001)  # BoundingRectangle
            _element_mode(cache, 0)  # AutomationElementMode_None, cached data only
            yield api, cache, condition
    finally:
        ole.CoUninitialize()


def _buttons(automation, host):
    api, cache, condition = automation
    shell, left, top, right, bottom, _dpi = host
    spans = set()
    with _interface(_from_handle, api, shell) as root, \
            _interface(_find_all_cached, root, 4, condition, cache) as elements:  # Descendants
        count = C.c_int()
        _length(elements, C.byref(count))
        if not 0 < count.value <= 1024:
            return None
        for index in range(count.value):
            with _interface(_element, elements, index) as item:
                kind = C.c_int()
                _control_type(item, C.byref(kind))
                if kind.value not in _BUTTON_TYPES:
                    continue
                rect = W.RECT()
                _rectangle(item, C.byref(rect))
                start, end = max(left, rect.left), min(right, rect.right)
                if (0 < end - start < right - left and
                        max(top, rect.top) < min(bottom, rect.bottom)):
                    spans.add((start, end))
    return tuple(sorted(spans))


class TaskbarProbe:
    """Poll one host at a time. The UI never waits for Explorer or a COM call."""
    def __init__(self, interval=2.0):
        self.interval = interval
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._closed = False
        self._host = None
        self._revision = 0
        self._spans = None
        self._thread = threading.Thread(target=self._run, name="taskbar-bounds", daemon=True)
        self._thread.start()

    def read(self, host):
        with self._lock:
            if host != self._host:
                self._host = host
                self._spans = None
                self._wake.set()
            return self._revision, self._spans

    def close(self):
        with self._lock:
            self._closed = True
            self._wake.set()

    def _run(self):
        while True:
            try:
                with _automation() as automation:
                    while True:
                        self._wake.wait(self.interval)
                        with self._lock:
                            if self._closed:
                                return
                            self._wake.clear()
                            host = self._host
                        if host is None:
                            continue
                        spans = _buttons(automation, host)
                        with self._lock:
                            if host == self._host and spans is not None:
                                self._revision += 1
                                self._spans = spans
            except (OSError, ValueError, AttributeError, C.ArgumentError):
                # A restarting or inaccessible shell must not erase a valid measurement.
                # Recreate COM state on the worker after a bounded pause.
                with self._lock:
                    if self._closed:
                        return
                    self._wake.clear()
                self._wake.wait(max(self.interval, 5))
                with self._lock:
                    if self._closed:
                        return
                    self._wake.set()
