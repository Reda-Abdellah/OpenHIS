import asyncio

# One writer at a time on the hub's SQLite file. Left to themselves, concurrent
# writers poll for the file lock and some starve until they time out: a burst
# of DICOM instances is enough to lose audit rows and to delay every answer.
write_lock = asyncio.Lock()
