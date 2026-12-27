"""A background job: start it, do other work, wait for it."""

from falcore import Falcore

client = Falcore()
job = client.composer.compose("music-demo", "warm lo-fi piano loop, 80 BPM", duration=30, async_=True)
print("started", job.request_id)
env = job.wait(timeout=900, on_progress=lambda e: print(e.status))
client.files.download("music-demo", env.files[0].file_id, "loop.mp3", format="mp3")
