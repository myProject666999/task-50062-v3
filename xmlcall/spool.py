"""大参数值的有界缓冲：内存阈值内放内存，超过自动溢出到临时文件。

解析器核心本身不存值；这个辅助类供 collector 使用，保证接收 100MB 级
参数值时进程内存仍然有界。纯标准库实现。
"""

from __future__ import annotations

import os
import tempfile

DEFAULT_THRESHOLD = 2 * 1024 * 1024  # 2 MiB


class SpooledValue:
    def __init__(self, threshold: int = DEFAULT_THRESHOLD,
                 tmp_dir: str | None = None):
        self._threshold = threshold
        self._tmp_dir = tmp_dir
        self._mem = bytearray()
        self._file = None
        self._path: str | None = None
        self._size = 0

    def write(self, data: bytes) -> None:
        self._size += len(data)
        if self._file is not None:
            self._file.write(data)
            return
        self._mem.extend(data)
        if len(self._mem) >= self._threshold:
            fd, path = tempfile.mkstemp(prefix="xmlcall_", dir=self._tmp_dir)
            self._file = os.fdopen(fd, "w+b")
            self._path = path
            self._file.write(bytes(self._mem))
            self._mem = bytearray()

    def getvalue(self) -> bytes:
        if self._file is None:
            return bytes(self._mem)
        self._file.seek(0)
        return self._file.read()

    @property
    def size(self) -> int:
        return self._size

    @property
    def spooled_path(self) -> str | None:
        return self._path

    def close(self) -> None:
        if self._file is not None:
            try:
                self._file.close()
            finally:
                if self._path and os.path.exists(self._path):
                    os.unlink(self._path)
            self._file = None
            self._path = None
        self._mem = bytearray()
        self._size = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
