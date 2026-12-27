"""python examples/quickstart.py   (needs FALCORE_API_KEY; a fal_test_ key costs nothing)"""

from falcore import Falcore

client = Falcore()
result = client.wave.generate("quickstart", "rain on a tin roof", duration=4)
path = client.files.download("quickstart", result.files[0].file_id, "rain.wav")
print("saved", path, "request", result.request_id)
