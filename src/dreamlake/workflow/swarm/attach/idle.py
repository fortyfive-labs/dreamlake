"""Tiny POSIX wait loop, also run as an isolated script without site packages.

exec preserves the same process and kernel lock, but releases the SDK, HTTP
client, transcript and graph. Only opaque descriptors and a generation travel
on argv. The wake list travels in an anonymous private file.
"""
import json
import os
import sys
import time


def stamp(path):
    try:
        info = os.stat(path)
        return [info.st_ino, info.st_size, info.st_mtime_ns]
    except FileNotFoundError:
        return None


def sleep_until_change(generation, lease, wake):
    # Leave the second record unread for the next reporter. This anonymous
    # descriptor is the only credential handoff across exec.
    with open(int(wake), "rb", closefd=False) as stream:
        grant, files, deadline = json.loads(stream.readline())
        os.lseek(int(wake), stream.tell(), os.SEEK_SET)
    # Check revocation even during a long pause. Revalidate the login and
    # discover any new agent directories at least every five minutes.
    end = time.monotonic() + 300
    while os.path.exists(generation) and os.path.exists(grant):
        if (time.time() >= deadline or time.monotonic() >= end
                or any(stamp(path) != previous for path, previous in files.items())):
            os.execv(sys.executable, [sys.executable, "-I", "-m",
                     "dreamlake.workflow.swarm.attach.reporter", generation, wake, lease])
        time.sleep(1)


if __name__ == "__main__":
    sleep_until_change(*sys.argv[1:])
